"""Native renderer uses service state; it never simulates real wizard progress."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[4]
BINARY=Path(os.environ.get('SCREEN_BINARY',ROOT/'out/host/k2-unlocked-screen'))


def enabled_binary():
    features=BINARY.parent/'screen-features.json'
    return BINARY.exists() and features.exists() and json.loads(features.read_text()).get('bed_screw_adjust')=='ON'


@unittest.skipUnless(enabled_binary(), 'Build with SCREEN_BED_SCREW_ADJUST=ON to exercise feature UI')
class RuntimeWizardUI(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name);self.fixture=self.path/'fixture.json'
        subprocess.run(['python3',str(ROOT/'developer-tools/demo_snapshot.py'),str(self.fixture),'--case','idle'],check=True,capture_output=True)
        self.data=json.loads(self.fixture.read_text())
        self.data['bed_screws']={'enabled':True,'test_runtime':True,'active':False,'stage':0,'revision':0,'step_id':0}

    def render(self,actions=(),page='bed_screw'):
        self.fixture.write_text(json.dumps(self.data))
        steps=self.path/'steps.json';steps.write_text(json.dumps(actions))
        record=self.path/'commands.jsonl';record.unlink(missing_ok=True)
        result=subprocess.run([str(BINARY),'--assets',str(ROOT/'assets/generated'),'--fixture',str(self.fixture),
                               '--page',page,'--actions',str(steps),'--geometry',str(self.path/'geometry.json'),
                               '--snapshot',str(self.path/'screen.ppm'),'--record-commands',str(record)],capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr.decode())
        self.assertNotIn(b'glyph dsc. not found',result.stdout+result.stderr)
        geometry=json.loads((self.path/'geometry.json').read_text())
        for item in geometry:
            x,y,w,h=item['rect'];self.assertTrue(0<=x<x+w<=800 and 0<=y<y+h<=480,item)
        commands=[json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        return {item['action']:item for item in geometry},commands

    def state(self,stage,**extra):
        self.data['bed_screws'].update(active=True,stage=stage,session_id='runtime-test',revision=stage,step_id=stage,**extra)

    def test_intro_and_preparation_do_not_send_commands(self):
        controls,commands=self.render(['screw:open','screw:next'])
        self.assertIn('screw:toggle_cart',controls);self.assertEqual(commands,[])

    def test_start_and_immediate_cancel_use_same_session(self):
        _,commands=self.render(['screw:open','screw:next','screw:next','screw:cancel'])
        requests=[c for c in commands if c.get('action')=='screw_wizard']
        self.assertEqual([c['verb'] for c in requests],['start','cancel'])
        self.assertEqual(requests[0]['session_id'],requests[1]['session_id'])
        self.assertTrue(requests[0]['confirm']);self.assertFalse(requests[0]['use_cartographer'])
        self.assertFalse(any(c.get('action')=='gcode' for c in commands))

    def test_wizard_uses_full_width_and_footer_buttons_share_edges(self):
        controls,_=self.render(['screw:open','screw:next'])
        left=controls['screw:cancel']['rect'];right=controls['screw:next']['rect']
        self.assertEqual(left[0],16)
        self.assertEqual(right[0]+right[2],784)
        self.assertEqual(left[1],right[1])
        self.assertEqual(left[3],right[3])
        self.assertNotIn('route:home',controls)

    def test_managed_cartographer_uses_setting_without_sensor_checkboxes(self):
        for enabled in (True,False):
            self.data['cartographer']={'available':True,'enabled':enabled,'restart_pending':False}
            controls,_=self.render(['screw:open','screw:next'])
            self.assertNotIn('screw:toggle_cart',controls)
            self.assertNotIn('screw:confirm_cart',controls)
            self.assertIn('screw:toggle_soak',controls)
            _,commands=self.render(['screw:open','screw:next','screw:next'])
            request=next(c for c in commands if c.get('verb')=='start')
            self.assertIs(request['use_cartographer'],enabled)
            self.assertTrue(request['managed_cartographer'])

    def test_temperature_editors_change_session_targets_without_heating(self):
        prefix=['screw:open','screw:next','screw:temperature:heater_bed','number:6','number:0','number:Set',
                'screw:temperature:extruder','number:1','number:6','number:0','number:Set']
        controls,commands=self.render(prefix)
        self.assertEqual(commands,[])
        self.assertIn('screw:temperature:heater_bed',controls)
        self.assertIn('screw:temperature:extruder',controls)
        _,commands=self.render(prefix+['screw:next'])
        request=next(c for c in commands if c.get('verb')=='start')
        self.assertEqual(request['bed_temperature'],60)
        self.assertEqual(request['nozzle_temperature'],160)
        controls,commands=self.render(['screw:open','screw:next','screw:temperature:heater_bed','number:9','number:9','number:9'])
        self.assertFalse(controls['number:Set']['enabled']);self.assertEqual(commands,[])

    def test_failure_uses_one_shared_ok_and_returns_to_calibration(self):
        self.state(15,message='Cartographer is unavailable. Check its setup and reopen the wizard.')
        controls,commands=self.render()
        self.assertIn('close',controls)
        self.assertNotIn('screw:exit',controls)
        self.assertLessEqual(abs(controls['close']['rect'][0]+controls['close']['rect'][2]//2-400),1)
        import copy
        inactive=copy.deepcopy(self.data)
        inactive['bed_screws'].update(active=False,revision=99)
        controls,commands=self.render([{'snapshot':inactive},'close'])
        self.assertIn('screw:open',controls)
        self.assertNotIn('close',controls)
        self.assertFalse(any(c.get('action')=='screw_wizard' for c in commands))

    def test_soak_checkbox_is_optional_and_sent_with_start(self):
        for selected in (False,True):
            actions=['screw:open','screw:next']
            if selected:actions.append('screw:toggle_soak')
            controls,commands=self.render(actions)
            self.assertIn('screw:toggle_soak',controls)
            self.assertEqual(commands,[])
            _,commands=self.render(actions+['screw:next'])
            request=next(c for c in commands if c.get('verb')=='start')
            self.assertEqual(request['extended_soak'],selected)

    def test_physical_tap_advances_owned_session_while_new_starts_are_busy(self):
        self.state(4)
        self.data['availability']['screw_wizard']={'enabled':False,'reason':'Bed screw adjustment in progress'}
        controls,_=self.render()
        x,y,width,height=controls['screw:next']['rect']
        _,commands=self.render([{'tap':[x+width//2,y+height//2]}])
        request=next(c for c in commands if c.get('action')=='screw_wizard')
        self.assertEqual(request['verb'],'next')
        self.assertEqual(request['session_id'],'runtime-test')
        self.assertEqual(request['step_id'],4)

    def test_session_check_and_cancel_are_not_blocked_by_own_resource_reservation(self):
        self.data['availability']['screw_wizard']={'enabled':False,'reason':'Bed screw adjustment in progress'}
        self.state(5,decision={'screw':'Front-right knob','turns':.125})
        _,commands=self.render(['screw:next','screw:cancel'])
        self.assertEqual([c['verb'] for c in commands if c.get('action')=='screw_wizard'],['check','cancel'])

    def test_real_busy_screen_does_not_advance_on_a_timer(self):
        self.state(2,message='Heating and cleaning')
        controls,commands=self.render([{'advance_ms':12000}])
        self.assertNotIn('screw:next',controls)
        self.assertIn('screw:cancel',controls);self.assertEqual(commands,[])

    def test_actual_adjustment_sends_check_with_phase_token(self):
        self.state(5,use_cartographer=True,adjustment_ready=True,live_message='Good\nRelease the knob',
                   decision={'screw':'Rear-right knob','turns':-.0625},
                   supports=[{'name':name,'x':x,'y':y} for name,x,y in (
                       ('Front-left knob',45,28),('Front-right knob',307,28),('Rear-right knob',307,314),('Rear-left knob',45,314))])
        _,commands=self.render(['screw:next'])
        request=next(c for c in commands if c.get('action')=='screw_wizard')
        self.assertEqual(request['verb'],'check');self.assertEqual(request['session_id'],'runtime-test')
        self.assertEqual(request['step_id'],5)

    def test_cartographer_next_is_disabled_until_service_accepts_reading(self):
        self.state(5,use_cartographer=True,adjustment_ready=False,live_message='Turn slowly')
        controls,commands=self.render(['screw:next'])
        self.assertIn('screw:next',controls)
        self.assertFalse(controls['screw:next']['enabled'])
        self.assertFalse(any(c.get('action')=='screw_wizard' for c in commands))
        self.data['bed_screws']['adjustment_ready']=True
        _,commands=self.render(['screw:next'])
        self.assertEqual(next(c for c in commands if c.get('action')=='screw_wizard')['verb'],'check')

    def test_cancel_stays_in_wizard_until_service_finishes_cleanup(self):
        self.state(2,prep_steps=[{'label':'Cleaning nozzle','state':'current'}])
        controls,commands=self.render(['screw:cancel'])
        self.assertNotIn('screw:open',controls)
        self.assertNotIn('screw:cancel',controls)
        self.assertNotIn('route:home',controls)
        self.assertEqual(next(c for c in commands if c.get('action')=='screw_wizard')['verb'],'cancel')
        import copy
        finished=copy.deepcopy(self.data)
        finished['bed_screws'].update(active=False,stage=0,revision=99,step_id=99)
        controls,_=self.render(['screw:cancel',{'snapshot':finished}])
        self.assertIn('screw:open',controls)
        self.assertIn('route:home',controls)

    def test_limited_result_has_only_finish_and_optional_trial(self):
        mesh={'mesh_min':[15,15],'mesh_max':[335,335],'probed_matrix':[[.01*x for x in range(5)] for y in range(5)]}
        self.state(14,before=mesh,after=mesh,message='Only a small improvement is expected.',decision={'trial_available':True})
        controls,commands=self.render()
        self.assertIn('screw:trial',controls);self.assertIn('screw:exit',controls)
        self.assertIn('mesh_reset',controls);self.assertIn('screw:toggle_mesh',controls)
        _,sent=self.render(['screw:toggle_mesh','screw:trial'])
        self.assertEqual(sent[-1]['verb'],'trial')
        self.assertNotIn('screw:cancel',controls)
        self.assertFalse(any('shim' in key or 'guide' in key for key in controls))
        self.assertEqual(commands,[])

    def test_final_mesh_uses_measured_payload_and_finish(self):
        mesh={'mesh_min':[15,15],'mesh_max':[335,335],'probed_matrix':[[.02*x+.01*y for x in range(5)] for y in range(5)]}
        self.state(12,before=mesh,after=mesh)
        controls,commands=self.render()
        self.assertIn('mesh_reset',controls);self.assertIn('screw:toggle_mesh',controls)
        self.assertIn('screw:exit',controls);self.assertEqual(commands,[])

    def test_other_running_calibrations_keep_sidebar_navigation(self):
        for action in ('calibrate','calibration_result'):
            self.data['operations']=[{'action':action,'kind':'mesh','label':'Bed mesh','resources':['motion']}]
            controls,commands=self.render(['route:home'],page='calibration')
            self.assertIn('route:home',controls)
            self.assertIn('route:files',controls)
            self.assertFalse(any(c.get('action')=='calibrate' for c in commands))

    def test_calibration_buttons_follow_backend_availability(self):
        self.data['operations']=[{'action':'calibrate','kind':'mesh','label':'Bed mesh','resources':['motion']}]
        self.data.setdefault('availability',{}).update(
            screw_wizard={'enabled':False,'reason':'Calibration in progress'},
            save_config={'enabled':False,'reason':'Calibration in progress'})
        controls,commands=self.render(['screw:open','calibrate:save'],page='calibration')
        self.assertFalse(controls['screw:open']['enabled'])
        self.assertFalse(controls['calibrate:save']['enabled'])
        self.assertIn('route:home',controls)
        self.assertFalse(any(c.get('action') in ('screw_wizard','save_config') for c in commands))
        import copy
        finished=copy.deepcopy(self.data)
        finished['operations']=[]
        finished['availability']['screw_wizard']['enabled']=True
        finished['availability']['save_config']['enabled']=True
        controls,_=self.render([{'snapshot':finished}],page='calibration')
        self.assertTrue(controls['screw:open']['enabled'])
        self.assertTrue(controls['calibrate:save']['enabled'])

    def test_preparation_checklist_and_countdown_do_not_issue_commands(self):
        self.state(2,message='Bed heat soak: 1:15 remaining',soak_remaining=75,
                   prep_steps=[{'label':'Check filament','state':'done'},
                               {'label':'Heat-soaking bed','state':'current'}])
        controls,commands=self.render()
        self.assertIn('screw:cancel',controls)
        self.assertEqual(commands,[])

    def test_status_detail_is_hidden_except_bed_heat_soak_countdown(self):
        from PIL import Image
        self.state(7,message='PR Touch is checking the adjustment')
        self.render()
        plain=Image.open(self.path/'screen.ppm').crop((16,326,784,356)).convert('RGB')
        self.assertFalse(any(min(pixel)>200 for pixel in plain.getdata()))
        self.state(2,message='Bed heat soak: 1:15 remaining',soak_remaining=75,
                   prep_steps=[{'label':'Heat-soaking bed','state':'current'}])
        self.render()
        soak=Image.open(self.path/'screen.ppm').crop((16,326,784,356)).convert('RGB')
        self.assertTrue(any(min(pixel)>200 for pixel in soak.getdata()))

    def test_interactive_preview_and_live_status_share_the_same_checklist_layout(self):
        from PIL import Image,ImageChops
        cases=[(2,['Unloading filament','Homing X, Y, Z','Cleaning nozzle','Heat-soaking bed',
                   'Aligning Z','Checking bed above screws','Meshing bed'],0,'Checking filament'),
               (7,['Waiting for the bed to settle','Measuring reference points','Calculating next guidance'],1,
                   'PR Touch is measuring the reference points')]
        for stage,labels,current,message in cases:
            self.data['bed_screws']={'enabled':True,'test_runtime':True}
            self.state(stage,message=message,**{
                'prep_steps' if stage==2 else 'progress_steps':[
                    {'label':label,'state':'done' if n<current else 'current' if n==current else 'pending'}
                    for n,label in enumerate(labels)]})
            self.render()
            live=Image.open(self.path/'screen.ppm').crop((16,96,784,320)).copy()
            self.data['bed_screws']={'enabled':True,'test_runtime':False}
            self.render(['screw:open']+['screw:next']*stage,page='calibration')
            preview=Image.open(self.path/'screen.ppm').crop((16,96,784,320))
            self.assertIsNone(ImageChops.difference(live,preview).getbbox(),stage)

    def test_config_switch_hides_entry(self):
        self.data['bed_screws']['enabled']=False
        controls,_=self.render(page='calibration')
        self.assertNotIn('screw:open',controls)

    def test_calibration_hides_sidebar_and_ignores_navigation(self):
        self.state(5,decision={'screw':'Front-right knob','turns':.125})
        controls,commands=self.render(['route:home',{'advance_ms':6000}],page='bed_screw')
        self.assertFalse(any(c.startswith('route:') for c in controls))
        requests=[c for c in commands if c.get('action')=='screw_wizard']
        self.assertEqual(requests,[])


if __name__=='__main__':unittest.main()
