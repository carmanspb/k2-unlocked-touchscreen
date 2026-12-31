#define _POSIX_C_SOURCE 200809L
#include "touch_input.h"
#include <fcntl.h>
#include <glob.h>
#include <linux/input.h>
#include <stdbool.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

static bool bit_set(const unsigned long *bits, unsigned int bit) {
    return bits[bit / (8 * sizeof(*bits))] & (1UL << (bit % (8 * sizeof(*bits))));
}

static bool direct_touchscreen(int fd) {
    unsigned long properties[(INPUT_PROP_MAX + 8 * sizeof(long)) / (8 * sizeof(long))] = {0};
    unsigned long absolute[(ABS_MAX + 8 * sizeof(long)) / (8 * sizeof(long))] = {0};
    unsigned long keys[(KEY_MAX + 8 * sizeof(long)) / (8 * sizeof(long))] = {0};
    if (ioctl(fd, EVIOCGPROP(sizeof(properties)), properties) < 0 ||
        !bit_set(properties, INPUT_PROP_DIRECT) ||
        ioctl(fd, EVIOCGBIT(EV_ABS, sizeof(absolute)), absolute) < 0 ||
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(keys)), keys) < 0 || !bit_set(keys, BTN_TOUCH))
        return false;
    return (bit_set(absolute, ABS_MT_POSITION_X) && bit_set(absolute, ABS_MT_POSITION_Y)) ||
           (bit_set(absolute, ABS_X) && bit_set(absolute, ABS_Y));
}

int touch_input_open(const char *device) {
    /* event0 was the shipped default. Treat it as automatic discovery on upgrades;
       all other explicit paths remain owner overrides, including persistent symlinks. */
    if (strcmp(device, "auto") && strcmp(device, "/dev/input/event0"))
        return open(device, O_RDONLY | O_NONBLOCK | O_CLOEXEC);

    glob_t matches = {0};
    int fd = -1;
    if (!glob("/dev/input/event[0-9]*", 0, NULL, &matches)) {
        for (size_t i = 0; i < matches.gl_pathc; i++) {
            int candidate = open(matches.gl_pathv[i], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
            if (candidate < 0)
                continue;
            if (direct_touchscreen(candidate)) {
                fd = candidate;
                break;
            }
            close(candidate);
        }
    }
    globfree(&matches);
    return fd;
}
