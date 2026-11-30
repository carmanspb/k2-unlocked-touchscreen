# Bed screw suggestion engine (offline development)

`features/bed_screw_adjust/solver.py` is a detached, standard-library Python module.
It is called by the on-demand `features/bed_screw_adjust/wizard.py` coordinator. The solver
itself performs no hardware IO, heating, probing, persistence, or UI work. The
fixture preview remains synthetic. See [the runtime integration](INTEGRATION.md)
for the service state machine and command sequencing.

## Objective and prediction

The objective is to reduce `max(z) - min(z)` across the complete measured grid.
Real, confirmed peaks remain in that objective. A common height offset has no
influence on the choice; tilt is not subtracted from the scored surface.

For each screw, the response is a column of full-grid height changes per signed
turn. A candidate surface is `current_z + sum(response_column * requested_turn)`.
A screw is never chosen merely because it is nearest the highest point.

The engine searches bounded one- and two-screw plans using signed 1/32, 1/16,
1/8, and 1/4 turn candidates. It executes only the first suggestion, includes the
conditional second step in `remaining_plan`, and recalculates after measurement.
The first step may not materially worsen the predicted range. Consequently some
physically feasible plans requiring a worse intermediate state will be missed.
This is deliberately a finite conservative search, not a global mechanical
optimum or an exact continuous minimax optimizer. Among nearly equal predictions,
prefer fewer adjustments, then less requested rotation.

Candidate benefit must exceed measurement uncertainty, accumulated estimate
uncertainty, and a whole-surface response-error allowance. Per-step predicted
rise, signed requested travel, absolute requested travel, action count, low-value
reversals, repeated requested settings, and stagnation have explicit limits. Limits are development defaults,
not validated hardware safety thresholds. They do not measure knob preload or
actual mechanical travel.

## Input contract

- `Surface`: complete rectangular grid of physical bed XY coordinates, raw
  measured Z values, a conservative per-point error bound, and a stability flag.
  NaNs, incomplete coverage, duplicates, and zero error bounds are rejected.
- Use the regular configured full-bed survey, with the same grid for full
  verification. No density reduction or silent edge cropping is performed.
- Sensor offsets must already be applied to XY. Values must use one consistent
  reference convention; do not mix Cartographer distances with absolute PR Touch
  Z readings. Interpolated display vertices are not extra observations.
- A new full survey invalidates old feature confirmations unless its adapter
  explicitly supplies confirmations that are still supported by measurements.
- `Profile`: actual support positions and the VERIFIED signed support travel for
  a clockwise turn. The caller owns view-direction/physical-knob mapping.
- `Response`: optionally provide externally validated whole-surface response
  columns and their conservative error bounds. Each column has its own validated
  flag. All columns must cover the same grid in the same order.
- Without a response profile, a least-squares rigid-plane approximation of the
  support motion is used. It accounts for support geometry but cannot predict
  arbitrary four-support flex, contact changes, or preload. Its shape is explicitly
  unvalidated, so every attempted adjustment requires full-surface verification.
- A truthful measured surface is a precondition. A stable smooth sensor bias
  cannot be distinguished from real tilt by this engine alone. Acquisition must
  establish probe calibration/reference validity, including cross-sensor checks
  where appropriate. The simulator includes this as an intentional negative case.

The solver has no embedded hardware geometry. The runtime adapter supplies
community reference geometry from `profiles.py`, or configured overrides.
Simulation geometry remains synthetic and must not be treated as hardware validation.

## Wizard/service integration contract

```python
from features.bed_screw_adjust.solver import Session, Surface, Profile, Screw

# After the adapter completes normal preparation, center/corner clearance checks,
# and the regular baseline mesh:
session = Session(surface, verified_hardware_profile, optional_response_profile)
decision = session.suggest()
```

Serialize a decision with `dataclasses.asdict(decision)` when an adapter is added.
A decision contains structured data, not UI wording or gcode:

- `adjust`: screw name, signed clockwise turns, action ID, expected full-grid
  delta, the predicted range AFTER THIS FIRST STEP, and verification-point indices.
  `remaining_plan` is conditional, not an instruction to execute both turns.
- `measure`: obtain the named diagnostic or a broader/full surface.
- `verify`: obtain a regular full mesh before continuing or finishing.
- `ready`: the last local adjustment check was accepted; call `suggest()` when
  ready to request the next suggestion. No next turn is implicitly issued.
- `complete`: no worthwhile improvement is justified within the search/model.
  This does not prove a globally optimal or physically flat bed.
- `stop`: a response, progress, or effort limit requires review.

`range_is_verified` distinguishes a full measured surface from a sparse-updated
estimate. A turn prediction itself is never verified improvement.

Calling `suggest()` repeatedly while a turn is pending returns the same action
ID. `observe()` rejects duplicate/stale action results and incomplete checks.
Do not request a new full survey while a suggested turn is unaccounted for:
finish its check first. Destroying/cancelling a session does not undo physical
adjustments.

### Local checks

Use `decision.check_indices`: current and predicted range endpoints, response
extrema, the grid center, and non-collinear perimeter anchors. There may be five
to nine contacts; the implementation prioritizes observability over claiming that
one or two contacts establish a whole-bed change. Scheduling/deduplication and
physical contact acquisition remain adapter responsibilities.

Before the user turns, the adapter must hold matching reference contact readings
or take the required pre-turn readings. After Next:

```python
result = session.observe(
    decision.action_id,
    {index: after_contact_z[index] - before_contact_z[index]
     for index in decision.check_indices},
    noise_mm=conservative_contact_error_bound,
)
```

These are paired SAME-SENSOR observations at the same physical locations.
This is important when the main mesh is Cartographer and the checks use PR Touch.
A Cartographer baseline cannot simply be subtracted from a PR Touch contact.

The engine fits response magnitude plus a common offset, then checks residuals,
observability, direction, movement size, and excessive reference drift. Uncertain
results request a broader mesh. A validated response allows sparse estimates with
an uncertainty budget, at most two local adjustments before a full survey.
Sparse checks can refine effective gain but cannot learn an arbitrary new
whole-bed deformation shape. Effective gain includes imprecise user rotation;
it is not a measurement of true thread pitch or a persisted mechanical calibration.

```python
# For a requested full verification, including every unvalidated response:
result = session.observe_surface(new_surface)
```

This replaces all estimated heights with the actual full measured surface and
retains curvature. Two full-survey intervals without meaningful improvement stop
the session. Opposite/no response stops after one attempted adjustment, followed
by full verification; repeated incompatible response stops after two.

### Suspicious features and acquisition patterns

Sharp two-axis extrema request repeat/nearby checks. A confirmed real corner peak
is retained; `confirm_features(indices)` only records that acquisition established
it as real. It does not modify Z values. If repeats disagree, provide corrected
full measurement data or keep the wizard in diagnostic review instead.

Strong alternating row/column offsets request an opposite-approach measurement
check. `confirm_approach()` means that external measurements establish that the
pattern is real/consistent. Never call either confirmation merely to dismiss a
warning. The algorithm does not diagnose debris, plate seating, magnets, gantry
bowing, or intrinsic warp from appearance alone.

### User-requested trial when improvement is uncertain

A verified no-gain result may include `trial_available=True`. The wizard may
then offer **Try a small adjustment**, clearly explaining that it is exploratory
and may worsen the surface. It must never call this autonomously:

```python
trial = session.suggest_trial()  # only after explicit user choice
```

The trial is limited to 1/32 or 1/16 turn, bounded predicted range increase and
rise, and existing effort limits. It may return no informative trial within those
limits. It cannot override instability, unresolved diagnostics, or a stopped
session. It does not alternate the last knob automatically.

Every executed trial requires a full survey. Its observed whole-surface response
can become a session-local, UNVALIDATED column, enabling tentative follow-up
suggestions with full surveys. Unknown actual rotation means it is not a reusable
calibrated response. If the trial worsens the full range beyond uncertainty, stop
and report that explicitly. There is no automatic rollback or claim that an equal
opposite requested turn restores the bed; restoration is a separate measured
manual workflow to design when connecting hardware. At most two trials are
available, in addition to the overall action limit.

## Acquisition and clearance are outside this engine

Both sensor modes use the same solver. Cartographer adds live local guidance;
PR Touch supplies paired contacts after Next. The solver does not compute a
real-time sensor gap controller or generate probe commands. Live local target
movement comes from `expected_delta_mm` at the parked sensor location, not from
forcing that point to zero. It remains subject to model confidence.

The service adapter performs normal heating/cleaning/homing,
center-plus-four-corner preliminary checks, safe travel, Cartographer calibration,
physical clearance enforcement, stable sampling, and final mode-appropriate mesh.
A predicted rise limit here is not collision protection. Hardware validation of
the coordinator and real response profiles remains separate from offline testing.

## Offline simulations and checks

```sh
python -m unittest discover -s tests -p test_bed_screw_solver.py -v
MPLCONFIGDIR=/tmp/screw-matplotlib python developer-tools/screw-simulations/run.py --output /tmp/screw-simulations
```

The runner imports the exact solver above, but uses a separate simulated bed.
Cases cover tilt, bowl/dome/trough plus tilt, fixed and adjustable saddles, broad
raised corners, isolated and four-corner peaks, debris-like bumps, edge lips,
ripples, sensor artifacts, direction-dependent rows, noise, drift, unstable
baseline, inaccurate/random turns, wrong direction/knob, stuck supports,
unexpected flex, unvalidated response, and opt-in trials.

A negative control models a stable smooth sensor bias. The sensed mesh converges
while the physical bed worsens. That limitation is explicitly reported rather
than counted as successful physical correction. Simulations do not validate
actual K2 mechanics, collision margins, or absolute probe accuracy.

The runner writes raw grids and complete decision traces to `results.json`, a
summary table to `REPORT.md`, and optional Matplotlib heatmaps/range histories.
The runtime solver has no third-party dependencies; Matplotlib is only for the
offline report. Automated tests exercise multiple noise seeds, synthetic bed
sizes, grid densities, transactional IDs, numeric/coverage validation, uncertainty,
forced verification, sign/coordinate invariance, limits, and explicit trials.
