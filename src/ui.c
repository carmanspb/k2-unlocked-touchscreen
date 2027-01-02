#define _POSIX_C_SOURCE 200809L
#include "screen.h"
#include "presentation_policy.h"
#include "status_screen.h"
#include "bed_screw_wizard.h"
#include "../features/first_run/screens.h"
#include "../features/cartographer-toggle/cartographer_toggle.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
NativeScreen app;
static lv_color_t bg, panel, edge, fg, muted;
static lv_obj_t *number_label, *number_set;
static void number_validate(void);
static char modal_kind[32];
static bool rebuild;
static bool browser_pull_pending;
static bool browser_pull_submitting;

static bool browser_page(void) {
    return !strcmp(app.route, "files") || !strcmp(app.route, "recordings");
}

bool ui_browser_pull_pending(void) {
    return browser_pull_pending;
}

bool ui_browser_refreshing(bool recording) {
    return browser_pull_pending || B(recording ? "recordings_refresh.busy" : "files_refresh.busy");
}
static lv_obj_t *current_scroll;
void ui_track_scroll(lv_obj_t *object) {
    current_scroll = object;
}
static char rendered_route[48];
static uint64_t route_generation, rendered_generation;
static bool tune_entry_pending, tune_loading_visible;
static uint32_t tune_entered_at, tune_loading_at;
static bool tune_values_ready(void) {
    return J("status.gcode_move.speed_factor") && J("status.gcode_move.extrude_factor") &&
           J("status.gcode_move.homing_origin");
}
static bool defer_tune_render(void) {
    if (strcmp(app.route, "tune") || (!app.printing && !app.paused) ||
        ui_connection_mode() != CONNECTION_READY) {
        tune_entry_pending = false;
        return false;
    }
    if (tune_values_ready()) {
        tune_entry_pending = false;
        /* Once shown, keep the indicator long enough to avoid a single-frame flash. */
        return tune_loading_visible && (uint32_t)(lv_tick_get() - tune_loading_at) < 200;
    }
    return tune_entry_pending && (uint32_t)(lv_tick_get() - tune_entered_at) < 150;
}
static struct {
    char route[48];
    int offset;
} scroll_memory[80];
static int scroll_count;
static void save_scroll(void) {
    if (!current_scroll || !lv_obj_is_valid(current_scroll))
        return;
    int index = 0;
    for (; index < scroll_count; index++)
        if (!strcmp(scroll_memory[index].route, rendered_route))
            break;
    if (index >= 80)
        return;
    if (index == scroll_count) {
        snprintf(scroll_memory[index].route, 48, "%s", rendered_route);
        scroll_count++;
    }
    scroll_memory[index].offset = lv_obj_get_scroll_y(current_scroll);
}
static void restore_scroll(void) {
    if (!current_scroll)
        return;
    lv_obj_update_layout(current_scroll);
    for (int i = 0; i < scroll_count; i++)
        if (!strcmp(scroll_memory[i].route, app.route)) {
            lv_obj_scroll_to_y(current_scroll, scroll_memory[i].offset, LV_ANIM_OFF);
            break;
        }
}

bool ui_control_current(lv_obj_t *object) {
    if (route_generation == rendered_generation && !strcmp(rendered_route, app.route))
        return true;
    /* A single input read can contain several completed taps. Navigation changes
     * the route before its old content widgets can be safely replaced. Sidebar
     * navigation and newly opened modal controls belong to separate trees. */
    for (; object; object = lv_obj_get_parent(object))
        if (object == app.content)
            return false;
    return true;
}
static void action_event(lv_event_t *event) {
    char *action = lv_event_get_user_data(event);
    if (lv_event_get_code(event) == LV_EVENT_DELETE) {
        free(action);
        return;
    }
    /* A hold on the print status scrolls the message without opening history. */
    bool tap_only = app.status_label && !strcmp(action, "route:history");
    if (lv_event_get_code(event) == (tap_only ? LV_EVENT_SHORT_CLICKED : LV_EVENT_CLICKED)) {
        if (!ui_control_current(lv_event_get_current_target(event)))
            return;
        char *copy = strdup(action);
        ui_action(copy);
        free(copy);
    }
}
static void bind(lv_obj_t *object, const char *action) {
    if (action && *action) {
        char *copy = strdup(action);
        lv_obj_set_user_data(object, copy);
        lv_obj_add_event_cb(object, action_event, LV_EVENT_ALL, copy);
    }
}
void ui_button_action(lv_obj_t *object, const char *action) {
    lv_obj_remove_event_cb(object, action_event);
    free(lv_obj_get_user_data(object));
    lv_obj_set_user_data(object, NULL);
    bind(object, action);
    lv_obj_clear_state(object, LV_STATE_DISABLED | LV_STATE_USER_1);
    bool blocked = !action || !*action || *ui_control_reason(action);
    if (blocked)
        lv_obj_add_state(object, LV_STATE_DISABLED | LV_STATE_USER_1);
    lv_obj_set_style_opa(object, blocked ? 100 : 255, 0);
}
lv_obj_t *box(lv_obj_t *parent, int x, int y, int width, int height, bool selected) {
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_remove_style_all(o);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, width, height);
    lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_style_radius(o, 12, 0);
    lv_obj_set_style_bg_color(o, selected ? lv_color_mix(app.accent, bg, 38) : panel, 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_border_color(o, selected ? app.accent : edge, 0);
    lv_obj_set_style_border_width(o, 1, 0);
    return o;
}
lv_obj_t *text(lv_obj_t *parent, const char *value, int x, int y, int width, const lv_font_t *font,
               bool secondary) {
    lv_obj_t *o = lv_label_create(parent);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_width(o, width);
    lv_label_set_long_mode(o, LV_LABEL_LONG_WRAP);
    lv_label_set_text(o, value ? value : "");
    lv_obj_set_style_text_font(o, font, 0);
    lv_obj_set_style_text_color(o, secondary ? muted : fg, 0);
    return o;
}
lv_obj_t *ui_image_fit(lv_obj_t *parent, const char *path, int x, int y, int width, int height) {
    if (!path || !*path)
        return NULL;
    char source[1400];
    snprintf(source, sizeof(source), "A:%s", path);
    lv_img_header_t info;
    if (lv_img_decoder_get_info(source, &info) != LV_RES_OK || !info.w || !info.h)
        return NULL;
    int zoom = height * 256 / info.h;
    if (zoom > width * 256 / info.w)
        zoom = width * 256 / info.w;
    if (zoom < 1)
        return NULL;
    lv_obj_t *preview = lv_img_create(parent);
    lv_img_set_src(preview, source);
    lv_img_set_pivot(preview, 0, 0);
    lv_img_set_zoom(preview, zoom);
    lv_obj_set_pos(preview, x + (width - info.w * zoom / 256) / 2,
                   y + (height - info.h * zoom / 256) / 2);
    return preview;
}
void icon(lv_obj_t *parent, const char *name, int x, int y, int size, lv_color_t colour) {
    char path[1300], key[100];
    snprintf(key, sizeof(key), "platform.icons.%s", name);
    const char *override = S(key);
    if (*override)
        snprintf(path, sizeof(path), "A:%s", override);
    else
        snprintf(path, sizeof(path), "A:%s/%s-%d.png", app.assets, name, size);
    lv_obj_t *o = lv_img_create(parent);
    lv_img_set_src(o, path);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_style_img_recolor(o, colour, 0);
    lv_obj_set_style_img_recolor_opa(o, *override ? 0 : 255, 0);
    lv_obj_clear_flag(o, LV_OBJ_FLAG_CLICKABLE);
}
/* Connection handling owns the whole screen, independently of page layout. */
static void restart_begin(const char *action) {
    app.restart_waiting = true;
    app.restart_seen_disconnect =
        strcmp(action, "system_reboot") && presentation_connection_state() != CONNECTION_READY;
    app.restart_expired = false;
    app.restart_started = lv_tick_get();
    app.restart_generation = (uint64_t)N("printer_generation");
    app.restart_result_after = (uint64_t)N("result.id");
    snprintf(app.restart_action, sizeof(app.restart_action), "%s", action);
    platform_cancel_touch();
    app.dirty = true;
}
static void restart_end(bool expired) {
    if (!strcmp(app.restart_action, "system_reboot"))
        app.rendered = false;
    app.restart_waiting = false;
    app.restart_action[0] = 0;
    app.restart_expired = expired;
    app.dirty = true;
}
static void command_sent(const char *command) {
    cJSON *r = cJSON_Parse(command);
    cartographer_sent(r);
    if (browser_pull_submitting)
        browser_pull_pending = true;
    const char *a = jstr(r, "action", "");
    if (!strcmp(a, "restart") || !strcmp(a, "firmware_restart") || !strcmp(a, "system_reboot"))
        restart_begin(a);
    cJSON *selector = !strcmp(a, "boot_set")    ? J("boot_firmware")
                      : !strcmp(a, "webui_set") ? J("software_controls.webui")
                                                : NULL;
    if (selector) {
        cJSON_ReplaceItemInObjectCaseSensitive(selector, "id",
                                               cJSON_CreateString(jstr(r, "id", "")));
        cJSON_ReplaceItemInObjectCaseSensitive(selector, "pending", cJSON_CreateTrue());
        app.dirty = app.nav_dirty = true;
    }
    cJSON_Delete(r);
}
void ui_transport_lost(void) {
    if (!app.connected && !app.service_link)
        return;
    platform_cancel_touch();
    app.connected = false;
    app.pending_position_axis = 0;
    /* Keep the last update view while OpenRC restarts the backend. */
    app.update_reconnecting = B("package_updating");
    app.firmware_reconnecting = app.firmware_reconnecting || B("firmware_updating");
    /* The replacement backend reports job status, but cannot reply to the old request. */
    app.software_waiting = 0;
    app.channel_unlock_taps = 0;
    app.channel_unlocked = false;
    app.update_disconnect_at = lv_tick_get();
    app.service_link = false;
    browser_pull_pending = false;
    app.initial_screen_pending = false;
    app.rendered = false;
    close_modal();
    app.dirty = true;
}
static bool recovery_action(const char *action) {
    if (!strcmp(action, "cartographer_dismiss"))
        return true;
    const char *command = !strcmp(action, "confirmed") ? app.confirm : action;
    if (!strcmp(command, "restart:klipper") || !strcmp(command, "restart:firmware"))
        return true;
    cJSON *request = cJSON_Parse(command);
    const char *name = jstr(request, "action", "");
    bool allowed = (!strcmp(name, "restart") || !strcmp(name, "firmware_restart")) &&
                   jbool(request, "confirm", false);
    cJSON_Delete(request);
    return allowed;
}
bool ui_update_available(void) {
    return *S("software.release_id") || cJSON_GetArraySize(J("software.packages"));
}

const char *ui_control_reason(const char *action) {
    char key[160], path[200];
    if (!action)
        return "";
    if (!strncmp(action, "route:", 6) && presentation_blocks_page(action + 6))
        return B("status.bed_inspection.blocked")   ? "Clear the bed and retry homing"
               : presentation_failed_print_active() ? "Check the print before continuing"
                                                    : "Printer unavailable";
    if (B("status.bed_inspection.blocked") &&
        (!strcmp(action, "home_filament_strip") || !strcmp(action, "home_fans") ||
         (!strncmp(action, "hardware_preview:", 17) && strcmp(action, "hardware_preview:cancel"))))
        return "Clear the bed and retry homing";
    if (!presentation_printer_ready() && !strcmp(action, "home_filament_strip"))
        return "Printer unavailable";
    if ((!strcmp(action, "open_files") || !strcmp(action, "route:files") ||
         !strcmp(action, "home_fans")) &&
        (!presentation_printer_ready() || presentation_failed_print_active()))
        return presentation_failed_print_active() ? "Check the print before continuing"
                                                  : "Printer unavailable";
    if (presentation_failed_print_active() && !strcmp(action, "home_filament_strip"))
        return "Check the print before continuing";
    if (!strcmp(app.route, "file") &&
        (!strcmp(action, "review_mapping") || !strcmp(action, "start_print")) &&
        (app.preview_waiting || B("file_read.busy") ||
         (J("file_read") && !cJSON_GetArraySize(J("metadata")))))
        return "Wait for the file preview";
    if (!views_control_key(action, key, sizeof(key)))
        return "";
    if (!strcmp(key, "system_reboot") &&
        (B("boot_firmware.checking") || B("boot_firmware.pending")))
        return "Wait for the boot firmware selection";
    if (presentation_failed_print_active() || presentation_no_extrusion_pause()) {
        char command[sizeof(key)];
        snprintf(command, sizeof(command), "%s", key);
        char *field = strchr(command, ':');
        if (field)
            *field = 0;
        if (!presentation_allows_command(command, field ? field + 1 : ""))
            return "Check the print before continuing";
    }
    if (!presentation_printer_ready() &&
        (!strcmp(key, "light") || !strcmp(key, "pause") || !strcmp(key, "resume") ||
         !strcmp(key, "cancel") || !strcmp(key, "timelapse") || !strcmp(key, "recordings") ||
         !strcmp(key, "delete_recording") || !strcmp(key, "export_recording") ||
         !strcmp(key, "file_window")))
        return "Printer unavailable";
    if (!strcmp(key, "export_recording") && !B("platform.usb.mounted"))
        return "Mount a USB drive before exporting files";
    snprintf(path, sizeof(path), "availability.%s", key);
    cJSON *value = J(path);
    if ((!strcmp(key, "slot_save") || !strcmp(key, "slot_clear")) && *app.selected_slot) {
        snprintf(path, sizeof(path), "availability.%s:%s", key, app.selected_slot);
        cJSON *selected = J(path);
        if (selected)
            value = selected;
    }
    return cJSON_IsObject(value) && !jbool(value, "enabled", true)
               ? jstr(value, "reason", "Unavailable")
               : "";
}
static void sync_availability(lv_obj_t *object) {
    const char *action = lv_obj_get_user_data(object);
    if (action) {
        if (*ui_control_reason(action)) {
            lv_obj_add_state(object, LV_STATE_DISABLED | LV_STATE_USER_1);
            lv_obj_set_style_opa(object, 100, 0);
        } else if (lv_obj_has_state(object, LV_STATE_USER_1)) {
            lv_obj_clear_state(object, LV_STATE_DISABLED | LV_STATE_USER_1);
            lv_obj_set_style_opa(object, 255, 0);
        }
    }
    for (unsigned i = 0; i < lv_obj_get_child_cnt(object); i++)
        sync_availability(lv_obj_get_child(object, i));
}
static lv_obj_t *make_button(lv_obj_t *parent, const char *label, int x, int y, int width,
                             int height, const char *action, bool selected, bool large_caption) {
    /* Compact controls grow around their centres. Keep the on-screen keyboard
     * touch targets within its own row pitch; Home retains its reviewed control dimensions. */
    if ((strcmp(app.route, "home") || (app.overlay && parent == app.body)) && height >= 40 &&
        height < 60) {
        int target = app.keyboard_visible ? 52 : 60;
        bool header = parent == app.content && action &&
                      ((!strcmp(action, "back") && label && !strncmp(label, "icon:", 5)) ||
                       !strcmp(action, "update_check"));
        if (header) {
            width = height = 56;
            y = 15;
        } else if (height < target) {
            y -= (target - height) / 2;
            height = target;
        }
    }
    lv_obj_t *o = box(parent, x, y, width, height, selected);
    lv_obj_add_flag(o, LV_OBJ_FLAG_CLICKABLE);
    int smallest = width < height ? width : height;
    if (smallest < 52)
        lv_obj_set_ext_click_area(o, (52 - smallest) / 2);
    lv_obj_set_style_bg_color(o, lv_color_mix(app.accent, panel, 55), LV_STATE_PRESSED);
    lv_obj_set_style_border_color(o, app.accent, LV_STATE_PRESSED);
    if (!action || !*action || *ui_control_reason(action)) {
        lv_obj_add_state(o, LV_STATE_DISABLED);
        if (action && *ui_control_reason(action))
            lv_obj_add_state(o, LV_STATE_USER_1);
        lv_obj_set_style_opa(o, 100, 0);
    }
    bind(o, action);
    lv_obj_update_layout(o);
    if (label && strncmp(label, "icon:", 5) == 0)
        icon(o, label + 5, (width - 28) / 2, (height - 28) / 2, 28, selected ? app.accent : fg);
    else {
        const lv_font_t *font = large_caption && height >= 64 ? &font_ui_20 : &font_ui_17;
        lv_obj_t *caption = text(o, label, 8, 0, width - 16, font, false);
        lv_obj_set_style_text_align(caption, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_align(caption, LV_ALIGN_CENTER, 0, 0);
    }
    return o;
}
lv_obj_t *button(lv_obj_t *parent, const char *label, int x, int y, int width, int height,
                 const char *action, bool selected) {
    return make_button(parent, label, x, y, width, height, action, selected, false);
}
lv_obj_t *button_fixed(lv_obj_t *parent, const char *label, int x, int y, int width, int height,
                       const char *action, bool selected) {
    return make_button(parent, label, x, y, width, height, action, selected, true);
}
lv_obj_t *button_with_icon(lv_obj_t *parent, const char *name, const char *caption, int x, int y,
                           int width, int height, const char *action, bool selected) {
    lv_obj_t *b = button(parent, "", x, y, width, height, action, selected);
    const lv_font_t *font = &font_ui_17;
    lv_point_t metrics;
    lv_txt_get_size(&metrics, caption, font, 0, 0, 1000, LV_TEXT_FLAG_NONE);
    width = lv_obj_get_width(b);
    height = lv_obj_get_height(b);
    int icon_size = !strcmp(app.route, "home") ? 20 : 28;
    int group_gap = icon_size + 10;
    int start = (width - metrics.x - group_gap) / 2;
    icon(b, name, start, (height - icon_size) / 2, icon_size, fg);
    lv_obj_t *label =
        text(b, caption, start + group_gap, (height - metrics.y) / 2, metrics.x + 2, font, false);
    (void)label;
    return b;
}
static void hold_scroll_event(lv_event_t *event) {
    lv_obj_t *label = lv_event_get_user_data(event);
    lv_event_code_t code = lv_event_get_code(event);
    if (code == LV_EVENT_LONG_PRESSED)
        lv_label_set_long_mode(label, LV_LABEL_LONG_SCROLL_CIRCULAR);
    else if (code == LV_EVENT_RELEASED || code == LV_EVENT_PRESS_LOST)
        lv_label_set_long_mode(label, LV_LABEL_LONG_DOT);
}

void ui_hold_label_scroll(lv_obj_t *target, lv_obj_t *label) {
    lv_obj_add_flag(target, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(target, hold_scroll_event, LV_EVENT_ALL, label);
}

lv_obj_t *row(lv_obj_t *parent, int y, const char *label, const char *value, const char *detail,
              const char *action) {
    /* List rows use a consistent touch-sized pitch, including scrolled lists.
     * Their callers own the spacing so adjacent rows cannot overlap. */
    int x = 0, w = 673, h = ui_section_root() && parent == app.content ? 96 : SETTINGS_ROW_HEIGHT;
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_remove_style_all(o);
    lv_obj_set_pos(o, x, y);
    lv_obj_set_size(o, w, h);
    lv_obj_clear_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    if (action) {
        lv_obj_add_flag(o, LV_OBJ_FLAG_CLICKABLE);
        bind(o, action);
        if (*ui_control_reason(action)) {
            lv_obj_add_state(o, LV_STATE_DISABLED | LV_STATE_USER_1);
            lv_obj_set_style_opa(o, 100, 0);
        }
    }
    bool two = detail && *detail;
    bool has_value = value && *value;
    int top = (h - (two ? 46 : 23)) / 2;
    int title_width = has_value ? 430 : w - 32;
    lv_obj_t *title = text(o, label, 16, top, title_width, &font_ui_20, false);
    lv_obj_set_height(title, 26);
    lv_label_set_long_mode(title, LV_LABEL_LONG_DOT);
    if (!has_value && !two &&
        lv_txt_get_width(label, strlen(label), &font_ui_20, 0, LV_TEXT_FLAG_NONE) > title_width)
        ui_hold_label_scroll(o, title);
    lv_obj_t *subtitle = two ? text(o, detail, 16, top + 28, 584, &font_ui_14, true) : NULL;
    if (has_value && !strcmp(value, "›"))
        icon(o, "chevron-right", w - 34, (h - 28) / 2, 28, fg);
    else if (has_value) {
        lv_obj_t *v =
            text(o, value, 460, (h - 23) / 2, w - 460 - SETTINGS_CARD_GAP, &font_ui_18, true);
        lv_obj_set_style_text_align(v, LV_TEXT_ALIGN_RIGHT, 0);
    }
    lv_obj_set_style_bg_color(o, panel, 0);
    lv_obj_set_style_bg_opa(o, LV_OPA_COVER, 0);
    lv_obj_set_style_radius(o, 12, 0);
    lv_obj_set_style_border_width(o, 0, 0);
    lv_obj_set_style_bg_color(o, lv_color_mix(app.accent, panel, 55), LV_STATE_PRESSED);
    return subtitle;
}

static lv_obj_t *settings_item_base(lv_obj_t *parent, int x, int y, int width,
                                    const SettingsItem *item) {
    lv_obj_t *card = box(parent, x, y, width, SETTINGS_ROW_HEIGHT, false);
    lv_obj_set_style_border_width(card, 0, 0);
    lv_obj_set_style_bg_color(card, lv_color_mix(app.accent, panel, 55), LV_STATE_PRESSED);
    if (item->action) {
        lv_obj_add_flag(card, LV_OBJ_FLAG_CLICKABLE);
        bind(card, item->action);
        if (*ui_control_reason(item->action)) {
            lv_obj_add_state(card, LV_STATE_DISABLED | LV_STATE_USER_1);
            lv_obj_set_style_opa(card, 100, 0);
        }
    }
    int left = item->leading_icon ? 56 : 16;
    if (item->leading_icon) {
        icon(card, item->leading_icon, 20, (SETTINGS_ROW_HEIGHT - 24) / 2 - 2, 24, fg);
        lv_obj_set_style_img_recolor_opa(lv_obj_get_child(card, -1), 0, 0);
    }
    const lv_font_t *font = item->leading_icon ? &font_ui_22 : &font_ui_20;
    int max_width = LV_MIN(width - left - 48, item->leading_icon ? 480 : 430);
    lv_obj_t *label = text(card, item->label, left, 0, max_width, font, false);
    lv_obj_align(label, LV_ALIGN_LEFT_MID, left, item->subtitle ? -12 : 0);
    lv_label_set_long_mode(label, LV_LABEL_LONG_DOT);
    lv_obj_set_height(label, item->leading_icon ? 28 : 26);
    if (item->subtitle)
        text(card, item->subtitle, left, 44, max_width, &font_ui_14, true);
    if (item->pending) {
        lv_point_t size;
        lv_txt_get_size(&size, item->label, font, 0, 0, max_width, LV_TEXT_FLAG_NONE);
        icon(card, "pending", left + size.x + 12, (SETTINGS_ROW_HEIGHT - 24) / 2, 24,
             lv_color_hex(0xe5ad42));
    }
    return card;
}

static void settings_item_toggle(lv_obj_t *card, bool enabled, bool available) {
    lv_obj_t *track = box(card, 0, 0, 76, 40, false);
    lv_obj_align(track, LV_ALIGN_RIGHT_MID, -16, 0);
    lv_obj_clear_flag(track, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(track, 20, 0);
    lv_obj_set_style_border_width(track, 0, 0);
    lv_obj_set_style_bg_color(track, enabled ? app.accent : lv_color_hex(0x596371), 0);
    if (!available)
        lv_obj_set_style_opa(track, 100, 0);
    lv_obj_t *thumb = box(track, enabled ? 39 : 5, 5, 30, 30, false);
    lv_obj_clear_flag(thumb, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(thumb, 15, 0);
    lv_obj_set_style_border_width(thumb, 0, 0);
    lv_obj_set_style_bg_color(thumb, lv_color_hex(0xf0f3f7), 0);
}

static void settings_item_selector(lv_obj_t *card, const SettingsItem *item) {
    const int width = 270, height = 44;
    lv_obj_t *track = box(card, 0, 0, width, height, false);
    lv_obj_align(track, LV_ALIGN_RIGHT_MID, -16, 0);
    lv_obj_clear_flag(track, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(track, 14, 0);
    lv_obj_set_style_border_width(track, 0, 0);
    lv_obj_set_style_bg_color(track, lv_color_hex(0x252c36), 0);
    bool available = item->choice_actions[0] || item->choice_actions[1];
    int chosen = item->value && !strcmp(item->value, item->choices[0])   ? 0
                 : item->value && !strcmp(item->value, item->choices[1]) ? 1
                                                                         : -1;
    if (chosen >= 0) {
        lv_obj_t *selected =
            box(track, chosen ? width / 2 : 4, 4, (width - 8) / 2, height - 8, false);
        lv_obj_clear_flag(selected, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_radius(selected, 10, 0);
        lv_obj_set_style_border_width(selected, 0, 0);
        lv_obj_set_style_bg_color(selected, available ? app.accent : lv_color_hex(0x596371), 0);
    }
    for (int i = 0; i < 2; i++) {
        lv_obj_t *label =
            text(track, item->choices[i], i * width / 2, 0, width / 2, &font_ui_20, false);
        lv_obj_align(label, i ? LV_ALIGN_RIGHT_MID : LV_ALIGN_LEFT_MID, 0, 0);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        if (!available)
            lv_obj_set_style_text_color(label, muted, 0);
        if (item->choice_actions[i]) {
            // Keep the visible track compact while giving each half a full touch target.
            lv_obj_t *target = box(card, 0, 0, width / 2, 52, false);
            lv_obj_align(target, LV_ALIGN_RIGHT_MID, -16 - (1 - i) * width / 2, 0);
            lv_obj_add_flag(target, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_bg_opa(target, LV_OPA_TRANSP, 0);
            lv_obj_set_style_border_width(target, 0, 0);
            lv_obj_set_style_bg_color(target, app.accent, LV_STATE_PRESSED);
            lv_obj_set_style_bg_opa(target, 50, LV_STATE_PRESSED);
            bind(target, item->choice_actions[i]);
        }
    }
}

static void settings_item_help(lv_obj_t *card, const SettingsItem *item) {
    if (!item->help_action)
        return;
    lv_point_t size;
    lv_txt_get_size(&size, item->label, &font_ui_20, 0, 0, 430, LV_TEXT_FLAG_NONE);
    int x = 16 + size.x + 5;
    lv_obj_t *help = button_fixed(card, "", x, 0, 52, 52, item->help_action, false);
    lv_obj_set_size(help, 52, 52);
    lv_obj_align(help, LV_ALIGN_LEFT_MID, x, item->subtitle ? -12 : 0);
    lv_obj_set_style_bg_opa(help, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(help, 0, 0);
    lv_obj_t *mark = box(help, 0, 0, 24, 24, false);
    lv_obj_center(mark);
    lv_obj_clear_flag(mark, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(mark, LV_OPA_TRANSP, 0);
    lv_obj_set_style_radius(mark, 12, 0);
    lv_obj_set_style_border_width(mark, 1, 0);
    lv_obj_set_style_border_color(mark, muted, 0);
    lv_obj_t *symbol = text(mark, "?", 0, 0, 24, &font_ui_16, true);
    lv_obj_center(symbol);
    lv_obj_set_style_text_align(symbol, LV_TEXT_ALIGN_CENTER, 0);
}

static lv_obj_t *settings_item_at(lv_obj_t *parent, int x, int y, int width,
                                  const SettingsItem *item) {
    lv_obj_t *card = settings_item_base(parent, x, y, width, item);
    if (item->kind == SETTINGS_ITEM_SUBMENU || item->kind == SETTINGS_ITEM_ACTION) {
        const char *trailing = item->trailing_icon ? item->trailing_icon : "chevron-right";
        int size = item->trailing_icon ? 24 : 28;
        icon(card, trailing, width - 16 - size, (SETTINGS_ROW_HEIGHT - size) / 2, size,
             item->leading_icon ? fg : muted);
        if (item->accent_icon)
            icon(card, item->accent_icon, width - 83, (SETTINGS_ROW_HEIGHT - 28) / 2, 28,
                 app.accent);
        if (item->value) {
            lv_obj_t *value = text(card, item->value, 520, 0, 104, &font_ui_18, true);
            lv_obj_align(value, LV_ALIGN_RIGHT_MID, -48, 0);
            lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_RIGHT, 0);
        }
        if (item->status_icon) {
            icon(card, item->status_icon, 585, (SETTINGS_ROW_HEIGHT - 28) / 2, 28, fg);
            lv_obj_t *badge = box(card, 604, 48, 18, 18, false);
            lv_obj_clear_flag(badge, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_bg_color(badge, app.accent, 0);
            lv_obj_set_style_border_width(badge, 0, 0);
            lv_obj_set_style_radius(badge, 9, 0);
            icon(badge, "check", 1, 1, 16, lv_color_white());
        }
    } else if (item->kind == SETTINGS_ITEM_VALUE) {
        lv_obj_t *value =
            text(card, item->value ? item->value : "", 440, 0, 218, &font_ui_18, true);
        lv_obj_align(value, LV_ALIGN_RIGHT_MID, -16, 0);
        lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_RIGHT, 0);
    } else if (item->kind == SETTINGS_ITEM_TOGGLE) {
        settings_item_toggle(card, item->enabled, item->action != NULL);
    } else if (item->kind == SETTINGS_ITEM_SELECTOR) {
        settings_item_selector(card, item);
    }
    settings_item_help(card, item);
    return card;
}

lv_obj_t *settings_item(lv_obj_t *parent, int y, const SettingsItem *item) {
    return settings_item_at(parent, 0, y, SETTINGS_ROW_WIDTH, item);
}

void settings_submenu_pair(lv_obj_t *parent, int y, const SettingsItem *left,
                           const SettingsItem *right) {
    int width = (SETTINGS_ROW_WIDTH - SETTINGS_CARD_GAP) / 2;
    settings_item_at(parent, 0, y, width, left);
    settings_item_at(parent, width + SETTINGS_CARD_GAP, y, width, right);
}

void wifi_network_row(lv_obj_t *parent, int y, const char *ssid, const char *action,
                      int signal_level) {
    char signal_icon[24];
    snprintf(signal_icon, sizeof(signal_icon), "wifi-signal-%d", signal_level);
    SettingsItem item = {.kind = SETTINGS_ITEM_SUBMENU,
                         .label = ssid,
                         .action = action,
                         .leading_icon = signal_icon};
    settings_item(parent, y, &item);
}

void settings_choices(lv_obj_t *parent, int y, const char *title, const SettingsChoice *options,
                      int count) {
    if (count <= 0)
        return;
    text(parent, title, 2, y, SETTINGS_ROW_WIDTH - 1, &font_ui_20, false);
    bool colors = options[0].label == NULL;
    int inset = colors ? 6 : 0, gap = colors ? 11 : 10;
    int width = (SETTINGS_ROW_WIDTH - 2 * inset - gap * (count - 1)) / count;
    for (int i = 0; i < count; i++) {
        const SettingsChoice *choice = &options[i];
        int x = inset + i * (width + gap);
        if (!colors) {
            button(parent, choice->label, x, y + 32, width, 64, choice->action, choice->selected);
            continue;
        }
        lv_obj_t *b =
            button_fixed(parent, "", x, y + 32, width, 76, choice->action, choice->selected);
        lv_obj_set_style_bg_color(b, choice->color, 0);
        lv_obj_set_style_radius(b, 11, 0);
        lv_obj_set_style_border_width(b, 2, 0);
        if (choice->selected) {
            lv_obj_set_style_outline_color(b, app.accent, 0);
            lv_obj_set_style_outline_width(b, 3, 0);
            lv_obj_set_style_outline_pad(b, 3, 0);
        }
    }
}

bool ui_section_root(void) {
    const char *routes[] = {"move",        "heat",    "fans",       "filament", "tune",
                            "calibration", "files",   "recordings", "settings", "network",
                            "software",    "storage", "hardware",   "system"};
    for (unsigned i = 0; i < sizeof(routes) / sizeof(routes[0]); i++)
        if (!strcmp(app.route, routes[i]))
            return true;
    return false;
}
void ui_header(const char *title) {
    if (ui_section_root())
        return; /* Sidebar and selected tab already identify these sections. */
    button(app.content, "icon:arrow-left", 0, 19, 44, 44, "back", false);
    text(app.content, title, 64, 23, 602, &font_heading_28, false);
}

void footer(const char *left, const char *la, const char *right, const char *ra) {
    if (left)
        button_fixed(app.content, left, 0, 402, 296, 64, la, false);
    if (right)
        button_fixed(app.content, right, 378, 402, 296, 64, ra, true);
}
lv_obj_t *scroll_area(int top, int bottom) {
    lv_obj_t *o = lv_obj_create(app.content);
    current_scroll = o;
    lv_obj_remove_style_all(o);
    lv_obj_set_pos(o, 0, top);
    lv_obj_set_size(o, 674, bottom - top);
    lv_obj_set_scroll_dir(o, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(o, LV_SCROLLBAR_MODE_AUTO);
    lv_obj_set_style_width(o, 3, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_color(o, muted, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_opa(o, 120, LV_PART_SCROLLBAR);
    return o;
}
void center_message(const char *title, const char *detail, const char *label, const char *action) {
    lv_obj_t *t = text(app.content, title, 35, 205, 604, &font_ui_24, false);
    lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    t = text(app.content, detail, 35, 252, 604, &font_ui_18, true);
    lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    if (label)
        button(app.content, label, 212, 344, 250, 60, action, true);
}
static void presentation_dialog(const char *title, const char *detail, const char *left,
                                const char *left_action, const char *right,
                                const char *right_action) {
    lv_point_t size;
    lv_txt_get_size(&size, detail, &font_ui_18, 0, 0, 604, LV_TEXT_FLAG_NONE);
    if (size.y > 129) {
        center_message(title, "", NULL, NULL);
        lv_obj_t *area = scroll_area(252, 381);
        lv_obj_t *label = text(area, detail, 35, 0, 604, &font_ui_18, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
    } else {
        center_message(title, detail, NULL, NULL);
    }
    button_fixed(app.content, left, 0, 391, 296, 70, left_action, false);
    button_fixed(app.content, right, 378, 391, 296, 70, right_action, true);
}
bool ui_unavailable(const char *title, const char *verb) {
    const PresentationPolicy *policy = presentation_policy();
    /* Leave the page open while parking. The backend gates each XY move. */
    if (policy->stage != PRESENTATION_PRINTING ||
        (!strcmp(app.route, "move") && presentation_paused_service()))
        return false;
    char heading[200], detail[350];
    snprintf(heading, sizeof(heading), "%s %s", title, policy->title);
    snprintf(detail, sizeof(detail), "%s %s.", policy->detail, verb);
    bool mesh = !strcmp(app.route, "move") && J("settings.bed_mesh");
    if (mesh)
        presentation_dialog(heading, detail, "Back to print", "route:home", "Bed mesh",
                            "route:mesh");
    else
        center_message(heading, detail, "Back to print", "route:home");
    return true;
}
static void tab_row(const char *items[][3], int count, const char *selected, bool control) {
    lv_obj_t *line = box(app.content, 0, 78, 674, 2, false);
    lv_obj_set_style_radius(line, 0, 0);
    lv_obj_set_style_bg_color(line, edge, 0);
    lv_obj_clear_flag(line, LV_OBJ_FLAG_CLICKABLE);
    int width = 674 / count;
    for (int i = 0; i < count; i++) {
        const char **item = items[i];
        bool active = !strcmp(item[0], selected);
        char action[100];
        snprintf(action, sizeof(action), "route:%s", item[0]);
        bool blocked = *ui_control_reason(action);
        lv_obj_t *tab = button(app.content, "", i * width, 16, width, 64, action, active);
        lv_obj_set_style_radius(tab, 0, 0);
        lv_obj_set_style_border_width(tab, 0, 0);
        lv_obj_set_style_bg_opa(tab, active ? 120 : 0, 0);
        icon(tab,
             control && !strcmp(item[0], "filament") && !B("status.k2_cfs.fitted") ? "disc-3"
                                                                                   : item[2],
             (width - 24) / 2, 5, 24,
             blocked  ? muted
             : active ? app.accent
                      : fg);
        lv_obj_t *label = text(tab, item[1], 2, 35, width - 4, &font_ui_17, false);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(label, blocked ? muted : active ? app.accent : fg, 0);
        if (active) {
            lv_obj_t *underline = box(tab, 0, 61, width, 3, false);
            lv_obj_clear_flag(underline, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_radius(underline, 0, 0);
            lv_obj_set_style_border_width(underline, 0, 0);
            lv_obj_set_style_bg_color(underline, app.accent, 0);
        }
    }
}
void ui_tabs(bool settings, const char *selected) {
    const char *control[][3] = {
        {"move", "Move", "move"},  {"heat", "Thermals", "thermometer"},
        {"fans", "Fans", "fan"},   {"filament", "Filament", "cfs"},
        {"tune", "Tune", "gauge"}, {"calibration", "Calibrate", "activity"}};
    const char *options[][3] = {
        {"settings", "General", "monitor"},   {"network", "Network", "wifi"},
        {"storage", "Storage", "hard-drive"}, {"software", "Features", "puzzle"},
        {"hardware", "Hardware", "nozzle"},   {"system", "System", "settings"}};
    tab_row(settings ? options : control, 6, selected, !settings);
}
void ui_log_tabs(bool errors) {
    const char *logs[][3] = {{"history", "Status log", "history"},
                             {"errors", "Error log", "warning"}};
    tab_row(logs, 2, errors ? "errors" : "history", false);
}
void ui_file_tabs(bool recording) {
    const char *tabs[][3] = {{"files", "Print Files", "folder-open"},
                             {"recordings", "Timelapses", "video"}};
    tab_row(tabs, 2, recording ? "recordings" : "files", false);
}
void close_modal(void) {
    app.release_list = app.release_pages = app.release_back = NULL;
    app.update_install = NULL;
    app.update_filament = false;
    app.firmware_result_dialog[0] = 0;
    app.package_result_dialog[0] = 0;
    app.update_install_status = NULL;
    for (int i = 0; i < 3; i++)
        app.channel_buttons[i] = NULL;
    app.notice_id = 0;
    app.gcode_prompt_open = false;
    if (app.overlay) {
        lv_obj_del(app.overlay);
        app.overlay = NULL;
    }
    app.number_open = false;
    app.printer_fault_open = false;
    app.keyboard_visible = false;
    modal_kind[0] = 0;
}
void ui_close(void) {
    close_modal();
}
static void outside(lv_event_t *e) {
    if (lv_event_get_target(e) == app.overlay && !*app.firmware_result_dialog &&
        !*app.package_result_dialog && strcmp(modal_kind, "fault") &&
        strcmp(modal_kind, "operation")) {
        if (!strcmp(app.confirm, "discard"))
            app.notice_slot[0] = 0;
        close_modal();
    }
}
void modal_frame(const char *title, int x, int y, int w, int h, bool critical) {
    /* Preemption is not acknowledgement. Revisit the notice after this dialog. */
    if (app.notice_id) {
        if (app.last_notice == app.notice_id)
            app.last_notice--;
        if (app.last_filament_notice == app.notice_id)
            app.last_filament_notice--;
    }
    close_modal();
    app.overlay = lv_obj_create(app.screen);
    lv_obj_remove_style_all(app.overlay);
    lv_obj_set_size(app.overlay, WIDTH, HEIGHT);
    lv_obj_set_style_bg_color(app.overlay, lv_color_black(), 0);
    lv_obj_set_style_bg_opa(app.overlay, 175, 0);
    lv_obj_clear_flag(app.overlay, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(app.overlay, outside, LV_EVENT_CLICKED, NULL);
    lv_obj_t *frame = box(app.overlay, x, y, w, h, false);
    app.body = frame;
    lv_obj_t *t = text(frame, title, 20, 18, w - 40, &font_heading_28, false);
    lv_obj_set_height(t, 42);
    lv_label_set_long_mode(t, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    snprintf(modal_kind, sizeof(modal_kind), "%s", critical ? "fault" : "dialog");
}
void modal_message(const char *message) {
    lv_obj_t *area = lv_obj_create(app.body);
    lv_obj_remove_style_all(area);
    lv_obj_set_pos(area, 24, 72);
    lv_obj_set_size(area, 512, 198);
    lv_obj_set_scroll_dir(area, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(area, LV_SCROLLBAR_MODE_AUTO);
    lv_obj_set_style_width(area, 3, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_color(area, muted, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_opa(area, 120, LV_PART_SCROLLBAR);
    lv_point_t size;
    lv_txt_get_size(&size, message, &font_ui_20, 0, 0, 500, LV_TEXT_FLAG_NONE);
    lv_obj_t *label =
        text(area, message, 6, size.y < 198 ? (198 - size.y) / 2 : 0, 500, &font_ui_20, false);
    lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
}
void ui_notice(const char *title, const char *message) {
    modal_frame(title, 120, 60, 560, 360, true);
    modal_message(message);
    button(app.body, "OK", 160, 282, 240, 56, "close", true);
}
void ui_confirm(const char *message, const char *command) {
    snprintf(app.confirm, sizeof(app.confirm), "%s", command);
    snprintf(app.confirm_message, sizeof(app.confirm_message), "%s", message);
    cJSON *parsed = cJSON_Parse(command);
    const char *kind = jstr(parsed, "action", "");
    const char *title =
        !strcmp(kind, "slot_clear")
            ? (!strcmp(jstr(parsed, "slot", ""), "E") ? "Reset spool holder?" : "Reset CFS slot?")
        : !strcmp(kind, "mesh_profile")
            ? (!strcmp(jstr(parsed, "operation", ""), "delete")   ? "Delete mesh profile?"
               : !strcmp(jstr(parsed, "operation", ""), "rename") ? "Rename mesh profile?"
                                                                  : "Change mesh profile?")
        : !strcmp(kind, "bridge_delete") ? "Delete Creality Cloud registration?"
        : !strcmp(kind, "motors")        ? "Unlock motors?"
        : !strcmp(kind, "restart")       ? "Restart printer control?"
        : (!strcmp(kind, "delete_file") || !strcmp(kind, "delete_recording")) ? "Delete file?"
        : !strcmp(kind, "micro_swiss")        ? "Confirm hotend installation"
        : !strcmp(kind, "hardware_apply")     ? "Apply hardware settings?"
        : !strcmp(command, "hardware_unload") ? "Unload filament"
        : !strcmp(kind, "firmware_restart")   ? "Restart controller firmware?"
        : !strcmp(kind, "system_reboot")      ? "Reboot system?"
                                              : "Confirm";
    modal_frame(title, 120, 60, 560, 360, false);
    modal_message(message);
    button(app.body, "Cancel", 24, 282, 230, 56, "close", false);
    const char *label =
        (!strcmp(kind, "delete_file") || !strcmp(kind, "delete_recording")) ? "OK" : "Continue";
    if (!strcmp(command, "discard"))
        label = "Discard changes";
    else if (!strcmp(kind, "bridge_delete"))
        label = "Delete";
    else if (!strcmp(kind, "slot_clear"))
        label = "Reset";
    else if (!strcmp(kind, "mesh_profile"))
        label = !strcmp(jstr(parsed, "operation", ""), "delete")   ? "Delete"
                : !strcmp(jstr(parsed, "operation", ""), "rename") ? "Rename"
                                                                   : "Continue";
    else if (!strcmp(kind, "motors"))
        label = "Unlock motors";
    else if (!strcmp(kind, "cancel"))
        label = cJSON_GetObjectItemCaseSensitive(parsed, "exclude_names") ? "OK" : "Stop print";
    else if (!strcmp(kind, "hardware_apply"))
        label = "Apply settings";
    else if (!strcmp(command, "hardware_unload"))
        label = "Open Filament";
    else if (!strcmp(kind, "restart"))
        label = "Restart Klipper";
    else if (!strcmp(kind, "firmware_restart"))
        label = "Firmware restart";
    else if (!strcmp(kind, "system_reboot"))
        label = "Reboot system";
    else if (!strcmp(kind, "usb_format"))
        label = "Format USB";
    else if (!strcmp(kind, "micro_swiss"))
        label = "It's installed";
    else if (!strcmp(kind, "calibrate"))
        label = "Start calibration";
    else if (!strcmp(kind, "save_config"))
        label = "Save configuration";
    button(app.body, label, 306, 282, 230, 56, "confirmed", true);
    cJSON_Delete(parsed);
}
void ui_send(cJSON *value) {
    char *raw = cJSON_PrintUnformatted(value);
    cJSON_Delete(value);
    ui_command(raw);
    free(raw);
}
/* A fixture never reaches the printer. Apply only local list edits and the
 * time-lapse switch so desktop previews can exercise these UI workflows. */
static void fixture_action(const char *command) {
    cJSON *request = cJSON_Parse(command);
    const char *action = jstr(request, "action", "");
    if (!strcmp(action, "mesh_profile")) {
        mesh_fixture(request);
        cJSON_Delete(request);
        return;
    }
    bool recording = !strcmp(action, "delete_recording");
    if ((recording || !strcmp(action, "delete_file")) && jbool(request, "confirm", false)) {
        cJSON *rows = J(recording ? "platform.recordings" : "files");
        const char *path = jstr(request, "path", "");
        for (int i = cJSON_GetArraySize(rows) - 1; i >= 0; i--)
            if (!strcmp(jstr(cJSON_GetArrayItem(rows, i), "path", ""), path))
                cJSON_DeleteItemFromArray(rows, i);
        app.dirty = true;
    } else if (!strcmp(action, "preference") &&
               (!strcmp(jstr(request, "key", ""), "cfs_insertion_read") ||
                !strcmp(jstr(request, "key", ""), "cfs_startup_read") ||
                !strcmp(jstr(request, "key", ""), "cfs_auto_refill")) &&
               cJSON_IsBool(cJSON_GetObjectItemCaseSensitive(request, "value"))) {
        const char *key = jstr(request, "key", "");
        cJSON *prefs = J("prefs");
        if (cJSON_IsObject(prefs)) {
            cJSON_DeleteItemFromObjectCaseSensitive(prefs, key);
            cJSON_AddBoolToObject(prefs, key, jbool(request, "value", false));
        }
        app.dirty = true;
    } else if (!strcmp(action, "timelapse")) {
        const char *key = cJSON_HasObjectItem(request, "add_opening") ? "add_opening" : "enabled";
        cJSON *settings = J("platform.timelapse");
        if (cJSON_IsObject(settings) &&
            cJSON_IsBool(cJSON_GetObjectItemCaseSensitive(request, key)))
            cJSON_ReplaceItemInObjectCaseSensitive(settings, key,
                                                   cJSON_CreateBool(jbool(request, key, false)));
        app.dirty = true;
    }
    cJSON_Delete(request);
}
void ui_command(const char *command) {
    if (app.restart_waiting && !app.restart_expired && recovery_action(command))
        return;
    cJSON *request = cJSON_Parse(command);
    const char *action = jstr(request, "action", "");
    const char *argument = jstr(request, !strcmp(action, "temperature") ? "heater" : "axis", "");
    bool allowed = request && presentation_allows_command(action, argument);
    cJSON_Delete(request);
    if (!allowed)
        return;
    if (*ui_control_reason(command))
        return;
    if (app.fixture) {
        if (*app.command_record) {
            FILE *file = fopen(app.command_record, "a");
            if (file) {
                fprintf(file, "%s\n", command);
                fclose(file);
            }
        }
        fixture_action(command);
        command_sent(command);
        return;
    }
    if (!platform_send(command))
        ui_transport_lost();
    else
        command_sent(command);
}
static void number_draw(void) {
    modal_frame(app.number_title, 150, 22, 500, 436, false);
    app.number_open = true;
    lv_obj_t *window = box(app.body, 14, 56, 470, 73, false);
    lv_obj_set_style_bg_color(window, bg, 0);
    const char *unit =
        !strcmp(app.number_kind, "position") || !strcmp(app.number_kind, "hardware_offset") ? "mm"
        : !strcmp(app.number_kind, "temperature") || !strcmp(app.number_kind, "draft") ||
                !strcmp(app.number_kind, "screw_temperature")
            ? "°C"
            : "%";
    lv_obj_t *hint = text(window,
                          !strcmp(app.number_kind, "hardware_offset") ? "Coil offset"
                          : !strcmp(app.number_kind, "position")      ? "Position"
                                                                      : "Target",
                          0, 8, 468, &font_ui_14, true);
    lv_obj_set_style_text_align(hint, LV_TEXT_ALIGN_CENTER, 0);
    char with_unit[60];
    snprintf(with_unit, sizeof(with_unit), "%s %s", app.number_text, unit);
    number_label = text(window, with_unit, 8, 32, 452, &font_ui_25, false);
    lv_obj_set_style_text_align(number_label, LV_TEXT_ALIGN_CENTER, 0);
    if (strcmp(app.number_kind, "hardware_offset")) {
        char limits[100];
        snprintf(limits, sizeof(limits), "%g – %g", app.number_min, app.number_max);
        lv_obj_t *t = text(app.body, limits, 20, 135, 460, &font_ui_14, true);
        lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    }
    const char *keys[] = {"7", "8", "9", "⌫",   "4", "5", "6", "Cancel",
                          "1", "2", "3", "Set", "0", ".", "±"};
    for (int i = 0; i < 15; i++) {
        char action[60];
        snprintf(action, sizeof(action), "number:%s", keys[i]);
        lv_obj_t *key_button = button(app.body,
                                      i == 3 ? "icon:delete"
                                      : i == 11 && !strcmp(app.number_kind, "position") ? "Move"
                                                                                        : keys[i],
                                      14 + (i % 4) * 119, 162 + (i / 4) * 66, 113,
                                      i == 11 ? 126 : 60, action, i == 11);
        if (i != 3) {
            lv_obj_t *caption = lv_obj_get_child(key_button, 0);
            lv_obj_set_style_text_font(caption,
                                       i == 7    ? &font_ui_18
                                       : i == 11 ? &font_ui_20
                                                 : &font_ui_24,
                                       0);
            lv_obj_align(caption, LV_ALIGN_CENTER, 0, 0);
        }
        if (i == 11)
            number_set = key_button;
        if (i == 14 && app.number_min >= 0) {
            lv_obj_add_state(key_button, LV_STATE_DISABLED);
            lv_obj_set_style_opa(key_button, 100, 0);
        }
    }
}
void ui_number(const char *title, const char *kind, const char *key, double value, double min,
               double max) {
    snprintf(app.number_title, sizeof(app.number_title), "%s", title);
    snprintf(app.number_kind, sizeof(app.number_kind), "%s", kind);
    snprintf(app.number_key, sizeof(app.number_key), "%s", key);
    snprintf(app.number_text, sizeof(app.number_text), "%g", value);
    app.number_min = min;
    app.number_max = max;
    app.number_replace = true;
    number_draw();
}
static void number_key(const char *key) {
    if (!strcmp(key, "Cancel")) {
        close_modal();
        return;
    }
    if (!strcmp(key, "Set")) {
        char *end = NULL;
        double value = strtod(app.number_text, &end);
        if (!*app.number_text || *end || !isfinite(value) || value < app.number_min ||
            value > app.number_max) {
            if (!strcmp(app.number_kind, "hardware_offset"))
                ui_notice("Invalid offset", "Enter a valid number.");
            else
                ui_notice("Value out of range", "Use a value within the configured limits.");
            return;
        }
        close_modal();
        if (!strcmp(app.number_kind, "screw_temperature")) {
            bed_screw_wizard_set_temperature(app.number_key, value);
            return;
        }
        if (!strcmp(app.number_kind, "draft")) {
            cJSON_ReplaceItemInObject(app.draft, "nozzle_temp", cJSON_CreateNumber(value));
            app.edit_dirty = true;
            app.dirty = true;
            return;
        }
        if (!strcmp(app.number_kind, "hardware_offset")) {
            hardware_preview_set_offset(app.number_key, value);
            return;
        }
        cJSON *r = cJSON_CreateObject();
        cJSON_AddStringToObject(r, "action", app.number_kind);
        cJSON_AddStringToObject(r,
                                !strcmp(app.number_kind, "temperature") ? "heater"
                                : !strcmp(app.number_kind, "position")  ? "axis"
                                                                        : "key",
                                app.number_key);
        cJSON_AddNumberToObject(r, "value", value);
        ui_send(r);
        return;
    }
    size_t n = strlen(app.number_text);
    if (!strcmp(key, "⌫")) {
        if (n)
            app.number_text[n - 1] = 0;
        app.number_replace = false;
    } else if (!strcmp(key, "±")) {
        if (app.number_min < 0) {
            if (app.number_text[0] == '-')
                memmove(app.number_text, app.number_text + 1, n);
            else if (n < sizeof(app.number_text) - 2) {
                memmove(app.number_text + 1, app.number_text, n + 1);
                app.number_text[0] = '-';
            }
        }
    } else if (n < 12) {
        if (app.number_replace) {
            app.number_text[0] = 0;
            n = 0;
            app.number_replace = false;
        }
        if (strcmp(key, ".") || !strchr(app.number_text, '.'))
            strncat(app.number_text, key, sizeof(app.number_text) - strlen(app.number_text) - 1);
    }
    char shown[60];
    snprintf(shown, sizeof(shown), "%s %s", app.number_text,
             !strcmp(app.number_kind, "position") || !strcmp(app.number_kind, "hardware_offset")
                 ? "mm"
             : !strcmp(app.number_kind, "temperature") || !strcmp(app.number_kind, "draft") ||
                     !strcmp(app.number_kind, "screw_temperature")
                 ? "°C"
                 : "%");
    lv_label_set_text(number_label, shown);
    number_validate();
}
static void number_validate(void) {
    char *end = NULL;
    double value = strtod(app.number_text, &end);
    bool valid = *app.number_text && !*end && isfinite(value) && value >= app.number_min &&
                 value <= app.number_max;
    if (valid && !*ui_control_reason("number:Set")) {
        lv_obj_clear_state(number_set, LV_STATE_DISABLED);
        lv_obj_set_style_opa(number_set, 255, 0);
    } else {
        lv_obj_add_state(number_set, LV_STATE_DISABLED);
        lv_obj_set_style_opa(number_set, 100, 0);
    }
}

static void report_visible_page(void) {
    if (!app.fixture && app.service_link) {
        cJSON *r = cJSON_CreateObject();
        cJSON_AddStringToObject(r, "action", "view");
        cJSON_AddStringToObject(r, "page", app.route);
        char *raw = cJSON_PrintUnformatted(r);
        cJSON_Delete(r);
        if (!platform_send(raw))
            ui_transport_lost();
        free(raw);
    }
}

static bool unread_printer_error_in(const cJSON *snapshot) {
    cJSON *notice;
    cJSON_ArrayForEach(notice, jget(snapshot, "notices")) {
        if (jbool(notice, "fault", false))
            return true;
    }
    return false;
}

static bool unread_printer_error(void) {
    return unread_printer_error_in(app.data);
}

static bool automatic_recovery;

void ui_refresh_browser(bool recording, bool show_immediately) {
    cJSON *request = cJSON_CreateObject();
    cJSON_AddStringToObject(request, "action", recording ? "recordings" : "files");
    if (!recording)
        cJSON_AddStringToObject(request, "source", "gcodes");
    browser_pull_submitting = show_immediately;
    ui_send(request);
    browser_pull_submitting = false;
}

static bool filament_editor_route(const char *route) {
    return !strcmp(route, "edit") || !strcmp(route, "materials") || !strcmp(route, "colors");
}

/* Keep the Home shortcut and bottom-left alert on the same live route. */
static const char *sidebar_print_alert_route(void) {
    if (presentation_policy()->surface == WARNING || !app.connected ||
        B("status.bed_inspection.blocked"))
        return "";
    return presentation_print_alert_route();
}

/* Alert pages describe live conditions, never historical notifications. */
static bool route_available(const char *route) {
    if (presentation_cfs_startup() != CFS_NONE && filament_editor_route(route))
        return false;
    if (!strcmp(route, "bed_debris"))
        return B("status.bed_inspection.blocked");
    if (!strcmp(route, "failed_print") || !strcmp(route, "no_extrusion"))
        return !strcmp(route, presentation_print_alert_route());
    return true;
}

static void discard_inactive_alerts(void) {
    bool from_alert = !route_available(app.route);
    int retained = 0;
    for (int i = 0; i < app.history_count; i++) {
        if (route_available(app.history[i])) {
            if (retained != i)
                memcpy(app.history[retained], app.history[i], sizeof(app.history[0]));
            retained++;
        } else if (!strcmp(app.route, "objects"))
            from_alert = true;
    }
    app.history_count = retained;
    if (from_alert)
        ui_route(B("first_run.required") ? "first_run" : "home", true);
}

void ui_route(const char *route, bool back) {
    if (!route_available(route))
        return;
    bool editing = !strcmp(app.route, "edit") || !strcmp(app.route, "materials") ||
                   !strcmp(app.route, "colors");
    bool saving = false;
    cJSON *operation;
    cJSON_ArrayForEach(operation, J("operations")) {
        saving |= !strcmp(jstr(operation, "action", ""), "slot_save") &&
                  !strcmp(jstr(operation, "slot", ""), app.selected_slot);
    }
    if (app.edit_dirty && editing && !saving && (*app.notice_slot || strcmp(route, "edit")) &&
        strcmp(route, "materials") && strcmp(route, "colors")) {
        snprintf(app.pending_route, sizeof(app.pending_route), "%s", route);
        ui_confirm("Discard unsaved filament changes?", "discard");
        return;
    }
    if (!strcmp(route, "filament") && strcmp(app.route, "filament") && !editing)
        app.select_feeding_cfs = true;
    close_modal();
    bool route_changed = strcmp(route, app.route) != 0;
    if (route_changed) {
        app.channel_unlock_taps = 0;
        app.pending_position_axis = 0;
        browser_pull_pending = false;
        route_generation++;
    }
    bool switch_file_tabs = (!strcmp(route, "files") && !strcmp(app.route, "recordings")) ||
                            (!strcmp(route, "recordings") && !strcmp(app.route, "files"));
    if (!back && !switch_file_tabs && strcmp(route, app.route) && app.history_count < 80)
        snprintf(app.history[app.history_count++], 48, "%s", app.route);
    if (!strcmp(route, "timezone") && strcmp(app.route, "timezone"))
        app.timezone_draft[0] = '\0';
    if (strcmp(route, "file"))
        app.preview_waiting = false;
    tune_entry_pending = app.rendered && !strcmp(route, "tune") && strcmp(app.route, "tune") &&
                         (app.printing || app.paused) && !tune_values_ready();
    tune_entered_at = lv_tick_get();
    automatic_recovery = false;
    snprintf(app.route, sizeof(app.route), "%s", route);
    report_visible_page();
    if (!strcmp(route, "errors") && unread_printer_error()) {
        cJSON *request = cJSON_CreateObject();
        cJSON_AddStringToObject(request, "action", "ack_errors");
        ui_send(request);
    }
    if (route_changed && browser_page() && (app.rendered || (!app.fixture && app.service_link)))
        ui_refresh_browser(!strcmp(app.route, "recordings"), false);
    const char *controls[] = {"move", "heat", "fans", "filament", "tune", "calibration"};
    const char *settings[] = {"settings", "network", "storage", "software", "hardware", "system"};
    for (int i = 0; i < 6; i++)
        if (!strcmp(route, controls[i]))
            snprintf(app.control_tab, sizeof(app.control_tab), "%s", route);
    for (int i = 0; i < 6; i++)
        if (!strcmp(route, settings[i]))
            snprintf(app.settings_tab, sizeof(app.settings_tab), "%s", route);
    app.dirty = true;
}
void ui_action(const char *action) {
    /* A subsequent user gesture supersedes a deferred position editor. */
    if (strncmp(action, "position:", 9))
        app.pending_position_axis = 0;
    if (presentation_policy()->stage == PRESENTATION_PACKAGE_COMPLETE &&
        !strcmp(action, "packages_ok")) {
        app.packages_complete = false;
        app.history_count = 0;
        app.nav_dirty = true;
        ui_route("home", true);
        return;
    }
    if (presentation_policy()->stage == PRESENTATION_FIRMWARE_COMPLETE &&
        !strcmp(action, "firmware_ok")) {
        if (views_acknowledge_firmware_success()) {
            app.history_count = 0;
            app.nav_dirty = true;
            ui_route("home", true);
        }
        return;
    }
    if (presentation_policy()->surface == EXCEPTION)
        return;
    if (first_run_action(action))
        return;
    if (B("first_run.required") && !strcmp(app.route, "bed_debris") &&
        (!strncmp(action, "route:", 6) || !strcmp(action, "back")))
        return;
    if (bed_screw_navigation_locked() && !strncmp(action, "route:", 6))
        return;
    if (app.fixture && !*ui_control_reason(action) && bed_screw_wizard_action(action))
        return;
    PresentationStage stage = presentation_policy()->stage;
    if (stage == PRESENTATION_HARDWARE_WORKFLOW && strcmp(action, "cartographer_dismiss"))
        return;
    bool navigating = !strncmp(action, "route:", 6) || !strcmp(action, "back");
    bool discarding =
        !strcmp(action, "confirmed") && app.overlay && !strcmp(app.confirm, "discard");
    if (!app.service_link && !navigating && strcmp(action, "close"))
        return;
    if (stage != PRESENTATION_HARDWARE_WORKFLOW && presentation_blocks_page(app.route) &&
        !navigating && !discarding && strcmp(action, "close"))
        return;
    if (tune_entry_pending && strcmp(rendered_route, app.route) && strncmp(action, "route:", 6) &&
        strcmp(action, "back"))
        return; /* Old page stays visible during the grace period, but cannot submit controls. */
    if (*ui_control_reason(action))
        return;
    if (!app.fixture && app.service_link) {
        if (!platform_send("{\"action\":\"activity\"}")) {
            ui_transport_lost();
            return;
        }
        if (B("platform.asleep"))
            return;
    }
    if (!app.fixture && bed_screw_wizard_action(action))
        return;
    if (!strcmp(action, "close") || !strcmp(action, "route:update"))
        views_acknowledge_firmware_result();
    if (!strcmp(action, "close"))
        views_acknowledge_package_failure();
    if (!strncmp(action, "route:", 6)) {
        const char *route = action + 6;
        if (!strcmp(route, "home") && J("gcode_prompt.filament")) {
            const char *alert = sidebar_print_alert_route();
            if (*alert)
                route = alert;
        }
        ui_route(route, false);
        return;
    }
    if (!strcmp(action, "back")) {
        while (app.history_count && !route_available(app.history[app.history_count - 1]))
            app.history_count--;
        if (app.history_count)
            ui_route(app.history[--app.history_count], true);
        else
            ui_route("home", true);
        return;
    }
    if (!strcmp(action, "close")) {
        if (!strcmp(app.confirm, "discard"))
            app.notice_slot[0] = 0;
        close_modal();
        return;
    }
    if (!strcmp(action, "confirmed")) {
        if (!app.overlay || !*app.confirm)
            return;
        char command[sizeof(app.confirm)];
        snprintf(command, sizeof(command), "%s", app.confirm);
        close_modal();
        if (!strcmp(command, "discard")) {
            app.edit_dirty = false;
            ui_route(app.pending_route, false);
        } else if (!strcmp(command, "hardware_unload"))
            ui_route("filament", false);
        else
            ui_command(command);
        return;
    }
    if (!strncmp(action, "number:", 7)) {
        number_key(action + 7);
        return;
    }
    if (action[0] == '{') {
        ui_command(action);
        return;
    }
    views_action(action);
}
void ui_init(const char *assets, const char *socket) {
    memset(&app, 0, sizeof(app));
    app.restart_started = app.backend_started = lv_tick_get();
    snprintf(app.assets, sizeof(app.assets), "%s", assets);
    snprintf(app.socket, sizeof(app.socket), "%s", socket);
    snprintf(app.route, sizeof(app.route), "home");
    snprintf(app.control_tab, sizeof(app.control_tab), "move");
    snprintf(app.settings_tab, sizeof(app.settings_tab), "settings");
    app.selected_slot[0] = 0;
    snprintf(app.filter, sizeof(app.filter), "All");
    app.step = 10;
    app.zoom = 1;
    app.mapping = cJSON_CreateObject();
    app.object_selection = cJSON_CreateArray();
    app.accent = lv_color_hex(0x3d8bfd);
    bg = lv_color_hex(0x07090c);
    panel = lv_color_hex(0x151a22);
    edge = lv_color_hex(0x343e4b);
    fg = lv_color_hex(0xf0f3f7);
    muted = lv_color_hex(0xa4aebb);
    app.screen = lv_scr_act();
    lv_obj_remove_style_all(app.screen);
    lv_obj_set_style_bg_color(app.screen, bg, 0);
    lv_obj_set_style_bg_opa(app.screen, 255, 0);
    lv_obj_set_style_radius(app.screen, 0, 0);
    lv_obj_set_style_clip_corner(app.screen, false, 0);
    lv_obj_set_style_border_color(app.screen, edge, 0);
    lv_obj_set_style_border_width(app.screen, 0, 0);
    lv_obj_clear_flag(app.screen, LV_OBJ_FLAG_SCROLLABLE);
    app.content = lv_obj_create(app.screen);
    lv_obj_remove_style_all(app.content);
    lv_obj_set_pos(app.content, LEFT, 0);
    lv_obj_set_size(app.content, 678, 480);
    app.dirty = true;
}
/* Home retains value widgets between snapshots. Rebuild its static artwork
 * and controls only when one of their actual inputs changes. */
static void home_state(char *buffer, size_t size) {
    snprintf(buffer, size, "%s|%d|%d|%g|%g|%g|%g|%s|%s", S("status.k2_cfs.active_slot"),
             B("status.k2_cfs.online"),
             B("status.filament_switch_sensor filament_sensor.filament_detected"),
             N("status.output_pin chamber_led.value"), N("status.fan.speed"),
             N("status.fan_generic auxiliary_fan.speed"), N("status.fan_generic exhaust_fan.speed"),
             S("platform.printer_image"), S("platform.thumbnail"));
    /* Presence/structure can add controls; colour edits only tint existing
     * dots and spool masks in views_refresh(), preserving the cached image. */
    cJSON *record;
    cJSON_ArrayForEach(record, J("slots")) {
        size_t used = strlen(buffer);
        if (used < size)
            snprintf(buffer + used, size - used, "|%s:%d", jstr(record, "slot", ""),
                     jbool(record, "loaded", false));
        /* The external shortcut owns a material label and a colour ring;
         * unlike CFS dots, those are built together by home_spool(). */
        if (!B("status.k2_cfs.fitted") && !strcmp(jstr(record, "slot", ""), "E")) {
            used = strlen(buffer);
            if (used < size)
                snprintf(buffer + used, size - used, "|%s:%s:%d", jstr(record, "type", ""),
                         jstr(record, "color", ""), jbool(record, "rfid_identified", false));
        }
    }
}
static void move_state(char *buffer, size_t size) {
    bool enabled = false;
    cJSON *stepper;
    cJSON_ArrayForEach(stepper, J("status.stepper_enable.steppers")) enabled |=
        cJSON_IsTrue(stepper);
    snprintf(buffer, size, "%s|%d|%d|%g|%d", S("status.toolhead.homed_axes"), enabled,
             B("status.extruder.can_extrude") &&
                 N("status.extruder.temperature") >=
                     jnum(app.data, "settings.extruder.min_extrude_temp", 170),
             jnum(app.data, "settings.extruder.max_extrude_only_distance", 50),
             cJSON_IsObject(J("settings.extruder")));
}
static bool klipper_fault(void) {
    const char *state = S("status.webhooks.state");
    return app.connected && (!strcmp(state, "error") || !strcmp(state, "shutdown"));
}

static void show_printer_recovery(bool was_faulted) {
    PresentationSurface surface = presentation_policy()->surface;
    if (automatic_recovery && surface == NORMAL)
        ui_route("home", true);
    if (!klipper_fault() || surface != WARNING)
        return;
    /* Keep faults in the log without replaying their dialogs after recovery. */
    cJSON *notice;
    cJSON_ArrayForEach(notice, J("notices")) {
        uint64_t id = (uint64_t)jnum(notice, "id", 0);
        if (jbool(notice, "fault", false) && id > app.recovery_fault_id)
            app.recovery_fault_id = id;
    }
    /* Preserve user input and update responses that work independently of Klipper. */
    if (was_faulted || app.edit_dirty || app.keyboard_visible || !strcmp(app.route, "update"))
        return;
    if (strcmp(app.route, "printer_status")) {
        ui_route("printer_status", true);
        automatic_recovery = true;
    }
}

static void finish_object_skip(void) {
    cJSON_Delete(app.object_selection);
    app.object_selection = cJSON_CreateArray();
    if (strcmp(app.route, "objects"))
        return;
    if (!strcmp(presentation_print_alert_route(), "failed_print")) {
        if (app.history_count && !strcmp(app.history[app.history_count - 1], "failed_print"))
            app.history_count--;
        ui_route("failed_print", true);
    } else {
        app.history_count = 0;
        ui_route("home", true);
    }
}

void ui_data(cJSON *data) {
    if (!cJSON_IsObject(data)) {
        cJSON_Delete(data);
        return;
    }
    bool patch = jbool(data, "_screen_patch", false);
    if (patch && (!app.data || strcmp(S("session"), jstr(data, "session", "")))) {
        cJSON_Delete(data);
        return; /* A new connection must establish a complete baseline first. */
    }
    ui_resources_load(data);
    static uint64_t result_ids[32];
    static unsigned result_cursor;
    PresentationStage previous_stage = presentation_policy()->stage;
    bool previous_motors = presentation_motors_pending();
    bool was_klipper_restarting = B("klipper_restarting");
    bool previous_link = app.service_link;
    bool was_faulted = klipper_fault();
    bool previous_error_warning = unread_printer_error();
    bool view_changed = ui_view_changed(app.data, data);
    bool policy_changed =
        !json_equal(J("availability"), json_update_value(app.data, data, "availability"));
    bool activity_changed =
        !json_equal(J("operations"), json_update_value(app.data, data, "operations")) ||
        !json_equal(J("operation"), json_update_value(app.data, data, "operation")) ||
        !json_equal(J("filament_activity"), json_update_value(app.data, data, "filament_activity"));
    bool session_changed = strcmp(S("session"), jstr(data, "session", "")) != 0;
    if (session_changed || !json_equal(J("printer_generation"),
                                       json_update_value(app.data, data, "printer_generation")))
        app.pending_position_axis = 0;
    char previous_home[1024];
    home_state(previous_home, sizeof(previous_home));
    char previous_move[256];
    move_state(previous_move, sizeof(previous_move));
    bool old_asleep = B("platform.asleep");
    bool refresh_changed =
        !json_equal(J("files_refresh"), json_update_value(app.data, data, "files_refresh")) ||
        !json_equal(J("recordings_refresh"),
                    json_update_value(app.data, data, "recordings_refresh"));
    bool wifi_busy = B("wifi.busy");
    bool boot_pending = B("boot_firmware.pending");
    bool webui_pending = B("software_controls.webui.pending");
    bool old_print = app.printing, old_pause = app.paused;
    bool old_service_pause = presentation_service_recovery();
    char previous_file[1024];
    snprintf(previous_file, sizeof(previous_file), "%s", S("status.print_stats.filename"));
    int old_heaters = cJSON_GetArraySize(J("heaters"));
    bool old_fitted = B("status.k2_cfs.fitted");
    CfsStartup old_cfs = presentation_cfs_startup();
    bool had_update = ui_update_available();
    if (!json_equal(J("software.stage"), json_update_value(app.data, data, "software.stage")))
        app.dirty = true;
    if (!json_equal(J("software.firmware_attempt"),
                    json_update_value(app.data, data, "software.firmware_attempt")) ||
        !json_equal(J("software.firmware_installed_version"),
                    json_update_value(app.data, data, "software.firmware_installed_version"))) {
        if (previous_stage == PRESENTATION_FIRMWARE_COMPLETE)
            platform_cancel_touch();
        app.dirty = true;
    }
    bool was_bed_blocked = B("status.bed_inspection.blocked");
    const char *previous_alert = presentation_print_alert_route();
    if (browser_pull_pending) {
        const char *key = !strcmp(app.route, "recordings") ? "recordings_refresh" : "files_refresh";
        const cJSON *next = json_update_value(app.data, data, key);
        if (session_changed || jnum(next, "revision", 0) != jnum(J(key), "revision", 0)) {
            browser_pull_pending = false;
            app.dirty = true;
        }
    }
    app.data = json_update(app.data, data);
    data = app.data;
    CfsStartup cfs = presentation_cfs_startup();
    if (old_cfs != cfs) {
        app.nav_dirty = app.dirty = true;
        if (cfs != CFS_NONE) {
            app.notice_slot[0] = 0;
            /* Defer an open filament notice without acknowledging it. */
            if (app.notice_id && app.notice_id == app.last_filament_notice) {
                app.last_filament_notice--;
                close_modal();
            }
            if (!strcmp(app.route, "filament")) {
                platform_cancel_touch();
                if (!app.notice_id && !app.gcode_prompt_open)
                    close_modal();
            }
        }
    }
    if (cfs != CFS_NONE && filament_editor_route(app.route)) {
        /* The editor's slot inventory belongs to the previous ready session.
         * Return to the waiting view rather than saving stale spool details. */
        platform_cancel_touch();
        cJSON_Delete(app.draft);
        app.draft = NULL;
        app.edit_dirty = false;
        app.notice_slot[0] = 0;
        ui_route("filament", true);
    }
    if (had_update != ui_update_available() || activity_changed || refresh_changed ||
        wifi_busy != B("wifi.busy") || boot_pending != B("boot_firmware.pending") ||
        webui_pending != B("software_controls.webui.pending") ||
        previous_error_warning != unread_printer_error())
        app.nav_dirty = true;
    if (app.preview_waiting && (session_changed || N("file_read.preview_id") == app.preview_id))
        app.preview_waiting = false;
    if (session_changed && (app.notice_id || app.gcode_prompt_open))
        close_modal();
    if (app.notice_id) {
        bool pending = false;
        cJSON *notice;
        cJSON_ArrayForEach(notice, J("notices")) pending |=
            (uint64_t)jnum(notice, "id", 0) == app.notice_id;
        if (!pending) {
            close_modal();
            app.dirty = true;
        }
    }
    app.connected = B("connected");
    app.update_reconnecting = false;
    /* Keep the result through refreshes, including a restarted touchscreen's first status. */
    const char *job = S("software.package_success");
    if (B("package_updating"))
        app.packages_complete = false;
    else if (*job && strcmp(job, app.completed_package_job)) {
        snprintf(app.completed_package_job, sizeof(app.completed_package_job), "%s", job);
        app.packages_complete = true;
    }
    /* A fresh backend snapshot can arrive before its first firmware.status reply. */
    if (!B("firmware_status_pending") || B("firmware_updating"))
        app.firmware_reconnecting = false;
    app.service_link = true;
    bool bed_blocked = B("status.bed_inspection.blocked");
    const char *alert = presentation_print_alert_route();
    bool alert_changed = strcmp(previous_alert, alert) != 0;
    if (alert_changed || (session_changed && *alert))
        app.nav_dirty = true;
    if (*alert && (alert_changed || session_changed) &&
        !(old_service_pause && !session_changed && !strcmp(alert, "no_extrusion") &&
          !strcmp(app.route, "move"))) {
        ui_route(alert, false);
    }
    if (bed_blocked != was_bed_blocked || (session_changed && bed_blocked)) {
        app.nav_dirty = true;
        if (bed_blocked)
            ui_route("bed_debris", false);
    }
    discard_inactive_alerts();
    if (!previous_link || !patch)
        report_visible_page();
    if (!previous_link && !app.fixture && app.service_link && browser_page())
        ui_refresh_browser(!strcmp(app.route, "recordings"), false);
    app.ever_service = true;
    ConnectionMode actual = presentation_connection_state();
    if (app.restart_waiting) {
        bool startup_fault =
            !B("klipper_restarting") && klipper_fault() && (was_klipper_restarting || !was_faulted);
        if (!strcmp(app.restart_action, "system_reboot")) {
            /* The backend session changes after reboot. Klipper can stop first. */
            app.restart_seen_disconnect |= session_changed;
            if (app.restart_seen_disconnect && (actual == CONNECTION_READY || klipper_fault()))
                restart_end(false);
        } else if (startup_fault ||
                   (actual == CONNECTION_READY &&
                    (app.restart_seen_disconnect ||
                     (uint64_t)N("printer_generation") != app.restart_generation))) {
            restart_end(false);
        } else if (actual != CONNECTION_READY) {
            app.restart_seen_disconnect = true;
        }
    }
    ConnectionMode connection = ui_connection_mode();
    if (connection == CONNECTION_READY && !presentation_motors_pending()) {
        app.ever_ready = true;
        app.restart_expired = false;
    }
    if (!previous_motors && presentation_motors_pending() && !app.restart_waiting) {
        app.restart_started = lv_tick_get();
        app.restart_expired = false;
    }
    const PresentationPolicy *policy = presentation_policy();
    if (previous_stage != policy->stage || !previous_link) {
        app.nav_dirty = true;
        app.dirty = true;
        if (!previous_link || presentation_blocks_page(app.route) ||
            (previous_motors != presentation_motors_pending() && app.number_open)) {
            platform_cancel_touch();
            close_modal();
        }
        if (policy->surface == WARNING && app.number_open)
            close_modal();
        if ((policy->surface != NORMAL || policy->stage == PRESENTATION_EXPECTED_RESTART) &&
            !strcmp(modal_kind, "fault"))
            close_modal();
        if (policy->surface != NORMAL) {
            app.last_notice = app.last_filament_notice = 0;
            app.rendered = false;
        }
    }
    if (view_changed || !strcmp(app.route, "printer_status"))
        app.dirty = true;
    if (policy_changed) {
        sync_availability(app.screen);
        if (app.number_open)
            number_validate();
    }
    if (policy_changed || activity_changed)
        app.nav_dirty = true;
    if (policy_changed && !strcmp(app.route, "home"))
        app.dirty = true;
    if (policy_changed && (!strcmp(app.route, "fans") || !strcmp(app.route, "filament") ||
                           !strcmp(app.route, "edit")))
        app.dirty = true;
    char current_home[1024];
    home_state(current_home, sizeof(current_home));
    char current_move[256];
    move_state(current_move, sizeof(current_move));
    if (strcmp(previous_home, current_home) || old_asleep != B("platform.asleep") ||
        (!strcmp(app.route, "move") && strcmp(previous_move, current_move)))
        app.dirty = true;
    app.printing = !strcmp(S("status.print_stats.state"), "printing");
    app.paused = !strcmp(S("status.print_stats.state"), "paused");
    if (old_service_pause != presentation_service_recovery())
        app.nav_dirty = true;
    const char *accent = jstr(data, "prefs.accent", "#3d8bfd");
    lv_color_t previous = app.accent;
    if (strlen(accent) == 7)
        app.accent = lv_color_hex(strtoul(accent + 1, NULL, 16));
    app.revision++;
    if (!B("status.k2_cfs.fitted"))
        snprintf(app.selected_slot, sizeof(app.selected_slot), "E");
    if (!*app.selected_slot) {
        const char *active = S("status.k2_cfs.active_slot"), *selected = *active ? active : "E";
        if (!*active && B("status.k2_cfs.fitted")) {
            cJSON *record;
            cJSON_ArrayForEach(record, J("slots")) {
                const char *slot = jstr(record, "slot", "");
                if (*slot && strcmp(slot, "E") && jbool(record, "loaded", false)) {
                    selected = slot;
                    break;
                }
            }
        }
        snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", selected);
    }
    if (old_print != app.printing || old_pause != app.paused ||
        old_heaters != cJSON_GetArraySize(J("heaters")) ||
        old_fitted != B("status.k2_cfs.fitted") || previous.full != app.accent.full)
        app.dirty = true;
    if (session_changed) {
        app.dirty = true;
        memset(result_ids, 0, sizeof(result_ids));
        result_cursor = 0;
        app.last_notice = app.last_filament_notice = 0;
        app.recovery_fault_id = 0;
        app.last_fault[0] = 0;
        memset(app.temperature_shown, 0, sizeof(app.temperature_shown));
        app.wifi_joining = false;
    }
    if ((!old_print && !old_pause && (app.printing || app.paused)) ||
        strcmp(previous_file, S("status.print_stats.filename"))) {
        cJSON_Delete(app.object_selection);
        app.object_selection = cJSON_CreateArray();
        app.zoom = 1;
        app.plate_x = app.plate_y = 0;
    }
    cJSON *results = J("results"), *result;
    int result_count = cJSON_IsArray(results) ? cJSON_GetArraySize(results) : 1;
    for (int i = 0; i < result_count; i++) {
        result = cJSON_IsArray(results) ? cJSON_GetArrayItem(results, i) : J("result");
        uint64_t id = (uint64_t)jnum(result, "id", 0);
        bool seen = !id;
        for (unsigned n = 0; n < 32; n++)
            seen |= result_ids[n] == id;
        if (seen)
            continue;
        result_ids[result_cursor++ % 32] = id;
        const char *result_action = jstr(result, "action", "");
        if (app.preview_waiting && jbool(result, "rejected", false) &&
            !strcmp(app.route, result_action) && jnum(result, "preview_id", 0) == app.preview_id)
            ui_action("back");
        if (ui_connection_mode() != CONNECTION_READY)
            app.dirty = true;
        if (app.restart_waiting && id > app.restart_result_after &&
            !strcmp(result_action, app.restart_action) && !jbool(result, "success", false))
            restart_end(true);
        if (!strcmp(result_action, "wifi_join")) {
            app.wifi_joining = false;
            app.dirty = true;
        }
        if (jbool(result, "success", false)) {
            const char *action = result_action;
            if (!strcmp(action, "exclude"))
                finish_object_skip();
            if (!strcmp(action, "cancel") && !strcmp(app.route, "objects")) {
                cJSON_Delete(app.object_selection);
                app.object_selection = cJSON_CreateArray();
                app.history_count = 0;
                ui_route("home", true);
            }
            if (!strcmp(action, "slot_clear")) {
                cJSON_Delete(app.draft);
                app.draft = NULL;
                app.edit_dirty = false;
                if (!strcmp(app.route, "edit"))
                    ui_route("filament", true);
            }
            if (!strcmp(action, "slot_save")) {
                const char *slot = jstr(result, "slot", "");
                if (!*slot || !strcmp(slot, app.selected_slot)) {
                    app.edit_dirty = false;
                    if (!strcmp(app.route, "edit"))
                        ui_route("filament", true);
                }
            } else if (!strcmp(action, "delete_file")) {
                if (!strcmp(app.route, "file") || !strncmp(app.route, "mapping", 7))
                    ui_route("files", true);
            } else if (!strcmp(action, "start") && !J("gcode_prompt.filament"))
                ui_route("home", true);
        }
    }
    first_run_data(session_changed);
    show_printer_recovery(was_faulted);
    if (!app.overlay)
        ui_update();
    if (app.rendered || app.overlay)
        views_overlay();
}

/* Explicit presentation rules: unlisted instant setters have no activity badge.
 * Page-level progress owns network tasks and the history view owns all details. */
typedef struct {
    const char *action, *caption;
} ActivitySpec;
static const ActivitySpec activities[] = {{"home", "Homing"},
                                          {"jog", "Moving"},
                                          {"position", "Moving"},
                                          {"extrude", "Moving\nfilament"},
                                          {"load", "Loading\nfilament"},
                                          {"unload", "Unloading\nfilament"},
                                          {"rfid_refresh", "Reading\nRFID"},
                                          {"calibrate", "Calibrating"},
                                          {"calibration_result", "Saving\ncalibration"},
                                          {"save_config", "Saving\nsettings"},
                                          {"slot_save", "Saving\nfilament"},
                                          {"files", "Refreshing\nfiles"},
                                          {"file", "Reading\nfile"},
                                          {"recordings", "Refreshing\nvideos"},
                                          {"export_recording", "Exporting"},
                                          {"delete_file", "Deleting\nfile"},
                                          {"delete_recording", "Deleting\nvideo"},
                                          {"export", "Collecting\nlogs"},
                                          {"usb_eject", "Ejecting\nUSB"},
                                          {"usb_format", "Formatting\nUSB"},
                                          {"start", "Starting\nprint"},
                                          {"pause", "Pausing"},
                                          {"resume", "Resuming"},
                                          {"cancel", "Stopping\nprint"},
                                          {"plr", "Recovering\nprint"},
                                          {"restart", "Restarting"},
                                          {"firmware_restart", "Restarting"},
                                          {"wifi_scan", "Scanning\nWi-Fi"},
                                          {"wifi_join", "Connecting\nWi-Fi"}};
static const ActivitySpec *activity_spec(const char *action) {
    bool network = (!strcmp(app.route, "wifi") && !strcmp(action, "wifi_join")) ||
                   (!strcmp(app.route, "networks") && !strcmp(action, "wifi_scan"));
    bool print_home = !strcmp(app.route, "home") && (app.printing || app.paused);
    if (!strcmp(app.route, "filament") && (!strcmp(action, "load") || !strcmp(action, "unload")) &&
        !strcmp(action, S("filament_activity.action")) && *S("filament_activity.slot"))
        return NULL;
    if (!strcmp(app.route, "history") || !strcmp(app.route, "errors") || network ||
        (print_home &&
         (!strcmp(action, "start") || !strcmp(action, "pause") || !strcmp(action, "resume") ||
          !strcmp(action, "cancel") || !strcmp(action, "plr"))))
        return NULL;
    for (unsigned i = 0; i < sizeof(activities) / sizeof(activities[0]); i++)
        if (!strcmp(action, activities[i].action))
            return &activities[i];
    return NULL;
}
static int activity_priority(const ActivitySpec *spec) {
    bool files = !strcmp(app.route, "files") || !strcmp(app.route, "file") ||
                 !strncmp(app.route, "mapping", 7);
    bool recordings = !strcmp(app.route, "recordings");
    bool storage = !strcmp(app.route, "storage") || !strcmp(app.route, "usb");
    const char *action = spec->action;
    if ((files &&
         (!strcmp(action, "files") || !strcmp(action, "file") || !strcmp(action, "delete_file"))) ||
        (recordings && (!strcmp(action, "recordings") || !strcmp(action, "delete_recording") ||
                        !strcmp(action, "export_recording"))) ||
        (storage && (!strcmp(action, "export") || !strncmp(action, "usb_", 4))))
        return 3;
    return !strcmp(action, "files") || !strcmp(action, "recordings") ? 1 : 2;
}
static bool sidebar_shows_activity(const ActivitySpec *activity) {
    return activity && (!browser_page() || (strcmp(activity->action, "files") &&
                                            strcmp(activity->action, "recordings")));
}

static const ActivitySpec *sidebar_activity(void) {
    const ActivitySpec *selected = NULL;
    if (!browser_page()) {
        if (B("files_refresh.busy"))
            selected = activity_spec("files");
        else if (B("recordings_refresh.busy"))
            selected = activity_spec("recordings");
    }
    if (B("wifi.busy")) {
        const char *message = S("wifi.message");
        const ActivitySpec *network = !strncmp(message, "Scanning", 8) ? activity_spec("wifi_scan")
                                      : !strncmp(message, "Connecting", 10)
                                          ? activity_spec("wifi_join")
                                          : NULL;
        if (network && (!selected || activity_priority(network) > activity_priority(selected)))
            selected = network;
    }
    cJSON *operations = J("operations"), *op;
    cJSON_ArrayForEach(op, operations) {
        const ActivitySpec *spec = activity_spec(jstr(op, "action", ""));
        if (sidebar_shows_activity(spec) &&
            (!selected || activity_priority(spec) > activity_priority(selected)))
            selected = spec;
    }
    /* Older snapshots may only have the single-operation mirror. */
    if (!cJSON_GetArraySize(operations)) {
        const ActivitySpec *spec = activity_spec(jstr(J("operation"), "action", ""));
        if (sidebar_shows_activity(spec) &&
            (!selected || activity_priority(spec) > activity_priority(selected)))
            selected = spec;
    }
    const ActivitySpec *filament = activity_spec(S("filament_activity.action"));
    if (filament && (!selected || activity_priority(filament) >= activity_priority(selected)))
        selected = filament;
    static const ActivitySpec boot = {"boot_set", "Saving\nsettings"};
    if (B("boot_firmware.pending") &&
        (!selected || activity_priority(&boot) >= activity_priority(selected)))
        selected = &boot;
    static const ActivitySpec webui = {"webui_set", "Switching\nWeb UI"};
    if (B("software_controls.webui.pending") &&
        (!selected || activity_priority(&webui) >= activity_priority(selected)))
        selected = &webui;
    return selected;
}

static void navigation(void) {
    app.nav_dirty = false;
    if (app.nav)
        lv_obj_del(app.nav);
    app.nav = NULL;
    const PresentationPolicy *policy = presentation_policy();
    if (policy->surface == EXCLUSIVE || policy->surface == EXCEPTION)
        return;
    app.nav = lv_obj_create(app.screen);
    /* Background updates may rebuild navigation while a modal owns the screen. */
    if (app.overlay)
        lv_obj_move_foreground(app.overlay);
    lv_obj_remove_style_all(app.nav);
    lv_obj_set_pos(app.nav, 0, 0);
    lv_obj_set_size(app.nav, 84, 480);
    lv_obj_set_style_border_width(app.nav, 1, 0);
    lv_obj_set_style_border_side(app.nav, LV_BORDER_SIDE_RIGHT, 0);
    lv_obj_set_style_border_color(app.nav, edge, 0);
    const char *names[] = {"house", "printer-3d", "folder-open", "settings"};
    const char *printer_route = B("status.bed_inspection.blocked") ? "bed_debris"
                                : presentation_service_recovery()  ? "move"
                                                                   : app.control_tab;
    char remembered_settings[70];
    snprintf(remembered_settings, sizeof(remembered_settings), "route:%s", app.settings_tab);
    const char *settings_route =
        *ui_control_reason(remembered_settings) ? "settings" : app.settings_tab;
    const char *routes[] = {"home", printer_route, "files", settings_route};
    int current = (!strcmp(app.route, "home") || !strcmp(app.route, "objects")) ? 0
                  : (!strcmp(app.route, "files") || !strcmp(app.route, "file") ||
                     !strcmp(app.route, "recordings") || !strncmp(app.route, "mapping", 7))
                      ? 2
                  : (!strcmp(app.route, "bed_debris") || !strcmp(app.route, app.control_tab) ||
                     !strcmp(app.route, "edit") || !strcmp(app.route, "materials") ||
                     !strcmp(app.route, "colors") || !strcmp(app.route, "mesh") ||
                     !strcmp(app.route, "bed_screw"))
                      ? 1
                      : 3;
    if (!strcmp(app.route, "printer_status") || !strcmp(app.route, "failed_print") ||
        !strcmp(app.route, "no_extrusion"))
        current = -1;
    for (int i = 0; i < 4; i++) {
        char action[70];
        snprintf(action, sizeof(action), "route:%s", routes[i]);
        bool blocked = *ui_control_reason(action);
        lv_obj_t *b = button(app.nav, "", 8, 48 + i * 82, 67, 70, action, i == current);
        lv_obj_set_style_border_width(b, 0, 0);
        if (i != current)
            lv_obj_set_style_bg_opa(b, 0, 0);
        char nav_icon[80];
        snprintf(nav_icon, sizeof(nav_icon), "nav-%s", names[i]);
        icon(b, nav_icon, 5, 6, 56, blocked ? muted : i == current ? app.accent : fg);
        if (i == 3 && ui_update_available()) {
            lv_obj_t *badge = box(b, 49, 3, 14, 14, false);
            lv_obj_clear_flag(badge, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_radius(badge, 7, 0);
            lv_obj_set_style_bg_color(badge, app.accent, 0);
            lv_obj_set_style_border_width(badge, 0, 0);
        }
    }
    const ActivitySpec *activity = sidebar_activity();
    bool warning = policy->surface == WARNING;
    bool bed_blocked = !warning && app.connected && B("status.bed_inspection.blocked");
    const char *print_alert = sidebar_print_alert_route();
    bool failed_print = *print_alert != 0;
    CfsStartup cfs = policy->surface == NORMAL ? presentation_cfs_startup() : CFS_NONE;
    bool waiting_for_cfs = cfs == CFS_WAITING && !activity;
    bool progress = policy->surface == PROGRESS || waiting_for_cfs;
    bool error_warning = !warning && !bed_blocked && !failed_print && unread_printer_error();
    if (!warning && !bed_blocked && !failed_print && !error_warning && cfs != CFS_ERROR &&
        !progress && !activity)
        return;
    const char *caption = warning                                      ? policy->caption
                          : bed_blocked                                ? "Bed\nblocked"
                          : failed_print && J("gcode_prompt.filament") ? "Filament"
                          : failed_print                               ? "Print\nissue"
                          : error_warning                              ? "Printer\nerror"
                          : cfs == CFS_ERROR                           ? "CFS\nerror"
                          : waiting_for_cfs                            ? "Waiting\nfor CFS"
                          : progress                                   ? policy->caption
                                                                       : activity->caption;
    lv_obj_t *control =
        button_fixed(app.nav, "", 4, 391, 76, 70,
                     warning         ? "route:printer_status"
                     : bed_blocked   ? "route:bed_debris"
                     : failed_print  ? (!strcmp(print_alert, "no_extrusion") ? "route:no_extrusion"
                                                                             : "route:failed_print")
                     : error_warning ? "route:errors"
                     : cfs == CFS_ERROR ? "route:filament"
                     : progress         ? NULL
                                        : "route:history",
                     false);
    lv_obj_set_style_bg_opa(control, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(control, 0, 0);
    if (progress)
        lv_obj_set_style_opa(control, LV_OPA_COVER, 0);
    if (warning || bed_blocked || failed_print || error_warning || cfs == CFS_ERROR) {
        icon(control, warning ? "printer-unavailable" : "warning", 22, 0, 32,
             lv_color_hex(bed_blocked || failed_print ? 0xe6a75e : 0xe44747));
    } else {
        lv_obj_t *spinner = lv_spinner_create(control, 1000, 60);
        lv_obj_set_pos(spinner, 26, 6);
        lv_obj_set_size(spinner, 24, 24);
        lv_obj_set_style_arc_width(spinner, 3, LV_PART_MAIN);
        lv_obj_set_style_arc_width(spinner, 3, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(spinner, edge, LV_PART_MAIN);
        lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
        lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    }
    lv_obj_t *label = text(control, caption, 2, 36, 72, &font_ui_12, false);
    lv_obj_set_height(label, 32);
    lv_label_set_long_mode(label, LV_LABEL_LONG_DOT);
    lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
}

static void status_message_panel(const char *title, const char *detail, const char *source) {
    lv_obj_t *card = box(app.content, 0, 96, 674, 278, false);
    lv_obj_t *accent = box(card, 0, 0, 5, 278, false);
    lv_obj_set_style_radius(accent, 0, 0);
    lv_obj_set_style_bg_color(accent, app.accent, 0);
    lv_obj_set_style_border_width(accent, 0, 0);
    lv_obj_t *heading = text(card, title, 24, 18, 620, &font_ui_24, false);
    lv_obj_set_height(heading, 34);
    text(card, source, 24, 58, 620, &font_ui_14, true);
    lv_obj_t *area = lv_obj_create(card);
    current_scroll = area;
    lv_obj_remove_style_all(area);
    lv_obj_set_pos(area, 24, 91);
    lv_obj_set_size(area, 620, 166);
    lv_obj_set_scroll_dir(area, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(area, LV_SCROLLBAR_MODE_AUTO);
    lv_obj_set_style_width(area, 3, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_color(area, muted, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_opa(area, 120, LV_PART_SCROLLBAR);
    text(area, detail, 0, 0, 600, &font_ui_18, false);
}

static void printer_status_view(const PresentationPolicy *policy) {
    const char *detail = policy->detail;
    const char *source = "PRINTER STATUS";
    if (policy->surface == WARNING) {
        const char *state = S("status.webhooks.state");
        const char *fault = S("status.webhooks.state_message");
        if (app.service_link && app.connected &&
            (!strcmp(state, "error") || !strcmp(state, "shutdown")) && *fault) {
            detail = fault;
            source = "KLIPPER MESSAGE";
        }
        if ((!strcmp(S("result.action"), "firmware_restart") ||
             !strcmp(S("result.action"), "restart")) &&
            !B("result.success") && *S("result.error")) {
            detail = S("result.error");
            source = "RESTART FAILED";
        }
    } else if (policy->surface == NORMAL) {
        text(app.content, "Printer status", 0, 23, 674, &font_heading_28, false);
        if (policy->stage == PRESENTATION_EXPECTED_RESTART)
            status_message_panel("Printer controls unavailable",
                                 "Controls will become available shortly.", source);
        else
            status_message_panel("Printer ready", "Printer control is connected.", source);
        return;
    } else if (policy->surface == PROGRESS) {
        detail = "The touchscreen will update when initialization finishes.";
    }
    if (policy->surface == WARNING) {
        StatusScreen screen = {
            .title = policy->title,
            .detail = detail,
            .align_title_to_printer = true,
            .overlay = "status-connection-overlay",
            .overlay_x = 94,
            .overlay_y = 190,
            .overlay_width = 76,
            .overlay_height = 40,
            .secondary_label = "Restart Klipper",
            .secondary_action = "restart:klipper",
            .primary_label = "Restart firmware",
            .primary_action = "restart:firmware",
        };
        status_screen_render(&screen);
    } else {
        text(app.content, "Printer status", 0, 23, 674, &font_heading_28, false);
        status_message_panel(policy->title, detail, source);
    }
}

void ui_render(void) {
    app.firmware_success_receipt[0] = 0;
    bool tune_loading = !strcmp(app.route, "tune") && (app.printing || app.paused) &&
                        !tune_values_ready() && ui_connection_mode() == CONNECTION_READY;
    if (tune_loading && !tune_loading_visible)
        tune_loading_at = lv_tick_get();
    tune_loading_visible = tune_loading;
    save_scroll();
    current_scroll = NULL;
    snprintf(rendered_route, 48, "%s", app.route);
    rendered_generation = route_generation;
    app.dirty = false;
    rebuild = false;
    printer_spools_reset();
    memset(app.cfs_dots, 0, sizeof(app.cfs_dots));
    memset(app.current, 0, sizeof(app.current));
    memset(app.target, 0, sizeof(app.target));
    memset(app.temperature_arrow, 0, sizeof(app.temperature_arrow));
    memset(app.positions, 0, sizeof(app.positions));
    memset(app.position_targets, 0, sizeof(app.position_targets));
    memset(app.position_arrows, 0, sizeof(app.position_arrows));
    app.extrusion_temp = NULL;
    app.status_label = app.time_label = app.layer_label = app.progress = app.percent = NULL;
    lv_obj_clean(app.content);
    lv_obj_clear_flag(app.content, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_clear_flag(app.content, LV_OBJ_FLAG_SCROLLABLE);
    const PresentationPolicy *policy = presentation_policy();
    if (policy->stage == PRESENTATION_HARDWARE_WORKFLOW) {
        cartographer_screen();
        app.rendered = true;
        lv_obj_update_layout(app.screen);
        return;
    }
    if (policy->surface == EXCEPTION) {
        navigation();
        lv_obj_set_pos(app.content, 0, 0);
        lv_obj_set_size(app.content, WIDTH, HEIGHT);
        bool firmware = policy->stage == PRESENTATION_FIRMWARE_UPDATE;
        const char *title = firmware && *S("software.stage") ? S("software.stage") : policy->title;
        status_screen_progress(title, policy);
        app.rendered = true;
        lv_obj_update_layout(app.screen);
        return;
    }
    lv_obj_set_pos(app.content, LEFT, 0);
    lv_obj_set_size(app.content, 678, 480);
    navigation();
    if (!strcmp(app.route, "home"))
        view_home();
    else if (!strcmp(app.route, "printer_status"))
        printer_status_view(policy);
    else
        views_render();
    restore_scroll();
    if (current_scroll && (!strcmp(app.route, "files") || !strcmp(app.route, "recordings")))
        files_window_report(current_scroll);
    ui_update();
    app.rendered = true;
    views_overlay();
    lv_obj_update_layout(app.screen);
}
void ui_update(void) {
    PresentationSurface surface = presentation_policy()->surface;
    if (surface != EXCEPTION && surface != EXCLUSIVE)
        views_refresh();
}
void ui_tick(void) {
    if (app.update_reconnecting && lv_tick_elaps(app.update_disconnect_at) >= 15000) {
        app.update_reconnecting = false;
        app.dirty = true;
    }
    cartographer_tick();
    first_run_tick();
    if (!app.restart_expired &&
        (app.restart_waiting || presentation_motors_pending() ||
         presentation_connection_state() == CONNECTION_STARTING) &&
        (uint32_t)(lv_tick_get() - app.restart_started) >= printer_startup_timeout_ms()) {
        if (!strcmp(app.restart_action, "system_reboot"))
            restart_end(true);
        app.restart_expired = true;
        app.nav_dirty = true;
        app.dirty = true;
    }
    if (presentation_policy()->surface == EXCEPTION && app.overlay)
        close_modal();
    bool pressing = platform_pressed();
    if (app.nav_dirty && !pressing && app.nav && (!app.dirty || app.overlay)) {
        navigation();
        app.nav_dirty = false;
    }
    /* Preserve the spinner animation across unrelated status snapshots. */
    if (app.dirty && !rebuild && !app.overlay && first_run_hardware_spinner_visible() &&
        presentation_policy()->surface != EXCEPTION)
        app.dirty = false;
    /* Keep the splash while the printer starts. A disconnect releases it in ui_transport_lost. */
    if (app.initial_screen_pending && app.service_link &&
        (B("first_run.required") || B("package_updating") || B("firmware_updating") ||
         presentation_connection_state() == CONNECTION_READY ||
         presentation_policy()->stage == PRESENTATION_PRINTER_LOST))
        app.initial_screen_pending = false;
    if ((app.dirty || rebuild) && !app.initial_screen_pending && !pressing && !app.overlay &&
        !defer_tune_render())
        ui_render();
}

static void geometry_walk(lv_obj_t *object, cJSON *array) {
    const char *action = lv_obj_get_user_data(object);
    if (action) {
        lv_area_t area;
        lv_obj_get_coords(object, &area);
        cJSON *item = cJSON_CreateObject();
        cJSON_AddStringToObject(item, "action", action);
        cJSON_AddBoolToObject(item, "enabled", !lv_obj_has_state(object, LV_STATE_DISABLED));
        cJSON *rect = cJSON_AddArrayToObject(item, "rect");
        cJSON_AddItemToArray(rect, cJSON_CreateNumber(area.x1));
        cJSON_AddItemToArray(rect, cJSON_CreateNumber(area.y1));
        cJSON_AddItemToArray(rect, cJSON_CreateNumber(lv_obj_get_width(object)));
        cJSON_AddItemToArray(rect, cJSON_CreateNumber(lv_obj_get_height(object)));
        cJSON_AddItemToArray(array, item);
    }
    for (uint32_t i = 0; i < lv_obj_get_child_cnt(object); i++)
        geometry_walk(lv_obj_get_child(object, i), array);
}
void ui_geometry(const char *path) {
    cJSON *array = cJSON_CreateArray();
    geometry_walk(app.screen, array);
    char *json = cJSON_Print(array);
    FILE *file = fopen(path, "w");
    if (!file) {
        perror(path);
        exit(1);
    }
    fputs(json, file);
    fclose(file);
    free(json);
    cJSON_Delete(array);
}
