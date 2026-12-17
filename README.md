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

## Screenshots
| First-run setup |
| --- |
| ![Welcome to K2 Unlocked setup](docs/features/images/first-run-latest.png) |

| Home | During a print |
| --- | --- |
| ![Home with CFS](docs/features/images/idle.png) | ![Live print status and controls](docs/features/images/home.png) |

| Movement | Temperatures |
| --- | --- |
| ![Head and bed movement](docs/features/images/move.png) | ![Nozzle, bed and chamber temperatures](screenshots/thermals.png) |

| Bed mesh | Four CFS units |
| --- | --- |
| ![Interactive 3D bed mesh](docs/features/images/mesh.png) | ![Four CFS units and their filament slots](docs/features/images/multi-cfs.png) |

| Bed debris detected | Print needs attention |
| --- | --- |
| ![Bed debris alert and retry homing](docs/features/images/bed-debris-latest.png) | ![Print attention with continue, cancel and exclude choices](docs/features/images/failed-print-latest.png) |

### Feature List with more details

1. [Home screen](docs/features/home-screen.md)
2. [Live print status](docs/features/live-print-status.md)
3. [Status history](docs/features/status-history.md)
4. [Error logs](docs/features/error-logs.md)
5. [Controls when the printer is busy](docs/features/control-availability.md)
6. [Temperature control](docs/features/temperature-control.md)
7. [Head and bed movement](docs/features/head-and-bed-movement.md)
8. [Fan control](docs/features/fan-control.md)
9. [Light control](docs/features/light-control.md)
10. [Printer calibration](docs/features/printer-calibration.md)
11. [3D bed mesh viewer](docs/features/bed-mesh-viewer.md)
12. [Saved bed meshes](docs/features/saved-bed-meshes.md)
13. [Bed probing](docs/features/bed-probing.md)
14. [CFS support](docs/features/cfs-support.md)
15. [External spool](docs/features/external-spool.md)
16. [RFID filament identification](docs/features/rfid-filament-identification.md)
17. [Automatic filament refill](docs/features/automatic-filament-refill.md)
18. [Filament-change progress](docs/features/filament-change-progress.md)
19. [Print files and previews](docs/features/print-files-and-previews.md)
20. [Material-aware filament mapping](docs/features/material-aware-filament-mapping.md)
21. [Start a print](docs/features/start-a-print.md)
22. [Print controls](docs/features/print-controls.md)
23. [Skip print objects](docs/features/skip-print-objects.md)
24. [Live print tuning](docs/features/live-print-tuning.md)
25. [First-run setup and calibration](docs/features/first-run-setup-and-calibration.md)
26. [Cartographer integration](docs/features/cartographer-integration.md)
27. [DXC2 extruder integration](docs/features/dxc2-extruder-integration.md)
28. [Micro Swiss FlowTech hotend integration](docs/features/flowtech-hotend-integration.md)
29. [Bed-debris detection](docs/features/bed-debris-detection.md)
30. [Failed-print detection](docs/features/failed-print-detection.md)
31. [Network settings](docs/features/network-settings.md)
32. [Software settings](docs/features/software-settings.md)
33. [USB storage and recordings](docs/features/usb-storage-and-recordings.md)
34. [Display settings](docs/features/display-settings.md)
35. [System information](docs/features/system-information.md)
36. [Fluidd and Mainsail](docs/features/fluidd-and-mainsail.md)

## K2 OpenKlipper compatibility

> [!IMPORTANT]
> K2 OpenKlipper support ended with [commit `55ee5f8`](https://github.com/carmanspb/k2-unlocked-touchscreen/commit/55ee5f8f73d6f7d48574c1b5ecac43e704cb0764).
> Current touchscreen builds target K2 Unlocked.

The touchscreen was originally developed for K2 Unlocked and was later
integrated with [K2 OpenKlipper](https://github.com/grant0013/K2-OpenKlipper). The
[pre-migration snapshot](https://github.com/carmanspb/k2-unlocked-touchscreen/tree/36c2cacb7533d78ae8c162f6670c875033c3c09d)
preserves that integration and includes
[ARM bundle `0.4.25-alpha.1+native.2e66e29797ae`](https://github.com/carmanspb/k2-unlocked-touchscreen/tree/36c2cacb7533d78ae8c162f6670c875033c3c09d/precompiled/armv7).

For the transitional compatibility build, see the archived
[installation instructions](https://github.com/carmanspb/k2-unlocked-touchscreen/blob/6e9b821b5e84b0ae3cf91b15d0c7121183d7a561/README.md#install-on-k2-openklipper)
and [HarkScreen rollback instructions](https://github.com/carmanspb/k2-unlocked-touchscreen/blob/6e9b821b5e84b0ae3cf91b15d0c7121183d7a561/README.md#uninstall-and-return-to-harkscreen).

## License

Licensed under the [GNU General Public License version 3](LICENSE).
The touchscreen uses [Liberation Sans](assets/Liberation-LICENSE) for controls
and [Noto Sans](assets/Noto-LICENSE) for headings, both under the SIL Open Font
License 1.1. Some icons come from [Lucide](assets/Lucide-LICENSE); others are
project artwork. LVGL and cJSON also retain their own licenses. These notices
are included in the generated release bundle's `licenses/` directory.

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
