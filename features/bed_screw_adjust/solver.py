"""Pure mesh-aware screw suggestions. No IO, printer commands, or UI imports.

Positive turns mean clockwise AS VERIFIED BY THE HARDWARE ADAPTER. Profiles must
supply the corresponding signed support travel. Default response is a rigid-plane
prior, not a claim about four-support bed mechanics. See ALGORITHM.md in this feature directory.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from math import hypot, isfinite
from statistics import median


def span(values):
    return max(values) - min(values)


def centered(values):
    origin = sum(values) / len(values)
    return tuple(v - origin for v in values)


@dataclass(frozen=True)
class Surface:
    xy: tuple
    z: tuple
    noise_mm: float = 0.003  # conservative per-point error bound, not standard error
    stable: bool = True
    confirmed_features: frozenset = frozenset()
    approach_checked: bool = False

    def __post_init__(self):
        if len(self.xy) != len(self.z) or len(self.z) < 9:
            raise ValueError('A full-area surface with at least nine points is required')
        if not isfinite(self.noise_mm) or self.noise_mm <= 0:
            raise ValueError('noise_mm must be finite and positive')
        if any(not isfinite(v) for p in self.xy for v in p) or any(not isfinite(v) for v in self.z):
            raise ValueError('Surface contains non-finite values')
        if any(len(p) != 2 for p in self.xy) or len(set(self.xy)) != len(self.xy):
            raise ValueError('Unique XY pairs are required')
        xs, ys = {p[0] for p in self.xy}, {p[1] for p in self.xy}
        if len(xs) < 3 or len(ys) < 3:
            raise ValueError('Surface must cover both axes')
        if len(xs) * len(ys) != len(self.xy):
            raise ValueError('Provide a complete rectangular measured grid; do not fill missing points')
        if not self.confirmed_features.issubset(range(len(self.z))):
            raise ValueError('Unknown confirmed-feature index')


@dataclass(frozen=True)
class Screw:
    name: str
    x: float
    y: float
    clockwise_mm_per_turn: float


@dataclass(frozen=True)
class Profile:
    screws: tuple
    max_step_turns: float = 0.25
    max_total_turns_per_screw: float = 0.75
    max_actions: int = 12
    min_gain_mm: float = 0.012
    max_predicted_rise_mm: float = 0.15
    max_sparse_checks: int = 2
    max_model_disagreements: int = 2
    max_trials: int = 2
    max_trial_range_increase_mm: float = 0.03

    def __post_init__(self):
        if len(self.screws) != 4 or len({s.name for s in self.screws}) != 4:
            raise ValueError('Four uniquely named supports are required')
        for s in self.screws:
            if not all(isfinite(v) for v in (s.x, s.y, s.clockwise_mm_per_turn)) or not s.clockwise_mm_per_turn:
                raise ValueError('Invalid screw geometry or thread travel')
        for value in (self.max_step_turns, self.max_total_turns_per_screw,
                      self.min_gain_mm, self.max_predicted_rise_mm, self.max_trial_range_increase_mm):
            if not isfinite(value) or value <= 0:
                raise ValueError('Limits must be positive and finite')
        if min(self.max_actions, self.max_sparse_checks, self.max_model_disagreements, self.max_trials) < 1:
            raise ValueError('Iteration limits must be positive')


@dataclass(frozen=True)
class Response:
    """One full-grid column per screw, mm per signed clockwise turn.

    validated refers to externally validated response SHAPES, not thread pitch.
    error_mm_per_turn bounds centered shape error over the whole surface.
    """
    columns: tuple
    validated: tuple = (False, False, False, False)
    error_mm_per_turn: float = 0.04
    provenance: str = 'rigid-plane approximation'

    @staticmethod
    def rigid_prior(surface, profile):
        screws = profile.screws
        cx = sum(s.x for s in screws) / 4
        cy = sum(s.y for s in screws) / 4
        xx = sum((s.x-cx)**2 for s in screws)
        yy = sum((s.y-cy)**2 for s in screws)
        cross = sum((s.x-cx)*(s.y-cy) for s in screws)
        determinant = xx * yy - cross * cross
        if determinant <= 1e-12 * max(xx * yy, 1):
            raise ValueError('Support locations do not define a stable plane')
        cols = []
        for s in screws:
            ax = ((s.x-cx)*yy - (s.y-cy)*cross) / determinant
            ay = ((s.y-cy)*xx - (s.x-cx)*cross) / determinant
            cols.append(tuple(s.clockwise_mm_per_turn *
                              (0.25 + ax*(x-cx) + ay*(y-cy)) for x, y in surface.xy))
        return Response(tuple(cols))


@dataclass(frozen=True)
class Decision:
    kind: str  # adjust, measure, verify, ready, complete, stop
    reason: str
    action_id: int = 0
    screw: str = ''
    turns: float = 0
    predicted_range_mm: float | None = None
    predicted_gain_mm: float | None = None
    expected_delta_mm: tuple = ()
    check_indices: tuple = ()
    remaining_plan: tuple = ()
    range_is_verified: bool = False
    trial_available: bool = False


@dataclass
class Session:
    surface: Surface
    profile: Profile
    response: Response | None = None
    total_turns: list = field(default_factory=lambda: [0.0] * 4)
    requested_travel: list = field(default_factory=lambda: [0.0] * 4)
    actions: int = 0
    sparse_since_survey: int = 0
    disagreements: int = 0
    pending: Decision | None = None
    _estimate_error: float = 0.0
    _awaiting_survey: bool = False
    _applied: bool = False
    _last_screw: int = -1
    _last_turn: float = 0
    _stagnant: int = 0
    _best_verified: float = field(init=False)
    _stop_reason: str = ''
    trials: int = 0
    _trial_before: tuple = ()
    _visited_settings: set = field(default_factory=lambda: {(0.0, 0.0, 0.0, 0.0)})

    def __post_init__(self):
        self.response = self.response or Response.rigid_prior(self.surface, self.profile)
        r = self.response
        if (len(r.columns) != 4 or len(r.validated) != 4 or
                any(len(c) != len(self.surface.z) for c in r.columns) or
                any(not isfinite(v) for c in r.columns for v in c) or
                not isfinite(r.error_mm_per_turn) or r.error_mm_per_turn < 0):
            raise ValueError('Response must match the measured grid and have finite error bounds')
        if self.total_turns != [0.0] * 4 or self.requested_travel != [0.0] * 4 or self.actions:
            raise ValueError('Create a fresh session; do not inject unverified action history')
        self._best_verified = span(self.surface.z)

    def _features(self):
        """Flag sharp local extrema, preserving smooth planes even at corners."""
        xs = sorted({p[0] for p in self.surface.xy})
        ys = sorted({p[1] for p in self.surface.xy})
        values = dict(zip(self.surface.xy, self.surface.z))
        suspicious = []
        threshold = max(0.06, 8 * self.surface.noise_mm)
        for i, ((x, y), z) in enumerate(zip(self.surface.xy, self.surface.z)):
            if i in self.surface.confirmed_features:
                continue
            residuals = []
            for axis, coord, grid in ((0, x, xs), (1, y, ys)):
                k = grid.index(coord)
                if 0 < k < len(grid)-1:
                    a, b = grid[k-1], grid[k+1]
                elif k == 0:
                    a, b = grid[1:3]
                else:
                    a, b = grid[-3:-1]
                pa = (a, y) if axis == 0 else (x, a)
                pb = (b, y) if axis == 0 else (x, b)
                predicted = values[pa] + (values[pb]-values[pa]) * (coord-a)/(b-a)
                residuals.append(z-predicted)
            if min(abs(v) for v in residuals) > threshold and residuals[0]*residuals[1] > 0:
                suspicious.append(i)
        return tuple(suspicious)

    def _scan_pattern(self):
        if self.surface.approach_checked:
            return ()
        # Alternating row/column offsets need a reverse-approach check. Shape alone
        # cannot establish whether they are physical ripples or acquisition bias.
        for axis in (0, 1):
            levels = sorted({p[axis] for p in self.surface.xy})
            if len(levels) < 5:
                continue
            groups = [[i for i,p in enumerate(self.surface.xy) if p[axis] == v] for v in levels]
            means = [median(self.surface.z[i] for i in g) for g in groups]
            bends = [means[i-1]-2*means[i]+means[i+1] for i in range(1,len(means)-1)]
            substantial = max(0.06, 8*self.surface.noise_mm)
            if (min(abs(v) for v in bends) > substantial and
                    all(a*b < 0 for a,b in zip(bends,bends[1:]))):
                return tuple(g[len(g)//2] for g in groups)
        return ()

    def confirm_approach(self):
        """Adapter confirms selected physical points agree from opposite approaches."""
        if self.pending or self._awaiting_survey:
            raise ValueError('Cannot confirm approach during an adjustment')
        self.surface = Surface(self.surface.xy,self.surface.z,self.surface.noise_mm,
                               self.surface.stable,self.surface.confirmed_features,True)

    def confirm_features(self, indices):
        """Adapter calls ONLY after repeat/nearby measurements confirm features."""
        if self.pending or self._awaiting_survey:
            raise ValueError('Cannot confirm features during an adjustment')
        indices = frozenset(indices)
        if not indices.issubset(range(len(self.surface.z))):
            raise ValueError('Unknown feature index')
        self.surface = Surface(self.surface.xy, self.surface.z, self.surface.noise_mm,
                               self.surface.stable, self.surface.confirmed_features | indices, self.surface.approach_checked)

    def _checks(self, delta, predicted):
        """Response extrema + spatial anchors + current/predicted range endpoints."""
        points = self.surface.xy
        picks = {min(range(len(delta)), key=delta.__getitem__),
                 max(range(len(delta)), key=delta.__getitem__)}
        for values in (self.surface.z, predicted):
            picks.update((min(range(len(values)), key=values.__getitem__),
                          max(range(len(values)), key=values.__getitem__)))
        cx = sum(x for x, _ in points) / len(points)
        cy = sum(y for _, y in points) / len(points)
        picks.add(min(range(len(points)), key=lambda i: hypot(points[i][0]-cx, points[i][1]-cy)))
        # A third non-collinear anchor distinguishes an unintended tilt.
        xmin, xmax = min(x for x, _ in points), max(x for x, _ in points)
        ymin, ymax = min(y for _, y in points), max(y for _, y in points)
        for x, y in ((xmin,ymin), (xmax,ymin), (xmin,ymax), (xmax,ymax)):
            picks.add(points.index((x,y)))
        return tuple(sorted(picks))

    def suggest(self):
        if self._awaiting_survey:
            return Decision('measure', 'broader_surface_required')
        if self.pending:
            return self.pending  # idempotent; never issue another turn while waiting
        if self._stop_reason:
            return Decision('stop', self._stop_reason, range_is_verified=not self.sparse_since_survey)
        if not self.surface.stable:
            return Decision('measure', 'thermal_or_measurement_instability')
        pattern = self._scan_pattern()
        if pattern:
            return Decision('measure', 'confirm_scan_approach', check_indices=pattern)
        features = self._features()
        if features:
            return Decision('measure', 'confirm_local_features', check_indices=features)
        if self.actions >= self.profile.max_actions:
            return Decision('verify' if self.sparse_since_survey else 'stop', 'action_limit')
        if self._stagnant >= 2:
            return Decision('verify' if self.sparse_since_survey else 'stop', 'no_verified_progress')
        if self.sparse_since_survey >= self.profile.max_sparse_checks:
            return Decision('verify', 'periodic_full_surface_verification')
        current = span(self.surface.z)
        floor = max(self.profile.min_gain_mm, 4*self.surface.noise_mm + 2*self._estimate_error)
        # Finite, bounded one/two-screw search. No global-optimum claim.
        choices = []
        for j in range(4):
            for amount in (1/32, 1/16, 1/8, 1/4):
                for sign in (-1, 1):
                    turn = amount * sign
                    if (amount > self.profile.max_step_turns or
                            abs(self.total_turns[j] + turn) > self.profile.max_total_turns_per_screw or
                            self.requested_travel[j] + amount > self.profile.max_total_turns_per_screw):
                        continue
                    target = tuple(round(v+(turn if i == j else 0),8) for i,v in enumerate(self.total_turns))
                    if target in self._visited_settings:
                        continue
                    delta = tuple(v*turn for v in self.response.columns[j])
                    error = self.response.error_mm_per_turn*amount
                    if max(delta) + error > self.profile.max_predicted_rise_mm:
                        continue
                    z = tuple(a+b for a,b in zip(self.surface.z,delta))
                    # A first action must not materially worsen range, even for a pair.
                    if span(z) > current + 2*self.surface.noise_mm:
                        continue
                    choices.append((j, turn, delta, z, error))
        plans = []
        for c in choices:
            j, turn, delta, z, error = c
            gain = current-span(z)
            if gain > floor + 2*error:
                plans.append((span(z)+2*error, abs(turn), 1, (c,)))
        for first, second in combinations(choices,2):
            if first[0] == second[0]:
                continue
            # Either order has the same final linear prediction. Choose the better first step.
            if span(second[3]) < span(first[3]):
                first, second = second, first
            final = tuple(z+d for z,d in zip(first[3],second[2]))
            error = first[4]+second[4]
            gain = current-span(final)
            if gain > floor+2*error:
                plans.append((span(final)+2*error, abs(first[1])+abs(second[1]),2,(first,second)))
        if not plans:
            return Decision('verify' if self.sparse_since_survey else 'complete',
                            'no_justified_range_reduction', range_is_verified=not self.sparse_since_survey,
                            trial_available=not self.sparse_since_survey and self.trials < self.profile.max_trials)
        # Prefer fewer/smaller changes among plans within measurement resolution.
        best_range = min(p[0] for p in plans)
        equivalent = [p for p in plans if p[0] <= best_range + self.surface.noise_mm]
        plan = min(equivalent, key=lambda p: (p[2],p[1],p[0]))[3]
        j, turn, delta, z, _ = plan[0]
        # Do not flip a knob for an improvement indistinguishable from noise.
        if j == self._last_screw and turn*self._last_turn < 0 and current-span(z) <= 2*floor:
            return Decision('verify' if self.sparse_since_survey else 'complete', 'reversal_below_confidence',
                            range_is_verified=not self.sparse_since_survey,
                            trial_available=not self.sparse_since_survey and self.trials < self.profile.max_trials)
        self.pending = Decision('adjust', 'predicted_full_surface_range_reduction',
                                self.actions+1, self.profile.screws[j].name, turn,
                                span(z), current-span(z), delta, self._checks(delta,z),
                                tuple((self.profile.screws[c[0]].name,c[1]) for c in plan[1:]), False)
        self._applied = False
        return self.pending

    def suggest_trial(self):
        """Explicit opt-in ONLY; never called by suggest() or by measurement updates.

        A trial may worsen the surface. Small requested turns are not a guarantee
        of mechanical safety: the wizard adapter still owns clearance checks.
        """
        decision = self.suggest()
        if not decision.trial_available:
            raise ValueError('Exploration requires a stable, verified surface and an eligible no-gain result')
        candidates = []
        for j in range(4):
            for turn in (-1/16, 1/16, -1/32, 1/32):
                if (abs(turn) > self.profile.max_step_turns or
                        self.requested_travel[j]+abs(turn) > self.profile.max_total_turns_per_screw or
                        abs(self.total_turns[j]+turn) > self.profile.max_total_turns_per_screw):
                    continue
                if j == self._last_screw:
                    continue  # do not automatically alternate the last knob
                target = tuple(round(v+(turn if i == j else 0),8) for i,v in enumerate(self.total_turns))
                if target in self._visited_settings:
                    continue
                delta = tuple(v*turn for v in self.response.columns[j])
                error = abs(turn)*self.response.error_mm_per_turn
                predicted = tuple(z+d for z,d in zip(self.surface.z,delta))
                degradation = span(predicted)-span(self.surface.z)
                if (max(delta)+error > self.profile.max_predicted_rise_mm or
                        degradation+2*error > self.profile.max_trial_range_increase_mm or
                        span(delta) <= 8*self.surface.noise_mm):
                    continue
                candidates.append((degradation, -span(delta), j, turn, delta, predicted))
        if not candidates:
            return Decision('complete','no_informative_trial_within_limits',range_is_verified=True)
        _,_,j,turn,delta,predicted = min(candidates)
        self.pending = Decision('adjust','exploratory_trial_not_predicted_improvement',
                                self.actions+1,self.profile.screws[j].name,turn,span(predicted),
                                span(self.surface.z)-span(predicted),delta,
                                self._checks(delta,predicted))
        self._trial_before = self.surface.z
        self._applied = False
        self.trials += 1
        return self.pending

    def _record_adjustment(self, action_id):
        if not self.pending or action_id != self.pending.action_id or self._applied:
            raise ValueError('Stale, duplicate, or unknown adjustment result')
        d=self.pending
        j=next(i for i,s in enumerate(self.profile.screws) if s.name==d.screw)
        self.actions+=1
        self.total_turns[j]+=d.turns  # Requested budget, not a measured manual angle.
        self.requested_travel[j]+=abs(d.turns)
        self._visited_settings.add(tuple(round(v,8) for v in self.total_turns))
        self._last_screw,self._last_turn=j,d.turns
        self._applied=True
        return d,j

    def require_surface_verification(self, action_id):
        """Acknowledge a turn without inventing paired-contact measurements.

        Stationary guidance alone cannot verify the whole bed's response.
        A full surface must be supplied before another adjustment is suggested.
        """
        self._record_adjustment(action_id)
        return self._broader('full_surface_verification_required')

    def observe(self, action_id, deltas, noise_mm=None):
        """Consume paired before/after physical-point deltas, in mm.

        Absolute Cartographer and PR Touch readings must NOT be mixed. The adapter
        must acquire paired measurements with the same sensor/reference convention.
        No turn angle observation is required. Returns a Decision, not a command.
        """
        if not self.pending or action_id != self.pending.action_id or self._applied:
            raise ValueError('Stale, duplicate, or unknown adjustment result')
        required = set(self.pending.check_indices)
        if not required.issubset(deltas):
            raise ValueError('Missing required verification points')
        if any(i not in range(len(self.surface.z)) or not isfinite(v) for i,v in deltas.items()):
            raise ValueError('Invalid verification data')
        noise = self.surface.noise_mm if noise_mm is None else noise_mm
        if not isfinite(noise) or noise <= 0:
            raise ValueError('Invalid verification uncertainty')
        d,j = self._record_adjustment(action_id)
        expected = [d.expected_delta_mm[i] for i in sorted(deltas)]
        actual = [deltas[i] for i in sorted(deltas)]
        ex, ac = centered(expected), centered(actual)
        energy = sum(v*v for v in ex)
        if span(expected) <= 8*noise or energy < 1e-12:
            return self._broader('insufficient_response_observability')
        scale = sum(a*b for a,b in zip(ex,ac))/energy
        offset = sum(a-scale*b for a,b in zip(actual,expected))/len(actual)
        residual = max(abs(a-(scale*b+offset)) for a,b in zip(actual,expected))
        tolerance = 4*noise + self.response.error_mm_per_turn*abs(d.turns)
        if scale < -0.2:
            self._stop_reason = 'opposite_or_wrong_support_response'
            return self._broader('opposite_or_wrong_support_response')
        if scale < 0.15:
            self._stop_reason = 'no_effective_adjustment'
            return self._broader('no_effective_adjustment')
        if (d.reason == 'exploratory_trial_not_predicted_improvement' and
                abs(offset) <= max(0.025, 6*noise)):
            return self._broader('trial_requires_full_surface_verification')
        if residual > tolerance or scale > 2.0 or abs(offset) > max(0.025, 6*noise):
            self.disagreements += 1
            if self.disagreements >= self.profile.max_model_disagreements:
                self._stop_reason = 'repeated_model_disagreement'
            return self._broader('response_disagrees_with_model')
        if d.reason == 'exploratory_trial_not_predicted_improvement':
            return self._broader('trial_requires_full_surface_verification')
        if not self.response.validated[j]:
            return self._broader('unvalidated_response_requires_full_surface')
        z = tuple(a+scale*b+offset for a,b in zip(self.surface.z,d.expected_delta_mm))
        self._estimate_error += 2*noise + abs(d.turns)*self.response.error_mm_per_turn
        self.surface = Surface(self.surface.xy,z,max(noise,self.surface.noise_mm),True,
                               self.surface.confirmed_features, self.surface.approach_checked)
        self.sparse_since_survey += 1
        # Refine gain only; sparse data does not establish a new full-grid shape.
        cols = list(self.response.columns)
        cols[j] = tuple(v*(0.5+0.5*scale) for v in cols[j])
        self.response = Response(tuple(cols),self.response.validated,
                                 self.response.error_mm_per_turn,self.response.provenance)
        self.pending = None
        return Decision('ready', 'adjustment_checked')

    def _broader(self, reason):
        self._awaiting_survey = True
        return Decision('measure', reason)

    def observe_surface(self, surface):
        """Replace estimates with a full measured mesh; preserve its real curvature.

        An unvalidated shape stays unvalidated. Hardware/profile calibration, not a
        single casual turn, must establish reusable response-shape error bounds.
        """
        if surface.xy != self.surface.xy:
            raise ValueError('Verification must use exactly the same physical grid')
        if self.pending and not self._applied:
            raise ValueError('Submit adjustment checks before the verification survey')
        if not surface.stable:
            self._awaiting_survey = True
            return Decision('measure','thermal_or_measurement_instability')
        actual_range = span(surface.z)
        if self._trial_before and self.pending:
            before_range = span(self._trial_before)
            # A whole-mesh observation establishes a SESSION response estimate.
            # Unknown manual angle prevents treating it as a calibrated per-turn profile.
            if not self._stop_reason:
                j = self._last_screw
                observed = centered(tuple(a-b for a,b in zip(surface.z,self._trial_before)))
                columns = list(self.response.columns)
                columns[j] = tuple(v/self.pending.turns for v in observed)
                validated = list(self.response.validated)
                validated[j] = False
                self.response = Response(tuple(columns),tuple(validated),
                                         max(.04,self.response.error_mm_per_turn),
                                         'session trial estimate; full survey required after reuse')
            if actual_range > before_range + max(self.profile.min_gain_mm,4*surface.noise_mm):
                self._stop_reason = 'trial_worsened_surface_review_required'
            self._trial_before = ()
        if self.actions and actual_range >= self._best_verified-max(self.profile.min_gain_mm,4*surface.noise_mm):
            self._stagnant += 1
        else:
            self._stagnant = 0
        self._best_verified = min(self._best_verified,actual_range)
        self.surface = surface
        self.sparse_since_survey = 0
        self._estimate_error = 0
        self.pending = None
        self._awaiting_survey = False
        return self.suggest()
