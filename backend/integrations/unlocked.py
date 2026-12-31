"""Mainstream Klipper commands and the native K2 CFS API, never legacy macros."""
import json
import re
import time
import threading
from pathlib import Path

from .action_profile import ActionProfile


class Unlocked:
    name = 'unlocked'
    _standard = frozenset('G0 G1 G4 G28 G90 G91 G92 M18 M82 M83 M84 M104 M106 M107 M109 M140 M190 M204 M220 M221 M400 SET_IDLE_TIMEOUT SET_STEPPER_ENABLE BOX_PRINT_START SAVE_CONFIG SAVE_GCODE_STATE RESTORE_GCODE_STATE BED_MESH_CLEAR BED_MESH_CALIBRATE BED_MESH_PROFILE Z_TILT_ADJUST SHAPER_CALIBRATE PID_CALIBRATE BELT_TENSION CALIBRATE_CUT_POS SET_GCODE_OFFSET SET_HEATER_TEMPERATURE TEMPERATURE_WAIT SET_FAN_SPEED SET_TEMPERATURE_FAN_MANUAL_SPEED SET_PIN SET_VELOCITY_LIMIT PRINT_WATCH_SERVICE_MOVE PRINT_WATCH_SERVICE_EXTRUDE TURN_OFF_HEATERS EXCLUDE_OBJECT PAUSE RESUME CANCEL_PRINT SDCARD_PRINT_FILE'.split())

    _cfs_preferences = {
        "cfs_auto_refill": ("runout_swap_enabled", "cfs.auto_refill"),
        "cfs_insertion_read": ("rfid_insert_reading_enabled", "cfs.insertion_read"),
        "cfs_startup_read": ("rfid_startup_reading_enabled", "cfs.startup_read"),
    }

    def cfs_preferences(self, status):
        box = status.get("box") or {}
        if box.get("driver_ready") is not True:
            return {}
        return {
            key: box[field]
            for key, (field, _) in self._cfs_preferences.items()
            if type(box.get(field)) is bool
        }

    def set_cfs_preference(self, mr, status, key, enabled):
        if key not in self.cfs_preferences(status):
            raise ValueError("This printer does not support changing that CFS setting.")
        _, command = self._cfs_preferences[key]
        # Only fixed commands and boolean values reach this adapter.
        return mr.run_gcode(self.profile.command(command, enabled=int(enabled)))

    def __init__(self, definition=None):
        if definition is None:
            path = Path(__file__).resolve().parents[2] / "integration-profiles/unlocked.json"
            definition = json.loads(path.read_text())
        self.profile = ActionProfile(definition)
        self.condition=threading.Condition()
        self.api_status={}

    def gcode(self, mr, command, settings, timeout=None):
        for line in command.splitlines():
            name = line.strip().split(' ', 1)[0].upper()
            if name=='M106' and re.search(r'\bP[0-9]',line,re.I):
                raise ValueError('Vendor fan channels are not part of mainstream Klipper')
            if name and name not in self._standard:
                raise ValueError('Operation is not implemented by the Unlocked integration: ' + name)
        return mr.run_gcode(command, timeout=timeout) if timeout is not None else mr.run_gcode(command)

    def settings(self, settings):
        # Preserve the renderer's existing chamber and exhaust fields.
        result = dict(settings)
        if "heater_generic chamber_heater" in settings:
            # Match the chamber target ceiling enforced by the shipped Klipper
            # macros. Keep any stricter policy already supplied by the printer.
            result.setdefault("hark_chamber", {"max_target": 60})
        if "temperature_fan_manual_floor chamber_fan" in settings:
            result["fan_generic exhaust_fan"] = settings["temperature_fan_manual_floor chamber_fan"]
        return result

    def subscription(self, objects):
        native_cfs=any(k in objects for k in ('k2_cfs','hark_cfs_slots'))
        chamber = 'hark_chamber' in objects or 'temperature_sensor chamber_temperature' in objects
        exhaust = 'fan_generic exhaust_fan' in objects
        objects = {k: v for k, v in objects.items() if k not in ('k2_cfs', 'hark_cfs_slots', 'hark_chamber')}
        if chamber:
            objects.pop('temperature_sensor chamber_temperature', None)
            objects['heater_generic chamber_heater'] = ['temperature', 'target']
        if exhaust:
            objects.pop('fan_generic exhaust_fan')
            objects['temperature_fan chamber_fan'] = ['manual_speed']
        if native_cfs:
            objects.update(box=None,box_api=None)
            objects["external_rfid_reader"] = ["applied_scan_id", "applied_scan_sequence"]
        return objects

    @staticmethod
    def spool_motion(box):
        """Automatic changes report physical slots directly, without a box_api request."""
        operation = box.get('operation') or {}
        if not box.get('data_ready') or operation.get('state') != 'running':
            return None, None
        step = next((item.get('name') for item in operation.get('steps') or []
                     if item.get('state') == 'active'), None)
        if step == 'unload':
            return 'unload', operation.get('source')
        if step in ('load', 'purge'):
            return 'load', operation.get('target')
        return None, None

    @staticmethod
    def startup_slots(box, records):
        # Slot records can arrive after unit discovery. Keep placeholders out
        # of map_targets and retain every real record in its physical position.
        if box.get('cfs_ready') is not False:
            return records
        result = {}
        for unit in box.get('boxes') or []:
            if unit.get('online') is False:
                continue
            for index in unit.get('slots', []):
                key = '%d%s' % (index // 4 + 1, 'ABCD'[index % 4])
                result[key] = {'loaded': False}
        result.update(records)
        return result

    def status(self, delta, previous):
        """Adapt native status to UI presentation fields; never change native data."""
        # Print Watch now owns the block. Keep the UI's bed_inspection
        # fields compatible with older Klipper versions and partial updates.
        watch = delta.get('print_watch') or {}
        inspection = {key: watch[key] for key in ('blocked', 'reason') if key in watch}
        if inspection:
            delta = dict(delta, bed_inspection=inspection)
        if 'heater_generic chamber_heater' in delta:
            chamber = dict(previous.get('heater_generic chamber_heater') or {},
                           **(delta['heater_generic chamber_heater'] or {}))
            if delta['heater_generic chamber_heater'] is None:
                chamber = {}
            delta = dict(delta,
                         hark_chamber={'requested': chamber.get('target', 0)},
                         **{'temperature_sensor chamber_temperature': {
                             'temperature': chamber.get('temperature', 0)}})
        if 'temperature_fan chamber_fan' in delta:
            fan = delta['temperature_fan chamber_fan'] or {}
            if 'manual_speed' in fan:
                delta = dict(delta, **{'fan_generic exhaust_fan': {'speed': fan['manual_speed']}})
        if 'box' not in delta and 'box_api' not in delta:
            return delta
        box = {} if delta.get('box',{}) is None else dict(previous.get('box') or {}, **delta.get('box',{}))
        api = {} if delta.get('box_api',{}) is None else dict(previous.get('box_api') or {}, **delta.get('box_api',{}))
        slots = box.get('slots', [])
        records = {}
        targets = []
        active = None
        request_id = api.get('active_request_id')
        scan = next((record.get('request') or {} for record in api.get('results') or []
                     if request_id and record.get('request_id') == request_id), {})
        scan_slot = scan.get('slot') if scan.get('operation') == 'rfid_refresh' else None
        rfid_activity = {'action': 'rfid_refresh', 'slot': ''} if type(scan_slot) is int else None
        action, moving_slot = self.spool_motion(box)
        motion = None
        materials = box.get('materials') or {}
        locked_indices = box.get('print_locked_slots')
        locked_slots = [] if box.get('data_ready') and isinstance(locked_indices, list) else None
        paused_editable = box.get('paused_profile_editable_slots') or []
        paused_editable_slots = []
        runout_editable = box.get("runout_profile_editable_slots") or []
        runout_editable_slots = []
        for slot in slots:
            key = 'E' if slot.get('external') else '%d%s' % (slot['index'] // 4 + 1, 'ABCD'[slot['index'] % 4])
            if locked_slots is not None and slot['index'] in locked_indices:
                locked_slots.append(key)
                if slot['index'] in paused_editable:
                    paused_editable_slots.append(key)
            if not slot.get('external') and slot.get('index') == box.get('loaded_slot'):
                active = key
            if not slot.get('external') and not self.slot_online(box, slot['index']):
                continue
            if (not slot.get('external') and locked_slots is not None
                    and key in locked_slots and slot['index'] in runout_editable
                    and isinstance(slot.get('runout_profile_revision'), str)
                    and isinstance(slot.get('runout_profile_topology'), str)):
                runout_editable_slots.append(key)
            targets.append(key)
            if type(moving_slot) is int and slot['index'] == moving_slot:
                motion = {'action': action, 'slot': key}
            external = bool(slot.get('external'))
            if rfid_activity is not None and not external and slot['index'] == scan_slot:
                rfid_activity['slot'] = key
            material = slot.get('material', '')
            records[key] = dict(slot, type=material,
                                rfid_identified=(slot.get('rfid_identified') is True
                                                 if external else self.rfid_identified(slot)),
                                name=slot.get('name') or material,
                                nozzle_temp=slot.get('target_temp') or materials.get(material, {}).get('target_temp', 0),
                                loaded=bool(box.get('filament_detected')) if slot.get('external') else bool(slot.get('present')))
        # These names are the existing renderer DTO, not legacy printer objects.
        units = box.get('boxes') or []
        online = box.get('data_ready') and (
            not units or any(unit.get('online') is not False for unit in units))
        cfs = {'fitted': bool(units), 'online': bool(online),
               'active_slot': active,
               'print_locked_slots': locked_slots,
               'paused_profile_editable_slots': paused_editable_slots,
               'runout_profile_editable_slots': runout_editable_slots,
               'rfid_supported': api.get('backend_ready') is True
                                 and 'rfid_refresh' in (api.get('capabilities') or {}).get('operations', []),
               'filament_activity': rfid_activity or motion,
               'change_pending': (bool(request_id) and rfid_activity is None)
                                 or (box.get('operation') or {}).get('state') == 'running'}
        return dict(delta, k2_cfs=cfs, hark_cfs_slots={'slots': self.startup_slots(box, records),
                                                      'map_targets': targets})

    def observe(self, status):
        """Wake operation waiters only from authoritative merged printer status."""
        api = status.get('box_api') or {}
        with self.condition:
            if api is self.api_status or api == self.api_status:
                return
            self.api_status = api
            self.condition.notify_all()

    def call(self, mr, method, request=None):
        response = self.profile.request(
            mr, 'cfs.' + method, None if request is None else {'request': request})
        if response.get('api_version') != 1 or response.get('ok') is not True:
            raise RuntimeError(response.get('error', {}).get('message', 'The touchscreen cannot use the printer\'s CFS controls. Check that the touchscreen and printer software are up to date.'))
        return response

    @staticmethod
    def slot(value):
        if value == 'E':
            return 'external'
        if re.fullmatch(r'[1-4][A-D]', str(value)):
            return (int(value[0]) - 1) * 4 + 'ABCD'.index(value[1])
        if not re.fullmatch(r'(?:[0-9]|1[0-5])', str(value)):
            raise ValueError('Choose a CFS slot that includes its unit number, such as 1A.')
        return int(value)

    def filament(self, mr, action, request, timeout=3600, status=None):
        slot = 'loaded' if action == 'unload' else self.slot(request['slot'])
        status = status or {}
        box = status.get('box') or {}
        cfs = status.get('k2_cfs') or {}
        if (cfs.get('filament_activity') or {}).get('action') == 'rfid_refresh':
            raise ValueError('Wait for the RFID scan to finish')
        if action == 'rfid_refresh':
            record = next((record for record in box.get('slots', [])
                           if not record.get('external') and record.get('index') == slot), {})
            if not cfs.get('rfid_supported'):
                raise ValueError('RFID scanning is unavailable on this printer.')
            if not record.get('present'):
                raise ValueError('No filament is detected in this slot. Insert a spool and try again.')
            if self.rfid_identified(record):
                raise ValueError('This slot is already identified by RFID. Open Filament Details to see the spool information.')
        target = box.get('loaded_slot') if action == 'unload' else slot
        if isinstance(target, int) and not self.slot_online(box, target):
            raise ValueError("This CFS unit is offline. Check its connection and try again when it reappears.")
        info = self.call(mr, 'info')
        with self.condition:
            if self.api_status.get('session_id') and info.get('session_id') != self.api_status['session_id']:
                raise RuntimeError('The printer reconnected. Wait for the CFS slots to refresh, then try again.')
        if not info.get('backend_ready'):
            raise ValueError('The CFS controls are still starting. Wait for the CFS slots to refresh and try again.')
        if action not in info.get('capabilities', {}).get('operations', []):
            raise ValueError('This printer does not support that CFS operation.')
        payload = {'api_version': 1, 'request_id': info['next_request_id'], 'topology': info['topology'],
                   'operation': action, 'slot': slot}
        # Submit once. A lost response never authorizes a new physical request ID.
        operation = self.call(mr, 'submit', payload)['operation']
        deadline = time.monotonic() + timeout
        while not operation.get('terminal'):
            with self.condition:
                api=self.api_status
                if api.get('session_id') and api['session_id'] != info.get('session_id',payload['request_id'].split(':')[0]):
                    raise RuntimeError('The printer\'s CFS controls restarted during the request. Check whether the filament moved before trying again.')
                recorded=next((r for r in api.get('results',[]) if r.get('request_id')==payload['request_id']),None)
                if recorded and recorded.get('terminal'):
                    operation=recorded
                    break
                remaining=deadline-time.monotonic()
                if remaining>0:
                    self.condition.wait(remaining)
                    continue
            # One reconciliation query, using the original ID, after a status gap.
            operation=self.call(mr,'result',{'api_version':1,'request_id':payload['request_id']})['operation']
            if not operation.get('terminal'):
                raise TimeoutError('The printer hasn\'t confirmed that the CFS operation finished. Check the filament and wait for any movement to stop before trying again.')
        if operation.get('state') != 'succeeded' or operation.get('uncertain'):
            error = operation.get('error') or {}
            if error.get('message'):
                raise RuntimeError(error['message'])
            if action == 'rfid_refresh' and not operation.get('uncertain'):
                outcome = (operation.get('result') or {}).get('outcome')
                if outcome == 'unmapped':
                    raise RuntimeError(
                        'The CFS read the RFID tag, but its material code has no match in the printer\'s filament list.')
                if outcome == 'invalid':
                    raise RuntimeError(
                        'The CFS couldn\'t use the filament details from the RFID tag. Try scanning the spool again.')
            raise RuntimeError(
                'The CFS operation did not report success. Check the filament before trying again.')
        return operation

    def start_print(self, mr, path, mapping, status, calibrate=False):
        box = status.get('box') or {}
        if calibrate and type(status.get('virtual_sdcard', {}).get('calibrate')) is not bool:
            raise ValueError('Update the printer software to calibrate before printing.')
        if not box.get('boxes') and set(mapping.values()) == {'E'}:
            if not calibrate:
                return self.profile.request(mr, 'print.start', {'filename': path})
            if not path or any(char in path for char in '\n\r\0'):
                raise ValueError('Filename cannot be passed to native print startup')
            filename = path.replace('\\', '\\\\').replace('"', '\\"')
            return self.gcode(mr, f'SDCARD_PRINT_FILE FILENAME="{filename}" CALIBRATE=1', {})
        if box.get('print_mapping_version') != 1:
            raise ValueError('This printer software does not support assigning CFS slots to the print. Update the printer software to use this feature.')
        if not path or any(char in path for char in '\n\r"\\'):
            raise ValueError('Filename cannot be passed to native print startup')
        targets = {('E' if slot.get('external') else '%d%s' % (slot['index'] // 4 + 1, 'ABCD'[slot['index'] % 4])): slot['index']
                   for slot in box.get('slots', [])
                   if slot.get('external') or self.slot_online(box, slot['index'])}
        if not mapping or any(slot not in targets for slot in mapping.values()):
            raise ValueError('Choose CFS slots shown on the Filament screen for this print.')
        if any(type(tool) is not int or not 0 <= tool <= 255 for tool in mapping):
            raise ValueError('Invalid native print tool')
        pairs = ','.join('%d:%d' % (tool, targets[slot]) for tool, slot in sorted(mapping.items()))
        # Native handler checks fresh slots and file metadata, installs the mapping
        # on that exact file, and starts it atomically.
        command = self.profile.command("print.start_cfs", path=path, mapping=pairs)
        if calibrate:
            command += " CALIBRATE=1"
        return self.gcode(mr, command, {})

    def fan(self, name, value):
        setting = round(value * 2.55) if name == 'part' else value / 100
        return self.profile.command('fan.' + name, value=setting)

    @staticmethod
    def slot_online(box, index):
        if any(record.get('external') and record.get('index') == index
               for record in box.get('slots', [])):
            return True
        for unit in box.get('boxes') or []:
            if index in unit.get('slots', []):
                return unit.get('online') is not False
        return not any('slots' in unit for unit in box.get('boxes') or [])

    @staticmethod
    def rfid_identified(record):
        # Remaining percentage is reported only when the CFS holds an RFID record.
        return bool(record.get('present')) and type(record.get('rfid_percent')) is int

    def metadata_slot(self, status, value):
        box = status.get('box') or {}
        if not box.get('data_ready'):
            raise ValueError('The printer is still checking the CFS slots. Wait for the slots to appear.')
        slot = self.slot(value)
        for record in box.get('slots', []):
            if (slot == 'external' if record.get('external') else record.get('index') == slot):
                if not record.get('external') and not self.slot_online(box, record['index']):
                    raise ValueError("This CFS unit is offline. Check its connection and try again when it reappears.")
                if not record.get('external'):
                    if self.rfid_identified(record):
                        raise ValueError('This spool\'s filament details come from its RFID tag and can\'t be edited here.')
                    activity = (status.get('k2_cfs') or {}).get('filament_activity') or {}
                    if activity.get('action') == 'rfid_refresh' and activity.get('slot') and self.slot(activity['slot']) == slot:
                        raise ValueError('Wait for this slot\'s RFID scan to finish')
                return record['index']
        raise ValueError('Choose a filament slot shown on the Filament screen.')

    def save_slot(self, mr, status, slot, material, color, temperature,
                  per_slot_temperature=False, refill=None):
        index = self.metadata_slot(status, slot)
        name = material['name']
        filament_type = material.get('type') or name
        if not all(re.fullmatch(r'[A-Za-z0-9 _+.-]{1,80}', value)
                   for value in (name, filament_type)):
            raise ValueError('Enter a filament name and material using up to 80 letters, numbers, spaces, or these symbols: _ + . -')
        if not re.fullmatch(r'[0-9a-fA-F]{6}', color):
            raise ValueError('Invalid filament color')
        if not 170 <= temperature <= 350 or not temperature.is_integer():
            raise ValueError('Enter a whole number from 170 to 350 °C for the filament temperature.')
        if refill is not None:
            brand = material.get('brand', '')
            if not re.fullmatch(r'[A-Za-z0-9 _+.-]{0,80}', brand):
                raise ValueError('Invalid filament brand')
            result = self.profile.request(mr, 'cfs.profile', {'request': {
                'api_version': 1, 'slot': index, 'refill': True,
                'if_revision': refill['revision'], 'topology': refill['topology'],
                'changes': {'material': filament_type.upper(), 'name': name,
                            'color': '#' + color, 'brand': brand,
                            'target_temp': int(temperature)}}})
            if not isinstance(result, dict) or result.get('ok') is not True:
                raise ValueError((result.get('error') or {}).get('message',
                                 'Could not save refilled filament details') if
                                 isinstance(result, dict) else
                                 'Could not save refilled filament details')
            return result
        # Old Klipper versions only support a temperature shared by the family.
        box = status.get('box') or {}
        guarded = isinstance(box.get('print_locked_slots'), list)
        per_slot_temperature = per_slot_temperature or guarded
        kind = json.dumps(filament_type.upper())
        current = (box.get('materials') or {}).get(filament_type.upper(), {})
        if not per_slot_temperature and current.get('target_temp') != temperature:
            mr.run_gcode(self.profile.command(
                'cfs.material_save', kind=kind, temperature=int(temperature)))
        command = self.profile.command(
            'cfs.slot_save', index=index, kind=kind, color=color, name=json.dumps(name))
        if per_slot_temperature:
            brand = material.get('brand', '')
            if not re.fullmatch(r'[A-Za-z0-9 _+.-]{0,80}', brand):
                raise ValueError('Invalid filament brand')
            command += f' TARGET_TEMP={int(temperature)} BRAND={json.dumps(brand)}'
        if guarded:
            command += ' GUARD_PRINT=1'
        return mr.run_gcode(command)

    def clear_slot(self, mr, status, slot):
        command = self.profile.command('cfs.slot_clear', index=self.metadata_slot(status, slot))
        if isinstance((status.get('box') or {}).get('print_locked_slots'), list):
            command += ' GUARD_PRINT=1'
        return mr.run_gcode(command)

    def calibration(self, kind, settings, config=None):
        return self.profile.command('calibration.' + kind, settings)

    def availability(self, controls):
        controls=dict(controls)
        for action, route in (('calibration_result', 'calibration.result'),
                              ('plr', 'power_loss.resume'),
                              ('screw_wizard', 'calibration.screw_wizard')):
            if reason := self.profile.actions[route].get('unsupported'):
                controls[action] = {'enabled': False, 'reason': reason}
        return controls
