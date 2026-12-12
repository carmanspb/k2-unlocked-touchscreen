/* Optional Cartographer settings. Only the backend controls the installation.
 */
#include "cartographer_toggle.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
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

bool hardware_preview_mode(void) {
    return true;
}

static cJSON *hardware_draft(void) {
    return app.fixture ? J("hardware_draft") : app.hardware_draft;
}

bool hardware_preview_enabled(const char *name) {
    char path[80];
    const cJSON *draft = cJSON_GetObjectItemCaseSensitive(hardware_draft(), name);
    if (cJSON_IsBool(draft))
        return cJSON_IsTrue(draft);
    snprintf(path, sizeof(path), "%s.enabled", name);
    return B(path);
}

bool hardware_preview_pending(const char *name) {
    char path[80];
    snprintf(path, sizeof(path), "%s.enabled", name);
    return hardware_preview_enabled(name) != B(path);
}

static double preview_offset(const char *name);

bool hardware_preview_dirty(void) {
    return hardware_preview_pending("cartographer") || hardware_preview_pending("dxc2") ||
           hardware_preview_pending("micro_swiss") ||
           preview_offset("x_offset") != N("cartographer.x_offset") ||
           preview_offset("y_offset") != N("cartographer.y_offset");
}

cJSON *hardware_preview_request(void) {
    cJSON *request = cJSON_CreateObject();
    cJSON *changes = cJSON_AddObjectToObject(request, "changes");
    cJSON *offsets = cJSON_AddObjectToObject(request, "cartographer_offsets");
    cJSON_AddStringToObject(request, "action", "hardware_apply");
    cJSON_AddBoolToObject(request, "confirm", true);
    for (size_t i = 0; i < sizeof(switches) / sizeof(switches[0]); i++)
        if (hardware_preview_pending(switches[i].name))
            cJSON_AddBoolToObject(changes, switches[i].name,
                                  hardware_preview_enabled(switches[i].name));
    const char *keys[] = {"x_offset", "y_offset"};
    cJSON *draft = hardware_draft();
    for (size_t i = 0; i < 2; i++) {
        cJSON *value = cJSON_GetObjectItemCaseSensitive(draft, keys[i]);
        if (cJSON_IsNumber(value))
            cJSON_AddNumberToObject(offsets, keys[i], value->valuedouble);
    }
    return request;
}

void hardware_preview_set_offset(const char *name, double value) {
    if (!hardware_preview_mode() || (strcmp(name, "x_offset") && strcmp(name, "y_offset")))
        return;
    cJSON *draft = hardware_draft();
    if (!draft) {
        draft = cJSON_CreateObject();
        if (app.fixture)
            cJSON_AddItemToObject(app.data, "hardware_draft", draft);
        else
            app.hardware_draft = draft;
    }
    cJSON_DeleteItemFromObject(draft, name);
    cJSON_AddNumberToObject(draft, name, value);
    app.dirty = true;
}

static const char *error_text(const HardwareSwitch *feature) {
    const char *error = cJSON_GetStringValue(field(feature, "error"));
    return error ? error : "";
}

static bool pending, desired, failed, dismissed, timed_out;
static bool batch_active, batch_result;
static bool batch_failure_pending;
static char batch_error[240];
static char observed_stage[100];
static uint32_t started;
static uint32_t batch_failure_started;
static uint64_t result_after;

bool cartographer_waiting(void) {
    return batch_active || B("micro_swiss.tuning") ||
           (!timed_out && (pending || enabled_field(active, "busy")));
}
void cartographer_sent(const cJSON *request) {
    const char *action = jstr(request, "action", "");
    bool batch = !strcmp(action, "hardware_apply");
    const HardwareSwitch *feature = batch ? &switches[0] : find_switch(action, false);
    if (!feature)
        return;
    active = feature;
    batch_active = batch;
    batch_result = batch;
    batch_error[0] = 0;
    batch_failure_pending = false;
    observed_stage[0] = 0;
    pending = true;
    failed = dismissed = timed_out = false;
    desired = jbool(request, "enabled", false);
    started = lv_tick_get();
    result_after = (uint64_t)N("result.id");
    if (strcmp(app.route, "first_run"))
        snprintf(app.route, sizeof(app.route), "%s",
                 batch                    ? "hardware"
                 : active == &switches[0] ? active->name
                                          : "hardware");
    app.dirty = true;
}
void cartographer_tick(void) {
    if (batch_failure_pending) {
        bool ready = B("connected") && !strcmp(S("status.webhooks.state"), "ready");
        if (ready || (uint32_t)(lv_tick_get() - batch_failure_started) >= 15000) {
            batch_failure_pending = false;
            char message[512];
            if (strstr(batch_error, "Klipper"))
                snprintf(message, sizeof(message),
                         "Klipper is not available. Please check Klipper logs for details.");
            else if (strstr(batch_error, "motors"))
                snprintf(message, sizeof(message), "%s\nPlease check Klipper logs for details.",
                         batch_error);
            else
                snprintf(message, sizeof(message), "%s", batch_error);
            ui_route("hardware", true);
            ui_notice("Hardware setup failed", message);
            app.dirty = true;
        }
        return;
    }
    if (!pending && !timed_out)
        return;
    if (batch_active && strcmp(observed_stage, S("hardware_stage"))) {
        snprintf(observed_stage, sizeof(observed_stage), "%s", S("hardware_stage"));
        started = lv_tick_get();
    }
    cJSON *result;
    cJSON_ArrayForEach(result, J("results")) {
        if ((uint64_t)jnum(result, "id", 0) > result_after &&
            !strcmp(jstr(result, "action", ""), batch_result ? "hardware_apply" : active->name)) {
            pending = timed_out = false;
            failed = !jbool(result, "success", false);
            if (batch_result) {
                snprintf(batch_error, sizeof(batch_error), "%s", jstr(result, "error", ""));
                dismissed = strstr(batch_error, "did not become ready within 60 seconds") != NULL;
                batch_result = false;
                batch_active = false;
                if (failed) {
                    dismissed = true;
                    if (strcmp(app.route, "first_run")) {
                        batch_failure_pending = true;
                        batch_failure_started = lv_tick_get();
                    }
                } else {
                    cJSON_Delete(app.hardware_draft);
                    app.hardware_draft = NULL;
                    if (!strcmp(app.route, "cartographer"))
                        ui_route("hardware", true);
                }
            }
            app.restart_waiting = false;
            app.restart_expired = false;
            app.dirty = true;
            return;
        }
    }
    bool restart_timeout = batch_active && strstr(observed_stage, "Waiting for Klipper") &&
                           (uint32_t)(lv_tick_get() - started) > 60000;
    if ((!timed_out && !batch_active && !B("micro_swiss.tuning") &&
         (uint32_t)(lv_tick_get() - started) > (active == &switches[2] ? 700000 : 240000)) ||
        restart_timeout) {
        pending = false;
        failed = timed_out = true;
        if (restart_timeout)
            dismissed = true;
        batch_active = false;
        app.dirty = true;
    }
}
static void setting_toggle(const HardwareSwitch *feature) {
    bool enabled = hardware_preview_mode() ? hardware_preview_enabled(feature->name)
                                           : enabled_field(feature, "enabled");
    char preview_action[80];
    snprintf(preview_action, sizeof(preview_action), "hardware_preview:%s", feature->name);
    int top = hardware_preview_mode() ? 90 : 100, height = hardware_preview_mode() ? 78 : 96;
    lv_obj_t *setting =
        button_fixed(app.content, "", 0, top, 674, height,
                     hardware_preview_mode() ? preview_action : feature->control, false);
    lv_obj_set_style_border_width(setting, 0, 0);
    if (hardware_preview_mode()) {
        text(setting, feature->label, 16, 25, 530, &font_ui_20, false);
    } else {
        text(setting, feature->label, 16, 21, 530, &font_ui_20, false);
        text(setting, enabled ? "On" : "Off", 16, 52, 530, &font_ui_14, true);
    }
    lv_obj_t *track = box(setting, 582, hardware_preview_mode() ? 19 : 28, 76, 40, false);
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
static double preview_offset(const char *name) {
    char path[80];
    const cJSON *draft = cJSON_GetObjectItemCaseSensitive(hardware_draft(), name);
    if (cJSON_IsNumber(draft))
        return draft->valuedouble;
    snprintf(path, sizeof(path), "cartographer.%s", name);
    return N(path);
}

static void preview_offset_row(int y, const char *name, const char *label, double value) {
    char action[64], displayed[40];
    snprintf(action, sizeof(action), "hardware_offset:%s", name);
    snprintf(displayed, sizeof(displayed), "%+.2f mm", value);
    SettingsItem item = {.kind = SETTINGS_ITEM_ACTION,
                         .label = label,
                         .value = displayed,
                         .action = action,
                         .trailing_icon = "pencil"};
    settings_item(app.content, y, &item);
}

static void readonly_offset_row(int y, const char *label, const char *value) {
    SettingsItem item = {.kind = SETTINGS_ITEM_VALUE, .label = label, .value = value};
    settings_item(app.content, y, &item);
}

void cartographer_view(void) {
    const HardwareSwitch *feature = &switches[0];
    setting_toggle(feature);
    const cJSON *x = J("cartographer.x_offset");
    const cJSON *y = J("cartographer.y_offset");
    char x_value[32] = "Unavailable", y_value[32] = "Unavailable";
    if (cJSON_IsNumber(x))
        snprintf(x_value, sizeof(x_value), "%+.2f mm", x->valuedouble);
    if (cJSON_IsNumber(y))
        snprintf(y_value, sizeof(y_value), "%+.2f mm", y->valuedouble);
    if (hardware_preview_mode()) {
        if (cJSON_IsNumber(x) || cJSON_IsNumber(cJSON_GetObjectItem(hardware_draft(), "x_offset")))
            preview_offset_row(213, "x_offset", "X offset", preview_offset("x_offset"));
        else
            readonly_offset_row(213, "X offset", "Unavailable");
        if (cJSON_IsNumber(y) || cJSON_IsNumber(cJSON_GetObjectItem(hardware_draft(), "y_offset")))
            preview_offset_row(213 + SETTINGS_ROW_PITCH, "y_offset", "Y offset",
                               preview_offset("y_offset"));
        else
            readonly_offset_row(213 + SETTINGS_ROW_PITCH, "Y offset", "Unavailable");
    } else {
        readonly_offset_row(250, "X offset", x_value);
        readonly_offset_row(250 + SETTINGS_ROW_PITCH, "Y offset", y_value);
    }
    const char *reason = ui_control_reason(feature->control);
    const char *error = error_text(feature);
    const char *status = "Please enter the Cartographer coil offsets.";
    if (*error || (feature == active && failed))
        status = *error ? error : "The change could not be confirmed. Check printer status.";
    else if (*reason || enabled_field(feature, "restart_pending"))
        status = *reason ? reason : "A previous change still needs a successful restart.";
    text(app.content, status, 16, hardware_preview_mode() ? 179 : 211, 642, &font_ui_17, true);
    bool wizard_editor =
        app.history_count && !strcmp(app.history[app.history_count - 1], "first_run");
    if (hardware_preview_mode() && (hardware_preview_dirty() || wizard_editor))
        footer("Cancel", "hardware_preview:cancel", wizard_editor ? "Done" : "Apply",
               "hardware_preview:apply");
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
    if (hardware_preview_mode() && !strncmp(action, "hardware_offset:", 16)) {
        const char *name = action + 16;
        if (!strcmp(name, "x_offset") || !strcmp(name, "y_offset"))
            ui_number(!strcmp(name, "x_offset") ? "X offset" : "Y offset", "hardware_offset", name,
                      preview_offset(name), -INFINITY, INFINITY);
        return true;
    }
    if (hardware_preview_mode() && !strncmp(action, "hardware_preview:", 17)) {
        const char *name = action + 17;
        cJSON *draft = hardware_draft();
        if (!draft) {
            draft = cJSON_CreateObject();
            if (app.fixture)
                cJSON_AddItemToObject(app.data, "hardware_draft", draft);
            else
                app.hardware_draft = draft;
        }
        if (!strcmp(name, "cancel")) {
            if (app.fixture)
                cJSON_DeleteItemFromObject(app.data, "hardware_draft");
            else {
                cJSON_Delete(app.hardware_draft);
                app.hardware_draft = NULL;
            }
        } else if (!strcmp(name, "apply")) {
            if (!app.fixture) {
                if (hardware_preview_pending("micro_swiss") &&
                    !cJSON_IsFalse(
                        J("status.filament_switch_sensor filament_sensor.filament_detected"))) {
                    ui_confirm("Unload the filament before changing the hotend setting. Open the "
                               "Filament screen now?",
                               "hardware_unload");
                    return true;
                }
                cJSON *request = hardware_preview_request();
                char *command = cJSON_PrintUnformatted(request);
                const char *message = hardware_preview_pending("micro_swiss")
                                          ? "Make sure the chamber is empty, the selected "
                                            "hardware is installed, and filament is unloaded. "
                                            "Applying these settings will restart Klipper and "
                                            "calibrate nozzle PID."
                                          : "Make sure the chamber is empty and the selected "
                                            "hardware is installed. Applying these settings "
                                            "will restart Klipper.";
                ui_confirm(message, command);
                free(command);
                cJSON_Delete(request);
                app.dirty = true;
                return true;
            }
            for (size_t i = 0; i < sizeof(switches) / sizeof(switches[0]); i++) {
                const char *id = switches[i].name;
                cJSON *state = cJSON_GetObjectItem(app.data, id);
                bool enabled = hardware_preview_enabled(id);
                cJSON_DeleteItemFromObject(state, "enabled");
                cJSON_AddBoolToObject(state, "enabled", enabled);
            }
            cJSON *cartographer = cJSON_GetObjectItem(app.data, "cartographer");
            for (size_t i = 0; i < 2; i++) {
                const char *key = i ? "y_offset" : "x_offset";
                double value = preview_offset(key);
                cJSON_DeleteItemFromObject(cartographer, key);
                cJSON_AddNumberToObject(cartographer, key, value);
            }
            cJSON_DeleteItemFromObject(app.data, "hardware_draft");
        } else if (!strcmp(name, "cartographer") || !strcmp(name, "dxc2") ||
                   !strcmp(name, "micro_swiss")) {
            bool next = !hardware_preview_enabled(name);
            if (!strcmp(name, "cartographer") && next &&
                cJSON_IsFalse(J("cartographer_device_connected"))) {
                ui_notice("Cartographer 3D not connected",
                          "Please make sure Cartographer 3D is connected properly.\n"
                          "Guides: k2unlocked.org");
                return true;
            }
            cJSON_DeleteItemFromObject(draft, name);
            cJSON_AddBoolToObject(draft, name, next);
        }
        if ((!strcmp(name, "apply") || !strcmp(name, "cancel")) &&
            !strcmp(app.route, "cartographer")) {
            if (app.history_count && !strcmp(app.history[app.history_count - 1], "hardware"))
                app.history_count--;
            ui_route("hardware", true);
        }
        app.dirty = true;
        return true;
    }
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
            snprintf(message, sizeof(message), "%s",
                     enable ? "Enable Cartographer bed scanning? Klipper will restart."
                            : "Disable Cartographer and use PRTouch bed probing? "
                              "Klipper will restart.");
        else if (feature == &switches[2])
            snprintf(message, sizeof(message),
                     "Make sure the %s hotend is installed. The printer will "
                     "restart, heat the "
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
    return (hardware_preview_mode() && B("hardware_progress")) || cartographer_waiting() ||
           (!dismissed && *batch_error) ||
           (!dismissed && (failed || *error_text(active)) &&
            ui_connection_mode() != CONNECTION_READY);
}
void cartographer_screen(void) {
    if (B("micro_swiss.tuning"))
        active = &switches[2];
    bool preview_apply = hardware_preview_mode() && B("hardware_progress");
    bool waiting = preview_apply || cartographer_waiting();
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
        if (batch_active)
            snprintf(message, sizeof(message), "Applying hardware settings");
        else if (preview_apply)
            snprintf(message, sizeof(message), "Applying hardware settings");
        else
            snprintf(message, sizeof(message), "%s %s…", enable ? "Enabling" : "Disabling",
                     active->label);
        bool tuning = enabled_field(active, "tuning");
        const char *stage = S("hardware_stage");
        lv_obj_t *label = text(app.content, message, 40, 214, 720, &font_ui_36, false);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        label =
            text(app.content,
                 batch_active && *stage ? stage
                 : preview_apply ? "Restarting Klipper. Please wait for the printer to reconnect."
                 : tuning        ? "Heating the nozzle and saving PID settings. Please wait."
                                 : "Applying settings and restarting Klipper. Please wait.",
                 60, 282, 680, &font_ui_20, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        if (tuning && !preview_apply)
            button_fixed(app.content, "Emergency stop", 260, 360, 280, 64, "stop_hotend_tuning",
                         false);
    } else {
        char message[100];
        snprintf(message, sizeof(message), "%s",
                 *batch_error ? "Hardware settings could not be applied"
                              : "Hardware change failed");
        lv_obj_t *label = text(app.content, message, 40, 140, 720, &font_heading_28, false);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        label = text(app.content,
                     *batch_error ? batch_error
                     : *error_text(active)
                         ? error_text(active)
                         : "The operation timed out. Check printer status before retrying.",
                     80, 210, 640, &font_ui_20, true);
        lv_obj_set_style_text_align(label, LV_TEXT_ALIGN_CENTER, 0);
        button_fixed(app.content, "Close", 260, 370, 280, 64, "cartographer_dismiss", false);
    }
}
