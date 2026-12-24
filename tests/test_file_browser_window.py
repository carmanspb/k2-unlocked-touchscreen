"""Bounded file widgets preserve scrolling, row actions and live previews."""

import copy
import json
import unittest

from PIL import Image

import test_native_ui


@unittest.skipUnless(test_native_ui.BINARY.exists(), "Build the native application before UI tests")
class FileBrowserWindow(unittest.TestCase):
    setUp = test_native_ui.NativeUI.setUp
    render = test_native_ui.NativeUI.render

    def files(self, count=1000, recording=False):
        data = copy.deepcopy(self.data)
        rows = [{"path": f"folder/part-{i:05}.{'mp4' if recording else 'gcode'}",
                 "modified": 1700000000 + i, "size": 12345} for i in range(count)]
        if recording:
            data["platform"]["recordings"] = rows
        else:
            data["files"] = rows
        return data

    @staticmethod
    def drag():
        return ([{"queue_touch": [400, y, True]} for y in range(430, 119, -20)]
                + [{"queue_touch": [400, 130, False]}])

    @staticmethod
    def open_rows(items):
        return [item for item in items if item["action"].startswith("file_open:")]

    def test_large_list_builds_only_a_bounded_window(self):
        items, commands = self.render("files", data=self.files())
        rows = self.open_rows(items)
        self.assertGreaterEqual(len(rows), 5)
        self.assertLessEqual(len(rows), 8)
        self.assertEqual(json.loads(rows[0]["action"].split(":", 1)[1])["path"],
                         "folder/part-00000.gcode")
        self.assertFalse(commands)

    def test_scrolling_recycles_rows_and_keeps_the_clicked_path(self):
        data = self.files()
        actions = self.drag() * 5 + [{"advance_ms": 400}]
        items, commands = self.render("files", actions, data=data)
        rows = self.open_rows(items)
        self.assertLessEqual(len(rows), 8)
        paths = [json.loads(row["action"].split(":", 1)[1])["path"] for row in rows]
        self.assertTrue(any(int(path.split("-")[-1].split(".")[0]) > 8 for path in paths))
        visible = next(row for row in rows if 100 <= row["rect"][1] <= 370)
        x, y, width, height = visible["rect"]
        _, commands = self.render("files", actions + [{"tap": [x + width // 2, y + height // 2]}], data=data)
        expected = json.loads(visible["action"].split(":", 1)[1])["path"]
        self.assertTrue(any(command.get("action") == "file" and command.get("path") == expected
                            for command in commands))

    def test_thumbnail_update_during_drag_keeps_scrolling_and_refreshes_visible_image(self):
        data = self.files(100)
        image = self.path / "thumb.png"
        Image.new("RGBA", (96, 60), (255, 40, 10, 255)).save(image)
        changed = copy.deepcopy(data)
        changed["platform"]["file_thumbnails"] = {data["files"][5]["path"]: str(image)}
        actions = self.drag()[:5] + [{"snapshot": changed}] + self.drag()[5:]
        before, _ = self.render("files", self.drag()[:5] + [{"snapshot": data}] + self.drag()[5:], data=data)
        items, _ = self.render("files", actions, data=data)
        rows = self.open_rows(items)
        self.assertLessEqual(len(rows), 8)
        self.assertTrue(any(row["rect"][1] < 90 for row in rows))
        self.assertEqual({row["action"]: row["rect"] for row in rows},
                         {row["action"]: row["rect"] for row in self.open_rows(before)})
        with Image.open(self.path / "screen.ppm") as screen:
            pixels = screen.tobytes()
            self.assertGreater(sum(1 for red, green, blue in zip(pixels[::3], pixels[1::3], pixels[2::3])
                                   if red > 220 and green < 80 and blue < 60), 100)

    def test_refresh_to_shorter_list_clamps_scroll_and_drops_old_actions(self):
        data = self.files(100)
        short = self.files(2)
        items, _ = self.render("files", self.drag() * 4 + [{"snapshot": short}], data=data)
        rows = self.open_rows(items)
        self.assertEqual(len(rows), 2)
        self.assertLessEqual(abs(rows[0]["rect"][1] - 90), 1)
        self.assertEqual(rows[1]["rect"][1] - rows[0]["rect"][1], 88)

    def test_recordings_keep_export_and_delete_actions_in_bounded_window(self):
        data = self.files(1000, recording=True)
        items, _ = self.render("recordings", self.drag() * 4, data=data)
        exports = [json.loads(item["action"]) for item in items
                   if item["action"].startswith('{"action":"export_recording"')]
        self.assertGreater(len(exports), 0)
        self.assertLessEqual(len(exports), 8)
        self.assertTrue(any(int(item["path"].split("-")[-1].split(".")[0]) > 8
                            for item in exports))
        deletes = [json.loads(item["action"].split(":", 1)[1])["path"] for item in items
                   if item["action"].startswith("file_delete:")]
        self.assertEqual(sorted(deletes), sorted(item["path"] for item in exports))

    def test_end_of_list_and_reverse_scrolling_keep_all_entries_reachable(self):
        data = self.files(40)
        actions = self.drag() * 15 + [{"advance_ms": 400}]
        items, _ = self.render("files", actions, data=data)
        rows = self.open_rows(items)
        self.assertLessEqual(len(rows), 8)
        last = next(row for row in rows if 'part-00039.gcode' in row["action"])
        self.assertLessEqual(last["rect"][1] + last["rect"][3], 470)
        reverse = ([{"queue_touch": [400, y, True]} for y in range(130, 431, 20)]
                   + [{"queue_touch": [400, 430, False]}])
        # Stop before a new gesture starts at the top (which correctly means
        # pull-to-refresh), then allow both inertia and elastic recovery to end.
        items, _ = self.render("files", actions + reverse * 11 + [{"advance_ms": 400}] * 3, data=data)
        first = next(row for row in self.open_rows(items) if 'part-00000.gcode' in row["action"])
        self.assertLessEqual(abs(first["rect"][1] - 90), 1)

    def test_return_from_preview_preserves_the_scrolled_window(self):
        data = self.files(100)
        actions = self.drag() * 5 + [{"advance_ms": 400}]
        items, _ = self.render("files", actions, data=data)
        visible = next(row for row in self.open_rows(items) if 100 <= row["rect"][1] <= 370)
        returned, _ = self.render("files", actions + [visible["action"], "back"], data=data)
        self.assertEqual({row["action"]: row["rect"] for row in self.open_rows(returned)},
                         {row["action"]: row["rect"] for row in self.open_rows(items)})

    def test_thumbnail_arriving_between_press_and_release_keeps_the_file_target(self):
        data = self.files(100)
        image = self.path / "thumb.png"
        Image.new("RGBA", (96, 60), (255, 40, 10, 255)).save(image)
        changed = copy.deepcopy(data)
        changed["platform"]["file_thumbnails"] = {data["files"][0]["path"]: str(image)}
        _, commands = self.render("files", [
            {"queue_touch": [300, 130, True]}, {"snapshot": changed},
            {"queue_touch": [300, 130, False]}], data=data)
        self.assertEqual([command["path"] for command in commands if command["action"] == "file"],
                         [data["files"][0]["path"]])

    def test_replaced_listing_during_drag_discards_old_nodes_and_actions(self):
        data = self.files(100)
        changed = copy.deepcopy(data)
        changed["files"] = list(reversed(data["files"][50:]))
        actions = self.drag()[:5] + [{"snapshot": changed}] + self.drag()[5:]
        items, commands = self.render("files", actions, data=data)
        self.assertFalse(commands)
        paths = {json.loads(row["action"].split(":", 1)[1])["path"] for row in self.open_rows(items)}
        self.assertTrue(paths)
        self.assertTrue(paths <= {item["path"] for item in changed["files"]})
