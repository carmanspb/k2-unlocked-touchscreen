# Recorded verification runs

All runs below are offline simulations, reproduced after moving the feature into
its own directory. No printer commands or physical adjustments were performed.

| Run set | Runs | Inputs |
|---|---:|---|
| Baseline | 35 | Stored 9 × 9 synthetic meshes; seed 7 |
| Multiple seeds and sizes | 105 | Seeds 7–9; synthetic 260/300/350 mm geometries |

Both sets passed the simulator's improvement, stopping and iteration checks.
Details are in [baseline-summary.json](baseline-summary.json) and
[multi-seed-summary.json](multi-seed-summary.json), including source hashes.

## Representative results

| Case | Initial → final physical range | Outcome |
|---|---:|---|
| Diagonal tilt | 0.560 → 0.010 mm | Improved in 5 requested adjustments |
| Tilted bowl | 0.630 → 0.285 mm | Tilt improved; curvature remained |
| Adjustable saddle | 0.400 → 0.005 mm | Improved with known synthetic response |
| Four fixed corner peaks | 0.240 → 0.240 mm | No unnecessary turn requested |
| Wrong direction | 0.560 → 0.786 mm | Stopped after one attempted adjustment |
| Fixed saddle, optional trial | 0.400 → 0.415 mm | Worsening detected; stopped for review |
| Smooth sensor bias | 0.000 → 0.570 mm | Known observability failure, explicitly reported |

These numbers describe the simulator's physical surface, not only the planner's
prediction. A successful numerical check does not validate real screw mechanics,
probe accuracy or clearance. The previous implementation passed 467 regression
tests. After relocation, **470 regression tests passed**, including 3 new layout,
installed-import and test-data checks. The native build also passed.

## Preparation and navigation follow-up

499 regression tests passed. Coverage includes loaded-CFS unloading, manual-unload
warnings, unavailable sensors, bed-only 90/600-second soak, one post-soak tilt,
Z50 heating park, Z150 cancellation with heaters off, hidden calibration sidebar,
and live preparation checklist rendering. Host, ARM and feature-disabled builds
passed. A captured 625-point mesh produced its initial feature-check decision in
0.006 seconds on the development host; this is not a printer timing measurement.

## Full-width layout follow-up

500 regression tests passed. Wizard panels now use 768 pixels with 16-pixel outer
margins. Fonts and icons retain native sizes, footer buttons align, and the square
bed schematic stays square. Geometry checks cover touch-target separation,
rotation-arrow containment, mesh-axis margins, and full-width footer edges.
Preparation separates Z align, Check bed clearance, and Mesh bed.

## Shared status layout cleanup

502 regression tests passed. Preview and live preparation/checking lists have
pixel-level parity coverage. All progress screens use the same renderer; only
the bed heat-soak countdown appears below the list. The activity bar remains
animated. Old badge-style status layouts, unused heading helpers, and obsolete
preview aliases were removed. Local/broader measurement prompts share the same
list layout and retain their required action buttons.

## Fresh-mesh Cartographer adjustment flow

509 tests passed. New cases verify no redundant contact round before a Cartographer
turn, distinct preparation versus adjustment stages, full-surface verification
without fabricated mixed-sensor deltas, actual parked-temperature drift detection,
and preliminary checks at the four support coordinates plus a center reference.
Native wording previews were rendered before deployment.

## Live-guidance and verification-flow follow-up

512 regression tests passed; host and ARM builds passed. Smooth monotonic knob
movement no longer triggers the noise-settling prompt. Persistent jitter uses
settling hysteresis, and guidance changes require sustained readings. Safety
clearance checks remain immediate.

Check now starts the required local checks or broader mesh directly, using the
shared checklist throughout. The extra measurement confirmation screens and
commands were removed. A no-verified-progress stop opens measured results rather
than a printer-error screen. The observed live range was 0.303002 → 0.298747 mm;
that change is below the confidence threshold and is not verified improvement.
These follow-up changes have been tested offline, not yet deployed or physically
validated.

## Flow audit and production-screen cleanup

515 tests passed through normal repository discovery, including 115 feature
tests. Host and ARM builds passed. The ARM binary was checked for absence of
preview-only screens and the removed measurement-confirmation labels. Regression
checks cover Cartographer's fresh-mesh path without paired contact rounds, no
obsolete settling/confirmation states, no extra mesh on Finish, clearance before
travel, skipping already-reached coordinates, and measured results after a
worsened trial. This audit used fake printer IO; no live motion or deployment
was performed.

## Cancellation, measurement labels and Next gating

543 tests passed in normal repository discovery. After the final disabled-button
style update, all 18 native runtime UI tests also passed. Host and ARM builds
passed. A blocking fake nozzle-cleaning command verifies cancellation stays
visible, prevents subsequent preparation/meshing, then turns heaters off, parks
at Z150 and releases the session after that command returns. Native snapshots
verify return to Calibration only after cleanup acknowledgement.

Cartographer Next is disabled until accepted live guidance, with service-side
enforcement; temperature drift revokes acceptance. PR Touch retains manual Next.
Initial and final panels say Initial measurements and Measured changes; refinement
says Calculating next adjustment. These changes have not been tested on the live
printer or deployed. Cancellation does not forcibly interrupt a running firmware
macro; it waits for that command to finish before cleanup.

## Calibration navigation follow-up

545 tests passed through normal discovery. Host, ARM and feature-disabled builds
passed. Other calibration procedures retain sidebar navigation and activity
indication. Bed Screw Adjust and Save configuration are bound to backend
availability, disable during calibration, and re-enable when it finishes. Native
UI coverage checks both disabled actions and re-enabling; policy coverage includes
homing, tilt, mesh, shaping, belt, cutter, calibration saving and the screw wizard.
Only the Bed Screw wizard retains its navigation lock. Not deployed or live tested.

## Sensor setup, temperatures and PR Touch replay

557 tests passed in normal repository discovery. The final 133 feature tests
also passed after extending the temperature-limit assertions. Host, ARM and
feature-disabled builds passed. Coverage includes managed automatic selection,
manual selection for other Cartographer installations, local bounded temperature
edits, rejection before worker creation, and one shared OK dialog returning to
Calibration without a duplicate fault notice.

Read-only inspection of a stopped PR Touch run found a raw 9 × 9 mesh and zero
configured probe XY/G-code offsets. At (5,47.5) and (5,5), raw mesh difference
was +0.015000 mm. The feature was rechecked at 0.063897 and 0.071397 mm; its
neighbour measured 0.081397 mm. Using only the first feature reading produced a
0.032500 mm disagreement, marginally exceeding the 0.030000 mm threshold. Using
both readings gives 0.028750 mm. Interpolation was not involved.

The stored `data/prtouch-feature-recheck.json` reproduces the boundary case on a synthetic surface. Local validation
now combines both feature readings and repeats a discrepant neighbour before
rejecting the raw mesh, preserving the original tolerance. Tests also verify
that persistent disagreement still stops. No new live probe or motion test was
performed, so full physical-session validation remains outstanding. Not deployed.
