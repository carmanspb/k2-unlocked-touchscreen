"""Finalized recording reads, inline covers, and storage permissions."""

import copy
import io
import json
import unittest
import urllib.error
from unittest import mock

from PIL import Image, ImageChops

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
        self.assertEqual(self.s.snapshot()["recordings_refresh"], {"busy": False, "error": "", "revision": 1})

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

    def test_only_visible_covers_are_fetched_through_the_shared_thumbnail_worker(self):
        rows = [{"path": f"folder/clip {i}.mp4"} for i in range(20)]
        self.s.platform["recordings"] = rows
        self.s.visible_page = "recordings"
        self.s.selected_file = "part.gcode"
        self.s.platform["file_thumbnail"] = "print.png"
        jpeg = io.BytesIO()
        Image.new("RGB", (160, 90), "#337799").save(jpeg, format="JPEG")
        self.mr.read_bytes.return_value = (jpeg.getvalue(), 200)
        with mock.patch("service.threading.Thread"):
            self.s.submit({"action": "file_window", "first": 5, "count": 2})
        self.s.thumbnail_worker()
        self.assertEqual(
            [call.args[0] for call in self.mr.read_bytes.call_args_list],
            ["/server/files/timelapse/folder/clip%205.jpg", "/server/files/timelapse/folder/clip%206.jpg"],
        )
        previews = self.s.platform["recording_thumbnails"]
        self.assertEqual(set(previews), {rows[5]["path"], rows[6]["path"]})
        with Image.open(previews[rows[5]["path"]]) as image:
            self.assertEqual(image.size, (96, 60))
        self.assertEqual(self.s.selected_file, "part.gcode")
        self.assertEqual(self.s.platform["file_thumbnail"], "print.png")

    def test_missing_sidecar_falls_back_without_repeated_reads(self):
        rows = [{"path": "old.mp4"}]
        self.mr.read_bytes.side_effect = urllib.error.HTTPError("url", 404, "", {}, None)
        self.s.file_thumbnails(rows, recording=True)
        self.s.file_thumbnails(rows, recording=True)
        self.mr.read_bytes.assert_called_once()
        self.assertEqual(self.s.platform["recording_thumbnails"], {})

    def test_deleted_recording_invalidates_preview_during_read(self):
        rows = [{"path": "done.mp4"}]
        self.s.platform["recordings"] = rows

        def delete_during_read(*args):
            self.mr.request.return_value = []
            self.s.execute({"action": "recordings"})
            return "stale.png"

        with mock.patch.object(self.s, "list_thumbnail", side_effect=delete_during_read):
            self.s.file_thumbnails(rows, self.s.recording_generation, recording=True)
        self.assertEqual(self.s.platform["recordings"], [])
        self.assertEqual(self.s.platform.get("recording_thumbnails", {}), {})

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
                items, commands = self.render("recordings", [{"tap": [290, 120]}], data=data)
                actions = [i["action"] for i in items]
                self.assertFalse(any(action.startswith("file_open:") for action in actions))
                self.assertIn("route:recordings", actions)
                self.assertEqual(commands, [])
                delete = next(i for i in items if i["action"].startswith("file_delete:"))
                export = next(i for i in items if "export_recording" in i["action"])
                self.assertEqual(delete["enabled"], not operations)
                self.assertEqual(export["enabled"], not operations)

    def test_new_row_displays_cover_and_exports_directly_after_list_refresh(self):
        data = copy.deepcopy(self.data)
        data["platform"].update(recordings=[{"path": "old.mp4"}], usb={"mounted": True})
        newer = copy.deepcopy(data)
        newer["platform"]["recordings"].insert(0, {"path": "new.mp4"})
        newer["recordings_refresh"]["revision"] += 1
        self.render("recordings", data=newer)
        bounds = (110, 95, 213, 160)
        fallback = Image.open(self.path / "screen.ppm").crop(bounds)
        newer["platform"]["recording_thumbnails"] = {
            "new.mp4": str(test_native_ui.ROOT / "developer-tools/fixtures/assets/demo-part.png"),
        }
        items, commands = self.render(
            "recordings", pull() + [{"snapshot": newer}, {"tap": [650, 127]}], data=data
        )
        thumbnail = Image.open(self.path / "screen.ppm").crop(bounds)
        self.assertIsNotNone(ImageChops.difference(fallback, thumbnail).getbbox())
        self.assertFalse(any(i["action"].startswith("file_open:") for i in items))
        self.assertEqual(commands, [
            {"action": "recordings"}, {"action": "export_recording", "path": "new.mp4"}
        ])


def pull(*, start=122, distance=120, release=True):
    points = [start + distance * i // 10 for i in range(11)]
    steps = [{"queue_touch": [350, y, True]} for y in points]
    if release:
        steps.append({"queue_touch": [350, points[-1], False]})
    return steps


class PullRefreshUITests(unittest.TestCase):
    setUp = test_native_ui.NativeUI.setUp
    render = test_native_ui.NativeUI.render

    def test_both_lists_refresh_once_after_releasing_a_pull(self):
        for page, request in (
            ("files", {"action": "files", "source": "gcodes"}),
            ("recordings", {"action": "recordings"}),
        ):
            with self.subTest(page=page):
                items, _ = self.render(page)
                self.assertFalse(any(i["action"].startswith("refresh_") for i in items))
                _, commands = self.render(page, pull(release=False))
                self.assertEqual(commands, [])
                _, commands = self.render(page, pull())
                self.assertEqual(commands, [request])
                _, commands = self.render(page, pull(distance=22))
                self.assertEqual(commands, [])

    def test_pull_prompt_and_loading_share_a_row_above_each_list(self):
        sidebar = (0, 389, 84, 474)
        header = (103, 90, 776, 168)
        for page, request, row_action in (
            ("files", {"action": "files", "source": "gcodes"}, "file_open:"),
            ("recordings", {"action": "recordings"}, '{"action":"export_recording"'),
        ):
            with self.subTest(page=page):
                data = copy.deepcopy(self.data)
                data["platform"]["recordings"] = [{"path": "old.mp4"}]
                idle_items, _ = self.render(page, data=data)
                idle = Image.open(self.path / "screen.ppm").copy()
                _, commands = self.render(page, pull(release=False), data)
                armed = Image.open(self.path / "screen.ppm").copy()
                self.assertEqual(commands, [])
                _, commands = self.render(page, pull(), data)
                released = Image.open(self.path / "screen.ppm").copy()
                self.assertEqual(commands, [request])
                for screen in (armed, released):
                    self.assertIsNone(ImageChops.difference(idle.crop(sidebar), screen.crop(sidebar)).getbbox())
                    self.assertIsNotNone(ImageChops.difference(idle.crop(header), screen.crop(header)).getbbox())
                    self.assertEqual(screen.getpixel((490, 167)), idle.getpixel((490, 167)))
                    self.assertEqual(screen.getpixel((490, 168)), idle.getpixel((490, 168)))
                self.assertIsNotNone(ImageChops.difference(armed.crop(header), released.crop(header)).getbbox())

                busy = copy.deepcopy(data)
                busy[page + "_refresh"]["busy"] = True
                automatic, _ = self.render(page, data=busy)
                self.assertEqual(
                    next(i["rect"] for i in automatic if i["action"].startswith(row_action)),
                    next(i["rect"] for i in idle_items if i["action"].startswith(row_action)),
                )
                steps = pull() + [{"snapshot": busy}] + pull(start=202) + [{"advance_ms": 1000}]
                busy_items, commands = self.render(page, steps, data)
                self.assertEqual(commands, [request])
                idle_y = next(i["rect"][1] for i in idle_items if i["action"].startswith(row_action))
                busy_y = next(i["rect"][1] for i in busy_items if i["action"].startswith(row_action))
                self.assertEqual(busy_y - idle_y, 88)

    def test_long_lists_scroll_in_both_directions_while_refreshing(self):
        for page in ("files", "recordings"):
            with self.subTest(page=page):
                data = copy.deepcopy(self.data)
                data["files"] = [{"path": f"{n}.gcode"} for n in range(20)]
                data["platform"]["recordings"] = [{"path": f"{n}.mp4"} for n in range(20)]
                data[page + "_refresh"]["busy"] = True
                settle = [{"advance_ms": 1600}]
                scroll_down = pull(start=385, distance=-170) + settle
                scroll_up = pull(start=210, distance=90) + settle
                first_rows = []
                for steps in ([], scroll_down, scroll_down + scroll_up):
                    items, commands = self.render(page, steps, data)
                    self.assertEqual(commands, [])
                    # Recycled row containers change their child order. Track
                    # one file's position rather than the first physical widget.
                    path = "4.gcode" if page == "files" else "4.mp4"
                    first_rows.append(next(
                        item["rect"][1] for item in items
                        if item["action"].startswith("file_delete:")
                        and json.loads(item["action"].split(":", 1)[1])["path"] == path
                    ))
                top, down, up = first_rows
                self.assertLess(down, up)
                self.assertLess(up, top)

    def test_fast_empty_refresh_collapses_the_row_without_a_busy_snapshot(self):
        for page in ("files", "recordings"):
            with self.subTest(page=page):
                data = copy.deepcopy(self.data)
                data["files"] = []
                data["platform"]["recordings"] = []
                self.render(page, data=data)
                idle = Image.open(self.path / "screen.ppm").copy()
                complete = copy.deepcopy(data)
                complete[page + "_refresh"]["revision"] += 1
                self.render(page, pull() + [{"snapshot": complete}, {"advance_ms": 1000}], data)
                after = Image.open(self.path / "screen.ppm")
                self.assertIsNone(ImageChops.difference(idle, after).getbbox())

    def test_scroll_from_below_the_top_does_not_refresh(self):
        data = copy.deepcopy(self.data)
        data["files"] = [{"path": f"{n}.gcode"} for n in range(20)]
        scroll_down = pull(start=364, distance=-170)
        _, commands = self.render(
            "files", scroll_down + [{"advance_ms": 1600}] + pull(distance=310), data
        )
        self.assertEqual(commands, [])

    def test_pull_refreshes_even_an_empty_print_list(self):
        data = copy.deepcopy(self.data)
        data["files"] = []
        _, commands = self.render("files", pull(), data)
        self.assertEqual(commands, [{"action": "files", "source": "gcodes"}])
