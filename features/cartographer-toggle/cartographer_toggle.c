/* Optional Cartographer settings. Only the backend controls the installation. */
#include "cartographer_toggle.h"
#include <stdio.h>
#include <string.h>

typedef struct {
    const char *name, *label, *control;
} HardwareSwitch;

static const HardwareSwitch switches[] = {
    {"cartographer", "Cartographer", "cartographer_toggle"},
    {"dxc2", "DXC2 extruder", "dxc2_toggle"},
    {"micro_swiss", "Microswiss FlowTech Hotend", "micro_swiss_toggle"},
};
static const HardwareSwitch *active = &switches[0];

static const HardwareSwitch *find_switch(const char *name, bool control) {
    for (size_t i = 0; i < sizeof(switches) / sizeof(switches[0]); i++)
        if (!strcmp(name, control ? switches[i].control : switches[i].name))
            return &switches[i];
    return NULL;
}

static cJSON *field(const HardwareSwitch *feature, const char *name) {
    char path[80];
    snprintf(path, sizeof(path), "%s.%s", feature->name, name);
    return J(path);
}

static bool enabled_field(const HardwareSwitch *feature, const char *name) {
    return cJSON_IsTrue(field(feature, name));
}

static const char *error_text(const HardwareSwitch *feature) {
    const char *error = cJSON_GetStringValue(field(feature, "error"));
    return error ? error : "";
}

static bool pending, desired, failed, dismissed, timed_out;
static uint32_t started;
static uint64_t result_after;

bool cartographer_waiting(void) {
    return B("micro_swiss.tuning") || (!timed_out && (pending || enabled_field(active, "busy")));
}
void cartographer_sent(const cJSON *request) {
    const HardwareSwitch *feature = find_switch(jstr(request, "action", ""), false);
    if (!feature)
        return;
    active = feature;
    pending = true;
    failed = dismissed = timed_out = false;
    desired = jbool(request, "enabled", false);
    started = lv_tick_get();
    result_after = (uint64_t)N("result.id");
    snprintf(app.route, sizeof(app.route), "%s",
             active == &switches[0] ? active->name : "hardware");
    app.dirty = true;
}
void cartographer_tick(void) {
    if (!pending && !timed_out)
        return;
    cJSON *result;
    cJSON_ArrayForEach(result, J("results")) {
        if ((uint64_t)jnum(result, "id", 0) > result_after &&
            !strcmp(jstr(result, "action", ""), active->name)) {
            pending = timed_out = false;
            failed = !jbool(result, "success", false);
            app.restart_waiting = false;
            app.restart_expired = false;
            app.dirty = true;
            return;
        }
    }
    if (!timed_out && !B("micro_swiss.tuning") &&
        (uint32_t)(lv_tick_get() - started) > (active == &switches[2] ? 700000 : 240000)) {
        pending = false;
        failed = timed_out = true;
        app.dirty = true;
    }
}
static void setting_toggle(const HardwareSwitch *feature) {
    bool enabled = enabled_field(feature, "enabled");
    lv_obj_t *setting = button_fixed(app.content, "", 0, 100, 674, 96, feature->control, false);
    lv_obj_set_style_border_width(setting, 0, 0);
    text(setting, feature->label, 16, 21, 530, &font_ui_20, false);
    text(setting, enabled ? "On" : "Off", 16, 52, 530, &font_ui_14, true);
    lv_obj_t *track = box(setting, 582, 28, 76, 40, false);
    lv_obj_clear_flag(track, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(track, 20, 0);
    lv_obj_set_style_border_width(track, 0, 0);
    lv_obj_set_style_bg_color(track, enabled ? app.accent : lv_color_hex(0x596371), 0);
    lv_obj_t *thumb = box(track, enabled ? 39 : 5, 5, 30, 30, false);
    lv_obj_clear_flag(thumb, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_radius(thumb, 15, 0);
    lv_obj_set_style_border_width(thumb, 0, 0);
    lv_obj_set_style_bg_color(thumb, lv_color_hex(0xf0f3f7), 0);
}
void cartographer_view(void) {
    const HardwareSwitch *feature = &switches[0];
    if (!enabled_field(feature, "available")) {
        center_message("Hardware option unavailable", "A compatible installation is required.",
                       NULL, NULL);
        return;
    }
    setting_toggle(feature);
    bool enabled = enabled_field(feature, "enabled");
    if (feature == &switches[0]) {
        text(app.content,
             enabled ? "PRTouch probe handles homing."
                     : "PRTouch probe handles homing and bed meshing.",
             16, 222, 642, &font_ui_20, true);
        if (enabled)
            text(app.content, "Cartographer handles bed meshing.", 16, 278, 642, &font_ui_20, true);
    }
    const char *reason = ui_control_reason(feature->control);
    const char *error = error_text(feature);
    if (*error || (feature == active && failed))
        text(app.content,
             *error ? error : "The change could not be confirmed. Check printer status.", 16, 340,
             642, &font_ui_17, true);
    else if (*reason || enabled_field(feature, "restart_pending"))
        text(app.content, *reason ? reason : "A previous change still needs a successful restart.",
             16, 340, 642, &font_ui_17, true);
}
const char *hardware_switch_error(void) {
    if (active != &switches[0] && failed && !dismissed)
        return *error_text(active) ? error_text(active)
                                   : "The change could not be confirmed. Check printer status.";
    if (*S("micro_swiss.error"))
        return S("micro_swiss.error");
    return S("dxc2.error");
}
bool cartographer_action(const char *action) {
    if (!strcmp(action, "stop_hotend_tuning")) {
        if (B("micro_swiss.tuning"))
            ui_command("{\"action\":\"stop_hotend_tuning\"}");
        return true;
    }
    const HardwareSwitch *feature = find_switch(action, true);
    if (feature) {
        if (!enabled_field(feature, "available") || *ui_control_reason(action))
            return true;
        bool enable = !enabled_field(feature, "enabled");
        char message[160], request[100];
        if (feature == &switches[0])
            snprintf(
                message, sizeof(message), "%s",
                enable ? "Enable Cartographer bed scanning? Klipper will restart."
                       : "Disable Cartographer and use PRTouch bed probing? Klipper will restart.");
        else if (feature == &switches[2])
            snprintf(message, sizeof(message),
                     "Make sure the %s hotend is installed. The printer will restart, heat the "
                     "nozzle to 200 °C and save the new PID settings.",
                     enable ? "Microswiss FlowTech" : "stock");
        else
            snprintf(message, sizeof(message), "%s %s settings? Klipper will restart.",
                     enable ? "Enable" : "Disable", feature->label);
        snprintf(request, sizeof(request), "{\"action\":\"%s\",\"enabled\":%s,\"confirm\":true}",
                 feature->name, enable ? "true" : "false");
        ui_confirm(message, request);
        return true;
    }
    if (!strcmp(action, "cartographer_dismiss")) {
        dismissed = true;
        failed = false;
        app.dirty = true;
        return true;
    }
    return false;
}
bool cartographer_screen_active(void) {
    return cartographer_waiting() || (!dismissed && (failed || *error_text(active)) &&
                                      ui_connection_mode() != CONNECTION_READY);
}
void cartographer_screen(void) {
    if (B("micro_swiss.tuning"))
        active = &switches[2];
    bool waiting = cartographer_waiting();
    if (app.nav) {
        lv_obj_del(app.nav);
        app.nav = NULL;
    }
    lv_obj_set_pos(app.content, 0, 0);
    lv_obj_set_size(app.content, 800, 480);
    if (waiting) {
        bool enable = pending ? desired : enabled_field(active, "desired");
        lv_obj_t *spinner = lv_spinner_create(app.content, 1000, 70);
        lv_obj_set_pos(spinner, 368, 115);
        lv_obj_set_size(spinner, 64, 64);
        lv_obj_set_style_arc_width(spinner, 5, LV_PART_MAIN);
        lv_obj_set_style_arc_width(spinner, 5, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(spinner, lv_color_hex(0x333d4a), LV_PART_MAIN);
        lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
        lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
        char message[100];
        snprintf(message, sizeof(message), "%s %s…", enable ? "Enabling" : "Disabling",
                 active->label);
        bool tuning = enabled_field(active, "tuning");
        lv_obj_t *label = text(app.content, tuning ? "Tuning nozzle temperature…" : message, 40,
                               218, 720, &font_heading_28, false);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        label = text(app.content,
                     tuning ? "Heating the nozzle and saving PID settings. Please wait."
                            : "Applying settings and restarting Klipper. Please wait.",
                     60, 282, 680, &font_ui_20, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        if (tuning)
            button_fixed(app.content, "Emergency stop", 260, 360, 280, 64, "stop_hotend_tuning",
                         false);
    } else {
        char message[100];
        snprintf(message, sizeof(message), "%s change failed", active->label);
        lv_obj_t *label = text(app.content, message, 40, 140, 720, &font_heading_28, false);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        label = text(app.content,
                     *error_text(active)
                         ? error_text(active)
                         : "The operation timed out. Check printer status before retrying.",
                     80, 210, 640, &font_ui_20, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        button_fixed(app.content, "Close", 260, 370, 280, 64, "cartographer_dismiss", false);
    }
}
