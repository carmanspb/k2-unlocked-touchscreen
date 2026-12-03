"""Exercise the real fixture-only study, including timers and zero outgoing commands."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
BINARY = Path(os.environ.get("SCREEN_BINARY", ROOT / "out/host/k2-unlocked-screen"))

def enabled_binary():
    features=BINARY.parent/'screen-features.json'
    return BINARY.exists() and features.exists() and json.loads(features.read_text()).get('bed_screw_adjust')=='ON'


@unittest.skipUnless(enabled_binary(), 'Build with SCREEN_BED_SCREW_ADJUST=ON to exercise feature UI')
class BedScrewPreview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.fixture = self.path / "fixture.json"
        subprocess.run(["python3", str(ROOT / "developer-tools/demo_snapshot.py"), str(self.fixture), "--case", "idle"], check=True, stdout=subprocess.DEVNULL)

    def render(self, actions, page="calibration", acknowledge=True):
        actions = list(actions)
        if acknowledge:
            prepared = []
            for step in actions:
                prepared.append(step)
                if step == "screw:open" or step == {"tap":[250,418]}:
                    prepared.append("screw:cart")
            actions = prepared
        if acknowledge and "screw:next" in actions:
            actions.insert(actions.index("screw:next")+1, "screw:confirm_cart")
        steps = self.path / "steps.json"; steps.write_text(json.dumps(actions))
        record = self.path / "commands.jsonl"
        record.unlink(missing_ok=True)
        geometry = self.path / "geometry.json"
        result = subprocess.run([str(BINARY), "--assets", str(ROOT / "assets/generated"), "--fixture", str(self.fixture),
                        "--page", page, "--actions", str(steps), "--snapshot", str(self.path / "screen.ppm"),
                        "--geometry", str(geometry), "--record-commands", str(record)], check=True, capture_output=True, timeout=20)
        self.assertNotIn(b"glyph dsc. not found", result.stdout + result.stderr)
        self.assertFalse(record.exists() and record.read_text().strip(), "Preview issued outgoing commands")
        items = json.loads(geometry.read_text())
        self.assertTrue(any(i["action"] == "screw:cancel" for i in items) or any(i["action"] == "screw:open" for i in items))
        for i in items:
            x,y,w,h = i["rect"]
            self.assertTrue(0 <= x < x+w <= 800 and 0 <= y < y+h <= 480, i)
        return {i["action"]: i for i in items}

    def test_real_entry_touch_and_timed_measurement(self):
        controls = self.render([{"tap":[250,418]}, "screw:next", "screw:next", {"advance_ms":4000}, {"advance_ms":4000}, "screw:next"])
        self.assertIn("screw:next", controls)
        self.assertNotIn("screw:turn", controls)

    def test_probe_mode_has_no_live_turn_control(self):
        controls = self.render(["screw:open", "screw:probe"] + ["screw:next"]*5)
        self.assertNotIn("screw:turn", controls)
        self.assertIn("screw:next", controls)

    def test_normal_checks_advance_to_next_knob_then_final_verification(self):
        prefix = ["screw:open"] + ["screw:next"]*5
        controls = self.render(prefix + ["screw:next", {"advance_ms":2000}, {"advance_ms":3000}])
        self.assertIn("screw:next", controls)
        self.assertNotIn("screw:mesh", controls)
        # The second check proceeds directly to verification, with no result page.
        controls = self.render(["screw:open"] + ["screw:next"]*11)
        self.assertNotIn("screw:next", controls)
        self.assertNotIn("screw:mesh", controls)
        controls = self.render(["screw:open"] + ["screw:next"]*12)
        self.assertIn("mesh_reset", controls)
        self.assertIn("screw:exit", controls)
        self.assertNotIn("screw:mesh", controls)

    def test_uncertain_reading_starts_verification_without_extra_buttons(self):
        prefix = ["screw:open", "screw:options", "screw:outcome:4", "screw:resume"]
        controls = self.render(prefix + ["screw:next"]*6 + [{"advance_ms":2000}, {"advance_ms":3000}])
        self.assertNotIn("screw:nearby",controls)
        self.assertNotIn("screw:broader",controls)
        self.assertIn("screw:cancel",controls)

    def test_cancel_exits_directly_and_no_top_back_button(self):
        prefix = ["screw:open"] + ["screw:next"]*5
        self.assertNotIn("back", self.render(prefix))
        controls = self.render(prefix + ["screw:cancel"])
        self.assertIn("screw:open", controls)
        self.assertNotIn("screw:resume", controls)

    def test_initial_surface_reset_restores_rotated_mesh(self):
        prefix = ["screw:open"] + ["screw:next"]*4
        controls = self.render(prefix)
        self.assertIn("mesh_reset", controls)
        original = (self.path / "screen.ppm").read_bytes()
        drag = [{"queue_touch":[300,210,True]}, {"queue_touch":[350,225,True]},
                {"queue_touch":[400,240,True]}, {"queue_touch":[400,240,False]}]
        self.render(prefix + drag)
        self.assertNotEqual(original,(self.path / "screen.ppm").read_bytes())
        self.render(prefix + drag + ["mesh_reset"])
        self.assertEqual(original,(self.path / "screen.ppm").read_bytes())

    def test_final_mesh_is_visible_without_extra_navigation(self):
        for mode in ("screw:cart", "screw:probe"):
            controls = self.render(["screw:open", mode] + ["screw:next"]*12)
            self.assertIn("mesh_reset", controls)
            self.assertIn("screw:toggle_mesh", controls)
            self.assertIn("screw:exit", controls)
            self.assertNotIn("screw:mesh", controls)

    def test_mesh_toggle_and_reset_are_aligned_icon_controls(self):
        controls = self.render(["screw:open"] + ["screw:next"]*12)
        reset = controls["mesh_reset"]["rect"]
        toggle = controls["screw:toggle_mesh"]["rect"]
        self.assertEqual(reset[1:],toggle[1:])
        self.assertEqual(reset[2:],[52,52])
        self.assertLess(toggle[0]+toggle[2],reset[0])
        self.assertLess(reset[1]+reset[3],402)

    def test_measurement_activity_bar_pulses_without_percentage(self):
        from PIL import Image, ImageChops
        prefix = ["screw:open"] + ["screw:next"]*7
        self.render(prefix)
        first = Image.open(self.path / "screen.ppm").crop((40,365,754,375)).copy()
        self.render(prefix + [{"advance_ms":700}])
        last = Image.open(self.path / "screen.ppm").crop((40,365,754,375))
        self.assertIsNotNone(ImageChops.difference(first,last).getbbox())

    def test_live_guidance_advances_automatically_without_demo_button(self):
        from PIL import Image, ImageChops
        prefix = ["screw:open"] + ["screw:next"]*5
        controls = self.render(prefix)
        self.assertNotIn("screw:turn", controls)
        first = Image.open(self.path / "screen.ppm").crop((437,273,777,365)).copy()
        self.render(prefix + [{"advance_ms":6000}])
        last = Image.open(self.path / "screen.ppm").crop((437,273,777,365))
        self.assertIsNotNone(ImageChops.difference(first,last).getbbox())

    def test_cartographer_requires_both_checks_for_live_guidance(self):
        from PIL import Image, ImageChops
        prefix = ["screw:open", "screw:cart", "screw:next"]
        controls = self.render(prefix, acknowledge=False)
        self.assertIn("screw:toggle_cart",controls)
        self.assertIn("screw:confirm_cart",controls)
        self.assertTrue(controls["screw:next"]["enabled"])
        controls = self.render(prefix + [{"tap":[560,325]}], acknowledge=False)
        self.assertTrue(controls["screw:next"]["enabled"])
        fallback = ["screw:open", "screw:cart"] + ["screw:next"]*5
        self.render(fallback, acknowledge=False)
        first = Image.open(self.path / "screen.ppm").crop((437,273,777,365)).copy()
        self.render(fallback + [{"advance_ms":6000}], acknowledge=False)
        last = Image.open(self.path / "screen.ppm").crop((437,273,777,365))
        self.assertIsNone(ImageChops.difference(first,last).getbbox())
        live = prefix + [{"tap":[560,325]}] + ["screw:next"]*4
        self.render(live, acknowledge=False)
        first = Image.open(self.path / "screen.ppm").crop((437,273,777,365)).copy()
        self.render(live + [{"advance_ms":6000}], acknowledge=False)
        last = Image.open(self.path / "screen.ppm").crop((437,273,777,365))
        self.assertIsNotNone(ImageChops.difference(first,last).getbbox())

    def test_disabling_cartographer_removes_confirmation_and_enables_start(self):
        controls = self.render(["screw:open", "screw:cart", "screw:next", {"tap":[560,275]}], acknowledge=False)
        self.assertNotIn("screw:confirm_cart",controls)
        self.assertTrue(controls["screw:next"]["enabled"])

    def test_new_session_defaults_to_cartographer_off(self):
        controls = self.render(["screw:open", "screw:next"], acknowledge=False)
        self.assertIn("screw:toggle_cart", controls)
        self.assertNotIn("screw:confirm_cart", controls)
        controls = self.render(["screw:open", "screw:cart", "screw:next", "screw:confirm_cart", "screw:cancel", "screw:open", "screw:next"], acknowledge=False)
        self.assertNotIn("screw:confirm_cart", controls)

    def test_reset_button_has_visible_centre_dot(self):
        from PIL import Image
        controls = self.render(["screw:open"] + ["screw:next"]*4)
        x,y,width,height = controls["mesh_reset"]["rect"]
        pixel = Image.open(self.path / "screen.ppm").convert("RGB").getpixel((x+width//2,y+height//2))
        self.assertTrue(all(c>240 for c in pixel),pixel)
        sprite = Image.open(self.path / "screen.ppm").convert("RGB").crop((x,y,x+width,y+height))
        white = [(xx,yy) for yy in range(height) for xx in range(width) if min(sprite.getpixel((xx,yy)))>245]
        dot = [(xx,yy) for xx,yy in white if max(abs(xx-width/2),abs(yy-height/2))<7]
        corners = [(xx,yy) for xx,yy in white if max(abs(xx-width/2),abs(yy-height/2))>8]
        self.assertTrue(dot and corners)
        for dim in (0,1):
            dot_center = (min(p[dim] for p in dot)+max(p[dim] for p in dot))/2
            frame_center = (min(p[dim] for p in corners)+max(p[dim] for p in corners))/2
            self.assertLessEqual(abs(dot_center-frame_center),.5)

    def test_moving_arrow_stays_inside_the_bed_outline(self):
        from PIL import Image
        for frame in (0,15,30,45):
            self.render(["screw:open"] + ["screw:next"]*5 + [{"advance_ms":100}]*frame)
            image = Image.open(self.path / "screen.ppm").convert("RGB")
            count = 0
            for y in range(97,382):
                for x in range(16,358):
                    r,g,b = image.getpixel((x,y))
                    if b > 180 and r < 120 and b > r+60 and 50 < g < 180:
                        self.assertTrue(82 <= x <= 292 and 130 <= y <= 340, (frame,x,y))
                        count += 1
            self.assertGreater(count,50)

    def test_axis_key_has_margin_during_mesh_rotation(self):
        from PIL import Image
        prefix = ["screw:open"] + ["screw:next"]*4
        for dx in (-200,-100,0,100,200):
            drag = [{"queue_touch":[300,210,True]}, {"queue_touch":[300+dx,210,True]},
                    {"queue_touch":[300+dx,210,False]}]
            self.render(prefix + drag)
            key = Image.open(self.path / "screen.ppm").convert("RGB").crop((16,296,96,376))
            coloured = []
            for y in range(80):
                for x in range(80):
                    rgb = key.getpixel((x,y))
                    if max(rgb)>140 and max(rgb)-min(rgb)>45:
                        coloured.append((x,y))
            self.assertGreater(len(coloured),50)
            self.assertTrue(all(3 <= x <= 76 and 3 <= y <= 76 for x,y in coloured),dx)

    def test_calibration_entry_is_left_and_save_is_right(self):
        controls = self.render([])
        self.assertLess(controls["screw:open"]["rect"][0], controls["calibrate:save"]["rect"][0])

    def test_options_touch_targets_do_not_overlap(self):
        controls = self.render(["screw:open", "screw:options"])
        buttons = [v for k,v in controls.items() if k.startswith(("screw:model:", "screw:outcome:"))]
        for i,a in enumerate(buttons):
            x,y,w,h=a["rect"]
            self.assertGreaterEqual(h,60)
            for b in buttons[i+1:]:
                xx,yy,ww,hh=b["rect"]
                self.assertFalse(x < xx+ww and xx < x+w and y < yy+hh and yy < y+h,(a,b))

    def test_all_outcomes_and_models_render(self):
        for scenario in range(6):
            for model in range(3):
                with self.subTest(scenario=scenario, model=model):
                    self.render(["screw:open", "screw:options", f"screw:outcome:{scenario}", f"screw:model:{model}", "screw:resume"] + ["screw:next"]*8)

if __name__ == "__main__":
    unittest.main()
