# Hardware switches and Cartographer

## K2 Unlocked hardware switches

Settings → Hardware shows compatible overlays from the native K2 Unlocked config bundle.
DXC2 changes the configured pre-cut retract. Microswiss FlowTech Hotend selects the
K2 Plus M3111 overlay. Cartographer 3D selects scan meshing with PRTouch retained
for homing. Set up the scanner plugin, serial path and measured geometry before
enabling it. Install the matching hardware and keep machine calibration in the
local config.

The touchscreen backend needs read access to the bundle and permission to
atomically replace `printer-overrides.cfg` with its existing owner and mode.
Provision that access through the native deployment. The backend checks Klipper's
active config path before editing. It changes the matching include and temporarily
comments scanner-specific sections in the same overrides file when switching
Cartographer off. It uses Moonraker's firmware restart to reload Klipper and
reset the controllers. A failed restart restores the previous file and attempts
a recovery restart.

### FlowTech commissioning

The [Micro Swiss K2 Plus installation guide](https://cdn.shopify.com/s/files/1/1210/0176/files/M3111_Installation_Instructions.pdf)
ends after reconnecting the heater and thermistor and reinstalling the fan
shroud. After installation, verify that the nozzle temperature reads normally
at room temperature and responds to a low-temperature heat test before running
Klipper's nozzle PID calibration.

Confirm that the selected hotend is installed before continuing on the
touchscreen. After the firmware restart, the touchscreen runs
`PID_CALIBRATE HEATER=extruder TARGET=200` and saves the new PID settings with
`SAVE_CONFIG`. The same workflow applies when reinstalling the stock hotend.
PID tuning does not require homing. If a local override already defines PID
values and Klipper reports a save conflict, update those values in the local
override.


## Readiness and verification

The backend checks current printer state before applying an override. The
screen keeps the operation visible during the expected Klipper disconnect
and reports success after Klipper resumes with the requested configuration
and the motors are ready.

Build the host renderer before running UI tests:

```sh
sh developer-tools/build.sh host
python3 -m unittest discover -s tests -p test_cartographer_toggle.py -v
```

The tests use fixtures and mocks. Live heater, probe and motor behavior
require separate printer verification.

## Screenshots

| Enabled integration | Disabled integration |
| --- | --- |
| ![Enabled integration](screenshots/enabled.png) | ![Disabled integration](screenshots/disabled.png) |

![Settings entry](screenshots/settings.png)

![Intentional restart progress](screenshots/applying.png)
