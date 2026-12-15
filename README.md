![K2 Unlocked](https://raw.githubusercontent.com/carmanspb/k2-unlocked/main/assets/banner.png)

<h1 align="center"> K2 Unlocked • Touchscreen </h1>



A fast, responsive native LVGL interface for [K2 Unlocked](https://github.com/carmanspb/k2-unlocked).

Printer identity, heater and travel limits, homing state and available features
come from the printer configuration. The interface is currently in English.
Screenshots show the native application with example data.

## Performance and responsiveness

In the recorded comparison, the native screen had the lowest screen CPU usage
and fastest tap response both idle and during printing. Without taps, the screen
and backend together used 7.4% of one core while idle and 9.5% while printing.

Moonraker is measured separately: native used more CPU during idle navigation
and less during printing than HarkScreen. See [performance and responsiveness](PERFORMANCE.md)
for the tables and test conditions.

## Installation

K2 Unlocked Touchscreen is installed as part of the
[K2 Unlocked firmware](https://github.com/carmanspb/k2-unlocked).
If you use K2 OpenKlipper, see
[K2 OpenKlipper compatibility](#k2-openklipper-compatibility) for the archived build.

Experimental bed screw adjustment remains in source and tests but is excluded
from regular builds. See [the feature guide](features/bed_screw_adjust/README.md).

## Home

- Idle Home shows matching printer illustrations with or without CFS.
- Tap temperature tiles to set targets; open files, filament controls or fans,
  and switch the light.
- CFS spool colours follow the reported slot data, independently of the UI
  highlight colour. Colour changes leave the illustration's size and position fixed.

| Idle with CFS | Idle without CFS |
| --- | --- |
| ![Idle with CFS](screenshots/idle.png) | ![Idle without CFS](screenshots/idle-no-cfs.png) |

| Live slot colours | Empty CFS |
| --- | --- |
| ![Live slot colours](screenshots/idle-cfs-colours.png) | ![Empty CFS](screenshots/idle-cfs-empty.png) |

- Spools look neutral/unfilled until data arrives, or when a slot is empty or
  its unit is offline. A present filament with an unknown colour is gray.
- With several units, the illustration and Home shortcut show the unit loading
  or unloading, otherwise the feeding unit, or the first available unit.
- Loading/unloading keeps the colours while filament remains in the CFS.
  The shortcut and sidebar show progress; the illustrated spools stay still.

### During a print

- The selected preview appears with **Starting print…**, then Klipper supplies
  preparation and printing status. Unknown time and layer values stay hidden.
- View the preview, remaining hours/minutes, progress and `Layer current / total`.
  Full filenames stay in file details.
- Pause, stop, or open the plate view to skip failed objects.
- Tap the status text or history icon for **Status history**. Long messages use
  up to two lines, then an ellipsis.
- CFS swatches and the nozzle marker identify available and feeding filament.
  Light and fan shortcuts remain available; the bulb has rays when on and is crossed when off.

| Starting a print | Printing |
| --- | --- |
| ![Starting a print](screenshots/print-starting.png) | ![Printing](screenshots/home.png) |

| Heating toward targets | Long status message |
| --- | --- |
| ![Heating toward targets](screenshots/heating.png) | ![Long status message](screenshots/printing-status.png) |

| Long time and layer counts | Dark model preview |
| --- | --- |
| ![Long time and layer counts](screenshots/printing-extreme.png) | ![Dark model preview](screenshots/dark-preview.png) |

### Temperatures

- Choose a preset or tap the target for numeric entry. Limits follow configuration.
- Tiles show current → target while heating or cooling toward it, then just the
  current temperature near the target. Display rounding avoids flicker.
- Targets stay editable while heating, subject to calibration and filament locks.

| Nozzle target | Numeric entry |
| --- | --- |
| ![Nozzle target](screenshots/temperature.png) | ![Numeric entry](screenshots/numeric.png) |

| Bed target | Chamber target |
| --- | --- |
| ![Bed target](screenshots/bed-temperature.png) | ![Chamber target](screenshots/chamber-temperature.png) |

### Activity, messages and recovery

- Routine work uses a sidebar spinner and short caption. Keep navigating while
  conflicting controls are disabled; progress is not repeated on its own page.
- The badge disappears when finished. Tap it for history, or open
  **Settings → System → Help & logs** when idle.
- Errors open a dialog. Calibration blocks choosing another print; homing alone
  still allows browsing files. Printing by itself does not create an activity badge.

| Homing | Reading a file |
| --- | --- |
| ![Homing](screenshots/executing.png) | ![Reading a file](screenshots/loading.png) |

| Calibration in progress | Printer error |
| --- | --- |
| ![Calibration in progress](screenshots/calibrating.png) | ![Printer error](screenshots/error.png) |

| Notice | Status history |
| --- | --- |
| ![Notice](screenshots/notice.png) | ![Status history](screenshots/history.png) |

| Recent errors | Printer startup |
| --- | --- |
| ![Recent errors](screenshots/errors.png) | ![Printer startup](screenshots/startup.png) |

Home opens while printer control starts. Settings and Wi-Fi remain available
once the touchscreen backend connects. The sidebar shows startup or motor
initialization progress, and each printer-dependent page explains why its controls
are unavailable. If printer control disconnects or startup takes longer than 60
seconds, tap the **Printer unavailable** warning for restart options. If the
touchscreen backend disconnects, a full-screen message shows reconnection progress.
The previous page becomes usable again as its dependencies recover.

| Printer connection lost | Printer recovery options |
| --- | --- |
| ![Printer connection lost](screenshots/connection-lost.png) | ![Printer recovery options](screenshots/shutdown.png) |

| Screen service unavailable | Restarting firmware |
| --- | --- |
| ![Screen service unavailable](screenshots/service-lost.png) | ![Restarting firmware](screenshots/restart-waiting.png) |

## Printer controls

### Move

- Home, jog X/Y/Z, or tap a coordinate to enter a destination within travel limits.
- Live coordinates show Klipper's estimated position. A smaller destination
  appears underneath during movement; the main value stays in place.
- Unhomed axes and conflicting actions are disabled. During printing, Move shows
  an explanation instead of movement controls; the bed mesh viewer remains accessible.
- Extrude/retract when the nozzle is hot enough. Unlocking motors requires
  confirmation because the bed may move under its own weight.

| Movement | Live coordinates |
| --- | --- |
| ![Movement](screenshots/move.png) | ![Live coordinates](screenshots/move-live.png) |

### Bed mesh

- Open from Move. Drag to rotate the surface; the X/Y/Z markers follow the view.
  X increases left to right, Y front to back, and Z upward. A Front marker follows
  the physical front edge, with its text angled along that edge. Rotation stays
  upright. Reset the view with one tap.
- Review the profile name, grid, minimum/maximum height and Z range. Saved
  profiles form a scrollable list: tap a single-line name to preview saved points
  without loading a mesh. Each row has borderless Load and Delete icons; a check
  marks the loaded profile. Rename the displayed profile using the pencil beside
  its title; an unloaded preview also has a Load icon beside the pencil. Long
  names stay still and end with an ellipsis. Hold a name to scroll it; release
  to restore the truncated view. Profile actions preserve the list position.
  Renaming an unloaded profile restores the previously loaded profile. Renaming
  another profile is blocked while the current mesh is unsaved.
- The list has no header or Save action and shows three full profiles at once.
  Probe the bed when idle. During printing, viewing and rotation
  remain available, while probing and profile changes are disabled.
- Probing replaces the old surface with progress. With no active mesh, load a
  saved profile or probe a new one; an empty viewer explains when probing must wait.

| Bed mesh | Probing in progress |
| --- | --- |
| ![Bed mesh](screenshots/mesh.png) | ![Probing in progress](screenshots/meshing.png) |

| Selected saved mesh, not loaded | Front marker follows rotation |
| --- | --- |
| ![Saved mesh preview](screenshots/mesh-selected.png) | ![Rotated bed with front marker](screenshots/mesh-rotated.png) |

| Rename the displayed mesh | Prepare the bed before probing |
| --- | --- |
| ![Rename mesh](screenshots/mesh-rename.png) | ![Bed preparation confirmation](screenshots/mesh-probe.png) |

| Long name at rest | Hold the name to read it |
| --- | --- |
| ![Truncated mesh names](screenshots/mesh-long-name.png) | ![Held mesh name scrolling](screenshots/mesh-long-name-held.png) |

| Saved profiles, none active | No measured or saved mesh |
| --- | --- |
| ![Saved profiles, none active](screenshots/mesh-unloaded.png) | ![No measured or saved mesh](screenshots/mesh-empty.png) |

| Viewing during printing | No mesh during printing |
| --- | --- |
| ![Viewing during printing](screenshots/mesh-printing.png) | ![No mesh during printing](screenshots/mesh-empty-printing.png) |

| Flat mesh example | Delete confirmation |
| --- | --- |
| ![Flat mesh example](screenshots/mesh-flat.png) | ![Delete confirmation](screenshots/mesh-delete.png) |

### Thermals and fans

- Thermals groups nozzle, bed and chamber targets in columns.
  **Turn heaters off** is available when idle.
- Sliders control part cooling, side cooling and chamber exhaust where supported.
  Hotend cooling stays under firmware control.

| Thermals | Fans |
| --- | --- |
| ![Thermals](screenshots/thermals.png) | ![Fans](screenshots/fans.png) |

### Filament and CFS

- Select a spool to edit its material, colour and nozzle temperature, or Load/Unload.
  The accent border marks selection; the nozzle marker identifies feeding filament.
- Material filters shorten the list. Temperature and humidity sit below the spools.
- One CFS needs no selector. For two to four reported units, selectors share the
  available width; the spool holder remains separate.
- Without CFS, edit the spool-holder card and feed filament manually. Load/Unload
  buttons are hidden. Set its material and colour before mapping it to a print.
- **Reset** clears a spool's saved details after confirmation; it does not unload filament.

| One CFS | No CFS |
| --- | --- |
| ![One CFS](screenshots/filament.png) | ![No CFS](screenshots/no-cfs.png) |

| Two CFS units | Three CFS units |
| --- | --- |
| ![Two CFS units](screenshots/two-cfs.png) | ![Three CFS units](screenshots/three-cfs.png) |

| Four CFS units | Filament editor |
| --- | --- |
| ![Four CFS units](screenshots/multi-cfs.png) | ![Filament editor](screenshots/edit.png) |

| Material filters | Colour picker |
| --- | --- |
| ![Material filters](screenshots/materials.png) | ![Colour picker](screenshots/colors.png) |

| Loading filament | Unloading filament |
| --- | --- |
| ![Loading filament](screenshots/load.png) | ![Unloading filament](screenshots/unload.png) |

| CFS preferences | Automatic refill sequence |
| --- | --- |
| ![CFS preferences](screenshots/refill.png) | ![Automatic refill sequence](screenshots/refill-sequence.png) |

| Spool-holder editor | Reset spool holder |
| --- | --- |
| ![Spool-holder editor](screenshots/spool-holder-edit.png) | ![Reset spool holder](screenshots/reset-spool-holder.png) |

Removing CFS filament clears the displayed details and marks the slot empty.
Insertion opens **Filament changed**; **OK** selects that slot for entering its
material, colour and nozzle temperature. These events require the matching
Klipper driver from the complete installation, not just a new screen binary.

| Reset a CFS slot | Slot emptied on removal |
| --- | --- |
| ![Reset a CFS slot](screenshots/reset-cfs-slot.png) | ![Slot emptied on removal](screenshots/spool-removed.png) |

| Insertion notice | Slot selected after OK |
| --- | --- |
| ![Insertion notice](screenshots/spool-inserted.png) | ![Slot selected after OK](screenshots/spool-inserted-slot.png) |

Automatic refill uses loaded slots with matching material and colour; its
sequence page shows matching sources. RFID startup and insertion preferences
appear when the native CFS driver exposes them. If one unit goes offline, its
slots disappear from new selections while other ready units stay available.

### Tune and calibrate

- Adjust print speed and flow with steps or numeric entry, up to 200%.
- Change Z offset for the current print, by at most 0.1 mm per adjustment.
- Tuning values refresh when the page opens. If they take longer to arrive, the
  shared loading indicator appears before the adjustment controls.
- Calibrate with homing, Z tilt, full bed mesh, input shaping, belt tension and
  cutter calibration where supported. Z tilt requests homing if needed.
- Save pending configuration changes with confirmation. During printing,
  calibration controls are replaced by an explanation.

| Print tuning | Calibration |
| --- | --- |
| ![Print tuning](screenshots/tune.png) | ![Calibration](screenshots/calibrate.png) |

| Save configuration | Calibration unavailable during printing |
| --- | --- |
| ![Save configuration](screenshots/save.png) | ![Calibration unavailable during printing](screenshots/calibrate-printing.png) |

| Waiting for current tuning values |
| --- |
| ![Loading print adjustments](screenshots/tune-loading.png) |

### Filament activity

- Loading/unloading follows the affected spool, including print tool changes.
- Home shows a ring around its colour and a sidebar caption. Filament shows the
  operation on its spool tile, without repeating it in the sidebar.
- Keep browsing while conflicting actions are disabled. Indicators clear when
  finished; failures use the normal error dialog.

| Loading a spool | Unloading a spool |
| --- | --- |
| ![Loading a spool](screenshots/cfs-loading.png) | ![Unloading a spool](screenshots/cfs-unloading.png) |

| Home sidebar and colour ring | Activity across CFS units |
| --- | --- |
| ![Home sidebar and colour ring](screenshots/cfs-loading-home.png) | ![Activity across CFS units](screenshots/multi-cfs-loading.png) |

## Files and starting a print

1. Browse files with thumbnails or a fallback icon. Refresh keeps the list visible
   and reports progress in the sidebar.
2. Review the preview and details; select **Calibrate before printing** if available.
3. Map each file filament to a loaded, configured source, then **Start print**.
   Lists scroll by touch. Incompatible materials are disabled; colours may differ.

A new preview shows progress while loading, then a file icon if no image exists.
Home uses the same fallback during printing. Embedded Creality/Orca thumbnails
and material metadata are read when Moonraker has not extracted them; filenames
are not used to guess material.

- Trash icons open a filename-specific **Cancel / OK** dialog. Other files can be
  deleted during printing; the active or pending print file is protected.
- Select failed objects on the plate view and confirm skipping them.

| Files | Background refresh |
| --- | --- |
| ![Files](screenshots/files.png) | ![Background refresh](screenshots/refreshing-files.png) |

| File review | Filament mapping |
| --- | --- |
| ![File review](screenshots/file.png) | ![Filament mapping](screenshots/mapping-review.png) |

| Material-aware source picker | Skip print objects |
| --- | --- |
| ![Material-aware source picker](screenshots/mapping.png) | ![Skip print objects](screenshots/objects.png) |

| Delete confirmation | Stop-print confirmation |
| --- | --- |
| ![Delete confirmation](screenshots/delete-file.png) | ![Stop-print confirmation](screenshots/stop-print.png) |

| Reading a preview | No embedded preview |
| --- | --- |
| ![Reading a preview](screenshots/file-reading.png) | ![No embedded preview](screenshots/file-no-preview.png) |

## Settings

When our standalone Cartographer add-on is installed, **Settings → Hardware →
Cartographer** provides an On/Off toggle. A confirmed change restarts Klipper
under a dedicated progress screen and returns to the setting when complete.
The toggle is disabled during printing or another operation. Installation is
checked at screen startup, without periodic polling. See the
[Cartographer setting](features/cartographer-toggle/README.md) for details.

| General settings | Network settings |
| --- | --- |
| ![General settings](screenshots/general.png) | ![Network settings](screenshots/network.png) |

### General

- Change brightness and the highlight colour; toggle time-lapse recording when available.
- Set screen sleep and idle timers. Printing, operations and urgent
  messages keep the screen awake. The first touch wakes it without activating a control.

| Display and appearance | Screen sleep and idle timers |
| --- | --- |
| ![Display and appearance](screenshots/display.png) | ![Screen sleep and idle timers](screenshots/timers.png) |

The Hardware tab opens CFS preferences when a CFS is connected.

### Network

- View Ethernet/Wi-Fi details, scan networks and connect with a password.
- A blinking caret marks password entry; the eye icon shows or hides it.
  Shift is one-shot, with double-tap for capitals.
- Scanning and connecting show progress, followed by success or failure feedback.

| Ethernet | Wi-Fi details |
| --- | --- |
| ![Ethernet](screenshots/ethernet.png) | ![Wi-Fi details](screenshots/wifi.png) |

| Available networks | Password entry |
| --- | --- |
| ![Available networks](screenshots/networks.png) | ![Password entry](screenshots/wifi-password.png) |

| Scanning | Connecting |
| --- | --- |
| ![Scanning](screenshots/wifi-scanning.png) | ![Connecting](screenshots/wifi-connecting.png) |

| Connected | Connection failed |
| --- | --- |
| ![Connected](screenshots/wifi-connected.png) | ![Connection failed](screenshots/wifi-failed.png) |

### Storage

- Save recordings to USB or confirm deletion using the icons beside each recording.
- View printer/USB storage, eject or format when allowed. Ejected drives stay
  unavailable until remounted. Restricted operations explain why they cannot run during printing.

![Recordings](screenshots/recordings.png)

| Storage | USB actions |
| --- | --- |
| ![Storage](screenshots/storage.png) | ![USB actions](screenshots/usb.png) |

### Software

- Choose Fluidd or Mainsail for the printer's WebUI and manage SSH access.
- View Foreign object detection with guidance about bed checks and lighting.
  The switch is disabled until detection is available. Failed print detection
  stays hidden until it is available.
- Open Creality Bridge settings.

![Software settings](screenshots/software.png)

### System

- View machine/software information, choose a time zone and open logs/history.
- Restart Klipper or controller firmware with confirmation, including during a
  print. The warning explains that the print cannot continue.

| System | Machine information |
| --- | --- |
| ![System](screenshots/system.png) | ![Machine information](screenshots/machine.png) |

| Software version | Time zone |
| --- | --- |
| ![Software version](screenshots/software.png) | ![Time zone](screenshots/timezone.png) |

| Help and logs | Restart options |
| --- | --- |
| ![Help and logs](screenshots/help.png) | ![Restart options](screenshots/restart.png) |

| Restart Klipper | Restart controller firmware |
| --- | --- |
| ![Restart Klipper](screenshots/restart-klipper.png) | ![Restart controller firmware](screenshots/restart-firmware.png) |

## K2 OpenKlipper compatibility

> [!IMPORTANT]
> K2 OpenKlipper support ended with [commit `55ee5f8`](https://github.com/carmanspb/k2-unlocked-touchscreen/commit/55ee5f8f73d6f7d48574c1b5ecac43e704cb0764).
> Current touchscreen builds target K2 Unlocked.

The touchscreen was originally developed for
[K2 OpenKlipper](https://github.com/grant0013/K2-OpenKlipper). The
[pre-migration snapshot](https://github.com/carmanspb/k2-unlocked-touchscreen/tree/36c2cacb7533d78ae8c162f6670c875033c3c09d)
preserves that integration and includes
[ARM bundle `0.4.25-alpha.1+native.2e66e29797ae`](https://github.com/carmanspb/k2-unlocked-touchscreen/tree/36c2cacb7533d78ae8c162f6670c875033c3c09d/precompiled/armv7).

For the transitional compatibility build, see the archived
[installation instructions](https://github.com/carmanspb/k2-unlocked-touchscreen/blob/6e9b821b5e84b0ae3cf91b15d0c7121183d7a561/README.md#install-on-k2-openklipper)
and [HarkScreen rollback instructions](https://github.com/carmanspb/k2-unlocked-touchscreen/blob/6e9b821b5e84b0ae3cf91b15d0c7121183d7a561/README.md#uninstall-and-return-to-harkscreen).

## License

Licensed under the [GNU General Public License version 3](LICENSE).
Third-party libraries, fonts and icons retain their notices in `assets/`
and in the generated release bundle's `licenses/` directory.

## For developers

The [developer guide](docs/README.md) covers architecture, builds,
local previews, tests and packaging. See the [action mapping](docs/ACTION-MAPPING.md)
for command routing. Bundled [preview cases](docs/PREVIEW-FIXTURES.md)
use synthetic data without connecting to a printer.

### Contributing

Report bugs and suggest improvements through [Issues](https://github.com/carmanspb/k2-unlocked-touchscreen/issues).
Code changes go through pull requests reviewed by @carmanspb. Read the
[contribution guidelines](CONTRIBUTING.md) before submitting a PR.

The experimental [Bed Screw Adjust wizard](features/bed_screw_adjust/README.md) uses the measured bed surface to guide approximate knob turns.
