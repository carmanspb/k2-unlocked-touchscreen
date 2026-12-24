<p align="center">
  <img src="https://raw.githubusercontent.com/carmanspb/k2-unlocked/main/assets/banner.png" alt="K2 Unlocked" width="830">
</p>

<p align="center">
  <a href="https://github.com/carmanspb/k2-unlocked-touchscreen/releases/latest"><img alt="Touchscreen stable release" src="https://img.shields.io/github/v/release/carmanspb/k2-unlocked-touchscreen?filter=%21%2A-%2A&amp;label=Stable&amp;color=238636"></a>
  &ensp;
  <a href="LICENSE"><img alt="License GPL-3.0" src="https://img.shields.io/badge/License-GPL--3.0-0969DA?style=flat"></a>
  &ensp;
  <a href="https://github.com/sponsors/carmanspb"><img alt="Sponsor on GitHub" src="https://img.shields.io/badge/Sponsor%20Me!-white?style=social&amp;logo=github"></a>
  &ensp;
  <a href="https://ko-fi.com/k2unlocked"><img alt="Support K2 Unlocked on Ko-fi" src="https://img.shields.io/badge/Ko--fi-white?logo=kofi&amp;logoColor=F16061&amp;style=social"></a>
</p>

<h4 align="center">
  <a href="https://k2unlocked.org/install.html"><strong>Get K2 Unlocked</strong></a> &middot;
  <a href="https://k2unlocked.org/features/touchscreen/index.html">Touchscreen features</a> &middot;
  <a href="https://k2unlocked.org/touchscreen-performance.html">Performance</a> &middot;
  <a href="https://k2unlocked.org/want-to-help.html">Contributing</a>
</h4>

## K2 Unlocked Touchscreen

A fast, responsive native LVGL interface for [K2 Unlocked](https://github.com/carmanspb/k2-unlocked).

Printer identity, heater and travel limits, homing state and available features
come from the printer configuration. The interface is currently in English.

## Performance and responsiveness

On a K2 Plus with one CFS, the touchscreen showed its first visible response
to an automated tap in a median of **0.18 seconds while printing**, versus
**0.30 seconds** on stock Creality firmware. At idle, the medians were
**0.19 seconds** and **0.28 seconds**, respectively.

During printing without taps, the touchscreen and its backend averaged
**4.75% CPU** on K2 Unlocked versus **9.80%** on stock Creality, counting both
cores together as 100%.

[Touchscreen performance and responsiveness](https://k2unlocked.org/touchscreen-performance.html)
· [Markdown source](https://github.com/carmanspb/k2-unlocked/blob/861d4722cb1ac5912631e554466ae149f7eb07d3/site/content/features/02-performance-comparisons/02-touchscreen-performance.md)

## Installation

K2 Unlocked Touchscreen is installed as part of the
[K2 Unlocked firmware](https://github.com/carmanspb/k2-unlocked).
If you use K2 OpenKlipper, see
[K2 OpenKlipper compatibility](#k2-openklipper-compatibility) for the archived build.

Experimental bed screw adjustment remains in source and tests but is excluded
from regular builds. See [the feature guide](features/bed_screw_adjust/README.md).

[Follow the firmware installation guide](https://k2unlocked.org/install.html)
· [Markdown source](https://github.com/carmanspb/k2-unlocked/blob/861d4722cb1ac5912631e554466ae149f7eb07d3/site/content/get-k2-unlocked/02-install.md)

## Screenshots

Captured from the native touchscreen simulator with sample data.

| First-run setup | Home with CFS |
| --- | --- |
| ![Welcome to K2 Unlocked setup](screenshots/first-run-latest.png) | ![Idle Home screen with CFS and status history access](screenshots/idle.png) |

| Printer calibration | Timelapses |
| --- | --- |
| ![Calibration controls on the K2 Plus](screenshots/calibrate.png) | ![Saved timelapses in Files](screenshots/recordings.png) |

| RFID at startup | Creality Cloud registration |
| --- | --- |
| ![CFS reading spool RFID tags during startup](screenshots/rfid-startup.png) | ![Successful Creality Cloud registration confirmation](screenshots/cloud-confirmation.png) |

| Bed debris detected | Print needs attention |
| --- | --- |
| ![Bed debris alert with an option to retry homing](screenshots/bed-debris-latest.png) | ![Print attention alert with options to continue, cancel, or exclude an object](screenshots/failed-print-latest.png) |

## Feature List with more details

[Explore the touchscreen features](https://k2unlocked.org/features/touchscreen/index.html)
· [Markdown source](https://github.com/carmanspb/k2-unlocked/blob/861d4722cb1ac5912631e554466ae149f7eb07d3/site/content/features/03-touchscreen/overview.md)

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

### Affiliation

K2 Unlocked Touchscreen is part of K2 Unlocked, an independent open-source project for Creality K2 printers.
Creality has no affiliation with K2 Unlocked and does not endorse it.
K2 Unlocked does not bundle proprietary Creality code, scripts, or binaries.
The printer's controllers and MCUs continue to run the Creality firmware already installed on them.