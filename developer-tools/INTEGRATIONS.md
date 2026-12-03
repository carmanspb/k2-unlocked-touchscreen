# Integration profiles

K2 Unlocked is the primary target: mainstream Klipper/Moonraker and the native
CFS API version 1. OpenKlipper compatibility is transitional; long-term support
is not expected. Do not add OpenKlipper macro aliases to the Unlocked config.

The LVGL UI, transport and safety policy are shared. `backend/integrations/`
owns printer command/status differences. Unlocked load/unload uses
`/printer/box/api/*`, backend-issued IDs and topology; ambiguous failures never
retry with a fresh ID. Bare legacy slot letters and unsupported legacy operations
are rejected. Renderer labels `1A`–`4D` map explicitly to native indices 0–15;
they are presentation identifiers, not printer commands. Standard Klipper fan control uses `SET_FAN_SPEED`, not vendor
`M106 P` channels. Belt tension and cutter calibration use the native commands
when their Klipper configuration is present. Legacy calibration-result and
power-loss recovery operations are unavailable in the Unlocked profile.

## Selecting the integration

The switch is the build option `--integration unlocked|openklipper`. Unlocked is
the default. The package records the choice in `integration.json`; the backend
selects its adapter once at startup, with no automatic fallback or background
detection. A conflicting configuration is rejected before issuing commands.

Platform operations live in two files:

- `backend/integrations/unlocked.py`: mainstream Klipper commands, native CFS API
  requests, native subscriptions and status normalization.
- `backend/integrations/openklipper.py`: OpenKlipper filament commands,
  calibration commands and vendor fan channels.

The shared service validates temperatures, motion, operation conflicts and user
confirmation before dispatching. Common Moonraker transport stays shared; the
adapters own differences in operations and subscriptions. Unsupported native
operations fail rather than invoking an OpenKlipper macro.

For source runs, select either profile explicitly:

```ini
[integration]
profile: unlocked
```

Use `profile: openklipper` for the legacy configuration. Packaged installations
must use the matching package; editing the setting cannot convert a package.
There is no live switch during an operation.

The interface was originally developed and used with K2 OpenKlipper. Its
[pre-migration source snapshot](https://github.com/carmanspb/k2-unlocked-touchscreen/tree/36c2cacb7533d78ae8c162f6670c875033c3c09d)
ships ARM bundle `0.4.25-alpha.1+native.2e66e29797ae`. Use that as the historical
reference when testing compatibility. Current profile tests exercise command
routing and failure handling without a printer; they do not establish current
hardware compatibility.

Native mapped printing uses the backend's atomic `BOX_PRINT_START` operation,
which validates the file and live slot mapping together before starting it.
An external-spool print with no CFS uses standard Moonraker print startup.
Native status comes from `box`/`box_api` subscriptions; legacy CFS discovery
polling is disabled for this profile. Native RFID policy remains backend-owned;
saved legacy RFID preferences cannot trigger OpenKlipper reads or slot writes.

## Build

From the touchscreen repository:

```sh
sh developer-tools/build.sh host
sh developer-tools/build.sh arm
sh developer-tools/build.sh arm --integration openklipper --integration-root <OPENKLIPPER_CHECKOUT>
```

The default build has screw adjustment OFF. Its source, numerical tests and
fixtures remain in `features/bed_screw_adjust/`; its UI and runtime module are
excluded. To build the experimental desktop preview explicitly:

```sh
sh developer-tools/build.sh host --experimental-bed-screws
SCREEN_BINARY=out/host-experimental/openklipper-screen python -m unittest discover -s tests -p test_bed_screw_adjust.py
```

Experimental probe orchestration is not ported to native Unlocked probing and
must not be advertised as available there. OpenKlipper experimental ARM builds
can opt in with `--experimental-bed-screws`.

## Packages and installation

Unlocked packages use the component `VERSION`; they do not depend on an
OpenKlipper installer checkout. Regular output is `precompiled/armv7/`.
Unlocked also produces `out/packages/unlocked/touchscreen-rootfs.tar.gz`,
with a root-filesystem tree under `usr/share/k2-unlocked-touchscreen/`.
OpenKlipper output is `out/packages/openklipper/armv7/`. Both carry a profile,
contract version, feature flags and checksummed runtime files. Configuration
must agree with the packaged integration profile; unknown targets are rejected.

The OpenKlipper installer rejects Unlocked packages. Use its matching compatibility
package explicitly. Unlocked's distribution owns installation, service management,
component pins and rollback. Stage the Unlocked runtime under its distribution-
selected application directory and its sample config at the selected config path;
`start.sh` is foreground and does not stop vendor services. It is not a firmware
installer. The distribution must supply the approved package and service wiring.

The existing source-run config format remains a legacy OpenKlipper client when
no profile is declared. New Unlocked configurations declare:

```ini
[integration]
profile: unlocked
```

No idle discovery or command translation loop is added. The installed profile is
selected once. Runtime backend capability checks still protect every operation.
Keep host/ARM architecture selection separate from integration selection.

## Migration boundary

The renderer's existing slot DTO is populated from native `box` status; those
internal field names do not cause requests for OpenKlipper printer objects.
Native load/unload uses the shared API. Slot metadata editing, legacy recovery
and legacy calibration-result controls are disabled until their native UI
contracts are implemented; this does not replace the native CFS owner's policy.
Do not treat this migration as a complete native CFS UI port.

The PR package workflow runs trusted validation code from `main`. Profile-aware
validation and conditional dependency setup landed in #28. Native artifacts
remain development packages until distribution integration and hardware
verification are complete.

### Verification in this change

- Regular host build: 625 tests passed, with 41 experimental-only UI tests skipped.
- Explicit experimental host: all 133 feature tests passed.
- Profile tests cover identity mismatch, no legacy macro fallback, native CFS
  IDs/topology and error handling, subscription-driven completion without polling,
  native subscriptions and mainline backlight IO.
- No live printer operations were run. Native installation and full hardware
  feature parity require distribution integration and hardware validation.

### K2 Unlocked action routing

The ARM build embeds `integration-profiles/unlocked.json` as
`integration.json`. Firmware assembly installs it with the touchscreen.
The backend resolves stable action IDs to G-code or Moonraker routes from
the versioned profile. Keep user-input validation, motion and print guards,
and native CFS request handling in the backend. Use explicit unsupported
entries for interfaces that the installed backend cannot provide.

The Unlocked package omits the OpenKlipper adapter. The compatibility
package is selected explicitly and is built separately. The native CFS
adapter uses the live status of each unit to remove its offline slots from
controls and print mapping while retaining the current filament-path state.
