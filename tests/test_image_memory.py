"""Reject oversized decoded previews before allocating their pixel buffers."""

import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import storage


def png_header(width, height):
    stream = io.BytesIO()
    Image.new("RGBA", (1, 1), (100, 50, 10, 255)).save(stream, format="PNG")
    data = bytearray(stream.getvalue())
    data[16:24] = struct.pack("!II", width, height)
    data[29:33] = struct.pack("!I", zlib.crc32(data[12:29]))
    return bytes(data)


class ImageMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = Path(self.tmp.name) / "cache"

    def test_oversized_preview_is_rejected_before_pixel_decode(self):
        for width, height in ((4096, 4096), (65536, 100), (100, 65536)):
            with self.subTest(size=(width, height)):
                source = io.BytesIO(png_header(width, height))
                with mock.patch.object(Image.Image, "convert", side_effect=AssertionError("decoded")):
                    with self.assertRaisesRegex(ValueError, "pixel limit"):
                        storage.prepare_image(source, self.cache, "preview", (96, 60), trim=True)
        self.assertEqual(list(self.cache.glob("*.png")), [])

    def test_local_image_has_the_same_decoded_pixel_budget(self):
        source = Path(self.tmp.name) / "oversized.png"
        source.write_bytes(png_header(4096, 4096))
        with self.assertRaisesRegex(ValueError, "pixel limit"):
            storage.prepare_image(source, self.cache, "icon", (24, 24))

    def test_pixel_budget_boundary_is_inclusive(self):
        with storage.open_bounded_image(io.BytesIO(png_header(2048, 2048))) as image:
            self.assertEqual(image.size, (2048, 2048))
        with self.assertRaisesRegex(ValueError, "pixel limit"):
            storage.open_bounded_image(io.BytesIO(png_header(2048, 2049)))

    def test_pillow_decompression_bomb_uses_the_existing_preview_fallback(self):
        with mock.patch.object(Image, "open", side_effect=Image.DecompressionBombError("large")):
            with self.assertRaises(ValueError):
                storage.prepare_image(io.BytesIO(b"image"), self.cache, "preview", (96, 60))

    def test_normal_transparent_preview_keeps_its_fit_and_alpha(self):
        stream = io.BytesIO()
        with Image.new("RGBA", (100, 100)) as image:
            image.paste((255, 0, 0, 255), (20, 40, 80, 60))
            image.save(stream, format="PNG")
        result = storage.prepare_image(stream, self.cache, "preview", (120, 60), trim=True)
        with Image.open(result) as image:
            self.assertEqual(image.size, (120, 60))
            self.assertEqual(image.getchannel("A").getbbox(), (0, 10, 120, 50))

    def test_oversized_optional_thumbnail_does_not_block_file_metadata(self):
        from test_service import ServiceTests

        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        metadata = {"filament_type": "PLA", "filament_colors": "FF0000"}
        with mock.patch.object(service, "read_metadata", return_value=(metadata, png_header(4096, 4096))):
            request = service.begin_preview({"action": "file", "path": "part.gcode"})
            service.load_preview(request)
        self.assertFalse(service.file_read["busy"])
        self.assertIn("part.gcode", service.metadata)
        self.assertNotIn("file_thumbnail", service.platform)

    def test_oversized_active_print_preview_keeps_metadata_without_retry(self):
        from test_service import ServiceTests

        fixture = ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        service = fixture.s
        service.status["print_stats"].update(state="printing", filename="external.gcode")
        metadata = {"estimated_time": 3600, "layer_count": 500, "thumbnails": [
            {"width": 4096, "height": 4096, "relative_path": "preview.png"}]}
        payload = png_header(4096, 4096)
        service.mr.read_bytes.return_value = (payload, 200)
        for embedded in (payload, None):
            with self.subTest(embedded=embedded is not None):
                service.print_file = ""
                service.platform["thumbnail"] = "old.png"
                with mock.patch.object(service, "read_metadata", return_value=(metadata, embedded)) as read:
                    service.preload_print_preview(100)
                    service.preload_print_preview(200)
                self.assertEqual(read.call_count, 1)
                self.assertEqual(service.print_file, "external.gcode")
                self.assertEqual(service.platform["estimated_time"], 3600)
                self.assertEqual(service.platform["layer_count"], 500)
                self.assertFalse(service.platform["print_preview_busy"])
                self.assertNotIn("thumbnail", service.platform)


if __name__ == "__main__":
    unittest.main()
