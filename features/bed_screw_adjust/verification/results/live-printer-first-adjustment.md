# Bed Screw Adjust: live verification

2026-11-27 · K2 Plus · Cartographer selected · normal 90-second bed soak.

The deployed wizard was run from preparation to the first manual screw prompt.
No screw was turned and no Check/Finish action was sent after the prompt.
The backend remains active for the user to continue.

## Observed behavior

- XYZ homed once because the firmware restart had cleared homing.
- Nozzle cleaning ran once; the bed parked at Z50 during the soak.
- Z tilt ran once after the soak, followed by one G28 Z reference refresh.
- Initial PR Touch checks covered center + four screw coordinates, with a repeated center reference.
- One 25×25 Cartographer mesh was acquired.
- Zero PR Touch contact probes were issued after the fresh mesh.
- Initial mesh review to ready-for-turn guidance took 10.8 seconds.
- The ready prompt was Front-left knob, clockwise, about 1/16 turn.
- The parked live reading remained available during the one-minute wait sample; the previous calibration-temperature warning did not appear.
- Bed/nozzle targets remained 50°C / 140°C, as required while the user adjusts.

Initial contact checks still used conservative Z10 clearance and took roughly 17 seconds per contact. This remaining delay was measured, not eliminated by changing probe tuning.

Physical adjustment response and the remaining user-driven verification steps have not yet been validated in this run. The 0.019 mm predicted first-step range reduction is a model prediction, not a verified improvement.

## CPU/load observations

The printer has two CPU cores. Service and screen percentages below use 100% = one core; system utilization covers both cores. Samples were taken every five seconds. Deployment/restart samples were excluded from the idle baseline. The baseline was the inactive wizard before this run; these are observational figures, not a controlled feature-disabled benchmark. The temporary monitor ran in both periods and has stopped.

| Phase | Samples | Service CPU | Screen CPU | Whole-system CPU | Mean 1-minute load |
| --- | ---: | ---: | ---: | ---: | ---: |
| Idle baseline | 27 | 9.9% | 1.9% | 25.3% | 1.67 |
| Other preparation | 67 | 15.5% | 3.1% | 32.5% | 1.59 |
| Bed soak | 18 | 19.9% | 5.8% | 39.8% | 1.72 |
| Cartographer mesh | 16 | 23.7% | 4.0% | 71.8% | 2.37 |
| Parking / starting live guidance | 2 | 31.4% | 4.8% | 46.8% | 3.21 |
| Waiting with live guidance | 13 | 11.6% | 7.7% | 34.9% | 2.69 |

Load average is not CPU utilization and lags short phases. The mesh phase's whole-system load includes Klipper/Cartographer and Moonraker work, not only touchscreen processes. The one-minute load peaked at about 3.3 during the mesh-to-guidance transition. No printing workload was tested.

## Validation

509 regression tests passed; the updated feature subset and package checks passed.
The ARM bundle was validated and checked for personal build paths before deployment.
Read-only console evidence confirms the command counts and retained manual prompt.
