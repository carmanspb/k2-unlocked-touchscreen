# Bed Screw Adjust interaction study

This is a native LVGL desktop preview on `design/mesh-aware-screw-wizard`.
It deliberately contains no measurement service, physical geometry profiles,
optimizer, printer connection, or hardware commands. All measurements, turn
amounts, directions and results are synthetic examples for reviewing interaction.
The K2 model selector changes the display identity only; the inset map uses a
labelled K2 Plus reference layout.

## Build and run

Generate the normal assets and dependencies as described in `README.md`, then
configure the host build with the additional CMake option:

```sh
cmake -S build -B out/host -DBED_SCREW_PREVIEW=ON
cmake --build out/host --parallel 4
python3 developer-tools/bed_screw_preview.py
```

The 800 x 480 window opens on Calibration. Choose **Bed Screw Adjust (Beta)**.
Mouse clicks act as touches. An X11/XWayland display is required for the window;
headless screenshots do not require one. The launcher always passes `--fixture`,
which prevents printer IPC in the existing simulator.

```sh
python3 developer-tools/bed_screw_preview.py --screen prepare
python3 developer-tools/bed_screw_preview.py --probe --screen adjust
python3 developer-tools/bed_screw_preview.py --scenario overshoot --screen adjust
python3 developer-tools/bed_screw_preview.py --screen live --snapshot out/live.ppm
```

The normal flow is introduction, preparation, automatic heating/cleaning,
initial survey and mesh review, the required knob adjustments, final verification,
and the completion mesh. Final verification uses a full Cartographer scan in
Cartographer mode and a full PR Touch survey otherwise. There are no intermediate
result pages between knobs.
A successful PR Touch check advances automatically to the next recommended knob;
a failed or excessive turn stays on the same knob with corrective instructions.
After the last required adjustment, mode-specific final verification starts automatically.

Headers use the existing heading font and the same 78-pixel divider line as the
touchscreen tabs. The introduction uses direct language, with a large full-width red experimental
risk notice and outlined exclamation mark above **Accept & continue**. Preparation
has a numbered checklist and a calibration-settings column separated at the centre
of the content area. The **Use Cartographer** control uses the same 32-pixel, 6-pixel-radius
checkbox styling as Calibrate before printing. It defaults to off on every new session. Selecting it reveals a second
checkbox stating that Cartographer is set up for meshing only. A full-width
status area below both columns replaces the cramped note: pending setup explains
PR Touch fallback; confirmation shows a green check with **Cartographer: meshing
only** and **PR Touch: homing and probing**.
Cartographer is used only when both boxes are checked. Otherwise **Heat and measure**
remains enabled. Selecting Cartographer without confirming setup shows the fallback
note; no Cartographer note is shown when it is off. Starting the session latches
the effective mode for all later stages.

Nozzle cleaning, 50 C / 140 C heating, and settling are automatic preview steps.
Measurement states use the existing temperature, mesh, or activity icon and share
one full-width colour-pulsing activity bar. Redundant hands-clear and parked-sensor
reminders are omitted. It indicates
activity, not a measured percentage or a promised completion time. The preview
uses accelerated timing. **Cancel** returns directly to Calibration, with no top
back button. Simulator setup is outside the normal flow: launch with `--screen
options`, or use `--probe`, `--model`, and `--scenario` on the command line.

The square map says **BED TOP** and **FRONT / DOOR**. The schematic uses the K2 Plus
reference arrangement (45,28; 307,28; 45,314; 307,314), with visual padding to keep
the rotating direction arrow inside the outline. This does not change hardware
coordinates. Other model geometry, rotation directions and turn amounts remain
unverified. The model selector changes preview identity only.

Cartographer is shown parked at the selected area. Text guidance is simulated
automatically in a large, centred feedback panel. Neither probe mode repeats a
full mesh after every turn. PR Touch checks selected locations; uncertain results
request nearby contacts or a local Cartographer scan first, then escalate to a
broader survey only if needed. There is no full-surface improvement claim based
only on these local checks.

Initial and final meshes reuse the native rotatable surface and reset-view action.
Both include a centred drag hint, a lower XYZ key, and the native height-colour
legend. Reset and comparison buttons share the actual mesh-page icon-button helper,
including centred glyphs. Both the wizard and the regular Bed Mesh page use the same front-facing
projection: X follows left-to-right, Y front-to-back, and Z remains vertical.
The key and surface use the same camera basis and rotate together. A centred
80-by-80 inset key leaves room for arrows and labels throughout rotation.

Both show grid size, Z range, minimum, and maximum. The
completion screen opens directly on the final mesh, with initial-to-final height
comparisons and an overall alignment status. An opposing-arrows comparison icon next to reset switches
the displayed initial/final surface. The final numbers use aligned Initial and Final
columns, with muted initial values and teal final values, rather than inline arrows.
There is no separate View Results Mesh page or footer comparison button.
RMS is not displayed. The private synthetic score still supports the example
alignment status, while all shown height values are computed from the matrices.
No physical measurement, optimizer, or printer control is implemented here.

## Isolation and removal

`BED_SCREW_PREVIEW` defaults to OFF. When enabled, it still requires fixture mode.
Static/printer cross builds reject the option. The eventual shipping feature is
excluded from regular builds by default; this temporary simulator study is not that
production implementation. No ARM package is generated or updated for this work.

The study is isolated in `features/bed_screw_adjust/ui/wizard.c` and its header. Integration is
limited to the CMake option, the fixture-only Calibration entry and route in
`src/views.c`, and an action hook in `src/ui.c`. No backend files are changed. The mesh renderer also exposes a shared surface
constructor in `src/mesh.c` / `src/screen.h`, reused by the existing Bed Mesh page
and the preview, with independent source matrices to avoid altering fixture state.
To remove it, delete those two source files, these launcher/docs, its tests, and
the small integration hooks. Disabled builds use inert inline stubs.

## Validation

```sh
python3 -m unittest discover -s features/bed_screw_adjust/verification/tests -p test_bed_screw_preview.py -v
python3 -m unittest discover -s tests -p test_native_ui.py -v
```

The preview tests exercise actual LVGL touches, timed transitions, both probe
modes, all model/outcome combinations, cancellation, sidebar navigation, touch
geometry and the absence of outgoing commands. Screenshot review is also required.
No live printer testing belongs to this interaction study.

The information panel heading stays **Calibration results**. The currently
displayed **Initial surface / Final surface** label is centred above the bed plot.
The comparison glyph is generated from the existing Lucide icon set through the
normal asset inventory.

## Mode-specific preview cases

The normal simulator case launcher includes:

- `bed-screws-cartographer-prepare`, `bed-screws-cartographer-survey`, `bed-screws-cartographer-adjust`
- `bed-screws-prtouch-prepare`, `bed-screws-prtouch-survey`, `bed-screws-prtouch-adjust`
- `bed-screws-cartographer-fallback-survey`: Use Cartographer selected but configuration unconfirmed; the survey uses PR Touch.

The dedicated launcher accepts `--mode cartographer` or `--mode prtouch` and
defaults to PR Touch.
Preparation opens with confirmation unchecked; `--confirmed` shows the checked
state. Later-stage previews acknowledge the setup as scripted fixture state;
`--unconfirmed` keeps it unchecked to demonstrate PR Touch fallback.

Cartographer wording describes a PR Touch homing reference, Cartographer
calibration and an initial scan; live feedback during turning; and PR Touch
verification afterward. PR Touch-only wording describes a contact survey,
approximate manual turns, and contact measurements after Next. Heating is shared. Final verification uses Cartographer scanning in Cartographer
mode and PR Touch contacts in regular mode. Neither mode repeats a full mesh after
each turn. Configuration confirmation is a preview acknowledgement, not an
implementation of hardware discovery or validation.

The shared reset-view icon is a single SVG with its original corner glyph and
a central white circle. Frame and dot share the same viewBox centre, avoiding
independent widget-position offsets. Raster tests compare their centres on both axes. The lowered axis keys leave a tested margin
through rotation while sitting beneath the drag hint.

Adjustment screens contain only the knob and Turn clockwise/counterclockwise
amount instructions, plus live feedback when Cartographer is active. The regular
mode has no extra Turn approximately / tap Next panel. Repetitive PR Touch
checks-the-change and after-your-turn phrases are removed.

## Runtime implementation

The fixture flow in this document stays synthetic. The same reviewed layout now
also renders service state in production builds; see [the feature README](../features/bed_screw_adjust/README.md).
`BED_SCREW_PREVIEW` controls the fixture study, not inclusion of the real wizard.

## Status previews

Interactive preview and live sessions share one checklist renderer. After **Heat
and measure**, the checklist remains visible through initial meshing. Reference
checks, broader measurements and final verification use the same checklist,
activity-bar layout. Only the bed heat-soak countdown is shown beneath the
checklist; other detailed status messages remain in the console. Fixture stages advance quickly and use
synthetic values; they do not represent physical timings. Use `--screen heating`,
`--screen survey`, `--screen checking` or `--screen verify` to inspect these states.
The obsolete intermediate `result`, `done-mesh` and `mesh` aliases are removed;
use `next-screw`, `done` and `baseline` respectively.
