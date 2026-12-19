"""Service-owned initial calibration using the validated Moonraker command path."""

import time

import model
from action_policy import hardware_overrides


STEPS = (
    ("home", "calibration.home", None),
    ("z_align", "calibration.tilt", None),
    ("cutter", "calibration.cutter", None),
    ("nozzle_pid", "calibration.nozzle_pid", ("extruder", 200)),
    ("bed_heat", "calibration.bed_heat", ("heater_bed", 40)),
    ("shaper", "calibration.shaper", None),
)


class CalibrationCompletionUnknown(RuntimeError):
    """Klipper may still be executing a command after a request error."""


class InitializationTimeout(RuntimeError):
    """The touchscreen did not receive initialized printer state in time."""


def run_command(service, command):
    try:
        service.gcode(command)
    except OSError as error:
        service.mark_calibration_completion_unknown()
        raise CalibrationCompletionUnknown(
            "Calibration did not confirm completion. Check printer status before retrying."
        ) from error


def publish(service, stage, step, failed, errors, steps):
    with service.lock:
        service.first_run_state = {
            "required": service.first_run_required,
            "stage": stage,
            "step": step,
            "failed": list(failed),
            "errors": dict(errors),
            "steps": [name for name, _, _ in steps],
            "z_align": any(name == "z_align" for name, _, _ in steps),
        }
        service.changed()


def _heater_target(settings, heater, target):
    limits = settings.get(heater) or {}
    lower = limits.get("min_temp")
    upper = limits.get("max_temp")
    if not isinstance(lower, (int, float)) or not isinstance(upper, (int, float)):
        raise ValueError(f"{heater} temperature limits are unavailable")
    if not lower < target < upper:
        raise ValueError(f"{heater} target is outside configured limits")


def restart_pending_reason(service):
    status = service.status
    if (not service.klipper_restart_seen or service.klipper_restart_deadline is not None
            or not service.connected
            or status.get("webhooks", {}).get("state") != "ready"):
        return "Klipper did not reconnect"
    if service.settings_refresh_needed or not service.settings:
        return "Printer settings did not reload"
    if not status.get("motor_control", {}).get("motor_ready"):
        return "Motors did not initialize"
    if "box" in service.settings or "box" in status:
        if (not status.get("box", {}).get("data_ready")
                or not status.get("box_api", {}).get("backend_ready")):
            return "CFS did not finish initializing"
    return ""


def wait_reconnected(service, timeout=None):
    """Wait for the same post-restart state the touchscreen will display."""
    if timeout is None:
        timeout = service.timeouts.startup
    deadline = time.monotonic() + timeout
    while True:
        with service.lock:
            reason = restart_pending_reason(service)
        if not reason:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise InitializationTimeout(f"{reason} after saving calibration")
        time.sleep(min(0.5, remaining))


def run(service):
    failed = []
    errors = {}
    save_needed = False
    try:
        _, initial_settings = service.fresh(idle=True)
    except Exception as error:
        publish(service, "complete", 0, ["home"], {"home": str(error)}, STEPS)
        return
    steps = tuple(step for step in STEPS if step[0] != "z_align" or "z_tilt" in initial_settings)
    publish(service, "calibrating", 0, failed, errors, steps)
    completed_steps = 0
    for index, (name, route, heater) in enumerate(steps):
        if name in ("cutter", "nozzle_pid", "shaper"):
            # A failed command can still leave measurements worth persisting.
            save_needed = True
        try:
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
            if name == "bed_heat":
                try:
                    run_command(service, command)
                except Exception:
                    # A failed wait must not leave the bed heating unattended.
                    try:
                        service.gcode("M140 S0")
                    except Exception:
                        pass
                    raise
            else:
                run_command(service, command)
            if name == "z_align" or (name == "home" and "z_tilt" not in settings):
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
                run_command(service, "M400")
        except CalibrationCompletionUnknown as error:
            failed.append(name)
            errors[name] = str(error)
            publish(service, "complete", index + 1, failed, errors, steps)
            return
        except Exception as error:
            failed.append(name)
            errors[name] = str(error)
            completed_steps = index + 1
            break
        completed_steps = index + 1
        publish(service, "calibrating", index + 1, failed, errors, steps)

    publish(service, "saving", completed_steps, failed, errors, steps)
    if save_needed:
        try:
            run_command(service, service.action_command("config.save"))
            publish(service, "reconnecting", completed_steps, failed, errors, steps)
            wait_reconnected(service)
        except InitializationTimeout as error:
            failed.append("save")
            errors["save"] = str(error)
            publish(service, "initialization_failed", completed_steps, failed, errors, steps)
            return
        except Exception as error:
            failed.append("save")
            errors["save"] = str(error)
    publish(service, "complete", completed_steps, failed, errors, steps)
