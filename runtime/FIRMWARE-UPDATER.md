# Touchscreen software updates

Open **Settings → System → Software updates**. The touchscreen displays offers from the local updater. The updater owns discovery, compatibility checks, package operations and firmware installation.

## Installed software

Opening the submenu refreshes the running system's inventory. Read the K2 Unlocked image version from `/etc/k2-unlocked/firmware-version` when present, Platform and Alpine versions from OS release data, and the kernel from `uname`. List installed `k2-*` packages and their full versions from `/lib/apk/db/installed`. A missing image label appears as unavailable. Browsing the inventory works offline.

## Discovery and notifications

The firmware updater checks 30 seconds after the touchscreen backend starts,
every 12 hours after a successful check, and on manual request. Checks
continue during active prints. Installation requires an idle printer.
A failed scheduled check retries after 5 minutes. Check the installed Platform's
compatible package feed and eligible signed full firmware releases
independently. The installed channel determines the APK feed. **Firmware
release channel** displays the selected channel. The optional tester menu
controls which newer firmware versions are offered: Stable
(Stable only), Beta (Beta and Stable), or Alpha (all three). Choosing a
channel does not change the installed feed or install firmware. A channel
change requires explicit installation of a newer full image, with no
downgrade. The updater preserves the preference through firmware upgrades.

On startup after firmware installation, the backend creates
`/mnt/UDISK/.k2-unlocked/printer_data/config/k2-unlocked-services/updater.cfg`
if it is missing. To change the automatic firmware check schedule, edit the
file and restart `k2-touchscreen-backend` or reboot the printer. Firmware
installations preserve the existing file.

```ini
[firmware]
startup_delay_seconds = 30
check_interval_seconds = 43200
retry_interval_seconds = 300
```

Use whole seconds. The startup delay can be zero. The recurring and retry
intervals must be positive. Missing or invalid values use their defaults.

- **Update packages automatically** applies compatible updates while idle. APK resolves new and installed K2 packages and their required dependencies together. Tap **Update** to apply the whole transaction.
- For Stable-to-Stable, offer full firmware only when a newer image changes Platform, kernel or Alpine. Cross-channel upgrades and newer testing images require full firmware. Supply the K2 Unlocked release notes as plain text for **View update**.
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
| `firmware.channel.get` | Read the installed and preferred release channels without a network check. |
| `firmware.channel.set` | Save the preferred `channel`; does not change the installed feed or install firmware. |
| `firmware.check` | Select the highest eligible newer signed release using the preferred channel and installed version. |
| `firmware.install` | Send the reviewed `release_id` and explicit confirmation. |
| `firmware.status` | Follow the installed and preferred channel, download, restart and boot confirmation. |

An empty installed version marks a new package or dependency. If the plan
changes, the user needs to review it again. If the connection drops during
installation, check status before taking any further action. Never replay a
start request automatically.
