"""Generated previews reuse disk content and retain only a bounded warm cache."""
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import storage
import test_service


def png(colour="red"):
    stream = io.BytesIO()
    with Image.new("RGBA", (32, 32), colour) as image:
        image.save(stream, format="PNG")
    return stream.getvalue()


class ThumbnailReuse(unittest.TestCase):
    def setUp(self):
        fixture = test_service.ServiceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.service = fixture.s

    def test_reopening_unchanged_file_reuses_one_prepared_image(self):
        service = self.service
        with mock.patch.object(service, "read_metadata", return_value=({"filament_type": "PLA"}, png())), \
             mock.patch.object(Image, "open", wraps=Image.open) as opened:
            for _ in range(20):
                request = service.begin_preview({"action": "file", "path": "part.gcode"})
                service.load_preview(request)
        self.assertEqual(len(list(service.thumbnail_cache_path.glob("selected-*.png"))), 1)
        self.assertEqual(opened.call_count, 1)

    def test_byte_buffer_cache_hit_skips_decoding(self):
        data = png()
        with tempfile.TemporaryDirectory() as directory:
            first = storage.prepare_image(io.BytesIO(data), directory, "file-list-0123456789ab", (96, 60))
            with mock.patch.object(Image, "open", side_effect=AssertionError("decoded cached image")):
                second = storage.prepare_image(io.BytesIO(data), directory, "file-list-0123456789ab", (96, 60))
        self.assertEqual(first, second)

    def test_new_backend_reuses_prepared_preview_and_changed_content_replaces_it(self):
        service = self.service
        def preview(target, data):
            with mock.patch.object(target, "read_metadata", return_value=({"filament_type": "PLA"}, data)):
                request = target.begin_preview({"action": "file", "path": "part.gcode"})
                target.load_preview(request)
            return target.platform["file_thumbnail"]
        first = preview(service, png())
        restarted = test_service.Service(service.config_path, mock.Mock())
        with mock.patch.object(Image, "open", side_effect=AssertionError("decoded cached image")):
            self.assertEqual(preview(restarted, png()), first)
        changed = preview(restarted, png("blue"))
        self.assertTrue(restarted.thumbnails.idle.wait(2))
        self.assertNotEqual(first, changed)
        self.assertFalse(Path(first).exists())
        self.assertTrue(Path(changed).exists())

    def test_incomplete_cached_png_is_rebuilt(self):
        data = png()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(storage.prepare_image(io.BytesIO(data), directory, "selected-0123456789ab", (96, 60)))
            target.write_bytes(target.read_bytes()[:24])
            ready = storage.prepare_image(io.BytesIO(data), directory, "selected-0123456789ab", (96, 60))
            with Image.open(ready) as image:
                image.load()
                self.assertEqual(image.size, (96, 60))

    def test_browser_warm_state_is_bounded_without_evicting_the_visible_window(self):
        from thumbnail_cache import BROWSER_CACHE_SIZE
        service = self.service
        rows = [{"path": f"{i}.gcode", "modified": i, "size": 10} for i in range(BROWSER_CACHE_SIZE + 20)]
        service.files = rows
        with mock.patch.object(service, "read_metadata", return_value=({}, png())):
            service.file_thumbnails(rows)
        self.assertEqual(len(service.file_signatures), BROWSER_CACHE_SIZE)
        self.assertEqual(len(service.platform["file_thumbnails"]), BROWSER_CACHE_SIZE)
        self.assertTrue({row["path"] for row in rows[:7]} <= service.file_signatures.keys())

    def test_deleted_file_releases_its_browser_image_but_not_a_live_print_image(self):
        service = self.service
        row = {"path": "part.gcode", "modified": 1, "size": 10}
        service.files = [row]
        with mock.patch.object(service, "read_metadata", return_value=({}, png())):
            service.file_thumbnails([row])
        ready = service.platform["file_thumbnails"]["part.gcode"]
        service.filelist_changed({"action": "delete_file", "item": {"root": "gcodes", **row}})
        self.assertTrue(service.thumbnails.idle.wait(2))
        self.assertFalse(Path(ready).exists())
        self.assertNotIn("part.gcode", service.platform["file_thumbnails"])
        with service.thumbnail_job():
            ready = service.thumbnails.prepare(io.BytesIO(png()), "print-preview", (446, 236))
            service.platform["thumbnail"] = ready
        service.thumbnails.max_images = 0
        service.prune_thumbnail_files()
        self.assertTrue(service.thumbnails.idle.wait(2))
        self.assertTrue(Path(ready).exists())
        service.platform.pop("thumbnail")
        service.prune_thumbnail_files()
        self.assertTrue(service.thumbnails.idle.wait(2))
        self.assertFalse(Path(ready).exists())

    def test_metadata_retains_only_the_selection_and_current_print(self):
        service = self.service
        service.status["print_stats"]["filename"] = "printing.gcode"
        service.metadata["printing.gcode"] = {"filament_type": "PLA"}
        with mock.patch.object(service, "read_metadata", return_value=({"filament_type": "PLA"}, png())):
            for i in range(10):
                request = service.begin_preview({"action": "file", "path": f"{i}.gcode"})
                service.load_preview(request)
        self.assertEqual(set(service.metadata), {"printing.gcode", "9.gcode"})

    def test_same_image_writers_publish_atomically_without_temporary_file_collisions(self):
        data = png()
        barrier = threading.Barrier(4)
        save = Image.Image.save
        def save_together(image, *args, **kwargs):
            barrier.wait(timeout=5)
            return save(image, *args, **kwargs)
        with tempfile.TemporaryDirectory() as directory:
            def prepare(_):
                return storage.prepare_image(io.BytesIO(data), directory, "selected-0123456789ab", (96, 60))
            with mock.patch.object(Image.Image, "save", new=save_together), ThreadPoolExecutor(4) as pool:
                paths = list(pool.map(prepare, range(4)))
            self.assertEqual(len(set(paths)), 1)
            with Image.open(paths[0]) as image:
                image.load()
                self.assertEqual(image.size, (96, 60))
            self.assertEqual([Path(paths[0])], list(Path(directory).iterdir()))

    def test_slow_decode_does_not_block_state_publication_or_snapshot(self):
        entered, release, requested, snapshot = (threading.Event() for _ in range(4))
        prepare = storage.prepare_image
        def slow_decode(*args, **kwargs):
            entered.set()
            release.wait(5)
            return prepare(*args, **kwargs)
        def decode():
            with self.service.thumbnails.job():
                self.service.thumbnails.prepare(io.BytesIO(png()), "print-preview", (446, 236))
        def request():
            self.service.prune_thumbnail_files()
            requested.set()
        with mock.patch("thumbnail_cache.storage.prepare_image", side_effect=slow_decode):
            worker = threading.Thread(target=decode)
            worker.start()
            self.assertTrue(entered.wait(1))
            requester = threading.Thread(target=request)
            requester.start()
            reader = threading.Thread(target=lambda: (self.service.screen_snapshot(), snapshot.set()))
            reader.start()
            try:
                self.assertTrue(requested.wait(0.5), "Cleanup waited for image decode")
                self.assertTrue(snapshot.wait(0.5), "Image decode blocked the state lock")
            finally:
                release.set()
                for thread in (worker, requester, reader):
                    thread.join(timeout=2)
        self.assertTrue(self.service.thumbnails.idle.wait(2))

    def test_slow_cache_scan_does_not_block_state_snapshots(self):
        entered, release, snapshot = (threading.Event() for _ in range(3))
        def slow_scan():
            entered.set()
            release.wait(5)
            return []
        with mock.patch.object(self.service.thumbnails, "entries", side_effect=slow_scan):
            requester = threading.Thread(target=self.service.prune_thumbnail_files)
            requester.start()
            self.assertTrue(entered.wait(1))
            reader = threading.Thread(target=lambda: (self.service.screen_snapshot(), snapshot.set()))
            reader.start()
            try:
                self.assertTrue(snapshot.wait(0.5), "Cache directory I/O blocked the state lock")
            finally:
                release.set()
                requester.join(timeout=2)
                reader.join(timeout=2)
                self.assertTrue(self.service.thumbnails.idle.wait(2))


class ThumbnailBudget(unittest.TestCase):
    def test_failed_cleanup_releases_worker_and_preserves_deletions_for_retry(self):
        from thumbnail_cache import ThumbnailCache
        with tempfile.TemporaryDirectory() as directory:
            cache = ThumbnailCache(directory)
            ready = cache.prepare(io.BytesIO(png()), "selected-000000000001", (96, 60))
            prune = cache.prune
            attempts = []
            def fail_once(*args, **kwargs):
                attempts.append(kwargs)
                if len(attempts) == 1:
                    raise OSError("cache unavailable")
                return prune(*args, **kwargs)
            with mock.patch.object(cache, "prune", side_effect=fail_once):
                with self.assertLogs("thumbnail_cache", level="WARNING"):
                    cache.request_prune({"selected-000000000001"})
                    self.assertTrue(cache.idle.wait(2))
                self.assertTrue(Path(ready).exists())
                cache.request_prune()
                self.assertTrue(cache.idle.wait(2))
            self.assertEqual(len(attempts), 2)
            self.assertFalse(Path(ready).exists())

    def test_eviction_honours_count_bytes_live_references_and_inflight_leases(self):
        from thumbnail_cache import ThumbnailCache
        with tempfile.TemporaryDirectory() as directory:
            cache = ThumbnailCache(directory, max_images=1)
            with cache.job():
                first = cache.prepare(io.BytesIO(png()), "file-list-000000000001", (96, 60))
                second = cache.prepare(io.BytesIO(png()), "file-list-000000000002", (96, 60))
                cache.prune()
                self.assertTrue(Path(first).exists() and Path(second).exists())
            cache.prune(protected=[first])
            self.assertTrue(Path(first).exists())
            self.assertFalse(Path(second).exists())
            cache.max_bytes = 0
            cache.prune()
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_cleanup_leaves_unrelated_files_directories_and_symlinks_untouched(self):
        from thumbnail_cache import ThumbnailCache
        with tempfile.TemporaryDirectory() as directory:
            cache = ThumbnailCache(Path(directory) / "cache", max_images=0)
            cache.directory.mkdir()
            outside = Path(directory) / "original.png"
            outside.write_bytes(png())
            unrelated = cache.directory / "icon-home-1234567890abcdef.png"
            unrelated.write_bytes(png())
            linked = cache.directory / "selected-000000000001-1234567890abcdef.png"
            linked.symlink_to(outside)
            folder = cache.directory / "selected-000000000002-1234567890abcdef.png"
            folder.mkdir()
            with cache.job():
                ready = cache.prepare(io.BytesIO(png()), "selected-000000000003", (96, 60))
            cache.prune()
            self.assertFalse(Path(ready).exists())
            self.assertTrue(linked.is_symlink() and folder.is_dir())
            self.assertEqual(outside.read_bytes(), png())
            self.assertEqual(unrelated.read_bytes(), png())
