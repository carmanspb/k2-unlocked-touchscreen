"""Service-driven wizard: a fake printer executes the actual command sequence."""
import configparser
import json
from copy import deepcopy
from dataclasses import asdict
import math
from pathlib import Path
import re
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[4]))
sys.path.insert(0,str(Path(__file__).resolve().parents[4]/'backend'))
from features.bed_screw_adjust.wizard import BedScrewWizard, hardware_profile, mesh_surface
from features.bed_screw_adjust.solver import Response, Decision
from features.bed_screw_adjust.profiles import identify_model
import action_policy


def settings():
    return {'stepper_x':{'position_min':0,'position_max':350},
            'stepper_y':{'position_min':0,'position_max':380},'stepper_z':{'position_max':360},
            'heater_bed':{'max_temp':120},'extruder':{'max_temp':300},
            'bed_mesh':{'mesh_min':[15,15],'mesh_max':[335,335],'horizontal_move_z':10,'probe_count':[5,5]},
            'prtouch_mainline':{},'gcode_macro NOZZLE_CLEAR':{},
            'cartographer':{'register_as_probe':False,'x_offset':0,'y_offset':-17.95},
            'cartographer scan':{'mesh_height':3},'gcode_macro _CARTOGRAPHER_NOZZLE_PREPARE_SCAN':{}}


class FakePrinter:
    def __init__(self):
        self.sample_temperature=35.;self.model_temperature=35.
        self.settings=settings();self.commands=[];self.queries=0;self.stamp=0;self.adjustments=[]
        self.status={'webhooks':{'state':'ready'},'print_stats':{'state':'standby'},
                     'toolhead':{'homed_axes':'xyz','position':[175.,175.,10.]},
                     'gcode_move':{'homing_origin':[0,0,0]},
                     'heater_bed':{'temperature':50.,'target':0},'extruder':{'temperature':140.,'target':0},
                     'probe':{},'bed_mesh':{},
                     'filament_switch_sensor filament_sensor':{'filament_detected':False},
                     'k2_cfs':{'fitted':False}}
        self.column_profile,_=hardware_profile(self.settings,'K2 Plus')

    def height(self,x,y):
        value=.0008*(x-175)+.0004*(y-175)
        for screw,turn in self.adjustments:
            sx=sum((s.x-176)**2 for s in self.column_profile.screws)
            sy=sum((s.y-171)**2 for s in self.column_profile.screws)
            value+=screw.clockwise_mm_per_turn*turn*(.25+(screw.x-176)*(x-176)/sx+(screw.y-171)*(y-171)/sy)
        return value

    def status_snapshot(self,objects=None):
        self.queries+=1;self.stamp+=1
        s=deepcopy(self.status)
        x,y,z=s['toolhead']['position']
        distance=z-self.height(x,y-17.95)
        inverse=2e-6+(distance-3)*1e-6
        s['cartographer']={'scan':{'current_model':'default'},'mcu':{'last_sample':{
            'time':self.stamp,'position':dict(x=x,y=y,z=z),'temperature':self.sample_temperature,'frequency':1/inverse if inverse>0 else 1e6}}}
        return {'status':s,'eventtime':self.stamp}

    def run_gcode(self,script,timeout=600):
        self.commands.append(script)
        for line in script.splitlines():
            if line.startswith('G1 '):
                for axis,value in re.findall(r'([XYZ])(-?\d+(?:\.\d+)?)',line):
                    self.status['toolhead']['position']['XYZ'.index(axis)]=float(value)
            elif line == 'TURN_OFF_HEATERS':
                self.status['heater_bed']['target']=self.status['extruder']['target']=0
            elif line == 'G28':self.status['toolhead']['homed_axes']='xyz'
            elif line.startswith('M140 S'):self.status['heater_bed']['target']=float(line[6:])
            elif line.startswith('M104 S'):self.status['extruder']['target']=float(line[6:])
            elif line.startswith('PROBE'):
                x,y,_=self.status['toolhead']['position'];z=self.height(x,y)
                self.status['probe']={'last_z_result':z,'last_probe_position':[x,y,z]}
            elif line.startswith('BED_MESH_CALIBRATE'):
                points=[[self.height(15+80*x,15+80*y) for x in range(5)] for y in range(5)]
                self.status['bed_mesh']={'mesh_min':[15,15],'mesh_max':[335,335],'probed_matrix':points}
        return {}

    def request(self,path):
        assert path=='/printer/objects/query?configfile'
        return {'status':{'configfile':{'settings':{'cartographer scan_model default':{
            'coefficients':[3,1],'domain':[1e-6,3e-6],'reference_temperature':self.model_temperature,'z_offset':0}}}}}


class WizardTests(unittest.TestCase):
    def setUp(self):
        self.printer=FakePrinter()
        self.config=configparser.ConfigParser();self.config.read_dict({'screen':{}})
        self.changed=threading.Event()
        self.w=BedScrewWizard(self.printer,self.config,threading.RLock(),self.changed.set,thermal_settle_seconds=0)
        self.w._wait=lambda seconds:self.w._check_cancel()
        self.threads=[]
        self.addCleanup(self.close)

    def close(self):
        self.w.abort()
        for thread in self.threads:
            thread.join(2)
            self.assertFalse(thread.is_alive(),'Wizard worker did not exit')

    def start(self,cart=False,name='K2 Plus',confirm=True,extended_soak=False):
        self.w.claim('test-session-'+str(len(self.threads)))
        thread=threading.Thread(target=self.w.run,args=({'confirm':confirm,'extended_soak':extended_soak,'use_cartographer':cart,'mesh_only_confirmed':cart},self.printer.settings,name))
        self.threads.append(thread);thread.start()
        return thread

    def wait(self,*stages):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            state=self.w.snapshot()
            if state['stage'] in stages:return state
            self.changed.wait(.01);self.changed.clear()
        self.fail(f'Timed out waiting for {stages}: {self.w.state}')

    def send(self,verb):
        s=self.w.snapshot()
        self.w.command({'verb':verb,'session_id':s['session_id'],'step_id':s['step_id']})

    def check_and_wait(self):
        previous=self.w.snapshot()['step_id']
        # Flow fixtures supply an accepted live status; live gating is tested separately.
        if self.w.use_cart:self.w.publish(adjustment_ready=True)
        self.send('check')
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            state=self.w.snapshot()
            if state['step_id']>previous and state['stage'] in (5,12,14,15):return state
            self.changed.wait(.01);self.changed.clear()
        self.fail('Verification did not complete: '+str(self.w.state))

    def test_selected_temperatures_are_applied_and_used_for_soak(self):
        self.printer.status['heater_bed']['temperature']=60
        self.printer.status['extruder']['temperature']=160
        self.w.claim('temperatures')
        request={'confirm':True,'bed_temperature':60,'nozzle_temperature':160}
        thread=threading.Thread(target=self.w.run,args=(request,self.printer.settings,'K2 Plus'))
        self.threads.append(thread);thread.start();self.wait(4)
        self.assertIn('M140 S60',self.printer.commands)
        self.assertIn('M140 S60\nM104 S160',self.printer.commands)
        self.assertEqual(self.w.bed_temperature,60)
        self.assertEqual(self.w.nozzle_temperature,160)

    def test_temperature_validation_rejects_invalid_targets_before_io(self):
        for values in ({'bed_temperature':121},{'nozzle_temperature':301},
                       {'bed_temperature':-1},{'nozzle_temperature':float('nan')},
                       {'bed_temperature':True}):
            with self.assertRaises(ValueError):self.w.validate_start(values,self.printer.settings)
        with self.assertRaises(ValueError):
            self.w.validate_start({'managed_cartographer':True,'use_cartographer':True,'nozzle_temperature':156},self.printer.settings)
        limited=dict(self.printer.settings,prtouch_mainline={'s_bed_max_temp':60,'s_hot_min_temp':140,'s_hot_max_temp':200})
        with self.assertRaises(ValueError):self.w.validate_start({'bed_temperature':61},limited)
        with self.assertRaises(ValueError):self.w.validate_start({'nozzle_temperature':130},limited)
        self.assertEqual(self.printer.commands,[])

    def _local_feature_replay(self, feature_readings, neighbor_readings):
        fixture=json.loads((Path(__file__).resolve().parents[1]/'data/prtouch-feature-recheck.json').read_text())
        surface=mesh_surface(fixture['mesh'],.005);i=fixture['feature_index']
        neighbors=sorted((j for j in range(len(surface.xy)) if j!=i),key=lambda j:math.dist(surface.xy[i],surface.xy[j]))[:3]
        reference=sum(feature_readings)/len(feature_readings)
        values=list(feature_readings)+list(neighbor_readings)+[surface.z[j]+reference-surface.z[i] for j in neighbors[1:]]
        self.w.session=mock.Mock(surface=surface,actions=0)
        self.w.session.suggest.return_value=Decision('complete','no_justified_range_reduction')
        with mock.patch.object(self.w,'_contact',side_effect=values) as contact:
            result=self.w._diagnose(Decision('measure','confirm_local_features',check_indices=(i,)))
        return result,contact.call_count

    def test_synthetic_boundary_replay_uses_both_feature_readings(self):
        result,count=self._local_feature_replay((.063897,.071397),(.081397,))
        self.assertEqual(result.kind,'complete');self.assertEqual(count,5)
        self.w.session.confirm_features.assert_called_once_with((9,))

    def test_discrepant_neighbor_is_rechecked_before_mesh_rejection(self):
        result,count=self._local_feature_replay((.071397,.071397),(.091397,.076397))
        self.assertEqual(result.kind,'complete');self.assertEqual(count,6)

    def test_persistent_local_mesh_disagreement_still_stops(self):
        with self.assertRaisesRegex(RuntimeError,'Repeated probe checks differ'):
            self._local_feature_replay((.071397,.071397),(.096397,.096397))

    def test_construct_and_inactive_snapshots_do_no_work(self):
        with mock.patch('features.bed_screw_adjust.wizard.threading.Thread') as thread:
            before=self.w.snapshot()
            for _ in range(100):self.assertIs(before,self.w.snapshot())
            thread.assert_not_called()
        self.assertEqual(self.printer.commands,[]);self.assertEqual(self.printer.queries,0)

    def test_filament_without_cfs_warns_before_cleaning(self):
        self.printer.status['filament_switch_sensor filament_sensor']={'filament_detected':True}
        self.printer.status['k2_cfs']={'fitted':False}
        thread=self.start();state=self.wait(15);thread.join(2)
        self.assertIn('Unload the rear spool',state['message'])
        self.assertNotIn('NOZZLE_CLEAR',self.printer.commands)
        self.assertEqual(self.printer.status['extruder']['target'],0)

    def test_loaded_cfs_slot_is_unloaded_and_verified_before_cleaning(self):
        self.printer.settings['gcode_macro cfs_unload_active']={}
        self.printer.status['filament_switch_sensor filament_sensor']={'filament_detected':True}
        self.printer.status['k2_cfs']={'fitted':True,'active_slot':'A'}
        original=self.printer.run_gcode
        def unload(script,**kwargs):
            result=original(script,**kwargs)
            if script=='CFS_UNLOAD_ACTIVE CONFIRM=1':
                self.printer.status['k2_cfs']['active_slot']=None
                self.printer.status['filament_switch_sensor filament_sensor']['filament_detected']=False
            return result
        self.printer.run_gcode=unload
        thread=self.start();self.wait(4)
        self.assertLess(self.printer.commands.index('CFS_UNLOAD_ACTIVE CONFIRM=1'),self.printer.commands.index('NOZZLE_CLEAR'))
        self.send('cancel');thread.join(2)

    def test_cfs_unload_must_clear_sensor_before_cleaning(self):
        self.printer.settings['gcode_macro cfs_unload_active']={}
        self.printer.status['filament_switch_sensor filament_sensor']={'filament_detected':True}
        self.printer.status['k2_cfs']={'fitted':True,'active_slot':'A'}
        thread=self.start();state=self.wait(15);thread.join(2)
        self.assertIn('still detected after unloading',state['message'])
        self.assertNotIn('NOZZLE_CLEAR',self.printer.commands)

    def test_missing_filament_sensor_does_not_assume_empty_toolhead(self):
        del self.printer.status['filament_switch_sensor filament_sensor']
        thread=self.start();state=self.wait(15);thread.join(2)
        self.assertIn('sensor state is unavailable',state['message'])
        self.assertNotIn('NOZZLE_CLEAR',self.printer.commands)

    def test_heating_lowers_to_fifty_then_probing_returns_to_clearance(self):
        seen=[]
        self.w._temperatures=lambda:seen.append(self.printer.status['toolhead']['position'][2])
        thread=self.start();self.wait(4)
        self.assertEqual(seen,[50])
        self.assertLessEqual(self.printer.status['toolhead']['position'][2],10)
        self.send('cancel');thread.join(2)

    def test_cancel_turns_off_preexisting_targets_and_lowers_to_one_fifty(self):
        self.printer.status['heater_bed']['target']=60
        self.printer.status['extruder']['target']=220
        thread=self.start();self.wait(4);self.send('cancel');thread.join(2)
        self.assertEqual(self.printer.status['heater_bed']['target'],0)
        self.assertEqual(self.printer.status['extruder']['target'],0)
        self.assertEqual(self.printer.status['toolhead']['position'][2],150)

    def test_gantry_alignment_runs_once_after_soak_then_standard_z_home(self):
        self.printer.settings['z_tilt']={}
        at_soak=[]
        self.w._temperatures=lambda:at_soak.append(list(self.printer.commands))
        thread=self.start();self.wait(4)
        self.assertFalse(any('Z_TILT_ADJUST' in c for c in at_soak[0]))
        self.assertEqual(self.printer.commands.count('Z_TILT_ADJUST'),1)
        self.assertEqual(self.printer.commands.count('G28 Z'),1)
        self.assertNotIn('G28',self.printer.commands)
        self.assertLess(self.printer.commands.index('Z_TILT_ADJUST'),self.printer.commands.index('G28 Z'))
        self.send('cancel');thread.join(2)

    def test_nozzle_cooling_does_not_restart_bed_soak(self):
        clock=[100.]
        self.w.soak_seconds=90
        self.w._query=lambda *args:{'heater_bed':{'temperature':50},
            'extruder':{'temperature':170 if clock[0]<190 else 140}}
        self.w._wait=lambda seconds:clock.__setitem__(0,clock[0]+30)
        with mock.patch('features.bed_screw_adjust.wizard.time.monotonic',side_effect=lambda:clock[0]):
            self.w._temperatures()
        self.assertEqual(clock[0],190)

    def test_lowercase_klipper_settings_and_unhomed_xyz_start_in_both_modes(self):
        for cart in (False,True):
            with self.subTest(cartographer=cart):
                self.printer.settings={k.lower():v for k,v in settings().items()}
                self.printer.status['toolhead']['homed_axes']=''
                thread=self.start(cart=cart);self.wait(4)
                commands=self.printer.commands
                self.assertEqual(self.printer.status['toolhead']['homed_axes'],'xyz')
                self.assertLess(next(i for i,c in enumerate(commands) if 'G28' in c),commands.index('NOZZLE_CLEAR'))
                self.send('cancel');thread.join(2)
                self.printer.commands=[]

    def test_extended_soak_is_session_only_and_defaults_back_to_ninety_seconds(self):
        self.w.default_soak_seconds=90
        self.w._temperatures=lambda:None
        for extended,duration in ((True,600),(False,90)):
            thread=self.start(extended_soak=extended);state=self.wait(4)
            self.assertEqual(self.w.soak_seconds,duration)
            self.assertEqual(state['soak_seconds'],duration)
            self.assertEqual(state['extended_soak'],extended)
            self.send('cancel');thread.join(2)

    def test_ninety_second_soak_restarts_after_temperature_excursion(self):
        clock=[100.]
        self.w.soak_seconds=90
        def query(*objects):
            return {'heater_bed':{'temperature':53 if clock[0]==160 else 50},
                    'extruder':{'temperature':140}}
        self.w._query=query
        self.w._wait=lambda seconds:clock.__setitem__(0,clock[0]+30)
        with mock.patch('features.bed_screw_adjust.wizard.time.monotonic',side_effect=lambda:clock[0]):
            self.w._temperatures()
        self.assertEqual(clock[0],280.)
        default=BedScrewWizard(self.printer,self.config,threading.RLock(),lambda:None)
        self.assertEqual(default.soak_seconds,90)

    def test_existing_xyz_home_is_preserved_without_rehoming(self):
        thread=self.start();self.wait(4)
        self.assertFalse(any('G28' in c for c in self.printer.commands))
        self.assertIn('NOZZLE_CLEAR',self.printer.commands)
        self.send('cancel');thread.join(2)

    def test_incomplete_xyz_homing_does_not_start_cleaning(self):
        original=self.printer.run_gcode
        def incomplete(script,**kwargs):
            result=original(script,**kwargs)
            if 'G28' in script:self.printer.status['toolhead']['homed_axes']='xy'
            return result
        self.printer.run_gcode=incomplete
        self.printer.status['toolhead']['homed_axes']='xy'
        thread=self.start();state=self.wait(15);thread.join(2)
        self.assertIn('XYZ homing did not complete',state['message'])
        self.assertNotIn('NOZZLE_CLEAR',self.printer.commands)

    def test_stock_full_sequence_and_no_new_macros_or_saved_config(self):
        thread=self.start();self.wait(4)
        self.assertEqual(sum('PROBE SAMPLES=1' in c for c in self.printer.commands),6)
        self.assertIn('BED_MESH_CALIBRATE METHOD=automatic ADAPTIVE=0',self.printer.commands)
        at=self.printer.commands.index('BED_MESH_CALIBRATE METHOD=automatic ADAPTIVE=0')
        self.assertEqual(self.printer.commands[at+1],'BED_MESH_CLEAR')
        self.assertEqual(self.w.contact_cache,{})
        self.send('next');self.wait(5)
        decision=self.w.session.pending
        self.assertTrue(self.w.before_contacts)
        screw=next(s for s in self.w.profile.screws if s.name==decision.screw)
        self.printer.adjustments.append((screw,decision.turns*.7))
        self.check_and_wait()
        self.assertGreaterEqual(sum('BED_MESH_CALIBRATE' in c for c in self.printer.commands),2)
        self.send('cancel');thread.join(2)
        self.assertFalse(self.w.snapshot()['active'])
        self.assertEqual(self.printer.status['heater_bed']['target'],0)
        self.assertEqual(self.printer.status['extruder']['target'],0)
        self.assertFalse(any('SAVE_CONFIG' in c or 'SET_GCODE_VARIABLE' in c for c in self.printer.commands))

    def test_cartographer_regular_scan_and_park_before_guidance(self):
        self.start(cart=True);self.wait(4);self.send('next');self.wait(5)
        self.assertIn('BED_MESH_CALIBRATE METHOD=scan ADAPTIVE=0',self.printer.commands)
        self.assertIsNotNone(self.w.live)
        self.assertIn('live_message',self.w.state)
        x,y,z=self.printer.status['toolhead']['position']
        self.assertAlmostEqual(z,3)
        self.assertTrue(15<=x<=335 and 15<=y-17.95<=335)

    def test_cartographer_uses_fresh_mesh_without_pre_turn_contact_round(self):
        self.start(cart=True);self.wait(4)
        probes=sum('PROBE SAMPLES=1' in c for c in self.printer.commands)
        stages=[];labels=[];publish=self.w.publish
        def capture(stage=None,**values):
            if stage is not None:stages.append(stage)
            if 'progress_steps' in values:labels.append(tuple(s['label'] for s in values['progress_steps']))
            return publish(stage,**values)
        self.w.publish=capture
        self.send('next');self.wait(5)
        self.assertEqual(sum('PROBE SAMPLES=1' in c for c in self.printer.commands),probes)
        self.assertEqual(self.w.before_contacts,{})
        self.assertIn(16,stages);self.assertNotIn(7,stages)
        self.assertEqual(stages[-1],5)
        self.assertNotIn(('Preparing screw guidance',),labels)
        self.check_and_wait()
        self.assertEqual(sum('BED_MESH_CALIBRATE METHOD=scan' in c for c in self.printer.commands),2)
        self.assertEqual(sum('PROBE SAMPLES=1' in c for c in self.printer.commands),probes)
        self.assertEqual(self.w.session.actions,1)
        self.assertFalse({6,8,9}&set(stages))

    def test_cartographer_check_updates_from_verified_full_surface_without_mixed_sensor_deltas(self):
        self.start(cart=True);self.wait(4)
        original_range=max(self.w.session.surface.z)-min(self.w.session.surface.z)
        self.send('next');self.wait(5)
        decision=self.w.session.pending
        screw=next(s for s in self.w.profile.screws if s.name==decision.screw)
        self.printer.adjustments.append((screw,decision.turns*.7))
        probes=sum('PROBE SAMPLES=1' in c for c in self.printer.commands)
        self.check_and_wait()
        self.assertEqual(self.w.session.actions,1)
        self.assertLess(max(self.w.session.surface.z)-min(self.w.session.surface.z),original_range)
        self.assertEqual(sum('PROBE SAMPLES=1' in c for c in self.printer.commands),probes)
        self.assertEqual(sum('BED_MESH_CALIBRATE METHOD=scan' in c for c in self.printer.commands),2)

    def test_smooth_live_turn_does_not_alternate_with_settle_prompt(self):
        self.start(cart=True);self.wait(4);self.send('next');self.wait(5)
        original=self.printer.height;offset=[0.];clock=[100.]
        self.printer.height=lambda x,y:original(x,y)+offset[0]
        messages=[]
        with mock.patch('features.bed_screw_adjust.wizard.time.monotonic',side_effect=lambda:clock[0]):
            for _ in range(16):
                clock[0]+=.5;offset[0]+=.008;self.w._live_tick()
                messages.append(self.w.state['live_message'])
        self.assertFalse(any('settle' in message for message in messages))

    def test_live_jitter_prompt_latches_until_readings_are_stably_quiet(self):
        self.start(cart=True);self.wait(4);self.send('next');self.wait(5)
        original=self.printer.height;offset=[0.];clock=[100.]
        self.printer.height=lambda x,y:original(x,y)+offset[0]
        with mock.patch('features.bed_screw_adjust.wizard.time.monotonic',side_effect=lambda:clock[0]):
            for n in range(16):
                clock[0]+=.5;offset[0]=.025 if n%2 else -.025;self.w._live_tick()
            self.assertIn('settle',self.w.state['live_message'])
            offset[0]=0
            for _ in range(3):
                clock[0]+=.5;self.w._live_tick()
                self.assertIn('settle',self.w.state['live_message'])
            for _ in range(8):clock[0]+=.5;self.w._live_tick()
            self.assertNotIn('settle',self.w.state['live_message'])

    def test_no_verified_progress_is_a_measured_result_not_a_printer_error(self):
        self.start();self.wait(4)
        self.w._decision(Decision('stop','no_verified_progress'))
        self.assertEqual(self.w.snapshot()['stage'],12)
        self.assertIsNotNone(self.w.snapshot()['after'])

    def test_worsened_trial_displays_measured_results_with_warning(self):
        self.start();self.wait(4)
        self.w._decision(Decision('stop','trial_worsened_surface_review_required',range_is_verified=True))
        self.assertEqual(self.w.snapshot()['stage'],12)
        self.assertIn('trial increased',self.w.snapshot()['result_warning'])
        self.assertIsNotNone(self.w.snapshot()['after'])

    def test_cartographer_temperature_warning_uses_parked_start_not_old_model_temperature(self):
        self.printer.model_temperature=20
        self.printer.sample_temperature=45
        self.start(cart=True);self.wait(4);self.send('next');self.wait(5)
        self.assertIsNotNone(self.w.live)
        self.assertEqual(self.w.live['start_temperature'],45)
        self.w._live_tick()
        self.assertNotIn('drifting',self.w.state['live_message'])
        self.printer.sample_temperature=48
        self.w._live_tick()
        self.assertIn('Live reading is drifting',self.w.state['live_message'])

    def test_initial_contact_check_uses_four_screw_locations_and_center_reference(self):
        self.start();self.wait(4)
        points=[]
        for c in self.printer.commands:
            if 'G1 X' in c:
                point=re.search(r'G1 X([\d.]+) Y([\d.]+)',c)
                if point:points.append(tuple(map(float,point.groups())))
        for screw in self.w.profile.screws:self.assertIn((screw.x,screw.y),points)

    def test_position_skips_moves_already_at_clearance_and_target(self):
        self.start();self.wait(4)
        self.printer.status['toolhead']['position']=[100.,100.,self.w.clearance]
        self.printer.commands.clear()
        self.w._position(120.,130.)
        self.assertEqual(self.printer.commands,['G90\nG1 X120.00000 Y130.00000 F%.0f' % (self.w.xy_speed*60)])
        self.printer.commands.clear()
        self.w._position(120.,130.)
        self.assertEqual(self.printer.commands,[])
        self.printer.status['toolhead']['position'][2]=3.
        self.w._position(140.,150.)
        self.assertRegex(self.printer.commands[-1],r'G1 Z10.00000.*\nG1 X140.00000')

    def test_finishing_verified_results_does_not_mesh_again(self):
        self.start(cart=True);self.wait(4)
        self.w._decision(Decision('stop','no_verified_progress'))
        before=sum('BED_MESH_CALIBRATE' in c for c in self.printer.commands)
        self.send('finish')
        self.threads[-1].join(2)
        self.assertFalse(self.threads[-1].is_alive())
        self.assertEqual(sum('BED_MESH_CALIBRATE' in c for c in self.printer.commands),before)

    def test_one_checkbox_falls_back_to_regular_probe(self):
        self.w.claim('fallback')
        thread=threading.Thread(target=self.w.run,args=({'confirm':True,'use_cartographer':True,'mesh_only_confirmed':False},self.printer.settings,'K2 Plus'))
        self.threads.append(thread);thread.start();self.wait(4)
        self.assertFalse(self.w.use_cart)
        self.assertIn('BED_MESH_CALIBRATE METHOD=automatic ADAPTIVE=0',self.printer.commands)

    def test_waiting_stock_session_does_not_poll(self):
        self.start();self.wait(4);before=self.printer.queries
        time.sleep(.08)
        self.assertEqual(before,self.printer.queries)
        self.send('next');self.wait(5);before=self.printer.queries
        time.sleep(.08)
        self.assertEqual(before,self.printer.queries)

    def test_session_revision_stale_taps_and_live_updates(self):
        self.w.claim('test-session-'+str(len(self.threads)));self.w.publish(5,decision={'action_id':1})
        step=self.w.state['step_id']
        self.w.publish(live_message='Almost there')
        self.assertEqual(step,self.w.state['step_id'])
        with self.assertRaises(ValueError):self.w.command({'verb':'check','session_id':'old','step_id':step})
        with self.assertRaises(ValueError):self.w.command({'verb':'check','session_id':'test-session','step_id':step-1})
        self.send('check')
        with self.assertRaises(ValueError):self.send('check')
        self.w.claimed=False

    def test_cancel_during_blocking_preparation_stops_before_next_operation(self):
        entered=threading.Event();release=threading.Event();original=self.printer.run_gcode
        def blocking(script,**kwargs):
            if script=='NOZZLE_CLEAR':
                entered.set()
                self.assertTrue(release.wait(2))
            return original(script,**kwargs)
        self.printer.run_gcode=blocking
        self.start()
        self.assertTrue(entered.wait(2))
        try:
            self.send('cancel')
            self.assertEqual(self.w.snapshot()['stage'],17)
            self.assertTrue(self.w.snapshot()['active'])
            self.w.publish(2,message='Stale preparation update')
            self.assertEqual(self.w.snapshot()['stage'],17)
        finally:release.set()
        self.threads[-1].join(2)
        self.assertFalse(self.threads[-1].is_alive())
        self.assertFalse(self.w.snapshot()['active'])
        self.assertFalse(self.w.claimed)
        self.assertEqual(self.w.snapshot()['stage'],0)
        self.assertEqual(self.printer.status['extruder']['target'],0)
        self.assertEqual(self.printer.status['toolhead']['position'][2],150)
        self.assertFalse(any('Z_TILT_ADJUST' in c or 'BED_MESH_CALIBRATE' in c for c in self.printer.commands))

    def test_cartographer_next_requires_acceptable_live_guidance(self):
        self.start(cart=True);self.wait(4);self.send('next');self.wait(5)
        self.assertFalse(self.w.snapshot()['adjustment_ready'])
        with self.assertRaisesRegex(ValueError,'acceptable Cartographer'):self.send('check')
        live=self.w.live
        live['reference']=live['samples'][-1]+live['target']
        live['samples'].clear()
        clock=[100.]
        with mock.patch('features.bed_screw_adjust.wizard.time.monotonic',side_effect=lambda:clock[0]):
            for _ in range(8):clock[0]+=.5;self.w._live_tick()
            self.assertTrue(self.w.snapshot()['adjustment_ready'])
            self.assertIn('Good',self.w.snapshot()['live_message'])
            self.printer.sample_temperature+=3
            self.w._live_tick()
            self.assertFalse(self.w.snapshot()['adjustment_ready'])
        with self.assertRaisesRegex(ValueError,'acceptable Cartographer'):self.send('check')

    def test_cancel_before_first_command_and_preflight_failures(self):
        self.w.claim('test-session-'+str(len(self.threads)));self.w.abort()
        self.w.run({'confirm':True},self.printer.settings,'K2 Plus')
        self.assertEqual(self.printer.commands,[])
        self.assertFalse(self.w.claimed)

    def test_unknown_geometry_and_missing_capability_fail_without_io(self):
        for name,config in [('Unknown custom printer',self.printer.settings),('K2 Plus',{k:v for k,v in self.printer.settings.items() if k!='prtouch_mainline'})]:
            self.w.claim('profile-'+name.replace(' ',''))
            self.w.run({'confirm':True},config,name)
            self.assertEqual(self.w.state['stage'],15)
            self.assertEqual(self.printer.queries,0)
            self.assertEqual(self.printer.commands,[])

    def test_geometry_for_all_sizes_comes_from_configured_supports(self):
        for model,size in (('K2',260),('K2 Pro',300),('K2 Plus',350)):
            profile=dict(screw_thread='CW-M4')
            points=((30,30),(size-30,30),(size-30,size-30),(30,size-30))
            for i,p in enumerate(points,1):profile['screw'+str(i)]=p
            p,source=hardware_profile({'screws_tilt_adjust':profile},model)
            self.assertEqual(tuple((s.x,s.y) for s in p.screws),points)
            self.assertEqual(source,'printer configuration')

    def test_firmware_model_identity_overrides_stale_display_label(self):
        identity=identify_model(settings(),'Creality K2','',(('stock/printer.cfg','# F008'),))
        self.assertEqual(identity['key'],'k2plus');self.assertEqual(identity['code'],'F008')
        self.assertEqual(identity['source'],'stock/printer.cfg')

    def test_conflicting_model_ids_and_travel_mismatch_do_not_guess(self):
        with self.assertRaises(ValueError):identify_model(settings(),'K2 Plus','F012',(('stock','# F008'),))
        with self.assertRaises(ValueError):identify_model(settings(),'K2 Pro')
        with self.assertRaises(ValueError):identify_model(settings(),'Unknown')
        with self.assertRaises(ValueError):identify_model(settings(),'K2 Plus','',(('stock','# F012'),))
        # An arbitrary mention inside a file is not a firmware identity marker.
        self.assertEqual(identify_model(settings(),'K2 Plus','',(('stock','# Example F012 config'),))['key'],'k2plus')

    def test_bundled_model_profiles_are_distinct_and_need_no_klipper_section(self):
        expected={'K2':((30,30),(230,30),(230,230),(30,230)),
                  'K2 Pro':((8,60),(290,60),(290,240),(8,240)),
                  'K2 Plus':((45,28),(307,28),(307,314),(45,314))}
        for name,points in expected.items():
            profile,source=hardware_profile({},name)
            self.assertEqual(tuple((s.x,s.y) for s in profile.screws),points)
            self.assertTrue(source)
            self.assertEqual(profile,hardware_profile({},'Creality '+name+' Combo')[0])

    def test_finish_verifies_full_surface_then_releases_resources(self):
        thread=self.start();self.wait(4);self.send('finish');self.wait(12)
        self.assertTrue(self.w.claimed)
        self.send('finish');self.w.abandon();thread.join(2)
        self.assertFalse(thread.is_alive());self.assertFalse(self.w.claimed)
        self.assertEqual(sum('BED_MESH_CALIBRATE' in c for c in self.printer.commands),2)
        self.assertTrue(any('BED_MESH_PROFILE LOAD=' in c for c in self.printer.commands))

    def test_restart_and_disabled_flag(self):
        disabled=BedScrewWizard(self.printer,self.config,threading.RLock(),lambda:None)
        disabled.state['enabled']=False
        with self.assertRaises(ValueError):disabled.claim()
        self.assertEqual(self.printer.queries,0)
        self.start();self.wait(4);self.w.abort()
        self.threads[-1].join(2);self.assertFalse(self.threads[-1].is_alive())

    def test_nozzle_reference_loss_blocks_further_commands(self):
        self.start();self.wait(4);before=len(self.printer.commands)
        self.printer.status['toolhead']['homed_axes']=''
        self.send('next');self.wait(15)
        self.assertFalse(any(c.startswith('PROBE') for c in self.printer.commands[before:]))

    def test_print_start_from_another_client_stops_movement(self):
        self.start();self.wait(4);before=len(self.printer.commands)
        self.printer.status['print_stats']['state']='printing'
        self.send('next');self.wait(15)
        self.assertEqual(before,len(self.printer.commands))

    def test_resource_policy_blocks_motion_heaters_and_printing(self):
        op={'action':'screw_wizard','label':'Bed screw adjustment','resources':['*']}
        status=self.printer.status
        for request in ({'action':'home'},{'action':'start','path':'test.gcode'},
                        {'action':'temperature','heater':'heater_bed','value':60}):
            self.assertIn('Bed screw adjustment',action_policy.reason(request,status,True,[op]))

    def test_finish_then_navigation_is_not_converted_into_cancel(self):
        self.w.claim('test-session-'+str(len(self.threads)));self.w.publish(12)
        self.send('finish');self.w.abandon()
        self.assertFalse(self.w.cancelled.is_set())
        self.assertTrue(self.w.finishing)
        self.w.abort()  # A real Cancel/restart can still override graceful exit.
        self.assertTrue(self.w.cancelled.is_set())
        self.w.claimed=False

    def test_unchanged_guidance_does_not_publish(self):
        self.w.claim('test-session-'+str(len(self.threads)));self.w.publish(5,live_message='Turn slowly')
        previous=self.w.snapshot();self.changed.clear()
        for _ in range(20):self.w.publish(live_message='Turn slowly')
        self.assertIs(previous,self.w.snapshot());self.assertFalse(self.changed.is_set())
        self.w.claimed=False

    def test_mesh_rejects_bad_geometry_or_values(self):
        for matrix in ([[0,0],[0,0]],[[0,0,0]]*2+[[0,0]],[[math.nan]*3]*3):
            with self.assertRaises(ValueError):mesh_surface({'mesh_min':[0,0],'mesh_max':[10,10],'probed_matrix':matrix},.005)


if __name__=='__main__':unittest.main()
