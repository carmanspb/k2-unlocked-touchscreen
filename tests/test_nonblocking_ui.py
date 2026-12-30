"""End-to-end native widgets driven by the same backend action contract."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import copy

# Only reuse fixture/render helpers, not the base class's test methods.
import unittest

import action_policy
import test_native_ui
from PIL import Image


class FlowTests(unittest.TestCase):
    setUp = test_native_ui.NativeUI.setUp
    render = test_native_ui.NativeUI.render

    def active(self, action):
        data = copy.deepcopy(self.data)
        spec = action_policy.describe({"action": action})
        operation = {
            "id": 1,
            "action": action,
            "label": spec.label,
            "resources": sorted(spec.resources),
            "interrupt": False,
            "detail": "Current operation",
        }
        data["operation"] = operation
        data["operations"] = [operation]
        data["availability"] = action_policy.availability(
            data["status"], True, data["operations"]
        )
        return data

    def test_homing_keeps_motion_visible_disabled_and_navigation_live(self):
        data = self.active("home")
        items, commands = self.render("move", data=data)
        for item in items:
            if item["action"].startswith(("jog:", "position:")):
                self.assertFalse(item["enabled"])
            if item["action"].startswith("route:"):
                self.assertTrue(item["enabled"])
        self.assertTrue(
            any(i["action"] == "route:history" and i["rect"][1] >= 391 for i in items)
        )
        items, commands = self.render("move", [{"tap": [490, 48]}], data=data)
        self.assertTrue(any(i["action"] == "load" for i in items))
        self.assertFalse(next(i for i in items if i["action"] == "load")["enabled"])
        self.assertEqual(commands, [])
        items, commands = self.render("move", ["jog:X:1"], data=data)
        self.assertEqual(commands, [])

    def test_filament_operation_locks_nozzle_but_not_bed(self):
        data = self.active("load")
        items, _ = self.render("heat", data=data)
        by_action = {i["action"]: i for i in items}
        self.assertFalse(by_action["temperature:extruder"]["enabled"])
        self.assertTrue(by_action["temperature:heater_bed"]["enabled"])
        _, commands = self.render("fans", [{"tap": [500, 150]}], data=data)
        self.assertEqual(commands, [])
        _, commands = self.render("fans", [{"tap": [500, 276]}], data=data)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0]["fan"], "side")

    def test_completion_restores_controls_without_changing_current_tab(self):
        active = self.active("home")
        done = copy.deepcopy(self.data)
        done["operation"] = None
        done["operations"] = []
        done["availability"] = action_policy.availability(done["status"], True, [])
        items, commands = self.render("move", [{"snapshot": done}], data=active)
        self.assertTrue(next(i for i in items if i["action"] == "jog:X:1")["enabled"])
        self.assertFalse(
            any(i["action"] == "route:history" and i["rect"][1] >= 391 for i in items)
        )
        self.assertEqual(commands, [])
        done["results"] = [
            {"id": 2, "action": "temperature", "success": True},
            {"id": 1, "action": "slot_save", "success": True},
        ]
        items, commands = self.render("files", [{"snapshot": done}], data=active)
        self.assertTrue(any(i["action"].startswith("file_open:") for i in items))
        self.assertTrue(all(c["action"] == "files" for c in commands))

    def test_accepted_save_does_not_prompt_to_discard_while_navigating(self):
        active = self.active("slot_save")
        active["operation"]["slot"] = "D"
        actions = [
            "edit_slot",
            "route:colors",
            "color:800080",
            {"snapshot": active},
            "route:files",
        ]
        items, commands = self.render("filament", actions, data=self.data)
        self.assertFalse(any(i["action"] == "confirmed" for i in items))
        self.assertTrue(any(i["action"].startswith("file_open:") for i in items))
        self.assertTrue(all(c["action"] == "files" for c in commands))

    def test_activity_animation_survives_unchanged_live_snapshots(self):
        data = self.active("home")
        self.render("heat", data=data)
        first = Image.open(self.path / "screen.ppm").crop((20, 400, 68, 435)).copy()
        self.render("heat", [{"snapshot": data} for _ in range(15)], data=data)
        later = Image.open(self.path / "screen.ppm").crop((20, 400, 68, 435))
        self.assertNotEqual(first.tobytes(), later.tobytes())

    def test_open_temperature_dialog_tracks_resource_locks(self):
        active = self.active("load")
        items, _ = self.render(
            "home", ["temperature:extruder", {"snapshot": active}], data=self.data
        )
        self.assertFalse(next(i for i in items if i["action"] == "temp_set")["enabled"])
        self.assertFalse(
            next(i for i in items if i["action"] == "temp_input")["enabled"]
        )
        items, _ = self.render(
            "home",
            ["temperature:extruder", {"snapshot": active}, {"snapshot": self.data}],
            data=self.data,
        )
        self.assertTrue(next(i for i in items if i["action"] == "temp_set")["enabled"])

    def test_resource_unlock_does_not_enable_invalid_numeric_value(self):
        active = self.active("load")
        actions = [
            "temperature:extruder",
            "temp_input",
            "number:3",
            "number:5",
            "number:1",
            {"snapshot": active},
            {"snapshot": self.data},
        ]
        items, commands = self.render("home", actions, data=self.data)
        self.assertFalse(
            next(i for i in items if i["action"] == "number:Set")["enabled"]
        )
        self.assertEqual(commands, [])

    def test_footer_buttons_use_larger_fixed_geometry(self):
        items, _ = self.render("file")
        for action in ("back", "review_mapping"):
            footers = [i for i in items if i["action"] == action and i["rect"][1] > 380]
            self.assertEqual(len(footers), 1)
            self.assertGreaterEqual(footers[0]["rect"][2], 296)
            self.assertGreaterEqual(footers[0]["rect"][3], 64)

    def test_present_spools_and_empty_extruder_are_different_states(self):
        data = copy.deepcopy(self.data)
        data["status"]["k2_cfs"]["active_slot"] = None
        data["status"]["filament_switch_sensor filament_sensor"][
            "filament_detected"
        ] = False
        data["availability"] = action_policy.availability(data["status"], True, [])
        items, commands = self.render("filament", data=data)
        self.assertTrue(next(i for i in items if i["action"] == "load")["enabled"])
        self.assertFalse(next(i for i in items if i["action"] == "unload")["enabled"])
        _, commands = self.render("filament", ["load"], data=data)
        self.assertEqual(commands, [{"action": "load", "slot": "A"}])

    def test_filament_controls_enable_when_print_pauses(self):
        printing = copy.deepcopy(self.data)
        printing["status"]["print_stats"]["state"] = "printing"
        printing["availability"] = action_policy.availability(printing["status"], True, [])
        paused = copy.deepcopy(printing)
        paused["status"]["print_stats"]["state"] = "paused"
        paused["status"]["print_watch"] = {"paused_service": "motion"}
        paused["availability"] = action_policy.availability(paused["status"], True, [])
        requests = ({"action": "load", "slot": "D"}, {"action": "unload"})
        for expected in requests:
            action = expected["action"]
            with self.subTest(action=action):
                _, commands = self.render(
                    "filament", [action, {"snapshot": paused}, action], data=printing
                )
                self.assertEqual(commands, [expected])

    def test_paused_print_allows_editing_only_unassigned_slots(self):
        data = copy.deepcopy(self.data)
        data["status"]["print_stats"]["state"] = "paused"
        data["status"]["k2_cfs"]["print_locked_slots"] = ["D"]
        data["availability"] = action_policy.availability(data["status"], True, [])
        items, commands = self.render("filament", ["rfid_details", "save_slot"], data=data)
        self.assertTrue(any(item["action"] == "cancel_edit" for item in items))
        self.assertFalse(any(item["action"] == "save_slot" for item in items))
        self.assertEqual(commands, [])
        items, _ = self.render("filament", ["slot:A", "edit_slot"], data=data)
        self.assertTrue(any(item["action"] == "save_slot" and item["enabled"] for item in items))
        assigned = copy.deepcopy(data)
        assigned["status"]["k2_cfs"]["print_locked_slots"].append("A")
        assigned["availability"] = action_policy.availability(assigned["status"], True, [])
        items, commands = self.render("filament", [
            "slot:A", "edit_slot", {"snapshot": assigned}, "save_slot",
        ], data=data)
        self.assertFalse(any(item["action"] == "save_slot" for item in items))
        self.assertEqual(commands, [])

    def test_paused_assigned_slot_can_save_but_not_clear(self):
        data = copy.deepcopy(self.data)
        data["status"]["print_stats"]["state"] = "paused"
        data["status"]["k2_cfs"]["print_locked_slots"] = ["A"]
        data["status"]["k2_cfs"]["paused_profile_editable_slots"] = ["A"]
        data["availability"] = action_policy.availability(data["status"], True, [])
        items, commands = self.render("filament", ["slot:A", "edit_slot"], data=data)
        actions = {item["action"]: item for item in items}
        self.assertTrue(actions["save_slot"]["enabled"])
        self.assertNotIn("reset_spool", actions)
        self.assertEqual(commands, [])
        changed = copy.deepcopy(data)
        changed["status"]["k2_cfs"]["paused_profile_editable_slots"] = []
        # Reproduce the backend's authoritative availability update when
        # Klipper revokes eligibility without another status change.
        changed["availability"] = action_policy.availability(changed["status"], True, [])
        items, commands = self.render("filament", [
            "slot:A", "edit_slot", {"snapshot": changed}, "save_slot",
        ], data=data)
        self.assertFalse(any(item["action"] == "save_slot" and item["enabled"] for item in items))
        self.assertEqual(commands, [])

    def test_cfs_preferences_can_change_during_printing(self):
        data = copy.deepcopy(self.data)
        data["status"]["print_stats"]["state"] = "printing"
        data["prefs"].update(cfs_auto_refill=True, cfs_insertion_read=True, cfs_startup_read=False)
        data["availability"] = action_policy.availability(data["status"], True, [])
        items, _ = self.render("refill", data=data)
        switches = [item for item in items if '"key":"cfs_' in item["action"]]
        self.assertEqual(len(switches), 3)
        self.assertTrue(all(item["enabled"] for item in switches))
        _, commands = self.render("refill", [switches[0]["action"]], data=data)
        self.assertEqual(commands, [{"action": "preference", "key": "cfs_auto_refill", "value": False}])

    def test_two_cfs_units_keep_slot_controls_in_sync_through_a_print(self):
        boxes = [{"online": True, "slots": list(range(start, start + 4))} for start in (0, 12)]
        slots = [dict(index=index, present=True, material="PLA", color="5035CE", target_temp=220)
                 for unit in boxes for index in unit["slots"]]
        stages = (
            ("standby", [], False),
            ("printing", [1, 14], False),
            ("paused", [1, 14], False),
            ("printing", [1, 13], True),
            ("complete", [], False),
        )
        for state, locked, assigned in stages:
            with self.subTest(state=state, assigned=assigned):
                delta = self.service.integration.status({
                    "print_stats": {"state": state},
                    "print_watch": {"paused_service": "motion" if state == "paused" else "unavailable"},
                    "box": {"data_ready": True, "boxes": boxes, "slots": slots,
                            "loaded_slot": 1, "print_locked_slots": locked},
                    "box_api": {"backend_ready": True, "capabilities": {"operations": ["rfid_refresh"]}},
                }, {})
                self.service.status.update(delta)
                data = self.service.snapshot()
                data["first_run"]["required"] = False
                select = ["unit:4", "slot:4B"]
                items, commands = self.render("filament", select + ["rfid_refresh:4B"], data=data)
                by_action = {item["action"]: item["enabled"] for item in items}
                service_available = state != "printing"
                for action in ("load", "unload"):
                    self.assertEqual(by_action[action], service_available)
                self.assertFalse(by_action["rfid_refresh:4B"])
                self.assertEqual(commands, [])
                if assigned or not service_available:
                    self.assertTrue(by_action["rfid_details"])
                    self.assertNotIn("edit_slot", by_action)
                else:
                    self.assertEqual(by_action["edit_slot"], service_available)
                    _, commands = self.render("filament", select + ["edit_slot", "save_slot"], data=data)
                    expected_edits = [("slot_save", "4B")] if service_available else []
                    self.assertEqual([(cmd["action"], cmd["slot"]) for cmd in commands], expected_edits)

    def test_spool_ring_touch_selects_the_slot_then_loads_that_slot(self):
        # Slot C's decorative ring used to intercept the card's click.
        _, commands = self.render("filament", [{"tap": [425, 195]}, "load"])
        self.assertEqual(commands, [{"action": "load", "slot": "C"}])
        data = copy.deepcopy(self.data)
        for record in data["slots"]:
            if record["slot"] == "C":
                record["loaded"] = False
        items, commands = self.render("filament", ["slot:C"], data=data)
        self.assertFalse(any(i["action"] == "load" for i in items))

    def test_mapping_compares_actual_colors_and_supports_multiple_boxes(self):
        data = copy.deepcopy(self.data)
        data["metadata"]["filaments"][0]["colour"] = "E34C55"
        self.render("file", ["review_mapping"], data=data)
        image = Image.open(self.path / "screen.ppm").convert("RGB")
        self.assertEqual(image.getpixel((135, 83)), (227, 76, 85))
        self.assertEqual(image.getpixel((484, 83)), (80, 53, 206))
        for unit in (2, 3):
            for letter in "ABCD":
                data["slots"].append(dict(data["slots"][0], slot=str(unit) + letter))
        data["cfs_units"] = 3
        items, _ = self.render("file", ["review_mapping", "mapping_pick:0"], data=data)
        choices = [i for i in items if i["action"].startswith("mapping_set:")]
        self.assertEqual(len(choices), 12)
        self.assertTrue(any(i["action"] == "mapping_set:3D" for i in choices))

    def test_long_mapping_list_scrolls_to_last_filament_and_preserves_footer(self):
        data = copy.deepcopy(self.data)
        data["metadata"]["filaments"] = [
            {"tool": i, "type": "PLA", "colour": "E34C55"} for i in range(24)
        ]
        data["metadata"]["suggested_mapping"] = {str(i): "D" for i in range(24)}
        actions = ["review_mapping"]
        # Actual touch drags exercise LVGL scrolling rather than a route shortcut.
        for _ in range(18):
            actions += [{"queue_touch": [400, y, True]} for y in range(360, 109, -25)]
            actions += [{"queue_touch": [400, 110, False]}, {}, {}]
        items, commands = self.render("file", actions, data=data)
        last = next(i for i in items if i["action"] == "mapping_pick:23")
        self.assertLess(last["rect"][1], 388)
        self.assertGreater(last["rect"][1] + last["rect"][3], 88)
        start = next(i for i in items if i["action"] == "start_print")
        self.assertGreaterEqual(start["rect"][1], 400)
        self.assertEqual(commands, [])

    def test_mapping_without_slicer_material_still_allows_tool_zero(self):
        data = copy.deepcopy(self.data)
        data["metadata"]["filaments"] = []
        items, _ = self.render("file", ["review_mapping"], data=data)
        self.assertTrue(any(i["action"] == "mapping_pick:0" for i in items))
        _, commands = self.render(
            "file",
            ["review_mapping", "mapping_pick:0", "mapping_set:A", "start_print"],
            data=data,
        )
        self.assertEqual(
            commands,
            [
                {
                    "action": "start",
                    "path": "part.gcode",
                    "mapping": {"0": "A"},
                    "calibrate": False,
                }
            ],
        )

    def test_refill_switches_are_centered_in_their_rows(self):
        self.data["prefs"]["cfs_auto_refill"] = True
        items, _ = self.render("refill")
        import json

        keys = ("cfs_auto_refill",)
        for index, key in enumerate(keys):
            item = next(
                i
                for i in items
                if i["action"].startswith("{")
                and json.loads(i["action"]).get("key") == key
            )
            r = item["rect"]
            self.assertEqual(r[1] + r[3] / 2, 129 + index * 94)

    def test_rfid_switches_are_gated_by_the_build_profile(self):
        import json

        profile_file = test_native_ui.BINARY.parent / "integration.json"
        if not profile_file.exists():
            self.skipTest("Build profile metadata is unavailable")
        profile = json.loads(profile_file.read_text())["profile"]
        data = copy.deepcopy(self.data)
        data["prefs"].update(cfs_auto_refill=True, cfs_insertion_read=False,
                             cfs_startup_read=True)
        items, _ = self.render("refill", data=data)
        actions = [item["action"] for item in items]
        actual = [
            json.loads(action)["key"] for action in actions
            if action.startswith("{") and json.loads(action).get("action") == "preference"
        ]
        expected = ["cfs_auto_refill"]
        if profile == "unlocked":
            expected += ["cfs_insertion_read", "cfs_startup_read"]
        self.assertEqual(actual, expected)
        self.assertIn("route:refill_sequence", actions)

    def test_cfs_switches_update_local_preview_like_timelapse(self):
        self.data["prefs"]["cfs_auto_refill"] = True
        _, commands = self.render("refill", [{"tap": [700, 130]}, {"tap": [700, 130]}])
        self.assertEqual(
            commands,
            [
                {"action": "preference", "key": "cfs_auto_refill", "value": False},
                {"action": "preference", "key": "cfs_auto_refill", "value": True},
            ],
        )

    def test_existing_editor_locks_save_fields_while_filament_is_busy(self):
        active = self.active("load")
        items, commands = self.render(
            "filament", ["edit_slot", {"snapshot": active}], data=self.data
        )
        for action in (
            "route:materials",
            "route:colors",
            "draft_temperature",
            "save_slot",
        ):
            self.assertFalse(any(i["action"] == action for i in items))
        self.assertIn("cancel_edit", {i["action"] for i in items})
        self.assertEqual(commands, [])

    @staticmethod
    def refill_text_bounds(image, rect):
        # Native screenshot pixel bounds, excluding the dark card background.
        x1, y1, x2, y2 = rect
        pixels = [(x, y) for y in range(y1, y2) for x in range(x1, x2)
                  if min(image.getpixel((x, y))) > 100]
        if not pixels:
            return None
        return min(y for _, y in pixels), max(y for _, y in pixels)

    def test_refill_sequence_shares_text_size_and_centers_native_arrow(self):
        data = copy.deepcopy(self.data)
        data["refill"] = [["1B", "1D"]]
        data["slots"] = [dict(slot=slot, loaded=True, type="PLA", color="#FF6A00")
                         for slot in data["refill"][0]]
        _, commands = self.render("refill_sequence", data=data)
        image = Image.open(self.path / "screen.ppm").convert("RGB")
        bounds = [self.refill_text_bounds(image, (left, 111, right, 159))
                  for left, right in ((157, 300), (668, 699), (701, 723), (726, 757))]
        self.assertTrue(all(bound is not None for bound in bounds), bounds)
        material, left, arrow, right = bounds
        centers = [(top + bottom) / 2 for top, bottom in bounds]
        self.assertLessEqual(max(centers) - min(centers), 2, bounds)
        self.assertLessEqual(abs((material[1] - material[0]) - (left[1] - left[0])), 1)
        self.assertEqual(left[1] - left[0], right[1] - right[0])
        self.assertLess(arrow[1] - arrow[0], left[1] - left[0])
        # A 28 px circle has a 26 px solid span inside its border. Its
        # neighboring material and the right-anchored chain stay separate.
        swatch = [x for x in range(103, 158) if image.getpixel((x, 136)) == (255, 106, 0)]
        self.assertEqual((min(swatch), max(swatch)), (121, 146))
        self.assertIsNone(self.refill_text_bounds(image, (300, 111, 658, 159)))
        self.assertIsNone(self.refill_text_bounds(image, (757, 111, 766, 159)))
        self.assertEqual(commands, [])

    def test_refill_sequence_wraps_four_slots_per_line_with_long_material(self):
        data = copy.deepcopy(self.data)
        ids = [f"{unit}{slot}" for unit in range(1, 5) for slot in "ABCD"]
        data["refill"] = [ids]
        data["slots"] = [dict(slot=slot, loaded=True,
                              type="Carbon Fiber Reinforced PETG Ultra Long", color="#4F9F73")
                         for slot in ids]
        _, commands = self.render("refill_sequence", data=data)
        image = Image.open(self.path / "screen.ppm").convert("RGB")
        for line in range(4):
            y = 110 + line * 30
            with self.subTest(line=line):
                bounds = [self.refill_text_bounds(image, (left, y, right, y + 23))
                          for left, right in ((521, 551), (555, 575), (579, 608),
                                              (612, 634), (636, 666), (672, 691),
                                              (694, 724))]
                self.assertTrue(all(bound is not None for bound in bounds), bounds)
                centers = [(top + bottom) / 2 for top, bottom in bounds]
                self.assertLessEqual(max(centers) - min(centers), 2, bounds)
                tail = self.refill_text_bounds(image, (728, y, 748, y + 23))
                self.assertEqual(tail is not None, line < 3)
        material = self.refill_text_bounds(image, (158, 110, 499, 221))
        self.assertIsNotNone(material)
        self.assertGreater(material[1] - material[0], 25)
        self.assertIsNone(self.refill_text_bounds(image, (499, 110, 521, 221)))
        self.assertEqual(commands, [])

    def test_refill_group_refreshes_material_and_colour_with_same_slots(self):
        data = copy.deepcopy(self.data)
        data["refill"] = [["1A", "1D"]]
        data["slots"] = [dict(slot=slot, loaded=True, type="PLA", color="#FFFFFF")
                         for slot in data["refill"][0]]
        self.render("refill_sequence", data=data)
        before = Image.open(self.path / "screen.ppm").convert("RGB")
        updated = copy.deepcopy(data)
        for slot in updated["slots"]:
            slot.update(type="PETG", color="#C12E1F")
        _, commands = self.render("refill_sequence", [{"snapshot": updated}], data=data)
        after = Image.open(self.path / "screen.ppm").convert("RGB")
        self.assertEqual(commands, [])
        self.assertEqual(before.getpixel((134, 136)), (255, 255, 255))
        self.assertEqual(after.getpixel((134, 136)), (193, 46, 31))
        material = (157, 100, 319, 170)
        self.assertNotEqual(before.crop(material).tobytes(), after.crop(material).tobytes())

    def test_filament_palette_displays_and_saves_exact_rgb(self):
        steps = ["edit_slot", "route:colors"]
        items, _ = self.render("filament", steps)
        swatches = {i["action"][6:]: i["rect"] for i in items
                    if i["action"].startswith("color:")}
        self.assertEqual(len(swatches), 18)
        self.assertEqual(len({rect[1] for rect in swatches.values()}), 3)
        self.assertTrue({"000000", "FFFFFF", "FF0000", "0000FF"} <= swatches.keys())
        image = Image.open(self.path / "screen.ppm").convert("RGB")
        for code, (x, y, w, h) in swatches.items():
            with self.subTest(code=code):
                self.assertEqual(image.getpixel((x + w // 2, y + h // 2)),
                                 tuple(bytes.fromhex(code)))
                _, commands = self.render("filament", steps + ["color:" + code, "save_slot"])
                self.assertEqual(commands[-1]["record"]["color"], code)
        self.assertTrue(any(i["action"] == "color_hex" and i["enabled"] for i in items))

    def test_custom_hex_still_saves_a_non_preset_colour(self):
        steps = ["edit_slot", "route:colors", "color:FFFFFF",
                 "route:colors", "color_hex"] + ["key_back"] * 6
        _, commands = self.render("filament", steps + ["key:12AB34", "key_done", "save_slot"])
        self.assertEqual(commands[-1]["record"]["color"], "12AB34")

    def test_color_field_shows_swatch_and_language_is_not_a_dead_picker(self):
        self.render("filament", ["edit_slot"])
        image = Image.open(self.path / "screen.ppm").convert("RGB")
        # The Color row has a circular color sample beside its chevron.
        self.assertEqual(image.getpixel((665, 232)), (80, 53, 206))
        items, _ = self.render("system")
        self.assertFalse(any(i["action"] == "route:language" for i in items))
