# Status history

Tap the status message or history icon to see what the printer did recently, including homing, calibration and filament changes.

Printer messages come from Klipper's shared display status, also used by Fluidd
and Mainsail. The touchscreen records changes to that message without adding
print-state entries or success messages for homing, calibration, filament moves,
or print commands. Settings changes and file-operation confirmations remain in
the log. Failed requests still report their errors.

The touchscreen keeps the latest 200 status messages in memory, separately
from its Error log. Klipper restarts preserve this history; restarting the
touchscreen backend clears it.

![Recent printer status messages](images/history.png)
