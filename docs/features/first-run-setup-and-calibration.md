# First-run setup and calibration

First-run setup guides you through connecting to the network, choosing software features, selecting installed hardware, and calibrating the printer.

## Welcome

![First-run welcome](images/first-run-latest.png)

## Network connection

Choose your Wi-Fi network or tap **Skip** to continue to software features.

![First-run network selection](images/first-run-network.png)

## Software features

The wizard starts checking your settings on the welcome screen. You can use each control as soon as its check finishes. Choose Fluidd or Mainsail and review the switches. Tap **?** next to a feature for details.

![Software features during setup](images/first-run-features.png)

Tap **Continue** to apply your changes together. If a change fails, review the settings shown before trying again. Other changes may have succeeded.

![Applying software settings](images/first-run-applying.png)

If you enable Creality Bridge, register it later in [Software settings](software-settings.md). Changes made in Software settings take effect immediately.

## Installed hardware

Select the modifications fitted to your printer. Confirm the settings before calibration and make sure the chamber is empty.

![First-run hardware selection](images/first-run-hardware.png)

## Calibration

The timeline shows the current step and marks completed checks. Available steps depend on the printer configuration; Z alignment appears when configured.

### Home axes

![Homing during initial calibration](images/first-run-calibration-home.png)

### Cutter calibration

![Cutter calibration](images/first-run-calibration-cutter.png)

### Nozzle PID calibration

![Nozzle heater calibration](images/first-run-calibration-nozzle-pid.png)

### Bed heat check

![Bed heating check](images/first-run-calibration-bed-heat.png)

### Input shaping

![Input shaping calibration](images/first-run-calibration-input-shaping.png)

## Save and reconnect

The wizard saves the measured settings and waits for Klipper to restart. Any failed checks are flagged before you continue.

![Saving calibration settings](images/first-run-saving.png)

![Waiting for Klipper to reconnect](images/first-run-reconnecting.png)
