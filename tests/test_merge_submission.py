#!/usr/bin/env python3
"""Exercise the managed merge through the CLI against a fake GitHub: one head-pinned submission, GitHub's readback."""
import contextlib
import json
import os
import subprocess
import time
import unittest
from unittest.mock import patch

import support
import run_control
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

    def grant(self, scenario, target=('--merge-pr', '12')):
        self.card = support.run_card(self.github.root / scenario / 'autopilot.md', phase='pr')
        self.control = self.card.with_name('autopilot-control.json')
        self.github.grant(self.card, target=target)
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
        self.github.structure_delivered(self.card)
        during = self.github.root / 'during.json'
        self.github.mergeable(keep=[(self.control, during)])
        result = self.merge(2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [*TARGET, READ, SUBMIT.split(), READ])
        pending = json.loads(during.read_text())
        self.assertEqual((pending['revision'], pending['merge_submission']), (3, {
            'repo': 'fixture/zloop', 'base': 'release/next', 'pr': 12, 'head': 'a' * 40,
            'method': 'squash', 'authorization': 'merge-grant-1', 'outcome': 'pending'}))
        self.assertEqual(json.loads(result.stdout)['outcome'], 'merged')
        self.assertEqual(self.state()['merge_submission']['outcome'], 'merged')
        self.assertIn('terminal:\n', self.card.read_text())

    def test_by_rule_direct_card_refuses_auto_merge(self):
        # Rule: a card confirmed by rule was never confirmed by the user, so the command they type grants it no merge,
        # and a grant such a card already holds submits none.
        refusal = 'a card confirmed by rule delivers its PR for the user to merge'
        card = support.run_card(self.github.root / 'by-rule' / 'autopilot.md', phase='pr', mode='direct',
                                confirmed='2026-12-01 by rule "fix the typo"')
        adopted = self.github.run_cli('run_control.py', 'adopt', str(card), '--source', 'direct run')
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        record = card.with_name('autopilot-control.json')
        before = card.read_bytes(), record.read_bytes()
        self.assert_waiting(self.github.approve_resume(card), refusal)
        self.assertEqual((card.read_bytes(), record.read_bytes()), before)
        self.grant('held')
        self.github.structure_delivered(self.card)
        self.github.mergeable()
        state = self.state()
        state['card_text'] = state['card_text'].replace('confirmed: 2026-10-27 "go"',
                                                        'confirmed: 2026-10-27 by rule "go"')
        self.control.write_text(json.dumps(state))
        self.card.write_text(state['card_text'])
        self.assert_waiting(self.merge(2), refusal)
        self.assertNotIn(SUBMIT.split(), self.calls())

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

    def test_a_merge_the_user_typed_before_the_pr_opened_waits_until_every_criterion_is_proven(self):
        # Rule: a user who types the command once PR 12 is open has its list of what is unproven; one who typed it
        # before has not, whichever target the host then records, so the script submits only what could end `delivered`.
        for name, target, created in (('planned', ('--merge-base', BASE), '2999-01-01T00:00:00Z'),
                                      ('named', ('--merge-pr', '12'), '2999-01-01T00:00:00Z'),
                                      ('unknown', ('--merge-pr', '12'), None)):
            with self.subTest(name=name):
                self.github.replies[f'api --hostname github.com {PULL}']['created_at'] = created
                subprocess.run(['git', 'symbolic-ref', 'HEAD', f'refs/heads/feat/{name}'], cwd=self.github.root, check=True)
                self.grant(f'.scratch/{name}', target=target)
                self.github.pull_from(self.card)
                self.github.mergeable()
                before = self.card.read_bytes(), self.control.read_bytes()
                refused = self.merge(2)
                self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
                self.assertIn(f'delivery verification failed: {name}: its local board has no tickets', refused.stderr)
                self.assertNotIn(SUBMIT.split(), self.calls())
                self.assertEqual((self.card.read_bytes(), self.control.read_bytes()), before)
        # GitHub gives whole seconds: within the opening one nobody can say which came first.
        typed = next(event['source']['at'] for event in self.state()['events'] if event['id'] == 'merge-grant-1')
        self.github.replies[f'api --hostname github.com {PULL}']['created_at'] = time.strftime(
            '%Y-%m-%dT%H:%M:%SZ', time.gmtime(int(typed)))
        self.assertIn('delivery verification failed', self.merge(2).stderr)
        report = self.card.with_name('reports') / 'spec-review.md'
        report.parent.mkdir()
        with patch.dict(os.environ, self.github.env, clear=True), contextlib.chdir(self.github.root), \
                patch.object(run_control, 'delivery_problem', return_value=None) as proven:
            report.write_text(f'---\nreview_head: {"b" * 40}\n---\n')
            with self.assertRaisesRegex(ValueError, 'not the reviewed head'):
                run_control.merge(self.card, 2, 12, SHA, 'squash')
            self.assertNotIn(SUBMIT.split(), self.calls())
            report.write_text(f'---\nreview_head: {SHA}\n---\n')
            self.assertEqual(json.loads(run_control.merge(self.card, 2, 12, SHA, 'squash'))['outcome'], 'merged')
            proven.assert_called_with(self.card, completion=True)

    def test_post_open_merge_requires_reviewed_head_and_structural_delivery(self):
        # Rule: a user who typed the command once the PR was open waives only the unproven criteria: the delivery's
        # structural checks and the reviewed head still hold.
        self.grant('.scratch/post-open')
        self.github.pull_from(self.card)
        self.github.mergeable()
        before = self.card.read_bytes(), self.control.read_bytes()
        unreviewed = self.merge(2)
        self.assertNotEqual(unreviewed.returncode, 0, unreviewed.stdout)
        self.assertIn('delivery verification failed', unreviewed.stderr)
        self.assertNotIn(SUBMIT.split(), self.calls())
        self.assertEqual((self.card.read_bytes(), self.control.read_bytes()), before)
        report = self.card.with_name('reports') / 'spec-review.md'
        report.parent.mkdir()
        unproven = lambda card, completion=False: 'criterion 1 is not proven' if completion else None
        with patch.dict(os.environ, self.github.env, clear=True), contextlib.chdir(self.github.root), \
                patch.object(run_control, 'delivery_problem', side_effect=unproven):
            report.write_text(f'---\nreview_head: {"b" * 40}\n---\n')
            with self.assertRaisesRegex(ValueError, 'not the reviewed head'):
                run_control.merge(self.card, 2, 12, SHA, 'squash')
            self.assertNotIn(SUBMIT.split(), self.calls())
            report.write_text(f'---\nreview_head: {SHA}\n---\n')
            self.assertEqual(json.loads(run_control.merge(self.card, 2, 12, SHA, 'squash'))['outcome'], 'merged')

    def test_a_submission_github_refuses_is_spent_and_never_sent_again(self):
        self.grant('refused')
        self.github.structure_delivered(self.card)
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
                self.github.structure_delivered(self.card)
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
                self.assertEqual(terminal.returncode, 2)
                self.assertIn('delivery verification failed', terminal.stderr)
                self.assertEqual((self.card.read_bytes(),self.control.read_bytes()),before)
                self.assertEqual(self.calls().count(SUBMIT.split()), 1)
                self.github.replies[f'api --hostname github.com {PULL}'] = {
                    'number': 12, 'state': 'open', 'base': {'ref': BASE, 'repo': {'full_name': 'fixture/zloop'}},
                    'head': {'sha': SHA}, 'created_at': '2026-01-01T00:00:00Z'}


if __name__ == '__main__':
    unittest.main()
