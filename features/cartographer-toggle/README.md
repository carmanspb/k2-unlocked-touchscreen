# Hardware settings

Settings → Hardware shows Cartographer, DXC2 extruder, and Micro Swiss FlowTech
Hotend. The touchscreen refreshes their state through K2 System whenever you open
Hardware or Cartographer settings. Cartographer settings also show editable X and Y
coil offsets returned by K2 System.

Changes stay pending until you select **Apply**. An amber icon marks each changed
switch. **Cancel** clears the draft. Before applying, the touchscreen asks you to
confirm that the selected hardware is installed and explains that Klipper will
restart. A FlowTech change also requires the filament sensor to report unloaded;
the prompt can take you to the Filament screen to unload it.

When you confirm **Apply settings**, the touchscreen saves any pending Klipper
calibration with `SAVE_CONFIG RESTART=0` and verifies that the pending flag
cleared before staging hardware changes. A failed save stops the operation.
The hardware change still uses one restart. If it fails later, the saved
calibration remains on disk.

## K2 System contract

The touchscreen reads each setting with `hardware.get`. It sends one
`hardware.patch` call per changed value, passing the returned transaction token
to each later patch. It passes that token to one `service.set` call to commit the
settings and restart `k2-klipper`. Patches remain staged until that call.
The distribution must list `k2-klipper` in K2 System's `approved_services`.
`hardware.get` must return the
Cartographer `x_offset` and `y_offset` values as well as `enabled`.
When offsets change, the touchscreen checks the installed mesh bounds, scan
direction, corner radius, and configured axis limits. It rejects an offset
that would move the nozzle or scan turns beyond those limits before staging
any patch. The installed mesh bounds stay intact across repeated edits.

If a patch fails, the touchscreen calls `hardware.discard` with the token and
does not request a restart. After a restart, it checks the reported values and
waits up to 120 seconds for Klipper and the motor bus to become ready. K2 System
provides the configuration edits; the touchscreen does not write Klipper config
files.

## FlowTech calibration

When the hotend setting changes, the touchscreen checks that filament is
unloaded before editing any settings and again before calibration. After the
first restart and motor readiness check, it runs `G28 X Y Z`, `G90`, and
a drop to Z100 at the configured `printer.max_z_velocity`. It verifies homing and Z position before running
`PID_CALIBRATE HEATER=extruder TARGET=200`. It then checks the pending PID values,
runs `SAVE_CONFIG`, and waits for Klipper and the motors again. If PID tuning
does not confirm completion, check printer status before retrying.

The full-screen progress view covers the expected Klipper disconnect. If Klipper
or the motors are still unavailable after 120 seconds, the regular Klipper
unavailable screen takes over. This workflow needs live printer verification
before release.

## Local checks

Build and test the host UI with:

```sh
sh developer-tools/build.sh host
python3 -m unittest discover -s tests -p test_hardware_overrides.py -v
```

These checks use fixtures and mocks; they do not move or heat a printer.

## Screenshots

![Hardware screen with two pending changes and Cancel and Apply buttons](screenshots/hardware-tab.png)

![Cartographer screen with X and Y offset edit controls](screenshots/settings.png)

![Full-screen progress view during a hardware change](screenshots/applying.png)
