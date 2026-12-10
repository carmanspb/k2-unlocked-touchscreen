"""Service-owned initial calibration using the validated Moonraker command path."""

import time

import model
from action_policy import hardware_overrides


STEPS = (
    ("home", "calibration.home", None),
    ("cutter", "calibration.cutter", None),
    ("nozzle_pid", "calibration.nozzle_pid", ("extruder", 230)),
    ("bed_pid", "calibration.bed_pid", ("heater_bed", 100)),
    ("shaper", "calibration.shaper", None),
)


class CalibrationTransportLost(RuntimeError):
    """Klipper may still be executing a command whose response was lost."""


def run_command(service, command):
    try:
        service.gcode(command)
    except OSError as error:
        # A lost Moonraker response cannot prove that Klipper stopped the
        # command. Keep the operation reserved until shutdown is confirmed.
        hardware_overrides.stop_uncertain_tuning(service.mr)
        raise CalibrationTransportLost(
            "Calibration lost its connection. Klipper was stopped for safety."
        ) from error


def publish(service, stage, step, failed, errors):
    with service.lock:
        service.first_run_state = {
            "required": service.first_run_required,
            "stage": stage,
            "step": step,
            "failed": list(failed),
            "errors": dict(errors),
        }
        service.changed()


def _heater_target(settings, heater, target):
    limits = settings.get(heater) or {}
    lower = limits.get("min_temp")
    upper = limits.get("max_temp")
    if not isinstance(lower, (int, float)) or not isinstance(upper, (int, float)):
        raise ValueError(f"{heater} temperature limits are unavailable")
    if not lower < target < upper:
        raise ValueError(f"{heater} PID target is outside configured limits")


def wait_reconnected(service, generation, timeout=75):
    """Observe the SAVE_CONFIG restart before accepting a ready printer."""
    deadline = time.monotonic() + timeout
    restart_seen = False
    while time.monotonic() < deadline:
        with service.lock:
            restart_seen |= service.printer_generation != generation
        try:
            status = service.integration.status(service.mr.query(), {})
            ready = status.get("webhooks", {}).get("state") == "ready"
            if not ready:
                restart_seen = True
            elif restart_seen and status.get("k2_motor_bus", {}).get("motors_ready") is not False:
                return
        except (OSError, RuntimeError, KeyError, ValueError):
            restart_seen = True
        time.sleep(0.5)
    raise RuntimeError("Klipper did not reconnect after saving calibration")


def run(service):
    failed = []
    errors = {}
    homed = False
    save_needed = False
    publish(service, "calibrating", 0, failed, errors)
    for index, (name, route, heater) in enumerate(STEPS):
        try:
            if name in ("cutter", "shaper") and not homed:
                raise RuntimeError("Home axes must complete first")
            status, settings = service.fresh(idle=True)
            if name == "home":
                nozzle = service.mr.query().get("extruder", {}).get("temperature")
                if nozzle is None or float(nozzle) >= 150:
                    raise ValueError("Let the nozzle cool below 150 °C before homing")
            if heater:
                _heater_target(settings, *heater)
            if name == "nozzle_pid":
                hardware_overrides.require_unloaded(service.mr)
            command = service.integration.profile.command(route, settings)
            run_command(service, command)
            if name == "home":
                status, settings = service.fresh(idle=True)
                if not set("xyz") <= set(status.get("toolhead", {}).get("homed_axes") or ""):
                    raise RuntimeError("Printer did not report all axes homed")
                limit = model.axis_limits(settings, status, "z")
                if not limit or not limit.contains(125):
                    raise RuntimeError("Z125 is outside configured travel")
                speed = min(
                    float(settings.get("printer", {}).get("max_velocity", 50)),
                    float(settings.get("printer", {}).get("max_z_velocity", 5)),
                    50,
                ) * 60
                run_command(service, service.action_command(
                    "motion.position", axis="Z", value=125, speed=speed
                ))
                homed = True
            else:
                save_needed = True
        except CalibrationTransportLost as error:
            failed.append(name)
            errors[name] = str(error)
            publish(service, "complete", index + 1, failed, errors)
            return
        except Exception as error:
            failed.append(name)
            errors[name] = str(error)
        publish(service, "calibrating", index + 1, failed, errors)

    publish(service, "saving", len(STEPS), failed, errors)
    if save_needed:
        try:
            with service.lock:
                generation = service.printer_generation
            run_command(service, service.action_command("config.save"))
            publish(service, "reconnecting", len(STEPS), failed, errors)
            wait_reconnected(service, generation)
        except Exception as error:
            failed.append("save")
            errors["save"] = str(error)
    publish(service, "complete", len(STEPS), failed, errors)
