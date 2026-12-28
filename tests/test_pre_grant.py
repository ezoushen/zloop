#!/usr/bin/env python3
"""The owner's one confirmation pre-authorizes re-confirmation, take-over, local delivery and merge, within the
grant's scope and until its expiry; outside it, and for deploy and publish, the owner is asked as before."""
import contextlib
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
import pre_grant
import run_control
import state_files
import test_local_delivery
import test_pr_safety
from test_pr_safety import BASE, PULL, REPO, SHA, SUBMIT

COMMAND = support.script('autopilot_card.py')
LATER = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)).strftime('%Y-%m-%dT%H:%M:%SZ')
PAST = '2020-01-01T00:00:00Z'
DRAFT = """# run — autopilot run card

## Goal
Ship it.

## Acceptance criteria
- [ ] Given x, then y.
      Verify (agent): read it

## Granted actions
All phases; the merge, within the grant below.

## State
confirmed: no
session: claude-1
auto-merge: no
mode: full
board: local
dispatch-effort: medium
review-effort: high
phase: refine
terminal:
history:
evidence:
timer:
resume: `autopilot --take-over`
"""


def granted(text, actions, scope=f'{REPO} {BASE}', until=LATER):
    """`text` with the three grant lines the owner confirms, after its `resume:` line."""
    return text.replace('resume: `autopilot --take-over`\n', 'resume: `autopilot --take-over`\n'
                        f'grant: {actions}\ngrant-scope: {scope}\ngrant-until: {until}\n')


def confirmed(text, actions, scope=f'{REPO} {BASE}', until=LATER, terminal=''):
    """A card the owner confirmed with that grant, as `confirm` leaves it."""
    text = granted(text, actions, scope, until).replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
    text = text.replace('terminal:\n', f'terminal: {terminal}\n') + 'confirmation-item: native:' + 'c' * 64 + '\n'
    return text + f'grant-binding: {pre_grant.binding(text)}\n'


class CardCase(unittest.TestCase):
    def run_card(self, command, text, *args, session='claude-1', record=None, age=60):
        """Run `autopilot_card.py <command>` on a copy of `text`, last changed `age` seconds ago, from Claude session
        `session` holding no T3 credential; `record` is the user messages its own record holds, typed just now.
        Returns the exit code, the card's text and stderr."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / '.scratch/run/autopilot.md'
        path.parent.mkdir(parents=True)
        path.write_text(text)
        changed = datetime.datetime.now().timestamp() - age
        os.utime(path, (changed, changed))
        env = support.without_host_sessions()
        env['CLAUDE_CODE_SESSION_ID'] = session
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        flags = []
        if record is not None:
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
            native = Path(tmp.name) / 'record.jsonl'
            native.write_text(''.join(json.dumps({'type': 'user', 'sessionId': session, 'timestamp': stamp,
                                                  'message': {'role': 'user', 'content': row}}) + '\n'
                                      for row in record))
            flags = ['--native', str(native), '--runtime', 'claude']
        result = subprocess.run([sys.executable, '-B', str(COMMAND), command, str(path), *args, *flags],
                                capture_output=True, text=True, timeout=20, env=env)
        return result.returncode, path.read_text(), result.stderr


class InsideGrant(CardCase):
    def test_the_owners_confirmation_binds_the_grant_and_an_unchanged_card_is_reconfirmed_without_asking(self):
        # Rule: the owner's own confirmation records the binding of what they confirmed, grant included.
        code, text, error = self.run_card('confirm', granted(DRAFT, 'confirm, take-over'), '--words', 'go',
                                          record=['go'])
        self.assertEqual(code, 0, error)
        fields = state_files.state_fields(text)
        self.assertEqual(fields['grant-binding'], pre_grant.binding(text))
        self.assertIsNone(pre_grant.covers(text, 'confirm'))
        # Rule: inside the grant a re-confirmation of the unchanged card asks nothing, from any session.
        code, again, error = self.run_card('confirm', text, '--words', 'go', session='claude-2')
        self.assertEqual(code, 0, error)
        after = state_files.state_fields(again)
        self.assertEqual({key: after[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')},
                         {key: fields[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')})
        self.assertEqual(after['session'], 'claude-2')

    def test_a_legacy_take_over_inside_the_grant_asks_nothing(self):
        text = confirmed(DRAFT, 'take-over', terminal='waiting-on-user')
        code, taken, error = self.run_card('take-over', text)
        self.assertEqual(code, 0, error)
        fields = state_files.state_fields(taken)
        self.assertEqual((fields['terminal'], fields['take-over-item']),
                         ('', 'grant:' + state_files.state_fields(text)['grant-binding']))
        self.assertIn('waiting-on-user', fields['history'])

    def test_a_managed_take_over_inside_the_grant_asks_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        card = Path(tmp.name) / '.scratch/run/autopilot.md'
        card.parent.mkdir(parents=True)
        card.write_text(confirmed(DRAFT, 'take-over', terminal='waiting-on-user'))
        run_control.adopt(card, 'confirmation')
        state = run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1')
        self.assertEqual(state_files.state_fields(state['card_text'])['terminal'], '')
        self.assertEqual(state['events'][-1]['source']['kind'], 'grant')


class LocalUnderGrant(test_local_delivery.LocalDelivery):
    """Local delivery passes on the grant while it covers `local-delivery`, and asks once it does not."""
    locals().update(dict.fromkeys((name for name in dir(test_local_delivery.LocalDelivery) if name.startswith('test_')),
                                  None))  # Only this class's own test runs here.

    def test_local_delivery_inside_the_grant_passes_and_outside_it_asks(self):
        self.card.write_text(granted(self.card.read_text(), 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        fields = state_files.state_fields(self.card.read_text())
        self.assertTrue(state_files.local_eligible(self.card, fields))
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertFalse(state_files.local_eligible(self.card, fields))
        text = self.card.read_text()
        narrowed = text.replace('grant: take-over, local-delivery', 'grant: take-over')
        self.card.write_text(narrowed)
        self.assertFalse(state_files.local_eligible(self.card, state_files.state_fields(narrowed)))


class OutsideGrant(CardCase):
    def test_an_action_the_grant_does_not_list_asks_the_owner(self):
        text = confirmed(DRAFT, 'confirm', terminal='waiting-on-user')
        self.assertIn('does not list take-over', pre_grant.covers(text, 'take-over'))
        code, after, error = self.run_card('take-over', text)
        self.assertNotEqual(code, 0)
        self.assertIn('--native', error)
        self.assertEqual(after, text)

    def test_a_card_changed_since_the_confirmation_is_confirmed_again_only_by_the_owner(self):
        for change in (('Ship it.', 'Ship something else.'), ('Given x, then y.', 'Given x, then z.'),
                       ('the merge, within', 'the merge and a deploy, within'), (f'{REPO} {BASE}', f'{REPO} main')):
            with self.subTest(change=change[1]):
                text = confirmed(DRAFT, 'confirm, take-over').replace(*change)
                self.assertIn('as it now reads', pre_grant.covers(text, 'confirm'))
                code, after, error = self.run_card('confirm', text, '--words', 'go')
                self.assertNotEqual(code, 0)
                self.assertEqual(after, text)

    def test_a_target_outside_the_scope_is_not_covered(self):
        text = confirmed(DRAFT, 'merge')
        self.assertIsNone(pre_grant.covers(text, 'merge', scope=(REPO, BASE)))
        self.assertIn('outside', pre_grant.covers(text, 'merge', scope=(REPO, 'main')))
        self.assertIn('outside', pre_grant.covers(text, 'merge', scope=('other/repo', BASE)))

    def test_the_grant_never_resumes_a_run_the_user_paused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        card = Path(tmp.name) / '.scratch/run/autopilot.md'
        card.parent.mkdir(parents=True)
        card.write_text(confirmed(DRAFT, 'take-over', terminal='paused-by-user'))
        run_control.adopt(card, 'confirmation')
        with self.assertRaisesRegex(Exception, 'paused'):
            run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1')

    def test_a_grant_needs_the_owners_own_confirmation(self):
        direct = granted(DRAFT, 'take-over').replace('mode: full', 'mode: direct')
        code, after, error = self.run_card('confirm', direct, '--words', 'go')
        self.assertNotEqual(code, 0)
        self.assertIn("owner's own confirmation", error)
        self.assertEqual(after, direct)


class ExpiredGrant(CardCase):
    def test_an_expired_grant_covers_nothing_and_each_action_asks(self):
        text = confirmed(DRAFT, 'confirm, take-over, merge', until=PAST, terminal='waiting-on-user')
        for action in ('confirm', 'take-over', 'merge'):
            self.assertIn('expired', pre_grant.covers(text, action))
        code, after, error = self.run_card('take-over', text)
        self.assertNotEqual(code, 0)
        self.assertEqual(after, text)
        code, after, error = self.run_card('confirm', text, '--words', 'go')
        self.assertNotEqual(code, 0)
        self.assertEqual(after, text)

    def test_a_grant_that_has_already_expired_is_refused_at_confirmation(self):
        code, after, error = self.run_card('confirm', granted(DRAFT, 'take-over', until=PAST), '--words', 'go',
                                           record=['go'])
        self.assertNotEqual(code, 0)
        self.assertIn('grant-until', error)


class MergeUnderGrant(unittest.TestCase):
    def setUp(self):
        self.github = test_pr_safety.PRSafety()
        self.github.setUp()
        self.addCleanup(self.github.doCleanups)
        self.github.replies[f'api --hostname github.com {test_pr_safety.BRANCH}'] = {
            'name': BASE, 'protected': True, 'protection': {'enabled': True,
                'required_status_checks': {'enforcement_level': 'everyone', 'contexts': ['checks']}}}

    def card(self, scenario, actions='merge', scope=f'{REPO} {BASE}', until=LATER):
        card = support.run_card(self.github.root / '.scratch' / scenario / 'autopilot.md', phase='pr')
        text = card.read_text().replace('confirmed: 2026-10-27 "go"', 'confirmed: 2026-10-27 "go"\nconfirmed-by: human')
        text += f'confirmation-item: native:{"c" * 64}\ngrant: {actions}\ngrant-scope: {scope}\ngrant-until: {until}\n'
        card.write_text(text + f'grant-binding: {pre_grant.binding(text)}\n')
        run_control.adopt(card, 'confirmation')
        self.github.pull_from(card)
        (card.parent / 'reports').mkdir()
        return card

    def reviewed(self, card, head):
        (card.parent / 'reports' / 'spec-review.md').write_text(f'---\nreview_head: {head}\n---\n')

    @contextlib.contextmanager
    def proven(self):
        self.github.fixture.write_text(json.dumps(self.github.replies))
        with patch.dict(os.environ, self.github.env, clear=True), contextlib.chdir(self.github.root), \
                patch.object(run_control, 'delivery_problem', return_value=None):
            yield

    def test_the_grant_merges_the_reviewed_head_and_records_it(self):
        card = self.card('merged')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven():
            submission = json.loads(run_control.merge(card, 1, 12, SHA, 'squash'))
        self.assertEqual((submission['head'], submission['authorization'], submission['outcome']),
                         (SHA, 'pre-grant', 'merged'))
        state = json.loads(card.with_name('autopilot-control.json').read_text())
        self.assertEqual(state['merge_submission']['head'], SHA)
        self.assertEqual(state['merge_grant']['authorization'], 'pre-grant')

    def test_a_head_a_review_fix_moved_merges_once_reviewed_with_no_new_ask(self):
        moved = 'b' * 40
        card = self.card('moved')
        self.reviewed(card, SHA)
        pull = self.github.replies[f'api --hostname github.com {PULL}']
        pull['head'] = dict(pull['head'], sha=moved)
        self.github.mergeable()
        submit = SUBMIT.replace(SHA, moved)
        self.github.replies[submit] = self.github.replies.pop(SUBMIT)
        self.github.replies[submit]['then'][f'api --hostname github.com {PULL}']['head']['sha'] = moved
        with self.proven(), self.assertRaisesRegex(ValueError, 'not the reviewed head'):
            run_control.merge(card, 1, 12, moved, 'squash')
        self.reviewed(card, moved)
        with self.proven():
            submission = json.loads(run_control.merge(card, 1, 12, moved, 'squash'))
        self.assertEqual((submission['head'], submission['outcome']), (moved, 'merged'))

    def test_outside_the_grant_or_after_it_the_merge_asks_the_owner(self):
        for scenario, options in (('unlisted', {'actions': 'take-over'}), ('other-base', {'scope': f'{REPO} main'}),
                                  ('expired', {'until': PAST})):
            with self.subTest(scenario=scenario):
                card = self.card(scenario, **options)
                self.reviewed(card, SHA)
                self.github.mergeable()
                with self.proven(), self.assertRaisesRegex(Exception, 'merge grant'):
                    run_control.merge(card, 1, 12, SHA, 'squash')
                calls = self.github.calls.read_text() if self.github.calls.exists() else ''
                self.assertNotIn(SUBMIT.split(), [json.loads(line) for line in calls.splitlines()])


class PerActionStays(CardCase):
    def test_deploy_and_publish_cannot_be_granted(self):
        for action in ('deploy', 'publish'):
            with self.subTest(action=action):
                draft = granted(DRAFT, f'take-over, {action}')
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn('asked per action at the exact head', error)
                self.assertEqual(after, draft)

    def test_no_grant_ever_covers_deploy_or_publish(self):
        text = confirmed(DRAFT, 'confirm, take-over, merge')
        for action in ('deploy', 'publish'):
            self.assertIn('asked per action at the exact head', pre_grant.covers(text, action))


class Docs(unittest.TestCase):
    def read(self, path):
        return ' '.join((support.ROOT / path).read_text().split())

    def test_the_docs_describe_the_pre_authorization_and_keep_deploy_and_publish_per_action(self):
        self.assertIn('Deploy and publish are never granted ahead: each is asked at the exact head.',
                      self.read('runtime/ask/reserved.md'))
        self.assertIn('Deploy and publish are never granted ahead: each is asked at the exact head it acts on.',
                      self.read('docs/adr/0033-one-confirmation-pre-authorizes-the-run.md'))
        self.assertIn('`resume --grant` needs no command (not after a user pause), `merge` no recorded grant.',
                      self.read('runtime/workers/control.md'))
        self.assertIn("or a run card's grant that lists `merge`", self.read('runtime/board/approval-path.md'))
        self.assertIn("The owner's confirmation of the card is the one ask for the actions its `grant:` lists.",
                      self.read('skills/autopilot/run-card.md'))
        self.assertIn('merging without `--auto-merge` or a covering grant', self.read('skills/autopilot/SKILL.md'))


if __name__ == '__main__':
    unittest.main()
