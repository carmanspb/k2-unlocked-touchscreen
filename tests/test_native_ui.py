"""Exercise the real LVGL tree, events and native geometry without hardware."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from test_service import Service, status, settings

ROOT=Path(__file__).resolve().parents[1]
BINARY=Path(os.environ.get('SCREEN_BINARY',ROOT/'out/host/k2-unlocked-screen'))
ASSETS=ROOT/'assets/generated'


@unittest.skipUnless(BINARY.exists(),'Build the native application before UI tests')
class NativeUI(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.path=Path(self.tmp.name)
  config=self.path/'native.cfg';config.write_text('[brand]\nmodel: Test printer\n[screen]\n')
  service=Service(config,mock.Mock());service.connected=True;service.status=status();service.settings=settings()
  service.status.update({'extruder':{'temperature':29,'target':0},'heater_bed':{'temperature':29,'target':0},
                         'temperature_sensor chamber_temperature':{'temperature':27},'hark_chamber':{'requested':0},
                         'gcode_move':{'position':[225,345,179.97],'gcode_position':[225,345,179.97],
                                       'speed_factor':1,'extrude_factor':1,'homing_origin':[0,0,0]},
                         'stepper_enable':{'steppers':{'stepper_x':True}},
                         'output_pin chamber_led':{'value':1},'fan':{'speed':0}})
  for letter in 'CD':service.status['hark_cfs_slots']['slots'][letter]={'loaded':True,'type':'PLA','name':'Generic PLA','color':'5035CE','nozzle_temp':220}
  service.status['hark_cfs_slots']['map_targets']=['A','B','C','D','E']
  service.status['k2_cfs'].update(active_slot='D',temperature=24,humidity=25)
  service.settings.update({'bed_mesh':{'mesh_min':[0,0],'mesh_max':[350,350]},'fan_generic auxiliary_fan':{},'fan_generic exhaust_fan':{},'resonance_tester':{},'k2_cfs':{},'k2_belt_tension':{}})
  service.materials=[{'name':'Generic PLA','type':'PLA','nozzle_temp':220},{'name':'Generic PETG','type':'PETG','nozzle_temp':250}]
  service.selected_file='part.gcode';service.metadata['part.gcode']={'estimated_time':7680,'filament_weight_total':64,'layer_count':500,'filaments':[{'tool':0,'type':'PLA','colour':'5035CE'}],'suggested_mapping':{'0':'D'}}
  service.files=[{'path':'part.gcode','modified':1700000000,'size':12345}]
  service.platform={'wifi':{},'timelapse':{'enabled':False},'free':'12 GB free','serial':'TEST','timezone':'America/Detroit'}
  self.service=service
  self.data=service.snapshot()
  self.data['first_run']['required']=False  # Existing installed printer for non-onboarding UI tests.

 def render(self,page='home',actions=None,data=None,timeout=20,boot_splash=False):
  fixture=self.path/'fixture.json';fixture.write_text(json.dumps(data or self.data))
  action_file=self.path/'actions.json';action_file.write_text(json.dumps(actions or []))
  output=self.path/'screen.ppm';geometry=self.path/'geometry.json';record=self.path/'commands.jsonl'
  if record.exists():record.unlink()
  result=subprocess.run([str(BINARY),'--assets',str(ASSETS),'--fixture',str(fixture),'--page',page,
                         *(['--boot-splash'] if boot_splash else []),
                         '--actions',str(action_file),'--record-commands',str(record),
                         '--snapshot',str(output),'--geometry',str(geometry)],capture_output=True,timeout=timeout)
  self.assertEqual(result.returncode,0,result.stderr.decode()+result.stdout.decode())
  commands=[json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
  return json.loads(geometry.read_text()),commands

 def assert_rect(self,items,action,expected):
  actual=next(item['rect'] for item in items if item['action']==action)
  for got,want in zip(actual,expected):self.assertLessEqual(abs(got-want),1,(action,actual,expected))

 def test_firmware_notice_is_independent_of_package_automation(self):
  self.data['software']={'connected':True,'automatic':False,'release_id':'fw','version':'2.0'}
  items,commands=self.render('home')
  self.assertIn('update_details',[item['action'] for item in items])
  self.assertNotIn('update_install',[item['action'] for item in items])
  self.assertFalse(commands)
  self.data['prefs']['firmware_notice']='fw'
  items,_=self.render('home')
  self.assertNotIn('update_details',[item['action'] for item in items])
  self.data['software']['release_id']='next'
  self.data['status']['print_stats']['state']='printing'
  import action_policy
  self.data['availability']=action_policy.availability(self.data['status'],True,())
  items,_=self.render('home')
  self.assertNotIn('update_details',[item['action'] for item in items])

 def test_firmware_notice_uses_one_centered_dynamic_line_and_preserves_buttons(self):
  from PIL import Image
  self.data['software']={'connected':True,'release_id':'fw','version':'5.9.0-beta.1'}
  items,commands=self.render('home')
  self.assertEqual(commands,[])
  self.assert_rect(items,'close',[144,342,236,60])
  self.assert_rect(items,'update_details',[420,342,236,60])
  def message_pixels():
   with Image.open(self.path/'screen.ppm') as picture:
    message=picture.crop((140,80,660,322)).convert('RGB')
    mask=message.point(lambda x:255 if x>180 else 0).convert('L')
    return mask.getbbox(),message.tobytes()
  bounds,first=message_pixels()
  self.assertIsNotNone(bounds)
  x0,y0,x1,y1=bounds
  self.assertLess(abs((x0+x1)/2-260),3)
  self.assertLess(abs((y0+y1)/2-121),3)
  self.assertLess(y1-y0,36)
  self.data['software']['version']='5.7.0-alpha.1'
  self.render('home')
  _,second=message_pixels()
  self.assertNotEqual(first,second)
  items,_=self.render('home',['update_details'])
  self.assertTrue(any(i['action']=='update_install' and i['enabled'] for i in items))

 def test_offer_rows_use_the_corresponding_accent_icons(self):
  from PIL import Image
  pkg={'package_id':'packages','packages':[{'name':'Camera','version':'2.0'}]}
  fw={'release_id':'firmware','version':'5.9.0-beta.1'}
  row_icons={}
  for offered,expected in ((pkg,{'update_review'}),(fw,{'update_details'}),
                           ({**pkg,**fw},{'update_review','update_details'}),
                           ({},set())):
   with self.subTest(offered=offered):
    self.data['software']={'connected':True,**offered}
    items,_=self.render('update')
    rows={i['action']:i['rect'] for i in items
          if i['action'] in ('update_review','update_details')}
    self.assertEqual(set(rows),expected)
    with Image.open(self.path/'screen.ppm') as screen:
     for action,(x,y,w,h) in rows.items():
      icon=screen.crop((x+w-83,y+24,x+w-55,y+52)).convert('RGB')
      self.assertGreater(sum(n for n,(r,g,b) in icon.getcolors(784) if b-r>80 and b-g>60),20)
      pixels=icon.tobytes()
      if action in row_icons:self.assertEqual(row_icons[action],pixels)
      row_icons[action]=pixels
  self.assertEqual(set(row_icons),{'update_review','update_details'})
  self.assertNotEqual(row_icons['update_review'],row_icons['update_details'])

 def test_firmware_channel_hidden_until_ten_deliberate_taps(self):
  data=copy.deepcopy(self.data)
  data['software']={'connected':True,'installed_channel':'stable','preferred_channel':'stable',
                    'release_id':'old','version':'5.7.0','automatic':True}
  for channel in ('stable','beta','alpha'):
   with self.subTest(channel=channel):
    data['software']['preferred_channel']=channel
    items,_=self.render('update',data=data)
    self.assert_rect(items,'update_channel_unlock',[103,88,674,78])
    self.assertNotIn('update_channel',{i['action'] for i in items})
    items,commands=self.render('update',['update_channel','update_channel:alpha'],data)
    self.assertFalse(any(i['action'].startswith('update_channel:') for i in items))
    self.assertEqual(commands,[])
  data['software']['preferred_channel']='stable'
  taps=['update_channel_unlock']*10
  items,commands=self.render('update',taps[:9],data)
  self.assertFalse(any(i['action'].startswith('update_channel:') for i in items))
  self.assertIn('update_details',{i['action'] for i in items})
  self.assertFalse(commands)
  items,commands=self.render('update',taps,data)
  options={i['action']:i for i in items if i['action'].startswith('update_channel:')}
  self.assertEqual(set(options),{'update_channel:stable','update_channel:beta','update_channel:alpha'})
  self.assertTrue(all(i['enabled'] for i in options.values()))
  self.assertFalse(commands)
  items,commands=self.render('update',taps+['update_channel:alpha'],data)
  self.assertFalse(commands)
  self.assertNotIn('update_details',{i['action'] for i in items})
  self.assertIn('update_automatic',{i['action'] for i in items})
  self.assertIn('update_channel',{i['action'] for i in items})
  # A new session still displays the exact preference, but requires ten taps.
  data['software']['preferred_channel']='alpha'
  items,_=self.render('update',data=data)
  self.assertIn('update_channel_unlock',{i['action'] for i in items})
  self.assertNotIn('update_channel',{i['action'] for i in items})
  # Old backend without the complete channel fields has no fabricated setting.
  data['software'].pop('preferred_channel')
  items,_=self.render('update',data=data)
  self.assertNotIn('update_channel_unlock',{i['action'] for i in items})

 def test_channel_picker_respects_current_settings_availability(self):
  self.service.software_summary.update(connected=True,installed_channel='stable',preferred_channel='beta')
  idle=self.service.snapshot();idle['first_run']['required']=False
  self.service.status=status();self.service.status['print_stats']['state']='printing'
  active=self.service.snapshot();active['first_run']['required']=False
  taps=['update_channel_unlock']*10
  items,commands=self.render('update',taps,active)
  self.assertFalse(any(i['action'].startswith('update_channel:') for i in items))
  self.assertEqual(commands,[])
  items,commands=self.render('update',taps+[{'snapshot':active},'update_channel:alpha'],idle)
  options=[i for i in items if i['action'].startswith('update_channel:')]
  self.assertEqual(len(options),3)
  self.assertFalse(any(i['enabled'] for i in options))
  self.assertEqual(commands,[])
  self.service.status=status()

 def test_channel_picker_sends_only_preference_request_over_live_socket(self):
  import socket
  import struct
  import time
  path=str(self.path/'channel.sock')
  touch=self.path/'channel-touch.fifo'
  os.mkfifo(touch)
  fd=os.open(touch,os.O_RDWR|os.O_NONBLOCK)
  self.addCleanup(os.close,fd)
  server=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
  self.addCleanup(server.close)
  server.bind(path);server.listen(1);server.settimeout(5)
  process=subprocess.Popen([str(BINARY),'--headless','--socket',path,'--page','update',
                            '--assets',str(ASSETS),'--input',str(touch),'--rotate','0',
                            '--touch-max-x','800','--touch-max-y','480'],
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
  def stop():
   process.terminate()
   try: process.communicate(timeout=5)
   except subprocess.TimeoutExpired:
    process.kill();process.communicate()
  self.addCleanup(stop)
  connection,_=server.accept();self.addCleanup(connection.close);connection.settimeout(5)
  reader=connection.makefile('rb');self.addCleanup(reader.close)
  def await_action(action):
   for _ in range(64):
    message=reader.readline();self.assertTrue(message)
    request=json.loads(message)
    if request.get('action')==action: return request
   self.fail('Renderer did not send '+action)
  def tap(x,y):
   events=((3,0,x),(3,1,y),(1,330,1),(0,0,0),(1,330,0),(0,0,0))
   os.write(fd,b''.join(struct.pack('@llHHi',0,0,*event) for event in events))
   time.sleep(0.2)
  data=copy.deepcopy(self.data)
  data['software']={'connected':True,'installed_channel':'stable','preferred_channel':'stable',
                    'release_id':'old','version':'5.7.0'}
  connection.sendall(json.dumps(data).encode()+b'\n')
  self.assertEqual(await_action('view')['page'],'update');time.sleep(0.2)
  for _ in range(10): tap(400,125)
  tap(600,198)
  request=await_action('update_channel')
  self.assertEqual(request.pop('action'),'update_channel')
  self.assertIsInstance(request.pop('request_id'),int)
  self.assertEqual(request,{'channel':'alpha'})

 def test_firmware_failure_popup_after_boot_with_no_repeat(self):
  attempt='A'*26
  self.data['software']={'connected':True,'firmware_result':'failed','firmware_attempt':attempt,
      'message':'K2 Unlocked 5.9.0-beta.1\nThe installer did not complete startup. Retry in Software updates, or share update logs.\nRunning firmware: 5.7.0-alpha.1.'}
  for _ in range(2):  # Restarting the renderer before action must show it again.
   items,commands=self.render('home')
   self.assert_rect(items,'close',[285,342,230,60])
   self.assertNotIn('route:update',[item['action'] for item in items])
   self.assertEqual(commands,[])
  items,commands=self.render('home',[{'tap':[25,25]}])
  self.assertIn('close',[item['action'] for item in items])
  self.assertEqual(commands,[])
  ack={'action':'update_result_seen','attempt_id':attempt,'result':'failed'}
  items,commands=self.render('home',[{'tap':[400,370]},'close'])
  self.assertNotIn('close',[item['action'] for item in items])
  self.assertEqual(commands,[ack])
  items,commands=self.render('home',[{'tap':[530,370]}])
  self.assertIn('close',[item['action'] for item in items])
  self.assertEqual(commands,[])
  self.data['prefs']['firmware_result_seen']=attempt+':failed'
  items,_=self.render('home')
  self.assertNotIn('close',[item['action'] for item in items])
  self.data['software']['firmware_attempt']='B'*26
  items,_=self.render('home')
  self.assertIn('close',[item['action'] for item in items])
  items,_=self.render('update')
  self.assertIn('close',[item['action'] for item in items])
  self.data['software'].update(firmware_attempt=attempt,firmware_result='complete',message='Firmware updated.')
  items,commands=self.render('home')
  self.assertIn('close',[item['action'] for item in items])
  self.assertEqual(commands,[])
  items,commands=self.render('home',['close'])
  self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':attempt,'result':'complete'}])

 def test_confirmed_firmware_success_reuses_package_screen_and_acknowledges_only_attempt(self):
  from PIL import Image
  self.data['firmware_status_pending']=False
  self.data['software']={'connected':True,'firmware_result':'complete','firmware_attempt':'A'*26,
                         'message':'K2 Unlocked 5.9.0-beta.1\nFirmware updated.',
                         'firmware_installed_version':'5.9.0-beta.1'}
  items,commands=self.render('home')
  self.assertEqual([i['action'] for i in items if i['enabled']],['firmware_ok'])
  self.assert_rect(items,'firmware_ok',[439,316,250,66])
  self.assertEqual(commands,[])
  image=self.path/'screen.ppm'
  with Image.open(image) as picture:
   first=picture.crop((330,210,798,280)).tobytes()
  changed=copy.deepcopy(self.data)
  changed['software']['firmware_installed_version']='5.7.0-alpha.1'
  self.render('home',data=changed)
  with Image.open(image) as picture:
   self.assertNotEqual(first,picture.crop((330,210,798,280)).tobytes())
  items,commands=self.render('home',['route:files','close','firmware_ok',{'snapshot':self.data}])
  self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'A'*26,'result':'complete'}])
  self.assertTrue(any(i['action']=='open_files' for i in items))
  acknowledged=copy.deepcopy(self.data)
  acknowledged['prefs']['firmware_result_seen']='A'*26+':complete'
  items,_=self.render('home',data=acknowledged)
  self.assertNotIn('firmware_ok',[i['action'] for i in items])

 def test_previous_firmware_completion_is_not_an_updates_footer(self):
  self.data['firmware_status_pending']=False
  self.data['software']={'connected':True,'release_id':'next','version':'5.9.2-beta.1',
                         'package_id':'packages','firmware_result':'complete','firmware_attempt':'A'*26,
                         'message':'K2 Unlocked 5.9.1-beta.1\nFirmware upgraded.',
                         'firmware_installed_version':'5.9.1-beta.1'}
  self.data['prefs']['firmware_result_seen']='A'*26+':complete'
  items,commands=self.render('update')
  self.assertIn('update_details',[i['action'] for i in items])
  self.assertIn('update_review',[i['action'] for i in items])
  self.assertEqual(commands,[])
  image=self.path/'screen.ppm'
  actual=image.read_bytes()
  no_history=copy.deepcopy(self.data)
  for key in ('firmware_result','firmware_attempt','firmware_installed_version','message'):
   no_history['software'].pop(key)
  self.render('update',data=no_history)
  self.assertEqual(actual,image.read_bytes())

 def test_replaced_firmware_success_rejects_the_gesture_for_the_previous_receipt(self):
  self.data['firmware_status_pending']=False
  self.data['software']={'connected':True,'firmware_result':'complete','firmware_attempt':'A'*26,
                         'message':'Firmware updated.','firmware_installed_version':'5.9.0-beta.1'}
  replacement=copy.deepcopy(self.data)
  replacement['software'].update(firmware_attempt='B'*26,firmware_installed_version='5.9.0-beta.2')
  actions=[{'queue_touch':[560,349,True]},{'snapshot':replacement},
           {'queue_touch':[560,349,False]}]
  items,commands=self.render('home',actions)
  self.assertEqual(commands,[])
  self.assertIn('firmware_ok',[i['action'] for i in items])
  items,commands=self.render('home',actions+['firmware_ok'])
  self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'B'*26,'result':'complete'}])

 def test_firmware_success_does_not_replace_pending_failure_or_legacy_receipt(self):
  self.data['firmware_status_pending']=False
  self.data['software']={'connected':True,'firmware_result':'complete','firmware_attempt':'A'*26,
                         'message':'Firmware updated.','firmware_installed_version':'5.9.0-beta.1'}
  for case in ('pending','restarting','recovery','failure','cleanup','legacy','status-unavailable'):
   with self.subTest(case=case):
    data=copy.deepcopy(self.data)
    if case=='pending':data['firmware_status_pending']=True
    elif case=='restarting':data['firmware_updating']=True
    elif case=='recovery':data['status']['webhooks']={'state':'shutdown'}
    elif case in ('failure','cleanup','legacy','status-unavailable'):
     data['software'].pop('firmware_installed_version')
     if case in ('failure','cleanup'):data['software']['firmware_result']='failed'
     if case=='status-unavailable':data['software']['message']='Firmware installed and verified, but the confirmation status could not be saved.'
    items,commands=self.render('home',['firmware_ok'],data)
    self.assertNotIn('firmware_ok',[i['action'] for i in items])
    self.assertEqual(commands,[])
    if case in ('failure','cleanup','legacy','status-unavailable'):
     self.assertIn('close',[i['action'] for i in items])

 def test_firmware_download_or_handoff_failure_uses_single_acknowledgment(self):
  self.data['firmware_status_pending']=False
  self.data['software']={'connected':True,'firmware_result':'failed','firmware_attempt':'A'*26,
                         'message':'Firmware failed.'}
  for reason in ('download-failed','handoff-failed'):
   with self.subTest(reason=reason):
    self.data['software']['firmware_result_title']=('Firmware download failed' if reason=='download-failed' else 'Firmware upgrade failed')
    items,commands=self.render('home')
    self.assert_rect(items,'close',[285,342,230,60])
    self.assertNotIn('route:update',[i['action'] for i in items])
    self.assertEqual(commands,[])
    items,commands=self.render('home',['close'])
    self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'A'*26,'result':'failed'}])

 def test_changed_firmware_offer_returns_to_review_without_installing(self):
  self.data['software']={'connected':True,'release_id':'old','version':'5.9.0-beta.1'}
  self.data['status']['filament_switch_sensor filament_sensor']={'filament_detected':False}
  changed=copy.deepcopy(self.data)
  changed['software'].update(release_id='new',version='5.9.0-beta.2')
  items,commands=self.render('update',['update_details','update_install',
                                     {'snapshot':changed},'update_confirm'])
  self.assertEqual(commands,[])
  self.assertNotIn('update_confirm',[i['action'] for i in items])
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_install'))
  items,commands=self.render('update',['update_details','update_install',
                                     {'snapshot':changed},'update_install'])
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_confirm'))
  self.assertEqual(commands,[])

 def test_summary_details_share_layout_and_note_edits_keep_confirmation(self):
  import firmware_updates
  self.data['status']['filament_switch_sensor filament_sensor']={'filament_detected':False}
  notes='## Summary\n\n- Original summary.\n\n## Camera\n\nCamera fixes.'
  self.data['software']={'connected':True,'release_id':'same','version':'5.9.1-beta.1',
                         **firmware_updates.release_notes(notes)}
  revised=copy.deepcopy(self.data)
  revised['software'].update(firmware_updates.release_notes(
      '# New title\n\n> [!WARNING]\n> **Development version.**\n\n'+
      notes.replace('Original summary.','Expanded summary.')))
  for data in (self.data,revised):
   with self.subTest(data=data['software']['sections'][0]['text']):
    home,_=self.render('home',['update_details'],data)
    settings,_=self.render('update',['update_details'],data)
    actions=lambda items:[(i['action'],i['rect']) for i in items if i['action'].startswith('update_section:') or i['action'] in ('close','update_install')]
    self.assertEqual(actions(home),actions(settings))
    self.assertIn('update_section:0',[i['action'] for i in home])
    self.assertIn('update_section:1',[i['action'] for i in home])
  for route in ('home','update'):
   items,commands=self.render(route,['update_details','update_install',{'snapshot':revised}])
   self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_confirm'))
   self.assertNotIn('update_install',[i['action'] for i in items])
   self.assertNotIn('update_section:1',[i['action'] for i in items])
   self.assertEqual(commands,[])
   items,commands=self.render(route,['update_details','update_install','close'])
   normal,_=self.render(route,['close'] if route=='home' else [])
   self.assertEqual(items,normal)
   self.assertEqual(commands,[])
   items,commands=self.render(route,['update_details','update_install',
                                     {'snapshot':revised},'update_confirm'])
   self.assertNotIn('update_install',[i['action'] for i in items])
   self.assertNotIn('update_confirm',[i['action'] for i in items])
   self.assertEqual(commands,[])

 def test_firmware_result_replaced_while_dialog_is_open_is_not_acknowledged(self):
  self.data['software']={'connected':True,'firmware_result':'failed','firmware_attempt':'A'*26,
                         'message':'An attempt failed.'}
  replacement=copy.deepcopy(self.data)
  replacement['software'].update(firmware_attempt='B'*26,message='Another attempt failed.')
  items,commands=self.render('home',[{'snapshot':replacement},'close'])
  self.assertEqual(commands,[])
  self.assertIn('close',[item['action'] for item in items])
  items,commands=self.render('home',[{'snapshot':replacement},'close','close'])
  self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'B'*26,'result':'failed'}])

 def test_firmware_failure_popup_on_printer_recovery_without_enabling_install(self):
  self.data['software']={'connected':True,'firmware_result':'failed','firmware_attempt':'A'*26,
      'message':'Printer services did not become ready.','release_id':'new','version':'5.9.0-beta.1'}
  for mode in ('shutdown','error','disconnected'):
   with self.subTest(mode=mode):
    self.service.status=status()
    if mode=='disconnected':
     self.service.connected=False
    else:
     self.service.connected=True
     self.service.status['webhooks']={'state':mode,'state_message':'Printer unavailable'}
    data=self.service.snapshot();data['first_run']['required']=False
    data['software']=self.data['software']
    steps=[{'advance_ms':120001}]
    items,commands=self.render('printer_status',steps,data)
    self.assertIn('close',[i['action'] for i in items])
    self.assertEqual(commands,[])
    self.assertNotIn('route:update',[i['action'] for i in items])
    items,commands=self.render('printer_status',steps+['close'],data)
    self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'A'*26,'result':'failed'}])
    items,commands=self.render('printer_status',steps+['close','route:settings','route:system','route:update','update_install'],data)
    self.assertEqual(commands,[{'action':'update_result_seen','attempt_id':'A'*26,'result':'failed'}])
    self.assertNotIn('update_install',[i['action'] for i in items if i['enabled']])
    self.assertNotIn('close',[i['action'] for i in items])
    self.assertFalse(any(c.get('action')=='update_install' for c in commands))

 def test_package_result_and_firmware_message_are_both_visible(self):
  software={'connected':True,'message':'Firmware updated.','package_result':'Package update failed.'}
  self.data['software']=software
  self.render('update')
  screen=self.path/'screen.ppm'
  both=screen.read_bytes()
  for key in ('package_result','message'):
   with self.subTest(hidden=key):
    self.data['software']={k:v for k,v in software.items() if k!=key}
    self.render('update')
    self.assertTrue(screen.read_bytes()!=both)

 def test_update_navigation_and_grouped_package_review(self):
  self.data['software']={'connected':True,'automatic':True,'package_id':'set-2','packages':[
      {'name':'Camera','version':'2.0-r1','installed':'1.0-r0'},
      {'name':'Camera Support','version':'2.0-r1','installed':''}]}
  items,_=self.render('update')
  self.assert_rect(items,'update_check',[721,15,56,56])
  self.assertTrue({'update_check','update_help','route:installed','update_review'} <=
                  {item['action'] for item in items})
  items,commands=self.render('update',['update_review'])
  self.assertIn('update_install',[item['action'] for item in items])
  self.assertFalse(commands)
  changed=copy.deepcopy(self.data)
  changed['software']['package_id']='set-3'
  items,_=self.render('update',['update_review',{'snapshot':changed},'update_install'])
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_install'))
  items,_=self.render('update',['route:installed'])
  self.assertIn('back',[item['action'] for item in items])

 def test_package_notes_scroll_and_return_to_one_grouped_update(self):
  from PIL import Image
  self.data['software']={'connected':True,'package_id':'set-2','packages':[
      {'name':'Camera Support','version':'2.0-r1','installed':''},
      {'name':'Camera','version':'2.0-r1','installed':'1.0-r0','notes':'Camera details.\n'*28},
      {'name':'K2 System','version':'1.2','installed':'1.1','notes':''}]}
  review=['update_review']
  items,_=self.render('update',review)
  self.assertEqual([i['action'] for i in items if i['action'].startswith('update_section:')],
                   ['update_section:0'])
  image=self.path/'screen.ppm'
  original=image.read_bytes()
  detail=review+['update_section:0']
  self.render('update',detail)
  region=(70,100,740,425)
  top=Image.open(image).crop(region).tobytes()
  drag=[{'queue_touch':[400,y,True]} for y in range(375,175,-20)]
  self.render('update',detail+drag+[{'queue_touch':[400,195,False]}])
  self.assertNotEqual(Image.open(image).crop(region).tobytes(),top)
  back=detail+['update_sections']
  self.render('update',back)
  self.assertEqual(image.read_bytes(),original)
  self.assertEqual(self.render('update',back+['update_install']),([],[]))

 def test_shared_notes_show_members_even_when_description_is_empty(self):
  fixture=json.loads((ROOT/'developer-tools/fixtures/cases/software-available.json').read_text())
  self.data['software']=fixture['software']
  group=self.data['software']['packages'][0]
  group['notes']=''
  review=['update_review']
  items,_=self.render('update',review)
  self.assertEqual([i['action'] for i in items if i['action'].startswith('update_section:')],
                   ['update_section:0','update_section:1'])
  detail=review+['update_section:0']
  self.render('update',detail)
  image=self.path/'screen.ppm'
  first=image.read_bytes()
  group['members'][0]['name']='Changed'
  self.render('update',detail)
  self.assertNotEqual(image.read_bytes(),first)
  items,_=self.render('update',detail+['update_sections'])
  self.assertEqual(sum(i['action']=='update_install' for i in items),1)

 def test_package_notes_cannot_install_a_single_package_or_a_replaced_plan(self):
  self.data['software']={'connected':True,'package_id':'set-1','packages':[
      {'name':'Camera','version':'2.0','installed':'1.0','notes':'Improved snapshots'}]}
  detail=['update_review','update_section:0']
  self.render('update',detail)
  original=(self.path/'screen.ppm').read_bytes()
  self.render('update',detail+['update_install'])
  self.assertEqual((self.path/'screen.ppm').read_bytes(),original)
  changed=copy.deepcopy(self.data)
  changed['software']['package_id']='set-2'
  items,_=self.render('update',detail+[{'snapshot':changed},'update_sections','update_install'])
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_install'))

 def test_firmware_controls_survive_package_status_failure(self):
  self.data['software']={'connected':True,'packages_offline':True,'release_id':'fw','version':'2.0'}
  items,_=self.render('update')
  enabled={i['action'] for i in items if i['enabled']}
  self.assertTrue({'update_details','update_check'} <= enabled)
  self.assertNotIn('update_automatic',enabled)

 def test_update_controls_refresh_after_boot_save(self):
  self.data['boot_firmware']={'id':'unlocked','pending':True}
  self.data['software']={'connected':True,'release_id':'fw','version':'2.0','package_id':'pkg',
                         'packages':[{'name':'Camera','version':'2.0'}]}
  rows=['update_automatic','route:installed','update_details','update_review']
  items,_=self.render('update')
  self.assertFalse({'update_check','update_review','update_details','update_automatic'} &
                   {i['action'] for i in items if i['enabled']})
  saved=copy.deepcopy(self.data)
  saved['boot_firmware']['pending']=False
  items,_=self.render('update',[{'snapshot':saved}])
  rects={i['action']:i['rect'] for i in items if i['enabled']}
  self.assertIn('update_check',rects)
  for index,action in enumerate(rows):
   self.assertEqual(rects[action],[103,88+94*index,674,78])

 def test_log_export_blocks_navigation_and_restores_logs_page(self):
  busy=copy.deepcopy(self.data)
  busy['operations']=[{'id':1,'action':'export','label':'Saving logs','resources':['storage']}]
  items,commands=self.render('help',['route:home','export_logs'],busy)
  self.assertEqual((items,commands),([],[]))
  items,_=self.render('help',[{'snapshot':self.data}],busy)
  self.assertIn('export_logs',[i['action'] for i in items])

 def test_log_export_keeps_print_controls_and_fault_recovery_visible(self):
  busy=copy.deepcopy(self.data)
  busy['operations']=[{'id':1,'action':'export','label':'Saving logs','resources':['storage']}]
  for state in ['printing','paused']:
   with self.subTest(state=state):
    busy['status']['print_stats']['state']=state
    items,commands=self.render('home',['cancel_print','confirmed'],busy)
    self.assertIn('cancel_print',[i['action'] for i in items])
    control='pause' if state=='printing' else 'resume'
    self.assertIn(json.dumps({'action':control},separators=(',',':')),[i['action'] for i in items if i['enabled']])
    self.assertIn({'action':'cancel','confirm':True},commands)
  fault=copy.deepcopy(self.data)
  fault['operations']=busy['operations']
  fault['connected']=False
  fault['status']['webhooks']={'state':'shutdown','state_message':'Example printer fault'}
  items,_=self.render('home',[{'snapshot':fault},'route:printer_status'],busy)
  self.assertIn('restart:firmware',[i['action'] for i in items])

 def test_print_watch_alert_preempts_log_export(self):
  busy=copy.deepcopy(self.data)
  busy['operations']=[{'id':1,'action':'export','resources':['storage']}]
  alert=copy.deepcopy(busy)
  alert['status']['print_watch']={'failed_prompt_active':True}
  alert['status']['print_stats']['state']='paused'
  alert['gcode_prompt']={'id':8,'title':'Print needs attention','detail':'Check the print.',
    'buttons':[{'label':'Continue print','script':'RESUME'},
               {'label':'Cancel print','script':'CANCEL_PRINT'}]}
  items,commands=self.render('help',[{'snapshot':alert},'failed_print_cancel','confirmed'],busy)
  self.assertIn('failed_print_cancel',[i['action'] for i in items if i['enabled']])
  self.assertIn({'action':'gcode_prompt_button','id':8,'index':1},commands)

 def test_log_export_is_available_without_klipper_or_motor_readiness(self):
  for state,connected in [('shutdown',False),('ready',True)]:
   with self.subTest(state=state):
    data=copy.deepcopy(self.data)
    data['connected']=connected
    data['status']['webhooks']['state']=state
    data['status']['motor_control']={'motor_ready':False}
    items,commands=self.render('help',['export_logs'],data)
    self.assertIn('export_logs',[i['action'] for i in items if i['enabled']])
    self.assertIn({'action':'export','kind':'logs'},commands)

 def test_log_export_completion_notice_waits_until_progress_finishes(self):
  busy=copy.deepcopy(self.data)
  busy['operations']=[{'id':1,'action':'export','resources':['storage']}]
  busy['notices']=[{'id':1,'title':'Logs saved to USB','detail':'K2-test-logs.zip','fault':False}]
  done=copy.deepcopy(busy)
  done['operations']=[]
  items,_=self.render('help',[{'snapshot':done}],busy)
  self.assertIn('notice_ack:1',[i['action'] for i in items])

 def test_package_update_blocks_navigation_until_finished(self):
  self.data['software']={'connected':True,'package_id':'set-1','packages':[
      {'name':'Camera','version':'2.0','installed':'1.0'}]}
  items,commands=self.render('update',['update_review','update_install','route:home'])
  self.assertEqual((items,commands),([],[]))
  busy=copy.deepcopy(self.data)
  busy.update(package_updating=True,connected=False)
  busy['status']['webhooks']['state']='shutdown'
  items,commands=self.render('update',['route:home'],busy)
  self.assertEqual((items,commands),([],[]))
  items,_=self.render('update',[{'snapshot':self.data}],busy)
  self.assertIn('update_review',[i['action'] for i in items])

 def test_package_completion_waits_for_ok_then_returns_home_once(self):
  busy=copy.deepcopy(self.data)
  busy['package_updating']=True
  done=copy.deepcopy(self.data)
  done['software']={'package_success':'job-one'}
  actions=[{'snapshot':done},{'snapshot':self.data},'route:files']
  items,commands=self.render('update',actions,busy)
  self.assertEqual([i['action'] for i in items if i['enabled']],['packages_ok'])
  self.assert_rect(items,'packages_ok',[439,316,250,66])
  from PIL import Image, ImageChops
  with Image.open(self.path/'screen.ppm') as screen:
   ink=ImageChops.difference(screen,Image.new(screen.mode,screen.size,screen.getpixel((0,0))))
   printer_bottom=ink.crop((0,0,330,480)).getbbox()[3]
   button_bottom=ink.crop((400,0,720,480)).getbbox()[3]
   self.assertEqual(button_bottom,printer_bottom)
  self.assertFalse(commands)
  items,_=self.render('update',actions+['packages_ok',{'snapshot':done}],busy)
  home,_=self.render('home')
  self.assertEqual([i['action'] for i in items],[i['action'] for i in home])
  items,_=self.render('home',[],done)
  self.assertIn('packages_ok',[i['action'] for i in items])
  done['software']={'package_result':'Package update failed.'}
  items,_=self.render('update',[{'snapshot':done}],busy)
  self.assertNotIn('packages_ok',[i['action'] for i in items])

 def test_new_touchscreen_process_resumes_active_update_from_system_socket(self):
  import socket
  import sys
  # Keep one updater alive while replacing both touchscreen processes.
  client = """
import json,sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0,'backend')
import firmware_updates
from service import Service
root = Path(sys.argv[1])
from system_api import SystemAPI
firmware_updates.SystemAPI = lambda: SystemAPI(str(root/'system.sock'))
service = Service(root/'native.cfg', Mock())
while True:
    service.publish_packages(firmware_updates.command("status"))
    print(json.dumps(service.snapshot()['package_updating']), flush=True)
    if not service.package_updating:
        break
"""
  with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as updater:
   updater.bind(str(self.path/'system.sock'))
   updater.listen()
   updater.settimeout(5)
   for generation in range(2):
    with subprocess.Popen([sys.executable,'-c',client,str(self.path)],cwd=ROOT,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE) as backend:
     try:
      conn,_=updater.accept()
      with conn:
       conn.settimeout(5)
       with conn.makefile('rb') as reader:
        self.assertEqual(json.loads(reader.readline()),{'version':1,'method':'packages.status'})
       conn.sendall(b'{"result":{"package_updating":true}}\n')
       pending,_=updater.accept()
       self.addCleanup(pending.close)
       import select
       self.assertTrue(select.select([backend.stdout],[],[],5)[0])
       busy=copy.deepcopy(self.data)
       busy['package_updating']=json.loads(backend.stdout.readline())
       busy['status']['webhooks']['state']='startup'
       self.assertTrue(busy['package_updating'])
       items,commands=self.render('home',[{'advance_ms':20}],busy,boot_splash=True)
       self.assertEqual((items,commands),([],[]))
       frame=(self.path/'screen.ppm').read_bytes()
       if generation==0:
        first_frame=frame
        pending.close()
       else:
        self.assertEqual(frame,first_frame)
        pending.settimeout(5)
        with pending.makefile('rb') as reader:
         self.assertEqual(json.loads(reader.readline())['method'],'packages.status')
        pending.sendall(b'{"result":{"package_updating":false}}\n')
        output,errors=backend.communicate(timeout=5)
        self.assertEqual(backend.returncode,0,errors)
        self.assertFalse(json.loads(output))
     finally:
      if backend.poll() is None:
       backend.terminate()
       backend.communicate(timeout=5)

 def test_package_failure_popup_acknowledges_job_once_and_preserves_restart_results(self):
  info=copy.deepcopy(self.data)
  info['software']={'connected':True,'package_failure':'manual-job'}
  actions=[{'tap':[25,25]}]
  items,commands=self.render('home',actions,info)
  self.assertEqual(commands,[])
  self.assert_rect(items,'close',[285,342,230,60])
  self.assertNotIn('route:update',[i['action'] for i in items])
  ack={'action':'update_result_seen','package_job':'manual-job','result':'failed'}
  items,commands=self.render('move',data=info)
  self.assertIn('close',[i['action'] for i in items])
  self.assertEqual(commands,[])
  items,commands=self.render('home',['close',{'snapshot':info},'close'],info)
  self.assertEqual(commands,[ack])
  self.assertNotIn('close',[i['action'] for i in items])
  acknowledged=copy.deepcopy(info)
  acknowledged['prefs']['package_failure_seen']='manual-job'
  items,commands=self.render('home',data=acknowledged)
  self.assertEqual(commands,[])
  self.assertNotIn('close',[i['action'] for i in items])
  new=copy.deepcopy(acknowledged)
  new['software']['package_failure']='auto-job'
  items,commands=self.render('home',['close'],new)
  self.assertEqual(commands,[{'action':'update_result_seen','package_job':'auto-job','result':'failed'}])
  busy=copy.deepcopy(info);busy['package_updating']=True
  items,commands=self.render('home',[{'snapshot':info},'close'],busy)
  self.assertEqual(commands,[ack])
  for text in ('Packages updated. Restart your printer to finish.',
               'Packages installed. Check printer services before printing.',
               'Printer busy. Check for updates again when idle.'):
   info['software']={'connected':True,'package_result':text}
   items,commands=self.render('update',data=info)
   self.assertNotIn('close',[i['action'] for i in items])
   self.assertNotIn('packages_ok',[i['action'] for i in items])
   self.assertEqual(commands,[])

 def test_replaced_package_failure_is_not_acknowledged_as_the_previous_job(self):
  self.data['software']={'connected':True,'package_failure':'old-job'}
  replacement=copy.deepcopy(self.data)
  replacement['software']['package_failure']='new-job'
  items,commands=self.render('home',[{'snapshot':replacement},'close'])
  self.assertEqual(commands,[])
  self.assertIn('close',[i['action'] for i in items])
  items,commands=self.render('home',[{'snapshot':replacement},'close','close'])
  self.assertEqual(commands,[{'action':'update_result_seen','package_job':'new-job','result':'failed'}])

 def test_package_update_resumes_before_klipper_and_tolerates_backend_restart(self):
  busy=copy.deepcopy(self.data)
  busy['package_updating']=True
  busy['status']['webhooks']['state']='startup'
  busy['gcode_prompt']={'id':1,'title':'Transient prompt','buttons':[]}
  def artwork(actions):
   items,commands=self.render('home',actions,busy,boot_splash=True)
   self.assertEqual((items,commands),([],[]))
   from PIL import Image
   return Image.open(self.path/'screen.ppm').crop((32,98,316,382)).tobytes()
  initial=artwork([{'advance_ms':20}])
  self.assertGreater(len(set(initial)),20)
  loss=[{'advance_ms':20},{'transport_lost':True}]
  self.assertEqual(artwork(loss),initial)
  self.assertNotEqual(artwork(loss+[{'advance_ms':16000}]),initial)
  self.assertEqual(artwork(loss+[{'snapshot':busy}]),initial)

 def test_firmware_waits_for_filament_and_keeps_unload_accessible(self):
  self.data['software']={'connected':True,'release_id':'fw','version':'2.0'}
  sensor='filament_switch_sensor filament_sensor'
  self.data['status'][sensor]={'filament_detected':True}
  actions=['update_details','update_install']
  items,_=self.render('update',actions+['route:filament'])
  self.assertIn('unload',[i['action'] for i in items])
  clear=copy.deepcopy(self.data)
  clear['status'][sensor]['filament_detected']=False
  unloading=copy.deepcopy(clear)
  unloading['filament_activity']={'action':'unload','slot':'E'}
  unknown=copy.deepcopy(self.data)
  del unknown['status'][sensor]
  items,commands=self.render('update',actions+['update_confirm'])
  self.assertIn('route:filament',[i['action'] for i in items])
  self.assertNotIn('update_confirm',[i['action'] for i in items])
  self.assertFalse(commands)
  for data in (unknown,unloading):
   items,commands=self.render('update',actions+['update_confirm'],data)
   self.assertNotIn('route:filament',[i['action'] for i in items])
   self.assertNotIn('update_confirm',[i['action'] for i in items])
   self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_install'))
   self.assertFalse(commands)
   # A sensor becoming unavailable while confirmation is open may not start firmware.
   items,commands=self.render('update',actions+[{'snapshot':data},'update_confirm'],clear)
   self.assertNotIn('route:filament',[i['action'] for i in items])
   self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_confirm'))
   self.assertFalse(commands)
   # The existing notes button re-enables when discovery or unloading finishes.
   items,commands=self.render('update',['update_details',{'snapshot':clear},'update_install'],data)
   self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_confirm'))
   self.assertFalse(commands)
  # A loaded prompt stays a single popup; return and explicitly re-enter the upgrade.
  items,_=self.render('update',actions+[{'snapshot':clear}])
  self.assertIn('route:filament',[i['action'] for i in items])
  self.assertNotIn('update_confirm',[i['action'] for i in items])
  items,_=self.render('update',actions+[{'snapshot':clear},'close']+actions)
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_confirm'))
  items,commands=self.render('update',actions+[{'snapshot':self.data},'update_confirm'],clear)
  self.assertNotIn('route:filament',[i['action'] for i in items])
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_confirm'))
  self.assertFalse(commands)
  self.assertEqual(self.render('update',actions+['update_confirm','route:home'],clear),([],[]))

 def test_firmware_blocks_through_restart_until_terminal_status(self):
  from PIL import Image
  busy=copy.deepcopy(self.data)
  busy.update(firmware_updating=True,software={'stage':'Downloading firmware'},connected=False)
  busy['first_run']['required']=True
  def title(actions):
   self.assertEqual(self.render('home',actions,busy,boot_splash=True),([],[]))
   return Image.open(self.path/'screen.ppm').crop((340,155,788,205)).tobytes()
  initial=title(['route:files'])
  self.assertGreater(len(set(initial)),20)
  self.assertEqual(title([{'transport_lost':True}]),initial)
  restarting=copy.deepcopy(self.data)
  restarting['firmware_status_pending']=True
  self.assertEqual(self.render('home',[{'transport_lost':True},{'advance_ms':16000},
                                       {'snapshot':restarting},'route:home'],busy),([],[]))
  confirming=copy.deepcopy(busy)
  confirming['software']['stage']='Checking firmware'
  self.assertNotEqual(title([{'transport_lost':True},{'snapshot':confirming}]),initial)
  items,_=self.render('home',[{'snapshot':self.data},'route:files'],busy)
  self.assertIn('route:files',[i['action'] for i in items])

 def test_firmware_component_notes_and_restart_confirmation(self):
  self.data['status']['filament_switch_sensor filament_sensor']={'filament_detected':False}
  self.data['software']={'connected':True,'release_id':'fw','version':'2.0',
                         'sections':[{'name':'Overview','text':'Highlights'},
                                     {'name':'Camera','text':'Camera fixes'}]}
  actions=['update_details','update_section:1','update_sections']
  items,commands=self.render('update',actions)
  self.assertIn('update_section:1',[i['action'] for i in items])
  self.assertFalse(commands)
  items,commands=self.render('update',actions+['update_install'])
  self.assertIn('update_confirm',[i['action'] for i in items])
  self.assertFalse(commands)
  changed=copy.deepcopy(self.data)
  changed['status']['motor_control']={'motor_ready':False}
  items,commands=self.render('update',actions+['update_install',{'snapshot':changed},'update_confirm'])
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='update_confirm'))
  self.assertFalse(commands)

 def test_boot_confirmation_does_not_replace_home(self):
  for state in ('pending','confirmed','failed'):
   with self.subTest(state=state):
    data=copy.deepcopy(self.data)
    data['boot_confirmation']={'attempt_id':'update-1','kind':'update','state':state}
    items,commands=self.render('home',data=data)
    self.assertTrue(any(item['action']=='open_files' for item in items))
    self.assertFalse(any(item['action'].startswith('setup_') for item in items))
    self.assertEqual(commands,[])

 def test_all_pages_build_without_issuing_commands(self):
  pages=['home','move','heat','fans','filament','tune','calibration','files','file','mapping','mapping_pick',
         'mesh','cartographer','settings','display','timers','refill','refill_sequence','network','ethernet','wifi','networks',
         'recordings','storage','usb','system','machine','software','creality_bridge','timezone','restart',
         'history','errors','help','language','objects','edit','materials','colors']
  lowercase=copy.deepcopy(self.data)
  lowercase['settings']={name.lower():{key.lower():value for key,value in options.items()}
                         for name,options in self.data['settings'].items()}
  for page in pages:
   with self.subTest(page=page):
    original,commands=self.render(page)
    normalized,lower_commands=self.render(page,data=lowercase)
    self.assertEqual(original,normalized)
    self.assertEqual(commands,lower_commands)
    self.assertTrue(all(c['action']=='files' for c in lower_commands))

 def test_ethernet_views_distinguish_link_address_and_unavailable_status(self):
  states=({}, {'link':False,'address':''}, {'link':True,'address':''},
          {'link':True,'address':'192.0.2.20'}, {'link':True,'address':'192.0.2.21'})
  for page in ('network','ethernet'):
   with self.subTest(page=page):
    captures=[]
    for state in states:
     data=copy.deepcopy(self.data)
     data['platform']['interfaces']={'ethernet':state}
     _,commands=self.render(page,data=data)
     self.assertEqual(commands,[])
     captures.append((self.path/'screen.ppm').read_bytes())
    if page=='network':
     self.assertEqual(captures[0],captures[1])
     self.assertEqual(captures[2],captures[3])
     self.assertEqual(captures[3],captures[4])
     self.assertNotEqual(captures[1],captures[2])
    else:
     self.assertEqual(len(set(captures)),len(states))

 def test_boot_selector_saves_a_new_choice_without_machine_readiness_or_restart(self):
  data=copy.deepcopy(self.data)
  data['status']['motor_control']={'motor_ready':True}
  data['status']['print_stats']['state']='standby'
  data['boot_firmware']={'id':'unlocked','pending':False}
  items,commands=self.render('system',data=data)
  self.assertEqual(commands,[])
  rects={i['action']:i['rect'] for i in items}
  self.assertIn('boot_help',rects)
  x,y,w,h=rects['boot_select:creality']
  self.assertGreaterEqual(min(w,h),52)
  self.assertLess(y,rects['route:machine'][1])
  _,commands=self.render('system',['boot_select:unlocked',{'tap':[x+w//2,y+h//2]}],data=data)
  self.assertEqual(commands,[{'action':'boot_set','id':'creality'}])
  help_items,commands=self.render('system',['boot_help'],data=data)
  self.assertIn('close',[i['action'] for i in help_items])
  self.assertEqual(commands,[])
  for change in ({'pending':True},{'checking':True},{'id':''}):
   blocked=copy.deepcopy(data)
   blocked['boot_firmware'].update(change)
   items,commands=self.render('system',['boot_select:creality'],data=blocked)
   self.assertEqual(commands,[])
   self.assertFalse(any(i['action'].startswith('boot_select:') for i in items))
  for state in ('printing','paused','error'):
   data['status']['print_stats']['state']=state
   data['status']['motor_control']={'motor_ready':False}
   data['status']['configfile']={'save_config_pending':True}
   _,commands=self.render('system',['boot_select:creality'],data=data)
   self.assertEqual(commands,[{'action':'boot_set','id':'creality'}])
  data['connected']=False
  data['status']['webhooks']['state']='shutdown'
  _,commands=self.render('system',['boot_select:creality'],data=data)
  self.assertEqual(commands,[{'action':'boot_set','id':'creality'}])

 def test_boot_firmware_checking_keeps_system_row_layout_stable(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['boot_firmware']={'id':'unlocked','pending':False,'checking':False}
  data['software']={'connected':True,'release_id':'firmware','version':'5.9.0-beta.1',
                    'package_id':'packages','packages':[{'name':'Camera','version':'2.0'}]}
  settled,commands=self.render('system',data=data)
  self.assertEqual(commands,[])
  settled_rects={i['action']:i['rect'] for i in settled}
  with Image.open(self.path/'screen.ppm') as image:
   settled_pixels=image.copy()
  checking=copy.deepcopy(data)
  checking['boot_firmware']['checking']=True
  pending,commands=self.render('system',['boot_select:creality'],data=checking)
  self.assertEqual(commands,[])
  pending_rects={i['action']:i['rect'] for i in pending}
  self.assertFalse(any(name.startswith('boot_select:') for name in pending_rects))
  for action in ('route:update','boot_help','route:machine','route:timezone','route:help','route:restart'):
   self.assertEqual(pending_rects[action],settled_rects[action],action)
  x,y,w,h=settled_rects['boot_help']
  row_x,row_y,row_w,row_h=settled_rects['route:update']
  # Title and help pixels must stay fixed; only the free gap before the
  # disabled segmented selector contains the transient checking text.
  title=(row_x,y,x+w,y+h)
  gap=(x+w,y,row_x+row_w-16-270,y+h)
  with Image.open(self.path/'screen.ppm') as image:
   self.assertEqual(image.crop(title).tobytes(),settled_pixels.crop(title).tobytes())
   self.assertNotEqual(image.crop(gap).tobytes(),settled_pixels.crop(gap).tobytes())
   updates=(row_x,row_y,row_x+row_w,row_y+row_h)
   self.assertEqual(image.crop(updates).tobytes(),settled_pixels.crop(updates).tobytes())
  restored,commands=self.render('system',[{'snapshot':checking},{'snapshot':data}],data=data)
  self.assertEqual(commands,[])
  self.assertEqual({i['action']:i['rect'] for i in restored},settled_rects)
  with Image.open(self.path/'screen.ppm') as image:
   self.assertEqual(image.crop(gap).tobytes(),settled_pixels.crop(gap).tobytes())

 def test_boot_saving_sidebar_clears_on_verified_snapshot(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['boot_firmware']={'id':'unlocked','pending':False}
  def sidebar(actions):
   _,commands=self.render('system',actions,data=data)
   self.assertEqual(commands,[])
   with Image.open(self.path/'screen.ppm') as image:
    return image.crop((0,370,84,480)).tobytes()
  before=sidebar([])
  pending=copy.deepcopy(data)
  pending['boot_firmware']['pending']=True
  saved=copy.deepcopy(data)
  saved['boot_firmware']['id']='creality'
  self.assertNotEqual(before,sidebar([{'snapshot':pending}]))
  self.assertEqual(before,sidebar([{'snapshot':pending},{'snapshot':saved}]))

 def test_webui_choice_sends_selection_only_when_live_status_is_available(self):
  data=copy.deepcopy(self.data)
  data['software_controls']['webui']={'available':True,'id':'fluidd','pending':False}
  items,commands=self.render('software',data=data)
  self.assertTrue(any(item['action']=='webui_help' for item in items))
  self.assertTrue(any(item['action']=='webui_select:mainsail' for item in items))
  self.assertEqual(commands,[])
  ready_screen=hashlib.sha256((self.path/'screen.ppm').read_bytes()).hexdigest()
  from PIL import Image
  with Image.open(self.path/'screen.ppm') as picture:
   ready_sidebar=picture.crop((0,370,84,480)).tobytes()
  _,commands=self.render('software',actions=['webui_select:mainsail'],data=data)
  self.assertTrue(any(command.get('action')=='webui_set' and command.get('id')=='mainsail'
                      for command in commands))
  target=next(item['rect'] for item in items if item['action']=='webui_select:mainsail')
  _,commands=self.render('software',actions=[{'tap':[target[0]+target[2]//2,
                                                  target[1]+target[3]//2]}],data=data)
  self.assertTrue(any(command.get('action')=='webui_set' and command.get('id')=='mainsail'
                      for command in commands))
  data['software_controls']['webui']['pending']=True
  data['software_controls']['webui']['id']='mainsail'
  items,_=self.render('software',data=data)
  self.assertFalse(any(item['action'].startswith('webui_select:') for item in items))
  self.assertNotEqual(hashlib.sha256((self.path/'screen.ppm').read_bytes()).hexdigest(),ready_screen)
  with Image.open(self.path/'screen.ppm') as picture:
   self.assertNotEqual(picture.crop((0,370,84,480)).tobytes(),ready_sidebar)

 def test_switchers_show_the_tapped_choice_until_verification(self):
  for page,prefix,command,key,previous,selected in (
      ('system','boot_select','boot_set','boot_firmware','unlocked','creality'),
      ('software','webui_select','webui_set','software_controls.webui','fluidd','mainsail')):
   with self.subTest(page=page):
    data=copy.deepcopy(self.data)
    data['boot_firmware']={'id':'unlocked','pending':False}
    data['software_controls']['webui']={'available':True,'id':'fluidd','pending':False}
    def state(snapshot):
     return snapshot['boot_firmware'] if key=='boot_firmware' else snapshot['software_controls']['webui']
    ready,_=self.render(page,data=data)
    rects={item['action']:item['rect'] for item in ready}
    from PIL import Image
    first=rects[f'{prefix}:{previous}']
    second=rects[f'{prefix}:{selected}']
    region=(min(first[0],second[0]),first[1],max(first[0],second[0])+first[2],first[1]+first[3])
    def selector_image():
     with Image.open(self.path/'screen.ppm') as image:
      return image.crop(region).tobytes()
    def tap(choice):
     x,y,w,h=rects[f'{prefix}:{choice}']
     return {'tap':[x+w//2,y+h//2]}
    actions=[tap(selected),tap(previous)]
    items,commands=self.render(page,actions,data=data)
    self.assertEqual(commands,[{'action':command,'id':selected}])
    self.assertFalse(any(item['action'].startswith(prefix+':') for item in items))
    optimistic=selector_image()
    for choice in (previous,selected):
     pending=copy.deepcopy(data)
     state(pending).update(id=choice,pending=True)
     self.render(page,data=pending)
     self.assertEqual(selector_image()==optimistic,choice==selected)
    for choice in (previous,selected):
     resolved=copy.deepcopy(data)
     state(resolved)['id']=choice
     self.render(page,data=resolved)
     expected=selector_image()
     items,commands=self.render(page,actions+[{'snapshot':resolved}],data=data)
     self.assertEqual(commands,[{'action':command,'id':selected}])
     self.assertIn(f'{prefix}:{previous}',[item['action'] for item in items])
     self.assertEqual(selector_image(),expected)

 def test_software_control_update_redraws_selected_webui(self):
  data=copy.deepcopy(self.data)
  data['software_controls']['webui']={'available':True,'id':'mainsail','pending':False}
  self.render('software',data=data)
  mainsail=hashlib.sha256((self.path/'screen.ppm').read_bytes()).hexdigest()
  changed=copy.deepcopy(data)
  changed['software_controls']['webui']['id']='fluidd'
  self.render('software',actions=[{'snapshot':changed}],data=data)
  self.assertNotEqual(hashlib.sha256((self.path/'screen.ppm').read_bytes()).hexdigest(),mainsail)

 def test_ssh_switch_sends_live_service_change_below_webui(self):
  data=copy.deepcopy(self.data)
  data['software_controls']['ssh']={'available':True,'running':False,
                                    'enabled':False,'pending':False}
  items,commands=self.render('software',data=data)
  self.assertTrue(any(item['action']=='ssh_toggle' for item in items))
  self.assertTrue(any(item['action']=='ssh_help' for item in items))
  _,commands=self.render('software',actions=['ssh_help'],data=data)
  self.assertEqual(commands,[])
  _,commands=self.render('software',actions=['ssh_toggle'],data=data)
  self.assertIn({'action':'ssh_set','enabled':True},commands)
  target=next(item['rect'] for item in items if item['action']=='ssh_toggle')
  _,commands=self.render('software',actions=[{'tap':[target[0]+target[2]//2,
                                                  target[1]+target[3]//2]}],data=data)
  self.assertIn({'action':'ssh_set','enabled':True},commands)
  data['software_controls']['ssh']['running']=True
  data['software_controls']['ssh']['enabled']=True
  _,commands=self.render('software',actions=['ssh_toggle'],data=data)
  self.assertIn({'action':'ssh_set','enabled':False},commands)
  data['software_controls']['ssh']['enabled']=False
  _,commands=self.render('software',actions=['ssh_toggle'],data=data)
  self.assertIn({'action':'ssh_set','enabled':False},commands)
  data['software_controls']['ssh']['pending']=True
  items,_=self.render('software',data=data)
  self.assertFalse(any(item['action']=='ssh_toggle' for item in items))

 def test_print_watch_toggles_use_feature_actions(self):
  data=copy.deepcopy(self.data)
  data['software_controls']['bed_debris']={'available':True,'enabled':False,'pending':False}
  data['software_controls']['failed_print']={'available':False,'enabled':False,'pending':False}
  settings,_=self.render('software',data=data)
  self.assertTrue(any(item['action']=='route:print_watch' for item in settings))
  self.assertFalse(any(item['action']=='bed_debris_toggle' for item in settings))
  items,_=self.render('print_watch',data=data)
  self.assertTrue(any(item['action']=='bed_debris_toggle' for item in items))
  self.assertFalse(any(item['action']=='failed_print_toggle' for item in items))
  self.assertTrue(any(item['action']=='failed_print_help' for item in items))
  _,commands=self.render('print_watch',actions=['bed_debris_toggle'],data=data)
  self.assertIn({'action':'print_watch_set','feature':'bed_debris','enabled':True},commands)
  data['software_controls']['bed_debris']['pending']=True
  items,_=self.render('print_watch',data=data)
  self.assertFalse(any(item['action']=='bed_debris_toggle' for item in items))
  data['software_controls']['failed_print']['available']=True
  items,_=self.render('print_watch',data=data)
  self.assertTrue(any(item['action']=='failed_print_toggle' for item in items))
  _,commands=self.render('print_watch',actions=['failed_print_toggle'],data=data)
  self.assertIn({'action':'print_watch_set','feature':'failed_print','enabled':True},commands)
  data['software_controls']['failed_print']['pending']=True
  items,_=self.render('print_watch',data=data)
  self.assertFalse(any(item['action']=='failed_print_toggle' for item in items))

 def test_no_extrusion_uses_print_watch_toggle(self):
  data=copy.deepcopy(self.data)
  feature={'available':True,'enabled':False,'pending':False}
  data['software_controls']['no_extrusion']=feature
  items,commands=self.render('print_watch',actions=['no_extrusion_toggle'],data=data)
  self.assertTrue(any(item['action']=='no_extrusion_toggle' for item in items))
  self.assertIn({'action':'print_watch_set','feature':'no_extrusion','enabled':True},commands)
  feature['enabled']=True
  _,commands=self.render('print_watch',actions=['no_extrusion_toggle'],data=data)
  self.assertIn({'action':'print_watch_set','feature':'no_extrusion','enabled':False},commands)
  feature['available']=False
  items,_=self.render('print_watch',data=data)
  self.assertFalse(any(item['action']=='no_extrusion_toggle' for item in items))

 def test_detection_help_is_available_when_detection_is_unavailable(self):
  items,commands=self.render('print_watch')
  self.assertEqual(commands,[])
  self.assertTrue(any(item['action']=='foreign_object_help' for item in items))
  self.assertTrue(any(item['action']=='failed_print_help' for item in items))
  self.assertFalse(any(item['action']=='failed_print_toggle' for item in items))
  self.assertTrue(any(item['action']=='no_extrusion_help' for item in items))
  for action in ('foreign_object_help','failed_print_help','no_extrusion_help'):
   modal,commands=self.render('print_watch',actions=[action])
   self.assertIn('close',[item['action'] for item in modal])
   self.assertEqual(commands,[])

 def test_creality_bridge_submenu_toggles_from_live_status(self):
  data=copy.deepcopy(self.data)
  data['software_controls']['bridge']={'available':True,'running':False,
                                       'enabled':False,'pending':False}
  items,commands=self.render('software',data=data)
  self.assertTrue(any(item['action']=='route:creality_bridge' for item in items))
  self.assertEqual(commands,[])
  detail,commands=self.render('creality_bridge',data=data)
  self.assertTrue(any(item['action']=='bridge_toggle' for item in detail))
  self.assertEqual(commands,[])
  _,commands=self.render('creality_bridge',actions=['bridge_toggle'],data=data)
  self.assertTrue(any(command.get('action')=='bridge_set' and command.get('enabled') is True
                      for command in commands))
  _,commands=self.render('creality_bridge',actions=[{'tap':[720,129]}],data=data)
  self.assertTrue(any(command.get('action')=='bridge_set' and command.get('enabled') is True
                      for command in commands))
  data['software_controls']['bridge']['available']=False
  detail,_=self.render('creality_bridge',data=data)
  self.assertFalse(any(item['action']=='bridge_toggle' for item in detail))

 def test_bridge_registration_actions(self):
  data=copy.deepcopy(self.data)
  registration={'registered':False,'key_status':'available'}
  bridge={'available':True,'enabled':False,'running':False,'pending':False,
          'print_enabled':True,'cloud_enabled':False,'registration':registration}
  data['software_controls']['bridge']=bridge
  def screen(*actions):
   return self.render('creality_bridge',list(actions),data)
  register={'tap':[520,411]}
  for enabled,running in ((False,False),(True,False),(False,True)):
   bridge.update(enabled=enabled,running=running)
   items,commands=screen(register,'bridge_register','bridge_delete')
   self.assertEqual(commands,[])
   self.assertEqual({i['action'] for i in items if i['action'].startswith('bridge_')},
                    {'bridge_toggle','bridge_help'})
  bridge.update(enabled=True,running=True)
  items,_=screen()
  for action in ('bridge_help','bridge_print_help','bridge_registration_help'):
   x,y,w,h=next(i['rect'] for i in items if i['action']==action)
   dialog,commands=screen({'tap':[x+w//2,y+h//2]})
   self.assertEqual(commands,[])
   self.assertTrue(any(i['action']=='close' for i in dialog))
  _,commands=screen(register)
  self.assertEqual(commands,[{'action':'bridge_register'}])
  for status in ('missing','multiple','unavailable'):
   registration['key_status']=status
   self.assertEqual(screen(register)[1],[{'action':'bridge_register'}])
  registration['registered']=True
  items,commands=screen(register)
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='confirmed' for i in items))
  self.assertEqual(screen(register,'close')[1],[])
  self.assertEqual(screen(register,'confirmed')[1],[{'action':'bridge_delete','confirm':True}])
  bridge.update(enabled=False,running=False)
  items,commands=screen('bridge_delete','confirmed')
  self.assertEqual(commands,[])
  self.assertFalse(any(i['action']=='bridge_delete' for i in items))
  bridge.update(enabled=True,running=True)
  for pending in (bridge,registration):
   pending['pending']=True
   items,commands=screen(register,{'tap':[725,129]})
   self.assertEqual(commands,[])
   self.assertFalse(any(i['action'] in ('bridge_toggle','bridge_delete','bridge_register') for i in items))
   pending['pending']=False
  registration.clear()
  self.assertEqual(screen(register)[1],[])

 def test_bridge_missing_key_notice(self):
  bridge=self.service.software_controls['bridge']
  bridge.update(available=True,enabled=True,running=True,print_enabled=True,cloud_enabled=False,
                registration={'registered':False,'key_status':'missing'})
  self.service.bridge._exchange=mock.Mock(return_value={
      'print_enabled':True,'cloud_enabled':False,'error':'registration_failed',
      'registration':{'registered':False,'key_status':'missing'}})
  self.data['software_controls']['bridge']=copy.deepcopy(bridge)
  self.service.change_bridge_controls('bridge_register',None,False)
  changed=self.service.snapshot()
  changed['first_run']['required']=False
  actions=['bridge_register',{'snapshot':changed}]
  items,commands=self.render('creality_bridge',actions)
  self.assertEqual(commands,[{'action':'bridge_register'}])
  notice=next(i for i in items if i['action'].startswith('notice_ack:'))
  x,y,w,h=notice['rect']
  items,commands=self.render('creality_bridge',actions+[{'tap':[x+w//2,y+h//2]}])
  self.assertFalse(any(i['action'].startswith('notice_ack:') for i in items))
  self.assertEqual(commands[-1],{'action':'ack','id':changed['notices'][0]['id']})

 def test_bridge_independent_switches(self):
  data=copy.deepcopy(self.data)
  bridge={'available':True,'running':True,'enabled':True,'print_enabled':True,
          'cloud_enabled':False,'registration':{'registered':False,'key_status':'available'}}
  data['software_controls']['bridge']=bridge
  def tap(x,y):
   return self.render('creality_bridge',[{'tap':[x,y]}],data)
  self.assertEqual(tap(722,223)[1],[{'action':'bridge_print_set','enabled':False}])
  items,commands=tap(720,317)
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='close' for i in items))
  bridge['registration']['registered']=True
  self.assertEqual(tap(720,317)[1],[{'action':'bridge_cloud_set','enabled':True}])
  bridge['cloud_enabled']=True
  self.assertEqual(tap(720,317)[1],[{'action':'bridge_cloud_set','enabled':False}])
  for y in (223,317):
   items,commands=tap(261,y)
   self.assertEqual(commands,[])
   self.assertTrue(any(i['action']=='close' for i in items))
  bridge.update(enabled=False,running=False)
  items,commands=tap(720,317)
  self.assertEqual(commands,[])
  self.assertFalse(any(i['action'] in ('bridge_print_toggle','bridge_cloud_toggle','bridge_delete') for i in items))

 def test_network_badges_track_each_connection_independently(self):
  data=copy.deepcopy(self.data)
  data['platform']['interfaces']={'ethernet':{'link':True,'address':'192.0.2.20'}}
  data['wifi'].update(ssid='Demo network',wpa_state='COMPLETED')
  items,commands=self.render('network',data=data)
  both=(self.path/'screen.ppm').read_bytes()
  data['wifi']['wpa_state']='SCANNING'
  changed,disconnected_commands=self.render('network',data=data)
  self.assertEqual(changed,items)
  self.assertEqual(commands,[])
  self.assertEqual(disconnected_commands,[])
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),both)
  data['wifi']['wpa_state']='COMPLETED'
  self.render('network',data=data)
  self.assertEqual((self.path/'screen.ppm').read_bytes(),both)

 def test_wifi_network_signal_icons_use_levels_without_changing_tap_targets(self):
  data=copy.deepcopy(self.data)
  data['wifi']['networks']=[['Demo network',-45,True]]
  items,commands=self.render('networks',data=data)
  strong=(self.path/'screen.ppm').read_bytes()
  data['wifi']['networks'][0][1]=-49
  same_level,_=self.render('networks',data=data)
  self.assertEqual((self.path/'screen.ppm').read_bytes(),strong)
  self.assertEqual(same_level,items)
  data['wifi']['networks'][0][1]=-85
  weak,_=self.render('networks',data=data)
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),strong)
  self.assertEqual(weak,items)
  self.assertEqual(commands,[])

 def test_machine_information_uses_factory_identity_and_ignores_diagnostics(self):
  data=copy.deepcopy(self.data)
  data['platform'].update(model='K2 Plus',serial='ABCDEF12345678')
  def screen():
   _,commands=self.render('machine',[],data)
   self.assertEqual(commands,[])
   return (self.path/'screen.ppm').read_bytes()
  original=screen()
  data['model']='Configured nickname'
  data['status']['webhooks']={'state':'ready'}
  data['status']['motor_control']={'motor_ready':True}
  data['platform']['interfaces']={'ethernet':{'link':True,'address':'192.0.2.20'}}
  data['wifi']['ip_address']='192.0.2.21'
  self.assertEqual(screen(),original)
  for key in ('model','serial'):
   value=data['platform'].pop(key)
   self.assertNotEqual(screen(),original)
   data['platform'][key]=value

 def test_idle_home_has_history_shortcut_and_right_column_cfs(self):
  items,_=self.render()
  self.assert_rect(items,'route:history',[517,19,56,56])
  self.assert_rect(items,'home_filament_strip',[591,289,190,80])
  self.assert_rect(items,'open_files',[103,391,470,70])
  self.assert_rect(items,'home_fans',[691,391,90,70])
  self.assert_rect(items,'{"action":"light"}',[591,391,90,70])

 def test_idle_home_hides_print_messages_during_filament_unload(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['filament_activity']={'action':'unload','slot':'D'}
  data['print_stage']=''
  self.render(data=data)
  with Image.open(self.path/'screen.ppm') as screen: idle=screen.tobytes()
  data['print_stage']='Heaters are off'
  self.render(data=data)
  with Image.open(self.path/'screen.ppm') as screen: self.assertEqual(screen.tobytes(),idle)

 def test_home_history_shortcut_opens_status_log_without_printer_commands(self):
  self.data['events']=[{'id':1,'title':'Heaters are off','time':1700000000,'fault':False}]
  items,commands=self.render(actions=[{'tap':[545,47]}])
  self.assert_rect(items,'route:history',[103,16,337,64])
  self.assertIn('route:errors',{i['action'] for i in items})
  self.assertEqual(commands,[])

 def test_print_status_overflow_scrolls_only_while_held(self):
  from PIL import Image
  self.data['status']['print_stats']['state']='printing'
  self.data['print_stage']='Printing enclosure_front_panel_revision_12_textured_plate_0.20mm_PLA.gcode'
  def status_image(actions):
   items,commands=self.render(actions=actions)
   self.assertEqual(commands,[])
   self.assert_rect(items,'route:history',[103,289,470,80])
   with Image.open(self.path/'screen.ppm') as screen:
    return screen.crop((103,289,521,369))
  idle=status_image([])
  self.assertEqual(status_image([{'advance_ms':1800}]).tobytes(),idle.tobytes())
  hold=[{'queue_touch':[300,329,True]},{'advance_ms':700},{'advance_ms':1200}]
  self.assertNotEqual(status_image(hold).tobytes(),idle.tobytes())
  self.assertEqual(status_image(hold+[{'queue_touch':[300,329,False]}]).tobytes(),idle.tobytes())
  items,_=self.render(actions=[{'tap':[300,329]}])
  self.assertIn('route:errors',{i['action'] for i in items})

 def test_print_messages_remain_visible_and_clear_when_returning_to_idle(self):
  from PIL import Image
  for state in ('printing','paused'):
   with self.subTest(state=state):
    data=copy.deepcopy(self.data)
    data['status']['print_stats']['state']=state
    data['print_stage']='Heating the nozzle'
    items,_=self.render(data=data)
    self.assert_rect(items,'route:history',[103,289,470,80])
    with Image.open(self.path/'screen.ppm') as screen: before=screen.crop((103,289,521,369)).tobytes()
    updated=copy.deepcopy(data);updated['print_stage']='Heaters are off'
    self.render(actions=[{'snapshot':updated}],data=data)
    with Image.open(self.path/'screen.ppm') as screen: self.assertNotEqual(screen.crop((103,289,521,369)).tobytes(),before)
    idle=copy.deepcopy(updated);idle['status']['print_stats']['state']='standby'
    items,_=self.render(actions=[{'snapshot':idle}],data=data)
    self.assert_rect(items,'route:history',[517,19,56,56])
    with Image.open(self.path/'screen.ppm') as screen: returned=screen.tobytes()
    idle['print_stage']=''
    self.render(data=idle)
    with Image.open(self.path/'screen.ppm') as screen: self.assertEqual(screen.tobytes(),returned)

 def test_home_follows_job_state_independently_of_unread_faults(self):
  printing=copy.deepcopy(self.data)
  printing['status']['print_stats'].update(state='printing',print_duration=1800)
  printing['status']['virtual_sdcard']={'progress':0.57}
  for state in ('printing','paused','error','cancelled','complete','standby'):
   for fault in (False,True):
    with self.subTest(state=state,fault=fault):
     data=copy.deepcopy(printing)
     data['status']['print_stats']['state']=state
     if fault:
      data['notices']=[{'id':41,'title':'Printer error','detail':'Test fault','fault':True}]
     items,_=self.render(data=printing,actions=[{'snapshot':data}])
     actions={item['action'] for item in items}
     self.assertEqual('route:errors' in actions,fault)
     if state in ('printing','paused'):
      self.assertIn('cancel_print',actions)
      self.assertIn('{"action":"resume"}' if state=='paused' else '{"action":"pause"}',actions)
     else:
      self.assertIn('open_files',actions)
      self.assertNotIn('cancel_print',actions)
      self.assert_rect(items,'route:history',[517,19,56,56])

 def test_pending_start_cancel_requires_exact_selected_file(self):
  import action_policy
  data=copy.deepcopy(self.data)
  path='folder/part.gcode'
  data['platform']['starting_file']=path
  data['status']['print_stats'].update(state='standby',filename=path)
  data['status']['virtual_sdcard']={'file_path':None,'is_active':False}
  data['availability']=action_policy.availability(data['status'],True,[],starting_file=path)
  items,commands=self.render('home',['cancel_print','confirmed'],data)
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='cancel_print'))
  self.assertEqual(commands,[])
  wrong=copy.deepcopy(data)
  wrong['status']['virtual_sdcard']['file_path']='/gcodes/other/part.gcode'
  wrong['availability']=action_policy.availability(wrong['status'],True,[],starting_file=path)
  items,commands=self.render('home',['cancel_print','confirmed'],wrong)
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='cancel_print'))
  self.assertEqual(commands,[])
  selected=copy.deepcopy(data)
  selected['status']['virtual_sdcard']['file_path']='/gcodes/'+path
  selected['availability']=action_policy.availability(selected['status'],True,[],starting_file=path)
  items,commands=self.render('home',[{'snapshot':selected},'cancel_print','confirmed'],data)
  self.assertEqual(commands,[{'action':'cancel','confirm':True}])

 def test_new_start_after_failure_matches_a_fresh_start(self):
  data=copy.deepcopy(self.data)
  data['platform']['starting_file']='next.gcode'
  self.render(data=data)
  expected=(self.path/'screen.ppm').read_bytes()
  data['status']['print_stats']['state']='error'
  data['status']['virtual_sdcard']={'progress':0.57}
  self.render(data=data)
  self.assertTrue((self.path/'screen.ppm').read_bytes()==expected)

 def test_home_projects_remaining_time_from_file_progress(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['print_stats'].update(state='printing',print_duration=1800)
  data['status']['virtual_sdcard']={'progress':0}
  data['platform']['estimated_time']=3600
  region=(117,247,345,274)
  self.render(data=data)
  slicer_30_minutes=Image.open(self.path/'screen.ppm').crop(region)
  self.assertGreater(len(slicer_30_minutes.getcolors()),1)

  updated=copy.deepcopy(data)
  updated['status']['virtual_sdcard']['progress']=0.5
  updated['platform']['estimated_time']=1200
  self.render(actions=[{'snapshot':updated}],data=data)
  self.assertEqual(Image.open(self.path/'screen.ppm').crop(region).tobytes(),
                   slicer_30_minutes.tobytes())

 def test_home_shows_single_line_at_full_progress_without_remaining_time(self):
  from PIL import Image, ImageChops
  data=copy.deepcopy(self.data)
  data['status']['print_stats'].update(state='printing',print_duration=1800)
  data['status']['virtual_sdcard']={'progress':0.9}
  data['platform']['estimated_time']=3180
  full=copy.deepcopy(data)
  full['status']['virtual_sdcard']['progress']=1
  self.render(actions=[{'snapshot':full}],data=data)
  screen=Image.open(self.path/'screen.ppm').convert('RGB')
  self.assertEqual(len(screen.crop((117,247,345,274)).getcolors()),1)
  percent=screen.crop((103,416,163,459))
  background=Image.new('RGB',percent.size,percent.getpixel((0,0)))
  bounds=ImageChops.difference(percent,background).getbbox()
  self.assertIsNotNone(bounds)
  self.assertGreater(bounds[2],46)
  self.assertLessEqual(bounds[3],25)

 def test_home_fans_is_disabled_until_printer_ready(self):
  ready,_=self.render()
  self.assertTrue(next(i['enabled'] for i in ready if i['action']=='home_fans'))
  for connected,state in ((False,'ready'),(True,'startup'),(True,'shutdown')):
   with self.subTest(connected=connected,state=state):
    data=copy.deepcopy(self.data)
    data['connected']=connected
    data['status']['webhooks']['state']=state
    items,commands=self.render(data=data)
    self.assertFalse(next(i['enabled'] for i in items if i['action']=='home_fans'))
    self.assertEqual(commands,[])

 def test_bed_block_disables_home_printer_controls_but_keeps_settings(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['bed_inspection']={'blocked':True,'reason':'Bed debris detected'}
  data['availability']=action_policy.availability(data['status'],True,[])
  items,_=self.render('home',actions=['route:home'],data=data)
  for action in ('open_files','home_filament_strip','home_fans','{"action":"light"}',
                 'temperature:extruder','temperature:heater_bed','temperature:chamber'):
   self.assertFalse(next(i['enabled'] for i in items if i['action']==action),action)
  for action in ('route:home','route:settings','route:bed_debris'):
   self.assertTrue(next(i['enabled'] for i in items if i['action']==action),action)
  settings,_=self.render('hardware',actions=['route:hardware'],data=data)
  self.assertFalse(next(i['enabled'] for i in settings if i['action']=='route:refill'))
  self.assertTrue(next(i['enabled'] for i in settings if i['action']=='route:software'))

 def test_klipper_loss_disables_printer_navigation_light_and_timelapse(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  self.render('home',data=self.data)
  from PIL import Image
  with Image.open(self.path/'screen.ppm') as picture:
   ready_light=picture.crop((590,390,682,463)).tobytes()
   ready_cfs=picture.getpixel((665,329))
  items,commands=self.render('home',actions=[{'snapshot':lost},'route:move',
      {'tap':[42,165]}, {'tap':[635,325]}, 'home_filament_strip',
      {'tap':[635,425]}, '{"action":"light"}'],data=self.data)
  self.assertEqual(commands,[])
  self.assertFalse(any(item['action']=='route:heat' for item in items))
  self.assertTrue(any(item['action']=='route:printer_status' for item in items))
  with Image.open(self.path/'screen.ppm') as picture:
   self.assertNotEqual(picture.crop((590,390,682,463)).tobytes(),ready_light)
   self.assertNotEqual(picture.getpixel((665,329)),ready_cfs)
  _,commands=self.render('timelapse',actions=['toggle_timelapse','route:recordings'],data=lost)
  self.assertEqual(commands,[])
  lost['status']['print_stats']['state']='printing'
  items,commands=self.render('home',actions=['cancel_print','{"action":"pause"}'],data=lost)
  self.assertEqual(commands,[])
  self.assertFalse(any(item['action']=='confirmed' for item in items))

 def test_local_service_controls_work_during_klipper_loss(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  lost['software_controls']['webui']={'available':True,'id':'fluidd','pending':False}
  lost['software_controls']['ssh']={'available':True,'running':False,
                                    'enabled':False,'pending':False}
  lost['software_controls']['bridge']={'available':True,'running':False,
                                       'enabled':False,'pending':False}
  _,commands=self.render('software',actions=['webui_select:mainsail','ssh_toggle'],data=lost)
  self.assertIn({'action':'webui_set','id':'mainsail'},commands)
  self.assertIn({'action':'ssh_set','enabled':True},commands)
  _,commands=self.render('creality_bridge',actions=['bridge_toggle'],data=lost)
  self.assertIn({'action':'bridge_set','enabled':True},commands)
  _,commands=self.render('wifi',actions=['scan_wifi'],data=lost)
  self.assertIn({'action':'wifi_scan'},commands)

 def test_cfs_shortcut_is_tappable_across_its_height(self):
  for point in ([600,300],[650,325],[700,325],[772,350],[750,360]):
   with self.subTest(point=point):
    items,commands=self.render(actions=[{'tap':point}])
    self.assertTrue(any(item['action']=='edit_slot' for item in items))
    self.assertEqual(commands,[])

 def test_filament_slots_and_footer_use_current_native_geometry(self):
  items,_=self.render('filament')
  expected={'slot:A':[103,88,123,240],'slot:D':[502,88,123,240],
            'slot:E':[651,88,126,240],'edit_slot':[147,398,110,68],
            'load':[269,398,190,68],'unload':[471,398,190,68],
            'route:refill':[673,398,64,68]}
  for action,rect in expected.items():self.assert_rect(items,action,rect)

 def test_rfid_refresh_is_a_separate_per_slot_touch_target(self):
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs']['rfid_supported']=True
  import action_policy
  sensor='filament_switch_sensor filament_sensor'
  data['status'][sensor]={'filament_detected':True}
  data['availability']=action_policy.availability(data['status'],True,[])
  items,_=self.render('filament',data=data)
  scans={item['action']:item['enabled'] for item in items if item['action'].startswith('rfid_refresh:')}
  self.assertIn('rfid_refresh:C',scans)
  self.assertFalse(any(scans.values()))
  data['status'][sensor]['filament_detected']=False
  data['availability']=action_policy.availability(data['status'],True,[])
  next(slot for slot in data['slots'] if slot['slot']=='D')['rfid_identified']=True
  items,_=self.render('filament',data=data)
  controls={item['action']:item for item in items}
  self.assertNotIn('rfid_refresh:D',controls)
  self.assertNotIn('rfid_refresh:E',controls)
  x,y,w,h=controls['rfid_refresh:C']['rect']
  self.assertGreaterEqual(min(w,h),52)
  _,commands=self.render('filament',[{'tap':[x+w//2,y+h//2]}],data)
  self.assertEqual([(cmd['action'],cmd['slot']) for cmd in commands],[('rfid_refresh','C')])
  items,commands=self.render('filament',['slot:D','rfid_details'],data)
  actions={item['action'] for item in items}
  self.assertIn('cancel_edit',actions)
  self.assertFalse({'route:materials','route:colors','save_slot','reset_spool'} & actions)
  self.assertEqual(commands,[])

 def test_spool_editability_follows_authoritative_availability(self):
  import action_policy
  for fitted in (False,True):
   for state, locked, editable, expected in (
     ('standby',[],[],True), ('printing',['D'],[],False),
     ('printing',['E'],[],False), ('paused',['D'],[],True),
     ('paused',['E'],[],False), ('preparing',[],[],False)):
    with self.subTest(fitted=fitted,state=state,locked=locked):
     data=copy.deepcopy(self.data)
     data['status']['k2_cfs'].update(fitted=fitted,print_locked_slots=locked,paused_profile_editable_slots=editable)
     data['cfs_units']=1 if fitted else 0
     spool=next(slot for slot in data['slots'] if slot['slot']=='E')
     spool.update(loaded=False,type='PLA',name='Hyper PLA',color='#9E007E',nozzle_temp=215,rfid_identified=True)
     data['status']['print_stats']['state']='standby' if state=='preparing' else state
     data['status']['virtual_sdcard']={'is_active':state=='preparing'}
     data['availability']=action_policy.availability(data['status'],True,[])
     selection=['slot:E'] if fitted else []
     items,_=self.render('filament',selection,data)
     target='edit_slot' if expected else 'rfid_details'
     x,y,w,h=next(item['rect'] for item in items if item['action']==target)
     items,commands=self.render('filament',selection+[{'tap':[x+w//2,y+h//2]}],data)
     actions={item['action'] for item in items}
     self.assertIn('cancel_edit',actions)
     self.assertEqual('save_slot' in actions,expected)
     self.assertEqual('route:colors' in actions,expected)
     self.assertEqual(commands,[])
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='paused'
  data['status']['k2_cfs'].update(print_locked_slots=['D'],paused_profile_editable_slots=['D'])
  data['availability']=action_policy.availability(data['status'],True,[])
  items,_=self.render('filament',['slot:D','edit_slot'],data)
  actions={item['action'] for item in items}
  self.assertIn('save_slot',actions)
  self.assertNotIn('reset_spool',actions)
  printing=copy.deepcopy(data)
  printing['status']['print_stats']['state']='printing'
  printing['availability']=action_policy.availability(printing['status'],True,[])
  items,commands=self.render('filament',['slot:D','edit_slot',{'snapshot':printing},'save_slot','route:colors'],data)
  actions={item['action'] for item in items}
  self.assertIn('cancel_edit',actions)
  self.assertFalse({'save_slot','route:colors','route:materials','draft_temperature'} & actions)
  self.assertEqual(commands,[])

 def test_consumed_refill_source_uses_replacement_material_swatch(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['slots']=[{'slot':'1B','loaded':False},
                 {'slot':'1D','loaded':True,'type':'PLA','color':'C12E1F'}]
  data['refill']=[['1B','1D']]
  self.render('refill_sequence',data=data)
  with Image.open(self.path/'screen.ppm') as picture:
   # The outgoing slot has no display profile, but the matching red spool
   # still owns the sequence's color (not the default gray swatch).
   self.assertGreater(dict((pixel,count) for count,pixel in
                            picture.convert('RGB').getcolors(1<<24)).get((193,46,31),0),100)

 def test_refilled_runout_slot_editor_keeps_native_profile_revision(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='printing'
  data['status']['k2_cfs'].update(print_locked_slots=['D','C'],
    runout_profile_editable_slots=['D'],change_pending=True,
    filament_activity={'action':'load','slot':'C'})
  slot=next(s for s in data['slots'] if s['slot']=='D')
  slot.update(loaded=True,type='',name='',color='',rfid_identified=False,
              runout_profile_revision='refill-rev',runout_profile_topology='top')
  data['availability']=action_policy.availability(data['status'],True,[])
  items,_=self.render('filament',['slot:D','edit_slot'],data)
  actions={item['action'] for item in items}
  self.assertIn('save_slot',actions)
  self.assertNotIn('reset_spool',actions)
  _,commands=self.render('filament',['slot:D','edit_slot','save_slot'],data)
  self.assertEqual([cmd['action'] for cmd in commands],['slot_save'])
  self.assertEqual(commands[0]['slot'],'D')
  self.assertEqual(commands[0]['record']['runout_profile_revision'],'refill-rev')
  self.assertEqual(commands[0]['record']['runout_profile_topology'],'top')
  changed=copy.deepcopy(data)
  changed['status']['k2_cfs']['runout_profile_editable_slots']=[]
  changed['availability']=action_policy.availability(changed['status'],True,[])
  items,commands=self.render('filament',['slot:D','edit_slot',{'snapshot':changed},'save_slot'],data)
  self.assertNotIn('save_slot',{item['action'] for item in items})
  self.assertEqual(commands,[])

 def test_actual_tab_touch_does_not_issue_commands_or_create_stray_controls(self):
  items,commands=self.render('move',[{'tap':[490,48]}])
  self.assertEqual(commands,[])
  self.assertTrue(any(item['action']=='edit_slot' for item in items))
  self.assertFalse(any(item['action'].startswith('jog:') for item in items))

 def test_subpage_buttons_have_touch_sized_targets(self):
  for page in ('move','heat','fans','filament','tune','calibration','files','file','mapping',
               'mapping_pick','settings','display','timers','refill','network','wifi',
               'storage','system','timezone','edit','materials','colors'):
   items,_=self.render(page)
   for item in items:
    with self.subTest(page=page,action=item['action']):
     self.assertGreaterEqual(min(item['rect'][2:]),52)

 def test_section_roots_use_sidebar_and_taller_tabs(self):
  for page in ('move','heat','fans','filament','tune','calibration','files','settings','network','storage','software','hardware','system'):
   items,_=self.render(page)
   with self.subTest(page=page):
    self.assertFalse(any(i['action']=='back' for i in items))
    if page!='files':
     tabs=[i for i in items if i['action'].startswith('route:') and i['rect'][0]>=103 and i['rect'][1]==16]
     self.assertEqual(len(tabs),6)
     for item in tabs:self.assertEqual(item['rect'][3],64)

 def test_subpage_back_returns_to_previous_tab(self):
  for root,page in (('network','wifi'),('settings','display'),('files','file')):
   items,_=self.render(root,['route:'+page])
   self.assertTrue(any(i['action']=='back' for i in items))
   items,commands=self.render(root,['route:'+page,'back'])
   self.assertFalse(any(i['action']=='back' for i in items))
   self.assertTrue(all(c['action']=='files' for c in commands))

 def test_settings_sidebar_falls_back_when_remembered_hardware_tab_is_blocked(self):
  import action_policy
  idle=copy.deepcopy(self.data)
  enter_hardware=['route:hardware','route:home']
  sidebar_tap={'tap':[41,329]}
  def sidebar(items):
   return next(i for i in items if i['rect'][0]<84 and i['rect'][1]==295)
  for state in ('printing','paused'):
   with self.subTest(state=state):
    active=copy.deepcopy(idle)
    active['status']['print_stats']['state']=state
    active['status']['virtual_sdcard']={'is_active':state=='printing'}
    active['availability']=action_policy.availability(active['status'],True,())
    steps=enter_hardware+[{'snapshot':active}]
    items,_=self.render('home',steps,idle)
    self.assertEqual(sidebar(items)['action'],'route:settings')
    self.assertTrue(sidebar(items)['enabled'])
    items,commands=self.render('home',steps+[sidebar_tap],idle)
    self.assertTrue(any(i['action']=='route:display' and i['enabled'] for i in items))
    tabs={i['action']:i['enabled'] for i in items if i['rect'][0]>=103 and i['rect'][1]==16}
    self.assertEqual(tabs,{'route:settings':True,'route:network':True,'route:storage':True,
                           'route:software':True,'route:hardware':False,'route:system':True})
    self.assertEqual(commands,[])
    items,_=self.render('home',steps+[sidebar_tap,'route:system','route:hardware','route:update'],idle)
    self.assertTrue(any(i['action']=='route:machine' and i['enabled'] for i in items))
    self.assertFalse(next(i['enabled'] for i in items if i['action']=='route:update'))
    self.assertFalse(next(i['enabled'] for i in items if i['action']=='route:hardware'))
    items,_=self.render('home',steps+[{'snapshot':idle},sidebar_tap],idle)
    self.assertEqual(sidebar(items)['action'],'route:hardware')
    self.assertTrue(sidebar(items)['enabled'])
    for tab in ('settings','network','storage','software','system'):
     items,_=self.render('home',['route:'+tab,'route:home',{'snapshot':active},sidebar_tap],idle)
     self.assertEqual(sidebar(items)['action'],'route:'+tab)
     self.assertTrue(sidebar(items)['enabled'])

 def test_settings_tabs_and_files_timelapse_navigation(self):
  items,_=self.render('settings')
  tabs=[item['action'] for item in items if item['action'].startswith('route:')
        and item['rect'][0]>=103 and item['rect'][1]==16]
  self.assertEqual(tabs,['route:settings','route:network','route:storage',
                         'route:software','route:hardware','route:system'])
  storage,_=self.render('storage')
  self.assertFalse(any(item['action']=='route:recordings' for item in storage))
  self.assertFalse(any(item['action']=='toggle_timelapse' for item in storage))
  files,commands=self.render('home',['open_files'])
  tabs=[item['action'] for item in files if item['action'].startswith('route:')
        and item['rect'][0]>=103 and item['rect'][1]==16]
  self.assertEqual(tabs,['route:files','route:recordings'])
  self.assertEqual(commands,[{'action':'files','source':'gcodes'}])
  recordings,commands=self.render('files',['route:recordings'])
  self.assertTrue(any(item['action']=='route:recordings' for item in recordings))
  self.assertEqual(commands,[{'action':'recordings'}])
  _,commands=self.render('recordings',['route:files'])
  self.assertEqual(commands,[{'action':'files','source':'gcodes'}])
  software,_=self.render('software')
  general,_=self.render('settings')
  self.assertFalse(any(item['action']=='toggle_timelapse' for item in general))
  self.assertTrue(any(item['action']=='route:timelapse' for item in software))
  data=copy.deepcopy(self.data)
  data['platform']['timelapse']={'enabled':True,'add_opening':True}
  hidden,_=self.render('software',['route:timelapse','toggle_timelapse'],data=data)
  self.assertFalse({'toggle_opening','opening_help'} & {item['action'] for item in hidden})
  self.assertTrue(any(item['action']=='toggle_timelapse' for item in hidden))
  menu,commands=self.render('software',['route:timelapse'],data=data)
  self.assertTrue({'toggle_timelapse','toggle_opening','opening_help'} <= {item['action'] for item in menu})
  self.assertEqual(commands,[])
  _,commands=self.render('timelapse',['toggle_opening','toggle_opening'],data=data)
  self.assertEqual(commands,[{'action':'timelapse','add_opening':False},{'action':'timelapse','add_opening':True}])
  del data['platform']['timelapse']['add_opening']
  legacy,_=self.render('timelapse',data=data)
  self.assertFalse(any(item['action']=='toggle_opening' for item in legacy))
  self.assertFalse(any(item['action']=='toggle_timelapse' for item in software))
  self.assertTrue(any(item['action']=='ssh_help' for item in software))
  self.assertFalse(any(item['action']=='route:update' for item in software))
  system,_=self.render('system')
  self.assertFalse(any(item['action']=='route:software' and item['rect'][1]>80
                       for item in system))
  self.assertTrue(any(item['action']=='route:update' and item['rect'][1]==100
                      and item['rect'][2]>=674
                      for item in system))

 def test_system_uses_settings_height_and_preserves_paired_navigation(self):
  general,_=self.render('settings')
  height=next(i['rect'][3] for i in general if i['action']=='route:display')
  items,_=self.render('system')
  rects={i['action']:i['rect'] for i in items}
  x,y,width,h=rects['route:update']
  self.assertEqual(h,height)
  half=(width-16)//2
  for index,page in enumerate(('machine','timezone','help','restart')):
   with self.subTest(page=page):
    self.assertEqual(list(rects['route:'+page]),
                     [x+(index%2)*(half+16),y+(2+index//2)*(height+16),half,height])

 def test_wifi_submenus_keep_network_identity_and_security(self):
  data=copy.deepcopy(self.data)
  data['wifi'].update(networks=[['Guest',-80,False],['Office',-45,True]],busy=False)
  items,_=self.render('networks',data=data)
  rows=[i for i in items if i['action'].startswith('wifi_select:')]
  self.assertEqual([json.loads(i['action'].split(':',1)[1]) for i in rows],
                   [{'ssid':'Guest','secured':False},{'ssid':'Office','secured':True}])
  self.assertEqual([i['rect'][3] for i in rows],[78,78])

 def test_timer_choices_preserve_seconds_and_never(self):
  items,_=self.render('timers')
  options=[json.loads(i['action']) for i in items if i['action'].startswith('{')]
  for key,values in [('sleep_after',[120,300,600,0]),('idle',[900,1800,3600,86400])]:
   self.assertEqual([o['value'] for o in options if o.get('action')=='preference'
                     and o.get('key')==key],values)

 def test_features_timelapse_status_refreshes_after_external_change(self):
  data=copy.deepcopy(self.data)
  data['platform']['timelapse']={'enabled':False}
  self.render('software',data=data)
  before=(self.path/'screen.ppm').read_bytes()
  changed=copy.deepcopy(data)
  changed['platform']['timelapse']['enabled']=True
  _,commands=self.render('software',actions=[{'snapshot':changed}],data=data)
  self.assertEqual(commands,[])
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),before)

 def test_system_update_badge_refreshes_when_release_changes(self):
  data=copy.deepcopy(self.data)
  data['software']['release_id']=''
  self.render('system',data=data)
  before=(self.path/'screen.ppm').read_bytes()
  packages=[{'name':'Camera','version':'2'}]
  frames={before}
  for offer in ({'release_id':'release-1'},{'packages':packages},
                {'release_id':'release-1','packages':packages}):
   changed=copy.deepcopy(data)
   changed['software'].update(offer)
   _,commands=self.render('system',actions=[{'snapshot':changed}],data=data)
   self.assertEqual(commands,[])
   frames.add((self.path/'screen.ppm').read_bytes())
  self.assertEqual(len(frames),4)

 def test_cfs_preferences_are_first_on_hardware(self):
  general,_=self.render('settings')
  self.assertFalse(any(item['action']=='route:refill' for item in general))
  hardware,_=self.render('hardware')
  cfs=next(item for item in hardware if item['action']=='route:refill')
  self.assertEqual(cfs['rect'][1],90)
  detail,_=self.render('hardware',['route:refill'])
  self.assertTrue(any(item['action']=='back' for item in detail))
  no_cfs=copy.deepcopy(self.data)
  no_cfs['status']['k2_cfs']['fitted']=False
  hardware,_=self.render('hardware',data=no_cfs)
  self.assertFalse(any(item['action']=='route:refill' for item in hardware))

 def test_error_popup_has_one_centered_acknowledgment_without_restart(self):
  data=copy.deepcopy(self.data);data['error']='Example printer fault'
  items,commands=self.render(data=data)
  self.assertFalse(any(i['action'] in ('error_details','restart:firmware') for i in items))
  rect=next(i['rect'] for i in items if i['action']=='error_ack')
  self.assertLessEqual(abs(rect[0]+rect[2]/2-400),1)
  items,commands=self.render('move',['error_ack'],data=data)
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action'].startswith('jog:') for i in items))

 def test_startup_interlocks_move_but_keeps_navigation(self):
  for mutation in ('disconnected','starting','settings','heaters','motors'):
   data=copy.deepcopy(self.data)
   if mutation=='disconnected':data['connected']=False
   elif mutation=='starting':data['status']['webhooks']['state']='startup'
   elif mutation=='settings':data['settings']={}
   elif mutation=='heaters':data['heaters']=[]
   else:data['status']['motor_control']={'motor_ready':False}
   items,commands=self.render('move',data=data)
   self.assertIn('route:settings',{i['action'] for i in items})
   self.assertFalse(any(i['action'].startswith('jog:') for i in items))
   self.assertEqual(commands,[])
   items,_=self.render('move',[{'snapshot':self.data}],data)
   self.assertTrue(any(i['action'].startswith('jog:') for i in items))

 def test_connection_recovery_cancels_touch_with_missing_release(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  items,commands=self.render(data=lost,actions=[{'queue_touch':[200,380,True]},{'snapshot':self.data},{'queue_touch':[200,380,False]}])
  self.assertTrue(any(i['action']=='open_files' for i in items))
  self.assertFalse(any(c['action'] in ('restart','firmware_restart') for c in commands))

 def test_settings_refresh_is_not_offered_as_printer_restart(self):
  data=copy.deepcopy(self.data);data['settings']={};data['heaters']=[]
  items,commands=self.render(data=data)
  self.assertFalse(any(i['action'].startswith('restart:') for i in items))
  self.assertEqual(commands,[])

 def test_notice_after_startup_opens_over_complete_home_page(self):
  starting=copy.deepcopy(self.data);starting['connected']=False
  ready=copy.deepcopy(self.data)
  ready['notices']=[{'id':1,'title':'Ready','detail':'Example notice','fault':False}]
  items,_=self.render(actions=[{'snapshot':ready}],data=starting)
  self.assertTrue(any(i['action']=='open_files' for i in items))
  self.assertTrue(any(i['action']=='notice_ack:1' for i in items))

 def test_connection_loss_keeps_sidebar_and_interlocks_move(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  items,commands=self.render('filament',[{'snapshot':lost},'route:move','load','edit_slot'])
  actions={i['action'] for i in items}
  self.assertTrue({'route:home','route:settings','route:printer_status','route:heat'} <= actions)
  self.assertFalse(any(a.startswith(('jog:','restart:')) for a in actions))
  self.assertEqual(commands,[])
  items,_=self.render('filament',[{'snapshot':lost},{'snapshot':self.data}])
  self.assertTrue(any(i['action']=='edit_slot' for i in items))

 def test_klipper_fault_opens_recovery_once_above_pending_prompts(self):
  prompt=copy.deepcopy(self.data)
  prompt['gcode_prompt']={'id':7,'title':'Action required','detail':'Check filament',
                          'buttons':[{'label':'Continue','script':'RESUME'}]}
  for state in ('error','shutdown'):
   with self.subTest(state=state):
    fault=copy.deepcopy(prompt)
    fault['status']['webhooks']={'state':state,'state_message':'Controller fault'}
    fault['error']='Controller fault'
    steps=[{'snapshot':prompt},{'snapshot':fault}]
    items,commands=self.render('software',steps)
    actions={i['action'] for i in items}
    self.assertTrue({'restart:klipper','restart:firmware'} <= actions)
    self.assertFalse({'gcode_prompt_button:0','error_ack'} & actions)
    self.assertEqual(commands,[])
    items,_=self.render('software',steps+['route:settings',{'snapshot':fault}])
    self.assertIn('route:display',{i['action'] for i in items})
    items,_=self.render('software',steps+['restart:klipper',{'snapshot':fault}])
    self.assertIn('confirmed',{i['action'] for i in items})

 def test_unavailable_keeps_failed_operation_in_log_without_replaying_dialog(self):
  failed=copy.deepcopy(self.data)
  failed['notices']=[{'id':41,'title':'Homing failed','detail':'Controller fault','fault':True}]
  failed['events']=failed['notices'][:]
  fault=copy.deepcopy(failed)
  fault['status']['webhooks']={'state':'shutdown','state_message':'Controller fault'}
  steps=[{'snapshot':failed},{'snapshot':fault},{'snapshot':failed}]
  items,_=self.render('home',steps)
  self.assertNotIn('notice_ack:41',{i['action'] for i in items})
  items,_=self.render('home',steps+['route:errors'])
  self.assertIn('error_event:41',{i['action'] for i in items})
  fresh=copy.deepcopy(failed)
  fresh['notices'].append({'id':42,'title':'Homing failed','detail':'Endstop timeout','fault':True})
  items,_=self.render('home',steps+[{'snapshot':fresh}])
  self.assertIn('notice_ack:42',{i['action'] for i in items})

 def test_klipper_fault_recovery_requires_confirmation(self):
  fault=copy.deepcopy(self.data)
  fault['status']['webhooks']={'state':'shutdown','state_message':'Example controller error'}
  steps=[{'snapshot':fault},{'tap':[42,425]}]
  items,commands=self.render(actions=steps)
  self.assertTrue({'route:home','route:settings','restart:firmware','restart:klipper'} <= {i['action'] for i in items})
  self.assertFalse(any(i['action']=='back' for i in items))
  self.assert_rect(items,'restart:klipper',[103,379,296,70])
  self.assert_rect(items,'restart:firmware',[481,379,296,70])
  self.assertEqual(commands,[])
  for action,command in [('restart:firmware','firmware_restart'),('restart:klipper','restart')]:
   _,commands=self.render(actions=steps+[action,'close'])
   self.assertEqual(commands,[])
   _,commands=self.render(actions=steps+[action,'confirmed'])
   self.assertEqual(commands,[{'action':command,'confirm':True}])

 def test_recovery_shows_authoritative_fault_detail_but_ignores_disconnected_status(self):
  from PIL import Image
  for state in ('error','shutdown'):
   with self.subTest(state=state):
    generic=copy.deepcopy(self.data)
    generic['status']['webhooks']={'state':state}
    self.render('printer_status',data=generic)
    region=(385,125,777,363)
    before=Image.open(self.path/'screen.ppm').crop(region).tobytes()
    fault=copy.deepcopy(generic)
    fault['status']['webhooks']['state_message']='Heater verification failed. Inspect the heater.'
    items,_=self.render('printer_status',data=fault)
    detail=Image.open(self.path/'screen.ppm').crop(region).tobytes()
    self.assertTrue(detail!=before,'Authoritative fault text should change the recovery body')
    self.assert_rect(items,'restart:klipper',[103,379,296,70])
    self.assert_rect(items,'restart:firmware',[481,379,296,70])
    stale=copy.deepcopy(fault);stale['connected']=False
    self.render('printer_status',[{'snapshot':stale}],fault)
    self.assertTrue(Image.open(self.path/'screen.ppm').crop(region).tobytes()==before,'Disconnected status must restore the generic body')

 def test_long_recovery_fault_keeps_restart_buttons_clear(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['webhooks']={'state':'shutdown'}
  self.render('printer_status',data=data)
  buttons=(103,379,777,449)
  before=Image.open(self.path/'screen.ppm').crop(buttons).tobytes()
  data['status']['webhooks']['state_message']='Heater verification failed. Inspect the heater. '*40
  items,commands=self.render('printer_status',data=data)
  self.assertEqual(commands,[])
  self.assert_rect(items,'restart:klipper',[103,379,296,70])
  self.assert_rect(items,'restart:firmware',[481,379,296,70])
  self.assertTrue(Image.open(self.path/'screen.ppm').crop(buttons).tobytes()==before,'Long detail overlaps the restart buttons')

 def test_long_recovery_fault_keeps_scroll_position_after_snapshot(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['webhooks']={'state':'shutdown','state_message':'Heater verification failed. Inspect the heater. '*40}
  region=(127,187,727,354)
  self.render('printer_status',data=data)
  top=Image.open(self.path/'screen.ppm').crop(region).tobytes()
  drag=[{'queue_touch':[400,y,True]} for y in (330,310,290,270,250,230,210)]
  drag.append({'queue_touch':[400,210,False]})
  self.render('printer_status',drag,data)
  scrolled=Image.open(self.path/'screen.ppm').crop(region).tobytes()
  self.assertNotEqual(scrolled,top)
  refreshed=copy.deepcopy(data);refreshed['sequence']+=1
  self.render('printer_status',drag+[{'snapshot':refreshed}],data)
  self.assertEqual(Image.open(self.path/'screen.ppm').crop(region).tobytes(),scrolled)

 def test_status_log_distinguishes_events_in_the_same_minute(self):
  from PIL import Image
  event={'id':1,'title':'Homing','detail':'','time':1700000000,'fault':False}
  self.data['events']=[event]
  timestamps=[]
  for stamp in (1700000000,1700000005):
   event['time']=stamp
   self.render('history')
   with Image.open(self.path/'screen.ppm') as image:
    timestamps.append(hashlib.sha256(image.crop((119,120,205,150)).tobytes()).digest())
  self.assertNotEqual(*timestamps)

 def test_status_log_shows_the_full_bed_soak_duration(self):
  from PIL import Image
  self.service.merge_display_status({})
  endings=[]
  for duration in ('5 seconds','5 minutes'):
   self.service.merge_display_status({'display_status':{
       'message':f'Heat soaking the bed for {duration}'}})
   self.service.merge_display_status({'display_status':{'message':None}})
   data=self.service.snapshot()
   data['first_run']['required']=False
   self.render('history',data=data)
   with Image.open(self.path/'screen.ppm') as screen:
    endings.append(hashlib.sha256(screen.crop((440,105,560,166)).tobytes()).digest())
  self.assertNotEqual(*endings)

 def test_status_log_shows_only_messages_and_scrolls_long_entries_while_held(self):
  from PIL import Image
  event={'id':1,'title':'Creality Cloud registration succeeded','detail':'The printer used the key file and deleted it.',
         'time':1700000000,'fault':False}
  self.data['events']=[event]
  self.render('history')
  region=(119,100,760,170)
  with Image.open(self.path/'screen.ppm') as image: summary=image.crop(region).tobytes()
  event['detail']=''
  self.render('history')
  with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.crop(region).tobytes(),summary)

  event['title']='Waiting for the heated bed and chamber to cool to the temperatures required by the next print'
  self.render('history')
  with Image.open(self.path/'screen.ppm') as image: idle=image.crop(region).tobytes()
  self.render('history',[{'advance_ms':1800}])
  with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.crop(region).tobytes(),idle)
  press=[{'queue_touch':[310,136,True]},{'advance_ms':100}]
  self.render('history',press)
  with Image.open(self.path/'screen.ppm') as image: pressed=image.crop(region).tobytes()
  hold=press+[{'advance_ms':700},{'advance_ms':1200}]
  _,commands=self.render('history',hold)
  self.assertEqual(commands,[])
  with Image.open(self.path/'screen.ppm') as image: self.assertNotEqual(image.crop(region).tobytes(),pressed)
  self.render('history',hold+[{'queue_touch':[310,136,False]}])
  with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.crop(region).tobytes(),idle)

 def test_log_tabs_show_full_fault_detail_without_recovery_shortcut(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['webhooks']={'state':'shutdown','state_message':'Latest Klipper fault'}
  data['events']=[{'id':40,'title':'Preheating','detail':'Heating the nozzle.','time':1700000000,'fault':False},
                  {'id':41,'title':'Klipper error','detail':'First fault with full details.','time':1700000001,'fault':True},
                  {'id':42,'title':'Klipper error','detail':'Second fault with full details.','time':1700000002,'fault':True}]
  items,_=self.render('printer_status',data=data)
  self.assertNotIn('route:errors',{item['action'] for item in items})
  items,_=self.render('errors',data=data)
  actions={item['action'] for item in items}
  self.assertTrue({'route:history','route:errors','error_event:41','error_event:42'} <= actions)
  self.assertNotIn('back',actions)
  self.assert_rect(items,'route:history',[103,16,337,64])
  self.assert_rect(items,'route:errors',[440,16,337,64])
  self.assert_rect(items,'error_event:42',[103,96,673,78])
  items,_=self.render('history',data=data)
  self.assertTrue({'route:history','route:errors'} <= {item['action'] for item in items})
  self.assertFalse(any(item['action']=='back' for item in items))
  self.assertFalse(any(item['action'].startswith('error_event:') for item in items))
  items,commands=self.render('errors',['error_event:41'],data)
  self.assertIn('close',{item['action'] for item in items})
  self.assertEqual(commands,[])
  first=Image.open(self.path/'screen.ppm').crop((144,132,656,331)).tobytes()
  self.render('errors',['error_event:42'],data)
  second=Image.open(self.path/'screen.ppm').crop((144,132,656,331)).tobytes()
  self.assertNotEqual(first,second)

 def test_error_log_truncates_previews_and_opens_full_details_on_tap(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  event={'id':41,'title':'Printer error','detail':'Heater fault','time':1700000000,'fault':True}
  data['events']=[event]
  row=(103,96,776,174)

  def capture(actions=None,region=row):
   items,_=self.render('errors',actions,data)
   with Image.open(self.path/'screen.ppm') as image:
    return items,image.crop(region).tobytes()

  _,short=capture()
  event['detail']='Heater fault...'
  _,ellipsis=capture()
  self.assertNotEqual(short,ellipsis)
  event['detail']='Heater fault\nInspect the heater wiring.'
  self.assertEqual(capture()[1],ellipsis)

  tap=[{'queue_touch':[300,130,True]},{'queue_touch':[300,130,False]}]
  modal=(144,132,656,331)
  items,full=capture(tap,modal)
  self.assertIn('close',{item['action'] for item in items})
  event['detail']='Heater fault'
  self.assertNotEqual(capture(tap,modal)[1],full)

  event['detail']='Inspect the heater wiring before trying again. '*15
  below_preview=(120,160,720,174)
  _,long_bottom=capture(region=below_preview)
  event['detail']='Heater fault'
  self.assertEqual(capture(region=below_preview)[1],long_bottom)

 def test_printer_error_warns_in_sidebar_and_opens_error_log(self):
  data=copy.deepcopy(self.data)
  data['events']=[{'id':41,'title':'Printer error','detail':'Heater fault','time':1700000000,'fault':True}]
  data['notices']=[data['events'][0]]
  items,_=self.render('home',[{'snapshot':data}],self.data)
  self.assert_rect(items,'route:errors',[4,391,76,70])
  self.assertFalse(any(item['action']=='notice_ack:41' for item in items))
  items,commands=self.render('home',['route:errors'],data)
  self.assertIn('error_event:41',{item['action'] for item in items})
  self.assertIn({'action':'ack_errors'},commands)

 def test_filament_failure_warns_without_popup_and_wifi_failure_uses_popup(self):
  data=copy.deepcopy(self.data)
  data['events']=[{'id':41,'title':'Loading filament failed','detail':'CFS jammed','time':1700000000,'fault':True,'silent':True}]
  data['notices']=data['events'][:]
  items,_=self.render('home',data=data)
  self.assert_rect(items,'route:errors',[4,391,76,70])
  self.assertFalse(any(item['action']=='notice_ack:41' for item in items))
  data['events']=[{'id':42,'title':'Wi-Fi connection failed','detail':'Incorrect password','time':1700000001,'fault':False}]
  data['notices']=data['events'][:]
  items,_=self.render('home',data=data)
  self.assertIn('notice_ack:42',{item['action'] for item in items})
  items,_=self.render('errors',data=data)
  self.assertFalse(any(item['action'].startswith('error_event:') for item in items))

 def test_error_log_acknowledges_fault_during_klipper_shutdown(self):
  data=copy.deepcopy(self.data)
  data['status']['webhooks']={'state':'shutdown','state_message':'Heater fault'}
  data['events']=[{'id':41,'title':'Printer error','detail':'Heater fault','time':1700000000,'fault':True}]
  data['notices']=[data['events'][0]]
  items,commands=self.render('printer_status',['route:errors'],data)
  self.assertIn('error_event:41',{item['action'] for item in items})
  self.assertIn({'action':'ack_errors'},commands)

 def test_startup_disables_file_entry_points_and_interlocks_files(self):
  starting=copy.deepcopy(self.data);starting['connected']=False
  items,commands=self.render('home',['open_files','route:files'],starting)
  buttons={item['action']:item for item in items}
  for action in ('open_files','route:files'):
   self.assertFalse(buttons[action]['enabled'])
  self.assertEqual(commands,[])
  items,commands=self.render('files',data=starting)
  self.assertFalse(any(item['action'].startswith('file_open:') for item in items))
  self.assertEqual(commands,[])
  items,_=self.render(actions=['restart:klipper','confirmed'])
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='open_files'))

 def test_printing_move_interlock_uses_aligned_footer(self):
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='printing'
  data['settings']['bed_mesh']={}
  items,_=self.render('move',data=data)
  rectangles=[item['rect'] for item in items if item['action'] in ('route:home','route:mesh') and item['rect'][0]>=103]
  self.assertEqual(rectangles,[[103,391,296,70],[481,391,296,70]])

 def test_wifi_scan_remains_available_without_klipper(self):
  starting=copy.deepcopy(self.data);starting['connected']=False
  items,commands=self.render('wifi',['scan_wifi'],starting)
  self.assertIn('route:home',{i['action'] for i in items})
  self.assertIn({'action':'wifi_scan'},commands)

 def test_wifi_keyboard_survives_printer_disconnect_and_recovery(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  select='wifi_select:{"ssid":"Demo network","secured":true}'
  steps=[select,'key:abcd',{'snapshot':lost},'key:efgh',{'snapshot':self.data},'key_done']
  _,commands=self.render('networks',steps)
  joins=[command for command in commands if command['action']=='wifi_join']
  self.assertEqual(joins,[{'action':'wifi_join','ssid':'Demo network','password':'abcdefgh'}])

 def test_keyboard_keeps_sidebar_below_modal_during_background_updates(self):
  from PIL import Image
  select='wifi_select:{"ssid":"Demo network","secured":true}'
  self.render('networks',[select])
  with Image.open(self.path/'screen.ppm') as image: before=image.tobytes()
  active=copy.deepcopy(self.data)
  active['operations']=[{'id':40,'action':'files','resources':[],
                         'label':'Reading files','interrupt':False}]
  for snapshots in ([active],[active,self.data]):
   with self.subTest(updates=len(snapshots)):
    items,commands=self.render('networks',[select]+[{'snapshot':s} for s in snapshots])
    self.assertIn('key_done',{item['action'] for item in items})
    self.assertEqual(commands,[])
    with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.tobytes(),before)
  steps=[select,{'snapshot':active},{'tap':[43,80]},'key:abcdefgh','key_done']
  _,commands=self.render('networks',steps)
  self.assertEqual([c for c in commands if c['action']=='wifi_join'],
                   [{'action':'wifi_join','ssid':'Demo network','password':'abcdefgh'}])
  items,_=self.render('networks',[select,{'snapshot':active},'close'])
  self.assertIn('route:history',{item['action'] for item in items})
  items,_=self.render('networks',[select,{'snapshot':active},'close',{'snapshot':self.data}])
  self.assertNotIn('route:history',{item['action'] for item in items})

 def test_confirmation_outside_tap_cannot_activate_refreshed_sidebar(self):
  active=copy.deepcopy(self.data)
  active['operations']=[{'id':40,'action':'files','resources':[],
                         'label':'Reading files','interrupt':False}]
  steps=['system_reboot',{'snapshot':active},{'tap':[43,80]}]
  items,commands=self.render('restart',steps)
  actions={item['action'] for item in items}
  self.assertNotIn('confirmed',actions)
  self.assertIn('restart:klipper',actions)
  self.assertNotIn('open_files',actions)
  self.assertEqual(commands,[])
  items,_=self.render('restart',steps+[{'tap':[43,80]}])
  self.assertIn('open_files',{item['action'] for item in items})

 def test_software_update_responses_complete_during_startup_and_fault(self):
  import socket
  import struct
  path=str(self.path/'screen.sock')
  touch=self.path/'touch.fifo'
  os.mkfifo(touch)
  fd=os.open(touch,os.O_RDWR|os.O_NONBLOCK)
  self.addCleanup(os.close,fd)
  server=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
  self.addCleanup(server.close)
  server.bind(path);server.listen(1);server.settimeout(5)
  process=subprocess.Popen([str(BINARY),'--headless','--socket',path,'--page','update',
                            '--assets',str(ASSETS),'--input',str(touch),'--rotate','0',
                            '--touch-max-x','800','--touch-max-y','480'],
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
  def stop():
   process.terminate()
   try:
    process.communicate(timeout=5)
   except subprocess.TimeoutExpired:
    process.kill();process.communicate()
  self.addCleanup(stop)
  connection,_=server.accept()
  self.addCleanup(connection.close)
  connection.settimeout(5)
  reader=connection.makefile('rb')
  self.addCleanup(reader.close)
  def await_action(action):
   for _ in range(20):
    message=reader.readline()
    self.assertTrue(message)
    request=json.loads(message)
    if request.get('action')==action:
     return request
   self.fail('Renderer did not send '+action)
  def tap(x,y):
   events=((3,0,x),(3,1,y),(1,330,1),(0,0,0),(1,330,0),(0,0,0))
   os.write(fd,b''.join(struct.pack('@llHHi',0,0,*event) for event in events))
  def publish():
   connection.sendall(json.dumps(data).encode()+b'\n')
   self.assertEqual(await_action('view')['page'],'update')
   # The view request is emitted while applying data, before LVGL draws the
   # response dialog. Let that frame finish before sending a touch event.
   import time
   time.sleep(0.2)
  data=copy.deepcopy(self.data)
  publish()  # Establish the first usable frame before testing later startup states.
  data['connected']=False
  data['software']={'connected':True,'automatic':False}
  data['software_pending']=False
  publish()
  tap(745,42)
  first=await_action('update_check')
  self.assertIsInstance(first['request_id'],int)
  self.assertLess(first['request_id'],10**15)
  data['software_response']={'request_id':first['request_id'],'action':'update_check'}
  publish()
  tap(400,372)
  await_action('activity')  # Touch press.
  await_action('activity')  # The response dialog's OK action.
  tap(745,42)
  second=await_action('update_check')
  self.assertNotEqual(first['request_id'],second['request_id'])
  data['connected']=True
  data['status']['webhooks']={'state':'shutdown'}
  data['software_response']={'request_id':second['request_id'],'action':'update_check'}
  publish()
  tap(400,372)
  await_action('activity')
  await_action('activity')
  tap(745,42)
  third=await_action('update_check')
  self.assertNotEqual(second['request_id'],third['request_id'])
  # A replacement backend has current state but no reply to the last request.
  reader.close()
  connection.close()
  connection,_=server.accept()
  self.addCleanup(connection.close)
  connection.settimeout(5)
  reader=connection.makefile('rb')
  self.addCleanup(reader.close)
  data['software_response']={}
  data['status']['webhooks']={'state':'ready'}
  publish()
  tap(745,42)
  self.assertNotEqual(await_action('update_check')['request_id'],third['request_id'])

 def test_package_install_preserves_repair_but_disables_during_print(self):
  self.data['software']={'connected':True,'package_id':'set','packages':[
      {'name':'K2 System','version':'2','installed':'1'}]}
  for change in [
      {'motor_control':{'motor_ready':False}},
      {'webhooks':{'state':'shutdown'}}]:
   data=copy.deepcopy(self.data)
   data['status'].update(change)
   items,_=self.render('update',['update_review'],data)
   self.assertTrue(next(i['enabled'] for i in items if i['action']=='update_install'))

 def test_settings_menu_and_open_update_dialog_follow_live_activity(self):
  self.service.software_summary.update(connected=True, package_id="set",
      packages=[{"name":"K2 System","version":"2","installed":"1"}])
  self.service.cartographer_state.update(available=True, enabled=False)
  idle=self.service.snapshot()
  idle['first_run']['required']=False
  for fields in (
      {"virtual_sdcard":{"is_active":True}},
      {"print_stats":{"state":"printing"}},
      {"print_stats":{"state":"paused"}},
      {"print_watch":{"startup_retry_pending":True}},
      {"idle_timeout":{"state":"Printing"}},
      {"box":{"filament_prompt":{"kind":"insert","start":True,"ready":False}}},
      {"box":{"operation":{"state":"running"}}},
      {"box_api":{"active_request_id":"load-request"}},
  ):
   with self.subTest(fields=fields):
    self.service.status=status()
    self.service.status.update(fields)
    active=self.service.snapshot()
    active['first_run']['required']=False
    items,_=self.render('system',data=active)
    for action in ('route:hardware','route:update'):
     self.assertFalse(next(i['enabled'] for i in items if i['action']==action))
    items,commands=self.render('update',['update_review',{'snapshot':active},'update_install'],idle)
    buttons=[i for i in items if i['action']=='update_install']
    self.assertTrue(buttons)
    self.assertFalse(buttons[0]['enabled'])
    self.assertEqual(commands,[])
    items,_=self.render('system',[{'snapshot':idle}],active)
    self.assertTrue(next(i['enabled'] for i in items if i['action']=='route:update'))
    active_draft=copy.deepcopy(active)
    active_draft['hardware_draft']={'dxc2':True}
    items,commands=self.render('hardware',['hardware_preview:dxc2',{'snapshot':active_draft},'hardware_preview:apply'],idle)
    self.assertFalse(next(i['enabled'] for i in items if i['action']=='hardware_preview:apply'))
    self.assertFalse(next(i['enabled'] for i in items if i['action']=='hardware_preview:micro_swiss'))
    self.assertEqual(commands,[])
  self.service.status=status()

 def test_software_install_and_automatic_prompt_wait_for_motor_initialization(self):
  data=copy.deepcopy(self.data)
  data['status']['motor_control']={'motor_ready':False}
  data['software']={'connected':True,'automatic':True,'release_id':'test-release',
                    'version':'1.5.0','fixture_notes':'Example notes'}
  items,_=self.render('update',data=data)
  self.assertFalse(any(item['action']=='update_install' for item in items))
  items,commands=self.render('update',['update_details','update_install'],data)
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='update_install'))
  self.assertEqual(commands,[])
  ready=copy.deepcopy(data)
  ready['status']['motor_control']['motor_ready']=True
  items,_=self.render('home',data=ready)
  self.assertTrue(any(item['action']=='update_details' for item in items))
  items,_=self.render('home',['update_details'],ready)
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='update_install'))
  items,commands=self.render('home',['update_details',{'snapshot':data},'update_install'],ready)
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='update_install'))
  self.assertEqual(commands,[])

 def test_motor_timeout_has_its_own_warning_and_interlock(self):
  data=copy.deepcopy(self.data)
  data['status']['motor_control']={'motor_ready':False}
  items,commands=self.render('move',[{'advance_ms':120001},
                                     '{"action":"home","axis":"XY"}'],data)
  actions={i['action'] for i in items}
  self.assertTrue({'route:settings','route:printer_status'} <= actions)
  self.assertFalse(any(a.startswith('jog:') for a in actions))
  self.assertEqual(commands,[])

 def test_missing_motor_status_keeps_motion_controls_locked(self):
  data=copy.deepcopy(self.data)
  data['status'].pop('motor_control',None)
  items,commands=self.render('move',['{"action":"home","axis":"XY"}'],data)
  self.assertFalse(any(item['action'].startswith('jog:') for item in items))
  self.assertEqual(commands,[])

 def test_cfs_discovery_updates_home_without_delaying_printer_readiness(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs']={'fitted':False,'online':False}
  data['platform']['printer_image']=str(ASSETS/'printer-without-cfs-display.png')
  items,_=self.render(data=data)
  self.assertFalse(any(i['action']=='route:printer_status' for i in items))
  before=Image.open(self.path/'screen.ppm').copy()
  discovered=copy.deepcopy(self.data)
  discovered['platform']['printer_image']=str(ASSETS/'printer-with-cfs-base.png')
  self.render(actions=[{'snapshot':discovered}],data=data)
  after=Image.open(self.path/'screen.ppm')
  self.assertNotEqual(before.crop((120,50,540,150)).tobytes(),after.crop((120,50,540,150)).tobytes())
  self.assertEqual(before.crop((120,180,540,360)).tobytes(),after.crop((120,180,540,360)).tobytes())

 def test_cfs_startup_keeps_browsing_but_rechecks_start_on_the_mapping_page(self):
  self.service.status['box']={'cfs_ready':False,'startup_phase':'initializing'}
  pending=self.service.snapshot()
  pending['first_run']['required']=False
  items,commands=self.render('home',['open_files'],pending)
  self.assertTrue(any(item['action'].startswith('file_open:') and item['enabled'] for item in items))
  self.assertEqual(commands,[{'action':'files','source':'gcodes'}])
  items,commands=self.render('move',data=pending)
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='jog:X:1'))
  self.assertFalse(commands)
  items,commands=self.render('file',['review_mapping',{'snapshot':pending},'start_print'])
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='start_print'))
  self.assertFalse(commands)
  items,commands=self.render('file',['review_mapping',{'snapshot':self.data},'start_print'],pending)
  self.assertEqual([item['action'] for item in commands],['start'])

 def test_discovery_shows_partial_spools_and_sidebar_without_blocking_navigation(self):
  from PIL import Image
  def snapshot(**changes):
   self.service.merge_status({'box':changes})
   self.service.prepare_artwork()
   data=self.service.snapshot()
   data['first_run']['required']=False
   return copy.deepcopy(data)
  def render_home(data,previous=None):
   actions=[{'snapshot':data}] if previous else []
   items,commands=self.render('home',actions,previous or data)
   self.assertTrue(next(item['enabled'] for item in items if item['action']=='open_files'))
   self.assertFalse(commands)
   with Image.open(self.path/'screen.ppm') as screen:return screen.copy()
  discovery=snapshot(cfs_ready=False,startup_phase='discovering',boxes=[],slots=[],data_ready=False)
  self.assertFalse(discovery['status']['k2_cfs']['fitted'])
  first={'address':1,'online':True,'slots':[0,1,2,3]}
  second={'address':2,'online':True,'slots':[4,5,6,7]}
  empty=snapshot(startup_phase='initializing',boxes=[first])
  gray=render_home(empty,discovery)
  partial=snapshot(boxes=[first,second],slots=[{'index':0,'present':True,'color':'FF0000','material':'PLA'}])
  coloured=render_home(partial,empty)
  artwork=(120,50,540,150)
  sidebar=(0,390,84,468)
  self.assertNotEqual(gray.crop(artwork).tobytes(),coloured.crop(artwork).tobytes())
  items,commands=self.render('filament',['unit:2'],partial)
  self.assertFalse(any(i['action'].startswith(('slot:','unit:')) for i in items))
  self.assertEqual(commands,[])
  failed=snapshot(startup_phase='error',startup_error='CFS 2 failed')
  items,_=self.render('home',[{'snapshot':failed}],partial)
  self.assertIn('route:filament',[item['action'] for item in items])
  fault=render_home(failed,partial)
  self.assertEqual(fault.crop(artwork).tobytes(),coloured.crop(artwork).tobytes())
  self.assertNotEqual(fault.crop(sidebar).tobytes(),coloured.crop(sidebar).tobytes())
  ready=snapshot(cfs_ready=True,data_ready=True,startup_phase='ready',startup_error=None)
  finished=render_home(ready,partial)
  self.assertNotEqual(coloured.crop(sidebar).tobytes(),finished.crop(sidebar).tobytes())
  self.assertEqual(coloured.crop(artwork).tobytes(),finished.crop(artwork).tobytes())

 def cfs_startup_snapshots(self):
  def snapshot(**changes):
   self.service.merge_status({'box':changes})
   self.service.prepare_artwork()
   data=self.service.snapshot()
   data['first_run']['required']=False
   return copy.deepcopy(data)
  discovery=snapshot(cfs_ready=False,startup_phase='discovering',boxes=[],slots=[],data_ready=False)
  first={'address':1,'online':True,'slots':[0,1,2,3],'temp_c':24,'humidity_pct':25}
  second={'address':2,'online':True,'slots':[4,5,6,7],'temp_c':25,'humidity_pct':28}
  records=[{'index':i,'present':i not in (3,6),'color':color,'material':'PLA'}
           for i,color in enumerate(['FF6633','5035CE','B5D93B','FFFFFF','56ABD8','111111','FFFFFF','C480C4'])]
  partial=snapshot(startup_phase='initializing',boxes=[first,second],slots=records[:4])
  failure=snapshot(startup_phase='error',startup_error='CFS 2 failed to initialize')
  ready=snapshot(cfs_ready=True,data_ready=True,startup_phase='ready',startup_error=None,slots=records)
  no_cfs=snapshot(cfs_ready=True,data_ready=True,startup_phase='ready',startup_error=None,boxes=[],slots=[])
  return discovery,partial,failure,ready,no_cfs

 def test_filament_waits_for_all_units_and_recovers_on_the_same_tab(self):
  from PIL import Image
  discovery,partial,failure,ready,no_cfs=self.cfs_startup_snapshots()
  def locked(actions,data):
   items,commands=self.render('filament',actions,data)
   self.assertFalse(any(i['action'].startswith(('slot:','unit:','rfid_refresh:')) or
                        i['action'] in ('edit_slot','rfid_details','load','unload','route:refill','save_slot')
                        for i in items))
   self.assertEqual(commands,[])
   with Image.open(self.path/'screen.ppm') as screen:return screen.copy()
  initial=locked([],discovery)
  pending=locked([{'snapshot':partial}],discovery)
  # Layout and text are identical regardless of discovered spool records.
  self.assertEqual(initial.crop((100,285,780,455)).tobytes(),pending.crop((100,285,780,455)).tobytes())
  errored=locked([{'snapshot':failure}],partial)
  self.assertNotEqual(initial.crop((100,185,780,380)).tobytes(),errored.crop((100,185,780,380)).tobytes())
  items,commands=self.render('filament',[{'snapshot':partial},{'snapshot':failure},{'snapshot':ready},'unit:2'],discovery)
  self.assertTrue({'unit:1','unit:2','slot:2A','slot:2B','slot:2C','slot:2D','load','unload'} <=
                  {i['action'] for i in items})
  self.assertFalse(commands)
  items,commands=self.render('filament',[{'snapshot':no_cfs}],discovery)
  self.assertTrue(any(i['action']=='edit_slot' for i in items))
  self.assertFalse(any(i['action'].startswith('unit:') for i in items))
  self.assertFalse(commands)

 def test_cfs_fault_exposes_only_verified_normal_unload(self):
  def snapshot(eligible):
   self.service.merge_status({'box':{
       'cfs_ready':False,'startup_phase':'error','startup_error':'CFS 1 buffer overtravel',
       'partial_unload_available':eligible,'data_ready':True,'filament_detected':False,
       'loaded_slot':0,'boxes':[{'address':1,'online':True,'slots':[0,1,2,3]}],
       'slots':[{'index':0,'present':True,'material':'PLA','color':'FF0000'},
                {'index':16,'external':True}]},
       'filament_switch_sensor filament_sensor':{'filament_detected':False}})
   self.service.prepare_artwork()
   data=self.service.snapshot()
   data['first_run']['required']=False
   return copy.deepcopy(data)
  blocked=snapshot(False)
  valid=snapshot(True)
  items,commands=self.render('filament',[{'snapshot':valid}],blocked)
  unload=next(i for i in items if i['action']=='unload' and i['enabled'])
  x,y,w,h=unload['rect']
  tap={'tap':[x+w//2,y+h//2]}
  self.assertFalse(any(i['action'].startswith(('slot:','unit:','rfid_refresh:')) or
                       i['action'] in ('edit_slot','rfid_details','load','route:refill','save_slot')
                       for i in items))
  self.assertEqual(commands,[])
  _,commands=self.render('filament',[tap],valid)
  self.assertEqual(commands,[{'action':'unload'}])
  # From Home the ordinary Filament navigation still leads to the recovery action.
  items,commands=self.render('home',['home_filament_strip',tap],valid)
  self.assertEqual(commands,[{'action':'unload'}])
  # A generic CFS fault notice can be acknowledged before using the same view.
  notice=copy.deepcopy(valid)
  notice['notices']=[{'id':55,'title':'CFS 1 error','detail':'Buffer overtravel',
                      'fault':True,'silent':False}]
  items,commands=self.render('home',[{'snapshot':notice},'notice_ack:55',
                                    'home_filament_strip',tap],valid)
  self.assertEqual(commands,[{'action':'ack','id':55},{'action':'unload'}])
  # A later revoked capability removes the control on the existing error page.
  items,commands=self.render('filament',[{'snapshot':blocked},tap],valid)
  self.assertFalse(any(i['action']=='unload' and i['enabled'] for i in items))
  self.assertEqual(commands,[])

 def test_cfs_startup_closes_a_stale_filament_editor(self):
  discovery,partial,_,ready,_=self.cfs_startup_snapshots()
  items,commands=self.render('filament',['unit:1','slot:1A','edit_slot'],ready)
  self.assertTrue(any(i['action']=='save_slot' for i in items))
  items,commands=self.render('filament',['unit:1','slot:1A','edit_slot',{'snapshot':partial},
                                        'save_slot','reset_spool','route:edit','load','unload'],ready)
  self.assertFalse(any(i['action'] in ('save_slot','reset_spool','edit_slot','load','unload') for i in items))
  self.assertFalse(commands)
  items,commands=self.render('filament',['route:edit'],discovery)
  self.assertFalse(any(i['action']=='save_slot' for i in items))
  self.assertFalse(commands)

 def test_cfs_startup_defers_filament_metadata_notice_until_ready(self):
  _,partial,_,ready,_=self.cfs_startup_snapshots()
  for data in (partial,ready):
   data['notices']=[{'id':1,'title':'New filament in slot 1A','filament_slot':'1A'}]
  items,commands=self.render('filament',data=partial)
  self.assertFalse(any(i['action'].startswith('filament_notice:') for i in items))
  self.assertFalse(commands)
  items,commands=self.render('filament',[{'snapshot':partial},{'snapshot':ready}],ready)
  self.assertTrue(any(i['action'].startswith('filament_notice:') for i in items))
  self.assertFalse(commands)

 def test_expected_hardware_restart_keeps_home_quiet_and_controls_disabled(self):
  restarting=copy.deepcopy(self.data)
  restarting.update(connected=False,klipper_restarting=True)
  steps=[{'snapshot':restarting},'route:home']
  items,commands=self.render(actions=steps)
  actions={i['action']:i['enabled'] for i in items}
  self.assertFalse(actions['open_files'])
  self.assertNotIn('route:printer_status',actions)
  self.assertNotIn('route:errors',actions)
  self.assertEqual(commands,[])
  items,_=self.render(actions=steps+[{'snapshot':self.data}])
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='open_files'))
  failed=copy.deepcopy(restarting)
  failed['klipper_restarting']=False
  items,_=self.render(actions=steps+[{'snapshot':failed},'route:printer_status'])
  self.assertIn('restart:klipper',{i['action'] for i in items})

 def test_restart_startup_fault_warns_even_if_the_disconnect_snapshot_was_coalesced(self):
  failed=copy.deepcopy(self.data)
  failed['status']['webhooks']={'state':'error','state_message':'Invalid printer configuration'}
  steps=['restart:klipper','confirmed',{'snapshot':failed}]
  items,_=self.render(actions=steps)
  self.assertIn('restart:klipper',{i['action'] for i in items})

 def test_restart_waits_for_reconnection_and_hides_retry_buttons(self):
  for action in ('restart','firmware_restart'):
   choice='klipper' if action=='restart' else 'firmware'
   steps=['restart:'+choice,'confirmed']
   items,commands=self.render('move',steps)
   self.assertFalse(any(i['action'].startswith('jog:') for i in items))
   self.assertIn('route:home',{i['action'] for i in items})
   self.assertEqual(commands,[{'action':action,'confirm':True}])
   # The pre-restart ready snapshot must not expose controls again.
   items,_=self.render('move',steps+[{'snapshot':self.data}])
   self.assertFalse(any(i['action'].startswith('jog:') for i in items))
   self.assertIn('route:home',{i['action'] for i in items})
   lost=copy.deepcopy(self.data);lost['connected']=False
   items,_=self.render(actions=steps+[{'snapshot':lost},{'snapshot':self.data}])
   self.assertTrue(any(i['action']=='open_files' for i in items))
   # A new Klipper generation also covers a disconnect between snapshots.
   ready=copy.deepcopy(self.data);ready['printer_generation']=1
   items,_=self.render(actions=steps+[{'snapshot':ready}])
   self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_restart_does_not_recover_before_motor_initialization(self):
  for action in ('klipper','firmware'):
   steps=['restart:'+action,'confirmed']
   lost=copy.deepcopy(self.data);lost['connected']=False
   initializing=copy.deepcopy(self.data)
   initializing['printer_generation']=1
   initializing['status']['motor_control']={'motor_ready':False}
   items,_=self.render('move',steps+[{'snapshot':lost},{'snapshot':initializing}])
   self.assertFalse(any(i['action'].startswith('jog:') for i in items))
   self.assertIn('route:home',{i['action'] for i in items})
   initialized=copy.deepcopy(initializing)
   initialized['status']['motor_control']['motor_ready']=True
   items,_=self.render(actions=steps+[{'snapshot':lost},{'snapshot':initializing},
                                    {'snapshot':initialized}])
   self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_restart_timeout_warns_and_still_recovers(self):
  steps=['restart:klipper','confirmed',{'advance_ms':120001},'route:printer_status']
  items,commands=self.render(actions=steps)
  actions={i['action'] for i in items}
  self.assertTrue({'route:home','route:printer_status'} <= actions)
  self.assertTrue({'restart:klipper','restart:firmware'} <= actions)
  self.assertEqual(commands,[{'action':'restart','confirm':True}])
  lost=copy.deepcopy(self.data);lost['connected']=False
  items,_=self.render(actions=steps+[{'snapshot':lost},{'snapshot':self.data},'route:home'])
  self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_restart_wait_uses_backend_configured_window(self):
  data=copy.deepcopy(self.data)
  data['printer_startup_timeout_ms']=3000
  steps=['restart:klipper','confirmed',{'advance_ms':3001},'route:printer_status']
  items,_=self.render(data=data,actions=steps)
  self.assertTrue(any(i['action']=='restart:klipper' for i in items))

 def test_initial_startup_timeout_exposes_status_with_sidebar(self):
  starting=copy.deepcopy(self.data);starting['connected']=False
  items,commands=self.render(data=starting,actions=[{'advance_ms':120001},'route:printer_status'])
  actions={i['action'] for i in items}
  self.assertTrue({'route:home','route:printer_status','route:settings'} <= actions)
  self.assertTrue({'restart:klipper','restart:firmware'} <= actions)
  self.assertEqual(commands,[])

 def test_restart_failure_restores_controls_immediately(self):
  failed=copy.deepcopy(self.data)
  failed['results']=[{'id':1,'action':'restart','success':False,'error':'Request failed'}]
  items,_=self.render(actions=['restart:klipper','confirmed',{'snapshot':failed}])
  self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_dismissed_confirmation_cannot_replay_its_command(self):
  _,commands=self.render('move',['motor_toggle','confirmed','confirmed'])
  self.assertEqual(len([c for c in commands if c['action']=='motors']),1)

 def test_cfs_activity_blocks_mutations_but_keeps_unit_and_page_navigation(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  busy=demo_snapshot.preview_case('multi-cfs-loading')
  items,commands=self.render('filament',['unit:3'],busy)
  self.assertTrue(any(i['action']=='slot:3A' and i['enabled'] for i in items))
  self.assertTrue(any(i['action']=='rfid_details' and i['enabled'] for i in items))
  for action in ('load','unload'):
   self.assertFalse(next(i['enabled'] for i in items if i['action']==action))
  self.assertEqual(commands,[])
  ready=demo_snapshot.preview_scenario('multi-cfs')
  items,commands=self.render('filament',[{'snapshot':ready}],busy)
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='edit_slot'))
  self.assertEqual(commands,[])

 def test_native_spool_motion_tracks_reads_and_manual_driver_steps(self):
  from PIL import Image, ImageChops
  slots=[dict(index=i,present=False,material='PLA',color='5035CE',rfid_reading=i<2) for i in range(4)]
  self.service.merge_status({'box':{'data_ready':False,'slots':slots,
                            'boxes':[{'address':1,'slots':[0,1,2,3],'online':True}]}})
  def moving():
   data=self.service.snapshot()
   data['first_run']['required']=False
   frames=[]
   for elapsed in (0,200):
    items,_=self.render('filament',[{'advance_ms':elapsed}],data)
    with Image.open(self.path/'screen.ppm') as screen:
     frames.append(screen.copy())
   diff=ImageChops.difference(*frames)
   tiles=[item for item in items if item['action'].startswith('slot:1')]
   self.assertEqual(len(tiles),4)
   return [item['action'] for item in tiles for x,y,w,h in [item['rect']]
           if diff.crop((x,y,x+w,y+h)).getbbox()]
  self.assertEqual(moving(),['slot:1A','slot:1B'])
  slots=[dict(slot,present=True,rfid_reading=slot['index']==2) for slot in slots]
  self.service.merge_status({'box':{'data_ready':True,'slots':slots}})
  self.assertEqual(moving(),['slot:1C'])
  self.service.merge_status({'box':{'slots':[dict(slot,rfid_reading=False) for slot in slots]}})
  self.service.operations[1]={'action':'load','slot':'1B','resources':[],'id':1,'label':'Loading'}
  for step,expected in [('heat',[]),('cut',[]),('unload',['slot:1A']),('insert',[]),
                        ('load',['slot:1B']),('purge',['slot:1B']),('return',[])]:
   with self.subTest(step=step):
    operation={'state':'running','source':0,'target':1,'steps':[{'name':step,'state':'active'}]}
    self.service.merge_status({'box':{'operation':operation}})
    self.assertEqual(moving(),expected)

 def test_filament_activity_keeps_unit_tabs_and_empty_rfid_slot_static(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  from PIL import Image
  data=demo_snapshot.preview_case('multi-cfs-loading')
  for action in ('load','unload','rfid_refresh'):
   with self.subTest(action=action):
    data['filament_activity']={'action':action,'slot':'2B'}
    items,commands=self.render('filament',['unit:2'],data)
    tabs=[item['rect'] for item in items if item['action'].startswith('unit:')]
    def tab_pixels():
     with Image.open(self.path/'screen.ppm') as screen:
      return [screen.crop((x,y,x+w,y+h)).tobytes() for x,y,w,h in tabs]
    initial=tab_pixels()
    self.render('filament',['unit:2',{'advance_ms':200}],data)
    self.assertEqual(tab_pixels(),initial)
    self.assertEqual(commands,[])
  next(slot for slot in data['slots'] if slot['slot']=='2B')['loaded']=False
  data['filament_activity']=None
  items,_=self.render('filament',['unit:2'],data)
  x,y,w,h=next(item['rect'] for item in items if item['action']=='slot:2B')
  cx,cy=x+w//2,y+(h-166)//2+68
  bounds=(cx-35,cy-35,cx+35,cy+35)
  with Image.open(self.path/'screen.ppm') as screen:
   empty=screen.crop(bounds).tobytes()
  data['filament_activity']={'action':'rfid_refresh','slot':'2B'}
  for elapsed in (0,200):
   items,commands=self.render('filament',['unit:2',{'advance_ms':elapsed}],data)
   self.assert_rect(items,'route:history',[4,391,76,70])
   with Image.open(self.path/'screen.ppm') as screen:
    self.assertEqual(screen.crop(bounds).tobytes(),empty)
    sidebar=screen.crop((4,391,80,461)).tobytes()
   if elapsed==0:
    initial_sidebar=sidebar
   else:
    self.assertNotEqual(sidebar,initial_sidebar)
   self.assertEqual(commands,[])

 def test_cfs_telemetry_does_not_restart_the_busy_animation(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  busy=demo_snapshot.preview_case('cfs-loading')
  self.render('filament',[{'snapshot':busy}],busy)
  original=(self.path/'screen.ppm').read_bytes()
  wheel=copy.deepcopy(busy);wheel['status']['k2_cfs']['wheel_mm']=123.4
  self.render('filament',[{'snapshot':wheel}],busy)
  self.assertEqual((self.path/'screen.ppm').read_bytes(),original)

 def test_filament_reel_keeps_black_fill_and_rotates_around_fixed_slot_label(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  spool=next(record for record in data['slots'] if record['slot']=='C')
  spool.update(color='000000',rfid_percent=100,rfid_identified=True)
  items,_=self.render('filament',data=data)
  x,y,w,h=next(item['rect'] for item in items if item['action']=='slot:C')
  cx,cy=x+w//2,y+(h-166)//2+68
  reel=(cx-35,cy-35,cx+35,cy+35)
  hub=(cx-11,cy-9,cx+11,cy+9)

  def crop(bounds):
   with Image.open(self.path/'screen.ppm') as screen:
    return screen.crop(bounds)

  def black_pixels():
   return sum(count for count,rgb in crop(reel).getcolors(70*70) if rgb==(0,0,0))

  full=black_pixels()
  self.assertGreater(full,0)
  previous_width=70
  for level in (50,25,10):
   spool['rfid_percent']=level
   self.render('filament',data=data)
   self.assertAlmostEqual(black_pixels()/full,level/100,delta=0.1)
   mask=crop(reel).convert('L').point([255]+[0]*255)
   left,top,right,bottom=mask.getbbox()
   self.assertLess(right-left,previous_width)
   self.assertAlmostEqual((left+right-1)/2,35,delta=2)
   self.assertAlmostEqual((top+bottom-1)/2,35,delta=2)
   previous_width=right-left
  spool['rfid_percent']=0
  self.render('filament',data=data)
  self.assertEqual(black_pixels(),0)

  data['filament_activity']={'action':'load','slot':'C'}
  self.render('filament',data=data)
  initial_reel,initial_hub=crop(reel).tobytes(),crop(hub).tobytes()
  self.render('filament',[{'advance_ms':200}],data)
  self.assertNotEqual(crop(reel).tobytes(),initial_reel)
  self.assertEqual(crop(hub).tobytes(),initial_hub)

  def rotation_at(elapsed):
   self.render('filament',[{'advance_ms':elapsed-20}],data)
   return crop(reel).tobytes()

  before,cycle,after=[rotation_at(ms) for ms in (2032,2048,2064)]
  self.assertNotEqual(before,cycle)
  self.assertNotEqual(cycle,after)
  self.assertEqual(after,rotation_at(4112))
  clockwise=rotation_at(256)
  data['filament_activity']['action']='unload'
  self.assertNotEqual(clockwise,rotation_at(256))
  self.assertEqual(clockwise,rotation_at(1792))

 def test_filament_activity_sidebar_is_hidden_only_on_filament_page(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  for scenario in ('load','unload'):
   data=demo_snapshot.preview_scenario(scenario)
   for page in ('filament','home','files'):
    with self.subTest(scenario=scenario,page=page):
     items,commands=self.render(page,data=data)
     badge=any(i['action']=='route:history' and i['rect'][0]<10 for i in items)
     self.assertEqual(badge,page!='filament')
     self.assertEqual(commands,[])

 def test_rfid_controls_lock_across_slots_until_last_read_finishes(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs'].update(rfid_supported=True,fitted=True)
  data['prefs'].update(cfs_auto_refill=True,cfs_insertion_read=True,cfs_startup_read=False)
  next(r for r in data['slots'] if r['slot']=='D')['rfid_identified']=True
  state=self.service.status
  state["filament_switch_sensor filament_sensor"]["filament_detected"]=False
  slots=state['hark_cfs_slots']['slots']
  for manual,active in ((True,()),(False,('A','C')),(False,('A',)),(False,())):
   state['k2_cfs']['filament_activity']={'action':'rfid_refresh','slot':'C'} if manual else None
   for key,record in slots.items():
    record['rfid_reading']=key in active
   data['availability']=action_policy.availability(state,True,[])
   items,_=self.render('filament',data=data)
   scans={i['action']:i['enabled'] for i in items if i['action'].startswith('rfid_refresh:')}
   self.assertIn('rfid_refresh:C',scans)
   self.assertNotIn('rfid_refresh:D',scans)
   self.assertEqual(set(scans.values()),{not (manual or active)})
   for page in ('filament','hardware'):
    controls,_=self.render(page,data=data)
    settings=next(i for i in controls if i['action']=='route:refill')
    self.assertEqual(settings['enabled'],not (manual or active))
   if manual:
    continue
   items,_=self.render('refill',data=data)
   switches={json.loads(i['action'])['key']:i['enabled'] for i in items if '"key":"cfs_' in i['action']}
   for key in ('cfs_insertion_read','cfs_startup_read'):
    self.assertTrue(switches[key])
   if not manual:
    self.assertTrue(switches['cfs_auto_refill'])

 def test_rfid_reading_uses_rotating_reel_and_keeps_sidebar_and_refresh_control(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs']['rfid_supported']=True
  idle,_=self.render('filament',data=data)
  self.assertFalse(any(i['action']=='route:history' for i in idle))
  x,y,w,h=next(i['rect'] for i in idle if i['action']=='slot:C')
  cx=x+w//2
  cy=y+(h-166)//2+68
  reel=(cx-27,cy-27,cx+27,cy+27)
  with Image.open(self.path/'screen.ppm') as screen:
   idle_reel=screen.crop(reel).tobytes()
  home,_=self.render('home',data=data)
  x,y,w,h=next(i['rect'] for i in home if i['action']=='home_filament_strip')
  strip=(x,y,x+w,y+h)
  with Image.open(self.path/'screen.ppm') as screen:
   idle_strip=screen.crop(strip).tobytes()
  data['filament_activity']={'action':'rfid_refresh','slot':'C'}
  busy,commands=self.render('filament',data=data)
  self.assert_rect(busy,'route:history',[4,391,76,70])
  refresh=next(i['rect'] for i in idle if i['action']=='rfid_refresh:C')
  self.assert_rect(busy,'rfid_refresh:C',refresh)
  with Image.open(self.path/'screen.ppm') as screen:
   self.assertNotEqual(screen.crop(reel).tobytes(),idle_reel)
  self.assertEqual(commands,[])
  with Image.open(self.path/'screen.ppm') as screen:
   scanning_reel=screen.crop(reel).tobytes()
  for identified in (False,True):
   with self.subTest(identified=identified):
    next(r for r in data['slots'] if r['slot']=='C')['rfid_identified']=identified
    data['filament_activity']['action']='load'
    self.render('filament',data=data)
    with Image.open(self.path/'screen.ppm') as screen:
     self.assertEqual(screen.crop(reel).tobytes(),scanning_reel)
    data['filament_activity']['action']='rfid_refresh'
    self.render('filament',[{'advance_ms':200}],data)
    with Image.open(self.path/'screen.ppm') as screen:
     self.assertNotEqual(screen.crop(reel).tobytes(),scanning_reel)
  self.render('home',data=data)
  with Image.open(self.path/'screen.ppm') as screen:
   self.assertNotEqual(screen.crop(strip).tobytes(),idle_strip)

 def test_home_cfs_loading_uses_ring_without_extra_caption_and_keeps_sidebar_status(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  from PIL import Image
  idle=demo_snapshot.preview_scenario('idle')
  items,_=self.render('home',data=idle)
  tile=next(i['rect'] for i in items if i['action']=='home_filament_strip')
  x,y,w,h=tile
  with Image.open(self.path/'screen.ppm') as picture:
   header=picture.crop((x+50,y+2,x+w-3,y+23)).tobytes()
   sidebar=picture.crop((0,370,84,480)).tobytes()
  busy=demo_snapshot.preview_case('cfs-loading-home')
  self.render('home',data=busy)
  with Image.open(self.path/'screen.ppm') as picture:
   self.assertEqual(picture.crop((x+50,y+2,x+w-3,y+23)).tobytes(),header)
   self.assertNotEqual(picture.crop((0,370,84,480)).tobytes(),sidebar)

 def test_mesh_profile_flow_uses_confirmed_backend_action_and_printing_is_read_only(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  items,commands=self.render('mesh',['mesh:load:1'],data)
  self.assertEqual(commands,[{'action':'mesh_profile','operation':'load','name':'PLA 60C','confirm':True}])
  self.assertTrue(any(i['action']=='mesh:rename:1' for i in items))
  self.assertFalse(any(i['action']=='mesh:load:1' for i in items))
  items,commands=self.render('mesh',['mesh:delete:1','close'],data)
  self.assertEqual(commands,[])
  items,commands=self.render('mesh',['mesh:delete:1','confirmed'],data)
  self.assertEqual(commands,[{'action':'mesh_profile','operation':'delete','name':'PLA 60C','confirm':True}])
  self.assertEqual(len([i for i in items if i['action'].startswith('mesh:delete:')]),2)
  data=demo_snapshot.preview_case('mesh-printing')
  items,commands=self.render('mesh',['mesh:save','mesh:load:1','mesh:delete:1','confirmed'],data)
  self.assertEqual(commands,[])
  self.assertTrue(all(not i['enabled'] for i in items if i['action'].startswith('mesh:') and not i['action'].startswith('mesh:preview:')))

 def test_saved_mesh_preview_is_local_and_rename_is_available_for_every_profile(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  for case in ('mesh-unloaded','mesh-printing'):
   items,commands=self.render('mesh',['mesh:preview:1'],demo_snapshot.preview_case(case))
   self.assertEqual(commands,[])
   self.assertTrue(any(i['action']=='mesh_reset' for i in items))
   self.assertTrue(any(i['action']=='mesh:rename:1' for i in items))

 def test_mesh_profile_name_selects_preview_and_moves_rename_to_header(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  items,commands=self.render('mesh',[{'tap':[580,350]}],demo_snapshot.preview_case('mesh'))
  self.assertEqual(commands,[])
  edits=[i for i in items if i['action'].startswith('mesh:rename:')]
  self.assertEqual(len(edits),1)
  self.assertEqual(edits[0]['action'],'mesh:rename:1')
  self.assertLess(edits[0]['rect'][1],150)
  self.assert_rect(items,'mesh:preview:1',[530,327,128,64])
  loads=[i for i in items if i['action']=='mesh:load:1']
  self.assertEqual(len(loads),2)
  for item,want in zip(loads,[[717,90,52,52],[658,327,52,64]]):
   for got,expected in zip(item['rect'],want): self.assertLessEqual(abs(got-expected),1)
  self.assertEqual(edits[0]['rect'][1:],[loads[0]['rect'][1],52,52])
  self.assert_rect(items,'mesh:delete:1',[710,327,52,64])

 def test_mesh_selection_changes_rendered_surface_without_loading(self):
  import sys
  from PIL import Image
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  pictures=[]
  for index,y in enumerate((290,350,420)):
   items,commands=self.render('mesh',[{'tap':[580,y]}],data)
   self.assertEqual(commands,[])
   self.assertFalse(any(i['action']=='mesh:save' for i in items))
   self.assertEqual([i['action'] for i in items if i['action'].startswith('mesh:rename:')],['mesh:rename:'+str(index)])
   with Image.open(self.path/'screen.ppm') as picture:
    pictures.append(picture.crop((110,96,500,366)).tobytes())
   rows=[i['rect'] for i in items if i['action'].startswith('mesh:preview:')]
   self.assertEqual(len(rows),3)
   self.assertTrue(all(y>=250 and y+h<=466 for x,y,w,h in rows))
  self.assertEqual(len(set(pictures)),3)

 def test_long_mesh_names_only_scroll_while_held(self):
  import sys
  from PIL import Image
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  long_name='A very long mesh name for the installed textured build plate'
  profiles=data['status']['bed_mesh']['profiles']
  profiles[long_name]=profiles.pop('Demo bed')
  data['status']['bed_mesh']['profile_name']=long_name
  # This name is the third row and also appears in the preview header.
  for point,region in (([580,420],(538,408,650,449)),([580,120],(533,103,707,137))):
   self.render('mesh',data=data)
   with Image.open(self.path/'screen.ppm') as image: idle=image.crop(region).tobytes()
   self.render('mesh',[{'advance_ms':1800}],data)
   with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.crop(region).tobytes(),idle)
   hold=[{'queue_touch':point+[True]},{'advance_ms':700},{'advance_ms':1200}]
   _,commands=self.render('mesh',hold,data)
   self.assertEqual(commands,[])
   with Image.open(self.path/'screen.ppm') as image: self.assertNotEqual(image.crop(region).tobytes(),idle)
   _,commands=self.render('mesh',hold+[{'queue_touch':point+[False]}],data)
   self.assertEqual(commands,[])
   with Image.open(self.path/'screen.ppm') as image: self.assertEqual(image.crop(region).tobytes(),idle)

 def test_holding_an_unselected_mesh_name_does_not_select_or_load_it(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  point=[580,350]
  actions=[{'queue_touch':point+[True]},{'advance_ms':700},
           {'advance_ms':1000},{'queue_touch':point+[False]}]
  items,commands=self.render('mesh',actions,demo_snapshot.preview_case('mesh'))
  self.assertEqual(commands,[])
  self.assertEqual([i['action'] for i in items if i['action'].startswith('mesh:rename:')],['mesh:rename:0'])

 def test_mesh_rotation_stops_at_upright_limits(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  drag=[{'queue_touch':[300,180,True]},{'queue_touch':[490,350,True]},
        {'queue_touch':[490,350,False]}]
  self.render('mesh',drag,data)
  limited=(self.path/'screen.ppm').read_bytes()
  _,commands=self.render('mesh',drag+drag,data)
  self.assertEqual(commands,[])
  self.assertEqual((self.path/'screen.ppm').read_bytes(),limited)

 def test_profile_scroll_survives_preview_and_loading(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  profile=next(iter(data['status']['bed_mesh']['profiles'].values()))
  data['status']['bed_mesh']['profiles']={str(n):profile for n in range(20)}
  drag=[{'queue_touch':[650,y,True]} for y in (430,410,390,370,350)]
  drag.append({'queue_touch':[650,350,False]})
  items,_=self.render('mesh',drag,data)
  before=next(i['rect'][1] for i in items if i['action']=='mesh:delete:0')
  for action in ('mesh:preview:3','mesh:load:3','mesh:rename:3'):
   items,_=self.render('mesh',drag+[action],data)
   after=next(i['rect'][1] for i in items if i['action']=='mesh:delete:0')
   self.assertEqual(after,before)

 def test_empty_mesh_has_one_probe_action_or_idle_instruction(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  for case,probe in [('mesh-empty',True),('mesh-empty-printing',False),('mesh-empty-busy',False)]:
   with self.subTest(case=case):
    items,commands=self.render('mesh',data=demo_snapshot.preview_case(case))
    self.assertEqual(any(i['action']=='calibrate:mesh' for i in items),probe)
    self.assertFalse(any(i['action']=='mesh:save' for i in items))
    self.assertEqual(commands,[])

 def test_mesh_saved_profiles_remain_accessible_without_active_mesh(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  for case,count in [('mesh-unloaded',3),('mesh-empty',0)]:
   with self.subTest(case=case):
    data=demo_snapshot.preview_case(case)
    items,commands=self.render('mesh',data=data)
    self.assertEqual(len([i for i in items if i['action'].startswith('mesh:delete:')]),count)
    self.assertFalse(any(i['action']=='mesh_reset' for i in items))
    self.assertEqual(commands,[])
  data=demo_snapshot.preview_case('mesh')
  profile=next(iter(data['status']['bed_mesh']['profiles'].values()))
  data['status']['bed_mesh']['profiles']={str(n):profile for n in range(20)}
  items,_=self.render('mesh',data=data)
  self.assertEqual(len([i for i in items if i['action'].startswith('mesh:delete:')]),20)
  self.assertTrue(any(i['action']=='mesh:delete:19' for i in items))
  before=next(i['rect'][1] for i in items if i['action']=='mesh:delete:0')
  drag=[{'queue_touch':[650,y,True]} for y in (430,410,390,370,350)]
  drag.append({'queue_touch':[650,350,False]})
  items,commands=self.render('mesh',drag,data)
  after=next(i['rect'][1] for i in items if i['action']=='mesh:delete:0')
  self.assertLess(after,before)
  self.assertEqual(commands,[])

 def test_mesh_rotation_does_not_hang_on_concave_or_edge_on_cells(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  for dx,dy in ((75,0),(100,100),(-300,-100),(350,100),(0,-100),(300,0),(-150,100)):
   with self.subTest(dx=dx,dy=dy):
    drag=[{'queue_touch':[300,240,True]}]
    drag += [{'queue_touch':[300+int(dx*i/10),240+int(dy*i/10),True]} for i in range(1,11)]
    drag += [{'queue_touch':[300+dx,240+dy,False]},'route:move']
    items,commands=self.render('mesh',drag,data,timeout=5)
    self.assertEqual(commands,[])
    self.assertTrue(any(i['action']=='position:X' for i in items))

 def test_mesh_demo_drag_rotates_and_reset_restores_view_without_commands(self):
  import sys
  sys.path.insert(0,str(ROOT/'developer-tools'))
  import demo_snapshot
  data=demo_snapshot.preview_case('mesh')
  self.render('mesh',data=data)
  original=(self.path/'screen.ppm').read_bytes()
  drag=[{'queue_touch':[350,245,True]},{'queue_touch':[410,260,True]},
        {'queue_touch':[450,280,True]},{'queue_touch':[450,280,False]}]
  _,commands=self.render('mesh',drag,data)
  self.assertEqual(commands,[])
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),original)
  _,commands=self.render('mesh',drag+['mesh_reset'],data)
  self.assertEqual(commands,[])
  self.assertEqual((self.path/'screen.ppm').read_bytes(),original)

 def test_move_bottom_icons_align_with_step_selector(self):
  items,_=self.render('move')
  self.assert_rect(items,'route:mesh',[555,398,105,64])
  self.assert_rect(items,'motor_toggle',[672,398,105,64])
  self.assert_rect(items,'position:X',[555,108,222,76])
  self.assert_rect(items,'position:Y',[555,192,222,76])
  self.assert_rect(items,'position:Z',[555,276,222,76])

 def test_mesh_view_hides_previous_mesh_and_actions_during_measurement(self):
  data=copy.deepcopy(self.data)
  data['status']['bed_mesh']={'probed_matrix':[[0,.1],[.2,.3]],'mesh_min':[0,0],'mesh_max':[350,350]}
  items,commands=self.render('mesh',data=data)
  self.assertTrue(any(i['action']=='calibrate:mesh' for i in items))
  self.assertEqual(commands,[])
  data['operations']=[{'id':1,'action':'calibrate','kind':'mesh','label':'Meshing','resources':['motion']}]
  items,commands=self.render('mesh',data=data)
  self.assertFalse(any(i['action'] in ('calibrate:mesh','mesh_reset') for i in items))
  self.assertEqual(commands,[])

 def test_first_frame_without_a_backend_snapshot_keeps_boot_splash(self):
  output=self.path/'screen.ppm';geometry=self.path/'geometry.json'
  subprocess.run([str(BINARY),'--assets',str(ASSETS),'--geometry',str(geometry),
                  '--snapshot',str(output)],check=True,timeout=20)
  self.assertEqual(json.loads(geometry.read_text()),[])
  self.assertTrue(output.exists())

 def test_socket_loss_has_its_own_screen_without_restart_actions(self):
  items,commands=self.render('move',[{'transport_lost':True},'restart:klipper','confirmed'])
  self.assertEqual(items,[])
  self.assertEqual(commands,[])
  items,_=self.render('move',[{'transport_lost':True},{'snapshot':self.data}])
  self.assertTrue(any(i['action'].startswith('jog:') for i in items))

 def test_backend_disconnect_releases_boot_splash_before_klipper_is_ready(self):
  data=copy.deepcopy(self.data)
  data['status']['webhooks']['state']='startup'
  output=self.path/'screen.ppm'
  subprocess.run([str(BINARY),'--assets',str(ASSETS),'--snapshot',str(output)],check=True,timeout=20)
  splash=output.read_bytes()
  self.render(actions=[{'advance_ms':20}],data=data,boot_splash=True)
  self.assertTrue(output.read_bytes()==splash,'Startup replaced the boot splash too early')
  loss=[{'advance_ms':20},{'transport_lost':True}]
  self.render(actions=loss,data=data)
  unavailable=output.read_bytes()
  self.assertTrue(unavailable!=splash)
  items,commands=self.render(actions=loss,data=data,boot_splash=True)
  self.assertTrue(output.read_bytes()==unavailable,'Expected the service unavailable screen')
  self.assertEqual((items,commands),([],[]))
  items,commands=self.render(actions=loss+[{'snapshot':self.data}],data=data,boot_splash=True)
  self.assertTrue(any(item['action']=='open_files' for item in items))
  self.assertEqual(commands,[])

 def test_reconnect_message_and_spinner_are_centered_beside_the_display(self):
  from PIL import Image, ImageChops
  output=self.path/'screen.ppm'
  loss=[{'transport_lost':True}]
  self.render(actions=loss)
  frame=Image.open(output).copy()
  content=ImageChops.difference(frame,Image.new('RGB',frame.size,frame.getpixel((0,0))))
  for region in ((0,0,340,480),(340,0,800,480)):
   bounds=content.crop(region).getbbox()
   self.assertIsNotNone(bounds)
   self.assertAlmostEqual((bounds[1]+bounds[3])/2,frame.height/2,delta=1)
  self.render(actions=loss+[{'advance_ms':300}])
  changed=ImageChops.difference(frame,Image.open(output))
  self.assertIsNotNone(changed.crop((540,268,588,316)).getbbox())
  self.assertIsNone(changed.crop((0,0,800,260)).getbbox())

 def test_service_loss_during_startup_is_distinct_from_waiting_for_klipper(self):
  from PIL import Image
  data=copy.deepcopy(self.data);data['connected']=False
  self.render(data=data)
  starting=Image.open(self.path/'screen.ppm').crop((60,230,740,290)).tobytes()
  items,commands=self.render(actions=[{'transport_lost':True}],data=data)
  lost=Image.open(self.path/'screen.ppm').crop((60,230,740,290)).tobytes()
  self.assertTrue(starting != lost)
  self.assertEqual(items,[])
  self.assertEqual(commands,[])

 def test_unloading_keeps_sidebar_and_tabs_when_connection_is_healthy(self):
  data=copy.deepcopy(self.data)
  op={'id':1,'action':'unload','label':'Unloading filament'}
  data['operation']=op;data['operations']=[op]
  items,_=self.render('filament',data=data)
  for action in ('route:home','route:files','route:settings','route:fans'):
   self.assertTrue(any(i['action']==action for i in items))

 def test_display_options_and_highlights_use_available_space(self):
  items,_=self.render('display')
  preferences=[i for i in items if i['action'].startswith('{') and json.loads(i['action']).get('action')=='preference']
  self.assertEqual(len(preferences),10)
  for item in preferences:
   payload=json.loads(item['action']);r=item['rect']
   self.assertGreaterEqual(r[3],76 if payload['key']=='accent' else 64)
   self.assertGreaterEqual(r[0],103);self.assertLessEqual(r[0]+r[2],781)
  for n,a in enumerate(preferences):
   for b in preferences[n+1:]:
    ar,br=a['rect'],b['rect']
    self.assertFalse(ar[0]<br[0]+br[2] and br[0]<ar[0]+ar[2] and ar[1]<br[1]+br[3] and br[1]<ar[1]+ar[3])

 def test_slider_knobs_fit_at_both_endpoints(self):
  from PIL import Image
  for speed in (0,1):
   data=copy.deepcopy(self.data);data['status']['fan']['speed']=speed
   self.render('fans',data=data);image=Image.open(self.path/'screen.ppm').convert('RGB')
   bright=[x for x in range(103,781) if min(image.getpixel((x,150)))>200]
   self.assertTrue(bright);self.assertGreater(min(bright),103);self.assertLess(max(bright),780)
   self.assertGreaterEqual(max(bright)-min(bright),28)

 def test_transient_preview_scenarios_render_actual_dialogs(self):
  import importlib.util
  spec=importlib.util.spec_from_file_location('demo_snapshot',ROOT/'developer-tools/demo_snapshot.py')
  demo=importlib.util.module_from_spec(spec);spec.loader.exec_module(demo)
  for name,action in [('error','error_ack'),('notice','notice_ack:1')]:
   items,commands=self.render(data=demo.preview_scenario(name))
   self.assertTrue(any(i['action']==action for i in items));self.assertEqual(commands,[])
  for name in ('loading','homing','meshing','load','unload'):
   data=demo.preview_scenario(name)
   self.assertIsInstance(data['operation'],dict)
   _,commands=self.render(data=data);self.assertEqual(commands,[])

 def test_move_targets_are_large_and_aligned(self):
  items,_=self.render('move')
  for action in ('jog:X:1','jog:Y:1','jog:Z:1','position:X','position:Y','position:Z'):
   r=next(i['rect'] for i in items if i['action']==action)
   self.assertGreaterEqual(r[2],72);self.assertEqual(r[3],76)
  step=next(i['rect'] for i in items if i['action']=='step:1')
  motors=next(i['rect'] for i in items if i['action']=='motor_toggle')
  self.assertEqual(step[1],motors[1]);self.assertEqual(step[3],motors[3])

 def test_outer_corners_are_opaque_dark_and_spinner_animates(self):
  from PIL import Image
  self.render()
  image=Image.open(self.path/'screen.ppm')
  for point in ((0,0),(799,0),(0,479),(799,479)):
   self.assertEqual(image.getpixel(point)[:3],(7,9,12))
  data=copy.deepcopy(self.data);data['operation']={'id':1,'action':'home','label':'Homing','detail':'Homing axes'}
  self.render(data=data)
  initial=Image.open(self.path/'screen.ppm').crop((20,400,68,435)).copy()
  self.render(data=data,actions=[{}]*15)
  later=Image.open(self.path/'screen.ppm').crop((20,400,68,435))
  self.assertGreater(len(set(initial.tobytes()[i:i+3] for i in range(0,len(initial.tobytes()),3))),5)
  self.assertNotEqual(initial.tobytes(),later.tobytes())

 def test_wake_touch_is_consumed_before_navigation(self):
  data=copy.deepcopy(self.data);data['platform']['asleep']=True
  items,commands=self.render(data=data,actions=[{'tap':[43,281]}])
  self.assertTrue(any(i['action']=='open_files' for i in items));self.assertEqual(commands,[])
  awake=copy.deepcopy(data);awake['platform']['asleep']=False
  items,commands=self.render(data=data,actions=[{'tap':[43,281]},{'snapshot':awake},{'tap':[43,281]}])
  self.assertTrue(any(i['action'].startswith('file_open:') for i in items))
  self.assertEqual(commands,[{'action':'files','source':'gcodes'}])

 def test_temperature_layout_is_aligned_for_off_and_numeric_targets(self):
  for heater in ('extruder','heater_bed','chamber'):
   off,_=self.render(actions=['temperature:'+heater])
   on,_=self.render(actions=['temperature:'+heater,'temp_delta:5'])
   for action in ('temp_delta:-5','temp_input','temp_delta:5','temp_set','close'):
    before=next(i['rect'] for i in off if i['action']==action)
    after=next(i['rect'] for i in on if i['action']==action)
    self.assertEqual(before,after)
   left=next(i['rect'] for i in off if i['action']=='temp_delta:-5')
   middle=next(i['rect'] for i in off if i['action']=='temp_input')
   right=next(i['rect'] for i in off if i['action']=='temp_delta:5')
   self.assertEqual(left[1:],right[1:])
   self.assertEqual(left[1],middle[1]);self.assertEqual(left[3],middle[3])

 def test_print_watch_interrupts_software_settings_with_retry(self):
  reason='Bed debris detected; clear the bed and retry homing'
  with mock.patch.object(self.service,'execute',side_effect=RuntimeError(reason)):
   self.service.run_operation({'action':'home'},1)
  self.service.merge_display_status({'print_watch':{'blocked':True,'reason':reason}},10)
  blocked=self.service.snapshot()
  blocked['first_run']['required']=False
  items,commands=self.render('software',actions=[{'snapshot':blocked}])
  self.assertTrue(any(item['action']=='gcode_prompt_button:0' for item in items))
  self.assertFalse(any(item['action']=='close' for item in items))
  self.assertEqual(commands,[])

 def test_suspended_start_has_retry_and_confirmed_cancel_after_web_close(self):
  self.service.merge_display_status({'print_watch':{'blocked':True,'startup_retry_pending':True},
                                     'print_stats':{'state':'paused'}},10)
  self.service.stream_message({'method':'notify_gcode_response','params':['// action:prompt_end']})
  data=self.service.snapshot()
  data['first_run']['required']=False
  items,commands=self.render('bed_debris',data=data,actions=['gcode_prompt_button:0'])
  self.assertTrue(any(item['action']=='cancel_print' for item in items))
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':data['gcode_prompt']['id'],'index':0}])
  _,commands=self.render('bed_debris',data=data,actions=['cancel_print','confirmed'])
  self.assertEqual(commands,[{'action':'cancel','confirm':True}])
  data['status']['print_stats']['state']='cancelled'
  items,_=self.render('bed_debris',data=data)
  self.assertFalse(any(item['action']=='cancel_print' for item in items))

 def test_bed_warning_allows_disabling_detection_without_retrying(self):
  data=copy.deepcopy(self.data)
  data['status']['bed_inspection']={'blocked':True,'reason':'Bed debris detected'}
  data['software_controls']['bed_debris']={'available':True,'enabled':True,'pending':False}
  self.service.merge_display_status({'print_watch':{'blocked':True}},10)
  data['gcode_prompt']=self.service.snapshot()['gcode_prompt']
  _,commands=self.render('print_watch',data=data,actions=['bed_debris_toggle'])
  self.assertEqual(commands,[{'action':'print_watch_set','feature':'bed_debris','enabled':False}])
  items,commands=self.render('bed_debris',data=data,
      actions=['route:settings','route:software','route:print_watch','bed_debris_toggle'])
  self.assertEqual(commands,[{'action':'print_watch_set','feature':'bed_debris','enabled':False}])
  self.assertTrue(any(i['action']=='bed_debris_toggle' for i in items))
  data['software_controls']['bed_debris']['pending']=True
  _,commands=self.render('print_watch',data=data,actions=['bed_debris_toggle'])
  self.assertEqual(commands,[])

 def test_bed_warning_cancel_homing_and_return_to_home(self):
  data=copy.deepcopy(self.data)
  self.service.merge_display_status({'print_watch':{'blocked':True}},10)
  data['status']['bed_inspection']={'blocked':True}
  data['gcode_prompt']=self.service.snapshot()['gcode_prompt']
  prompt=data['gcode_prompt']
  index=next(i for i,b in enumerate(prompt['buttons']) if b['script']=='CANCEL_BED_INSPECTION')
  action='gcode_prompt_button:'+str(index)
  items,commands=self.render('bed_debris',data=data,actions=[action])
  self.assertTrue(any(i['action']==action and i['enabled'] for i in items))
  self.assertEqual({i['action'] for i in items if i['action'].startswith('gcode_prompt_button:')},
                   {'gcode_prompt_button:0',action})
  self.assertFalse(any(i['action'] in ('route:print_watch','bed_debris_toggle') for i in items))
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':prompt['id'],'index':index}])
  cleared=copy.deepcopy(data)
  cleared['status']['bed_inspection']['blocked']=False
  cleared['gcode_prompt']=None
  items,commands=self.render('bed_debris',data=data,actions=[{'snapshot':cleared}])
  self.assertTrue(any(i['action']=='home_filament_strip' for i in items))
  self.assertFalse(any(i['action'].startswith('gcode_prompt_button:') for i in items))
  data['gcode_prompt']['busy']=True
  _,commands=self.render('bed_debris',data=data,actions=[action])
  self.assertEqual(commands,[])

 def test_gcode_prompt_has_retry_without_close(self):
  data=copy.deepcopy(self.data)
  data['status']['bed_inspection']={'blocked':True,'reason':'Bed debris detected'}
  data['gcode_prompt']={'id':7,'title':'Bed debris detected',
   'detail':'Remove the object from the bed before retrying homing.',
   'buttons':[{'label':'Retry homing','script':'RETRY_BED_INSPECTION','style':'primary'}]}
  items,commands=self.render('bed_debris',data=data)
  self.assertTrue(any(item['action']=='gcode_prompt_button:0' for item in items))
  self.assertFalse(any(item['action']=='close' for item in items))
  clean=(self.path/'screen.ppm').read_bytes()
  data['gcode_prompt']['error']='Wait for bed inspection to end'
  items,_=self.render('bed_debris',data=data)
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),clean)
  self.assertTrue(any(item['action']=='gcode_prompt_button:0' for item in items))
  _,commands=self.render('bed_debris',data=data,actions=['gcode_prompt_button:0'])
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':7,'index':0}])

 def test_cleared_alerts_do_not_return_after_failed_package_update(self):
  for route in ('bed_debris','failed_print','no_extrusion'):
   with self.subTest(route=route):
    blocked=copy.deepcopy(self.data)
    if route=='bed_debris':
     blocked['status']['bed_inspection']={'blocked':True}
    else:
     blocked['status']['print_watch']={
         'failed_prompt_active' if route=='failed_print' else 'no_extrusion_prompt_active':True}
    updating=copy.deepcopy(self.data)
    updating['package_updating']=True
    failed=copy.deepcopy(self.data)
    failed['software']={'connected':True,'package_result':'Package update failed'}
    steps=['route:settings','route:system','route:update',{'snapshot':updating},
           {'snapshot':failed},'back','back','back']
    items,commands=self.render(route,steps,blocked)
    self.assertIn('open_files',{i['action'] for i in items})
    self.assertFalse({'gcode_prompt_button:0','failed_print_continue'} &
                     {i['action'] for i in items})
    self.assertEqual(commands,[])

 def test_replaced_print_alert_is_removed_from_back_history(self):
  failed=copy.deepcopy(self.data)
  failed['status']['print_watch']={'failed_prompt_active':True}
  extrusion=copy.deepcopy(self.data)
  extrusion['status']['print_watch']={'no_extrusion_prompt_active':True}
  steps=['route:settings',{'snapshot':extrusion},'route:system',
         {'snapshot':self.data},'back','back']
  items,commands=self.render('failed_print',steps,failed)
  self.assertIn('open_files',{i['action'] for i in items})
  self.assertNotIn('failed_print_continue',{i['action'] for i in items})
  self.assertEqual(commands,[])

 def test_inactive_alert_routes_cannot_display_an_action_screen(self):
  for route in ('bed_debris','failed_print','no_extrusion'):
   with self.subTest(route=route):
    items,commands=self.render(actions=['route:'+route])
    self.assertIn('open_files',{i['action'] for i in items})
    self.assertFalse({'gcode_prompt_button:0','failed_print_continue'} &
                     {i['action'] for i in items})
    self.assertEqual(commands,[])

 def test_ended_gcode_prompt_does_not_close_a_replacement_dialog(self):
  prompt=copy.deepcopy(self.data)
  prompt['gcode_prompt']={'id':7,'title':'Check printer','detail':'Check filament',
                        'buttons':[{'label':'Continue','script':'RESUME'}]}
  steps=['route:restart','restart:klipper',{'snapshot':self.data}]
  items,commands=self.render(actions=steps,data=prompt)
  self.assertIn('confirmed',{i['action'] for i in items})
  self.assertEqual(commands,[])

 def test_withdrawn_notices_close_their_own_dialog(self):
  for filament in (False,True):
   with self.subTest(filament=filament):
    data=copy.deepcopy(self.data)
    notice={'id':1,'title':'Operation failed','detail':'Test notice'}
    if filament:notice['filament_slot']='A'
    data['notices']=[notice]
    items,commands=self.render(actions=[{'snapshot':self.data}],data=data)
    self.assertFalse(any(i['action'].startswith(('notice_ack:','filament_notice:')) for i in items))
    self.assertEqual(commands,[])
    replacement=['route:restart','restart:klipper',{'snapshot':self.data}]
    items,commands=self.render(actions=replacement,data=data)
    self.assertIn('confirmed',{i['action'] for i in items})
    self.assertEqual(commands,[])

 def test_reconnected_notifications_with_reused_ids_replace_old_content(self):
  for key in ('notices','gcode_prompt'):
   with self.subTest(key=key):
    data=copy.deepcopy(self.data)
    message={'id':1,'title':'Old notification','detail':'Old details',
             'buttons':[{'label':'Continue','script':'RESUME'}]}
    data[key]=[message] if key=='notices' else message
    self.render(data=data)
    original=(self.path/'screen.ppm').read_bytes()
    changed=copy.deepcopy(data)
    changed['session']='replacement-backend'
    message=changed[key][0] if key=='notices' else changed[key]
    message.update(title='New notification',detail='New details')
    self.render(actions=[{'snapshot':changed}],data=data)
    self.assertNotEqual((self.path/'screen.ppm').read_bytes(),original)

 def test_unacknowledged_notice_returns_after_gcode_prompt_ends(self):
  for filament in (False,True):
   with self.subTest(filament=filament):
    data=copy.deepcopy(self.data)
    notice={'id':1,'title':'Operation failed','detail':'Test notice'}
    if filament:notice['filament_slot']='A'
    data['notices']=[notice]
    prompt=copy.deepcopy(data)
    prompt['gcode_prompt']={'id':7,'title':'Check printer','detail':'Check filament',
                          'buttons':[{'label':'Continue','script':'RESUME'}]}
    items,commands=self.render(actions=[{'snapshot':prompt},{'snapshot':data}],data=data)
    prefix='filament_notice:' if filament else 'notice_ack:'
    self.assertTrue(any(i['action'].startswith(prefix) for i in items))
    self.assertEqual(commands,[])

 def test_manual_external_pause_shows_xy_after_parking(self):
  import action_policy
  data=copy.deepcopy(self.data)
  status=data['status']
  status['print_stats']['state']='paused'
  status['k2_cfs'].update(fitted=False,active_slot=None)
  status['toolhead']['homed_axes']='xyz'
  status['print_watch']={'paused_service':'unavailable'}
  data['availability']=action_policy.availability(status,True,())
  parked=copy.deepcopy(data)
  parked['status']['print_watch']['paused_service']='xy'
  parked['availability']=action_policy.availability(parked['status'],True,())
  for ready in (False,True):
   steps=['route:move']+([{'snapshot':parked}] if ready else [])
   items,_=self.render('home',steps,data)
   controls={i['action']:i['enabled'] for i in items}
   for key in ('jog:X:1','jog:Y:1','position:X','position:Y'):
    self.assertEqual(controls[key],ready,key)
   for key in ('jog:Z:1','position:Z','motor_toggle','extrude:1'):
    self.assertFalse(controls.get(key),key)
  items,commands=self.render('move',['jog:X:1'],parked)
  self.assertEqual(commands[0]['action'],'jog')
  change=copy.deepcopy(parked)
  self.service.gcode_prompts.restore_filament(dict(kind='change',title='Change filament',
    detail='Change filament.',start=False,ready=False))
  change['gcode_prompt']=self.service.gcode_prompts.current
  items,commands=self.render('failed_print',['route:move','jog:Y:1'],change)
  self.assertEqual(commands,[{'action':'jog','axis':'Y','value':10}])
  controls={i['action']:i['enabled'] for i in items}
  self.assertTrue(controls['route:failed_print'])
  for key in ('jog:Z:1','motor_toggle','extrude:1'):
   self.assertFalse(controls.get(key),key)
  for state,fitted in (('printing',False),):
   status['print_stats']['state']=state
   status['k2_cfs']['fitted']=fitted
   items,_=self.render('move',data=data)
   self.assertNotIn('jog:X:1',[i['action'] for i in items])

 def test_ordinary_pause_move_page_allows_same_controls_for_both_source_modes(self):
  import action_policy
  for fitted in (False,True):
   for ready in (False,True):
    with self.subTest(fitted=fitted,ready=ready):
     data=copy.deepcopy(self.data)
     status=data['status']
     status['print_stats']['state']='paused'
     status['k2_cfs']['fitted']=fitted
     status['toolhead']['homed_axes']='xyz'
     status['extruder'].update(can_extrude=True,temperature=210)
     status['print_watch']={'paused_service':'motion' if ready else 'unavailable'}
     data['availability']=action_policy.availability(status,True,())
     items,commands=self.render('move',data=data)
     controls={i['action']:i['enabled'] for i in items}
     for key in ('jog:X:1','jog:Y:1','position:X','position:Y','extrude:1'):
      self.assertEqual(controls.get(key),ready,key)
     for key in ('jog:Z:1','position:Z','motor_toggle'):
      self.assertFalse(controls.get(key),key)
     self.assertEqual(commands,[])

 def test_failed_print_pause_move_page_inspection_respects_backend_capability(self):
  import action_policy
  data=copy.deepcopy(self.data)
  status=data['status']
  status['print_stats']={'state':'paused','filename':'part.gcode'}
  status['toolhead']['homed_axes']='xyz'
  status['extruder'].update(can_extrude=True,temperature=210)
  status['print_watch']={'print_active':True,'failed_prompt_active':True,'paused_service':'unavailable'}
  data['gcode_prompt']={'id':8,'title':'Print needs attention','detail':'Check the print.',
    'buttons':[{'label':'Continue print','script':'RESUME'},{'label':'Cancel print','script':'CANCEL_PRINT'}]}
  data['availability']=action_policy.availability(status,True,())
  for capability in ('unavailable','xy','motion'):
   with self.subTest(capability=capability):
    next_data=copy.deepcopy(data)
    next_data['status']['print_watch']['paused_service']=capability
    next_data['availability']=action_policy.availability(next_data['status'],True,())
    ready=capability!='unavailable'
    items,commands=self.render('failed_print',['route:move',{'snapshot':next_data},'jog:X:1'],data)
    controls={i['action']:i['enabled'] for i in items}
    self.assertTrue(controls['route:failed_print'])
    for action in ('jog:X:1','jog:Y:1','position:X','position:Y'):
     self.assertEqual(controls[action],ready,action)
    for action in ('jog:Z:1','position:Z','motor_toggle','route:heat','route:filament',
                   '{"action":"home","axis":"XY"}',
                   '{"action":"home","axis":"Z"}'):
     self.assertFalse(controls[action],action)
    self.assertEqual(commands,[{'action':'jog','axis':'X','value':10}] if ready else [])
    for action in ('extrude:1','extrude:-1','temperature:extruder'):
     self.assertEqual(controls[action],capability=='motion',action)
    _,commands=self.render('failed_print',['route:move',{'snapshot':next_data},'extrude:-1'],data)
    self.assertEqual(commands,[{'action':'extrude','value':-10}] if capability=='motion' else [])
    # The sidebar's printer shortcut must still lead directly to the Move page
    # even when another printer tab was selected before the failure.
    items,_=self.render('filament',[{'snapshot':next_data}],self.data)
    self.assertTrue(next(i['enabled'] for i in items if i['action']=='route:move'))
  settled=copy.deepcopy(data)
  settled['status']['print_watch']['paused_service']='motion'
  settled['availability']=action_policy.availability(settled['status'],True,())
  for state,blocked in (('printing',False),('paused',True)):
   denied=copy.deepcopy(settled)
   denied['status']['print_stats']['state']=state
   denied['status']['bed_inspection']={'blocked':blocked}
   denied['availability']=action_policy.availability(denied['status'],True,())
   items,commands=self.render('failed_print',['route:move','jog:X:1'],denied)
   self.assertFalse(any(i['action']=='jog:X:1' and i['enabled'] for i in items))
   self.assertEqual(commands,[])
  items,commands=self.render('failed_print',['route:move',{'snapshot':settled},'position:X',
                  {'snapshot':data},'number:Set'],data)
  self.assertFalse(any(i['action']=='position:X' and i['enabled'] for i in items))
  self.assertFalse(any(i['action']=='number:Set' and i['enabled'] for i in items))
  self.assertEqual(commands,[])

 def test_failed_cfs_recovery_uses_common_move_controls_but_not_filament_operations(self):
  import action_policy
  data=copy.deepcopy(self.data)
  status=data['status']
  status['print_stats']={'state':'paused','filename':'part.gcode'}
  status['toolhead']['homed_axes']='xyz'
  status['extruder'].update(can_extrude=True,temperature=210)
  status['box']={'operation':{'state':'failed'},'recovery':{'blocked':True}}
  status['k2_cfs'].update(print_locked_slots=[],rfid_supported=True)
  status['filament_switch_sensor filament_sensor']['filament_detected']=False
  for capability in ('unavailable','xy','motion'):
   with self.subTest(capability=capability):
    status['print_watch']={'paused_service':capability}
    data['availability']=action_policy.availability(status,True,())
    items,commands=self.render('move',['extrude:1'],data)
    controls={i['action']:i['enabled'] for i in items}
    for key in ('jog:X:1','position:Y'):
     self.assertEqual(controls[key],capability!='unavailable',key)
    for key in ('extrude:1','extrude:-1','temperature:extruder'):
     self.assertEqual(controls[key],capability=='motion',key)
    for key in ('jog:Z:1','position:Z','motor_toggle'):
     self.assertFalse(controls[key],key)
    self.assertEqual(commands,[{'action':'extrude','value':10}] if capability=='motion' else [])
    items,commands=self.render('filament',['slot:B','load','unload','edit_slot','rfid_refresh:B'],data)
    controls={i['action']:i['enabled'] for i in items}
    for key in ('load','unload','edit_slot','rfid_refresh:B'):
     self.assertFalse(controls.get(key),key)
    self.assertEqual(commands,[])

 def test_no_extrusion_prompt_opens_its_screen_and_uses_klipper_buttons(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['print_stats']={'state':'paused','filename':'part.gcode'}
  data['status']['print_watch']={'print_active':True,'no_extrusion_prompt_active':True}
  data['gcode_prompt']={'id':9,'title':'Filament may not be extruding',
   "detail":"Oh-oh… It looks like filament isn't extruding as expected. "
            'Check whether the nozzle or extruder is blocked.',
   'buttons':[{'label':'Continue print','script':'RESUME','style':'primary'},
              {'label':'Cancel print','script':'CANCEL_PRINT','style':'error'}]}
  items,_=self.render('home',actions=[{'snapshot':data}])
  actions={item['action'] for item in items}
  self.assertIn('route:no_extrusion',actions)
  self.assertIn('failed_print_continue',actions)
  self.assertNotIn('route:objects',actions)
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='route:move'))
  data['status']['toolhead']['homed_axes']='xyz'
  data['status']['extruder'].update(can_extrude=True,temperature=210)
  parking=copy.deepcopy(data)
  parking['gcode_prompt']=None
  parking['status']['print_watch']={'no_extrusion_parking':True,'paused_service':'unavailable'}
  parking['availability']=action_policy.availability(parking['status'],True,())
  items,_=self.render('home',actions=['route:move'],data=parking)
  controls={item['action']:item['enabled'] for item in items}
  self.assertTrue(controls['temperature:extruder'])
  self.assertFalse(controls['jog:X:1'])
  for parked in (False,True):
   data['status']['print_watch']['paused_service']='motion' if parked else 'unavailable'
   data['availability']=action_policy.availability(data['status'],True,())
   items,_=self.render('no_extrusion',actions=['route:move'],data=data)
   controls={item['action']:item['enabled'] for item in items}
   self.assertTrue(controls['temperature:extruder'])
   for key in ('jog:X:1','jog:Y:1','position:X','position:Y','extrude:1'):
    self.assertEqual(controls[key],parked,key)
   for key in ('jog:Z:1','position:Z','motor_toggle','route:heat','route:filament'):
    self.assertFalse(controls[key],key)
  _,commands=self.render('no_extrusion',actions=['failed_print_continue'],data=data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':9,'index':0}])
  _,commands=self.render('no_extrusion',actions=['failed_print_cancel','confirmed'],data=data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':9,'index':1}])
  resumed=copy.deepcopy(data)
  resumed['status']['print_watch']['no_extrusion_prompt_active']=False
  resumed['status']['print_stats']['state']='printing'
  resumed['gcode_prompt']=None
  items,_=self.render('no_extrusion',actions=[{'snapshot':resumed}],data=data)
  self.assertFalse(any(item['action']=='failed_print_continue' for item in items))

 def test_move_reentry_has_no_availability_flash_and_defers_absolute_editor(self):
  service=self.service
  service.submit({'action':'view','page':'move'})
  coords={'gcode_move':{'position':[225,345,179.97],'gcode_position':[225,345,179.97]},
          'toolhead':{'homed_axes':'xyz','position':[225,345,179.97]},
          'motion_report':{'live_position':[225,345,179.97]}}
  service.merge_display_status(coords,100)
  initial=service.snapshot();initial['first_run']['required']=False
  service.submit({'action':'view','page':'home'})
  home=service.snapshot();home['first_run']['required']=False
  service.submit({'action':'view','page':'move'})
  first=service.snapshot();first['first_run']['required']=False
  fresh=copy.deepcopy(coords)
  fresh['gcode_move']['position'][0]=226
  fresh['gcode_move']['gcode_position'][0]=226
  service.merge_display_status(fresh,101)
  next_frame=service.snapshot();next_frame['first_run']['required']=False
  nav=['route:home',{'snapshot':home},'route:move',{'snapshot':first}]
  for steps in (nav, nav+[{'snapshot':next_frame}]):
   items,_=self.render('move',actions=steps,data=initial)
   for action in ('jog:X:1','jog:Y:1','jog:Z:1','position:X','position:Y','position:Z','temperature:extruder'):
    self.assertTrue(next(i['enabled'] for i in items if i['action']==action),action)
  missing,cmd=self.render('move',actions=nav+['position:X'],data=initial)
  self.assertFalse(any(i['action'].startswith('number:') for i in missing))
  self.assertEqual(cmd,[])
  ready,cmd=self.render('move',actions=nav+['position:X',{'snapshot':next_frame}],data=initial)
  self.assertTrue(any(i['action'].startswith('number:') for i in ready))
  self.assertEqual(cmd,[])
  _,cmd=self.render('move',actions=nav+['position:X',{'snapshot':next_frame},'number:Set'],data=initial)
  self.assertEqual(cmd,[{'action':'position','axis':'X','value':226}])
  later,cmd=self.render('move',actions=nav+['position:X','route:home',{'snapshot':next_frame},'route:move'],data=initial)
  self.assertFalse(any(i['action'].startswith('number:') for i in later))
  self.assertEqual(cmd,[])
  import action_policy
  blocked=copy.deepcopy(first)
  blocked['status']['toolhead']['homed_axes']=''
  blocked['availability']=action_policy.availability(blocked['status'],True,())
  items,cmd=self.render('move',actions=nav+['position:X',{'snapshot':blocked}],data=initial)
  self.assertFalse(any(i['enabled'] and i['action'].startswith(('jog:','position:')) for i in items))
  self.assertEqual(cmd,[])
  items,cmd=self.render('move',actions=nav+['position:X',{'snapshot':blocked},{'snapshot':next_frame}],data=initial)
  self.assertFalse(any(i['action'].startswith('number:') for i in items))
  self.assertEqual(cmd,[])

 def test_failed_print_actions_and_object_picker(self):
  data=copy.deepcopy(self.data)
  data['status']['print_stats']={'state':'paused','filename':'part.gcode'}
  data['status']['exclude_object']={'objects':[{'name':'Part_1','polygon':[[40,75],[90,75],[90,225],[40,225]]},
     {'name':'Part_2','polygon':[[125,75],[175,75],[175,225],[125,225]]}], 'excluded_objects':[]}
  data['gcode_prompt']={'id':8,'title':'Print needs attention',
   'detail':'Something appears to have gone wrong with the print. Check it before continuing.',
   'buttons':[{'label':'Continue print','script':'RESUME','style':'primary'},
              {'label':'Cancel print','script':'CANCEL_PRINT','style':'error'}]}
  items,_=self.render('failed_print',data=data)
  for action in ('failed_print_continue','failed_print_cancel','route:objects'):
   self.assertTrue(any(item['action']==action for item in items),action)
  self.assertTrue(any(item['action']=='route:failed_print' for item in items))
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='route:files'))
  _,commands=self.render('failed_print',actions=['failed_print_continue'],data=data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':8,'index':0}])
  _,commands=self.render('failed_print',actions=['failed_print_cancel','confirmed'],data=data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':8,'index':1}])
  items,commands=self.render('failed_print',actions=['route:objects'],data=data)
  self.assertTrue(any(item['action']=='back' for item in items))
  self.assertTrue(any(item['action']=='route:failed_print' for item in items))
  self.assertEqual(commands,[])
  items,_=self.render('failed_print',actions=['route:objects','back'],data=data)
  self.assertTrue(any(item['action']=='failed_print_continue' for item in items))
  items,_=self.render('failed_print',actions=['route:move'],data=data)
  self.assertTrue(any(item['action']=='route:failed_print' for item in items))
  self.assertFalse(any(item['action']=='failed_print_continue' for item in items))
  _,commands=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},
                                                 'exclude','confirmed'],data=data)
  self.assertIn({'action':'exclude','names':['Part_1'],'confirm':True},commands)
  completed=copy.deepcopy(data)
  completed['results']=[{'id':900,'action':'exclude','success':True}]
  completed['result']=completed['results'][0]
  items,_=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},
                                              'exclude','confirmed',{'snapshot':completed}],data=data)
  self.assertTrue(any(item['action']=='failed_print_continue' for item in items))
  failed=copy.deepcopy(data)
  failed['results']=[{'id':901,'action':'exclude','success':False,'error':'Object unavailable'}]
  failed['result']=failed['results'][0]
  items,_=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},
                                              'exclude','confirmed',{'snapshot':failed}],data=data)
  self.assertTrue(any(item['action']=='back' for item in items))
  self.assertFalse(any(item['action']=='failed_print_continue' for item in items))
  multiple=copy.deepcopy(data)
  completed_multiple=copy.deepcopy(multiple)
  completed_multiple['results']=[{'id':902,'action':'cancel','success':True}]
  completed_multiple['result']=completed_multiple['results'][0]
  items,commands=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},
      {'tap':[415,190]},'exclude','confirmed',{'snapshot':completed_multiple}],data=multiple)
  self.assertIn({'action':'cancel','exclude_names':['Part_1','Part_2'],'filename':'part.gcode','confirm':True},commands)
  _,commands=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},
      {'tap':[415,190]},'exclude','close'],data=multiple)
  self.assertEqual(commands,[])
  single=copy.deepcopy(data)
  single['status']['exclude_object']['excluded_objects']=['Part_2']
  _,commands=self.render('failed_print',actions=['route:objects',{'tap':[310,190]},'exclude','confirmed'],data=single)
  self.assertIn({'action':'cancel','exclude_names':['Part_1'],'filename':'part.gcode','confirm':True},commands)
  items,_=self.render('failed_print',actions=['route:home'],data=data)
  self.assertTrue(any(item['action']=='route:failed_print' for item in items))
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='home_fans'))
  self.assertFalse(next(item['enabled'] for item in items if item['action']=='{"action":"resume"}'))
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='cancel_print'))
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='route:settings'))
  items,_=self.render('failed_print',actions=['route:home','route:failed_print'],data=data)
  self.assertTrue(any(item['action']=='failed_print_continue' for item in items))
  ended=copy.deepcopy(data)
  ended['gcode_prompt']=None
  ended['status']['print_stats']['state']='complete'
  items,_=self.render('failed_print',actions=['route:objects',{'snapshot':ended}],data=data)
  self.assertFalse(any(item['action']=='route:failed_print' for item in items))
  self.assertTrue(any(item['action']=='open_files' for item in items))
  data['status']['exclude_object']['objects']=[]
  items,_=self.render('failed_print',data=data)
  self.assertFalse(any(item['action']=='route:objects' for item in items))

 def test_last_printable_object_confirmation(self):
  data=copy.deepcopy(self.data)
  data['status']['print_stats']={'state':'printing','filename':'Cube.gcode'}
  data['status']['exclude_object']={'objects':[{'name':'Cube','polygon':[[40,75],[90,75],[90,225],[40,225]]}],
                                    'excluded_objects':[]}
  actions=[{'tap':[310,190]},'exclude']
  items,commands=self.render('objects',actions=actions,data=data)
  self.assertEqual(commands,[])
  self.assertTrue(any(item['action']=='confirmed' for item in items))
  _,commands=self.render('objects',actions=actions+['close'],data=data)
  self.assertEqual(commands,[])
  _,commands=self.render('objects',actions=actions+['confirmed'],data=data)
  self.assertEqual(commands,[{'action':'cancel','exclude_names':['Cube'],'filename':'Cube.gcode','confirm':True}])
  # A name-only late definition is not proof of the final printable set.
  data['status']['exclude_object']['objects'].append({'name':'Late'})
  data['status']['exclude_object']['excluded_objects']=['Late']
  _,commands=self.render('objects',actions=actions+['confirmed'],data=data)
  self.assertEqual(commands,[{'action':'exclude','names':['Cube'],'confirm':True}])

 def test_printer_unavailable_shows_eight_lines_without_scrolling(self):
  from PIL import Image
  fault={'state':'shutdown','state_message':'MCU shutdown\n'*7}
  self.data['status']['webhooks']=fault
  def message_pixels():
   self.render('printer_status',data=self.data)
   with Image.open(self.path/'screen.ppm') as screen:
    return hashlib.sha256(screen.crop((385,120,765,363)).tobytes()).digest()
  first_seven=message_pixels()
  fault['state_message']+='Restart required'
  self.assertNotEqual(first_seven,message_pixels())

 def test_status_screens_share_printer_art_with_distinct_overlays(self):
  from PIL import Image
  debris=copy.deepcopy(self.data)
  debris['status']['bed_inspection']={'blocked':True,'reason':'Bed debris detected'}
  debris['gcode_prompt']={'id':7,'title':'Bed debris detected',
   'detail':'Remove the object from the bed before retrying homing.',
   'buttons':[{'label':'Retry homing','script':'RETRY_BED_INSPECTION','style':'primary'}]}
  self.render('bed_debris',data=debris)
  bed=Image.open(self.path/'screen.ppm').copy()
  unavailable=copy.deepcopy(self.data)
  unavailable['status']['webhooks']={'state':'shutdown','state_message':'Printer controller stopped'}
  self.render('printer_status',data=unavailable)
  lost=Image.open(self.path/'screen.ppm').copy()
  # Compare the printer frame above either overlay. The lower region is
  # intentionally different because each status adds its own symbol.
  self.assertEqual(bed.crop((115,84,357,140)).tobytes(),
                   lost.crop((115,84,357,140)).tobytes())
  self.assertNotEqual(bed.crop((200,190,270,280)).tobytes(),
                      lost.crop((200,190,270,280)).tobytes())

 def test_manual_extrusion_uses_distance_without_cfs_load(self):
  data=copy.deepcopy(self.data);data['status']['extruder'].update(temperature=210,can_extrude=True)
  _,commands=self.render('move',['step:1',{'tap':[483,314]}],data=data)
  self.assertEqual(commands,[{'action':'extrude','value':1}])
  _,commands=self.render('move',['step:1',{'tap':[483,146]}],data=data)
  self.assertEqual(commands,[{'action':'extrude','value':-1}])
  items,_=self.render('move',data=data)
  self.assertTrue(any(i['action']=='{"action":"home","axis":"XY"}' for i in items))
  self.assertTrue(any(i['action']=='{"action":"home","axis":"Z"}' for i in items))

 def test_manual_extrusion_controls_refresh_when_nozzle_becomes_ready(self):
  cold=copy.deepcopy(self.data);cold['status']['extruder'].update(temperature=29,can_extrude=False)
  items,_=self.render('move',data=cold)
  self.assertFalse(any(i['action'].startswith('extrude:') for i in items))
  hot=copy.deepcopy(cold);hot['status']['extruder'].update(temperature=210,can_extrude=True)
  items,commands=self.render('move',[{'snapshot':hot}],data=cold)
  self.assertTrue(any(i['action']=='extrude:1' for i in items));self.assertEqual(commands,[])
  items,_=self.render('move',['step:100'],data=hot)
  self.assertFalse(any(i['action'].startswith('extrude:') for i in items))

 def test_temperature_cancel_and_valid_command(self):
  _,commands=self.render(actions=['temperature:extruder','number:Cancel'])
  # Direct close and the real Cancel button both dismiss without actuation.
  _,commands=self.render(actions=['temperature:extruder','close'])
  self.assertEqual(commands,[])
  _,commands=self.render(actions=['temperature:extruder','temp_input','number:3','number:5','number:0','number:Set'])
  self.assertEqual(commands,[{'action':'temperature','heater':'extruder','value':350}])

 def test_numeric_limits_reject_out_of_range_and_nan_text(self):
  _,commands=self.render(actions=['temperature:extruder','temp_input','number:3','number:5','number:1','number:Set'])
  self.assertEqual(commands,[])

 def test_unsaved_material_navigation_preserves_draft_until_discard(self):
  items,_=self.render('filament',['edit_slot','route:colors','color:800080','route:home'])
  self.assertTrue(any(item['action']=='confirmed' for item in items))
  items,commands=self.render('filament',['edit_slot','route:colors','color:800080','route:home','confirmed'])
  self.assertEqual(commands,[])
  self.assertTrue(any(item['action']=='open_files' for item in items))

 def test_discarding_unsaved_filament_edits_keeps_recovery_and_settings_reachable(self):
  lost=copy.deepcopy(self.data);lost['connected']=False
  shutdown=copy.deepcopy(self.data);shutdown['status']['webhooks']['state']='shutdown'
  for state in (lost,shutdown):
   for page in ('edit','materials','colors'):
    with self.subTest(state=state['connected'],page=page):
     steps=['edit_slot','route:colors','color:800080','route:'+page,{'snapshot':state}]
     items,commands=self.render('filament',steps+['route:settings','close','route:settings','confirmed'])
     self.assertIn('route:display',{item['action'] for item in items})
     self.assertEqual(commands,[])
     items,commands=self.render('filament',steps+['route:printer_status','confirmed'])
     self.assertIn('restart:firmware',{item['action'] for item in items})
     self.assertEqual(commands,[])

 def test_mapping_uses_header_space_and_retains_footer_navigation(self):
  items,_=self.render('file',['review_mapping'])
  self.assertFalse(any(item['action']=='back' and item['rect'][1]<80 for item in items))
  pick=next(item for item in items if item['action']=='mapping_pick:0')
  self.assertLess(pick['rect'][1],40)
  self.assertTrue(any(item['action']=='start_print' for item in items))
  self.assertTrue(any(item['action']=='back' and item['rect'][1]>380 for item in items))

 def test_mapping_defaults_and_back_preserve_selection(self):
  _,commands=self.render('file',['review_mapping','mapping_pick:0','mapping_set:A','back','review_mapping','start_print'])
  self.assertEqual(commands,[{'action':'start','path':'part.gcode','mapping':{'0':'A'},'calibrate':False}])

 def test_external_sensor_and_primed_icons_follow_live_status(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs'].update(fitted=False,active_slot=None)
  data['cfs_units']=0
  data['status']['box']={'external_primed':False}
  data['status']['filament_switch_sensor filament_sensor']['filament_detected']=True
  data['slots']=[dict(slot='E',type='PLA',color='5035CE')]
  def indicator(actions):
   _,commands=self.render('filament',actions,data)
   self.assertFalse(commands)
   with Image.open(self.path/'screen.ppm') as screen:
    return tuple(screen.crop((386,y,412,y+24)).convert('L').getextrema()[1]>200
                 for y in (276,306))
  self.assertEqual(indicator([]),(True,False))
  primed=copy.deepcopy(data)
  primed['status']['box']['external_primed']=True
  self.assertEqual(indicator([{'snapshot':primed}]),(True,True))
  removed=copy.deepcopy(primed)
  removed['status']['filament_switch_sensor filament_sensor']['filament_detected']=False
  self.assertEqual(indicator([{'snapshot':primed},{'snapshot':removed}]),(False,False))

  def home_tile(actions):
   _,commands=self.render('home',actions,data)
   self.assertFalse(commands)
   with Image.open(self.path/'screen.ppm') as screen:
    return screen.crop((591,289,781,369))
  empty=copy.deepcopy(data)
  empty['slots']=[dict(slot='E',type='',color='')]
  empty['status']['filament_switch_sensor filament_sensor']['filament_detected']=False
  blank=home_tile([{'snapshot':empty}])
  profile=home_tile([])
  loaded=home_tile([{'snapshot':primed}])
  cleared=home_tile([{'snapshot':primed},{'snapshot':removed}])
  # The reel stays centered even when the material replaces the placeholder.
  for tile in (blank,profile):
   rim=tile.crop((0,0,46,80)).convert('L').point(lambda v:255 if v>100 else 0).getbbox()
   self.assertIsNotNone(rim)
   self.assertAlmostEqual((rim[1]+rim[3])/2,40,delta=1)
  branded=copy.deepcopy(data)
  branded['slots'][0]['name']='Creality Hyper PLA'
  self.assertEqual(home_tile([{'snapshot':branded}]).tobytes(),profile.tobytes())
  # Only the nozzle may change when loading completes.
  nozzle=(20,58,36,74)
  self.assertGreater(loaded.crop(nozzle).convert('L').getextrema()[1],175)
  loaded.paste(profile.crop(nozzle),nozzle)
  self.assertEqual(loaded.tobytes(),profile.tobytes())
  self.assertEqual(cleared.tobytes(),profile.tobytes())

  def reel_frame(page,rect,ms):
   self.render(page,[{'advance_ms':ms}],data)
   with Image.open(self.path/'screen.ppm') as screen:
    return screen.crop(rect).tobytes()
  for action in ('load','unload'):
   data['filament_activity']={'action':action,'slot':'E','rotating':True}
   for page,rect in [('home',(601,312,637,348)),('filament',(368,202,430,264))]:
    with self.subTest(page=page,action=action):
     self.assertEqual(reel_frame(page,rect,20),reel_frame(page,rect,220))

 def test_mapping_only_with_fitted_cfs(self):
  data=copy.deepcopy(self.data)
  data['metadata']['filaments'].append({'tool':1,'type':'PLA'})
  items,_=self.render('file',['review_mapping'],data)
  self.assertIn('mapping_pick:1',[item['action'] for item in items])
  data['status']['k2_cfs'].update(fitted=False,active_slot=None)
  data['cfs_units']=0
  data['status']['box']={'filament_prompt':{}}
  for count in (2,1):
   data['metadata']['filaments']=data['metadata']['filaments'][:count]
   items,commands=self.render('file',['start_print'],data)
   self.assertFalse(any(item['action'].startswith('mapping_pick:') for item in items))
   self.assertEqual([cmd['action'] for cmd in commands],['start'])

 def test_external_runout_prompt_keeps_authoritative_detail_and_ready_reason(self):
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='paused'
  state=dict(kind='insert',title='Insert filament',start=False,ready=False,
             detail='Filament ran out. Insert filament from the spool holder until the sensor detects it.')
  box=dict(filament_prompt=state,slots=[{'index':0,'external':True}],
           recovery={'blocked':True,'target':0,'reason':'External spool ran out'})
  data['status']['box']=box
  self.service.gcode_prompts.restore_filament(state)
  data['gcode_prompt']=copy.deepcopy(self.service.gcode_prompts.current)
  # A response stream can have an old outer detail while the durable state is current.
  data['gcode_prompt']['detail']='Old generic insert message'
  def rendered(snapshot,steps=None):
   items,commands=self.render('failed_print',steps,snapshot)
   self.assertFalse(commands)
   return items,(self.path/'screen.ppm').read_bytes()
  items,waiting=rendered(data)
  alternate_outer=copy.deepcopy(data)
  alternate_outer['gcode_prompt']['detail']='Different stale message'
  self.assertEqual(rendered(alternate_outer)[1],waiting)
  ordinary=copy.deepcopy(data)
  ordinary['gcode_prompt']['filament']['detail']='Insert filament from the spool holder until the sensor detects it.'
  ordinary['status']['box']['filament_prompt']['detail']=ordinary['gcode_prompt']['filament']['detail']
  self.assertNotEqual(rendered(ordinary)[1],waiting)
  # Real native tap remains actionable before detection.
  button=next(i for i in items if i['action']=='failed_print_continue' and i['enabled'])
  x,y,w,h=button['rect']
  tap={'tap':[x+w//2,y+h//2]}
  _,commands=self.render('failed_print',[tap],data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':data['gcode_prompt']['id'],'index':0}])
  ready=copy.deepcopy(data)
  ready['gcode_prompt']['filament']['ready']=True
  ready['status']['box']['filament_prompt']['ready']=True
  _,detected=rendered(ready,[{'snapshot':ready}])
  no_recovery=copy.deepcopy(ready)
  no_recovery['status']['box']['recovery']={'blocked':False}
  _,generic=rendered(no_recovery)
  self.assertNotEqual(detected,generic)
  # Recovery state can clear independently of the cached prompt in a snapshot.
  self.assertEqual(rendered(ready,[{'snapshot':no_recovery}])[1],generic)
  unrelated=copy.deepcopy(ready)
  unrelated['status']['box']['recovery']['target']=4
  self.assertEqual(rendered(unrelated)[1],generic)
  stale=copy.deepcopy(ready)
  stale['status']['box']['filament_prompt']={}
  self.assertEqual(rendered(stale)[1],generic)
  for flag in ('busy','service_busy'):
   blocked=copy.deepcopy(ready)
   blocked['gcode_prompt'][flag]=True
   items,commands=self.render('failed_print',[tap],blocked)
   self.assertFalse(any(i['action']=='failed_print_continue' and i['enabled'] for i in items))
   self.assertEqual(commands,[])

 def test_home_returns_to_the_same_live_filament_prompt_as_sidebar(self):
  import action_policy
  for start,kind in ((True,'insert'),(False,'insert'),(False,'change'),(False,'pull')):
   with self.subTest(start=start,kind=kind):
    data=copy.deepcopy(self.data)
    status=data['status']
    status['print_stats']['state']='standby' if start else 'paused'
    status['toolhead']['homed_axes']='xyz'
    status['extruder'].update(can_extrude=True,temperature=210)
    status['print_watch']={'paused_service':'motion'}
    prompt=dict(kind=kind,title='Check filament',detail='Resolve filament issue.',
                ready=False,start=start)
    status['box']={'filament_prompt':prompt}
    self.service.gcode_prompts.restore_filament({})
    self.service.gcode_prompts.restore_filament(prompt)
    data['gcode_prompt']=copy.deepcopy(self.service.gcode_prompts.current)
    data['availability']=action_policy.availability(status,True,())
    items,commands=self.render('failed_print',['route:move'],data)
    self.assertEqual(commands,[])
    controls={item['action']:item['enabled'] for item in items}
    self.assertTrue(controls['route:home'])
    self.assertTrue(controls['jog:X:1'])
    # Real native taps on Home and on the existing bottom-left Filament icon.
    def tapped(point):
     items,commands=self.render('failed_print',['route:move',{'tap':point}],data)
     self.assertEqual(commands,[])
     self.assertTrue(any(item['action']=='failed_print_continue' for item in items))
     return (self.path/'screen.ppm').read_bytes()
    self.assertEqual(tapped([40,80]),tapped([40,425]))
    # The same prompt identity and Continue action are retained.
    _,commands=self.render('failed_print',['route:move',{'tap':[40,80]},
                                             'failed_print_continue'],data)
    self.assertEqual(commands,[{'action':'gcode_prompt_button',
                               'id':data['gcode_prompt']['id'],'index':0}])
    resolved=copy.deepcopy(data)
    resolved['gcode_prompt']=None
    resolved['status']['box']['filament_prompt']={}
    resolved['status']['print_stats']['state']='standby' if start else 'printing'
    resolved['status']['print_watch']={}
    resolved['availability']=action_policy.availability(resolved['status'],True,())
    items,commands=self.render('failed_print',['route:move',{'snapshot':resolved},
                                                 {'tap':[40,80]}],data)
    self.assertEqual(commands,[])
    actions={item['action'] for item in items}
    self.assertNotIn('failed_print_continue',actions)
    self.assertNotIn('route:failed_print',actions)
    self.assertTrue('open_files' in actions if start else 'cancel_print' in actions)

 def test_prestart_attendance_move_and_return_to_prompt(self):
  import action_policy
  data=copy.deepcopy(self.data)
  status=data['status']
  status['print_stats']['state']='standby'
  status['toolhead']['homed_axes']='xyz'
  status['extruder'].update(can_extrude=True,temperature=210)
  status['k2_cfs'].update(fitted=False,active_slot=None,change_pending=True)
  prompt=dict(kind='insert',title='Insert filament',detail='Insert filament.',ready=True,start=True)
  status['box']={'filament_prompt':prompt}
  self.service.gcode_prompts.restore_filament(prompt)
  data['gcode_prompt']=self.service.gcode_prompts.current
  status['print_watch']={'paused_service':'motion'}
  data['availability']=action_policy.availability(status,True,())
  items,commands=self.render('home',['route:move'],data)
  controls={i['action']:i['enabled'] for i in items}
  for key in ('jog:X:1','jog:Y:1','position:X','position:Y','extrude:1','temperature:extruder'):
   self.assertTrue(controls.get(key),key)
  for key in ('jog:Z:1','position:Z'):
   self.assertFalse(controls.get(key),key)
  items,commands=self.render('home',['route:move','route:failed_print','failed_print_continue'],data)
  self.assertEqual(commands,[{'action':'gcode_prompt_button','id':data['gcode_prompt']['id'],'index':0}])
  pending=copy.deepcopy(data)
  pending['gcode_prompt']['service_busy']=True
  items,_=self.render('failed_print',data=pending)
  enabled={i['action'] for i in items if i['enabled']}
  self.assertNotIn('failed_print_continue',enabled)
  self.assertIn('failed_print_cancel',enabled)
  status['print_watch']['paused_service']='unavailable'
  data['availability']=action_policy.availability(status,True,())
  items,_=self.render('home',['route:move'],data)
  controls={i['action']:i['enabled'] for i in items}
  for key in ('jog:X:1','jog:Y:1','position:X','extrude:1','temperature:extruder'):
   self.assertFalse(controls.get(key),key)

 def test_insert_prompt_survives_start_and_allows_immediate_continue(self):
  for ready in (False,True):
   state=dict(kind='insert',title='Insert filament',detail='Insert filament.',ready=ready,start=True)
   self.service.gcode_prompts.restore_filament(state)
   self.data['gcode_prompt']=self.service.gcode_prompts.current
   items,_=self.render('home',[{'snapshot':self.data}],{**self.data,'gcode_prompt':None})
   actions=[item['action'] for item in items if item['enabled']]
   self.assertIn('failed_print_cancel',actions)
   self.assertIn('failed_print_continue',actions)
   completed=copy.deepcopy(self.data)
   completed['results']=[{'id':40,'action':'start','success':True}]
   for steps in ([{'snapshot':completed}], [{'snapshot':self.data},{'snapshot':completed}]):
    items,commands=self.render('file',steps+['failed_print_continue'],{**self.data,'gcode_prompt':None})
    self.assertEqual(commands,[{'action':'gcode_prompt_button','id':self.data['gcode_prompt']['id'],'index':0}])

 def test_manual_external_continue_ignores_cached_ready_but_not_busy(self):
  for kind,title,start in (('insert','Insert filament',True),
                           ('insert','Insert filament',False),
                           ('change','Change filament',False),
                           ('pull','Pull out filament',False)):
   for ready in (False,True):
    with self.subTest(kind=kind,start=start,ready=ready):
     data=copy.deepcopy(self.data)
     data['status']['print_stats']['state']='standby' if start else 'paused'
     state=dict(kind=kind,title=title,detail='Attend to filament.',ready=ready,start=start)
     self.service.gcode_prompts.current=None
     self.service.gcode_prompts.restore_filament(state)
     data['gcode_prompt']=self.service.gcode_prompts.current
     items,_=self.render('failed_print',data=data)
     button=next(i for i in items if i['action']=='failed_print_continue' and i['enabled'])
     x,y,w,h=button['rect']
     tap={'tap':[x+w//2,y+h//2]}
     items,commands=self.render('failed_print',[tap],data)
     self.assertEqual(commands,[{'action':'gcode_prompt_button','id':data['gcode_prompt']['id'],'index':0}])
     for flag in ('busy','service_busy'):
      blocked=copy.deepcopy(data)
      blocked['gcode_prompt'][flag]=True
      items,commands=self.render('failed_print',[tap],blocked)
      self.assertFalse(any(i['action']=='failed_print_continue' and i['enabled'] for i in items))
      self.assertEqual(commands,[])
      self.assertEqual(any(i['action']=='failed_print_cancel' and i['enabled'] for i in items),
                       flag=='service_busy')

 def test_external_only_filament_requests(self):
  data=copy.deepcopy(self.data)
  data['status']['k2_cfs'].update(fitted=False,active_slot=None)
  data['cfs_units']=0
  data['slots']=[slot for slot in data['slots'] if slot['slot']=='E']
  sensor=data['status']['filament_switch_sensor filament_sensor']
  sensor['filament_detected']=False
  items,commands=self.render('filament',data=data)
  self.assertEqual(commands,[])
  self.assertFalse(any(item['action'] in ('load','unload','confirmed') for item in items))
  sensor['filament_detected']=True
  _,commands=self.render('filament',['load'],data)
  self.assertEqual(commands,[{'action':'load','slot':'E'}])
  _,commands=self.render('filament',['unload'],data)
  self.assertEqual(commands,[{'action':'unload'}])

 def test_no_cfs_and_multiple_cfs_use_correct_layout_variants(self):
  from PIL import Image
  data=copy.deepcopy(self.data);data['status']['k2_cfs'].update(fitted=False,active_slot=None)
  data['cfs_units']=0
  data['status']['filament_switch_sensor filament_sensor']['filament_detected']=True
  items,_=self.render('filament',data=data)
  self.assert_rect(items,'edit_slot',[103,110,673,247])
  self.assertEqual(sum(item['action']=='edit_slot' for item in items),1)
  self.assert_rect(items,'load',[243,398,190,68])
  self.assert_rect(items,'unload',[445,398,190,68])
  edited,commands=self.render('filament',['edit_slot'],data)
  self.assertTrue(any(item['action']=='draft_temperature' for item in edited))
  self.assertEqual(commands,[])
  self.assertFalse(any(item['action']=='units' for item in items))
  self.assertFalse(any(item['action']=='route:refill' for item in items))
  data=copy.deepcopy(self.data)
  for unit in (2,3):
   for letter in 'ABCD':data['slots'].append(dict(data['slots'][0],slot=str(unit)+letter))
  holder=next((record for record in data['slots'] if record['slot']=='E'),None)
  if holder is None:
   holder={'slot':'E'}
   data['slots'].append(holder)
  holder.update(color='933297',type='PLA')
  data['cfs_units']=3
  items,_=self.render('filament',data=data)
  self.assertFalse(any(item['action']=='units' for item in items))
  self.assert_rect(items,'unit:1',[103,86,169,60])
  self.assert_rect(items,'unit:3',[457,86,169,60])
  items,commands=self.render('filament',['unit:2'],data)
  self.assertTrue(any(item['action']=='slot:2A' for item in items))
  self.assertFalse(any(item['action']=='slot:A' for item in items))
  self.assert_rect(items,'slot:E',[651,88,126,292])
  with Image.open(self.path/'screen.ppm') as screen:
   def rim_rows(center_x):
    return [y for y in range(180,275) if screen.getpixel((center_x,y))==(144,153,168)]
   self.assertTrue(rim_rows(164))
   self.assertEqual(rim_rows(164),rim_rows(714))
   for center_x in (164,297,430,563):
    left,top=center_x-14,219
    ink=screen.crop((left,top,center_x+15,242)).convert('L').point([0]*206+[255]*50)
    l,t,r,b=ink.getbbox()
    self.assertAlmostEqual(left+(l+r-1)/2,center_x,delta=1)
    self.assertAlmostEqual(top+(t+b-1)/2,230.5,delta=1)
   holder_caption=screen.crop((660,274,768,295)).tobytes()
  data['slots'].remove(holder)
  saved=copy.deepcopy(data)
  saved['slots'].append({
   'slot':'E','loaded':False,'color':'933297','type':'PA612-CF','rfid_identified':True})
  self.render('filament',['unit:2',{'snapshot':saved}],data)
  with Image.open(self.path/'screen.ppm') as screen:
   self.assertNotEqual(screen.crop((660,274,768,295)).tobytes(),holder_caption)
  self.assertEqual(commands,[])
  items,commands=self.render('filament',['unit:2','edit_slot'],data)
  self.assertTrue(any(item.get('text')=='Slot CFS 2 · A' for item in items) or
                  any(item['action']=='draft_temperature' for item in items))

 def test_cfs_selector_count_tracks_connected_units(self):
  for count in (1,2,3,4):
   data=copy.deepcopy(self.data)
   for unit in range(2,count+1):
    for letter in 'ABCD':data['slots'].append(dict(data['slots'][0],slot=str(unit)+letter))
   data['cfs_units']=count
   items,commands=self.render('filament',data=data)
   selectors=[item for item in items if item['action'].startswith('unit:')]
   self.assertEqual(len(selectors),count if count>1 else 0)
   self.assertEqual(commands,[])
   if count>1:
    selector_bottom=max(item['rect'][1]+item['rect'][3] for item in selectors)
    spool=next(item for item in items if item['action']=='slot:A')
    self.assertGreaterEqual(spool['rect'][1]-selector_bottom,16)

 def test_sidebar_files_refreshes_printer_storage(self):
  data=copy.deepcopy(self.data);data['source']='usb';data['platform']['usb']={'mounted':True}
  items,commands=self.render('home',['route:files'],data)
  self.assertEqual(commands,[{'action':'files','source':'gcodes'}])
  self.assertFalse(any(item['action'].startswith('files:') for item in items))

 def test_save_configuration_confirms_without_restart(self):
  actions=['calibrate:save']
  items,commands=self.render('calibration',actions)
  self.assertIn('confirmed',{i['action'] for i in items})
  self.assertFalse(commands)
  items,commands=self.render('calibration',actions+['close'])
  self.assertIn('calibrate:save',{i['action'] for i in items})
  self.assertFalse(commands)
  _,commands=self.render('calibration',actions+['confirmed'])
  self.assertEqual(commands,[{'action':'save_config','confirm':True}])

 def test_calibration_rerun_opens_existing_wizard_after_backend_success(self):
  data=copy.deepcopy(self.data)
  data['first_run']['live_fixture']=True
  items,_=self.render('calibration',data=data)
  actions=[i['action'] for i in items]
  self.assertNotIn('calibrate:mesh',actions)
  self.assertLess(actions.index('calibrate:setup'),actions.index('calibrate:save'))
  items,commands=self.render('calibration',['calibrate:setup'],data)
  self.assertIn({'action':'first_run_restart'},commands)
  self.assertFalse(any(i['action']=='first_run:start' for i in items))
  restarted=copy.deepcopy(data)
  restarted['first_run']['required']=True
  restarted['result']={'id':1,'action':'first_run_restart','success':True}
  items,commands=self.render('calibration',['calibrate:setup',{'snapshot':restarted}],data)
  self.assertTrue(any(i['action']=='first_run:start' for i in items))
  failed=copy.deepcopy(data)
  failed['result']={'id':1,'action':'first_run_restart','success':False,'error':'Disk full'}
  items,_=self.render('calibration',['calibrate:setup',{'snapshot':failed}],data)
  self.assertFalse(any(i['action']=='first_run:start' for i in items))
  failed['result']['rejected']=True
  _,commands=self.render('calibration',['calibrate:setup',{'snapshot':failed},
                                       'close','calibrate:setup'],data)
  self.assertEqual(sum(c['action']=='first_run_restart' for c in commands),2)

 def test_calibration_grid_never_overlaps_save(self):
  items,_=self.render('calibration')
  rects=[i['rect'] for i in items if i['action'].startswith('calibrate:')]
  for n,a in enumerate(rects):
   for b in rects[n+1:]:
    self.assertFalse(a[0]<b[0]+b[2] and b[0]<a[0]+a[2] and a[1]<b[1]+b[3] and b[1]<a[1]+a[3])

 def test_fan_slider_touch_sends_one_channel_request(self):
  _,commands=self.render('fans',[{'tap':[500,150]},'route:home'])
  self.assertEqual(len(commands),1)
  self.assertEqual(commands[0]['action'],'fan')
  self.assertEqual(commands[0]['fan'],'part')
  self.assertGreater(commands[0]['value'],0)
  self.assertLessEqual(commands[0]['value'],100)

 def test_timezone_offset_list_has_no_keyboard_or_overlapping_rows(self):
  data=copy.deepcopy(self.data);data['platform']['timezone']='Etc/GMT+5'
  items,commands=self.render('timezone',data=data)
  zones=[i for i in items if i['action'].startswith('timezone_pick:')]
  self.assertEqual(len(zones),37)
  self.assertFalse(any(i['action'].startswith(('timezone_search','region:')) for i in items))
  for a,b in zip(zones,zones[1:]):self.assertGreaterEqual(b['rect'][1],a['rect'][1]+a['rect'][3])
  selected=next(i for i in zones if i['action']=='timezone_pick:Etc/GMT+5')
  self.assertGreaterEqual(selected['rect'][1],114)
  self.assertLessEqual(selected['rect'][1]+selected['rect'][3],470)
  self.assertEqual(commands,[])

 def test_timezone_selection_waits_for_inline_apply_and_back_discards(self):
  data=copy.deepcopy(self.data);data['platform']['timezone']='Etc/GMT+5'
  items,commands=self.render('timezone',['timezone_pick:Europe/Athens'],data=data)
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='timezone_apply' for i in items))
  _,commands=self.render('timezone',['timezone_pick:Europe/Athens','timezone_apply'],data=data)
  self.assertEqual(commands,[{'action':'timezone','name':'Europe/Athens'}])
  _,commands=self.render('system',['route:timezone','timezone_pick:Europe/Athens','back'],data=data)
  self.assertEqual(commands,[])
  items,_=self.render('system',['route:timezone','timezone_pick:Europe/Athens','back','route:timezone'],data=data)
  self.assertFalse(any(i['action']=='timezone_apply' for i in items))

 def test_timezone_inline_apply_is_inside_selected_row_and_preserves_list_space(self):
  data=copy.deepcopy(self.data);data['platform']['timezone']='Etc/GMT+5'
  items,commands=self.render('timezone',['timezone_pick:Europe/Athens'],data=data)
  apply=next(i['rect'] for i in items if i['action']=='timezone_apply')
  selected=next(i['rect'] for i in items if i['action']=='timezone_pick:Europe/Athens')
  self.assertGreaterEqual(apply[0],selected[0]);self.assertLessEqual(apply[0]+apply[2],selected[0]+selected[2])
  self.assertGreaterEqual(apply[1],selected[1]);self.assertLessEqual(apply[1]+apply[3],selected[1]+selected[3])
  self.assertEqual(len([i for i in items if i['action']=='back']),1)
  fully_visible=[i for i in items if i['action'].startswith('timezone_pick:') and i['rect'][1]>=114 and i['rect'][1]+i['rect'][3]<=470]
  self.assertGreaterEqual(len(fully_visible),4)
  center=[apply[0]+apply[2]//2,apply[1]+apply[3]//2]
  _,commands=self.render('timezone',['timezone_pick:Europe/Athens',{'tap':center}],data=data)
  self.assertEqual(commands,[{'action':'timezone','name':'Europe/Athens'}])

 def test_timezone_drag_does_not_select_or_apply(self):
  data=copy.deepcopy(self.data);data['platform']['timezone']='Etc/GMT+5'
  gesture=[{'queue_touch':[300,y,True]} for y in (220,205,190,175,160)]
  gesture.append({'queue_touch':[300,160,False]})
  items,commands=self.render('timezone',gesture,data=data)
  self.assertEqual(commands,[])
  self.assertFalse(any(i['action']=='timezone_apply' for i in items))
  items,_=self.render('timezone',['timezone_pick:Europe/Athens'],data=data)
  r=next(i['rect'] for i in items if i['action']=='timezone_apply')
  x,y=r[0]+r[2]//2,r[1]+r[3]//2
  drag=[{'queue_touch':[x,y-offset,True]} for offset in (0,15,30,45,60)]
  drag.append({'queue_touch':[x,y-60,False]})
  _,commands=self.render('timezone',['timezone_pick:Europe/Athens']+drag,data=data)
  self.assertEqual(commands,[])

 def test_file_lists_refresh_once_on_each_entry(self):
  files={'action':'files','source':'gcodes'}
  recordings={'action':'recordings'}
  _,commands=self.render('home',['route:files','route:file','back'])
  self.assertEqual(commands,[files,files])
  _,commands=self.render('home',['route:files','route:recordings','route:home','route:recordings','route:files'])
  self.assertEqual(commands,[files,recordings,recordings,files])
  _,commands=self.render('files',['route:file','route:files','route:files'])
  self.assertEqual(commands,[files])

 def test_files_refresh_keeps_list_visible_and_navigation_available(self):
  idle,_=self.render('files')
  data=copy.deepcopy(self.data);data['files_refresh']['busy']=True
  data['operation']={'id':1,'action':'files','label':'Reading files'}
  busy,_=self.render('files',data=data)
  row=lambda items:next(item['rect'] for item in items if item['action'].startswith('file_open:'))
  self.assertEqual(row(busy),row(idle))
  data['operation']=None
  items,commands=self.render('files',[{'snapshot':data},{'tap':[43,117]}],data=self.data)
  self.assertTrue(any(i['action']=='open_files' for i in items))
  self.assertEqual(commands,[])

 def test_print_file_preview_remains_available_during_print_with_start_disabled(self):
  import action_policy
  for state in ('standby','printing','paused'):
   with self.subTest(state=state):
    data=copy.deepcopy(self.data)
    data['status']['print_stats'].update(state=state,filename='active.gcode')
    data['files'].append({'path':'active.gcode','modified':1700000000,'size':100})
    data['calibrate_before_print']=True
    data['availability']=action_policy.availability(data['status'],True,())
    items,_=self.render('files',data=data)
    open_action=next(i['action'] for i in items if i['action'].startswith('file_open:') and 'part.gcode' in i['action'])
    self.assertTrue(next(i['enabled'] for i in items if i['action']==open_action))
    for file in ('part.gcode','active.gcode'):
     delete=next(i for i in items if i['action'].startswith('file_delete:') and file in i['action'])
     self.assertEqual(delete['enabled'],state=='standby' or file!='active.gcode')
    items,commands=self.render('files',[open_action,{'snapshot':data}],data=data)
    self.assertEqual(commands,[{'action':'file','path':'part.gcode'}])
    self.assertTrue(any(i['action']=='back' for i in items))
    items,_=self.render('file',data=data)
    self.assertEqual(next(i['enabled'] for i in items if i['action']=='review_mapping'),state=='standby')
    self.assertEqual(next(i['enabled'] for i in items if i['action']=='calibrate_before'),state=='standby')
    if state!='standby':
     _,commands=self.render('file',['review_mapping','start_print','calibrate_before'],data)
     self.assertEqual(commands,[])
  # A preview already open must disable Start immediately on a state transition.
  active=copy.deepcopy(self.data)
  active['status']['print_stats'].update(state='printing',filename='active.gcode')
  active['availability']=action_policy.availability(active['status'],True,())
  items,commands=self.render('file',[{'snapshot':active},'review_mapping','start_print'],self.data)
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='review_mapping'))
  self.assertEqual(commands,[])

 def test_unified_view_controls_follow_prestart_parking_cancel_and_idle(self):
  import action_policy
  base=copy.deepcopy(self.data)
  base['status']['extruder'].update(can_extrude=True,temperature=210)
  base['status']['print_stats']['filename']='active.gcode'
  base['files'].append({'path':'active.gcode','modified':1700000000,'size':100})
  base['software']={'connected':True,'package_id':'set','packages':[{'name':'K2 System','version':'2','installed':'1'}]}
  for mode in ('standby','printing','paused','parking','prestart','cancelling','busy','unavailable'):
   with self.subTest(mode=mode):
    data=copy.deepcopy(base); status=data['status']; ops=[]
    if mode=='printing': status['print_stats']['state']='printing'
    if mode in ('paused','parking'):
     status['print_stats']['state']='paused'
     status['print_watch']={'paused_service':'motion' if mode=='paused' else 'unavailable'}
    if mode=='prestart': status['virtual_sdcard']={'is_active':True}
    if mode=='cancelling':
     status['print_stats']['state']='cancelled'
     ops=[{'id':101,'action':'cancel','label':'Stopping print','resources':['interrupt'],'interrupt':True}]
    if mode=='busy':
     ops=[{'id':102,'action':'calibrate','kind':'mesh','label':'Calibrating','resources':list(action_policy.ACTIONS['calibrate'].resources),'interrupt':False}]
    if mode=='unavailable': data['connected']=False
    data['operations']=ops
    data['availability']=action_policy.availability(status,data['connected'],ops)
    def controls(page):
     items,commands=self.render(page,data=data)
     self.assertEqual(commands,[],(mode,page))
     return {item['action']:item['enabled'] for item in items}
    settings=controls('system')
    self.assertEqual(settings['route:hardware'],mode=='standby')
    self.assertEqual(settings['route:update'],mode in ('standby','unavailable'))
    # Restart and networking retain their existing independent behavior.
    wifi=controls('wifi'); self.assertTrue(wifi.get('scan_wifi'))
    restart=controls('restart')
    for action in ('restart:klipper','restart:firmware'):
     self.assertTrue(restart.get(action),action)
    if mode=='unavailable':
     self.assertFalse(any(key.startswith('file_open:') for key in controls('files')))
     continue
    preview=controls('file')
    self.assertEqual(preview.get('review_mapping'),mode=='standby')
    file_list=controls('files')
    def delete(file):
     return next(enabled for key,enabled in file_list.items() if key.startswith('file_delete:') and file in key)
    self.assertEqual(delete('active.gcode'),mode not in ('printing','paused','parking','prestart','cancelling'))
    self.assertTrue(delete('part.gcode'))
    moving=controls('move')
    for action in ('jog:X:1','jog:Y:1','extrude:1'):
     self.assertEqual(bool(moving.get(action)),mode in ('standby','paused'),action)
    for action in ('jog:Z:1','position:Z','motor_toggle'):
     self.assertEqual(bool(moving.get(action)),mode=='standby',action)
    heat=controls('heat')
    self.assertEqual(bool(heat.get('temperature:extruder')),mode not in ('cancelling','busy'))
    self.assertEqual(bool(heat.get('temperature:heater_bed')),mode not in ('paused','parking','cancelling','busy'))
    self.assertEqual(bool(heat.get('temperature:chamber')),mode not in ('paused','parking','cancelling','busy'))
    filament=controls('filament')
    for action in ('load','unload'):
     self.assertEqual(bool(filament.get(action)),mode in ('standby','paused'),action)
    tune=controls('tune')
    self.assertEqual(bool(tune.get('tune_input:speed')),mode in ('printing','paused','parking'))
    self.assertEqual(bool(tune.get('tune:z:0.01')),mode=='printing')
    calibrate=controls('calibration')
    self.assertEqual(bool(calibrate.get('calibrate:home')),mode=='standby')

 def test_long_file_list_does_not_wrap_coordinates(self):
  data=copy.deepcopy(self.data);data['files']=[{'path':str(i)+'.gcode','modified':1} for i in range(150)]
  items,_=self.render('files',data=data)
  files=[i for i in items if i['action'].startswith('file_open:')]
  self.assertEqual(len(files),8)
  for a,b in zip(files,files[1:]):self.assertGreaterEqual(b['rect'][1],a['rect'][1]+a['rect'][3])

 def test_initial_printer_fault_is_visible_and_resolves_after_restart(self):
  fault=copy.deepcopy(self.data);fault['error']='Test shutdown';fault['status']['webhooks']['state']='shutdown'
  items,_=self.render(data=fault)
  self.assertIn('route:printer_status',{item['action'] for item in items})
  self.assertNotIn('restart:firmware',{item['action'] for item in items})
  items,_=self.render(actions=[{'snapshot':fault},{'snapshot':self.data}])
  self.assertFalse(any(item['action']=='error_ack' for item in items))
  self.assertTrue(any(item['action']=='open_files' for item in items))

 def test_home_swatch_and_light_widgets_update_from_live_snapshots(self):
  from PIL import Image
  self.render()
  before=Image.open(self.path/'screen.ppm').copy()
  changed=copy.deepcopy(self.data)
  changed['slots'][0]['color']='E34C55'
  changed['status']['output_pin chamber_led']['value']=0
  self.render(actions=[{'snapshot':changed}])
  after=Image.open(self.path/'screen.ppm')
  self.assertNotEqual(before.crop((591,289,781,369)).tobytes(),after.crop((591,289,781,369)).tobytes())
  self.assertNotEqual(before.crop((591,391,681,461)).tobytes(),after.crop((591,391,681,461)).tobytes())

 def test_snapshot_between_press_and_queued_release_does_not_lose_navigation(self):
  items,commands=self.render('files',[{'queue_touch':[43,117,True]},
     {'queue_touch':[43,117,False],'snapshot':self.data}])
  self.assertTrue(any(item['action']=='open_files' for item in items))
  self.assertTrue(all(c['action']=='files' for c in commands))

 def test_batched_navigation_does_not_submit_old_page_motion(self):
  burst=[[43,325,True],[43,325,False],[300,230,True],[300,230,False]]
  items,commands=self.render('move',[{'burst_touch':burst}])
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='route:display' for i in items))
  items,commands=self.render('move',[{'burst_touch':burst},'route:move',{'tap':[300,230]}])
  self.assertEqual(commands,[{'action':'jog','axis':'X','value':10}])

 def test_batched_navigation_does_not_open_old_page_dialog(self):
  burst=[[43,325,True],[43,325,False],[650,55,True],[650,55,False]]
  items,commands=self.render('home',[{'burst_touch':burst}])
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='route:display' for i in items))
  self.assertFalse(any(i['action']=='temp_set' for i in items))
  items,_=self.render('home',[{'burst_touch':burst},'route:home',{'tap':[650,55]}])
  self.assertTrue(any(i['action']=='temp_set' for i in items))

 def test_batched_navigation_does_not_submit_old_fan_slider(self):
  burst=[[43,325,True],[43,325,False],[500,150,True],[500,150,False]]
  items,commands=self.render('fans',[{'burst_touch':burst}])
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='route:display' for i in items))
  _,commands=self.render('fans',[{'burst_touch':burst},'route:fans',{'tap':[500,150]}])
  self.assertEqual(len(commands),1)
  self.assertEqual(commands[0]['action'],'fan')

 def test_batched_sidebar_navigation_keeps_last_route(self):
  burst=sum(([[43,y,True],[43,y,False]] for y in [160,245,325,80]*8),[])
  items,commands=self.render('home',[{'burst_touch':burst}])
  self.assertTrue(any(i['action']=='open_files' for i in items))
  self.assertTrue(all(c['action']=='files' for c in commands))

 def test_batched_navigation_does_not_follow_stale_page_tabs(self):
  burst=[[43,325,True],[43,325,False],[250,48,True],[250,48,False]]
  items,_=self.render('move',[{'burst_touch':burst}])
  self.assertTrue(any(i['action']=='route:display' for i in items))

 def test_batched_leave_and_return_does_not_reactivate_old_page_controls(self):
  burst=[[43,325,True],[43,325,False],[43,160,True],[43,160,False],
         [300,230,True],[300,230,False]]
  items,commands=self.render('move',[{'burst_touch':burst}])
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='jog:X:1' for i in items))

 def test_backend_navigation_drops_release_on_old_page_control(self):
  completed=copy.deepcopy(self.data)
  completed['results']=[{'id':40,'action':'start','success':True}]
  items,commands=self.render('move',[{'queue_touch':[300,230,True]},
      {'snapshot':completed,'queue_touch':[300,230,False]}])
  self.assertEqual(commands,[])
  self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_new_modal_accepts_taps_while_backend_navigation_awaits_render(self):
  completed=copy.deepcopy(self.data)
  completed['results']=[{'id':40,'action':'start','success':True}]
  completed['notices']=[{'id':25,'title':'Test notice','detail':'Test detail','fault':False}]
  burst=[[400,370,True],[400,370,False]]
  items,commands=self.render('move',[{'snapshot':completed,'burst_touch':burst}])
  self.assertEqual(commands,[{'action':'ack','id':25}])
  self.assertTrue(any(i['action']=='open_files' for i in items))

 def test_restart_requires_confirmation_even_during_print(self):
  data=copy.deepcopy(self.data);data['status']['print_stats']['state']='printing'
  for choice,action in (('klipper','restart'),('firmware','firmware_restart')):
   _,commands=self.render('restart',['restart:'+choice,'close'],data)
   self.assertEqual(commands,[])
   _,commands=self.render('restart',['restart:'+choice,'confirmed'],data)
   self.assertEqual(commands,[{'action':action,'confirm':True}])

 def test_system_reboot_is_a_confirmed_idle_restart_option(self):
  items,commands=self.render('restart')
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='system_reboot'))
  self.assertEqual(commands,[])
  _,commands=self.render('restart',['system_reboot','close'])
  self.assertEqual(commands,[])
  _,commands=self.render('restart',['system_reboot','confirmed'])
  self.assertEqual(commands,[{'action':'system_reboot','confirm':True}])

  self.service.status['print_stats']['state']='printing'
  data=self.service.snapshot()
  data['first_run']['required']=False
  items,commands=self.render('restart',['system_reboot','confirmed'],data)
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='system_reboot'))
  self.assertEqual(commands,[])

 def test_system_reboot_is_available_without_klipper_or_applied_hardware(self):
  self.service.connected=False
  self.service.status['webhooks']['state']='shutdown'
  self.service.status['print_stats']['state']='printing'  # Cached before disconnect.
  self.service.hardware_draft={'dxc2':True}
  data=self.service.snapshot()
  data['first_run']['required']=False
  items,_=self.render('restart',data=data)
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='system_reboot'))
  _,commands=self.render('restart',['system_reboot','confirmed'],data)
  self.assertEqual(commands,[{'action':'system_reboot','confirm':True}])

 def test_system_reboot_confirmation_uses_verified_boot_firmware(self):
  data=copy.deepcopy(self.data)
  frames=[]
  for firmware in ('unlocked','creality',''):
   data['boot_firmware']={'id':firmware,'checking':False,'pending':False}
   items,commands=self.render('restart',['system_reboot'],data)
   self.assertTrue(any(i['action']=='confirmed' for i in items))
   self.assertEqual(commands,[])
   frames.append((self.path/'screen.ppm').read_bytes())
  self.assertEqual(len(set(frames)),3)

  data['boot_firmware']={'id':'unlocked','checking':True,'pending':False}
  items,commands=self.render('restart',['system_reboot','confirmed'],data)
  self.assertFalse(next(i['enabled'] for i in items if i['action']=='system_reboot'))
  self.assertEqual(commands,[])
  ready=copy.deepcopy(data)
  ready['boot_firmware']['checking']=False
  items,_=self.render('restart',[{'snapshot':ready}],data)
  self.assertTrue(next(i['enabled'] for i in items if i['action']=='system_reboot'))

 def test_system_reboot_progress_waits_through_backend_disconnect(self):
  from PIL import Image
  steps=['system_reboot','confirmed']
  items,commands=self.render('restart',steps+['route:home','confirmed'])
  self.assertEqual(items,[])
  self.assertEqual(commands,[{'action':'system_reboot','confirm':True}])
  accepted=copy.deepcopy(self.data)
  accepted['results']=[{'id':1,'action':'system_reboot','success':True}]
  klipper_stopped=copy.deepcopy(accepted)
  klipper_stopped['status']['webhooks']['state']='shutdown'
  waiting=steps+[{'snapshot':accepted},{'snapshot':klipper_stopped},{'transport_lost':True}]
  items,_=self.render('restart',waiting)
  self.assertEqual(items,[])
  spinner_region=(375,268,425,315)
  first=Image.open(self.path/'screen.ppm').crop(spinner_region).tobytes()
  items,_=self.render('restart',waiting+[{'advance_ms':300}])
  self.assertEqual(items,[])
  self.assertNotEqual(Image.open(self.path/'screen.ppm').crop(spinner_region).tobytes(),first)
  booted=copy.deepcopy(self.data)
  booted['session']='new-backend'
  starting=copy.deepcopy(booted)
  starting['status']['motor_control']['motor_ready']=False
  items,_=self.render('restart',waiting+[{'snapshot':starting}])
  self.assertEqual(items,[])
  items,_=self.render('restart',waiting+[{'snapshot':starting},{'snapshot':booted}])
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='system_reboot'))

 def test_system_reboot_failure_replaces_progress_with_notice(self):
  failed=copy.deepcopy(self.data)
  message='Unsaved changes. Open Calibration and tap Save configuration.'
  failed['results']=[{'id':1,'action':'system_reboot','success':False,'error':message}]
  failed['notices']=[{'id':4,'title':'Reboot failed','detail':message,'fault':False}]
  steps=['system_reboot','confirmed']
  items,_=self.render('restart',steps+[{'snapshot':failed}])
  self.assertIn('notice_ack:4',{item['action'] for item in items})
  items,_=self.render('restart',steps+[{'advance_ms':120001}])
  self.assertTrue(next(item['enabled'] for item in items if item['action']=='system_reboot'))

 def test_unacknowledged_notice_reappears_after_connection_recovery(self):
  for filament in (False,True):
   with self.subTest(filament=filament):
    data=copy.deepcopy(self.data)
    notice={'id':1,'title':'Filament changed' if filament else 'Operation failed','detail':'Test notice','fault':not filament}
    if filament:notice['filament_slot']='A'
    data['notices']=[notice,{'id':2,'title':'Next notice','detail':'Still queued'}]
    lost=copy.deepcopy(data);lost['connected']=False
    items,_=self.render(actions=[{'snapshot':lost},{'snapshot':data}],data=data)
    expected='filament_notice:' if filament else 'notice_ack:1'
    self.assertTrue(any(item['action'].startswith(expected) for item in items))
    acknowledged=copy.deepcopy(data);acknowledged['notices']=data['notices'][1:]
    action=next(item['action'] for item in items if item['action'].startswith(expected))
    items,commands=self.render(actions=[{'snapshot':lost},{'snapshot':data},action,{'snapshot':acknowledged}],data=data)
    self.assertTrue(any(item['action']=='notice_ack:2' for item in items))
    self.assertTrue(any(command=={'action':'ack','id':1} for command in commands))

 def test_failed_unload_notice_acknowledges_only_once(self):
  data=copy.deepcopy(self.data)
  data['notices']=[{'id':1,'title':'Unloading failed','detail':'Test failure','fault':True}]
  items,commands=self.render(actions=['notice_ack:1',{'snapshot':data}],data=data)
  self.assertEqual(commands,[{'action':'ack','id':1}])
  self.assertFalse(any(item['action']=='notice_ack:1' for item in items))

 def test_larger_object_plate_preserves_touch_selection_and_confirmation(self):
  import importlib.util
  spec=importlib.util.spec_from_file_location('demo_snapshot',ROOT/'developer-tools/demo_snapshot.py')
  demo=importlib.util.module_from_spec(spec);spec.loader.exec_module(demo)
  data=demo.preview_scenario('printing')
  items,commands=self.render('objects',[{'tap':[310,190]},'exclude','confirmed'],data=data)
  self.assertIn({'action':'exclude','names':['Part_1'],'confirm':True},commands)
  self.assertFalse(any(i['action']=='back' and i['rect'][1]<100 for i in items))
  selection=[{'tap':[310,190]},'exclude']
  items,commands=self.render('objects',selection+['close'],data=data)
  self.assertFalse(any(c['action']=='exclude' for c in commands))
  self.assertTrue(any(i['action']=='exclude' for i in items))
  failed=copy.deepcopy(data)
  failed['results']=[{'id':901,'action':'exclude','success':False,'error':'Object unavailable'}]
  failed['result']=failed['results'][0]
  items,_=self.render('objects',selection+['confirmed',{'snapshot':failed}],data=data)
  self.assertTrue(any(i['action']=='exclude' for i in items))
  completed=copy.deepcopy(data)
  completed['results']=[{'id':900,'action':'exclude','success':True}]
  completed['result']=completed['results'][0]
  items,_=self.render('objects',selection+['confirmed',{'snapshot':completed}],data=data)
  self.assertTrue(any(i['action']=='home_fans' for i in items))
  self.assertFalse(any(i['action']=='exclude' for i in items))



 def test_home_resume_waits_for_local_service_motion(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='paused'
  data['status']['print_watch']={'paused_service':'motion'}
  data['availability']=action_policy.availability(data['status'],True,())
  items,_=self.render('home',data=data)
  resume=next(i['action'] for i in items if i['action']=='{"action":"resume"}')
  self.assertTrue(next(i['enabled'] for i in items if i['action']==resume))
  busy=copy.deepcopy(data)
  busy['operations']=[{'action':'jog','resources':['motion'],'label':'Moving'}]
  busy['availability']=action_policy.availability(busy['status'],True,busy['operations'])
  items,commands=self.render('home',[{'snapshot':busy},resume],data)
  self.assertFalse(next(i['enabled'] for i in items if i['action']==resume))
  self.assertEqual(commands,[])
  items,commands=self.render('home',[{'snapshot':busy},{'snapshot':data},resume],data)
  self.assertEqual(commands,[{'action':'resume'}])

 def test_paused_tune_leaves_ratios_enabled_but_blocks_both_z_controls(self):
  import action_policy
  data=copy.deepcopy(self.data)
  data['status']['print_stats']['state']='printing'
  data['availability']=action_policy.availability(data['status'],True,())
  items,_=self.render('tune',data=data)
  controls={i['action']:i['enabled'] for i in items}
  self.assertTrue(controls['tune:z:0.01'])
  self.assertTrue(controls['tune_input:z_offset'])
  paused=copy.deepcopy(data)
  paused['status']['print_stats']['state']='paused'
  paused['availability']=action_policy.availability(paused['status'],True,())
  items,commands=self.render('tune',[{'snapshot':paused},'tune:z:0.01','tune_input:z_offset'],data)
  controls={i['action']:i['enabled'] for i in items}
  for key in ('tune:z:0.01','tune:z:-0.01','tune_input:z_offset'):
   self.assertFalse(controls.get(key),key)
  self.assertTrue(controls['tune_input:speed'])
  self.assertTrue(controls['tune_input:flow'])
  self.assertEqual(commands,[])

 def test_tune_loading_grace_skips_indicator_for_fast_reply(self):
  waiting=copy.deepcopy(self.data);waiting['status']['print_stats']['state']='printing'
  ready=copy.deepcopy(waiting);waiting['status'].pop('gcode_move')
  items,commands=self.render(data=waiting,actions=['route:tune',{'advance_ms':40}])
  self.assertTrue(any(i['action']=='route:objects' for i in items))
  items,commands=self.render(data=waiting,actions=['route:tune',{'advance_ms':40},{'snapshot':ready}])
  self.assertTrue(any(i['action']=='tune_input:speed' for i in items))

 def test_tune_loading_indicator_has_minimum_visible_time(self):
  waiting=copy.deepcopy(self.data);waiting['status']['print_stats']['state']='printing'
  ready=copy.deepcopy(waiting);waiting['status'].pop('gcode_move')
  actions=['route:tune',{'advance_ms':180}]
  items,_=self.render(data=waiting,actions=actions)
  self.assertFalse(any(i['action'] in ('route:objects','tune_input:speed') for i in items))
  items,_=self.render(data=waiting,actions=actions+[{'snapshot':ready}])
  self.assertFalse(any(i['action']=='tune_input:speed' for i in items))
  items,_=self.render(data=waiting,actions=actions+[{'snapshot':ready},{'advance_ms':220}])
  self.assertTrue(any(i['action']=='tune_input:speed' for i in items))

 def test_tune_loading_grace_blocks_old_controls_and_allows_navigation(self):
  waiting=copy.deepcopy(self.data);waiting['status']['print_stats']['state']='printing'
  waiting['status'].pop('gcode_move')
  _,commands=self.render(data=waiting,actions=['route:tune','{"action":"pause"}'])
  self.assertFalse(any(c['action']=='pause' for c in commands))
  items,_=self.render(data=waiting,actions=['route:tune',{'advance_ms':180},'route:home'])
  self.assertTrue(any(i['action']=='route:objects' for i in items))

 def feature_data(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  for state in data['software_controls'].values():
   state['available']=True
  data['software_controls']['webui']['id']='mainsail'
  data['software_controls']['ssh'].update(running=True,enabled=False)
  data['software_controls']['bridge'].update(running=False,enabled=True)
  data['software_controls']['bed_debris']['enabled']=True
  data['software_controls']['timelapse']={'available':True,'enabled':False,'pending':False}
  return data

 def test_first_run_feature_help_and_no_changes(self):
  data=self.feature_data()
  actions=['first_run:features']
  steps=[(actions,{'webui_help','ssh_help','bridge_help','timelapse_help'}),
         (actions+['first_run:experimental'],{'foreign_object_help','failed_print_help','no_extrusion_help'})]
  for step,help_actions in steps:
   items,_=self.render('first_run',step,data)
   self.assertEqual({i['action'] for i in items if i['action'].endswith('_help')},help_actions)
   for help_action in help_actions:
    modal,commands=self.render('first_run',step+[help_action],data)
    self.assertIn('close',[i['action'] for i in modal])
    self.assertEqual(commands,[{'action':'first_run_features_refresh'}])
  items,commands=self.render('first_run',actions+['first_run:ssh','first_run:ssh',
       'first_run:mainsail','first_run:experimental','first_run:hardware'],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'}])
  self.assertIn('first_run:hardware_confirm',[i['action'] for i in items])

 def test_first_run_refresh_does_not_require_klipper_ready(self):
  for connected,state in ((False,'ready'),(True,'startup'),(True,'shutdown')):
   with self.subTest(connected=connected,state=state):
    data=self.feature_data()
    data['connected']=connected
    data['status']['webhooks']['state']=state
    _,commands=self.render('first_run',['first_run:features'],data)
    self.assertIn({'action':'first_run_features_refresh'},commands)

 def test_first_run_refresh_keeps_experimental_open_on_backend_reconnect(self):
  data=self.feature_data()
  restarted=copy.deepcopy(data)
  restarted['session']='replacement-backend-session'
  actions=['first_run:features','first_run:experimental',{'snapshot':restarted}]
  items,commands=self.render('first_run',actions,data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'}]*2)
  self.assertIn('failed_print_help',[i['action'] for i in items])

 def test_first_run_feature_batch_and_result(self):
  data=self.feature_data()
  data['status']['motor_control']={'motor_ready':True}
  actions=['first_run:features','first_run:fluidd','first_run:ssh','ssh_help','close',
           'first_run:bridge','first_run:timelapse','first_run:experimental','first_run:debris','first_run:failed_print',
           'first_run:no_extrusion',
           'first_run:features','first_run:experimental','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm']
  items,commands=self.render('first_run',actions,data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'}])
  self.assertIn('confirmed',[i['action'] for i in items])
  _,commands=self.render('first_run',actions+['close'],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'}])

  actions+=['confirmed','first_run:hardware_confirm']
  items,commands=self.render('first_run',actions,data)
  batch={'action':'hardware_apply','changes':{'dxc2':True},'cartographer_offsets':{},
         'confirm':True,'wizard_calibration':True,'software_changes':{
          'webui':'fluidd','ssh':False,'bridge':False,'bed_debris':False,'failed_print':True,'no_extrusion':True,'timelapse':True}}
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},batch])
  self.assertFalse(any(i['action'].startswith('first_run:') for i in items))

  updated=copy.deepcopy(data)
  updated['result']={'id':1,'action':'hardware_apply','success':True}
  _,commands=self.render('first_run',actions+[{'snapshot':updated}],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},batch,{'action':'first_run_calibrate','confirm':True}])

  updated['result'].update(success=False,error='Could not confirm: SSH.')
  items,commands=self.render('first_run',actions+[{'snapshot':updated}],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},batch])
  self.assertIn('close',[i['action'] for i in items])
  items,commands=self.render('first_run',actions+[{'snapshot':updated},'close'],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},batch])
  self.assertIn('first_run:hardware_confirm',[i['action'] for i in items])

 def test_first_run_loading_and_unavailable_controls(self):
  data=self.feature_data()
  data['first_run']['features_loading']=True
  data['software_controls']['bridge']['checking']=True
  actions=['first_run:features']
  items,_=self.render('first_run',actions,data)
  self.assertIn('first_run:experimental',[i['action'] for i in items])
  self.assertIn('first_run:start',[i['action'] for i in items])
  self.assertIn('first_run:ssh',[i['action'] for i in items])
  self.assertNotIn('first_run:bridge',[i['action'] for i in items])
  staged=actions+['first_run:bridge','first_run:ssh','first_run:experimental','first_run:hardware',
                  'first_run:hardware_confirm']
  _,commands=self.render('first_run',staged,data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'}])
  software={'action':'first_run_features','changes':{'ssh':False}}
  _,commands=self.render('first_run',staged+['close'],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},software])
  applied=copy.deepcopy(data)
  applied['status']['motor_control']={'motor_ready':True}
  applied['result']={'id':1,'action':'first_run_features','success':True}
  _,commands=self.render('first_run',staged+['close',{'snapshot':applied}],data)
  self.assertEqual(commands,[{'action':'first_run_features_refresh'},software,{'action':'first_run_calibrate','confirm':True}])
  ready=copy.deepcopy(data)
  ready['software_controls']['bridge'].pop('checking')
  ready['first_run']['features_loading']=False
  ready['software_controls']['bridge']['available']=False
  items,_=self.render('first_run',actions+[{'snapshot':ready}],data)
  self.assertNotIn('first_run:bridge',[i['action'] for i in items])
  self.assertIn('first_run:ssh',[i['action'] for i in items])

 def test_first_run_wifi_success_and_skip_open_features(self):
  data=self.feature_data()
  data['first_run']['live_fixture']=False
  actions=['first_run:start']
  items,_=self.render('first_run',actions,data)
  self.assertIn('first_run:features',[i['action'] for i in items])
  items,_=self.render('first_run',actions+['wifi_select:{"ssid":"Demo","secured":true}',
                                          'key_done','close'],data)
  self.assertIn('first_run:fluidd',[i['action'] for i in items])

 def test_first_run_welcome_always_shows_cfs_printer_art(self):
  data=copy.deepcopy(self.data)
  data['first_run']['required']=True
  data['platform'].pop('printer_image',None)
  self.render('first_run',data=data)
  fallback=(self.path/'screen.ppm').read_bytes()
  data['platform']['printer_image']=str(ASSETS/'printer-without-cfs-display.png')
  self.render('first_run',data=data)
  self.assertEqual((self.path/'screen.ppm').read_bytes(),fallback)
  data['platform']['printer_image']=str(ASSETS/'printer-with-cfs-base.png')
  self.render('first_run',data=data)
  self.assertEqual((self.path/'screen.ppm').read_bytes(),fallback)

 def test_first_run_printer_art_stays_in_the_same_place(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['first_run']['required']=True
  data['platform']['printer_image']=str(ASSETS/'printer-without-cfs-display.png')
  screens=[[],['first_run:skip'],
           ['first_run:start','first_run:hardware','first_run:calibration'],
           ['first_run:start','first_run:hardware','first_run:calibration']+
           ['first_run:calibration_advance']*5]
  art=[]
  for actions in screens:
   self.render('first_run',actions,data)
   with Image.open(self.path/'screen.ppm') as picture:
    art.append(picture.crop((50,75,250,350)).tobytes())
  self.assertTrue(all(pixels==art[0] for pixels in art[1:]))

 def test_first_run_defers_filament_notice_in_cartographer_editor(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  actions=['first_run:start','first_run:hardware','first_run:cartographer']
  inserted=copy.deepcopy(data)
  inserted['notices']=[{'id':1,'title':'New filament in slot 1A','filament_slot':'A'}]
  items,commands=self.render('first_run',actions+[{'snapshot':inserted}],data)
  self.assertTrue(any(item['action']=='hardware_preview:apply' for item in items))
  self.assertFalse(any(item['action'].startswith('filament_notice:') for item in items))
  self.assertFalse(any(command['action']=='ack' for command in commands))

  with_error=copy.deepcopy(inserted)
  with_error['notices'].append({'id':2,'title':'Request failed'})
  items,_=self.render('first_run',actions+[{'snapshot':with_error}],data)
  self.assertTrue(any(item['action']=='notice_ack:2' for item in items))

  completed=copy.deepcopy(inserted)
  completed['first_run']['required']=False
  items,_=self.render('first_run',actions+[{'snapshot':with_error},'notice_ack:2',
                                          {'snapshot':completed}],data)
  self.assertTrue(any(item['action'].startswith('filament_notice:') for item in items))

 def test_first_run_cartographer_done_applies_only_after_wizard_confirm(self):
  data=copy.deepcopy(self.data)
  data['cartographer_device_connected']=True
  data['first_run'].update(required=True,live_fixture=True)
  actions=['first_run:start','first_run:hardware','first_run:cartographer',
           'hardware_preview:cartographer','hardware_preview:apply']
  items,commands=self.render('first_run',actions,data)
  self.assertFalse(any(command['action']=='hardware_apply' for command in commands))
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))
  _,commands=self.render('first_run',actions+['first_run:hardware_confirm','confirmed'],data)
  applied=[command for command in commands if command['action']=='hardware_apply']
  self.assertEqual(len(applied),1)
  self.assertEqual(applied[0]['changes'],{'cartographer':True})
  self.assertTrue(applied[0]['wizard_calibration'])

 def test_first_run_cartographer_cancel_preserves_other_hardware_draft(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:cartographer','hardware_preview:cartographer',
           'hardware_preview:cancel','first_run:hardware_confirm','confirmed']
  _,commands=self.render('first_run',actions,data)
  applied=[command for command in commands if command['action']=='hardware_apply']
  self.assertEqual(len(applied),1)
  self.assertEqual(applied[0]['changes'],{'dxc2':True})

 def test_first_run_hardware_failure_waits_for_reconnect_then_shows_popup(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  rejected=copy.deepcopy(data)
  rejected['connected']=False
  rejected['status']['webhooks']['state']='shutdown'
  rejected['result']={'id':1,'action':'hardware_apply','success':False,
                      'error':'wait until the printer is ready and idle'}
  rejected['results']=[rejected['result']]
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':rejected}]
  items,commands=self.render('first_run',actions,data)
  self.assertEqual([command['action'] for command in commands if command['action']=='hardware_apply'],
                   ['hardware_apply'])
  self.assertFalse(any(item['action']=='close' for item in items))
  self.assertFalse(any(item['action']=='first_run:hardware_confirm' for item in items))
  ready=copy.deepcopy(rejected)
  ready['connected']=True
  ready['status']['webhooks']['state']='ready'
  items,_=self.render('first_run',actions+[{'snapshot':ready}],data)
  self.assertTrue(any(item['action']=='close' for item in items))
  items,_=self.render('first_run',actions+[{'snapshot':ready},'close'],data)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_waits_for_motors_after_hardware_restart(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  data['status']['motor_control']={'motor_ready':False}
  applied=copy.deepcopy(data)
  applied['result']={'id':1,'action':'hardware_apply','success':True,'error':''}
  applied['results']=[applied['result']]
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':applied}]
  items,commands=self.render('first_run',actions,data)
  self.assertFalse(any(command['action']=='first_run_calibrate' for command in commands))
  self.assertFalse(any(item['action']=='first_run:hardware_confirm' for item in items))
  ready=copy.deepcopy(applied)
  ready['status']['motor_control']['motor_ready']=True
  ready['availability']['first_run_calibrate']={'enabled':True,'reason':''}
  _,commands=self.render('first_run',actions+[{'snapshot':ready}],data)
  self.assertTrue(any(command['action']=='first_run_calibrate' for command in commands))

 def test_first_run_blocked_calibration_does_not_retry_after_motors_initialize(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  data['status']['motor_control']={'motor_ready':False}
  applied=copy.deepcopy(data)
  applied['result']={'id':1,'action':'hardware_apply','success':True,'error':''}
  applied['results']=[applied['result']]
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':applied}]
  blocked=copy.deepcopy(applied)
  blocked['status']['motor_control']['motor_ready']=True
  blocked['availability']['first_run_calibrate']={'enabled':False,
                                                  'reason':'Wait for the filament change to finish'}
  ready=copy.deepcopy(blocked)
  ready['availability']['first_run_calibrate']={'enabled':True,'reason':''}
  items,commands=self.render('first_run',actions+[{'snapshot':blocked},'close',
                                                 {'snapshot':ready}],data)
  self.assertFalse(any(command['action']=='first_run_calibrate' for command in commands))
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_motor_wait_has_recovery_popup(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  data['status']['motor_control']={'motor_ready':False}
  applied=copy.deepcopy(data)
  applied['result']={'id':1,'action':'hardware_apply','success':True,'error':''}
  applied['results']=[applied['result']]
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':applied},
           {'advance_ms':120001}]
  items,_=self.render('first_run',actions,data)
  self.assertTrue(any(item['action']=='close' for item in items))
  items,_=self.render('first_run',actions+['close'],data)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_hardware_failure_times_out_when_printer_never_returns(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  rejected=copy.deepcopy(data)
  rejected['connected']=False
  rejected['status']['webhooks']['state']='shutdown'
  rejected['result']={'id':1,'action':'hardware_apply','success':False,
                      'error':'Klipper or the motors did not become ready within 120 seconds'}
  rejected['results']=[rejected['result']]
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':rejected}]
  items,_=self.render('first_run',actions+[{'advance_ms':15001}],data)
  self.assertTrue(any(item['action']=='close' for item in items))
  items,_=self.render('first_run',actions+[{'advance_ms':15001},'close'],data)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_blocked_hardware_apply_does_not_wait_for_result(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  data['availability']['hardware_apply']={'enabled':False,'reason':'Configuration save pending'}
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed']
  items,commands=self.render('first_run',actions,data)
  self.assertFalse(any(command['action']=='hardware_apply' for command in commands))
  self.assertTrue(any(item['action']=='close' for item in items))
  items,_=self.render('first_run',actions+['close'],data)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_wifi_join_shows_visible_progress_circle(self):
  from PIL import Image
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  actions=['first_run:start','wifi_select:{"ssid":"Demo","secured":false}','confirmed']
  items,commands=self.render('first_run',actions,data)
  self.assertTrue(any(command['action']=='wifi_join' for command in commands))
  self.assertFalse(any(item['action']=='first_run:features' for item in items))
  image=Image.open(self.path/'screen.ppm').convert('RGB')
  circle=image.crop((370,170,430,230))
  self.assertTrue(any(circle.getpixel((x,y))[2]>140 and
                      circle.getpixel((x,y))[2]>circle.getpixel((x,y))[0]*1.5
                      for x in range(circle.width) for y in range(circle.height)))

 def test_first_run_guides_only_on_welcome_and_wifi_scan_has_loading_state(self):
  from PIL import Image, ImageChops
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  data['wifi']['networks']=[]
  self.render('first_run',data=data)
  welcome=Image.open(self.path/'screen.ppm').copy()
  items,_=self.render('first_run',['first_run:start'],data)
  scanning=Image.open(self.path/'screen.ppm').copy()
  self.assertFalse(any(item['action']=='first_run:features' for item in items))
  circle=scanning.crop((370,170,430,230))
  self.assertTrue(any(circle.getpixel((x,y))[2]>140 and
                      circle.getpixel((x,y))[2]>circle.getpixel((x,y))[0]*1.5
                      for x in range(circle.width) for y in range(circle.height)))
  footer=(290,420,500,452)
  self.assertGreater(len(welcome.crop(footer).getcolors(10000)),1)
  self.assertEqual(len(scanning.crop(footer).getcolors(10000)),1)
  busy=copy.deepcopy(data)
  busy['wifi']['busy']=True
  self.render('first_run',['first_run:start',{'snapshot':busy},{'snapshot':data}],data)
  completed=Image.open(self.path/'screen.ppm').copy()
  self.assertEqual(len(completed.crop(footer).getcolors(10000)),1)
  self.assertIsNotNone(ImageChops.difference(scanning.crop((160,185,620,260)),
                                                completed.crop((160,185,620,260))).getbbox())
  fast=copy.deepcopy(data)
  fast['result']={'id':1,'action':'wifi_scan','success':True,'error':''}
  fast['results']=[fast['result']]
  self.render('first_run',['first_run:start',{'snapshot':fast}],data)
  fast_completed=Image.open(self.path/'screen.ppm').copy()
  self.assertIsNone(ImageChops.difference(completed.crop((160,185,620,260)),
                                             fast_completed.crop((160,185,620,260))).getbbox())
  self.render('first_run',['first_run:start',{'advance_ms':15001}],data)
  timed_out=Image.open(self.path/'screen.ppm').copy()
  self.assertIsNone(ImageChops.difference(completed.crop((160,185,620,260)),
                                             timed_out.crop((160,185,620,260))).getbbox())

 def test_first_run_scan_failure_is_shown_once_even_after_spinner_timeout(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  failed=copy.deepcopy(data)
  failed['result']={'id':1,'action':'wifi_scan','success':False,'error':'Scan timed out'}
  failed['results']=[failed['result']]
  for delay in ([],[{'advance_ms':15001}]):
   with self.subTest(delay=delay):
    actions=['first_run:start']+delay+[{'snapshot':failed}]
    items,_=self.render('first_run',actions,data)
    self.assertIn('close',{i['action'] for i in items})
    items,_=self.render('first_run',actions+['close',{'snapshot':failed}],data)
    self.assertNotIn('close',{i['action'] for i in items})
    self.assertFalse(any(i['action'].startswith('notice_ack:') for i in items))
  actions=['first_run:start',{'advance_ms':15001},'first_run:features',{'snapshot':failed}]
  items,_=self.render('first_run',actions,data)
  self.assertNotIn('close',{i['action'] for i in items})
  self.assertIn('first_run:experimental',{i['action'] for i in items})

 def test_first_run_rejected_calibration_returns_to_hardware(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  rejected=copy.deepcopy(data)
  rejected['result']={'id':1,'action':'first_run_calibrate','success':False,
                      'rejected':True,'error':'Wait for the filament change to finish'}
  rejected['results']=[rejected['result']]
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm',
           'close',{'snapshot':rejected},'close']
  items,commands=self.render('first_run',actions,data)
  self.assertIn({'action':'first_run_calibrate','confirm':True},commands)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_failed_calibration_keeps_setup_open(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  failed=copy.deepcopy(data)
  failed['first_run'].update(stage='complete',step=1,failed=['home'])
  failed['result']={'id':1,'action':'first_run_calibrate','success':True}
  failed['results']=[failed['result']]
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm',
           'close',{'snapshot':failed},'close']
  items,commands=self.render('first_run',actions,data)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))
  self.assertFalse(any(command['action']=='first_run_finish' for command in commands))

 def test_first_run_initialization_timeout_exits_to_home_after_acknowledgement(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  timed_out=copy.deepcopy(data)
  timed_out['first_run'].update(stage='initialization_failed',step=6,failed=['save'])
  timed_out['result']={'id':1,'action':'first_run_calibrate','success':True}
  timed_out['results']=[timed_out['result']]
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm',
           'close',{'snapshot':timed_out}]
  items,commands=self.render('first_run',actions,data)
  self.assertIn('close',[item['action'] for item in items])
  self.assertFalse(any(command['action']=='first_run_finish' for command in commands))

  finished=copy.deepcopy(timed_out)
  finished['first_run']['required']=False
  finished['result']={'id':2,'action':'first_run_finish','success':True}
  finished['results'].append(finished['result'])
  items,commands=self.render('first_run',actions+['close',{'snapshot':finished}],data)
  self.assertEqual(sum(command['action']=='first_run_finish' for command in commands),1)
  self.assertIn('open_files',[item['action'] for item in items])

 def test_first_run_debris_retry_returns_to_calibration(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  blocked=copy.deepcopy(data)
  blocked['status']['bed_inspection']={'blocked':True,'reason':'Bed debris detected'}
  blocked['first_run'].update(stage='complete',step=1,failed=['home'])
  blocked['result']={'id':1,'action':'first_run_calibrate','success':True}
  blocked['results']=[blocked['result']]
  blocked['gcode_prompt']={'id':7,'title':'Bed debris detected',
   'detail':'Remove the object from the bed before retrying homing.',
   'buttons':[{'label':'Retry homing','script':'RETRY_BED_INSPECTION','style':'primary'}]}
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm','close',
           {'snapshot':blocked}]
  items,commands=self.render('first_run',actions,data)
  self.assertTrue(any(item['action']=='gcode_prompt_button:0' for item in items))
  self.assertFalse(any(item['action'].startswith('route:') for item in items))
  items,commands=self.render('first_run',actions+['route:home','back',
                                                 'gcode_prompt_button:0'],data)
  self.assertTrue(any(item['action']=='gcode_prompt_button:0' for item in items))
  self.assertIn({'action':'gcode_prompt_button','id':7,'index':0},commands)
  self.assertFalse(any(item['action'].startswith('route:') for item in items))
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)

  retrying=copy.deepcopy(blocked)
  retrying['status']['bed_inspection']['blocked']=False
  retrying['gcode_prompt']=None
  items,commands=self.render('first_run',actions+[{'snapshot':retrying}],data)
  self.assertFalse(any(item['action']=='gcode_prompt_button:0' for item in items))
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)

  retried=copy.deepcopy(retrying)
  retried['result']={'id':2,'action':'bed_inspection_retry','success':True,'error':''}
  retried['results'].append(retried['result'])
  items,commands=self.render('first_run',actions+[{'snapshot':retrying},
                                                {'snapshot':retried},
                                                {'snapshot':retried}],data)
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),2)
  self.assertFalse(any(item['action']=='gcode_prompt_button:0' for item in items))

  failed=copy.deepcopy(retrying)
  failed['result']={'id':2,'action':'bed_inspection_retry','success':False,
                    'error':'Homing could not complete'}
  failed['results'].append(failed['result'])
  items,commands=self.render('first_run',actions+[{'snapshot':retrying},
                                                {'snapshot':failed}],data)
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)
  self.assertTrue(any(item['action']=='close' for item in items))

  first_failed=copy.deepcopy(blocked)
  first_failed['result']={'id':2,'action':'bed_inspection_retry','success':False,
                          'error':'Wait for bed inspection to end'}
  first_failed['results'].append(first_failed['result'])
  second_pending=copy.deepcopy(first_failed)
  second_pending['status']['bed_inspection']['blocked']=False
  second_pending['gcode_prompt']=None
  second_pending['operations']=[{'id':3,'action':'home','label':'Homing',
                                 'resources':['motion'],'interrupt':False}]
  _,commands=self.render('first_run',actions+[{'snapshot':first_failed},
                                             {'snapshot':second_pending}],data)
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)
  second_done=copy.deepcopy(second_pending)
  second_done['operations']=[]
  second_done['result']={'id':3,'action':'bed_inspection_retry','success':True,'error':''}
  second_done['results'].append(second_done['result'])
  _,commands=self.render('first_run',actions+[{'snapshot':first_failed},
                                             {'snapshot':second_pending},
                                             {'snapshot':second_done}],data)
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),2)

  restarted=copy.deepcopy(blocked)
  restarted['session']='replacement-backend-session'
  restarted['first_run'].update(stage='idle',step=0,failed=[])
  cleared=copy.deepcopy(restarted)
  cleared['status']['bed_inspection']['blocked']=False
  cleared['gcode_prompt']=None
  items,commands=self.render('first_run',actions+[{'snapshot':restarted},
                                                {'snapshot':cleared}],data)
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

 def test_first_run_debris_allows_cancelling_without_recalibration(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  blocked=copy.deepcopy(data)
  blocked['first_run'].update(stage='complete',step=1,failed=['home'])
  blocked['status']['bed_inspection']={'blocked':True}
  self.service.merge_display_status({'print_watch':{'blocked':True}},10)
  blocked['gcode_prompt']=self.service.snapshot()['gcode_prompt']
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm','close',
           {'snapshot':blocked},'gcode_prompt_button:1']
  _,commands=self.render('first_run',actions,data)
  self.assertIn({'action':'gcode_prompt_button','id':blocked['gcode_prompt']['id'],'index':1},commands)
  cleared=copy.deepcopy(blocked)
  cleared['status']['bed_inspection']['blocked']=False
  cleared['gcode_prompt']=None
  cleared['result']={'id':2,'action':'bed_inspection_cancel','success':True,'error':''}
  cleared['results'].append(cleared['result'])
  items,commands=self.render('first_run',actions+[{'snapshot':cleared}],data)
  self.assertTrue(any(i['action']=='first_run:hardware_confirm' for i in items))
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)
  failed=copy.deepcopy(blocked)
  failed['result']={'id':2,'action':'bed_inspection_cancel','success':False,
                    'error':'Wait for bed inspection to end'}
  failed['results'].append(failed['result'])
  cleared['result']['id']=3
  cleared['results'].insert(0,failed['result'])
  items,commands=self.render('first_run',actions+[{'snapshot':failed},
      'gcode_prompt_button:1',{'snapshot':cleared}],data)
  self.assertTrue(any(i['action']=='first_run:hardware_confirm' for i in items))
  self.assertEqual(sum(c['action']=='first_run_calibrate' for c in commands),1)

 def test_first_run_z_alignment_updates_calibration_timeline(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True,stage='calibrating',step=0,
                           z_align=False)
  aligned=copy.deepcopy(data)
  aligned['first_run']['z_align']=True
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm','close']
  self.render('first_run',actions,data)
  original=(self.path/'screen.ppm').read_bytes()
  self.render('first_run',actions+[{'snapshot':aligned}],data)
  self.assertNotEqual((self.path/'screen.ppm').read_bytes(),original)

 def test_first_run_klipper_start_failure_omits_printer_log_address(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  failed=copy.deepcopy(data)
  failed['result']={'id':1,'action':'hardware_apply','success':False,
                    'error':'Klipper or the motors did not become ready within 120 seconds'}
  failed['results']=[failed['result']]
  failed['wifi']['ip_address']='192.0.2.21'
  actions=['first_run:start','first_run:hardware','hardware_preview:dxc2',
           'first_run:hardware_confirm','confirmed',{'snapshot':failed}]
  _,commands=self.render('first_run',actions,data)
  self.assertTrue(any(command['action']=='hardware_apply' for command in commands))
  wifi_message=(self.path/'screen.ppm').read_bytes()
  failed['wifi']['ip_address']=''
  failed['platform']['interfaces']={'ethernet':{'link':True,'address':'192.0.2.22'}}
  self.render('first_run',actions,data)
  ethernet_message=(self.path/'screen.ppm').read_bytes()
  self.assertEqual(wifi_message,ethernet_message)

 def test_first_run_backend_session_change_recovers_calibration(self):
  data=copy.deepcopy(self.data)
  data['first_run'].update(required=True,live_fixture=True)
  restarted=copy.deepcopy(data)
  restarted['session']='replacement-backend-session'
  restarted['first_run'].update(stage='idle',step=0,failed=[])
  actions=['first_run:start','first_run:hardware','first_run:hardware_confirm',
           'close',{'snapshot':restarted},'close']
  items,commands=self.render('first_run',actions,data)
  self.assertIn({'action':'first_run_calibrate','confirm':True},commands)
  self.assertTrue(any(item['action']=='first_run:hardware_confirm' for item in items))

if __name__=='__main__':unittest.main()
