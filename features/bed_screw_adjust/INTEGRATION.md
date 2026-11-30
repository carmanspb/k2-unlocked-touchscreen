# Bed screw adjustment beta: service integration

The Calibration tab ships with **Bed Screw Adjust (Beta)** on the left and Save
configuration on the right. The native renderer reuses the reviewed layout; the
Python touchscreen service owns the session, solver, commands, and measurements.
No Klipper macro definitions, configuration includes, or module installations are
introduced. Existing `NOZZLE_CLEAR`, homing, Z alignment and Cartographer preparation
routines are invoked when available; missing capabilities stop preflight.

This implementation has offline fake-printer and native-renderer coverage. It has
not been deployed to a printer or validated by physically turning screws.

## Lifecycle and performance

The service constructs only an inert coordinator/state object at startup. It
performs no model-file reads, numerical solving, sensor queries, polling, or
thread creation until the user accepts the risk and selects Heat and measure.

One existing service operation thread reserves printer resources for the whole
session. Between non-Cartographer user actions it blocks on a queue, without
polling. Cartographer samples are queried only while parked for a live turn.
Repeated samples are rejected and unchanged guidance does not publish updates.
The normal idle/printing subscription objects and telemetry fields are unchanged.
The immutable wizard state is cached by the snapshot encoder.

Finish/Cancel and Klipper restart end the session. The sidebar is hidden during
the wizard; other touchscreen calibrations keep navigation available. Bed Screw
Adjust and Save configuration follow the backend operation availability, preventing
conflicting calibration actions. View changes do not cancel the session. A confirmed touchscreen-service restart cancels the session. An in-flight macro finishes before safe cleanup;
Cancel does not pretend to interrupt Klipper's already queued macro. A timed-out
command is treated as uncertain, so no cleanup motion is queued behind it.
The native animation timer is paused on introductory, preparation, mesh, result,
and hidden pages; it runs only for visible activity or the adjustment arrow.
Survey arrays and contacts are released when the session exits.

Build inclusion is controlled by CMake `SCREEN_BED_SCREW_ADJUST` (default OFF).
OFF omits the native view and Python feature package from installed runtimes.
The existing package manifest records this choice for the installer. There are
no feature settings in native-screen.cfg and no separate feature config file.

## Printer identity and reference profiles

Identification runs on demand. The primary source is the exact first-line firmware
marker in the active/stock printer config.
The stock location is `/mnt/UDISK/printer_data/config/printer.cfg`. A generic active
open-stack header is ignored. No serial numbers or credentials are read.

The firmware mapping is F021 = K2, F012 = K2 Pro, F008 = K2 Plus. Conflicting
identifiers stop preflight. Configured X travel must agree with the selected
reference model (nominal width minus 2 to plus 15 mm), unless the user supplies
explicit custom support geometry. Without firmware/profile identifiers, a known
installation label plus consistent configured travel is a weaker fallback.
MCU type or mesh size alone never selects a model. Reference positions must be
validated for the actual hardware, especially modified printers.

`features/bed_screw_adjust/profiles.py` records sources, not mechanically validated response
shapes. Defaults are CW-M4 with 0.7 mm nominal travel per turn, using the same sign
convention as Klipper's existing screw helper:

| Model | Front left | Front right | Rear right | Rear left | Source |
|---|---|---|---|---|---|
| K2 | 30,30 | 230,30 | 230,230 | 30,230 | [grant0013](https://github.com/grant0013/K2-Screws-Tilt#configuration) |
| K2 Pro | 8,60 | 290,60 | 290,240 | 8,240 | [kern2011](https://github.com/kern2011/k2_Pro-improvements/blob/main/features/screws_tilt_adjust/screws_tilt_adjust.cfg) |
| K2 Plus | 45,28 | 307,28 | 307,314 | 45,314 | [Jamin Collins](https://github.com/jamincollins/k2-improvements/blob/main/features/screws_tilt_adjust/screws_tilt_adjust.cfg) |

Published community configurations differ. These are model-specific reference
probing/support locations, not a claim of precision mechanical metrology. Existing
`[screws_tilt_adjust]` settings take precedence, if already installed. No such
section is required for stock reference profiles.

## Sequence

1. Accept experimental use, clear the bed, fit the plate and close the door.
   Managed installations follow the Settings toggle without sensor checkboxes.
   Other installations start unchecked. Both boxes must be checked to use it; otherwise
   the service explicitly selects ordinary PR Touch meshing.
2. Validate current ready/idle state, zero XYZ offsets, model/travel/mesh bounds,
   PR Touch support, cleaning routine, heater limits, and Cartographer mesh-only
   setup when selected. No movement occurs before these prerequisites pass.
3. Save G-code mode state and clear compensation. Unload an active CFS slot
   using the existing routine and verify the toolhead sensor cleared. Detected
   filament without an active CFS slot requires manual unloading first.
   Start bed heating, home XYZ only if needed, and run existing nozzle cleaning.
   Lower the bed to Z50 while heating to the selected targets (defaults 50°C/140°C).
   The 90-second bed soak (or optional 10 minutes) starts when the bed is within
   1°C; nozzle cooling does not restart it. Probing waits for the selected nozzle target ±2°C.
   A full-width checklist, countdown, and periodic console messages expose progress.
   The separate steps are Z align, Checking bed above screws, and Mesh bed.
   One checklist renderer is shared by preview and runtime across preparation,
   reference checks, adjustment checking, broader surveys and final verification.
   Only the bed heat-soak countdown appears below the list; detailed status text
   remains in the console instead of repeating the current checklist entry.
4. Run existing Z tilt exactly once after soak, if configured, then use
   standard `G28 Z` for the contact reference. Homing implementation belongs to
   the installed OpenKlipper fork. No tilt runs between knob turns.
5. Contact-probe the center and four near-corner points within the configured mesh
   bounds, at conservative travel clearance. Repeat the center for stability.
   Excessive gross tilt stops with a preliminary manual alignment message;
   this beta does not implement a separate gross-tilt correction wizard.
6. Run the regular complete mesh with existing density/bounds, `ADAPTIVE=0` and
   `METHOD=scan` or `METHOD=automatic`. Cartographer uses its existing wrapped
   `BED_MESH_CALIBRATE` preparation. Read `bed_mesh.probed_matrix`, then clear
   compensation before contact checks or parked guidance.
7. Present the baseline. The solver returns an adjustment, diagnostic request,
   broader verification, completion, or stop. No local fake timer advances stages.
8. Preparing screw adjustment is a distinct stage (16), before the manual-turn
   stage (5). Cartographer moves above the selected support and captures stable
   live starting samples; it does not repeat a PR Touch reference round after
   the fresh mesh. Without Cartographer, paired PR Touch references are required.
9. Next stops live guidance and waits for settling. PR Touch-only sessions use
   paired contact deltas. Cartographer acknowledges the attempted turn without
   inventing paired deltas and requests a full surface verification before
   another recommendation. The existing Cartographer mesh wrapper refreshes its
   nozzle reference. Sensor types are never subtracted from one another.
10. Verify more broadly when required, with the normal mode-appropriate full mesh.
    Do not mark sparse estimates as measured overall improvement.
11. A useful verified improvement shows final/initial maps, min/max/range changes.
    Limited expected benefit offers Finish or an explicit small exploratory trial,
    with a short optional-shimming mention and no guide/link/QR workflow. Every
    exploratory trial requires a full survey and stops for review if it worsens
    the surface. No automatic rollback is claimed.
12. Finish restores prior heater targets and G-code mode without moving back to an
    old position, and loads the newly verified in-memory mesh. Cancel turns heaters off and lowers to at least Z150 within travel limits when
    XYZ remains homed and the printer is idle/ready. It leaves compensation clear; physical screw changes cannot be undone by cancellation.
    No `SAVE_CONFIG` command is issued.

The solver's default rigid-plane response is unvalidated: it asks for a broader
survey after each adjustment. Efficient sparse-only follow-ups require an
externally validated response matching the exact measured grid, supplied through
the coordinator’s developer-only `response_provider` callable. Even then, at most two local adjustments
occur before a full verification. This conservative fallback is intentional and
can be slow with PR Touch; synthetic tests do not establish real screw coupling.

Local-feature checks use repeated and nearby PR Touch contacts. Strong alternating
rows/columns request approach checks. Disagreement stops for inspection; confirmation
is not automatic merely because a point lies near a screw. Five-point preflight
and predicted-rise limits do not establish arbitrary whole-bed collision safety.

## Requests and state

UI sends `action=screw_wizard`, with `verb=start|next|check|trial|finish|cancel`.
Start includes a unique session ID, accepted risk, temperature targets, sensor
selection and managed-installation state. The service refreshes the installation
state and validates the sensor path and temperatures before reserving a worker.
Only the managed add-on can choose the sensor automatically; external setups
retain explicit selection and meshing-only confirmation.
Follow-ups include that session ID and a phase `step_id`; changing live text does
not stale a Next tap. Duplicate queued actions and old phase/session requests are
rejected. Cancel is idempotent and works even before the first start response.

Service publishes immutable `bed_screws` state: stage, message, decision, before/
after measured meshes, support positions, identity provenance and live guidance.
Only that view watches this section. Heating/movement/probing stay off the native
UI thread. The renderer never sends raw gcode for this feature.

### Live distance support

The current Cartographer polynomial scan-model format is evaluated from fresh
frequency samples using the active/pending calibration, with fixed XYZ checking,
small moving-median filtering, reference-temperature checks, stale-sample handling,
and clearance checks. Unsupported model data stops guidance instead of inventing
readings. Without a usable live model, Next stays disabled. Cancel and restart in PR Touch
mode to continue without live guidance. This path still needs physical validation on the installed plugin.

## Tests and build

```sh
python -m unittest discover -s tests -p 'test_bed_screw*.py' -v
python -m unittest discover -s tests -p test_idle_work.py -v
python -m unittest discover -s tests -p test_state_updates.py -v
python -m unittest discover -s tests -p test_display_telemetry.py -v
```

`test_bed_screw_wizard.py` executes both complete command paths against an in-memory
printer. `test_bed_screw_runtime_ui.py` exercises the actual native renderer with
service snapshots and records typed requests. Existing fixture demos stay synthetic
under `BED_SCREW_PREVIEW=ON`; ordinary and ARM builds include the real view with
that option OFF. Nothing is deployed by the tests or builds.

Measurement error (0.005 mm) and thermal settling (90 seconds) are code defaults;
tests can override constructor arguments without creating runtime config files.

## Motion and external-client limits

XY traversal follows configured bed-mesh speed (capped at 300 mm/s); Z travel
uses configured max_z_velocity capped at 20 mm/s. The stock K2 Plus mesh speed
is 100 mm/s; the tested installation uses 150 mm/s. Travel returns to measurement
clearance before PROBE, avoiding a long descent from the heating park at contact
speed. Probe contact speed and sensor settling remain driver-controlled.
The bounded first recommendation is computed before the initial surface appears;
reference contacts publish progress before the adjustment prompt.

The touchscreen resource policy blocks conflicting touchscreen actions. Existing
RESPOND messages expose stages in Mainsail's console; M117 is used when configured.
Klipper/Mainsail have no service-only global calibration lock: direct print starts
from other clients are not blocked by this wizard. Ready/standby must not be
interpreted as permission to print during a wizard session. A firmware/Moonraker
interlock for every client would require a separate integration change.

Live temperature drift is relative to the parked starting samples, not the saved
model calibration temperature. At least three stable samples are required before
live guidance is enabled. Guidance remains approximate and is not a verified
whole-surface improvement claim.

## Flow audit

The live flow is preparation → initial surface → automatic screw preparation →
manual turn → Next → automatic verification → next screw or measured results.
There is no extra confirmation before local checks or a broader mesh. Finish
from verified results does not measure again. Only an optional exploratory trial
requires its own explicit action.

Cartographer uses the fresh full mesh before a turn, then parks and captures a
live starting reading; it does not add paired PR Touch reference rounds. Next
currently requests a full scan because the screw-response shape is not validated
well enough to establish whole-bed change from sparse samples. The existing scan
wrapper's probe-reference preparation and initial PR Touch clearance checks remain
necessary. PR Touch mode uses paired reference checks and broader verification
when required by uncertainty.

Preview simulation screens and transitions are compiled only with
`BED_SCREW_PREVIEW=ON`, never into the printer build. The single-line transitional
guidance screen was removed. Positioning skips already-reached coordinates while
retaining clearance before travel and retraction after probing.

## Setup and warning handling

Temperature editors use the shared numeric dialog and configured heater/probe
limits. The managed Cartographer reference routine additionally limits the nozzle
target to 155°C. Values remain local until Heat and measure; cleaning can use its
own temporary temperature. No heater command is sent by editing.

Expected setup failures publish one wizard error state before a worker is
created. The renderer uses the shared one-button notice; OK closes the wizard
and returns to Calibration. Worker failures retain a failed result and history
entry without also generating a second generic fault notice.

Local feature checks use both repeated feature readings. A contradictory
neighbour is repeated before rejecting the raw mesh; tolerance is unchanged.
The recorded PR Touch replay uses actual mesh sample coordinates, not the
interpolated display grid.
