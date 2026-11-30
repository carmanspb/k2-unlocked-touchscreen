"""Numerical, protocol and adversarial tests of the detached suggestion engine."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from dataclasses import replace

ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT))
from features.bed_screw_adjust.solver import Decision, Profile, Response, Session, Surface, span
spec=importlib.util.spec_from_file_location('screw_sim',ROOT/'developer-tools/screw-simulations/run.py')
sim=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=sim
spec.loader.exec_module(sim)


class SolverProtocol(unittest.TestCase):
    def setUp(self):
        self.xy,self.profile=sim.geometry()
        self.z=tuple(.17*(2*x/350-1)-.11*(2*y/350-1) for x,y in self.xy)
        self.surface=Surface(self.xy,self.z)
        prior=Response.rigid_prior(self.surface,self.profile)
        self.response=replace(prior,validated=(True,)*4,error_mm_per_turn=.01)
        self.session=Session(self.surface,self.profile,self.response)

    def checks(self,d,scale=1,offset=0):
        return {i:scale*d.expected_delta_mm[i]+offset for i in d.check_indices}

    def test_unpaired_guidance_requires_measured_surface_without_fabricated_deltas(self):
        d=self.session.suggest()
        decision=self.session.require_surface_verification(d.action_id)
        self.assertEqual(decision.kind,'measure')
        self.assertFalse(decision.range_is_verified)
        self.assertEqual(self.session.actions,1)
        self.assertIs(self.session.surface,self.surface)
        self.assertEqual(self.session.suggest().kind,'measure')
        with self.assertRaises(ValueError):self.session.require_surface_verification(d.action_id)
        actual=Surface(self.xy,tuple(a+b for a,b in zip(self.z,d.expected_delta_mm)))
        self.session.observe_surface(actual)
        self.assertIs(self.session.surface,actual)

    def test_idempotent_suggestion_and_duplicate_observation(self):
        d=self.session.suggest()
        self.assertEqual(d.kind,'adjust')
        self.assertIs(d,self.session.suggest())
        self.session.observe(d.action_id,self.checks(d))
        with self.assertRaises(ValueError):
            self.session.observe(d.action_id,self.checks(d))

    def test_missing_or_nonfinite_contact_does_not_consume_action(self):
        d=self.session.suggest()
        with self.assertRaises(ValueError):self.session.observe(d.action_id,{})
        values=self.checks(d);values[d.check_indices[0]]=float('nan')
        with self.assertRaises(ValueError):self.session.observe(d.action_id,values)
        self.assertEqual(self.session.actions,0)
        self.assertIs(self.session.suggest(),d)

    def test_prediction_is_for_first_step_not_terminal_pair(self):
        d=self.session.suggest()
        actual=tuple(a+b for a,b in zip(self.z,d.expected_delta_mm))
        self.assertAlmostEqual(d.predicted_range_mm,span(actual))
        self.assertAlmostEqual(d.predicted_gain_mm,span(self.z)-span(actual))
        self.assertFalse(d.range_is_verified)
        self.assertGreaterEqual(len(d.check_indices),5)

    def test_unknown_response_requires_broad_measurement(self):
        s=Session(self.surface,self.profile)
        d=s.suggest();result=s.observe(d.action_id,self.checks(d))
        self.assertEqual(result.kind,'measure')
        self.assertEqual(result.reason,'unvalidated_response_requires_full_surface')
        self.assertEqual(s.suggest().kind,'measure')
        self.assertEqual(s.actions,1)

    def test_sparse_response_refines_gain_but_not_shape(self):
        d=self.session.suggest();j=next(i for i,s in enumerate(self.profile.screws) if s.name==d.screw)
        old=self.response.columns[j]
        self.session.observe(d.action_id,self.checks(d,.6))
        self.assertEqual(self.session.sparse_since_survey,1)
        for a,b in zip(old,self.session.response.columns[j]):self.assertAlmostEqual(b,.8*a)
        self.assertFalse(self.session.suggest().range_is_verified)

    def test_sparse_checks_cannot_continue_indefinitely(self):
        s=self.session
        for _ in range(2):
            d=s.suggest();self.assertEqual(d.kind,'adjust')
            result=s.observe(d.action_id,self.checks(d))
        self.assertEqual(result.kind,'ready')
        self.assertEqual(s.suggest().reason,'periodic_full_surface_verification')

    def test_drift_and_wrong_direction_never_generate_next_turn(self):
        for scale,offset in ((1,.05),(-1,0),(0,0)):
            s=Session(self.surface,self.profile,self.response)
            d=s.suggest();r=s.observe(d.action_id,self.checks(d,scale,offset))
            self.assertEqual(r.kind,'measure')
            self.assertEqual(s.suggest().kind,'measure')

    def test_actual_surface_replaces_prediction_and_preserves_curvature(self):
        d=self.session.suggest();self.session.observe(d.action_id,self.checks(d))
        changed=replace(self.surface,z=tuple(z+.03*((x/350)**2) for z,(x,y) in zip(self.z,self.xy)))
        self.session.observe_surface(changed)
        self.assertEqual(self.session.surface.z,changed.z)
        self.assertEqual(self.session.sparse_since_survey,0)

    def test_full_surface_requires_same_grid_and_completed_action(self):
        d=self.session.suggest()
        with self.assertRaises(ValueError):self.session.observe_surface(self.surface)
        self.session.observe(d.action_id,self.checks(d))
        shifted=replace(self.surface,xy=tuple((x+1,y) for x,y in self.xy))
        with self.assertRaises(ValueError):self.session.observe_surface(shifted)

    def test_local_spike_requires_confirmation_and_is_not_deleted(self):
        z=[0.0]*len(self.xy);z[-1]=.3
        s=Session(replace(self.surface,z=tuple(z)),self.profile,self.response)
        d=s.suggest();self.assertEqual(d.kind,'measure')
        self.assertIn(len(z)-1,d.check_indices)
        s.confirm_features(d.check_indices)
        self.assertEqual(s.surface.z[-1],.3)
        self.assertEqual(s.suggest().kind,'complete')

    def test_bad_coverage_and_numeric_inputs_rejected(self):
        for z in (self.z[:-1],tuple(float('nan') for _ in self.z)):
            with self.assertRaises(ValueError):Surface(self.xy,z)
        with self.assertRaises(ValueError):Surface(self.xy,self.z,noise_mm=0)
        with self.assertRaises(ValueError):Surface(self.xy[:-1],self.z[:-1])
        with self.assertRaises(ValueError):Session(self.surface,self.profile,replace(self.response,columns=((0,),)*4))
        with self.assertRaises(ValueError):replace(self.profile,max_actions=0)

    def test_common_height_offset_does_not_change_recommendation(self):
        first=self.session.suggest()
        shifted=Session(replace(self.surface,z=tuple(z+7 for z in self.z)),self.profile,self.response).suggest()
        self.assertEqual((first.screw,first.turns),(shifted.screw,shifted.turns))
        self.assertAlmostEqual(first.predicted_range_mm,shifted.predicted_range_mm)

    def test_xy_translation_and_grid_order_do_not_change_target(self):
        first=self.session.suggest()
        xy=tuple((x+19,y-32) for x,y in self.xy)
        profile=replace(self.profile,screws=tuple(replace(s,x=s.x+19,y=s.y-32) for s in self.profile.screws))
        d=Session(replace(self.surface,xy=xy),profile).suggest()
        d0=Session(self.surface,self.profile).suggest()
        self.assertEqual((d.screw,d.turns),(d0.screw,d0.turns))
        reversed_surface=replace(self.surface,xy=self.xy[::-1],z=self.z[::-1])
        response=replace(self.response,columns=tuple(c[::-1] for c in self.response.columns))
        d=Session(reversed_surface,self.profile,response).suggest()
        self.assertEqual((first.screw,first.turns),(d.screw,d.turns))

    def test_rise_action_and_travel_limits(self):
        s=Session(self.surface,replace(self.profile,max_predicted_rise_mm=.00001),self.response)
        self.assertNotEqual(s.suggest().kind,'adjust')
        s=Session(self.surface,replace(self.profile,max_total_turns_per_screw=.02),self.response)
        self.assertNotEqual(s.suggest().kind,'adjust')
        s=Session(self.surface,replace(self.profile,max_actions=1),self.response)
        d=s.suggest();self.assertEqual(s.observe(d.action_id,self.checks(d)).kind,'ready')
        self.assertEqual(s.suggest().kind,'verify')
        z=tuple(a+b for a,b in zip(self.z,d.expected_delta_mm))
        self.assertEqual(s.observe_surface(replace(self.surface,z=z)).kind,'stop')

    def test_remote_mismatch_requests_broader_measurement(self):
        d=self.session.suggest()
        values=self.checks(d)
        values[d.check_indices[-1]] += .09
        r=self.session.observe(d.action_id,values)
        self.assertEqual(r.kind,'measure')
        self.assertEqual(r.reason,'response_disagrees_with_model')

    def test_opposite_thread_sign_reverses_turn_not_physical_prediction(self):
        profile=replace(self.profile,screws=tuple(replace(s,clockwise_mm_per_turn=-s.clockwise_mm_per_turn)
                                                  for s in self.profile.screws))
        a=Session(self.surface,self.profile).suggest()
        b=Session(self.surface,profile).suggest()
        self.assertEqual(a.screw,b.screw)
        self.assertEqual(a.turns,-b.turns)
        for first,second in zip(a.expected_delta_mm,b.expected_delta_mm):
            self.assertAlmostEqual(first,second)

    def test_diagnostic_retries_do_not_issue_adjustments(self):
        z=[.06*(1 if (i//9)%2 else -1) for i in range(len(self.xy))]
        session=Session(replace(self.surface,z=tuple(z)),self.profile,self.response)
        for _ in range(4):
            self.assertEqual(session.suggest().reason,'confirm_scan_approach')
            self.assertEqual(session.actions,0)
        session.confirm_approach()
        self.assertNotEqual(session.suggest().reason,'confirm_scan_approach')

    def test_exploration_requires_explicit_opt_in_and_full_verification(self):
        z=tuple(.20*(2*x/350-1)*(2*y/350-1) for x,y in self.xy)
        session=Session(replace(self.surface,z=z),self.profile)
        d=session.suggest()
        self.assertEqual(d.kind,'complete')
        self.assertTrue(d.trial_available)
        self.assertEqual(session.actions,0)
        trial=session.suggest_trial()
        self.assertEqual(trial.kind,'adjust')
        self.assertEqual(trial.reason,'exploratory_trial_not_predicted_improvement')
        self.assertLessEqual(abs(trial.turns),1/16)
        result=session.observe(trial.action_id,self.checks(trial))
        self.assertEqual(result.kind,'measure')
        self.assertEqual(result.reason,'trial_requires_full_surface_verification')
        with self.assertRaises(ValueError):session.suggest_trial()

    def test_trial_cannot_override_unstable_or_unsafe_state(self):
        session=Session(replace(self.surface,stable=False),self.profile)
        with self.assertRaises(ValueError):session.suggest_trial()
        session=Session(replace(self.surface,z=(0.,)*len(self.z)),
                        replace(self.profile,max_predicted_rise_mm=.00001))
        self.assertEqual(session.suggest_trial().reason,'no_informative_trial_within_limits')

    def test_unstable_new_survey_blocks_reuse_of_old_stable_surface(self):
        result=self.session.observe_surface(replace(self.surface,stable=False))
        self.assertEqual(result.kind,'measure')
        self.assertEqual(self.session.suggest().kind,'measure')
        with self.assertRaises(ValueError):self.session.suggest_trial()
        self.assertEqual(self.session.observe_surface(self.surface).kind,'adjust')

    def test_surface_stability_and_minimum_gain(self):
        s=Session(replace(self.surface,stable=False),self.profile,self.response)
        self.assertEqual(s.suggest().reason,'thermal_or_measurement_instability')
        s=Session(replace(self.surface,z=tuple(v*.01 for v in self.z)),self.profile,self.response)
        self.assertEqual(s.suggest().kind,'complete')


class ShapeSimulations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results=[sim.run_case(c,seed=seed,size=size) for seed,size in ((7,260),(8,300),(9,350)) for c in sim.CASES]
        Path('/tmp/screw-solver-test-results.json').write_text(json.dumps(cls.results))

    def test_all_scenarios_terminate_with_bounded_actions(self):
        for r in self.__class__.results:
            with self.subTest(case=r['case']['name'],seed=r['seed']):
                self.assertLessEqual(r['suggested_actions'],12)
                self.assertLess(len(r['trace']),40)
                self.assertIn(r['trace'][-1]['kind'],('complete','stop','measure'))
                self.assertLessEqual(max(abs(t) for t in r['physical_turns']),1.1)
                settings=[0.0]*4;seen={tuple(settings)}
                names=['front-left','front-right','rear-right','rear-left']
                for item in r['trace']:
                    if item['kind']=='adjust':
                        settings[names.index(item['screw'])]+=item['turns']
                        state=tuple(round(v,8) for v in settings)
                        self.assertNotIn(state,seen)
                        seen.add(state)

    def test_adjustable_shapes_improve_and_finish_verified(self):
        names={'tilt_x','diagonal_tilt','tilted_bowl','tilted_trough','adjustable_saddle',
               'broad_high_corner','tilt_and_corner_peak','underturn_60_percent',
               'overturn_145_percent','unknown_response','variable_manual_turns'}
        for r in self.__class__.results:
            if r['case']['name'] in names:
                with self.subTest(case=r['case']['name'],seed=r['seed']):
                    self.assertLess(r['final_range_mm'],r['initial_range_mm']-.1)
                    self.assertTrue(r['final_full_surface_verified'])
                    self.assertLessEqual(r['suggested_actions'],10)

    def test_fixed_shapes_and_measurement_artifacts_are_not_chased(self):
        fixed={'flat','bowl','dome','trough','fixed_saddle','corner_peak','four_corner_peaks',
               'local_debris_bump','edge_lip','ripples','noisy_nearly_flat','unstable_baseline',
               'cartographer_edge_artifact','direction_dependent_rows','unknown_bilinear_response'}
        for r in self.__class__.results:
            if r['case']['name'] in fixed:
                with self.subTest(case=r['case']['name'],seed=r['seed']):
                    self.assertEqual(r['suggested_actions'],0)
                    self.assertEqual(r['initial_range_mm'],r['final_range_mm'])

    def test_grid_density_changes_do_not_create_turn_loops(self):
        for count in (5,13):
            for name in ('diagonal_tilt','tilted_bowl','four_corner_peaks','wrong_direction'):
                case=next(c for c in sim.CASES if c.name==name)
                r=sim.run_case(case,count=count)
                with self.subTest(case=name,count=count):
                    self.assertLessEqual(r['suggested_actions'],12)
                    if name in ('diagonal_tilt','tilted_bowl'):
                        self.assertLess(r['final_range_mm'],r['initial_range_mm']-.1)
                    if name=='four_corner_peaks':self.assertEqual(r['suggested_actions'],0)

    def test_smooth_sensor_bias_is_reported_as_observability_limit(self):
        # Important negative control: numerical convergence is NOT physical proof.
        for r in self.__class__.results:
            if r['case']['name']=='undetected_smooth_sensor_bias':
                self.assertTrue(r['known_limitation'])
                self.assertGreater(r['final_range_mm'],.4)
                self.assertLess(r['trace'][-1]['planner_range_mm'],.04)

    def test_adversarial_response_stops_early(self):
        names={'wrong_direction','wrong_knob','stuck_support','thermal_drift','unexpected_bed_flex'}
        for r in self.__class__.results:
            if r['case']['name'] in names:
                with self.subTest(case=r['case']['name'],seed=r['seed']):
                    self.assertLessEqual(r['suggested_actions'],2)
                    self.assertEqual(r['trace'][-1]['kind'],'stop')
                    self.assertTrue(r['final_full_surface_verified'])


if __name__=='__main__':unittest.main()
