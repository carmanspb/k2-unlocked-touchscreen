/* Snapshot inputs for each view. Local drafts use app.dirty; live coordinate
 * and temperature labels use views_refresh(). Unrelated telemetry must not
 * rebuild a page and reset its touch gestures or activity animation. */
#include "screen.h"
#include <string.h>

typedef struct {
    const char *routes;
    const char *inputs[17];
} ViewSpec;
static const ViewSpec views[] = {
    {"home",
     {"settings", "platform.print_preview_busy", "platform.starting_file", "filament_activity",
      "status.box.external_primed",
      "status.filament_switch_sensor filament_sensor.filament_detected"}},
    {"move",
     {"settings", "status.toolhead.homed_axes", "status.stepper_enable",
      "status.extruder.can_extrude", "status.k2_cfs.fitted", "status.print_watch.paused_service"}},
    {"bed_screw", {"bed_screws", "cartographer"}},
    {"mesh", {"status.bed_mesh", "operations", "availability.calibrate"}},
    {"heat", {"settings"}},
    {"fans",
     {"settings", "status.fan", "status.fan_generic auxiliary_fan",
      "status.fan_generic exhaust_fan", "availability.fan:part", "availability.fan:side",
      "availability.fan:exhaust"}},
    {"filament|edit|materials|colors|mapping|mapping_pick",
     {"slots", "materials", "metadata", "cfs_units", "status.k2_cfs.online", "status.k2_cfs.fitted",
      "status.k2_cfs.active_slot", "status.box.external_primed", "status.box.boxes",
      "status.box.startup_error", "status.filament_switch_sensor filament_sensor",
      "platform.file_thumbnail", "filament_activity", "status.k2_cfs.rfid_supported",
      "status.k2_cfs.print_locked_slots", "status.k2_cfs.paused_profile_editable_slots",
      "status.box.partial_unload_available"}},
    {"files", {"files", "files_refresh", "settings"}},
    {"file",
     {"status.k2_cfs.fitted", "metadata", "file", "file_read", "platform.file_thumbnail", "slots",
      "settings"}},
    {"refill_sequence", {"refill", "slots"}},
    {"settings|display|timers|refill",
     {"prefs", "refill", "settings", "cfs_units", "status.k2_cfs.fitted"}},
    {"timelapse", {"platform.timelapse"}},
    {"cartographer",
     {"cartographer", "availability.cartographer", "hardware_stage", "micro_swiss.tuning"}},
    {"hardware",
     {"cartographer", "dxc2", "micro_swiss", "availability.dxc2", "availability.micro_swiss",
      "hardware_stage", "micro_swiss.tuning"}},
    {"first_run",
     {"wifi.networks", "wifi.wpa_state", "platform.printer_image", "hardware_draft", "cartographer",
      "dxc2", "micro_swiss", "first_run.z_align", "software_controls"}},
    {"network|ethernet|wifi|networks", {"wifi", "platform.interfaces"}},
    {"recordings", {"platform.recordings", "recordings_refresh", "platform.usb"}},
    {"storage|usb", {"platform.usb", "platform.usb_free", "platform.free"}},
    {"machine", {"platform.model", "platform.serial"}},
    {"system",
     {"software.release_id", "software.packages", "boot_firmware", "software_pending",
      "software.stage", "status.motor_control.motor_ready", "operations",
      "status.print_stats.state", "status.k2_cfs.change_pending", "status.idle_timeout.state",
      "bed_screws.active", "availability.software_updates"}},
    {"restart",
     {"platform", "settings", "model", "software.release_id", "status.toolhead.homed_axes",
      "status.motor_control.motor_ready", "boot_firmware"}},
    {"language|help|save",
     {"platform", "settings", "model", "software.release_id", "status.toolhead.homed_axes",
      "status.motor_control.motor_ready"}},
    {"software|update|installed",
     {"platform.timelapse", "software", "software_controls", "software_pending",
      "boot_firmware.pending", "operations", "status.print_stats.state",
      "status.k2_cfs.change_pending", "status.idle_timeout.state", "bed_screws.active"}},
    {"timezone", {"platform.timezone", "timezone_presets"}},
    {"calibration", {"settings", "bed_screws.enabled", "platform.model"}},
    {"history|errors", {"events", "operations"}},
    {"tune",
     {"status.gcode_move.speed_factor", "status.gcode_move.extrude_factor",
      "status.gcode_move.homing_origin"}},
    {"objects", {"status.exclude_object", "metadata"}},
    {"failed_print",
     {"gcode_prompt", "status.exclude_object", "status.box.filament_prompt", "status.box.recovery",
      "status.box.slots"}}};
static bool contains(const char *list, const char *route) {
    size_t length = strlen(route);
    for (const char *p = list; *p;) {
        const char *end = strchr(p, '|');
        size_t size = end ? (size_t)(end - p) : strlen(p);
        if (size == length && !strncmp(p, route, length))
            return true;
        if (!end)
            break;
        p = end + 1;
    }
    return false;
}
bool ui_view_changed(const cJSON *previous, const cJSON *current) {
    const char *base[] = {
        "connected", "status.webhooks.state",         "status.print_stats.state",
        "error",     "status.webhooks.state_message", "platform.connection_error"};
    for (unsigned i = 0; i < sizeof(base) / sizeof(base[0]); i++)
        if (!json_equal(jget(previous, base[i]), json_update_value(previous, current, base[i])))
            return true;
    bool found = false;
    for (unsigned i = 0; i < sizeof(views) / sizeof(views[0]); i++) {
        if (!contains(views[i].routes, app.route))
            continue;
        found = true;
        for (unsigned n = 0;
             n < sizeof(views[i].inputs) / sizeof(views[i].inputs[0]) && views[i].inputs[n]; n++) {
            const char *key = views[i].inputs[n];
            if (!json_equal(jget(previous, key), json_update_value(previous, current, key)))
                return true;
        }
        break;
    }
    /* A new, unregistered page remains correct; the registry is the efficient
     * contract, not a reason to silently stop refreshing an unfamiliar page. */
    return !found; /* An unregistered route conservatively refreshes. */
}
