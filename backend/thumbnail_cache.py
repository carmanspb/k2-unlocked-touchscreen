"""Bound generated previews while preserving published and in-flight images."""
from collections import Counter
from contextlib import contextmanager
import logging
from pathlib import Path
import re
import threading
import time

import storage

MAX_IMAGES = 512
MAX_BYTES = 64 * 1024 * 1024
BROWSER_CACHE_SIZE = 64
_MANAGED_IMAGE = re.compile(
    r"((?:file-list|recording)-[0-9a-f]{12}|selected-(?:[0-9a-f]{12}|[0-9]+)|print-preview)"
    r"-[0-9a-f]{16}\.png\Z")


class ThumbnailCache:
    def __init__(self, directory, max_images=MAX_IMAGES, max_bytes=MAX_BYTES):
        self.directory = Path(directory)
        self.max_images, self.max_bytes = max_images, max_bytes
        self.lock = threading.RLock()
        self.references = threading.Lock()
        self.pending = Counter()
        self.published = frozenset()
        self.local = threading.local()
        self.requested, self.running = False, False
        self.obsolete = set()
        self.idle = threading.Event()
        self.idle.set()

    @contextmanager
    def job(self):
        """Lease results until their worker publishes or rejects its result."""
        paths = []
        previous = getattr(self.local, "paths", None)
        self.local.paths = paths
        try:
            yield
        finally:
            with self.references:
                self.pending.subtract(paths)
                self.pending += Counter()  # Drop released zero-count leases.
            self.local.paths = previous

    def prepare(self, source, key, bounds):
        with self.lock:
            ready = storage.prepare_image(source, self.directory, key, bounds, trim=True)
            paths = getattr(self.local, "paths", None)
            if paths is not None:
                with self.references:
                    paths.append(ready)
                    self.pending[ready] += 1
            return ready

    def publish(self, protected):
        """Transfer leases to immutable live references without waiting for disk I/O."""
        with self.references:
            self.published = frozenset(protected)

    def request_prune(self, obsolete=()):
        with self.references:
            self.obsolete.update(obsolete)
            self.requested = True
            if self.running:
                return
            self.running = True
            self.idle.clear()
        try:
            threading.Thread(target=self.prune_worker, daemon=True).start()
        except RuntimeError:
            with self.references:
                self.running = False
                self.idle.set()

    def prune_worker(self):
        while True:
            # A scrolling window and burst of file events need one cleanup pass.
            time.sleep(0.2)
            with self.references:
                obsolete, self.obsolete = self.obsolete, set()
                self.requested = False
            try:
                self.prune(obsolete=obsolete)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "Thumbnail cleanup failed; retrying on the next request: %s", error)
                with self.references:
                    self.obsolete.update(obsolete)
                    self.requested, self.running = True, False
                    self.idle.set()
                return
            with self.references:
                if not self.requested:
                    self.running = False
                    self.idle.set()
                    return

    def entries(self):
        try:
            paths = list(self.directory.iterdir())
        except OSError:
            return []
        entries = []
        for path in paths:
            match = _MANAGED_IMAGE.fullmatch(path.name)
            if not match or path.is_symlink():
                continue
            try:
                info = path.stat()
                if path.is_file():
                    entries.append((info.st_mtime_ns, str(path), info.st_size, match[1]))
            except OSError:
                continue
        return sorted(entries)

    def prune(self, protected=(), obsolete=()):
        """Only remove our PNGs; current references may temporarily exceed budgets."""
        with self.lock:
            protected = set(protected)
            entries = self.entries()
            newest = {entry[3]: entry[1] for entry in entries}
            count, size = len(entries), sum(entry[2] for entry in entries)
            for _, path, amount, key in entries:
                with self.references:
                    pinned = path in self.published or path in self.pending
                if path in protected or pinned:
                    continue
                if (key not in obsolete and newest[key] == path
                        and count <= self.max_images and size <= self.max_bytes):
                    continue
                try:
                    # New image leases cannot start while this image lock is held.
                    # Unlink never holds the reference lock used by state publication.
                    Path(path).unlink()
                except OSError:
                    continue
                count, size = count - 1, size - amount
