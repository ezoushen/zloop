#!/usr/bin/env python3
"""Exercise the factory quality metrics file through the workstream spend CLI over recorded lifecycle state."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

import support
import test_workstream_spend as spend

from jsonschema import Draft202012Validator

SCHEMA = json.loads((support.ROOT / 'schemas/factory-metrics.schema.json').read_text())
USAGE = {'input_tokens': 1, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0, 'output_tokens': 10}
START, MIDPOINT, END = '2026-10-14T00:00:00+00:00', '2026-10-14T02:00:00+00:00', '2026-10-14T04:00:00+00:00'


class FactoryQualityMetrics(unittest.TestCase):
    def setUp(self):
        self.fixture = spend.WorkstreamSpend()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root, self.output = self.fixture.root, self.fixture.root / 'factory-metrics.json'

    def check(self, name, code, **extra):
        """A run_check summary file beside its log, as a worker's evidence names it."""
        path = self.root / f'{name}.log.summary.json'
        log = self.root / f'{name}.log'
        log.write_text('check result\n')
        path.write_text(json.dumps(dict(exit_code=code, command_exit_code=code, log=str(log), timed_out=False,
                                        cleanup_required=False, missing_output=[], exit_source='command', **extra)))
        return str(path)

    def metrics(self, *args, code=0):
        process = subprocess.run([sys.executable, '-B', str(spend.SCRIPT), 'factory-metrics', '--state',
                                  str(self.fixture.state), '--claude-root', str(self.fixture.claude),
                                  '--codex-root', str(self.fixture.codex), '--pi-root', str(self.fixture.pi),
                                  *args], capture_output=True, text=True)
        self.assertEqual(process.returncode, code, process.stdout + process.stderr)
        if code:
            return process.stderr
        document = json.loads(self.output.read_text())
        Draft202012Validator(SCHEMA).validate(document)
        return document

    def timed(self, assignment, session, stamp):
        self.fixture.attempt(f'{assignment}/1', assignment, session, evidence=self.evidence[assignment])
        self.fixture.claude_transcript(session, [(f'm-{session}', USAGE, [])], stamp=stamp)

    def test_reports_verified_counts_and_horizon_boundary(self):
        fixture = self.fixture
        self.evidence = {'t1': [self.check('t1-green', 0)], 't2': [self.check('t2-first', 1), self.check('t2-later', 0)],
                         't3': ['checks'], 't4': [self.check('t4-red', 1, tdd={'phase': 'red'})]}
        # Spend at the inclusive start, just before the midpoint, on it, and on the exclusive end.
        for assignment, session, stamp in (('t1', 'a', '2026-10-14T00:00:00Z'), ('t2', 'b', '2026-10-14T01:59:59Z'),
                                           ('t3', 'c', '2026-10-14T02:00:00Z'), ('t4', 'd', '2026-10-14T04:00:00Z')):
            self.timed(assignment, session, stamp)
        fixture.attempt('t2/repair-1', 't2', 'e', job='repair', evidence=[self.check('t2-repair', 0)])
        fixture.claude_transcript('e', [('m-e', USAGE, [])], stamp='2026-10-14T03:00:00Z')
        for kind, attempt, severity in (('review-defect', 't1/1', 'high'), ('review-defect', 't1/1', 'high'),
                                        ('review-defect', 't2/1', 'low'), ('review-defect', 't3/1', None)):
            fixture.lifecycle('attribute', '--attempt', attempt, '--kind', kind, '--evidence', 'review',
                              *(['--severity', severity] if severity else []))
        fixture.lifecycle('attribute', '--attempt', 't2/1', '--kind', 'repair-round', '--evidence', 'repair-1')
        card = self.root / 'autopilot.md'
        card.write_text('card\n')
        before = hashlib.sha256(card.read_bytes()).hexdigest()
        result = self.metrics('--since', START, '--until', END)
        self.assertEqual(result['findings']['by_severity'],
                         {'critical': 0, 'high': 2, 'medium': 0, 'low': 1, 'unrated': 1})
        self.assertEqual(result['repairs']['per_ticket'], {'t1': 0, 't2': 1, 't3': 0, 't4': 0})
        first = result['first_pass_verification']
        self.assertEqual((first['passed'], first['failed'], first['rate']), (['t1'], ['t2'], 0.5))
        self.assertEqual((first['numerator'], first['denominator']), (1, 2))
        self.assertEqual(first['without_verification'], ['t3', 't4'])
        halves = result['horizon']['halves']
        self.assertEqual((result['horizon']['midpoint'], [half['spend']['responses'] for half in halves]),
                         (MIDPOINT, [2, 2]))
        self.assertEqual([half['spend']['output'] for half in halves], [20, 20])
        self.assertEqual(result['horizon']['outside_window_responses'], 1)  # t4 starts at the exclusive end
        self.assertEqual(hashlib.sha256(card.read_bytes()).hexdigest(), before)
        self.assertEqual(sorted(path.name for path in self.root.glob('*metrics*')), ['factory-metrics.json'])

    def test_no_evidence_reports_gaps_rather_than_a_rate(self):
        self.fixture.attempt('t1/1', 't1', 'a')
        result = self.metrics()
        self.assertEqual(result['first_pass_verification'], {
            'numerator': 0, 'denominator': 0, 'rate': None, 'passed': [], 'failed': [], 'without_verification': ['t1'],
            'unreadable_evidence': []})
        self.assertIsNone(result['horizon'])
        self.assertEqual(result['findings']['by_severity'],
                         {'critical': 0, 'high': 0, 'medium': 0, 'low': 0, 'unrated': 0})
        self.assertTrue(any('no first verification' in gap for gap in result['coverage']['gaps']))
        self.assertTrue(any('horizon' in gap for gap in result['coverage']['gaps']))

    def test_an_unreadable_first_verification_is_a_gap_not_a_failure(self):
        self.fixture.attempt('t1/1', 't1', 'a', evidence=[str(self.root / 'gone.log.summary.json')])
        first = self.metrics()['first_pass_verification']
        self.assertEqual((first['denominator'], first['failed'], first['unreadable_evidence']),
                         (0, [], ['t1']))

    def test_a_plain_log_is_skipped_and_the_earliest_verification_across_attempts_counts(self):
        plain = self.root / 'wait.log'
        plain.write_text('waiting\n')
        self.fixture.attempt('t1/1', 't1', 'a', evidence=[str(plain), self.check('t1-real', 1)])
        self.fixture.attempt('t2/1', 't2', 'b')  # Its first result ran no verification.
        self.fixture.attempt('t2/2', 't2', 'c', evidence=[self.check('t2-real', 0)])
        first = self.metrics()['first_pass_verification']
        self.assertEqual((first['failed'], first['passed'], first['without_verification'], first['unreadable_evidence']),
                         (['t1'], ['t2'], [], []))

    def test_malformed_verification_summaries_do_not_count_as_passes(self):
        for number, data in enumerate(({'exit_code': False}, {'exit_code': 0},
                                       {'exit_code': 0, 'log': str(self.root / 'another.log')}), 1):
            path = self.root / f'invalid-{number}.log.summary.json'
            path.write_text(json.dumps(data))
            self.fixture.attempt(f't{number}/1', f't{number}', f's{number}', evidence=[str(path)])
        first = self.metrics()['first_pass_verification']
        self.assertEqual((first['rate'], first['denominator'], first['passed'], first['unreadable_evidence']),
                         (None, 0, [], ['t1', 't2', 't3']))

    def test_an_interrupted_zero_status_is_an_evidence_gap(self):
        invalid = self.check('interrupted', 0, interrupted_signal=15)
        self.fixture.attempt('t1/1', 't1', 'a', evidence=[invalid])
        first = self.metrics()['first_pass_verification']
        self.assertEqual((first['rate'], first['denominator'], first['passed'], first['unreadable_evidence']),
                         (None, 0, [], ['t1']))
        self.fixture.attempt('t2/1', 't2', 'b', evidence=[self.check('old-summary', 0)])
        first = self.metrics()['first_pass_verification']
        self.assertEqual((first['rate'], first['denominator'], first['passed'], first['unreadable_evidence']),
                         (1.0, 1, ['t2'], ['t1']))

    def test_host_horizon_counts_excluded_rows_without_changing_spend_report(self):
        self.fixture.attempt('t1/1', 't1', 'a')
        host = self.fixture.claude_host([(START, 'start', 5, []), (END, 'end', 6, []), (None, 'untimed', 7, [])])
        args = ('--host', str(host), '--since', START, '--until', END)
        horizon = self.metrics(*args)['horizon']
        self.assertEqual([half['spend']['output'] for half in horizon['halves']], [5, 0])
        self.assertEqual((horizon['outside_window_responses'], horizon['untimed_responses']), (1, 1))
        self.assertEqual(self.fixture.report(*args)['host']['total']['output'], 5)

    def test_an_existing_defect_can_gain_one_severity_but_cannot_change_it(self):
        self.fixture.attempt('t1/1', 't1', 'a')
        action = ('attribute', '--attempt', 't1/1', '--kind', 'review-defect',
                  '--incident-id', 'known-defect', '--evidence', 'review')
        self.fixture.lifecycle(*action)
        self.fixture.lifecycle(*action, '--severity', 'high')
        self.fixture.lifecycle(*action, '--severity', 'high')
        findings = self.metrics()['findings']
        self.assertEqual((findings['total'], findings['by_severity']['high'], findings['by_severity']['unrated']), (1, 1, 0))
        refused = subprocess.run([sys.executable, '-B', str(spend.LIFECYCLE), *action,
                                  '--state', str(self.fixture.state), '--severity', 'low'],
                                 capture_output=True, text=True)
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn('Incident severity changed', refused.stderr)
        self.assertEqual(self.metrics()['findings'], findings)

    def test_the_metrics_go_only_beside_the_state_and_never_over_it(self):
        self.fixture.attempt('t1/1', 't1', 'a')
        self.metrics()
        self.assertEqual(self.output, self.fixture.state.with_name('factory-metrics.json'))
        self.assertEqual(self.metrics('--output', str(self.root / 'autopilot.md'), code=2).count('--output'), 1)
        self.assertFalse((self.root / 'autopilot.md').exists())
        named = self.root / 'factory-metrics.json'
        named.write_bytes(self.fixture.state.read_bytes())
        process = subprocess.run([sys.executable, '-B', str(spend.SCRIPT), 'factory-metrics', '--state', str(named)],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 2, process.stdout)
        self.assertEqual(named.read_bytes(), self.fixture.state.read_bytes())

    def test_the_default_report_is_unchanged_by_the_new_verb(self):
        self.fixture.attempt('t1/1', 't1', 'a')
        process = subprocess.run([sys.executable, '-B', str(spend.SCRIPT), '--state', str(self.fixture.state)],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout)['accepted_tickets'], ['t1'])


if __name__ == '__main__':
    unittest.main()
