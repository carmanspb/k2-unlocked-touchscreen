"""Exercise the native splash handshake with a Unix socket and a substitute framebuffer."""

import concurrent.futures
import ctypes
import errno
import fcntl
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("cc"), "requires a host C compiler")
class DisplayHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="k2-handoff-")
        cls.addClassCleanup(directory.cleanup)
        library = Path(directory.name) / "handoff.so"
        subprocess.run(
            ["cc", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
             str(ROOT / "src/display_handoff.c"), "-o", str(library)],
            check=True,
        )
        cls.native = ctypes.CDLL(str(library), use_errno=True)
        cls.native.display_handoff.argtypes = [ctypes.c_char_p, ctypes.c_int]
        cls.native.display_handoff.restype = ctypes.c_int

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="k2-display-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.path = root / "splash.sock"
        device = root / "framebuffer"
        self.splash = self.enterContext(device.open("w+b"))
        self.screen = self.enterContext(device.open("r+b"))

    def handoff(self):
        result = self.native.display_handoff(bytes(self.path), self.screen.fileno())
        return result, ctypes.get_errno()

    def exchange(self, respond):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(self.path))
            listener.listen()
            listener.settimeout(3)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as worker:
                handoff = worker.submit(self.handoff)
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(3)
                    with connection.makefile("rb") as request:
                        self.assertEqual(request.readline(), b"display.ready\n")
                        self.assertFalse(handoff.done())
                        respond(connection)
                return handoff.result(timeout=3)

    def test_waits_for_release_and_then_holds_framebuffer(self):
        fcntl.flock(self.splash, fcntl.LOCK_EX)

        def release(connection):
            fcntl.flock(self.splash, fcntl.LOCK_UN)
            connection.sendall(b"display.")
            connection.sendall(b"released\n")

        result, _ = self.exchange(release)
        self.assertEqual(result, 0)
        with self.assertRaises(BlockingIOError):
            fcntl.flock(self.splash, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_invalid_or_missing_acknowledgement_does_not_take_ownership(self):
        for response in (b"display.denied!\n", b""):
            with self.subTest(response=response):
                result, error = self.exchange(lambda peer: peer.sendall(response))
                self.assertEqual((result, error), (-1, errno.EPROTO))
                fcntl.flock(self.splash, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(self.splash, fcntl.LOCK_UN)
                self.path.unlink()

    def test_stale_socket_allows_fallback_when_the_framebuffer_is_free(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(str(self.path))
        result, _ = self.handoff()
        self.assertEqual(result, 0)

    def test_missing_splash_falls_back_only_when_the_framebuffer_is_free(self):
        fcntl.flock(self.splash, fcntl.LOCK_EX)
        self.assertEqual(self.handoff(), (-1, errno.EWOULDBLOCK))
        fcntl.flock(self.splash, fcntl.LOCK_UN)
        result, _ = self.handoff()
        self.assertEqual(result, 0)
