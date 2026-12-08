"""Touchscreen-facing operations provided by the local K2 System service."""

from pathlib import PurePosixPath
from ipaddress import ip_interface
import threading

from system_api import SystemAPI, SystemAPIError


MESSAGES = {
    "busy": "Another system change is in progress. Try again in a few seconds.",
    "drive_changed": "The USB drive changed. Select it again.",
    "ambiguous_drive": "More than one USB drive is connected. Leave one drive connected and try again.",
    "drive_in_use": "The USB drive is in use. Stop using its files before ejecting or formatting it.",
    "drive_unmounted": "Mount the USB drive before exporting files.",
    "unsupported_drive": "This USB drive cannot be formatted as FAT32. Use a drive from 256 MB to 2 TB.",
    "confirmation_required": "Confirm the USB format before continuing.",
    "file_unavailable": "The selected file is no longer available in Moonraker.",
    "file_too_large": "The file is too large to export (512 MiB limit).",
    "operation_failed": "The system could not complete this change. Try again.",
    "not_connected": "Could not connect to this network. Try again.",
    "rollback_failed": "Wi-Fi settings could not be restored. Restart the printer before trying again.",
    "not_installed": "This hardware option is not installed on the printer.",
    "printer_busy": "Wait until the printer is ready and idle.",
    "rolled_back": "The hardware change failed and the previous configuration was restored.",
}


class K2SystemAdapter:
    def __init__(self, api=None):
        self.api = api or SystemAPI()

    def _call(self, method, params=None, *, invalid=None, timeout=None):
        try:
            if timeout is not None:
                if params is None:
                    return self.api.call(method, timeout=timeout)
                return self.api.call(method, params, timeout=timeout)
            if params is None:
                return self.api.call(method)
            return self.api.call(method, params)
        except SystemAPIError as error:
            if error.code == "rollback_failed" and method == "hardware.set":
                message = "The hardware change failed and the previous configuration could not be verified. Restart the printer before trying again."
            else:
                message = invalid if error.code == "invalid_params" else MESSAGES.get(error.code)
            raise RuntimeError(message or "The system could not complete this change. Try again.") from error
        except (OSError, ValueError, TimeoutError) as error:
            raise RuntimeError("K2 System is unavailable. Try again in a moment.") from error

    def wifi_status(self):
        return self._call("wifi.status", timeout=2)

    def wifi_scan(self):
        return self._call("wifi.scan")

    def wifi_connect(self, ssid, password):
        return self._call("wifi.connect", {"ssid": ssid, "password": password},
                          invalid="Check the network name and password, then try again.",
                          timeout=43)

    def ethernet_status(self):
        return self._call("ethernet.status", timeout=2)

    def hardware(self, hardware_id):
        try:
            return self._call("hardware.get", {"id": hardware_id})
        except RuntimeError as error:
            if isinstance(error.__cause__, SystemAPIError) and error.__cause__.code == "not_installed":
                return None
            raise

    def set_hardware(self, hardware_id, enabled):
        return self._call("hardware.set", {"id": hardware_id,
                                           "enabled": enabled, "confirm": True}, timeout=50)

    def timezone(self):
        return self._call("timezone.get")["zone"]

    def set_timezone(self, zone):
        return self._call("timezone.set", {"zone": zone}, invalid="This time zone is unavailable.")["zone"]

    def usb_drive(self):
        drive = self._call("usb.get")["drive"]
        if drive is None:
            return None
        return {"id": drive["id"], "dev": PurePosixPath(drive["device"]).name,
                "bytes": drive["bytes"], "gb": drive["bytes"] / 1e9,
                "model": "USB drive", "mounted": drive["mounted"]}

    def eject_usb(self, drive_id):
        self._call("usb.eject", {"id": drive_id})

    def format_usb(self, drive_id):
        self._call("usb.format", {"id": drive_id, "confirm": True}, timeout=50)

    def export_usb(self, drive_id, kind, name):
        self._call("usb.export", {"id": drive_id, "kind": kind, "name": name},
                   invalid="This file cannot be exported to USB.", timeout=50)

    def set_backlight(self, *, percent=None, on=None):
        params = {"percent": percent} if percent is not None else {"on": on}
        self._call("backlight.set", params, invalid="This brightness setting is unavailable.")


class Wifi:
    """Adapt the local K2 System Wi-Fi API to the touchscreen state."""

    def __init__(self, on_change=None, api=None):
        self.on_change = on_change or (lambda: None)
        self.system = K2SystemAdapter(api)
        self.networks = []
        self.busy = False
        self.message = ""

    def status(self):
        try:
            state = self.system.wifi_status()
            addresses = [ip_interface(value) for value in state.get("addresses") or []]
            address = next((str(item.ip) for item in addresses if item.version == 4), "")
            result = {
                "wpa_state": state.get("state", ""),
                "ssid": state.get("ssid", ""),
                "ip_address": address,
            }
            if type(state.get("rssi")) is int:
                result["rssi"] = str(state["rssi"])
            return result
        except (OSError, ValueError, RuntimeError):
            return {}

    def scan(self):
        self.busy, self.message = True, "Scanning..."
        self.on_change()

        def run():
            try:
                result = self.system.wifi_scan()
                best = {}
                for network in result["networks"]:
                    ssid = network["ssid"]
                    signal = network["signal"]
                    secured = any(flag in network["flags"] for flag in ("WPA", "WEP", "SAE"))
                    if ssid and (ssid not in best or signal > best[ssid][1]):
                        best[ssid] = (ssid, signal, secured)
                self.networks = sorted(best.values(), key=lambda network: -network[1])
                self.message = "%d networks found" % len(self.networks)
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                self.networks = []
                self.message = "Scan failed: %s" % error
            finally:
                self.busy = False
                self.on_change()

        threading.Thread(target=run, daemon=True).start()

    def connect(self, ssid, password, on_done=None):
        self.busy, self.message = True, "Connecting to %s..." % ssid
        self.on_change()

        def run():
            connected = False
            try:
                result = self.system.wifi_connect(ssid, password)
                connected = result.get("connected") is True
                if connected:
                    address = result.get("address")
                    self.message = (
                        "Connected to %s (%s)" % (ssid, address)
                        if address
                        else "Joined %s; no IP address yet" % ssid
                    )
                else:
                    self.message = "Could not join %s" % ssid
            except RuntimeError as error:
                self.message = str(error)
            except (OSError, ValueError):
                self.message = "Connection failed. Try again."
            finally:
                self.busy = False
                if on_done:
                    on_done(connected)
                self.on_change()

        threading.Thread(target=run, daemon=True).start()


class Network:
    """Read Ethernet link and address from K2 System."""

    def __init__(self, api=None):
        self.system = K2SystemAdapter(api)

    def status(self):
        result = {"interfaces": {}}
        try:
            ethernet = self.system.ethernet_status()
            link = ethernet.get("link")
            addresses = ethernet.get("addresses")
            if type(link) is not bool or not isinstance(addresses, list):
                return result
            address = ""
            if link:
                for value in addresses:
                    if not isinstance(value, str):
                        continue
                    try:
                        item = ip_interface(value)
                    except ValueError:
                        continue
                    if item.version == 4:
                        address = str(item.ip)
                        break
            result["interfaces"]["ethernet"] = {"link": link, "address": address}
        except (OSError, ValueError, RuntimeError, TypeError):
            pass
        return result


