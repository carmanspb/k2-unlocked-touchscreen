#include "status_screen.h"
#include "screen.h"
#include <stdio.h>

static void status_image(const char *name, int x, int y, int width, int height) {
    char path[1400];
    snprintf(path, sizeof(path), "%s/%s.png", app.assets, name);
    ui_image_fit(app.content, path, x, y, width, height);
}

enum { PRINTER_SIZE = 284, PRINTER_TOP = (HEIGHT - PRINTER_SIZE) / 2 };

static void package_artwork(void) {
    status_image("status-printer-base", 32, PRINTER_TOP, PRINTER_SIZE, PRINTER_SIZE);
    status_image("package-delivery-136", 106, HEIGHT / 2 - 10, 136, 78);
}

void status_screen_progress(const char *title, const PresentationPolicy *policy) {
    bool reboot = policy->stage == PRESENTATION_SYSTEM_REBOOT;
    bool logs = policy->stage == PRESENTATION_LOG_EXPORT;
    const int center_x = reboot || logs ? WIDTH / 2 : 564, center_y = HEIGHT / 2;
    bool complete = policy->stage == PRESENTATION_PACKAGE_COMPLETE;
    bool packages = complete || policy->stage == PRESENTATION_PACKAGE_UPDATE ||
                    policy->stage == PRESENTATION_FIRMWARE_UPDATE;
    if (packages) {
        package_artwork();
    } else if (!reboot && !logs) {
        status_image("status-touchscreen-base", 44, center_y - 83, 282, 166);
        status_image("status-connection-overlay", 185 - 58, center_y - 33, 116, 66);
    }

    /* Keep the artwork and text aligned when the spinner gives way to OK. */
    lv_obj_t *heading =
        text(app.content, title, center_x - 230, center_y - 81, 460, &font_ui_28, false);
    lv_obj_set_style_text_align(heading, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_t *message =
        text(app.content, policy->detail, center_x - 230, center_y - 26, 460, &font_ui_20, true);
    lv_obj_set_style_text_align(message, LV_TEXT_ALIGN_CENTER, 0);

    if (complete) {
        const int button_height = 66;
        const int button_y = PRINTER_TOP + PRINTER_SIZE - button_height;
        button_fixed(app.content, "OK", center_x - 125, button_y, 250, button_height, "packages_ok",
                     true);
        return;
    }

    lv_obj_t *spinner = lv_spinner_create(app.content, 1200, 150);
    lv_obj_set_pos(spinner, center_x - 21, center_y + (packages ? 66 : 31));
    lv_obj_set_size(spinner, 42, 42);
    lv_obj_set_style_arc_width(spinner, 4, LV_PART_MAIN);
    lv_obj_set_style_arc_width(spinner, 4, LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(spinner, lv_color_hex(0x253344), LV_PART_MAIN);
    lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
    lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
}

void status_screen_render(const StatusScreen *screen) {
    status_image("status-printer-base", -3, 71, 271, 271);
    if (screen->overlay)
        status_image(screen->overlay, screen->overlay_x, screen->overlay_y - 12,
                     screen->overlay_width, screen->overlay_height);
    if (screen->toolhead_overlay)
        status_image(screen->toolhead_overlay, 119, 108, 28, 30);

    /* The first visible pixels of font_ui_36 sit 10 px below the label top. */
    const int title_y = screen->align_title_to_printer ? 71 - 10 : 132;
    const int detail_y = title_y + (screen->toolhead_overlay ? 91 : 64);
    lv_obj_t *heading = text(app.content, screen->title, 282, title_y, 418, &font_ui_36, false);
    lv_obj_set_style_text_align(heading, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_text_color(heading, lv_color_hex(0xf2f4f7), 0);
    lv_obj_t *area = scroll_area(detail_y, 363);
    lv_obj_set_pos(area, 282, detail_y);
    lv_obj_set_size(area, 392, 363 - detail_y);
    lv_obj_t *detail = text(area, screen->detail, 0, 0, 392, &font_ui_20, true);
    lv_obj_set_style_text_align(detail, LV_TEXT_ALIGN_CENTER, 0);

    if (screen->extra_label) {
        button_fixed(app.content, screen->secondary_label, 0, 379, 158, 70,
                     screen->secondary_action, false);
        button_fixed(app.content, screen->tertiary_label, 172, 379, 158, 70,
                     screen->tertiary_action, false);
        button_fixed(app.content, screen->extra_label, 344, 379, 158, 70, screen->extra_action,
                     false);
        button_fixed(app.content, screen->primary_label, 516, 379, 158, 70, screen->primary_action,
                     true);
    } else if (screen->tertiary_label) {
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
