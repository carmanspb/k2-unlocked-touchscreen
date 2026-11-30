# Bed Screw Adjust (Beta)

<h2><strong><span style="color: #d32f2f;">Experimental feature — use at your own risk.</span></strong></h2>

**This feature moves and heats the printer. Stay with it during use.** Hardware
validation is still required; passing simulations does not establish safety.

A touchscreen wizard for **K2, K2 Pro and K2 Plus**, with or without Cartographer.
It uses the **whole measured bed surface** to suggest approximate screw turns,
aiming to reduce the difference between the highest and lowest points.

The feature is excluded from regular builds. Enable it explicitly with
`--experimental-bed-screws`; native Unlocked probing is not yet ported.

## Using it

Open **Calibration → Bed Screw Adjust (Beta)**. Accept experimental use, clear the
bed and fit the plate. A recognized managed Cartographer installation follows its
Settings toggle automatically. Other installations retain the manual Cartographer
selection and meshing-only confirmation.

1. Default targets are bed **50°C** and nozzle **140°C**. Edit either value with
   its pencil icon, within the heater and probe limits. The printer cleans the nozzle and
   checks the center and the heights above the screws. Cleaning may temporarily run hotter.
2. It measures a full-bed mesh using your existing settings.
3. The screen highlights a knob and shows its direction and approximate turn.
   Turn it roughly, release it, then tap **Next**.
4. Measurements update the guidance. Final verification shows the surface and
   changes in height range, minimum and maximum.

With Cartographer configured for **meshing only**, parked live readings help guide
the turn. Next enables when live guidance accepts the adjustment. If live guidance
is unavailable, cancel and restart with PR Touch. PR Touch still handles homing and contact checks. Without Cartographer,
PR Touch measures after Next, without live guidance.

## Expected results

Screws can improve alignment but cannot necessarily remove bed curvature or local
peaks. The wizard checks suspicious readings, measures more broadly when needed,
and stops when further improvement is unlikely.

For limited expected benefit, choose **Finish** or **Try a small adjustment**.
Trials may worsen the surface. Without a measured screw-response profile, the
conservative verification path can be slow with PR Touch.

Loaded CFS filament is unloaded automatically. If the toolhead contains filament
without an active CFS slot, unload it manually before starting. Preparation shows
each step and the remaining bed soak; progress is also reported in the console.
The sidebar is hidden throughout the wizard. Other calibrations keep navigation
available; Bed Screw Adjust and Save configuration are disabled while calibration
is running.
The wizard uses the available screen width, with normal-sized text and icons.
Cartographer uses the fresh mesh and a parked live starting reading before a turn,
without another PR Touch reference round. Next requests a surface verification
before claiming whole-bed improvement. PR Touch-only operation keeps paired contacts.

Cancel stays on a cancellation checklist until cleanup finishes. A printer command
already running may need to finish before cleanup can proceed.

**Cancel turns heaters off and lowers the bed to Z150 when safely homed.
It does not undo physical changes.** After cancelled adjustments, measure a
fresh mesh before relying on compensation.

The preparation screen offers a 10-minute bed soak; leave it unchecked for the
default 90-second soak after temperatures stabilize.

## Enable or disable

The feature ships enabled. To build without its UI and service implementation,
configure CMake with `-DSCREEN_BED_SCREW_ADJUST=OFF` and package that build.
No native-screen.cfg settings or additional feature configuration files are needed.

## For developers

The feature implementation is grouped here:

```text
bed_screw_adjust/
  wizard.py       Service session and command sequencing
  solver.py       Pure suggestion algorithm; no printer IO
  profiles.py     Printer identification and reference geometry
  ui/             Native LVGL view
  verification/   Feature tests, simulator, synthetic inputs and recorded results
```

The touchscreen sends typed actions; the **touchscreen service** executes them.
There are **no new Klipper macros**. Workers and sensor queries run only during
an active session; hidden/static pages have no recurring wizard animation work.
Firmware/profile identity is cross-checked against travel limits, and configured
screw geometry overrides the bundled community references.

Feature tests live in `verification/tests/`. The main test suite includes them
automatically through `tests/test_bed_screw_adjust.py`. Developer launchers stay
in `developer-tools/` and shared assets in `assets/`.
Removing the feature from source also requires removing its service/UI/build
hooks and rebuilding the matching ARM bundle.

See [algorithm details](ALGORITHM.md), [integration and configuration](INTEGRATION.md),
and [verification commands and data](verification/README.md).

## Verification

**509 regression tests passed** after the preparation and navigation updates. Recorded verification covers
**35 scenarios**, including tilt, bowls, saddles, corner peaks, noisy readings,
inaccurate turns, wrong direction, stuck supports and optional trials.

For example, simulated diagonal tilt improved from **0.560 to 0.010 mm**; four
fixed corner peaks correctly received no unnecessary adjustment. A smooth sensor
bias remains an explicitly reported failure case, not a claimed physical fix.

[Run summaries and per-case results](verification/results/README.md) distinguish
simulations from hardware observations. No physical screw-response validation is
claimed by these results.
