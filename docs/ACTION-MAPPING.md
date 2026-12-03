# Touchscreen action mapping

The screen sends an action request to its local Python backend. The backend
validates the inputs and printer state, then resolves stable action IDs through
the [K2 Unlocked JSON profile](../integration-profiles/unlocked.json). These IDs
identify printer operations independently of the buttons or pages that invoke them.

## Source, package and startup

The source profile lives at `integration-profiles/unlocked.json`. CMake copies
it to the build as `integration.json`. The ARM packager includes that file beside
the executable and Python backend. Developer Boot assembly validates and
installs the package with its profile. A source run reads the profile from the
repository. The installed runtime reads its packaged copy.

Both K2 Plus and K2 Pro use this profile. The runtime configuration provides the
Moonraker address under `[screen] moonraker`, and the printer's active Klipper
configuration supplies capabilities and limits. The backend validates the
package identity and action schema when starting.

## Entry types

`action_api_version` is currently `1`. Each entry in `actions` must have one
of the following forms:

| Entry | Meaning |
| --- | --- |
| `gcode` | A Klipper command or script with named substitutions. |
| `path` and `method` | A Moonraker endpoint under `/printer/`, `/server/`, or `/machine/`. Supported methods are `GET`, `POST`, and `DELETE`. Python builds the request body. |
| `unsupported` | A user-facing reason for an unavailable operation. No request is sent. |
| `requires` | An optional Klipper config section required by the mapped command, such as `z_tilt`. |

This excerpt uses existing entries:

```json
{
  "action_api_version": 1,
  "actions": {
    "motion.home": { "gcode": "G28{axes}" },
    "calibration.tilt": { "gcode": "Z_TILT_ADJUST", "requires": "z_tilt" },
    "print.start": { "path": "/printer/print/start", "method": "POST" },
    "files.delete": { "path": "/server/files/gcodes/{path}", "method": "DELETE" },
    "power_loss.resume": {
      "unsupported": "Unavailable with the installed K2 Unlocked printer API"
    }
  }
}
```

For Home X and Y, the backend validates the axis selection and passes
`axes=" X Y"` to `motion.home`. The resulting `G28 X Y` script goes through
Moonraker. For a file deletion the backend validates and encodes the filename
before substituting it into `files.delete`. The renderer never supplies a raw
G-code script or URL.

## Workflows and service boundaries

The [dispatcher](../backend/service.py) and [action policy](../backend/action_policy.py)
own input validation, confirmations, resource locks and printer readiness.
The [profile loader](../backend/integrations/action_profile.py) checks entry
shape and renders named substitutions. Substituted strings cannot contain line
breaks. The [native integration](../backend/integrations/unlocked.py) owns CFS
request IDs, topology, and result handling while using mapped Moonraker routes.

Cartographer and hardware configuration changes, Wi-Fi, and USB operations
currently use local backend handlers. Separate service APIs for those actions
are follow-up work. A future service mapping can name the service and operation,
with assembly providing the endpoint in runtime configuration. Version 1
implements G-code, Moonraker routes, and explicit unsupported entries.

## Change a mapping

1. Trace the screen request to its owning backend action and keep the existing
   safety checks.
2. Verify the target command or endpoint in the matching Klipper and Moonraker
   versions and check which printer configurations expose it.
3. Update the JSON entry and add or update a focused assertion in
   [the integration profile tests](../tests/test_integration_profiles.py).
4. Run the tests and rebuild the ARM bundle whenever the runtime profile changes.

```sh
python3 -m unittest discover -s tests -p 'test_integration_profiles.py' -v
```
