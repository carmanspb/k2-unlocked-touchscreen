#ifndef BED_SCREW_WIZARD_H
#define BED_SCREW_WIZARD_H
#include <stdbool.h>
#ifdef SCREEN_BED_SCREW_ADJUST
bool bed_screw_wizard_enabled(void);
bool bed_screw_wizard_action(const char *action);
void bed_screw_wizard_view(void);
bool bed_screw_wizard_set_temperature(const char *, double);
#else
static inline bool bed_screw_wizard_enabled(void) {
    return false;
}
static inline bool bed_screw_wizard_action(const char *action) {
    (void)action;
    return false;
}
static inline void bed_screw_wizard_view(void) {}
static inline bool bed_screw_wizard_set_temperature(const char *key, double value) {
    (void)key;
    (void)value;
    return false;
}
#endif
#endif
