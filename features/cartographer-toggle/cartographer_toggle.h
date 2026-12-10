#ifndef CARTOGRAPHER_TOGGLE_H
#define CARTOGRAPHER_TOGGLE_H
#include "../../src/screen.h"
void cartographer_view(void);
const char *hardware_switch_error(void);
bool cartographer_action(const char *action);
bool hardware_preview_mode(void);
bool hardware_preview_enabled(const char *name);
bool hardware_preview_pending(const char *name);
bool hardware_preview_dirty(void);
cJSON *hardware_preview_request(void);
void hardware_preview_set_offset(const char *name, double value);
void cartographer_sent(const cJSON *request);
void cartographer_tick(void);
bool cartographer_waiting(void);
bool cartographer_screen_active(void);
void cartographer_screen(void);
#endif
