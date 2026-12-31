"""Small, explicit action contract shared by execution and UI availability.

No widget-specific locking rules or subclass hierarchy: add a declaration here,
keep argument/fresh-state validation in Service.execute(), and bind a control to
its action key. Accepted operations reserve resources before their thread starts.
"""

import sys
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "features/cartographer-toggle"))
import cartographer_toggle
import hardware_overrides

MAX_ACTIONS = 6

MACHINE = frozenset({"motion", "filament", "nozzle"})
FANS = frozenset({"fan:part", "fan:side", "fan:exhaust"})


class ActionBusy(RuntimeError):
    """Expected backpressure, not a new printer fault or a queued movement."""


@dataclass(frozen=True)
class ActionSpec:
    label: str
    resources: frozenset
    idle_only: bool
    requires_ready: bool
    interrupt: bool
    report_completion: bool
    requires_print_pause: bool


def rule(label, resources=(), *, idle=False, ready=True, interrupt=False, report=False, pause=False):
    return ActionSpec(label, frozenset(resources), idle, ready, interrupt, report, pause)


HARDWARE_ACTIONS = ("cartographer", "dxc2", "micro_swiss", "hardware_apply")
SETTINGS_KEYS = ("hardware_settings", "software_updates")
# These operations manipulate the machine, not settings/navigation. Keep the
# existing hardware, system and USB API rules independent of the UI policy.
MACHINE_IDLE_ACTIONS = frozenset({"home", "jog", "position", "move_step", "motors",
    "extrude", "calibrate", "calibration_result", "start", "mesh_profile", "save_config",
    "heaters_off", "first_run_calibrate", "screw_wizard"})
SLOT_WRITES = ("slot_save", "slot_clear")
JOG_ACTIONS = frozenset({"jog", "position"})


ACTIONS = {
    "first_run_features": rule("Applying software settings", {"preferences", "timelapse"}, ready=False),
    "first_run_restart": rule("Restarting initial setup", {"*"}, idle=True),
    "first_run_finish": rule("Finishing initial setup", {"preferences"}, ready=False),
    "first_run_calibrate": rule("Initial calibration", {"*"}, idle=True),
    "hardware_apply": rule("Applying hardware settings", {"*"}, idle=True),
    "screw_wizard": rule("Bed screw adjustment", {"*"}, idle=True),
    "micro_swiss": rule("Changing Micro Swiss FlowTech", {"*"}, idle=True),
    "dxc2": rule("Changing DXC2 extruder", {"*"}, idle=True),
    "cartographer": rule("Changing Cartographer", {"*"}, idle=True),
    "home": rule("Homing", MACHINE | {"fan:part"}, idle=True),
    "jog": rule("Moving", {"motion"}, idle=True),
    "position": rule("Moving", {"motion"}, idle=True),
    "home_files": rule("Choosing a print"),
    "move_step": rule("Selecting movement distance", {"motion"}, idle=True),
    "motors": rule("Changing motor state", {"motion", "filament"}, idle=True),
    "extrude": rule("Moving filament", MACHINE, idle=True),
    "load": rule("Loading filament", MACHINE | {"fan:part"}, pause=True),
    "unload": rule(
        "Unloading filament", MACHINE | {"fan:part"}, pause=True
    ),
    "rfid_refresh": rule("Reading RFID", MACHINE, pause=True),
    "calibrate": rule(
        "Calibrating", MACHINE | FANS | {"bed", "chamber"}, idle=True
    ),
    "calibration_result": rule("Saving calibration", MACHINE, idle=True),
    "start": rule(
        "Starting print",
        MACHINE | {"bed", "chamber", "fan:part", "file"},
        idle=True,
    ),
    "mesh_profile": rule("Updating mesh profile", MACHINE, idle=True, report=True),
    "save_config": rule("Saving configuration", {"*"}, idle=True, report=True),
    "slot_clear": rule("Resetting filament", {"filament"}),
    "slot_save": rule("Saving filament", {"filament"}),
    "temperature": rule("Setting temperature"),
    "fan": rule("Setting fan"),
    "light": rule("Changing light", {"light"}),
    "heaters_off": rule("Turning heaters off", {"nozzle", "bed", "chamber"}, idle=True),
    "tune": rule("Adjusting print", {"tuning"}),
    "exclude": rule("Skipping objects", {"objects"}),
    "files": rule("Reading files", ready=False),
    "delete_recording": rule(
        "Deleting recording", {"recordings", "storage"}, ready=False, report=True
    ),
    "delete_file": rule("Deleting file", {"storage"}, report=True),
    "file": rule("Reading file", ready=False),
    "recordings": rule("Reading recordings", ready=False),
    "export_recording": rule(
        "Exporting recording", {"storage", "recordings"}, ready=False, report=True
    ),
    "export": rule("Saving logs", {"storage"}, ready=False),
    "usb_format": rule(
        "Formatting USB", {"storage"}, idle=True, ready=False, report=True
    ),
    "usb_eject": rule("Ejecting USB", {"storage"}, idle=True, ready=False),
    "timelapse": rule("Setting time-lapse", {"timelapse"}, ready=False),
    "preference": rule("Saving settings", {"preferences"}, ready=False),
    "timezone": rule("Setting time zone", {"preferences"}, ready=False),
    "wifi_scan": rule("Scanning Wi-Fi", {"network"}, ready=False),
    "wifi_join": rule("Connecting to Wi-Fi", {"network"}, ready=False, report=True),
    "pause": rule("Pausing", {"interrupt"}, interrupt=True),
    "resume": rule("Resuming", {"interrupt"}, interrupt=True),
    "cancel": rule("Stopping print", {"interrupt"}, interrupt=True),
    "restart": rule(
        "Restarting printer control", {"interrupt"}, ready=False, interrupt=True
    ),
    "firmware_restart": rule(
        "Restarting controller firmware", {"interrupt"}, ready=False, interrupt=True
    ),
    "system_reboot": rule("Rebooting system", {"*"}, idle=True, ready=False),
    "plr": rule("Recovering print", MACHINE | {"bed", "chamber"}),
}


# Only printer-control and print-workflow failures belong in Error log.
PRINTER_ERROR_ACTIONS = frozenset({
    "first_run_calibrate", "hardware_apply", "screw_wizard", "micro_swiss",
    "dxc2", "cartographer", "home", "jog", "position", "move_step",
    "motors", "extrude", "load", "unload", "rfid_refresh", "calibrate",
    "calibration_result", "start", "mesh_profile", "save_config",
    "temperature", "fan", "light", "heaters_off", "tune", "exclude",
    "pause", "resume", "cancel", "restart", "firmware_restart", "plr",
})


def describe(request):
    action = request.get("action")
    if action not in ACTIONS:
        raise ValueError("Unknown touchscreen action")
    spec = ACTIONS[action]
    if action == "temperature":
        resources = {"extruder": "nozzle", "heater_bed": "bed", "chamber": "chamber"}
        if request.get("heater") not in resources:
            raise ValueError("Unknown heater")
        spec = replace(spec, resources=frozenset({resources[request["heater"]]}))
    elif action == "fan":
        if request.get("fan") not in ("part", "side", "exhaust"):
            raise KeyError("Unknown fan")
        spec = replace(spec, resources=frozenset({"fan:" + request["fan"]}))
    elif action == "preference" and str(request.get("key", "")).startswith("cfs_"):
        spec = replace(
            spec,
            resources=spec.resources | {"filament"},
            requires_ready=True,
        )
    if action in ("start", "file", "delete_file") and request.get("path"):
        spec = replace(
            spec, resources=spec.resources | {"file:" + str(request["path"])}
        )
    return spec


def motor_interlock(request, status):
    """Require a ready motor bus for actions that can actuate the machine."""
    action = request.get("action")
    if (status.get("motor_control") or {}).get("motor_ready") is True:
        return ""
    if action in ("resume", "plr", "screw_wizard", "first_run_calibrate") or "motion" in describe(request).resources:
        return "Waiting for motors to initialize"
    return ""


def print_pause_interlock(spec, status):
    if spec.requires_print_pause and status.get("print_stats", {}).get("state") == "printing":
        return "Pause the print before changing filament or scanning RFID."
    return ""


def settled_profile_save(request, status):
    """Metadata only: a parked prompt or firmware-authorized paused slot."""
    if request.get("action") != "slot_save":
        return False
    slot = request.get("slot")
    if slot not in (status.get("hark_cfs_slots") or {}).get("slots", {}):
        return False
    box = status.get("box") or {}
    watch = status.get("print_watch") or {}
    cfs = status.get("k2_cfs") or {}
    if (watch.get("paused_service") != "motion"
            or (box.get("operation") or {}).get("state") == "running"
            or (status.get("box_api") or {}).get("active_request_id")
            or cfs.get("change_pending")):
        return False
    state = (status.get("print_stats") or {}).get("state")
    locked = cfs.get("print_locked_slots")
    if state == "paused":
        return (isinstance(locked, list) and slot in locked
                and slot in (cfs.get("paused_profile_editable_slots") or ()))
    prompt = box.get("filament_prompt") or {}
    return (state == "standby" and slot == "E"
            and locked == [] and prompt.get("kind") == "insert"
            and prompt.get("start") is True
            and not (status.get("virtual_sdcard") or {}).get("is_active")
            and not (status.get("pause_resume") or {}).get("is_paused"))


def runout_profile_save(request, status):
    """Allow metadata-only edits for the firmware-authorized refilled source."""
    slot = request.get("slot")
    cfs = status.get("k2_cfs") or {}
    locked_slots = cfs.get("print_locked_slots")
    return (request.get("action") == "slot_save"
            and (status.get("print_stats") or {}).get("state") == "printing"
            and slot not in (None, "E")
            and isinstance(locked_slots, list) and slot in locked_slots
            and slot in (cfs.get("runout_profile_editable_slots") or ())
            and slot in (status.get("hark_cfs_slots") or {}).get("slots", {}))


def slot_edit_interlock(request, status):
    if request.get("action") not in SLOT_WRITES:
        return ""
    state = status.get("print_stats", {}).get("state")
    if state == "printing":
        return "" if runout_profile_save(request, status) else "Pause the print before editing filament details."
    if state != "paused":
        return ""
    slot = request.get("slot")
    locked = status.get("k2_cfs", {}).get("print_locked_slots")
    if locked is None or slot not in status.get("hark_cfs_slots", {}).get("slots", {}):
        return "Filament editing requires confirmed slot assignments during a print"
    if slot in locked:
        if (request.get("action") == "slot_save"
                and (settled_profile_save(request, status)
                     or slot != "E" and slot in (status["k2_cfs"].get("paused_profile_editable_slots") or []))):
            return ""
        return "This slot is assigned to the current print"
    return ""


SETTINGS_IDLE_REASON = "Available when the printer is idle."


def starting_file_selected(status, path):
    """Require both the job name and the SD card's actual selected file."""
    if not path or status.get("print_stats", {}).get("filename") != path:
        return False
    selected = (status.get("virtual_sdcard") or {}).get("file_path")
    if not isinstance(selected, str) or not selected:
        return False
    parts = PurePosixPath(path).parts
    return bool(parts and PurePosixPath(selected).parts[-len(parts):] == parts)


def print_owned(status):
    """A job owns the printer even before or after print_stats says printing."""
    watch = status.get("print_watch") or {}
    prompt = (status.get("box") or {}).get("filament_prompt") or {}
    return (status.get("print_stats", {}).get("state") in ("printing", "paused")
            or (status.get("pause_resume") or {}).get("is_paused") is True
            or (status.get("virtual_sdcard") or {}).get("is_active") is True
            or any(watch.get(key) is True for key in (
                "print_active", "startup_retry_pending", "pause_requested",
                "failed_prompt_active", "no_extrusion_prompt_active", "no_extrusion_parking"))
            or prompt.get("start") is True)


def settings_activity_reason(status, operations=(), *, connected=True, starting_file=""):
    """UI availability only; do not use this to change API admission."""
    # Offline telemetry is stale. Existing package-repair controls have their
    # own validation, while pending local operations still indicate activity.
    if not connected:
        status = {}
        starting_file = ""
    box = status.get("box") or {}
    prompt = box.get("filament_prompt") or {}
    cfs = status.get("k2_cfs") or {}
    if (
        print_owned(status)
        or bool(starting_file)
        or bool(prompt.get("kind"))
        or (box.get("operation") or {}).get("state") == "running"
        or bool((status.get("box_api") or {}).get("active_request_id"))
        or cfs.get("change_pending")
        or (cfs.get("filament_activity") or {}).get("action") in ("load", "unload", "rfid_refresh")
        or status.get("idle_timeout", {}).get("state") == "Printing"
        or any(op.get("action") in ("start", "cancel", "pause", "resume", "plr")
               or bool(set(op.get("resources", ())) & (MACHINE | {"*"}))
               for op in operations)
    ):
        return SETTINGS_IDLE_REASON
    return ""


def settings_availability(status, connected, operations, *, starting_file=""):
    activity = settings_activity_reason(status, operations, connected=connected, starting_file=starting_file)
    ready = connected and status.get("webhooks", {}).get("state") == "ready"
    idle = (ready and status.get("print_stats", {}).get("state") in ("standby", "complete", "cancelled")
            and status.get("idle_timeout", {}).get("state") in ("Idle", "Ready"))
    # A package repair is an intentional exception when Klipper is offline
    # or has faulted. Existing updater validation remains authoritative.
    repair = not connected or status.get("webhooks", {}).get("state") in ("shutdown", "error")
    return {
        "hardware_settings": activity or ("" if idle else SETTINGS_IDLE_REASON),
        "software_updates": activity or ("" if idle or repair else SETTINGS_IDLE_REASON),
    }


def filament_attendance(status):
    """An existing insertion/pull workflow, not a fabricated paused print."""
    if status.get("print_stats", {}).get("state") == "printing":
        return False
    box = status.get("box") or {}
    if box.get("filament_prompt"):
        return True
    operation = box.get("operation") or {}
    return operation.get("state") == "running" and any(
        step.get("state") == "active" and step.get("name") in ("insert", "pull")
        for step in operation.get("steps") or ()
    )


def service_context(status):
    return status.get("print_stats", {}).get("state") == "paused" or filament_attendance(status)


def terminal_cfs_recovery(status):
    box = status.get("box") or {}
    return ((box.get("recovery") or {}).get("blocked") is True
            and (box.get("operation") or {}).get("state") == "failed")


def service_control(request):
    action = request.get("action")
    return (action in ("extrude", "move_step")
            or action in JOG_ACTIONS and str(request.get("axis", "")).lower() in ("x", "y")
            or action == "temperature" and request.get("heater") == "extruder")


def service_pending(operations):
    """Continue must not overtake an accepted service action or metadata save."""
    return any(
        op.get("action") in JOG_ACTIONS | {"extrude", "move_step", "slot_save"}
        or op.get("action") == "temperature" and op.get("heater") == "extruder"
        for op in operations
    )


def attendance_service(request, status):
    """Only the firmware can attest that a waiting operation has yielded."""
    if not filament_attendance(status) or not service_control(request):
        return False
    capability = (status.get("print_watch") or {}).get("paused_service")
    return capability == "motion" or (capability == "xy" and request.get("action") not in ("extrude", "temperature"))


def activity_interlock(request, spec, status, *, bed_inspection_retry=False, mapping_review=False, starting_file=""):
    state = status.get("print_stats", {}).get("state")
    watch = status.get("print_watch") or {}
    action = request.get("action")
    # This same check runs on submission and on the fresh status before execution.
    # Older Klipper versions do not publish CFS startup readiness.
    box = status.get("box") or {}
    # Only Klipper can verify a partial physical path safe to retract
    # during a CFS fault. Reuse normal Unload and all other interlocks.
    partial_unload = (action == "unload"
                      and box.get("partial_unload_available") is True
                      and state in ("standby", "complete", "cancelled", "error")
                      and not print_owned(status) and not starting_file)
    if (box.get("cfs_ready") is False and not (mapping_review and action == "start")
            and not partial_unload
            and action in ("start", "resume", "plr", "load", "unload", "extrude",
                           "rfid_refresh", *SLOT_WRITES)):
        return box.get("startup_error") or ("CFS initialization failed" if box.get("startup_phase") == "error" else "Waiting for CFS")
    if action == "exclude" and (watch.get("no_extrusion_prompt_active") or watch.get("no_extrusion_parking")):
        return "Resolve the extrusion problem before skipping objects"
    failed_recovery = state == "paused" and terminal_cfs_recovery(status)
    if failed_recovery and action in ("load", "unload", "rfid_refresh", *SLOT_WRITES):
        return "Resolve the filament recovery before changing filament details or running another filament operation"
    if settled_profile_save(request, status) or runout_profile_save(request, status):
        return ""
    if service_context(status):
        if action == "tune" and request.get("key") in ("z", "z_offset"):
            return "Z offset can only be adjusted during an active print"
        if action == "temperature" and request.get("heater") != "extruder":
            return "Only nozzle temperature can be adjusted during filament service" if filament_attendance(status) else "Only nozzle temperature can be adjusted during this pause"
        if service_control(request):
            capability = watch.get("paused_service")
            # Ordinary pauses retain nozzle target changes. Exceptional
            # recoveries and manual attendance must yield before nozzle service.
            if (action == "temperature" and not filament_attendance(status)
                    and not watch.get("failed_prompt_active") and not failed_recovery
                    or capability == "motion"
                    or capability == "xy" and action not in ("extrude", "temperature")):
                return ""
            return "Wait until the printer has parked with enough bed clearance"
        if (filament_attendance(status) and not spec.interrupt
                and action not in (*HARDWARE_ACTIONS, "system_reboot", "usb_format", "usb_eject") and (
            spec.idle_only or spec.resources & (MACHINE | {"bed", "chamber"})
            or "*" in spec.resources or action in SLOT_WRITES
        )):
            return "Finish the filament attendance first"
    if state == "paused" and action in ("load", "unload", "rfid_refresh"):
        if watch.get("paused_service") != "motion":
            return "Wait until the printer has parked with enough bed clearance"
    if spec.idle_only and (state == "printing" or (state == "paused" and not bed_inspection_retry)):
        return "Unavailable during printing"
    if action in MACHINE_IDLE_ACTIONS and (print_owned(status) or starting_file) and not bed_inspection_retry:
        return "Unavailable during printing"
    if state not in ("printing", "paused") and (print_owned(status) or starting_file) and (
        spec.requires_print_pause or action in SLOT_WRITES
    ):
        return "Wait for the current print operation to finish"
    return ""


def automatic_rfid_reading(status):
    # Insertion and startup reads have no manual API request. A deferred
    # insertion can remain pending without the reader actually running.
    slots = (status.get("hark_cfs_slots") or {}).get("slots") or {}
    if any(slot.get("rfid_reading") for key, slot in slots.items() if key != "E"):
        return True
    # During simultaneous insertions PRELOAD may only identify the unit.
    box = status.get("box") or {}
    return bool(box.get("rfid_insert_reading_enabled") and (
        box.get("state") == "PRELOAD" or
        any(unit.get("state") == "PRELOAD" for unit in box.get("boxes") or [])
    ))


def reason(request, status, connected, operations, *, bed_inspection_retry=False, starting_file="", mapping_review=False, require_motion_coordinates=False):
    spec = describe(request)
    operations = tuple(operations)
    action = request.get("action")
    if (not spec.interrupt and (action in MACHINE_IDLE_ACTIONS or spec.requires_print_pause
            or action in SLOT_WRITES or action in ("temperature", "tune"))
            and any(op.get("action") == "cancel" for op in operations)):
        return "Stopping print in progress"
    if (action == "cancel" and starting_file
            and status.get("print_stats", {}).get("state") not in ("printing", "paused")
            and not starting_file_selected(status, starting_file)):
        return "Waiting for the printer to select the file"
    if action == "resume" and (service_pending(operations) or any(
            op.get("action") in ("load", "unload", "rfid_refresh") for op in operations)):
        return "Wait for the filament service action to finish"
    if action == "resume" and filament_attendance(status):
        return "Continue from the filament prompt"
    if service_context(status) and (service_control(request) or action == "slot_save") and any(
        op.get("action") == "resume" for op in operations
    ):
        return "Resuming print"
    if request.get("action") == "system_reboot" and not connected:
        # Disconnected telemetry may describe a print that has already ended.
        # K2 System independently checks current activity before rebooting.
        status = {}
    if (status.get("bed_inspection", {}).get("blocked")
            and spec.requires_ready and request.get("action") != "cancel"
            and not bed_inspection_retry):
        return "Clear the bed and retry homing"
    if any(op.get("action") == "calibration_completion_unknown" for op in operations):
        if request.get("action") in ("first_run_finish", "ack", "ack_errors"):
            return ""
        if request.get("action") not in ("restart", "firmware_restart"):
            return "Calibration completion is unconfirmed. Restart Klipper before another action"
    if any(op.get("action") == "bed_retry_completion_unknown" for op in operations):
        if request.get("action") not in ("restart", "firmware_restart"):
            return "Homing completion is unconfirmed. Restart Klipper before another action"
    if any(op.get("action") in HARDWARE_ACTIONS for op in operations):
        return "Hardware change in progress"
    if request.get("action") in HARDWARE_ACTIONS:
        # Feature-specific checks share the same backend contract as its UI.
        reason = cartographer_toggle.blocked(
            status, connected, operations, saves_pending=request["action"] == "hardware_apply"
        )
        if reason:
            return reason
    if request.get("action") in ("restart", "firmware_restart"):
        return (
            "Restart in progress"
            if any(
                op.get("action") in ("restart", "firmware_restart", "system_reboot")
                for op in operations
            )
            else ""
        )
    if request.get("action") in ("temperature", "fan"):
        operations = tuple(
            op
            for op in operations
            if not (
                op.get("action") == request.get("action")
                and (
                    (
                        op.get("heater") == request.get("heater")
                        if request.get("action") == "temperature"
                        else op.get("fan") == request.get("fan")
                    )
                    or set(op.get("resources", ())) == set(spec.resources)
                )
            )
        )
    if request.get("action") == "home_files":
        phase = (status.get("k2_cfs", {}).get("filament_activity") or {}).get("action")
        if phase in ("load", "unload"):
            return ACTIONS[phase].label + " in progress"
        for op in operations:
            if (
                op.get("action") in ("calibrate", "calibration_result", "save_config")
                and op.get("kind") != "home"
            ):
                return "Calibration in progress"
            if op.get("action") in ("load", "unload", "start"):
                return op["label"] + " in progress"
    homed = set((status.get("toolhead", {}).get("homed_axes") or ""))
    if request.get("action") == "move_step" and not (
        "z" in homed or {"x", "y"} <= homed
        or status.get("extruder", {}).get("can_extrude", False)
    ):
        return "Home the printer or heat the nozzle first"
    if (
        not spec.interrupt
        and sum(not op.get("interrupt", False) for op in operations) >= MAX_ACTIONS
    ):
        return "Wait for a pending action to finish"
    if spec.requires_ready and (
        not connected or status.get("webhooks", {}).get("state", "ready") != "ready"
    ):
        return "Printer is not ready"
    if request.get("action") in ("jog", "position") and request.get("axis"):
        axis = str(request["axis"]).lower()
        needed = "xy" if axis in ("x", "y") else "z"
        if not set(needed) <= homed:
            return "Home XY first" if needed == "xy" else "Home Z first"
    if request.get("action") == "unload":
        sensor = status.get("filament_switch_sensor filament_sensor", {}).get(
            "filament_detected"
        )
        if sensor is False and not status.get("k2_cfs", {}).get("active_slot"):
            return "No filament in the extruder"
    if (
        request.get("action") == "delete_file"
        and request.get("path")
        and (((print_owned(status) or any(op.get("action") == "cancel" for op in operations))
              and request["path"] == status.get("print_stats", {}).get("filename"))
             or request["path"] == starting_file)
    ):
        return "Cannot delete the file being printed"
    activity_reason = activity_interlock(request, spec, status, bed_inspection_retry=bed_inspection_retry,
                                         mapping_review=mapping_review, starting_file=starting_file)
    if activity_reason:
        return activity_reason
    pause_reason = print_pause_interlock(spec, status)
    if pause_reason:
        return pause_reason
    slot_reason = slot_edit_interlock(request, status)
    if slot_reason:
        return slot_reason
    move = status.get("gcode_move", {})
    # Position telemetry is subscribed only while Move is visible. It is not
    # motion permission; the command worker rechecks a full fresh snapshot.
    if require_motion_coordinates and request.get("action") in JOG_ACTIONS and request.get("axis"):
        if any(len(move.get(key, [])) < 3 for key in ("position", "gcode_position")):
            return "Waiting for position update"
    if request.get("action") == "tune" and any(key not in move for key in ("speed_factor", "extrude_factor", "homing_origin")):
        return "Waiting for tuning update"
    action = request.get("action")
    slot_write = action in SLOT_WRITES
    yielded_service = attendance_service(request, status)
    idle_jog = not service_context(status) and status.get("print_stats", {}).get("state") != "printing"
    cfs = status.get("k2_cfs", {})
    scan = cfs.get("filament_activity") or {}
    if action == "rfid_refresh" and status.get(
        "filament_switch_sensor filament_sensor", {}
    ).get("filament_detected"):
        return "Unload filament before scanning RFID"
    if action == "rfid_refresh" and automatic_rfid_reading(status):
        return "Wait for the RFID scan to finish"
    if scan.get("action") == "rfid_refresh":
        if slot_write:
            if request.get("slot") and request["slot"] == scan.get("slot"):
                return "Wait for this slot's RFID scan to finish"
        elif (not (idle_jog and action in JOG_ACTIONS) and not spec.interrupt
              and (spec.resources & MACHINE or "*" in spec.resources)):
            return "Wait for the RFID scan to finish"
    if (
        (
            cfs.get("change_pending")
            or scan.get("action") in ("load", "unload")
        )
        and (slot_write or spec.resources & MACHINE or action == "first_run_calibrate")
        and not spec.interrupt
        and not yielded_service
        and not runout_profile_save(request, status)
    ):
        return "Wait for the filament change to finish"
    for operation in operations:
        running = operation.get("action")
        if yielded_service and running in ("load", "unload", "start"):
            # The owner is still recorded until its request returns, but
            # Klipper has explicitly yielded the attendance service controls.
            continue
        if (idle_jog and ((action in JOG_ACTIONS and running == "rfid_refresh")
                          or (action == "rfid_refresh" and running in JOG_ACTIONS))
                or slot_write and running == "home"
                or action == "home" and running in SLOT_WRITES):
            continue
        if slot_write and running == "rfid_refresh":
            if request.get("slot") and request["slot"] == operation.get("slot"):
                return "Wait for this slot's RFID scan to finish"
            continue
        held = set(operation["resources"])
        # Explicit restart/print-interruption commands must not wait behind a
        # long-running G-code HTTP request. Fresh state/confirmation still apply.
        conflict = bool(spec.resources & held)
        if not spec.interrupt and ("*" in spec.resources or "*" in held):
            conflict = True
        if conflict:
            return operation["label"] + " in progress"
    motor_reason = motor_interlock(request, status)
    if motor_reason:
        return motor_reason
    return ""


def controls(status=None):
    """Stable keys consumed by native controls; values are validated requests."""
    result = {
        name: {"action": name}
        for name in ACTIONS
        if name not in ("temperature", "fan", "preference")
    }
    result["delete_file_current"] = {
        "action": "delete_file",
        "path": (status or {}).get("print_stats", {}).get("filename", ""),
    }
    for slot in (status or {}).get("hark_cfs_slots", {}).get("slots", {}):
        for action in SLOT_WRITES:
            result[action + ":" + slot] = {"action": action, "slot": slot}
    result.update(
        {
            "temperature:" + h: {"action": "temperature", "heater": h}
            for h in ("extruder", "heater_bed", "chamber")
        }
    )
    result.update(
        {"fan:" + f: {"action": "fan", "fan": f} for f in ("part", "side", "exhaust")}
    )
    for action in ("jog", "position"):
        for axis in "XYZ":
            result[action + ":" + axis] = {"action": action, "axis": axis}
    for key in ("z", "z_offset"):
        result["tune:" + key] = {"action": "tune", "key": key}
    for key in (
        "brightness",
        "accent",
        "sleep_after",
        "idle",
        "cfs_startup_read",
        "cfs_insertion_read",
        "cfs_auto_refill",
    ):
        result["preference:" + key] = {"action": "preference", "key": key}
    return result


def availability(status, connected, operations, *, starting_file=""):
    operations = tuple(operations)
    result = {}
    requests = controls(status)
    # Local admission already reserves the exact path before start_print sets
    # its presentation field. Both identify the same selected job file.
    reserved = next((resource[5:] for op in operations if op.get("action") == "start"
                     for resource in op.get("resources", ()) if resource.startswith("file:")), "")
    requests["delete_file_starting"] = {"action": "delete_file", "path": starting_file or reserved}
    for key, request in requests.items():
        blocked = reason(request, status, connected, operations, starting_file=starting_file)
        result[key] = {"enabled": not bool(blocked), "reason": blocked}
    # Reviewing a mapping is navigation, not a start request. Keep CFS startup
    # browsing intact; the eventual Start action still requires CFS readiness.
    blocked = reason({"action": "start"}, status, connected, operations, mapping_review=True,
                     starting_file=starting_file)
    result["review_mapping"] = {"enabled": not bool(blocked), "reason": blocked}
    # These navigation keys restrict the touchscreen only. Direct API action
    # eligibility and existing hardware/updater validation are unchanged.
    for key, blocked in settings_availability(status, connected, operations, starting_file=starting_file).items():
        result[key] = {"enabled": not bool(blocked), "reason": blocked}
    # Both entry points open the same CFS preferences page.
    activity = (status.get("k2_cfs") or {}).get("filament_activity") or {}
    reading = (automatic_rfid_reading(status)
               or activity.get("action") == "rfid_refresh"
               or any(op.get("action") == "rfid_refresh" for op in operations))
    result["cfs_settings"] = {
        "enabled": not reading,
        "reason": "Wait for the RFID scan to finish" if reading else "",
    }
    return result


def display_telemetry(page, status, connected):
    """Display demand follows the same ready/idle rules as machine controls.

    Operation locks do not hide progress of an already running jog or home.
    Commands still fetch and validate a fresh, full printer snapshot.
    """
    # Step selection has the same motion admission rules as a recovery jog
    # without depending on the coordinates this subscription supplies.
    motion = page == "move" and (
        not reason({"action": "jog"}, status, connected, ())
        or not reason({"action": "move_step"}, status, connected, ())
    )
    tuning = page == "tune" and connected and status.get("print_stats", {}).get("state") in ("printing", "paused")
    return bool(motion), bool(tuning)


def availability_inputs(status, connected, operations):
    """Only fields read by controls/reason; telemetry alone cannot change policy."""
    cfs = status.get("k2_cfs", {})
    box = status.get("box") or {}
    watch = status.get("print_watch") or {}
    return (
        connected,
        status.get("webhooks", {}).get("state", "ready"),
        (status.get("toolhead", {}).get("homed_axes") or ""),
        bool(status.get("extruder", {}).get("can_extrude", False)),
        status.get("print_stats", {}).get("state"),
        watch.get("no_extrusion_prompt_active"), watch.get("no_extrusion_parking"),
        watch.get("paused_service"),
        tuple(watch.get(key) for key in (
            "print_active", "startup_retry_pending", "pause_requested",
            "failed_prompt_active", "no_extrusion_prompt_active", "no_extrusion_parking")),
        (status.get("virtual_sdcard") or {}).get("is_active"),
        (status.get("virtual_sdcard") or {}).get("file_path"),
        (status.get("pause_resume") or {}).get("is_paused"),
        (box.get("filament_prompt") or {}).get("start"),
        (box.get("filament_prompt") or {}).get("kind"),
        (box.get("operation") or {}).get("state"),
        terminal_cfs_recovery(status),
        bool((status.get("box_api") or {}).get("active_request_id")),
        filament_attendance(status),
        status.get("idle_timeout", {}).get("state"),
        status.get("configfile", {}).get("save_config_pending"),
        status.get("motor_control", {}).get("motor_ready"),
        bool(status.get("bed_inspection", {}).get("blocked")),
        status.get("print_stats", {}).get("filename", ""),
        tuple(key in status.get("gcode_move", {}) for key in ("speed_factor", "extrude_factor", "homing_origin")),
        status.get("filament_switch_sensor filament_sensor", {}).get("filament_detected"),
        box.get("cfs_ready"), box.get("startup_phase"), box.get("startup_error"),
        box.get("partial_unload_available") is True,
        cfs.get("active_slot"), cfs.get("change_pending"), automatic_rfid_reading(status),
        (cfs.get("filament_activity") or {}).get("action"),
        (cfs.get("filament_activity") or {}).get("slot"),
        cfs.get("print_locked_slots"), cfs.get("paused_profile_editable_slots"),
        cfs.get("runout_profile_editable_slots"),
        tuple(status.get("hark_cfs_slots", {}).get("slots", {})),
        [{key: op.get(key) for key in ("action", "resources", "interrupt", "heater", "fan", "kind", "label", "slot")}
         for op in operations],
    )
