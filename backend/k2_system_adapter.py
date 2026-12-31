"""Touchscreen-facing operations provided by the local K2 System service."""

from pathlib import PurePosixPath
from ipaddress import ip_interface
import re
import threading

from system_api import SystemAPI, SystemAPIError


class K2SystemAdapter:
    BRIDGE_SERVICE = "k2-creality-bridge"
    SSH_SERVICE = "dropbear"

    def __init__(self, api=None):
        self.api = api or SystemAPI()

    def _call(self, method, params=None, *, timeout=None):
        try:
            if timeout is not None:
                if params is None:
                    return self.api.call(method, timeout=timeout)
                return self.api.call(method, params, timeout=timeout)
            if params is None:
                return self.api.call(method)
            return self.api.call(method, params)
        except SystemAPIError as error:
            raise RuntimeError(str(error)) from error
        except (OSError, ValueError, RuntimeError) as error:
            raise RuntimeError("K2 System is unavailable. Try again in a moment.") from error

    def wifi_status(self):
        return self._call("wifi.status", timeout=2)

    def wifi_scan(self):
        return self._call("wifi.scan")

    def wifi_connect(self, ssid, password):
        return self._call("wifi.connect", {"ssid": ssid, "password": password},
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

    def patch_hardware(self, hardware_id, key, value, transaction=""):
        return self._call("hardware.patch", {"id": hardware_id, "key": key,
                                             "value": value, "transaction": transaction,
                                             "confirm": True}, timeout=20)

    def discard_hardware(self, transaction):
        return self._call("hardware.discard", {"transaction": transaction})

    def restart_klipper_service(self, transaction):
        return self._call("service.set", {"id": "k2-klipper", "action": "restart",
                                          "transaction": transaction}, timeout=50)

    def reboot(self):
        self._call("system.reboot", {"confirm": True}, timeout=30)

    def bridge_status(self):
        return self._service_status(self.BRIDGE_SERVICE, "Creality Bridge")

    def ssh_status(self):
        return self._service_status(self.SSH_SERVICE, "SSH")

    def _service_status(self, service, label):
        state = self._call("service.get", {"id": service}, timeout=3)
        if type(state.get("running")) is not bool or type(state.get("enabled")) is not bool:
            raise RuntimeError(f"K2 System returned an invalid {label} status.")
        return state

    def set_bridge_enabled(self, enabled):
        return self._set_service_enabled(self.BRIDGE_SERVICE, "Creality Bridge", enabled)

    def set_ssh_enabled(self, enabled):
        return self._set_service_enabled(self.SSH_SERVICE, "SSH", enabled)

    def _set_service_enabled(self, service, label, enabled):
        if type(enabled) is not bool:
            raise ValueError(f"Invalid {label} setting")
        before = self._service_status(service, label)
        actions = (["enable"] if enabled and not before["enabled"] else [])
        actions += (["start"] if enabled and not before["running"] else [])
        actions += (["stop"] if not enabled and before["running"] else [])
        actions += (["disable"] if not enabled and before["enabled"] else [])
        inverse = {"enable": "disable", "start": "stop", "stop": "start", "disable": "enable"}
        applied = []
        try:
            for action in actions:
                self._call("service.set", {"id": service, "action": action},
                           timeout=15)
                applied.append(action)
            after = self._service_status(service, label)
            if after["enabled"] is not enabled or after["running"] is not enabled:
                raise RuntimeError(f"{label} did not reach the requested state.")
            return after
        except RuntimeError as error:
            for action in reversed(applied):
                try:
                    self._call("service.set", {"id": service,
                                               "action": inverse[action]}, timeout=15)
                except RuntimeError as rollback_error:
                    raise RuntimeError(
                        f"{label} could not be restored after a failed change. "
                        "Check its service status."
                    ) from rollback_error
            raise error

    def boot_firmware(self, selected=None):
        choices = ("unlocked", "creality")
        if selected is None:
            result = self._call("boot.get", timeout=48)
        elif selected in choices:
            result = self._call("boot.set", {"id": selected}, timeout=48)
        else:
            raise ValueError("Choose K2 Unlocked or Creality.")
        if (result.get("id") not in choices or result.get("running") not in choices
                or (selected is not None and result["id"] != selected)):
            raise RuntimeError("K2 System could not verify the boot firmware.")
        return result["id"]

    def web_selection(self):
        selected = self._call("web.get", timeout=3).get("id")
        if selected not in ("fluidd", "mainsail"):
            raise RuntimeError("K2 System returned an invalid WebUI selection.")
        return selected

    def set_web_selection(self, selected):
        if selected not in ("fluidd", "mainsail"):
            raise ValueError("Choose Fluidd or Mainsail.")
        current = self.web_selection()
        if current == selected:
            return current
        result = self._call("web.set", {"id": selected}, timeout=15).get("id")
        if result != selected:
            raise RuntimeError("K2 System did not confirm the WebUI selection.")
        return self.web_selection()

    def factory_model(self):
        model = self._call("factory.model", timeout=2).get("model")
        if not isinstance(model, str) or not model.strip():
            raise RuntimeError("Invalid factory model")
        model = model.strip()
        return {"K2Plus": "K2 Plus", "K2Pro": "K2 Pro"}.get(model, model)

    def factory_serial(self):
        serial = self._call("factory.serial", timeout=2).get("serial")
        if not isinstance(serial, str) or not re.fullmatch(r"[0-9A-Fa-f]{14}", serial):
            raise RuntimeError("Invalid factory serial number")
        return serial

    def timezone(self):
        return self._call("timezone.get")["zone"]

    def set_timezone(self, zone):
        return self._call("timezone.set", {"zone": zone})["zone"]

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

    def timelapse(self, enabled=None, *, add_opening=None):
        if add_opening is not None:
            if enabled is not None or type(add_opening) is not bool:
                raise ValueError("Expected one time-lapse preference")
            return self._call("timelapse.set", {"add_opening": add_opening})
        if enabled is None:
            return self._call("timelapse.get")
        return self._call("timelapse.set", {"enabled": enabled})

    def export_logs(self, drive_id):
        return self._call("usb.logs", {"id": drive_id}, timeout=605)

    def export_usb(self, drive_id, kind, name):
        self._call("usb.export", {"id": drive_id, "kind": kind, "name": name},
                   timeout=50)

    def rfid_success_sound(self):
        # Older System packages and boards without a beeper are optional.
        try:
            self._call("sound.play", {"cue": "rfid_success"}, timeout=0.5)
        except RuntimeError:
            pass

    def set_backlight(self, *, percent=None, on=None):
        params = {"percent": percent} if percent is not None else {"on": on}
        self._call("backlight.set", params)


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
        # The service already owns a worker and the network reservation. Keep
        # both until K2 System finishes so another scan/join cannot overtake it.
        self.busy, self.message = True, "Scanning..."
        self.on_change()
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
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            self.networks = []
            self.message = str(error)
            raise
        finally:
            self.busy = False
            self.on_change()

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


