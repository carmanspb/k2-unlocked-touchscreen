# Offline verification

These scripts test the suggestion engine without contacting a printer. The
simulated bed response is separate from the response assumed by the planner.

## Run it

From the repository root:

```sh
python features/bed_screw_adjust/verification/run_simulations.py --output /tmp/bed-screw-check
python -m unittest discover -s tests -v
```

Tests live in `verification/tests/` within this feature. The main command
`python -m unittest discover -s tests` automatically includes them through a
small discovery hook. No separate test command is required. For a feature-only run:

```sh
python -m unittest discover -s tests -p 'test_bed_screw_adjust.py' -v
```

The existing developer-tools command still works:

```sh
python developer-tools/screw-simulations/run.py --output /tmp/bed-screw-check
```

Both commands use the same simulator. Add `--seeds 3` for repeated noise seeds.
Matplotlib is optional for graphs; the solver and numerical verification use the
Python standard library.

## Included inputs

- [scenarios.json](data/scenarios.json): 35 shape, sensor and adjustment scenarios.
- [baseline-meshes.json](data/baseline-meshes.json): raw synthetic starting meshes
  and noisy observations on a 9 × 9 grid, with their XY coordinates. The baseline
  simulator runs consume these stored surfaces. Other grid sizes are generated.

Shapes include tilt, bowl, dome, trough, fixed/adjustable saddle, corner peaks,
edge lips and local bumps. Other cases cover noise, drift, biased sensors,
inaccurate turns, wrong direction/knob, stuck supports, unexpected flex and
explicit exploratory trials. Coordinates and response models are synthetic,
not measured hardware profiles.

## What is checked

The runner exits with an error if expected improvement, stopping, or bounded
iteration checks fail. Unit tests additionally check state reuse, stale actions,
coordinate/sign invariance, uncertainty, trial handling and packaging/imports.

Fixed curvature must not trigger endless corrections. Wrong/no response must stop
for review. Local checks must not become a claim of verified overall improvement.
A smooth sensor bias is deliberately retained as a negative control: the physical
bed can worsen while the sensed mesh improves. Passing this test means recording
that limitation honestly, not claiming to solve it.

## Recorded runs

[Run summary](results/README.md) describes the outcomes. JSON summaries retain
per-case ranges, number of requested adjustments, stop reasons, seeds, geometry,
and the hashes of the tested solver and runner. Full traces and optional graphs
are generated in the chosen output directory; they are not required at runtime.

The PR Touch recheck fixture contains a synthetic regression mesh and the readings that
triggered a marginal local-check rejection. It contains no printer identity or
connection details. Other shape/response fixtures are synthetic.
