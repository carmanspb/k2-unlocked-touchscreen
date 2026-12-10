#ifndef FIRST_RUN_SCREENS_H
#define FIRST_RUN_SCREENS_H
#include <stdbool.h>
bool first_run_action(const char *action);
void first_run_view(void);
void first_run_data(bool session_changed);
void first_run_tick(void);
bool first_run_hardware_spinner_visible(void);
#endif
