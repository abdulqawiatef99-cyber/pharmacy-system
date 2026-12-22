"""Safety properties of the portable acceptance runner, without nested suites."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from scripts.validate_local_release import isolated_environment, validate


class TestReleaseValidation(unittest.TestCase):
    def setUp(self):
        platform_patch = patch('scripts.validate_local_release.platform.platform', return_value='synthetic-platform')
        platform_patch.start()
        self.addCleanup(platform_patch.stop)

    def test_inherited_production_paths_and_printer_are_replaced(self):
        with patch.dict(os.environ, {'PHARM_DB_PATH': 'LIVE.db', 'PHARM_UPLOAD_DIR': 'LIVE',
                                     'PHARM_PRINTER': 'win:LIVE', 'ANTHROPIC_API_KEY': 'synthetic-key',
                                     'PHARM_LAUNCHER': '1'}):
            env = isolated_environment(Path('isolated'))
        self.assertEqual(env['PHARM_DB_PATH'], str(Path('isolated/synthetic.db')))
        self.assertEqual(env['PHARM_PRINTER'], 'none')
        self.assertEqual(env['ANTHROPIC_API_KEY'], '')
        self.assertNotIn('PHARM_LAUNCHER', env)

    def test_failure_stops_and_report_does_not_claim_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary) / 'logs'
            with patch('scripts.validate_local_release.subprocess.run', return_value=subprocess.CompletedProcess([], 1)) as run:
                report = validate(Path(temporary), out)
            self.assertFalse(report['ok'])
            self.assertEqual(run.call_count, 1)
            self.assertEqual(json.loads((out / 'report.json').read_text())['steps'][0]['returncode'], 1)

    def test_the_test_suite_gets_its_own_longer_time_budget(self):
        """12/11: 850+ tests ran past 300 s on the Windows runner and the job failed on time, not on a test."""
        with tempfile.TemporaryDirectory() as temporary:
            with patch('scripts.validate_local_release.subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run:
                report = validate(Path(temporary), Path(temporary) / 'logs')
            self.assertTrue(report['ok'])
            budgets = [c.kwargs['timeout'] for c in run.call_args_list]
            self.assertEqual(budgets, [300, 300, 300, 2700])                  # selftest, init, verify, and the tests last
            homes = [c.kwargs['env']['PHARM_DB_PATH'] for c in run.call_args_list]
            self.assertEqual((len(set(homes[:3])), homes[3] in homes[:3]), (1, False), "the tests found the other steps' database")

    def test_a_part_of_the_tests_runs_beside_the_quick_steps(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('scripts.validate_local_release.subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run:
                report = validate(Path(temporary), Path(temporary) / 'logs', part=(3, 4))
        self.assertEqual((report['part'], [s['name'] for s in report['steps']]), ('3 of 4', ['selftest', 'init', 'verify', 'tests']))
        self.assertEqual(run.call_args.args[0][1:], ['scripts/ci/test_part.py', '3', '4'])
        self.assertEqual(run.call_args.kwargs['timeout'], 1500)

    def test_a_random_password_that_begins_with_a_dash_is_still_a_password(self):
        """22/12/2026: 7,088 tests had passed on Windows, and release 40 was red: the password made for the next step was read as an option."""
        real = subprocess.run
        def run(args, **kw):
            return subprocess.CompletedProcess(args, 0) if 'unittest' in args else real(args, **kw)
        with tempfile.TemporaryDirectory() as temporary, patch('scripts.validate_local_release.subprocess.run', side_effect=run), \
                patch('scripts.validate_local_release.secrets.token_urlsafe', return_value='-begins-with-a-dash-2026'):
            report = validate(Path(__file__).resolve().parents[1], Path(temporary) / 'logs')
        self.assertEqual([(s['name'], s['returncode']) for s in report['steps']], [('selftest', 0), ('init', 0), ('verify', 0), ('tests', 0)])

    def test_timeout_is_recorded_and_temporary_database_directory_is_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch('scripts.validate_local_release.subprocess.run', side_effect=subprocess.TimeoutExpired('synthetic', 1)) as run:
                report = validate(Path(temporary), Path(temporary) / 'logs', timeout=1)
            self.assertEqual(report['steps'][0]['error'], 'timeout')
            self.assertFalse(Path(run.call_args.kwargs['env']['PHARM_DATA_DIR']).exists())
            self.assertFalse(report['windows_hardware_accepted'])
