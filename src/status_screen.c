#include "status_screen.h"
#include "screen.h"
#include <stdio.h>

static void status_image(const char *name, int x, int y, int width, int height) {
    char path[1400];
    snprintf(path, sizeof(path), "%s/%s.png", app.assets, name);
    ui_image_fit(app.content, path, x, y, width, height);
}

void status_screen_render(const StatusScreen *screen) {
    status_image("status-printer-base", -3, 71, 271, 271);
    if (screen->overlay)
        status_image(screen->overlay, screen->overlay_x, screen->overlay_y - 12,
                     screen->overlay_width, screen->overlay_height);

    lv_obj_t *heading = text(app.content, screen->title, 282, 132, 418, &font_ui_36, false);
    lv_obj_set_style_text_align(heading, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_color(heading, lv_color_hex(0xf2f4f7), 0);
    lv_obj_t *area = scroll_area(196, 363);
    lv_obj_set_pos(area, 282, 196);
    lv_obj_set_size(area, 392, 167);
    lv_obj_t *detail = text(area, screen->detail, 0, 0, 392, &font_ui_20, true);
    lv_obj_set_style_text_align(detail, LV_TEXT_ALIGN_CENTER, 0);

    if (screen->tertiary_label) {
        button_fixed(app.content, screen->secondary_label, 0, 379, 210, 70,
                     screen->secondary_action, false);
        button_fixed(app.content, screen->tertiary_label, 232, 379, 210, 70,
                     screen->tertiary_action, false);
        button_fixed(app.content, screen->primary_label, 464, 379, 210, 70, screen->primary_action,
                     true);
    } else if (screen->secondary_label) {
        button_fixed(app.content, screen->secondary_label, 0, 379, 296, 70,
                     screen->secondary_action, false);
        button_fixed(app.content, screen->primary_label, 378, 379, 296, 70, screen->primary_action,
                     true);
    } else if (screen->primary_label) {
        button_fixed(app.content, screen->primary_label, 232, 390, 251, 64, screen->primary_action,
                     true);
    }
}
