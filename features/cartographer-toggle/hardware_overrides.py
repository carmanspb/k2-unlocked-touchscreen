"""Moonraker based hotend calibration after K2 System switches an overlay."""

import time

HOTEND_PID_TARGET = 200
PID_FIELDS = ("control", "pid_kp", "pid_ki", "pid_kd")
PID_STATUS = "/printer/objects/query?configfile=save_config_pending,save_config_pending_items"


def pending_config(mr):
    return mr.request(PID_STATUS)["status"]["configfile"]


def check_hotend_tune(mr, settings):
    extruder = settings.get("extruder", {})
    if not (float(extruder.get("min_temp", HOTEND_PID_TARGET)) < HOTEND_PID_TARGET
            and float(extruder.get("max_temp", 0)) > HOTEND_PID_TARGET + 10):
        raise ValueError("Configured hotend temperature limits do not allow PID tuning at 200 °C")
    if pending_config(mr)["save_config_pending"]:
        raise ValueError("Save pending printer calibration before switching hotends")


def stop_uncertain_tuning(mr):
    # A lost HTTP response does not cancel the G-code in Klipper. Hold the
    # hardware operation and leave the UI stop control available until safe.
    while True:
        try:
            mr.request("/printer/emergency_stop", {})
            return
        except (OSError, RuntimeError):
            try:
                if mr.query().get("webhooks", {}).get("state") == "shutdown":
                    return
            except (OSError, RuntimeError):
                pass
        time.sleep(2)


def require_unloaded(mr):
    status = mr.query()
    if status.get("filament_switch_sensor filament_sensor", {}).get("filament_detected") is not False:
        raise ValueError("Unload filament in the Filament screen before hotend calibration")
    return status


def prepare_hotend_tune(mr, settings):
    check_hotend_tune(mr, settings)
    status = require_unloaded(mr)
    if float(status.get("extruder", {}).get("temperature", 999)) >= 150:
        raise ValueError("Let the nozzle cool below 150 °C before homing")
    mr.run_gcode("G28 X Y Z")
    mr.run_gcode("G90")
    mr.run_gcode("G1 Z100 F300")
    status = mr.query()
    if not set("xyz") <= set(status.get("toolhead", {}).get("homed_axes", "")):
        raise RuntimeError("Homing did not complete")
    if float(status.get("toolhead", {}).get("position", [0, 0, 0])[2]) < 100:
        raise RuntimeError("The bed did not lower to Z 100")
    require_unloaded(mr)


def tune_hotend(mr, settings):
    check_hotend_tune(mr, settings)
    require_unloaded(mr)
    try:
        mr.run_gcode(f"PID_CALIBRATE HEATER=extruder TARGET={HOTEND_PID_TARGET}")
    except OSError as error:
        stop_uncertain_tuning(mr)
        raise RuntimeError("PID tuning lost its connection. Klipper was stopped for safety.") from error
    pending = pending_config(mr)["save_config_pending_items"]
    expected = pending.get("extruder") or {}
    if set(pending) != {"extruder"} or set(expected) != set(PID_FIELDS):
        raise RuntimeError("Review the pending calibration before saving it.")
    mr.run_gcode("SAVE_CONFIG")

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            status = mr.query()
            extruder = mr.settings().get("extruder", {})
            if (
                status.get("webhooks", {}).get("state") == "ready"
                and not pending_config(mr)["save_config_pending"]
                and extruder.get("control") == expected["control"]
                and all(float(extruder[key]) == float(expected[key]) for key in PID_FIELDS[1:])
            ):
                return
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.5)
    raise RuntimeError("Could not verify the saved nozzle PID settings.")
