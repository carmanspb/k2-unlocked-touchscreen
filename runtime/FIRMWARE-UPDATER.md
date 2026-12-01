# Touchscreen firmware-updater interface

This interface is enabled only in the K2 Unlocked integration.

The native backend reads `/etc/k2-unlocked/firmware-version` and
`/etc/k2-unlocked/firmware-components.json` once at startup. Assembly writes
the first file as plain text and the second as a JSON object mapping installed
component IDs to versions. Older images can omit the component inventory.
The screen provides the available local version information in that case.

The updater owns `/run/k2-unlocked/update/updater.sock`. It must grant access
only to authorized local clients, including the touchscreen service account.
Messages are UTF-8 JSON objects delimited by newlines, up to 64 KiB. Each
connection starts with a request:

| Action | Request fields | Reply |
| --- | --- | --- |
| `subscribe` | — | A complete `{"type":"state", ...}` object immediately and when state changes. The connection stays open. |
| `set_automatic` | Boolean `enabled` | `{"ok":true}`; publish the new state after persisting the preference. |
| `check` | — | `{"ok":true,"release":null}` when current, or `release` with `id` and `version`. |
| `install` | String `release_id` | `{"ok":true}` on acceptance after checking the candidate and printer state. Report progress in subscription state. |

A rejected command returns `{"ok":false,"error":"..."}`. Command connections
close after one reply. Subscription state supports `automatic`, optional
`bridge_enabled`, `release` (null or `{id, version}`), and optional progress
fields `stage`, `message` and `percent` (integer 0–100). Release IDs are
stable strings of up to 128 characters.

Before reporting a release through a check or subscription, publish
`/run/k2-unlocked/update/available.json` atomically with
`{"release":{"id":"...","version":"...","notes":"..."}}`. The notes contain
plain-text, user-facing release details. The touchscreen reads the file on
request and verifies the release ID. A successful check opens the requested
result when there is a release. For an automatically discovered release, the
screen requests the same details when it is ready to show the release dialog
on an idle printer. The touchscreen handles its own idle gate;
the updater must independently recheck printer state and reject a stale
release ID before accepting installation.

The screen's subscription has no periodic status-file reads. If the socket
disconnects, the backend retries later and discards the stale availability.
The updater decides when to perform scheduled checks; the touchscreen's
automatic switch never authorizes installation.
