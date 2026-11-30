"""On-demand screw wizard coordinator. No persistent worker, timers or macros.

The service reserves printer resources for run()'s entire lifetime, including
manual turns. All printer IO goes through the existing Moonraker client. Import
and construction perform no IO. Snapshot state is replaced, never mutated.
"""
from collections import deque
from copy import deepcopy
from dataclasses import asdict
import json
import math
from pathlib import Path
import queue
import re
import statistics
import threading
import time
import uuid

from .solver import Profile, Screw, Session, Surface, span


class Cancelled(Exception):
    pass


def numbers(value):
    if isinstance(value, str):
        value = value.replace('\n', ',').split(',')
    result = tuple(float(v) for v in value if str(v).strip())
    if not all(math.isfinite(v) for v in result):
        raise ValueError('Non-finite configuration value')
    return result


def mesh_surface(mesh, noise):
    rows = mesh.get('probed_matrix', [])
    if not 3 <= len(rows) <= 64 or not 3 <= len(rows[0]) <= 64 or any(len(r) != len(rows[0]) for r in rows):
        raise ValueError('A complete measured mesh is required')
    nx, ny = len(rows[0]), len(rows)
    low, high = numbers(mesh['mesh_min']), numbers(mesh['mesh_max'])
    if len(low) != 2 or len(high) != 2 or any(a >= b for a,b in zip(low, high)):
        raise ValueError('Invalid mesh bounds')
    xy = tuple((low[0]+(high[0]-low[0])*x/(nx-1),
                low[1]+(high[1]-low[1])*y/(ny-1)) for y in range(ny) for x in range(nx))
    return Surface(xy, tuple(float(v) for row in rows for v in row), noise_mm=noise)


def hardware_profile(settings, name):
    """Configured supports work across model sizes; never scale invented profiles."""
    config = settings.get('screws_tilt_adjust', {})
    if config:
        thread=config.get('screw_thread','')
        if isinstance(thread,int):thread=('CW-M3','CCW-M3','CW-M4','CCW-M4','CW-M5','CCW-M5','CW-M6','CCW-M6')[thread] if 0<=thread<8 else ''
        match = re.fullmatch(r'(CW|CCW)-M([3456])', str(thread).upper())
        if not match:
            raise ValueError('Configure a supported screw_thread in screws_tilt_adjust')
        travel = {'3': .5, '4': .7, '5': .8, '6': 1.0}[match[2]] * (1 if match[1] == 'CW' else -1)
        screws = []
        for i in range(1,5):
            point = numbers(config.get('screw'+str(i), ()))
            if len(point) != 2:
                raise ValueError('Four configured screw positions are required')
            screws.append(Screw(str(config.get('screw'+str(i)+'_name', 'Screw '+str(i))),*point,travel))
        return Profile(tuple(screws)), 'printer configuration'
    from .profiles import PROFILES, NAMES
    key=re.sub(r'[^a-z0-9]','',name.lower()).removeprefix('creality').removesuffix('combo')
    reference=PROFILES.get(key)
    if reference:
        return Profile(tuple(Screw(label,*point,reference['clockwise_mm_per_turn'])
                             for label,point in zip(NAMES,reference['points']))),reference['source']
    raise ValueError('Screw geometry is unavailable for this printer model')



class BedScrewWizard:
    def __init__(self, mr, config, lock, changed, config_path=None, *,
                 measurement_error_mm=.005, thermal_settle_seconds=90, response_provider=None):
        self.mr, self.config, self.lock, self.changed = mr, config, lock, changed
        self.config_path = Path(config_path) if config_path else None
        self.noise = measurement_error_mm
        self.default_soak_seconds = thermal_settle_seconds
        self.soak_seconds = thermal_settle_seconds
        self.response_provider = response_provider
        self.settings = {}
        self.use_cart = False
        self.bed_temperature,self.nozzle_temperature=50.,140.
        self.state = {'enabled': True,
                      'active':False,'stage':0,'revision':0,'step_id':0}
        self.cancelled = threading.Event()
        self.inbox = queue.Queue(maxsize=1)
        self.claimed = False
        self.finishing = False
        self.session = None
        self.contact_cache = {}
        self.motion_uncertain = False
        self.owned_heaters = False
        self.saved_state = False
        self.live = None
        self.finished = False
        self.latest_mesh_profile = None

    @staticmethod
    def validate_start(request, settings):
        sections={key.casefold() for key in settings}
        if 'prtouch_mainline' not in settings and 'prtouch_v2' not in settings:
            raise ValueError('PR Touch is required for homing and contact checks.')
        if 'gcode_macro nozzle_clear' not in sections:
            raise ValueError('The nozzle-cleaning routine is unavailable.')
        if request.get('use_cartographer') is True:
            cart=settings.get('cartographer',{})
            if not cart or str(cart.get('register_as_probe',True)).lower() not in ('false','0'):
                raise ValueError('Cartographer must be set up for meshing only, with PR Touch as the probe. Check its configuration, then reopen the wizard.')
            if ('gcode_macro _cartographer_nozzle_prepare_scan' not in sections and
                    not any(key.startswith('cartographer scan_model ') for key in sections)):
                raise ValueError('No Cartographer scan model or preparation routine was found. Complete its calibration, then reopen the wizard.')
        values=[]
        for key,heater,default in (('bed_temperature','heater_bed',50),('nozzle_temperature','extruder',140)):
            value=float(request.get(key,default))
            limits=settings.get(heater,{})
            low=max(0.,float(limits.get('min_temp',0)))
            high=float(limits.get('max_temp',0))
            probe=settings.get('prtouch_mainline',settings.get('prtouch_v2',{}))
            if heater=='heater_bed':high=min(high,float(probe.get('s_bed_max_temp',high)))
            else:
                low=max(low,float(probe.get('s_hot_min_temp',low)))
                high=min(high,float(probe.get('s_hot_max_temp',high)))
                # The managed add-on's nozzle-reference routine requires <=155 C.
                if request.get('managed_cartographer') and request.get('use_cartographer'):high=min(high,155.)
            if isinstance(request.get(key),bool) or not math.isfinite(value) or not low<=value<=high or high<=0:
                raise ValueError('The selected temperature is outside the configured heater limits.')
            values.append(value)
        if float(settings.get('extruder',{}).get('max_temp',0))<=200:
            raise ValueError('The nozzle temperature limit is too low for the cleaning routine.')
        return tuple(values)

    def reject_start(self, session_id, message):
        if not isinstance(session_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}',session_id):
            raise ValueError('Invalid wizard session ID')
        self.publish(15,session_id=session_id,active=False,message=message,progress_steps=[])

    def snapshot(self):
        return self.state

    def publish(self, stage=None, **values):
        with self.lock:
            if self.cancelled.is_set() and self.claimed and stage not in (0,15,17):
                return
            state = dict(self.state, **values)
            if stage is not None:
                state['stage'] = stage
            # Telemetry that does not change guidance does not wake the renderer.
            if all(self.state.get(k) == v for k,v in state.items()):
                return
            if state.get('stage') != self.state.get('stage') or state.get('decision') != self.state.get('decision'):
                state['step_id'] = self.state.get('step_id',0)+1
            state['revision'] = self.state.get('revision',0)+1
            self.state = state
            self.changed()

    def claim(self, session_id=None):
        """Called under the service reservation lock BEFORE launching its worker."""
        if not self.state['enabled']:
            raise ValueError('Bed screw adjustment is disabled')
        if self.claimed:
            raise ValueError('Bed screw adjustment is already running')
        if session_id is not None and (not isinstance(session_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}',session_id)):
            raise ValueError('Invalid wizard session ID')
        if session_id and session_id == self.state.get('session_id'):
            raise ValueError('This start request has already been used')
        self.claimed = True
        self.finishing = False
        self.cancelled.clear()
        self.inbox = queue.Queue(maxsize=1)
        self.session = None
        self.contact_cache = {}
        self.motion_uncertain = self.owned_heaters = self.saved_state = False
        self.live = None
        self.finished = False
        self.latest_mesh_profile = None
        self.state = {'enabled':True,'active':True,'stage':2,'revision':self.state['revision']+1,
                      'session_id':session_id or uuid.uuid4().hex,'message':'Checking printer setup','step_id':1}

    def abort(self):
        """Wake an active session on cancellation/restart; never performs IO."""
        if not self.claimed:return
        self.cancelled.set()
        self.publish(17,message='Cancelling bed screw adjustment',adjustment_ready=False,
                     progress_steps=self._steps(('Waiting for the current printer command','Turning off heaters and parking bed'),0))
        try:self.inbox.put_nowait(('cancel',self.state['revision']))
        except queue.Full:pass

    def abandon(self):
        # Finish is queued before the UI leaves. Navigation/disconnect must not
        # turn that final acknowledgement into Cancel and discard its mesh.
        if not self.finishing:self.abort()

    def command(self, request):
        verb = request.get('verb')
        if verb not in ('next','check','trial','finish','cancel'):
            raise ValueError('Unknown bed screw wizard action')
        with self.lock:
            if request.get('session_id') != self.state.get('session_id'):
                raise ValueError('This bed adjustment session is no longer active')
            if not self.claimed:
                if verb in ('cancel','finish'):return
                raise ValueError('This bed adjustment session is no longer active')
            if verb == 'cancel':
                self.abort()
                return
            if request.get('step_id') != self.state['step_id']:
                raise ValueError('The bed adjustment screen changed; retry')
            allowed = {4:{'next','finish'},5:{'check'},
                       12:{'finish'},14:{'trial','finish'},15:{'finish'}}
            if verb not in allowed.get(self.state['stage'],set()):
                raise ValueError('Wait for the current measurement')
            if verb=='check' and self.use_cart and not self.state.get('adjustment_ready'):
                raise ValueError('Wait for acceptable Cartographer guidance before continuing')
            try:self.inbox.put_nowait((verb,self.state['revision']))
            except queue.Full:raise ValueError('A wizard action is already pending') from None
            if verb=='finish' and self.state['stage'] in (12,14,15):self.finishing=True

    def _check_cancel(self):
        if self.cancelled.is_set():
            raise Cancelled()

    def _query(self, *objects):
        self._check_cancel()
        result = self.mr.status_snapshot({name:None for name in
            ('webhooks','print_stats','toolhead','gcode_move')+objects})['status']
        if result.get('webhooks',{}).get('state') != 'ready':
            raise RuntimeError('Printer connection is not ready')
        if result.get('print_stats',{}).get('state') in ('printing','paused'):
            raise RuntimeError('A print started; bed adjustment stopped')
        origin = result.get('gcode_move',{}).get('homing_origin',[0,0,0])
        if any(abs(float(v)) > .000001 for v in origin[:3]):
            raise RuntimeError('Bed adjustment requires zero XYZ G-code offsets')
        return result

    def _gcode(self, script, *, timeout=900):
        self._query()
        try:
            self.mr.run_gcode(script, timeout=timeout)
        except (TimeoutError, OSError):
            # A timed-out request can still be executing. Never queue cleanup
            # motion behind an operation whose completion is unknown.
            self.motion_uncertain = True
            raise
        self._check_cancel()

    def _wait(self, seconds):
        if self.cancelled.wait(seconds):
            raise Cancelled()

    def _console(self, message):
        # Existing commands only. No heartbeat polling outside this session.
        commands=[]
        if 'respond' in self.settings:
            commands.append('RESPOND TYPE=echo MSG='+json.dumps('Bed screw adjustment: '+message))
        if 'display_status' in self.settings:
            commands.append('M117 Bed screw adjustment: '+message)
        if commands:self._gcode('\n'.join(commands))

    @staticmethod
    def _steps(labels, current):
        return [dict(label=label,state='done' if i<current else 'current' if i==current else 'pending')
                for i,label in enumerate(labels)]

    def _phase(self, index, message):
        labels=('Unloading filament', 'Homing X, Y, Z', 'Cleaning nozzle',
                'Heat-soaking bed', 'Aligning Z', 'Checking bed above screws', 'Meshing bed')
        self.publish(2,message=message,prep_steps=self._steps(labels,index),soak_remaining=None)
        self._console(message)

    def _filament(self):
        objects=('filament_switch_sensor filament_sensor',)+(('k2_cfs',) if 'k2_cfs' in self.settings else ())
        status=self._query(*objects)
        cfs=status.get('k2_cfs',{})
        detected=status.get('filament_switch_sensor filament_sensor',{}).get('filament_detected')
        if detected is None:
            raise ValueError('Filament sensor state is unavailable. Check the toolhead sensor before continuing.')
        if cfs.get('fitted') and cfs.get('active_slot'):
            if 'gcode_macro cfs_unload_active' not in {k.casefold() for k in self.settings}:
                raise ValueError('Filament is loaded. Unload it from the Filament screen before continuing.')
            self._console('Unloading CFS slot '+str(cfs['active_slot']))
            self._gcode('CFS_UNLOAD_ACTIVE CONFIRM=1')
            status=self._query(*objects)
            if (status.get('k2_cfs',{}).get('active_slot') or
                    status.get('filament_switch_sensor filament_sensor',{}).get('filament_detected') is not False):
                raise RuntimeError('Filament is still detected after unloading. Remove it before continuing.')
        elif detected:
            raise ValueError('Filament is detected without an active CFS slot. Unload the rear spool before continuing.')

    def _temperatures(self):
        deadline = time.monotonic()+1800
        stable_since = None
        last_console=None
        while time.monotonic() < deadline:
            status = self._query('heater_bed','extruder')
            now=time.monotonic()
            if self.bed_temperature==0 or abs(status['heater_bed']['temperature']-self.bed_temperature) <= 1:
                if stable_since is None:stable_since=now
                remaining=max(0,math.ceil(self.soak_seconds-(now-stable_since)))
                message='Bed heat soak: %d:%02d remaining' % divmod(remaining,60)
                if remaining==0 and (self.nozzle_temperature==0 or abs(status['extruder']['temperature']-self.nozzle_temperature)<=2):return
                if remaining==0:message='Bed soak complete; waiting for nozzle at %g C' % self.nozzle_temperature
            else:
                stable_since=None
                remaining=self.soak_seconds
                message='Heating bed to %g C (currently %.1f C)' % (self.bed_temperature,status['heater_bed']['temperature'])
            self.publish(message=message,soak_remaining=remaining)
            marker=(('heating',int(now/30)) if stable_since is None else ('soak',math.ceil(remaining/30)))
            if marker!=last_console:
                self._console(message);last_console=marker
            self._wait(.5)
        raise RuntimeError('Heating did not stabilize')

    def _position(self, x, y, z=None):
        if not (self.x_limits[0] <= x <= self.x_limits[1] and self.y_limits[0] <= y <= self.y_limits[1]):
            raise ValueError('Measurement point is outside the configured travel limits')
        status = self._query()
        if set(status.get('toolhead',{}).get('homed_axes','')) != set('xyz'):
            raise RuntimeError('Home reference was lost')
        current = status['toolhead']['position'][2]
        clearance = max(self.clearance,current)
        if clearance > self.z_max:
            raise RuntimeError('Insufficient Z travel for safe clearance')
        moves=['G90']
        if clearance-current>.00001:
            moves.append('G1 Z%.5f F%.0f' % (clearance,self.z_speed*60))
        position=status['toolhead']['position']
        if abs(position[0]-x)>.00001 or abs(position[1]-y)>.00001:
            moves.append('G1 X%.5f Y%.5f F%.0f' % (x,y,self.xy_speed*60))
        if len(moves)>1:self._gcode('\n'.join(moves))
        if z is None and clearance>self.clearance:
            self._gcode('G1 Z%.5f F%.0f' % (self.clearance,self.z_speed*60))
        if z is not None:
            if not .8 <= z < self.clearance:raise ValueError('Invalid sensing height')
            self._gcode('G1 Z%.5f F300\nM400' % z)

    def _contact(self, point):
        self._position(*point)
        self._gcode('PROBE SAMPLES=1')
        probe = self._query('probe')['probe']
        value = float(probe.get('last_z_result',float('nan')))
        position = probe.get('last_probe_position', [])
        if (not math.isfinite(value) or len(position) < 3 or
                any(abs(float(a)-b) > .1 for a,b in zip(position[:2],point))):
            raise RuntimeError('PR Touch did not return a measurement at the requested location')
        # Retract before another traversal, even if subsequent processing fails.
        self._gcode('G90\nG1 Z%.5f F%.0f' % (self.clearance,self.z_speed*60))
        return value

    def _initial_check(self):
        self.publish(2,message='Checking the center and screw locations')
        self._console('Checking center reference and four screw locations with PR Touch')
        x0,y0=self.bounds[0];x1,y1=self.bounds[1]
        points=(((x0+x1)/2,(y0+y1)/2),)+tuple((s.x,s.y) for s in self.profile.screws)
        measurements=[]
        for n,point in enumerate(points,1):
            self.publish(message='Checking bed clearance: point %d of %d' % (n,len(points)))
            value=self._contact(point)
            measurements.append(value)
            if max(abs(v-measurements[0]) for v in measurements) > self.clearance-2:
                raise RuntimeError('Bed tilt exceeds the measurement clearance. Preliminary manual alignment is required before meshing.')
        # A short reference repeat distinguishes obvious drift/nozzle contamination.
        again=self._contact(points[0])
        if abs(again-measurements[0]) > max(.02,4*self.noise):
            raise RuntimeError('PR Touch reference is not stable; check the nozzle and let the bed settle')

    def _survey(self, final=False, broader=False, settle=False):
        self.live=None
        labels=(('Meshing bed with Cartographer' if self.use_cart else 'Meshing bed with PR Touch'),
                'Calculating next adjustment') if broader else ('Meshing bed','Comparing surface alignment')
        stage=10 if broader else 11 if final else 3
        if settle:
            labels=('Waiting for the bed to settle',)+labels
            self.publish(stage,message='Waiting for the bed to settle',live_message='',
                         progress_steps=self._steps(labels,0))
            self._wait(1)
        self.publish(stage,message='Scanning the full bed' if self.use_cart else 'Probing the full bed',live_message='',
                     progress_steps=self._steps(labels,1 if settle else 0))
        # METHOD selects the probe path while retaining regular bounds/density.
        self._console('Scanning full bed with Cartographer' if self.use_cart else 'Probing full bed with PR Touch')
        method='scan' if self.use_cart else 'automatic'
        self._gcode('BED_MESH_CALIBRATE METHOD=%s ADAPTIVE=0' % method,timeout=3600)
        raw=self._query('bed_mesh')['bed_mesh']
        surface=mesh_surface(raw,self.noise)
        profile=raw.get('profile_name','default')
        self.latest_mesh_profile=profile if isinstance(profile,str) and re.fullmatch(r'[A-Za-z0-9_. -]{1,64}',profile) else None
        # Contact checks and stationary guidance must use physical coordinates,
        # without the just-generated mesh changing motion underneath them.
        self._gcode('BED_MESH_CLEAR')
        self.contact_cache={}  # A mesh wrapper may refresh the probe reference.
        if self.session and surface.xy != self.session.surface.xy:
            raise RuntimeError('Mesh bounds or density changed during the session')
        clean={k:deepcopy(raw[k]) for k in ('mesh_min','mesh_max','probed_matrix')}
        self.publish(after=clean,message='Evaluating the measured surface',
                     progress_steps=self._steps(labels,len(labels)-1))
        return surface,clean

    def _response(self, surface):
        # Validated mechanical response may be supplied by an integrating developer.
        return self.response_provider(surface) if self.response_provider else None

    def _reference_contacts(self, decision):
        # Paired PR Touch contacts; never subtract Cartographer Z from contact Z.
        contacts={}
        for n,i in enumerate(decision.check_indices,1):
            self.publish(message='Measuring screw reference %d of %d' % (n,len(decision.check_indices)))
            contacts[i]=self.contact_cache[i] if i in self.contact_cache else self._contact(self.session.surface.xy[i])
        return contacts

    def _prepare_adjustment(self, decision):
        if self.use_cart:
            # The fresh mesh is the surface baseline. No redundant PR Touch
            # round and no subtraction between readings from different sensors.
            labels=('Moving Cartographer above the screw','Capturing live starting reading')
            self.before_contacts={}
            self.publish(16,message='Moving Cartographer above '+decision.screw,
                         decision=asdict(decision),progress_steps=self._steps(labels,0))
            self._console('Preparing live guidance for '+decision.screw)
            self._park_live(decision,labels)
        else:
            labels=('Measuring reference points','Moving to screw location')
            self.publish(16,message='Measuring before-adjustment reference points',
                         decision=asdict(decision),progress_steps=self._steps(labels,0))
            self.before_contacts=self._reference_contacts(decision)
            self.contact_cache={}
            self.publish(message='Moving to the screw location',progress_steps=self._steps(labels,1))
            screw=next(s for s in self.profile.screws if s.name==decision.screw)
            x=min(max(screw.x,self.bounds[0][0]),self.bounds[1][0])
            y=min(max(screw.y,self.bounds[0][1]),self.bounds[1][1])
            self._position(x,y)
        guidance=('Turn slowly' if self.live and self.live['reference'] is not None else
                  'Live guidance unavailable\nCancel and use PR Touch') if self.use_cart else ''
        self.publish(5,message='',decision=asdict(decision),live_message=guidance,adjustment_ready=not self.use_cart)

    def _park_live(self, decision, progress_labels=None):
        screw=next(s for s in self.profile.screws if s.name==decision.screw)
        point=(min(max(screw.x,self.bounds[0][0]),self.bounds[1][0]),
               min(max(screw.y,self.bounds[0][1]),self.bounds[1][1]))
        offset=numbers((self.settings['cartographer'].get('x_offset',0),self.settings['cartographer'].get('y_offset',0)))
        height=float(self.settings.get('cartographer scan',{}).get('mesh_height',3))
        self._position(point[0]-offset[0],point[1]-offset[1],height)
        if progress_labels:
            self.publish(message='Capturing live starting reading',progress_steps=self._steps(progress_labels,1))
        self._wait(1)
        config=self.mr.request('/printer/objects/query?configfile')['status']['configfile']
        status=self._query('cartographer')['cartographer']
        name=status.get('scan',{}).get('current_model','')
        key='cartographer scan_model '+name
        record=(config.get('save_config_pending_items',{}).get(key) or
                config.get('settings',{}).get(key) or config.get('config',{}).get(key))
        if not record:
            self.publish(live_message='Use the approximate turn')
            return
        coefficients=numbers(record['coefficients']);domain=numbers(record['domain'])
        if len(domain)!=2 or domain[0]>=domain[1] or not coefficients:
            raise ValueError('Unsupported Cartographer scan model')
        index=min(range(len(self.session.surface.xy)),key=lambda i:math.dist(point,self.session.surface.xy[i]))
        self.live={'coefficients':coefficients,'domain':domain,'reference':None,
                   'target':decision.expected_delta_mm[index],'last_sample':None,
                   'last_new_at':time.monotonic(),'samples':deque(maxlen=5),
                   'position':None,'start_temperature':None,
                   'offset':float(record.get('z_offset',0))}
        for _ in range(5):
            self._live_tick();self._wait(.45)
        if (self.live and len(self.live['samples'])>=3 and
                span(self.live['samples'])<=max(.015,4*self.noise)):
            self.live['reference']=statistics.median(self.live['samples'])
        else:
            self.live=None

    def _guidance(self, message, acceptable=False):
        self.publish(live_message=message,adjustment_ready=acceptable)

    def _live_tick(self):
        if not self.live:return
        data=self._query('cartographer')
        sample=data.get('cartographer',{}).get('mcu',{}).get('last_sample',{})
        stamp=sample.get('time')
        live=self.live
        if stamp is None or stamp==live['last_sample']:
            if time.monotonic()-live['last_new_at']>2:
                self._guidance('Reading unavailable\nRelease the knob')
            return
        live['last_sample']=stamp;live['last_new_at']=time.monotonic()
        position=sample.get('position',{})
        xyz=tuple(float(position.get(k,float('nan'))) for k in ('x','y','z'))
        if not all(map(math.isfinite,xyz)):raise RuntimeError('Invalid Cartographer sample position')
        if live['position'] is None:live['position']=xyz
        if max(abs(a-b) for a,b in zip(xyz,live['position']))>.01:
            raise RuntimeError('The printer moved during live screw guidance')
        frequency=float(sample.get('frequency',0))
        if not math.isfinite(frequency) or frequency<=0:raise RuntimeError('Invalid Cartographer frequency')
        inverse=1/frequency;low,high=live['domain']
        if not low<=inverse<=high:raise RuntimeError('Cartographer reading is outside its calibrated range')
        x=2*(inverse-low)/(high-low)-1
        distance=0.0
        for coefficient in reversed(live['coefficients']):distance=distance*x+coefficient
        distance-=live['offset']
        if not math.isfinite(distance):raise RuntimeError('Invalid Cartographer distance')
        if distance<1.2:
            self._guidance('Stop turning\nClearance is low')
            self._gcode('G90\nG1 Z%.5f F600\nM400' % min(self.z_max,xyz[2]+5))
            raise RuntimeError('Sensing clearance became too small; adjustment stopped')
        temperature=float(sample.get('temperature',float('nan')))
        if not math.isfinite(temperature):raise RuntimeError('Cartographer temperature is unavailable')
        if live['start_temperature'] is None:live['start_temperature']=temperature
        drift=abs(temperature-live['start_temperature'])
        if drift>2:live['temperature_drift']=True
        elif drift<1.5:live['temperature_drift']=False
        if live.get('temperature_drift'):
            self._guidance('Live reading is drifting\nWait for a stable reading')
            return
        live['samples'].append(distance)
        if live['reference'] is None or len(live['samples'])<3:return
        values=live['samples']
        threshold=max(.015,4*self.noise)
        changes=[b-a for a,b in zip(values,list(values)[1:])]
        smooth=all(v>=-self.noise for v in changes) or all(v<=self.noise for v in changes)
        noisy=span(values)>threshold and not smooth
        now=time.monotonic()
        if noisy:
            self.publish(adjustment_ready=False)
            live['stable_since']=None
            if live.get('unstable_since') is None:live['unstable_since']=now
            if now-live['unstable_since']>=2:live['settle_latched']=True
        else:
            live['unstable_since']=None
            if span(values)<=threshold*.6:
                if live.get('stable_since') is None:live['stable_since']=now
                if now-live['stable_since']>=1:live['settle_latched']=False
            else:live['stable_since']=None
        if live.get('settle_latched'):
            self._guidance('Release the knob\nLet the reading settle')
            return
        moved=live['reference']-statistics.median(values)
        target=live['target']
        if abs(target)<4*self.noise:
            kind='check'
        else:
            fraction=moved/target
            kind=('wrong' if fraction<-.2 else 'past' if fraction>1.2 else
                  'good' if fraction>=.9 else 'almost' if fraction>=.7 else 'slow')
            previous=live.get('guidance','slow')
            if previous=='good' and .8<=fraction<=1.2:kind='good'
            elif previous=='almost' and .6<=fraction<.9:kind='almost'
            elif previous=='wrong' and fraction<-.1:kind='wrong'
            elif previous=='past' and fraction>1.1:kind='past'
        if live.get('candidate')!=kind:
            live['candidate']=kind;live['candidate_since']=now
        if kind!=live.get('guidance','slow') and now-live.get('candidate_since',now)<1:
            if kind not in ('good','check'):self.publish(adjustment_ready=False)
            return
        live['guidance']=kind
        messages={'wrong':'Wrong direction\nTurn back slowly','past':'Past the target\nTurn back slightly',
                  'good':'Good\nRelease the knob','almost':'Almost there\nTurn slowly',
                  'slow':'Turn slowly','check':'Tap Next to verify'}
        self._guidance(messages[kind],acceptable=kind in ('good','check'))

    def _check_adjustment(self):
        self.live=None
        if self.use_cart:
            self.session.require_surface_verification(self.session.pending.action_id)
            surface,_=self._survey(broader=True,settle=True)
            return self.session.observe_surface(surface)
        labels=('Waiting for the bed to settle','Measuring reference points','Calculating next guidance')
        self.publish(7,message='Waiting for the bed to settle',live_message='',
                     progress_steps=self._steps(labels,0))
        self._wait(1)
        decision=self.session.pending
        self.publish(7,message='PR Touch is checking the adjustment',
                     progress_steps=self._steps(('Waiting for the bed to settle','Measuring reference points','Calculating next guidance'),1))
        after={i:self._contact(self.session.surface.xy[i]) for i in decision.check_indices}
        deltas={i:after[i]-self.before_contacts[i] for i in after}
        self.contact_cache=after
        self.publish(message='Calculating next guidance',
                     progress_steps=self._steps(('Waiting for the bed to settle','Measuring reference points','Calculating next guidance'),2))
        return self.session.observe(decision.action_id,deltas,noise_mm=self.noise)

    def _diagnose(self, decision):
        self.publish(16 if not self.session.actions else 7,message='Checking nearby surface points',
                     progress_steps=self._steps(('Checking nearby surface points','Updating recommendations'),0))
        surface=self.session.surface
        if decision.reason=='confirm_scan_approach':
            # Revisit from opposing X approaches at safe clearance, without
            # rewriting regular meshing settings or silently accepting stripes.
            for i in decision.check_indices:
                point=surface.xy[i]
                a=self._contact(point)
                alternate=min(self.x_limits[1],point[0]+5)
                self._position(alternate,point[1])
                b=self._contact(point)
                if abs(a-b)>max(.02,4*self.noise):
                    raise RuntimeError('The measured height changed when the probe approached from another direction. Check that the build plate is seated and the nozzle is clean, then restart the wizard.')
            self.session.confirm_approach()
        elif decision.reason=='confirm_local_features':
            for i in decision.check_indices:
                point=surface.xy[i]
                neighbors=sorted((j for j in range(len(surface.xy)) if j!=i),key=lambda j:math.dist(point,surface.xy[j]))[:3]
                first=self._contact(point);again=self._contact(point)
                if abs(first-again)>max(.02,4*self.noise):
                    raise RuntimeError('Probe readings at the same spot differ. Check the build plate seating, clean the nozzle, and restart the wizard.')
                reference=statistics.median((first,again))
                for j in neighbors:
                    value=self._contact(surface.xy[j])
                    tolerance=max(.03,6*self.noise)
                    expected=surface.z[i]-surface.z[j]
                    if abs((reference-value)-expected)>tolerance:
                        # Confirm the neighbour before treating one noisy tap as
                        # a contradiction of the raw mesh. Keep the same limits.
                        repeated=self._contact(surface.xy[j])
                        if abs(value-repeated)>max(.02,4*self.noise):
                            raise RuntimeError('Probe readings at the same spot differ. Check the build plate seating, clean the nozzle, and restart the wizard.')
                        value=statistics.median((value,repeated))
                        if abs((reference-value)-expected)>tolerance:
                            raise RuntimeError('Repeated probe checks differ from the original bed measurements. Check the plate seating and nozzle, then measure again.')
            self.session.confirm_features(decision.check_indices)
        else:
            survey,_=self._survey(broader=True)
            return self.session.observe_surface(survey)
        self.publish(message='Updating recommendations',
                     progress_steps=self._steps(('Checking nearby surface points','Updating recommendations'),1))
        return self.session.suggest()

    def _decision(self, decision):
        # Check already authorizes the measurements needed to verify the turn.
        # Internal uncertainty requests do not create another confirmation page.
        for _ in range(4):
            if decision.kind=='ready':decision=self.session.suggest()
            elif decision.kind=='measure':decision=self._diagnose(decision)
            elif decision.kind=='verify':
                survey,_=self._survey(final=True)
                decision=self.session.observe_surface(survey)
            else:break
        if decision.kind in ('ready','measure','verify'):
            raise RuntimeError('Repeated bed measurements did not agree. Check that the build plate is seated and the nozzle is clean, then restart the wizard.')
        if decision.kind=='adjust':
            self._prepare_adjustment(decision)
        elif decision.kind=='stop' and decision.reason=='trial_worsened_surface_review_required':
            self.publish(12,message='',result_warning='The trial increased bed variation. Review the result before printing.',
                         decision=asdict(decision))
        elif decision.kind=='stop' and decision.reason in ('no_verified_progress','action_limit'):
            self.publish(12,message='No clear improvement was measured; further turns are unlikely to help',
                         decision=asdict(decision))
        elif decision.kind=='complete':
            before=self.state.get('before',{}).get('probed_matrix',[])
            original=[z for row in before for z in row]
            if self.session.actions and original and span(original)-span(self.session.surface.z)>max(.012,4*self.noise):
                self.publish(12,message='',decision=asdict(decision))
                return
            self.publish(14,message='Further screw adjustment is unlikely to improve the surface significantly. Bed shimming may help raise remaining low areas.',
                         decision=asdict(decision))
        else:
            self.publish(15,message=decision.reason.replace('_',' '),decision=asdict(decision))

    def run(self, request, settings, name):
        """Runs only in the service's reserved operation thread; exits on Finish/Cancel."""
        try:
            if not self.claimed:raise ValueError('A service resource reservation is required')
            if request.get('confirm') is not True:raise ValueError('Accept the experimental feature before starting')
            self.settings=settings
            self.soak_seconds=600 if request.get('extended_soak') is True else self.default_soak_seconds
            self.use_cart=request.get('use_cartographer') is True and request.get('mesh_only_confirmed') is True
            self.bed_temperature,self.nozzle_temperature=self.validate_start(dict(request,use_cartographer=self.use_cart),settings)
            from .profiles import identify_model
            paths=[Path('/mnt/UDISK/printer_data/config/printer.cfg')]
            if self.config_path:paths.insert(0,self.config_path.with_name('printer.cfg'))
            headers=[]
            for path in paths:
                try:
                    with path.open() as stream:headers.append((str(path),stream.readline(256).strip()))
                except OSError:pass
            profile_settings=settings
            identity=identify_model(profile_settings,name,'',headers)
            self.profile,provenance=hardware_profile(profile_settings,identity['name'])
            if not .001<=self.noise<=.05 or not 0<=self.soak_seconds<=900:
                raise ValueError('Invalid measurement uncertainty or settling interval')
            self.clearance=max(10,float(settings.get('bed_mesh',{}).get('horizontal_move_z',10)))
            self.x_limits=(float(settings['stepper_x'].get('position_min',0)),float(settings['stepper_x']['position_max']))
            self.y_limits=(float(settings['stepper_y'].get('position_min',0)),float(settings['stepper_y']['position_max']))
            self.z_max=float(settings['stepper_z']['position_max'])
            self.xy_speed=min(300.,max(1.,float(settings['bed_mesh'].get('speed',100))))
            self.z_speed=min(20.,max(1.,float(settings.get('printer',{}).get('max_z_velocity',20))))
            self.bounds=(numbers(settings['bed_mesh']['mesh_min']),numbers(settings['bed_mesh']['mesh_max']))
            for values in (self.x_limits,self.y_limits,*self.bounds):
                if len(values)!=2 or not all(map(math.isfinite,values)):raise ValueError('Invalid travel or mesh limits')
            if (not math.isfinite(self.clearance) or not math.isfinite(self.z_max) or self.clearance>=self.z_max or
                    any(a>=b for a,b in zip(self.bounds[0],self.bounds[1]))):
                raise ValueError('Invalid measurement clearance or bed bounds')
            if (self.bounds[0][0]<self.x_limits[0] or self.bounds[1][0]>self.x_limits[1] or
                    self.bounds[0][1]<self.y_limits[0] or self.bounds[1][1]>self.y_limits[1]):
                raise ValueError('Mesh is outside nozzle-contact travel bounds')
            if any(not (self.x_limits[0]<=s.x<=self.x_limits[1] and self.y_limits[0]<=s.y<=self.y_limits[1])
                   for s in self.profile.screws):
                raise ValueError('A screw reference point is outside configured travel')
            initial=self._query('heater_bed','extruder')
            self.old_targets=(initial['heater_bed']['target'],initial['extruder']['target'])
            self.publish(2,use_cartographer=self.use_cart,extended_soak=request.get('extended_soak') is True,
                         soak_seconds=self.soak_seconds,profile_source=provenance,
                         identity=identity,supports=[asdict(s) for s in self.profile.screws],message='Checking filament')
            self._phase(0,'Checking filament before cleaning')
            self.owned_heaters=True
            self._gcode('SAVE_GCODE_STATE NAME=screen_bed_screws\nBED_MESH_CLEAR')
            self.saved_state=True
            self._filament()
            self._gcode('M140 S%g' % self.bed_temperature)
            self._phase(1,'Checking XYZ homing reference')
            if set(self._query()['toolhead'].get('homed_axes','')) != set('xyz'):
                self._console('Homing XYZ')
                self._gcode('G28')
            if set(self._query()['toolhead'].get('homed_axes','')) != set('xyz'):
                raise RuntimeError('XYZ homing did not complete; nozzle cleaning was not started')
            self._phase(2,'Cleaning nozzle on the cleaning strip')
            self._gcode('NOZZLE_CLEAR')
            self._phase(3,'Lowering bed to Z50 and heating to %g/%g C' % (self.bed_temperature,self.nozzle_temperature))
            self._gcode('M140 S%g\nM104 S%g' % (self.bed_temperature,self.nozzle_temperature))
            self._gcode('G90\nG1 Z%.5f F%.0f' % (min(self.z_max,50.),self.z_speed*60))
            self._phase(3,'Waiting for bed temperature, then %d-second bed soak' % self.soak_seconds)
            self._temperatures()
            if 'z_tilt' in settings:
                self._phase(4,'Z align after the bed heat soak')
                self._gcode('Z_TILT_ADJUST')
                # Homing mechanics belong to the installed OpenKlipper fork.
                self._console('Refreshing Z reference after bed alignment')
                self._gcode('G28 Z')
            self._phase(5,'Checking bed above screws before the full measurement')
            self._initial_check()
            self._phase(6,'Meshing the bed')
            surface,raw=self._survey()
            self.session=Session(surface,self.profile,self._response(surface))
            self.publish(3,message='Calculating whole-bed screw recommendations')
            self._console('Calculating whole-bed screw recommendations')
            self.session.suggest()  # Cache the bounded search before showing Adjust screws.
            self._console('Initial surface ready; calibration active, do not start a print')
            self.publish(4,before=raw,after=raw,message='')
            while True:
                self._check_cancel()
                try:
                    verb,_=self.inbox.get(timeout=.45 if self.live and self.state['stage']==5 else 1800)
                except queue.Empty:
                    if self.live and self.state['stage']==5:
                        self._live_tick();continue
                    raise RuntimeError('Bed adjustment session timed out') from None
                if verb=='cancel':raise Cancelled()
                if verb=='finish':
                    if self.state['stage'] not in (12,14,15):
                        final,raw=self._survey(final=True)
                        if final.xy!=self.session.surface.xy:raise ValueError('Final mesh grid changed')
                        self.publish(12,after=raw,message='')
                        continue
                    self.finished=True
                    break
                if verb=='next':
                    self._decision(self.session.suggest())
                elif verb=='check':self._decision(self._check_adjustment())
                elif verb=='trial':self._decision(self.session.suggest_trial())
        except Cancelled:
            self.publish(17,message='Cancelling bed screw adjustment',adjustment_ready=False)
        except Exception as error:
            self.publish(15,message=str(error))
            try:self._console('Stopped: '+str(error))
            except Exception:pass
        finally:
            self.live=None
            cleanup=[]
            # Cleanup remains service-driven. Do not restore a stale bed mesh
            # after physical adjustments, and never issue SAVE_CONFIG.
            if not self.motion_uncertain and (self.saved_state or self.owned_heaters):
                try:
                    result=self.mr.status_snapshot({'webhooks':None,'print_stats':None,'toolhead':None})['status']
                    safe=(result.get('webhooks',{}).get('state')=='ready' and
                          result.get('print_stats',{}).get('state') not in ('printing','paused'))
                    if safe:
                        head=result.get('toolhead',{})
                        if self.saved_state and set(head.get('homed_axes',''))==set('xyz'):
                            z=max(self.clearance if self.finished else 150.,float(head['position'][2]))
                            z=min(z,self.z_max)
                            cleanup.extend(('G90','G1 Z%.5f F%.0f'%(z,self.z_speed*60),'M400'))
                        if self.saved_state:cleanup.append('RESTORE_GCODE_STATE NAME=screen_bed_screws MOVE=0')
                        if self.finished and self.latest_mesh_profile:
                            cleanup.append('BED_MESH_PROFILE LOAD='+json.dumps(self.latest_mesh_profile))
                        if self.owned_heaters:
                            if self.finished:cleanup.extend(('M140 S%g'%self.old_targets[0],'M104 S%g'%self.old_targets[1]))
                            else:cleanup.insert(0,'TURN_OFF_HEATERS')
                        if 'respond' in self.settings:
                            message='Finished' if self.finished else 'Cancelled or stopped; heaters off'
                            cleanup.append('RESPOND TYPE=echo MSG='+json.dumps('Bed screw adjustment: '+message))
                        if cleanup:
                            if self.cancelled.is_set():
                                self.publish(17,progress_steps=self._steps(('Waiting for the current printer command','Turning off heaters and parking bed'),1))
                            self.mr.run_gcode('\n'.join(cleanup),timeout=30)
                except Exception as error:
                    self.publish(15,message='Cleanup needs attention: '+str(error))
            with self.lock:
                if self.cancelled.is_set() and self.state.get('stage')!=15:
                    self.publish(0,message='Bed adjustment cancelled')
                self.claimed=False
                self.finishing=False
                self.publish(active=False,prep_steps=[],progress_steps=[],before=None,after=None,supports=[],decision=None,live_message='')
            self.contact_cache={}
            self.before_contacts={}
            self.session=None
            self.settings={}
