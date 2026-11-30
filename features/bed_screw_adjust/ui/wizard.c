/* Native wizard view. Synthetic flow is fixture-only; service owns real execution. */
#include "screen.h"
#include "bed_screw_wizard.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef enum {
    INTRO,
    PREP,
    HEAT,
    SURVEY,
    BASELINE,
    ADJUST,
    SETTLE,
    CHECK,
    BROAD_CHECK = 10,
    VERIFY,
    DONE,
    OPTIONS,
    LIMITED,
    FAILURE,
    PREPARE_ADJUST,
    CANCELLING
} Stage;
typedef enum { GOOD, SMALL, OVER, WRONG, UNSTABLE, CURVATURE } Outcome;
static struct {
    Stage stage, resume;
    Outcome outcome;
    bool extended_soak, cartographer, cart_confirmed, use_cartographer, turning, reverse,
        view_after;
    int model, round, progress, angle;
    uint32_t entered, turn_started;
    lv_timer_t *timer;
    lv_obj_t *reading, *map, *feedback, *busy;
    cJSON *before, *after;
    double rms_before, rms_after;
    char correction[100];
    char live_session[48], knob[80];
    bool starting, cancelling, managed;
    double bed_temperature, nozzle_temperature;
    int selected;
    double turns;
} w = {.cartographer = false, .model = 2};
#ifdef BED_SCREW_PREVIEW
static const char *models[] = {"K2", "K2 Pro", "K2 Plus"};
static const char *outcomes[] = {"Normal adjustment", "Turn too little",   "Turn too far",
                                 "Wrong direction",   "Unstable readings", "Mostly bed curvature"};
#endif
/* Reference support arrangement; padded schematic, not a hardware profile. */
static const double screws[4][2] = {{45, 28}, {307, 28}, {45, 314}, {307, 314}};
static void go(Stage stage) {
    if (stage == CANCELLING)
        w.cancelling = true;
    w.stage = stage;
    w.entered = lv_tick_get();
    w.reading = w.map = w.feedback = w.busy = NULL;
    if (stage == ADJUST) {
        w.progress = 0;
        w.turning = w.use_cartographer;
        w.turn_started = lv_tick_get();
    }
    if (stage == HEAT)
        w.progress = 0;
    if (stage == DONE || stage == LIMITED)
        w.view_after = true;
    app.dirty = true;
}
static bool runtime(void) {
#ifdef BED_SCREW_PREVIEW
    return !app.fixture || B("bed_screws.test_runtime");
#else
    return true;
#endif
}
bool bed_screw_wizard_enabled(void) {
#ifdef BED_SCREW_PREVIEW
    if (!runtime())
        return true;
#endif
    return B("bed_screws.enabled");
}
static void send_wizard(const char *verb) {
    cJSON *r = cJSON_CreateObject();
    cJSON_AddStringToObject(r, "action", "screw_wizard");
    cJSON_AddStringToObject(r, "verb", verb);
    cJSON_AddStringToObject(r, "session_id",
                            w.starting ? w.live_session : S("bed_screws.session_id"));
    if (!strcmp(verb, "start")) {
        cJSON_AddBoolToObject(r, "confirm", true);
        cJSON_AddBoolToObject(r, "extended_soak", w.extended_soak);
        cJSON_AddBoolToObject(r, "use_cartographer", w.cartographer && w.cart_confirmed);
        cJSON_AddBoolToObject(r, "mesh_only_confirmed", w.cart_confirmed);
        cJSON_AddBoolToObject(r, "managed_cartographer", w.managed);
        cJSON_AddNumberToObject(r, "bed_temperature", w.bed_temperature);
        cJSON_AddNumberToObject(r, "nozzle_temperature", w.nozzle_temperature);
    } else {
        cJSON_AddNumberToObject(r, "step_id", N("bed_screws.step_id"));
    }
    ui_send(r);
}
static void sync_live(void) {
    if (!runtime())
        return;
    const char *session = S("bed_screws.session_id");
    bool same = *w.live_session && !strcmp(session, w.live_session);
    if (w.starting && strcmp(session, w.live_session))
        return;
    if (!B("bed_screws.active") && !same)
        return;
    if (!*session)
        return;
    snprintf(w.live_session, sizeof(w.live_session), "%s", session);
    w.starting = false;
    int stage = (int)N("bed_screws.stage");
    if (stage < INTRO || stage > CANCELLING || stage == SETTLE || stage == OPTIONS || stage == 8 ||
        stage == 9)
        return;
    if (stage == CANCELLING)
        w.cancelling = true;
    if (w.cancelling && !B("bed_screws.active") && stage == INTRO) {
        w.cancelling = false;
        w.stage = INTRO;
        w.reading = w.map = w.feedback = w.busy = NULL;
        ui_route("calibration", true);
        return;
    }
    if (w.cancelling && B("bed_screws.active") && stage != FAILURE) {
        w.stage = CANCELLING;
        return;
    }
    if (stage == FAILURE)
        w.cancelling = false;
    if ((stage == DONE || stage == LIMITED) && w.stage != (Stage)stage)
        w.view_after = true;
    w.stage = (Stage)stage;
    w.use_cartographer = B("bed_screws.use_cartographer");
    w.extended_soak = B("bed_screws.extended_soak");
    w.turning = false;
    w.turns = N("bed_screws.decision.turns");
    w.reverse = w.turns < 0;
    snprintf(w.knob, sizeof(w.knob), "%s", S("bed_screws.decision.screw"));
    w.selected = -1;
    cJSON *support;
    int i = 0;
    cJSON_ArrayForEach(support, J("bed_screws.supports")) {
        if (!strcmp(jstr(support, "name", ""), w.knob))
            w.selected = i;
        i++;
    }
    cJSON *before = J("bed_screws.before"), *after = J("bed_screws.after");
    if (cJSON_IsObject(before) && !json_equal(before, w.before)) {
        cJSON_Delete(w.before);
        w.before = cJSON_Duplicate(before, true);
    }
    if (cJSON_IsObject(after) && !json_equal(after, w.after)) {
        cJSON_Delete(w.after);
        w.after = cJSON_Duplicate(after, true);
    }
    w.correction[0] = 0;
    if (!strcmp(S("bed_screws.decision.reason"), "exploratory_trial_not_predicted_improvement"))
        snprintf(w.correction, sizeof(w.correction), "Exploratory adjustment");
}

static lv_obj_t *primary(const char *s, const char *a) {
    return button_fixed(app.content, s, 454, 402, 220, 64, a, true);
}
static void centered(lv_obj_t *p) {
    lv_obj_set_style_text_align(p, LV_TEXT_ALIGN_CENTER, 0);
}
bool bed_screw_wizard_set_temperature(const char *key, double value) {
    if (w.stage != PREP || !isfinite(value))
        return false;
    if (!strcmp(key, "heater_bed"))
        w.bed_temperature = value;
    else if (!strcmp(key, "extruder"))
        w.nozzle_temperature = value;
    else
        return false;
    app.dirty = true;
    return true;
}
static bool temperature_editor(const char *action) {
    const char *prefix = "screw:temperature:";
    if (strncmp(action, prefix, strlen(prefix)) || w.stage != PREP)
        return false;
    const char *key = action + strlen(prefix);
    cJSON *heater;
    cJSON_ArrayForEach(heater, J("heaters")) if (!strcmp(jstr(heater, "key", ""), key)) {
        cJSON *limits = cJSON_GetObjectItemCaseSensitive(heater, "limits");
        if (!cJSON_IsObject(limits))
            break;
        double low = jnum(limits, "minimum", 0), high = jnum(limits, "maximum", 0);
        cJSON *probe = J("settings.prtouch_mainline");
        if (!cJSON_IsObject(probe))
            probe = J("settings.prtouch_v2");
        if (!strcmp(key, "heater_bed"))
            high = fmin(high, jnum(probe, "s_bed_max_temp", high));
        else {
            low = fmax(low, jnum(probe, "s_hot_min_temp", low));
            high = fmin(high, jnum(probe, "s_hot_max_temp", high));
            if (w.managed && w.cartographer)
                high = fmin(high, 155);
        }
        ui_number(!strcmp(key, "heater_bed") ? "Bed temperature" : "Nozzle temperature",
                  "screw_temperature", key,
                  !strcmp(key, "heater_bed") ? w.bed_temperature : w.nozzle_temperature, low, high);
        return true;
    }
    ui_notice("Temperature unavailable", "Configured heater limits could not be read.");
    return true;
}
static void rule(lv_obj_t *parent, int x, int y, int width, int height) {
    lv_obj_t *line = box(parent, x, y, width, height, false);
    lv_obj_set_style_radius(line, 0, 0);
    lv_obj_set_style_border_width(line, 0, 0);
    lv_obj_set_style_bg_color(line, lv_color_hex(0x293440), 0);
}
#ifdef BED_SCREW_PREVIEW
static cJSON *sample_mesh(bool after, double *rms) {
    cJSON *mesh = cJSON_CreateObject(), *rows = cJSON_CreateArray();
    double total = 0, square = 0;
    for (int y = 0; y < 9; y++) {
        cJSON *row = cJSON_CreateArray();
        for (int x = 0; x < 9; x++) {
            double xx = (x - 4) / 4., yy = (y - 4) / 4.;
            double tilt_x = w.outcome == CURVATURE ? .005
                            : after                ? (w.outcome == WRONG   ? .15
                                                      : w.outcome == SMALL ? .075
                                                                           : .025)
                                                   : .11;
            double tilt_y = w.outcome == CURVATURE ? .003
                            : after                ? (w.outcome == WRONG   ? .085
                                                      : w.outcome == SMALL ? .045
                                                                           : .015)
                                                   : .065;
            double z = tilt_x * xx + tilt_y * yy + .075 * (xx * xx + .65 * yy * yy) +
                       .006 * sin(x + 2 * y);
            cJSON_AddItemToArray(row, cJSON_CreateNumber(z));
            total += z;
            square += z * z;
        }
        cJSON_AddItemToArray(rows, row);
    }
    *rms = sqrt(square / 81 - (total / 81) * (total / 81));
    cJSON_AddItemToObject(mesh, "probed_matrix", rows);
    cJSON *lo = cJSON_CreateArray(), *hi = cJSON_CreateArray();
    cJSON_AddItemToArray(lo, cJSON_CreateNumber(15));
    cJSON_AddItemToArray(lo, cJSON_CreateNumber(15));
    cJSON_AddItemToArray(hi, cJSON_CreateNumber(335));
    cJSON_AddItemToArray(hi, cJSON_CreateNumber(335));
    cJSON_AddItemToObject(mesh, "mesh_min", lo);
    cJSON_AddItemToObject(mesh, "mesh_max", hi);
    return mesh;
}
static void refresh_meshes(void) {
    cJSON_Delete(w.before);
    cJSON_Delete(w.after);
    w.before = sample_mesh(false, &w.rms_before);
    w.after = sample_mesh(true, &w.rms_after);
}
#endif
static void draw_map(lv_event_t *event) {
    if (lv_event_get_code(event) != LV_EVENT_DRAW_MAIN)
        return;
    lv_draw_ctx_t *ctx = lv_event_get_draw_ctx(event);
    lv_area_t area;
    lv_obj_get_coords(lv_event_get_target(event), &area);
    area.x1 += (lv_obj_get_width(lv_event_get_target(event)) - 290) / 2;
    lv_draw_rect_dsc_t rect;
    lv_draw_rect_dsc_init(&rect);
    rect.bg_color = lv_color_hex(0x233b42);
    rect.bg_opa = LV_OPA_COVER;
    rect.border_color = lv_color_hex(0x73909c);
    rect.border_width = 1;
    lv_area_t bed = {area.x1 + 40, area.y1 + 34, area.x1 + 250, area.y1 + 244};
    lv_draw_rect(ctx, &rect, &bed);
    for (int i = 0; i < 4; i++) {
        double sx = screws[i][0], sy = screws[i][1], width = 350, depth = 350;
        if (runtime()) {
            cJSON *support = cJSON_GetArrayItem(J("bed_screws.supports"), i);
            sx = jnum(support, "x", sx);
            sy = jnum(support, "y", sy);
            width = fmax(1, jnum(w.before, "mesh_max.0", 335) + jnum(w.before, "mesh_min.0", 15));
            depth = fmax(1, jnum(w.before, "mesh_max.1", 335) + jnum(w.before, "mesh_min.1", 15));
        }
        int x = area.x1 + 58 + lround(174 * sx / width);
        int y = area.y1 + 52 + lround(174 * (1 - sy / depth));
        bool selected = i == (runtime() ? w.selected : w.round ? 2 : 1);
        lv_area_t knob = {x - 8, y - 8, x + 8, y + 8};
        rect.radius = LV_RADIUS_CIRCLE;
        rect.bg_color = selected ? app.accent : lv_color_hex(0x111820);
        rect.border_color = selected ? app.accent : lv_color_hex(0x73909c);
        lv_draw_rect(ctx, &rect, &knob);
        if (!selected)
            continue;
        lv_draw_arc_dsc_t arc;
        lv_draw_arc_dsc_init(&arc);
        arc.color = app.accent;
        arc.width = 3;
        arc.rounded = 1;
        lv_point_t center = {x, y};
        int a = (w.angle + 360) % 360;
        lv_draw_arc(ctx, &arc, &center, 17, (a + 45) % 360, (a + 315) % 360);
        double theta = (a + (w.reverse ? 45 : 315)) * 3.141592653589793 / 180;
        double tx = (w.reverse ? 1 : -1) * sin(theta), ty = (w.reverse ? -1 : 1) * cos(theta);
        double px = x + 17 * cos(theta), py = y + 17 * sin(theta);
        lv_point_t tip = {lround(px), lround(py)};
        lv_point_t wing1 = {lround(px - 7 * tx - 4 * ty), lround(py - 7 * ty + 4 * tx)};
        lv_point_t wing2 = {lround(px - 7 * tx + 4 * ty), lround(py - 7 * ty - 4 * tx)};
        lv_draw_line_dsc_t line;
        lv_draw_line_dsc_init(&line);
        line.width = 3;
        line.color = app.accent;
        lv_draw_line(ctx, &line, &wing1, &tip);
        lv_draw_line(ctx, &line, &wing2, &tip);
    }
}
static void diagram(void) {
    lv_obj_t *p = box(app.content, 0, 96, 300, 287, false);

    w.map = box(p, 0, 0, 300, 287, false);
    lv_obj_set_style_bg_opa(w.map, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(w.map, 0, 0);
    lv_obj_add_event_cb(w.map, draw_map, LV_EVENT_DRAW_MAIN, NULL);
    lv_obj_t *view = text(p, "BED TOP", 0, 119, 300, &font_ui_18, true);
    lv_obj_set_style_text_align(view, LV_TEXT_ALIGN_CENTER, 0);
    centered(text(p, "FRONT / DOOR", 0, 248, 300, &font_ui_15, true));
}
static void live_label(void) {
    if (!w.reading || !lv_obj_is_valid(w.reading))
        return;
    const char *s = w.progress < 0     ? "Wrong direction\nTurn back slowly"
                    : w.progress > 115 ? "Past the target\nTurn back slightly"
                    : w.progress >= 95 ? "Good\nRelease the knob"
                    : w.progress >= 75 ? "Almost there\nTurn slowly"
                                       : "Turn slowly";
    if (w.outcome == UNSTABLE && w.progress)
        s = "Release the knob\nLet the reading settle";
    if (runtime()) {
        s = S("bed_screws.live_message");
        if (!*s)
            s = "Use the approximate turn";
    }
    lv_label_set_text(w.reading, s);
    lv_obj_align(w.reading, LV_ALIGN_CENTER, 0, 0);
    bool warning = w.progress < 0 || w.progress > 115 || w.outcome == UNSTABLE;
    bool good = w.progress >= 95;
    if (runtime()) {
        warning = strstr(s, "Wrong") || strstr(s, "Past") || strstr(s, "unavailable") ||
                  strstr(s, "Stop") || strstr(s, "settle");
        good = !strncmp(s, "Good", 4);
    }
    lv_color_t colour = lv_color_hex(warning ? 0xe8ae69 : good ? 0x77bfa8 : 0x74aaff);
    lv_obj_set_style_text_color(w.reading, colour, 0);
    if (w.feedback && lv_obj_is_valid(w.feedback)) {
        lv_obj_set_style_border_color(w.feedback, colour, 0);
        lv_obj_set_style_bg_color(w.feedback, lv_color_mix(colour, lv_color_hex(0x10171e), 24), 0);
    }
}
#ifdef BED_SCREW_PREVIEW
static void after_check(void) {
    if (w.outcome == UNSTABLE) {
        go(BROAD_CHECK);
        return;
    }
    if (w.outcome == SMALL || w.outcome == OVER || w.outcome == WRONG) {
        snprintf(w.correction, sizeof(w.correction), "%s",
                 w.outcome == SMALL  ? "A little more is needed in the same direction."
                 : w.outcome == OVER ? "The last turn went too far. Turn back slightly."
                                     : "The last turn moved the wrong way. Reverse direction.");
        if (w.outcome != SMALL)
            w.reverse = !w.reverse;
        w.outcome = GOOD;
        refresh_meshes();
        go(ADJUST);
        return;
    }
    w.correction[0] = 0;
    if (w.round == 0) {
        w.round = 1;
        w.reverse = false;
        go(ADJUST);
    } else
        go(VERIFY);
}
#endif
static void timer_tick(lv_timer_t *timer) {
    (void)timer;
    if (strcmp(app.route, "bed_screw")) {
        lv_timer_pause(timer);
        return;
    }
    if (runtime()) {
        if (w.busy && lv_obj_is_valid(w.busy)) {
            uint8_t blend = (uint8_t)(128 + 110 * sin(lv_tick_get() / 450.));
            lv_obj_set_style_bg_color(w.busy,
                                      lv_color_mix(app.accent, lv_color_hex(0x70c5b2), blend), 0);
        }
        if (w.stage == ADJUST) {
            w.angle = (w.angle + (w.reverse ? 354 : 6)) % 360;
            if (w.map && lv_obj_is_valid(w.map))
                lv_obj_invalidate(w.map);
        }
        return;
    }
#ifdef BED_SCREW_PREVIEW
    uint32_t elapsed = lv_tick_get() - w.entered;
    if (w.busy && lv_obj_is_valid(w.busy)) {
        uint8_t blend = (uint8_t)(128 + 110 * sin(lv_tick_get() / 450.));
        lv_obj_set_style_bg_color(w.busy, lv_color_mix(app.accent, lv_color_hex(0x70c5b2), blend),
                                  0);
    }
    if (w.stage == HEAT && elapsed < 3500 && w.progress != (int)(elapsed / 500)) {
        w.progress = elapsed / 500;
        app.dirty = true;
    }
    if (w.stage == HEAT && elapsed >= 3500)
        go(SURVEY);
    else if (w.stage == SURVEY && elapsed >= 3500)
        go(BASELINE);
    else if (w.stage == SETTLE && elapsed >= 1800)
        go(CHECK);
    else if (w.stage == CHECK && elapsed >= 2500)
        after_check();
    else if (w.stage == BROAD_CHECK && elapsed >= 3500) {
        w.outcome = GOOD;
        after_check();
    } else if (w.stage == VERIFY && elapsed >= 3500)
        go(DONE);
    else if (w.stage == ADJUST) {
        w.angle = (w.angle + (w.reverse ? 354 : 6)) % 360;
        if (w.map && lv_obj_is_valid(w.map))
            lv_obj_invalidate(w.map);
        if (!w.turning)
            return;
        int target = w.outcome == SMALL   ? 45
                     : w.outcome == OVER  ? 138
                     : w.outcome == WRONG ? -45
                                          : 100;
        int p = (int)((lv_tick_get() - w.turn_started > 1000 ? lv_tick_get() - w.turn_started - 1000
                                                             : 0) /
                      45);
        w.progress = target < 0 ? -p : p;
        if ((target >= 0 && w.progress >= target) || (target < 0 && w.progress <= target)) {
            w.progress = target;
            w.turning = false;
        }
        live_label();
    }
#endif
}
typedef struct {
    double min, max;
    int rows, cols;
} MeshStats;
static MeshStats mesh_stats(const cJSON *mesh) {
    MeshStats s = {.min = INFINITY, .max = -INFINITY};
    cJSON *matrix = jget(mesh, "probed_matrix");
    s.rows = cJSON_GetArraySize(matrix);
    s.cols = cJSON_GetArraySize(cJSON_GetArrayItem(matrix, 0));
    for (int r = 0; r < s.rows; r++)
        for (int c = 0; c < s.cols; c++) {
            double z = cJSON_GetArrayItem(cJSON_GetArrayItem(matrix, r), c)->valuedouble;
            s.min = fmin(s.min, z);
            s.max = fmax(s.max, z);
        }
    return s;
}
static void stat_row(lv_obj_t *p, const char *name, const char *value, int y, bool compact) {
    text(p, name, 16, y, 86, &font_ui_17, true);
    lv_obj_t *v = text(p, value, 100, y, 134, compact ? &font_ui_15 : &font_ui_17, false);
    lv_obj_set_style_text_align(v, LV_TEXT_ALIGN_RIGHT, 0);
}
static void mesh_review(bool final) {
    bool show_after = final && w.view_after;
    MeshStats before = mesh_stats(w.before), after = mesh_stats(w.after);
    MeshStats s = show_after ? after : before;
    int top = final ? 96 : 16, height = final ? 287 : 367;
    lv_obj_t *surface = box(app.content, 0, top, 402, height, false);
    centered(text(surface, show_after ? "Final surface" : "Initial surface", 0, 8, 402, &font_ui_20,
                  false));
    mesh_front_surface(surface, show_after ? w.after : w.before, 6, 32, 390, final ? 152 : 232);
    centered(text(surface, "Drag to rotate", 0, final ? 198 : 278, 402, &font_ui_15, true));
    mesh_front_axes(surface, 0, final ? 200 : 280, 80, 80);
    mesh_height_legend(surface, s.min, s.max, 104, final ? 232 : 312, 150);
    mesh_icon_button(surface, "maximize", "mesh_reset", 334, final ? 224 : 304);
    if (final)
        mesh_icon_button(surface, "arrow-left-right", "screw:toggle_mesh", 276, 224);
    lv_obj_t *p = box(app.content, 414, top, 260, height, false);
    text(p, final ? "Measured changes" : "Initial measurements", 16, 16, 228, &font_ui_20, false);
    char value[80];
    snprintf(value, sizeof(value), "%d × %d", s.rows, s.cols);
    stat_row(p, "Grid", value, 58, false);
    if (final) {
        const char *names[] = {"Z range", "Min", "Max"};
        double initial_values[] = {before.max - before.min, before.min, before.max};
        double final_values[] = {after.max - after.min, after.min, after.max};
        double tolerance = .020;
        double gain = initial_values[0] - final_values[0];
        for (int i = 0; i < 3; i++) {
            int y = 96 + i * 32;
            text(p, names[i], 16, y, 64, &font_ui_17, true);
            snprintf(value, sizeof(value), "%.3f", initial_values[i]);
            lv_obj_t *old = text(p, value, 80, y, 70, &font_ui_17, false);
            centered(old);
            centered(text(p, "→", 148, y, 24, &font_ui_17, true));
            snprintf(value, sizeof(value), "%.3f", final_values[i]);
            lv_obj_t *now = text(p, value, 172, y, 72, &font_ui_17, false);
            centered(now);
            double improvement = i == 0 ? gain : fabs(initial_values[i]) - fabs(final_values[i]);
            if (fabs(improvement) > tolerance)
                lv_obj_set_style_text_color(now,
                                            lv_color_hex(improvement > 0 ? 0x77bfa8 : 0xf27676), 0);
        }
        const char *summary = gain > tolerance    ? "Alignment improved"
                              : gain < -tolerance ? "Bed variation increased"
                                                  : "No clear improvement";
        /* The result block shares the reset icon's vertical center (248). */
        lv_obj_t *result = box(p, 16, 210, 228, 76, false);
        lv_obj_set_style_bg_opa(result, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(result, 0, 0);
        lv_obj_set_style_pad_all(result, 0, 0);
        lv_obj_set_style_pad_row(result, 4, 0);
        lv_obj_set_flex_flow(result, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_flex_align(result, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER,
                              LV_FLEX_ALIGN_CENTER);
        lv_obj_t *status = text(result, summary, 0, 0, 228, &font_ui_17, false);
        centered(status);
        lv_obj_set_style_text_color(status,
                                    lv_color_hex(gain > tolerance    ? 0x77bfa8
                                                 : gain < -tolerance ? 0xf27676
                                                                     : 0xe8ae69),
                                    0);
        const char *stop_warning = S("bed_screws.result_warning");
        if (w.stage == DONE && *stop_warning) {
            lv_obj_t *warning = text(result, stop_warning, 0, 0, 228, &font_ui_15, false);
            centered(warning);
            lv_obj_set_style_text_color(warning, lv_color_hex(0xf27676), 0);
        }
        if (w.stage == LIMITED) {
            bool trial = B("bed_screws.decision.trial_available");
            lv_obj_t *warning = text(result,
                                     trial ? "A small trial may help or worsen it."
                                           : "Shimming may help remaining low areas.",
                                     0, 0, 228, &font_ui_15, false);
            centered(warning);
            lv_obj_set_style_text_color(warning, lv_color_hex(0xe8ae69), 0);
            if (trial)
                button_fixed(app.content, "Try a small adjustment", 0, 402, 330, 64, "screw:trial",
                             false);
        }
        primary("Finish", "screw:exit");
    } else {
        snprintf(value, sizeof(value), "%.3f mm", before.max - before.min);
        stat_row(p, "Z range", value, 96, false);
        snprintf(value, sizeof(value), "%.3f mm", before.min);
        stat_row(p, "Minimum", value, 134, false);
        snprintf(value, sizeof(value), "%.3f mm", before.max);
        stat_row(p, "Maximum", value, 172, false);
        primary(w.outcome == CURVATURE ? "Verify surface" : "Adjust screws", "screw:next");
    }
}
/* One status layout for both fixtures and service-driven sessions. */
static void status_view(void) {
    static const char *cancel[] = {"Waiting for the current printer command",
                                   "Turning off heaters and parking bed"};
    static const char *prepare[] = {"Unloading filament", "Homing X, Y, Z",
                                    "Cleaning nozzle",    "Heat-soaking bed",
                                    "Aligning Z",         "Checking bed above screws",
                                    "Meshing bed"};
    static const char *check[] = {"Waiting for the bed to settle", "Measuring reference points",
                                  "Calculating next guidance"};
    static const char *verify[] = {"Meshing bed", "Comparing surface alignment"};
    static const char *cart_update[] = {"Meshing bed with Cartographer",
                                        "Calculating next adjustment"};
    static const char *cart_ready[] = {"Moving Cartographer above the screw",
                                       "Capturing live starting reading"};
    static const char *probe_ready[] = {"Measuring reference points", "Moving to screw location"};
    bool preparing = w.stage == HEAT || w.stage == SURVEY;
    const char **labels = w.stage == CANCELLING                            ? cancel
                          : preparing                                      ? prepare
                          : (w.stage == BROAD_CHECK && w.use_cartographer) ? cart_update
                          : w.stage == PREPARE_ADJUST
                              ? (w.use_cartographer ? cart_ready : probe_ready)
                          : (w.stage == SETTLE || w.stage == CHECK) ? check
                                                                    : verify;
    int count = preparing ? 7 : labels == check ? 3 : 2;
    int current = preparing          ? (w.stage == SURVEY ? 6 : (w.progress < 6 ? w.progress : 5))
                  : w.stage == CHECK ? 1
                                     : 0;
    const char *soak = NULL;
    if (!runtime() && preparing && current == 3)
        soak = w.extended_soak ? "Bed heat soak: 9:45 remaining" : "Bed heat soak: 1:15 remaining";
    const cJSON *steps = NULL;
    if (runtime()) {
        steps = J(preparing ? "bed_screws.prep_steps" : "bed_screws.progress_steps");
        if (w.stage == CANCELLING && (int)N("bed_screws.stage") != CANCELLING)
            steps = NULL;
        if (cJSON_GetArraySize(steps))
            count = cJSON_GetArraySize(steps);
        else {
            steps = NULL;
            current = 0;
        }
        if (preparing && !strncmp(S("bed_screws.message"), "Bed heat soak:", 14))
            soak = S("bed_screws.message");
    }
    for (int row = 0; row < count; row++) {
        const cJSON *step = steps ? cJSON_GetArrayItem(steps, row) : NULL;
        const char *state = step             ? jstr(step, "state", "")
                            : row < current  ? "done"
                            : row == current ? "current"
                                             : "pending";
        bool done = !strcmp(state, "done"), active = !strcmp(state, "current");
        if (done || active)
            icon(app.content, done ? "check" : "activity", 26, 108 + row * 26, 24,
                 lv_color_hex(done ? 0x77bfa8 : 0x5ba6ff));
        else
            text(app.content, "·", 32, 108 + row * 26, 24, &font_ui_17, true);
        text(app.content, step ? jstr(step, "label", "") : labels[row], 64, 108 + row * 26, 580,
             &font_ui_18, !active);
    }
    if (soak)
        centered(text(app.content, soak, 24, 332, 626, &font_ui_18, false));
    w.busy = box(app.content, 24, 365, 626, 10, false);
    lv_obj_set_style_bg_color(w.busy, app.accent, 0);
    lv_obj_set_style_border_width(w.busy, 0, 0);
}
/* Reflow the existing 674-unit layout across the hidden navigation area.
 * Fonts, icons, checkboxes and the square bed schematic retain native sizes. */
static void expand_width(lv_obj_t *parent) {
    bool flex = lv_obj_get_style_layout(parent, 0) == LV_LAYOUT_FLEX;
    for (unsigned i = 0; i < lv_obj_get_child_cnt(parent); i++) {
        lv_obj_t *child = lv_obj_get_child(parent, i);
        int width = lv_obj_get_width(child), height = lv_obj_get_height(child),
            x = lv_obj_get_x(child);
        if (!flex && (lv_obj_get_style_align(child, 0) == LV_ALIGN_DEFAULT ||
                      lv_obj_get_style_align(child, 0) == LV_ALIGN_TOP_LEFT))
            lv_obj_set_x(child, lround(lv_obj_get_x(child) * 768. / 674.));
        if (flex || (width <= 80 && height <= 80 && height > 10))
            continue;
        if (lv_obj_get_style_width(child, 0) != LV_SIZE_CONTENT)
            lv_obj_set_width(child, lround((x + width) * 768. / 674.) - lround(x * 768. / 674.));
        expand_width(child);
    }
}
void bed_screw_wizard_view(void) {
    sync_live();
    if (strcmp(app.route, "bed_screw"))
        return;
    lv_obj_set_pos(app.content, 16, 0);
    lv_obj_set_size(app.content, 768, 480);
    w.reading = w.map = w.feedback = w.busy = NULL;
    if (!w.timer)
        w.timer = lv_timer_create(timer_tick, 100, NULL);
    lv_timer_resume(w.timer);
    const char *title = w.stage == INTRO                          ? "Bed screw adjustment"
                        : w.stage == PREP                         ? "Preparation"
                        : (w.stage == HEAT || w.stage == SURVEY)  ? "Preparing the printer"
                        : w.stage == BASELINE                     ? "Initial bed surface"
                        : w.stage == CANCELLING                   ? "Cancelling adjustment"
                        : w.stage == PREPARE_ADJUST               ? "Preparing screw adjustment"
                        : w.stage == ADJUST                       ? "Adjust the screws"
                        : w.stage == SETTLE || w.stage == CHECK   ? "Checking the adjustment"
                        : w.stage == BROAD_CHECK                  ? "Verifying screw adjustment"
                        : w.stage == VERIFY                       ? "Verifying bed surface"
                        : (w.stage == DONE || w.stage == LIMITED) ? "Adjustment results"
                        : w.stage == FAILURE                      ? "Adjustment stopped"
                                                                  : "Preview setup";
    if (w.stage != BASELINE) {
        text(app.content, title, 0, 23, 674, &font_heading_28, false);
        rule(app.content, 0, 78, 674, 2);
    }
    if (w.stage != LIMITED && w.stage != FAILURE && w.stage != CANCELLING)
        button_fixed(app.content, "Cancel", 0, 402, 160, 64, "screw:cancel", false);
    if (w.stage == INTRO) {
        text(app.content,
             "The printer will heat the bed and nozzle, clean the nozzle, "
             "and measure the bed with PR Touch or Cartographer.\n\n"
             "You will rotate the bed screws following the on-screen guidance. "
             "Adjustments are based on the whole bed surface.",
             0, 110, 674, &font_ui_20, false);
        lv_obj_t *notice = box(app.content, 0, 337, 674, 48, false);
        lv_obj_set_style_bg_opa(notice, 0, 0);
        lv_obj_set_style_border_width(notice, 0, 0);
        lv_obj_set_flex_flow(notice, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(notice, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER,
                              LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(notice, 12, 0);
        lv_obj_t *mark = box(notice, 0, 0, 28, 28, false);
        lv_obj_set_style_radius(mark, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_opa(mark, 0, 0);
        lv_obj_set_style_border_width(mark, 2, 0);
        lv_obj_set_style_border_color(mark, lv_color_hex(0xee7272), 0);
        lv_obj_t *exclamation = text(mark, "!", 0, 0, 28, &font_ui_20, false);
        lv_obj_set_style_text_color(exclamation, lv_color_hex(0xee7272), 0);
        centered(exclamation);
        lv_obj_align(exclamation, LV_ALIGN_CENTER, 0, 0);
        lv_obj_t *risk = text(notice, "Experimental feature — use at your own risk", 0, 0, 600,
                              &font_ui_24, false);
        lv_obj_set_width(risk, LV_SIZE_CONTENT);
        lv_obj_set_style_text_color(risk, lv_color_hex(0xee7272), 0);
        primary("Accept & continue", "screw:next");
    } else if (w.stage == PREP) {
        text(app.content, "Before starting", 0, 111, 314, &font_ui_20, false);
        const char *steps[] = {"Clear the bed", "Fit the plate, if needed", "Close the door"};
        for (int i = 0; i < 3; i++) {
            lv_obj_t *n = box(app.content, 0, 155 + i * 53, 28, 28, false);
            lv_obj_set_style_radius(n, LV_RADIUS_CIRCLE, 0);
            char number[4];
            snprintf(number, sizeof(number), "%d", i + 1);
            centered(text(n, number, 0, 4, 28, &font_ui_16, true));
            text(app.content, steps[i], 44, 155 + i * 53, 270, &font_ui_20, false);
        }
        rule(app.content, 337, 112, 1, 220);
        text(app.content, "Calibration settings", 380, 111, 294, &font_ui_20, false);
        const char *heater_keys[] = {"heater_bed", "extruder"};
        for (int i = 0; i < 2; i++) {
            char value[48], action[64];
            const char *name = i ? "Nozzle" : "Bed";
            snprintf(value, sizeof(value), "%g °C", i ? w.nozzle_temperature : w.bed_temperature);
            snprintf(action, sizeof(action), "screw:temperature:%s", heater_keys[i]);
            int width = i ? 156 : 136;
            lv_obj_t *field =
                button_fixed(app.content, "", i ? 518 : 372, 145, width, 52, action, false);
            lv_obj_set_style_bg_opa(field, 0, 0);
            lv_obj_set_style_border_width(field, 0, 0);
            lv_obj_set_y(field, 145);
            lv_obj_set_height(field, 52);
            lv_point_t name_size, value_size;
            lv_txt_get_size(&name_size, name, &font_ui_17, 0, 0, 200, LV_TEXT_FLAG_NONE);
            lv_txt_get_size(&value_size, value, &font_ui_17, 0, 0, 200, LV_TEXT_FLAG_NONE);
            int value_x = 8 + name_size.x + 10;
            text(field, name, 8, 17, name_size.x, &font_ui_17, false);
            text(field, value, value_x, 17, value_size.x, &font_ui_17, false);
            icon(field, "pencil", value_x + value_size.x + 5, 18, 16, lv_color_hex(0xa4aebb));
        }
        lv_obj_t *soak =
            button_fixed(app.content, "", 372, 197, 302, 48, "screw:toggle_soak", false);
        lv_obj_set_style_bg_opa(soak, 0, 0);
        lv_obj_set_style_border_width(soak, 0, 0);
        lv_obj_set_y(soak, 197);
        lv_obj_set_height(soak, 48);
        lv_obj_t *soak_check = box(soak, 8, 8, 32, 32, w.extended_soak);
        lv_obj_clear_flag(soak_check, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_add_flag(soak_check, LV_OBJ_FLAG_EVENT_BUBBLE);
        lv_obj_set_style_radius(soak_check, 6, 0);
        if (w.extended_soak)
            icon(soak_check, "check", 4, 4, 24, lv_color_hex(0xffffff));
        text(soak, "Use 10-minute bed soak", 52, 14, 240, &font_ui_17, false);
        if (!w.managed) {
            lv_obj_t *use =
                button_fixed(app.content, "", 372, 245, 302, 48, "screw:toggle_cart", false);
            lv_obj_set_style_bg_opa(use, 0, 0);
            lv_obj_set_style_border_width(use, 0, 0);
            lv_obj_set_y(use, 245);
            lv_obj_set_height(use, 48);
            lv_obj_t *check = box(use, 8, 8, 32, 32, w.cartographer);
            lv_obj_clear_flag(check, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_add_flag(check, LV_OBJ_FLAG_EVENT_BUBBLE);
            lv_obj_set_style_radius(check, 6, 0);
            if (w.cartographer)
                icon(check, "check", 4, 4, 24, lv_color_hex(0xffffff));
            text(use, "Use Cartographer", 52, 14, 240, &font_ui_17, false);
            if (w.cartographer) {
                lv_obj_t *confirm =
                    button_fixed(app.content, "", 372, 293, 302, 48, "screw:confirm_cart", false);
                lv_obj_set_style_bg_opa(confirm, 0, 0);
                lv_obj_set_style_border_width(confirm, 0, 0);
                lv_obj_set_y(confirm, 293);
                lv_obj_set_height(confirm, 48);
                lv_obj_t *tick = box(confirm, 8, 8, 32, 32, w.cart_confirmed);
                lv_obj_clear_flag(tick, LV_OBJ_FLAG_CLICKABLE);
                lv_obj_add_flag(tick, LV_OBJ_FLAG_EVENT_BUBBLE);
                lv_obj_set_style_radius(tick, 6, 0);
                if (w.cart_confirmed)
                    icon(tick, "check", 4, 4, 24, lv_color_hex(0xffffff));
                text(confirm, "Cartographer is set up\nfor meshing only", 52, 5, 240, &font_ui_16,
                     false);
            }
        }
        const char *sensor = w.cartographer && w.cart_confirmed
                                 ? "PR Touch: homing and probing · Cartographer: bed meshing"
                             : w.cartographer ? "Confirm meshing-only setup to use Cartographer."
                                              : "PR Touch handles homing and bed meshing.";
        lv_obj_t *notice = box(app.content, 0, 355, 674, 36, false);
        lv_obj_set_style_bg_opa(notice, 0, 0);
        lv_obj_set_style_border_width(notice, 0, 0);
        lv_obj_set_style_pad_all(notice, 0, 0);
        lv_obj_set_style_pad_column(notice, 12, 0);
        lv_obj_set_flex_flow(notice, LV_FLEX_FLOW_ROW);
        lv_obj_set_flex_align(notice, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER,
                              LV_FLEX_ALIGN_CENTER);
        bool warning = w.cartographer && !w.cart_confirmed;
        lv_color_t colour = lv_color_hex(warning ? 0xe8ae69 : 0x77bfa8);
        lv_obj_t *attention = box(notice, 0, 0, 24, 24, false);
        lv_obj_set_style_radius(attention, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_color(attention, colour, 0);
        if (warning) {
            lv_obj_t *mark = text(attention, "!", 0, 1, 24, &font_ui_18, false);
            centered(mark);
            lv_obj_set_style_text_color(mark, colour, 0);
        } else {
            static const lv_point_t points[] = {{5, 12}, {10, 17}, {19, 6}};
            lv_obj_t *tick = lv_line_create(attention);
            lv_line_set_points(tick, points, 3);
            lv_obj_set_style_line_color(tick, colour, 0);
            lv_obj_set_style_line_width(tick, 2, 0);
        }
        lv_obj_t *note = text(notice, sensor, 0, 0, 634, &font_ui_17, false);
        centered(note);
        lv_obj_set_width(note, LV_SIZE_CONTENT);
        lv_obj_set_style_text_color(note, colour, 0);
        primary("Heat and measure", "screw:next");
    } else if (w.stage == BASELINE || w.stage == DONE || w.stage == LIMITED)
        mesh_review(w.stage != BASELINE);
    else if (w.stage == HEAT || w.stage == SURVEY || w.stage == SETTLE || w.stage == CHECK ||
             w.stage == BROAD_CHECK || w.stage == VERIFY || w.stage == PREPARE_ADJUST ||
             w.stage == CANCELLING)
        status_view();
    else if (w.stage == ADJUST) {
        diagram();
        lv_obj_t *p = box(app.content, 316, 96, 358, 287, false);
        int instruction_y = w.use_cartographer ? 20 : 63;
        text(p,
             runtime() ? w.knob
             : w.round ? "Rear-left knob"
                       : "Front-right knob",
             24, instruction_y, 310, &font_ui_24, false);
        text(p, w.reverse ? "Rotate counterclockwise" : "Rotate clockwise", 24, instruction_y + 38,
             310, &font_ui_24, false);
        char amount[48];
        if (runtime() && fabs(w.turns) > .00001)
            snprintf(amount, sizeof(amount), "About 1/%d turn", (int)lround(1 / fabs(w.turns)));
        else
            snprintf(amount, sizeof(amount), "About %s turn", w.round ? "1/16" : "1/8");
        text(p, amount, 24, instruction_y + 78, 310, &font_ui_24, false);
        if (*w.correction)
            text(p, w.correction, 24, w.use_cartographer ? 139 : 204, 310, &font_ui_16, true);
        if (w.use_cartographer) {
            w.feedback = box(p, 14, 177, 330, 96, false);
            lv_obj_set_style_border_width(w.feedback, 2, 0);
            w.reading = text(w.feedback, "Turn slowly", 14, 18, 302, &font_ui_24, false);
            centered(w.reading);
            lv_obj_align(w.reading, LV_ALIGN_CENTER, 0, 0);
            live_label();
        }
        lv_obj_t *next = primary("Next", "screw:next");
        lv_obj_set_style_opa(next, 100, LV_STATE_DISABLED);
        if (runtime() && w.use_cartographer && !B("bed_screws.adjustment_ready"))
            lv_obj_add_state(next, LV_STATE_DISABLED);
    } else if (w.stage == FAILURE) {
        if (!app.overlay)
            ui_notice(strstr(S("bed_screws.message"), "Cartographer") ? "Cartographer unavailable"
                                                                      : "Bed screw adjustment",
                      S("bed_screws.message"));
#ifdef BED_SCREW_PREVIEW
    } else if (w.stage == OPTIONS) {
        char model[64];
        snprintf(model, sizeof(model), "Model: %s", models[w.model]);
        button_fixed(app.content, model, 0, 113, 216, 60, "screw:cycle_model", false);
        button_fixed(app.content, "Cartographer fitted", 229, 113, 216, 60, "screw:cart",
                     w.cartographer);
        button_fixed(app.content, "PR Touch only", 458, 113, 216, 60, "screw:probe",
                     !w.cartographer);
        text(app.content, "SIMULATED ADJUSTMENT", 0, 186, 674, &font_ui_15, true);
        for (int i = 0; i < 6; i++) {
            char action[40];
            snprintf(action, sizeof(action), "screw:outcome:%d", i);
            button_fixed(app.content, outcomes[i], (i % 2) * 344, 207 + (i / 2) * 64, 330, 60,
                         action, w.outcome == (Outcome)i);
        }
        primary("Return to preview", "screw:resume");
#endif
    }
    lv_obj_update_layout(app.content);
    expand_width(app.content);
    lv_obj_update_layout(app.content);
    if (runtime() && !w.busy && w.stage != ADJUST)
        lv_timer_pause(w.timer);
}
bool bed_screw_wizard_action(const char *a) {
    if (temperature_editor(a))
        return true;
    if (runtime() && w.stage == FAILURE && !strcmp(a, "close"))
        a = "screw:exit";
    if (runtime()) {
        if (!strncmp(a, "route:", 6) && !strcmp(app.route, "bed_screw"))
            return true;
        if (!strcmp(a, "back") && !strcmp(app.route, "bed_screw"))
            a = "screw:cancel";
        if (strncmp(a, "screw:", 6))
            return false;
        if (!strcmp(a, "screw:open")) {
            if (B("bed_screws.active")) {
                sync_live();
                ui_route("bed_screw", false);
                return true;
            }
            w.live_session[0] = 0;
            w.starting = false;
            w.extended_soak = false;
            w.managed = B("cartographer.available");
            w.cartographer = w.managed && B("cartographer.enabled");
            w.cart_confirmed = w.use_cartographer = w.cartographer;
            w.bed_temperature = 50;
            w.nozzle_temperature = 140;
            go(INTRO);
            ui_route("bed_screw", false);
        } else if (!strcmp(a, "screw:toggle_soak") && w.stage == PREP) {
            w.extended_soak = !w.extended_soak;
            app.dirty = true;
        } else if (!strcmp(a, "screw:toggle_cart") && w.stage == PREP && !w.managed) {
            w.cartographer = !w.cartographer;
            w.cart_confirmed = false;
            app.dirty = true;
        } else if (!strcmp(a, "screw:confirm_cart") && w.stage == PREP && w.cartographer &&
                   !w.managed) {
            w.cart_confirmed = !w.cart_confirmed;
            app.dirty = true;
        } else if (!strcmp(a, "screw:next") && w.stage == INTRO)
            go(PREP);
        else if (!strcmp(a, "screw:next") && w.stage == PREP) {
            static unsigned start_id;
            snprintf(w.live_session, sizeof(w.live_session), "%08x-%08x", (unsigned)lv_tick_get(),
                     ++start_id);
            w.starting = true;
            go(HEAT);
            send_wizard("start");
        } else if (!strcmp(a, "screw:next") && w.stage == ADJUST && w.use_cartographer &&
                   !B("bed_screws.adjustment_ready"))
            return true;
        else if (!strcmp(a, "screw:next"))
            send_wizard(w.stage == ADJUST ? "check" : "next");
        else if (!strcmp(a, "screw:trial"))
            send_wizard("trial");
        else if (!strcmp(a, "screw:toggle_mesh")) {
            w.view_after = !w.view_after;
            app.dirty = true;
        } else if (!strcmp(a, "screw:cancel") || !strcmp(a, "screw:exit")) {
            bool active = B("bed_screws.active") || w.starting;
            if (active)
                send_wizard(!strcmp(a, "screw:cancel") ? "cancel" : "finish");
            if (active && !strcmp(a, "screw:cancel")) {
                go(CANCELLING);
                return true;
            }
            if (!active || !strcmp(a, "screw:cancel") || w.stage == DONE || w.stage == LIMITED ||
                w.stage == FAILURE) {
                if (w.timer)
                    lv_timer_pause(w.timer);
                w.reading = w.map = w.feedback = w.busy = NULL;
                w.stage = INTRO;
                ui_route("calibration", true);
            }
        }
        return true;
    }
#ifdef BED_SCREW_PREVIEW
    if (!app.fixture)
        return false;
    if (!strcmp(app.route, "bed_screw") && !strcmp(a, "back"))
        return true;
    if (!strcmp(app.route, "bed_screw") && !strncmp(a, "route:", 6)) {
        w.turning = false;
        go(INTRO);
        ui_route(a + 6, true);
        return true;
    }
    if (strncmp(a, "screw:", 6))
        return false;
    if (!strcmp(a, "screw:open") || !strcmp(a, "screw:restart")) {
        w.round = w.progress = w.angle = 0;
        w.turning = w.reverse = w.view_after = false;
        w.correction[0] = 0;
        w.extended_soak = w.cartographer = w.cart_confirmed = w.use_cartographer = false;
        w.managed = false;
        w.bed_temperature = 50;
        w.nozzle_temperature = 140;
        refresh_meshes();
        go(INTRO);
        ui_route("bed_screw", false);
    } else if (!strcmp(a, "screw:options")) {
        if (w.stage != OPTIONS) {
            w.turning = false;
            w.resume = w.stage;
            go(OPTIONS);
        }
    } else if (!strcmp(a, "screw:resume"))
        go(w.resume);
    else if (!strcmp(a, "screw:cycle_model")) {
        w.model = (w.model + 1) % 3;
        app.dirty = true;
    } else if (!strcmp(a, "screw:toggle_soak") && w.stage == PREP) {
        w.extended_soak = !w.extended_soak;
        app.dirty = true;
    } else if (!strcmp(a, "screw:toggle_cart") && w.stage == PREP) {
        w.cartographer = !w.cartographer;
        w.cart_confirmed = false;
        app.dirty = true;
    } else if (!strcmp(a, "screw:confirm_cart") && w.stage == PREP && w.cartographer) {
        w.cart_confirmed = !w.cart_confirmed;
        app.dirty = true;
    } else if (!strcmp(a, "screw:cart")) {
        w.cartographer = true;
        w.cart_confirmed = false;
        app.dirty = true;
    } else if (!strcmp(a, "screw:probe")) {
        w.cartographer = false;
        app.dirty = true;
    } else if (!strncmp(a, "screw:model:", 12)) {
        int v = atoi(a + 12);
        if (v >= 0 && v < 3)
            w.model = v;
        app.dirty = true;
    } else if (!strncmp(a, "screw:outcome:", 14)) {
        int v = atoi(a + 14);
        if (v >= 0 && v < 6) {
            w.outcome = (Outcome)v;
            refresh_meshes();
        }
        app.dirty = true;
    } else if (!strcmp(a, "screw:toggle_mesh") && (w.stage == DONE || w.stage == LIMITED)) {
        w.view_after = !w.view_after;
        app.dirty = true;
    } else if (!strcmp(a, "screw:turn") && w.stage == ADJUST) {
        w.turn_started = lv_tick_get();
        w.turning = true;
        w.progress = 0;
    } else if (!strcmp(a, "screw:cancel") || !strcmp(a, "screw:exit")) {
        w.turning = false;
        go(INTRO);
        ui_route("calibration", true);
    } else if (!strcmp(a, "screw:next")) {
        w.turning = false;
        switch (w.stage) {
        case INTRO:
            go(PREP);
            break;
        case PREP:
            w.use_cartographer = w.cartographer && w.cart_confirmed;
            go(HEAT);
            break;
        case HEAT:
            go(SURVEY);
            break;
        case SURVEY:
            go(BASELINE);
            break;
        case BASELINE:
            go(w.outcome == CURVATURE ? VERIFY : ADJUST);
            break;
        case ADJUST:
            go(SETTLE);
            break;
        case SETTLE:
            go(CHECK);
            break;
        case CHECK:
            after_check();
            break;
        case BROAD_CHECK:
            w.outcome = GOOD;
            after_check();
            break;
        case VERIFY:
            go(DONE);
            break;
        default:
            break;
        }
    }
    return true;
#else
    return false;
#endif
}
