# K2 Unlocked integration

The touchscreen, Python backend, and action profile ship together in the
K2 Unlocked ARM package. K2 Plus and K2 Pro use the same action profile. Each
printer's Klipper configuration determines which optional controls are
available. For example, Z Tilt requires a configured `z_tilt` section.

The backend reads native Klipper status through Moonraker. It adapts
`motor_control`, the chamber heater and exhaust fan objects, and native CFS
`box` and `box_api` status into the screen's presentation fields. API requests
and status subscriptions have distinct roles. Requests perform operations,
while live status supplies readiness, topology, and results.

The printer's CFS driver allocates request IDs and owns filament motion and
metadata persistence. The touchscreen submits each load or unload once and
reconciles an ambiguous response using the original ID. Print start with CFS
uses `BOX_PRINT_START` to validate the selected file and apply its filament
mapping in one backend operation. A print from the external spool can use
Moonraker's standard print-start endpoint.

Each online CFS unit contributes its usable slots to the controls. If a unit
goes offline while another stays ready, only the offline unit's slots are
removed from new selections. The loaded filament path and in-flight operation
stay visible as reported by Klipper. The screen restores the controls when
the driver reports that the unit is online again.

See the [action mapping guide](ACTION-MAPPING.md) for the JSON schema and
runtime dispatch. See the [control contract](CONTROL-CONTRACT.md) for action
availability and safety guards. The main [README](../README.md#k2-openklipper-compatibility)
links to historical compatibility builds.

## Platform controls

The backend uses K2 System for USB, network, time-zone, backlight, optional
hardware controls, and Print Watch feature switches. Software settings read
`print_watch.get` when opened and send `print_watch.set` for bed debris. A
failed-print switch remains unavailable until Print Watch reports that feature
as available through K2 System. These switches leave the Print Watch OpenRC service running.
K2 System supplies the user-facing failure messages; the
adapter preserves them, including messages for error codes it does not know.
If the local service cannot return a valid response, the adapter shows a
connection message.

After formatting, the screen reads `usb.get` and keeps the reported mount
state. Ejecting marks the drive as ejected until it is mounted again or removed.
The matching Platform image must include the formatter and K2 System USB mount
support. A touchscreen package alone does not provide those capabilities.

## Build and verify

From the repository root:

```sh
sh developer-tools/build.sh host
python3 -m unittest discover -s tests -p 'test_integration_profiles.py' -v
sh developer-tools/build.sh arm
python3 installation/validate_package.py --source . --package precompiled/armv7
```

The [developer guide](README.md) explains the ARM package and its source
provenance requirement. Simulator and backend tests verify protocol and
rendering behavior. Physical CFS reconnection and calibration require a
separate printer check.
