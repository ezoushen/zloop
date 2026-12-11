#!/usr/bin/env python3
"""Exercise the managed merge through the CLI against a fake GitHub: one head-pinned submission, GitHub's readback."""
import json
import unittest

import support
import test_pr_safety
from test_pr_safety import BASE, BRANCH, PULL, RULES, SHA, SUBMIT

READ = ['api', '--hostname', 'github.com', PULL]
TARGET = [READ, ['api', '--hostname', 'github.com', BRANCH],
          ['api', '--hostname', 'github.com', '--paginate', '--slurp', RULES], READ]


class MergeSubmission(unittest.TestCase):
    def setUp(self):
        self.github = test_pr_safety.PRSafety()
        self.github.setUp()
        self.addCleanup(self.github.doCleanups)
        self.github.replies[f'api --hostname github.com {BRANCH}'] = {
            'name': BASE, 'protected': True, 'protection': {'enabled': True,
                'required_status_checks': {'enforcement_level': 'everyone', 'contexts': ['checks']}}}

    def grant(self, scenario):
        self.card = support.run_card(self.github.root / scenario / 'autopilot.md', phase='pr')
        self.control = self.card.with_name('autopilot-control.json')
        self.github.grant(self.card)
        self.github.calls.write_text('')

    def state(self):
        return json.loads(self.control.read_bytes())

    def calls(self):
        return [json.loads(line) for line in self.github.calls.read_text().splitlines()]

    def merge(self, revision, head=SHA):
        return self.github.run_cli('run_control.py', 'merge', str(self.card), '--expect', str(revision),
                                   '--merge-pr', '12', '--head', head, '--method', 'squash')

    def end(self, request='merged'):
        return self.github.run_cli('run_control.py', 'end', str(self.card), '--expect', '3',
                                   '--terminal', 'merged', '--request-id', request,
                                   '--source', 'untrusted operator summary', '--reason', 'record PR outcome')

    def assert_waiting(self, result, detail):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('waiting-on-user:', result.stderr)
        self.assertIn(detail, result.stderr)

    def test_a_grant_merges_the_reviewed_head_once_and_records_it_before_asking_github(self):
        self.grant('merged')
        during = self.github.root / 'during.json'
        self.github.mergeable(keep=[(self.control, during)])
        result = self.merge(2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [*TARGET, READ, READ, SUBMIT.split(), READ])
        pending = json.loads(during.read_text())
        self.assertEqual((pending['revision'], pending['merge_submission']), (3, {
            'repo': 'fixture/zloop', 'base': 'release/next', 'pr': 12, 'head': 'a' * 40,
            'method': 'squash', 'authorization': 'merge-grant-1', 'outcome': 'pending'}))
        self.assertEqual(json.loads(result.stdout)['outcome'], 'merged')
        self.assertEqual(self.state()['merge_submission']['outcome'], 'merged')
        self.assertIn('terminal:\n', self.card.read_text())

    def test_nothing_is_submitted_unless_github_reports_the_reviewed_head_clean(self):
        self.grant('not-ready')
        before = self.card.read_bytes(), self.control.read_bytes()
        self.github.mergeable()
        self.assert_waiting(self.merge(2, 'b' * 40), 'reviewed head')
        for state in ('blocked', 'unstable', 'dirty', 'behind', 'draft'):
            with self.subTest(state=state):
                self.github.mergeable(state)
                self.assert_waiting(self.merge(2), f'GitHub reports the pull request `{state}`, not `clean`')
        self.assertNotIn(SUBMIT.split(), self.calls())
        self.assertEqual((self.card.read_bytes(), self.control.read_bytes()), before)

    def test_a_submission_github_refuses_is_spent_and_never_sent_again(self):
        self.grant('refused')
        card = self.card.read_bytes()
        self.github.mergeable()
        del self.github.replies[SUBMIT]
        self.assert_waiting(self.merge(2), 'GitHub did not merge the pull request')
        self.assertEqual(self.state()['merge_submission']['outcome'], 'uncertain')
        after = self.control.read_bytes()
        self.github.mergeable()
        self.assert_waiting(self.merge(3), 'already consumed')
        self.assertEqual(self.calls().count(SUBMIT.split()), 1)
        self.assertEqual((self.card.read_bytes(), self.control.read_bytes()), (card, after))

    def test_only_githubs_own_readback_marks_the_run_merged(self):
        other = lambda **changes: lambda merged: {**merged, **changes}
        for scenario, after, outcome, detail in (
                ('retargeted', other(base={'ref': 'other', 'repo': {'full_name': 'fixture/zloop'}}), 'mismatch', 'does not match'),
                ('moved', other(head={'sha': 'b' * 40}), 'mismatch', 'does not match'),
                ('wrong-repo', other(base={'ref': BASE, 'repo': {'full_name': 'other/zloop'}}), 'mismatch', 'does not match'),
                ('wrong-number', other(number=13), 'mismatch', 'does not match'),
                ('closed-unmerged', other(merged=False), 'mismatch', 'does not match'),
                ('unavailable', lambda merged: None, 'uncertain', 'readback is unavailable'),
                ('confirmed', None, 'merged', None)):
            with self.subTest(scenario=scenario):
                self.grant(scenario)
                self.github.mergeable(after=after)
                used = self.merge(2)
                before = self.card.read_bytes(), self.control.read_bytes()
                self.github.replies[f'api --hostname github.com {PULL}'] = self.github.replies[SUBMIT]['then'][
                    f'api --hostname github.com {PULL}']
                if detail:
                    self.assert_waiting(used, detail)
                    self.assert_waiting(self.end(), detail)
                    self.assertEqual((self.card.read_bytes(), self.control.read_bytes()), before)
                else:
                    self.assertEqual(used.returncode, 0, used.stderr)
                self.assertEqual(self.state()['merge_submission']['outcome'], outcome)
                self.assert_waiting(self.merge(3), 'already consumed')
                self.github.replies[f'api --hostname github.com {PULL}'] = {
                    'number': 12, 'state': 'closed', 'merged': True,
                    'base': {'ref': BASE, 'repo': {'full_name': 'fixture/zloop'}}, 'head': {'sha': SHA}}
                terminal = self.end()
                self.assertEqual(terminal.returncode, 0, terminal.stderr)
                self.assertEqual(json.loads(terminal.stdout)['terminal'], 'merged')
                self.assertEqual(self.state()['merge_submission']['outcome'], 'merged')
                self.assertEqual(self.calls().count(SUBMIT.split()), 1)
                self.github.replies[f'api --hostname github.com {PULL}'] = {
                    'number': 12, 'state': 'open', 'base': {'ref': BASE, 'repo': {'full_name': 'fixture/zloop'}},
                    'head': {'sha': SHA}}


if __name__ == '__main__':
    unittest.main()
