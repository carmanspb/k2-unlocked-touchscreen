"""Native touch discovery tests with substituted kernel input device calls."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HARNESS = r"""
#include <fcntl.h>
#include <glob.h>
#include <linux/input.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "touch_input.h"

static int touch_index, fail_index = -1, closed;
static char *paths[] = {"/dev/input/event0", "/dev/input/event1", "/dev/input/event2", NULL};

int __wrap_glob(const char *pattern, int flags, int (*err)(const char *, int), glob_t *g) {
    (void)pattern; (void)flags; (void)err;
    g->gl_pathc = 3;
    g->gl_pathv = paths;
    return 0;
}
void __wrap_globfree(glob_t *g) { (void)g; }
int __wrap_open(const char *path, int flags, ...) {
    (void)flags;
    for (int i = 0; paths[i]; i++)
        if (!strcmp(path, paths[i]))
            return i == fail_index ? -1 : i + 10;
    return !strcmp(path, "/dev/input/by-path/panel") ? 99 : -1;
}
int __wrap_close(int fd) { closed |= 1 << (fd - 10); return 0; }
static void set(unsigned long *bits, unsigned bit) {
    bits[bit / (8 * sizeof(long))] |= 1UL << (bit % (8 * sizeof(long)));
}
int __wrap_ioctl(int fd, unsigned long request, ...) {
    va_list ap;
    va_start(ap, request);
    unsigned long *bits = va_arg(ap, unsigned long *);
    va_end(ap);
    if (fd != touch_index + 10 && fd != 11) return 0;
    switch (_IOC_NR(request)) {
    case _IOC_NR(EVIOCGPROP(0)): set(bits, INPUT_PROP_DIRECT); break;
    case _IOC_NR(EVIOCGBIT(EV_ABS, 0)):
        if (fd == touch_index + 10) {
            set(bits, ABS_MT_POSITION_X); set(bits, ABS_MT_POSITION_Y);
        } else {
            set(bits, ABS_X); set(bits, ABS_Y);
        }
        break;
    case _IOC_NR(EVIOCGBIT(EV_KEY, 0)): set(bits, BTN_TOUCH); break;
    default: return -1;
    }
    return 0;
}
int main(int argc, char **argv) {
    (void)argc;
    touch_index = atoi(argv[1]);
    fail_index = atoi(argv[2]);
    int selected = touch_input_open(argv[3]);
    printf("%d %d\n", selected, closed);
    return 0;
}
"""


@unittest.skipUnless(shutil.which("cc"), "requires a host C compiler")
class TouchInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        harness = root / "harness.c"
        harness.write_text(HARNESS)
        cls.binary = root / "touch-input"
        subprocess.run(
            ["cc", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "src"),
             str(harness), str(ROOT / "src/touch_input.c"),
             "-Wl,--wrap=glob,--wrap=globfree,--wrap=open,--wrap=close,--wrap=ioctl",
             "-o", str(cls.binary)], check=True)

    def select(self, touch, failed=-1, path="auto"):
        return tuple(map(int, subprocess.check_output(
            [str(self.binary), str(touch), str(failed), path], text=True
        ).split()))

    def test_touch_before_beeper(self):
        self.assertEqual(self.select(0), (10, 0))

    def test_beeper_before_touch_with_legacy_default(self):
        self.assertEqual(self.select(1, path="/dev/input/event0"), (11, 1))

    def test_non_touch_and_open_failure_before_touch(self):
        self.assertEqual(self.select(2, failed=0), (12, 2))

    def test_no_panel_never_opens_beeper_as_touch(self):
        self.assertEqual(self.select(-1), (-1, 7))

    def test_preserve_owner_device_override(self):
        self.assertEqual(self.select(0, path="/dev/input/by-path/panel"), (99, 0))
