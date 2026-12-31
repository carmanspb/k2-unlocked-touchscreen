#!/usr/bin/env python3
"""Moonraker/platform service for the native UI. Never draws or handles touch.

The only mutation entry point is execute(): typed requests are validated against
fresh state/configuration. A shared resource policy prevents conflicting actions.
At most six independent actions plus one interrupt run concurrently; file-list
refreshes are coalesced background reads. Every operation releases its own state.
The Unix socket is private to the current user.
"""

import argparse
import configparser
import hashlib
import http.client
import io
import json
import math
import os
import re
import select
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import uuid
from collections import deque
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path, PurePosixPath

import action_policy
from integrations import select as select_integration
import gcode_metadata
from moonraker_client import Moonraker, MoonrakerTimeouts, WebSocket, OBJECTS, SLOT_FIELDS
import model
from thumbnail_cache import ThumbnailCache, BROWSER_CACHE_SIZE
# Features live beside backend/ in source checkouts and installed runtimes.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from features.bed_screw_adjust.wizard import BedScrewWizard
except ModuleNotFoundError as exc:
    if exc.name not in ('features', 'features.bed_screw_adjust', 'features.bed_screw_adjust.wizard'):
        raise

    class BedScrewWizard:
        """Inert adapter for builds that omit the optional feature package."""
        claimed = False

        def __init__(self, *args):
            self.state = {'enabled': False, 'active': False, 'stage': 0, 'revision': 0, 'step_id': 0}

        def snapshot(self):
            return dict(self.state)

        def claim(self, *args):
            raise ValueError('Bed screw adjustment was excluded from this build')

        command = claim
        run = claim

        def abort(self):
            pass

        abandon = abort

from snapshot_codec import SnapshotEncoder, same_value
from static_resources import ResourceFile
from state_updates import WakeChannel
import platform_services as platform
from bridge_client import BridgeClient
from print_watch_client import PrintWatchClient, FEATURES as PRINT_WATCH_FEATURES
from k2_system_adapter import K2SystemAdapter, Wifi, Network
import firmware_updates
import first_run
import preferences
import storage
from message_controller import MessageController

cartographer_toggle = action_policy.cartographer_toggle
hardware_overrides = action_policy.hardware_overrides


# Only standard fields consumed by the UI/model are subscribed. Dynamic CFS
# objects retain discovery of fields introduced by their initialization.
LIVE_FIELDS = {
    "webhooks": ("state", "state_message"),
    "pause_resume": ("is_paused",),
    "bed_inspection": ("blocked", "reason"),
    "print_watch": ("blocked", "reason", "startup_retry_pending",
                    "print_active", "pause_requested",
                    "failed_prompt_active", "no_extrusion_prompt_active",
                    "no_extrusion_parking", "paused_service"),
    "toolhead": ("homed_axes", "position"),
    "gcode_move": ("position", "gcode_position", "speed_factor", "extrude_factor", "homing_origin"),
    "extruder": ("temperature", "target", "can_extrude"),
    "heater_bed": ("temperature", "target"),
    "heater_generic chamber_heater": ("temperature", "target"),
    "temperature_sensor chamber_temperature": ("temperature",),
    "fan": ("speed",),
    "fan_generic auxiliary_fan": ("speed",),
    "fan_generic exhaust_fan": ("speed",),
    "heater_fan hotend_fan": ("speed",),
    "output_pin chamber_led": ("value",),
    "stepper_enable": ("steppers",),
    "configfile": ("save_config_pending",),
}
TUNING_FIELDS = ("speed_factor", "extrude_factor", "homing_origin")
NETWORK_PAGES = frozenset(("network", "ethernet", "wifi", "networks", "first_run"))


def cartographer_scan_travel(settings, name):
    profiles = configparser.ConfigParser()
    if not profiles.read(Path(__file__).with_name("cartographer-scan-limits.ini")):
        raise RuntimeError("Cartographer scan-safe travel settings are unavailable")
    model = name.strip().lower()
    y_max = float(settings["stepper_y"]["position_max"])
    matches = [section for section in profiles.sections()
               if model.endswith(profiles.get(section, "model")) or
               math.isclose(y_max, profiles.getfloat(section, "match_y_position_max"), abs_tol=1.0)]
    if len(matches) != 1:
        raise ValueError("No unambiguous Cartographer scan-safe travel for this printer")
    section = matches[0]
    return tuple((profiles.getfloat(section, axis + "_min"),
                  profiles.getfloat(section, axis + "_max")) for axis in ("x", "y"))


PRESENTATION_OBJECTS = {
    "slots": ("hark_cfs_slots",),
    "refill": ("hark_cfs_slots",),
    "heaters": ("extruder", "heater_bed", "hark_chamber", "temperature_sensor chamber_temperature"),
    "axes": ("gcode_move",),
    "availability": ("webhooks", "toolhead", "gcode_move", "print_stats", "print_watch", "k2_cfs", "filament_switch_sensor filament_sensor", "idle_timeout", "configfile", "motor_control"),
    "prefs": ("idle_timeout",),
    "filament_activity": ("k2_cfs", "hark_cfs_slots"),
    "cfs_units": ("k2_cfs", "hark_cfs_slots"),
    "wifi": (),
}

TIMER_CHOICES = {"idle": (0, 900, 1800, 3600, 86400)}
PREFERENCE_LABELS = {
    "brightness": "Brightness",
    "accent": "Highlight color",
    "sleep_after": "Screen off timer",
    "idle": "Idle shutdown timer",
    "cfs_auto_refill": "Auto refill",
    "cfs_insertion_read": "RFID reading on insertion",
    "cfs_startup_read": "RFID reading at startup",
}
SOFTWARE_SETTING_LABELS = {
    "bridge": "Creality Bridge",
    "ssh": "SSH",
    "webui": "WebUI",
    "bed_debris": "Foreign object detection",
    "failed_print": "Failed print detection",
    "no_extrusion": "Extrusion failure detection",
    "timelapse": "Time-lapse",
}
HARDWARE_SETTING_LABELS = {
    "cartographer": "Cartographer",
    "dxc2": "DXC2 extruder",
    "micro_swiss": "Micro Swiss FlowTech",
}


class PrintStartUnconfirmed(RuntimeError):
    """A lost response has not established success or failure."""


def ambiguous_start_response(error):
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, ConnectionResetError,
                              http.client.RemoteDisconnected, http.client.IncompleteRead))


class Service:
    # Legacy snapshot and test accessors; MessageController owns the state.
    @property
    def events(self):
        return self.messages.events

    @events.setter
    def events(self, value):
        self.messages.events = value

    @property
    def notices(self):
        return self.messages.notices

    @notices.setter
    def notices(self, value):
        self.messages.notices = value

    @property
    def history_id(self):
        return self.messages.history_id

    @history_id.setter
    def history_id(self, value):
        self.messages.history_id = value

    @property
    def gcode_prompts(self):
        return self.messages.prompts

    def __init__(self, config, mr=None):
        self.config_path = Path(config)
        self.config = configparser.ConfigParser()
        self.config.read(config)
        self.timeouts = MoonrakerTimeouts.from_config(self.config)
        self.integration = select_integration(self.config)
        self.mr = mr or Moonraker(
            self.config.get("screen", "moonraker", fallback="http://127.0.0.1:7125"),
            timeouts=self.timeouts,
        )
        if isinstance(self.mr, Moonraker):
            self.mr.timeouts = self.timeouts
        self.prefs_path = self.config_path.with_name("touchscreen-preferences.cfg")
        self.prefs = preferences.load(self.prefs_path)
        state = os.environ.get("K2_SETUP_STATE")
        self.setup_path = Path(state) if state else None
        self.first_run_required = not preferences.setup_complete(self.setup_path, self.prefs)
        self.first_run_state = {"required": self.first_run_required, "stage": "idle",
                                "step": 0, "failed": []}
        self.lock = threading.RLock()
        self.software_summary = {
            "supported": firmware_updates.FIRMWARE.exists() or
                         Path("/etc/apk/k2-unlocked.repositories").exists(),
            "connected": False,
            "components": [],
        }
        self.software_response = {}
        self.software_pending = False
        self.package_request_pending = False
        self.firmware_request_pending = False
        self.package_io = threading.Lock()
        self.package_state = None
        self.firmware_connected = False
        self.firmware_status_pending = True
        self.firmware_check_requested = False
        self.stale_firmware_attempt = ""
        self.firmware_state = {}
        self.firmware_io = threading.Lock()
        self.boot_firmware = {"id": "", "pending": False, "checking": False}
        self.software_controls = {
            "bridge": {"available": False, "enabled": False, "running": False, "pending": False},
            "webui": {"available": False, "id": "", "pending": False},
            "ssh": {"available": False, "enabled": False, "running": False, "pending": False},
            "bed_debris": {"available": False, "enabled": False, "pending": False},
            "failed_print": {"available": False, "enabled": False, "pending": False},
            "no_extrusion": {"available": False, "enabled": False, "pending": False},
            "timelapse": {"available": False, "enabled": False, "pending": False},
        }
        self.features_loading = set()
        self.software_control_generation = {name: 0 for name in self.software_controls}
        self.state_revision = 0
        self.local_revision = 0
        self.object_revisions = {}
        self.use_input_revisions = False
        self.listeners = set()
        self.presentation = None
        self.presentation_deadline = None
        self.cartographer_device_seen = cartographer_toggle.device_connected()
        self.cartographer_device_probe_at = time.monotonic() + 1
        self.status, self.settings, self.materials = {}, {}, []
        self.messages = MessageController()
        self.files, self.metadata = [], {}
        self.operations = {}
        if self.prefs.get("calibration_completion_unknown"):
            self.operations[-1] = {
                "id": -1, "action": "calibration_completion_unknown",
                "label": "Calibration completion unconfirmed", "resources": ["*"],
                "interrupt": False,
            }
        if self.prefs.get("bed_retry_completion_unknown"):
            self.operations[-2] = {
                "id": -2, "action": "bed_retry_completion_unknown",
                "label": "Bed inspection retry completion unconfirmed", "resources": ["*"],
                "interrupt": False,
            }
        self.pending_temperatures = {}
        self.pending_fans = {}
        self.requested_values = {}
        self.selection_id = 0
        self.cfs_event_id = None
        self.cfs_presence = {}
        self.pending_spool = None
        self.spool_deadline = None
        self.file_read = {"busy": False, "path": ""}
        self.recordings_refresh = {"busy": False, "error": ""}
        self.browser_refresh_revision = {"files": 0, "recordings": 0}
        self.recordings_changed = False
        self.files_preloaded = False
        self.files_refreshed_at = None
        self.files_preload_retry_at = 0.0
        self.files_ready = False
        self.results = deque(maxlen=32)
        self.result = None
        self.operation_id = 0
        self.history_id = 0
        self.system = K2SystemAdapter()
        self.rfid_scan = None
        self.print_watch = PrintWatchClient()
        self.bridge = BridgeClient()
        self.wifi = Wifi(on_change=self.notify_state, api=self.system.api)
        self.network = Network(api=self.system.api)
        self.platform = {}
        self.presentation_cache = {}
        self.network_at = None
        self.network_lock = threading.Lock()
        self.static_platform = {}
        self.timezone_lock = threading.Lock()
        self.static_platform_at = float("-inf")
        self.thumbnail_running = False
        self.thumbnail_pending = None
        self.file_window = (0, 7)
        self.recording_window = (0, 7)
        self.recording_generation = 0
        self.recording_signatures = {}
        self.file_events = []
        self.files_need_refresh = False
        self.sequence = 0
        self.started = time.time()
        self.session = uuid.uuid4().hex
        self.last_alert = self.started
        self.usb_id = None
        self.usb_initialized = False
        self.connected = False
        self.stream_connected = False
        self.subscription_refresh = threading.Event()
        self.subscription_wake = None
        self.visible_page = ""
        self.display_subscriptions = {}
        self.view_client = None
        self.status_times = {}
        self.status_epoch = 0
        self.printer_generation = 0
        self.klipper_restart_deadline = None
        self.klipper_restart_seen = False
        self.error_log_restart_pending = False
        self.error_log_requested_cycle = False
        self.bed_retry_restart_epoch = 0
        self.settings_refresh_needed = True
        self.timer_preferences_pending = True
        self.timer_restore_token = None
        self.last_status_at = 0.0
        self.last_poll_warning = 0.0
        self.files_source = "gcodes"
        self.file_generation = 0
        self.file_lock = threading.RLock()
        self.files_refreshing = False
        self.files_error = ""
        self.file_signatures = {}
        self.selected_file = ""
        self.config_stamp = 0
        self.last_activity = time.monotonic()
        self.asleep = False
        self.backlight_off = False
        self.power_lock = threading.Lock()
        cache_dir = self.config.get("screen", "cache_dir", fallback="").strip()
        self.cache_path = self.config_path.parent / (
            Path(cache_dir).expanduser() if cache_dir else "native-screen-cache"
        )
        self.thumbnail_cache_path = (
            self.cache_path / "thumbnails" if cache_dir else self.cache_path
        )
        self.thumbnails = ThumbnailCache(self.thumbnail_cache_path)
        self.resources = ResourceFile(self.cache_path / "screen-resources.json")
        self.catalogue_generation = None
        self.catalogue_presets = {}
        self.catalogue_materials = None
        self.print_file = ""
        self.preview_retry = (None, 0.0, 0)
        self.artwork_key = None
        if isinstance(self.mr,Moonraker):self.mr.integration=self.integration
        self.bed_screws = BedScrewWizard(self.mr, self.config, self.lock, self.changed, self.config_path)
        self.cartographer_state = {"available": False, "busy": False}
        self.dxc2_state = {"available": False, "busy": False}
        self.micro_swiss_state = {"available": False, "busy": False}
        self.hardware_stage = ""
        self.refresh_cartographer()
        self.refresh_hardware("dxc2")
        self.refresh_hardware("micro_swiss")

    def refresh_cartographer(self):
        self.refresh_hardware("cartographer")

    def refresh_hardware_screen(self):
        for name in ("cartographer", "dxc2", "micro_swiss"):
            self.refresh_hardware(name)

    def hardware_progress(self, stage):
        with self.lock:
            self.hardware_stage = stage
            self.changed()

    def request_klipper_restart(self, request, *args):
        with self.lock:
            deadline = time.monotonic() + self.timeouts.startup
            self.klipper_restart_deadline = deadline
            self.klipper_restart_seen = False
            self.error_log_requested_cycle = False
            self.changed()
        try:
            return request(*args)
        except Exception:
            with self.lock:
                self.error_log_requested_cycle = False
                if self.klipper_restart_deadline == deadline and not self.klipper_restart_seen:
                    self.klipper_restart_deadline = None
                    self.changed()
            raise

    def observe_klipper_restart(self, previous, current):
        if self.klipper_restart_deadline is None:
            return
        state = current.get("state")
        if state in ("error", "shutdown"):
            # A recovery request can start while the previous fault is still visible.
            if self.klipper_restart_seen or current != previous:
                self.klipper_restart_deadline = None
        elif state == "ready":
            if self.klipper_restart_seen:
                self.klipper_restart_deadline = None
        elif state:
            self.klipper_restart_seen = True

    def observe_error_log_restart(self, previous, current, *, new_epoch=False, restarted=False):
        state = current.get("state")
        not_ready = {"startup", "error", "shutdown"}
        if state in not_ready:
            self.error_log_restart_pending = True
        confirmed = state == "ready" and (
            restarted or previous.get("state") in not_ready
            or (new_epoch and self.error_log_restart_pending)
        )
        if not confirmed:
            return False
        self.error_log_restart_pending = False
        self.error_log_requested_cycle = False
        # Moonraker retains its wall-clock G-code store across Klipper restarts.
        # Advance even when RAM history was empty, so fallback cannot replay it.
        self.last_alert = max(self.last_alert, time.time())
        return self.messages.clear_errors()

    def expire_klipper_restart(self):
        with self.lock:
            deadline = self.klipper_restart_deadline
            if deadline is not None and time.monotonic() >= deadline:
                self.klipper_restart_deadline = None
                self.error_log_requested_cycle = False
                self.event("Klipper restart timed out",
                           f"Klipper did not reconnect within {self.timeouts.startup:g} seconds.",
                           fault=True)

    def wait_hardware_ready(self, *, motors=False):
        deadline = time.monotonic() + self.timeouts.startup
        while time.monotonic() < deadline:
            try:
                status = self.mr.query()
                if (status.get("webhooks", {}).get("state") == "ready" and
                    (not motors or status.get("motor_control", {}).get("motor_ready") is True)):
                    return status
            except (OSError, RuntimeError, KeyError, ValueError):
                pass
            time.sleep(0.5)
        seconds = self.timeouts.startup
        raise RuntimeError(
            f"Klipper or the motors did not become ready within {seconds:g} seconds"
            if motors else f"Klipper did not become ready within {seconds:g} seconds"
        )

    def save_before_hardware_apply(self):
        # K2 System requires a clean configuration before the first patch.
        # Leave the restart to the hardware transaction.
        status, _ = self.fresh(idle=True)
        blocked = action_policy.reason({"action": "hardware_apply"}, status, True, ())
        if blocked:
            raise action_policy.ActionBusy(blocked)
        if status.get("configfile", {}).get("save_config_pending") is True:
            self.gcode(self.action_command("config.save_before_hardware"))
            status, _ = self.fresh(idle=True)
        if status.get("configfile", {}).get("save_config_pending") is not False:
            raise RuntimeError("Could not verify the calibration save. Hardware settings were not applied.")

    @staticmethod
    def check_hotend_change_filament(status, changes):
        if "micro_swiss" in changes:
            sensor = status.get("filament_switch_sensor filament_sensor", {})
            if sensor.get("filament_detected") is not False:
                raise ValueError("Unload filament in the Filament screen before applying the hotend setting")

    def apply_hardware(self, request):
        if request.get("confirm") is not True:
            raise ValueError("Hardware changes require confirmation")
        changes = request.get("changes")
        offsets = request.get("cartographer_offsets")
        if not isinstance(changes, dict) or not isinstance(offsets, dict):
            raise ValueError("Invalid hardware settings")
        if set(changes) - {"cartographer", "dxc2", "micro_swiss"} or any(
            type(value) is not bool for value in changes.values()
        ):
            raise ValueError("Invalid hardware switch")
        if set(offsets) - {"x_offset", "y_offset"} or any(
            type(value) not in (int, float) or not math.isfinite(value)
            for value in offsets.values()
        ):
            raise ValueError("Invalid Cartographer offset")
        if not changes and not offsets:
            raise ValueError("No hardware settings were changed")
        wizard_calibration = request.get("wizard_calibration") is True and self.first_run_required
        if "software_changes" in request and not wizard_calibration:
            raise ValueError("Combined setup settings are available only during initial setup")
        if changes.get("cartographer") is True:
            cartographer_toggle.require_device()
        status, settings = self.fresh(idle=True)
        self.check_hotend_change_filament(status, changes)
        edits = [("micro-swiss-flowtech" if key == "micro_swiss" else key,
                  "enabled", value) for key, value in changes.items()]
        edits.extend(("cartographer", key, value) for key, value in offsets.items())
        mesh_bounds = {}
        try:
            self.hardware_progress("Applying hardware settings and restarting Klipper…")
            if offsets:
                scanner = self.system.hardware("cartographer")
                if not isinstance(scanner, dict):
                    raise RuntimeError("K2 System did not provide Cartographer mesh settings")
                direction = scanner["mesh_direction"]
                radius = float(scanner["mesh_max_corner_radius"])
                if direction not in ("x", "y") or not math.isfinite(radius) or radius < 0:
                    raise ValueError("Cartographer scan clearance is invalid")
                mesh_bounds = {key: [float(value) for value in scanner[key]]
                               for key in ("mesh_min", "mesh_max")}
                safe_travel = cartographer_scan_travel(
                    settings, self.config.get("brand", "model", fallback=""))
                for axis, key in enumerate(("x_offset", "y_offset")):
                    if key not in offsets:
                        continue
                    stepper = settings["stepper_" + ("x", "y")[axis]]
                    lower = float(stepper["position_min"])
                    upper = float(stepper["position_max"])
                    # Mesh coordinates are the coil's position over the plate.
                    # Moving the mount must not move the reliable sensing area.
                    turn = radius if direction == ("x", "y")[axis] else 0
                    safe_lower, safe_upper = safe_travel[axis]
                    lower, upper = max(lower, safe_lower), min(upper, safe_upper)
                    mesh_min = max(mesh_bounds["mesh_min"][axis], lower + turn,
                                   lower + turn + offsets[key])
                    mesh_max = min(mesh_bounds["mesh_max"][axis], upper - turn,
                                   upper - turn + offsets[key])
                    if not all(math.isfinite(value) for value in
                               (lower, upper, mesh_min, mesh_max)) or mesh_min >= mesh_max:
                        raise ValueError("Cartographer offset exceeds safe travel for the installed mesh")
                    mesh_bounds["mesh_min"][axis] = mesh_min
                    mesh_bounds["mesh_max"][axis] = mesh_max
                edits.extend(("cartographer", key, value) for key, value in mesh_bounds.items())
            for hardware_id, key, _ in edits:
                state = self.system.hardware(hardware_id)
                if not isinstance(state, dict) or key not in state:
                    raise RuntimeError(f"K2 System did not provide the current {key} value for {hardware_id}")
            if "software_changes" in request:
                # Finish and verify the software batch before staging hardware.
                # The hardware operation owns both under the same resource lock.
                self.apply_first_run_features(request["software_changes"])
                status, settings = self.fresh(idle=True)
                blocked = action_policy.reason({"action": "hardware_apply"}, status, True, ())
                if blocked:
                    raise action_policy.ActionBusy(blocked)
                self.check_hotend_change_filament(status, changes)
            if status.get("configfile", {}).get("save_config_pending"):
                self.save_before_hardware_apply()
            if "micro_swiss" in changes:
                hardware_overrides.check_hotend_tune(self.mr, settings)
            transaction = ""
            try:
                for hardware_id, key, value in edits:
                    result = self.system.patch_hardware(hardware_id, key, value, transaction)
                    transaction = result["transaction"]
                self.request_klipper_restart(self.system.restart_klipper_service, transaction)
            except Exception:
                if transaction:
                    try:
                        self.system.discard_hardware(transaction)
                    except Exception:
                        pass
                raise
            self.hardware_progress("Waiting for Klipper and motors…" if "micro_swiss" in changes
                                   else "Waiting for Klipper…")
            status = self.wait_hardware_ready(motors="micro_swiss" in changes)
            if "micro_swiss" in changes and not wizard_calibration:
                self.hardware_progress("Checking filament before hotend calibration…")
                if status.get("filament_switch_sensor filament_sensor", {}).get("filament_detected") is not False:
                    raise RuntimeError("Filament is loaded. Unload it in the Filament screen before PID calibration")
                self.hardware_progress("Homing and lowering the bed…")
                hardware_overrides.prepare_hotend_tune(self.mr, settings)
                self.hardware_progress("Calibrating hotend temperature…")
                with self.lock:
                    self.micro_swiss_state = dict(self.micro_swiss_state, tuning=True)
                    self.changed()
                try:
                    self.tune_hotend(self.mr.settings())
                except hardware_overrides.TuningCompletionUnknown:
                    self.mark_calibration_completion_unknown()
                    raise
                finally:
                    with self.lock:
                        self.micro_swiss_state = dict(self.micro_swiss_state, tuning=False)
                        self.changed()
                self.hardware_progress("Waiting for Klipper and motors…")
                self.wait_hardware_ready()
            for name in ("cartographer", "dxc2", "micro_swiss"):
                self.refresh_hardware(name)
            for name, desired in changes.items():
                if getattr(self, name + "_state").get("enabled") is not desired:
                    raise RuntimeError(f"K2 System could not verify the {name} setting")
            for key, desired in offsets.items():
                if self.cartographer_state.get(key) != desired:
                    raise RuntimeError(f"K2 System could not verify the Cartographer {key}")
            for key, desired in mesh_bounds.items():
                if self.cartographer_state.get(key) != desired:
                    raise RuntimeError(f"K2 System could not verify the Cartographer {key}")
            for name, desired in changes.items():
                self.setting_saved(HARDWARE_SETTING_LABELS[name], desired)
            for axis, key in (("X", "x_offset"), ("Y", "y_offset")):
                if key in offsets:
                    self.setting_saved(f"Cartographer {axis} offset", f"{offsets[key]} mm")
        finally:
            self.hardware_progress("")

    def refresh_hardware(self, name):
        state_name = name + "_state"
        with self.lock:
            prior = getattr(self, state_name)
            if prior.get("busy"):
                return
        try:
            result = self.system.hardware({"micro_swiss": "micro-swiss-flowtech"}.get(name, name))
            state = dict(result, available=True, busy=False) if result is not None else {
                "available": False, "enabled": False, "busy": False
            }
        except RuntimeError:
            state = dict(prior, enabled=prior.get("enabled", False), busy=False)
        with self.lock:
            current = getattr(self, state_name)
            if current.get("busy"):
                return
            if current.get("error"):
                state["error"] = current["error"]
            if state != current:
                setattr(self, state_name, state)
                self.changed()

    def set_cartographer(self, request):
        self.set_hardware("cartographer", request)

    def set_hardware(self, name, request):
        label = HARDWARE_SETTING_LABELS[name]
        if request.get("confirm") is not True or type(request.get("enabled")) is not bool:
            raise ValueError(f"{label} changes require confirmation and an on/off value")
        desired = request["enabled"]
        if name == "cartographer" and desired:
            cartographer_toggle.require_device()
        hardware_id = {"micro_swiss": "micro-swiss-flowtech"}.get(name, name)
        state_name = name + "_state"
        self.refresh_hardware(name)
        with self.lock:
            state = getattr(self, state_name)
            if not state.get("available"):
                raise ValueError(f"Compatible {label} integration is not installed")
            setattr(self, state_name, dict(state, busy=True, desired=desired, error=""))
            self.changed()
        try:
            status, settings = self.fresh(idle=True)
            with self.lock:
                other = [op for op in self.operations.values() if op.get("action") != name]
                reason = cartographer_toggle.blocked(status, self.connected, other)
            if reason:
                raise action_policy.ActionBusy(reason)
            tune_hotend = name == "micro_swiss" and state.get("enabled") is not desired
            if tune_hotend:
                hardware_overrides.check_hotend_tune(self.mr, settings)
            if state.get("enabled") is desired:
                self.system.set_hardware(hardware_id, desired)
            else:
                self.request_klipper_restart(self.system.set_hardware, hardware_id, desired)
            _, settings = self.fresh(idle=True)
            if tune_hotend:
                with self.lock:
                    setattr(self, state_name, dict(getattr(self, state_name), tuning=True))
                    self.changed()
                try:
                    self.tune_hotend(settings)
                except hardware_overrides.TuningCompletionUnknown as error:
                    self.mark_calibration_completion_unknown()
                    raise RuntimeError(
                        f"Hotend settings applied. PID tuning could not be completed. {error}"
                    ) from error
                except (OSError, RuntimeError, ValueError, KeyError) as error:
                    raise RuntimeError(
                        f"Hotend settings applied. PID tuning could not be completed. {error}"
                    ) from error
            state = dict(self.system.hardware(hardware_id), available=True)
            if state.get("enabled") is not desired:
                raise RuntimeError(f"{label} configuration could not be verified")
            with self.lock:
                setattr(self, state_name, dict(state, busy=False))
                self.setting_saved(label, desired)
        except Exception as error:
            try:
                applied = self.system.hardware(hardware_id)
            except RuntimeError:
                applied = None
            with self.lock:
                state = dict(getattr(self, state_name))
                if applied is not None:
                    state.update(applied)
                    state["available"] = True
                setattr(self, state_name, dict(state, busy=False, tuning=False,
                                               error=str(error)))
                self.changed()
            raise

    def notify_state(self, objects=None):
        """Every asynchronous UI-state writer invalidates and wakes publication."""
        with self.lock:
            self.state_revision += 1
            if objects is None:
                self.local_revision += 1
            else:
                for name in objects:
                    self.object_revisions[name] = self.object_revisions.get(name, 0) + 1
            self.presentation = None
            self.presentation_deadline = None
            for listener in self.listeners:
                listener.signal()

    def changed(self, objects=None):
        with self.lock:
            self.sequence += 1
            self.notify_state(objects=objects)

    def next_snapshot_deadline(self):
        deadlines = [entry[1] for entry in self.requested_values.values()]
        if self.spool_deadline is not None:
            deadlines.append(self.spool_deadline)
        if self.visible_page in {"hardware", "cartographer", "first_run"}:
            deadlines.append(self.cartographer_device_probe_at)
        return min(deadlines, default=None)

    def screen_snapshot(self):
        """Build once per state revision, shared by all local connections."""
        with self.lock:
            if (self.visible_page in {"hardware", "cartographer", "first_run"}
                    and time.monotonic() >= self.cartographer_device_probe_at):
                connected = cartographer_toggle.device_connected()
                self.cartographer_device_probe_at = time.monotonic() + 1
                if connected != self.cartographer_device_seen:
                    self.cartographer_device_seen = connected
                    self.notify_state()
            if self.spool_deadline is not None and time.monotonic() >= self.spool_deadline:
                self.spool_deadline = None
                self.update_spool_prompt()
            if self.presentation_deadline is not None and time.monotonic() >= self.presentation_deadline:
                self.notify_state()
                self.presentation_deadline = None
            if self.presentation is None:
                self.use_input_revisions = True
                try:
                    value = self.snapshot()
                finally:
                    self.use_input_revisions = False
                for key in ("settings", "zones", "timezone_presets", "tune_limits"):
                    value.pop(key, None)
                self.presentation = value
                self.presentation_deadline = self.next_snapshot_deadline()
            return self.presentation

    @property
    def package_updating(self):
        return self.package_request_pending or self.software_summary.get("package_updating", False)

    @property
    def firmware_updating(self):
        return self.firmware_request_pending or bool(self.software_summary.get("stage"))

    def event(self, title, detail="", fault=False, modal=False, filament_slot=None,
              history_only=False, silent=False):
        with self.lock:
            # Do not replay transient service dialogs after an update.
            if modal and not fault and filament_slot is None and (self.package_updating or self.firmware_updating):
                history_only = True
            event = self.messages.event(
                title, detail, fault=fault, modal=modal, filament_slot=filament_slot,
                history_only=history_only, silent=silent)
            if event is None:
                return None
            self.changed()
        if not history_only and (fault or filament_slot is not None):
            self.wake_screen()
        return event

    def setting_saved(self, label, value):
        if isinstance(value, bool):
            title = f"{label} {'enabled' if value else 'disabled'}"
        else:
            title = f"{label} set to {value}"
        self.event(title, history_only=True)

    def busy(self, status):
        return bool(self.operation) or bool(
            status.get("k2_cfs", {}).get("change_pending")
        )

    def fresh(self, idle=False):
        with self.lock:
            epoch = self.status_epoch
            baseline = max(self.status_times.values(), default=float("-inf"))
        snapshot = self.mr.status_snapshot()
        with self.lock:
            # A slower HTTP response must not overwrite newer subscription state.
            if not self.merge_status(
                snapshot["status"],
                snapshot.get("eventtime"),
                full=True,
                epoch=epoch,
                clock_baseline=baseline,
            ):
                raise RuntimeError("Printer connection changed; retry the action.")
            # Status objects are replaced by merge_status, never edited in
            # place. Retain unchanged references through the presentation layer.
            status = dict(self.status)
            refresh_settings = self.settings_refresh_needed or not self.settings
            settings = self.settings
        if refresh_settings:
            settings = self.mr.settings()
            with self.lock:
                if epoch != self.status_epoch:
                    raise RuntimeError("Printer connection changed; retry the action.")
                settings_changed = not same_value(self.settings, settings)
                self.settings = settings
                self.settings_refresh_needed = False
                self.publish_settings(settings_changed)
        if model.stopped(status):
            raise RuntimeError("Printer stopped. Resolve its error first.")
        if idle and model.active(status):
            raise RuntimeError(
                "Unavailable during printing. Finish or stop the print first."
            )
        return status, settings

    def publish_settings(self, settings_changed=False):
        """Keep the native resource file in step with the current Klipper settings."""
        with self.lock:
            previous_resource = self.resources.descriptor
            self.resources.publish({
                "settings": self.settings,
                "zones": storage.timezones(),
                "timezone_presets": storage.timezone_presets(),
                "tune_limits": model.TUNE_LIMITS,
            })
            if settings_changed or previous_resource != self.resources.descriptor:
                self.notify_state()

    def save_setup(self, completed):
        prefs = dict(self.prefs, first_run_complete=completed)
        if self.setup_path is None:
            preferences.save(self.prefs_path, prefs)
        else:
            prefs.pop("first_run_complete")
            preferences.save(self.prefs_path, prefs)
            preferences.save_setup(self.setup_path, completed)
        self.prefs = prefs
        self.first_run_required = not completed

    def save_preferences(self):
        preferences.save(self.prefs_path, self.prefs)

    def mark_calibration_completion_unknown(self):
        with self.lock:
            self.prefs["calibration_completion_unknown"] = True
            self.operations[-1] = {
                "id": -1, "action": "calibration_completion_unknown",
                "label": "Calibration completion unconfirmed", "resources": ["*"],
                "interrupt": False,
            }
            self.changed()
            self.save_preferences()

    def clear_calibration_completion_unknown(self):
        with self.lock:
            if -1 in self.operations:
                self.operations.pop(-1)
                self.prefs.pop("calibration_completion_unknown", None)
                self.save_preferences()
                self.changed()

    def mark_bed_retry_completion_unknown(self):
        with self.lock:
            self.prefs["bed_retry_completion_unknown"] = True
            self.operations[-2] = {
                "id": -2, "action": "bed_retry_completion_unknown",
                "label": "Bed inspection retry completion unconfirmed", "resources": ["*"],
                "interrupt": False,
            }
            self.changed()
            self.save_preferences()

    def clear_bed_retry_completion_unknown(self):
        with self.lock:
            if -2 in self.operations:
                self.operations.pop(-2)
                self.prefs.pop("bed_retry_completion_unknown", None)
                self.save_preferences()
                self.changed()

    def submit(self, request):
        action = request.get("action")
        if action == "screw_wizard" and request.get("verb") != "start":
            self.bed_screws.command(request)
            return
        if action == "boot_set":
            selected = request.get("id")
            if selected not in ("unlocked", "creality"):
                raise ValueError("Choose K2 Unlocked or Creality.")
            self.start_boot_request(selected)
            return
        if action == "update_seen":
            with self.lock:
                release = self.software_summary.get("release_id")
                if release and request.get("release_id") == release and self.prefs.get("firmware_notice") != release:
                    self.prefs["firmware_notice"] = release
                    self.save_preferences()
                    self.notify_state()
            return
        if action == "update_result_seen":
            with self.lock:
                if "package_job" in request:
                    job = self.software_summary.get("package_failure")
                    if (job and request.get("package_job") == job and request.get("result") == "failed"
                            and self.prefs.get("package_failure_seen") != job):
                        self.prefs["package_failure_seen"] = job
                        self.save_preferences()
                        self.notify_state()
                    return
                attempt = self.software_summary.get("firmware_attempt")
                result = self.software_summary.get("firmware_result")
                key = f"{attempt}:{result}"
                if (attempt and result in ("failed", "complete")
                        and request.get("attempt_id") == attempt and request.get("result") == result
                        and self.prefs.get("firmware_result_seen") != key):
                    self.prefs["firmware_result_seen"] = key
                    self.save_preferences()
                    self.notify_state()
            return
        if action in {"update_automatic", "update_check", "update_details", "update_install", "update_packages",
                      "update_channel"}:
            request_id = request.get("request_id")
            if type(request_id) is not int or not 0 < request_id <= 2**53 - 1:
                raise ValueError("Invalid update request ID")
            with self.lock:
                if self.boot_firmware["pending"]:
                    self.software_response = {
                        "request_id": request_id,
                        "action": action,
                        "error": "Wait for boot firmware settings to finish saving.",
                    }
                    self.notify_state()
                    return
                if self.software_pending:
                    return
                self.software_pending = True
                self.package_request_pending = action == "update_packages"
                self.firmware_request_pending = action == "update_install"
                self.software_response = {}
                self.notify_state()
            threading.Thread(target=self.run_software_action, args=(request,), daemon=True).start()
            return
        if action in {"bridge_print_set", "bridge_cloud_set", "bridge_register", "bridge_delete"}:
            enabled, confirm = request.get("enabled"), request.get("confirm")
            if action == "bridge_delete" and confirm is not True:
                raise ValueError("Confirm deletion of the Creality Cloud registration.")
            if action.endswith("_set") and type(enabled) is not bool:
                raise ValueError("Invalid Bridge setting")
            with self.lock:
                bridge = self.software_controls["bridge"]
                if bridge["pending"] or not all(bridge.get(k) for k in ("available", "running", "enabled")):
                    return
                self.software_control_generation["bridge"] += 1
                registration = dict(bridge.get("registration", {}), error="",
                                    pending=action in ("bridge_register", "bridge_delete"))
                self.software_controls["bridge"] = dict(bridge, pending=True, error="",
                                                        registration=registration)
                self.notify_state()
            threading.Thread(target=self.change_bridge_controls,
                             args=(action, enabled, confirm), daemon=True).start()
            return
        if action in {"bridge_set", "webui_set", "ssh_set", "print_watch_set"}:
            kind = (request.get("feature") if action == "print_watch_set" else
                    {"bridge_set": "bridge", "webui_set": "webui", "ssh_set": "ssh"}[action])
            if action == "print_watch_set" and kind not in PRINT_WATCH_FEATURES:
                raise ValueError("Unsupported Print Watch feature")
            value = request.get("id") if kind == "webui" else request.get("enabled")
            if kind in ("bridge", "ssh", *PRINT_WATCH_FEATURES) and type(value) is not bool:
                raise ValueError("Invalid SSH setting" if kind == "ssh"
                                 else "Invalid Creality Bridge setting")
            if kind == "webui" and value not in ("fluidd", "mainsail"):
                raise ValueError("Choose Fluidd or Mainsail.")
            with self.lock:
                if self.software_controls[kind]["pending"]:
                    return
                if kind in PRINT_WATCH_FEATURES and not self.software_controls[kind]["available"]:
                    return
                self.software_control_generation[kind] += 1
                previous_id = self.software_controls[kind].get("id", "")
                pending_state = dict(self.software_controls[kind], pending=True, error="")
                if kind == "webui":
                    pending_state["id"] = value
                self.software_controls[kind] = pending_state
                self.notify_state()
            threading.Thread(target=self.change_software_control,
                             args=(kind, value, previous_id), daemon=True).start()
            return
        if action == "first_run_features_refresh":
            with self.lock:
                if not self.first_run_required or self.features_loading:
                    return
                self.features_loading = set(self.software_controls)
                self.notify_state()
            threading.Thread(target=self.load_first_run_features, daemon=True).start()
            return
        if action == "view":
            page = str(request.get("page", ""))[:48]
            with self.lock:
                previous_subscription = self.display_demand()
                previous_page = self.visible_page
                self.visible_page = page
                if page != previous_page:
                    self.notify_state()
                self.refresh_display_subscription(previous_subscription)
            if page == "timezone" and page != previous_page:
                threading.Thread(target=self.refresh_timezone, daemon=True).start()
            if page == "installed":
                threading.Thread(target=self.refresh_inventory, daemon=True).start()
            if page != previous_page and (page == "system" or
                                           (page == "restart" and previous_page != "system")):
                self.start_boot_request()
            if page in {"hardware", "cartographer", "first_run"}:
                threading.Thread(target=self.refresh_hardware_screen, daemon=True).start()
            if page in NETWORK_PAGES:
                threading.Thread(target=self.refresh_network, daemon=True).start()
            software_page_controls = {
                "software": ("bridge", "webui", "ssh"),
                "creality_bridge": ("bridge",),
                "print_watch": PRINT_WATCH_FEATURES,
            }
            if page in software_page_controls:
                threading.Thread(target=self.refresh_software_controls,
                                 args=(software_page_controls[page],), daemon=True).start()
            if page == "files":
                self.request_file_thumbnails(*self.file_window)
            elif page == "recordings":
                self.request_file_thumbnails(*self.recording_window, recording=True)
            return
        if action == "file_window":
            first, count = request.get("first", 0), request.get("count", 7)
            if type(first) is not int or type(count) is not int or first < 0 or not 1 <= count <= 16:
                raise ValueError("Invalid file window")
            self.request_file_thumbnails(first, count, recording=self.visible_page == "recordings")
            return
        if action in ("files", "recordings"):
            self.request_browser_refresh(action, request.get("automatic") is True)
            return
        if action == "activity":
            self.wake_screen()
            return
        if action == "ack":
            with self.lock:
                self.messages.acknowledge(request.get("id"))
                self.changed()
            return
        if action == "gcode_prompt_button":
            with self.lock:
                prompt = self.gcode_prompts.current
                index = request.get("index")
                if (not prompt or request.get("id") != prompt["id"] or
                        type(index) is not int or not 0 <= index < len(prompt["buttons"])):
                    raise ValueError("G-code prompt is no longer available")
                if prompt.get("busy"):
                    return
                script = prompt["buttons"][index]["script"]
                if not self.connected or self.status.get("webhooks", {}).get("state") != "ready":
                    raise ValueError("Printer is unavailable")
                # External attendance is a user confirmation. Klipper checks
                # the current sensor when continuing, not the cached box status.
                if (prompt.get("filament") and script in ("RESUME", "M24")
                        and prompt["filament"]["kind"] not in ("insert", "change", "pull")
                        and not prompt["filament"]["ready"]):
                    raise ValueError(prompt["detail"])
                if (prompt.get("filament") and script in ("RESUME", "M24")
                        and action_policy.service_pending(self.operations.values())):
                    raise action_policy.ActionBusy("Wait for the filament service action to finish")
                retry_homing = script == "RETRY_BED_INSPECTION"
                token = None
                if retry_homing:
                    # Klipper clears the prompt before its G28 finishes. Hold
                    # the normal homing resources until Moonraker returns.
                    blocked = action_policy.reason(
                        {"action": "home"}, self.status, self.connected,
                        self.operations.values(), bed_inspection_retry=True)
                    if blocked:
                        raise action_policy.ActionBusy(blocked)
                    spec = action_policy.ACTIONS["home"]
                    self.operation_id += 1
                    token = self.operation_id
                    self.operations[token] = {
                        "id": token, "action": "home", "label": spec.label,
                        "resources": sorted(spec.resources), "interrupt": spec.interrupt,
                        "started": time.time(),
                        "restart_epoch": self.bed_retry_restart_epoch,
                    }
                prompt["busy"] = True
                prompt.pop("error", None)
                self.changed()
            try:
                threading.Thread(target=self.run_gcode_prompt_button,
                                 args=(prompt["id"], script, token), daemon=True).start()
            except Exception:
                with self.lock:
                    if token is not None:
                        self.operations.pop(token, None)
                    prompt["busy"] = False
                    self.changed()
                raise
            return
        if action == "ack_errors":
            with self.lock:
                self.messages.acknowledge_errors()
                self.changed()
            return
        if action == "screw_wizard":
            raise ValueError("Experimental screw adjustment has not been ported to the Unlocked probe API")
            if not self.bed_screws.snapshot()["enabled"]:
                raise ValueError("Bed screw adjustment was excluded from this build")
            self.refresh_cartographer()
        spec = action_policy.describe(request)
        if action in action_policy.HARDWARE_ACTIONS and action != "hardware_apply":
            with self.lock:
                unavailable = not getattr(self, action + "_state").get("available")
            if unavailable:
                self.refresh_hardware(action)
        with self.lock:
            prompt = self.gcode_prompts.current or {}
            if (prompt.get("filament") and prompt.get("busy")
                    and (action_policy.service_control(request) or action == "slot_save")):
                raise action_policy.ActionBusy("Wait for the filament prompt action to finish")
            blocked = action_policy.reason(
                request, self.status, self.connected, self.operations.values(),
                starting_file=self.platform.get("starting_file", "")
            )
            if action in action_policy.HARDWARE_ACTIONS and action != "hardware_apply" and not getattr(self, action + "_state").get("available"):
                blocked = "Compatible hardware override is unavailable"
            if blocked:
                if action in action_policy.HARDWARE_ACTIONS or action in (
                    "first_run_calibrate", "first_run_features", "first_run_restart", "system_reboot", "file"
                ):
                    # The renderer already shows pending progress after send.
                    # A rejected request never gets a worker/completion, so
                    # acknowledge it here instead of leaving that screen waiting.
                    self.operation_id += 1
                    self.result = {
                        "id": self.operation_id, "action": action,
                        "success": False, "rejected": True, "error": blocked,
                    }
                    if action == "file":
                        self.result["preview_id"] = request.get("preview_id")
                    self.results.append(self.result)
                    if action in action_policy.HARDWARE_ACTIONS and action != "hardware_apply":
                        state_name = action + "_state"
                        setattr(self, state_name, dict(getattr(self, state_name), error=blocked))
                    if action == "system_reboot":
                        self.event("Reboot unavailable", blocked, modal=True)
                    self.changed()
                raise action_policy.ActionBusy(blocked)
            if action_policy.service_control(request) or action == "slot_save":
                # Preserve the admitted intent across fresh status. A yielded
                # attendance must never turn into an ordinary move or metadata edit.
                request = dict(request, _service_context=action_policy.service_context(self.status))
            if action == "file":
                request = self.begin_preview(request)
            if action in ("temperature", "fan"):
                channel = (
                    request.get("heater")
                    if action == "temperature"
                    else request.get("fan")
                )
                if action == "temperature":
                    limits = model.heater_limits(self.settings, channel)
                    if not limits or not limits.contains(
                        float(request.get("value", float("nan")))
                    ):
                        raise ValueError("Temperature is outside configured limits")
                if action == "fan":
                    value = float(request.get("value", float("nan")))
                    if not math.isfinite(value) or not 0 <= value <= 100:
                        raise ValueError("Invalid fan speed")
                self.requested_values[(action, channel)] = (
                    float(request["value"]),
                    time.monotonic() + 8,
                )
            if action == "fan" and any(
                op.get("action") == "fan" and op.get("fan") == request["fan"]
                for op in self.operations.values()
            ):
                self.pending_fans[request["fan"]] = dict(request)
                self.changed()
                return
            if action == "temperature":
                if any(
                    op.get("action") == "temperature"
                    and op.get("heater") == request["heater"]
                    for op in self.operations.values()
                ):
                    self.pending_temperatures[request["heater"]] = dict(request)
                    self.changed()
                    return
            if action == "screw_wizard":
                managed=bool(self.cartographer_state.get("available"))
                detected=bool(managed and self.cartographer_state.get("enabled"))
                try:
                    if managed and self.cartographer_state.get("restart_pending"):
                        raise ValueError("Cartographer still needs a successful restart. Finish its setup in Settings, then reopen the wizard.")
                    if "managed_cartographer" in request and request["managed_cartographer"] is not managed:
                        raise ValueError("Cartographer setup changed. Reopen the wizard to review the sensor settings.")
                    if managed:
                        if "use_cartographer" in request and request["use_cartographer"] is not detected:
                            raise ValueError("Cartographer availability changed. Check its setting and reopen the wizard.")
                        request=dict(request,use_cartographer=detected)
                    else:
                        request=dict(request,use_cartographer=request.get("use_cartographer") is True and request.get("mesh_only_confirmed") is True)
                    request=dict(request,mesh_only_confirmed=request["use_cartographer"],managed_cartographer=managed)
                    self.bed_screws.validate_start(request,self.settings)
                except (ValueError,TypeError) as error:
                    self.bed_screws.reject_start(request.get("session_id"),str(error))
                    return
                self.bed_screws.claim(request.get("session_id"))
            self.operation_id += 1
            token = self.operation_id
            self.operations[token] = {
                "id": token,
                "action": action,
                "slot": (self.status.get("k2_cfs", {}).get("active_slot") or "E")
                if action == "unload"
                else request.get("slot", ""),
                "heater": request.get("heater", ""),
                "fan": request.get("fan", ""),
                "kind": request.get("kind", ""),
                "ssid": request.get("ssid", ""),
                "label": spec.label,
                "resources": sorted(spec.resources),
                "interrupt": spec.interrupt,
                "started": time.time(),
            }
            self.changed()
        try:
            threading.Thread(
                target=self.run_operation, args=(dict(request), token), daemon=True
            ).start()
        except Exception:
            with self.lock:
                self.operations.pop(token, None)
                if action == "screw_wizard":
                    self.bed_screws.claimed = False
                    self.bed_screws.publish(active=False)
                if action == "file":
                    self.finish_preview(request)
                if action in ("temperature", "fan"):
                    self.requested_values.pop(
                        (
                            action,
                            request.get("heater")
                            if action == "temperature"
                            else request.get("fan"),
                        ),
                        None,
                    )
                self.changed()
            raise

    @property
    def operation(self):
        # Prefer the machine's progress over an unrelated quick settings write.
        with self.lock:
            values = sorted(
                self.operations.values(),
                key=lambda op: ("motion" not in op["resources"], op["id"]),
            )
            return values[0] if values else None

    def preload_files(self):
        if (
            self.connected
            and not self.files_preloaded
            and not self.files_refreshing
            and time.monotonic() >= self.files_preload_retry_at
        ):
            self.files_preload_retry_at = time.monotonic() + 30
            self.submit({"action": "files", "source": "gcodes", "automatic": True})

    def request_browser_refresh(self, action, automatic=False):
        # Coalesce background reads and keep cached rows visible.
        with self.lock:
            if action == "recordings":
                if self.recordings_refresh["busy"]:
                    return
                self.recordings_refresh = {"busy": True, "error": ""}
                self.recordings_changed = False
            else:
                if self.files_refreshing:
                    return
                if (
                    not self.files_need_refresh
                    and automatic
                    and self.files_refreshed_at is not None
                    and (self.stream_connected or time.monotonic() - self.files_refreshed_at < 15)
                ):
                    return
                self.files_refreshing = True
                self.files_error = ""
            self.changed()
        try:
            threading.Thread(target=self.refresh_files, args=(action,), daemon=True).start()
        except Exception as error:
            self.finish_browser_refresh(action, str(error))
            raise

    def refresh_files(self, action="files"):
        error = ""
        try:
            self.execute({"action": action, "source": "gcodes"})
            if action == "files":
                with self.lock:
                    self.files_ready = True
                    self.files_preloaded = not self.files_need_refresh
                    self.files_refreshed_at = time.monotonic()
        except Exception as failure:
            error = str(failure)
        finally:
            self.finish_browser_refresh(action, error)

    def finish_browser_refresh(self, action, error):
        with self.lock:
            # A fast refresh can finish before the busy snapshot reaches the screen.
            self.browser_refresh_revision[action] += 1
            retry = False
            if action == "recordings":
                self.recordings_refresh = {"busy": False, "error": error}
                retry = self.recordings_changed and self.visible_page == "recordings"
            else:
                self.files_refreshing = False
                if error:
                    self.files_error = error
            self.changed()
        if retry:
            self.request_browser_refresh(action)

    @staticmethod
    def operation_label(action):
        return action_policy.ACTIONS[action].label

    def run_operation(self, request, token):
        action = request.get("action")
        spec = action_policy.describe(request)
        # These results have their own dialogs; keep failures in history only.
        wizard_result = action in (
            "first_run_restart", "first_run_finish", "first_run_calibrate",
        ) or (action in ("wifi_join", "wifi_scan") and self.visible_page == "first_run")
        success, failure = False, ""
        try:
            self.execute(request, operation_token=token)
            success = True
            if spec.report_completion:
                title = {
                    "delete_file": "File deleted",
                    "delete_recording": "Recording deleted",
                }.get(action, spec.label + " complete")
                self.event(
                    title,
                    request.get("path", "")
                    if action in ("delete_file", "delete_recording")
                    else "",
                )
        except Exception as error:
            failure = str(error)
            # The command response can arrive before the Print Watch status.
            # Keep the failed result, but let the retry screen own this stop.
            if action == "home" and failure == "Bed debris detected; clear the bed and retry homing":
                return
            uncertain_start = isinstance(error, PrintStartUnconfirmed)
            printer_fault = (not uncertain_start and action in action_policy.PRINTER_ERROR_ACTIONS
                             and action != "screw_wizard")
            self.event(
                "Wi-Fi connection failed"
                if action == "wifi_join"
                else "Reboot failed"
                if action == "system_reboot"
                else "Calibration completion unconfirmed"
                if isinstance(error, first_run.CalibrationCompletionUnknown)
                else "Print start not confirmed"
                if uncertain_start
                else spec.label + " failed",
                failure,
                fault=printer_fault,
                modal=not printer_fault and action != "screw_wizard",
                history_only=action in ("hardware_apply", "first_run_features") or wizard_result,
                silent=action in ("load", "unload", "extrude"),
            )
        finally:
            with self.lock:
                result = {
                    "id": token,
                    "action": action,
                    "success": success,
                    "error": failure,
                    "slot": request.get("slot", ""),
                    "path": request.get("path", ""),
                }
                if action == "screw_wizard" and self.bed_screws.claimed:
                    self.bed_screws.claimed = False
                    self.bed_screws.publish(15,active=False,message=failure or "Bed adjustment ended")
                self.result = result
                self.results.append(result)
                self.operations.pop(token, None)
                self.changed()
                if action == "file":
                    self.finish_preview(request)
                channel = (
                    request.get("heater")
                    if action == "temperature"
                    else request.get("fan")
                )
                if not success and action in ("temperature", "fan"):
                    current = self.requested_values.get((action, channel))
                    if current and current[0] == float(request["value"]):
                        self.requested_values.pop((action, channel), None)
                pending = (
                    self.pending_temperatures.pop(request.get("heater"), None)
                    if action == "temperature"
                    else self.pending_fans.pop(request.get("fan"), None)
                    if action == "fan"
                    else None
                )
                if pending is not None:
                    # Re-admit under the same RLock: a newer setter must not
                    # overtake this queued target. All interlocks are rechecked.
                    try:
                        self.submit(pending)
                    except (ValueError, action_policy.ActionBusy):
                        pass  # A newly active interlock wins over a queued target.

    def presentation_revision(self, key):
        if key == "availability":
            # Print duration and position change often, but do not change the
            # control policy. Retain only its small, explicit input projection.
            return (self.local_revision, action_policy.availability_inputs(
                self.status, self.connected, self.operations.values()))
        objects = () if key.startswith("heater:") else PRESENTATION_OBJECTS.get(key)
        if objects is None:
            return None  # Unregistered sections retain mutation-safe comparisons.
        native_prefs = (
            tuple(self.integration.cfs_preferences(self.status).items())
            if key == "prefs" else ()
        )
        return (self.local_revision, self.connected,
                tuple(self.object_revisions.get(name, 0) for name in objects), native_prefs)

    def cached_presentation(self, key, inputs, build):
        """Live publication uses owner revisions; direct snapshots remain safe."""
        cached = self.presentation_cache.get(key)
        revision = self.presentation_revision(key) if self.use_input_revisions else None
        if revision is not None:
            if cached is None or cached[2] != revision:
                cached = (None, build(), revision)
                self.presentation_cache[key] = cached
        elif cached is None or cached[2] is not None or not same_value(cached[0], inputs):
            cached = (deepcopy(inputs), build(), None)
            self.presentation_cache[key] = cached
        return cached[1]

    def control_availability(self, status):
        # Keep these dependencies beside the policy they describe.
        inputs = action_policy.availability_inputs(
            status, self.connected, self.operations.values()
        ) + (self.platform.get("starting_file", ""),)
        return self.cached_presentation(
            "availability", inputs,
            lambda: self.integration.availability(action_policy.availability(
                status, self.connected, self.operations.values(),
                starting_file=self.platform.get("starting_file", ""))),
        )

    def presentation_heaters(self, settings, status):
        heaters = []
        for key, label, icon in model.available_heaters(settings, status):
            limits = self.cached_presentation(
                "heater:" + key,
                (settings.get(key if key != "chamber" else "heater_generic chamber_heater"),
                 settings.get("hark_chamber") if key == "chamber" else None),
                lambda: model.heater_limits(settings, key),
            )
            now = status.get(key, {}) if key != "chamber" else status.get("temperature_sensor chamber_temperature", {})
            target = status.get(key, {}).get("target", 0) if key != "chamber" else status.get("hark_chamber", {}).get("requested", 0)
            heaters.append({"key": key, "label": label, "current": now.get("temperature"),
                            "target": target, "limits": vars(limits) if limits else None})
        return heaters

    def snapshot(self):
        with self.lock:
            # Unchanged objects retain identity; optimistic values below get
            # their own presentation copies and never rewrite live status.
            status = dict(self.status)
            settings = self.settings
            for (action, channel), (value, expiry) in list(
                self.requested_values.items()
            ):
                if time.monotonic() >= expiry:
                    self.requested_values.pop((action, channel), None)
                    continue
                if action == "temperature":
                    obj, field, desired = (
                        ("hark_chamber", "requested", value)
                        if channel == "chamber"
                        else (channel, "target", value)
                    )
                else:
                    obj = {
                        "part": "fan",
                        "side": "fan_generic auxiliary_fan",
                        "exhaust": "fan_generic exhaust_fan",
                    }[channel]
                    field, desired = "speed", value / 100
                in_flight = any(
                    op.get("action") == action
                    and op.get("heater" if action == "temperature" else "fan")
                    == channel
                    for op in self.operations.values()
                )
                if (
                    abs(float(status.get(obj, {}).get(field, -999)) - desired) < 0.001
                    and not in_flight
                ):
                    self.requested_values.pop((action, channel), None)
                else:
                    presented = dict(status.get(obj, {}))
                    presented[field] = desired
                    status[obj] = presented
            records = model.records(status)
            slots = self.cached_presentation(
                "slots", records,
                # Side RFID can populate the external profile before filament is loaded.
                lambda: [dict(rec if key == "E" or rec.get("loaded") or rec.get("rfid_reading") else {"loaded": False},
                              slot=key, label=model.slot_label(key))
                         for key, rec in records.items()],
            )
            heater_inputs = (
                settings.get("extruder"), settings.get("heater_bed"),
                settings.get("heater_generic chamber_heater"), settings.get("hark_chamber"),
                [status.get(key) for key in ("extruder", "heater_bed", "hark_chamber", "temperature_sensor chamber_temperature")],
            )
            heaters = self.cached_presentation(
                "heaters", heater_inputs, lambda: self.presentation_heaters(settings, status),
            )
            name = self.config.get("brand", "model", fallback="") or self.config.get(
                "brand", "name", fallback="Printer"
            )
            axis = self.cached_presentation(
                "axes", ([settings.get("stepper_" + a) for a in "xyz"],
                         status.get("gcode_move", {}).get("position"),
                         status.get("gcode_move", {}).get("gcode_position")),
                lambda: {a: vars(limit) if (limit := model.axis_limits(settings, status, a)) else None
                         for a in "xyz"},
            )
            error = "" if self.connected else "Waiting for Moonraker"
            if self.connected and status.get("webhooks", {}).get("state") in (
                "error",
                "shutdown",
            ):
                error = (
                    status.get("webhooks", {}).get("state_message") or "Printer stopped"
                )
            restarting = self.klipper_restart_deadline is not None
            return {
                "klipper_restarting": restarting,
                "cartographer": self.cartographer_state,
                "cartographer_device_connected": cartographer_toggle.device_connected(),
                "dxc2": self.dxc2_state,
                "micro_swiss": self.micro_swiss_state,
                "hardware_stage": self.hardware_stage,
                "first_run": dict(self.first_run_state, features_loading=bool(self.features_loading)),
                "session": self.session,
                "printer_generation": self.printer_generation,
                "printer_startup_timeout_ms": int(self.timeouts.startup * 1000),
                "sequence": self.sequence,
                "connected": self.connected,
                "print_stage": " ".join(model.printer_activity(status).splitlines()),
                "stream": self.stream_connected,
                "status": status,
                "settings": settings,
                "slots": slots,
                "heaters": heaters,
                "axes": axis,
                "motion": model.motion_state(status, use_live=self.stream_connected)
                if self.visible_page == "move" else {},
                "materials": self.materials,
                "resources": self.resources.descriptor,
                "prefs": self.cached_presentation(
                    "prefs", (self.prefs, self.settings.get("idle_timeout"),
                              status.get("idle_timeout"),
                              self.integration.cfs_preferences(status),
                              self.config.get("screen", "sleep_after", fallback="600")), self.current_preferences),
                "events": self.events,
                "notices": self.notices,
                "gcode_prompt": (
                    dict(self.gcode_prompts.current, service_busy=True)
                    if (self.gcode_prompts.current or {}).get("filament")
                    and action_policy.service_pending(self.operations.values())
                    else self.gcode_prompts.current
                ),
                "messages": self.messages.model(status, self.connected, restarting=restarting),
                "operation": dict(self.operation) if self.operation else None,
                "operations": [dict(op) for op in self.operations.values()],
                "filament_activity": self.cached_presentation(
                    "filament_activity", (status.get("k2_cfs", {}).get("filament_activity"),
                                          status.get("k2_cfs", {}).get("active_slot"),
                                          status.get("hark_cfs_slots"), list(self.operations.values())),
                    lambda: model.filament_activity(status, self.operations.values())),
                "results": list(self.results),
                "availability": self.control_availability(status),
                "bed_screws": self.bed_screws.snapshot(),
                "result": self.result,
                "platform": self.platform,
                **({
                    "software": self.software_summary,
                    "software_response": self.software_response,
                    "software_pending": self.software_pending,
                    "package_updating": self.package_updating,
                    "firmware_updating": self.firmware_updating,
                    "firmware_status_pending": self.firmware_status_pending,
                    "boot_firmware": dict(self.boot_firmware),
                    "software_controls": {name: dict(state, checking=True) if name in self.features_loading else dict(state)
                                          for name, state in self.software_controls.items()},
                }),
                "model": name,
                "cfs_units": self.cached_presentation(
                    "cfs_units", (bool(status.get("k2_cfs")), status.get("k2_cfs", {}).get("fitted"),
                                  status.get("hark_cfs_slots")),
                    lambda: len({slot[:-1] or "1" for slot in model.slots(status)}) if model.fitted(status) else 0),
                "error": error,
                "files": self.files,
                "files_ready": self.files_ready,
                "tune_limits": model.TUNE_LIMITS,
                "calibrate_before_print": (
                    type(status.get("virtual_sdcard", {}).get("calibrate")) is bool
                    and any(key.lower() == "gcode_macro _prepare_print_mesh" for key in settings)
                ),
                "files_refresh": {
                    "busy": self.files_refreshing,
                    "error": self.files_error,
                    "revision": self.browser_refresh_revision["files"],
                },
                "file": self.selected_file,
                "file_read": dict(self.file_read),
                "recordings_refresh": dict(
                    self.recordings_refresh, revision=self.browser_refresh_revision["recordings"]
                ),
                "metadata": self.metadata.get(self.selected_file, {}),
                "source": self.files_source,
                "wifi": self.cached_presentation(
                    "wifi", (self.platform.get("wifi", {}), self.wifi.networks, self.wifi.busy, self.wifi.message),
                    lambda: dict(self.platform.get("wifi", {}), networks=self.wifi.networks,
                                 busy=self.wifi.busy, message=self.wifi.message)),
                "refill": self.cached_presentation("refill", records, lambda: model.refill_groups(status)),
                "zones": storage.timezones(),
                "timezone_presets": storage.timezone_presets(),
            }

    def gcode(self, command):
        if command.strip() == "SAVE_CONFIG":
            return self.request_klipper_restart(self.integration.gcode, self.mr, command, self.settings)
        return self.integration.gcode(self.mr, command, self.settings)

    def tune_hotend(self, settings):
        hardware_overrides.tune_hotend(self.mr, settings, save_config=self.gcode)

    def run_gcode_prompt_button(self, prompt_id, script, token=None):
        success, failure = False, ""
        try:
            with self.lock:
                current = self.gcode_prompts.current or {}
                if script in ("RESUME", "M24") and current.get("id") != prompt_id:
                    return
                filament = current.get("filament") or {}
            if filament.get("kind") == "insert" and script in ("RESUME", "M24"):
                # The box snapshot can lag behind the actual switch.
                sensor = "filament_switch_sensor filament_sensor"
                live = self.mr.status_snapshot(objects={
                    sensor: ["filament_detected"], "box": ["filament_prompt"]
                })["status"]
                waiting = (live.get("box") or {}).get("filament_prompt") or {}
                with self.lock:
                    if ((self.gcode_prompts.current or {}).get("id") != prompt_id
                            or waiting.get("kind") != "insert"
                            or waiting.get("start") != filament["start"]):
                        return
                detected = (live.get(sensor) or {}).get("filament_detected")
                if detected is not True:
                    if detected is False:
                        raise ValueError("Filament not detected. Push it farther into the "
                                         "extruder and press Continue print again.")
                    raise ValueError("Filament sensor unavailable. Try again.")
            self.mr.run_gcode(script)
            success = True
        except Exception as error:
            failure = str(error)
            if token is not None and isinstance(error, (OSError, http.client.IncompleteRead)):
                # A lost response does not mean Klipper stopped homing. Keep a
                # persistent interlock unless a restart already superseded it.
                with self.lock:
                    operation = self.operations.get(token)
                    if (operation and operation["restart_epoch"] ==
                            self.bed_retry_restart_epoch):
                        self.mark_bed_retry_completion_unknown()
            with self.lock:
                prompt = self.gcode_prompts.current
                if prompt and prompt["id"] == prompt_id:
                    prompt["error"] = str(error)
        finally:
            with self.lock:
                if token is not None:
                    self.operations.pop(token, None)
                    result = {"id": token, "action": "bed_inspection_retry",
                              "success": success, "error": failure}
                    self.result = result
                    self.results.append(result)
                elif script == "CANCEL_BED_INSPECTION":
                    self.operation_id += 1
                    result = {"id": self.operation_id, "action": "bed_inspection_cancel",
                              "success": success, "error": failure}
                    self.result = result
                    self.results.append(result)
                prompt = self.gcode_prompts.current
                if prompt and prompt["id"] == prompt_id:
                    prompt["busy"] = False
                self.changed()

    def quick_gcode(self, command, object_name, field, expected):
        """Recheck a setter after a lost response before reporting failure."""
        try:
            return self.integration.gcode(
                self.mr, command, self.settings, timeout=self.timeouts.quick_setting
            )
        except OSError as error:
            deadline = time.monotonic() + self.timeouts.quick_setting
            while time.monotonic() < deadline:
                try:
                    remaining = deadline - time.monotonic()
                    snapshot = self.mr.status_snapshot(
                        objects={object_name: [field]},
                        timeout=max(0.001, min(self.timeouts.read, remaining)),
                    )["status"]
                    observed = self.integration.status(snapshot, {})
                    actual = observed.get(object_name, {}).get(field)
                    if isinstance(actual, (int, float)) and abs(actual - expected) < 0.01:
                        return
                except (OSError, RuntimeError, KeyError, TypeError):
                    pass
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
            raise RuntimeError("Setting was not confirmed; check current printer state") from error

    def action_command(self, action, **values):
        return self.integration.profile.command(action, **values)

    def action_request(self, name, body=None, **values):
        return self.integration.profile.request(self.mr, name, body, **values)

    @staticmethod
    def validate_object_selection(status, names):
        objects = status.get("exclude_object", {})
        definitions = objects.get("objects", [])
        known = {o.get("name") for o in definitions}
        excluded = set(objects.get("excluded_objects", []))
        if (not model.active(status) or not known or None in known or "" in known
                or not isinstance(names, list) or not names
                or not all(isinstance(n, str) and n for n in names)
                or not set(names) <= known - excluded):
            raise ValueError("Invalid or changed object selection")
        def finite_coordinates(coords, lengths):
            return (isinstance(coords, list) and len(coords) in lengths
                    and all(type(n) in (int, float) and math.isfinite(n) for n in coords))

        def defined_geometry(obj):
            polygon = obj.get("polygon")
            return (finite_coordinates(obj.get("center"), (2, 3))
                    or (isinstance(polygon, list) and len(polygon) >= 3
                        and all(finite_coordinates(point, (2,)) for point in polygon)))

        # START may auto-register name-only objects late in a print. A
        # geometry-backed, unique definition set is the positive evidence
        # used for final-object cancellation; uncertain lists retain skip.
        return (len(known) == len(definitions) and all(defined_geometry(o) for o in definitions)
                and known - excluded == set(names))

    def execute(self, r, *, operation_token=None):
        action = r.get("action")
        if action == "first_run_features":
            self.apply_first_run_features(r.get("changes"))
            return
        if action == "first_run_restart":
            with self.lock:
                self.save_setup(False)
                self.first_run_state = {"required": True, "stage": "idle",
                                        "step": 0, "failed": []}
                self.changed()
            return
        if action == "first_run_finish":
            with self.lock:
                self.save_setup(True)
                self.first_run_state = dict(self.first_run_state, required=False)
                self.changed()
            return
        if action == "first_run_calibrate":
            if r.get("confirm") is not True or not self.first_run_required:
                raise ValueError("Initial calibration is unavailable or not confirmed")
            first_run.run(self)
            return
        if action == "hardware_apply":
            self.apply_hardware(r)
            return
        if action == "cartographer":
            self.set_cartographer(r)
            return
        if action in ("dxc2", "micro_swiss"):
            self.set_hardware(action, r)
            return
        if action in ("restart", "firmware_restart"):
            if r.get("confirm") is not True:
                raise ValueError("Restart requires confirmation")
            if self.bed_screws.claimed:
                self.bed_screws.abort()
            self.request_klipper_restart(self.action_request, "printer." + action)
            return
        if action == "system_reboot":
            if r.get("confirm") is not True:
                raise ValueError("System reboot requires confirmation")
            self.system.reboot()
            return
        spec = action_policy.describe(r)
        local_actions = {
            "wifi_scan",
            "wifi_join",
            "timezone",
            "files",
            "file",
            "recordings",
            "delete_recording",
            "export_recording",
            "export",
            "usb_format",
            "usb_eject",
            "preference",
            "timelapse",
        }
        if action in local_actions and not spec.idle_only and not spec.requires_ready:
            status, settings = self.status, self.settings
        else:
            status, settings = self.fresh(
                spec.idle_only and action not in ("jog", "position", "extrude", "move_step")
            )
        if r.get("_service_context") and not action_policy.service_context(status):
            raise action_policy.ActionBusy("The filament service has ended")
        # Reuse the admission policy against fresh state before dispatch. The
        # worker already owns its reservation; compare only other operations.
        with self.lock:
            operations = tuple(op for token, op in self.operations.items()
                               if token != operation_token)
            blocked = action_policy.reason(r, status, self.connected, operations,
                                           starting_file=self.platform.get("starting_file", ""),
                                           require_motion_coordinates=True)
        if blocked:
            raise action_policy.ActionBusy(blocked)
        if action == "screw_wizard":
            name = self.config.get("brand", "model", fallback="")
            self.bed_screws.run(r, settings, name)
            if self.bed_screws.state["stage"] == 15:
                raise RuntimeError(self.bed_screws.state.get("message", "Bed adjustment stopped"))
            return
        if action == "home":
            axis = r.get("axis", "")
            if axis not in ("", "X", "Y", "Z", "XY"):
                raise ValueError("Unknown axis")
            if axis == "Z" and not set("xy") <= set(
                (status.get("toolhead", {}).get("homed_axes") or "")
            ):
                # Full homing lets the printer apply its Z-clearance/XY sequence.
                self.gcode(self.action_command("motion.home", axes=""))
            else:
                self.gcode(self.action_command("motion.home", axes=" " + " ".join(axis)))
        elif action in ("jog", "position"):
            axis = str(r["axis"]).lower()
            if (
                axis not in "xyz"
                or len(axis) != 1
                or not set("xy" if axis in "xy" else "z")
                <= set((status.get("toolhead", {}).get("homed_axes") or ""))
            ):
                raise ValueError("Home this axis first")
            value = float(r["value"])
            if action == "jog":
                if not math.isfinite(value) or abs(value) > 100:
                    raise ValueError("Invalid movement distance")
                value += status["gcode_move"]["gcode_position"]["xyz".index(axis)]
            limit = model.axis_limits(settings, status, axis)
            if not limit or not limit.contains(value):
                raise ValueError("Position is outside configured travel")
            speed = (
                min(float(settings.get("printer", {}).get("max_velocity", 50)), 50) * 60
            )
            if axis == "z":
                speed = min(
                    speed,
                    float(settings.get("printer", {}).get("max_z_velocity", 5)) * 60,
                )
            if action_policy.service_context(status):
                self.gcode(self.action_command("motion.paused_service_position",
                                               axis=axis.upper(), value=value, speed=speed / 60))
                return
            self.gcode(
                self.action_command("motion.position", axis=axis.upper(),
                                    value=value, speed=speed)
            )
        elif action == "extrude":
            value = float(r["value"])
            config = settings.get("extruder")
            if not config:
                raise ValueError("Extruder unavailable")
            maximum = min(float(config.get("max_extrude_only_distance", 50)), 100)
            if (
                not math.isfinite(maximum)
                or maximum <= 0
                or not math.isfinite(value)
                or value == 0
                or abs(value) > maximum
            ):
                raise ValueError("Extrusion distance is outside the configured limit")
            extruder = status.get("extruder", {})
            minimum = float(config.get("min_extrude_temp", 170))
            if (
                not math.isfinite(minimum)
                or not extruder.get("can_extrude")
                or extruder.get("temperature", 0) < minimum
            ):
                raise ValueError(
                    "Heat the nozzle to at least %g°C before moving filament" % minimum
                )
            if (status.get("k2_cfs", {}).get("change_pending")
                    and not action_policy.attendance_service(r, status)):
                raise RuntimeError("Wait for the filament change to finish")
            speed = min(float(config.get("max_extrude_only_velocity", 5)), 5)
            if not math.isfinite(speed) or speed <= 0:
                raise ValueError("Extrusion speed is unavailable")
            if action_policy.service_context(status):
                self.gcode(self.action_command("motion.paused_service_extrude",
                                               value=value, speed=speed))
                return
            self.gcode(
                self.action_command("motion.extrude", value=value, speed=speed * 60)
            )
        elif action == "motors":
            enable = r.get("enable")
            if not isinstance(enable, bool):
                raise ValueError("Specify whether to lock or unlock motors")
            if not enable:
                if r.get("confirm") is not True:
                    raise ValueError("Unlocking motors requires confirmation")
                self.gcode(self.action_command("motors.unlock"))
            else:
                commands = [
                    self.action_command("motors.lock_axis", stepper=name)
                    for name in settings
                    if re.fullmatch(r"stepper_[xyz]\d*", name)
                ]
                if not commands:
                    raise ValueError("Axis motors unavailable")
                self.gcode("\n".join(commands))
        elif action == "temperature":
            heater, value = r["heater"], float(r["value"])
            limit = model.heater_limits(settings, heater)
            if not limit or not limit.contains(value):
                raise ValueError("Temperature is outside configured limits")
            kind = {"extruder": "extruder", "heater_bed": "bed", "chamber": "chamber"}[heater]
            object_name, field = (("hark_chamber", "requested") if heater == "chamber"
                                  else (heater, "target"))
            self.quick_gcode(self.action_command("temperature." + kind, value=value),
                             object_name, field, value)
        elif action == "heaters_off":
            self.gcode(self.action_command("temperature.off"))
        elif action == "light":
            if "output_pin chamber_led" not in settings:
                raise ValueError("No controllable light configured")
            on = not bool(status.get("output_pin chamber_led", {}).get("value"))
            self.quick_gcode(self.action_command("light.set", enabled=int(on)),
                             "output_pin chamber_led", "value", int(on))
        elif action == "fan":
            names = {
                "part": "fan",
                "side": "fan_generic auxiliary_fan",
                "exhaust": "fan_generic exhaust_fan",
            }
            obj = names[r["fan"]]
            value = float(r["value"])
            if obj not in settings or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError("Fan control unavailable or invalid")
            self.quick_gcode(self.integration.fan(r["fan"], value), obj, "speed", value / 100)
        elif action in ("pause", "resume", "cancel"):
            state = status.get("print_stats", {}).get("state")
            if action == "cancel" and r.get("confirm") is not True:
                raise ValueError("Stopping requires confirmation")
            selected_start = (action == "cancel" and action_policy.starting_file_selected(
                status, self.platform.get("starting_file", "")))
            if (state not in ("printing", "paused") and not selected_start) or (
                action == "resume" and state != "paused"
            ):
                raise ValueError("No matching print operation")
            if action == "cancel":
                if "exclude_names" in r:
                    if (not r.get("filename") or r["filename"] != status.get("print_stats", {}).get("filename")
                            or not self.validate_object_selection(status, r["exclude_names"])):
                        raise ValueError("Objects or print changed; select and confirm again")
                self.action_request("print.cancel")
                with self.lock:
                    if selected_start:
                        self.platform.pop("starting_file", None)
                        self.changed()
            else:
                self.gcode(self.action_command("print." + action))
        elif action == "tune":
            if not model.active(status):
                raise ValueError("No print in progress")
            key, value = r["key"], float(r["value"])
            if key == "z_offset":
                current = status.get("gcode_move", {}).get("homing_origin", [0, 0, 0])[
                    2
                ]
                if not math.isfinite(value) or abs(value - current) > 0.100001:
                    raise ValueError(
                        "Z entry may change the current offset by at most 0.1 mm"
                    )
                self.gcode(self.action_command("print.z_offset", value=value))
            elif key == "z":
                if not math.isfinite(value) or abs(value) > 0.1:
                    raise ValueError("Invalid Z adjustment")
                self.gcode(self.action_command("print.z_adjust", value=value))
            else:
                if not math.isfinite(value) or not model.TUNE_LIMITS.get(key, {}).get(
                    "minimum", 1
                ) <= value <= model.TUNE_LIMITS.get(key, {}).get("maximum", 0):
                    raise ValueError("Invalid ratio")
                field = "speed_factor" if key == "speed" else "extrude_factor"
                self.quick_gcode(self.action_command("print." + key, value=value),
                                 "gcode_move", field, value / 100)
        elif action in ("load", "unload", "rfid_refresh"):
            self.filament_action(action, r, status)
        elif action == "slot_clear":
            slot = str(r.get("slot", ""))
            if r.get("confirm") is not True or (
                slot != "E" and slot not in model.slots(status)
            ):
                raise ValueError("Choose a known filament slot and confirm reset")
            self.integration.clear_slot(self.mr, status, slot)
        elif action == "slot_save":
            self.save_slot(r, status, settings)
        elif action == "mesh_profile":
            if r.get("confirm") is not True or "bed_mesh" not in settings:
                raise ValueError("Mesh profile change unavailable or not confirmed")
            operation = r.get("operation")
            name, new_name = r.get("name", ""), r.get("new_name", "")
            profiles = status.get("bed_mesh", {}).get("profiles", {})

            def valid_name(value):
                return (
                    isinstance(value, str)
                    and bool(re.fullmatch(r"[A-Za-z0-9_. -]{1,64}", value))
                    and value.strip() == value
                )

            if not valid_name(name) or (
                operation == "rename" and not valid_name(new_name)
            ):
                raise ValueError(
                    "Use 1–64 letters, numbers, spaces, dots, hyphens or underscores"
                )
            if operation not in ("load", "rename", "delete"):
                raise ValueError("Unknown mesh profile operation")
            if name not in profiles:
                raise ValueError("Mesh profile no longer exists")
            if operation == "load":
                command = self.action_command("mesh.load", name=json.dumps(name))
            elif operation == "delete":
                command = self.action_command("mesh.remove", name=json.dumps(name))
            else:
                target = new_name
                if target == "default":
                    raise ValueError(
                        "Choose a name other than the reserved default profile"
                    )
                if target in profiles:
                    raise ValueError("A mesh profile with that name already exists")
                mesh = status.get("bed_mesh", {})
                current = mesh.get("profile_name", "")
                if not current and any(mesh.get("probed_matrix") or []):
                    raise ValueError(
                        "Cannot rename another profile while the current mesh is unsaved"
                    )
                commands = []
                if current != name:
                    commands.append(self.action_command("mesh.load", name=json.dumps(name)))
                commands.extend(
                    [
                        self.action_command("mesh.save", name=json.dumps(target)),
                        self.action_command("mesh.load", name=json.dumps(target)),
                        self.action_command("mesh.remove", name=json.dumps(name)),
                    ]
                )
                if current != name:
                    commands.append(
                        self.action_command("mesh.load", name=json.dumps(current))
                        if current
                        else self.action_command("mesh.clear")
                    )
                command = "\n".join(commands)
            self.gcode(command)
        elif action == "calibrate":
            if r.get("confirm") is not True:
                raise ValueError("Calibration unavailable or not confirmed")
            command = self.integration.calibration(r["kind"], settings, self.config)
            if r["kind"] in {"tilt", "mesh", "shaper"} and not set("xyz") <= set(
                (status.get("toolhead", {}).get("homed_axes") or "")
            ):
                command = self.action_command("motion.home", axes="") + "\n" + command
            first_run.run_command(self, command)
        elif action == "save_config":
            if r.get("confirm") is not True:
                raise ValueError("Save requires confirmation")
            self.gcode(self.action_command("config.save"))
        elif action == "exclude":
            names = r.get("names", [])
            if r.get("confirm") is not True:
                raise ValueError("Object exclusion requires confirmation")
            if self.validate_object_selection(status, names):
                raise ValueError("Last object requires cancellation confirmation; select again")
            self.gcode(
                "\n".join(self.action_command("print.exclude", name=json.dumps(name))
                          for name in names)
            )
        elif action == "files":
            # Files always browses Moonraker's configured G-code storage.
            # Attaching/removing USB cannot silently switch this listing.
            with self.file_lock:
                with self.lock:
                    self.file_events = []
                files = sorted(self.mr.files(), key=lambda f: -f.get("modified", 0))
                with self.lock:
                    self.files_source = "gcodes"
                    self.files = files
                    self.files_need_refresh = False
                    for change in self.file_events:
                        self.apply_file_change(change)
                    self.file_events = []
                    files = self.files
                    self.file_generation += 1
                    self.prune_thumbnails(files, self.file_signatures, "file_thumbnails")
                    self.changed()
                if self.visible_page == "files":
                    self.request_file_thumbnails(*self.file_window)
        elif action in ("delete_file", "delete_recording"):
            if r.get("confirm") is not True:
                raise ValueError("Deletion requires confirmation")
            path = r.get("path")
            recording = action == "delete_recording"
            if (
                not recording
                and action_policy.print_owned(status)
                and path == status.get("print_stats", {}).get("filename")
            ):
                raise RuntimeError("Cannot delete the file being printed")
            extensions = (".mp4", ".mkv") if recording else (".gcode", ".gco", ".g")
            if (
                not isinstance(path, str)
                or not path
                or path.startswith("/")
                or any(part in ("", ".", "..") for part in path.split("/"))
                or any(ord(ch) < 32 for ch in path)
                or not path.lower().endswith(extensions)
            ):
                raise ValueError("Invalid filename")
            with self.file_lock:
                if recording and not any(
                    row.get("path") == path for row in storage.list_recordings(self.mr)
                ):
                    raise ValueError("Recording is no longer available")
                self.action_request(
                    "recordings.delete" if recording else "files.delete",
                    path=urllib.parse.quote(path, safe="/"),
                )
                if recording:
                    with self.lock:
                        self.set_recordings([
                            row for row in self.platform.get("recordings", [])
                            if row["path"] != path
                        ])
                    if self.visible_page == "recordings":
                        self.request_file_thumbnails(*self.recording_window, recording=True)
                else:
                    with self.lock:
                        self.files = [f for f in self.files if f.get("path") != path]
                        self.file_generation += 1
                        self.metadata.pop(path, None)
                        self.file_signatures.pop(path, None)
                        self.platform.get("file_thumbnails", {}).pop(path, None)
                        if self.selected_file == path:
                            self.selected_file = ""
                            self.platform.pop("file_thumbnail", None)
                        self.invalidate_thumbnail_files([path])
        elif action == "file":
            self.load_preview(r)
        elif action == "start":
            self.start_print(r, status, settings)
        elif action == "preference":
            self.preference(r, status, settings)
        elif action == "wifi_scan":
            self.wifi.scan()
        elif action == "wifi_join":
            password = r.get("password", "")
            ssid = r.get("ssid", "")
            done = threading.Event()
            outcome = []

            def joined(ok):
                outcome.append(ok)
                done.set()

            self.wifi.connect(ssid, password, joined)
            if not done.wait(45) or not outcome or not outcome[0]:
                raise RuntimeError(self.wifi.message or "Wi-Fi connection timed out")
            self.platform["wifi"] = self.wifi.status()
        elif action == "timezone":
            name = r["name"]
            if name not in storage.timezones():
                raise ValueError("Unknown time zone")
            with self.timezone_lock:
                zone = self.system.set_timezone(name)
                self.publish_timezone(zone)
                if zone == name:
                    self.setting_saved("Time zone", zone)
        elif action in ("usb_format", "usb_eject"):
            disk = self.system.usb_drive()
            if not disk:
                raise RuntimeError("USB drive not connected")
            if action == "usb_format":
                if r.get("confirm") is not True:
                    raise ValueError("Formatting requires confirmation")
                self.system.format_usb(disk["id"])
            else:
                self.system.eject_usb(disk["id"])
            updated = self.system.usb_drive()
            if action == "usb_eject" and updated and updated["id"] == disk["id"]:
                updated["mounted"] = False
                updated["ejected"] = True
            with self.lock:
                self.platform["usb"] = updated
                self.changed()
        elif action == "recordings":
            with self.file_lock:
                rows = storage.list_recordings(self.mr)
                with self.lock:
                    self.set_recordings(rows)
                if self.visible_page == "recordings":
                    self.request_file_thumbnails(*self.recording_window, recording=True)
        elif action in ("export", "export_recording"):
            self.export_to_usb(r)
        elif action == "timelapse":
            fields = {"enabled", "add_opening"}.intersection(r)
            if len(fields) != 1 or type(r[next(iter(fields))]) is not bool:
                raise ValueError("Expected one boolean time-lapse preference")
            key = fields.pop()
            value = r[key]
            self.request_timelapse(**{key: value})
            actual = self.system.timelapse()
            self.platform["timelapse"] = actual
            if actual.get(key) is not value:
                raise RuntimeError("Time-lapse setting was not confirmed")
            self.setting_saved("Time-lapse" if key == "enabled" else "K2 Unlocked opening", value)
        else:
            raise ValueError("Unknown touchscreen action")
        with self.lock:
            self.changed()

    def filament_action(self, action, r, status):
        return self.integration.filament(self.mr, action, r, status=status)

    def save_slot(self, r, status, settings):
        self.refresh_catalogue()
        slot = str(r["slot"])
        record = r["record"]
        if slot != "E" and slot not in model.slots(status):
            raise ValueError("Unknown slot")
        material = next(
            (m for m in self.materials
             if (m.get("id") == record["id"] if record.get("id")
                 else m["name"] == record.get("name"))),
            None,
        )
        if not material:
            raise ValueError("Unknown material")
        colour = str(record["color"]).lstrip("#")
        if not re.fullmatch("[0-9a-fA-F]{6}", colour):
            raise ValueError("Invalid colour")
        temperature = float(record["nozzle_temp"])
        limit = model.heater_limits(settings, "extruder", True)
        if not limit or not limit.contains(temperature):
            raise ValueError("Filament temperature outside configured limits")
        refill = {}
        revision = record.get("runout_profile_revision")
        topology = record.get("runout_profile_topology")
        if revision or topology or action_policy.runout_profile_save(r, status):
            if (not action_policy.runout_profile_save(r, status)
                    or not isinstance(revision, str) or not revision
                    or not isinstance(topology, str) or not topology):
                raise ValueError("Filament details changed. Reopen the slot before editing.")
            refill = {"refill": {"revision": revision, "topology": topology}}
        return self.integration.save_slot(
            self.mr, status, slot, material, colour, temperature,
            per_slot_temperature="target_temp" in (
                status.get("box_api", {}).get("capabilities", {}).get("profile_write", [])
            ),
            **refill,
        )

    def start_print(self, r, status, settings):
        path = str(r["path"])
        meta = self.metadata.get(path)
        if not meta:
            raise ValueError("Read this file before printing")
        filaments = meta.get("filaments") or [{"tool": 0}]
        mapping = {int(k): v for k, v in r.get("mapping", {}).items()}
        choices = dict(model.loaded_slots(status, external=True))
        cfs = status.get("k2_cfs", {})
        sensor = status.get("filament_switch_sensor filament_sensor", {}).get(
            "filament_detected"
        )
        manual = "filament_prompt" in (status.get("box") or {})
        if manual and not model.fitted(status):
            mapping = {f["tool"]: "E" for f in filaments}
        if manual:
            choices["E"] = model.records(status).get("E", {})
        elif not sensor or cfs.get("active_slot"):
            choices.pop("E", None)
        if not model.fitted(status):
            choices = {k: v for k, v in choices.items() if k == "E"}
        elif not cfs.get("online"):
            choices = {k: v for k, v in choices.items() if k == "E"}
        if (
            sensor
            and not cfs.get("active_slot")
            and not (manual and "E" in mapping.values())
            and any(slot != "E" for slot in mapping.values())
        ):
            raise RuntimeError(
                "Retract and remove the external filament before printing from CFS"
            )
        if any(mapping.get(f["tool"]) not in choices for f in filaments):
            raise ValueError("Map every file filament to a loaded known slot")
        for filament in filaments:
            if manual and mapping[filament["tool"]] == "E":
                continue
            record = choices[mapping[filament["tool"]]]
            if not model.material_matches(filament.get("type"), record.get("type")):
                raise ValueError(
                    "File filament %d requires %s; selected filament is %s"
                    % (
                        filament["tool"] + 1,
                        filament["type"],
                        record.get("type", "Unknown"),
                    )
                )
        if not manual and "E" in mapping.values() and len(filaments) > 1:
            raise ValueError(
                "External spool cannot switch file filaments automatically"
            )
        with self.lock:
            self.platform["starting_file"] = path
            self.platform["preview_file"] = path
            self.platform["estimated_time"] = meta.get("estimated_time", 0)
            self.platform["layer_count"] = meta.get("layer_count", 0)
            self.platform.pop("thumbnail", None)
            if self.selected_file == path and self.platform.get("file_thumbnail"):
                self.platform["thumbnail"] = self.platform["file_thumbnail"]
            self.platform["print_preview_busy"] = False
            self.changed()
        try:
            return self.integration.start_print(self.mr, path, mapping, status, bool(r.get("calibrate")))
        except Exception as error:
            if ambiguous_start_response(error):
                return self.reconcile_print_start(path, status, error)
            with self.lock:
                self.platform.pop("starting_file", None)
                self.changed()
            raise

    def reconcile_print_start(self, path, previous, cause):
        # A lost response is not a second start request. Read the printer's
        # native state while the existing start reservation remains active.
        deadline = time.monotonic() + min(self.timeouts.quick_setting, 10.)
        selected = False
        failure = ""
        while time.monotonic() < deadline:
            with self.lock:
                epoch = self.status_epoch
                baseline = max(self.status_times.values(), default=float("-inf"))
            observed = None
            try:
                remaining = max(.001, deadline - time.monotonic())
                snapshot = self.mr.status_snapshot(timeout=min(self.timeouts.read, remaining))
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get("status"), dict):
                    raise ValueError("Malformed printer status")
                with self.lock:
                    if self.merge_status(snapshot["status"], snapshot.get("eventtime"),
                                         full=True, epoch=epoch, clock_baseline=baseline):
                        observed = dict(self.status)
            except (OSError, RuntimeError, http.client.IncompleteRead, KeyError, TypeError, ValueError):
                pass  # A failed status read cannot establish a failed start.
            if observed is not None:
                stats = observed.get("print_stats") or {}
                state = stats.get("state")
                selected = action_policy.starting_file_selected(observed, path)
                prompt = (observed.get("box") or {}).get("filament_prompt") or {}
                sd = observed.get("virtual_sdcard") or {}
                if model.stopped(observed):
                    failure = ((observed.get("webhooks") or {}).get("state_message")
                               or "Printer stopped during print startup")
                elif (stats.get("filename") == path and state in ("error", "cancelled")
                      and (selected or stats.get("state") != (previous.get("print_stats") or {}).get("state"))):
                    failure = stats.get("message") or "Print startup stopped"
                elif selected and (prompt.get("start") is True or state in ("printing", "paused")
                                    or sd.get("is_active") is True):
                    return
                elif (not selected and stats.get("filename") and action_policy.print_owned(observed)):
                    failure = "The printer started or selected a different file"
                if failure:
                    break
            time.sleep(min(.25, max(0., deadline - time.monotonic())))
        # A selected file can still be in preflight; leave its existing start
        # reservation available for explicit cancellation. Otherwise do not
        # leave the UI busy without evidence of an owned file.
        if failure or not selected:
            with self.lock:
                self.platform.pop("starting_file", None)
                self.changed()
        if failure:
            raise RuntimeError(failure) from cause
        raise PrintStartUnconfirmed(
            "The printer has not confirmed startup. Check the printer before trying again."
        ) from cause

    def preference(self, r, status, settings):
        key, value = r["key"], r["value"]
        choices = {
            "brightness": (25, 50, 75, 100),
            "sleep_after": (0, 120, 300, 600),
            **TIMER_CHOICES,
        }
        if key in choices:
            if value not in choices[key]:
                raise ValueError("Invalid preference value")
            if key == "brightness":
                self.system.set_backlight(percent=value)
            elif key == "idle":
                self.gcode(self.action_command("printer.idle_timeout", value=value or 86400))
        elif key == "accent":
            if not re.fullmatch("#[0-9a-fA-F]{6}", str(value)):
                raise ValueError("Invalid accent")
        elif key in ("cfs_startup_read", "cfs_insertion_read", "cfs_auto_refill"):
            if not isinstance(value, bool):
                raise ValueError("Invalid switch value")
            self.integration.set_cfs_preference(self.mr, status, key, value)
            self.setting_saved(PREFERENCE_LABELS[key], value)
            return  # Klipper owns persistence and publishes the new value.
        else:
            raise ValueError("Unknown preference")
        self.prefs[key] = value
        self.save_preferences()
        detail = value
        if key == "brightness":
            detail = f"{value}%"
        elif key == "sleep_after":
            detail = f"{value // 60} min" if value else "never"
        elif key == "idle":
            detail = f"{(value or 86400) // 60} min"
        self.setting_saved(PREFERENCE_LABELS[key], detail)

    def prompt_for_spool(self, slot):
        if any(item.get("filament_slot") for item in self.notices):
            return
        label = "1" + slot if len(slot) == 1 else slot
        self.event("New filament in slot " + label, "Choose the material and colour.",
                   filament_slot=slot)

    def reset_spool_tracking(self):
        self.cfs_event_id = None
        self.cfs_presence = {}
        self.pending_spool = self.spool_deadline = None
        self.notices = [item for item in self.notices if not item.get("filament_slot")]

    def update_spool_prompt(self):
        """Only an observed empty-to-present edge can start a native prompt."""
        box = self.status.get("box") or {}
        cfs = self.status.get("k2_cfs") or {}
        records = (self.status.get("hark_cfs_slots") or {}).get("slots", {})
        presence = {key: record["present"] for key, record in records.items()
                    if key != "E" and isinstance(record.get("present"), bool)
                    and self.connected and cfs.get("online")}
        previous, self.cfs_presence = self.cfs_presence, presence

        auto_read = box.get("rfid_insert_reading_enabled")

        def needs_details(key):
            return (presence.get(key) and not records[key].get("rfid_identified")
                    and not (records[key].get("material") and records[key].get("color")))

        for item in self.notices:
            slot = item.get("filament_slot")
            if slot:
                if needs_details(slot):
                    if not auto_read or not records[slot].get("rfid_reading"):
                        return
                    # A delayed read supersedes an unanswered manual prompt.
                    self.pending_spool = slot
                self.messages.clear_filament_slot(slot)
        if not needs_details(self.pending_spool):
            self.spool_deadline = None
            self.pending_spool = next((key for key in presence
                                       if previous.get(key) is False and needs_details(key)), None)
            if self.pending_spool and auto_read:
                # Older hosts omit pending. Bound the wait for a read to
                # start, since a deferred insertion may never enter PRELOAD.
                self.spool_deadline = time.monotonic() + 15
        slot = self.pending_spool
        if not slot:
            return
        if auto_read:
            index = records[slot]["index"]
            state = next((unit.get("state") for unit in box.get("boxes") or []
                          if index in unit.get("slots", [])), box.get("state"))
            if state == "PRELOAD" or records[slot].get("rfid_reading"):
                if "rfid_pending" not in records[slot] and records[slot].get("rfid_reading"):
                    self.spool_deadline = None
                return
            if self.spool_deadline is not None and records[slot].get("rfid_pending", True):
                return
        if (cfs.get("filament_activity") or {}).get("slot") == slot:
            return
        self.pending_spool = self.spool_deadline = None
        self.prompt_for_spool(slot)

    def cfs_slot_notices(self):
        if "box" in self.status:
            self.update_spool_prompt()
            return
        history = self.status.get("k2_cfs", {}).get("slot_event_history", [])
        latest = max((e.get("id", 0) for e in history), default=0)
        if self.cfs_event_id is None or latest < self.cfs_event_id:
            self.cfs_event_id = (
                latest  # Initial/restarted driver: do not replay old prompts.
            )
            return
        for item in history:
            if item.get("id", 0) <= self.cfs_event_id:
                continue
            slot, kind = item.get("slot"), item.get("event")
            if slot not in model.slots(self.status):
                continue
            if kind in ("removed", "inserted"):
                self.messages.clear_filament_slot(slot)
            if kind == "inserted":
                self.prompt_for_spool(slot)
        self.cfs_event_id = latest

    def merge_status(
        self,
        delta,
        eventtime=None,
        full=False,
        epoch=None,
        new_epoch=False,
        clock_baseline=None,
    ):
        with self.lock:
            if epoch is not None and epoch != self.status_epoch:
                return False
            previous_subscription = self.display_demand()
            # A new subscription establishes an authoritative baseline. HTTP
            # fallback also detects a remote reboot by its reset monotonic clock.
            reset_clock = (
                full
                and not self.stream_connected
                and eventtime is not None
                and clock_baseline is not None
                and eventtime < clock_baseline
            )
            remote_reboot = (
                new_epoch
                and eventtime is not None
                and eventtime < max(self.status_times.values(), default=float("-inf"))
            )
            # A renewed subscription can report the same message again.
            previous_message = "" if remote_reboot or reset_clock else (
                model.printer_activity(self.status))
            was_soaking = bool(previous_message) and model.bed_soaking(self.status)
            changed_objects = set()
            if new_epoch or reset_clock:
                self.messages.reset_connection()
                changed_objects.update(self.status)
                self.status_epoch += 1
                self.status_times.clear()
                self.status.clear()
                if remote_reboot or reset_clock:
                    if self.klipper_restart_deadline is not None:
                        self.klipper_restart_seen = True
                    self.timer_preferences_pending = True
                    self.timer_restore_token = None
                    self.settings = {}
                    self.notify_state()
                self.settings_refresh_needed = True
                self.requested_values.clear()
                self.pending_temperatures.clear()
                self.pending_fans.clear()
                self.reset_spool_tracking()
            if eventtime is not None:
                delta = {name: values for name, values in delta.items()
                         if eventtime >= self.status_times.get(name, float('-inf'))}
            delta = self.integration.status(delta, self.status)
            state_changed = not self.connected or new_epoch or reset_clock
            initialized = bool(self.status)
            previous_webhooks = self.status.get("webhooks", {})
            previous_fault = (previous_webhooks.get("state_message", "")
                              if previous_webhooks.get("state") in ("error", "shutdown") else "")
            previous_file = self.status.get("print_stats", {}).get("filename", "")
            previous_state = self.status.get("print_stats", {}).get("state", "")
            previous_start_selected = action_policy.starting_file_selected(
                self.status, self.platform.get("starting_file", ""))
            for name, values in delta.items():
                if eventtime is not None:
                    if eventtime < self.status_times.get(name, float("-inf")):
                        continue
                    self.status_times[name] = eventtime
                if name == "hark_cfs_slots" and isinstance(values, dict):
                    values = {key: value for key, value in values.items()
                              if key not in ("library", "materials")}
                if isinstance(values, dict) and not full:
                    updated = dict(self.status.get(name, {}))
                    updated.update(values)
                    values = updated
                if name not in self.status or not same_value(self.status[name], values):
                    self.status[name] = values
                    changed_objects.add(name)
                    state_changed = True
            self.integration.observe(self.status)
            if "bed_inspection" in delta:
                state_changed |= self.messages.restore_bed_inspection(
                    self.status["bed_inspection"])
            if "box" in delta:
                filament = (self.status.get("box") or {}).get("filament_prompt")
                state_changed |= self.gcode_prompts.restore_filament(filament)
                if filament and filament.get("start"):
                    self.platform.pop("starting_file", None)
            if "print_watch" in delta:
                state_changed |= self.messages.restore_failed_print(
                    self.status["print_watch"])
            webhooks = self.status.get("webhooks", {})
            if "webhooks" in delta:
                state_changed |= self.observe_error_log_restart(
                    previous_webhooks, webhooks, new_epoch=new_epoch,
                    restarted=remote_reboot or reset_clock or (
                        new_epoch and self.klipper_restart_deadline is not None
                        and self.error_log_requested_cycle))
                restart_pending = self.klipper_restart_deadline is not None
                self.observe_klipper_restart(previous_webhooks, webhooks)
                state_changed |= restart_pending != (self.klipper_restart_deadline is not None)
            if webhooks.get("state") in ("shutdown", "error"):
                self.clear_calibration_completion_unknown()
                if previous_webhooks.get("state") != webhooks.get("state"):
                    self.bed_retry_restart_epoch += 1
                self.clear_bed_retry_completion_unknown()
            fault = webhooks.get("state_message", "")
            if (self.klipper_restart_deadline is None and fault and fault != previous_fault
                    and webhooks.get("state") in ("error", "shutdown")):
                self.event("Klipper error", fault, fault=True, history_only=True)
            self.connected = True
            self.last_status_at = time.monotonic()
            state_changed |= "connection_error" in self.platform
            self.platform.pop("connection_error", None)
            if self.status.get("webhooks", {}).get("state") != "ready":
                self.timer_preferences_pending = True
                self.timer_restore_token = None
                self.settings_refresh_needed = True
                self.requested_values.clear()
                self.pending_temperatures.clear()
                self.pending_fans.clear()
                self.reset_spool_tracking()
            elif "k2_cfs" in delta:
                self.cfs_slot_notices()
            if changed_objects.intersection(("display_status", "webhooks")):
                message = model.printer_activity(self.status)
                # Log the start of a bed soak, not each step of its countdown.
                counting_down = was_soaking and model.bed_soaking(self.status)
                if message and message != previous_message and not counting_down:
                    self.event(message, history_only=True)
            filename = self.status.get("print_stats", {}).get("filename", "")
            if filename != previous_file and filename != self.platform.get(
                "preview_file"
            ):
                self.platform.pop("thumbnail", None)
                self.platform.pop("estimated_time", None)
                self.platform.pop("layer_count", None)
                self.platform["print_preview_busy"] = bool(filename)
            state = self.status.get("print_stats", {}).get("state", "")
            if (
                state in ("printing", "paused")
                or (state in ("error", "cancelled") and state != previous_state)
                or self.status.get("webhooks", {}).get("state") != "ready"
                or (previous_start_selected and "virtual_sdcard" in delta
                    and "file_path" in (delta["virtual_sdcard"] or {})
                    and not action_policy.starting_file_selected(
                        self.status, self.platform.get("starting_file", "")))
            ):
                self.platform.pop("starting_file", None)
            if state == "printing" and previous_state not in ("printing", "paused"):
                self.print_file = ""
            if state_changed:
                self.changed(objects=changed_objects)
            self.refresh_display_subscription(previous_subscription)
        if model.active(self.status) or self.status.get("webhooks", {}).get(
            "state"
        ) in ("error", "shutdown"):
            self.wake_screen()
        return True

    def filelist_changed(self, change):
        item = change.get("item", {})
        source = change.get("source_item", {})
        roots = {item.get("root"), source.get("root")}
        if "timelapse" in roots:
            with self.lock:
                self.recordings_changed = True
                visible = self.visible_page == "recordings"
            if visible:
                self.request_browser_refresh("recordings")
        if "gcodes" not in roots:
            return
        with self.lock:
            if self.files_refreshing:
                self.file_events.append(deepcopy(change))
            self.apply_file_change(change)
        if self.visible_page == "files":
            self.request_file_thumbnails(*self.file_window)

    def apply_file_change(self, change):
        action, item = change.get("action"), change.get("item", {})
        source = change.get("source_item", {})
        if action not in ("create_file", "modify_file", "delete_file", "move_file"):
            self.files_need_refresh = True
            self.files_preloaded = False
            self.files_preload_retry_at = 0
            return
        removed = set()
        if action == "move_file" and source.get("root") == "gcodes":
            removed.add(source.get("path"))
        if item.get("root") == "gcodes":
            removed.add(item.get("path"))
        self.files = [f for f in self.files if f["path"] not in removed]
        for path in removed:
            self.file_signatures.pop(path, None)
            self.platform.get("file_thumbnails", {}).pop(path, None)
            self.metadata.pop(path, None)
        self.invalidate_thumbnail_files(removed)
        if item.get("root") == "gcodes" and action != "delete_file":
            if not all(key in item for key in ("path", "modified", "size")):
                self.files_need_refresh = True
                self.files_preloaded = False
            elif str(item["path"]).lower().endswith((".gcode", ".gco", ".g")):
                self.files.append({k: v for k, v in item.items() if k != "root"})
        self.files.sort(key=lambda f: -f.get("modified", 0))
        self.file_generation += 1
        self.changed()

    def observe_rfid_scan(self, status, *, baseline=False):
        """Only fresh live scan completions cue sound; never replay snapshots."""
        if baseline:
            self.rfid_scan = None
        record = status.get("external_rfid_reader")
        if not isinstance(record, dict):
            return
        previous = self.rfid_scan
        instance = record.get("applied_scan_id", previous[0] if previous else None)
        sequence = record.get("applied_scan_sequence")
        if not isinstance(instance, str) or not instance or type(sequence) is not int or sequence < 0:
            return
        if previous and previous[0] == instance and sequence <= previous[1]:
            return
        self.rfid_scan = instance, sequence
        if not baseline and previous and previous[0] == instance:
            threading.Thread(target=self.system.rfid_success_sound, daemon=True).start()

    def stream_message(self, message):
        if "error" in message:
            raise RuntimeError(
                "Moonraker subscription rejected: " + str(message["error"])
            )
        method = message.get("method")
        if method == "notify_filelist_changed":
            self.filelist_changed(message.get("params", [{}])[0])
        elif method == "notify_status_update":
            params = message["params"]
            self.observe_rfid_scan(params[0])
            self.merge_display_status(params[0], params[1] if len(params) > 1 else None)
            self.set_stream_connected(True)
        elif method == "notify_gcode_response":
            params = message.get("params") or []
            line = params[0] if params else ""
            with self.lock:
                prompt_response = self.messages.response_line(line, self.status)
                if prompt_response:
                    self.changed()
                    if self.gcode_prompts.current:
                        self.wake_screen()
            if prompt_response:
                return
            if isinstance(line, str) and line.startswith("!!"):
                self.event("Printer error", line[2:].strip(), fault=True)
        elif "result" in message and "status" in message["result"]:
            result = message["result"]
            self.observe_rfid_scan(result["status"], baseline=message.get("id") != 2)
            self.merge_display_status(
                result["status"], result.get("eventtime"), full=True,
                new_epoch=message.get("id") != 2
            )
            self.set_stream_connected(True)
        elif method in (
            "notify_klippy_shutdown",
            "notify_klippy_disconnected",
            "notify_klippy_ready",
        ):
            # A subscription from the previous Klipper instance must not stop
            # HTTP polling or retain the old instance's partial CFS schema.
            with self.lock:
                if self.klipper_restart_deadline is not None:
                    self.klipper_restart_seen |= method != "notify_klippy_shutdown"
                self.timer_preferences_pending = True
                self.timer_restore_token = None
                self.settings_refresh_needed = True
                if method == "notify_klippy_ready":
                    self.printer_generation += 1
                    self.observe_error_log_restart(
                        {}, {"state": "ready"}, new_epoch=True,
                        restarted=self.klipper_restart_deadline is not None
                                  and self.error_log_requested_cycle)
                elif method == "notify_klippy_shutdown":
                    self.error_log_restart_pending = True
                elif self.klipper_restart_deadline is not None:
                    self.error_log_requested_cycle = True
                if method in ("notify_klippy_shutdown", "notify_klippy_ready"):
                    self.clear_calibration_completion_unknown()
                    self.bed_retry_restart_epoch += 1
                    self.clear_bed_retry_completion_unknown()
                self.bed_screws.abort()
                self.stream_connected = False
                self.connected = False
                self.reset_spool_tracking()
                self.changed()
            self.rfid_scan = None
            raise EOFError("Klipper state changed; renew the subscription")

    def set_stream_connected(self, connected):
        with self.lock:
            if self.stream_connected != connected:
                self.stream_connected = connected
                self.notify_state()

    def subscription_objects(self):
        demand = self.display_demand()
        if demand in self.display_subscriptions:
            return self.display_subscriptions[demand]
        objects = {
            name: list(SLOT_FIELDS) if name == "hark_cfs_slots" else
                  list(LIVE_FIELDS[name]) if name in LIVE_FIELDS else None
            for name in OBJECTS
        }
        objects=self.integration.subscription(objects)
        motion, tuning = demand
        objects["toolhead"] = ["homed_axes"] + (["position"] if motion else [])
        move = (["position", "gcode_position"] if motion else []) + (list(TUNING_FIELDS) if tuning else [])
        if move:
            objects["gcode_move"] = move
        else:
            objects.pop("gcode_move", None)
        objects["print_stats"] = ["state", "filename", "message", "info", "print_duration"]
        objects["virtual_sdcard"] = ["progress", "calibrate", "is_active", "file_path"]
        if motion:
            objects["motion_report"] = ["live_position"]
        self.display_subscriptions[demand] = objects
        return objects

    def display_demand(self):
        return action_policy.display_telemetry(self.visible_page, self.status, self.connected)

    def display_status(self, status):
        """Ignore late frames for fields no longer displayed, before copying/comparing."""
        objects = self.subscription_objects()
        return {name: values if objects[name] is None else
                {key: value for key, value in values.items() if key in objects[name]}
                for name, values in status.items() if name in objects and isinstance(values, dict)
                and (objects[name] is None or any(key in values for key in objects[name]))}

    def merge_display_status(self, status, *args, **kwargs):
        # Page changes and incoming frames share the lock: a late old-page
        # sample cannot reintroduce fields that the new page just discarded.
        with self.lock:
            return self.merge_status(self.display_status(status), *args, **kwargs)

    def refresh_display_subscription(self, previous):
        """Drop stale page data; a renewed subscription supplies the fresh baseline."""
        if self.display_demand() == previous:
            return
        current = self.subscription_objects()
        old = {
            "toolhead": ["homed_axes"] + (["position"] if previous[0] else []),
            "gcode_move": (["position", "gcode_position"] if previous[0] else []) + (list(TUNING_FIELDS) if previous[1] else []),
            "motion_report": ["live_position"] if previous[0] else [],
        }
        for name in ("toolhead", "gcode_move", "motion_report"):
            if name not in self.status:
                continue
            fields = current.get(name, ())
            if fields is None:
                continue
            retained = {key: value for key, value in self.status[name].items() if key in fields}
            # Discard newly requested fields too: an earlier action's HTTP
            # snapshot is not the new page's authoritative subscription reply.
            old_fields = old.get(name, ())
            if old_fields is not None:
                retained = {key: value for key, value in retained.items() if key in old_fields}
            if retained:
                self.status[name] = retained
            else:
                self.status.pop(name, None)
        self.request_subscription_refresh()
        self.notify_state()

    def request_subscription_refresh(self):
        self.subscription_refresh.set()
        if self.subscription_wake is not None:
            self.subscription_wake.signal()

    def wait_for_klippy(self, ws):
        ws.send({"jsonrpc": "2.0", "id": 3, "method": "server.info"})
        while True:
            message = ws.receive()
            if message.get("id") == 3:
                if "error" in message:
                    raise RuntimeError("Moonraker server.info failed")
                info = message["result"]
                if info.get("klippy_connected") and info.get("klippy_state") == "ready":
                    return
            else:
                # Lifecycle notifications already invalidate the old generation
                # and reopen the stream, which rechecks the current state.
                self.stream_message(message)

    def stream(self):
        last_warning = 0.0
        while True:
            ws = None
            wake = None
            try:
                ws = WebSocket(self.mr.base, self.timeouts)
                self.wait_for_klippy(ws)
                wake = WakeChannel()
                with self.lock:
                    self.subscription_wake = wake
                    self.files_need_refresh = True
                    self.files_preloaded = False
                    self.files_preload_retry_at = 0
                self.subscription_refresh.clear()
                ws.send(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "printer.objects.subscribe",
                        "params": {"objects": self.subscription_objects()},
                    }
                )
                def renew():
                    if self.subscription_refresh.is_set():
                        with self.lock:
                            self.subscription_refresh.clear()
                            objects = self.subscription_objects()
                        ws.send({
                            "jsonrpc": "2.0", "id": 2,
                            "method": "printer.objects.subscribe",
                            "params": {"objects": objects},
                        })
                ws.wake, ws.on_wake = wake, renew
                while True:
                    renew()
                    self.stream_message(ws.receive())
            except Exception as error:
                self.rfid_scan = None
                with self.lock:
                    self.stream_connected = False
                    self.status.pop("motion_report", None)
                    self.notify_state()
                    restarting = self.klipper_restart_deadline is not None
                if not restarting and time.monotonic() - last_warning >= 30:
                    print("screen status stream: %s" % error, flush=True)
                    last_warning = time.monotonic()
                time.sleep(2)
            finally:
                with self.lock:
                    self.subscription_wake = None
                    if wake:
                        wake.close()
                if ws:
                    ws.close()

    def restore_timer_preferences(self):
        """Restore saved timers once per Klipper startup, after fresh config."""
        with self.lock:
            if (
                not self.timer_preferences_pending
                or self.timer_restore_token is not None
                or not self.connected
                or self.settings_refresh_needed
                or self.status.get("webhooks", {}).get("state") != "ready"
                or model.active(self.status)
                or self.operation
            ):
                return
            commands = []
            for key, choices in TIMER_CHOICES.items():
                value = self.prefs.get(key)
                # Settings files may be old or edited manually. Never turn an
                # invalid saved value into a printer command.
                if type(value) is not int or value not in choices:
                    continue
                if key == "idle" and "idle_timeout" in self.settings:
                    commands.append(self.action_command("printer.idle_timeout", value=value or 86400))
            if not commands:
                self.timer_preferences_pending = False
                return
            token = self.timer_restore_token = object()
        # Moonraker may queue this request for a long time. Keep status merges,
        # snapshots and action admission responsive while waiting for its reply.
        try:
            self.gcode("\n".join(commands))
        except Exception:
            with self.lock:
                if self.timer_restore_token is token:
                    self.timer_restore_token = None
            raise
        with self.lock:
            # Restart notifications invalidate the reservation. An old response
            # must not consume the new Klipper instance's pending restoration.
            if self.timer_restore_token is token:
                self.timer_restore_token = None
                self.timer_preferences_pending = False

    def current_preferences(self):
        prefs = dict(self.prefs)
        prefs.setdefault("accent", "#3d8bfd")
        prefs["sleep_after"] = int(
            prefs.get(
                "sleep_after", self.config.get("screen", "sleep_after", fallback="600")
            )
        )
        # Display live values. Saved timers are restored separately once Klipper
        # is ready and idle; ordinary stream reconnects do not replay commands.
        prefs["idle"] = int(
            self.status.get("idle_timeout", {}).get(
                "idle_timeout",
                self.settings.get("idle_timeout", {}).get("timeout", 1800),
            )
            or 86400
        )
        for key in ("cfs_auto_refill", "cfs_insertion_read", "cfs_startup_read"):
            prefs.pop(key, None)
        prefs.update(self.integration.cfs_preferences(self.status))
        return prefs

    def wake_screen(self):
        with self.lock:
            self.last_activity = time.monotonic()
            if not self.asleep:
                return
            self.asleep = False
            self.platform["asleep"] = False
            self.changed()
        threading.Thread(target=self.screen_power, args=(True,), daemon=True).start()

    def update_screen_idle(self):
        active = model.active(self.status)
        urgent = bool(self.notices) or self.status.get("webhooks", {}).get("state") in (
            "error",
            "shutdown",
        )
        if active or urgent or self.operation or self.package_updating or self.firmware_updating:
            self.wake_screen()
            return
        timeout = self.current_preferences()["sleep_after"]
        with self.lock:
            sleep = (
                timeout > 0
                and not self.asleep
                and time.monotonic() - self.last_activity > timeout
            )
            if sleep:
                self.asleep = True
                self.platform["asleep"] = True
                self.changed()
        if sleep:
            self.screen_power(False)

    def screen_power(self, on):
        # Serialize physical requests; a queued sleep must not override a wake.
        with self.power_lock:
            with self.lock:
                if not on and not self.asleep:
                    return
            try:
                if on:
                    self.system.set_backlight(percent=self.prefs.get("brightness", 100))
                else:
                    self.system.set_backlight(on=False)
            except RuntimeError as error:
                with self.lock:
                    # A failed sleep leaves a lit display usable. Keep touches
                    # blocked only if a prior power request did turn it off.
                    self.asleep = self.backlight_off
                    self.platform["asleep"] = self.backlight_off
                    if not on:
                        self.last_activity = time.monotonic()
                    self.changed()
                self.event("Display control unavailable", str(error), modal=not on)
            else:
                with self.lock:
                    self.backlight_off = not on
                    self.asleep = not on
                    self.platform["asleep"] = not on
                    self.changed()

    def prepare_icons(self):
        sizes = {
            "nozzle": (24, 24),
            "bed": (24, 24),
            "chamber": (24, 24),
            "lightbulb": (28, 28),
            "lightbulb-off": (28, 28),
            "home_fan": (30, 30),
            "pause": (24, 24),
            "play": (24, 24),
            "skip-object": (28, 28),
        }
        icons = {}
        for key, bounds in sizes.items():
            source = self.config.get("icons", key, fallback="")
            if not source:
                continue
            path = Path(source)
            if not path.is_absolute():
                path = self.config_path.parent / path
            try:
                icons[key] = storage.prepare_image(
                    path, self.cache_path, "icon-" + key, bounds
                )
            except (OSError, ValueError):
                pass
        self.platform["icons"] = icons

    def prepare_artwork(self):
        cfs = model.fitted(self.status)
        filename = "printer-with-cfs.png" if cfs else "printer-without-cfs.png"
        path = Path(__file__).resolve().parents[1] / "assets" / filename
        base = path.with_name("printer-with-cfs-base.png" if cfs else "printer-without-cfs-display.png")
        if not base.exists():
            base = path.parent / "generated" / base.name
        prepared = base.exists()
        layered = cfs and prepared
        signature = (str(path), (base if prepared else path).stat().st_mtime)
        if signature != self.artwork_key:
            self.platform["printer_image"] = str(base) if prepared else storage.prepare_image(
                path, self.cache_path, "printer", (400, 286), lighten=True
            )
            self.platform["printer_spools"] = layered
            self.artwork_key = signature

    def preload_print_preview(self, now):
        filename = self.status.get("print_stats", {}).get("filename", "")
        if not filename or filename == self.print_file:
            return
        key = (self.printer_generation, filename)
        previous, retry_at, failures = self.preview_retry
        if previous == key and now < retry_at:
            return
        if self.refresh_print_preview(filename):
            self.print_file = filename
            self.preview_retry = (None, 0.0, 0)
        else:
            failures = failures + 1 if previous == key else 1
            self.preview_retry = (key, now + min(60, 3 * 2 ** min(failures, 5)), failures)

    def refresh_print_preview(self, filename):
        with self.thumbnail_job():
            return self._refresh_print_preview(filename)

    def _refresh_print_preview(self, filename):
        preview = None
        meta = {}
        try:
            meta, embedded = self.read_metadata(filename, retry_errors=True)
            if embedded:
                preview = self.thumbnails.prepare(
                    io.BytesIO(embedded),
                    "print-preview",
                    (446, 236),
                )
            else:
                preview = self.prepare_thumbnail(
                    filename, meta, "print-preview", (446, 236), publish=False
                )
        except storage.ImagePixelLimitError:
            # The metadata is valid even when this optional image can never fit.
            # Publish it once rather than redownloading a permanently rejected preview.
            pass
        except (OSError, ValueError, RuntimeError):
            with self.lock:
                if self.status.get("print_stats", {}).get("filename") == filename:
                    self.platform["print_preview_busy"] = False
                    self.changed()
            return False
        with self.lock:
            if self.status.get("print_stats", {}).get("filename") != filename:
                return False
            self.platform["preview_file"] = filename
            self.platform["layer_count"] = meta.get("layer_count", 0)
            self.platform.pop("thumbnail", None)
            if preview:
                self.platform["thumbnail"] = preview
            self.platform["estimated_time"] = meta.get("estimated_time", 0)
            self.platform["print_preview_busy"] = False
            self.changed()
        return True

    def read_metadata(self, path, retry_errors=False):
        meta = self.mr.metadata(path)
        embedded = None
        if (
            not meta.get("filament_type")
            or not (meta.get("filament_colors") or meta.get("extruder_colors"))
            or not meta.get("thumbnails")
        ):
            try:
                extra, embedded = gcode_metadata.read(self.mr, path)
                for key, value in extra.items():
                    if not meta.get(key):
                        meta[key] = value
            except (OSError, ValueError, TypeError):
                if retry_errors and not meta.get("thumbnails"):
                    raise
        return meta, embedded

    @staticmethod
    def thumbnail_key(role, path):
        return role + "-" + hashlib.sha256(path.encode()).hexdigest()[:12]

    @contextmanager
    def thumbnail_job(self):
        with self.thumbnails.job():
            try:
                yield
            finally:
                self.prune_thumbnail_files()

    def prune_thumbnail_files(self, obsolete=()):
        with self.lock:
            protected = [self.platform.get(key) for key in ("thumbnail", "file_thumbnail")]
            for key in ("file_thumbnails", "recording_thumbnails"):
                protected.extend(self.platform.get(key, {}).values())
            self.thumbnails.publish(protected)
        self.thumbnails.request_prune(obsolete)

    def invalidate_thumbnail_files(self, paths):
        keys = {self.thumbnail_key(role, path) for path in paths if isinstance(path, str)
                for role in ("file-list", "selected")}
        self.prune_thumbnail_files(keys)

    def trim_thumbnail_entries(self, recording):
        signatures = self.recording_signatures if recording else self.file_signatures
        cache = "recording_thumbnails" if recording else "file_thumbnails"
        rows = self.platform.get("recordings", []) if recording else self.files
        first, count = self.recording_window if recording else self.file_window
        visible = {row["path"] for row in rows[first:first + count]}
        for path in list(signatures):
            if len(signatures) <= BROWSER_CACHE_SIZE:
                break
            if path not in visible:
                signatures.pop(path, None)
                self.platform.get(cache, {}).pop(path, None)

    def set_recordings(self, rows):
        self.platform["recordings"] = rows
        self.recording_generation += 1
        self.prune_thumbnails(rows, self.recording_signatures, "recording_thumbnails")
        self.changed()

    def prune_thumbnails(self, rows, signatures, cache):
        live = {row["path"]: (row.get("modified"), row.get("size")) for row in rows}
        previews = self.platform.get(cache, {})
        obsolete = set()
        for path in list(signatures):
            if live.get(path) != signatures[path]:
                signatures.pop(path, None)
                previews.pop(path, None)
                role = "recording" if cache == "recording_thumbnails" else "file-list"
                obsolete.add(self.thumbnail_key(role, path))
                if role == "file-list":
                    obsolete.add(self.thumbnail_key("selected", path))
        self.prune_thumbnail_files(obsolete)

    def request_file_thumbnails(self, first, count, recording=False):
        with self.lock:
            if recording:
                self.recording_window = (first, count)
                rows = self.platform.get("recordings", [])
            else:
                self.file_window = (first, count)
                rows = self.files
            page = "recordings" if recording else "files"
            if self.visible_page != page:
                return
            generation = self.recording_generation if recording else self.file_generation
            self.thumbnail_pending = (list(rows[first:first + count]), generation, recording)
            if self.thumbnail_running:
                return
            self.thumbnail_running = True
        try:
            threading.Thread(target=self.thumbnail_worker, daemon=True).start()
        except Exception:
            with self.lock:
                self.thumbnail_running = False
            raise

    def thumbnail_worker(self):
        try:
            while True:
                with self.lock:
                    pending = self.thumbnail_pending
                    self.thumbnail_pending = None
                    if pending is None:
                        self.thumbnail_running = False
                        return
                files, generation, recording = pending
                page = "recordings" if recording else "files"
                for item in files:
                    with self.lock:
                        if self.visible_page != page or self.thumbnail_pending is not None:
                            break
                    self.file_thumbnails([item], generation, recording)
        except Exception:
            with self.lock:
                self.thumbnail_running = False
            raise

    def file_thumbnails(self, files, generation=None, recording=False):
        with self.thumbnail_job():
            return self._file_thumbnails(files, generation, recording)

    def _file_thumbnails(self, files, generation=None, recording=False):
        epoch = "recording_generation" if recording else "file_generation"
        signatures = self.recording_signatures if recording else self.file_signatures
        cache = "recording_thumbnails" if recording else "file_thumbnails"
        for item in files:
            if generation is not None and generation != getattr(self, epoch):
                return
            path = item["path"]
            signature = (item.get("modified"), item.get("size"))
            with self.lock:
                if signatures.get(path) == signature:
                    signatures[path] = signatures.pop(path)
                    continue
            try:
                ready = self.list_thumbnail(path, recording)
            except Exception:
                with self.lock:
                    if generation is not None and generation != getattr(self, epoch):
                        return
                    self.platform.setdefault(cache, {}).pop(path, None)
                    self.changed()
                continue
            with self.lock:
                if generation is not None and generation != getattr(self, epoch):
                    return
                previews = self.platform.setdefault(cache, {})
                if ready:
                    previews[path] = ready
                else:
                    previews.pop(path, None)
                signatures[path] = signature
                self.trim_thumbnail_entries(recording)
                self.changed()

    def list_thumbnail(self, path, recording):
        digest = hashlib.sha256(path.encode()).hexdigest()[:12]
        if recording:
            # Finalized recordings may have an existing JPEG sidecar.
            cover = str(PurePosixPath(path).with_suffix(".jpg"))
            try:
                return self.prepare_remote_thumbnail("timelapse", cover, "recording-" + digest, (96, 60))
            except urllib.error.HTTPError as error:
                error.close()
                if error.code != 404:
                    raise
                return None
        meta, embedded = self.read_metadata(path)
        return self.browser_thumbnail(path, meta, embedded, "file-list-" + digest, (96, 60))

    def export_to_usb(self, request):
        disk = self.system.usb_drive()
        if not disk or not disk["mounted"]:
            raise RuntimeError("Mount a USB drive before exporting files.")
        if request.get("kind") == "logs" and request["action"] == "export":
            result = self.system.export_logs(disk["id"])
            self.event("Logs saved to USB", result["name"] + "\nYou can now eject the USB drive.", modal=True)
        else:
            path = request["path"]
            if not any(row["path"] == path for row in storage.list_recordings(self.mr)):
                raise ValueError("Recording is no longer available")
            self.system.export_usb(disk["id"], "timelapse", path)

    def begin_preview(self, request):
        path = str(request["path"])
        self.selection_id += 1
        self.platform.pop("file_thumbnail", None)
        self.file_read = {
            "busy": True, "path": path, "selection_id": self.selection_id,
            "preview_id": request.get("preview_id"),
        }
        self.selected_file = path
        self.metadata.pop(path, None)
        return dict(request, selection_id=self.selection_id)

    def finish_preview(self, request):
        if self.file_read.get("selection_id") == request.get("selection_id"):
            self.file_read["busy"] = False

    def load_preview(self, request):
        with self.thumbnail_job():
            return self._load_preview(request)

    def _load_preview(self, request):
        path = str(request["path"])
        selection = request.get("selection_id")
        with self.lock:
            state = self.file_read
            if selection is not None and state.get("selection_id") != selection:
                return
        if self.files_source == "usb":
            path = storage.import_usb_file(self.mr, path)
        with self.lock:
            if self.file_read is not state:
                return
            self.selected_file = path
            self.platform.pop("file_thumbnail", None)
        meta, embedded = self.read_metadata(path)
        meta["filaments"] = platform.file_filaments(meta)
        meta["suggested_mapping"] = model.suggest_mapping(
            meta["filaments"] or [{"tool": 0}], self.status
        )
        try:
            preview = self.browser_thumbnail(path, meta, embedded, self.thumbnail_key("selected", path), (328, 337))
        except (OSError, ValueError):
            preview = None
        with self.lock:
            if self.file_read is not state or self.selected_file != path:
                return
            printing = self.status.get("print_stats", {}).get("filename")
            self.metadata = {key: value for key, value in self.metadata.items() if key == printing}
            self.metadata[path] = meta
            state.update(busy=False, path=path)
            if preview:
                self.platform["file_thumbnail"] = preview
            self.changed()

    def browser_thumbnail(self, path, meta, embedded, key, bounds):
        if embedded:
            return self.thumbnails.prepare(io.BytesIO(embedded), key, bounds)
        return self.prepare_thumbnail(path, meta, key, bounds, publish=False)

    def prepare_thumbnail(self, path, meta, key, bounds, publish=True):
        thumbnails = meta.get("thumbnails") or []
        if not thumbnails:
            if publish:
                self.platform.pop(key, None)
            return
        selected = max(thumbnails, key=lambda t: t.get("width", 0) * t.get("height", 0))
        parent = Path(path).parent.as_posix()
        relative = selected["relative_path"]
        ready = self.prepare_remote_thumbnail(
            "gcodes", (parent + "/" if parent != "." else "") + relative, key, bounds
        )
        if publish:
            self.platform[key] = ready
        return ready

    def prepare_remote_thumbnail(self, root, path, key, bounds):
        url = f"/server/files/{root}/" + urllib.parse.quote(path, safe="/")
        limit = 8 * 1024 * 1024
        data, _ = self.mr.read_bytes(url, limit=limit + 1, media=True)
        if len(data) > limit:
            raise ValueError("Thumbnail is too large")
        return self.thumbnails.prepare(io.BytesIO(data), key, bounds)

    def refresh_network(self):
        if not self.network_lock.acquire(blocking=False):
            return
        try:
            network = self.network.status()
            wifi = self.wifi.status()
            with self.lock:
                changed = any(not same_value(self.platform.get(key), value) for key, value in network.items())
                changed |= not same_value(self.platform.get("wifi"), wifi)
                self.platform.update(network)
                self.platform["wifi"] = wifi
                self.network_at = time.monotonic()
                if changed:
                    self.notify_state()
        finally:
            self.network_lock.release()

    def network_refresh_due(self, now):
        return self.network_at is None or (
            self.visible_page in NETWORK_PAGES and now - self.network_at >= 5
        )

    def refresh_platform(self):
        with self.lock:
            previous = deepcopy(self.platform)
        # Network reads run once at startup, on entry, and while visible.
        info = {key: self.platform[key] for key in ("interfaces", "wifi") if key in self.platform}
        previous_disk = previous.get("usb") or {}
        try:
            disk = self.system.usb_drive()
        except RuntimeError:
            disk = previous.get("usb")
        if (
            disk
            and not disk.get("mounted")
            and previous_disk.get("ejected")
            and disk.get("id") == previous_disk.get("id")
        ):
            disk["ejected"] = True
        info["usb"] = disk
        info["free"] = storage.free_space(str(self.config_path.parent))
        now = time.monotonic()
        if now - self.static_platform_at >= 300:
            self.refresh_static_platform()
            self.refresh_identity()
        elif self.visible_page in ("machine", "calibration"):
            self.refresh_identity()
        with self.lock:
            info.update(self.static_platform)
            self.merge_platform(info, disk)
        try:
            self.prepare_artwork()
            self.prepare_icons()
        except (OSError, ValueError):
            pass
        with self.lock:
            if not same_value(previous, self.platform):
                self.notify_state()

    def publish_timezone(self, zone):
        with self.lock:
            self.static_platform["timezone"] = zone
            if self.platform.get("timezone") != zone:
                self.platform["timezone"] = zone
                self.notify_state()

    def refresh_timezone(self):
        with self.timezone_lock:
            try:
                self.publish_timezone(self.system.timezone())
            except RuntimeError:
                pass

    def refresh_static_platform(self):
        self.refresh_timezone()
        version = Path(__file__).resolve().parents[1] / "VERSION"
        if version.exists():
            self.static_platform["screen_version"] = version.read_text().strip()
        self.static_platform_at = time.monotonic()

    def refresh_identity(self):
        for field, read in (("model", self.system.factory_model), ("serial", self.system.factory_serial)):
            if field in self.static_platform:
                continue
            try:
                self.static_platform[field] = read()
            except RuntimeError:
                pass  # Retry missing fields independently on the next refresh.

    def merge_platform(self, info, disk):
        for key in (
            "interfaces",
            "wifi",
            "recordings",
            "timelapse",
            "printer_image",
            "printer_spools",
            "thumbnail",
            "file_thumbnail",
            "recording_thumbnails",
            "estimated_time",
            "screen_version",
            "version",
            "asleep",
            "icons",
            "file_thumbnails",
            "print_preview_busy",
            "starting_file",
            "preview_file",
            "layer_count",
        ):
            if key in self.platform:
                info[key] = self.platform[key]
        if disk and disk.get("mounted"):
            info["usb_free"] = storage.free_space(storage.USB_MOUNT)
        uid = disk.get("id") if disk else None
        if self.usb_initialized and uid != self.usb_id:
            self.event("USB drive connected" if uid else "USB drive removed")
            if not uid and self.files_source == "usb":
                self.files = []
                self.file_generation += 1
                self.files_source = "gcodes"
        self.usb_initialized = True
        self.usb_id = uid
        self.platform = info

    def refresh_catalogue(self):
        """Fetch the shipped presets once per ready Klipper instance."""
        with self.lock:
            generation = (
                self.printer_generation,
                self.status.get("box_api", {}).get("session_id"),
            )
            ready = self.status.get("webhooks", {}).get("state") == "ready"
            fetch = ready and self.catalogue_generation != generation
            if fetch:
                self.catalogue_generation = generation
        if fetch:
            try:
                objects = self.mr.request("/printer/objects/query?filament_catalog=presets")
                if isinstance(objects, dict):
                    catalogue = objects["status"].get("filament_catalog")
                else:
                    catalogue = None
            except (OSError, RuntimeError, KeyError, ValueError):
                catalogue = None
            with self.lock:
                if self.printer_generation == generation[0]:
                    self.catalogue_presets = (catalogue or {}).get("presets") or {}
                    self.catalogue_materials = None

        with self.lock:
            records = self.status.get("box", {}).get("materials") or {}
            limit = model.heater_limits(self.settings, "extruder", True)
            inputs = (records, limit)
            if inputs == self.catalogue_materials:
                return
            self.catalogue_materials = inputs
            # Preserve editable family defaults alongside the shipped products.
            families = {"PLA": 220, "PETG": 245, "ABS": 245, "ASA": 245}
            if self.catalogue_presets:
                families = {}
            families.update({name: record.get("target_temp")
                             for name, record in records.items()})
            presets = [
                {"id": key, "name": record["name"], "type": record["material"],
                 "brand": record.get("brand", ""), "nozzle_temp": record["target_temp"]}
                for key, record in self.catalogue_presets.items()
                if key != "generic-" + record["material"].lower()
                or record["material"] not in families
            ]
            presets.extend({"id": "family:" + name, "name": name, "type": name,
                            "nozzle_temp": temp}
                           for name, temp in families.items() if temp is not None)
            self.materials = sorted(
                (preset for preset in presets
                 if 170 <= preset["nozzle_temp"] <= 350
                 and (limit is None or limit.contains(preset["nozzle_temp"]))),
                key=lambda preset: preset["name"].casefold(),
            )
            self.notify_state()

    def poll(self):
        timelapse_at = platform_at = alerts_at = 0
        while True:
            self.expire_klipper_restart()
            querying_status = False
            try:
                now = time.monotonic()
                if not self.stream_connected or not self.status:
                    # Full HTTP status is only a connection fallback. Healthy
                    # subscriptions deliver updates without recurring full reads.
                    with self.lock:
                        epoch = self.status_epoch
                        baseline = max(
                            self.status_times.values(), default=float("-inf")
                        )
                    querying_status = True
                    snapshot = self.mr.status_snapshot(objects=self.subscription_objects())
                    self.merge_display_status(
                        snapshot["status"],
                        snapshot.get("eventtime"),
                        full=True,
                        epoch=epoch,
                        clock_baseline=baseline,
                    )
                    querying_status = False
                if (self.settings_refresh_needed or not self.settings) and self.connected and (
                    self.status.get("webhooks", {}).get("state") == "ready"
                ):
                    with self.lock:
                        epoch = self.status_epoch
                    refreshed = self.mr.settings()
                    with self.lock:
                        if epoch == self.status_epoch:
                            settings_changed = not same_value(self.settings, refreshed)
                            self.settings = refreshed
                            self.settings_refresh_needed = False
                            self.publish_settings(settings_changed)
                if now - timelapse_at > 30:
                    timelapse_at = now
                    previous_timelapse = self.platform.get("timelapse")
                    try:
                        timelapse = self.system.timelapse()
                        with self.lock:
                            self.platform["timelapse"] = timelapse
                            if not same_value(previous_timelapse, timelapse):
                                self.notify_state()
                    except Exception:
                        with self.lock:
                            if "timelapse" in self.platform:
                                self.platform.pop("timelapse")
                                self.notify_state()
                self.refresh_catalogue()
                self.restore_timer_preferences()
                self.update_screen_idle()
                self.preload_files()
                self.preload_print_preview(now)
                if self.network_refresh_due(now):
                    self.refresh_network()
                if now - platform_at > 5:
                    self.refresh_platform()
                    platform_at = now
                if not self.stream_connected and now - alerts_at > 5:
                    store = self.mr.request("/server/gcode_store?count=30").get(
                        "gcode_store", []
                    )
                    for row in store:
                        stamp = float(row.get("time", 0))
                        message = row.get("message", "")
                        with self.lock:
                            if (
                                stamp > self.last_alert
                                and row.get("type") == "response"
                                and message.startswith("!!")
                            ):
                                self.event("Printer error", message[2:].strip(), fault=True)
                            self.last_alert = max(self.last_alert, stamp)
                    alerts_at = now
            except Exception as error:
                with self.lock:
                    live_stream = (
                        self.stream_connected
                        and time.monotonic() - self.last_status_at < 15
                    )
                    if querying_status and not live_stream:
                        self.connected = False
                        self.reset_spool_tracking()
                        if self.klipper_restart_deadline is None:
                            self.platform["connection_error"] = str(error)
                        else:
                            self.klipper_restart_seen = True
                            self.settings_refresh_needed = True
                    else:
                        self.platform["background_error"] = str(error)
                    expected_disconnect = querying_status and self.klipper_restart_deadline is not None
                    self.changed()
                now = time.monotonic()
                if not expected_disconnect and now - self.last_poll_warning >= 30:
                    print(
                        "screen refresh (%s): %s"
                        % ("status" if querying_status else "background", error),
                        flush=True,
                    )
                    self.last_poll_warning = now
            time.sleep(3 if self.stream_connected else 1)

    def change_bridge_controls(self, action, enabled, confirm):
        try:
            details = self.bridge.controls(action, enabled, confirm)
        except (RuntimeError, ValueError) as failure:
            # A timeout leaves the outcome unknown. Never repeat the mutation.
            try:
                details = self.bridge.controls()
            except RuntimeError:
                details = {"print_enabled": None, "cloud_enabled": None, "registration": {}}
            details["error"] = str(failure)
        with self.lock:
            registration = details["registration"]
            if action == "bridge_register":
                transport_error = details.pop("error", "")
                message = registration.pop("error", "") or transport_error
                previous = self.software_controls["bridge"].get("registration", {})
                registered = registration.get("registered")
                if registered is True and previous.get("registered") is not True:
                    if not message and registration.get("key_status") == "missing":
                        message = "The printer used the key file and deleted it."
                    self.event("Creality Cloud registration succeeded", message, modal=True)
                elif message:
                    title = {
                        True: "Creality Cloud already registered",
                        False: "Creality Cloud registration failed",
                        None: "Creality Cloud registration unconfirmed",
                    }[registered]
                    self.event(title, message, modal=True)
            elif not (registration.get("error") or details.get("error")):
                if action == "bridge_delete" and registration.get("registered") is False:
                    self.event("Creality Cloud registration removed", history_only=True)
                elif action == "bridge_print_set" and details.get("print_enabled") is enabled:
                    self.setting_saved("Creality Print", enabled)
                elif action == "bridge_cloud_set" and details.get("cloud_enabled") is enabled:
                    self.setting_saved("Creality Cloud", enabled)
            self.software_controls["bridge"] = dict(self.software_controls["bridge"],
                                                    **details, pending=False)
            self.notify_state()

    def start_boot_request(self, selected=None):
        with self.lock:
            state = self.boot_firmware
            if state["pending"] or state["checking"]:
                return
            if selected is not None:
                if not state["id"] or selected == state["id"]:
                    return
                if self.software_pending or self.package_updating or self.software_summary.get("stage"):
                    raise ValueError("Wait for the current operation to finish.")
            self.boot_firmware = dict(state, id=selected or state["id"], checking=selected is None,
                                      pending=selected is not None, error="")
            self.notify_state()
        threading.Thread(target=self.resolve_boot_request, args=(selected,), daemon=True).start()

    def resolve_boot_request(self, selected):
        error = ""
        try:
            confirmed = self.system.boot_firmware(selected)
        except (RuntimeError, ValueError):
            confirmed = ""
            if selected is not None:
                error = "Save failed. Check the boot state and both installations."
                # A lost reply can follow a successful write. Read back before enabling retries.
                try:
                    confirmed = self.system.boot_firmware()
                    if confirmed == selected:
                        error = ""
                except (RuntimeError, ValueError):
                    error = "Unverified. Reopen System to check."
        with self.lock:
            self.boot_firmware = dict(id=confirmed, pending=False, checking=False, error=error)
            if selected is not None and confirmed == selected and not error:
                self.setting_saved("Boot firmware", {"unlocked": "K2 Unlocked", "creality": "Creality"}[confirmed])
            self.notify_state()

    def request_timelapse(self, enabled=None, *, add_opening=None):
        try:
            if add_opening is None:
                self.system.timelapse(enabled)
            else:
                self.system.timelapse(add_opening=add_opening)
        except (RuntimeError, OSError):
            # The local request may have applied before its response was lost.
            pass

    def read_software_control(self, kind):
        if kind in PRINT_WATCH_FEATURES:
            return self.print_watch.state(kind)
        if kind == "bridge":
            state = dict(self.system.bridge_status(), available=True, print_enabled=None,
                         cloud_enabled=None, registration={})
            if state["running"] and state["enabled"] and self.visible_page == "creality_bridge":
                try:
                    state.update(self.bridge.controls())
                except RuntimeError as failure:
                    state["error"] = str(failure)
            return state
        if kind == "ssh":
            return dict(self.system.ssh_status(), available=True)
        if kind == "timelapse":
            enabled = self.system.timelapse().get("enabled")
            return {"available": type(enabled) is bool, "enabled": enabled}
        return {"id": self.system.web_selection(), "available": True}

    def refresh_software_controls(self, names):
        for kind in names:
            with self.lock:
                generation = self.software_control_generation[kind]
                if self.software_controls[kind]["pending"]:
                    continue
            try:
                state = self.read_software_control(kind)
            except RuntimeError as error:
                state = {"available": False, "error": str(error)}
            with self.lock:
                if generation != self.software_control_generation[kind] or self.software_controls[kind]["pending"]:
                    continue
                updated = dict(self.software_controls[kind], **state, pending=False)
                if state.get("available") and not state.get("error"):
                    updated.pop("error", None)
                if updated != self.software_controls[kind]:
                    self.software_controls[kind] = updated
                    self.notify_state()

    def load_first_run_features(self):
        try:
            for name in ("webui", *PRINT_WATCH_FEATURES, "ssh", "bridge", "timelapse"):
                self.refresh_software_controls((name,))
                with self.lock:
                    self.features_loading.discard(name)
                    self.notify_state()
        finally:
            with self.lock:
                if self.features_loading:
                    self.features_loading.clear()
                    self.notify_state()

    def reserve_first_run_features(self, changes):
        if not self.first_run_required:
            raise ValueError("Initial software setup is unavailable")
        if not isinstance(changes, dict) or not changes:
            raise ValueError("Missing software settings")
        for kind, value in changes.items():
            state = self.software_controls.get(kind)
            if not state or kind in self.features_loading or not state["available"] or state["pending"]:
                raise ValueError("Software setting unavailable. Check current settings.")
            if kind == "webui":
                if value not in ("fluidd", "mainsail"):
                    raise ValueError("Choose Fluidd or Mainsail.")
            elif type(value) is not bool:
                raise ValueError("Invalid software setting")
        for kind in changes:
            self.software_control_generation[kind] += 1
            self.software_controls[kind] = dict(self.software_controls[kind], pending=True)
        self.notify_state()

    def apply_first_run_features(self, changes):
        # Reserve the whole selection before any writes. The system provides
        # individual setters, so report partial success using verified states.
        with self.lock:
            self.reserve_first_run_features(changes)
        failed = []
        try:
            for kind, value in changes.items():
                state = self.change_software_control(kind, value, batch=True)
                if not self.software_setting_confirmed(kind, value, state):
                    failed.append(SOFTWARE_SETTING_LABELS[kind])
        finally:
            with self.lock:
                for kind in changes:
                    self.software_controls[kind]["pending"] = False
                self.notify_state()
        if failed:
            raise RuntimeError("Could not confirm: " + ", ".join(failed) + ". Check settings and retry.")

    @staticmethod
    def software_setting_confirmed(kind, value, state):
        field = "id" if kind == "webui" else "enabled"
        return (not state.get("error") and state["available"] and state.get(field) == value
                and (kind not in ("bridge", "ssh") or state.get("running") == value))

    def change_software_control(self, kind, value, previous_id="", *, batch=False):
        error = ""
        try:
            if kind == "bridge":
                self.system.set_bridge_enabled(value)
            elif kind == "ssh":
                self.system.set_ssh_enabled(value)
            elif kind in PRINT_WATCH_FEATURES:
                self.print_watch.set_enabled(kind, value)
            elif kind == "timelapse":
                self.request_timelapse(value)
            else:
                self.system.set_web_selection(value)
        except (RuntimeError, ValueError) as failure:
            error = str(failure)
        try:
            state = self.read_software_control(kind)
        except RuntimeError as failure:
            state = {"available": False}
            if kind == "webui":
                state["id"] = previous_id
            if not error:
                error = str(failure)
        with self.lock:
            updated = dict(self.software_controls[kind], **state, pending=batch)
            if error:
                updated["error"] = error
            elif not state.get("error"):
                updated.pop("error", None)
            self.software_controls[kind] = updated
            if kind == "timelapse" and state.get("available"):
                self.platform["timelapse"] = dict(self.platform.get("timelapse", {}), enabled=state["enabled"])
            if self.software_setting_confirmed(kind, value, updated):
                self.setting_saved(SOFTWARE_SETTING_LABELS[kind], value)
            if not batch:
                self.notify_state()
            return updated

    def refresh_inventory(self):
        components = firmware_updates.installed_components()
        with self.lock:
            if components != self.software_summary["components"]:
                self.software_summary = dict(self.software_summary, components=components)
                self.notify_state()

    def publish_software(self, state, *, packages_offline=False):
        summary = {"connected": not packages_offline or self.firmware_connected,
                   "packages_offline": packages_offline, **firmware_updates.package_update(state),
                   **firmware_updates.channel_state(state)}
        for field in ("automatic", "package_updating"):
            if type(state.get(field)) is bool:
                summary[field] = state[field]
        release = state.get("release")
        if isinstance(release, dict):
            release_id, version = release.get("id"), release.get("version")
            if (isinstance(release_id, str) and 0 < len(release_id) <= 128
                    and isinstance(version, str) and version):
                summary["release_id"], summary["version"] = release_id[:128], version[:80]
        for field in ("stage", "message", "package_result", "firmware_result", "firmware_attempt",
                      "firmware_installed_version", "firmware_result_title"):
            if isinstance(state.get(field), str):
                summary[field] = state[field][:512]
        if summary.get("package_result") == "Packages updated.":
            del summary["package_result"]
            job = state.get("package_job")
            if not summary.get("package_updating") and isinstance(job, str) and 0 < len(job) <= 128:
                summary["package_success"] = job
        failure_job = firmware_updates.package_failure(state)
        if failure_job:
            summary.pop("package_result", None)
            summary["package_failure"] = failure_job
        percent = state.get("percent")
        if type(percent) is int and 0 <= percent <= 100:
            summary["percent"] = percent
        with self.lock:
            if failure_job and failure_job != self.software_summary.get("package_failure"):
                # Existing backend stdout/stderr goes to the printer's syslog.
                print(f"Package update failed: {state['package_result']}",
                      file=sys.stderr, flush=True)
            summary.update(
                supported=True, components=self.software_summary["components"]
            )
            if (self.visible_page == "installed" and
                    self.software_summary.get("packages") != summary.get("packages")):
                threading.Thread(target=self.refresh_inventory, daemon=True).start()
            if summary != self.software_summary:
                self.software_summary = summary
                self.notify_state()
        if summary.get("package_updating") or summary.get("stage"):
            self.wake_screen()

    def publish_update_state(self):
        # A lost package connection must neither hide firmware nor release an active job.
        state = self.package_state
        if state is None:
            state = {key: self.software_summary.get(key, False)
                     for key in ("package_updating", "automatic")}
        self.publish_software({**state, **self.firmware_state}, packages_offline=self.package_state is None)

    def publish_packages(self, state):
        with self.lock:
            self.package_state = state
            self.publish_update_state()

    def check_firmware(self):
        with self.firmware_io:
            result = firmware_updates.firmware_command("check")
            release = result.get("release")
            if release is not None and (not isinstance(release, dict) or not release.get("id")):
                raise ValueError("Invalid firmware release")
            with self.lock:
                self.firmware_state["release"] = release
                self.firmware_state.update(firmware_updates.channel_state(result))
                self.firmware_connected = True
                self.publish_update_state()
            return release

    def firmware_progress(self, result):
        stages = {"downloading": "Downloading firmware", "preparing": "Preparing firmware upgrade",
                  "restarting": "Restarting printer", "confirming": "Checking firmware"}
        stage = result.get("stage")
        with self.lock:
            if self.firmware_status_pending:
                self.firmware_status_pending = False
                self.notify_state()
            for field in ("stage", "message", "firmware_result", "firmware_attempt",
                          "firmware_installed_version", "firmware_result_title"):
                self.firmware_state.pop(field, None)
            previous_channel = self.firmware_state.get("preferred_channel")
            channels = firmware_updates.channel_state(result)
            for field in ("installed_channel", "preferred_channel"):
                self.firmware_state.pop(field, None)
            self.firmware_state.update(channels)
            if previous_channel and previous_channel != channels.get("preferred_channel"):
                # A setting saved outside this screen (or a lost set reply)
                # invalidates the old signed offer before the next check.
                self.firmware_state.pop("release", None)
                self.firmware_check_requested = True
            if stage in stages:
                self.firmware_state.update(stage=stages[stage], message="Keep your printer on.")
            elif stage in ("failed", "complete"):
                outcome = firmware_updates.firmware_result(result)
                if stage == "failed" and result.get("reason") == "offer-changed":
                    # The old signed offer was rejected before handoff. Discover the
                    # current offer once, never turn the failed attempt into a new install.
                    attempt = outcome.get("firmware_attempt", "legacy")
                    if attempt != self.stale_firmware_attempt:
                        self.stale_firmware_attempt = attempt
                        self.firmware_state.pop("release", None)
                        self.firmware_check_requested = True
                else:
                    if stage == "complete":
                        self.firmware_state.pop("release", None)
                    self.firmware_state.update(outcome)
            self.firmware_connected = True
            self.publish_update_state()

    def follow_firmware(self):
        timing = firmware_updates.load_check_timing(self.config_path.with_name("updater.cfg"))
        check_after = time.monotonic() + timing["startup_delay_seconds"]
        while True:
            try:
                with self.firmware_io:
                    self.firmware_progress(firmware_updates.firmware_command("status"))
            except (OSError, ValueError):
                with self.lock:
                    self.firmware_connected = False
                    if self.firmware_state.get("preferred_channel"):
                        self.firmware_state.pop("release", None)
                        self.firmware_check_requested = True
                    for field in ("installed_channel", "preferred_channel"):
                        self.firmware_state.pop(field, None)
                    self.publish_update_state()
            with self.lock:
                check_requested = (self.firmware_check_requested and self.firmware_connected
                                   and not self.firmware_state.get("stage"))
                if check_requested:
                    self.firmware_check_requested = False
            if (check_requested or time.monotonic() >= check_after) and not self.firmware_state.get("stage"):
                try:
                    self.check_firmware()
                except (OSError, ValueError):
                    check_after = time.monotonic() + timing["retry_interval_seconds"]
                else:
                    check_after = time.monotonic() + timing["check_interval_seconds"]
            if self.firmware_state.get("stage"):
                time.sleep(1)
            else:
                time.sleep(min(5, max(0, check_after - time.monotonic())))

    def follow_software(self):
        while True:
            with self.package_io:
                try:
                    state = firmware_updates.command("status")
                except (OSError, ValueError):
                    state = None
                self.publish_packages(state)
            time.sleep(1 if self.package_updating else 5)

    def install_software(self, request, release_id):
        package = request["action"] == "update_packages"
        if request.get("confirmed") is not True:
            raise ValueError("Confirm the package update" if package else "Confirm the firmware upgrade")
        with self.lock:
            if self.software_summary.get("stage") or self.software_summary.get("package_updating"):
                raise ValueError("An operation is in progress")
            if package:
                if release_id != self.software_summary.get("package_id"):
                    raise ValueError("Package updates changed. Review them again.")
            elif release_id != self.software_summary.get("release_id"):
                raise firmware_updates.FirmwareOfferChanged("The available release changed.")
            reason = firmware_updates.install_wait_reason(
                self.status, self.connected,
                bool(self.operations or self.bed_screws.claimed or
                     (self.connected and self.busy(self.status))), package=package)
            if reason:
                raise ValueError(reason)
            if not package:
                sensor = self.status.get("filament_switch_sensor filament_sensor") or {}
                if sensor.get("filament_detected") is True:
                    raise ValueError("Unload the filament before upgrading the firmware.")
                if sensor.get("filament_detected") is not False:
                    raise ValueError("Wait for the filament sensor before upgrading the firmware.")
                activity = model.filament_activity(self.status)
                if activity and activity["action"] in ("load", "unload"):
                    raise ValueError("Wait for the filament change to finish.")
        if package:
            with self.package_io:
                previous_job = (self.package_state or {}).get("package_job")
                try:
                    state = firmware_updates.command("update_packages", package_id=release_id)
                except OSError:
                    # Keep controls locked until the independent status read resolves
                    # whether the request was accepted before K2 System restarted.
                    self.publish_packages(dict(self.package_state or {}, package_updating=True))
                    return
                except ValueError as error:
                    # A worker launch failure is both an API error and a failed job.
                    # Show the new receipt once; preserve ordinary admission errors.
                    if (isinstance(error.__cause__, firmware_updates.SystemAPIError)
                            and error.__cause__.code != "operation_failed"):
                        raise
                    try:
                        state = firmware_updates.command("status")
                    except (OSError, ValueError):
                        state = None
                    failed_job = firmware_updates.package_failure(state or {})
                    if not failed_job or failed_job == previous_job:
                        raise
                self.publish_packages(state)
        else:
            self.start_firmware(release_id)

    def start_firmware(self, release_id):
        with self.firmware_io:
            try:
                result = firmware_updates.command("install", release_id=release_id)
            except OSError as error:
                if isinstance(error.__cause__, (FileNotFoundError, ConnectionRefusedError, PermissionError)):
                    raise
                # A lost reply may mean the download already started. Poll, never retry.
                with self.lock:
                    self.firmware_state["stage"] = "Checking upgrade status"
                    self.publish_update_state()
                return
            self.firmware_progress(result)

    def run_software_action(self, request):
        action = request["action"]
        response = {"request_id": request["request_id"], "action": action}
        try:
            if action != "update_check" and not self.software_summary["connected"]:
                raise ValueError("Firmware upgrade service is unavailable")
            if action in {"update_packages", "update_automatic"} and self.software_summary.get("packages_offline"):
                raise ValueError("Package updater is unavailable")
            if action == "update_automatic":
                enabled = request.get("enabled")
                if type(enabled) is not bool:
                    raise ValueError("Invalid automatic update setting")
                with self.package_io:
                    state = firmware_updates.command("set_automatic", enabled=enabled)
                    self.publish_packages(state)
                    if state.get("automatic") is enabled:
                        self.setting_saved("Automatic package updates", enabled)
            elif action == "update_channel":
                channel = request.get("channel")
                if channel not in firmware_updates.RELEASE_CHANNELS:
                    raise ValueError("Choose Stable, Beta or Alpha.")
                with self.lock:
                    reason = self.control_availability(self.status).get("software_updates", {}).get("reason", "")
                    if reason:
                        raise ValueError(reason)
                    if self.software_summary.get("stage") or self.package_updating:
                        raise ValueError("Wait for the current operation to finish.")
                with self.firmware_io:
                    result = firmware_updates.firmware_command("channel.set", channel=channel)
                    channels = firmware_updates.channel_state(result)
                    if channels.get("preferred_channel") != channel:
                        raise ValueError("Firmware release channel was not confirmed.")
                    with self.lock:
                        self.firmware_state.update(channels, release=None)
                        self.firmware_check_requested = True
                        self.publish_update_state()
                self.setting_saved("Firmware release channel", channel.title())
            elif action == "update_check":
                package_error = None
                try:
                    with self.package_io:
                        result = firmware_updates.command("check")
                        self.publish_packages(result)
                    response["has_packages"] = bool(firmware_updates.package_update(result))
                except (OSError, ValueError) as error:
                    package_error = error
                try:
                    release = self.check_firmware()
                except (OSError, ValueError) as firmware_error:
                    if package_error:
                        if str(package_error) == str(firmware_error):
                            raise package_error
                        raise ValueError(f"{package_error}\n\n{firmware_error}") from firmware_error
                    if not response["has_packages"]:
                        raise ValueError(f"K2 packages are up to date.\n\n{firmware_error}") from firmware_error
                    release = None
                if release:
                    response.update(self.software_details(release["id"]))
                elif package_error:
                    raise package_error
            else:
                release_id = request.get("release_id")
                if not isinstance(release_id, str) or not release_id or len(release_id) > 128:
                    raise ValueError("Invalid firmware release ID")
                if action == "update_details":
                    response.update(self.software_details(release_id))
                else:
                    self.install_software(request, release_id)
        except firmware_updates.FirmwareOfferChanged:
            # A stale signed offer is normal discovery, not an installation failure.
            # The replacement is reviewed and confirmed separately.
            with self.lock:
                self.firmware_state.pop("release", None)
                self.publish_update_state()
            try:
                release = self.check_firmware()
                if release:
                    response.update(self.software_details(release["id"]))
            except (OSError, ValueError):
                with self.lock:
                    self.firmware_check_requested = True
        except (OSError, ValueError) as error:
            response["error"] = str(error)[:512]
        finally:
            with self.lock:
                self.package_request_pending = False
                self.firmware_request_pending = False
                self.software_response = response
                self.software_pending = False
                self.notify_state()

    def software_details(self, release_id):
        release = self.firmware_state.get("release")
        if not release:
            document = firmware_updates.read_object(firmware_updates.RUNTIME / "available.json")
            release = document.get("release")
        elif not release.get("notes"):
            release = dict(release, notes=f"Platform {release.get('platform', '')}\nKernel {release.get('kernel', '')}")
        if not isinstance(release, dict) or release.get("id") != release_id:
            raise firmware_updates.FirmwareOfferChanged("The available release changed.")
        version, notes = release.get("version"), release.get("notes")
        if not isinstance(version, str) or not isinstance(notes, str) or not version:
            raise ValueError("Release details are unavailable")
        return {"release_id": release_id, "version": version[:80], **firmware_updates.release_notes(notes)}

    def serve(self, path):
        target = Path(path)
        if target.exists():
            # Refuse to unlink a different running server's socket.
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.connect(path)
            except OSError:
                target.unlink()
            else:
                raise RuntimeError("Native touchscreen service is already running")
            finally:
                probe.close()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(2)
        if self.software_summary.get("supported"):
            threading.Thread(target=self.follow_software, daemon=True).start()
            threading.Thread(target=self.follow_firmware, daemon=True).start()
        for function in (self.poll, self.stream):
            threading.Thread(target=function, daemon=True).start()
        try:
            while True:
                client, _ = server.accept()
                threading.Thread(
                    target=self.client, args=(client,), daemon=True
                ).start()
        finally:
            server.close()
            target.unlink(missing_ok=True)

    def client(self, connection):
        connection.settimeout(2)
        buffer = b""
        previous = ""
        last_warning = 0.0
        encoder = SnapshotEncoder(immutable_status=True)
        wake = WakeChannel()
        last_revision, last_build = None, 0.0
        with self.lock:
            self.listeners.add(wake)
        try:
            while True:
                with self.lock:
                    now = time.monotonic()
                    deadline = self.next_snapshot_deadline()
                    when = last_build + 0.2 if last_revision != self.state_revision else None
                    if deadline is not None:
                        when = min(when, deadline) if when is not None else deadline
                    timeout = max(0, when - now) if when is not None else None
                readable, _, _ = select.select([connection, wake.reader], [], [], timeout)
                command_received = connection in readable
                if wake.reader in readable:
                    wake.drain()
                selector_sections = set()
                if command_received:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    buffer += chunk
                    if len(buffer) > 262144:
                        raise ValueError("Oversize UI request")
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        try:
                            request = json.loads(line)
                            action = request.get("action")
                            if action == "boot_set":
                                selector_sections.add("boot_firmware")
                            elif action == "webui_set":
                                selector_sections.add("software_controls")
                            if action == "view":
                                with self.lock:
                                    self.view_client = connection
                            self.submit(request)
                        except action_policy.ActionBusy:
                            # A rapid second tap is rejected, not queued or
                            # promoted into a modal printer error.
                            with self.lock:
                                self.changed()
                        except Exception as error:
                            self.event("Request failed", str(error), modal=True)
                started, cpu_started = time.monotonic(), time.thread_time()
                with self.lock:
                    lock_wait = time.monotonic() - started
                    now = time.monotonic()
                    deadline = self.next_snapshot_deadline()
                    expired = deadline is not None and now >= deadline
                    if last_revision == self.state_revision and not expired and not selector_sections:
                        continue
                    if not command_received and last_revision is not None and not expired and now - last_build < 0.2:
                        continue
                    value = self.screen_snapshot()
                    last_revision, last_build = self.state_revision, now
                    snapshot_at = time.monotonic()
                    # The paired renderer receives only changed sections after
                    # the initial full state on every connection.
                    # A switcher has already moved locally. Echo the authoritative
                    # state even if the request was rejected or completed before encoding.
                    for section in selector_sections:
                        encoder.values.pop(section, None)
                    encoded = encoder.encode(value, immutable=(
                        "heaters", "slots", "axes", "availability", "prefs", "bed_screws", "materials",
                        "filament_activity", "refill", "wifi", "cartographer", "dxc2", "micro_swiss",
                    ), revisions={"files": self.file_generation, "events": self.history_id})
                # Routine events coalesce within 200 ms; quiet clients block.
                # Commands bypass coalescing and timers retain explicit deadlines.
                encoded_at = time.monotonic()
                if encoded is not None and (encoded != previous or selector_sections):
                    connection.sendall(encoded.encode() + b"\n")
                    previous = encoded
                elapsed = time.monotonic() - started
                if elapsed > 0.5 and time.monotonic() - last_warning >= 30:
                    print(
                        "screen snapshot slow: wall=%.3fs cpu=%.3fs lock=%.3fs snapshot=%.3fs encode=%.3fs send=%.3fs payload=%d"
                        % (
                            elapsed,
                            time.thread_time() - cpu_started,
                            lock_wait,
                            snapshot_at - started,
                            encoded_at - snapshot_at,
                            time.monotonic() - encoded_at,
                            len(encoded or ""),
                        ),
                        flush=True,
                    )
                    last_warning = time.monotonic()
        except (OSError, ValueError):
            pass
        finally:
            with self.lock:
                self.listeners.discard(wake)
                wake.close()
                if self.view_client is connection:
                    previous_subscription = self.display_demand()
                    self.visible_page = ""
                    self.refresh_display_subscription(previous_subscription)
                    self.view_client = None
                    self.notify_state()
            connection.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--socket", default="/tmp/k2-unlocked-screen.sock")
    args = parser.parse_args()
    service = Service(args.config)
    service.screen_power(True)
    service.serve(args.socket)


if __name__ == "__main__":
    main()
