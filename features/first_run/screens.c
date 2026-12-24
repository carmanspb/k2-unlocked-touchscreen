/* Native first-run wizard; fixture actions remain local to desktop previews. */
#include "screens.h"
#include "../cartographer-toggle/cartographer_toggle.h"
#include "presentation_policy.h"
#include "screen.h"
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef enum {
    WELCOME,
    SKIP_WARNING,
    NETWORK,
    FEATURES,
    EXPERIMENTAL,
    HARDWARE_SETUP,
    HARDWARE_APPLYING,
    CALIBRATION,
    CALIBRATION_SAVING,
    CALIBRATION_RECONNECTING
} Screen;
enum { SELECTION_TITLE_Y = 36, SELECTION_ROW_Y = 107, SELECTION_ROW_GAP = 86 };
static Screen screen = WELCOME;
static bool wifi_connected;
static bool connection_notice_pending;
static bool connection_succeeded;
static bool hardware_confirm_pending, software_waiting;
static bool hardware_failure_pending, hardware_failure_notice_pending;
static uint32_t hardware_failure_started;
static bool chamber_notice_pending;
static bool calibration_failure_notice_pending;
static bool wifi_joining, hardware_waiting, calibration_started, calibration_reported;
static bool debris_recovery_pending;
static bool hardware_waiting_for_motors;
static uint32_t motors_wait_started;
static bool wifi_scan_pending, wifi_scan_seen_busy, hardware_spinner_visible;
static bool wifi_scan_waiting;
static uint32_t wifi_scan_started;
static bool finish_waiting, first_launch_done, restart_waiting;
static uint64_t restart_result_after;
static char hardware_error[256];
static cJSON *cartographer_draft_before;
static uint64_t wifi_result_after, hardware_result_after, calibration_result_after;
static uint64_t wifi_scan_result_after;
static uint64_t retry_result_after;
static uint64_t finish_result_after;
static int calibration_step;
static lv_obj_t *printer_image;
static bool calibration_failed[7];
static const char *calibration_names[] = {"Home axes",
                                          "Z alignment",
                                          "Cutter calibration",
                                          "Nozzle PID calibration",
                                          "Bed heat check (40°C)",
                                          "Input shaping calibration",
                                          "Saving calibration"};
static const char *calibration_keys[] = {"home",     "z_align", "cutter", "nozzle_pid",
                                         "bed_heat", "shaper",  "save"};

static bool simulated_fixture(void) {
    return app.fixture && !B("first_run.live_fixture");
}

static void label(const char *value, int x, int y, int width, const lv_font_t *font,
                  lv_color_t color) {
    lv_obj_t *t = text(app.content, value, x, y, width, font, false);
    lv_obj_set_style_text_color(t, color, 0);
}
static void centered_label(const char *value, int x, int y, int width, const lv_font_t *font,
                           lv_color_t color) {
    lv_obj_t *t = text(app.content, value, x, y, width, font, false);
    lv_obj_set_style_text_color(t, color, 0);
    lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
}
static void printer_art(void) {
    char source[1400];
    snprintf(source, sizeof(source), "A:%s/printer-with-cfs-base.png", app.assets);
    printer_image = lv_img_create(app.content);
    lv_img_set_src(printer_image, source);
    lv_img_set_pivot(printer_image, 0, 0);
    lv_img_set_zoom(printer_image, 256);
    lv_obj_set_pos(printer_image, -60, 72);
}
static void wizard_progress(int active) {
    const int count = 6;
    const int gap = 4;
    for (int i = 0; i < count; i++) {
        int x = i * (768 + gap) / count;
        int end = (i + 1) * (768 + gap) / count - gap;
        lv_obj_t *segment = box(app.content, x, 0, end - x, 4, false);
        lv_obj_set_style_border_width(segment, 0, 0);
        lv_obj_set_style_radius(segment, 0, 0);
        lv_obj_set_style_bg_color(segment,
                                  i < active    ? lv_color_hex(0x77bfa8)
                                  : i == active ? app.accent
                                                : lv_color_hex(0x384656),
                                  0);
    }
}
typedef struct {
    const char *key, *label, *action, *help;
    bool experimental;
    bool edited, value;
} Feature;

static Feature features[] = {
    {.key = "webui", .label = "WebUI", .help = "webui_help"},
    {.key = "ssh", .label = "SSH", .action = "first_run:ssh", .help = "ssh_help"},
    {.key = "bridge",
     .label = "Creality Bridge",
     .action = "first_run:bridge",
     .help = "bridge_help"},
    {.key = "timelapse",
     .label = "Time-lapse",
     .action = "first_run:timelapse",
     .help = "timelapse_help"},
    {.key = "bed_debris",
     .label = "Foreign object detection (Beta)",
     .action = "first_run:debris",
     .help = "foreign_object_help",
     .experimental = true},
    {.key = "failed_print",
     .label = "Failed print detection (Alpha)",
     .action = "first_run:failed_print",
     .help = "failed_print_help",
     .experimental = true},
    {.key = "no_extrusion",
     .label = "Extrusion failure detection",
     .action = "first_run:no_extrusion",
     .help = "no_extrusion_help",
     .experimental = true},
};
static const size_t feature_count = sizeof(features) / sizeof(features[0]);
static uint64_t feature_result_after;

static const cJSON *feature_state(const Feature *feature) {
    return cJSON_GetObjectItemCaseSensitive(J("software_controls"), feature->key);
}

static bool feature_current(const Feature *feature) {
    const cJSON *state = feature_state(feature);
    if (!strcmp(feature->key, "webui"))
        return !strcmp(jstr(state, "id", ""), "mainsail");
    return jbool(state, !strcmp(feature->key, "ssh") ? "running" : "enabled", false);
}

static const char *feature_status(const Feature *feature) {
    const cJSON *state = feature_state(feature);
    if (jbool(state, "checking", false))
        return "Checking…";
    if (jbool(state, "pending", false))
        return "Applying…";
    if (!jbool(state, "available", false))
        return "Unavailable";
    return NULL;
}

static void reset_features(void) {
    for (size_t i = 0; i < feature_count; i++)
        features[i].edited = false;
}

static bool feature_action(const char *action) {
    for (size_t i = 0; i < feature_count; i++) {
        Feature *feature = &features[i];
        if (feature->experimental != (screen == EXPERIMENTAL))
            continue;
        if (feature->action
                ? strcmp(action, feature->action)
                : strcmp(action, "first_run:fluidd") && strcmp(action, "first_run:mainsail"))
            continue;
        if (feature_status(feature))
            return true;
        bool current = feature_current(feature);
        feature->value = feature->action ? !(feature->edited ? feature->value : current)
                                         : !strcmp(action, "first_run:mainsail");
        feature->edited = feature->value != current;
        return true;
    }
    return false;
}

static bool collect_feature_changes(cJSON *changes) {
    for (size_t i = 0; i < feature_count; i++) {
        Feature *feature = &features[i];
        if (!feature->edited)
            continue;
        if (feature_status(feature)) {
            feature->edited = false;
            screen = feature->experimental ? EXPERIMENTAL : FEATURES;
            ui_notice("Setting unavailable", feature->label);
            return false;
        }
        if (feature->value == feature_current(feature))
            continue;
        if (feature->action)
            cJSON_AddBoolToObject(changes, feature->key, feature->value);
        else
            cJSON_AddStringToObject(changes, feature->key, feature->value ? "mainsail" : "fluidd");
    }
    return true;
}

static void feature_rows(bool experimental, int y) {
    for (size_t i = 0; i < feature_count; i++) {
        const Feature *feature = &features[i];
        if (feature->experimental != experimental)
            continue;
        const char *status = feature_status(feature);
        bool enabled = feature->edited ? feature->value : feature_current(feature);
        SettingsItem item = {.kind = status            ? SETTINGS_ITEM_VALUE
                                     : feature->action ? SETTINGS_ITEM_TOGGLE
                                                       : SETTINGS_ITEM_SELECTOR,
                             .label = feature->label,
                             .action = status ? NULL : feature->action,
                             .help_action = feature->help,
                             .enabled = enabled,
                             .value = status    ? status
                                      : enabled ? "Mainsail"
                                                : "Fluidd",
                             .choices = {"Fluidd", "Mainsail"},
                             .choice_actions = {"first_run:fluidd", "first_run:mainsail"}};
        lv_obj_t *card = settings_item(app.content, y, &item);
        y += experimental ? 65 : 80;
        lv_obj_set_x(card, 47);
        lv_obj_set_height(card, experimental ? 58 : 64);
        if (!status && !feature->edited && !strcmp(feature->key, "bridge") && enabled &&
            !jbool(feature_state(feature), "running", false)) {
            lv_obj_t *stopped = text(card, "Stopped", 0, 0, 100, &font_ui_18, true);
            lv_obj_align(stopped, LV_ALIGN_LEFT_MID, 480, 0);
        }
    }
}

static void feature_view(void) {
    centered_label("Choose your features", 0, 20, 768, &font_ui_36, lv_color_hex(0xf2f4f7));
    feature_rows(false, 76);
    button_fixed(app.content, "Back", 0, 402, 250, 64, "first_run:start", false);
    button_fixed(app.content, "Continue", 517, 402, 251, 64, "first_run:experimental", true);
}

static void experimental_view(void) {
    centered_label("Experimental features", 0, 14, 768, &font_ui_36, lv_color_hex(0xf2f4f7));
    label("The models were trained on images from K2 printers. They are still in beta testing, "
          "so they may miss some cases.",
          47, 69, 674, &font_ui_20, lv_color_hex(0xb5bfcb));
    label("Want to improve it? Share photos or time-lapses at k2unlocked.org.", 47, 129, 674,
          &font_ui_20, lv_color_hex(0xb5bfcb));
    feature_rows(true, 174);
    button_fixed(app.content, "Back", 0, 402, 250, 64, "first_run:features", false);
    button_fixed(app.content, "Continue", 517, 402, 251, 64, "first_run:hardware", true);
}

static void guides(void) {
    const char *caption = "Guides: k2unlocked.org";
    lv_point_t metrics;
    lv_txt_get_size(&metrics, caption, &font_ui_16, 0, 0, 300, LV_TEXT_FLAG_NONE);
    int icon_x = (768 - 14 - 6 - metrics.x) / 2;
    char source[1400];
    snprintf(source, sizeof(source), "A:%s/book-open-14.png", app.assets);
    lv_obj_t *book = lv_img_create(app.content);
    lv_img_set_src(book, source);
    lv_img_set_pivot(book, 0, 0);
    lv_obj_set_pos(book, icon_x, 427);
    lv_obj_set_style_img_recolor(book, lv_color_hex(0xa4aebb), 0);
    lv_obj_set_style_img_recolor_opa(book, LV_OPA_COVER, 0);
    label(caption, icon_x + 20, 424, metrics.x + 2, &font_ui_16, lv_color_hex(0xa4aebb));
}
static void primary(const char *value, const char *action) {
    button_fixed(app.content, value, 454, 402, 220, 64, action, true);
}
static void secondary(const char *value, const char *action) {
    button_fixed(app.content, value, 0, 402, 180, 64, action, false);
}
static void calibration_timeline(void) {
    const lv_color_t green = lv_color_hex(0x77bfa8);
    const lv_color_t red = lv_color_hex(0xe56969);
    const lv_color_t muted = lv_color_hex(0x667381);
    printer_art();
    bool align = B("first_run.z_align");
    int count = align ? 6 : 5;
    for (int row = 0; row < count; row++) {
        int i = row >= 1 && !align ? row + 1 : row;
        int y = count == 6 ? 74 + row * 55 : 95 + row * 59;
        bool done = row < calibration_step;
        bool failed = done && calibration_failed[i];
        lv_color_t color = failed                    ? red
                           : done                    ? green
                           : row == calibration_step ? app.accent
                                                     : muted;
        if (row < count - 1) {
            lv_obj_t *line = box(app.content, 380, y + 25, 2, 35, false);
            lv_obj_set_style_border_width(line, 0, 0);
            lv_obj_set_style_bg_color(line, done && !failed ? green : muted, 0);
        }
        lv_obj_t *node = box(app.content, 369, y, 24, 24, false);
        lv_obj_set_style_radius(node, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(node, 2, 0);
        lv_obj_set_style_border_color(node, color, 0);
        lv_obj_set_style_bg_color(node, done ? color : lv_color_hex(0x0b1016), 0);
        if (done) {
            if (failed)
                centered_label("×", 369, y - 2, 24, &font_ui_20, lv_color_white());
            else
                icon(app.content, "check", 373, y + 4, 16, lv_color_white());
        } else if (row == calibration_step)
            icon(app.content, "activity", 369, y, 24, color);
        label(calibration_names[i], 413, y - 3, 330, &font_ui_24, color);
    }
}
static void setup_wait(const char *title, const char *detail) {
    printer_art();
    lv_obj_t *spinner = lv_spinner_create(app.content, 1000, 70);
    lv_obj_set_pos(spinner, 505, 132);
    lv_obj_set_size(spinner, 44, 44);
    lv_obj_set_style_arc_width(spinner, 5, LV_PART_MAIN);
    lv_obj_set_style_arc_width(spinner, 5, LV_PART_INDICATOR);
    lv_obj_set_style_arc_color(spinner, lv_color_hex(0x333d4a), LV_PART_MAIN);
    lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
    lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
    centered_label(title, 286, 197, 482, &font_ui_36, lv_color_hex(0xf2f4f7));
    centered_label(detail, 286, 247, 482, &font_ui_24, lv_color_hex(0xb5bfcb));
}
static void calibration_failure_modal(void) {
    modal_frame("Some calibrations failed", 120, 60, 560, 360, true);
    lv_obj_t *subtitle = text(app.body, "Check Klipper logs", 20, 59, 520, &font_heading_28, false);
    lv_obj_set_style_text_align(subtitle, LV_TEXT_ALIGN_CENTER, 0);
    int count = 0;
    for (int i = 0; i < 7; i++)
        count += calibration_failed[i];
    int first_y = 185 - count * 27 / 2;
    int row = 0;
    for (int i = 0; i < 7; i++) {
        if (!calibration_failed[i])
            continue;
        lv_point_t size;
        lv_txt_get_size(&size, calibration_names[i], &font_ui_20, 0, 0, 440, LV_TEXT_FLAG_NONE);
        int start = (560 - 20 - 12 - size.x) / 2;
        lv_obj_t *mark = box(app.body, start, first_y + 4 + row * 27, 20, 20, false);
        lv_obj_set_style_radius(mark, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(mark, 0, 0);
        lv_obj_set_style_bg_color(mark, lv_color_hex(0xe56969), 0);
        lv_obj_t *cross = text(mark, "×", 0, -3, 20, &font_ui_17, false);
        lv_obj_set_style_text_align(cross, LV_TEXT_ALIGN_CENTER, 0);
        text(app.body, calibration_names[i], start + 32, first_y + row * 27, size.x + 2,
             &font_ui_20, false);
        row++;
    }
    button(app.body, "OK", 160, 282, 240, 56, "close", true);
}

static const cJSON *new_result(const char *action, uint64_t after) {
    const cJSON *result;
    cJSON_ArrayForEach(result, J("results")) {
        if ((uint64_t)jnum(result, "id", 0) > after && !strcmp(jstr(result, "action", ""), action))
            return result;
    }
    result = J("result");
    return (uint64_t)jnum(result, "id", 0) > after && !strcmp(jstr(result, "action", ""), action)
               ? result
               : NULL;
}

static const cJSON *latest_inspection_result(const char *action) {
    const cJSON *latest = NULL;
    const cJSON *result;
    cJSON_ArrayForEach(result, J("results")) {
        if ((uint64_t)jnum(result, "id", 0) > retry_result_after &&
            !strcmp(jstr(result, "action", ""), action))
            latest = result;
    }
    return latest;
}

static bool retry_homing_in_progress(void) {
    const cJSON *operation;
    cJSON_ArrayForEach(operation, J("operations")) {
        if (!strcmp(jstr(operation, "action", ""), "home"))
            return true;
    }
    return false;
}

static bool printer_reconnected(void) {
    return B("connected") && !strcmp(S("status.webhooks.state"), "ready");
}

static void hardware_failure_message(const char *error, char *message, size_t size) {
    if (!strstr(error, "Klipper") && !strstr(error, "motors")) {
        snprintf(message, size, "%s", error);
        return;
    }
    if (strstr(error, "Klipper")) {
        snprintf(message, size, "Klipper is not available. Please check Klipper logs for details.");
        return;
    }
    snprintf(message, size, "%s\nPlease check Klipper logs for details.", error);
}

static void send_setup_request(const char *action, bool confirm) {
    cJSON *request = cJSON_CreateObject();
    cJSON_AddStringToObject(request, "action", action);
    if (confirm)
        cJSON_AddBoolToObject(request, "confirm", true);
    ui_send(request);
}

static void open_features(void) {
    bool refresh = screen != EXPERIMENTAL && !simulated_fixture();
    screen = FEATURES;
    if (refresh)
        send_setup_request("first_run_features_refresh", false);
}

static void start_calibration(void) {
    if (!simulated_fixture()) {
        if (!B("status.motor_control.motor_ready")) {
            if (!hardware_waiting_for_motors)
                motors_wait_started = lv_tick_get();
            hardware_waiting_for_motors = true;
            hardware_spinner_visible = false;
            screen = HARDWARE_APPLYING;
            app.dirty = true;
            return;
        }
        hardware_waiting_for_motors = false;
        const char *reason = ui_control_reason("{\"action\":\"first_run_calibrate\"}");
        if (*reason) {
            screen = HARDWARE_SETUP;
            app.dirty = true;
            ui_notice("Calibration unavailable", reason);
            return;
        }
    }
    hardware_waiting_for_motors = false;
    screen = CALIBRATION;
    calibration_step = 0;
    memset(calibration_failed, 0, sizeof(calibration_failed));
    calibration_reported = false;
    app.dirty = true;
    if (!simulated_fixture()) {
        calibration_result_after = (uint64_t)N("result.id");
        calibration_started = true;
        send_setup_request("first_run_calibrate", true);
    }
}

static const char *settings_block_reason(const char *command, const char *action) {
    const char *reason = ui_control_reason(command);
    if (*reason)
        return reason;
    return presentation_allows_command(action, "") ? "" : "Check printer status";
}

static void preview_feature_changes(const cJSON *changes) {
    const cJSON *change;
    cJSON_ArrayForEach(change, changes) {
        const char *key = change->string;
        cJSON *state = cJSON_GetObjectItemCaseSensitive(J("software_controls"), key);
        const char *value_key = !strcmp(key, "webui") ? "id" : "enabled";
        cJSON_DeleteItemFromObjectCaseSensitive(state, value_key);
        cJSON_AddItemToObject(state, value_key, cJSON_Duplicate(change, false));
        if (!strcmp(key, "ssh") || !strcmp(key, "bridge")) {
            cJSON_DeleteItemFromObjectCaseSensitive(state, "running");
            cJSON_AddItemToObject(state, "running", cJSON_Duplicate(change, false));
        }
    }
}

static void send_setup_settings(cJSON *request, bool applies_hardware) {
    const char *action = jstr(request, "action", "");
    char *command = cJSON_PrintUnformatted(request);
    const char *reason = settings_block_reason(command, action);
    if (*reason)
        ui_notice("Cannot apply settings", reason);
    else {
        screen = HARDWARE_APPLYING;
        uint64_t after = (uint64_t)N("result.id");
        if (applies_hardware) {
            hardware_result_after = after;
            hardware_waiting = true;
        } else {
            feature_result_after = after;
            software_waiting = true;
        }
        app.dirty = true;
        ui_command(command);
    }
    free(command);
}

static void apply_setup_settings(cJSON *hardware) {
    cJSON *changes = cJSON_CreateObject();
    if (!collect_feature_changes(changes)) {
        cJSON_Delete(changes);
        cJSON_Delete(hardware);
        return;
    }
    hardware_spinner_visible = false;
    bool software_changed = cJSON_GetArraySize(changes) > 0;
    if (simulated_fixture() || (!hardware && !software_changed)) {
        if (software_changed)
            preview_feature_changes(changes);
        cJSON_Delete(changes);
        reset_features();
        if (hardware) {
            cJSON_Delete(hardware);
            ui_action("hardware_preview:apply");
            screen = HARDWARE_APPLYING;
            app.dirty = true;
        } else
            start_calibration();
        return;
    }
    bool applies_hardware = hardware != NULL;
    const char *action = applies_hardware ? "hardware_apply" : "first_run_features";
    cJSON *request = hardware;
    if (!request) {
        request = cJSON_CreateObject();
        cJSON_AddStringToObject(request, "action", action);
    }
    if (software_changed)
        cJSON_AddItemToObject(request, applies_hardware ? "software_changes" : "changes", changes);
    else
        cJSON_Delete(changes);
    send_setup_settings(request, applies_hardware);
    cJSON_Delete(request);
}

static void finish_feature_apply(bool session_changed) {
    const cJSON *result = new_result("first_run_features", feature_result_after);
    if (!session_changed && !result)
        return;
    software_waiting = false;
    if (!session_changed && jbool(result, "success", false)) {
        reset_features();
        start_calibration();
        return;
    }
    screen = HARDWARE_SETUP;
    app.dirty = true;
    ui_notice("Check software settings", session_changed
                                             ? "Setup interrupted. Review your settings."
                                             : jstr(result, "error", "Could not apply settings"));
}

static void finish_setup(void) {
    if (simulated_fixture()) {
        ui_route("home", true);
        return;
    }
    finish_result_after = (uint64_t)N("result.id");
    finish_waiting = true;
    send_setup_request("first_run_finish", false);
}

static bool confirming_open_wifi(void) {
    cJSON *request = cJSON_Parse(app.confirm);
    bool wifi = !strcmp(jstr(request, "action", ""), "wifi_join");
    cJSON_Delete(request);
    return wifi;
}

void first_run_tick(void) {
    if (wifi_scan_pending && !strcmp(app.route, "first_run") &&
        (uint32_t)(lv_tick_get() - wifi_scan_started) >= 15000) {
        wifi_scan_pending = false;
        app.dirty = true;
    }
    if (hardware_waiting_for_motors && !strcmp(app.route, "first_run") &&
        (uint32_t)(lv_tick_get() - motors_wait_started) >= printer_startup_timeout_ms()) {
        hardware_waiting_for_motors = false;
        hardware_failure_notice_pending = true;
        ui_notice("Motors did not initialize", "Check printer status");
    }
    if (!hardware_failure_pending || strcmp(app.route, "first_run"))
        return;
    bool ready = printer_reconnected();
    if (!ready && (uint32_t)(lv_tick_get() - hardware_failure_started) < 15000)
        return;
    hardware_failure_pending = false;
    hardware_failure_notice_pending = true;
    char message[512];
    hardware_failure_message(hardware_error, message, sizeof(message));
    ui_notice("Could not apply settings", message);
}

bool first_run_hardware_spinner_visible(void) {
    return !strcmp(app.route, "first_run") && screen == HARDWARE_APPLYING &&
           hardware_spinner_visible;
}

static void reopen_setup(void) {
    screen = WELCOME;
    wifi_joining = hardware_waiting = hardware_waiting_for_motors = calibration_started = false;
    finish_waiting = calibration_reported = debris_recovery_pending = false;
    connection_notice_pending = hardware_confirm_pending = chamber_notice_pending = false;
    hardware_failure_pending = hardware_failure_notice_pending = false;
    calibration_failure_notice_pending = hardware_spinner_visible = false;
    wifi_scan_pending = wifi_scan_waiting = software_waiting = false;
    reset_features();
    first_launch_done = true;
    ui_route("first_run", true);
}

void first_run_data(bool session_changed) {
    if (restart_waiting) {
        const cJSON *result = new_result("first_run_restart", restart_result_after);
        if (result || session_changed) {
            restart_waiting = false;
            if (result && jbool(result, "success", false))
                reopen_setup();
            else
                ui_notice("Setup could not restart", result ? jstr(result, "error", "Try again")
                                                            : "Connection changed. Try again");
        }
    }

    if (session_changed && debris_recovery_pending) {
        debris_recovery_pending = false;
        calibration_started = false;
        screen = HARDWARE_SETUP;
        app.dirty = true;
    }
    if (B("status.bed_inspection.blocked") && B("first_run.required") && calibration_started &&
        !debris_recovery_pending) {
        debris_recovery_pending = true;
        retry_result_after = (uint64_t)N("result.id");
    }
    if (!app.fixture && !first_launch_done && app.service_link && B("first_run.required")) {
        first_launch_done = true;
        if (!B("status.bed_inspection.blocked"))
            ui_route("first_run", true);
    }
    if (session_changed) {
        wifi_scan_waiting = false;
        reset_features();
        if (!strcmp(app.route, "first_run") && !simulated_fixture() &&
            (screen == FEATURES || screen == EXPERIMENTAL || screen == HARDWARE_SETUP ||
             screen == HARDWARE_APPLYING))
            send_setup_request("first_run_features_refresh", false);
    }
    if (strcmp(app.route, "first_run") || simulated_fixture())
        return;
    if (software_waiting)
        finish_feature_apply(session_changed);
    if (debris_recovery_pending) {
        const cJSON *cancel = latest_inspection_result("bed_inspection_cancel");
        if (cancel && jbool(cancel, "success", false) && !B("status.bed_inspection.blocked")) {
            debris_recovery_pending = false;
            calibration_started = false;
            screen = HARDWARE_SETUP;
            app.dirty = true;
            return;
        }
        const cJSON *retry = latest_inspection_result("bed_inspection_retry");
        if (!retry || B("status.bed_inspection.blocked") || retry_homing_in_progress()) {
            screen = CALIBRATION;
            app.dirty = true;
            return;
        }
        debris_recovery_pending = false;
        calibration_started = false;
        if (jbool(retry, "success", false))
            start_calibration();
        else {
            screen = HARDWARE_SETUP;
            app.dirty = true;
            ui_notice("Homing retry failed", jstr(retry, "error", "Check printer status"));
        }
        return;
    }
    if (session_changed && (wifi_joining || hardware_waiting || hardware_waiting_for_motors ||
                            calibration_started || finish_waiting)) {
        Screen retry = wifi_joining ? NETWORK : finish_waiting ? WELCOME : HARDWARE_SETUP;
        wifi_joining = hardware_waiting = hardware_waiting_for_motors = calibration_started =
            finish_waiting = false;
        connection_notice_pending = hardware_confirm_pending = chamber_notice_pending = false;
        hardware_failure_pending = hardware_failure_notice_pending = false;
        hardware_spinner_visible = false;
        calibration_failure_notice_pending = false;
        screen = retry;
        app.dirty = true;
        if (!B("first_run.required")) {
            ui_route("home", true);
            return;
        }
        ui_notice("Setup interrupted", "Printer control restarted. Check settings and retry");
    }
    if (!wifi_joining && !wifi_connected && !strcmp(S("wifi.wpa_state"), "COMPLETED")) {
        wifi_connected = true;
        app.dirty = true;
    }
    const cJSON *result;
    if (wifi_scan_waiting && (result = new_result("wifi_scan", wifi_scan_result_after))) {
        wifi_scan_waiting = wifi_scan_pending = false;
        app.dirty = true;
        if (!jbool(result, "success", false) && screen == NETWORK)
            ui_notice("Could not scan for Wi-Fi", jstr(result, "error", "Try again"));
    }
    if (wifi_scan_pending) {
        if (B("wifi.busy"))
            wifi_scan_seen_busy = true;
        else if (wifi_scan_seen_busy || new_result("wifi_scan", wifi_scan_result_after)) {
            wifi_scan_pending = false;
            app.dirty = true;
        }
    }
    if (wifi_joining && (result = new_result("wifi_join", wifi_result_after))) {
        wifi_joining = false;
        connection_succeeded = jbool(result, "success", false);
        wifi_connected = connection_succeeded;
        connection_notice_pending = true;
        ui_notice(connection_succeeded ? "Wi-Fi connected" : "Could not connect",
                  connection_succeeded ? app.wifi_ssid : jstr(result, "error", app.wifi_ssid));
    }
    if (hardware_waiting && (result = new_result("hardware_apply", hardware_result_after))) {
        hardware_waiting = false;
        if (jbool(result, "success", false)) {
            reset_features();
            start_calibration();
        } else {
            snprintf(hardware_error, sizeof(hardware_error), "%s",
                     jstr(result, "error", "Check printer status"));
            hardware_error[0] = (char)toupper((unsigned char)hardware_error[0]);
            hardware_failure_pending = true;
            hardware_failure_started = lv_tick_get();
            app.dirty = true;
        }
    }
    if (hardware_waiting_for_motors && B("status.motor_control.motor_ready"))
        start_calibration();
    first_run_tick();
    if (calibration_started) {
        Screen previous_screen = screen;
        int previous_step = calibration_step;
        bool previous_failed[7];
        memcpy(previous_failed, calibration_failed, sizeof(previous_failed));
        const char *stage = S("first_run.stage");
        bool initialization_failed = !strcmp(stage, "initialization_failed");
        int step = (int)N("first_run.step");
        if (step >= 0 && step <= 6)
            calibration_step = step;
        memset(calibration_failed, 0, sizeof(calibration_failed));
        const cJSON *name;
        cJSON_ArrayForEach(name, J("first_run.failed")) {
            for (int i = 0; i < 7; i++)
                if (!strcmp(cJSON_GetStringValue(name) ? cJSON_GetStringValue(name) : "",
                            calibration_keys[i]))
                    calibration_failed[i] = true;
        }
        if (!strcmp(stage, "saving"))
            screen = CALIBRATION_SAVING;
        else if (!strcmp(stage, "reconnecting"))
            screen = CALIBRATION_RECONNECTING;
        else if (!strcmp(stage, "calibrating"))
            screen = CALIBRATION;
        else if ((!strcmp(stage, "complete") || initialization_failed) && !calibration_reported &&
                 new_result("first_run_calibrate", calibration_result_after)) {
            calibration_reported = true;
            calibration_started = false;
            bool failed = false;
            for (int i = 0; i < 7; i++)
                failed |= calibration_failed[i];
            if (initialization_failed) {
                calibration_failure_notice_pending = true;
                ui_notice("Initialization failed", "Check Klipper logs");
            } else if (failed) {
                calibration_failure_notice_pending = true;
                calibration_failure_modal();
            } else
                finish_setup();
        }
        if (screen != previous_screen || calibration_step != previous_step ||
            memcmp(calibration_failed, previous_failed, sizeof(previous_failed)))
            app.dirty = true;
        if ((result = new_result("first_run_calibrate", calibration_result_after)) &&
            !jbool(result, "success", false) && !calibration_reported) {
            calibration_started = false;
            screen = HARDWARE_SETUP;
            app.dirty = true;
            ui_notice("Calibration could not start", jstr(result, "error", "Check printer status"));
        }
    }
    if (finish_waiting && (result = new_result("first_run_finish", finish_result_after))) {
        finish_waiting = false;
        if (jbool(result, "success", false))
            ui_route("home", true);
        else
            ui_notice("Setup could not be saved", jstr(result, "error", "Try again"));
    }
}

bool first_run_action(const char *action) {
    if (!strcmp(action, "calibrate:setup")) {
        const char *reason = ui_control_reason(action);
        if (*reason) {
            ui_notice("Setup unavailable", reason);
            return true;
        }
        if (!restart_waiting) {
            if (simulated_fixture()) {
                cJSON_ReplaceItemInObject(J("first_run"), "required", cJSON_CreateBool(true));
                reopen_setup();
            } else {
                restart_result_after = (uint64_t)N("result.id");
                restart_waiting = true;
                send_setup_request("first_run_restart", false);
            }
        }
        return true;
    }

    bool cartographer_editor = !strcmp(app.route, "cartographer") && app.history_count &&
                               !strcmp(app.history[app.history_count - 1], "first_run");
    if (cartographer_editor &&
        (!strcmp(action, "hardware_preview:apply") || !strcmp(action, "hardware_preview:cancel") ||
         !strcmp(action, "back"))) {
        if (strcmp(action, "hardware_preview:apply")) {
            if (app.fixture) {
                cJSON_DeleteItemFromObject(app.data, "hardware_draft");
                if (cartographer_draft_before)
                    cJSON_AddItemToObject(app.data, "hardware_draft", cartographer_draft_before);
            } else {
                cJSON_Delete(app.hardware_draft);
                app.hardware_draft = cartographer_draft_before;
            }
            cartographer_draft_before = NULL;
        } else {
            cJSON_Delete(cartographer_draft_before);
            cartographer_draft_before = NULL;
        }
        app.history_count--;
        ui_route("first_run", true);
        return true;
    }
    if (!strcmp(app.route, "first_run") && hardware_failure_notice_pending &&
        !strcmp(action, "close")) {
        hardware_failure_notice_pending = false;
        ui_action("close");
        screen = HARDWARE_SETUP;
        app.dirty = true;
        return true;
    }
    if (!strcmp(app.route, "first_run") &&
        (chamber_notice_pending || calibration_failure_notice_pending) &&
        !strcmp(action, "close")) {
        bool finished = calibration_failure_notice_pending;
        chamber_notice_pending = calibration_failure_notice_pending = false;
        ui_action("close");
        if (finished && !strcmp(S("first_run.stage"), "initialization_failed"))
            finish_setup();
        else if (finished) {
            screen = HARDWARE_SETUP;
            app.dirty = true;
        } else
            apply_setup_settings(NULL);
        return true;
    }
    if (!strcmp(app.route, "first_run") && hardware_confirm_pending &&
        (!strcmp(action, "close") || !strcmp(action, "confirmed"))) {
        bool apply = !strcmp(action, "confirmed");
        cJSON *hardware = apply ? cJSON_Parse(app.confirm) : NULL;
        char reason[256] = "";
        if (apply && !simulated_fixture())
            snprintf(reason, sizeof(reason), "%s",
                     settings_block_reason(app.confirm, "hardware_apply"));
        hardware_confirm_pending = false;
        ui_action("close");
        if (*reason) {
            cJSON_Delete(hardware);
            ui_notice("Hardware setup unavailable", reason);
        } else if (hardware)
            apply_setup_settings(hardware);
        return true;
    }
    if (!strcmp(app.route, "first_run") && connection_notice_pending && !strcmp(action, "close")) {
        connection_notice_pending = false;
        ui_action("close");
        if (connection_succeeded)
            open_features();
        else
            screen = NETWORK;
        app.dirty = true;
        return true;
    }
    if (!strcmp(app.route, "first_run") && app.keyboard_visible && !strcmp(action, "key_done")) {
        char ssid[128];
        snprintf(ssid, sizeof(ssid), "%s", app.keyboard_title);
        char password[128];
        snprintf(password, sizeof(password), "%s", app.keyboard_value);
        ui_action("close");
        if (simulated_fixture()) {
            cJSON *result = J("wifi.preview_join_success");
            connection_succeeded = !cJSON_IsBool(result) || cJSON_IsTrue(result);
            wifi_connected = connection_succeeded;
            screen = NETWORK;
            connection_notice_pending = true;
            ui_notice(connection_succeeded ? "Wi-Fi connected" : "Could not connect", ssid);
        } else {
            cJSON *request = cJSON_CreateObject();
            cJSON_AddStringToObject(request, "action", "wifi_join");
            cJSON_AddStringToObject(request, "ssid", ssid);
            cJSON_AddStringToObject(request, "password", password);
            snprintf(app.wifi_ssid, sizeof(app.wifi_ssid), "%.*s", (int)sizeof(app.wifi_ssid) - 1,
                     ssid);
            wifi_result_after = (uint64_t)N("result.id");
            wifi_joining = true;
            ui_send(request);
        }
        app.dirty = true;
        return true;
    }
    if (!strcmp(app.route, "first_run") && !strncmp(action, "wifi_select:", 12)) {
        cJSON *network = cJSON_Parse(action + 12);
        if (!network)
            return true;
        const char *ssid = jstr(network, "ssid", "");
        if (jbool(network, "secured", false))
            ui_keyboard(ssid, "wifi", "");
        else {
            cJSON *request = cJSON_CreateObject();
            cJSON_AddStringToObject(request, "action", "wifi_join");
            cJSON_AddStringToObject(request, "ssid", ssid);
            cJSON_AddStringToObject(request, "password", "");
            char *raw = cJSON_PrintUnformatted(request);
            ui_confirm("Join this open Wi-Fi network?", raw);
            free(raw);
            cJSON_Delete(request);
        }
        cJSON_Delete(network);
        return true;
    }
    if (!strcmp(app.route, "first_run") && !strcmp(action, "confirmed") && confirming_open_wifi()) {
        char command[sizeof(app.confirm)];
        snprintf(command, sizeof(command), "%s", app.confirm);
        cJSON *request = cJSON_Parse(command);
        snprintf(app.wifi_ssid, sizeof(app.wifi_ssid), "%s", jstr(request, "ssid", ""));
        cJSON_Delete(request);
        ui_action("close");
        wifi_result_after = (uint64_t)N("result.id");
        wifi_joining = true;
        cJSON *join = cJSON_Parse(command);
        if (join)
            ui_send(join);
        app.dirty = true;
        return true;
    }
    if (strcmp(app.route, "first_run") || strncmp(action, "first_run:", 10))
        return false;
    const char *a = action + 10;
    if (screen == HARDWARE_APPLYING && (!simulated_fixture() || strcmp(a, "hardware_ready")))
        return true;
    if (!strcmp(a, "start")) {
        screen = NETWORK;
        if (!simulated_fixture()) {
            wifi_scan_pending = wifi_scan_waiting = true;
            wifi_scan_seen_busy = false;
            wifi_scan_started = lv_tick_get();
            wifi_scan_result_after = (uint64_t)N("result.id");
            send_setup_request("wifi_scan", false);
        }
    } else if (!strcmp(a, "skip"))
        screen = SKIP_WARNING;
    else if (!strcmp(a, "skip_back"))
        screen = WELCOME;
    else if (!strcmp(a, "skip_confirm")) {
        finish_setup();
        return true;
    } else if (!strcmp(a, "network_back"))
        screen = WELCOME;
    else if (!strcmp(a, "features"))
        open_features();
    else if (!strcmp(a, "experimental") && (screen == FEATURES || screen == HARDWARE_SETUP))
        screen = EXPERIMENTAL;
    else if ((screen == FEATURES || screen == EXPERIMENTAL) && feature_action(action)) {
        app.dirty = true;
        return true;
    } else if (!strcmp(a, "hardware") && screen == EXPERIMENTAL)
        screen = HARDWARE_SETUP;
    else if (app.fixture && screen == NETWORK && !strcmp(a, "hardware"))
        screen = HARDWARE_SETUP;
    else if (!strcmp(a, "cartographer")) {
        cJSON_Delete(cartographer_draft_before);
        cartographer_draft_before =
            cJSON_Duplicate(app.fixture ? J("hardware_draft") : app.hardware_draft, true);
        ui_route("cartographer", false);
        return true;
    } else if (!strcmp(a, "hardware_confirm")) {
        if (hardware_preview_dirty()) {
            cJSON *request = hardware_preview_request();
            cJSON_AddBoolToObject(request, "wizard_calibration", true);
            char *raw = cJSON_PrintUnformatted(request);
            hardware_confirm_pending = true;
            ui_confirm("Make sure the chamber is empty and the selected hardware is "
                       "installed. Your feature and hardware choices will be applied "
                       "and Klipper will restart before calibration.",
                       raw);
            free(raw);
            cJSON_Delete(request);
        } else {
            chamber_notice_pending = true;
            ui_notice("Before calibration", "Make sure the chamber is empty");
        }
        return true;
    } else if (simulated_fixture() && !strcmp(a, "hardware_ready") && screen == HARDWARE_APPLYING)
        screen = CALIBRATION;
    else if (simulated_fixture() &&
             (!strcmp(a, "calibration_advance") || !strcmp(a, "calibration_fail"))) {
        if (screen != CALIBRATION || calibration_step >= 5)
            return true;
        if (!strcmp(a, "calibration_fail"))
            calibration_failed[calibration_step ? calibration_step + 1 : 0] = true;
        calibration_step++;
        if (calibration_step == 5)
            screen = CALIBRATION_SAVING;
    } else if (simulated_fixture() && !strcmp(a, "calibration_saved") &&
               screen == CALIBRATION_SAVING)
        screen = CALIBRATION_RECONNECTING;
    else if (simulated_fixture() && !strcmp(a, "calibration_ready") &&
             screen == CALIBRATION_RECONNECTING) {
        bool failed = false;
        for (int i = 0; i < 5; i++)
            failed |= calibration_failed[i];
        if (failed) {
            calibration_failure_notice_pending = true;
            calibration_failure_modal();
            return true;
        }
        ui_route("home", true);
        return true;
    } else if (simulated_fixture() && !strcmp(a, "calibration"))
        screen = CALIBRATION;
    else if (!strncmp(a, "info:", 5)) {
        ui_notice("Calibration information", a + 5);
        return true;
    } else if (!strcmp(a, "home")) {
        ui_route("home", true);
        return true;
    } else
        return false;
    app.dirty = true;
    return true;
}
void first_run_view(void) {
    lv_obj_set_pos(app.content, 16, 0);
    lv_obj_set_size(app.content, 768, 480);
    if (screen == WELCOME) {
        printer_art();
        centered_label("Welcome to K2 Unlocked", 213, 145, 420, &font_ui_36,
                       lv_color_hex(0xf2f4f7));
        centered_label("Let's get your printer ready", 213, 209, 420, &font_ui_24,
                       lv_color_hex(0xb5bfcb));
        centered_label("It will take 15 minutes", 213, 253, 420, &font_ui_20,
                       lv_color_hex(0xb5bfcb));
        button_fixed(app.content, "Skip setup", 0, 402, 220, 64, "first_run:skip", false);
        primary("Start setup", "first_run:start");
    } else if (screen == SKIP_WARNING) {
        printer_art();
        centered_label("Skip initial setup?", 250, 137, 424, &font_ui_36, lv_color_hex(0xe8ae69));
        centered_label("Before printing, home the axes, calibrate the cutter and nozzle, "
                       "check bed heating, and tune input shaping.",
                       250, 207, 424, &font_ui_22, lv_color_hex(0xf2f4f7));
        secondary("Go back", "first_run:skip_back");
        primary("Skip anyway", "first_run:skip_confirm");
    } else if (screen == NETWORK) {
        centered_label("Let's connect you to the network", 0, 43, 768, &font_ui_36,
                       lv_color_hex(0xf2f4f7));
        if (wifi_joining || wifi_scan_pending || B("wifi.busy")) {
            lv_obj_t *spinner = lv_spinner_create(app.content, 1000, 70);
            lv_obj_set_pos(spinner, 355, 171);
            lv_obj_set_size(spinner, 58, 58);
            lv_obj_set_style_arc_width(spinner, 5, LV_PART_MAIN);
            lv_obj_set_style_arc_width(spinner, 5, LV_PART_INDICATOR);
            lv_obj_set_style_arc_color(spinner, lv_color_hex(0x333d4a), LV_PART_MAIN);
            lv_obj_set_style_arc_color(spinner, app.accent, LV_PART_INDICATOR);
            lv_obj_clear_flag(spinner, LV_OBJ_FLAG_CLICKABLE);
            centered_label(wifi_joining ? "Connecting to Wi-Fi" : "Scanning for Wi-Fi networks", 0,
                           253, 768, &font_ui_24, lv_color_hex(0xb5bfcb));
        } else {
            lv_obj_t *list = scroll_area(113, 369);
            lv_obj_set_x(list, 47);
            cJSON *networks = J("wifi.networks");
            int y = 0;
            cJSON *entry;
            cJSON_ArrayForEach(entry, networks) {
                cJSON *ssid = cJSON_GetArrayItem(entry, 0);
                cJSON *rssi = cJSON_GetArrayItem(entry, 1);
                cJSON *secured = cJSON_GetArrayItem(entry, 2);
                if (!cJSON_IsString(ssid))
                    continue;
                cJSON *selection = cJSON_CreateObject();
                cJSON_AddStringToObject(selection, "ssid", ssid->valuestring);
                cJSON_AddBoolToObject(selection, "secured", cJSON_IsTrue(secured));
                char *json = cJSON_PrintUnformatted(selection);
                char *action = malloc(strlen(json) + 13);
                sprintf(action, "wifi_select:%s", json);
                double signal = cJSON_IsNumber(rssi) ? rssi->valuedouble : -100;
                int level = signal >= -50   ? 4
                            : signal >= -60 ? 3
                            : signal >= -70 ? 2
                            : signal >= -80 ? 1
                                            : 0;
                wifi_network_row(list, y, ssid->valuestring, action, level);
                free(action);
                free(json);
                cJSON_Delete(selection);
                y += 86;
            }
            if (!y)
                centered_label(wifi_scan_pending || B("wifi.busy") ? "Scanning for Wi-Fi networks"
                                                                   : "No Wi-Fi networks found",
                               0, 201, 768, &font_ui_24, lv_color_hex(0xb5bfcb));
            button_fixed(app.content, "Back", 0, 402, 250, 64, "first_run:network_back", false);
            button_fixed(app.content, wifi_connected ? "Continue" : "Skip", 517, 402, 251, 64,
                         "first_run:features", true);
        }
    } else if (screen == FEATURES) {
        feature_view();
    } else if (screen == EXPERIMENTAL) {
        experimental_view();
    } else if (screen == HARDWARE_SETUP) {
        centered_label("Tell me what mods you have installed", 0, SELECTION_TITLE_Y, 768,
                       &font_ui_36, lv_color_hex(0xf2f4f7));
        const char *names[] = {"cartographer", "dxc2", "micro_swiss"};
        const char *labels[] = {"Cartographer", "DXC2 extruder", "Microswiss FlowTech Hotend"};
        for (int i = 0; i < 3; i++) {
            bool enabled = hardware_preview_enabled(names[i]);
            char action[80];
            snprintf(action, sizeof(action), "hardware_preview:%s", names[i]);
            SettingsItem item = {.kind = i == 0 ? SETTINGS_ITEM_SUBMENU : SETTINGS_ITEM_TOGGLE,
                                 .label = labels[i],
                                 .value = i == 0 ? (enabled ? "On" : "Off") : NULL,
                                 .action = i == 0 ? "first_run:cartographer" : action,
                                 .enabled = enabled};
            lv_obj_t *card =
                settings_item(app.content, SELECTION_ROW_Y + i * SELECTION_ROW_GAP, &item);
            lv_obj_set_x(card, 47);
            if (hardware_preview_pending(names[i])) {
                lv_point_t size;
                lv_txt_get_size(&size, labels[i], &font_ui_20, 0, 0, 430, LV_TEXT_FLAG_NONE);
                icon(card, "pending", 16 + size.x + 12, 27, 24, lv_color_hex(0xe5ad42));
            }
        }
        button_fixed(app.content, "Back", 0, 402, 250, 64, "first_run:experimental", false);
        button_fixed(app.content, "Confirm", 517, 402, 251, 64, "first_run:hardware_confirm", true);
    } else if (screen == HARDWARE_APPLYING) {
        hardware_spinner_visible = true;
        if (hardware_waiting_for_motors)
            setup_wait("Waiting for motors", "Calibration will start when the motors are ready");
        else
            setup_wait("Applying settings", "Calibration starts next");
    } else if (screen == CALIBRATION) {
        calibration_timeline();
    } else if (screen == CALIBRATION_SAVING) {
        setup_wait("Saving calibration", "Saving measured settings to Klipper");
    } else if (screen == CALIBRATION_RECONNECTING) {
        setup_wait("Restarting Klipper", "Waiting for motors and filament status");
    }
    /* Match the full-width layout used by the bed screw wizard. */
    lv_obj_update_layout(app.content);
    if (screen != WELCOME && screen != SKIP_WARNING) {
        wizard_progress(screen == NETWORK                                         ? 1
                        : screen == FEATURES                                      ? 2
                        : screen == EXPERIMENTAL                                  ? 3
                        : screen == HARDWARE_SETUP || screen == HARDWARE_APPLYING ? 4
                        : screen == CALIBRATION                                   ? 5
                                                                                  : 6);
        return;
    }
    for (unsigned i = 0; i < lv_obj_get_child_cnt(app.content); i++) {
        lv_obj_t *child = lv_obj_get_child(app.content, i);
        if (child == printer_image)
            continue;
        int x = lv_obj_get_x(child), width = lv_obj_get_width(child);
        if (lv_obj_get_style_align(child, 0) == LV_ALIGN_DEFAULT ||
            lv_obj_get_style_align(child, 0) == LV_ALIGN_TOP_LEFT)
            lv_obj_set_x(child, x * 768 / 674);
        if (width > 80 && lv_obj_get_style_width(child, 0) != LV_SIZE_CONTENT)
            lv_obj_set_width(child, (x + width) * 768 / 674 - x * 768 / 674);
    }
    wizard_progress(0);
    if (screen == WELCOME)
        guides();
}
