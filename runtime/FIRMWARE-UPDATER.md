# Touchscreen software updates

Open **Settings → System → Software updates**. The touchscreen displays offers from the local updater. The updater owns discovery, compatibility checks, package operations and firmware installation.

## Installed software

Opening the submenu refreshes the running system's inventory. Read the K2 Unlocked image version from `/etc/k2-unlocked/firmware-version` when present, Platform and Alpine versions from OS release data, and the kernel from `uname`. List installed `k2-*` packages and their full versions from `/lib/apk/db/installed`. A missing image label appears as unavailable. Browsing the inventory works offline.

## Discovery and notifications

The updater checks after networking comes up at startup, every 24 hours and on manual request. Check the installed Platform's compatible feed and the latest published K2 Unlocked firmware for the selected channel independently.

- **Update packages automatically** applies compatible updates while idle. APK resolves new and installed K2 packages and their required dependencies together. Tap **Update** to apply the whole transaction.
- Offer full firmware only when a newer image changes Platform or kernel. Use its published versions for this decision. Supply the K2 Unlocked release notes as plain text for **View update**.
- The idle Home screen shows the firmware notice once per release, even with the toggle off. The touchscreen saves the displayed release ID in its preferences. **Later** leaves the update available in Settings. Installation requires explicit confirmation.

## K2 System socket

The backend uses the local System API at `/run/k2-unlocked/system.sock`.
The screen sends a reviewed ID. K2 System selects the feed and verifies the files.

| Method | Purpose |
| --- | --- |
| `packages.check` | Refresh the signed feed and return the full package plan. |
| `packages.automatic` | Save the package-only preference in `enabled`. |
| `packages.start` | Apply the transaction identified by `package_id`. |
| `packages.status` | Recover package progress and the result after a restart. |
| `firmware.check` | Read the signed release for this channel and compare the Platform and kernel. |
| `firmware.install` | Send the reviewed `release_id` and explicit confirmation. |
| `firmware.status` | Follow the download, restart and boot confirmation. |

An empty installed version marks a new package or dependency. If the plan
changes, the user needs to review it again. If the connection drops during
installation, check status before taking any further action. Never replay a
start request automatically.
