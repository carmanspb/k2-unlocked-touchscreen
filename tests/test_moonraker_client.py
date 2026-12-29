"""Moonraker transport policies shared by every touchscreen request."""

import http.client
import http.server
import threading
import time
import configparser
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from moonraker_client import Moonraker, MoonrakerTimeouts, DEFAULT_TIMEOUTS


class MoonrakerClientTests(unittest.TestCase):
    def setUp(self):
        self.client = Moonraker("http://localhost:7125")
        self.response = mock.MagicMock()
        self.response.__enter__.return_value = self.response
        self.response.read.return_value = json.dumps({"result": {"ok": True}}).encode()

    def test_reads_and_quick_changes_have_central_timeout(self):
        with mock.patch("moonraker_client.urllib.request.urlopen", return_value=self.response) as open_url:
            self.client.request("/printer/objects/query?webhooks")
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.read)
            self.client.request("/printer/objects/query", {"objects": {"print_stats": None}})
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.quick_setting)

    def test_restart_save_config_and_calibration_use_their_configured_limits(self):
        with mock.patch("moonraker_client.urllib.request.urlopen", return_value=self.response) as open_url:
            self.client.request("/printer/restart", {})
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.restart)
            self.client.run_gcode("SAVE_CONFIG")
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.restart)
            self.client.request("/printer/print/cancel", {})
            self.assertIsNone(open_url.call_args.kwargs["timeout"])
            self.client.request("/printer/print/start", {"filename": "part.gcode"})
            self.assertIsNone(open_url.call_args.kwargs["timeout"])
            self.client.run_gcode("PID_CALIBRATE HEATER=extruder TARGET=200")
            self.assertIsNone(open_url.call_args.kwargs["timeout"])

    def test_lost_restart_response_does_not_claim_restart_failed(self):
        with mock.patch("moonraker_client.urllib.request.urlopen",
                        side_effect=http.client.RemoteDisconnected("closed")):
            self.assertEqual(self.client.request("/printer/restart", {}), {})
            self.assertEqual(self.client.run_gcode("SAVE_CONFIG"), {})
            with self.assertRaises(http.client.RemoteDisconnected):
                self.client.run_gcode("G28")
        with mock.patch("moonraker_client.urllib.request.urlopen",
                        side_effect=TimeoutError("timed out")):
            self.assertEqual(self.client.request("/printer/firmware_restart", {}), {})
            self.assertEqual(self.client.run_gcode("SAVE_CONFIG"), {})
        rejected = urllib.error.HTTPError(
            "http://localhost:7125/printer/restart", 500, "rejected", {},
            io.BytesIO(b'{"error":{"message":"Klipper rejected restart"}}'),
        )
        with mock.patch("moonraker_client.urllib.request.urlopen", side_effect=rejected):
            with self.assertRaisesRegex(RuntimeError, "Klipper rejected restart"):
                self.client.request("/printer/restart", {})

    def test_delayed_start_response_outlives_quick_setting_timeout(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                time.sleep(.08)  # Longer than the quick-setting deadline.
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"result":"ok"}')

            def log_message(self, *args):
                pass

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = Moonraker(f"http://127.0.0.1:{server.server_port}",
                                   MoonrakerTimeouts(quick_setting=.02))
                self.assertEqual(client.request("/printer/print/start", {"filename": "part.gcode"}), "ok")
                self.assertEqual(requests, [("/printer/print/start", {"filename": "part.gcode"})])
            finally:
                server.shutdown()
                thread.join()

    def test_file_reads_share_transport_and_media_timeout(self):
        self.response.status = 206
        self.response.read.return_value = b"preview"
        with mock.patch("moonraker_client.urllib.request.urlopen", return_value=self.response) as open_url:
            self.assertEqual(self.client.read_bytes("/server/files/gcodes/a.gcode", limit=20),
                             (b"preview", 206))
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.read)
            self.assertEqual(self.client.read_bytes("/server/files/gcodes/a.png", limit=20, media=True),
                             (b"preview", 206))
            self.assertEqual(open_url.call_args.kwargs["timeout"], DEFAULT_TIMEOUTS.media)

    def test_configured_timeouts_apply_to_every_request_type(self):
        config = configparser.ConfigParser()
        config.read_string("[moonraker_timeouts]\nread: 4\nquick_setting: 6\nmedia: 7\nrestart: 125\n"
                           "startup: 130\nlong_command: 45\n")
        client = Moonraker("http://localhost:7125", MoonrakerTimeouts.from_config(config))
        with mock.patch("moonraker_client.urllib.request.urlopen", return_value=self.response) as open_url:
            client.request("/printer/objects/query?webhooks")
            self.assertEqual(open_url.call_args.kwargs["timeout"], 4)
            client.request("/printer/objects/query", {"objects": {"print_stats": None}})
            self.assertEqual(open_url.call_args.kwargs["timeout"], 6)
            client.request("/printer/restart", {})
            self.assertEqual(open_url.call_args.kwargs["timeout"], 125)
            client.run_gcode("SAVE_CONFIG")
            self.assertEqual(open_url.call_args.kwargs["timeout"], 125)
            client.run_gcode("G28")
            self.assertEqual(open_url.call_args.kwargs["timeout"], 45)
            client.request("/printer/print/start", {"filename": "part.gcode"})
            self.assertEqual(open_url.call_args.kwargs["timeout"], 45)
            client.read_bytes("/server/files/gcodes/a.png", limit=20, media=True)
            self.assertEqual(open_url.call_args.kwargs["timeout"], 7)
        with self.assertRaisesRegex(ValueError, "Invalid Moonraker timeout"):
            bad = configparser.ConfigParser()
            bad.read_string("[moonraker_timeouts]\nrestart: 0\n")
            MoonrakerTimeouts.from_config(bad)

    def test_usb_upload_uses_same_client_and_configured_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "part.gcode"
            source.write_bytes(b"G28\n")
            response = mock.Mock(status=200)
            response.read.return_value = b'{"result":{"item":{"path":"usb_imports/part.gcode"}}}'
            with mock.patch("moonraker_client.http.client.HTTPConnection") as create:
                create.return_value.getresponse.return_value = response
                result = self.client.upload_file(source, "part.gcode")
            self.assertEqual(result, "usb_imports/part.gcode")
            create.assert_called_once_with("localhost", 7125,
                                           timeout=DEFAULT_TIMEOUTS.upload)
            create.return_value.putrequest.assert_called_once_with(
                "POST", "/server/files/upload"
            )
