# Features

Choose [Fluidd or Mainsail](fluidd-and-mainsail.md) for the printer’s default web address. You can also manage SSH, Creality Bridge and available detection controls.

![Features](images/software.png)

## Creality Cloud registration

Turn on **Creality Bridge** and tap **Register with Creality Cloud**.
You can leave **Creality Cloud** off. The printer tries to turn it on
automatically after registration.

![Registration confirmation](images/cloud-confirmation.png)

Tap **OK** to return to Creality Bridge. If Cloud access failed to start,
the printer keeps its registration.

![Creality Bridge after registration](images/cloud-registered.png)

## Print Watch

Open **Features → Print Watch** for **Foreign object detection**,
**Failed print detection**, and **Extrusion failure detection**. Turn on
Extrusion failure detection to monitor prints that use CFS. A suspected
shortfall pauses the job and opens **Filament may not be extruding**.
Check the nozzle and extruder before choosing **Continue print** or
**Cancel print**.

Before starting an update, the printer automatically saves pending calibration and
configuration changes without restarting Klipper after you press **Update**.
If saving fails, the update stops and the existing popup explains why and what
to check. Other conditions that block installation, such
as printing, homing, and filament changes, use the same popup with a specific
reason. The update itself may still restart services as needed.

Package updates can run while Klipper is unavailable or its motors are still
starting. When current printer status is available, a known print, paused print,
print error, homing move, calibration, or filament change stops installation and
is explained in the existing popup after pressing **Update**.
