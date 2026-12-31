#include "screen.h"
#include "../features/cartographer-toggle/cartographer_toggle.h"
#include "../features/first_run/screens.h"
#include "presentation_policy.h"
#include <math.h>
#include <stdio.h>
#include <string.h>

uint32_t printer_startup_timeout_ms(void) {
    double configured = N("printer_startup_timeout_ms");
    return isfinite(configured) && configured >= 1000 && configured <= 7200000
               ? (uint32_t)configured
               : PRINTER_STARTUP_TIMEOUT_MS;
}

static const PresentationPolicy policies[] = {
#define POLICY(name, surface, caption, title, detail)                                              \
    [PRESENTATION_##name] = {PRESENTATION_##name, surface, caption, title, detail},
#include "presentation_policy.def"
#undef POLICY
};

#define POLICY(name, surface, caption, title, detail)                                              \
    _Static_assert(((surface) != PROGRESS && (surface) != WARNING) || sizeof(caption) > 1,         \
                   #name " requires a sidebar caption");                                           \
    _Static_assert(((surface) != EXCEPTION && (surface) != WARNING && (surface) != PROGRESS) ||    \
                       (sizeof(title) > 1 && sizeof(detail) > 1),                                  \
                   #name " requires an explanation");
#include "presentation_policy.def"
#undef POLICY

ConnectionMode presentation_connection_state(void) {
    if (!app.service_link && app.ever_service)
        return CONNECTION_SERVICE_LOST;
    const char *state = S("status.webhooks.state");
    bool complete = app.connected && !strcmp(state, "ready") &&
                    cJSON_GetArraySize(J("settings")) > 0 && cJSON_GetArraySize(J("heaters")) > 0;
    if (complete &&
        ((!app.restart_waiting && app.ever_ready) || B("status.motor_control.motor_ready")))
        return CONNECTION_READY;
    return app.ever_ready || !strcmp(state, "error") || !strcmp(state, "shutdown")
               ? CONNECTION_LOST
               : CONNECTION_STARTING;
}
ConnectionMode ui_connection_mode(void) {
    ConnectionMode mode = presentation_connection_state();
    if ((app.restart_waiting || B("klipper_restarting") ||
         (mode == CONNECTION_STARTING && app.restart_expired)) &&
        mode != CONNECTION_SERVICE_LOST)
        return CONNECTION_LOST;
    return mode;
}
bool bed_screw_navigation_locked(void) {
#ifdef SCREEN_BED_SCREW_ADJUST
    if (!strcmp(app.route, "bed_screw") || B("bed_screws.active"))
        return true;
    cJSON *op;
    cJSON_ArrayForEach(op, J("operations")) {
        const char *action = jstr(op, "action", "");
        if (!strcmp(action, "screw_wizard"))
            return true;
    }
    return false;
#else
    return false;
#endif
}

bool presentation_printer_ready(void) {
    return app.connected && !strcmp(S("status.webhooks.state"), "ready") &&
           cJSON_GetArraySize(J("settings")) > 0 && cJSON_GetArraySize(J("heaters")) > 0 &&
           !app.restart_waiting && !B("klipper_restarting");
}

CfsStartup presentation_cfs_startup(void) {
    /* Only an explicit false enables the startup UI on newer Klipper builds. */
    if (!cJSON_IsFalse(J("status.box.cfs_ready")))
        return CFS_NONE;
    if (!strcmp(S("status.box.startup_phase"), "error") || *S("status.box.startup_error"))
        return CFS_ERROR;
    return CFS_WAITING;
}

bool presentation_motors_pending(void) {
    return app.connected && !strcmp(S("status.webhooks.state"), "ready") &&
           !B("status.motor_control.motor_ready");
}

static PresentationStage printer_stage(void) {
    const char *state = S("status.webhooks.state");
    if (app.restart_waiting && !app.restart_expired && !presentation_motors_pending())
        return PRESENTATION_RESTARTING;
    if (B("klipper_restarting") && !app.restart_waiting)
        return PRESENTATION_EXPECTED_RESTART;
    if (!strcmp(state, "error") || !strcmp(state, "shutdown"))
        return PRESENTATION_PRINTER_LOST;
    if (presentation_motors_pending())
        return app.restart_expired ? PRESENTATION_PRINTER_LOST : PRESENTATION_MOTORS;
    if (presentation_printer_ready())
        return app.printing || app.paused ? PRESENTATION_PRINTING : PRESENTATION_READY;
    return app.restart_expired || app.ever_ready ? PRESENTATION_PRINTER_LOST
                                                 : PRESENTATION_STARTING;
}

bool presentation_firmware_recovery(void) {
    return app.service_link && printer_stage() == PRESENTATION_PRINTER_LOST;
}

const char *presentation_print_alert_route(void) {
    if (B("status.print_watch.no_extrusion_prompt_active") ||
        !strcmp(S("gcode_prompt.title"), "Filament may not be extruding"))
        return "no_extrusion";
    if (J("gcode_prompt.filament") || B("status.print_watch.failed_prompt_active") ||
        !strcmp(S("gcode_prompt.title"), "Print needs attention"))
        return "failed_print";
    return "";
}

bool presentation_failed_print_active(void) {
    return *presentation_print_alert_route() != 0;
}

static bool filament_attendance(void) {
    if (app.printing && !app.paused)
        return false;
    if (J("gcode_prompt.filament"))
        return true;
    cJSON *operation = J("status.box.operation");
    if (strcmp(jstr(operation, "state", ""), "running"))
        return false;
    cJSON *step;
    cJSON_ArrayForEach(step, J("status.box.operation.steps")) {
        const char *name = jstr(step, "name", "");
        if (!strcmp(jstr(step, "state", ""), "active") &&
            (!strcmp(name, "insert") || !strcmp(name, "pull")))
            return true;
    }
    return false;
}

bool presentation_service_recovery(void) {
    return presentation_no_extrusion_pause() || filament_attendance() ||
           (app.paused && presentation_failed_print_active());
}

bool presentation_paused_service(void) {
    /* Page visibility is not motion authorization. The backend's availability
     * contract and fresh Klipper guard decide which controls actually work. */
    return presentation_service_recovery() || app.paused;
}

bool presentation_no_extrusion_pause(void) {
    return app.paused && (B("status.print_watch.no_extrusion_parking") ||
                          !strcmp(presentation_print_alert_route(), "no_extrusion"));
}

const PresentationPolicy *presentation_policy(void) {
    if (app.restart_waiting && !strcmp(app.restart_action, "system_reboot"))
        return &policies[PRESENTATION_SYSTEM_REBOOT];
    if (app.firmware_reconnecting || (app.service_link && B("firmware_updating")))
        return &policies[PRESENTATION_FIRMWARE_UPDATE];
    if (app.service_link && (!strcmp(app.route, "first_run") ||
                             (B("first_run.required") && !strcmp(app.route, "bed_debris"))))
        return &policies[PRESENTATION_WIZARD];
    /* On first boot the splash owns the framebuffer until a backend snapshot
     * selects the wizard or normal screen. Reconnects use our own error view. */
    if (app.update_reconnecting || (app.service_link && B("package_updating")))
        return &policies[PRESENTATION_PACKAGE_UPDATE];
    if (!app.service_link && app.ever_service)
        return &policies[PRESENTATION_BACKEND_LOST];
    PresentationStage stage = printer_stage();
    cJSON *operation;
    cJSON_ArrayForEach(operation, J("operations")) {
        if (!strcmp(jstr(operation, "action", ""), "export") && stage != PRESENTATION_PRINTING &&
            stage != PRESENTATION_PRINTER_LOST && !presentation_failed_print_active() &&
            !B("status.bed_inspection.blocked"))
            return &policies[PRESENTATION_LOG_EXPORT];
    }
    if (app.service_link && cartographer_screen_active())
        return &policies[PRESENTATION_HARDWARE_WORKFLOW];
    if (bed_screw_navigation_locked())
        return &policies[PRESENTATION_WIZARD];
    if (app.service_link && stage == PRESENTATION_READY && !presentation_failed_print_active() &&
        !B("first_run.required") && !B("firmware_status_pending") && B("software.connected") &&
        !B("platform.asleep") && !B("software_pending") && !B("boot_firmware.pending") &&
        !*S("software.stage") && jbool(J("availability.software_updates"), "enabled", true) &&
        !cJSON_GetArraySize(J("operations")) && views_firmware_success_pending())
        return &policies[PRESENTATION_FIRMWARE_COMPLETE];
    if (app.packages_complete && stage == PRESENTATION_READY && !presentation_failed_print_active())
        return &policies[PRESENTATION_PACKAGE_COMPLETE];
    return &policies[stage];
}

static bool listed(const char *value, const char *const *entries, size_t count) {
    for (size_t i = 0; i < count; i++)
        if (!strcmp(value, entries[i]))
            return true;
    return false;
}

enum PageScope { PRINTER, MOTORS };

bool presentation_blocks_page(const char *route) {
    static const struct {
        const char *route;
        enum PageScope scope;
    } pages[] = {
#define PAGE_SCOPE(route, scope) {route, scope},
#include "presentation_policy.def"
#undef PAGE_SCOPE
    };
    for (size_t i = 0; i < sizeof(pages) / sizeof(*pages); i++) {
        if (!strcmp(route, pages[i].route))
            return B("status.bed_inspection.blocked") ||
                   ((presentation_failed_print_active() || presentation_no_extrusion_pause()) &&
                    (strcmp(route, "objects") || presentation_no_extrusion_pause()) &&
                    !(presentation_paused_service() && !strcmp(route, "move"))) ||
                   !presentation_printer_ready() ||
                   (pages[i].scope == MOTORS && presentation_motors_pending());
    }
    return false;
}

bool presentation_allows_command(const char *name, const char *argument) {
    static const char *const local[] = {"boot_set",
                                        "system_reboot",
                                        "wifi_scan",
                                        "wifi_join",
                                        "first_run_finish",
                                        "first_run_features",
                                        "first_run_features_refresh",
                                        "preference",
                                        "timezone",
                                        "export",
                                        "usb_eject",
                                        "usb_format",
                                        "ack",
                                        "ack_errors",
                                        "update_seen",
                                        "update_result_seen",
                                        "update_check",
                                        "update_details",
                                        "update_automatic",
                                        "update_channel",
                                        "bridge_set",
                                        "bridge_register",
                                        "bridge_delete",
                                        "bridge_print_set",
                                        "bridge_cloud_set",
                                        "webui_set",
                                        "print_watch_set",
                                        "ssh_set"};
    static const char *const motor[] = {"home",
                                        "jog",
                                        "position",
                                        "motors",
                                        "extrude",
                                        "load",
                                        "unload",
                                        "rfid_refresh",
                                        "calibrate",
                                        "calibration_result",
                                        "mesh_profile",
                                        "screw_wizard",
                                        "first_run_calibrate",
                                        "start",
                                        "resume"};
    if (!app.service_link)
        return false;
    const PresentationPolicy *policy = presentation_policy();
    if (policy->surface == EXCEPTION)
        return policy->stage == PRESENTATION_FIRMWARE_COMPLETE &&
               !strcmp(name, "update_result_seen");
    if (!strcmp(name, "gcode_prompt_button"))
        return presentation_printer_ready();
    if (listed(name, local, sizeof(local) / sizeof(*local)))
        return true;
    if (presentation_firmware_recovery() &&
        (!strcmp(name, "firmware_restart") || !strcmp(name, "restart")))
        return true;
    if (B("status.bed_inspection.blocked") && strcmp(name, "cancel"))
        return false;
    if ((presentation_failed_print_active() || presentation_no_extrusion_pause()) &&
        strcmp(name, "exclude") && strcmp(name, "cancel") && strcmp(name, "light")) {
        /* Exceptional routes expose only service controls; the central backend
         * availability, not another pause-readiness decision, gates each. */
        const bool nozzle_adjust = !strcmp(name, "temperature") && !strcmp(argument, "extruder");
        const bool xy = (!strcmp(name, "jog") || !strcmp(name, "position")) &&
                        (!strcmp(argument, "X") || !strcmp(argument, "Y"));
        /* An ordinary failed-print alert needs XY inspection, not new
         * filament service authority. Preserve existing recovery controls. */
        const bool filament_service = presentation_no_extrusion_pause() || filament_attendance();
        const bool inspection = xy || !strcmp(name, "move_step");
        const bool allowed_surface =
            presentation_paused_service() &&
            (inspection || (filament_service && (!strcmp(name, "extrude") || nozzle_adjust)));
        if (!allowed_surface)
            return false;
        /* ui_control_reason applies the shared, parameter-specific availability. */
    }
    return presentation_printer_ready() &&
           (!presentation_motors_pending() || !listed(name, motor, sizeof(motor) / sizeof(*motor)));
}
