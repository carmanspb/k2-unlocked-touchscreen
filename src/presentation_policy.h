#ifndef PRESENTATION_POLICY_H
#define PRESENTATION_POLICY_H

#include "screen.h"

typedef enum { NORMAL, PROGRESS, WARNING, EXCEPTION, EXCLUSIVE } PresentationSurface;
typedef enum {
#define POLICY(name, surface, caption, title, detail) PRESENTATION_##name,
#include "presentation_policy.def"
#undef POLICY
} PresentationStage;

enum {
#define POLICY_TIMEOUT(name, milliseconds) name##_MS = milliseconds,
#include "presentation_policy.def"
#undef POLICY_TIMEOUT
};

typedef struct {
    PresentationStage stage;
    PresentationSurface surface;
    const char *caption;
    const char *title;
    const char *detail;
} PresentationPolicy;

ConnectionMode presentation_connection_state(void);
const PresentationPolicy *presentation_policy(void);
bool presentation_printer_ready(void);
typedef enum { CFS_NONE, CFS_WAITING, CFS_ERROR } CfsStartup;
CfsStartup presentation_cfs_startup(void);
bool presentation_motors_pending(void);
const char *presentation_print_alert_route(void);
bool presentation_failed_print_active(void);
bool presentation_blocks_page(const char *route);
bool presentation_no_extrusion_pause(void);
bool presentation_service_recovery(void);
bool presentation_paused_service(void);
bool presentation_allows_command(const char *name, const char *argument);
bool presentation_firmware_recovery(void);
bool bed_screw_navigation_locked(void);
uint32_t printer_startup_timeout_ms(void);

#endif
