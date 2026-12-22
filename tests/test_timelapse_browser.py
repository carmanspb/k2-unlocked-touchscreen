"""Finalized recording reads, file selection, and storage permissions."""

import copy
import io
import unittest
from unittest import mock

from PIL import Image

import action_policy
import test_native_ui
import test_service


class RecordingServiceTests(unittest.TestCase):
    setUp = test_service.ServiceTests.setUp

    def test_refresh_coalesces_and_keeps_only_published_videos(self):
        self.s.platform["recordings"] = [{"path": "old.mp4"}]
        rows = [
            {"path": "new.mp4", "modified": 3},
            {"path": "new.jpg", "modified": 2},
            {"path": "scratch/job.h264", "modified": 1},
            {"path": "older.mkv", "modified": 0},
        ]
        self.mr.request.return_value = rows
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "recordings"})
            self.s.submit({"action": "recordings"})
            self.assertTrue(self.s.snapshot()["recordings_refresh"]["busy"])
            self.assertEqual(self.s.platform["recordings"], [{"path": "old.mp4"}])
            thread.assert_called_once()
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertEqual(self.s.platform["recordings"], [rows[0], rows[3]])
        self.assertFalse(self.s.snapshot()["recordings_refresh"]["busy"])

    def test_file_notification_refreshes_visible_recordings(self):
        self.s.visible_page = "recordings"
        self.mr.request.return_value = [{"path": "new.mp4"}]
        with mock.patch("service.threading.Thread") as thread:
            self.s.filelist_changed({
                "item": {"root": "timelapse", "path": "new.mp4"},
                "action": "create_file",
            })
            thread.assert_called_once()
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertEqual(self.s.platform["recordings"], [{"path": "new.mp4"}])

    def test_cover_read_preserves_print_selection_and_ignores_late_result(self):
        first, second = "subfolder/first clip.mp4", "second.mp4"
        self.s.platform["recordings"] = [{"path": first}, {"path": second}]
        self.s.selected_file = "part.gcode"
        self.s.platform["file_thumbnail"] = "print.png"
        jpeg = io.BytesIO()
        Image.new("RGB", (160, 90), "#337799").save(jpeg, format="JPEG")
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "recording", "path": first, "preview_id": 1})
            first_request = thread.call_args.kwargs["args"]
            self.s.submit({"action": "recording", "path": second, "preview_id": 2})
            second_request = thread.call_args.kwargs["args"]
        self.mr.read_bytes.return_value = (jpeg.getvalue(), 200)
        self.s.run_operation(*second_request)
        self.s.run_operation(*first_request)
        self.mr.read_bytes.assert_called_once()
        self.assertEqual(self.mr.read_bytes.call_args.args[0], "/server/files/timelapse/second.jpg")
        self.assertEqual(self.s.recording_read["preview_id"], 2)
        self.assertEqual(self.s.recording_read["path"], second)
        self.assertFalse(self.s.recording_read["busy"])
        self.assertTrue(self.s.platform["recording_thumbnail"].endswith(".png"))
        self.assertEqual(self.s.selected_file, "part.gcode")
        self.assertEqual(self.s.platform["file_thumbnail"], "print.png")

    def test_deleted_recording_invalidates_preview_during_read(self):
        self.s.platform["recordings"] = [{"path": "done.mp4"}]
        with mock.patch("service.threading.Thread") as thread:
            self.s.submit({"action": "recording", "path": "done.mp4", "preview_id": 1})
            request = thread.call_args.kwargs["args"]

        def delete_during_read(*args):
            self.mr.request.return_value = []
            self.s.execute({"action": "recordings"})
            return "stale.png"

        with mock.patch.object(self.s, "browser_thumbnail", side_effect=delete_during_read):
            self.s.run_operation(*request)
        self.assertEqual(self.s.platform["recordings"], [])
        self.assertEqual(self.s.recording_read["path"], "")
        self.assertNotIn("recording_thumbnail", self.s.platform)

    def test_export_rechecks_mounted_drive_and_recording(self):
        self.mr.request.return_value = [{"path": "done.mp4"}]
        request = {"action": "export_recording", "path": "done.mp4"}
        with mock.patch.object(self.s, "system") as system:
            system.usb_drive.return_value = {"id": "fixture", "mounted": False}
            with self.assertRaisesRegex(RuntimeError, "Mount a USB drive"):
                self.s.execute(request)
            system.usb_drive.return_value["mounted"] = True
            with self.assertRaisesRegex(ValueError, "no longer available"):
                self.s.execute(dict(request, path="scratch.mp4"))
            system.export_usb.assert_not_called()
            self.s.execute(request)
            system.export_usb.assert_called_once_with("fixture", "timelapse", "done.mp4")


class RecordingUITests(unittest.TestCase):
    setUp = test_native_ui.NativeUI.setUp
    render = test_native_ui.NativeUI.render

    def test_browse_during_print_pause_and_storage_operation(self):
        data = copy.deepcopy(self.data)
        data["platform"].update(recordings=[{"path": "done.mp4"}], usb={"mounted": True})
        for state, operations in (
            ("standby", []),
            ("printing", []),
            ("paused", []),
            ("standby", [{"action": "usb_format", "resources": ["storage"], "label": "Formatting USB"}]),
        ):
            with self.subTest(state=state, operations=operations):
                data["status"]["print_stats"]["state"] = state
                data["availability"] = action_policy.availability(data["status"], True, operations)
                items, _ = self.render("recordings", data=data)
                row = next(i for i in items if i["action"].startswith("file_open:"))
                self.assertTrue(row["enabled"])
                delete = next(i for i in items if i["action"].startswith("file_delete:"))
                self.assertEqual(delete["enabled"], not operations)
                detail, commands = self.render("recordings", [row["action"]], data=data)
                export = next(i for i in detail if 'export_recording' in i["action"])
                self.assertEqual(export["enabled"], not operations)
                self.assertEqual(commands, [{"action": "recording", "path": "done.mp4"}])
                self.assertFalse(any(i["action"] == "review_mapping" for i in detail))

    def test_refresh_and_return_from_detail_use_same_recording_list(self):
        data = copy.deepcopy(self.data)
        data["platform"]["recordings"] = [{"path": "old.mp4"}]
        newer = copy.deepcopy(data)
        newer["platform"]["recordings"].append({"path": "new.mp4"})
        row = 'file_open:{"action":"recording","path":"new.mp4"}'
        items, commands = self.render("recordings", [
            "refresh_recordings", {"snapshot": newer}, row, "back"
        ], data=data)
        self.assertIn(row, {i["action"] for i in items})
        self.assertEqual(commands, [
            {"action": "recordings"}, {"action": "recording", "path": "new.mp4"}
        ])
