# Error logs

Errors appear when they need attention. Open **Settings → System → Logs** to read recent errors later.

The touchscreen keeps the latest 50 errors in memory. A confirmed Klipper
restart clears the Error log once printer control is ready again. A failed
restart or an ordinary connection retry keeps the errors available.

Restarting the touchscreen backend clears its in-memory logs. Printer and
service diagnostic log files are separate.

![Recent errors](images/errors.png)

Connect a USB drive and choose **Export logs to USB** to save a ZIP containing
all log groups from the firmware's `k2-logs` collector. The touchscreen checks
that the drive is mounted, then shows **Collecting and saving logs** until the
export finishes. Keep the drive connected until saving finishes. During a print
or a printer alert, progress appears in the sidebar so print controls and
alerts stay visible.

![Collecting and saving logs](../../screenshots/log-export.png)

The completion dialog shows the saved filename. Eject the drive through
**Settings → Storage → USB** before removing it. A failed export shows an error
and can be retried. Collection streams directly to USB, leaving no scratch
archive on printer storage; incomplete USB output is removed on failure.

This feature requires K2 System with `usb.logs` and firmware containing
`/usr/bin/k2-logs`. It works even when Klipper is unavailable. Archives contain
original logs; review them for private information before sharing.
