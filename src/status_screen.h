#ifndef STATUS_SCREEN_H
#define STATUS_SCREEN_H
#include <stdbool.h>

typedef struct {
    const char *title;
    const char *detail;
    bool align_title_to_printer;
    const char *overlay;
    int overlay_x, overlay_y, overlay_width, overlay_height;
    const char *primary_label, *primary_action;
    const char *secondary_label, *secondary_action;
    const char *tertiary_label, *tertiary_action;
} StatusScreen;

void status_screen_complete(const char *title, const char *label);
void status_screen_wait(const char *title, const char *detail, bool packages);
void status_screen_render(const StatusScreen *screen);

#endif
