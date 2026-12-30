# Native touchscreen developer guide

For printer setup, see the [installation guide](https://k2unlocked.org/install.html)
([Markdown source](https://github.com/carmanspb/k2-unlocked/blob/861d4722cb1ac5912631e554466ae149f7eb07d3/site/content/get-k2-unlocked/02-install.md)).
For touchscreen use, see the [touchscreen features](https://k2unlocked.org/features/touchscreen/index.html)
([Markdown source](https://github.com/carmanspb/k2-unlocked/blob/861d4722cb1ac5912631e554466ae149f7eb07d3/site/content/features/03-touchscreen/overview.md)).

This guide covers building, changing and testing the native touchscreen, then
shipping the matching printer binary. All commands run from the repository root.
Use `out/` for local outputs; it is ignored by Git.

For release preparation, see the [shared K2 Unlocked release pipeline](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/development/package-releases.md).

## 1. Understand the components

The interface is written in **C11 with LVGL**, with a **Python backend**. The same
C layout runs on the printer, in an interactive Linux desktop window and in
headless screenshot tests. The desktop application is a native preview, not a
printer firmware or CPU emulator.

Touch events become JSON requests over a private Unix socket. The Python service
checks current state and configuration, reserves the resources needed for the
action, and calls Moonraker/Klipper or printer-local platform services. Motion,
heating and CFS loading sequences belong to the firmware, not the UI.

The service receives live printer status through a Moonraker WebSocket subscription.
Full-status HTTP polling runs only during connection setup or stream failure.
Native CFS state is received through the `box` and `box_api` subscriptions.
Configuration and platform
refreshes remain separate background tasks. Screen IPC starts with a full snapshot, then sends only changed top-level
sections and individual changed printer-status objects, with explicit deletions. Unchanged sections stay in renderer memory.
Every reconnect starts with another full snapshot; queued updates are consumed
in order. The renderer and backend are installed together as one versioned unit.
Errors, operation state and safety availability are transmitted regardless of the visible page.

Startup overlaps printer initialization with file-list preparation as soon as a
printer connection is available; optional previews never delay the ready screen.
Heater limits are cached by configuration, axis bounds by configuration and live
coordinate inputs, and UI availability by the policy's state dependencies.
Executing an action still validates fresh printer state and configuration.

The initial file list contains no eagerly generated thumbnails. The renderer
requests seven rows at a time (visible rows plus a small lookahead), updating the
window as the scroll position changes. A single coalescing worker prepares those images and
keeps unchanged previews. Moonraker file notifications update individual entries;
directory changes, reconnects and manual refreshes reconcile the complete list.
Events received during a listing request are replayed before publishing it.
Opening either file tab refreshes its listing in the background.

The native file and timelapse browsers recycle eight row containers as they
scroll, retaining the full list's scroll range without creating offscreen widgets.
Thumbnail arrivals update the affected row without rebuilding the list or
interrupting a drag.

Compare two host builds with the same synthetic large libraries:

```sh
python3 developer-tools/benchmark_file_browser.py --baseline /path/to/previous-screen --output out/file-browser-benchmark.json
```

The report includes process CPU, peak RSS, time to the first snapshot, and
whether the visible pixels match. These are host measurements, not printer timings.

The backend reads Ethernet link and IPv4 address through the K2 System API,
along with Wi-Fi connection state and signal strength. It refreshes network
status at startup, when you open Network, Ethernet, or Wi-Fi, and periodically
while one of those pages is visible. Connection and scan
operations retain their own progress reads. Other pages reuse the last network
snapshot; USB detection and free-space checks continue in the background.

Machine information shows the factory model and serial number from K2 System
along with the touchscreen language. The backend caches each valid identity
field and retries missing fields while the page is open.

Standard Moonraker subscriptions request only fields consumed by the interface
and model. Coordinates are requested on a usable Move page, and tuning values
on Tune during an active print. Dynamic CFS objects retain their complete
subscription. No temperature, operation, fault or touch
refresh interval is reduced.

Renderer publication is event driven. WebSocket status/file notifications, HTTP
fallback results, action completions, worker progress and background resource
changes invalidate the shared presentation and wake local socket clients.
Unchanged telemetry still advances its timestamp/freshness bookkeeping without
rebuilding the UI state. Quiet clients block in `select()` on their command
socket and a coalesced wake channel; there is no periodic snapshot tick. Routine
updates coalesce within the existing 200 ms window, and incoming commands bypass
that coalescing delay. Optimistic target expiry has an explicit timer deadline.
The poller retains screen sleep, HTTP fallback and other background
schedules, and announces their actual changes through the same publication path.

One presentation is built per state revision and shared across local connections.
Each connection still owns its encoder and gets an independent full baseline on
connect/reconnect. File-list generation and history revision skip comparisons of
unchanged large lists. Writers must call `notify_state()` (or `changed()` when
advancing the UI sequence) after their state transaction, while holding the state
lock when changing several related fields. File-list writers must also advance
`file_generation`. Wi-Fi workers announce progress/completion through their
callback; duplicate wakeups coalesce without accumulating a message queue.

Derived slots, refill groups, heater presentation, preferences, Wi-Fi presentation
and availability reuse cached sections until their input values change. Live
publication tracks their printer-object dependencies by revision, avoiding input
comparisons and copies when unrelated telemetry arrives. Local/configuration
changes invalidate these dependencies conservatively; direct diagnostic snapshots
retain mutation-safe value comparisons. The
encoder also reuses those immutable sections. After the initial full IPC baseline,
`status_set` replaces individual status objects and `status_remove` explicitly
removes them. Unchanged status objects stay in renderer memory; omitted fields
inside a replaced object do not survive. The encoder does not construct a full
status JSON string for each telemetry patch. Both components must be installed
from the same runtime package.

Hardware serial and successfully read firmware version are cached for the service
lifetime. The touchscreen reads the time zone from K2 System every five minutes
and when the Time zone screen opens. Applying a time zone updates K2 System and
refreshes the display from its response. Package version is checked every five
minutes. Network, USB and free
space remain live background reads. Failed print previews back off up to one
minute; a new print retries immediately.

Set `cache_dir` in the `[screen]` section of the touchscreen configuration
to choose where the backend stores generated files. Relative paths resolve
against the configuration file's directory. With this setting, thumbnails go
under `thumbnails/` and the backend writes versioned resource files at the
cache root. If the setting is absent or blank, the backend keeps all generated
files in `native-screen-cache/` beside the configuration file.

Prepared previews use stable file identities and content hashes, so reopening
an unchanged file or restarting the backend reuses its existing PNG without
decoding it again. Browsing keeps 64 warm entries per file tab; selection
metadata retains only the selected file and the current print. Generated
thumbnail cleanup coalesces in a background worker and removes obsolete
revisions and least-recently-used images above 512 files or 64 MiB. Published
images and in-flight worker results stay protected, so those active references
can temporarily exceed the disk budget. Cleanup leaves bundled artwork,
icons, unrelated files and symlinks untouched. Decoding and directory scans
do not hold the shared printer-state lock.

Moonraker HTTP requests and status streaming go through `backend/moonraker_client.py`.
The optional `[moonraker_timeouts]` section in `touchscreen.cfg` sets response
limits in seconds. `read` covers status and file queries, `quick_setting` covers
short POST/DELETE requests, `media` covers thumbnail downloads, and `upload`
covers streaming USB imports. `restart`
applies to Restart Klipper, firmware restart, and `SAVE_CONFIG`; its default is
120 seconds. `startup` sets the matching backend and on-screen readiness wait.
The optional screw adjustment uses `bed_adjustment`, `bed_mesh`, and `cleanup`.
`stream_connect`, `stream_handshake`, and `stream_idle` cover the Moonraker status
WebSocket. `long_command` defaults to 0, meaning no HTTP response limit for
print start, print cancellation, calibration and other long G-code. A dropped
restart response does not by itself
mean the printer failed to restart; the status screen keeps watching readiness.

Image headers are checked before decoding; sources above 4,194,304 pixels use
the existing missing-preview fallback instead of allocating large pixel buffers.

The backend publishes these versioned resource files:

- `screen-resources.json`: printer configuration and capabilities, time-zone
  lists and tuning limits. The renderer reads it on connection and when its
  content revision changes.

The backend fetches material presets from Klipper through Moonraker once per
Klipper session and passes them to the renderer in memory. Slot material,
color, presence, and active-feed state remain live.
`backend/snapshot_codec.py` caches the remaining section encoding. Status objects
are immutable between updates: `merge_status()` replaces changed objects, and
optimistic targets create presentation copies. Do not edit retained status
objects in place. The renderer compares view inputs without serializing them,
and updates labels only when their displayed text changes. Keep these paths
allocation-light; do not introduce page-wide redraws for unrelated telemetry.
Self-contained desktop fixtures still carry their own static data.

`backend/storage.py:prepare_image()` uses **Pillow** to decode, crop,
resize and cache images in a backend worker. LVGL renders the controls, text and
frames; Pillow is not the screen renderer. Install Pillow for backend development
and the complete test suite. The C preview executable does not import Python or
Pillow: it reads prepared fixture data and image assets.

Paths below are relative to the repository root:

| Location | Responsibility |
| --- | --- |
| `src/main.c` | Startup, event loop and fixture command-line options |
| `src/platform.c` | Framebuffer/touch, X11, socket transport and capture |
| `src/ui.c` | Shared controls, navigation, dialogs and fixture-only updates |
| `src/views.c` | Screen layouts, keyboard and UI actions |
| `src/printer_art.c` | Cached spool masks, unit selection inputs and colour updates |
| `src/mesh.c` | Shaded bed mesh, touch rotation, statistics and profile controls |
| `src/view_inputs.c` | State dependencies for efficient live updates |
| `src/json.c`, `src/screen.h` | JSON helpers, UI state and layout constants |
| `backend/static_resources.py` | Atomic, versioned core data and material catalogue files |
| `backend/snapshot_codec.py` | Cached initial snapshots and changed-section updates |
| `backend/service.py` | Moonraker integration, requests, operations and thumbnails |
| `backend/action_policy.py` | Action availability and resource ownership |
| `backend/model.py` | Printer capabilities, limits and filament compatibility |
| `backend/platform_services.py` | Network and printer-local services |
| `backend/storage.py` | Image cache, file/export and time-zone helpers |
| `backend/gcode_metadata.py` | Bounded fallback reader for embedded G-code metadata and PNGs |
| `assets/` | Production SVGs, fonts and licenses |
| `build/` | CMake, ARM toolchain and LVGL configuration |
| `runtime/` | Startup scripts and example configuration |
| `installation/` | ARM package validation |
| `precompiled/armv7/` | Generated printer binary, assets, licenses and manifest |
| `developer-tools/` | Development scripts and tooling |
| `developer-tools/fixtures/` | Portable preview recipes and artwork |
| `tests/` | Backend and native UI regression tests |
| `docs/` | Developer guides and [action mapping](ACTION-MAPPING.md) |

Production layouts are defined in C. There is no separate design document that
generates the UI. Printer-specific hotend, extruder, cutter and Z-reference changes
belong in printer configuration or a separate integration branch.

## 2. Set up and build on Linux

Use a C compiler, CMake 3.18+, Python 3.10+, Pillow, Node/npm, ImageMagick
`convert` with SVG support, and X11 development headers. On Debian/Ubuntu:

```sh
sudo apt install build-essential cmake python3 python3-pil nodejs npm imagemagick librsvg2-bin libx11-dev clang-format
sh developer-tools/build.sh host
```

The build downloads pinned, hash-checked LVGL 8.4.0 and cJSON 1.7.19, installs
locked asset tools, generates icons/fonts and produces
`out/host/k2-unlocked-screen`. Network access is needed to obtain
uncached dependencies.

After C-only edits, rebuild incrementally:

```sh
cmake --build out/host --parallel 4
```

After production asset or build-system changes, run `build.sh host` again.
`build_assets.py` lists the exact icon sizes and fonts used by the layouts; update
that inventory when adding a control. Unused size variants are not shipped.
Interactive previews need an X11 display, or XWayland on a Wayland desktop.
Headless captures do not need a display server.

Compiler prefix mappings replace local source, dependency and build-directory
paths with `touchscreen`, `lvgl`, `cjson` and `build` in file-name macros and debug
metadata. They apply to both the UI and LVGL library during compilation. Package
tests also check the shipped ARM binary for embedded personal build paths.

## 3. Preview the interface

### Start with a bundled case

A **case** combines generated state, bundled artwork, an opening page and optional
interaction steps. This is the simplest way to inspect a complete UI state:

```sh
sh developer-tools/preview.sh --case idle
sh developer-tools/preview.sh --case printing
sh developer-tools/preview.sh --case heating
sh developer-tools/preview.sh --case multi-cfs
```

The window is 800 × 480. Mouse presses act as touches. List all cases with:

```sh
sh developer-tools/preview.sh --list
```

| Case | State or workflow |
| --- | --- |
| `idle` | Printer illustration and one CFS |
| `printing` | Progress, holding temperatures and three print objects |
| `heating` | Current-to-target temperature arrows |
| `multi-cfs` | Four units and sixteen spools |
| `cfs-loading`, `cfs-unloading`, `cfs-loading-home` | Shared spool activity and the Home colour-ring indicator |
| `cfs-print-loading`, `cfs-print-unloading` | Driver-reported tool-change phases during printing |
| `multi-cfs-loading`, `cfs-load-failed` | Unit navigation during loading and a failed load with no stale animation |
| `mesh`, `mesh-flat`, `mesh-empty`, `mesh-unloaded` | Rotatable sample mesh, flat surface, no data, and saved profiles with no active mesh |
| `mesh-delete` | Inline saved-profile delete confirmation |
| `mesh-empty-printing`, `mesh-empty-busy` | No saved or active mesh during a print or calibration |
| `moving` | Move-page interpolated coordinates and destinations |
| `mesh-printing`, `meshing` | Read-only viewing during a print and measurement progress |
| `motors-on`, `motors-off` | Crossed/plain motor action icons and homing restrictions |
| `file` | File preview, metadata and calibration option |
| `file-reading`, `file-no-preview`, `printing-no-preview` | Reading and missing-thumbnail states |
| `idle-lit` | Light icon with visible rays |
| `spool-inserted`, `spool-removed` | Filament-change prompt and empty CFS slot |
| `mapping` | File filament requirements and source selection |
| `objects` | Object outlines and skip confirmation |
| `empty-extruder` | Spools present, no filament feeding the nozzle |
| `no-cfs` | Printer without CFS and spool-holder controls |
| `wifi-password` | Secured network password keyboard |
| `wifi-connected`, `wifi-failed` | Network result notices |
| `homing`, `error` | Activity indicator and recoverable fault dialog |
| `calibrating` | Calibration activity and blocked Home print selection |
| `refreshing-files` | Visible file list with background sidebar progress |
| `printing-long`, `dark-preview` | Hours/minutes remaining and dark model visibility |
| `printing-extreme`, `printing-status` | Long time/layer counts and two-line truncated status |
| `wifi-scanning`, `wifi-connecting` | Centered network progress states |
| `usb-ejected` | Physically present but unavailable drive |
| `starting`, `shutdown` | Initial loading screen and blocking connection recovery |
| `service-lost` | Separate local touchscreen-service reconnecting screen |

To inspect another page using a case's state, add `--page`:

```sh
sh developer-tools/preview.sh --case idle --page fans
sh developer-tools/preview.sh --case idle --page filament
sh developer-tools/preview.sh --case idle --page restart
```

The preview runs in fixture mode and never connects to a printer. Navigation,
dialogs, mapping and object selection work locally. Confirmed demo deletions and
preference switches affect only fixture state; reopening the case resets it.
Motion, heating, network changes and exports are not simulated to completion.

### Preview the bed screw adjustment study

See [Bed Screw Adjust interaction study](BED-SCREW-PREVIEW.md) for the optional,
fixture-only prototype and its interactive launcher. It has no printer control.

### Preview the bed mesh and motor icons

```sh
sh developer-tools/preview.sh --case mesh
sh developer-tools/preview.sh --case meshing
sh developer-tools/preview.sh --case mesh-printing
sh developer-tools/preview.sh --case motors-on
sh developer-tools/preview.sh --case motors-off
```

The mesh case contains three distinct synthetic 9-by-9 surfaces. Tap each name
to preview its shape without loading it. All three rows fit without scrolling.
The layout pairs a shaded surface with current-mesh statistics and a scrollable
profile list, following the useful arrangement in [HelixScreen](https://helixscreen.org/guide/calibration/).
Its renderer and controls are implemented independently for our LVGL 8 application.

Drag the surface to rotate; use the
reset-view icon to restore the initial angle. Probe opens the existing
calibration confirmation. The preview never sends commands to a printer and
does not simulate physical probing; use `meshing` to inspect its progress state.
The normal idle case also includes the sample mesh, accessible from Move.
Profile rows show their Z range and inline Load/Delete controls. The active row
uses Rename instead of Load. Loading does not open another screen; deleting asks
for confirmation. Save creates a named copy of the current mesh. Use Calibrate >
Save configuration for a persistent save and confirmed restart. During printing,
viewing and scrolling remain available, while probing and profile changes are
disabled. The simulator applies profile edits to its local fixture; reopening the case
restores the sample profiles. It never connects to the printer.
The X/Y/Z orientation key uses the same camera projection as the surface.


Motor icons show the **available action**: crossed means turn the motors off;
plain means turn them on. Turning them off still asks for confirmation.

### Capture a screenshot

Add `--snapshot` to render headlessly instead of opening a window. Convert the
resulting PPM to PNG if needed:

```sh
sh developer-tools/preview.sh --case multi-cfs \
  --snapshot out/preview/multi-cfs.ppm
convert out/preview/multi-cfs.ppm out/preview/multi-cfs.png
```

### Create a custom state

A **scenario** generates raw state without a case's opening-page or interaction
recipe. Use it when testing a state on a specific page:

```sh
sh developer-tools/preview.sh --scenario heated --page move
sh developer-tools/preview.sh --scenario disconnected --page move
```

Other scenario names include `load`, `unload`, `meshing`, and `notice`;
`SCENARIOS` in `demo_snapshot.py` is the complete list.

For finer control, generate a full JSON snapshot, edit it, then launch that file:

```sh
python3 developer-tools/demo_snapshot.py \
  out/preview/custom.json --case idle
sh developer-tools/preview.sh out/preview/custom.json
```

These snapshots contain asset paths for the current checkout. For a reusable test
case, commit a small recipe and bundled assets instead of the generated snapshot.
See [fixture authoring](PREVIEW-FIXTURES.md) for the schema and interaction format.
Demo identities, temperatures and travel limits are synthetic test data.

## 4. Change the UI and backend

Use the source map above to locate the relevant page or service. Follow the
[control contract](CONTROL-CONTRACT.md) when adding actions, resource ownership
or availability rules. A visual change must preserve backend validation and
confirmation behavior.

Reuse the existing UI helpers:

- `settings_item()` for single-line settings rows: submenu, toggle, value,
  action, or two-option selector. Set `status_icon` for a connected submenu and
  `help_action` for a row with contextual help. Use `row()` for other cards that
  need a detail line. Shared spacing comes from `SETTINGS_ROW_PITCH`.
- `image_fit()` for proportional previews with a small inset. Missing file
  thumbnails fall back to the file icon.
- `modal_message()` for shared centered dialog bodies. It fills the space between
  header and buttons, with vertical scrolling when text exceeds the viewport.
- Shared keyboard and numeric-entry controls. Single-line keyboard mode must be
  set before final field dimensions; preserve all printable password characters.

After a confirmed Klipper or firmware restart, hide recovery actions while waiting
for a disconnect/ready cycle or a new printer generation. Unchanged cached ready
status does not complete a restart. After 60 seconds, offer retry while continuing
to reconnect; a failed request releases the wait immediately.

The presentation coordinator in `src/presentation_policy.c` uses the named
stages, page dependencies, and timeouts in `src/presentation_policy.def`, which
the build embeds in the native binary. Home and the sidebar appear on the first
frame. Printer-dependent pages interlock until Klipper, settings, and heaters
are ready. Motor-dependent pages also interlock during motor initialization.
Settings and Wi-Fi remain usable once the local backend connects.
Printer faults, connection loss, and timeouts show a tappable sidebar warning
that opens the recovery page. The backend still validates every command.
`platform_linked()` detects a lost local socket and the presentation policy shows
a full-screen reconnecting message without firmware controls. Reconnection makes
the previous route available again. In fixtures, use `{"transport_lost": true}`
to test local socket loss without touching a real service.

Keep state distinctions explicit: a spool being present differs from filament
feeding the nozzle; the nozzle marker requires the extruder sensor and active
source. The selected spool identifies the target of Edit or Load. Unload uses the
active filament path reported by Klipper. CFS unit
selectors appear only for multiple units and share the available width equally.
The preview supports four units; it does not establish multi-unit driver support.

Read heater limits and printer identity from the backend configuration. Material
compatibility must be checked both in the selector and before starting a print.

### Filament activity

The shared `filament_activity` snapshot field is either null or an object
with an action and slot. The backend combines native driver state with the
operation it submitted from the screen. Keep the reported filament path
visible if a CFS unit goes offline during an operation.

Home, spool tiles, unit selectors, mapping controls and contextual sidebar status
consume the same field. Home uses an animated colour ring and a short sidebar
status. The Filament page rotates the affected spool during loading, unloading
and RFID reads. Empty slots and unit tabs stay static. Load and unload activity
also shows text on the affected tile and suppresses the duplicate sidebar status.
RFID reads retain the sidebar status. Resource policy blocks conflicting edits
while navigation stays available. View signatures ignore unrelated CFS telemetry
so animations do not restart on each wheel or status update.

### File-list refresh lifecycle

The backend preloads files after its first ready connection. Every entry into
Print Files or Timelapses starts a refresh, including when returning from a file
preview. Requests coalesce while a read is in progress and cached rows remain
visible. Pull down from the top of either list and release when the row above
the list says **Release to refresh**. The row shows a spinner during the read
and collapses when the updated list is ready. Failed startup reads retry after
30 seconds while retaining cached files.

The **Save configuration** action writes pending calibration changes with
`SAVE_CONFIG RESTART=0`, preserving the current Klipper session. Initial setup
still saves and restarts Klipper before checking initialization.

### Bed debris warnings

The **Bed debris detected** screen offers **Retry homing** and **Cancel homing**.
During interrupted print setup, it offers **Retry and continue** and
**Cancel print** instead. The existing detection toggle in **Settings → Features
→ Print Watch** remains available during either warning, so a false alarm does not prevent disabling
foreign object detection. Disabling detection stops monitoring and saves the
setting; it does not clear the warning or restart motion. Cancel or retry the
interrupted homing separately. Manual cancellation requires Klipper's
`CANCEL_BED_INSPECTION` command and never moves or marks axes homed.
During initial setup, cancelling homing returns to calibration settings.

## 5. Verify the change

Build the host target first; native tests skip themselves when the binary is
missing. Tests use fixtures and mocks and do not operate a printer.

```sh
sh developer-tools/format.sh --check
python3 -m unittest discover -s tests -v
```

For a separate address/undefined-behavior sanitizer build:

```sh
cmake -S build -B out/asan \
  -DCMAKE_BUILD_TYPE=Debug \
  -DCMAKE_C_FLAGS="-fsanitize=address,undefined -fno-omit-frame-pointer" \
  -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address,undefined"
cmake --build out/asan --parallel 4
ASAN_OPTIONS=detect_leaks=0 SCREEN_BINARY="$PWD/out/asan/k2-unlocked-screen" \
  python3 -m unittest discover -s tests -v
```

For geometry or request diagnostics, first generate the custom snapshot shown in
section 3, then run the binary directly:

```sh
out/host/k2-unlocked-screen \
  --assets assets/generated \
  --fixture out/preview/custom.json --page home \
  --snapshot out/preview/home.ppm \
  --geometry out/preview/home-geometry.json \
  --record-commands out/preview/commands.jsonl
```

`tests/test_native_ui.py` demonstrates `--actions` sequences and assertions against
the actual LVGL tree. Review screenshots at native size as well as running tests.

## 6. Update artwork and documentation images

Production icons/fonts are generated by `build_assets.py` as part of `build.sh`.
Its Node dependencies are pinned in `package.json` and `package-lock.json`.

The approved printer illustrations are `assets/printer-with-cfs.png` and
`assets/printer-without-cfs.png`. They share the same printer design, perspective
and placement. The fixture generator prepares both on the same 400×286 canvas used by the
backend, so desktop and printer layer placement match. The backend selects the bundled image automatically from
CFS presence. Image paths are not printer configuration settings.

Preview artwork has its own generator. After editing fixture SVGs, regenerate
their committed PNGs; after changing visible layouts, refresh the user README's
screenshots and inspect them:

```sh
python3 developer-tools/build_fixtures.py
python3 developer-tools/render_screenshots.py
```

The renderer writes to `out/generated-screenshots/` by default. Review the
captures there and copy the ones you want to publish into `screenshots/`.
Generated previews are ignored by Git. Commit reviewed fixture artwork and
documentation screenshots.

The default boot firmware selector only saves the next startup choice. It works
while printing, moving, heating, calibrating, or while Klipper is unavailable.
Pending calibration and unapplied hardware choices do not block it and are not
saved or applied by this action. Software-update exclusion, installed-slot
validation, boot-state checks, write locks, and verified readback remain in place.
Changing the selection does not restart any service or reboot the printer.

System reboot keeps its confirmation and current boot-firmware information.
Klipper may be unavailable or not ready. K2 System checks any available activity
status, saves pending configuration without restarting Klipper when possible,
and then requests reboot. Unapplied hardware selections do not prevent reboot
and are not applied by it. Known active operations and software updates still
block reboot; save failures use the existing reboot error popup.

## 7. Build and ship the printer package

K2 Unlocked firmware assembly installs the verified Touchscreen release payload.
The printer starts the UI and backend through managed OpenRC services.

After runtime/build changes, commit the source first, then build and validate:

```sh
sudo apt install gcc-arm-linux-gnueabihf
sh developer-tools/build.sh arm
python3 installation/validate_package.py \
  --source . --package precompiled/armv7
```

`build.sh arm` also runs `package_arm.py`, which writes the generated bundle to
the ignored `precompiled/armv7/` directory. PR CI uploads the verified bundle as
a workflow artifact. Release preparation puts the selected release version in
the bundle's `VERSION` file. Local builds use a development identifier derived
from their build inputs.

The manifest records source provenance and hashes the build inputs and package
files. Commit the source before packaging. Documentation, fixtures and test-only
edits do not require a new binary.

The runtime is statically linked ARMv7/NEON/hard-float; verify compatibility before
using another controller. The printer does not need Node/npm, X11 or asset-build
tools. Its Python backend still uses Pillow for image preparation.

## 8. Test on a printer and diagnose runtime issues

Desktop checks do not qualify the hardware. For authorized printer testing,
use the matching K2 Unlocked Developer Boot assembly and Config services.
Record the model and package revision alongside the test result.

| Item | Managed path |
| --- | --- |
| Application root | `/usr/lib/k2-unlocked/touchscreen/` |
| Private socket | `/run/k2-unlocked/touchscreen/screen.sock` |
| Backend log | `/var/log/k2-unlocked/touchscreen/touchscreen-backend.log` |
| UI log | `/var/log/k2-unlocked/touchscreen/touchscreen.log` |
| Display configuration | `/mnt/UDISK/.k2-unlocked/printer_data/config/k2-unlocked-services/touchscreen.cfg` |
| Preferences | `touchscreen-preferences.cfg` beside the display configuration |

The backend writes preferences in an editable `[preferences]` section, for example
`brightness = 75`. On K2 Unlocked, the backend records setup completion in
`/mnt/UDISK/.k2-unlocked/system/platform/touchscreen/setup.json`. On first use
it imports a saved `first_run_complete = true` preference. Restart setup clears
completion. A fresh installation without either record opens the wizard.


### Slow responses and connection recovery

The backend logs slow snapshots (over 0.5 seconds), at most once per 30 seconds
per client. Each entry includes wall time, CPU time, lock wait, snapshot creation,
encoding, sending and payload size. High wall time with little CPU time suggests
scheduling, lock or socket waits; high CPU time suggests expensive computation.
Stream reconnects and background refresh failures are logged separately.

Touchscreen history stays in backend RAM: up to 200 Status entries and 50 Error
entries, with independent limits and bounded pending notices. A bed soak adds one
Status entry when it starts, not one for each step of its countdown. Confirmed Klipper
restart completion clears Error entries and unread error notices while preserving
Status history. A non-ready-to-ready transition, a requested restart with an
observed disconnect/ready cycle, or a remote clock reset followed by ready
provides confirmation. Ordinary WebSocket and Moonraker-to-Klipper connection
retries preserve errors. If an external restart's startup is missed and its
identity is ambiguous, old errors remain available conservatively. Restarting
the touchscreen backend clears both in-memory histories; diagnostic log files
are separate.

Routine snapshots are sent at up to five updates per second; incoming commands
wake the socket loop immediately. A failed peripheral refresh does not invalidate
a healthy printer stream. Same-host reconnects retain cached settings while
refreshing them once after Klipper is ready; a remote clock reset still invalidates
the old configuration. Printer actions use fresh status and the cached settings
from the current Klipper connection. Once Klipper is ready and idle with fresh
configuration, the screen reapplies the saved Klipper idle timeout once per
startup. Restoration waits during printing, pauses and screen operations, and
retries failed commands. Ordinary stream reconnects do
not overwrite live timer changes. CFS refill is never restored automatically.
The Idle shutdown row shows the live printer value.

Display telemetry follows `action_policy.display_telemetry`: Move requests
coordinates only when its ready/idle control policy allows movement; Tune
requests speed, flow and offset only during an active print. Existing jog/home
operation locks do not suppress their own visible motion. Home retains print
progress, temperatures, CFS and fault state without subscribing to coordinates.
Unused print counters and SD file offsets are excluded. Availability caching
uses the policy's explicit input fields, so elapsed print time cannot rebuild it.

A demand change renews the complete Moonraker subscription. Its response is the
fresh page baseline; pending coordinates show a dash and movement/tuning controls
wait for their values. Leaving a page drops its samples, and late old-subscription
frames are filtered before copying/comparing. HTTP fallback requests the same
display fields. Command validation continues to query full current printer state.
See the [Moonraker subscription contract](https://moonraker.readthedocs.io/en/latest/external_api/printer/#subscribe-to-printer-object-status-updates).

Touch state is cancelled on connection transitions and input-event loss. A press
with no new input events for five seconds is cancelled without activating its
button. Device removal errors trigger bounded reopen attempts.

When diagnosing a running printer, start with read-only `/proc` CPU, RSS,
affinity and interrupt samples. Compare RSS over time before claiming a leak.
The UI and backend are not pinned to a CPU; Linux can schedule them on any CPU
allowed by their parent process. Their low nice priorities are retained. Check for
a busy core or interrupt load before changing priorities; do not alter the
printing stack as a diagnostic shortcut.

## CFS controls and reconnects

Native `box` status supplies the slot inventory and per-unit connectivity.
The touchscreen removes an offline unit from slot controls and print mapping
while leaving any other ready unit available. Track operation outcomes through
`box_api` and preserve the loaded path as reported by Klipper. Test first-time
discovery and physical reconnect separately from injected status updates.

See [K2 Unlocked integration](INTEGRATIONS.md) and the
[action mapping guide](ACTION-MAPPING.md).

### Live spool colours in the printer illustration

The build prepares a neutral base from the approved PNG. Four editable `assets/printer-spool-*.svg`
masks describe its spool surfaces; `assets/printer-spools.json` places the masks
on the prepared 400×286 canvas. `build_printer_layers.py` rasterizes small masks
and generates the C layout header. `build_assets.py` includes this step.

`src/printer_art.c` tints those cached masks from existing slot data. Empty or
offline slots are dark neutral; unknown colours are gray. The pictured unit
matches the Home shortcut: the unit loading/unloading, the feeding unit, or the
first available unit. Colour-only changes update existing masks and dots rather
than rebuilding Home. Printing continues to show the file thumbnail.

```sh
python3 developer-tools/build_printer_layers.py
python3 developer-tools/build_fixtures.py
sh developer-tools/preview.sh --case cfs-colours
sh developer-tools/preview.sh --case cfs-empty
```

For a reproducible local comparison, keep a host binary built before the change:

```sh
python3 developer-tools/benchmark_printer_layers.py --baseline /path/to/static-screen --output /tmp/spool-benchmark.json
```

The comparison alternates headless builds with the same fixture, prepared
artwork and scripted updates. It reports process CPU time and a
separate idle CPU/resident-memory sample. This measures local rendering cost, not printer latency.

The detached [bed screw suggestion engine](../features/bed_screw_adjust/README.md) has an offline
simulation runner under `features/bed_screw_adjust/verification/`. It stays pure; the [runtime coordinator](../features/bed_screw_adjust/INTEGRATION.md) now connects it to the
reviewed native wizard using typed service requests.

### Preview boot firmware

Run `sh developer-tools/preview.sh --case idle --page system` to see
**Settings → System → Boot firmware**. The preview uses synthetic data.
On a printer the touchscreen reads the saved default through K2 System
(`boot.get`). Selecting K2 Unlocked or Creality sends `boot.set` and shows
**Saving settings** until the service verifies the selection. The new
default takes effect on the next boot. Neither action restarts the printer.
The selector stays unavailable if K2 System cannot identify one installation
of each firmware. The question mark explains when the change takes effect and shows the guides address.

### Preview firmware updates

With a K2 Unlocked host build, open **Settings → System → Software updates** or launch a
fixture at the relevant state:

```sh
sh developer-tools/preview.sh --case software-settings
sh developer-tools/preview.sh --case software-manual
sh developer-tools/preview.sh --case software-available
sh developer-tools/preview.sh --case software-installed
sh developer-tools/preview.sh --case software-current
sh developer-tools/preview.sh --case software-check
sh developer-tools/preview.sh --case software-release
sh developer-tools/preview.sh --case software-printing
sh developer-tools/preview.sh --case software-notification
```

In **software-available**, open [Package updates](../screenshots/updates/package-review.png).
Tap a row with an arrow to read its [release notes](../screenshots/updates/package-notes.png).
Packages from one repository release share a row. Tap it to see each
affected service, its version change and the shared release notes. Different
release tags stay separate. A single update keeps its individual row.
Use the back arrow to return to the same list. **Update** installs the whole set,
including required dependencies. Close the simulator window to end the static preview.
On a printer, K2 System handles package updates through its general socket.
The refresh button checks packages and firmware together. The Software updates
row shows a box when packages are available and an up arrow for firmware.
Installed software and the update review use the same K2 service names.
Installed software shows the component release from the package-owned
`/usr/share/k2-unlocked/versions/<package>.json` when its APK version matches
the installed database. Older packages and missing or stale markers fall back
to the full APK version. Update review retains packaging revisions.

The touchscreen uses `packages.check` for the complete transaction and
`packages.start` for the reviewed package ID. It reads `packages.status`
every five seconds when idle and every second while updating. If the start
reply is lost, it resumes watching status without repeating the request.
The review lists version changes, new K2 packages from the configured feed
and required dependencies together. Automatic updates include new K2 packages too.
The automatic toggle calls `packages.automatic` and affects packages only.
The [Firmware release channel](../screenshots/updates/release-channel.png)
shows the exact selected preference, with the tester menu hidden by default.
For tester verification, tap the channel row ten times to open the
[channel picker](../screenshots/updates/release-channel-picker.png). Choose
Stable, Beta (includes Stable) or Alpha (includes Beta and Stable). The menu
relocks on a new touchscreen session.
Selecting a channel saves only the preference. Package updates stay on the
installed channel, and changing firmware channels requires explicit installation
of a newer full firmware release. An older release is never offered as a downgrade.
Run **software-channel-locked**, **software-channel** or
**software-channel-picker** to inspect these views.
The separate firmware check uses `firmware.check` on the K2 System socket
after startup, daily and on request. The touchscreen sends `firmware.install`
once after confirmation and follows `firmware.status` through the restart.
If the extruder sensor detects filament, **Go to Filament** opens the unload
controls. Confirmation waits for the sensor to report an empty path and any
filament change to finish. The full-screen update view blocks controls from
confirmation through download and restart. Run **software-release** to preview
the [confirmation](../screenshots/updates/firmware-confirmation.png) with an empty extruder.
It warns that a full update removes extra software and local system changes.
See the [filament prompt](../screenshots/updates/firmware-filament.png) and
[download screen](../screenshots/updates/firmware-download.png).
K2 System revalidates the selected signed offer before installation. Changing
the release preference invalidates the previous offer and requests a new check.

Deploy the matching K2 System package before this touchscreen build. On older
K2 System versions without the release-channel API the channel selection row
is not shown.
The renderer retains the update screen for up to 15 seconds during a backend
restart. While the renderer itself is stopped, the spinner cannot animate.
The first active update snapshot can display before Klipper is ready.
After a successful update, the [confirmation screen](../screenshots/updates/packages-updated.png)
says **You are all set!** and **Packages have been updated**.
Tap **OK** to return to Home.
If a restart or a service check is needed, read the instructions in
**Settings → System → Software updates**.

The firmware dialog groups release notes by
Markdown component headings such as `## Camera — v1.4.0`.

Each fixture uses example versions and keeps its interactions local. On the
printer, opening **Settings → Features** reads the Creality Bridge service status
and selected WebUI from K2 System. Opening **Creality Bridge** reads its status
again. The Bridge switch controls the service's running and boot states; the
WebUI selector changes the interface at the printer's default address. The
firmware must include `k2-creality-bridge` in K2 System's approved services.

### Preview USB log export

Run `sh developer-tools/preview.sh --case log-export` for the full-screen
**Collecting and saving logs** view. The real action uses K2 System's `usb.logs`
method with the selected drive ID. Deploy the matching K2 System service and
firmware containing `/usr/bin/k2-logs` before this touchscreen build.
