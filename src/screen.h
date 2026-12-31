#ifndef SCREEN_H
#define SCREEN_H
#include "lvgl.h"
#include "cJSON.h"
#include <stdbool.h>
#include <stdint.h>
#define WIDTH 800
#define HEIGHT 480
#define LEFT 103
#define RIGHT 781
enum {
    SETTINGS_ROW_WIDTH = 674,
    SETTINGS_ROW_HEIGHT = 78,
    SETTINGS_CARD_GAP = 16,
    SETTINGS_ROW_PITCH = SETTINGS_ROW_HEIGHT + SETTINGS_CARD_GAP
};
LV_FONT_DECLARE(font_ui_12);
LV_FONT_DECLARE(font_ui_13);
LV_FONT_DECLARE(font_ui_14);
LV_FONT_DECLARE(font_ui_15);
LV_FONT_DECLARE(font_ui_16);
LV_FONT_DECLARE(font_ui_17);
LV_FONT_DECLARE(font_ui_18);
LV_FONT_DECLARE(font_ui_20);
LV_FONT_DECLARE(font_ui_22);
LV_FONT_DECLARE(font_ui_24);
LV_FONT_DECLARE(font_ui_25);
LV_FONT_DECLARE(font_ui_28);
LV_FONT_DECLARE(font_ui_30);
LV_FONT_DECLARE(font_ui_36);
LV_FONT_DECLARE(font_heading_28);
LV_FONT_DECLARE(font_heading_bold_24);
typedef struct {
    cJSON *data;
    lv_obj_t *screen, *nav, *content, *overlay, *title, *body, *footer;
    lv_obj_t *update_install, *update_install_status, *channel_buttons[3];
    uint64_t software_waiting;
    char firmware_result_dialog[129], firmware_success_receipt[129], package_result_dialog[129];
    unsigned channel_unlock_taps;
    bool channel_unlocked;
    lv_obj_t *release_list, *release_pages, *release_back;
    lv_obj_t *current[3], *target[3], *temperature_arrow[3], *positions[3], *position_targets[3],
        *position_arrows[3], *extrusion_temp, *status_label, *time_label, *layer_label, *progress,
        *percent;
    lv_obj_t *cfs_dots[4];
    char cfs_dot_slots[4][16];
    char route[48], control_tab[24], settings_tab[24], history[80][48];
    int history_count;
    bool select_feeding_cfs;
    int shown_temperature[3];
    bool temperature_shown[3], wifi_joining, preview_waiting, nav_dirty;
    char wifi_ssid[100], notice_slot[16];
    char assets[1024], socket[108], selected_slot[16], cfs_unit[16], file[1024], mapping_file[1024];
    unsigned preview_id;
    char timezone_draft[128];
    char filter[20], number_text[32], number_title[100], number_kind[24], number_key[64];
    char confirm[16384], confirm_message[1024], pending_route[48], keyboard_kind[24];
    char keyboard_value[128], keyboard_title[100], mapping_tool[16];
    cJSON *draft, *mapping, *hardware_draft;
    double number_min, number_max, step, zoom, plate_x, plate_y;
    bool number_replace, number_open, keyboard_visible, password_visible, dirty, edit_dirty,
        connected, rendered, printer_fault_open, ever_ready, service_link, ever_service;
    uint64_t last_notice, last_filament_notice, recovery_fault_id, notice_id;
    bool gcode_prompt_open;
    uint64_t restart_generation, restart_result_after;
    uint32_t restart_started;
    bool update_reconnecting, firmware_reconnecting, update_filament;
    bool packages_complete;
    char completed_package_job[129];
    uint32_t update_disconnect_at;
    uint32_t backend_started;
    bool restart_waiting, restart_seen_disconnect, restart_expired;
    char restart_action[24];
    char last_fault[4096], last_static_stamp[80];
    cJSON *object_selection;
    char pending_position_axis;
    lv_color_t accent;
    unsigned long revision;
    bool printing, paused, fixture, initial_screen_pending;
    char command_record[1024];
} NativeScreen;
extern NativeScreen app;
typedef enum {
    CONNECTION_STARTING,
    CONNECTION_READY,
    CONNECTION_LOST,
    CONNECTION_SERVICE_LOST
} ConnectionMode;
cJSON *jget(const cJSON *, const char *);
const char *jstr(const cJSON *, const char *, const char *);
double jnum(const cJSON *, const char *, double);
bool jbool(const cJSON *, const char *, bool);
cJSON *J(const char *);
const char *S(const char *);
double N(const char *);
bool B(const char *);
char *request_json(const char *action, const char *key, const char *value);
void mesh_view(void);
lv_obj_t *mesh_front_surface(lv_obj_t *, const cJSON *, int, int, int, int);
void mesh_front_axes(lv_obj_t *, int, int, int, int);
void mesh_height_legend(lv_obj_t *, double, double, int, int, int);
lv_obj_t *mesh_icon_button(lv_obj_t *, const char *, const char *, int, int);
void mesh_fixture(const cJSON *);
bool mesh_action(const char *);
bool mesh_control_key(const char *, char *, size_t);
void platform_test_touch(int, int, bool);
void platform_touch_config(int, int, bool, bool, bool);
int display_handoff(const char *path, int framebuffer);
void platform_init(bool framebuffer, const char *input, int rotation, bool window);
void platform_pump(void);
bool platform_closed(void);
bool platform_pressed(void);
void platform_cancel_touch(void);
void platform_snapshot(const char *);
bool platform_send(const char *);
char *platform_receive(void);
bool platform_linked(void);
void platform_shutdown(void);
uint64_t platform_millis(void);
void ui_geometry(const char *);
void ui_init(const char *assets, const char *socket);
void ui_data(cJSON *);
void ui_route(const char *, bool);
void ui_render(void);
ConnectionMode ui_connection_mode(void);
void ui_transport_lost(void);
void ui_update(void);
bool ui_control_current(lv_obj_t *);
void ui_action(const char *);
void ui_send(cJSON *);
void ui_command(const char *);
void ui_notice(const char *, const char *);
void ui_confirm(const char *, const char *);
void ui_number(const char *, const char *, const char *, double, double, double);
void ui_close(void);
void ui_keyboard(const char *, const char *, const char *);
bool ui_unavailable(const char *, const char *);
bool ui_update_available(void);
bool ui_view_changed(const cJSON *previous, const cJSON *current);
bool json_equal(const cJSON *left, const cJSON *right);
const cJSON *json_update_value(const cJSON *previous, const cJSON *update, const char *path);
cJSON *json_update(cJSON *previous, cJSON *update);
void ui_resources_load(cJSON *update);
bool ui_section_root(void);
void ui_header(const char *);
void modal_message(const char *);
void ui_tabs(bool, const char *);
void ui_log_tabs(bool);
void ui_file_tabs(bool recording);
void ui_refresh_browser(bool recording, bool show_immediately);
bool ui_browser_pull_pending(void);
bool ui_browser_refreshing(bool recording);
lv_obj_t *box(lv_obj_t *, int, int, int, int, bool);
lv_obj_t *text(lv_obj_t *, const char *, int, int, int, const lv_font_t *, bool);
lv_obj_t *ui_image_fit(lv_obj_t *, const char *, int, int, int, int);
lv_obj_t *button(lv_obj_t *, const char *, int, int, int, int, const char *, bool);
void icon(lv_obj_t *, const char *, int, int, int, lv_color_t);
lv_obj_t *button_fixed(lv_obj_t *, const char *, int, int, int, int, const char *, bool);
const char *ui_control_reason(const char *);
bool views_control_key(const char *, char *, size_t);
lv_obj_t *button_with_icon(lv_obj_t *, const char *, const char *, int, int, int, int, const char *,
                           bool);
lv_obj_t *row(lv_obj_t *, int, const char *, const char *, const char *, const char *);
void ui_hold_label_scroll(lv_obj_t *target, lv_obj_t *label);
typedef enum {
    SETTINGS_ITEM_SUBMENU,
    SETTINGS_ITEM_TOGGLE,
    SETTINGS_ITEM_VALUE,
    SETTINGS_ITEM_ACTION,
    SETTINGS_ITEM_SELECTOR
} SettingsItemKind;
typedef struct {
    SettingsItemKind kind;
    const char *label;
    const char *value;
    const char *action;
    const char *leading_icon;
    const char *accent_icon;
    const char *subtitle;
    bool pending;
    const char *status_icon;
    const char *trailing_icon;
    const char *help_action;
    const char *choices[2];
    const char *choice_actions[2];
    bool enabled;
} SettingsItem;
lv_obj_t *settings_item(lv_obj_t *, int, const SettingsItem *);
void settings_submenu_pair(lv_obj_t *, int, const SettingsItem *, const SettingsItem *);
typedef struct {
    const char *label;
    lv_color_t color;
    const char *action;
    bool selected;
} SettingsChoice;
void settings_choices(lv_obj_t *, int, const char *, const SettingsChoice *, int);
void wifi_network_row(lv_obj_t *, int, const char *, const char *, int);
void footer(const char *, const char *, const char *, const char *);
void center_message(const char *, const char *, const char *, const char *);
lv_obj_t *scroll_area(int, int);
void ui_track_scroll(lv_obj_t *object);
void ui_button_action(lv_obj_t *object, const char *action);
void views_render(void);
void views_action(const char *);
void printer_spools(lv_obj_t *base, const char *unit);
void printer_spools_reset(void);
void printer_spools_refresh(void);
lv_color_t printer_spool_colour(cJSON *slot);
void view_home(void);
void views_overlay(void);
void views_acknowledge_firmware_result(void);
void views_acknowledge_package_failure(void);
bool views_firmware_success_pending(void);
void views_record_firmware_success(void);
bool views_acknowledge_firmware_success(void);
void views_refresh(void);
const char *slot_label(const char *);
cJSON *slot_record(const char *);
void modal_frame(const char *, int, int, int, int, bool);
void close_modal(void);
void files_window_report(lv_obj_t *list);
#endif
