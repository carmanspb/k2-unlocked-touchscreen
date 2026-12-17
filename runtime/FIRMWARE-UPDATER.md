# Touchscreen software updates

Open **Settings → System → Software updates**. The touchscreen displays offers from the local updater. The updater owns discovery, compatibility checks, package operations and firmware installation.

## Installed software

Opening the submenu refreshes the running system's inventory. Read the K2 Unlocked image version from `/etc/k2-unlocked/firmware-version` when present, Platform and Alpine versions from OS release data, and the kernel from `uname`. List installed `k2-*` packages and their full versions from `/lib/apk/db/installed`. A missing image label appears as unavailable. Browsing the inventory works offline.

## Discovery and notifications

The updater checks after networking comes up at startup, every 24 hours and on manual request. Check the installed Platform's compatible feed and the latest published K2 Unlocked firmware for the selected channel independently.

- **Update packages automatically** applies compatible updates while idle. APK resolves the installed packages and their required dependencies together. The touchscreen lists the changes with one **Update all** button. Unrelated optional apps stay outside this transaction.
- Offer full firmware only when a newer image changes Platform or kernel. Use its published versions for this decision. Supply the K2 Unlocked release notes as plain text for **View update**.
- The idle Home screen shows the firmware notice once per release, even with the toggle off. The touchscreen saves the displayed release ID in its preferences. **Later** leaves the update available in Settings. Installation requires explicit confirmation.

## Local socket

The updater serves authorized clients on `/run/k2-unlocked/update/updater.sock`. Exchange newline-delimited UTF-8 JSON objects up to 64 KiB. Commands return `{"ok":true}` on acceptance or `{"ok":false,"error":"..."}` on rejection.

| Action | Contract |
| --- | --- |
| `subscribe` | Send complete state immediately and on each change. Reconnect after a disconnect. |
| `check` | Refresh both sources, publish state and return `release`, `package_id` and `packages` with the reply. |
| `set_automatic` | Persist boolean `enabled` for package updates and their dependencies. |
| `update_packages` | Apply the whole reviewed transaction identified by `package_id`. |
| `install` | Install the confirmed firmware identified by `release_id`. |

Example subscription message, formatted for readability.

```json
{
  "type": "state",
  "automatic": false,
  "release": {"id": "fw-1.5.0", "version": "1.5.0"},
  "package_id": "set-3",
  "packages": [
    {"name": "Camera", "installed": "1.3.0-r2", "version": "1.4.0-r0"},
    {"name": "Camera Support", "installed": "", "version": "1.0.0-r0"}
  ]
}
```

Use `release: null` and `packages: []` when current. Omit `package_id` when there are no package changes. An empty `installed` string marks a required addition. Change `package_id` whenever the resolved transaction changes, including dependencies. Reject stale IDs and return the new plan for review. IDs must be stable, unique strings up to 128 characters and change when the offer changes. Before advertising firmware, atomically publish `/run/k2-unlocked/update/available.json` containing `{"release":{"id":"...","version":"...","notes":"..."}}`. The screen checks the ID before showing the notes.

The updater must recheck the selected ID, compatibility and printer idle state before installing. While busy, publish a nonempty `stage` with optional `message` and `percent` (0–100). Clear the stage and refresh offers when finished. The screen clears offers if the socket disconnects.
