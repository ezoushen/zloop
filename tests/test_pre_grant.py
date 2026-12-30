#!/usr/bin/env python3
"""The owner's one confirmation pre-authorizes re-confirmation, take-over, local delivery and merge, within the
grant's scope and until its expiry; outside it, and for deploy and publish, the owner is asked as before."""
import contextlib
import datetime
import io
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
import autopilot_card
import external_authorization
import test_local_delivery
import test_pr_safety
from t3_intent_fixture import T3Read
from test_external_authorization import APPROVED, FakeService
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

## Pause list
Any deploy.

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


RUN = Path('.scratch/run/autopilot.md')  # Every card here but the merge scenarios' belongs to the run `run`.


def binding(text, card=RUN):
    return pre_grant.binding(card, text)


def covers(text, action, card=RUN, **options):
    return pre_grant.covers(card, text, action, **options)


def granted(text, actions, scope=f'{REPO} {BASE}', until=LATER):
    """`text` with the three grant lines the owner confirms, after its `resume:` line."""
    return text.replace('resume: `autopilot --take-over`\n', 'resume: `autopilot --take-over`\n'
                        f'grant: {actions}\ngrant-scope: {scope}\ngrant-until: {until}\n')


def confirmed(text, actions, scope=f'{REPO} {BASE}', until=LATER, terminal=''):
    """A card the owner confirmed with that grant, as `confirm` leaves it."""
    text = granted(text, actions, scope, until).replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
    text = text.replace('terminal:\n', f'terminal: {terminal}\n') + 'confirmation-item: native:' + 'c' * 64 + '\n'
    return text + f'grant-binding: {binding(text)}\n'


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
        self.assertEqual(fields['grant-binding'], binding(text))
        self.assertIsNone(covers(text, 'confirm'))
        # Rule: inside the grant a re-confirmation of the unchanged card asks nothing from a session it binds.
        code, again, error = self.run_card('confirm', text)
        self.assertEqual(code, 0, error)
        after = state_files.state_fields(again)
        self.assertEqual({key: after[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')},
                         {key: fields[key] for key in ('confirmed', 'confirmed-by', 'confirmation-item', 'grant-binding')})
        self.assertEqual(after['session'], 'claude-1')

    def test_a_reconfirmation_on_the_grant_writes_no_local_receipt(self):
        # Rule: re-confirming on the grant writes no local-delivery receipt; only the owner's own proof does.
        text = confirmed(DRAFT + 'intent-thread: thread-1\n', 'confirm')
        # Rule: a session the card's T3 conversation hosts re-confirms on the grant and the card then names it.
        code, again, error = self.run_card('confirm', text, session='claude-2', thread='thread-1')
        self.assertEqual(code, 0, error)
        self.assertEqual(state_files.state_fields(again)['session'], 'claude-2, thread-1')
        self.assertIsNone(covers(again, 'confirm'))  # The binding follows the session it now names.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / '.scratch/run/autopilot.md'
        path.parent.mkdir(parents=True)
        path.write_text(text)
        env = support.without_host_sessions()
        env['CLAUDE_CODE_SESSION_ID'] = 'claude-1'
        for name in ('T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(name, None)
        result = subprocess.run([sys.executable, '-B', str(COMMAND), 'confirm', str(path)],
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
        self.assertIsNone(covers(taken, 'take-over'))
        # Rule: a take-over that binds another session, from the card's T3 conversation, carries the grant to it.
        text = confirmed(DRAFT + 'intent-thread: thread-1\n', 'take-over', terminal='waiting-on-user')
        code, taken, error = self.run_card('take-over', text, session='claude-2', thread='thread-1')
        self.assertEqual(code, 0, error)
        self.assertEqual(state_files.state_fields(taken)['session'], 'claude-2, thread-1')
        self.assertIsNone(covers(taken, 'take-over'))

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
        event, reference = state['events'][-1], 'grant:' + state_files.state_fields(state['card_text'])['grant-binding']
        self.assertEqual((event['source']['kind'], event['reason']), ('grant', 'resume on the grant'))
        # Rule: the card says why the run was resumed, in the caller's words.
        self.assertEqual(state_files.state_fields(state['card_text'])['evidence'], f'{reference}: resume on the grant')
        self.assertIsNone(pre_grant.covers(card, state['card_text'], 'take-over'))

    def test_a_managed_take_over_that_binds_a_new_session_keeps_the_grant(self):
        card = managed(self, confirmed(DRAFT + 'intent-thread: thread-1\n', 'take-over', terminal='waiting-on-user'))
        with bound('claude-2'), patch.dict(os.environ, {'T3CODE_THREAD_ID': 'thread-1'}):
            state = run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1')
        self.assertEqual(state_files.state_fields(state['card_text'])['session'], 'claude-1, claude-2')
        self.assertIsNone(pre_grant.covers(card, state['card_text'], 'take-over'))

    def test_a_managed_resume_on_the_grant_applies_the_level_options(self):
        # Rule: a level option on a granted take-over sets that step's level, a split option winning over `--effort`.
        card = managed(self, confirmed(DRAFT, 'take-over', terminal='waiting-on-user'))
        argv = [str(support.script('run_control.py')), 'resume', str(card), '--grant', '--expect', '1',
                '--request-id', 'resume', '--reason', 'continue', '--effort', 'low', '--review-effort', 'max']
        with bound('claude-1'), patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()):
            run_control.main()
        values = run_control.card_fields(card)
        self.assertEqual((values['dispatch-effort'], values['review-effort']), ('low', 'max'))

    def test_a_managed_resume_the_owner_approves_applies_the_levels_the_request_names(self):
        # Rule: the levels are part of what the owner approves, and only an approved request applies them.
        card = managed(self, confirmed(DRAFT, 'take-over', terminal='waiting-on-user'))
        argv = [str(support.script('run_control.py')), 'resume', str(card), '--authorize', '--expect', '1',
                '--request-id', 'resume', '--reason', 'continue', '--dispatch-effort', 'xhigh']
        service = FakeService()

        def run():
            error = io.StringIO()
            with bound('claude-1'), patch.object(external_authorization, 'client', return_value=service), \
                    patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(error):
                try:
                    run_control.main()
                except SystemExit as stopped:
                    return stopped.code, error.getvalue()
            return 0, error.getvalue()

        code, error = run()
        self.assertEqual(code, 2, error)
        self.assertEqual(service.opened[-1][0]['target'], {'dispatch_effort': 'xhigh'})
        self.assertEqual(run_control.card_fields(card)['dispatch-effort'], 'medium')
        service.answer = dict(APPROVED, statement='5' * 64)
        code, error = run()
        self.assertEqual(code, 0, error)
        values = run_control.card_fields(card)
        self.assertEqual((values['dispatch-effort'], values['review-effort']), ('xhigh', 'high'))

    def test_an_answer_the_owner_gives_inside_the_grant_is_recorded_not_dropped(self):
        # Rule: the grant answers only a bare confirm; words the owner typed are proven and replace the confirmation.
        text = confirmed(DRAFT, 'confirm')
        code, after, error = self.run_card('confirm', text, '--words', 'yes to the new card', record=['yes to the new card'])
        self.assertEqual(code, 0, error)
        before, fields = state_files.state_fields(text), state_files.state_fields(after)
        self.assertIn('"yes to the new card"', fields['confirmed'])
        self.assertNotEqual(fields['confirmation-item'], before['confirmation-item'])
        self.assertIsNone(covers(after, 'confirm'))
        for args, record in ((('--words', 'yes to the new card'), None), ((), ['yes to the new card']),
                             (('--confirmed-by', 'relayed(agent)'), None), (('--confirmed-by', 'human'), None)):
            # Words with no proof, a record with no words, and a claimed source are not a bare confirm.
            with self.subTest(args=args):
                code, after, error = self.run_card('confirm', text, *args, record=record)
                self.assertNotEqual(code, 0)
                self.assertEqual(after, text)

    def test_a_confirm_that_asks_the_authorization_service_is_not_answered_by_the_grant(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        card = Path(tmp.name) / '.scratch/run/autopilot.md'
        card.parent.mkdir(parents=True)
        text = confirmed(DRAFT, 'confirm')
        card.write_text(text)
        service, error = FakeService(), io.StringIO()
        with bound('claude-1'), patch.object(external_authorization, 'client', return_value=service), \
                patch.object(sys, 'argv', [str(COMMAND), 'confirm', str(card), '--authorize']), \
                contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as stopped:
            autopilot_card.main()
        self.assertEqual(stopped.exception.code, 2, error.getvalue())
        self.assertEqual([fields['action'] for fields, _ in service.opened], ['confirm'])
        self.assertEqual(card.read_text(), text)

    def test_a_take_over_that_asks_the_authorization_service_is_not_answered_by_the_grant(self):
        # Rule: --authorize asks the authorization service even inside a take-over grant.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        card = Path(tmp.name) / '.scratch/run/autopilot.md'
        card.parent.mkdir(parents=True)
        text = confirmed(DRAFT, 'take-over', terminal='waiting-on-user')
        card.write_text(text)
        service, error = FakeService(), io.StringIO()
        with bound('claude-1'), patch.object(external_authorization, 'client', return_value=service), \
                patch.object(sys, 'argv', [str(COMMAND), 'take-over', str(card), '--authorize']), \
                contextlib.redirect_stderr(error), self.assertRaises(SystemExit) as stopped:
            autopilot_card.main()
        self.assertEqual(stopped.exception.code, 2, error.getvalue())
        self.assertEqual([fields['action'] for fields, _ in service.opened], ['take-over'])
        self.assertEqual(card.read_text(), text)

    def test_a_take_over_the_owner_approves_binds_an_unbound_session_and_keeps_the_grant(self):
        # Rule: this is the way out the refusals of an unbound session name.
        card = managed(self, confirmed(DRAFT, 'take-over, local-delivery', 'local'))
        proof = {'request': '1' * 32, 'statement': '2' * 64, 'origin': 'account-only', 'human_presence_proved': False}
        with bound('claude-2'), patch.object(external_authorization, 'authorized', return_value=proof):
            fields = run_control.card_fields(card)
            refusal = run_control.unbound_local_end(fields)
            self.assertIn('--authorize', refusal)
            self.assertIn('resume --grant', refusal)
            state = run_control.transition(card, '', {'kind': 'authorized'}, 'approved take-over', 1, 'resume-1',
                                           authorize=True)
            self.assertIsNone(run_control.unbound_local_end(state_files.state_fields(state['card_text'])))
        self.assertIsNone(pre_grant.covers(card, state['card_text'], 'local-delivery'))

    def test_a_shell_with_only_a_t3_thread_cannot_spend_an_authorized_resume_without_binding_a_session(self):
        # Rule: an unbound shell exporting only T3CODE_THREAD_ID, no session IDs, or a malformed host ID is refused
        # before calling external authorization on a granted run.
        card = managed(self, confirmed(DRAFT, 'take-over, local-delivery', 'local'))
        for name, extra in (('t3 thread only', {'T3CODE_THREAD_ID': 'thread-2'}),
                            ('no session IDs', {}),
                            ('malformed host ID', {'CLAUDE_CODE_SESSION_ID': 'bad session!'})):
            with self.subTest(shell=name):
                env = support.without_host_sessions()
                env.pop('T3CODE_THREAD_ID', None)
                env.update(extra)
                with patch.dict(os.environ, env, clear=True), \
                        patch.object(external_authorization, 'authorized',
                                     side_effect=AssertionError('must not spend an approval')) as authorized:
                    with self.assertRaisesRegex(ValueError, 'no host session ID is exported here'):
                        run_control.transition(card, '', {'kind': 'authorized'}, 'approved take-over', 1, 'resume-1',
                                               authorize=True)
                authorized.assert_not_called()
        self.assertEqual(run_control.card_fields(card)['session'], 'claude-1')
        # Rule: an ungranted managed run also refuses a T3-thread-only or malformed-host shell before spending approval.
        plain = DRAFT.replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human') + (
            'confirmation-item: native:' + 'c' * 64 + '\n')
        ungranted = managed(self, plain)
        for name, extra in (('ungranted t3 thread only', {'T3CODE_THREAD_ID': 'thread-2'}),
                            ('ungranted malformed host ID', {'CLAUDE_CODE_SESSION_ID': 'bad session!'})):
            with self.subTest(shell=name):
                env = support.without_host_sessions()
                env.pop('T3CODE_THREAD_ID', None)
                env.update(extra)
                with patch.dict(os.environ, env, clear=True), \
                        patch.object(external_authorization, 'authorized',
                                     side_effect=AssertionError('must not spend an approval')) as authorized:
                    with self.assertRaisesRegex(ValueError, 'no host session ID is exported here'):
                        run_control.transition(ungranted, '', {'kind': 'authorized'}, 'approved take-over', 1,
                                               'resume-u', authorize=True)
                authorized.assert_not_called()
        self.assertEqual(run_control.card_fields(ungranted)['session'], 'claude-1')
        # Rule: with T3CODE_THREAD_ID set alongside a new host session, authorized resume binds that session.
        proof = {'request': '1' * 32, 'statement': '2' * 64, 'origin': 'account-only', 'human_presence_proved': False}
        with bound('claude-2'), patch.dict(os.environ, {'T3CODE_THREAD_ID': 'thread-2'}), \
                patch.object(external_authorization, 'authorized', return_value=proof):
            state = run_control.transition(card, '', {'kind': 'authorized'}, 'approved take-over', 1, 'resume-2',
                                           authorize=True)
        self.assertEqual(state_files.state_fields(state['card_text'])['session'], 'claude-1, claude-2')
        self.assertIsNone(pre_grant.covers(card, state['card_text'], 'local-delivery'))
        # Rule: a shell carrying only a T3 thread the card already binds still resumes via --authorize.
        bound_card = managed(self, confirmed(DRAFT + 'intent-thread: thread-1\n', 'take-over', terminal='blocked'))
        env = support.without_host_sessions()
        env['T3CODE_THREAD_ID'] = 'thread-1'
        with patch.dict(os.environ, env, clear=True), \
                patch.object(external_authorization, 'authorized', return_value=proof):
            state = run_control.transition(bound_card, '', {'kind': 'authorized'}, 'approved take-over', 1, 'resume-3',
                                           authorize=True)
        self.assertEqual(state_files.state_fields(state['card_text'])['terminal'], '')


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

    def test_an_explicit_delivery_local_card_past_its_grant_names_the_expiry_on_probe(self):
        # Rule: an explicit `delivery: local` card past its grant reports the grant refusal, not a generic route error.
        self.git('remote', 'add', 'origin', f'https://github.com/{REPO}.git')
        self.card.write_text(granted(self.card.read_text() + 'delivery: local\n', 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        probe = support.load_script('publish_probe.py', 'publish_probe_explicit_local')
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            ok, detail = probe.probe(self.card)
        self.assertFalse(ok)
        self.assertIn('the grant expired at', detail)
        self.assertIn('a fresh card the owner confirms', detail)

    def test_deleting_or_removing_local_grant_lines_on_a_legacy_card_refuses_local_delivery(self):
        # Rule: editing or removing grant lines on a confirmed legacy card invalidates its local receipt instead of
        # falling back to the no-pre-authorization rule.
        self.card.write_text(granted(self.card.read_text(), 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        original = self.card.read_text()
        self.assertTrue(state_files.local_eligible(self.card, state_files.state_fields(original)))
        cases = (
            ('all grant lines deleted', ''.join(line for line in original.splitlines(keepends=True)
                                                if not line.startswith(('grant:', 'grant-scope:', 'grant-until:',
                                                                        'grant-binding:')))),
            ('grant lines deleted, binding kept', ''.join(line for line in original.splitlines(keepends=True)
                                                          if not line.startswith(('grant:', 'grant-scope:',
                                                                                  'grant-until:')))),
            ('local-delivery dropped from grant', original.replace('grant: take-over, local-delivery',
                                                                   'grant: take-over')),
        )
        probe = support.load_script('publish_probe.py', 'publish_probe_legacy_grant_removed')
        for name, edited in cases:
            with self.subTest(case=name):
                self.card.write_text(edited)
                fields = state_files.state_fields(edited)
                self.assertFalse(state_files.local_eligible(self.card, fields))
                problem = state_files.local_problem(self.card, fields)
                self.assertIn('grant lines changed since the owner confirmed', problem)
                ok, detail = probe.probe(self.card)
                self.assertFalse(ok)
                self.assertIn('grant lines changed since the owner confirmed', detail)
        self.card.write_text(original)

    def test_editing_grant_scope_or_until_on_a_non_local_grant_voids_the_local_receipt(self):
        # Rule: the local confirmation receipt binds all three grant lines, not only `grant:`.
        self.card.write_text(granted(self.card.read_text(), 'take-over', f'{test_pr_safety.REPO} main'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        original = self.card.read_text()
        for name, old, new in (
                ('changed scope', f'grant-scope: {test_pr_safety.REPO} main', f'grant-scope: {test_pr_safety.REPO} dev'),
                ('changed expiry', f'grant-until: {LATER}', 'grant-until: 2998-01-01T00:00:00Z')):
            with self.subTest(case=name):
                edited = original.replace(old, new)
                self.card.write_text(edited)
                fields = state_files.state_fields(edited)
                self.assertFalse(state_files.local_eligible(self.card, fields))
                self.assertIn('grant lines changed since the owner confirmed', state_files.local_problem(self.card, fields))
        self.card.write_text(original)

    def test_a_pre_pr_receipt_without_grant_keys_is_refused_accurately_for_active_and_ended_runs(self):
        # Rule: a receipt without grant keys (from before grant lines were bound, or when grant lines were added after
        # confirmation) is refused with an accurate message on both active and ended runs, never a generic remote error.
        self.card.write_text(granted(self.card.read_text(), 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        receipt_path = self.card.with_name('local-confirmation.json')
        receipt = json.loads(receipt_path.read_text())
        for key in pre_grant.LINES:
            receipt['binding'].pop(key, None)
        receipt_path.write_text(json.dumps(receipt))
        probe = support.load_script('publish_probe.py', 'publish_probe_pre_pr_receipt')
        # Active legacy run.
        fields = state_files.state_fields(self.card.read_text())
        self.assertFalse(state_files.local_eligible(self.card, fields))
        self.assertIn("does not bind the card's grant lines", state_files.local_problem(self.card, fields))
        ok, detail = probe.probe(self.card)
        self.assertFalse(ok)
        self.assertIn("does not bind the card's grant lines", detail)
        # Ended delivered-local run (what the Stop hook checks).
        ended = dict(fields, terminal='delivered-local')
        self.assertFalse(state_files.local_eligible(self.card, ended))
        self.assertIn("does not bind the card's grant lines",
                      state_files.local_problem(self.card, ended, 'delivered-local'))

    def test_adding_grant_lines_after_confirmation_without_a_grant_voids_the_local_receipt(self):
        # Rule: adding grant lines to a card confirmed without a grant voids its local receipt with an accurate refusal.
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        self.card.write_text(granted(self.card.read_text(), 'take-over', f'{test_pr_safety.REPO} main'))
        fields = state_files.state_fields(self.card.read_text())
        self.assertFalse(state_files.local_eligible(self.card, fields))
        self.assertIn("does not bind the card's grant lines", state_files.local_problem(self.card, fields))

    def test_a_card_routed_to_local_delivery_after_its_confirmation_is_confirmed_anew_with_a_receipt(self):
        # Rule: a changed route is outside the grant, so the owner's new confirmation writes the receipt it needs.
        host = T3Read(self, self.bin, self.environment)
        command = host.command(support.script('autopilot_card.py'), 'confirm', str(self.card), '--words', 'go')

        def confirm():
            host.accept(self.command(*command, code=2), 'go')
            self.command(*command)

        self.card.write_text(granted(self.card.read_text(), 'confirm, local-delivery', 'local'))
        confirm()
        receipt = self.card.with_name('local-confirmation.json')
        first = receipt.read_text()
        self.git('remote', 'add', 'origin', 'unused')
        self.card.write_text(self.card.read_text() + 'delivery: local\n')
        self.assertIn('as it now reads', pre_grant.covers(self.card, self.card.read_text(), 'confirm'))
        confirm()
        self.assertNotEqual(receipt.read_text(), first)
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.assertIn('ok ', self.cli('publish_probe', self.card))

    def test_a_session_the_card_does_not_bind_delivers_nothing_locally_on_the_grant(self):
        board = support.load_script('next_tickets.py', 'next_tickets_unbound')
        board.ROOT, board.ISSUES = self.repo, self.repo / '.scratch'

        def refused():
            return [problem for problem in board.delivery_problems('run', local_evidence='feat/run: x delivery passed')
                    if 'does not bind' in problem]

        self.card.write_text(granted(self.card.read_text(), 'take-over, local-delivery', 'local'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        with bound('host-1'):
            self.assertFalse(refused())
        with bound('stranger'):
            problems = refused()
            self.assertTrue(problems)
            # Rule: a legacy card cannot use `resume --grant`, so its refusal does not suggest it.
            self.assertNotIn('resume --grant', problems[0])
            self.assertIn('autopilot --take-over', problems[0])
            # Rule: an end already recorded is not judged again by whoever reads it, such as another session's hook.
            text = self.card.read_text()
            self.card.write_text(text.replace('terminal:\n', 'terminal: delivered-local\n'))
            self.assertFalse(refused())
            self.card.write_text(text)

    def test_a_grant_that_does_not_list_local_delivery_leaves_todays_check(self):
        # Rule: outside the grant local delivery is decided as it would be without one: by the owner's confirmation.
        self.card.write_text(granted(self.card.read_text(), 'take-over', f'{test_pr_safety.REPO} main'))
        self.confirm()
        self.cli('autopilot_card', 'phase', self.card, 'refine')
        self.cli('publish_probe', self.card)
        fields = state_files.state_fields(self.card.read_text())
        self.assertTrue(state_files.local_eligible(self.card, fields))
        with bound('stranger'):
            # Rule: a grant that does not list local delivery adds no session check.
            self.assertIsNone(run_control.unbound_local_end(fields))
        with patch.object(pre_grant, 'now', return_value=datetime.datetime(2999, 1, 1, tzinfo=datetime.timezone.utc)):
            self.assertTrue(state_files.local_eligible(self.card, fields))


class OutsideGrant(CardCase):
    def test_stop_condition_edit_invalidates_grant(self):
        # Rule: the owner confirms the stop rule too, so changing it afterwards voids the grant.
        draft = DRAFT.replace('## Granted actions', '## Stop condition\nDelivered with a PR.\n\n## Granted actions')
        kept = confirmed(draft, 'merge')
        self.assertIsNone(covers(kept, 'merge'))
        self.assertIn('as it now reads', covers(kept.replace('Delivered with a PR.', 'Merged.'), 'merge') or '')

    def test_an_action_the_grant_does_not_list_asks_the_owner(self):
        text = confirmed(DRAFT, 'confirm', terminal='waiting-on-user')
        self.assertIn('does not list take-over', covers(text, 'take-over'))
        code, after, error = self.run_card('take-over', text)
        self.assertNotEqual(code, 0)
        self.assertIn('--native', error)
        self.assertEqual(after, text)

    def test_a_card_changed_since_the_confirmation_is_confirmed_again_only_by_the_owner(self):
        draft = DRAFT + 'delivery: pr-only\nintent-thread: thread-1\n'
        for change in (('Ship it.', 'Ship something else.'), ('Given x, then y.', 'Given x, then z.'),
                       ('the merge, within', 'the merge and a deploy, within'), ('Any deploy.', 'Nothing.'),
                       ('mode: full', 'mode: direct'), ('board: local', 'board: https://example.test/board'),
                       ('delivery: pr-only', 'delivery: local'), ('session: claude-1', 'session: claude-1, claude-9'),
                       ('intent-thread: thread-1', 'intent-thread: thread-9'),
                       ('grant: confirm, take-over', 'grant: confirm, take-over, merge'), (f'{REPO} {BASE}', f'{REPO} main'),
                       (f'grant-until: {LATER}', 'grant-until: 2998-01-01T00:00:00Z'), ('"go"', '"go on"'),
                       ('confirmed-by: human', 'confirmed-by: relayed(agent)'), ('native:' + 'c' * 64, 'native:' + 'd' * 64)):
            with self.subTest(change=change[1]):
                kept = confirmed(draft, 'confirm, take-over')
                self.assertIsNone(covers(kept, 'confirm'))
                self.assertIn(change[0], kept)
                text = kept.replace(*change)
                self.assertIn('as it now reads', covers(text, 'confirm'))
                code, after, error = self.run_card('confirm', text)
                self.assertNotEqual(code, 0)
                self.assertEqual(after, text)

    def test_a_target_outside_the_scope_is_not_covered(self):
        text = confirmed(DRAFT, 'merge')
        self.assertIsNone(covers(text, 'merge', scope=(REPO, BASE)))
        self.assertIsNone(covers(text, 'merge', scope=(REPO.upper(), BASE)))
        upper = confirmed(DRAFT, 'merge', scope=f'{REPO.upper()} {BASE}')
        self.assertIsNone(covers(upper, 'merge', scope=(REPO, BASE)))
        self.assertIn('outside', covers(text, 'merge', scope=(REPO, 'main')))
        self.assertIn('outside', covers(text, 'merge', scope=('other/repo', BASE)))

    def test_invalid_grant_lines_are_refused_by_parse_covers_and_confirm(self):
        # Rule: every grant-line validation constraint refuses malformed grants at both confirmation and use.
        cases = (
            ('empty grant', ' , ', f'{REPO} {BASE}', LATER, 'lists no action'),
            ('unknown action', 'approve', f'{REPO} {BASE}', LATER, 'grants only'),
            ('malformed scope', 'take-over', 'not-a-repo main', LATER, '`grant-scope:` is'),
            ('too many scope tokens', 'take-over', f'{REPO} {BASE} extra', LATER, '`grant-scope:` is'),
            ('merge with local scope', 'merge', 'local', LATER, 'a merge needs'),
            ('local-delivery with repo scope', 'local-delivery', f'{REPO} {BASE}', LATER, 'local delivery needs'),
            ('bad expiry format', 'take-over', f'{REPO} {BASE}', '2099-01-01', '`grant-until:` is a UTC time'),
            ('missing expiry', 'take-over', f'{REPO} {BASE}', '', '`grant-until:` is a UTC time'),
        )
        for name, actions, scope, until, expected in cases:
            with self.subTest(case=name):
                draft = granted(DRAFT, actions, scope=scope, until=until)
                self.assertIn(expected, covers(draft, 'take-over'))
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn(expected, error)
                self.assertEqual(after, draft)

    def test_duplicate_bound_sections_are_refused(self):
        # Rule: a second heading for any bound section breaks the grant and is refused at confirmation.
        card = DRAFT.replace('## Granted actions', '## Stop condition\nDelivered.\n\n## Granted actions')
        for heading in pre_grant.SECTIONS:
            with self.subTest(heading=heading):
                text = confirmed(card, 'confirm, take-over, merge') + f'\n## {heading}\nExtra.\n'
                self.assertIn(f'Duplicate ## {heading} section', covers(text, 'merge'))
                self.assertIn(f'Duplicate ## {heading} section', covers(text, 'confirm'))
                code, after, error = self.run_card('confirm', text)
                self.assertNotEqual(code, 0)
                self.assertIn(f'Duplicate ## {heading} section', error)
                self.assertEqual(after, text)
                # Confirmation of a draft carrying duplicate bound sections is refused before recording anything.
                draft = granted(card, 'confirm, take-over') + f'\n## {heading}\nExtra.\n'
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn(f'Duplicate ## {heading} section', error)
                self.assertEqual(after, draft)
        # Rule: near-duplicate ATX headings (extra/tab spaces, leading space, closing hashes, case) are refused too.
        for variant in ('##  Pause list', '##\tPause list', '## Pause  list', '## Pause list ##',
                        ' ## Pause list', '## pause list'):
            with self.subTest(variant=variant):
                text = confirmed(DRAFT, 'merge') + f'\n{variant}\nExtra.\n'
                self.assertIn('Duplicate ## Pause list section', covers(text, 'merge'))
        # Rule: indented `##` lines or `##<tab>` inside a bound section do not truncate what the binding covers.
        fenced = DRAFT.replace(
            '- [ ] Given x, then y.\n      Verify (agent): read it',
            '- [ ] first\n      Verify (agent): run\n      ```sh\n  ## build\n      make\n      ```\n'
            '- [ ] second strict\n      Verify (agent): check')
        kept = confirmed(fenced, 'merge')
        self.assertIsNone(covers(kept, 'merge'))
        self.assertIn('as it now reads', covers(kept.replace('second strict', 'second weakened'), 'merge'))
        # Rule: valid fenced code blocks holding non-bound headings, nested bash blocks inside four-backtick or tilde
        # fences, inline code spans, or literal list-item fence lines are accepted and do not truncate the enclosing
        # section body.
        for name, block in (
                ('column-0 backtick fence', '```markdown\n## Notes\nexample\n```\nKeep shipping.'),
                ('indented backtick fence', '- [ ] example\n  ```markdown\n  ## Notes\n  ```\n  Keep shipping.'),
                ('tilde fence', '~~~\n## Notes\n~~~\nKeep shipping.'),
                ('four-backtick fence holding triple backticks',
                 '````markdown\n```\n## Notes\n````\nKeep shipping.'),
                ('four-backtick fence holding bash block',
                 '````markdown\n```bash\necho hi\n```\n````\nKeep shipping.'),
                ('tilde fence holding triple backticks',
                 '~~~\n```\n## Notes\n~~~\nKeep shipping.'),
                ('tilde fence holding backtick fence with info string',
                 '~~~\n```bash\n## Notes\n```\n~~~\nKeep shipping.'),
                ('backtick fence holding inline code span',
                 '```markdown\n```x```\n## Notes\n```\nKeep shipping.'),
                ('backtick fence holding literal list-item fence line',
                 '```markdown\n- ```bash\n  echo hi\n```\nKeep shipping.')):
            with self.subTest(fence=name):
                with_fence = DRAFT.replace('Ship it.', f'Ship it.\n{block}')
                kept = confirmed(with_fence, 'merge')
                self.assertIsNone(covers(kept, 'merge'))
                self.assertIn('as it now reads', covers(kept.replace('Keep shipping.', 'Stop shipping.'), 'merge'))
        # Rule: any bound section heading appearing inside a code fence is refused even when another copy is visible
        # outside a fence, so mispaired fences cannot hide real bound sections behind fenced examples.
        for name, block, expected in (
                ('column-0 backtick fence', '```markdown\n## Goal\nexample\n```\nKeep shipping.',
                 '## Goal section appears inside a code fence'),
                ('indented backtick fence', '- [ ] example\n  ```markdown\n  ## Goal\n  ```\n  Keep shipping.',
                 '## Goal section appears inside a code fence'),
                ('tilde fence', '~~~\n## Pause list\n~~~\nKeep shipping.',
                 '## Pause list section appears inside a code fence'),
                ('four-backtick fence holding triple backticks',
                 '````markdown\n```\n## Goal\n````\nKeep shipping.',
                 '## Goal section appears inside a code fence'),
                ('tilde fence holding triple backticks',
                 '~~~\n```\n## Pause list\n~~~\nKeep shipping.',
                 '## Pause list section appears inside a code fence'),
                ('tilde fence holding backtick fence with info string',
                 '~~~\n```bash\n## Pause list\n```\n~~~\nKeep shipping.',
                 '## Pause list section appears inside a code fence'),
                ('backtick fence holding inline code span',
                 '```markdown\n```x```\n## Goal\n```\nKeep shipping.',
                 '## Goal section appears inside a code fence'),
                ('backtick info-string line inside backtick fence',
                 '```markdown\n```bash\n## Goal\n```\nKeep shipping.',
                 '## Goal section appears inside a code fence'),
                ('tilde info-string line inside tilde fence',
                 '~~~markdown\n~~~bash\n## Goal\n~~~\nKeep shipping.',
                 '## Goal section appears inside a code fence')):
            with self.subTest(fenced_heading=name):
                draft = granted(DRAFT.replace('Ship it.', f'Ship it.\n{block}'), 'confirm, take-over, merge')
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn(expected, error)
                self.assertEqual(after, draft)
                broken = (draft.replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
                          + 'confirmation-item: native:' + 'c' * 64 + '\ngrant-binding: ' + 'a' * 64 + '\n')
                refusal = covers(broken, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)
        # Rule: an inline code span like ```x``` does not open a fence.
        inline = DRAFT.replace('Ship it.', 'Ship it.\n ```x``` ')
        kept_inline = confirmed(inline, 'merge')
        self.assertIsNone(covers(kept_inline, 'merge'))
        self.assertIn('Duplicate ## Pause list section', covers(kept_inline + '\n## Pause list\nExtra.\n', 'merge'))
        # Rule: four-space indented ``` lines are not Markdown fences, so headings between them stay bound and
        # duplicates between them are refused.
        four_space = DRAFT.replace('## Pause list\nAny deploy.', '    ```\n## Pause list\nAny deploy.\n    ```')
        kept_four = confirmed(four_space, 'merge')
        self.assertIsNone(covers(kept_four, 'merge'))
        self.assertIn('as it now reads', covers(kept_four.replace('Any deploy.', 'Nothing.'), 'merge'))
        self.assertIn('Duplicate ## Pause list section',
                      covers(confirmed(DRAFT, 'merge') + '\n    ```\n## Pause list\nExtra.\n    ```\n', 'merge'))
        # Rule: a mispaired or enclosing fence cannot hide a bound section; confirm and covers refuse it with the
        # fenced-heading error.
        mispaired_cases = (
            ('bound sections wrapped inside a closed fence',
             lambda text: text.replace(
                 '## Granted actions\n', '## Stop condition\n```\n## Granted actions\n').replace(
                 '## State\n', '```\n## State\n'),
             '## Granted actions section appears inside a code fence'),
            ('stray fence before Granted actions and Pause list',
             lambda text: text.replace(
                 '## Granted actions\n', '## Stop condition\n```\n## Granted actions\n').replace(
                 '## State\n', '```bash\necho hi\n```\n## State\n'),
             '## Granted actions section appears inside a code fence'),
            ('list-item fence closed after Pause list',
             lambda text: text.replace(
                 'Verify (agent): read it', 'Verify (agent): read it\n  ```').replace(
                 '## State\n', '```bash\necho hi\n```\n## State\n'),
             '## Granted actions section appears inside a code fence'),
        )
        for name, mutate, expected in mispaired_cases:
            with self.subTest(mispaired=name):
                draft = mutate(granted(DRAFT, 'confirm, take-over, merge'))
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn(expected, error)
                self.assertEqual(after, draft)
                broken = mutate(confirmed(DRAFT, 'confirm, take-over, merge'))
                refusal = covers(broken, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)
        # Rule: an unclosed code fence anywhere in the card is refused by confirm and covers so later bound sections
        # cannot be swallowed silently.
        unclosed_cases = (
            ('before Goal', lambda text: text.replace('## Goal\n', '```markdown\n## Goal\n')),
            ('in Stop condition', lambda text: text.replace('## State\n', '## Stop condition\n```\n\n## State\n')),
            ('inside Goal', lambda text: text.replace('Ship it.', 'Ship it.\n```markdown\nunclosed')),
        )
        for name, mutate in unclosed_cases:
            with self.subTest(unclosed=name):
                draft = mutate(granted(DRAFT, 'confirm, take-over, merge'))
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn('Unclosed code fence', error)
                self.assertEqual(after, draft)
                broken = mutate(confirmed(DRAFT, 'confirm, take-over, merge'))
                refusal = covers(broken, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn('Unclosed code fence', refusal)
        # Rule: an owner's typed take-over still resumes a card with a duplicate section and leaves its grant broken.
        dup = confirmed(DRAFT, 'take-over', terminal='waiting-on-user') + '\n## Pause list\nExtra.\n'
        code, after, error = self.run_card('take-over', dup, record=['/zloop:autopilot --take-over'])
        self.assertEqual(code, 0, error)
        self.assertIn('Duplicate ## Pause list section', covers(after, 'take-over'))

    def test_mispaired_fences_hiding_bound_sections_beside_example_copies_are_refused(self):
        # Rule: when a mispaired fence puts real Granted actions / Pause list inside a fence and a later fenced example
        # leaves one copy outside, confirm and covers still refuse the card rather than signing the example sections.
        example = '## Notes\n```\n## Granted actions\nExample actions.\n\n## Pause list\nExample pause.\n```\n\n'
        cases = (
            ('stray bare fence + bash block',
             '## Stop condition\n```\n',
             example + '```bash\necho hi\n```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('stray bare fence + later bare fence',
             '## Stop condition\n```\n',
             example + '```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('list item fence opened at 4 spaces and closed at 2 spaces',
             '## Stop condition\n- item\n\n    ```\n    code\n  ```\n',
             example + '```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('unclosed fence inside a list item',
             '## Stop condition\n- item\n  ```\n  code\n',
             example + '```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('HTML comment wrapping a bare fence',
             '## Stop condition\n<!--\n```\n-->\n',
             example + '<!--\n```\n-->\n\n',
             '## Granted actions section appears inside a code fence'),
            ('stray bare fence + list-item example closed at 4 spaces (no part c)',
             '## Stop condition\n```\n',
             '## Notes\n- example\n  ```\n  ## Granted actions\n  Example actions.\n\n  ## Pause list\n'
             '  Example pause.\n    ```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('bullet-line fence in part (a)',
             '## Stop condition\n- ```\n  example\n  ```\n',
             example + '```bash\necho hi\n```\n\n',
             'list-item line'),
            ('stray bare fence + bullet-line bash fence in part (c)',
             '## Stop condition\n```\n',
             example + '- ```bash\n  echo hi\n  ```\n\n',
             '## Granted actions section appears inside a code fence'),
            ('stray bare fence + bullet-line bare fence in part (c)',
             '## Stop condition\n```\n',
             example + '- ```\n  echo hi\n  ```\n\n',
             '## Granted actions section appears inside a code fence'),
        )
        for name, prefix, suffix, expected in cases:
            with self.subTest(case=name):
                draft = (
                    granted(DRAFT, 'confirm, take-over, merge')
                    .replace('## Granted actions\n', prefix + '## Granted actions\n')
                    .replace('## State\n', suffix + '## State\n')
                )
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0, f'confirm accepted {name}')
                self.assertIn(expected, error)
                self.assertEqual(after, draft)
                # Rule: covers() refuses the card before comparing grant-binding, both as written and after editing
                # the real Pause list.
                forged = (
                    draft
                    .replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
                    + 'confirmation-item: native:' + 'c' * 64 + '\ngrant-binding: ' + 'a' * 64 + '\n'
                )
                refusal = covers(forged, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)
                edited_refusal = covers(forged.replace('Any deploy.', 'Nothing.'), 'merge')
                self.assertIsNotNone(edited_refusal)
                self.assertIn(expected, edited_refusal)

    def test_code_fence_opened_on_a_list_item_line_is_refused_with_an_accurate_message(self):
        # Rule: a valid code fence opened on a bullet or numbered list-item line fails safe with an accurate message
        # instead of the misleading "Unclosed code fence in card" error.
        cases = (
            ('dash bare fence', '- ```\n  example\n  ```'),
            ('dash bash fence', '- ```bash\n  echo hi\n  ```'),
            ('asterisk tilde fence', '* ~~~\n  example\n  ~~~'),
            ('plus fence', '+ ```\n  example\n  ```'),
            ('ordered list fence', '1. ```sh\n   echo hi\n   ```'),
            ('indented dash fence', '  - ```\n    example\n    ```'),
        )
        for name, block in cases:
            with self.subTest(case=name):
                draft = granted(DRAFT, 'confirm, take-over, merge').replace(
                    '## State\n', f'## Stop condition\n{block}\n\n## State\n')
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0)
                self.assertIn('list-item line', error)
                self.assertNotIn('Unclosed code fence', error)
                self.assertEqual(after, draft)
                broken = (draft.replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
                          + 'confirmation-item: native:' + 'c' * 64 + '\ngrant-binding: ' + 'a' * 64 + '\n')
                refusal = covers(broken, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn('list-item line', refusal)
                self.assertNotIn('Unclosed code fence', refusal)
        # Rule: an inline code span on a bullet line and a bullet-line backtick fence inside a tilde fence stay valid.
        for name, addition in (
                ('inline code span on bullet line', '- ```x```'),
                ('bullet-line backtick fence inside tilde fence', '~~~markdown\n- ```bash\n  echo hi\n  ```\n~~~')):
            with self.subTest(valid=name):
                card = DRAFT.replace('Ship it.', f'Ship it.\n{addition}\nKeep shipping.')
                kept = confirmed(card, 'merge')
                self.assertIsNone(covers(kept, 'merge'))
                self.assertIn('as it now reads', covers(kept.replace('Keep shipping.', 'Stop shipping.'), 'merge'))

    def test_html_blocks_and_misread_list_item_fences_cannot_truncate_a_bound_section(self):
        # Rule: a `## ` line inside an HTML comment or HTML block in a bound section does not cut the signed section
        # short; the full section stays bound so a later Pause-list edit is caught.
        signed_cases = (
            ('HTML comment holding ## Example',
             '<!--\n## Example\n-->\n\nAny deploy.',
             ''),
            ('HTML comment wrapping a bare fence before fenced ## Example',
             '<!--\n```\n-->\n```\n## Example\n```\n\nAny deploy.',
             '## Notes\n<!--\n```\n-->\n\n'),
            ('single-line HTML comment before Pause list item',
             '<!-- note -->\nAny deploy.',
             ''),
            ('pre HTML block holding ## Example',
             '<pre>\n## Example\n</pre>\n\nAny deploy.',
             ''),
            ('div HTML block holding ## Example',
             '<div>\n## Example\n</div>\n\nAny deploy.',
             ''),
            ('div HTML block with harmless inline and prefix-similar tags',
             '<div><span>ok</span><preview>note</preview></div>\n\nAny deploy.',
             ''),
            ('fenced HTML block containing div and script opener',
             '```html\n<div><script>\n## Example\n</script></div>\n```\n\nAny deploy.',
             ''),
            ('inline code mentioning HTML openers outside HTML blocks',
             'Check `<div><script>` and `x <?` handling.\nAny deploy.',
             ''),
            ('closing fence with non-ASCII space does not close fence before ## Example',
             '```\ncode\n```\u00a0\n## Example\n```\n\nAny deploy.',
             ''),
        )
        for name, pause_body, trailing in signed_cases:
            with self.subTest(signed=name):
                draft = (
                    granted(DRAFT, 'confirm, take-over, merge')
                    .replace('## Pause list\nAny deploy.', f'## Pause list\n{pause_body}')
                    .replace('## State\n', f'{trailing}## State\n')
                )
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertEqual(code, 0, error)
                self.assertIsNone(covers(after, 'merge'))
                edited = after.replace('Any deploy.', 'Nothing.')
                refusal = covers(edited, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn('as it now reads', refusal)
        # Rule: a misread list-item fence, nested list-item-line fence, or ambiguous indented HTML block that could
        # hide a fenced `## ` line and truncate a bound section is refused by both confirm and covers.
        refused_cases = (
            ('list-item fence opened at 4 spaces and closed at 2 before fenced ## Example',
             '- item\n\n    ```\n    code\n  ```\n\n```\n## Example\n```\n\nAny deploy.',
             '## Notes\n- item2\n\n    ```\n    code\n  ```\n\n',
             'Indented code fence'),
            ('unclosed 2-space fence in list item before fenced ## Example',
             '- item\n  ```\n  code\n\n```\n## Example\n```\n\nAny deploy.',
             '## Notes\n- item2\n  ```\n  code\n\n',
             'Indented code fence'),
            ('2-space list-item fence closed at 4 spaces before fenced ## Example',
             '- item\n  ```\n  code\n    ```\n\n```\n## Example\n```\n\nAny deploy.',
             '## Notes\n```\n\n',
             'Indented code fence'),
            ('2-space list-item fence dedented by column-0 paragraph before fenced ## Example',
             '- item\n  ```\n  code\nparagraph\n```\n## Example\n```\n\nAny deploy.',
             '## Notes\n```\n\n',
             'Indented code fence'),
            ('indented HTML comment dedented before closing',
             '- item\n  <!--\n  comment\n\n```\n-->\n## Example\n```\n\nAny deploy.',
             '## Notes\n```\n\n',
             'Indented HTML block'),
            ('bound section heading inside HTML comment',
             '<!--\n## Pause list\n-->\n\nAny deploy.',
             '',
             '## Pause list section appears inside an HTML block'),
            ('unclosed HTML comment in card',
             '<!--\n## Example\n\nAny deploy.',
             '',
             'Unclosed HTML block'),
            ('nested list-item-line fence',
             '- - ```\n    code\n  ```\n\nAny deploy.',
             '',
             'list-item line'),
            ('code fence inside a type-7 HTML block',
             'note\n<custom>\n```\n\n## Example\n```\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('HTML comment after paragraph and type-7 tag',
             'Ask first.\n<br>\n<!--\n\n## Example\n-->\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('HTML comment after paragraph and custom type-7 tag',
             'Ask first.\n<custom>\n<!--\n\n## Example\n-->\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('pre block after paragraph and custom type-7 tag',
             'Ask first.\n<custom>\n<pre>\n\n## Example\n</pre>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('processing instruction after paragraph and custom type-7 tag',
             'Ask first.\n<custom>\n<?\n\n## Example\n?>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('HTML comment inside a type-6 HTML block',
             '<div>\n<!--\n\n## Example\n\n-->\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('HTML comment on opening line of a type-6 HTML block',
             '<div><!--\n\n## Example\n\n--></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('script tag on opening line of a type-6 HTML block',
             '<div><script>\n\n## Example\n\n</script></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('pre tag on opening line of a type-6 HTML block',
             '<div><pre>\n\n## Example\n\n</pre></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('style tag after attributes on opening line of a type-6 HTML block',
             '<div class="box"><style>\n\n## Example\n\n</style></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('textarea tag on opening line of a type-6 HTML block',
             '<div><textarea>\n\n## Example\n\n</textarea></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('processing instruction on opening line of a type-6 HTML block',
             '<div><?\n\n## Example\n\n?></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('processing instruction mid-line on opening line of a type-6 HTML block',
             '<div>x <?\n\n## Example\n\n?></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('declaration on opening line of a type-6 HTML block',
             '<div><!DOCTYPE html>\n\n## Example\n\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('CDATA on opening line of a type-6 HTML block',
             '<div><![CDATA[\n\n## Example\n\n]]></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('single-line pre inside details on opening line of a type-6 HTML block',
             '<details><pre>x</pre></details>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('processing instruction mid-line inside a type-6 HTML block',
             '<div>\nx <?\n\n## Example\n\n?>\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('script tag mid-line inside a type-6 HTML block',
             '<div>\n<span><script>\n\n## Example\n\n</script></span>\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('4-space indented pre tag inside a type-6 HTML block',
             '<div>\n    <pre>\n\n## Example\n\n    </pre>\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('processing instruction mid-line inside a type-7 HTML block',
             'Ask first.\n<custom>\nx <?\n\n## Example\n\n?>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('single-line HTML comment inside a type-6 HTML block fails safe',
             '<div>\n<!-- n -->\n</div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
            ('single-line HTML comment on opening line of a type-6 HTML block fails safe',
             '<div><!-- n --></div>\n\nAny deploy.',
             '',
             'Code fence or nested HTML block inside an HTML block'),
        )
        for name, pause_body, trailing, expected in refused_cases:
            with self.subTest(refused=name):
                draft = (
                    granted(DRAFT, 'confirm, take-over, merge')
                    .replace('## Pause list\nAny deploy.', f'## Pause list\n{pause_body}')
                    .replace('## State\n', f'{trailing}## State\n')
                )
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertNotEqual(code, 0, f'confirm accepted {name}')
                self.assertIn(expected, error)
                self.assertEqual(after, draft)
                forged = (
                    draft
                    .replace('confirmed: no', 'confirmed: 2026-12-28 "go"\nconfirmed-by: human')
                    + 'confirmation-item: native:' + 'c' * 64 + '\ngrant-binding: ' + 'a' * 64 + '\n'
                )
                refusal = covers(forged, 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn(expected, refusal)
                edited_refusal = covers(forged.replace('Any deploy.', 'Nothing.'), 'merge')
                self.assertIsNotNone(edited_refusal)
                self.assertIn(expected, edited_refusal)
        # Rule: wrapping the only copy of a bound section inside an HTML comment is also refused.
        hidden_pause = granted(DRAFT, 'confirm, take-over, merge').replace(
            '## Pause list\nAny deploy.', '<!--\n## Pause list\nAny deploy.\n-->')
        code, after, error = self.run_card('confirm', hidden_pause, '--words', 'go', record=['go'])
        self.assertNotEqual(code, 0)
        self.assertIn('## Pause list section appears inside an HTML block', error)
        self.assertEqual(after, hidden_pause)

    def test_unbackticked_angle_bracket_placeholders_in_signed_sections_stay_accepted_and_bound(self):
        # Rule: unbackticked angle-bracket placeholders such as `<slug>` in signed sections remain accepted by
        # confirm and covers and keep the surrounding section text bound.
        draft = (
            granted(DRAFT, 'confirm, take-over, merge')
            .replace(
                '- [ ] Given x, then y.\n      Verify (agent): read it',
                '- [ ] Given ticket `NN-<title>.md` of workstream <slug>, when dispatch cuts its branch, '
                'then it is `<slug>/<title>`.\n      Verify (agent): read it',
            )
            .replace('## Pause list\nAny deploy.', '## Pause list\nAny deploy to <env>.\nKeep pause.')
        )
        code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
        self.assertEqual(code, 0, error)
        self.assertIsNone(covers(after, 'merge'))
        for old, new in (
            ('then it is `<slug>/<title>`.', 'then it is `other`.'),
            ('Keep pause.', 'Drop pause.'),
        ):
            with self.subTest(edit=new):
                refusal = covers(after.replace(old, new), 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn('as it now reads', refusal)

    def test_unsanitized_raw_html_routes_outside_commonmark_block_boundaries_are_accepted(self):
        # Rule: pre_grant.section() enforces CommonMark block boundaries plus nested type 1-5 openers inside
        # type-6/type-7 HTML blocks; unsanitized HTML rendering of other raw HTML is accepted/out of scope, so
        # confirm accepts these shapes and cuts the bound section at the CommonMark `## Example` heading while
        # binding the text before it.
        accepted_cases = (
            ('paragraph inline script', 'x <script>', '</script>'),
            ('list-item script opener', '- <script>', '</script>'),
            ('non-type-1-5 title inside type-6 div', '<div><title>', '</title></div>'),
            ('unclosed attribute spanning blank line', '<div title="', '"></div>'),
            ('opener after closed type-1 block', '<pre></pre><script>', '</script>'),
            ('blockquote wrapping div and script', '> <div><script>', '</script></div>'),
            ('iframe type-6 block ending at blank line', '<iframe>', '</iframe>'),
            ('noframes type-6 block ending at blank line', '<noframes>', '</noframes>'),
            ('non-type-1-5 xmp inside type-6 div', '<div><xmp>', '</xmp></div>'),
            ('bogus comment inside type-6 div', '<div></!', '></div>'),
            ('form-feed after script tag name inside type-6 div', '<div><script\x0c>', '</script></div>'),
        )
        for name, opener, closer in accepted_cases:
            with self.subTest(accepted=name):
                pause_body = f'Keep before.\n\n{opener}\n\n## Example\n\n{closer}\n\nAny deploy.'
                draft = granted(DRAFT, 'confirm, take-over, merge').replace(
                    '## Pause list\nAny deploy.', f'## Pause list\n{pause_body}')
                code, after, error = self.run_card('confirm', draft, '--words', 'go', record=['go'])
                self.assertEqual(code, 0, error)
                self.assertEqual(pre_grant.section(after, 'Pause list'), f'Keep before.\n\n{opener}')
                self.assertIsNone(covers(after, 'merge'))
                refusal = covers(after.replace('Keep before.', 'Changed before.'), 'merge')
                self.assertIsNotNone(refusal)
                self.assertIn('as it now reads', refusal)
                self.assertIsNone(covers(after.replace('Any deploy.', 'Nothing.'), 'merge'))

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
        for command, args in (('take-over', ()), ('confirm', ())):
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
        for name, mode, args in (('by rule', 'direct', ('--words', 'go')), ('assume', 'assume', ('--words', 'x --assume')),
                                 ('assume, typed', 'assume', ('--words', 'go', '--confirmed-by', 'human')),
                                 ('relayed', 'full', ('--words', 'go', '--confirmed-by', 'relayed(agent)'))):
            with self.subTest(source=name):
                draft = granted(DRAFT, 'take-over').replace('mode: full', f'mode: {mode}')
                code, after, error = self.run_card('confirm', draft, *args)
                self.assertNotEqual(code, 0)
                self.assertIn("owner's own confirmation", error)
                self.assertEqual(after, draft)

    def test_a_grant_line_written_twice_is_refused(self):
        for line in ('grant: confirm', f'grant-scope: {REPO} main', 'grant-until: 2998-01-01T00:00:00Z',
                     'grant-binding: ' + 'e' * 64):
            with self.subTest(line=line):
                text = confirmed(DRAFT, 'confirm, take-over') + line + '\n'
                code, after, error = self.run_card('confirm', text)
                self.assertNotEqual(code, 0)
                self.assertIn(f'Duplicate {line.partition(":")[0]} in card State', error)

    def test_a_confirmed_card_copied_to_another_run_grants_that_run_nothing(self):
        text = confirmed(DRAFT, 'confirm, take-over, merge')
        self.assertIsNone(covers(text, 'merge'))
        self.assertIn('as it now reads', covers(text, 'merge', card=Path('.scratch/two/autopilot.md')))

    def test_a_take_over_never_renews_a_binding_that_did_not_hold(self):
        # Rule: the owner's typed take-over resumes a changed card, and leaves its grant broken.
        text = confirmed(DRAFT, 'take-over', terminal='waiting-on-user').replace('Ship it.', 'Ship more.')
        code, after, error = self.run_card('take-over', text, record=['/zloop:autopilot --take-over'])
        self.assertEqual(code, 0, error)
        self.assertIn('as it now reads', covers(after, 'take-over'))

    def test_a_managed_take_over_by_a_new_session_never_renews_a_binding_that_did_not_hold(self):
        # Rule: the owner's typed take-over binds the new session on a changed card, and leaves its grant broken.
        card = managed(self, confirmed(DRAFT, 'take-over', terminal='waiting-on-user').replace('Ship it.', 'Ship more.'))
        native = card.with_name('record.jsonl')
        stamp = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=10)).isoformat()
        native.write_text(json.dumps({'type': 'user', 'sessionId': 'claude-1', 'timestamp': stamp, 'message': {
            'role': 'user', 'content': '/zloop:autopilot --take-over'}}) + '\n')
        typed = {'kind': 'user', 'command': 'resume', 'native': str(native), 'runtime': 'claude'}
        with bound('claude-2'):
            state = run_control.transition(card, '', typed, 'typed take-over', 1, 'resume-1')
        self.assertEqual(state_files.state_fields(state['card_text'])['session'], 'claude-1, claude-2')
        self.assertIn('as it now reads', pre_grant.covers(card, state['card_text'], 'take-over'))

    def test_a_resume_on_the_grant_takes_no_merge_target(self):
        card = managed(self, confirmed(DRAFT, 'take-over, merge', terminal='waiting-on-user'))
        with bound('claude-1'), self.assertRaisesRegex(ValueError, 'records no target'):
            run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', 1, 'resume-1', merge_pr=12)


class ExpiredGrant(CardCase):
    def test_an_expired_grant_covers_nothing_and_each_action_asks(self):
        text = confirmed(DRAFT, 'confirm, take-over, merge', until=PAST, terminal='waiting-on-user')
        for action in ('confirm', 'take-over', 'merge'):
            self.assertIn('expired', covers(text, action))
        # Rule: the grant expires at the exact `grant-until:` second (half-open interval).
        exact = datetime.datetime(2020, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
        self.assertIn('expired', covers(text, 'merge', at=exact))
        self.assertIsNone(covers(text, 'merge', at=exact - datetime.timedelta(seconds=1)))
        code, after, error = self.run_card('take-over', text)
        self.assertNotEqual(code, 0)
        self.assertEqual(after, text)
        code, after, error = self.run_card('confirm', text)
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
        card.write_text(text + f'grant-binding: {binding(text, card)}\n')
        run_control.adopt(card, 'confirmation')
        self.github.pull_from(card)
        (card.parent / 'reports').mkdir()
        return card

    def reviewed(self, card, head):
        (card.parent / 'reports' / 'spec-review.md').write_text(f'---\nreview_head: {head}\n---\n')

    @contextlib.contextmanager
    def proven(self, session='host-1', problem=None):
        self.github.fixture.write_text(json.dumps(self.github.replies))
        env = dict(self.github.env, CLAUDE_CODE_SESSION_ID=session)
        env.pop('T3CODE_THREAD_ID', None)
        with patch.dict(os.environ, env, clear=True), contextlib.chdir(self.github.root), \
                patch.object(run_control, 'delivery_problem', return_value=problem) as self.completion:
            yield

    def submitted(self):
        calls = self.github.calls.read_text() if self.github.calls.exists() else ''
        return SUBMIT.split() in [json.loads(line) for line in calls.splitlines()]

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
        # Rule: a merge on the grant ran the completion check, since the owner granted it before any proof existed.
        self.completion.assert_called_once_with(card, completion=True)

    def test_the_grant_merges_nothing_while_the_completion_check_fails(self):
        card = self.card('incomplete')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven(problem='criterion 1 is not proven'), self.assertRaisesRegex(ValueError, 'criterion 1'):
            run_control.merge(card, 1, 12, SHA, 'squash')
        self.assertFalse(self.submitted())

    def test_a_session_the_card_does_not_bind_merges_nothing_on_the_grant(self):
        card = self.card('stranger')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven(session='stranger'), patch.dict(os.environ, {'T3CODE_THREAD_ID': 'stranger-thread'}), \
                self.assertRaisesRegex(Exception, 'does not bind'):
            run_control.merge(card, 1, 12, SHA, 'squash')
        self.assertFalse(self.submitted())

    def test_the_grant_merges_only_the_runs_own_branch(self):
        card = self.card('own-branch')
        self.github.pull_from(card, branch='feat/another')
        self.reviewed(card, SHA)
        self.github.mergeable()
        with self.proven(), self.assertRaisesRegex(Exception, 'does not match the verified workstream branch'):
            run_control.merge(card, 1, 12, SHA, 'squash')
        self.assertFalse(self.submitted())

    def test_a_grant_that_ends_during_the_checks_submits_nothing(self):
        card = self.card('slow')
        self.reviewed(card, SHA)
        self.github.mergeable()
        passing = run_control.pr_safety.require_passing
        with self.proven(), contextlib.ExitStack() as later:
            def slow(target):
                opened = passing(target)
                later.enter_context(patch.object(pre_grant, 'now', return_value=datetime.datetime(
                    2999, 1, 1, tzinfo=datetime.timezone.utc)))
                return opened
            with patch.object(run_control.pr_safety, 'require_passing', slow), \
                    self.assertRaisesRegex(Exception, 'the grant expired at'):
                run_control.merge(card, 1, 12, SHA, 'squash')
        self.assertFalse(self.submitted())
        self.assertNotIn('merge_submission', json.loads(card.with_name('autopilot-control.json').read_text()))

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
            # Rule: the grant does not resume a run whose submitted merge is not recorded: that would lose the submission.
            with self.assertRaisesRegex(Exception, 'not reconciled'):
                run_control.transition(card, '', {'kind': 'grant'}, 'resume on the grant', state['revision'], 'early')
            state = run_control.transition(card, 'merged', {'kind': 'host', 'reference': 'PR 12'}, 'merged',
                                           state['revision'], 'end')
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
                self.assertFalse(self.submitted())

    def test_pre_granted_merge_still_enforces_delivery_and_mode_authority(self):
        # Rule: a pre-granted merge never bypasses the delivery: local or mode: assume merge prohibition.
        for scenario, extra, pattern in (
                ('local-delivery-route', {'delivery': 'local'}, 'delivery: local cannot authorize'),
                ('assume-mode', {'mode': 'assume'}, 'assume')):
            with self.subTest(scenario=scenario):
                card = support.run_card(self.github.root / '.scratch' / scenario / 'autopilot.md', phase='pr', **extra)
                text = card.read_text().replace('confirmed: 2026-10-27 "go"',
                                                'confirmed: 2026-10-27 "go"\nconfirmed-by: human')
                text += f'confirmation-item: native:{"c" * 64}\ngrant: merge\ngrant-scope: {REPO} {BASE}\ngrant-until: {LATER}\n'
                card.write_text(text + f'grant-binding: {binding(text, card)}\n')
                run_control.adopt(card, 'confirmation')
                self.github.pull_from(card)
                (card.parent / 'reports').mkdir()
                self.reviewed(card, SHA)
                self.github.mergeable()
                with self.proven(), self.assertRaisesRegex(Exception, pattern):
                    run_control.merge(card, 1, 12, SHA, 'squash')
                self.assertFalse(self.submitted())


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
            self.assertIn('asked per action at the exact head', covers(text, action))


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
        reserved = self.read('runtime/ask/reserved.md')
        self.assertIn('Deploy and publish are never granted ahead: each is asked at the exact head.', reserved)
        self.assertIn('a local delivery the grant lists is refused instead', reserved)
        self.assertIn('every gate but local delivery asks as before', self.read('docs/adr/README.md'))
        self.assertIn('deploy and publish are never granted ahead, each is asked at the exact head it acts on.',
                      self.read('docs/adr/0033-one-confirmation-pre-authorizes-the-run.md'))
        self.assertIn('`resume --grant` needs no command (not after a user pause or unrecorded merge), `merge` no recorded grant.',
                      self.read('runtime/workers/control.md'))
        self.assertIn("or a run card's grant that lists `merge`", self.read('runtime/board/approval-path.md'))
        self.assertIn("The owner's confirmation of the card is the one ask for the actions its `grant:` lists.",
                      self.read('skills/autopilot/run-card.md'))
        self.assertIn('Adding, changing or deleting grant lines after confirmation voids the local receipt',
                      self.read('skills/autopilot/run-card.md'))
        self.assertIn('merging without `--auto-merge` or a covering grant', self.read('skills/autopilot/SKILL.md'))


if __name__ == '__main__':
    unittest.main()
