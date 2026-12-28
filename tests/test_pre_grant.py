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


@contextlib.contextmanager
def bound(session):
    """A shell that exports only Claude session `session` and no T3 conversation."""
    env = support.without_host_sessions()
    env.pop('T3CODE_THREAD_ID', None)
    env['CLAUDE_CODE_SESSION_ID'] = session
    with patch.dict(os.environ, env, clear=True):
        yield


def managed(test, text):
    """An adopted managed card holding `text`."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    card = Path(tmp.name) / '.scratch/run/autopilot.md'
    card.parent.mkdir(parents=True)
    card.write_text(text)
    run_control.adopt(card, 'confirmation')
    return card


class CardCase(unittest.TestCase):
    def run_card(self, command, text, *args, session='claude-1', record=None, age=60, thread=None):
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
        if thread:
            env['T3CODE_THREAD_ID'] = thread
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
        # Rule: inside the grant a re-confirmation of the unchanged card asks nothing from a session it binds.
        code, again, error = self.run_card('confirm', text, '--words', 'go')
        self.assertEqual(code, 0, error)
        after = state_files.state_fields(again)
        self.assertEqual({key: after[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')},
                         {key: fields[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')})
        self.assertEqual(after['session'], 'claude-1')

    def test_a_reconfirmation_on_the_grant_writes_no_local_receipt(self):
        # Rule: re-confirming on the grant writes no local-delivery receipt; only the owner's own proof does.
        text = confirmed(DRAFT, 'confirm') + 'intent-thread: thread-1\n'
        # Rule: a session the card's T3 conversation hosts re-confirms on the grant and the card then names it.
        code, again, error = self.run_card('confirm', text, '--words', 'go', session='claude-2', thread='thread-1')
        self.assertEqual(code, 0, error)
        self.assertEqual(state_files.state_fields(again)['session'], 'claude-2, thread-1')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / '.scratch/run/autopilot.md'
        path.parent.mkdir(parents=True)
        path.write_text(text)
        env = support.without_host_sessions()
        env['CLAUDE_CODE_SESSION_ID'] = 'claude-1'
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'confirm', str(path), '--words', 'go'],
                                capture_output=True, text=True, timeout=20, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(path.with_name('local-confirmation.json').exists())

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
        with bound('claude-1'):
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
        # Rule: an ended delivery is judged at its passing publish probe: one probed inside the grant stays delivered
        # after the grant expires, and one probed after the expiry is refused.
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertTrue(state_files.local_eligible(self.card, dict(fields, terminal='delivered-local')))
        late = dict(fields, terminal='delivered-local', **{'publish-probe': 'ok 2999-01-02T00:00:00Z local'})
        self.assertFalse(state_files.local_eligible(self.card, late))
        # Rule: the delivery check that comes before a local end judges the grant now.
        board = support.load_script('next_tickets.py', 'next_tickets_pre_grant')
        board.ROOT, board.ISSUES = self.repo, self.repo / '.scratch'
        expired = 'the grant expired at'

        def refused():
            return [p for p in board.delivery_problems('run', local_evidence='feat/run: x delivery passed') if expired in p]

        self.assertFalse(refused())
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertTrue(refused())
        # Rule: once the end is recorded inside the grant, the same check (the stop hook's) passes after the expiry.
        self.card.write_text(text.replace('terminal:\n', 'terminal: delivered-local\n'))
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertFalse(refused())
        self.card.write_text(text)
        # Rule: a card changed since the confirmation is outside the grant.
        self.card.write_text(text.replace('## Goal\nx', '## Goal\ny'))
        self.assertFalse(state_files.local_eligible(self.card, fields))
        self.card.write_text(text)

    def test_an_adopted_run_past_its_grant_names_the_expiry_and_the_owners_next_step(self):
        self.card.write_text(granted(self.card.read_text(), 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        run_control.adopt(self.card, 'confirmation')
        fields = run_control.card_fields(self.card)
        self.assertIsNone(state_files.local_problem(self.card, fields))
        # Rule: past its expiry the refusal says the grant expired and that only a fresh confirmed card delivers
        # locally, since an adopted card cannot be confirmed again.
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            problem = state_files.local_problem(self.card, fields)
        self.assertIn('the grant expired at', problem)
        self.assertIn('a fresh card the owner confirms', problem)
        # Rule: a publish probe repeated after the expiry fails with the same refusal, not a route error.
        probe = support.load_script('publish_probe.py', 'publish_probe_pre_grant')
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertEqual(probe.probe(self.card), (False, problem))
        # Rule: a run that delivers through GitHub needs no grant, so the expired local grant leaves its probe alone.
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)), \
                patch.object(probe.pr_safety, 'repository', return_value=REPO), \
                patch.object(probe.pr_safety, 'command', return_value=''), \
                patch.object(probe.pr_safety, 'api', return_value={'permissions': {'push': True}}):
            self.assertEqual(probe.probe(self.card), (True, REPO))

    def test_a_grant_that_does_not_list_local_delivery_leaves_todays_check(self):
        # Rule: outside the grant local delivery is decided as it would be without one: by the owner's confirmation.
        self.card.write_text(granted(self.card.read_text(), 'take-over', f'{test_pr_safety.REPO} main'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        fields = state_files.state_fields(self.card.read_text())
        self.assertTrue(state_files.local_eligible(self.card, fields))
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertTrue(state_files.local_eligible(self.card, fields))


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
        card = managed(self, confirmed(DRAFT, 'take-over', terminal='paused-by-user'))
        with bound('claude-1'), self.assertRaisesRegex(Exception, 'paused'):
            run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1')
        # The legacy take-over keeps the same exclusion.
        text = confirmed(DRAFT, 'take-over', terminal='paused-by-user')
        code, after, error = self.run_card('take-over', text)
        self.assertNotEqual(code, 0)
        self.assertEqual(after, text)

    def test_a_session_the_card_does_not_bind_takes_nothing_over_on_the_grant(self):
        text = confirmed(DRAFT, 'confirm, take-over', terminal='waiting-on-user')
        for command, args in (('take-over', ()), ('confirm', ('--words', 'go'))):
            with self.subTest(command=command):
                code, after, error = self.run_card(command, text, *args, session='claude-2')
                self.assertNotEqual(code, 0)
                self.assertEqual(after, text)
        card = managed(self, text)
        with bound('claude-2'), self.assertRaisesRegex(Exception, 'does not bind'):
            run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1')

    def test_a_managed_take_over_outside_the_grant_asks(self):
        for name, text, detail in (
                ('unlisted', confirmed(DRAFT, 'confirm', terminal='waiting-on-user'), 'does not list take-over'),
                ('expired', confirmed(DRAFT, 'take-over', until=PAST, terminal='waiting-on-user'), 'expired'),
                ('changed', confirmed(DRAFT, 'take-over', terminal='waiting-on-user').replace('Ship it.', 'Ship more.'),
                 'as it now reads')):
            with self.subTest(name=name):
                card = managed(self, text)
                with bound('claude-1'), self.assertRaisesRegex(Exception, detail):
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

    def test_the_grant_covers_one_merge_submission(self):
        card = self.card('once', actions='take-over, merge')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven():
            run_control.merge(card, 1, 12, SHA, 'squash')
        state = json.loads(card.with_name('autopilot-control.json').read_text())
        with bound('host-1'):
            state = run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', state['revision'], 'again')
        self.github.mergeable()
        with self.proven(), self.assertRaisesRegex(Exception, 'already covered one merge'):
            run_control.merge(card, state['revision'], 12, SHA, 'squash')

    def test_a_merge_on_the_grant_is_recorded_merged_only_while_the_grant_still_reads_as_confirmed(self):
        card = self.card('recorded')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven():
            run_control.merge(card, 1, 12, SHA, 'squash')
        control = card.with_name('autopilot-control.json')
        state = json.loads(control.read_text())
        state['card_text'] = state['card_text'].replace(f'grant-scope: {REPO} {BASE}', f'grant-scope: {REPO} main')
        control.write_text(json.dumps(state))
        with self.proven(), self.assertRaisesRegex(Exception, 'merge grant'):
            run_control.require_grant(card, state, state_files.state_fields(state['card_text']))

    def test_a_merge_made_on_the_grant_is_recorded_after_the_grant_expires(self):
        # Rule: the merge is judged at its submission: recording it later, past grant-until, still uses that grant.
        card = self.card('late')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven():
            run_control.merge(card, 1, 12, SHA, 'squash')
        state = json.loads(card.with_name('autopilot-control.json').read_text())
        values = state_files.state_fields(state['card_text'])
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            grant = run_control.require_grant(card, state, values)
        self.assertEqual((grant['authorization'], grant['repo'], grant['base']), ('pre-grant', REPO, BASE))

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


class LoadedByPath(unittest.TestCase):
    def test_a_hook_loads_state_files_by_its_path_alone(self):
        # Rule: the stop hook loads state_files by file path, with no scripts folder on the import path.
        code = ('import importlib.util, sys; spec = importlib.util.spec_from_file_location("state_files", sys.argv[1]); '
                'spec.loader.exec_module(importlib.util.module_from_spec(spec))')
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, '-I', '-c', code, str(support.script('state_files.py'))],
                                    capture_output=True, text=True, timeout=20, cwd=folder)
        self.assertEqual(result.returncode, 0, result.stderr)


class Docs(unittest.TestCase):
    def read(self, path):
        return ' '.join((support.ROOT / path).read_text().split())

    def test_the_docs_describe_the_pre_authorization_and_keep_deploy_and_publish_per_action(self):
        self.assertIn('Deploy and publish are never granted ahead: each is asked at the exact head.',
                      self.read('runtime/ask/reserved.md'))
        self.assertIn('deploy and publish are never granted ahead, each is asked at the exact head it acts on.',
                      self.read('docs/adr/0033-one-confirmation-pre-authorizes-the-run.md'))
        self.assertIn('`resume --grant` needs no command (not after a user pause), `merge` no recorded grant.',
                      self.read('runtime/workers/control.md'))
        self.assertIn("or a run card's grant that lists `merge`", self.read('runtime/board/approval-path.md'))
        self.assertIn("The owner's confirmation of the card is the one ask for the actions its `grant:` lists.",
                      self.read('skills/autopilot/run-card.md'))
        self.assertIn('merging without `--auto-merge` or a covering grant', self.read('skills/autopilot/SKILL.md'))


if __name__ == '__main__':
    unittest.main()
