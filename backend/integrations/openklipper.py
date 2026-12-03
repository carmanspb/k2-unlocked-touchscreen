"""Frozen compatibility boundary for the K2 OpenKlipper integration."""


import model

from .unlocked import Unlocked


class OpenKlipper:
    name = 'openklipper'
    native = False

    def __init__(self):
        self.profile = Unlocked().profile

    def gcode(self, mr, command, settings):
        return mr.run_gcode(command)

    def subscription(self, objects):
        return objects

    def status(self, delta, previous):
        return delta

    def observe(self, status):
        pass

    def availability(self, controls):
        return {key: value for key, value in controls.items()
                if key not in ("dxc2", "micro_swiss")}

    def calibration(self, kind, settings, config=None):
        method = config.get('screen', 'cutter_calibration_method', fallback='SENSOR') if config else 'SENSOR'
        commands = {
            'home': ('G28', None),
            'tilt': ('Z_TILT_ADJUST', 'z_tilt'),
            'mesh': ('BED_MESH_CALIBRATE', 'bed_mesh'),
            'shaper': ('SHAPER_CALIBRATE', 'resonance_tester'),
            'belt': ('BELT_TENSION CONFIRM=1', 'k2_belt_tension'),
            'cutter': ('CFS_CUTTER_CALIBRATE METHOD=%s CONFIRM=1' % method, 'k2_cfs'),
        }
        if kind not in commands:
            raise ValueError('Unknown calibration')
        command, capability = commands[kind]
        if capability and capability not in settings:
            raise ValueError('Calibration is not configured')
        return command

    def fan(self, name, value):
        return 'M106 P%d S%d' % ({'part': 0, 'side': 2, 'exhaust': 1}[name], round(value * 2.55))

    def filament(self, mr, action, request, status):
        cfs = status.get("k2_cfs", {})
        active = cfs.get("active_slot")
        sensor = status.get("filament_switch_sensor filament_sensor", {}).get(
            "filament_detected"
        )
        if action == "unload":
            mr.run_gcode("CFS_UNLOAD_ACTIVE CONFIRM=1" if active else "UNLOAD_FILAMENT")
            return
        slot = request["slot"]
        records = model.records(status)
        if slot == "E":
            if active:
                raise RuntimeError(
                    "Retract CFS filament before loading the external spool"
                )
            if not records.get("E", {}).get("type"):
                raise RuntimeError("Set external filament details first")
            if not sensor and request.get("inserted") is not True:
                raise RuntimeError("Insert the external filament first")
            mr.run_gcode("LOAD_FILAMENT")
        else:
            if (
                not cfs.get("online")
                or slot not in model.slots(status)
                or not records.get(slot, {}).get("loaded")
            ):
                raise ValueError("CFS slot unavailable")
            if sensor and not active:
                raise RuntimeError(
                    "Retract and remove external filament before loading CFS"
                )
            mr.run_gcode("CFS_LOAD_SLOT SLOT=%s CONFIRM=1" % slot)
