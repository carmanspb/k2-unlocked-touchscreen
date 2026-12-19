# First-run setup and calibration

First-run setup guides you through connecting to the network, choosing software and experimental features, selecting installed hardware, and calibrating the printer.

## Welcome

![First-run welcome](images/first-run-latest.png)

## Network connection

Choose your Wi-Fi network or tap **Skip** to continue to software features.

![First-run network selection](images/first-run-network.png)

## Software features

The wizard starts checking your settings on the welcome screen. You can use each control as soon as its check finishes. Choose Fluidd or Mainsail and review the switches. Turn on **Time-lapse** to record videos of your prints with the printer camera. Tap **?** next to a feature for details.

![Software features during setup](images/first-run-features.png)

Tap **Continue** to review the experimental features. If you enable Creality Bridge, register it later in [Features](software-settings.md).

## Experimental features

Review **Foreign object detection**, **Failed print detection**, and
**Extrusion failure detection**. The first two use the printer camera.
Extrusion failure detection requires a qualified CFS encoder and pauses a print
when it detects a sustained shortfall. Tap **?** beside each feature for details.

![Experimental detection options during setup](images/first-run-experimental.png)

## Installed hardware

Select the modifications fitted to your printer. Tap **Confirm**, check that the chamber is empty, and confirm the prompt. The wizard applies the software, experimental, and hardware choices at this point. Hardware changes use one Klipper restart for the batch.

![First-run hardware selection](images/first-run-hardware.png)

![Applying first-run settings](images/first-run-applying.png)

If a setting fails, review the current settings before retrying. Some changes may already have taken effect.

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
