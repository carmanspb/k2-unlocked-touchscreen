"""Wizard ownership integrates without introducing idle or printing work."""
import unittest
from unittest import mock
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[4]
sys.path.insert(0,str(ROOT/"tests"))
sys.path.insert(0,str(ROOT/"backend"))
import test_service
import action_policy


class WizardServiceTests(unittest.TestCase):
    def setUp(self):
        fixture=test_service.ServiceTests();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.s,self.mr=fixture.s,fixture.mr
        self.s.settings.update({'prtouch_mainline':{},'gcode_macro NOZZLE_CLEAR':{}})
        self.s.cartographer=mock.Mock()
        self.s.cartographer.inspect.return_value={'available':False}

    def test_idle_and_print_snapshots_do_not_run_wizard_work(self):
        with mock.patch('features.bed_screw_adjust.wizard.hardware_profile') as profile, mock.patch('service.threading.Thread') as thread:
            for mode in ('standby','printing','paused'):
                self.s.status['print_stats']['state']=mode
                state=self.s.bed_screws.snapshot()
                for _ in range(20):
                    self.assertIs(self.s.snapshot()['bed_screws'],state)
                    self.s.screen_snapshot()
            profile.assert_not_called();thread.assert_not_called()
        self.mr.status_snapshot.assert_not_called();self.mr.run_gcode.assert_not_called()
        self.assertNotIn('cartographer',self.s.subscription_objects())

    def test_start_reserves_resources_before_worker_and_cancel_does_not_queue_motion(self):
        r={'action':'screw_wizard','verb':'start','confirm':True,'session_id':'request-1'}
        with mock.patch('service.threading.Thread') as thread:
            self.s.submit(r)
            self.assertTrue(self.s.bed_screws.claimed)
            self.assertEqual(len(self.s.operations),1)
            with self.assertRaises(action_policy.ActionBusy):self.s.submit({'action':'home'})
            self.s.submit({'action':'screw_wizard','verb':'cancel','session_id':'request-1'})
            self.assertTrue(self.s.bed_screws.cancelled.is_set())
            self.assertEqual(thread.call_count,1)
        self.mr.run_gcode.assert_not_called()
        token=next(iter(self.s.operations))
        with mock.patch.object(self.s,'fresh',side_effect=RuntimeError('Disconnected')):
            self.s.run_operation(r,token)
        self.assertFalse(self.s.bed_screws.claimed)
        self.assertFalse(self.s.bed_screws.state['active'])
        self.assertFalse(self.s.operations)

    def test_cartographer_toggle_and_wizard_cannot_overlap(self):
        self.s.cartographer.inspect.return_value={'available':True,'enabled':False}
        self.s.refresh_cartographer()
        wizard={'action':'screw_wizard','verb':'start','confirm':True,'session_id':'exclusive'}
        toggle={'action':'cartographer','confirm':True,'enabled':True}
        with mock.patch('service.threading.Thread') as thread:
            self.s.submit(wizard)
            with self.assertRaises(action_policy.ActionBusy):self.s.submit(toggle)
            self.assertEqual(thread.call_count,1)
            self.s.operations.clear()
            self.s.bed_screws.claimed=False
            self.s.submit(toggle)
            with self.assertRaises(action_policy.ActionBusy):self.s.submit(wizard)
            self.assertEqual(thread.call_count,2)
        self.mr.run_gcode.assert_not_called()

    def test_managed_installation_selects_sensor_automatically(self):
        self.s.settings.update({'cartographer':{'register_as_probe':False},
                                'gcode_macro _CARTOGRAPHER_NOZZLE_PREPARE_SCAN':{}})
        for enabled in (True,False):
            self.s.cartographer.inspect.return_value={'available':True,'enabled':enabled}
            with mock.patch('service.threading.Thread') as thread:
                self.s.submit({'action':'screw_wizard','verb':'start','confirm':True,'session_id':'auto-'+str(enabled)})
                request=thread.call_args.kwargs['args'][0]
                self.assertIs(request['use_cartographer'],enabled)
            self.s.operations.clear();self.s.bed_screws.claimed=False

    def test_external_installation_keeps_explicit_selection(self):
        self.s.settings.update({'cartographer':{'register_as_probe':False},'cartographer scan_model external':{}})
        with mock.patch('service.threading.Thread') as thread:
            self.s.submit({'action':'screw_wizard','verb':'start','confirm':True,'session_id':'external',
                           'use_cartographer':True,'mesh_only_confirmed':True})
            self.assertTrue(thread.call_args.kwargs['args'][0]['use_cartographer'])

    def test_unavailable_cartographer_fails_before_worker_or_initialization(self):
        self.s.settings.pop('cartographer',None)
        with mock.patch('service.threading.Thread') as thread:
            self.s.submit({'action':'screw_wizard','verb':'start','confirm':True,'session_id':'missing',
                           'use_cartographer':True,'mesh_only_confirmed':True})
            thread.assert_not_called()
        state=self.s.bed_screws.snapshot()
        self.assertEqual(state['stage'],15);self.assertFalse(state['active'])
        self.assertFalse(self.s.operations);self.assertFalse(self.s.notices)
        self.mr.run_gcode.assert_not_called()

    def test_wizard_failure_does_not_generate_duplicate_fault_notice(self):
        request={'action':'screw_wizard','verb':'start','confirm':True,'session_id':'failure'}
        with mock.patch('service.threading.Thread'):
            self.s.submit(request)
        token=next(iter(self.s.operations))
        with mock.patch.object(self.s,'execute',side_effect=ValueError('Preparation unavailable')):
            self.s.run_operation(request,token)
        self.assertFalse(self.s.result['success'])
        self.assertEqual(self.s.bed_screws.snapshot()['stage'],15)
        self.assertFalse(self.s.notices)

    def test_failed_thread_start_releases_claim(self):
        with mock.patch('service.threading.Thread') as thread:
            thread.return_value.start.side_effect=RuntimeError('Cannot start worker')
            with self.assertRaises(RuntimeError):
                self.s.submit({'action':'screw_wizard','verb':'start','confirm':True,'session_id':'request-1'})
        self.assertFalse(self.s.bed_screws.claimed);self.assertFalse(self.s.operations)
        self.assertFalse(self.s.bed_screws.state['active'])

    def test_navigation_preserves_session_and_confirmed_restart_cancels(self):
        self.s.bed_screws.claim('request-1');self.s.visible_page='bed_screw'
        self.s.submit({'action':'view','page':'home'})
        self.assertFalse(self.s.bed_screws.cancelled.is_set())
        self.s.bed_screws.cancelled.clear()
        with self.assertRaises(ValueError):self.s.execute({'action':'restart'})
        self.assertFalse(self.s.bed_screws.cancelled.is_set())
        self.s.execute({'action':'restart','confirm':True})
        self.assertTrue(self.s.bed_screws.cancelled.is_set())

    def test_disabled_feature_never_starts_worker(self):
        self.s.bed_screws.state=dict(self.s.bed_screws.state,enabled=False)
        with mock.patch('service.threading.Thread') as thread:
            with self.assertRaises(ValueError):
                self.s.submit({'action':'screw_wizard','verb':'start','confirm':True,'session_id':'request-1'})
            thread.assert_not_called()
        self.assertFalse(self.s.operations);self.mr.run_gcode.assert_not_called()


if __name__=='__main__':unittest.main()
