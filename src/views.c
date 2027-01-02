#define _POSIX_C_SOURCE 200809L
#include "screen.h"
#include "presentation_policy.h"
#include "status_screen.h"
#include "bed_screw_wizard.h"
#include "../features/first_run/screens.h"
#include "../features/cartographer-toggle/cartographer_toggle.h"
#include <math.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
enum { HOME_MAIN = 470, HOME_SIDE_X = 488, HOME_SIDE_W = 190 };
static bool calibrate_before;
static uint64_t shown_gcode_prompt_id;
static bool shown_gcode_prompt_busy;
static char shown_gcode_prompt_error[256];
static void browser_window_refresh(void);
static void page_progress(const char *title, const char *detail);
static int prompt_button_index(const cJSON *prompt, const char *script) {
    cJSON *button;
    int index = 0;
    cJSON_ArrayForEach(button, jget(prompt, "buttons")) {
        if (!strcmp(jstr(button, "script", ""), script))
            return index;
        index++;
    }
    return -1;
}
static bool bed_debris_prompt(const cJSON *prompt) {
    return prompt_button_index(prompt, "RETRY_BED_INSPECTION") >= 0;
}
static int failed_print_button(const cJSON *prompt, const char *script) {
    if (jget(prompt, "filament")) {
        if (jbool(jget(prompt, "filament"), "start", false))
            script = !strcmp(script, "RESUME") ? "M24" : "SDCARD_RESET_FILE";
        return prompt_button_index(prompt, script);
    }
    const char *title = jstr(prompt, "title", "");
    if (strcmp(title, "Print needs attention") && strcmp(title, "Filament may not be extruding"))
        return -1;
    return prompt_button_index(prompt, script);
}
static bool failed_print_prompt(const cJSON *prompt) {
    return failed_print_button(prompt, "RESUME") >= 0 &&
           failed_print_button(prompt, "CANCEL_PRINT") >= 0;
}
/* LVGL invalidates and reallocates even when the displayed text is unchanged. */
static void label_update(lv_obj_t *label, const char *value) {
    if (strcmp(lv_label_get_text(label), value))
        lv_label_set_text(label, value);
}

static bool has(const char *path) {
    return J(path) != NULL && !cJSON_IsNull(J(path));
}
static lv_color_t colour(const char *hex) {
    if (*hex == '#')
        hex++;
    return lv_color_hex(strtoul(hex, NULL, 16));
}
static void right(lv_obj_t *o) {
    lv_obj_set_style_text_align(o, LV_TEXT_ALIGN_RIGHT, 0);
}
static void centered(lv_obj_t *o) {
    lv_obj_set_style_text_align(o, LV_TEXT_ALIGN_CENTER, 0);
}
static void simple(const char *action) {
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "action", action);
    ui_send(r);
}
static cJSON *request(const char *action) {
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "action", action);
    return r;
}
static char *encode(cJSON *r) {
    char *s = cJSON_PrintUnformatted(r);
    cJSON_Delete(r);
    return s;
}
static void confirmed(const char *message, cJSON *r) {
    cJSON_AddBoolToObject(r, "confirm", true);
    char *s = encode(r);
    ui_confirm(message, s);
    free(s);
}
static void image(lv_obj_t *parent, const char *path, int x, int y) {
    if (!path || !*path)
        return;
    char source[1400];
    snprintf(source, sizeof(source), "A:%s", path);
    lv_obj_t *o = lv_img_create(parent);
    lv_img_set_src(o, source);
    lv_obj_set_pos(o, x, y);
}
/* Fit cached artwork without stretching; invalid files use the caller's fallback. */
static void bed_debris_view(void) {
    bool busy = B("gcode_prompt.busy");
    const char *error = S("gcode_prompt.error");
    char detail[1200];
    bool startup = B("status.print_watch.startup_retry_pending") &&
                   !strcmp(S("status.print_stats.state"), "paused");
    int cancel_index = prompt_button_index(J("gcode_prompt"), "CANCEL_BED_INSPECTION");
    char cancel_action[48];
    snprintf(cancel_action, sizeof(cancel_action), "gcode_prompt_button:%d", cancel_index);
    const char *instruction = startup ? "Clear the bed. Retrying homing will restart setup "
                                        "and continue this print."
                                      : "Remove the object from the bed before retrying homing.";
    snprintf(detail, sizeof(detail), "%s%s%s", instruction, *error ? "\n\nAction failed: " : "",
             error);
    StatusScreen screen = {
        .title = "Bed debris detected",
        .detail = detail,
        .overlay = "status-debris-overlay",
        .overlay_x = 113,
        .overlay_y = 244,
        .overlay_width = 38,
        .overlay_height = 28,
        .primary_label = busy      ? "Please wait…"
                         : startup ? "Retry and continue"
                                   : "Retry homing",
        .secondary_label = startup ? "Cancel print" : "Cancel homing",
        .secondary_action = busy                ? NULL
                            : startup           ? "cancel_print"
                            : cancel_index >= 0 ? cancel_action
                                                : NULL,
        .primary_action = busy ? NULL : "gcode_prompt_button:0",
    };
    status_screen_render(&screen);
}
static void filament_prompt_view(cJSON *prompt, cJSON *state);
static void failed_print_view(bool no_extrusion) {
    cJSON *prompt = J("gcode_prompt");
    bool busy = jbool(prompt, "busy", false);
    const char *error = jstr(prompt, "error", "");
    if (jget(prompt, "filament")) {
        filament_prompt_view(prompt, jget(prompt, "filament"));
        return;
    }
    char detail[1200];
    const char *fallback = no_extrusion
                               ? "Oh-oh… It looks like filament isn't extruding as expected. "
                                 "Check whether the nozzle or extruder is blocked."
                               : "Something appears to have gone wrong with the print. "
                                 "Check it before continuing";
    snprintf(detail, sizeof(detail), "%s%s%s", jstr(prompt, "detail", fallback),
             *error ? "\n\nAction failed: " : "", error);
    bool objects = false;
    cJSON *part;
    cJSON_ArrayForEach(part, J("status.exclude_object.objects")) {
        const char *name = jstr(part, "name", "");
        bool excluded = false;
        cJSON *entry;
        cJSON_ArrayForEach(entry, J("status.exclude_object.excluded_objects")) excluded |=
            cJSON_IsString(entry) && !strcmp(entry->valuestring, name);
        objects |= *name && !excluded;
    }
    StatusScreen screen = {
        .title = no_extrusion ? "Filament may not be extruding" : "Print needs attention",
        .detail = detail,
        .overlay = no_extrusion ? "status-no-extrusion-overlay" : "status-failed-print-overlay",
        .toolhead_overlay = no_extrusion ? "status-no-extrusion-toolhead" : NULL,
        .overlay_x = no_extrusion ? 105 : 100,
        .overlay_y = 222,
        .overlay_width = 85,
        .overlay_height = 75,
        .primary_label = busy ? "Working…" : "Continue print",
        .primary_action = busy ? NULL : "failed_print_continue",
        .secondary_label = "Cancel print",
        .secondary_action = busy ? NULL : "failed_print_cancel",
        .tertiary_label = objects && !no_extrusion ? "Exclude object" : NULL,
        .tertiary_action = busy ? NULL : "route:objects",
    };
    status_screen_render(&screen);
}
static void home_unit(char *unit, size_t size);
static void home_image(const char *path, int top, int height) {
    lv_obj_t *base = ui_image_fit(app.content, path, 12, top + 12, HOME_MAIN - 24, height - 24);
    if (base && B("platform.printer_spools") && B("status.k2_cfs.fitted")) {
        char unit[16];
        home_unit(unit, sizeof(unit));
        printer_spools(base, unit);
    }
}
cJSON *slot_record(const char *slot) {
    cJSON *rec;
    cJSON_ArrayForEach(rec, J("slots")) if (!strcmp(jstr(rec, "slot", ""), slot)) return rec;
    return NULL;
}
const char *slot_label(const char *slot) {
    if (!strcmp(slot, "E"))
        return "Spool holder";
    static char label[48];
    if (strlen(slot) > 1)
        snprintf(label, sizeof(label), "CFS %.*s · %c", (int)strlen(slot) - 1, slot,
                 slot[strlen(slot) - 1]);
    else
        snprintf(label, sizeof(label), "1%s", slot);
    return label;
}
static bool fitted(void) {
    return jbool(app.data, "status.k2_cfs.fitted", false);
}
static lv_obj_t *filament_reel(lv_obj_t *parent, int x, int y, int size, const char *hex,
                               cJSON *record, const char *slot);
/* All CFS representations consume the same backend-owned transition state. */
static const char *filament_activity_label(void) {
    const char *action = S("filament_activity.action");
    if (!strcmp(action, "rfid_refresh"))
        return "Reading RFID…";
    return !strcmp(action, "load") ? "Loading…" : !strcmp(action, "unload") ? "Unloading…" : "";
}
static bool filament_slot_busy(const char *slot) {
    return *slot && *filament_activity_label() && !strcmp(slot, S("filament_activity.slot"));
}
static lv_obj_t *filament_spinner(lv_obj_t *parent, int x, int y, int size) {
    lv_obj_t *spinner = lv_spinner_create(parent, 1000, 60);
    lv_obj_set_pos(spinner, x, y);
    lv_obj_set_size(spinner, size, size);
    lv_obj_set_style_arc_width(spinner, 2, LV_PART_MAIN);
    lv_obj_set_style_arc_width(spinner, 2, LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(spinner, colour("343e4b"), LV_PART_MAIN);
    lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
    lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    return spinner;
}
/* The extruder sensor confirms the path; spool presence is a separate state.
 * An old active_slot after unloading must never imply filament in the nozzle. */
static bool feeding_slot(const char *slot) {
    if (filament_slot_busy(slot))
        return false;
    if (!B("status.filament_switch_sensor filament_sensor.filament_detected"))
        return false;
    const char *active = S("status.k2_cfs.active_slot");
    if (!strcmp(slot, "E"))
        return !*active || !fitted();
    return fitted() && B("status.k2_cfs.online") && !strcmp(slot, active);
}
static bool slot_has_profile(cJSON *rec) {
    const char *hex = jstr(rec, "color", "");
    if (*hex == '#')
        hex++;
    if (!*jstr(rec, "type", "") || strlen(hex) != 6)
        return false;
    for (int i = 0; i < 6; i++)
        if (!isxdigit((unsigned char)hex[i]))
            return false;
    return true;
}
static bool manual_slot(cJSON *record) {
    return has("status.box.filament_prompt") && !strcmp(jstr(record, "slot", ""), "E");
}
static bool known_slot(cJSON *rec) {
    if (manual_slot(rec))
        return true;
    if (!jbool(rec, "loaded", false) || !slot_has_profile(rec))
        return false;
    const char *slot = jstr(rec, "slot", "");
    if (!strcmp(slot, "E"))
        return B("status.filament_switch_sensor filament_sensor.filament_detected") &&
               !*S("status.k2_cfs.active_slot");
    return fitted() && B("status.k2_cfs.online");
}
static void slot_unit(const char *slot, char *unit, size_t size) {
    size_t n = strlen(slot);
    if (n <= 1)
        snprintf(unit, size, "1");
    else
        snprintf(unit, size, "%.*s", (int)n - 1, slot);
}
static void home_unit(char *unit, size_t size) {
    unit[0] = 0;
    const char *busy = S("filament_activity.slot");
    const char *active = S("status.k2_cfs.active_slot");
    if (*filament_activity_label() && *busy && strcmp(busy, "E"))
        slot_unit(busy, unit, size);
    else if (*active && feeding_slot(active))
        slot_unit(active, unit, size);
    if (!*unit) {
        cJSON *record;
        cJSON_ArrayForEach(record, J("slots")) {
            const char *slot = jstr(record, "slot", "");
            if (*slot && strcmp(slot, "E")) {
                slot_unit(slot, unit, size);
                break;
            }
        }
    }
}
static void home_cfs(int top, int height) {
    bool ready = !*ui_control_reason("home_filament_strip");
    lv_obj_t *tile = button(app.content, "", HOME_SIDE_X, top, HOME_SIDE_W, height,
                            "home_filament_strip", false);
    icon(tile, "cfs", 13, (height - 28) / 2, 28, colour(ready ? "a4aebb" : "596371"));
    if (!B("status.k2_cfs.online") && presentation_cfs_startup() == CFS_NONE) {
        text(tile, "Offline", 62, (height - 20) / 2, 116, &font_ui_18, true);
        return;
    }
    char unit[16] = "", groups[16][16] = {{0}};
    int units = 0;
    home_unit(unit, sizeof(unit));
    cJSON *record;
    cJSON_ArrayForEach(record, J("slots")) {
        const char *slot = jstr(record, "slot", "");
        if (!*slot || !strcmp(slot, "E"))
            continue;
        char group[16];
        slot_unit(slot, group, sizeof(group));
        if (!*unit)
            snprintf(unit, sizeof(unit), "%s", group);
        bool seen = false;
        for (int i = 0; i < units; i++)
            seen |= !strcmp(groups[i], group);
        if (!seen && units < 16)
            snprintf(groups[units++], sizeof(groups[0]), "%s", group);
    }
    if (units > 1) {
        char label[48];
        snprintf(label, sizeof(label), "CFS %s · %d units", unit, units);
        text(tile, label, 62, height / 2 - 34, 118, &font_ui_12, true);
    }
    int drawn = 0, total = 0;
    cJSON_ArrayForEach(record, J("slots")) {
        const char *slot = jstr(record, "slot", "");
        if (!*slot || !strcmp(slot, "E"))
            continue;
        char group[16];
        slot_unit(slot, group, sizeof(group));
        if (strcmp(group, unit))
            continue;
        total++;
        if (drawn >= 4)
            continue;
        int index = drawn++;
        int x = 62 + index * 28, y = (height - 22) / 2;
        bool present = jbool(record, "loaded", false);
        lv_obj_t *dot = box(tile, x, y, 22, 22, false);
        app.cfs_dots[index] = dot;
        snprintf(app.cfs_dot_slots[index], sizeof(app.cfs_dot_slots[index]), "%s", slot);
        lv_obj_clear_flag(dot, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(dot, colour(ready ? jstr(record, "color", "828b98") : "596371"),
                                  0);
        lv_obj_set_style_bg_opa(dot, present ? LV_OPA_COVER : LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_color(dot,
                                      colour(ready && feeding_slot(slot) ? "f0f3f7" : "596371"), 0);
        lv_obj_set_style_border_width(dot, ready && feeding_slot(slot) ? 3 : 1, 0);
        if (ready && filament_slot_busy(slot))
            filament_spinner(tile, x - 3, y - 3, 28);
        else if (ready && feeding_slot(slot))
            icon(tile, "nozzle", x + 3, y + 24, 16, colour("f0f3f7"));
    }
    if (!total)
        text(tile, "No slots", 62, (height - 20) / 2, 116, &font_ui_18, true);
}
static void filament_material_label(lv_obj_t *parent, const char *material, int x, int y, int width,
                                    bool identified, const lv_font_t *font) {
    const int badge = identified ? 20 : 0;
    int room = width - badge - 12;
    if (room <= 0)
        return;
    int label_width = lv_txt_get_width(material, strlen(material), font, 0, LV_TEXT_FLAG_NONE);
    if (label_width > room) {
        font = &font_ui_14;
        label_width = lv_txt_get_width(material, strlen(material), font, 0, LV_TEXT_FLAG_NONE);
    }
    label_width = LV_MIN(label_width, room);
    int label_x = x + (width - label_width - badge) / 2;
    if (identified)
        icon(parent, "rfid-identified", label_x, y + (font->line_height - 16) / 2 + 1, 16,
             colour("f0f3f7"));
    lv_obj_t *label = text(parent, material, label_x + badge, y, label_width, font, false);
    lv_label_set_long_mode(label, LV_LABEL_LONG_DOT);
}

static void home_spool(int top, int height) {
    cJSON *record = slot_record("E");
    bool identified = jbool(record, "rfid_identified", false);
    bool known = slot_has_profile(record);
    bool ready = !*ui_control_reason("route:filament");
    lv_obj_t *tile =
        button(app.content, "", HOME_SIDE_X, top, HOME_SIDE_W, height, "route:filament", false);
    bool feeding = ready && B("status.box.external_primed") && feeding_slot("E");
    const int size = 32, nozzle = 16, center = 27;
    int y = (height - size) / 2;
    filament_reel(tile, center - size / 2, y, size,
                  known && ready ? jstr(record, "color", "828b98") : "596371", record, "E");
    if (feeding)
        icon(tile, "nozzle", center - nozzle / 2, y + size + 2, nozzle, colour("f0f3f7"));
    if (!known) {
        centered(text(tile, "Spool holder", 46, (height - font_ui_20.line_height) / 2, 132,
                      &font_ui_20, true));
        return;
    }
    const char *kind = jstr(record, "type", "");
    const lv_font_t *font = &font_ui_22;
    int room = identified ? 100 : 120;
    if (lv_txt_get_width(kind, strlen(kind), font, 0, LV_TEXT_FLAG_NONE) > room)
        font = &font_ui_18;
    if (lv_txt_get_width(kind, strlen(kind), font, 0, LV_TEXT_FLAG_NONE) > room)
        font = &font_ui_14;
    filament_material_label(tile, kind, 46, (height - font->line_height) / 2, 132, identified,
                            font);
}
static void file_title(char *out, size_t size, const char *path) {
    const char *base = strrchr(path, '/');
    snprintf(out, size, "%s", base ? base + 1 : path);
    char *extension = strrchr(out, '.');
    if (extension && (!strcasecmp(extension, ".gcode") || !strcasecmp(extension, ".gco") ||
                      !strcasecmp(extension, ".g")))
        *extension = '\0';
}
static void preview_placeholder(lv_obj_t *parent, int x, int y, int width, int height, bool busy) {
    if (busy) {
        lv_obj_t *spinner = lv_spinner_create(parent, 1000, 60);
        lv_obj_set_pos(spinner, x + (width - 52) / 2, y + (height - 52) / 2);
        lv_obj_set_size(spinner, 52, 52);
        lv_obj_set_style_arc_width(spinner, 4, LV_PART_MAIN);
        lv_obj_set_style_arc_width(spinner, 4, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(spinner, colour("343e4b"), LV_PART_MAIN);
        lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
        lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    } else
        icon(parent, "folder-open", x + (width - 96) / 2, y + (height - 96) / 2, 96,
             colour("a4aebb"));
}
void view_home(void) {
    bool starting = *S("platform.starting_file") != 0;
    if (starting || app.printing || app.paused) {
        lv_obj_t *preview = box(app.content, 0, 19, HOME_MAIN, 260, false);
        lv_obj_set_style_bg_color(preview, colour("30343c"), 0);
        if (!ui_image_fit(app.content, S("platform.thumbnail"), 12, 43, HOME_MAIN - 24, 196))
            preview_placeholder(app.content, 12, 43, HOME_MAIN - 24, 196,
                                B("platform.print_preview_busy"));
        app.time_label = text(app.content, "", 14, 247, 230, &font_ui_17, false);
        app.layer_label = text(app.content, "", 248, 249, 208, &font_ui_14, true);
        right(app.layer_label);
        lv_obj_t *status = button(app.content, "", 0, 289, HOME_MAIN, 80, "route:history", false);
        lv_obj_set_style_bg_opa(status, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(status, 0, 0);
        app.status_label = text(status, "", 0, 0, HOME_MAIN - 52, &font_ui_20, false);
        lv_label_set_long_mode(app.status_label, LV_LABEL_LONG_DOT);
        lv_obj_set_height(app.status_label, lv_font_get_line_height(&font_ui_20));
        lv_obj_align(app.status_label, LV_ALIGN_LEFT_MID, 0, 0);
        ui_hold_label_scroll(status, app.status_label);
        icon(status, "history", HOME_MAIN - 36, 26, 28, colour("a4aebb"));
        app.percent = text(app.content, "", 0, 416, 60, &font_ui_20, false);
        lv_label_set_long_mode(app.percent, LV_LABEL_LONG_CLIP);
        app.progress = lv_bar_create(app.content);
        lv_obj_set_pos(app.progress, 66, 426);
        lv_obj_set_size(app.progress, 216, 7);
        lv_obj_set_style_bg_color(app.progress, colour("29313d"), LV_PART_MAIN);
        lv_obj_set_style_bg_color(app.progress, app.accent, LV_PART_INDICATOR);
        lv_obj_set_style_bg_opa(app.progress, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(app.progress, LV_OPA_COVER, LV_PART_INDICATOR);
        lv_obj_set_style_radius(app.progress, 4, LV_PART_MAIN);
        lv_obj_set_style_radius(app.progress, 4, LV_PART_INDICATOR);
        button(app.content, app.paused ? "icon:play" : "icon:pause", 294, 391, 52, 70,
               starting     ? NULL
               : app.paused ? "{\"action\":\"resume\"}"
                            : "{\"action\":\"pause\"}",
               true);
        button(app.content, "icon:skip-object", 356, 391, 52, 70, starting ? NULL : "route:objects",
               false);
        button(app.content, "icon:square", 418, 391, 52, 70, "cancel_print", false);
    } else {
        const char *art = S("platform.printer_image");
        char fallback[sizeof(app.assets) + 40];
        if (!*art) {
            snprintf(fallback, sizeof(fallback), "%s/printer-without-cfs-display.png", app.assets);
            art = fallback;
        }
        home_image(art, 19, 306);
        lv_obj_t *history =
            button(app.content, "", HOME_MAIN - 56, 19, 56, 56, "route:history", false);
        lv_obj_set_style_bg_opa(history, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(history, 0, 0);
        icon(history, "history", 14, 14, 28, colour("a4aebb"));
        const char *blocked = ui_control_reason("open_files");
        const char *caption = strstr(blocked, "Calibration") ? blocked : "Print a file";
        button_with_icon(app.content, "folder-open", caption, 0, 391, HOME_MAIN, 70, "open_files",
                         !*blocked);
    }
    int count = cJSON_GetArraySize(J("heaters"));
    if (count > 3)
        count = 3;
    if (!count)
        count = 3;
    int rows = count + 1;
    int height = rows ? (350 - (rows - 1) * 10) / rows : 0;
    for (int i = 0; i < count; i++) {
        cJSON *heater = cJSON_GetArrayItem(J("heaters"), i);
        char act[100];
        snprintf(act, sizeof(act), "temperature:%s", jstr(heater, "key", ""));
        lv_obj_t *tile = button(app.content, "", HOME_SIDE_X, 19 + i * (height + 10), HOME_SIDE_W,
                                height, presentation_printer_ready() && heater ? act : NULL, false);
        if (!heater)
            lv_obj_set_style_opa(tile, LV_OPA_COVER, 0);
        const char *const defaults[] = {"extruder", "heater_bed", "chamber"};
        const char *key = jstr(heater, "key", defaults[i]);
        icon(tile,
             !strcmp(key, "extruder")     ? "nozzle"
             : !strcmp(key, "heater_bed") ? "bed"
                                          : "chamber",
             13, (height - 28) / 2, 28, colour("a4aebb"));
        app.current[i] = text(tile, "", 0, (height - 32) / 2, 54, &font_ui_24, false);
        app.target[i] = text(tile, "", 0, (height - 32) / 2, 54, &font_ui_24, true);
        icon(tile, "arrow-right", 0, (height - 16) / 2, 16, colour("a4aebb"));
        app.temperature_arrow[i] = lv_obj_get_child(tile, -1);
    }
    if (fitted())
        home_cfs(19 + count * (height + 10), height);
    else
        home_spool(19 + count * (height + 10), height);
    lv_obj_t *light =
        button(app.content, "", HOME_SIDE_X, 391, 90, 70, "{\"action\":\"light\"}", false);
    icon(light, B("status.output_pin chamber_led.value") ? "lightbulb" : "lightbulb-off", 0, 0, 28,
         !*ui_control_reason("{\"action\":\"light\"}") ? colour("a4aebb") : colour("596371"));
    lv_obj_align(lv_obj_get_child(light, -1), LV_ALIGN_CENTER, 0, 0);
    lv_obj_t *fans = button(app.content, "", HOME_SIDE_X + 100, 391, 90, 70, "home_fans", false);
    if (*S("platform.icons.home_fan"))
        image(fans, S("platform.icons.home_fan"), 0, 0);
    else
        icon(fans, "fan", 0, 0, 28, colour("a4aebb"));
    lv_obj_align(lv_obj_get_child(fans, -1), LV_ALIGN_CENTER, 0, 0);
}
static void position_editor(char axis) {
    char path[80], title[50], key[2] = {axis, 0}, action[20];
    snprintf(action, sizeof(action), "position:%c", axis);
    if (strcmp(app.route, "move") || app.overlay || *ui_control_reason(action) ||
        ui_connection_mode() != CONNECTION_READY) {
        app.pending_position_axis = 0;
        return;
    }
    snprintf(path, sizeof(path), "axes.%c", axis + 32);
    cJSON *limits = J(path);
    int index = axis == 'X' ? 0 : axis == 'Y' ? 1 : 2;
    cJSON *p = cJSON_GetArrayItem(J("status.gcode_move.gcode_position"), index);
    cJSON *machine = cJSON_GetArrayItem(J("status.gcode_move.position"), index);
    if (!cJSON_IsNumber(p) || !isfinite(p->valuedouble) || !cJSON_IsNumber(machine) ||
        !isfinite(machine->valuedouble)) {
        /* The renewed Move subscription will provide current coordinates
         * and matching limits. Never open the editor with a fabricated 0. */
        app.pending_position_axis = axis;
        return;
    }
    app.pending_position_axis = 0;
    if (!cJSON_IsObject(limits)) {
        ui_notice("Position unavailable", "Configured axis limits could not be read.");
        return;
    }
    snprintf(title, sizeof(title), "%c position", axis);
    ui_number(title, "position", key, p->valuedouble, jnum(limits, "minimum", 0),
              jnum(limits, "maximum", 0));
}

void views_refresh(void) {
    if (app.pending_position_axis)
        position_editor(app.pending_position_axis);
    browser_window_refresh();
    printer_spools_refresh();
    for (int i = 0; i < 4; i++) {
        if (!app.cfs_dots[i])
            continue;
        cJSON *slot = slot_record(app.cfs_dot_slots[i]);
        lv_color_t tint = !*ui_control_reason("home_filament_strip") ? printer_spool_colour(slot)
                                                                     : colour("596371");
        if (lv_obj_get_style_bg_color(app.cfs_dots[i], 0).full != tint.full)
            lv_obj_set_style_bg_color(app.cfs_dots[i], tint, 0);
    }
    char value[180];
    if (app.extrusion_temp) {
        snprintf(value, sizeof(value), "E %.0f°", N("status.extruder.temperature"));
        label_update(app.extrusion_temp, value);
    }
    for (int i = 0; i < 3; i++) {
        cJSON *heater = cJSON_GetArrayItem(J("heaters"), i);
        double target = jnum(heater, "target", 0);
        if (app.current[i]) {
            double measured = jnum(heater, "current", 0);
            if (!app.temperature_shown[i] || fabs(measured - app.shown_temperature[i]) >= .75) {
                app.shown_temperature[i] = (int)floor(measured + .5);
                app.temperature_shown[i] = true;
            }
            if (app.connected && !strcmp(S("status.webhooks.state"), "ready") &&
                cJSON_IsNumber(cJSON_GetObjectItemCaseSensitive(heater, "current")))
                snprintf(value, sizeof(value), "%d°", app.shown_temperature[i]);
            else
                snprintf(value, sizeof(value), "—");
            label_update(app.current[i], value);
        }
        if (app.target[i]) {
            snprintf(value, sizeof(value), "%.0f°", target);
            label_update(app.target[i], value);
        }
        if (app.temperature_arrow[i]) {
            bool approaching = app.connected && !strcmp(S("status.webhooks.state"), "ready") &&
                               target > 0 && fabs(jnum(heater, "current", 0) - target) > 1.0;
            bool thermals = !strcmp(app.route, "heat");
            const lv_font_t *font = thermals ? &font_ui_30 : &font_ui_24;
            lv_point_t current_size, target_size;
            lv_txt_get_size(&current_size, lv_label_get_text(app.current[i]), font, 0, 0,
                            LV_COORD_MAX, LV_TEXT_FLAG_NONE);
            lv_txt_get_size(&target_size, lv_label_get_text(app.target[i]), font, 0, 0,
                            LV_COORD_MAX, LV_TEXT_FLAG_NONE);
            int width = current_size.x + (approaching ? 28 + target_size.x : 0);
            int x = thermals ? (lv_obj_get_width(lv_obj_get_parent(app.current[i])) - width) / 2
                             : 46 + (132 - width) / 2;
            lv_obj_set_width(app.current[i], current_size.x);
            lv_obj_set_x(app.current[i], x);
            if (approaching) {
                lv_obj_clear_flag(app.target[i], LV_OBJ_FLAG_HIDDEN);
                lv_obj_clear_flag(app.temperature_arrow[i], LV_OBJ_FLAG_HIDDEN);
                lv_obj_set_x(app.temperature_arrow[i], x + current_size.x + 6);
                lv_obj_set_width(app.target[i], target_size.x);
                lv_obj_set_x(app.target[i], x + current_size.x + 28);
            } else {
                lv_obj_add_flag(app.target[i], LV_OBJ_FLAG_HIDDEN);
                lv_obj_add_flag(app.temperature_arrow[i], LV_OBJ_FLAG_HIDDEN);
            }
        }
        if (app.positions[i]) {
            cJSON *p = cJSON_GetArrayItem(J("motion.current"), i);
            if (!cJSON_IsNumber(p))
                p = cJSON_GetArrayItem(J("status.gcode_move.gcode_position"), i);
            cJSON *target = cJSON_GetArrayItem(J("motion.target"), i);
            bool moving = cJSON_IsTrue(cJSON_GetArrayItem(J("motion.moving"), i)) &&
                          cJSON_IsNumber(p) && cJSON_IsNumber(target);
            bool homed = strchr(S("status.toolhead.homed_axes"), "xyz"[i]) != NULL;
            moving = moving && homed;
            snprintf(value, sizeof(value), "%.2f", cJSON_IsNumber(p) ? p->valuedouble : 0);
            label_update(app.positions[i], homed && cJSON_IsNumber(p) ? value : "—");
            lv_obj_align(app.positions[i], LV_ALIGN_CENTER, 2, 0);
            if (moving) {
                snprintf(value, sizeof(value), "%.2f", target->valuedouble);
                label_update(app.position_targets[i], value);
                lv_point_t size;
                lv_txt_get_size(&size, value, &font_ui_17, 0, 0, 146, LV_TEXT_FLAG_NONE);
                int x = 113 - (size.x + 22) / 2;
                lv_obj_set_pos(app.position_arrows[i], x, 51 + (size.y - 16) / 2);
                lv_obj_set_pos(app.position_targets[i], x + 22, 51);
                lv_obj_set_width(app.position_targets[i], size.x);
                lv_obj_clear_flag(app.position_arrows[i], LV_OBJ_FLAG_HIDDEN);
                lv_obj_clear_flag(app.position_targets[i], LV_OBJ_FLAG_HIDDEN);
            } else {
                lv_obj_add_flag(app.position_arrows[i], LV_OBJ_FLAG_HIDDEN);
                lv_obj_add_flag(app.position_targets[i], LV_OBJ_FLAG_HIDDEN);
            }
        }
    }
    if (app.status_label) {
        const char *activity = S("print_stage");
        const char *state = *activity                      ? activity
                            : *S("platform.starting_file") ? "Starting print…"
                            : app.paused                   ? "Paused"
                            : app.printing                 ? "Printing"
                                                           : "";
        label_update(app.status_label, state);
    }
    bool starting = *S("platform.starting_file") != 0;
    double progress = starting ? 0 : N("status.virtual_sdcard.progress");
    if (app.time_label) {
        double estimated = N("platform.estimated_time"),
               elapsed = N("status.print_stats.print_duration");
        double remaining = estimated - elapsed;
        if (elapsed > 0 && progress >= 0.01 && progress < 1)
            remaining = elapsed * (1 - progress) / progress;
        if (!starting && (app.printing || app.paused) && progress < 1 && remaining > 0) {
            int minutes = (int)ceil(remaining / 60);
            if (minutes >= 60)
                snprintf(value, sizeof(value), "%d h %d min remaining", minutes / 60, minutes % 60);
            else
                snprintf(value, sizeof(value), "%d min remaining", minutes);
        } else
            value[0] = 0;
        label_update(app.time_label, value);
    }
    if (app.layer_label) {
        double total = N("status.print_stats.info.total_layer");
        double current = N("status.print_stats.info.current_layer");
        if (*S("platform.starting_file") || total <= 0)
            total = N("platform.layer_count");
        if (*S("platform.starting_file"))
            current = 0;
        if (total > 0 && current > 0)
            snprintf(value, sizeof(value), "Layer %.0f / %.0f", current, total);
        else if (total > 0)
            snprintf(value, sizeof(value), "%.0f layers", total);
        else
            value[0] = 0;
        label_update(app.layer_label, value);
    }
    if (app.progress) {
        int percent = (int)(100 * fmin(1, fmax(0, progress)));
        lv_bar_set_value(app.progress, percent, LV_ANIM_OFF);
        snprintf(value, sizeof(value), "%d%%", percent);
        label_update(app.percent, value);
    }
}
static void move_icon(lv_obj_t *control, const char *name, const char *label) {
    icon(control, name, 18, label ? 6 : 20, 36, colour("f0f3f7"));
    if (label)
        centered(text(control, label, 0, 48, 72, &font_ui_14, false));
}
static bool motors_locked(void) {
    cJSON *stepper;
    cJSON_ArrayForEach(stepper, J("status.stepper_enable.steppers")) {
        const char *name = stepper->string;
        if (name && !strncmp(name, "stepper_", 8) && strchr("xyz", name[8]) && name[8] &&
            cJSON_IsTrue(stepper))
            return true;
    }
    return false;
}
static bool axis_homed(char axis) {
    const char *homed = S("status.toolhead.homed_axes");
    return axis == 'z' ? strchr(homed, 'z') != NULL : strchr(homed, 'x') && strchr(homed, 'y');
}
static void move_view(void) {
    ui_tabs(false, "move");
    if (ui_unavailable("Movement", "moving the axes"))
        return;
    const char *icons[] = {"arrow-up", "arrow-left", "house", "arrow-right", "arrow-down"};
    int xs[] = {80, 0, 80, 160, 80}, ys[] = {108, 192, 192, 192, 276};
    const char *actions[] = {"jog:Y:1", "jog:X:-1", "{\"action\":\"home\",\"axis\":\"XY\"}",
                             "jog:X:1", "jog:Y:-1"};
    for (int i = 0; i < 5; i++) {
        bool enabled = i == 2 || axis_homed('x');
        lv_obj_t *control =
            button(app.content, "", xs[i], ys[i], 72, 76, enabled ? actions[i] : NULL, false);
        move_icon(control, icons[i], i == 2 ? "XY" : NULL);
    }
    for (int i = 0; i < 3; i++) {
        const char *names[] = {"arrow-up", "house", "arrow-down"};
        // The bed rises as nozzle-to-bed Z decreases.
        const char *actions[] = {"jog:Z:-1", "{\"action\":\"home\",\"axis\":\"Z\"}", "jog:Z:1"};
        bool enabled = i == 1 || axis_homed('z');
        lv_obj_t *control =
            button(app.content, "", 252, 108 + i * 84, 72, 76, enabled ? actions[i] : NULL, false);
        move_icon(control, names[i], i == 1 ? "Z" : NULL);
    }
    if (has("settings.extruder")) {
        bool hot = B("status.extruder.can_extrude") &&
                   N("status.extruder.temperature") >=
                       jnum(app.data, "settings.extruder.min_extrude_temp", 170);
        double max_distance = jnum(app.data, "settings.extruder.max_extrude_only_distance", 50);
        bool enabled = hot && app.step <= max_distance;
        lv_obj_t *retract =
            button(app.content, "", 344, 108, 72, 76, enabled ? "extrude:-1" : NULL, false);
        move_icon(retract, "arrow-up", NULL);
        lv_obj_t *nozzle = button(app.content, "", 344, 192, 72, 76, "temperature:extruder", false);
        icon(nozzle, "extruder", 18, 6, 36, colour("f0f3f7"));
        app.extrusion_temp = text(nozzle, "", 0, 48, 72, &font_ui_14, false);
        centered(app.extrusion_temp);
        lv_obj_t *extrude =
            button(app.content, "", 344, 276, 72, 76, enabled ? "extrude:1" : NULL, false);
        move_icon(extrude, "arrow-down", NULL);
    }
    centered(text(app.content, "mm", 0, 368, 416, &font_ui_14, true));
    double steps[] = {.1, 1, 10, 50, 100};
    for (int i = 0; i < 5; i++) {
        char caption[20], action[40];
        snprintf(caption, sizeof(caption), "%g", steps[i]);
        snprintf(action, sizeof(action), "step:%g", steps[i]);
        button(app.content, caption, i * 85, 398, 76, 64, action, app.step == steps[i]);
    }
    for (int i = 0; i < 3; i++) {
        char action[30], axis[2] = {"XYZ"[i], 0};
        snprintf(action, sizeof(action), "position:%c", "XYZ"[i]);
        lv_obj_t *field = button(app.content, "", 452, 108 + i * 84, 222, 76,
                                 axis_homed("xyz"[i]) ? action : NULL, false);
        lv_obj_t *axis_label = text(field, axis, 12, 0, 24, &font_ui_20, true);
        lv_obj_align(axis_label, LV_ALIGN_LEFT_MID, 12, 0);
        app.positions[i] = text(field, "—", 40, 0, 146, &font_ui_24, false);
        centered(app.positions[i]);
        app.position_targets[i] = text(field, "", 40, 44, 146, &font_ui_17, true);
        icon(field, "arrow-right", 40, 44, 16, colour("a4aebb"));
        app.position_arrows[i] = lv_obj_get_child(field, -1);
        icon(field, "pencil", 0, 0, 16, colour("a4aebb"));
        lv_obj_t *edit = lv_obj_get_child(field, -1);
        lv_obj_align(edit, LV_ALIGN_RIGHT_MID, -12, 0);
    }
    bool enabled = motors_locked();
    lv_obj_t *mesh = button(app.content, "", 452, 398, 105, 64,
                            has("settings.bed_mesh") ? "route:mesh" : NULL, false);
    icon(mesh, "bed-mesh", 34, 14, 36, colour("f0f3f7"));
    lv_obj_t *motor = button_fixed(app.content, "", 569, 398, 105, 64, "motor_toggle", false);
    icon(motor, enabled ? "motor-off" : "motor-on", 34, 14, 36, colour("f0f3f7"));
}
static void heat_view(void) {
    ui_tabs(false, "heat");
    int n = cJSON_GetArraySize(J("heaters"));
    if (!n) {
        center_message("Heaters unavailable", "Waiting for configured heater capabilities.", NULL,
                       NULL);
        return;
    }
    if (n > 3)
        n = 3;
    int width = (674 - (n - 1) * 12) / n;
    for (int i = 0; i < n; i++) {
        cJSON *heater = cJSON_GetArrayItem(J("heaters"), i);
        const char *key = jstr(heater, "key", "");
        char action[100];
        snprintf(action, sizeof(action), "temperature:%s", key);
        lv_obj_t *tile = button(app.content, "", i * (width + 12), 100, width, 280, action, false);
        const char *title = jstr(heater, "label", "");
        lv_point_t title_size;
        lv_txt_get_size(&title_size, title, &font_ui_20, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
        int start = (width - 28 - 10 - title_size.x) / 2;
        icon(tile,
             !strcmp(key, "extruder")     ? "nozzle"
             : !strcmp(key, "heater_bed") ? "bed"
                                          : "chamber",
             start, 49, 28, colour("a4aebb"));
        text(tile, title, start + 38, 52, title_size.x + 2, &font_ui_20, false);
        app.current[i] = text(tile, "", 0, 122, 100, &font_ui_30, false);
        app.target[i] = text(tile, "", 0, 122, 100, &font_ui_30, true);
        icon(tile, "arrow-right", 0, 132, 16, colour("a4aebb"));
        app.temperature_arrow[i] = lv_obj_get_child(tile, -1);
    }
    if (!app.printing && !app.paused)
        button_fixed(app.content, "Turn heaters off", 189, 402, 296, 64,
                     "{\"action\":\"heaters_off\"}", false);
}
static int fan_draft[3];
static uint64_t fan_draft_until[3];
static int fan_index(const char *name) {
    return !strcmp(name, "part") ? 0 : !strcmp(name, "side") ? 1 : 2;
}
typedef struct {
    char *name;
    lv_obj_t *output;
} FanControl;
static void slider_event(lv_event_t *e) {
    lv_obj_t *slider = lv_event_get_target(e);
    FanControl *control = lv_event_get_user_data(e);
    if (lv_event_get_code(e) == LV_EVENT_DELETE) {
        free(control->name);
        free(control);
        return;
    }
    if (!ui_control_current(slider))
        return;
    if (lv_event_get_code(e) == LV_EVENT_VALUE_CHANGED) {
        lv_obj_t *label = control->output;
        if (label) {
            char value[20];
            snprintf(value, sizeof(value), "%d%%", lv_slider_get_value(slider));
            label_update(label, value);
        }
    }
    if (lv_event_get_code(e) == LV_EVENT_RELEASED) {
        int index = fan_index(control->name);
        fan_draft[index] = lv_slider_get_value(slider);
        fan_draft_until[index] = platform_millis() + 1500;
        cJSON *r = request("fan");
        cJSON_AddStringToObject(r, "fan", control->name);
        cJSON_AddNumberToObject(r, "value", lv_slider_get_value(slider));
        ui_send(r);
    }
}
static void fans_view(void) {
    ui_tabs(false, "fans");
    const char *labels[] = {"Part cooling", "Side fan", "Chamber exhaust"};
    const char *objects[] = {"fan", "fan_generic auxiliary_fan", "fan_generic exhaust_fan"};
    const char *ids[] = {"part", "side", "exhaust"};
    int rowno = 0;
    for (int i = 0; i < 3; i++) {
        cJSON *settings = J("settings");
        if (!cJSON_GetObjectItemCaseSensitive(settings, objects[i]))
            continue;
        int y = 116 + rowno++ * 124;
        text(app.content, labels[i], 0, y, 480, &font_ui_18, false);
        char path[150], value[30];
        snprintf(path, sizeof(path), "status.%s.speed", objects[i]);
        int speed = (int)round(N(path) * 100);
        if (fan_draft_until[i] > platform_millis())
            speed = fan_draft[i];
        snprintf(value, sizeof(value), "%d%%", speed);
        lv_obj_t *output = text(app.content, value, 550, y, 124, &font_ui_16, false);
        right(output);
        lv_obj_t *slider = lv_slider_create(app.content);
        lv_obj_set_pos(slider, 22, y + 36);
        lv_obj_set_size(slider, 629, 8);
        char availability_action[64];
        snprintf(availability_action, sizeof(availability_action), "fan:%s", ids[i]);
        if (*ui_control_reason(availability_action)) {
            lv_obj_add_state(slider, LV_STATE_DISABLED);
            lv_obj_set_style_opa(slider, 100, 0);
        }
        lv_slider_set_range(slider, 0, 100);
        lv_slider_set_value(slider, speed, LV_ANIM_OFF);
        lv_obj_set_style_bg_color(slider, colour("343e4b"), LV_PART_MAIN);
        lv_obj_set_style_bg_color(slider, app.accent, LV_PART_INDICATOR);
        lv_obj_set_style_bg_color(slider, colour("f0f3f7"), LV_PART_KNOB);
        lv_obj_set_style_bg_opa(slider, LV_OPA_COVER, LV_PART_MAIN);
        lv_obj_set_style_bg_opa(slider, LV_OPA_COVER, LV_PART_INDICATOR);
        lv_obj_set_style_bg_opa(slider, LV_OPA_COVER, LV_PART_KNOB);
        lv_obj_set_style_radius(slider, 4, LV_PART_MAIN);
        lv_obj_set_style_radius(slider, 4, LV_PART_INDICATOR);
        lv_obj_set_style_radius(slider, LV_RADIUS_CIRCLE, LV_PART_KNOB);
        lv_obj_set_style_pad_all(slider, 12, LV_PART_KNOB);
        lv_obj_set_ext_click_area(slider, 22);
        lv_obj_add_flag(slider, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_clear_flag(slider, LV_OBJ_FLAG_ADV_HITTEST);
        FanControl *control = calloc(1, sizeof(*control));
        control->name = strdup(ids[i]);
        control->output = output;
        lv_obj_add_event_cb(slider, slider_event, LV_EVENT_ALL, control);
    }
}
typedef struct {
    lv_color_t filament;
    double fill;
    bool occupied;
    bool reverse;
    lv_timer_t *rotation;
} ReelFace;

/* A power-of-two period preserves the phase when the LVGL tick counter wraps. */
enum { REEL_REVOLUTION_MS = 2048 };

static void reel_disc(lv_draw_ctx_t *ctx, lv_point_t center, int radius, lv_color_t color) {
    lv_draw_rect_dsc_t disc;
    lv_draw_rect_dsc_init(&disc);
    disc.radius = LV_RADIUS_CIRCLE;
    disc.bg_color = color;
    lv_area_t bounds = {center.x - radius, center.y - radius, center.x + radius, center.y + radius};
    lv_draw_rect(ctx, &disc, &bounds);
}

static void draw_reel_spokes(lv_draw_ctx_t *ctx, const lv_area_t *bounds, const ReelFace *face) {
    int size = lv_area_get_width(bounds);
    char source[1400];
    snprintf(source, sizeof(source), "A:%s/reel-spokes-%d.png", app.assets, size);
    lv_draw_img_dsc_t spokes;
    lv_draw_img_dsc_init(&spokes);
    spokes.pivot = (lv_point_t){(size - 1) / 2, (size - 1) / 2};
    spokes.antialias = true;
    if (face->rotation) {
        int angle = (lv_tick_get() % REEL_REVOLUTION_MS) * 3600 / REEL_REVOLUTION_MS;
        spokes.angle = face->reverse ? (3600 - angle) % 3600 : angle;
    }
    lv_draw_img(ctx, &spokes, bounds, source);
}

static void draw_reel_face(lv_event_t *event) {
    ReelFace *face = lv_event_get_user_data(event);
    if (lv_event_get_code(event) == LV_EVENT_DELETE) {
        if (face->rotation)
            lv_timer_del(face->rotation);
        free(face);
        return;
    }
    if (lv_event_get_code(event) != LV_EVENT_DRAW_MAIN)
        return;
    lv_area_t bounds;
    lv_obj_get_coords(lv_event_get_target(event), &bounds);
    lv_point_t center = {(bounds.x1 + bounds.x2) / 2, (bounds.y1 + bounds.y2) / 2};
    int rim = lv_area_get_width(&bounds) / 2 - 1;
    lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(event);
    lv_draw_arc_dsc_t arc;
    lv_draw_arc_dsc_init(&arc);
    if (!face->occupied) {
        arc.color = colour("556170");
        arc.width = 2;
        for (int angle = 0; angle < 360; angle += 24)
            lv_draw_arc(ctx, &arc, &center, rim, angle, angle + 12);
        return;
    }

    int winding = rim - 4;
    int hub = rim * 55 / 100;
    reel_disc(ctx, center, rim, colour("9099a8"));
    reel_disc(ctx, center, rim - 2, colour("222832"));
    if (face->fill < 1)
        reel_disc(ctx, center, winding, colour("454f5c"));
    if (face->fill > 0) {
        /* The winding's area is proportional to the amount of filament left. */
        int radius = (int)round(sqrt(hub * hub + face->fill * (winding * winding - hub * hub)));
        reel_disc(ctx, center, radius, face->filament);
    }

    draw_reel_spokes(ctx, &bounds, face);
    reel_disc(ctx, center, hub, colour("363e49"));
    reel_disc(ctx, center, hub - 3, colour("9ba4b1"));
    reel_disc(ctx, center, hub - 5, colour("161b22"));
}

static void redraw_reel(lv_timer_t *timer) {
    lv_obj_invalidate(timer->user_data);
}

static lv_obj_t *filament_reel(lv_obj_t *parent, int x, int y, int size, const char *hex,
                               cJSON *record, const char *slot) {
    lv_obj_t *reel = box(parent, x, y, size, size, false);
    lv_obj_set_style_bg_opa(reel, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(reel, 0, 0);
    lv_obj_clear_flag(reel, LV_OBJ_FLAG_CLICKABLE);

    ReelFace *face = calloc(1, sizeof(*face));
    if (!face)
        return reel;
    face->occupied = hex != NULL;
    face->filament = hex ? colour(hex) : lv_color_black();
    face->fill = 1;
    cJSON *percent = jget(record, "rfid_percent");
    if (cJSON_IsNumber(percent) && percent->valuedouble >= 0 && percent->valuedouble <= 100)
        face->fill = percent->valuedouble / 100;
    lv_obj_add_event_cb(reel, draw_reel_face, LV_EVENT_ALL, face);

    const char *activity = S("filament_activity.action");
    bool reading = jbool(record, "rfid_reading", false);
    bool rotating = filament_slot_busy(slot) && jbool(J("filament_activity"), "rotating", true);
    if (face->occupied && fitted() && (reading || rotating)) {
        face->reverse = !reading && !strcmp(activity, "unload");
        face->rotation = lv_timer_create(redraw_reel, LV_DISP_DEF_REFR_PERIOD, reel);
    }
    return reel;
}

static void reel_slot_label(lv_obj_t *reel, const char *slot, int size) {
    const lv_font_t *font = &font_ui_17;
    lv_area_t ink = {LV_COORD_MAX, LV_COORD_MAX, LV_COORD_MIN, LV_COORD_MIN};
    int advance = 0;
    for (const unsigned char *letter = (const unsigned char *)slot; *letter; letter++) {
        lv_font_glyph_dsc_t glyph;
        if (!lv_font_get_glyph_dsc(font, &glyph, letter[0], letter[1]))
            continue;
        int left = advance + glyph.ofs_x;
        int top = font->line_height - font->base_line - glyph.box_h - glyph.ofs_y;
        ink.x1 = LV_MIN(ink.x1, left);
        ink.x2 = LV_MAX(ink.x2, left + glyph.box_w);
        ink.y1 = LV_MIN(ink.y1, top);
        ink.y2 = LV_MAX(ink.y2, top + glyph.box_h);
        advance += glyph.adv_w;
    }
    if (!advance)
        return;
    /* Center the glyphs inside the hub using their visible bounds. */
    lv_obj_t *label = text(reel, slot, (size - ink.x1 - ink.x2) / 2, (size - ink.y1 - ink.y2) / 2,
                           advance + 2, font, false);
    lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_LEFT, 0);
    lv_obj_set_style_text_letter_space(label, 0, 0);
}

static void filament_actions(bool scanning) {
    cJSON *selected = slot_record(app.selected_slot);
    bool external = !strcmp(app.selected_slot, "E");
    const char *active = S("status.k2_cfs.active_slot");
    bool can_load = external || jbool(selected, "loaded", false);
    bool can_unload = !*active || slot_record(active);
    bool has_cfs = fitted();
    bool insert = !has_cfs && !B("status.filament_switch_sensor filament_sensor.filament_detected");
    if (insert)
        can_load = can_unload = false;
    if (has_cfs) {
        bool identified = !external && jbool(selected, "rfid_identified", false);
        bool read_only = identified || *ui_control_reason("save_slot");
        bool scanning_selected = scanning && filament_slot_busy(app.selected_slot);
        button_fixed(app.content, read_only ? "Details" : "Edit", 44, 398, 110, 68,
                     (selected || external) && read_only            ? "rfid_details"
                     : (selected || external) && !scanning_selected ? "edit_slot"
                                                                    : NULL,
                     false);
    }
    const int load_x = has_cfs ? 166 : (673 - 2 * 190 - 12) / 2;
    lv_obj_t *load = button_fixed(app.content, insert ? "Insert filament" : "Load", load_x, 398,
                                  190, 68, can_load ? "load" : NULL, false);
    lv_obj_t *unload = button_fixed(app.content, "Unload", load_x + 190 + 12, 398, 190, 68,
                                    can_unload ? "unload" : NULL, false);
    if (insert) {
        lv_obj_set_style_opa(load, 190, 0);
        lv_obj_set_style_opa(unload, 190, 0);
    }
    if (has_cfs)
        button_fixed(app.content, "icon:sliders-horizontal", 570, 398, 64, 68, "route:refill",
                     false);
}

static void filament_view(void) {
    ui_tabs(false, "filament");
    if ((!app.connected || strcmp(S("status.webhooks.state"), "ready")) &&
        ui_unavailable("Filament controls", "loading, retracting or editing filament"))
        return;
    CfsStartup startup = presentation_cfs_startup();
    if (startup == CFS_WAITING) {
        page_progress("Initializing CFS", "Waiting for all connected units…");
        return;
    }
    if (startup == CFS_ERROR) {
        const char *reason = S("status.box.startup_error");
        bool partial_unload = B("status.box.partial_unload_available");
        bool unloading = !strcmp(S("filament_activity.action"), "unload");
        center_message(partial_unload || unloading ? "CFS error" : "CFS initialization failed",
                       *reason ? reason : "Check the CFS cable and power.",
                       unloading        ? "Unloading…"
                       : partial_unload ? "Unload"
                                        : NULL,
                       partial_unload && !unloading ? "unload" : NULL);
        return;
    }
    bool offline = fitted() && !B("status.k2_cfs.online");
    bool initializing = offline;
    if (offline && strcmp(S("filament_activity.action"), "rfid_refresh")) {
        center_message("CFS connection lost",
                       "Check the CFS cable and power before changing filament.", "Back to print",
                       "route:home");
        return;
    }
    bool scanning = !strcmp(S("filament_activity.action"), "rfid_refresh");
    if (!fitted()) {
        snprintf(app.selected_slot, sizeof(app.selected_slot), "E");
        cJSON *record = slot_record("E");
        bool read_only = *ui_control_reason("save_slot");
        lv_obj_t *tile = button(app.content, "", 0, 110, 673, 247,
                                read_only ? "rfid_details" : "edit_slot", false);
        centered(text(tile, "Spool holder", 0, 23, 673, &font_ui_24, false));
        const char *kind = jstr(record, "type", "");
        bool identified = jbool(record, "rfid_identified", false);
        int material_width =
            lv_txt_get_width(kind, strlen(kind), &font_ui_22, 0, LV_TEXT_FLAG_NONE);
        int details = LV_MIN(material_width + (identified ? 20 : 0) + 12, 250);
        int group_width = 62 + (*kind ? 28 + details : 0);
        int start = (lv_obj_get_width(tile) - group_width) / 2;
        filament_reel(tile, start, 92, 62, jstr(record, "color", "828b98"), record, "E");
        if (*kind)
            filament_material_label(tile, kind, start + 90, 92 + (62 - font_ui_22.line_height) / 2,
                                    details, identified, &font_ui_22);
        icon(tile, read_only ? "chevron-right" : "pencil", 673 - 24 - 20, 247 - 24 - 20, 24,
             colour("a4aebb"));
        if (filament_slot_busy("E")) {
            centered(text(tile, filament_activity_label(), 0, 218, 673, &font_ui_16, false));
        } else if (feeding_slot("E")) {
            const int size = 25;
            const int x = start + (62 - size) / 2;
            icon(tile, "filament-drive", x, 166, size, colour("f0f3f7"));
            if (B("status.box.external_primed"))
                icon(tile, "nozzle", x, 196, size, colour("f0f3f7"));
        }
        filament_actions(scanning);
        return;
    }
    int boxes = 0;
    char groups[16][16] = {{0}};
    cJSON *r;
    cJSON_ArrayForEach(r, J("slots")) {
        const char *slot = jstr(r, "slot", "");
        size_t n = strlen(slot);
        if (!n || !strcmp(slot, "E"))
            continue;
        char group[16];
        if (n == 1)
            snprintf(group, sizeof(group), "1");
        else
            snprintf(group, sizeof(group), "%.*s", (int)n - 1, slot);
        bool seen = false;
        for (int i = 0; i < boxes; i++)
            if (!strcmp(groups[i], group))
                seen = true;
        if (!seen && boxes < 16)
            snprintf(groups[boxes++], 16, "%s", group);
    }
    const int top = boxes > 1 ? 162 : 88;
    if (app.select_feeding_cfs) {
        const char *busy = S("filament_activity.slot");
        if (*filament_activity_label() && *busy && strcmp(busy, "E")) {
            slot_unit(busy, app.cfs_unit, sizeof(app.cfs_unit));
            snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", busy);
        } else
            cJSON_ArrayForEach(r, J("slots")) {
                const char *slot = jstr(r, "slot", "");
                if (strcmp(slot, "E") && feeding_slot(slot)) {
                    size_t n = strlen(slot);
                    snprintf(app.cfs_unit, sizeof(app.cfs_unit), "%.*s", n > 1 ? (int)n - 1 : 1,
                             n > 1 ? slot : "1");
                    snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", slot);
                    break;
                }
            }
        app.select_feeding_cfs = false;
    }
    bool selected_unit = false;
    for (int i = 0; i < boxes; i++)
        if (!strcmp(app.cfs_unit, groups[i]))
            selected_unit = true;
    if (!selected_unit && boxes)
        snprintf(app.cfs_unit, sizeof(app.cfs_unit), "%s", groups[0]);
    if (boxes > 1) {
        /* Unit navigation belongs to the CFS group, never the spool holder. */
        int tab_width = (524 - 8 * (boxes - 1)) / boxes;
        for (int i = 0; i < boxes; i++) {
            char label[32], action[32];
            snprintf(label, sizeof(label), "CFS %.15s", groups[i]);
            snprintf(action, sizeof(action), "unit:%.15s", groups[i]);
            lv_obj_t *tab = button(app.content, "", i * (tab_width + 8), 88, tab_width, 56, action,
                                   !strcmp(app.cfs_unit, groups[i]));
            centered(text(tab, label, 2, 5, tab_width - 4, &font_ui_16, false));
            int dot_index = 0;
            cJSON *record;
            cJSON_ArrayForEach(record, J("slots")) {
                const char *slot = jstr(record, "slot", "");
                size_t n = strlen(slot);
                if (!n || !strcmp(slot, "E"))
                    continue;
                char group[16];
                snprintf(group, sizeof(group), "%.*s", n > 1 ? (int)n - 1 : 1, n > 1 ? slot : "1");
                if (strcmp(group, groups[i]) || dot_index >= 4)
                    continue;
                lv_obj_t *dot =
                    box(tab, (tab_width - 66) / 2 + dot_index++ * 18, 33, 12, 12, false);
                lv_obj_clear_flag(dot, LV_OBJ_FLAG_CLICKABLE);
                lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE, 0);
                lv_obj_set_style_bg_color(dot,
                                          colour(jbool(record, "loaded", false)
                                                     ? jstr(record, "color", "828b98")
                                                     : "343e4b"),
                                          0);
                lv_obj_set_style_border_width(dot, 0, 0);
            }
        }
    }

    cJSON *records[16];
    int count = 0;
    if (fitted())
        cJSON_ArrayForEach(r, J("slots")) {
            const char *slot = jstr(r, "slot", "");
            size_t n = strlen(slot);
            if (!n || !strcmp(slot, "E"))
                continue;
            if (boxes > 1 &&
                ((n == 1 && strcmp(app.cfs_unit, "1")) ||
                 (n > 1 && (strlen(app.cfs_unit) != n - 1 || strncmp(slot, app.cfs_unit, n - 1)))))
                continue;
            if (count < 15)
                records[count++] = r;
        }
    int cfs_count = count;
    records[count++] = slot_record("E");
    int width = cfs_count ? (524 - 10 * (cfs_count - 1)) / cfs_count : 150;
    int start = cfs_count ? 0 : (674 - width) / 2;
    for (int i = 0; i < count; i++) {
        r = records[i];
        const char *slot = i == cfs_count ? "E" : jstr(r, "slot", "");
        bool external = i == cfs_count;
        int x = external ? (fitted() ? 548 : (674 - 126) / 2) : start + i * (width + 10);
        int tile_width = external ? 126 : width;
        int tile_top = external ? 88 : top;
        int tile_height = external && boxes != 1 ? 292 : 328 - top;
        char action[50];
        snprintf(action, sizeof(action), "slot:%s", slot);
        lv_obj_t *tile = button(app.content, "", x, tile_top, tile_width, tile_height, action,
                                !strcmp(slot, app.selected_slot));
        int content_y = top - tile_top + (328 - top - 166) / 2;
        char display_slot[64];
        bool rfid_supported = !external && B("status.k2_cfs.rfid_supported");
        snprintf(display_slot, sizeof(display_slot), "%.63s",
                 strlen(slot) > 1 ? slot : slot_label(slot));
        bool identified = jbool(r, "rfid_identified", false);
        bool present =
            external ? slot_has_profile(r) || feeding_slot("E") : jbool(r, "loaded", false);
        if (external)
            centered(text(tile, "Spool holder", 4, 13, tile_width - 8, &font_ui_17, false));
        if (!initializing && rfid_supported && present && !identified) {
            char scan_action[50];
            snprintf(scan_action, sizeof(scan_action), "rfid_refresh:%s", slot);
            lv_obj_t *refresh =
                button_fixed(tile, "", tile_width - 54, 4, 52, 52, scan_action, false);
            lv_obj_set_style_border_width(refresh, 0, LV_STATE_DEFAULT);
            lv_obj_set_style_bg_opa(refresh, LV_OPA_TRANSP, LV_STATE_DEFAULT);
            lv_obj_set_style_bg_opa(refresh, LV_OPA_COVER, LV_STATE_PRESSED);
            icon(refresh, "rfid-refresh", 17, 8, 32, colour("f0f3f7"));
            lv_obj_set_style_img_opa(lv_obj_get_child(refresh, -1), LV_OPA_80, LV_STATE_DEFAULT);
        }
        bool busy = filament_slot_busy(slot);
        const char *color_hex = jstr(r, "color", "");
        bool show_reel = present || jbool(r, "rfid_reading", false) || (busy && !scanning);
        const char *hex = show_reel ? (*color_hex ? color_hex : "828b98") : NULL;
        const int spool_size = 70;
        lv_obj_t *spool = filament_reel(tile, (tile_width - spool_size) / 2, content_y + 33,
                                        spool_size, hex, r, slot);
        if (!external)
            reel_slot_label(spool, display_slot, spool_size);
        const char *kind = present ? jstr(r, "type", "") : "";
        const char *material = *kind                      ? kind
                               : external || initializing ? ""
                               : present                  ? "Unknown"
                                                          : "Empty";
        if (*material)
            filament_material_label(tile, material, 0, content_y + 109, tile_width, identified,
                                    &font_ui_16);
        if (busy) {
            if (!scanning)
                centered(text(tile, filament_activity_label(), 2, content_y + 140, tile_width - 4,
                              &font_ui_14, false));
        } else if (feeding_slot(slot))
            icon(tile, "nozzle", (tile_width - 24) / 2, content_y + 134, 24, colour("f0f3f7"));
    }

    if (fitted()) {
        char temp[40], humidity[40];
        cJSON *unit, *reading = NULL;
        cJSON_ArrayForEach(unit, J("status.box.boxes")) {
            if (jbool(unit, "online", false) &&
                jnum(unit, "address", 0) == strtol(app.cfs_unit, NULL, 10)) {
                reading = unit;
                break;
            }
        }
        cJSON *temperature_value = jget(reading, "temp_c");
        cJSON *humidity_value = jget(reading, "humidity_pct");
        if (cJSON_IsNumber(temperature_value))
            snprintf(temp, sizeof(temp), "%.0f°C", temperature_value->valuedouble);
        else
            snprintf(temp, sizeof(temp), "—°C");
        if (cJSON_IsNumber(humidity_value))
            snprintf(humidity, sizeof(humidity), "%.0f%% RH", humidity_value->valuedouble);
        else
            snprintf(humidity, sizeof(humidity), "—%% RH");
        lv_obj_t *environment = box(app.content, 0, 330, 1, 46, false);
        lv_obj_clear_flag(environment, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(environment, LV_OPA_50, 0);
        lv_obj_set_style_pad_left(environment, 24, 0);
        lv_obj_set_style_pad_right(environment, 24, 0);
        lv_obj_set_style_border_width(environment, 0, 0);
        lv_obj_set_width(environment, LV_SIZE_CONTENT);
        lv_obj_set_flex_flow(environment, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(environment, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER,
                              LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(environment, 10, 0);
        icon(environment, "thermometer", 0, 0, 24, colour("a4aebb"));
        lv_obj_t *temperature = text(environment, temp, 0, 0, 1, &font_ui_20, false);
        lv_obj_set_width(temperature, LV_SIZE_CONTENT);
        lv_obj_set_style_pad_right(temperature, 18, 0);
        icon(environment, "droplets", 0, 0, 24, colour("a4aebb"));
        lv_obj_t *relative_humidity = text(environment, humidity, 0, 0, 1, &font_ui_20, false);
        lv_obj_set_width(relative_humidity, LV_SIZE_CONTENT);
        lv_obj_update_layout(environment);
        int environment_width = boxes == 1 ? 674 : 524;
        lv_obj_set_pos(environment, (environment_width - lv_obj_get_width(environment)) / 2, 334);
    }
    if (initializing)
        return;
    filament_actions(scanning);
}
static void edit_view(void) {
    cJSON *slot = slot_record(app.selected_slot);
    bool identified = strcmp(app.selected_slot, "E") && jbool(slot, "rfid_identified", false);
    bool read_only = identified || *ui_control_reason("save_slot");
    if (strcmp(app.selected_slot, "E") && !slot_record(app.selected_slot)) {
        center_message("CFS slot unavailable", "Reconnect the CFS before editing this slot.",
                       "Back to filament", "route:filament");
        return;
    }
    if (!app.draft)
        app.draft = cJSON_Duplicate(slot_record(app.selected_slot), true);
    if (!app.draft)
        app.draft = cJSON_CreateObject();
    cJSON *details = read_only ? slot : app.draft;
    const char *labels[] = {"Material", "Color", "Nozzle temp"};
    const char *actions[] = {"route:materials", "route:colors", "draft_temperature"};
    char temperature[50];
    snprintf(temperature, sizeof(temperature), "%.0f°C", jnum(details, "nozzle_temp", 0));
    const char *name = jstr(details, "name", "");
    const char *color = jstr(details, "color", "");
    const char *values[] = {*name ? name : "Choose material", "Choose colour", temperature};
    for (int i = 0; i < 3; i++) {
        lv_obj_t *field =
            read_only ? box(app.content, 37, 104 + i * 90, 600, 76, false)
                      : button(app.content, "", 37, 104 + i * 90, 600, 76, actions[i], false);
        text(field, labels[i], 20, 26, 210, &font_ui_18, true);
        if (i == 1 && *color) {
            lv_obj_t *swatch = box(field, 506, 19, 36, 36, false);
            lv_obj_clear_flag(swatch, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_radius(swatch, 18, 0);
            lv_obj_set_style_bg_color(swatch, colour(color), 0);
            lv_obj_set_style_border_color(swatch, colour("a4aebb"), 0);
        } else
            right(text(field, values[i], 230, 25, 320, &font_ui_20, false));
        if (!read_only)
            icon(field, i == 2 ? "pencil" : "chevron-right", 560, 30, 16, colour("a4aebb"));
    }
    if (read_only) {
        if (!identified)
            text(app.content, ui_control_reason("save_slot"), 37, 361, 600, &font_ui_17, true);
        button_fixed(app.content, "Back", 0, 402, 210, 64, "cancel_edit", false);
        return;
    }
    button_fixed(app.content, "Cancel", 0, 402, 210, 64, "cancel_edit", false);
    if (!*ui_control_reason("reset_spool"))
        button_fixed(app.content, "Reset", 232, 402, 210, 64, "reset_spool", false);
    button_fixed(app.content, "Save", 464, 402, 210, 64, "save_slot", true);
}
static void materials_view(void) {
    const char *filters[] = {"All", "PLA", "PETG", "ABS", "TPU", "Other"};
    for (int i = 0; i < 6; i++) {
        char action[80];
        snprintf(action, sizeof(action), "filter:%s", filters[i]);
        button(app.content, filters[i], i * 113, 77, 105, 60, action,
               !strcmp(filters[i], app.filter));
    }
    lv_obj_t *list = scroll_area(143, 386);
    int y = 0;
    cJSON *m;
    cJSON_ArrayForEach(m, J("materials")) {
        const char *type = jstr(m, "type", "");
        if (strcmp(app.filter, "All") && strcmp(app.filter, type) &&
            !(!strcmp(app.filter, "Other") && strcmp(type, "PLA") && strcmp(type, "PETG") &&
              strcmp(type, "ABS") && strcmp(type, "TPU")))
            continue;
        char action[80];
        snprintf(action, sizeof(action), "material:%d", cJSON_GetArraySize(J("materials")));
        char *payload = encode(cJSON_Duplicate(m, true));
        size_t len = strlen(payload) + 16;
        char *a = malloc(len);
        snprintf(a, len, "material:%s", payload);
        row(list, y, jstr(m, "name", ""), "›", type, a);
        free(payload);
        free(a);
        y += SETTINGS_ROW_PITCH;
    }
    if (!y)
        text(list, "No matching materials", 20, 50, 600, &font_ui_20, true);
    footer(NULL, NULL, "Back", "route:edit");
}
static void colors_view(void) {
    // The displayed RGB is also the exact refill match key.
    static const char *const colors[] = {
        "000000", "808080", "C0C0C0", "FFFFFF", "D2B48C", "8B4513", "C12E1F", "FF0000", "FF8000",
        "FFD700", "FFFF00", "00FF00", "008000", "00FFFF", "0000FF", "0A2989", "800080", "9E007E",
    };
    const char *hex = jstr(app.draft, "color", "");
    if (*hex == '#')
        hex++;
    for (size_t i = 0; i < sizeof(colors) / sizeof(colors[0]); i++) {
        char action[16];
        snprintf(action, sizeof(action), "color:%s", colors[i]);
        lv_obj_t *b =
            button(app.content, "", 5 + (i % 6) * 113, 86 + (i / 6) * 101, 100, 88, action, false);
        lv_obj_set_style_bg_color(b, colour(colors[i]), 0);
        if (!strcasecmp(hex, colors[i])) {
            lv_obj_set_style_outline_color(b, app.accent, 0);
            lv_obj_set_style_outline_width(b, 3, 0);
            lv_obj_set_style_outline_pad(b, 2, 0);
        }
    }
    text(app.content, "Hex colour", 5, 421, 117, &font_ui_20, false);
    button_fixed(app.content, *hex ? hex : "Enter hex", 127, 402, 226, 64, "color_hex", false);
    footer(NULL, NULL, "Done", "route:edit");
}
static void tune_view(void) {
    ui_tabs(false, "tune");
    if (!app.printing && !app.paused) {
        center_message("No print in progress", "Live adjustments become available during a print.",
                       "Choose a file", "open_files");
        return;
    }
    if (!has("status.gcode_move.speed_factor") || !has("status.gcode_move.extrude_factor") ||
        !has("status.gcode_move.homing_origin")) {
        page_progress("Loading print adjustments", "Waiting for current printer values.");
        return;
    }
    const char *labels[] = {"Print speed", "Flow ratio"}, *keys[] = {"speed", "flow"},
               *paths[] = {"status.gcode_move.speed_factor", "status.gcode_move.extrude_factor"};
    for (int i = 0; i < 2; i++) {
        int y = 110 + i * 108;
        double value = jnum(app.data, paths[i], 1) * 100;
        double increment = i == 0 ? 10 : 1;
        text(app.content, labels[i], 0, y + 22, 260, &font_ui_18, false);
        char action[120], caption[50];
        char maximum_path[80];
        snprintf(maximum_path, sizeof(maximum_path), "tune_limits.%s.maximum", keys[i]);
        double maximum = jnum(app.data, maximum_path, 200);
        snprintf(action, sizeof(action), "tune:%s:%g", keys[i], fmax(1, value - increment));
        button_fixed(app.content, "−", 310, y, 64, 64, action, false);
        snprintf(action, sizeof(action), "tune_input:%s", keys[i]);
        snprintf(caption, sizeof(caption), "%.0f%%", value);
        lv_obj_t *input = button_fixed(app.content, "", 386, y, 162, 64, action, false);
        lv_obj_t *value_text = text(input, caption, 0, 0, 162, &font_ui_24, false);
        centered(value_text);
        lv_obj_align(value_text, LV_ALIGN_CENTER, 0, 0);
        lv_obj_set_style_bg_opa(input, 0, 0);
        lv_obj_set_style_border_width(input, 0, 0);
        snprintf(action, sizeof(action), "tune:%s:%g", keys[i], fmin(maximum, value + increment));
        button_fixed(app.content, "+", 560, y, 64, 64, action, false);
    }
    text(app.content, "Z offset", 0, 356, 90, &font_ui_18, false);
    text(app.content, "Current print only", 100, 360, 196, &font_ui_12, true);
    button(app.content, "−0.01", 310, 334, 64, 64, "tune:z:-0.01", false);
    char z[80];
    snprintf(z, sizeof(z), "%.3f mm", N("status.gcode_move.homing_origin.2"));
    lv_obj_t *offset =
        button_fixed(app.content, "", 386, 334, 162, 64, "tune_input:z_offset", false);
    lv_obj_set_style_bg_opa(offset, 0, 0);
    lv_obj_set_style_border_width(offset, 0, 0);
    lv_obj_t *offset_text = text(offset, z, 0, 0, 162, &font_ui_24, false);
    centered(offset_text);
    lv_obj_align(offset_text, LV_ALIGN_CENTER, 0, 0);
    button(app.content, "+0.01", 560, 334, 64, 64, "tune:z:0.01", false);
}
static void calibration_view(void) {
    ui_tabs(false, "calibration");
    if (ui_unavailable("Calibration", "running calibration"))
        return;
    if (bed_screw_wizard_enabled())
        button(app.content, "Bed Screw Adjust (Beta)", 0, 376, 330, 84, "screw:open", false);
    const char *labels[] = {"Home all",          "Z tilt Adjust",      "Input shaping",
                            "Belt tension",      "Cutter calibration", "Rerun first setup wizard",
                            "Save configuration"};
    const char *keys[] = {"home", "tilt", "shaper", "belt", "cutter", "setup", "save"};
    const char *caps[] = {NULL,
                          "settings.z_tilt",
                          "settings.resonance_tester",
                          "settings.k2_belt_tension",
                          "settings.motor_control",
                          NULL,
                          NULL};
    bool is_k2_plus = !strcmp(S("platform.model"), "K2 Plus");
    int visible = 0;
    for (int i = 0; i < 7; i++) {
        if (!is_k2_plus && (!strcmp(keys[i], "tilt") || !strcmp(keys[i], "belt")))
            continue;
        if (caps[i] && !has(caps[i]))
            continue;
        char action[80];
        snprintf(action, sizeof(action), "calibrate:%s", keys[i]);
        button(app.content, labels[i],
               bed_screw_wizard_enabled() && i == 6 ? 344 : (visible % 2) * 342,
               bed_screw_wizard_enabled() && i == 6 ? 376 : 100 + (visible / 2) * 92, 330, 84,
               action, false);
        visible++;
    }
}
static lv_obj_t *list_action(lv_obj_t *list, const char *name, int x, int y, const char *action) {
    char label[64];
    snprintf(label, sizeof(label), "icon:%s", name);
    lv_obj_t *control = button_fixed(list, label, x, y, 64, 64, action, false);
    lv_obj_add_flag(control, LV_OBJ_FLAG_EVENT_BUBBLE);
    lv_obj_set_style_bg_opa(control, LV_OPA_TRANSP, LV_STATE_DEFAULT);
    lv_obj_set_style_border_width(control, 0, LV_STATE_DEFAULT);
    return control;
}
enum {
    BROWSER_PULL_DISTANCE = 20,
    BROWSER_LIST_TOP = 90,
    BROWSER_LIST_BOTTOM = 470,
    BROWSER_ROW_WIDTH = 673,
    BROWSER_ROW_HEIGHT = 78,
    BROWSER_ROW_SPACING = 10,
    BROWSER_ROW_STRIDE = BROWSER_ROW_HEIGHT + BROWSER_ROW_SPACING,
    BROWSER_WINDOW_ROWS = 8,
};

typedef struct {
    lv_obj_t *card, *open, *content, *save, *remove;
    cJSON *item;
    char *thumbnail;
} BrowserRow;
static struct {
    lv_obj_t *list;
    const cJSON *source;
    const cJSON **items;
    int count, reported_first;
    bool recording;
    BrowserRow rows[BROWSER_WINDOW_ROWS];
} browser;

void files_window_report(lv_obj_t *list) {
    if (app.fixture || !app.service_link ||
        (strcmp(app.route, "files") && strcmp(app.route, "recordings")))
        return;
    int first = lv_obj_get_scroll_y(list) / BROWSER_ROW_STRIDE;
    if (first < 0)
        first = 0;
    if (browser.list != list || first == browser.reported_first)
        return;
    browser.reported_first = first;
    cJSON *request = cJSON_CreateObject();
    cJSON_AddStringToObject(request, "action", "file_window");
    cJSON_AddNumberToObject(request, "first", first);
    cJSON_AddNumberToObject(request, "count", 7);
    char *raw = cJSON_PrintUnformatted(request);
    if (!platform_send(raw))
        ui_transport_lost();
    free(raw);
    cJSON_Delete(request);
}
typedef enum {
    REFRESH_HIDDEN,
    REFRESH_PULL,
    REFRESH_READY,
    REFRESH_LOADING,
    REFRESH_ERROR
} RefreshRow;

static void browser_refresh_layout(lv_obj_t *list, lv_obj_t *row, RefreshRow state,
                                   const char *error) {
    int top = BROWSER_LIST_TOP + (state == REFRESH_HIDDEN ? 0 : BROWSER_ROW_STRIDE);
    lv_obj_set_y(list, top);
    lv_obj_set_height(list, BROWSER_LIST_BOTTOM - top);
    lv_obj_clean(row);
    if (state == REFRESH_HIDDEN) {
        lv_obj_add_flag(row, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    lv_obj_clear_flag(row, LV_OBJ_FLAG_HIDDEN);
    const char *caption = state == REFRESH_LOADING ? "Refreshing…"
                          : state == REFRESH_READY ? "Release to refresh"
                          : state == REFRESH_ERROR ? error
                                                   : "Pull to refresh";
    const int icon_center_x = 60;
    if (state == REFRESH_LOADING) {
        const int spinner_size = 36;
        lv_obj_t *spinner = lv_spinner_create(row, 1000, 60);
        lv_obj_set_pos(spinner, icon_center_x - spinner_size / 2,
                       (BROWSER_ROW_HEIGHT - spinner_size) / 2);
        lv_obj_set_size(spinner, spinner_size, spinner_size);
        lv_obj_set_style_arc_width(spinner, 3, LV_PART_MAIN);
        lv_obj_set_style_arc_width(spinner, 3, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
        lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    } else {
        const int icon_size = 28;
        icon(row, "refresh-cw", icon_center_x - icon_size / 2, (BROWSER_ROW_HEIGHT - icon_size) / 2,
             icon_size, colour("a4aebb"));
    }
    const int label_x = 120, label_height = 26;
    lv_obj_t *label = text(row, caption, label_x, (BROWSER_ROW_HEIGHT - label_height) / 2,
                           BROWSER_ROW_WIDTH - label_x - 16, &font_ui_18, state == REFRESH_PULL);
    lv_label_set_long_mode(label, LV_LABEL_LONG_DOT);
    lv_obj_set_height(label, label_height);
}

static void browser_scroll_event(lv_event_t *event) {
    static bool started_at_top;
    static RefreshRow gesture;
    lv_obj_t *list = lv_event_get_current_target(event);
    if (!ui_control_current(list))
        return;
    lv_obj_t *row = lv_event_get_user_data(event);
    bool recording = !strcmp(app.route, "recordings");
    const char *error = S(recording ? "recordings_refresh.error" : "files_refresh.error");
    lv_event_code_t code = lv_event_get_code(event);
    lv_indev_t *input = lv_indev_get_act();
    bool scrolling = input && lv_indev_get_scroll_obj(input) == list;
    int pull = -lv_obj_get_scroll_y(list);
    RefreshRow idle = *error ? REFRESH_ERROR : REFRESH_HIDDEN;
    if (code == LV_EVENT_PRESSED) {
        started_at_top = pull >= 0 && !ui_browser_refreshing(recording);
        gesture = idle;
    } else if (code == LV_EVENT_SCROLL && started_at_top && scrolling && platform_pressed()) {
        RefreshRow next = pull >= BROWSER_PULL_DISTANCE ? REFRESH_READY
                          : pull >= 4                   ? REFRESH_PULL
                                                        : idle;
        if (next != gesture) {
            browser_refresh_layout(list, row, next, error);
            gesture = next;
        }
    } else if (code == LV_EVENT_RELEASED || code == LV_EVENT_PRESS_LOST) {
        if (!started_at_top)
            return;
        bool refresh = code == LV_EVENT_RELEASED && scrolling && pull >= BROWSER_PULL_DISTANCE &&
                       !ui_browser_refreshing(recording);
        started_at_top = false;
        if (refresh)
            ui_refresh_browser(recording, true);
        RefreshRow next = ui_browser_pull_pending() ? REFRESH_LOADING : idle;
        if (next != gesture)
            browser_refresh_layout(list, row, next, error);
    } else if (code == LV_EVENT_SCROLL_END) {
        files_window_report(list);
    }
    if (code == LV_EVENT_SCROLL || code == LV_EVENT_SCROLL_END) {
        browser_window_refresh();
        files_window_report(list);
    }
}

static void browser_modified(lv_obj_t *parent, const cJSON *item, int x, int y, int width) {
    time_t stamp = (time_t)jnum(item, "modified", 0);
    struct tm tm;
    char modified[80];
    if (stamp && localtime_r(&stamp, &tm)) {
        strftime(modified, sizeof(modified), "%d %b %Y · %H:%M", &tm);
        text(parent, modified, x, y, width, &font_ui_13, true);
    }
}

static char *browser_action(const char *prefix, const char *kind, const char *path) {
    char *payload = request_json(kind, "path", path);
    size_t size = strlen(prefix) + strlen(payload) + 1;
    char *action = malloc(size);
    snprintf(action, size, "%s%s", prefix, payload);
    free(payload);
    return action;
}

static void browser_row_content(lv_obj_t *b, const cJSON *item, const char *thumbnail,
                                bool recording) {
    const char *path = jstr(item, "path", "");
    int width = recording ? 502 : 586;
    lv_obj_clean(b);
    if (*thumbnail && ui_image_fit(b, thumbnail, 12, 9, 96, 60)) {
        lv_obj_t *image = lv_obj_get_child(b, -1);
        lv_obj_t *well = box(b, 12, 9, 96, 60, false);
        lv_obj_clear_flag(well, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_color(well, colour("30343c"), 0);
        lv_obj_set_style_border_width(well, 0, 0);
        lv_obj_move_to_index(well, lv_obj_get_index(image));
    } else {
        icon(b, recording ? "video" : "folder-open", 48, 27, 24, colour("a4aebb"));
    }
    const char *name = strrchr(path, '/');
    lv_obj_t *filename = text(b, name ? name + 1 : path, 120, 14, width - 136, &font_ui_18, false);
    lv_label_set_long_mode(filename, LV_LABEL_LONG_DOT);
    lv_obj_set_height(filename, 26);
    browser_modified(b, item, 120, 44, width - 136);
}

static void browser_row_create(BrowserRow *row, bool recording) {
    row->card = box(browser.list, 0, 0, BROWSER_ROW_WIDTH, BROWSER_ROW_HEIGHT, false);
    lv_obj_clear_flag(row->card, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(row->card, LV_OBJ_FLAG_EVENT_BUBBLE);
    lv_obj_set_style_border_width(row->card, 0, 0);
    if (!recording) {
        row->open = button(row->card, "", 0, 0, 586, BROWSER_ROW_HEIGHT, "", false);
        lv_obj_add_flag(row->open, LV_OBJ_FLAG_EVENT_BUBBLE);
        lv_obj_set_style_bg_opa(row->open, 0, 0);
        lv_obj_set_style_border_width(row->open, 0, 0);
    }
    row->content = lv_obj_create(row->open ? row->open : row->card);
    lv_obj_remove_style_all(row->content);
    lv_obj_set_size(row->content, recording ? 502 : 586, BROWSER_ROW_HEIGHT);
    lv_obj_clear_flag(row->content, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    if (recording)
        row->save = list_action(row->card, "save", 516, 7, "");
    row->remove = list_action(row->card, "trash-2", 600, 7, "");
}

static void browser_row_bind(BrowserRow *row, const cJSON *item) {
    const char *path = jstr(item, "path", "");
    if (row->open) {
        char *action = browser_action("file_open:", "file", path);
        ui_button_action(row->open, action);
        free(action);
    }
    if (row->save) {
        char *action = browser_action("", "export_recording", path);
        ui_button_action(row->save, action);
        free(action);
    }
    char *action =
        browser_action("file_delete:", browser.recording ? "delete_recording" : "file", path);
    ui_button_action(row->remove, action);
    free(action);
}

static void browser_row_update(BrowserRow *row, const cJSON *item, int index) {
    lv_obj_clear_flag(row->card, LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_y(row->card, index * BROWSER_ROW_STRIDE);
    bool changed = !json_equal(row->item, item);
    const cJSON *thumbs =
        J(browser.recording ? "platform.recording_thumbnails" : "platform.file_thumbnails");
    /* Filenames can contain dots, so look them up as object keys, not paths. */
    const cJSON *image = cJSON_GetObjectItemCaseSensitive(thumbs, jstr(item, "path", ""));
    const char *thumbnail = cJSON_IsString(image) ? image->valuestring : "";
    if (!changed && row->thumbnail && !strcmp(row->thumbnail, thumbnail))
        return;
    if (changed) {
        browser_row_bind(row, item);
        cJSON_Delete(row->item);
        row->item = cJSON_Duplicate(item, true);
    }
    free(row->thumbnail);
    row->thumbnail = strdup(thumbnail);
    browser_row_content(row->content, item, thumbnail, browser.recording);
}

static void browser_source_index(const cJSON *source) {
    browser.source = source;
    browser.count = cJSON_GetArraySize(source);
    const cJSON **items =
        realloc(browser.items, (browser.count ? browser.count : 1) * sizeof(*browser.items));
    if (!items)
        exit(EXIT_FAILURE);
    browser.items = items;
    const cJSON *item;
    int index = 0;
    cJSON_ArrayForEach(item, source) browser.items[index++] = item;
}

static void browser_row_hide(BrowserRow *row) {
    if (lv_obj_has_flag(row->card, LV_OBJ_FLAG_HIDDEN))
        return;
    lv_obj_add_flag(row->card, LV_OBJ_FLAG_HIDDEN);
    if (row->open)
        ui_button_action(row->open, "");
    if (row->save)
        ui_button_action(row->save, "");
    ui_button_action(row->remove, "");
    cJSON_Delete(row->item);
    row->item = NULL;
}

static void browser_window_refresh(void) {
    if (!browser.list || strcmp(app.route, browser.recording ? "recordings" : "files"))
        return;
    const cJSON *source = J(browser.recording ? "platform.recordings" : "files");
    if (browser.source != source) {
        /* An equal full snapshot can replace the array without invalidating the
         * view. Index its new nodes; changed listings wait for the normal render. */
        if (app.dirty)
            return;
        browser_source_index(source);
    }
    int first = lv_obj_get_scroll_y(browser.list) / BROWSER_ROW_STRIDE - 1;
    if (first < 0)
        first = 0;
    for (int slot = 0; slot < BROWSER_WINDOW_ROWS; slot++) {
        int index = first + slot;
        BrowserRow *row = &browser.rows[index % BROWSER_WINDOW_ROWS];
        if (index < browser.count)
            browser_row_update(row, browser.items[index], index);
        else
            browser_row_hide(row);
    }
}

static void browser_deleted(lv_event_t *event) {
    if (lv_event_get_target(event) != browser.list)
        return;
    for (unsigned i = 0; i < BROWSER_WINDOW_ROWS; i++) {
        cJSON_Delete(browser.rows[i].item);
        free(browser.rows[i].thumbnail);
    }
    free(browser.items);
    memset(&browser, 0, sizeof(browser));
}

static void browser_window_create(lv_obj_t *list, bool recording) {
    browser.list = list;
    browser.recording = recording;
    browser.reported_first = -1;
    browser_source_index(J(recording ? "platform.recordings" : "files"));
    for (unsigned i = 0; i < BROWSER_WINDOW_ROWS; i++)
        browser_row_create(&browser.rows[i], recording);
    lv_obj_add_event_cb(list, browser_deleted, LV_EVENT_DELETE, NULL);
    browser_window_refresh();
}

static void files_view(bool recording) {
    ui_file_tabs(recording);
    const char *error = S(recording ? "recordings_refresh.error" : "files_refresh.error");
    bool loading = ui_browser_refreshing(recording);
    lv_obj_t *row =
        box(app.content, 0, BROWSER_LIST_TOP, BROWSER_ROW_WIDTH, BROWSER_ROW_HEIGHT, false);
    lv_obj_clear_flag(row, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_border_width(row, 0, 0);
    lv_obj_t *list = scroll_area(BROWSER_LIST_TOP, BROWSER_LIST_BOTTOM);
    browser_refresh_layout(list, row,
                           ui_browser_pull_pending() ? REFRESH_LOADING
                           : *error                  ? REFRESH_ERROR
                                                     : REFRESH_HIDDEN,
                           error);
    lv_obj_add_event_cb(list, browser_scroll_event, LV_EVENT_ALL, row);
    browser_window_create(list, recording);
    int y = browser.count * BROWSER_ROW_STRIDE;
    /* A transparent end marker keeps the complete scroll range without widgets
     * for every file. Row containers stay alive while LVGL owns a drag target. */
    lv_obj_t *extent = box(list, 0, y > 0 ? y - BROWSER_ROW_SPACING - 1 : 0, 1, 1, false);
    lv_obj_clear_flag(extent, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_opa(extent, LV_OPA_TRANSP, 0);
    if (y < BROWSER_LIST_BOTTOM - BROWSER_LIST_TOP) {
        /* LVGL needs overflow to start elastic scrolling on a short or empty list. */
        lv_obj_t *end = box(list, 0, 0, 1, 1, false);
        lv_obj_align(end, LV_ALIGN_BOTTOM_LEFT, 0, 1);
        lv_obj_clear_flag(end, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_opa(end, LV_OPA_TRANSP, 0);
        lv_obj_set_scrollbar_mode(list, LV_SCROLLBAR_MODE_OFF);
    }
    if (!y && !loading && !*error) {
        const char *empty = recording ? "No finalized timelapses" : "No print files";
        text(list, empty, 14, 40, 620, &font_ui_20, true);
    }
}

static void browser_preview(const char *thumbnail, bool reading) {
    lv_obj_t *art = box(app.content, 0, 19, 352, 361, false);
    lv_obj_set_style_bg_color(art, colour("30343c"), 0);
    lv_obj_set_style_border_width(art, 0, 0);
    if (reading || !ui_image_fit(app.content, thumbnail, 12, 31, 328, 337))
        preview_placeholder(app.content, 12, 31, 328, 337, reading);
}

static bool direct_spool_print(void) {
    return !fitted() && presentation_cfs_startup() == CFS_NONE && has("status.box.filament_prompt");
}
static void file_view(void) {
    const char *path = app.preview_waiting ? app.file : S("file");
    if (!*path) {
        center_message("Select a file", "Choose a sliced G-code file.", "Files", "open_files");
        return;
    }
    bool reading = app.preview_waiting || B("file_read.busy");
    browser_preview(S("platform.file_thumbnail"), reading);
    lv_obj_t *details = box(app.content, 368, 19, 306, 361, false);
    lv_obj_set_style_border_width(details, 0, 0);
    if (path != app.file)
        snprintf(app.file, sizeof(app.file), "%s", path);
    char title[1024];
    file_title(title, sizeof(title), path);
    lv_obj_t *name = text(app.content, title, 384, 39, 274, &font_ui_24, false);
    lv_label_set_long_mode(name, LV_LABEL_LONG_DOT);
    lv_obj_set_height(name, 56);
    const char *labels[] = {"Estimated time", "Filament", "Layers"};
    char values[3][80];
    snprintf(values[0], sizeof(values[0]), "%.0f min", N("metadata.estimated_time") / 60);
    snprintf(values[1], sizeof(values[1]), "%.1f g", N("metadata.filament_weight_total"));
    snprintf(values[2], sizeof(values[2]), "%.0f", N("metadata.layer_count"));
    if (reading)
        for (int i = 0; i < 3; i++)
            snprintf(values[i], sizeof(values[i]), "—");
    for (int i = 0; i < 3; i++) {
        text(app.content, labels[i], 384, 125 + i * 50, 160, &font_ui_16, true);
        lv_obj_t *value = text(app.content, values[i], 548, 123 + i * 50, 110, &font_ui_20, false);
        right(value);
        lv_label_set_long_mode(value, LV_LABEL_LONG_DOT);
        lv_obj_set_height(value, 28);
    }
    if (B("calibrate_before_print")) {
        lv_obj_t *toggle =
            button_fixed(app.content, "", 376, 300, 286, 64, "calibrate_before", false);
        lv_obj_set_style_bg_opa(toggle, 0, 0);
        lv_obj_set_style_border_width(toggle, 0, 0);
        lv_obj_t *check = box(toggle, 8, 16, 32, 32, calibrate_before);
        lv_obj_clear_flag(check, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_radius(check, 6, 0);
        if (calibrate_before)
            icon(check, "check", 4, 4, 24, colour("f0f3f7"));
        text(toggle, "Calibrate before printing", 52, 20, 224, &font_ui_17, false);
    }
    button_fixed(app.content, "Back", 0, 402, 352, 64, "back", false);
    button_fixed(app.content, "Start printing", 368, 402, 306, 64,
                 direct_spool_print() ? "start_print" : "review_mapping", true);
}
static void colour_swatch(lv_obj_t *parent, int x, int y, const char *hex, int size) {
    lv_obj_t *swatch = box(parent, x, y, size, size, false);
    lv_obj_clear_flag(swatch, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(swatch, size / 2, 0);
    lv_obj_set_style_bg_color(swatch, colour(hex && *hex ? hex : "343e4b"), 0);
    lv_obj_set_style_border_color(swatch, colour("a4aebb"), 0);
}
static const char *insert_prompt_detail(cJSON *prompt, cJSON *state, const char *fallback,
                                        char *buffer, size_t size) {
    if (!jbool(state, "ready", false)) {
        const char *detail = jstr(state, "detail", jstr(prompt, "detail", ""));
        return *detail ? detail : fallback;
    }
    bool start = jbool(state, "start", false);
    const char *hint = start ? "Press Continue print to start printing."
                             : "Press Continue print to resume printing.";
    // The same Box recovery owns the external insert prompt and is cleared with it.
    cJSON *live = J("status.box.filament_prompt");
    cJSON *recovery = J("status.box.recovery");
    cJSON *target = jget(recovery, "target");
    const char *reason = jstr(recovery, "reason", "");
    if (start || !app.paused || !live || !cJSON_Compare(live, state, true) ||
        !jbool(recovery, "blocked", false) || !cJSON_IsNumber(target) || !*reason)
        return hint;
    cJSON *slot;
    cJSON_ArrayForEach(slot, J("status.box.slots")) {
        cJSON *index = jget(slot, "index");
        if (jbool(slot, "external", false) && cJSON_IsNumber(index) &&
            index->valuedouble == target->valuedouble) {
            snprintf(buffer, size, "%s\n%s", reason, hint);
            return buffer;
        }
    }
    return hint;
}
static void filament_prompt_view(cJSON *prompt, cJSON *state) {
    bool insert = !strcmp(jstr(state, "kind", ""), "insert");
    bool pull = !strcmp(jstr(state, "kind", ""), "pull");
    bool change = !strcmp(jstr(state, "kind", ""), "change");
    bool ready = jbool(state, "ready", false);
    bool busy = jbool(prompt, "busy", false);
    bool service_busy = jbool(prompt, "service_busy", false);
    const char *error = jstr(prompt, "error", "");
    StatusScreen screen = {
        .title =
            ready ? (pull ? "Filament removed" : "Filament detected") : jstr(prompt, "title", ""),
        .detail = *error ? error
                  : ready
                      ? (jbool(state, "start", false) ? "Press Continue print to start printing."
                                                      : "Press Continue print to resume printing.")
                  : insert ? "Insert filament from the spool holder and press Continue print."
                           : jstr(prompt, "detail", ""),
        .primary_label = busy || service_busy ? "Working…" : "Continue print",
        .primary_action = (insert || change || pull || ready) && !busy && !service_busy
                              ? "failed_print_continue"
                              : NULL,
        .secondary_label = "Cancel print",
        .secondary_action = busy ? NULL : "failed_print_cancel",
    };
    char insert_detail[1200];
    if (insert && !*error)
        screen.detail = insert_prompt_detail(prompt, state, screen.detail, insert_detail,
                                             sizeof(insert_detail));
    status_screen_render(&screen);
    const char *hex = pull ? "828b98" : jstr(state, "color", "828b98");
    if (*hex == '#')
        hex++;
    filament_reel(app.content, 102, 214, 62, hex, NULL, "E");
    const char *material = jstr(state, "material", "");
    if (!pull && *material && !*error) {
        colour_swatch(app.content, 435, 303, hex, 26);
        text(app.content, material, 473, 302, 198, &font_ui_20, false);
    }
}
static void source_label(char *buffer, size_t size, const char *slot) {
    if (!slot || !*slot)
        snprintf(buffer, size, "Select filament");
    else if (!strcmp(slot, "E"))
        snprintf(buffer, size, "Spool holder");
    else {
        size_t length = strlen(slot);
        snprintf(buffer, size, "CFS %.*s · %c", length > 1 ? (int)length - 1 : 1,
                 length > 1 ? slot : "1", slot[length - 1]);
    }
}
/* Same material rule as backend/model.py: case/ASCII whitespace only. */
static bool material_matches(const char *required, const char *actual) {
    for (;;) {
        while (*required && strchr(" \t\r\n\f\v", *required))
            required++;
        while (*actual && strchr(" \t\r\n\f\v", *actual))
            actual++;
        if (!*required)
            return !*actual;
        if (toupper((unsigned char)*required++) != toupper((unsigned char)*actual))
            return false;
        if (*actual)
            actual++;
    }
}
static bool compatible_material(cJSON *filament, cJSON *record) {
    if (manual_slot(record))
        return true;
    const char *required = jstr(filament, "type", "");
    const char *p = required;
    while (*p && strchr(" \t\r\n\f\v", *p))
        p++;
    return !*p || material_matches(required, jstr(record, "type", ""));
}
static cJSON *mapping_filament(void) {
    cJSON *filament;
    cJSON_ArrayForEach(filament, J("metadata.filaments")) {
        char key[20];
        snprintf(key, sizeof(key), "%d", (int)jnum(filament, "tool", 0));
        if (!strcmp(key, app.mapping_tool))
            return filament;
    }
    return NULL;
}
static bool mapping_ready(void) {
    cJSON *filament;
    cJSON_ArrayForEach(filament, J("metadata.filaments")) {
        char key[20];
        snprintf(key, sizeof(key), "%d", (int)jnum(filament, "tool", 0));
        const char *target = jstr(app.mapping, key, "");
        if (!known_slot(slot_record(target)) ||
            !compatible_material(filament, slot_record(target)) ||
            (!has("status.box.filament_prompt") && !strcmp(target, "E") &&
             cJSON_GetArraySize(J("metadata.filaments")) > 1))
            return false;
    }
    return cJSON_GetArraySize(J("metadata.filaments")) > 0 ||
           known_slot(slot_record(jstr(app.mapping, "0", "")));
}
static void mapping_view(void) {
    if (ui_unavailable("Filament selection", "starting another print"))
        return;
    lv_obj_t *list = scroll_area(19, 379);
    cJSON *filament;
    int y = 0;
    int count = cJSON_GetArraySize(J("metadata.filaments"));
    if (count > 3)
        lv_obj_set_scrollbar_mode(list, LV_SCROLLBAR_MODE_ON);
    for (int i = 0; i < (count ? count : 1); i++) {
        filament = cJSON_GetArrayItem(J("metadata.filaments"), i);
        int tool = (int)jnum(filament, "tool", 0);
        char key[20], caption[64], action[64];
        snprintf(key, sizeof(key), "%d", tool);
        snprintf(caption, sizeof(caption), "File filament %d", tool + 1);
        snprintf(action, sizeof(action), "mapping_pick:%d", tool);
        const char *target = jstr(app.mapping, key, "");
        cJSON *record = slot_record(target);
        bool known = known_slot(record);
        bool mismatch = known && !compatible_material(filament, record);
        lv_obj_t *card = box(list, 0, y, 674, 112, false);
        lv_obj_clear_flag(card, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(card, 0, 0);
        lv_obj_set_style_border_width(card, 0, 0);
        lv_obj_t *required = box(card, 0, 6, 286, 96, false);
        lv_obj_clear_flag(required, LV_OBJ_FLAG_CLICKABLE);
        text(required, caption, 16, 6, 258, &font_ui_16, true);
        colour_swatch(required, 16, 42, jstr(filament, "colour", jstr(filament, "color", "828b98")),
                      32);
        lv_obj_t *required_type = text(required, jstr(filament, "type", "Not specified"), 60, 44,
                                       214, &font_ui_20, false);
        lv_label_set_long_mode(required_type, LV_LABEL_LONG_DOT);
        lv_obj_set_height(required_type, 26);
        icon(card, "arrow-right", 300, 52, 24, colour("a4aebb"));
        lv_obj_t *pick = button_fixed(card, "", 348, 6, 320, 96, action, false);
        if (known) {
            char source[80];
            source_label(source, sizeof(source), target);
            colour_swatch(pick, 16, 42, jstr(record, "color", "828b98"), 32);
            lv_obj_t *selected_type = text(pick, jstr(record, "type", "Unknown material"), 60, 44,
                                           208, &font_ui_20, false);
            lv_label_set_long_mode(selected_type, LV_LABEL_LONG_DOT);
            lv_obj_set_height(selected_type, 26);
            text(pick, source, 16, 6, 252, &font_ui_16, true);
            if (mismatch) {
                lv_obj_set_style_border_color(pick, colour("e35d6a"), 0);
                lv_obj_t *warning =
                    text(pick, "Material mismatch", 60, 74, 230, &font_ui_12, false);
                lv_obj_set_style_text_color(warning, colour("e35d6a"), 0);
            }
        } else {
            text(pick, "Printer filament", 16, 6, 252, &font_ui_16, true);
            colour_swatch(pick, 16, 42, "343e4b", 32);
            text(pick, "Select filament", 60, 44, 208, &font_ui_20, true);
        }
        if (filament_slot_busy(target))
            filament_spinner(pick, 282, 46, 24);
        else
            icon(pick, "chevron-down", 284, 48, 20, colour("a4aebb"));
        y += 120;
    }
    if (!y)
        text(list, "No filament requirements found in this file.", 14, 40, 620, &font_ui_20, true);
    button_fixed(app.content, "Back", 0, 402, 286, 64, "back", false);
    button_fixed(app.content, "Start print", 348, 402, 320, 64,
                 mapping_ready() ? "start_print" : NULL, true);
}
static void mapping_pick(void) {
    cJSON *filament = mapping_filament();
    lv_obj_t *list = scroll_area(88, 368);
    int y = 0;
    cJSON *record;
    cJSON_ArrayForEach(record, J("slots")) {
        if (!known_slot(record))
            continue;
        const char *slot = jstr(record, "slot", "");
        if (!has("status.box.filament_prompt") && !strcmp(slot, "E") &&
            cJSON_GetArraySize(J("metadata.filaments")) > 1)
            continue;
        char action[64], source[80];
        snprintf(action, sizeof(action), "mapping_set:%s", slot);
        source_label(source, sizeof(source), slot);
        bool compatible = compatible_material(filament, record);
        bool selected = compatible && !strcmp(jstr(app.mapping, app.mapping_tool, ""), slot);
        lv_obj_t *item = button_fixed(list, "", 0, y, 673, 88, action, selected);
        colour_swatch(item, 16, 24, jstr(record, "color", "828b98"), 40);
        text(item, jstr(record, "type", "Unknown material"), 76, 17, 450, &font_ui_20, false);
        if (filament_slot_busy(slot)) {
            size_t length = strlen(source);
            snprintf(source + length, sizeof(source) - length, " · %s", filament_activity_label());
            filament_spinner(item, 622, 28, 28);
        }
        text(item, source, 76, 54, 450, &font_ui_14, true);
        if (!compatible) {
            lv_obj_add_state(item, LV_STATE_DISABLED);
            lv_obj_set_style_opa(item, 160, 0);
        }
        if (selected && !filament_slot_busy(slot))
            icon(item, "check", 624, 29, 28, app.accent);
        y += 96;
    }
    if (y > 280)
        lv_obj_set_scrollbar_mode(list, LV_SCROLLBAR_MODE_ON);
    if (!y)
        text(list, "No available filaments with known material and color.", 18, 50, 620,
             &font_ui_20, true);
}

static lv_obj_t *setting_submenu(int y, const char *label, const char *action,
                                 const char *status_icon, const char *value) {
    SettingsItem item = {.kind = SETTINGS_ITEM_SUBMENU,
                         .label = label,
                         .value = value,
                         .action = action,
                         .status_icon = status_icon};
    return settings_item(app.content, y, &item);
}

static lv_obj_t *setting_toggle(int y, const char *label, bool enabled, const char *action) {
    SettingsItem item = {
        .kind = SETTINGS_ITEM_TOGGLE, .label = label, .enabled = enabled, .action = action};
    return settings_item(app.content, y, &item);
}

static void setting_value(int y, const char *label, const char *value) {
    SettingsItem item = {.kind = SETTINGS_ITEM_VALUE, .label = label, .value = value};
    settings_item(app.content, y, &item);
}

static void setting_action(int y, const char *label, const char *action) {
    SettingsItem item = {.kind = SETTINGS_ITEM_ACTION, .label = label, .action = action};
    settings_item(app.content, y, &item);
}

static void settings_view(void) {
    ui_tabs(true, "settings");
    setting_submenu(100, "Display & appearance", "route:display", NULL, NULL);
    setting_submenu(100 + SETTINGS_ROW_PITCH, "Light & idle timers", "route:timers", NULL, NULL);
}
static void choices(int y, const char *title, const char *key, const int *values,
                    const char **labels, int count, int current) {
    SettingsChoice options[count];
    char *actions[count];
    for (int i = 0; i < count; i++) {
        cJSON *r = request("preference");
        cJSON_AddStringToObject(r, "key", key);
        if (values)
            cJSON_AddNumberToObject(r, "value", values[i]);
        else
            cJSON_AddStringToObject(r, "value", labels[i]);
        actions[i] = encode(r);
        options[i] = (SettingsChoice){.label = values ? labels[i] : NULL,
                                      .color = values ? lv_color_black() : colour(labels[i]),
                                      .action = actions[i],
                                      .selected = values ? values[i] == current
                                                         : !strcmp(S("prefs.accent"), labels[i])};
    }
    settings_choices(app.content, y, title, options, count);
    for (int i = 0; i < count; i++)
        free(actions[i]);
}
static void display_view(void) {
    int brightness[] = {25, 50, 75, 100};
    const char *bl[] = {"25%", "50%", "75%", "100%"};
    choices(78, "Brightness", "brightness", brightness, bl, 4,
            (int)jnum(app.data, "prefs.brightness", 100));
    const char *colors[] = {"#3d8bfd", "#d9434a", "#f39c12", "#27ae60", "#8e44ad", "#d9dfe8"};
    choices(198, "Highlights", "accent", NULL, colors, 6, 0);
}
static void timers_view(void) {
    int idle[] = {900, 1800, 3600, 86400};
    int sleep[] = {120, 300, 600, 0};
    const char *sl[] = {"2 min", "5 min", "10 min", "Never"};
    const char *il[] = {"15 min", "30 min", "1 hour", "24 hours"};
    choices(78, "Screen off", "sleep_after", sleep, sl, 4,
            (int)jnum(app.data, "prefs.sleep_after", 600));
    choices(198, "Idle shutdown", "idle", idle, il, 4, (int)jnum(app.data, "prefs.idle", 1800));
}

static void hardware_preview_view(int top) {
    const char *names[] = {"cartographer", "dxc2", "micro_swiss"};
    const char *labels[] = {"Cartographer", "DXC2 extruder", "Microswiss FlowTech Hotend"};
    lv_obj_t *list = scroll_area(top, hardware_preview_dirty() ? 391 : 470);
    int y = 0;
    for (size_t i = 0; i < 3; i++) {
        bool enabled = hardware_preview_enabled(names[i]);
        bool pending = hardware_preview_pending(names[i]);
        char action[80];
        snprintf(action, sizeof(action), "hardware_preview:%s", names[i]);
        SettingsItem item = {.kind = i == 0 ? SETTINGS_ITEM_SUBMENU : SETTINGS_ITEM_TOGGLE,
                             .label = labels[i],
                             .pending = pending,
                             .enabled = enabled,
                             .value = i == 0 ? (enabled ? "On" : "Off") : NULL,
                             .action = i == 0 ? "route:cartographer" : action};
        settings_item(list, y, &item);
        y += SETTINGS_ROW_PITCH;
    }
    if (hardware_preview_dirty())
        footer("Cancel", "hardware_preview:cancel", "Apply", "hardware_preview:apply");
}

static void hardware_view(void) {
    ui_tabs(true, "hardware");
    int top = 90;
    if (fitted()) {
        setting_submenu(top, "CFS preferences", "route:refill", NULL, NULL);
        top += SETTINGS_ROW_PITCH;
    }
    if (hardware_preview_mode()) {
        hardware_preview_view(top);
        return;
    }
    int y = top;
    if (B("cartographer.available")) {
        bool enabled = B("cartographer.enabled");
        setting_submenu(y, "Cartographer", "route:cartographer", NULL, enabled ? "On" : "Off");
        y += SETTINGS_ROW_PITCH;
    }
    if (B("dxc2.available")) {
        setting_toggle(y, "DXC2 extruder", B("dxc2.enabled"), "dxc2_toggle");
        y += SETTINGS_ROW_PITCH;
    }
    if (B("micro_swiss.available")) {
        setting_toggle(y, "Microswiss FlowTech Hotend", B("micro_swiss.enabled"),
                       "micro_swiss_toggle");
        y += SETTINGS_ROW_PITCH;
    }
    const char *error = hardware_switch_error();
    if (*error)
        text(app.content, error, 16, y, 642, &font_ui_17, true);
    if (y == top)
        text(app.content, "No supported hardware options are available.", 16, y, 642, &font_ui_20,
             true);
}
static void cfs_preference_switch(int y, const char *key, const char *label, bool enabled) {
    cJSON *r = request("preference");
    cJSON_AddStringToObject(r, "key", key);
    cJSON_AddBoolToObject(r, "value", !enabled);
    char *action = encode(r);
    setting_toggle(y, label, enabled, action);
    free(action);
}

static void refill_view(void) {
    if (!fitted()) {
        center_message("No CFS installed", "CFS preferences require a connected CFS.", NULL, NULL);
        return;
    }
    int y = 90;
    const char *keys[] = {"cfs_auto_refill", "cfs_insertion_read", "cfs_startup_read"};
    const char *labels[] = {"Auto refill", "Read RFID on insertion", "Read RFID at startup"};
    for (size_t i = 0; i < sizeof(keys) / sizeof(keys[0]); i++) {
        char path[64];
        snprintf(path, sizeof(path), "prefs.%s", keys[i]);
        if (cJSON_IsBool(J(path))) {
            cfs_preference_switch(y, keys[i], labels[i], B(path));
            y += SETTINGS_ROW_PITCH;
        }
    }
    setting_submenu(y, "Auto refill sequence", "route:refill_sequence", NULL, NULL);
}
static int refill_token_width(const char *label, const lv_font_t *font, int max_width) {
    int width = lv_txt_get_width(label, strlen(label), font, 0, LV_TEXT_FLAG_NONE);
    return LV_MIN(LV_MAX(1, width + 1), max_width);
}
static int refill_group(lv_obj_t *list, int y, const cJSON *group) {
    enum {
        CARD_WIDTH = 666,
        CARD_INSET = 16,
        SWATCH_SIZE = 28,
        MATERIAL_GAP = 12,
        GROUP_GAP = 24,
        MATERIAL_X = CARD_INSET + SWATCH_SIZE + MATERIAL_GAP,
        SEQUENCE_WIDTH = 410,
        SLOTS_PER_LINE = 4,
        ARROW_SIZE = 16,
        ARROW_GAP = 8
    };
    const lv_font_t *font = &font_ui_20; // Native settings row typography.
    const cJSON *slot, *record = NULL;
    int count = 0;
    cJSON_ArrayForEach(slot, group) {
        if (!cJSON_IsString(slot))
            continue;
        // The first slot may have run out; the final replacement still
        // describes the material owned by this sequence.
        record = slot_record(slot->valuestring);
        count++;
    }
    if (!count)
        return 0;
    // Measure the widest sequence line, then anchor the group to the card's
    // right inset. All lines start together, including the shorter last line.
    int max_label_width = SEQUENCE_WIDTH / SLOTS_PER_LINE - ARROW_SIZE - 2 * ARROW_GAP;
    int index = 0, row_width = 0, sequence_width = 0;
    cJSON_ArrayForEach(slot, group) {
        if (!cJSON_IsString(slot))
            continue;
        const char *id = slot->valuestring;
        const char *label = strlen(id) == 1 ? slot_label(id) : id;
        row_width += refill_token_width(label, font, max_label_width);
        if (++index < count)
            row_width += ARROW_SIZE + 2 * ARROW_GAP;
        if (index % SLOTS_PER_LINE == 0 || index == count) {
            sequence_width = LV_MAX(sequence_width, row_width);
            row_width = 0;
        }
    }
    int sequence_x = CARD_WIDTH - CARD_INSET - sequence_width;
    int material_width = sequence_x - MATERIAL_X - GROUP_GAP;
    int line_height = lv_font_get_line_height(font);
    int pitch = line_height + 4;
    int lines = (count + SLOTS_PER_LINE - 1) / SLOTS_PER_LINE;
    int text_height = lines * pitch - 4;
    int height = LV_MAX(94, text_height + 36);
    lv_obj_t *card = box(list, 0, y, CARD_WIDTH, height, false);
    colour_swatch(card, CARD_INSET, (height - SWATCH_SIZE) / 2, jstr(record, "color", "828b98"),
                  SWATCH_SIZE);
    const char *material_name = jstr(record, "type", "Unknown");
    lv_point_t material_size;
    lv_txt_get_size(&material_size, material_name, font, 0, 0, material_width, LV_TEXT_FLAG_NONE);
    lv_obj_t *material = text(card, material_name, 0, 0, material_width, font, false);
    lv_label_set_long_mode(material, LV_LABEL_LONG_DOT);
    lv_obj_set_height(material, LV_MIN(material_size.y, (height - 24) / line_height * line_height));
    lv_obj_align(material, LV_ALIGN_LEFT_MID, MATERIAL_X, 0);

    // Keep the four-slot lines and their continuation arrows, using the same
    // centered native arrow artwork as other filament controls instead of a
    // baseline-dependent text glyph. Each slot retains its own text label.
    index = 0;
    int x = sequence_x;
    int top = (height - text_height) / 2;
    cJSON_ArrayForEach(slot, group) {
        if (!cJSON_IsString(slot))
            continue;
        const char *id = slot->valuestring;
        const char *label = strlen(id) == 1 ? slot_label(id) : id;
        int label_width = refill_token_width(label, font, max_label_width);
        int line_y = top + index / SLOTS_PER_LINE * pitch;
        lv_obj_t *token = text(card, label, x, line_y, label_width, font, false);
        lv_obj_set_height(token, line_height);
        lv_label_set_long_mode(token, LV_LABEL_LONG_DOT);
        x += label_width;
        if (++index < count) {
            icon(card, "arrow-right", x + ARROW_GAP, line_y + (line_height - ARROW_SIZE) / 2,
                 ARROW_SIZE, colour("a4aebb"));
            x += ARROW_SIZE + 2 * ARROW_GAP;
        }
        if (index % SLOTS_PER_LINE == 0)
            x = sequence_x;
    }
    return height + SETTINGS_CARD_GAP;
}
static void refill_sequence(void) {
    lv_obj_t *list = scroll_area(88, 462);
    cJSON *group;
    int y = 0;
    cJSON_ArrayForEach(group, J("refill")) {
        y += refill_group(list, y, group);
    }
    if (!y) {
        centered(text(list, "No matching spools", 35, 108, 604, &font_ui_30, false));
        centered(text(list,
                      "For automatic refill, load at least two spools\n"
                      "with the same material and colour.",
                      35, 165, 604, &font_ui_24, true));
    }
}
static const char *ethernet_summary(void) {
    const cJSON *link = J("platform.interfaces.ethernet.link");
    if (!cJSON_IsBool(link))
        return "Status unavailable";
    if (!cJSON_IsTrue(link))
        return "Cable disconnected";
    const char *address = S("platform.interfaces.ethernet.address");
    return *address ? address : "Waiting for IP address";
}
static void network_view(void) {
    ui_tabs(true, "network");
    setting_submenu(100, "Ethernet", "route:ethernet",
                    B("platform.interfaces.ethernet.link") ? "network" : NULL, NULL);
    setting_submenu(100 + SETTINGS_ROW_PITCH, "Wi-Fi", "route:wifi",
                    !strcmp(S("wifi.wpa_state"), "COMPLETED") ? "wifi" : NULL, NULL);
}
static void ethernet_view(void) {
    const cJSON *link = J("platform.interfaces.ethernet.link");
    const char *address = S("platform.interfaces.ethernet.address");
    const char *connection = cJSON_IsTrue(link) && *address ? "Connected" : ethernet_summary();
    setting_value(90, "Connection", connection);
    if (cJSON_IsTrue(link)) {
        setting_value(90 + SETTINGS_ROW_PITCH, "IP address", *address ? address : "Not assigned");
        setting_value(90 + 2 * SETTINGS_ROW_PITCH, "Address assignment", "Automatic (DHCP)");
    }
}
static cJSON *active_operation(const char *action) {
    cJSON *op;
    cJSON_ArrayForEach(op, J("operations")) if (!strcmp(jstr(op, "action", ""), action)) return op;
    op = J("operation");
    return !strcmp(jstr(op, "action", ""), action) ? op : NULL;
}
static void page_progress(const char *title, const char *detail) {
    lv_obj_t *group = box(app.content, 0, 0, 674, 1, false);
    lv_obj_clear_flag(group, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(group, 0, 0);
    lv_obj_set_style_border_width(group, 0, 0);
    lv_obj_set_height(group, LV_SIZE_CONTENT);
    lv_obj_set_flex_flow(group, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(group, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_row(group, 20, 0);
    lv_obj_t *spinner = lv_spinner_create(group, 1000, 60);
    lv_obj_set_size(spinner, 56, 56);
    lv_obj_set_style_arc_width(spinner, 4, LV_PART_MAIN);
    lv_obj_set_style_arc_width(spinner, 4, LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(spinner, colour("343e4b"), LV_PART_MAIN);
    lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
    lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    centered(text(group, title, 0, 0, 640, &font_ui_24, false));
    if (detail && *detail)
        centered(text(group, detail, 0, 0, 640, &font_ui_18, true));
    lv_obj_update_layout(group);
    lv_obj_align(group, LV_ALIGN_CENTER, 0, 20);
}
static void wifi_view(void) {
    cJSON *join = active_operation("wifi_join");
    if (app.wifi_joining || join ||
        (B("wifi.busy") && !strncmp(S("wifi.message"), "Connecting", 10))) {
        char detail[180];
        const char *ssid = *app.wifi_ssid ? app.wifi_ssid : jstr(join, "ssid", "selected network");
        snprintf(detail, sizeof(detail), "Connecting to %s", ssid);
        page_progress("Connecting to Wi-Fi", detail);
        return;
    }
    setting_value(90, "Network", *S("wifi.ssid") ? S("wifi.ssid") : "Not connected");
    setting_value(90 + SETTINGS_ROW_PITCH, "IP address", S("wifi.ip_address"));
    setting_value(90 + 2 * SETTINGS_ROW_PITCH, "Signal", S("wifi.rssi"));
    footer(NULL, NULL, "Connect to Wi-Fi", "scan_wifi");
}
static void wifi_networks(void) {
    if (active_operation("wifi_scan") ||
        (B("wifi.busy") && !strncmp(S("wifi.message"), "Scanning", 8))) {
        page_progress("Scanning available networks", "Please wait…");
        return;
    }
    lv_obj_t *list = scroll_area(88, 388);
    cJSON *net;
    int y = 0;
    cJSON_ArrayForEach(net, J("wifi.networks")) {
        cJSON *ssid = cJSON_GetArrayItem(net, 0), *signal = cJSON_GetArrayItem(net, 1),
              *secure = cJSON_GetArrayItem(net, 2);
        if (!cJSON_IsString(ssid))
            continue;
        cJSON *r = cJSON_CreateObject();
        cJSON_AddStringToObject(r, "ssid", ssid->valuestring);
        cJSON_AddBoolToObject(r, "secured", cJSON_IsTrue(secure));
        char *json = encode(r);
        char *action = malloc(strlen(json) + 20);
        sprintf(action, "wifi_select:%s", json);
        double rssi = cJSON_IsNumber(signal) ? signal->valuedouble : -100;
        int level = rssi >= -50 ? 4 : rssi >= -60 ? 3 : rssi >= -70 ? 2 : rssi >= -80 ? 1 : 0;
        wifi_network_row(list, y, ssid->valuestring, action, level);
        free(action);
        free(json);
        y += SETTINGS_ROW_PITCH;
    }
    if (!y)
        text(list, B("wifi.busy") ? "Scanning available networks…" : "No networks found", 20, 60,
             620, &font_ui_20, true);
    footer(NULL, NULL, "Scan again", "scan_wifi");
}
static void storage_view(void) {
    ui_tabs(true, "storage");
    if (ui_unavailable("Storage changes", "changing or formatting storage"))
        return;
    setting_value(100, "Printer storage", S("platform.free"));
    if (B("platform.usb.mounted"))
        setting_submenu(100 + SETTINGS_ROW_PITCH, "USB drive", "route:usb", NULL, NULL);
    else
        setting_value(100 + SETTINGS_ROW_PITCH, "USB drive",
                      has("platform.usb") ? "Ejected" : "Not connected");
}
static void usb_view(void) {
    if (ui_unavailable("USB storage changes", "ejecting or formatting USB"))
        return;
    if (!has("platform.usb") || cJSON_IsNull(J("platform.usb"))) {
        center_message("USB drive not connected", "Connect a USB drive.", NULL, NULL);
        return;
    }
    if (!B("platform.usb.mounted")) {
        center_message(B("platform.usb.ejected") ? "USB drive ejected" : "USB drive not mounted",
                       B("platform.usb.ejected")
                           ? "You can remove the USB drive."
                           : "Connect a mounted USB drive to use storage actions.",
                       NULL, NULL);
        return;
    }
    setting_value(90, "Drive", S("platform.usb.model"));
    setting_value(90 + SETTINGS_ROW_PITCH, "Available space", S("platform.usb_free"));
    footer("Eject USB", "{\"action\":\"usb_eject\"}", "Format USB…", "usb_format");
}
static const char *const software_title = "Features";

static char software_notified[129], software_release[129], firmware_result_acknowledged[129];
static unsigned software_request;
static bool reviewing_package;

static bool software_idle(void) {
    /* The common settings policy owns job activity. Full firmware updates
     * additionally require a live, initialized printer and no wizard/worker. */
    return !*ui_control_reason("update_install") && presentation_printer_ready() &&
           !presentation_motors_pending() && !B("bed_screws.active") &&
           !cJSON_GetArraySize(J("operations"));
}

static void timelapse_view(void) {
    bool recording = B("platform.timelapse.enabled");
    setting_toggle(100, "Time-lapse", recording, "toggle_timelapse");
    if (!recording || !cJSON_IsBool(J("platform.timelapse.add_opening")))
        return;
    SettingsItem opening = {.kind = SETTINGS_ITEM_TOGGLE,
                            .label = "K2 Unlocked opening",
                            .enabled = B("platform.timelapse.add_opening"),
                            .action = "toggle_opening",
                            .help_action = "opening_help"};
    settings_item(app.content, 100 + SETTINGS_ROW_PITCH, &opening);
}

static void print_watch_view(void) {
    lv_obj_t *list = scroll_area(90, 470);
    int y = 0;
    bool debris_ready =
        B("software_controls.bed_debris.available") && !B("software_controls.bed_debris.pending");
    SettingsItem foreign_object = {.kind = SETTINGS_ITEM_TOGGLE,
                                   .label = "Foreign object detection (Beta)",
                                   .enabled = B("software_controls.bed_debris.enabled"),
                                   .action = debris_ready ? "bed_debris_toggle" : NULL,
                                   .help_action = "foreign_object_help"};
    settings_item(list, y, &foreign_object);
    y += SETTINGS_ROW_PITCH;
    bool failed_ready = B("software_controls.failed_print.available") &&
                        !B("software_controls.failed_print.pending");
    SettingsItem failed_print = {.kind = SETTINGS_ITEM_TOGGLE,
                                 .label = "Failed print detection (Alpha)",
                                 .enabled = B("software_controls.failed_print.enabled"),
                                 .action = failed_ready ? "failed_print_toggle" : NULL,
                                 .help_action = "failed_print_help"};
    settings_item(list, y, &failed_print);
    y += SETTINGS_ROW_PITCH;
    bool extrusion_ready = B("software_controls.no_extrusion.available") &&
                           !B("software_controls.no_extrusion.pending");
    SettingsItem no_extrusion = {.kind = SETTINGS_ITEM_TOGGLE,
                                 .label = "Extrusion failure detection",
                                 .enabled = B("software_controls.no_extrusion.enabled"),
                                 .action = extrusion_ready ? "no_extrusion_toggle" : NULL,
                                 .help_action = "no_extrusion_help"};
    settings_item(list, y, &no_extrusion);
    y += SETTINGS_ROW_PITCH;
    const char *error = S("software_controls.bed_debris.error");
    if (!*error)
        error = S("software_controls.failed_print.error");
    if (!*error)
        error = S("software_controls.no_extrusion.error");
    if (*error)
        text(list, error, 16, y, 642, &font_ui_16, true);
}

static void software_view(void) {
    ui_tabs(true, "software");
    lv_obj_t *list = scroll_area(90, 470);
    const int webui_y = 0;
    const char *bridge_status = B("software_controls.bridge.pending")      ? "Applying…"
                                : !B("software_controls.bridge.available") ? "Unavailable"
                                : B("software_controls.bridge.running")    ? "On"
                                : B("software_controls.bridge.enabled")    ? "Stopped"
                                                                           : "Off";
    const char *selected = S("software_controls.webui.id");
    bool webui_ready =
        B("software_controls.webui.available") && !B("software_controls.webui.pending");
    SettingsItem webui = {.kind = SETTINGS_ITEM_SELECTOR,
                          .label = "WebUI",
                          .value = !strcmp(selected, "mainsail") ? "Mainsail"
                                   : !strcmp(selected, "fluidd") ? "Fluidd"
                                                                 : NULL,
                          .help_action = "webui_help",
                          .choices = {"Fluidd", "Mainsail"},
                          .choice_actions = {webui_ready ? "webui_select:fluidd" : NULL,
                                             webui_ready ? "webui_select:mainsail" : NULL}};
    settings_item(list, webui_y, &webui);
    int y = webui_y + SETTINGS_ROW_PITCH;
    if (has("platform.timelapse")) {
        SettingsItem timelapse = {.kind = SETTINGS_ITEM_SUBMENU,
                                  .label = "Time-lapse",
                                  .value = B("platform.timelapse.enabled") ? "On" : "Off",
                                  .action = "route:timelapse"};
        settings_item(list, y, &timelapse);
        y += SETTINGS_ROW_PITCH;
    }
    SettingsItem print_watch = {
        .kind = SETTINGS_ITEM_SUBMENU, .label = "Print Watch", .action = "route:print_watch"};
    settings_item(list, y, &print_watch);
    int ssh_y = y + SETTINGS_ROW_PITCH;
    bool ssh_ready = B("software_controls.ssh.available") && !B("software_controls.ssh.pending");
    bool ssh_running = B("software_controls.ssh.running");
    SettingsItem ssh = {.kind = SETTINGS_ITEM_TOGGLE,
                        .label = "SSH",
                        .enabled = ssh_running,
                        .action = ssh_ready ? "ssh_toggle" : NULL,
                        .help_action = "ssh_help"};
    settings_item(list, ssh_y, &ssh);
    int bridge_y = ssh_y + SETTINGS_ROW_PITCH;
    SettingsItem bridge = {.kind = SETTINGS_ITEM_SUBMENU,
                           .label = "Creality Bridge",
                           .value = bridge_status,
                           .action = "route:creality_bridge"};
    settings_item(list, bridge_y, &bridge);
    const char *error = S("software_controls.ssh.error");
    if (!*error)
        error = S("software_controls.webui.error");
    if (!*error)
        error = S("software_controls.bridge.error");
    if (*error)
        text(list, error, 16, bridge_y + SETTINGS_ROW_HEIGHT, 642, &font_ui_16, true);
}

static bool bridge_busy(void) {
    return B("software_controls.bridge.pending") ||
           B("software_controls.bridge.registration.pending");
}

static bool bridge_running(void) {
    return B("software_controls.bridge.available") && B("software_controls.bridge.enabled") &&
           B("software_controls.bridge.running");
}

static bool bridge_switches(void) {
    return cJSON_IsBool(J("software_controls.bridge.print_enabled")) &&
           cJSON_IsBool(J("software_controls.bridge.cloud_enabled"));
}

static void bridge_controls(void) {
    const bool known = cJSON_IsBool(J("software_controls.bridge.registration.registered"));
    const bool registered = B("software_controls.bridge.registration.registered");
    const bool busy = bridge_busy();
    SettingsItem print = {.kind = SETTINGS_ITEM_TOGGLE,
                          .label = "Creality Print",
                          .enabled = B("software_controls.bridge.print_enabled"),
                          .action = busy ? NULL : "bridge_print_toggle",
                          .help_action = "bridge_print_help"};
    SettingsItem cloud = {.kind = SETTINGS_ITEM_TOGGLE,
                          .label = "Creality Cloud",
                          .enabled = registered && B("software_controls.bridge.cloud_enabled"),
                          .action = !known || busy ? NULL : "bridge_cloud_toggle",
                          .help_action = "bridge_registration_help"};
    settings_item(app.content, 90 + SETTINGS_ROW_PITCH, &print);
    settings_item(app.content, 90 + 2 * SETTINGS_ROW_PITCH, &cloud);
    const char *label =
        registered ? "Delete Creality Cloud registration" : "Register with Creality Cloud";
    if (!known)
        label = "Registration unavailable";
    else if (B("software_controls.bridge.registration.pending"))
        label = registered ? "Deleting registration…" : "Registering…";
    const char *action = registered ? "bridge_delete" : "bridge_register";
    lv_obj_t *button = button_fixed(app.content, label, 0, 90 + 3 * SETTINGS_ROW_PITCH, 674, 68,
                                    known && !busy ? action : NULL, !registered && known);
    if (!known || busy)
        lv_obj_set_style_opa(button, LV_OPA_80, 0);
}

static void creality_bridge_view(void) {
    bool available = B("software_controls.bridge.available");
    bool running = bridge_running();
    bool show_controls = running && bridge_switches();
    SettingsItem bridge = {.kind = SETTINGS_ITEM_TOGGLE,
                           .label = "Creality Bridge",
                           .enabled = B("software_controls.bridge.enabled"),
                           .action = available && !bridge_busy() ? "bridge_toggle" : NULL,
                           .help_action = "bridge_help"};
    settings_item(app.content, 90, &bridge);
    if (show_controls)
        bridge_controls();
    const char *message = S("software_controls.bridge.error");
    if (!*message && B("software_controls.bridge.pending") &&
        !B("software_controls.bridge.registration.pending"))
        message = "Applying Bridge setting…";
    if (!*message && available && B("software_controls.bridge.enabled") && !running)
        message = "Creality Bridge could not start. Turn it off and try again.";
    if (!*message && show_controls && !bridge_busy())
        message = S("software_controls.bridge.registration.error");
    if (*message)
        text(app.content, message, 16, show_controls ? 448 : 90 + SETTINGS_ROW_PITCH, 642,
             &font_ui_16, true);
}

static void update_progress(lv_obj_t *list, int y) {
    char percent[16] = "";
    if (cJSON_IsNumber(J("software.percent")))
        snprintf(percent, sizeof(percent), "%.0f%%", N("software.percent"));
    row(list, y, S("software.stage"), percent, S("software.message"), NULL);
}

static bool updates_ready(void) {
    return B("software.connected") && !B("software_pending") && !B("boot_firmware.pending") &&
           !*S("software.stage");
}

static const char *firmware_channel_label(const char *channel) {
    if (!strcmp(channel, "stable"))
        return "Stable";
    if (!strcmp(channel, "beta"))
        return "Beta";
    if (!strcmp(channel, "alpha"))
        return "Alpha";
    return NULL;
}

static bool firmware_channels_known(void) {
    return firmware_channel_label(S("software.installed_channel")) &&
           firmware_channel_label(S("software.preferred_channel"));
}

static bool firmware_channel_visible(void) {
    return firmware_channels_known() && app.channel_unlocked;
}

static void firmware_channel_picker(void) {
    if (!firmware_channel_visible())
        return;
    const char *preferred = S("software.preferred_channel");
    modal_frame("Firmware release channel", 80, 76, 640, 328, false);
    const char *channels[] = {"stable", "beta", "alpha"};
    const char *actions[] = {"update_channel:stable", "update_channel:beta",
                             "update_channel:alpha"};
    const char *details[] = {"Stable releases", "Stable + Beta", "All releases"};
    for (int i = 0; i < 3; i++) {
        int x = 24 + i * 200;
        app.channel_buttons[i] = button(app.body, firmware_channel_label(channels[i]), x, 76, 192,
                                        64, actions[i], !strcmp(preferred, channels[i]));
        lv_obj_t *detail = text(app.body, details[i], x, 149, 192, &font_ui_16, true);
        lv_obj_set_style_text_align(detail, LV_TEXT_ALIGN_CENTER, 0);
    }
    lv_obj_t *note = text(app.body,
                          "Alpha: Early development releases. Bugs and regressions are possible.\n"
                          "Beta: More mature development releases, still intended for testing.",
                          24, 190, 592, &font_ui_16, true);
    lv_obj_set_style_text_align(note, LV_TEXT_ALIGN_CENTER, 0);
    button(app.body, "Cancel", 205, 257, 230, 52, "close", false);
}

static void update_view(void) {
    bool ready = updates_ready();
    if (ready)
        button_fixed(app.content, "icon:refresh-cw", 618, 15, 56, 56, "update_check", false);
    else {
        const char *status = !B("software.connected")     ? "Updater unavailable"
                             : B("boot_firmware.pending") ? "Saving settings…"
                             : B("software_pending")      ? "Please wait…"
                                                          : "";
        lv_obj_t *label = text(app.content, status, 436, 30, 238, &font_ui_18, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_RIGHT, 0);
    }
    lv_obj_t *list = scroll_area(88, 470);
    bool packages_offline = B("software.packages_offline");
    int y = 0;
    if (firmware_channels_known()) {
        bool visible = firmware_channel_visible();
        SettingsItem channel = {.kind = visible ? SETTINGS_ITEM_SUBMENU : SETTINGS_ITEM_VALUE,
                                .label = "Firmware release channel",
                                .value = firmware_channel_label(S("software.preferred_channel")),
                                .action =
                                    ready && !B("software.package_updating")
                                        ? (visible ? "update_channel" : "update_channel_unlock")
                                        : NULL};
        settings_item(list, y, &channel);
        y += SETTINGS_ROW_PITCH;
    }
    SettingsItem toggle = {.kind = SETTINGS_ITEM_TOGGLE,
                           .label = "Update packages automatically",
                           .subtitle = packages_offline ? "Package updater unavailable" : NULL,
                           .enabled = B("software.automatic"),
                           .action = ready && !packages_offline ? "update_automatic" : NULL,
                           .help_action = "update_help"};
    settings_item(list, y, &toggle);
    y += SETTINGS_ROW_PITCH;
    SettingsItem inventory = {
        .kind = SETTINGS_ITEM_SUBMENU, .label = "Installed software", .action = "route:installed"};
    settings_item(list, y, &inventory);
    y += SETTINGS_ROW_PITCH;
    if (*S("software.stage")) {
        update_progress(list, y);
        return;
    }
    if (*S("software.release_id")) {
        SettingsItem firmware = {.kind = SETTINGS_ITEM_SUBMENU,
                                 .label = "Firmware upgrade available",
                                 .subtitle = S("software.version"),
                                 .action = ready ? "update_details" : NULL,
                                 .accent_icon = "circle-arrow-up"};
        settings_item(list, y, &firmware);
        y += SETTINGS_ROW_PITCH;
    }
    if (*S("software.package_id")) {
        SettingsItem packages = {.kind = SETTINGS_ITEM_SUBMENU,
                                 .label = "Package updates",
                                 .subtitle = "Review changes",
                                 .action = ready ? "update_review" : NULL,
                                 .accent_icon = "package"};
        settings_item(list, y, &packages);
        y += SETTINGS_ROW_PITCH;
    }
    const char *message = S("software.message");
    const char *result = S("software.package_result");
    /* A durable firmware outcome has its own one-time notification. */
    if (*message && !*S("software.firmware_result")) {
        lv_obj_t *label = text(list, message, 16, y + 16, 642, &font_ui_20, false);
        if (*result) {
            lv_obj_update_layout(label);
            y += lv_obj_get_height(label) + 8;
        }
    }
    if (*result)
        text(list, result, 16, y + 16, 642, &font_ui_20, false);
}

static void software_inventory(void) {
    lv_obj_t *list = scroll_area(84, 470);
    int y = 0;
    for (int system = 1; system >= 0; system--) {
        text(list, system ? "System" : "K2 Unlocked packages", 12, y, 640, &font_ui_18, true);
        y += 31;
        cJSON *entry;
        int start = y;
        cJSON_ArrayForEach(entry, J("software.components")) {
            if (jbool(entry, "system", false) != system)
                continue;
            lv_obj_t *card = box(list, 0, y, 673, 51, false);
            lv_obj_clear_flag(card, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_t *name = text(card, jstr(entry, "name", ""), 15, 13, 303, &font_ui_18, false);
            lv_label_set_long_mode(name, LV_LABEL_LONG_DOT);
            lv_obj_t *value =
                text(card, jstr(entry, "version", ""), 322, 13, 335, &font_ui_18, true);
            lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_RIGHT, 0);
            lv_label_set_long_mode(value, LV_LABEL_LONG_DOT);
            y += 58;
        }
        if (start == y) {
            text(list, system ? "Reading versions…" : "No K2 Unlocked packages installed", 12, y,
                 630, &font_ui_18, true);
            y += 50;
        }
        y += 8;
    }
}

static void software_message(const char *title, const char *message) {
    modal_frame(title, 120, 60, 560, 360, false);
    modal_message(message);
    button(app.body, "OK", 165, 282, 230, 60, "close", true);
}

static void software_overlay(void);
static void firmware_notice(void);

static void mark_firmware_seen(const char *release) {
    snprintf(software_notified, sizeof(software_notified), "%s", release);
    if (!app.fixture && strcmp(release, S("prefs.firmware_notice"))) {
        cJSON *r = request("update_seen");
        cJSON_AddStringToObject(r, "release_id", release);
        ui_send(r);
    }
}

static lv_obj_t *release_area(lv_obj_t *parent, int height) {
    lv_obj_t *area = lv_obj_create(parent);
    lv_obj_remove_style_all(area);
    lv_obj_set_pos(area, 16, 72);
    lv_obj_set_size(area, 680, height);
    lv_obj_set_scroll_dir(area, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(area, LV_SCROLLBAR_MODE_AUTO);
    lv_obj_set_style_width(area, 3, LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_color(area, colour("6a7685"), LV_PART_SCROLLBAR);
    lv_obj_set_style_bg_opa(area, 180, LV_PART_SCROLLBAR);
    return area;
}

static void release_select(int index) {
    if (!app.release_list || index >= (int)lv_obj_get_child_cnt(app.release_pages))
        return;
    if (index < 0) {
        lv_obj_clear_flag(app.release_list, LV_OBJ_FLAG_HIDDEN);
        lv_obj_add_flag(app.release_pages, LV_OBJ_FLAG_HIDDEN);
        lv_obj_add_flag(app.release_back, LV_OBJ_FLAG_HIDDEN);
        return;
    }
    lv_obj_add_flag(app.release_list, LV_OBJ_FLAG_HIDDEN);
    lv_obj_clear_flag(app.release_pages, LV_OBJ_FLAG_HIDDEN);
    lv_obj_clear_flag(app.release_back, LV_OBJ_FLAG_HIDDEN);
    for (int i = 0; i < (int)lv_obj_get_child_cnt(app.release_pages); i++) {
        lv_obj_t *page = lv_obj_get_child(app.release_pages, i);
        if (i == index)
            lv_obj_clear_flag(page, LV_OBJ_FLAG_HIDDEN);
        else
            lv_obj_add_flag(page, LV_OBJ_FLAG_HIDDEN);
    }
    lv_obj_scroll_to_y(app.release_pages, 0, LV_ANIM_OFF);
}

static void release_page(const char *name, const char *version, const char *body, cJSON *members) {
    char title[264];
    snprintf(title, sizeof(title), "%.128s  %.128s", name, version);
    lv_obj_t *page = lv_obj_create(app.release_pages);
    lv_obj_remove_style_all(page);
    lv_obj_set_size(page, 668, LV_SIZE_CONTENT);
    lv_obj_clear_flag(page, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_t *heading = text(page, title, 14, 0, 646, &font_ui_20, true);
    lv_obj_set_height(heading, 28);
    lv_label_set_long_mode(heading, LV_LABEL_LONG_DOT);
    int y = 40;
    cJSON *member;
    cJSON_ArrayForEach(member, members) {
        lv_obj_t *label = text(page, jstr(member, "name", ""), 14, y, 208, &font_ui_18, false);
        lv_obj_t *change = text(page, jstr(member, "change", ""), 236, y, 424, &font_ui_18, true);
        lv_obj_update_layout(page);
        y += LV_MAX(lv_obj_get_height(label), lv_obj_get_height(change)) + 6;
    }
    if (members)
        y += 16;
    text(page, body, 14, y, 646, &font_ui_20, false);
}

static int release_intro(lv_obj_t *parent, cJSON *preamble) {
    int y = 0;
    cJSON *block;
    cJSON_ArrayForEach(block, preamble) {
        const char *body = jstr(block, "text", "");
        bool heading = !strcmp(jstr(block, "kind", ""), "heading");
        if (!*body)
            continue;
        lv_obj_t *label =
            text(parent, body, 14, y, 646, heading ? &font_heading_bold_24 : &font_ui_20, false);
        lv_obj_update_layout(label);
        y += lv_obj_get_height(label) + 12;
    }
    return y;
}

static void software_details(const char *id, const char *version, const char *notes,
                             cJSON *preamble, cJSON *sections) {
    char caption[120];
    snprintf(software_release, sizeof(software_release), "%s", id);
    snprintf(caption, sizeof(caption), "K2 Unlocked %.80s", version);
    reviewing_package = false;
    modal_frame(caption, 44, 20, 712, 440, false);
    app.release_pages = release_area(app.body, 252);
    if (cJSON_GetArraySize(sections) > 0) {
        app.release_list = release_area(app.body, 252);
        app.release_back =
            button(app.body, "icon:arrow-left", 16, 6, 60, 60, "update_sections", false);
        int index = 0, y = release_intro(app.release_list, preamble);
        cJSON *section;
        cJSON_ArrayForEach(section, sections) {
            const char *name = jstr(section, "name", "");
            const char *body = jstr(section, "text", "");
            const char *component_version = jstr(section, "version", "");
            char action[40];
            snprintf(action, sizeof(action), "update_section:%d", index);
            row(app.release_list, y, name, "›", component_version, action);
            y += SETTINGS_ROW_HEIGHT + 8;
            release_page(name, component_version, body, NULL);
            index++;
        }
        release_select(-1);
    } else if (cJSON_GetArraySize(preamble) > 0) {
        release_intro(app.release_pages, preamble);
    } else {
        text(app.release_pages, *notes ? notes : "No release notes available.", 14, 0, 646,
             &font_ui_20, false);
    }
    app.update_install_status = text(app.body, "", 24, 328, 664, &font_ui_16, true);
    button(app.body, "Cancel", 24, 358, 300, 60, "close", false);
    app.update_install =
        button(app.body, "Upgrade firmware", 388, 358, 300, 60, "update_install", true);
    lv_obj_set_style_opa(app.update_install, LV_OPA_50, LV_STATE_DISABLED);
    software_overlay();
}

static void software_send(const char *action, const char *release) {
    cJSON *r = request(action);
    /* cJSON may round a 16-digit integer by one. A 22-bit Linux PID and
     * 27-bit sequence always fit its initial 15 significant digits. */
    app.software_waiting = ((uint64_t)getpid() << 27) | (++software_request & 0x7ffffffU);
    cJSON_AddNumberToObject(r, "request_id", (double)app.software_waiting);
    if (release)
        cJSON_AddStringToObject(r, !strcmp(action, "update_channel") ? "channel" : "release_id",
                                release);
    if (!strcmp(action, "update_automatic"))
        cJSON_AddBoolToObject(r, "enabled", !B("software.automatic"));
    if (!strcmp(action, "update_install") || !strcmp(action, "update_packages"))
        cJSON_AddBoolToObject(r, "confirmed", true);
    ui_send(r);
}

static void review_packages(void) {
    if (!*S("software.package_id"))
        return;
    reviewing_package = true;
    snprintf(software_release, sizeof(software_release), "%s", S("software.package_id"));
    modal_frame("Package updates", 44, 20, 712, 440, false);
    app.release_pages = release_area(app.body, 346);
    app.release_back = button(app.body, "icon:arrow-left", 16, 6, 60, 60, "update_sections", false);
    /* Keep the transaction controls with the list, never on an individual package page. */
    app.release_list = lv_obj_create(app.body);
    lv_obj_remove_style_all(app.release_list);
    lv_obj_set_size(app.release_list, 708, 436);
    lv_obj_clear_flag(app.release_list, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_t *list = release_area(app.release_list, 252);
    int y = 0;
    cJSON *item;
    cJSON_ArrayForEach(item, J("software.packages")) {
        const char *old = jstr(item, "installed", "");
        char version[280];
        const char *label = *old                        ? "  →  "
                            : jbool(item, "new", false) ? "New package  ·  "
                                                        : "Required for this update  ·  ";
        snprintf(version, sizeof(version), "%s%s%s", old, label, jstr(item, "version", ""));
        const char *name = jstr(item, "name", "");
        const char *notes = jstr(item, "notes", "");
        cJSON *members = cJSON_GetObjectItemCaseSensitive(item, "members");
        if (members)
            snprintf(version, sizeof(version), "%d packages  ·  %s", cJSON_GetArraySize(members),
                     jstr(item, "version", ""));
        if (*notes || members) {
            char action[40];
            snprintf(action, sizeof(action), "update_section:%u",
                     (unsigned)lv_obj_get_child_cnt(app.release_pages));
            release_page(name, jstr(item, "version", ""), notes, members);
            row(list, y, name, "›", version, action);
        } else
            row(list, y, name, "", version, NULL);
        y += SETTINGS_ROW_HEIGHT + 3;
    }
    release_select(-1);
    app.update_install_status = text(app.release_list, "", 24, 328, 664, &font_ui_16, true);
    button(app.release_list, "Cancel", 24, 358, 300, 60, "close", false);
    app.update_install =
        button(app.release_list, "Update", 388, 358, 300, 60, "update_install", true);
    lv_obj_set_style_opa(app.update_install, LV_OPA_50, LV_STATE_DISABLED);
    software_overlay();
}

static bool current_offer(void) {
    return reviewing_package ? !strcmp(software_release, S("software.package_id"))
           : app.fixture && !*S("software.release_id") && B("software.fixture_has_update")
               ? !strcmp(software_release, "fixture-1.5.0")
               : !strcmp(software_release, S("software.release_id"));
}

static bool firmware_filament_waiting(void) {
    const char *action = S("filament_activity.action");
    return !strcmp(action, "load") || !strcmp(action, "unload") ||
           B("status.k2_cfs.change_pending") ||
           !cJSON_IsBool(J("status.filament_switch_sensor filament_sensor.filament_detected"));
}

static const char *firmware_filament_prompt(void) {
    return cJSON_IsTrue(J("status.filament_switch_sensor filament_sensor.filament_detected"))
               ? "Unload the filament, then come back here\nto upgrade the firmware"
               : NULL;
}

static void firmware_confirmation(void) {
    const char *prompt = firmware_filament_prompt();
    modal_frame(prompt ? "Check filament" : "Upgrade firmware?", 120, 60, 560, 360, false);
    button(app.body, "Cancel", 24, 282, 230, 60, "close", false);
    if (prompt) {
        app.update_filament = true;
        app.update_install_status = text(app.body, prompt, 30, 134, 500, &font_ui_20, false);
        centered(app.update_install_status);
        button(app.body, "Go to Filament", 306, 282, 230, 60, "route:filament", true);
        return;
    }
    modal_message(
        "Only K2 Unlocked is replaced. Creality stays untouched.\n"
        "Extra software and local changes are removed. New defaults apply; supported hardware "
        "settings, calibration and basic preferences are retained.\n"
        "Your printer will restart. Keep it powered on until the upgrade finishes.");
    app.update_install_status = text(app.body, "", 24, 252, 512, &font_ui_16, true);
    app.update_install = button(app.body, "Upgrade", 306, 282, 230, 60, "update_confirm", true);
    lv_obj_set_style_opa(app.update_install, LV_OPA_50, LV_STATE_DISABLED);
}

static bool software_action(const char *action) {
    if (strncmp(action, "update_", 7))
        return false;
    if (strcmp(action, "update_channel_unlock"))
        app.channel_unlock_taps = 0;
    if (!strcmp(action, "update_sections")) {
        release_select(-1);
        return true;
    }
    if (!strncmp(action, "update_section:", 15)) {
        release_select(strtoul(action + 15, NULL, 10));
        return true;
    }
    if (!strcmp(action, "update_help")) {
        software_message(
            "Update packages automatically",
            "When your printer is idle, it installs new K2 packages and updates existing ones.\n\n"
            "You'll get a separate notification when a firmware upgrade is available. "
            "You choose when to upgrade.");
        return true;
    }
    if (!updates_ready() || app.software_waiting || *ui_control_reason(action))
        return true;
    if (!strcmp(action, "update_channel_unlock")) {
        if (!B("software.package_updating") && firmware_channels_known() &&
            !firmware_channel_visible() && ++app.channel_unlock_taps == 10) {
            app.channel_unlocked = true;
            app.channel_unlock_taps = 0;
            app.dirty = true;
            firmware_channel_picker();
        }
    } else if (!strcmp(action, "update_channel")) {
        if (!B("software.package_updating"))
            firmware_channel_picker();
    } else if (!strncmp(action, "update_channel:", 15)) {
        const char *channel = action + 15;
        if (!app.channel_buttons[0] || !firmware_channel_visible() ||
            B("software.package_updating") || !firmware_channel_label(channel))
            return true;
        close_modal();
        if (!strcmp(channel, S("software.preferred_channel")))
            return true;
        if (app.fixture) {
            cJSON_ReplaceItemInObjectCaseSensitive(J("software"), "preferred_channel",
                                                   cJSON_CreateString(channel));
            cJSON_DeleteItemFromObjectCaseSensitive(J("software"), "release_id");
            cJSON_DeleteItemFromObjectCaseSensitive(J("software"), "version");
            app.dirty = true;
        } else
            software_send("update_channel", channel);
    } else if (!strcmp(action, "update_review")) {
        review_packages();
    } else if (!strcmp(action, "update_automatic")) {
        if (app.fixture) {
            cJSON_ReplaceItemInObjectCaseSensitive(J("software"), "automatic",
                                                   cJSON_CreateBool(!B("software.automatic")));
            app.dirty = true;
        } else
            software_send(action, NULL);
    } else if (!strcmp(action, "update_check") || !strcmp(action, "update_details")) {
        const char *release = S("software.release_id");
        close_modal();
        if (!app.fixture)
            software_send(action, *release ? release : NULL);
        else if (*release || B("software.fixture_has_update"))
            software_details(*release ? release : "fixture-1.5.0",
                             *S("software.version") ? S("software.version") : "1.5.0",
                             S("software.fixture_notes"), J("software.preamble"),
                             J("software.sections"));
        else if (!cJSON_GetArraySize(J("software.packages")))
            software_message("Package updates", "Your K2 packages are up to date.");
    } else if (!strcmp(action, "update_install") && !reviewing_package && app.release_pages &&
               software_idle() && current_offer() && !firmware_filament_waiting()) {
        firmware_confirmation();
        software_overlay();
    } else if (app.update_install && (reviewing_package || software_idle()) && current_offer() &&
               (reviewing_package
                    ? !lv_obj_has_flag(app.release_list, LV_OBJ_FLAG_HIDDEN) &&
                          !strcmp(action, "update_install")
                    : (!app.release_pages && !firmware_filament_prompt() &&
                       !firmware_filament_waiting() && !strcmp(action, "update_confirm")))) {
        close_modal();
        if (app.fixture) {
            const char *key = reviewing_package ? "package_updating" : "firmware_updating";
            cJSON_DeleteItemFromObjectCaseSensitive(app.data, key);
            cJSON_AddTrueToObject(app.data, key);
            app.dirty = true;
        } else
            software_send(reviewing_package ? "update_packages" : "update_install",
                          software_release);
    }
    return true;
}

static void software_overlay(void) {
    if (app.channel_buttons[0]) {
        bool blocked = !updates_ready() || !firmware_channel_visible() ||
                       B("software.package_updating") || *ui_control_reason("update_channel");
        for (int i = 0; i < 3; i++) {
            if (blocked)
                lv_obj_add_state(app.channel_buttons[i], LV_STATE_DISABLED);
            else
                lv_obj_clear_state(app.channel_buttons[i], LV_STATE_DISABLED);
        }
    }
    if (app.software_waiting && !B("software.connected") && !B("software_pending"))
        app.software_waiting = 0;
    if (!reviewing_package && (app.release_pages || app.update_install || app.update_filament) &&
        !current_offer()) {
        platform_cancel_touch();
        close_modal();
        if (updates_ready() && *S("software.release_id"))
            software_action("update_details");
        return;
    }
    if (app.update_install) {
        const char *reason =
            !B("software.connected")     ? "Updater unavailable"
            : B("boot_firmware.pending") ? "Saving boot firmware…"
            : !current_offer()           ? (reviewing_package ? "This update is no longer available"
                                                              : "This upgrade is no longer available")
            : *ui_control_reason("update_install")   ? ui_control_reason("update_install")
            : !reviewing_package && !software_idle() ? "Firmware upgrade requires an idle printer"
            : B("software_pending") || *S("software.stage") ? "Operation in progress"
                                                            : "";
        bool filament_blocked =
            !reviewing_package &&
            (firmware_filament_waiting() || (!app.release_pages && firmware_filament_prompt()));
        if (*reason || filament_blocked)
            lv_obj_add_state(app.update_install, LV_STATE_DISABLED);
        else
            lv_obj_clear_state(app.update_install, LV_STATE_DISABLED);
        label_update(app.update_install_status, reason);
    }
    if (!app.overlay && app.software_waiting && !B("software_pending") &&
        app.software_waiting == (uint64_t)N("software_response.request_id")) {
        app.software_waiting = 0;
        if (*S("software_response.error"))
            software_message("Software updates", S("software_response.error"));
        else if (*S("software_response.release_id")) {
            mark_firmware_seen(S("software_response.release_id"));
            software_details(S("software_response.release_id"), S("software_response.version"),
                             S("software_response.notes"), J("software_response.preamble"),
                             J("software_response.sections"));
        } else if (!strcmp(S("software_response.action"), "update_check") &&
                   !B("software_response.has_packages"))
            software_message("Package updates", "Your K2 packages are up to date.");
    }
    firmware_notice();
}

static bool firmware_result_key(char *key, size_t size) {
    const char *attempt = S("software.firmware_attempt");
    const char *result = S("software.firmware_result");
    if (!*attempt || (strcmp(result, "failed") && strcmp(result, "complete")) ||
        !*S("software.message"))
        return false;
    snprintf(key, size, "%s:%s", attempt, result);
    return strcmp(key, firmware_result_acknowledged) &&
           strcmp(key, S("prefs.firmware_result_seen"));
}

bool views_firmware_success_pending(void) {
    char key[129];
    return *S("software.firmware_installed_version") &&
           !strcmp(S("software.firmware_result"), "complete") &&
           firmware_result_key(key, sizeof(key));
}

void views_record_firmware_success(void) {
    firmware_result_key(app.firmware_success_receipt, sizeof(app.firmware_success_receipt));
}

static bool firmware_result_notice(void) {
    char key[129];
    if ((B("firmware_status_pending") && *S("software.firmware_installed_version")) ||
        !firmware_result_key(key, sizeof(key)))
        return false;
    const char *title = S("software.firmware_result_title");
    if (!*title)
        title = !strcmp(S("software.firmware_result"), "failed") ? "Firmware upgrade failed"
                                                                 : "Firmware upgrade status";
    software_message(title, S("software.message"));
    snprintf(app.firmware_result_dialog, sizeof(app.firmware_result_dialog), "%s", key);
    return true;
}

static bool acknowledge_firmware_result(const char *shown) {
    char key[129];
    /* Do not acknowledge an outcome that changed behind the visible screen. */
    if (!firmware_result_key(key, sizeof(key)) || strcmp(key, shown)) {
        app.dirty = true;
        return false;
    }
    cJSON *r = request("update_result_seen");
    cJSON_AddStringToObject(r, "attempt_id", S("software.firmware_attempt"));
    cJSON_AddStringToObject(r, "result", S("software.firmware_result"));
    ui_send(r);
    snprintf(firmware_result_acknowledged, sizeof(firmware_result_acknowledged), "%s", key);
    return true;
}

void views_acknowledge_firmware_result(void) {
    if (app.overlay && *app.firmware_result_dialog)
        acknowledge_firmware_result(app.firmware_result_dialog);
}

bool views_acknowledge_firmware_success(void) {
    return *app.firmware_success_receipt &&
           acknowledge_firmware_result(app.firmware_success_receipt);
}

static char package_failure_acknowledged[129];

static bool package_failure_notice(void) {
    const char *job = S("software.package_failure");
    if (!*job || !strcmp(job, package_failure_acknowledged) ||
        !strcmp(job, S("prefs.package_failure_seen")))
        return false;
    software_message("Package update failed", "Please report this issue on GitHub.");
    snprintf(app.package_result_dialog, sizeof(app.package_result_dialog), "%s", job);
    return true;
}

void views_acknowledge_package_failure(void) {
    if (!app.overlay || !*app.package_result_dialog)
        return;
    const char *job = S("software.package_failure");
    if (strcmp(job, app.package_result_dialog)) {
        app.dirty = true;
        return;
    }
    cJSON *r = request("update_result_seen");
    cJSON_AddStringToObject(r, "package_job", job);
    cJSON_AddStringToObject(r, "result", "failed");
    ui_send(r);
    snprintf(package_failure_acknowledged, sizeof(package_failure_acknowledged), "%s", job);
}

static void firmware_notice(void) {
    const char *release = S("software.release_id");
    if (app.overlay || app.software_waiting || !updates_ready() || B("platform.asleep") ||
        B("first_run.required"))
        return;
    const PresentationPolicy *policy = presentation_policy();
    bool idle = policy->surface == NORMAL && software_idle();
    /* A terminal update result is useful even if printer initialization failed.
     * The ordinary recovery surface permits diagnostics, not firmware install. */
    bool recovery =
        policy->stage == PRESENTATION_PRINTER_LOST && !*ui_control_reason("route:update");
    if ((idle || recovery) &&
        (!strcmp(app.route, "home") || !strcmp(app.route, "update") ||
         (recovery && !strcmp(app.route, "printer_status"))) &&
        firmware_result_notice())
        return;
    if ((idle || recovery) && package_failure_notice())
        return;
    if (!idle)
        return;
    if (strcmp(app.route, "home") || !*release || !strcmp(release, software_notified) ||
        !strcmp(release, S("prefs.firmware_notice")))
        return;
    mark_firmware_seen(release);
    char notice[280];
    snprintf(notice, sizeof(notice), "K2 Unlocked %s is available", S("software.version"));
    modal_frame("", 120, 60, 560, 360, false);
    lv_obj_t *message = text(app.body, notice, 24, 0, 512, &font_heading_28, false);
    lv_obj_update_layout(message);
    lv_obj_set_y(message, (282 - lv_obj_get_height(message)) / 2);
    lv_obj_set_style_text_align(message, LV_TEXT_ALIGN_CENTER, 0);
    button(app.body, "Later", 24, 282, 236, 60, "close", false);
    button(app.body, "Release notes", 300, 282, 236, 60, "update_details", true);
}

static bool boot_ready(void) {
    return *S("boot_firmware.id") && !B("boot_firmware.pending") && !B("boot_firmware.checking") &&
           !B("software_pending") && !B("package_updating") && !*S("software.stage");
}

static const char *boot_firmware_name(void) {
    const char *id = S("boot_firmware.id");
    return !strcmp(id, "unlocked") ? "K2 Unlocked" : !strcmp(id, "creality") ? "Creality" : NULL;
}

static void boot_selector(int y) {
    const char *value = boot_firmware_name();
    bool ready = boot_ready();
    const char *error = S("boot_firmware.error");
    bool checking = B("boot_firmware.checking") && !*error;
    const char *detail = *error                                  ? error
                         : checking                              ? NULL
                         : !value                                ? "Unavailable"
                         : !ready && !B("boot_firmware.pending") ? "Wait for the current operation"
                                                                 : NULL;
    SettingsItem item = {.kind = SETTINGS_ITEM_SELECTOR,
                         .label = "Boot firmware",
                         .value = value,
                         .subtitle = detail,
                         .help_action = "boot_help",
                         .choices = {"K2 Unlocked", "Creality"},
                         .choice_actions = {ready ? "boot_select:unlocked" : NULL,
                                            ready ? "boot_select:creality" : NULL}};
    lv_obj_t *card = settings_item(app.content, y, &item);
    if (checking) {
        // The selector's title and help stay on their normal baseline.
        // Place the transient status between the help and choice controls.
        lv_point_t size;
        lv_txt_get_size(&size, item.label, &font_ui_20, 0, 0, 430, LV_TEXT_FLAG_NONE);
        int x = 16 + size.x + 5 + 52 + 8;
        int width = SETTINGS_ROW_WIDTH - 16 - 270 - x - 8;
        lv_obj_t *status = text(card, "Checking firmware…", x, 0, width, &font_ui_14, true);
        lv_obj_align(status, LV_ALIGN_LEFT_MID, x, 0);
    }
}

static void system_view(void) {
    ui_tabs(true, "system");
    bool firmware = *S("software.release_id");
    bool packages = cJSON_GetArraySize(J("software.packages")) > 0;
    const char *update_reason = ui_control_reason("route:update");
    SettingsItem update = {.kind = SETTINGS_ITEM_SUBMENU,
                           .label = "Software updates",
                           .subtitle = *update_reason ? update_reason : NULL,
                           .action = "route:update",
                           .accent_icon = firmware   ? "circle-arrow-up"
                                          : packages ? "package"
                                                     : NULL};
    const SettingsItem links[] = {
        {.kind = SETTINGS_ITEM_SUBMENU, .label = "Machine information", .action = "route:machine"},
        {.kind = SETTINGS_ITEM_SUBMENU, .label = "Time zone", .action = "route:timezone"},
        {.kind = SETTINGS_ITEM_SUBMENU, .label = "Logs", .action = "route:help"},
        {.kind = SETTINGS_ITEM_SUBMENU, .label = "Restart", .action = "route:restart"},
    };
    lv_obj_t *updates = settings_item(app.content, 100, &update);
    if (firmware && packages)
        icon(updates, "package", SETTINGS_ROW_WIDTH - 123, (SETTINGS_ROW_HEIGHT - 28) / 2, 28,
             app.accent);
    boot_selector(100 + SETTINGS_ROW_PITCH);
    settings_submenu_pair(app.content, 100 + 2 * SETTINGS_ROW_PITCH, &links[0], &links[1]);
    settings_submenu_pair(app.content, 100 + 3 * SETTINGS_ROW_PITCH, &links[2], &links[3]);
}
static void machine_view(void) {
    lv_obj_t *list = scroll_area(77, 462);
    const char *model = S("platform.model");
    const char *serial = S("platform.serial");
    row(list, 0, "Model", *model ? model : "Unavailable", "", NULL);
    row(list, SETTINGS_ROW_PITCH, "Language", "English", "", NULL);
    row(list, 2 * SETTINGS_ROW_PITCH, "Serial number", *serial ? serial : "Unavailable", "", NULL);
}
static void timezone_view(void) {
    const char *current = S("platform.timezone");
    const char *name = *current ? current : "Not available", *detail = "";
    cJSON *zone;
    cJSON_ArrayForEach(zone, J("timezone_presets")) {
        if (!strcmp(jstr(zone, "id", ""), current)) {
            name = jstr(zone, "name", current);
            detail = jstr(zone, "label", "");
            break;
        }
    }
    char current_summary[240];
    snprintf(current_summary, sizeof(current_summary), *detail ? "%s · %s" : "%s", name, detail);
    text(app.content, "Current:", 0, 82, 70, &font_ui_14, true);
    lv_obj_t *summary = text(app.content, current_summary, 72, 78, 601, &font_ui_18, false);
    lv_obj_set_height(summary, 28);
    lv_label_set_long_mode(summary, LV_LABEL_LONG_DOT);
    lv_obj_t *list = scroll_area(114, 470);
    int y = 0, selected_y = -1;
    const char *selection = *app.timezone_draft ? app.timezone_draft : current;
    cJSON_ArrayForEach(zone, J("timezone_presets")) {
        const char *id = jstr(zone, "id", "");
        bool selected = !strcmp(id, selection);
        if (selected)
            selected_y = y;
        char action[160], description[200];
        snprintf(action, sizeof(action), "timezone_pick:%s", id);
        const char *cities = jstr(zone, "cities", "");
        snprintf(description, sizeof(description), *cities ? "%s · %s" : "%s",
                 jstr(zone, "label", ""), cities);
        row(list, y, jstr(zone, "name", jstr(zone, "label", "")),
            !selected && !strcmp(id, current) ? "Current" : "", description, action);
        lv_obj_t *item = lv_obj_get_child(list, -1);
        lv_obj_set_height(item, 72);
        if (selected) {
            lv_obj_set_style_bg_color(item, lv_color_mix(app.accent, colour("151a22"), 38), 0);
            lv_obj_set_style_bg_opa(item, LV_OPA_COVER, 0);
            lv_obj_set_style_radius(item, 8, 0);
            lv_obj_set_style_border_color(item, app.accent, 0);
            lv_obj_set_style_border_side(item, LV_BORDER_SIDE_FULL, 0);
            bool pending = strcmp(id, current) != 0;
            if (pending) {
                lv_obj_t *subtitle = lv_obj_get_child(item, 1);
                lv_obj_set_width(subtitle, 540);
                lv_obj_set_height(subtitle, 20);
                lv_label_set_long_mode(subtitle, LV_LABEL_LONG_DOT);
                lv_obj_t *apply = button(item, "Apply", 571, 14, 88, 60, "timezone_apply", true);
                /* A smaller visible button retains a 52px-high touch target. */
                lv_obj_set_size(apply, 88, 44);
                lv_obj_set_pos(apply, 571, 14);
                lv_obj_set_ext_click_area(apply, 4);
            }
        }
        y += 76;
    }
    if (!y)
        text(list, "Time zones unavailable", 12, 30, 640, &font_ui_20, true);
    else if (selected_y >= 0) {
        lv_obj_update_layout(list);
        lv_obj_scroll_to_y(list, selected_y > 76 ? selected_y - 76 : 0, LV_ANIM_OFF);
    }
}

static void history_view(bool errors) {
    ui_log_tabs(errors);
    lv_obj_t *list = scroll_area(96, 462);
    cJSON *events = J("events");
    int y = 0;
    if (!errors) {
        cJSON *operation;
        cJSON_ArrayForEach(operation, J("operations")) {
            row(list, y, jstr(operation, "label", "Operation in progress"), "", "", NULL);
            y += SETTINGS_ROW_PITCH;
        }
    }
    for (int i = cJSON_GetArraySize(events) - 1; i >= 0; i--) {
        cJSON *e = cJSON_GetArrayItem(events, i);
        if (jbool(e, "fault", false) != errors)
            continue;
        time_t stamp = (time_t)jnum(e, "time", 0);
        struct tm tm;
        localtime_r(&stamp, &tm);
        char title[260], when[30];
        strftime(when, sizeof(when), errors ? "%H:%M" : "%H:%M:%S", &tm);
        snprintf(title, sizeof(title), "%s  %s", when, jstr(e, "title", ""));
        if (errors) {
            char action[64];
            const char *detail = jstr(e, "detail", "");
            snprintf(action, sizeof(action), "error_event:%llu",
                     (unsigned long long)jnum(e, "id", 0));
            lv_obj_t *subtitle = row(list, y, title, "›", detail, action);
            if (subtitle) {
                size_t first_line = strcspn(detail, "\r\n");
                if (detail[first_line])
                    lv_label_set_text_fmt(subtitle, "%.*s...", (int)first_line, detail);
                lv_obj_set_height(subtitle, lv_font_get_line_height(&font_ui_14));
                lv_label_set_long_mode(subtitle, LV_LABEL_LONG_DOT);
            }
        } else {
            row(list, y, title, "", "", NULL);
        }
        y += SETTINGS_ROW_PITCH;
    }
    if (!y)
        text(list, errors ? "No errors recorded" : "No status messages yet", 20, 60, 620,
             &font_ui_20, true);
}
static void plate_event(lv_event_t *e) {
    lv_obj_t *object = lv_event_get_target(e);
    lv_event_code_t code = lv_event_get_code(e);
    if ((code == LV_EVENT_PRESSED || code == LV_EVENT_PRESSING || code == LV_EVENT_RELEASED) &&
        !ui_control_current(object))
        return;
    lv_area_t area;
    lv_obj_get_coords(object, &area);
    double x0 = N("settings.bed_mesh.mesh_min.0"), y0 = N("settings.bed_mesh.mesh_min.1"),
           x1 = N("settings.bed_mesh.mesh_max.0"), y1 = N("settings.bed_mesh.mesh_max.1");
    if (x1 <= x0 || y1 <= y0)
        return;
    double span = fmax(x1 - x0, y1 - y0) / app.zoom;
    double pixels = lv_obj_get_width(object) - 2;
    static lv_point_t origin;
    static double ox, oy;
    static bool drag;
    if (code == LV_EVENT_PRESSED) {
        lv_indev_get_point(lv_indev_get_act(), &origin);
        ox = app.plate_x;
        oy = app.plate_y;
        drag = false;
        return;
    }
    if (code == LV_EVENT_PRESSING) {
        lv_point_t p;
        lv_indev_get_point(lv_indev_get_act(), &p);
        if (abs(p.x - origin.x) + abs(p.y - origin.y) > 8)
            drag = true;
        if (drag) {
            double maximum = fmax(x1 - x0, y1 - y0) - span;
            app.plate_x = fmax(0, fmin(maximum, ox - (p.x - origin.x) * span / pixels));
            app.plate_y = fmax(0, fmin(maximum, oy + (p.y - origin.y) * span / pixels));
            lv_obj_invalidate(object);
        }
        return;
    }
    cJSON *part;
    cJSON_ArrayForEach(part, J("status.exclude_object.objects")) {
        cJSON *poly = cJSON_GetObjectItemCaseSensitive(part, "polygon");
        int n = cJSON_GetArraySize(poly);
        if (n < 3 || n > 1024)
            continue;
        lv_point_t *points = malloc(sizeof(lv_point_t) * n);
        if (!points)
            return;
        for (int i = 0; i < n; i++) {
            cJSON *p = cJSON_GetArrayItem(poly, i);
            points[i].x = area.x1 + (jnum(p, "0", x0) - x0 - app.plate_x) * pixels / span;
            points[i].y = area.y1 + pixels - (jnum(p, "1", y0) - y0 - app.plate_y) * pixels / span;
        }
        const char *name = jstr(part, "name", "");
        bool selected = false, excluded = false;
        cJSON *entry;
        cJSON_ArrayForEach(entry, app.object_selection) if (cJSON_IsString(entry) &&
                                                            !strcmp(entry->valuestring, name))
            selected = true;
        cJSON_ArrayForEach(
            entry, J("status.exclude_object.excluded_objects")) if (cJSON_IsString(entry) &&
                                                                    !strcmp(entry->valuestring,
                                                                            name)) excluded = true;
        if (code == LV_EVENT_DRAW_MAIN) {
            lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(e);
            lv_draw_line_dsc_t line;
            lv_draw_line_dsc_init(&line);
            line.color = excluded ? colour("777777") : selected ? app.accent : colour("a4aebb");
            line.width = selected ? 3 : 2;
            for (int i = 0; i < n; i++)
                lv_draw_line(ctx, &line, &points[i], &points[(i + 1) % n]);
        } else if (code == LV_EVENT_RELEASED && !drag && !excluded) {
            lv_point_t p;
            lv_indev_get_point(lv_indev_get_act(), &p);
            bool inside = false;
            for (int i = 0, j = n - 1; i < n; j = i++) {
                if (((points[i].y > p.y) != (points[j].y > p.y)) &&
                    (p.x < (double)(points[j].x - points[i].x) * (p.y - points[i].y) /
                                   (points[j].y - points[i].y) +
                               points[i].x))
                    inside = !inside;
            }
            if (inside) {
                if (selected) {
                    int index = 0;
                    cJSON_ArrayForEach(entry, app.object_selection) {
                        if (cJSON_IsString(entry) && !strcmp(entry->valuestring, name)) {
                            cJSON_DeleteItemFromArray(app.object_selection, index);
                            break;
                        }
                        index++;
                    }
                } else
                    cJSON_AddItemToArray(app.object_selection, cJSON_CreateString(name));
                lv_obj_invalidate(object);
                app.dirty = true;
                free(points);
                return;
            }
        }
        free(points);
    }
}
static bool finite_coordinates(cJSON *coords, int min, int max) {
    if (!cJSON_IsArray(coords) || cJSON_GetArraySize(coords) < min ||
        cJSON_GetArraySize(coords) > max)
        return false;
    cJSON *value;
    cJSON_ArrayForEach(value, coords) {
        if (!cJSON_IsNumber(value) || !isfinite(value->valuedouble))
            return false;
    }
    return true;
}

static bool defined_object_geometry(cJSON *part) {
    if (finite_coordinates(cJSON_GetObjectItemCaseSensitive(part, "center"), 2, 3))
        return true;
    cJSON *polygon = cJSON_GetObjectItemCaseSensitive(part, "polygon"), *point;
    if (!cJSON_IsArray(polygon) || cJSON_GetArraySize(polygon) < 3)
        return false;
    cJSON_ArrayForEach(point, polygon) {
        if (!finite_coordinates(point, 2, 2))
            return false;
    }
    return true;
}

/* Only an actual selection covering every currently unexcluded named object
 * may use the normal print cancellation confirmation. The backend rechecks
 * the current printer status and selected names before issuing Cancel. */
static bool selection_excludes_last_object(void) {
    bool remaining = false;
    cJSON *part, *entry, *other;
    cJSON_ArrayForEach(part, J("status.exclude_object.objects")) {
        const char *name = jstr(part, "name", "");
        if (!*name || !defined_object_geometry(part))
            return false;
        cJSON_ArrayForEach(other, J("status.exclude_object.objects")) {
            if (other != part && !strcmp(name, jstr(other, "name", "")))
                return false;
        }
        bool selected = false, excluded = false;
        cJSON_ArrayForEach(entry, app.object_selection) if (cJSON_IsString(entry) &&
                                                            !strcmp(entry->valuestring, name))
            selected = true;
        cJSON_ArrayForEach(
            entry, J("status.exclude_object.excluded_objects")) if (cJSON_IsString(entry) &&
                                                                    !strcmp(entry->valuestring,
                                                                            name)) excluded = true;
        if (!excluded) {
            remaining = true;
            if (!selected)
                return false;
        }
    }
    return remaining;
}

static void objects_view(void) {
    if (!app.printing && !app.paused) {
        center_message("No print in progress", "Object exclusion becomes available during a print.",
                       "Back to print", "route:home");
        return;
    }
    if (!cJSON_GetArraySize(J("status.exclude_object.objects"))) {
        center_message("Object definitions unavailable",
                       "This G-code does not contain selectable object contours.", "Back to print",
                       "route:home");
        return;
    }
    lv_obj_t *plate = box(app.content, 138, 19, 352, 352, false);
    lv_obj_add_flag(plate, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(plate, plate_event, LV_EVENT_ALL, NULL);
    button(app.content, "icon:zoom-in", 514, 27, 64, 64, "zoom:in", false);
    button(app.content, "icon:zoom-out", 514, 103, 64, 64, "zoom:out", false);
    button(app.content, "icon:maximize", 514, 179, 64, 64, "zoom:fit", false);
    button_fixed(app.content, "Back", 0, 402, 296, 64, "back", false);
    bool selected = cJSON_GetArraySize(app.object_selection) > 0;
    button_fixed(app.content, "Skip selected", 378, 402, 296, 64, selected ? "exclude" : NULL,
                 selected);
}
void views_render(void) {
    const char *p = app.route;
    const char *title = "Settings";
    if (!strcmp(p, "edit") && *app.notice_slot) {
        snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", app.notice_slot);
        slot_unit(app.notice_slot, app.cfs_unit, sizeof(app.cfs_unit));
        app.select_feeding_cfs = false;
        app.notice_slot[0] = 0;
        cJSON_Delete(app.draft);
        app.draft = NULL;
        app.edit_dirty = false;
    }

    if (!strcmp(p, "move") || !strcmp(p, "heat") || !strcmp(p, "fans") || !strcmp(p, "filament") ||
        !strcmp(p, "tune") || !strcmp(p, "calibration"))
        title = "Printer controls";
#ifdef SCREEN_BED_SCREW_ADJUST
    else if (!strcmp(p, "bed_screw"))
        title = "Bed Screw Adjust (Beta)";
#endif
    else if (!strcmp(p, "mesh"))
        title = "Bed mesh";
    else if (!strcmp(p, "files"))
        title = "Files";
    else if (!strcmp(p, "file"))
        title = "Print file";
    else if (!strcmp(p, "mapping_pick")) {
        static char mapping_title[128];
        const char *type = jstr(mapping_filament(), "type", "");
        snprintf(mapping_title, sizeof(mapping_title),
                 *type ? "Select filament: %s" : "Select filament", type);
        title = mapping_title;
    } else if (!strncmp(p, "mapping", 7))
        title = "Select filaments";
    else if (!strcmp(p, "edit"))
        title = "Filament settings";
    else if (!strcmp(p, "materials"))
        title = "Choose material";
    else if (!strcmp(p, "colors"))
        title = "Choose colour";
    else if (!strcmp(p, "refill"))
        title = "CFS preferences";
    else if (!strcmp(p, "refill_sequence"))
        title = "Auto refill sequence";
    else if (!strcmp(p, "display"))
        title = "Display & appearance";
    else if (!strcmp(p, "cartographer"))
        title = "Cartographer";
    else if (!strcmp(p, "timers"))
        title = "Light & idle timers";
    else if (!strcmp(p, "wifi"))
        title = "Wi-Fi";
    else if (!strcmp(p, "networks"))
        title = "Choose Wi-Fi";
    else if (!strcmp(p, "ethernet"))
        title = "Ethernet";
    else if (!strcmp(p, "recordings"))
        title = "Files";
    else if (!strcmp(p, "usb"))
        title = "USB drive";
    else if (!strcmp(p, "machine"))
        title = "Machine information";
    else if (!strcmp(p, "software"))
        title = software_title;
    else if (!strcmp(p, "timelapse"))
        title = "Time-lapse";
    else if (!strcmp(p, "print_watch"))
        title = "Print Watch";
    else if (!strcmp(p, "creality_bridge"))
        title = "Creality Bridge";
    else if (!strcmp(p, "update"))
        title = "Software updates";
    else if (!strcmp(p, "installed"))
        title = "Installed software";

    else if (!strcmp(p, "timezone"))
        title = "Time zone";
    else if (!strcmp(p, "restart"))
        title = "Restart";
    else if (!strcmp(p, "history"))
        title = "Status history";
    else if (!strcmp(p, "errors"))
        title = "Recent errors";
    else if (!strcmp(p, "help"))
        title = "Logs";
    else if (!strcmp(p, "objects"))
        title = "Print objects";
    else if (!strcmp(p, "language"))
        title = "Language";
    if (presentation_blocks_page(p)) {
        const PresentationPolicy *policy = presentation_policy();
        ui_header(title);
        if (!strcmp(p, "move") || !strcmp(p, "heat") || !strcmp(p, "fans") ||
            !strcmp(p, "filament") || !strcmp(p, "tune") || !strcmp(p, "calibration"))
            ui_tabs(false, p);
        center_message(policy->title, policy->detail, NULL, NULL);
        return;
    }
    char edit_title[80];
    if (!strcmp(p, "edit")) {
        snprintf(edit_title, sizeof(edit_title), !strcmp(app.selected_slot, "E") ? "%s" : "Slot %s",
                 slot_label(app.selected_slot));
        title = edit_title;
    }
    if (strcmp(p, "objects") && strcmp(p, "file") && strcmp(p, "mapping") &&
        strcmp(p, "bed_screw") && strcmp(p, "first_run") && strcmp(p, "bed_debris") &&
        strcmp(p, "failed_print") && strcmp(p, "no_extrusion") && strcmp(p, "history") &&
        strcmp(p, "errors"))
        ui_header(title);
    if (!strcmp(p, "bed_debris"))
        bed_debris_view();
    else if (!strcmp(p, "failed_print") || !strcmp(p, "no_extrusion"))
        failed_print_view(!strcmp(p, "no_extrusion"));
    else if (!strcmp(p, "first_run"))
        first_run_view();
    else if (!strcmp(p, "bed_screw"))
        bed_screw_wizard_view();
    else if (!strcmp(p, "move"))
        move_view();
    else if (!strcmp(p, "mesh"))
        mesh_view();
    else if (!strcmp(p, "heat"))
        heat_view();
    else if (!strcmp(p, "fans"))
        fans_view();
    else if (!strcmp(p, "filament"))
        filament_view();
    else if (!strcmp(p, "edit"))
        edit_view();
    else if (!strcmp(p, "materials"))
        materials_view();
    else if (!strcmp(p, "colors"))
        colors_view();
    else if (!strcmp(p, "tune"))
        tune_view();
    else if (!strcmp(p, "calibration"))
        calibration_view();
    else if (!strcmp(p, "files") || !strcmp(p, "recordings"))
        files_view(!strcmp(p, "recordings"));
    else if (!strcmp(p, "file"))
        file_view();
    else if (!strcmp(p, "mapping"))
        mapping_view();
    else if (!strcmp(p, "mapping_pick"))
        mapping_pick();
    else if (!strcmp(p, "settings"))
        settings_view();
    else if (!strcmp(p, "hardware"))
        hardware_view();
    else if (!strcmp(p, "cartographer"))
        cartographer_view();
    else if (!strcmp(p, "display"))
        display_view();
    else if (!strcmp(p, "timers"))
        timers_view();
    else if (!strcmp(p, "refill"))
        refill_view();
    else if (!strcmp(p, "refill_sequence"))
        refill_sequence();
    else if (!strcmp(p, "network"))
        network_view();
    else if (!strcmp(p, "wifi"))
        wifi_view();
    else if (!strcmp(p, "ethernet"))
        ethernet_view();
    else if (!strcmp(p, "networks"))
        wifi_networks();
    else if (!strcmp(p, "storage"))
        storage_view();
    else if (!strcmp(p, "usb"))
        usb_view();
    else if (!strcmp(p, "system"))
        system_view();
    else if (!strcmp(p, "machine"))
        machine_view();
    else if (!strcmp(p, "timezone"))
        timezone_view();
    else if (!strcmp(p, "objects"))
        objects_view();
    else if (!strcmp(p, "history"))
        history_view(false);
    else if (!strcmp(p, "errors"))
        history_view(true);
    else if (!strcmp(p, "restart")) {
        setting_action(90, "Restart Klipper", "restart:klipper");
        setting_action(90 + SETTINGS_ROW_PITCH, "Firmware restart", "restart:firmware");
        setting_action(90 + 2 * SETTINGS_ROW_PITCH, "Reboot system", "system_reboot");
    } else if (!strcmp(p, "software")) {
        software_view();
    } else if (!strcmp(p, "timelapse")) {
        timelapse_view();
    } else if (!strcmp(p, "print_watch")) {
        print_watch_view();
    } else if (!strcmp(p, "creality_bridge")) {
        creality_bridge_view();
    } else if (!strcmp(p, "update")) {
        update_view();
    } else if (!strcmp(p, "installed")) {
        software_inventory();

    } else if (!strcmp(p, "language")) {
        setting_value(90, "Language", "English");
    } else if (!strcmp(p, "help")) {
        setting_submenu(90, "Error log", "route:errors", NULL, NULL);
        setting_submenu(90 + SETTINGS_ROW_PITCH, "Status log", "route:history", NULL, NULL);
        setting_action(90 + 2 * SETTINGS_ROW_PITCH, "Export logs to USB", "export_logs");
    }
}
static double temp_value, temp_min, temp_max;
static char temp_key[40], temp_title[100];
static bool temp_draft_editor;
static void temperature_sheet(void) {
    modal_frame(temp_title, 120, 61, 560, 358, false);
    char value[40];
    snprintf(value, sizeof(value), temp_value ? "%g°C" : "Off", temp_value);
    button(app.body, "−5", 24, 92, 64, 80, "temp_delta:-5", false);
    lv_obj_t *window = button(app.body, "", 98, 92, 364, 80, "temp_input", false);
    lv_obj_set_style_bg_color(window, colour("07090c"), 0);
    centered(text(window, "Target", 0, 13, lv_obj_get_width(window), &font_ui_15, true));
    lv_point_t metrics;
    lv_txt_get_size(&metrics, value, &font_ui_25, 0, 0, 1000, LV_TEXT_FLAG_NONE);
    int x = (lv_obj_get_width(window) - metrics.x - 28) / 2;
    text(window, value, x, 36, metrics.x + 2, &font_ui_25, false);
    icon(window, "pencil", x + metrics.x + 12, 44, 16, colour("a4aebb"));
    button(app.body, "+5", 472, 92, 64, 80, "temp_delta:5", false);
    double nozzle[] = {0, 140, 220, 250}, bed[] = {0, 35, 60, 90}, chamber[] = {0, 35, 45, 50, 60},
           filament[] = {200, 220, 250, 280};
    double *presets = temp_draft_editor                 ? filament
                      : !strcmp(temp_key, "chamber")    ? chamber
                      : !strcmp(temp_key, "heater_bed") ? bed
                                                        : nozzle;
    int preset_count = presets == chamber ? 5 : 4;
    int count = 0;
    for (int i = 0; i < preset_count; i++)
        if (presets[i] >= temp_min && presets[i] <= temp_max)
            count++;
    int left = (560 - (count * 82 - 10)) / 2 - 1, index = 0;
    for (int i = 0; i < preset_count; i++) {
        if (presets[i] < temp_min || presets[i] > temp_max)
            continue;
        char a[60], label[40];
        snprintf(a, sizeof(a), "temp_draft:%g", presets[i]);
        snprintf(label, sizeof(label), presets[i] ? "%g°C" : "Off", presets[i]);
        button(app.body, label, left + index++ * 82, 186, 72, 60, a, temp_value == presets[i]);
    }
    button(app.body, "Cancel", 24, 282, 230, 56, "close", false);
    button(app.body, "Set temperature", 306, 282, 230, 56, "temp_set", true);
}
static lv_obj_t *keyboard_input;
static bool keyboard_symbols, keyboard_shift, keyboard_caps;
static uint64_t keyboard_shift_at;
static lv_obj_t *keyboard_key(const char *label, const char *action, int x, int y, int width,
                              int height, bool selected) {
    lv_obj_t *key = button_fixed(app.body, "", x, y, width, height, action, selected);
    if (!strncmp(label, "icon:", 5)) {
        icon(key, label + 5, 0, 0, 28, selected ? app.accent : colour("f0f3f7"));
        lv_obj_align(lv_obj_get_child(key, -1), LV_ALIGN_CENTER, 0, 0);
    } else {
        lv_obj_t *caption =
            text(key, label, 0, 0, width, strlen(label) == 1 ? &font_ui_24 : &font_ui_20, false);
        centered(caption);
        lv_obj_align(caption, LV_ALIGN_CENTER, 0, 0);
    }
    return key;
}
static void keyboard_draw(void) {
    modal_frame(app.keyboard_title, 0, 0, WIDTH, HEIGHT, false);
    lv_obj_set_style_radius(app.body, 0, 0);
    lv_obj_set_style_border_width(app.body, 0, 0);
    app.keyboard_visible = true;
    keyboard_input = lv_textarea_create(app.body);
    /* Single-line mode resets height to content size. Apply the final field
     * dimensions and padding afterward, keeping text clear of both borders. */
    lv_textarea_set_one_line(keyboard_input, true);
    lv_obj_set_style_text_font(keyboard_input, &font_ui_24, 0);
    lv_obj_set_style_pad_left(keyboard_input, 18, 0);
    lv_obj_set_style_pad_right(keyboard_input, !strcmp(app.keyboard_kind, "wifi") ? 92 : 18, 0);
    lv_obj_set_style_pad_top(keyboard_input, 20, 0);
    lv_obj_set_style_pad_bottom(keyboard_input, 21, 0);
    lv_obj_set_style_bg_color(keyboard_input, colour("10151c"), 0);
    lv_obj_set_style_bg_opa(keyboard_input, LV_OPA_COVER, 0);
    lv_obj_set_style_text_color(keyboard_input, colour("f0f3f7"), 0);
    lv_obj_set_style_border_color(keyboard_input, colour("596471"), 0);
    lv_obj_set_style_border_width(keyboard_input, 1, 0);
    lv_obj_set_style_radius(keyboard_input, 12, 0);
    lv_obj_set_pos(keyboard_input, 16, 70);
    lv_obj_set_size(keyboard_input, 768, 76);
    lv_textarea_set_text(keyboard_input, app.keyboard_value);
    lv_textarea_set_cursor_pos(keyboard_input, LV_TEXTAREA_CURSOR_LAST);
    lv_obj_add_state(keyboard_input, LV_STATE_FOCUSED);
    lv_obj_set_style_text_color(keyboard_input, colour("828b98"), LV_PART_TEXTAREA_PLACEHOLDER);
    lv_obj_set_style_bg_color(keyboard_input, colour("f0f3f7"), LV_PART_CURSOR);
    lv_obj_set_style_bg_opa(keyboard_input, LV_OPA_TRANSP, LV_PART_CURSOR);
    lv_obj_set_style_border_side(keyboard_input, LV_BORDER_SIDE_LEFT, LV_PART_CURSOR);
    lv_obj_set_style_border_width(keyboard_input, 2, LV_PART_CURSOR);
    lv_obj_set_style_border_color(keyboard_input, colour("f0f3f7"), LV_PART_CURSOR);
    lv_obj_set_style_width(keyboard_input, 2, LV_PART_CURSOR);
    lv_obj_set_style_anim_time(keyboard_input, 500, LV_PART_CURSOR);
    lv_textarea_set_cursor_pos(keyboard_input, LV_TEXTAREA_CURSOR_LAST);

    lv_textarea_set_password_mode(keyboard_input,
                                  !strcmp(app.keyboard_kind, "wifi") && !app.password_visible);
    if (!strcmp(app.keyboard_kind, "wifi")) {
        lv_textarea_set_placeholder_text(keyboard_input, "  Wi-Fi password");
        lv_textarea_set_max_length(keyboard_input, 63);
        lv_obj_t *eye = keyboard_key(app.password_visible ? "icon:eye" : "icon:eye-off", "key_eye",
                                     710, 76, 64, 64, false);
        lv_obj_set_style_bg_opa(eye, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(eye, 0, 0);
    }
    const char *letters[] = {"qwertyuiop", "asdfghjkl", "zxcvbnm"};
    const char *symbols[] = {"1234567890!@#$", "%^&*()-_=+[]{}", ";:~`|\\<>?/\"',."};
    for (int row = 0; row < 3; row++) {
        const char *characters = keyboard_symbols ? symbols[row] : letters[row];
        int count = strlen(characters), gap = keyboard_symbols ? 3 : 6;
        int width = (768 - (count - 1) * gap) / count;
        int start = (WIDTH - (count * width + (count - 1) * gap)) / 2;
        for (int column = 0; column < count; column++) {
            char caption[2] = {characters[column], 0}, action[20];
            if (!keyboard_symbols && keyboard_shift && caption[0] >= 'a' && caption[0] <= 'z')
                caption[0] -= 32;
            snprintf(action, sizeof(action), "key:%s", caption);
            keyboard_key(caption, action, start + column * (width + gap), 158 + row * 62, width, 56,
                         false);
        }
    }
    keyboard_key(keyboard_symbols ? "ABC" : "?123", "key_symbols", 16, 344, 112, 56, false);
    if (!keyboard_symbols) {
        lv_obj_t *shift =
            keyboard_key("icon:arrow-big-up", "key_shift", 136, 344, 112, 56, keyboard_shift);
        if (keyboard_caps) {
            lv_obj_t *line = box(shift, 42, 46, 28, 3, false);
            lv_obj_clear_flag(line, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_border_width(line, 0, 0);
            lv_obj_set_style_bg_color(line, app.accent, 0);
        }
    }
    keyboard_key("Space", "key: ", keyboard_symbols ? 136 : 256, 344, keyboard_symbols ? 524 : 404,
                 56, false);
    keyboard_key("icon:delete", "key_back", 668, 344, 116, 56, false);
    keyboard_key("Cancel", "close", 16, 412, 378, 56, false);
    keyboard_key(!strcmp(app.keyboard_kind, "wifi")        ? "Connect"
                 : !strncmp(app.keyboard_kind, "mesh_", 5) ? "Save"
                                                           : "Set colour",
                 "key_done", 406, 412, 378, 56, true);
}
void ui_keyboard(const char *title, const char *kind, const char *value) {
    snprintf(app.keyboard_title, sizeof(app.keyboard_title), "%s", title);
    snprintf(app.keyboard_kind, sizeof(app.keyboard_kind), "%s", kind);
    snprintf(app.keyboard_value, sizeof(app.keyboard_value), "%s", value);
    keyboard_symbols = keyboard_shift = keyboard_caps = false;
    keyboard_shift_at = 0;
    app.password_visible = false;
    keyboard_draw();
}
static const char *file_delete_key(const char *path) {
    if (*path && !strcmp(path, S("platform.starting_file")))
        return "delete_file_starting";
    cJSON *operation;
    cJSON_ArrayForEach(operation, J("operations")) {
        if (strcmp(jstr(operation, "action", ""), "start"))
            continue;
        cJSON *resource;
        cJSON_ArrayForEach(resource, jget(operation, "resources")) {
            const char *name = cJSON_IsString(resource) ? resource->valuestring : "";
            if (!strncmp(name, "file:", 5) && !strcmp(path, name + 5))
                return "delete_file_starting";
        }
    }
    return *path && !strcmp(path, S("status.print_stats.filename")) ? "delete_file_current"
                                                                    : "delete_file";
}

bool views_control_key(const char *action, char *key, size_t size) {
    const char *a = !strcmp(action, "confirmed") ? app.confirm : action;
    if (!strcmp(a, "route:hardware") || !strcmp(a, "route:cartographer") ||
        (!strncmp(a, "hardware_preview:", 17) && strcmp(a, "hardware_preview:cancel")) ||
        !strncmp(a, "hardware_offset:", 16) ||
        (!strcmp(a, "number:Set") && !strcmp(app.number_kind, "hardware_offset"))) {
        snprintf(key, size, "hardware_settings");
        return true;
    }
    if (!strcmp(a, "route:update") || !strcmp(a, "update_automatic") ||
        !strcmp(a, "update_channel") || !strcmp(a, "update_channel_unlock") ||
        !strncmp(a, "update_channel:", 15) || !strcmp(a, "update_install") ||
        !strcmp(a, "update_confirm") || !strcmp(a, "update_review") || !strcmp(a, "update_check") ||
        !strcmp(a, "update_details")) {
        snprintf(key, size, "software_updates");
        return true;
    }
    if (!strcmp(a, "route:refill")) {
        snprintf(key, size, "cfs_settings");
        return true;
    }
    if (mesh_control_key(a, key, size))
        return true;
    if (!strncmp(a, "file_open:", 10))
        a += 10;
    else if (!strncmp(a, "file_delete:", 12)) {
        cJSON *r = cJSON_Parse(a + 12);
        snprintf(key, size, "%s",
                 !strcmp(jstr(r, "action", ""), "delete_recording") ? "delete_recording"
                                                                    : "delete_file");
        if (!strcmp(key, "delete_file"))
            snprintf(key, size, "%s", file_delete_key(jstr(r, "path", "")));
        cJSON_Delete(r);
        return true;
    }
    if (*a == '{') {
        cJSON *r = cJSON_Parse(a);
        if (!r)
            return false;
        const char *name = jstr(r, "action", "");
        /* A reserved wizard session validates its own continuation tokens.
         * The start-operation availability key must not block Next/Check/Cancel. */
        if (!strcmp(name, "screw_wizard")) {
            const char *verb = jstr(r, "verb", "");
            if (!strcmp(verb, "next") || !strcmp(verb, "check") || !strcmp(verb, "trial") ||
                !strcmp(verb, "finish") || !strcmp(verb, "cancel")) {
                cJSON_Delete(r);
                return false;
            }
        }
        const char *arg =
            !strcmp(name, "temperature")                          ? jstr(r, "heater", "")
            : !strcmp(name, "fan")                                ? jstr(r, "fan", "")
            : (!strcmp(name, "jog") || !strcmp(name, "position")) ? jstr(r, "axis", "")
            : !strcmp(name, "preference")                         ? jstr(r, "key", "")
            : !strcmp(name, "tune") &&
                    (!strcmp(jstr(r, "key", ""), "z") || !strcmp(jstr(r, "key", ""), "z_offset"))
                ? jstr(r, "key", "")
                : "";
        snprintf(key, size, *arg ? "%s:%s" : "%s", name, arg);
        if (!strcmp(name, "delete_file"))
            snprintf(key, size, "%s", file_delete_key(jstr(r, "path", "")));
        cJSON_Delete(r);
        return *key != 0;
    }
    if (!strncmp(a, "step:", 5) || !strcmp(a, "open_files")) {
        snprintf(key, size, "%s", !strcmp(a, "open_files") ? "home_files" : "move_step");
        return true;
    }
    if (!strncmp(a, "jog:", 4) || !strncmp(a, "position:", 9)) {
        bool jog = !strncmp(a, "jog:", 4);
        snprintf(key, size, "%s:%c", jog ? "jog" : "position", a[jog ? 4 : 9]);
        return true;
    }
    if (!strncmp(a, "tune:z:", 7) || !strcmp(a, "tune_input:z_offset")) {
        snprintf(key, size, "%s", !strncmp(a, "tune:z:", 7) ? "tune:z" : "tune:z_offset");
        return true;
    }
    if (!strncmp(a, "temperature:", 12) || !strncmp(a, "fan:", 4)) {
        snprintf(key, size, "%s", a);
        return true;
    }
    if (!strcmp(a, "key_done") && !strcmp(app.keyboard_kind, "wifi")) {
        snprintf(key, size, "wifi_join");
        return true;
    }
    if (!strcmp(a, "route:materials") || !strcmp(a, "route:colors") || !strcmp(a, "color_hex") ||
        !strncmp(a, "material:", 9) || !strncmp(a, "color:", 6) ||
        (!strcmp(a, "key_done") && !strcmp(app.keyboard_kind, "color"))) {
        snprintf(key, size, "slot_save");
        return true;
    }
    if (!strcmp(a, "temp_set") || !strcmp(a, "temp_input") || !strncmp(a, "temp_delta:", 11) ||
        !strncmp(a, "temp_draft:", 11)) {
        if (temp_draft_editor)
            snprintf(key, size, "slot_save");
        else
            snprintf(key, size, "temperature:%s", temp_key);
        return true;
    }
    if (!strcmp(a, "number:Set")) {
        if (!strcmp(app.number_kind, "hardware_offset"))
            return false;
        if (!strcmp(app.number_kind, "screw_temperature"))
            return false;
        if (!strcmp(app.number_kind, "temperature")) {
            snprintf(key, size, "temperature:%s", app.number_key);
            return true;
        }
        if (!strcmp(app.number_kind, "position"))
            snprintf(key, size, "position:%s", app.number_key);
        else if (!strcmp(app.number_kind, "tune") && !strcmp(app.number_key, "z_offset"))
            snprintf(key, size, "tune:z_offset");
        else
            snprintf(key, size, "%s", !strcmp(app.number_kind, "draft") ? "slot_save" : "tune");
        return true;
    }
    if (!strncmp(a, "restart:", 8)) {
        snprintf(key, size, "%s", !strcmp(a + 8, "firmware") ? "firmware_restart" : "restart");
        return true;
    }
    if (!strcmp(a, "calibrate:setup")) {
        snprintf(key, size, "first_run_restart");
        return true;
    }
    if (!strcmp(a, "calibrate:save") || !strcmp(a, "screw:open")) {
        snprintf(key, size, "%s", !strcmp(a, "screw:open") ? "screw_wizard" : "save_config");
        return true;
    }
    const char *pairs[][2] = {
        {"jog:", "jog"},         {"position:", "position"},   {"rfid_refresh:", "rfid_refresh"},
        {"extrude:", "extrude"}, {"calibrate:", "calibrate"}, {"tune:", "tune"},
        {"tune_input:", "tune"}};
    for (unsigned i = 0; i < sizeof(pairs) / sizeof(pairs[0]); i++)
        if (!strncmp(a, pairs[i][0], strlen(pairs[i][0]))) {
            snprintf(key, size, "%s", pairs[i][1]);
            return true;
        }
    const char *names[][2] = {{"cartographer_toggle", "cartographer"},
                              {"dxc2_toggle", "dxc2"},
                              {"micro_swiss_toggle", "micro_swiss"},
                              {"usb_format", "usb_format"},
                              {"load", "load"},
                              {"unload", "unload"},
                              {"edit_slot", "slot_save"},
                              {"reset_spool", "slot_clear"},
                              {"save_slot", "slot_save"},
                              {"draft_temperature", "slot_save"},
                              {"motor_toggle", "motors"},
                              {"start_print", "start"},
                              {"review_mapping", "review_mapping"},
                              {"calibrate_before", "review_mapping"},
                              {"delete_file", "delete_file"},
                              {"cancel_print", "cancel"},
                              {"system_reboot", "system_reboot"},
                              {"exclude", "exclude"},
                              {"scan_wifi", "wifi_scan"},
                              {"timezone_apply", "timezone"},
                              {"timelapse_on", "timelapse"},
                              {"timelapse_off", "timelapse"},
                              {"toggle_opening", "timelapse"},
                              {"toggle_timelapse", "timelapse"}};
    for (unsigned i = 0; i < sizeof(names) / sizeof(names[0]); i++)
        if (!strcmp(a, names[i][0])) {
            snprintf(key, size, "%s", names[i][1]);
            return true;
        }
    return false;
}
static void bridge_registration_action(const char *action) {
    if (!bridge_running() || !bridge_switches())
        return;
    if (!strcmp(action, "bridge_print_help")) {
        software_message("Creality Print",
                         "Turn on Creality Print to connect to this printer from a computer on the "
                         "same local network.\n\n"
                         "You can print locally without a Creality Cloud account.");
        return;
    }
    const char *instructions = "In the Creality Cloud app, tap Add Device.\n"
                               "Choose Raspberry Pi and download the key.\n\n"
                               "Save one .tk file beside creality-bridge.cfg in\n"
                               "printer_data/config/k2-unlocked-services/";
    if (!strcmp(action, "bridge_registration_help")) {
        const char *saved = "This printer is registered. Turn on Creality Cloud for remote "
                            "access.\n\nTurning it off keeps your registration.";
        software_message("Creality Cloud registration",
                         B("software_controls.bridge.registration.registered") ? saved
                                                                               : instructions);
        return;
    }
    if (bridge_busy() || !cJSON_IsBool(J("software_controls.bridge.registration.registered")))
        return;
    if (B("software_controls.bridge.registration.registered")) {
        if (!strcmp(action, "bridge_delete"))
            confirmed("Remove the saved Cloud credentials from this printer?\n\n"
                      "Your Cloud account and local Creality Print settings will stay the same.",
                      request("bridge_delete"));
        return;
    }
    if (!strcmp(action, "bridge_register"))
        simple("bridge_register");
}

static void bridge_feature_toggle(bool cloud) {
    if (!bridge_running() || !bridge_switches() || bridge_busy())
        return;
    if (cloud && !B("software_controls.bridge.registration.registered")) {
        software_message(
            "Creality Cloud",
            "Register this printer with Creality Cloud before turning on Cloud access.");
        return;
    }
    cJSON *r = request(cloud ? "bridge_cloud_set" : "bridge_print_set");
    bool enabled = cloud ? B("software_controls.bridge.cloud_enabled")
                         : B("software_controls.bridge.print_enabled");
    cJSON_AddBoolToObject(r, "enabled", !enabled);
    ui_send(r);
}

void views_action(const char *a) {
    if (!strcmp(a, "failed_print_continue") || !strcmp(a, "failed_print_cancel")) {
        cJSON *prompt = J("gcode_prompt");
        int index = failed_print_button(
            prompt, !strcmp(a, "failed_print_continue") ? "RESUME" : "CANCEL_PRINT");
        if (index < 0 || jbool(prompt, "busy", false))
            return;
        cJSON *r = request("gcode_prompt_button");
        cJSON_AddNumberToObject(r, "id", jnum(prompt, "id", 0));
        cJSON_AddNumberToObject(r, "index", index);
        if (!strcmp(a, "failed_print_cancel")) {
            char *command = encode(r);
            ui_confirm("Cancel this print?", command);
            free(command);
        } else
            ui_send(r);
        return;
    }
    if (!strncmp(a, "gcode_prompt_button:", 20)) {
        cJSON *prompt = J("gcode_prompt");
        if (prompt && !jbool(prompt, "busy", false)) {
            cJSON *r = request("gcode_prompt_button");
            cJSON_AddNumberToObject(r, "id", jnum(prompt, "id", 0));
            cJSON_AddNumberToObject(r, "index", atoi(a + 20));
            ui_send(r);
        }
        return;
    }
    if (!strncmp(a, "error_event:", 12)) {
        uint64_t id = strtoull(a + 12, NULL, 10);
        cJSON *event;
        cJSON_ArrayForEach(event, J("events")) {
            if ((uint64_t)jnum(event, "id", 0) == id && jbool(event, "fault", false)) {
                ui_notice(jstr(event, "title", "Printer error"), jstr(event, "detail", ""));
                break;
            }
        }
        return;
    }
    if (!strcmp(a, "bridge_print_help") || !strcmp(a, "bridge_registration_help") ||
        !strcmp(a, "bridge_register") || !strcmp(a, "bridge_delete")) {
        bridge_registration_action(a);
        return;
    }
    if (!strcmp(a, "bridge_print_toggle") || !strcmp(a, "bridge_cloud_toggle")) {
        bridge_feature_toggle(!strcmp(a, "bridge_cloud_toggle"));
        return;
    }
    if (!strcmp(a, "bridge_toggle")) {
        if (B("software_controls.bridge.available") && !bridge_busy()) {
            cJSON *r = request("bridge_set");
            cJSON_AddBoolToObject(r, "enabled", !B("software_controls.bridge.enabled"));
            ui_send(r);
        }
        return;
    }
    if (!strcmp(a, "ssh_toggle")) {
        if (B("software_controls.ssh.available") && !B("software_controls.ssh.pending")) {
            cJSON *r = request("ssh_set");
            cJSON_AddBoolToObject(r, "enabled", !B("software_controls.ssh.running"));
            ui_send(r);
        }
        return;
    }
    if (!strcmp(a, "bed_debris_toggle") || !strcmp(a, "failed_print_toggle") ||
        !strcmp(a, "no_extrusion_toggle")) {
        const char *feature = !strcmp(a, "bed_debris_toggle")     ? "bed_debris"
                              : !strcmp(a, "failed_print_toggle") ? "failed_print"
                                                                  : "no_extrusion";
        char available[64], pending[64], enabled[64];
        snprintf(available, sizeof(available), "software_controls.%s.available", feature);
        snprintf(pending, sizeof(pending), "software_controls.%s.pending", feature);
        snprintf(enabled, sizeof(enabled), "software_controls.%s.enabled", feature);
        if (B(available) && !B(pending)) {
            cJSON *r = request("print_watch_set");
            cJSON_AddStringToObject(r, "feature", feature);
            cJSON_AddBoolToObject(r, "enabled", !B(enabled));
            ui_send(r);
        }
        return;
    }
    if (!strcmp(a, "bridge_help")) {
        software_message("Creality Bridge",
                         "Creality Bridge connects your printer to Creality Print, Creality Cloud, "
                         "or both.\n\nUse Creality Print to monitor and control your printer from "
                         "a local computer, or use the Creality Cloud mobile app or website to "
                         "do it remotely.");
        return;
    }
    if (!strcmp(a, "opening_help")) {
        software_message("K2 Unlocked opening",
                         "Each video starts with a one-second K2 Unlocked intro. Turn this off if "
                         "you prefer your time-lapses without it.\n\n"
                         "If you share a clip on social media, I'd love it if you kept the intro. "
                         "It helps others discover K2 Unlocked.");
        return;
    }
    if (!strcmp(a, "timelapse_help")) {
        software_message("Time-lapse",
                         "Record time-lapse videos of your prints with the printer camera.");
        return;
    }
    if (!strcmp(a, "ssh_help")) {
        software_message("SSH access", "Username: root\nDefault password: k2unlocked\n\n"
                                       "Change the default password the next time you "
                                       "connect to the printer over SSH.");
        return;
    }
    if (!strcmp(a, "foreign_object_help")) {
        software_message("Foreign object detection",
                         "Checks the bed during Z homing. Already-homed prints can skip this "
                         "check. Clear the bed before every print. Use good lighting. "
                         "Reflective plates can reduce accuracy.\n\n"
                         "Help improve it by uploading photos of debris or leftover prints "
                         "on the bed at https://k2unlocked.org/");
        return;
    }
    if (!strcmp(a, "no_extrusion_help")) {
        software_message(
            "Extrusion failure detection",
            "Works only with CFS. If the CFS feeds less filament than expected "
            "for long enough, Print Watch pauses the print so you can check whether the "
            "nozzle or extruder is clogged.");
        return;
    }
    if (!strcmp(a, "failed_print_help")) {
        software_message("Failed print detection",
                         "Early experimental alpha. Looks for detached prints and tangled "
                         "filament while printing. It may miss failures.\n\n"
                         "Help improve it: upload failed-print photos or time-lapses at "
                         "https://k2unlocked.org/");
        return;
    }
    if (!strcmp(a, "boot_help")) {
        software_message(
            "Boot firmware",
            "Choose which firmware starts the next time you turn on or restart the printer. "
            "Saving this setting leaves the printer running.\n\n"
            "Guides: k2unlocked.org");
        return;
    }
    if (!strcmp(a, "boot_select:unlocked") || !strcmp(a, "boot_select:creality")) {
        const char *id = a + strlen("boot_select:");
        if (boot_ready() && strcmp(id, S("boot_firmware.id"))) {
            cJSON *r = request("boot_set");
            cJSON_AddStringToObject(r, "id", id);
            ui_send(r);
        }
        return;
    }
    if (!strncmp(a, "webui_select:", 13)) {
        if (B("software_controls.webui.available") && !B("software_controls.webui.pending")) {
            cJSON *r = request("webui_set");
            cJSON_AddStringToObject(r, "id", a + 13);
            ui_send(r);
        }
        return;
    }
    if (!strcmp(a, "webui_help")) {
        software_message("WebUI", "Choose what is available on http://printerIP.\n\n"
                                  "Fluidd is always available at :4408.\n"
                                  "Mainsail is always available at :4409.");
        return;
    }
    if (software_action(a))
        return;
    if (cartographer_action(a))
        return;
    if (mesh_action(a))
        return;
    if (!strncmp(a, "timezone_pick:", 14)) {
        cJSON *zone;
        cJSON_ArrayForEach(zone, J("timezone_presets")) {
            if (!strcmp(jstr(zone, "id", ""), a + 14)) {
                snprintf(app.timezone_draft, sizeof(app.timezone_draft), "%s", a + 14);
                app.dirty = true;
                break;
            }
        }
    } else if (!strcmp(a, "timezone_apply")) {
        const char *current = S("platform.timezone");
        if (*app.timezone_draft && strcmp(app.timezone_draft, current)) {
            cJSON *r = request("timezone");
            cJSON_AddStringToObject(r, "name", app.timezone_draft);
            ui_send(r);
        }
    } else if (!strncmp(a, "extrude:", 8)) {
        cJSON *r = request("extrude");
        cJSON_AddNumberToObject(r, "value", app.step * strtod(a + 8, NULL));
        ui_send(r);
    } else if (!strncmp(a, "step:", 5)) {
        app.step = strtod(a + 5, NULL);
        app.dirty = true;
    } else if (!strncmp(a, "jog:", 4)) {
        char axis = a[4];
        double sign = strtod(a + 6, NULL);
        cJSON *r = request("jog");
        char key[2] = {axis, 0};
        cJSON_AddStringToObject(r, "axis", key);
        cJSON_AddNumberToObject(r, "value", app.step * sign);
        ui_send(r);
    } else if (!strncmp(a, "position:", 9)) {
        position_editor(a[9]);
    } else if (!strncmp(a, "temperature:", 12)) {
        temp_draft_editor = false;
        const char *key = a + 12;
        cJSON *h;
        cJSON_ArrayForEach(h, J("heaters")) if (!strcmp(jstr(h, "key", ""), key)) {
            cJSON *limits = cJSON_GetObjectItemCaseSensitive(h, "limits");
            if (!cJSON_IsObject(limits)) {
                ui_notice("Temperature control unavailable",
                          "Configured limits could not be read.");
                return;
            }
            snprintf(temp_title, sizeof(temp_title), "%s temperature", jstr(h, "label", "Heater"));
            snprintf(temp_key, sizeof(temp_key), "%s", key);
            temp_min = jnum(limits, "minimum", 0);
            temp_max = jnum(limits, "maximum", 0);
            temp_value = jnum(h, "target", 0);
            temperature_sheet();
            break;
        }
    } else if (!strncmp(a, "temp_delta:", 11)) {
        temp_value = fmax(temp_min, fmin(temp_max, temp_value + strtod(a + 11, NULL)));
        temperature_sheet();
    } else if (!strncmp(a, "temp_draft:", 11)) {
        temp_value = strtod(a + 11, NULL);
        temperature_sheet();
    } else if (!strcmp(a, "temp_input"))
        ui_number(temp_title, temp_draft_editor ? "draft" : "temperature", temp_key, temp_value,
                  temp_min, temp_max);
    else if (!strcmp(a, "temp_set")) {
        close_modal();
        if (temp_draft_editor) {
            cJSON_DeleteItemFromObject(app.draft, "nozzle_temp");
            cJSON_AddNumberToObject(app.draft, "nozzle_temp", temp_value);
            app.edit_dirty = true;
            app.dirty = true;
            return;
        }
        cJSON *r = request("temperature");
        cJSON_AddStringToObject(r, "heater", temp_key);
        cJSON_AddNumberToObject(r, "value", temp_value);
        ui_send(r);
    } else if (!strncmp(a, "slot:", 5)) {
        snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", a + 5);
        app.dirty = true;
    } else if (!strncmp(a, "rfid_refresh:", 13)) {
        cJSON *r = request("rfid_refresh");
        cJSON_AddStringToObject(r, "slot", a + 13);
        ui_send(r);
    } else if (!strcmp(a, "reset_spool")) {
        cJSON *clear = request("slot_clear");
        cJSON_AddStringToObject(clear, "slot", app.selected_slot);
        confirmed("Resets saved filament details. Filament is not unloaded.", clear);
    } else if (!strcmp(a, "edit_slot") || !strcmp(a, "rfid_details")) {
        cJSON_Delete(app.draft);
        app.draft = cJSON_Duplicate(slot_record(app.selected_slot), true);
        if (!app.draft)
            app.draft = cJSON_CreateObject();
        app.edit_dirty = false;
        ui_route("edit", false);
    } else if (!strcmp(a, "cancel_edit")) {
        if (app.edit_dirty) {
            snprintf(app.pending_route, sizeof(app.pending_route), "filament");
            ui_confirm("Discard unsaved filament changes?", "discard");
        } else
            ui_route("filament", false);
    } else if (!strcmp(a, "save_slot")) {
        cJSON *r = request("slot_save");
        cJSON_AddStringToObject(r, "slot", app.selected_slot);
        cJSON_AddItemToObject(r, "record", cJSON_Duplicate(app.draft, true));
        ui_send(r);
    } else if (!strncmp(a, "filter:", 7)) {
        snprintf(app.filter, sizeof(app.filter), "%s", a + 7);
        app.dirty = true;
    } else if (!strncmp(a, "material:", 9)) {
        cJSON *material = cJSON_Parse(a + 9);
        if (material) {
            const char *fields[] = {"id", "name", "type", "nozzle_temp"};
            for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); i++) {
                cJSON *v = cJSON_GetObjectItemCaseSensitive(material, fields[i]);
                if (v) {
                    cJSON_DeleteItemFromObject(app.draft, fields[i]);
                    cJSON_AddItemToObject(app.draft, fields[i], cJSON_Duplicate(v, true));
                }
            }
            cJSON_Delete(material);
            app.edit_dirty = true;
            ui_route("edit", false);
        }
    } else if (!strncmp(a, "color:", 6)) {
        cJSON_DeleteItemFromObject(app.draft, "color");
        cJSON_AddStringToObject(app.draft, "color", a + 6);
        app.edit_dirty = true;
        ui_route("edit", false);
    } else if (!strcmp(a, "color_hex"))
        ui_keyboard("Hex colour", "color", jstr(app.draft, "color", ""));
    else if (!strcmp(a, "draft_temperature")) {
        cJSON *settings = J("settings.extruder");
        double min = fmax(0, jnum(settings, "min_extrude_temp", 0)),
               max = jnum(settings, "max_temp", 0);
        if (max < min) {
            ui_notice("Temperature unavailable", "Configured limits could not be read.");
            return;
        }
        temp_draft_editor = true;
        snprintf(temp_title, sizeof(temp_title), "Nozzle temperature");
        snprintf(temp_key, sizeof(temp_key), "extruder");
        temp_value = jnum(app.draft, "nozzle_temp", min);
        temp_min = min;
        temp_max = max;
        temperature_sheet();
    } else if (!strcmp(a, "load")) {
        if (!strcmp(app.selected_slot, "E") &&
            !B("status.filament_switch_sensor filament_sensor.filament_detected") &&
            !*S("status.k2_cfs.active_slot")) {
            cJSON *r = request("load");
            cJSON_AddStringToObject(r, "slot", "E");
            cJSON_AddBoolToObject(r, "inserted", true);
            confirmed("Insert the filament through the PTFE tube or directly into the extruder "
                      "until it reaches the filament sensor.",
                      r);
        } else {
            cJSON *r = request("load");
            cJSON_AddStringToObject(r, "slot", app.selected_slot);
            ui_send(r);
        }
    } else if (!strcmp(a, "home_filament_strip")) {
        ui_route("filament", false);
    } else if (!strcmp(a, "home_history")) {
        ui_route("history", false);
    } else if (!strcmp(a, "home_fans")) {
        ui_route("fans", false);
    } else if (!strcmp(a, "unload")) {
        simple("unload");
    } else if (!strcmp(a, "cancel_print"))
        confirmed("Stop this print? It cannot be resumed afterward.", request("cancel"));
    else if (!strncmp(a, "tune:", 5)) {
        const char *p = strchr(a + 5, ':');
        if (!p)
            return;
        char key[20];
        snprintf(key, sizeof(key), "%.*s", (int)(p - a - 5), a + 5);
        cJSON *r = request("tune");
        cJSON_AddStringToObject(r, "key", key);
        cJSON_AddNumberToObject(r, "value", strtod(p + 1, NULL));
        ui_send(r);
    } else if (!strncmp(a, "tune_input:", 11)) {
        const char *key = a + 11;
        if (!strcmp(key, "z_offset")) {
            double current = N("status.gcode_move.homing_origin.2");
            ui_number("Z offset", "tune", key, current, current - .1, current + .1);
        } else {
            char max_path[80];
            snprintf(max_path, sizeof(max_path), "tune_limits.%s.maximum", key);
            ui_number(!strcmp(key, "speed") ? "Print speed" : "Flow ratio", "tune", key,
                      jnum(app.data,
                           !strcmp(key, "speed") ? "status.gcode_move.speed_factor"
                                                 : "status.gcode_move.extrude_factor",
                           1) *
                          100,
                      1, jnum(app.data, max_path, 200));
        }
    } else if (!strncmp(a, "calibrate:", 10)) {
        if (!strcmp(a + 10, "save")) {
            confirmed("Save pending calibration changes without restarting Klipper?",
                      request("save_config"));
            return;
        }
        cJSON *r = request("calibrate");
        cJSON_AddStringToObject(r, "kind", a + 10);
        confirmed("Make sure the bed is clean and the build plate is installed. Start calibration?",
                  r);
    } else if (!strcmp(a, "system_reboot")) {
        const char *firmware = boot_firmware_name();
        char message[160];
        if (firmware)
            snprintf(message, sizeof(message),
                     "The entire printer will reboot.\n\nThe default boot firmware is %s.",
                     firmware);
        else
            snprintf(message, sizeof(message),
                     "The entire printer will reboot.\n\nThe default boot firmware could not be "
                     "verified.");
        confirmed(message, request("system_reboot"));
    } else if (!strncmp(a, "restart:", 8)) {
        bool firmware = !strcmp(a + 8, "firmware");
        confirmed(firmware
                      ? "Klipper and the connected controllers will restart. Any current print "
                        "will fail and cannot be resumed."
                      : "Any current print will fail and cannot be resumed.",
                  request(firmware ? "firmware_restart" : "restart"));
    } else if (!strcmp(a, "open_files") || !strncmp(a, "files:", 6)) {
        ui_route("files", false);
    } else if (!strncmp(a, "file_open:", 10)) {
        cJSON *request = cJSON_Parse(a + 10);
        const char *selected = jstr(request, "path", "");
        snprintf(app.file, sizeof(app.file), "%s", selected);
        app.preview_waiting = true;
        if (!app.fixture) {
            unsigned previous = N("file_read.preview_id");
            if (previous > app.preview_id)
                app.preview_id = previous;
            cJSON_AddNumberToObject(request, "preview_id", ++app.preview_id);
        }
        ui_send(request);
        ui_route("file", false);
    } else if (!strncmp(a, "file_delete:", 12)) {
        cJSON *r = cJSON_Parse(a + 12);
        if (r) {
            if (!strcmp(jstr(r, "action", ""), "file"))
                cJSON_SetValuestring(cJSON_GetObjectItemCaseSensitive(r, "action"), "delete_file");
            char message[1200];
            snprintf(message, sizeof(message), "Delete %s? This cannot be undone.",
                     jstr(r, "path", ""));
            confirmed(message, r);
        }
    } else if (!strcmp(a, "calibrate_before")) {
        calibrate_before = !calibrate_before;
        app.dirty = true;
    } else if (!strcmp(a, "review_mapping")) {
        if (strcmp(app.mapping_file, S("file"))) {
            cJSON_Delete(app.mapping);
            app.mapping = cJSON_Duplicate(J("metadata.suggested_mapping"), true);
            if (!app.mapping)
                app.mapping = cJSON_CreateObject();
            snprintf(app.mapping_file, sizeof(app.mapping_file), "%s", S("file"));
        }
        ui_route("mapping", false);
    } else if (!strncmp(a, "mapping_pick:", 13)) {
        snprintf(app.mapping_tool, sizeof(app.mapping_tool), "%s", a + 13);
        ui_route("mapping_pick", false);
    } else if (!strncmp(a, "mapping_set:", 12)) {
        if (!known_slot(slot_record(a + 12)) ||
            !compatible_material(mapping_filament(), slot_record(a + 12)))
            return;
        cJSON_DeleteItemFromObject(app.mapping, app.mapping_tool);
        cJSON_AddStringToObject(app.mapping, app.mapping_tool, a + 12);
        ui_route("mapping", true);
    } else if (!strcmp(a, "motor_toggle")) {
        bool enabled = motors_locked();
        cJSON *r = request("motors");
        cJSON_AddBoolToObject(r, "enable", !enabled);
        if (enabled)
            confirmed("The bed may move under its own weight.", r);
        else
            ui_send(r);
    } else if (!strcmp(a, "start_print")) {
        bool direct = direct_spool_print();
        if (!direct && !mapping_ready())
            return;
        cJSON *r = request("start");
        cJSON_AddStringToObject(r, "path", app.file);
        if (!direct)
            cJSON_AddItemToObject(r, "mapping", cJSON_Duplicate(app.mapping, true));
        cJSON_AddBoolToObject(r, "calibrate", B("calibrate_before_print") && calibrate_before);
        ui_send(r);
    } else if (!strcmp(a, "scan_wifi")) {
        simple("wifi_scan");
        ui_route("networks", false);
    } else if (!strncmp(a, "wifi_select:", 12)) {
        cJSON *r = cJSON_Parse(a + 12);
        if (!r)
            return;
        snprintf(app.keyboard_title, sizeof(app.keyboard_title), "%s", jstr(r, "ssid", ""));
        if (jbool(r, "secured", false)) {
            char ssid[100];
            snprintf(ssid, sizeof(ssid), "%s", app.keyboard_title);
            ui_keyboard(ssid, "wifi", "");
        } else {
            cJSON *request_value = request("wifi_join");
            cJSON_AddStringToObject(request_value, "ssid", jstr(r, "ssid", ""));
            cJSON_AddStringToObject(request_value, "password", "");
            confirmed("Join this open Wi-Fi network?", request_value);
        }
        cJSON_Delete(r);
    } else if (!strncmp(a, "key:", 4)) {
        size_t limit = !strcmp(app.keyboard_kind, "wifi") ? 63 : sizeof(app.keyboard_value) - 2;
        if (strlen(app.keyboard_value) + strlen(a + 4) <= limit)
            strcat(app.keyboard_value, a + 4);
        lv_textarea_set_text(keyboard_input, app.keyboard_value);
        lv_textarea_set_cursor_pos(keyboard_input, LV_TEXTAREA_CURSOR_LAST);
        if (!keyboard_symbols && keyboard_shift && !keyboard_caps && isalpha((unsigned char)a[4])) {
            keyboard_shift = false;
            keyboard_draw();
        }
    } else if (!strcmp(a, "key_back")) {
        size_t n = strlen(app.keyboard_value);
        if (n)
            app.keyboard_value[n - 1] = 0;
        lv_textarea_set_text(keyboard_input, app.keyboard_value);
    } else if (!strcmp(a, "key_symbols")) {
        keyboard_symbols = !keyboard_symbols;
        keyboard_draw();
    } else if (!strcmp(a, "key_shift")) {
        uint64_t now = platform_millis();
        if (keyboard_caps)
            keyboard_caps = keyboard_shift = false;
        else if (keyboard_shift && now - keyboard_shift_at <= 400)
            keyboard_caps = true;
        else
            keyboard_shift = !keyboard_shift;
        keyboard_shift_at = now;
        keyboard_draw();
    } else if (!strcmp(a, "key_eye")) {
        app.password_visible = !app.password_visible;
        keyboard_draw();
    } else if (!strcmp(a, "key_done")) {
        close_modal();
        if (!strcmp(app.keyboard_kind, "wifi")) {
            app.wifi_joining = true;
            snprintf(app.wifi_ssid, sizeof(app.wifi_ssid), "%s", app.keyboard_title);
            cJSON *r = request("wifi_join");
            cJSON_AddStringToObject(r, "ssid", app.keyboard_title);
            cJSON_AddStringToObject(r, "password", app.keyboard_value);
            ui_send(r);
            ui_route("wifi", false);
        } else if (!strcmp(app.keyboard_kind, "color")) {
            const char *hex = app.keyboard_value;
            if (*hex == '#')
                hex++;
            char *end = NULL;
            if (strlen(hex) != 6) {
                ui_notice("Invalid colour", "Use six hexadecimal digits.");
                return;
            }
            strtoul(hex, &end, 16);
            if (*end) {
                ui_notice("Invalid colour", "Use six hexadecimal digits.");
                return;
            }
            cJSON_DeleteItemFromObject(app.draft, "color");
            cJSON_AddStringToObject(app.draft, "color", hex);
            app.edit_dirty = true;
            ui_route("edit", false);
        }
    } else if (!strcmp(a, "toggle_opening")) {
        if (B("platform.timelapse.enabled") && cJSON_IsBool(J("platform.timelapse.add_opening"))) {
            cJSON *r = request("timelapse");
            cJSON_AddBoolToObject(r, "add_opening", !B("platform.timelapse.add_opening"));
            ui_send(r);
        }
    } else if (!strcmp(a, "toggle_timelapse") || !strcmp(a, "timelapse_on") ||
               !strcmp(a, "timelapse_off")) {
        cJSON *r = request("timelapse");
        cJSON_AddBoolToObject(r, "enabled",
                              !strcmp(a, "toggle_timelapse") ? !B("platform.timelapse.enabled")
                                                             : !strcmp(a, "timelapse_on"));
        ui_send(r);
    } else if (!strcmp(a, "export_logs")) {
        cJSON *r = request("export");
        cJSON_AddStringToObject(r, "kind", "logs");
        ui_send(r);
    } else if (!strcmp(a, "usb_format"))
        confirmed("Erase every file on the connected USB drive?", request("usb_format"));
    else if (!strncmp(a, "unit:", 5)) {
        snprintf(app.cfs_unit, sizeof(app.cfs_unit), "%s", a + 5);
        cJSON *record;
        cJSON_ArrayForEach(record, J("slots")) {
            const char *slot = jstr(record, "slot", "");
            size_t n = strlen(slot);
            char group[16];
            if (!n || !strcmp(slot, "E"))
                continue;
            snprintf(group, sizeof(group), "%.*s", n > 1 ? (int)n - 1 : 1, n > 1 ? slot : "1");
            if (!strcmp(group, app.cfs_unit)) {
                snprintf(app.selected_slot, sizeof(app.selected_slot), "%s", slot);
                break;
            }
        }
        app.dirty = true;
    } else if (!strncmp(a, "zoom:", 5)) {
        if (!strcmp(a + 5, "fit")) {
            app.zoom = 1;
            app.plate_x = app.plate_y = 0;
        } else if (!strcmp(a + 5, "in"))
            app.zoom = fmin(8, app.zoom * 2);
        else
            app.zoom = fmax(1, app.zoom / 2);
        app.dirty = true;
    } else if (!strcmp(a, "exclude")) {
        if (!cJSON_GetArraySize(app.object_selection))
            return;
        bool last = selection_excludes_last_object();
        cJSON *r = request(last ? "cancel" : "exclude");
        cJSON_AddItemToObject(r, last ? "exclude_names" : "names",
                              cJSON_Duplicate(app.object_selection, true));
        if (last) {
            cJSON_AddStringToObject(r, "filename", S("status.print_stats.filename"));
            confirmed("This is the last object. Excluding it will cancel the print.", r);
        } else {
            confirmed("Skip the selected objects for the rest of this print?", r);
        }
    } else if (!strncmp(a, "filament_notice:", 16)) {
        if (B("first_run.required") || presentation_cfs_startup() != CFS_NONE)
            return;
        cJSON *payload = cJSON_Parse(a + 16);
        const char *slot = jstr(payload, "slot", "");
        cJSON *r = request("ack");
        cJSON_AddNumberToObject(r, "id", jnum(payload, "id", 0));
        ui_send(r);
        close_modal();
        if (slot_record(slot)) {
            snprintf(app.notice_slot, sizeof(app.notice_slot), "%s", slot);
            ui_route("edit", false);
            app.dirty = true;
        }
        cJSON_Delete(payload);
    } else if (!strncmp(a, "notice_ack:", 11)) {
        cJSON *r = request("ack");
        cJSON_AddNumberToObject(r, "id", strtod(a + 11, NULL));
        ui_send(r);
        close_modal();

    } else if (!strcmp(a, "error_ack")) {
        snprintf(app.last_fault, sizeof(app.last_fault), "%s", S("error"));
        close_modal();
    }
}
static bool show_gcode_prompt(PresentationSurface surface) {
    cJSON *prompt = app.connected && surface != WARNING ? J("gcode_prompt") : NULL;
    if (bed_debris_prompt(prompt) || failed_print_prompt(prompt)) {
        prompt = NULL;
        if (app.gcode_prompt_open) {
            close_modal();
        }
    }
    if (cJSON_IsObject(prompt)) {
        uint64_t id = (uint64_t)jnum(prompt, "id", 0);
        bool busy = jbool(prompt, "busy", false);
        const char *error = jstr(prompt, "error", "");
        if (!app.gcode_prompt_open || !app.overlay || shown_gcode_prompt_id != id ||
            shown_gcode_prompt_busy != busy || strcmp(shown_gcode_prompt_error, error)) {
            char message[1300];
            const char *detail = jstr(prompt, "detail", "");
            snprintf(message, sizeof(message), "%s%s%s", detail, *error ? "\n\n" : "", error);
            modal_frame(jstr(prompt, "title", "Printer action required"), 120, 60, 560, 360, true);
            modal_message(message);
            cJSON *buttons = cJSON_GetObjectItemCaseSensitive(prompt, "buttons");
            int count = cJSON_GetArraySize(buttons);
            for (int i = 0; i < count && i < 4; i++) {
                cJSON *item = cJSON_GetArrayItem(buttons, i);
                char action[48];
                snprintf(action, sizeof(action), "gcode_prompt_button:%d", i);
                button(app.body, jstr(item, "label", "Continue"), 32 + i * (496 / count), 282,
                       496 / count - 8, 56, busy ? "" : action, !busy);
            }
            shown_gcode_prompt_id = id;
            shown_gcode_prompt_busy = busy;
            snprintf(shown_gcode_prompt_error, sizeof(shown_gcode_prompt_error), "%s", error);
            app.gcode_prompt_open = true;
        }
        return true;
    }
    if (app.gcode_prompt_open) {
        close_modal();
    }
    return false;
}

/* Long fault text remains available in place, without a duplicate Details page. */
void views_overlay(void) {
    const PresentationPolicy *policy = presentation_policy();
    PresentationSurface surface = policy->surface;
    if (surface == EXCEPTION)
        return;
    if (show_gcode_prompt(surface))
        return;
    bool expected_restart = policy->stage == PRESENTATION_EXPECTED_RESTART;
    if (surface != NORMAL || expected_restart) {
        if (app.service_link && (surface == PROGRESS || surface == WARNING || expected_restart))
            software_overlay();
        return;
    }
    if (app.overlay && !app.printer_fault_open) {
        software_overlay();
        return;
    }
    const char *error = S("error");
    if (!*error && app.connected && !strcmp(S("status.webhooks.state"), "ready")) {
        app.last_fault[0] = 0;
        if (app.printer_fault_open) {
            close_modal();
            app.dirty = true;
        }
    }
    cJSON *notice;
    cJSON_ArrayForEach(notice, J("notices")) {
        if (jbool(notice, "silent", false) ||
            (!strcmp(jstr(notice, "title", ""), "Printer error") && jbool(notice, "fault", false)))
            continue;
        uint64_t id = (uint64_t)jnum(notice, "id", 0);
        if (jbool(notice, "fault", false) && id <= app.recovery_fault_id)
            continue;
        const char *slot = jstr(notice, "filament_slot", "");
        if (*slot && (B("first_run.required") || presentation_cfs_startup() != CFS_NONE))
            continue;
        uint64_t *last_notice = *slot ? &app.last_filament_notice : &app.last_notice;
        if (id > *last_notice) {
            *last_notice = id;
            const char *title = jstr(notice, "title", "Notice"),
                       *detail = jstr(notice, "detail", "");
            modal_frame(title, 120, 60, 560, 360, true);
            app.notice_id = id;
            modal_message(detail);
            char action[180];
            if (*slot) {
                cJSON *payload = cJSON_CreateObject();
                cJSON_AddNumberToObject(payload, "id", id);
                cJSON_AddStringToObject(payload, "slot", slot);
                char *encoded = encode(payload);
                snprintf(action, sizeof(action), "filament_notice:%s", encoded);
                free(encoded);
            } else
                snprintf(action, sizeof(action), "notice_ack:%llu", (unsigned long long)id);
            button(app.body, *slot ? "Add details" : "OK", 160, 282, 240, 60, action, true);
            return;
        }
    }
    if (*error && strcmp(error, app.last_fault) && app.connected) {
        snprintf(app.last_fault, sizeof(app.last_fault), "%s", error);
        modal_frame("Printer stopped", 120, 60, 560, 360, true);
        app.printer_fault_open = true;
        modal_message(error);
        button(app.body, "OK", 160, 282, 240, 60, "error_ack", true);
        return;
    }
    software_overlay();
}
