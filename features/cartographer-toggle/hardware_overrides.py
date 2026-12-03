"""Switch the hardware overlays in a native K2 Unlocked config bundle."""

import os
import re
import stat
import tempfile
import time
from pathlib import Path

CONFIG_DIR = Path("/mnt/UDISK/.k2-unlocked/printer_data/config/printer/klipper")
SCANNER_COMMENT = "# k2-touchscreen-disabled: "
SECTION = re.compile(r"^[ \t]*\[([^\]]+)\]")
SCANNER_SECTION = re.compile(r"(?:mcu cartographer|cartographer(?: .+)?)\Z")


class Override:
    def __init__(self, name, config_dir=CONFIG_DIR):
        self.name = name
        self.printer = config_dir / "printer.cfg"
        self.path = config_dir / "printer-overrides.cfg"
        self.overlay = config_dir / (name + ".cfg")
        self.include = re.compile(
            r"^([ \t]*)(#[ \t]*)?(\[include[ \t]+"
            + re.escape(self.overlay.name)
            + r"\][ \t]*(?:[#;].*)?)$"
        )

    def read(self):
        if not self.overlay.is_file() or self.path.is_symlink():
            raise ValueError("Compatible hardware override is missing")
        if self.name == "micro-swiss-flowtech":
            with self.printer.open() as printer:
                if not printer.readline().startswith("# K2 Plus F008"):
                    raise ValueError("The Micro Swiss FlowTech overlay requires a K2 Plus")
        source = self.path.read_bytes()
        matches = [
            match
            for line in source.decode().splitlines()
            if (match := self.include.fullmatch(line))
        ]
        if len(matches) != 1:
            raise ValueError("Expected one hardware include in printer-overrides.cfg")
        return source, matches[0].group(2) is None

    def inspect(self):
        try:
            _, enabled = self.read()
            return {"available": True, "enabled": enabled}
        except (OSError, ValueError):
            return {"available": False}

    def render(self, source, enabled):
        lines = []
        scanner = False
        for original in source.decode().splitlines(keepends=True):
            line = original.removeprefix(SCANNER_COMMENT) if self.name == "cartographer" else original
            content = line.rstrip("\r\n")
            ending = line[len(content):]
            match = self.include.fullmatch(content)
            section = SECTION.match(content)
            if section:
                scanner = SCANNER_SECTION.fullmatch(section[1]) is not None
            if match:
                indent, _, include = match.groups()
                line = indent + ("" if enabled else "# ") + include + ending
            elif self.name == "cartographer" and scanner and not enabled:
                if content.strip() and not content.lstrip().startswith(("#", ";")):
                    line = SCANNER_COMMENT + line
            lines.append(line)
        return "".join(lines).encode()

    def replace(self, before, after):
        if self.path.is_symlink() or self.path.read_bytes() != before:
            raise RuntimeError("Printer overrides changed during the hardware switch")
        info = self.path.stat()
        fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".hardware-")
        try:
            with os.fdopen(fd, "wb") as handle:
                temp_info = os.fstat(handle.fileno())
                if (temp_info.st_uid, temp_info.st_gid) != (info.st_uid, info.st_gid):
                    os.fchown(handle.fileno(), info.st_uid, info.st_gid)
                os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
                handle.write(after)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def apply(self, enabled, mr, verify):
        source, previous = self.read()
        if previous is enabled:
            return
        active = mr.request("/printer/info").get("config_file")
        if not active or Path(active).resolve() != self.printer.resolve():
            raise ValueError("Klipper is not using the K2 Unlocked configuration bundle")
        updated = self.render(source, enabled)
        self.replace(source, updated)
        try:
            mr.request("/printer/firmware_restart", {})
            verify(enabled)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            try:
                self.replace(updated, source)
                mr.request("/printer/firmware_restart", {})
                verify(previous)
            except (OSError, RuntimeError, ValueError, KeyError) as recovery_error:
                raise RuntimeError(
                    f"Hardware change failed: {error}. Recovery failed: {recovery_error}"
                ) from recovery_error
            raise RuntimeError(f"Hardware change failed and was reverted: {error}") from error


def verify_ready(mr, name, enabled, *, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status = mr.query()
            motor = status.get("k2_motor_bus", {})
            settings = mr.settings()
            if name == "dxc2":
                retract = float(settings.get("box", {}).get("retract_length"))
                matches = (retract == 40) is enabled
            else:
                # The stock K2 Plus and FlowTech overlay share the same limit.
                matches = "max_temp" in settings.get("extruder", {})
            if (
                status.get("webhooks", {}).get("state") == "ready"
                and (not motor or motor.get("motors_ready") is True)
                and matches
            ):
                return
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.5)
    raise RuntimeError("Klipper did not load the requested hardware settings")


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


def tune_hotend(mr, settings):
    check_hotend_tune(mr, settings)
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

    deadline = time.monotonic() + 25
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
