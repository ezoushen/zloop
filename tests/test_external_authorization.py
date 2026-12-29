"""Gate actions wait on an independent authorization service's decision, faked here behind the client interface."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import support
import autopilot_card
import external_authorization
import pr_safety
import run_control
import state_files


WORDS = 'Approve this card'
APPROVED = {'decision': 'approved', 'statement': '0000000000000000000000000000000000000000000000000000000000000001', 'origin': 'account-only', 'human_presence_proved': False}


class FakeService:
    """An authorization service that binds each request to the fields it was opened with."""

    def __init__(self):
        self.records = {}
        self.opened = []
        self.questions = []
        self.asked = []
        self.answer = dict(decision='pending', statement=None, origin=None, human_presence_proved=None)
        self.failure = None
        self.ids = []
        self.on_decision = None
        self.open_answer = None

    def open(self, fields, ttl):
        if self.failure:
            raise self.failure
        fields = dict(fields)
        self.questions.append(fields.pop('ask'))
        self.opened.append((dict(fields), ttl))
        if self.open_answer is not None:
            return self.open_answer
        request = self.ids.pop(0) if self.ids else f'{len(self.opened):032x}'
        now = int(time.time())
        self.records[request] = dict(fields)
        return {'id': request, 'issued_at': now, 'expires_at': now + ttl, 'reused': False, 'notified': True}

    def decision(self, request, fields):
        if self.failure:
            raise self.failure
        self.asked.append((request, dict(fields)))
        if self.on_decision:
            self.on_decision()
        if self.records.get(request) != fields:
            return dict(request=request, decision='mismatch')
        return dict(self.answer, request=request) if isinstance(self.answer, dict) else self.answer


class ExternalAuthorization(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.card = self.root / '.scratch' / 'authorized-run' / 'autopilot.md'
        support.research_fixture(self.card.parent, [])
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.record = self.card.with_name('authorizations.json')
        self.service = FakeService()

    def run_cli(self, module, *args):
        """Run a script's entry point in this process with the fake service as its client."""
        out, err = io.StringIO(), io.StringIO()
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'XDG_CONFIG_HOME') if key in os.environ}
        with (patch.object(sys, 'argv', [module.__file__, *map(str, args)]), redirect_stdout(out), redirect_stderr(err),
              patch.object(external_authorization, 'client', return_value=self.service),
              patch.dict(os.environ, env, clear=True)):
            try:
                module.main()
                code = 0
            except SystemExit as exit:
                code = exit.code if isinstance(exit.code, int) else 1
                if not isinstance(exit.code, int) and exit.code is not None:
                    err.write(str(exit.code))
            except ValueError as error:
                code = 1
                err.write(str(error))
        return code, out.getvalue(), err.getvalue()

    def confirm(self):
        return self.run_cli(autopilot_card, 'confirm', self.card, '--words', WORDS, '--authorize')

    def requests(self):
        return json.loads(self.record.read_text())['requests']

    def revision(self):
        return hashlib.sha256(self.card.read_bytes()).hexdigest()

    def fields(self, action='confirm', revision=None, run='authorized-run', target=None):
        return {'action': action, 'zloop_run': run, 'card': str(self.card), 'revision': revision or self.revision(),
                'target': target}

    def assert_blocked(self, result, before, text):
        code, _, err = result
        self.assertEqual(code, 2, err)
        self.assertIn('waiting-on-user', err)
        self.assertIn(text, err)
        self.assertEqual(self.card.read_bytes(), before)

    def test_gate_opens_one_request_and_waits_with_its_id(self):
        before = self.card.read_bytes()
        expected = self.fields()
        self.assert_blocked(self.confirm(), before, 'authorization request 00000000000000000000000000000001')
        self.assertEqual(self.service.opened, [(expected, external_authorization.MAX_TTL)])
        stored = self.requests()['00000000000000000000000000000001']
        self.assertEqual((stored['fields'], stored['status']), (expected, 'pending'))
        self.assertLessEqual(stored['expires_at'] - stored['issued_at'], 3600)
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001')
        self.assertEqual(len(self.service.opened), 1)
        self.assertEqual(self.service.asked, [('00000000000000000000000000000001', expected)])

    def asked(self, action='confirm', target=None):
        """The question the approval card carries for `action`, as the service receives it."""
        with self.assertRaises(external_authorization.human_intent.WaitingOnUser):
            external_authorization.authorized(self.card, action, self.revision(), run='authorized-run', target=target,
                                              service=self.service)
        return self.service.questions[-1]

    def goal(self, text):
        self.card.write_text(f'# run\n\n{text}\n## Acceptance criteria\n- [ ] Given a, when b, then c.\n')

    def test_the_question_names_the_decision_and_the_cards_goal(self):
        self.goal('## Goal\n\nLet one approval\ncover the run.\n\nA second paragraph.\n')
        goal = '目標：Let one approval cover the run.'
        merge = {'repo': 'owner/demo', 'base': 'main', 'pr': 7, 'merge': True}
        for action, target, words in (
                ('confirm', None, '要讓 zloop 開始執行這個任務嗎？'),
                ('take-over', {'dispatch_effort': 'high'}, '要讓 zloop 接手並繼續這個任務嗎？'),
                ('take-over', merge, '要讓 zloop 接手並繼續這個任務，完成後自動合併嗎？'),
                ('allowance', {'choice': 'one more run'}, '要同意放寬這個任務的量測標準嗎？'),
                ('recover-evidence', {'choice': 'probe'}, '要讓 zloop 執行這個補救動作嗎？'),
                ('archive', None, '要准許 zloop 執行「archive」嗎？')):
            with self.subTest(action=action, target=target):
                self.assertEqual(self.asked(action, target), words + goal)

    def test_the_question_is_one_short_line_whatever_the_card_says(self):
        for text, expected in (
                ('## Goal\n', '要讓 zloop 開始執行這個任務嗎？'),
                ('No goal section.\n', '要讓 zloop 開始執行這個任務嗎？'),
                ('## Goal\na\u2028b\x85c\u202ed\te\n', '要讓 zloop 開始執行這個任務嗎？目標：a b cd e')):
            with self.subTest(text=text):
                self.goal(text)
                self.assertEqual(self.asked(), expected)
        self.goal('## Goal\n' + '目' * 400 + '\n')
        long = self.asked()
        self.assertEqual((len(long), long[-1]), (external_authorization.ASK_LENGTH, '…'))

    def test_the_question_is_no_part_of_the_scope(self):
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, '1'.zfill(32))
        self.assertTrue(self.service.questions[0])
        self.assert_blocked(self.confirm(), before, 'still pending')
        self.assertEqual(self.requests()['1'.zfill(32)]['fields'], self.fields())
        self.assertEqual(self.service.asked, [('1'.zfill(32), self.fields())])

    def test_notification_retry_tracks_the_replacement_request(self):
        before = self.card.read_bytes()
        first, second = '1'.zfill(32), '2'.zfill(32)
        self.assert_blocked(self.confirm(), before, first)
        record = json.loads(self.record.read_bytes())
        record['requests'][first]['notified'] = False
        self.record.write_text(json.dumps(record))
        self.assert_blocked(self.confirm(), before, second)
        self.assertEqual(self.requests()[first]['status'], 'expired')
        self.assertEqual(self.requests()[second]['status'], 'pending')
        self.assertEqual(self.service.asked, [])
        self.service.answer = dict(APPROVED)
        self.assertEqual(self.confirm()[0], 0)
        self.assertEqual([request for request, _ in self.service.asked], [second])
        self.assertEqual(len(self.service.opened), 2)

    def test_approved_decision_confirms_the_card_once(self):
        self.confirm()
        expected = self.fields()
        self.service.answer = dict(APPROVED)
        code, _, err = self.confirm()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.service.asked[-1], ('00000000000000000000000000000001', expected))
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['confirmed-by'], 'authorized(00000000000000000000000000000001:0000000000000000000000000000000000000000000000000000000000000001:account-only:human-presence-unproved)')
        self.assertTrue(values['confirmed'].endswith(f' "{WORDS}"'))
        self.assertNotIn('delivery', values)
        stored = self.requests()['00000000000000000000000000000001']
        self.assertEqual((stored['status'], stored['statement']), ('consumed', '0000000000000000000000000000000000000000000000000000000000000001'))
        self.assertEqual(stored['origin'], 'account-only')
        self.assertIs(stored['human_presence_proved'], False)

    def test_wrong_action_is_refused(self):
        self.confirm()
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card, '--authorize'), before,
                            'authorization request 00000000000000000000000000000002')
        self.assertEqual(self.service.opened[-1][0], self.fields('take-over'))
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')
        self.assertEqual(self.service.asked, [])

    def test_open_answer_times_are_bounded(self):
        before = self.card.read_bytes()
        now = int(time.time())
        self.service.open_answer = {'id': 'f' * 32, 'issued_at': now + 120, 'expires_at': now + 180,
                                    'reused': False, 'notified': True}
        self.assert_blocked(self.confirm(), before, 'malformed open answer')
        self.assertFalse(self.record.exists())
        huge = 10 ** 12  # Past datetime's year 9999: it would fail when the gate formats the expiry.
        with self.assertRaises(external_authorization.Unavailable):
            external_authorization.opened({'id': 'f' * 32, 'issued_at': huge, 'expires_at': huge + 60,
                                           'reused': False, 'notified': True}, huge)

    def test_approval_before_issued_at_does_not_advance(self):
        self.confirm()
        record = json.loads(self.record.read_text())
        entry = record['requests']['00000000000000000000000000000001']
        now = int(time.time())
        entry.update(issued_at=now + 600, expires_at=now + 1200)
        self.record.write_text(json.dumps(record))
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, 'authorization request 00000000000000000000000000000001 was '
                                                    'issued after now')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')

    def test_wrong_run_is_refused(self):
        self.confirm()
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        # Locally, another run never matches this run's pending request: it opens its own and asks nothing about 01.
        with self.assertRaises(external_authorization.human_intent.WaitingOnUser) as waiting:
            external_authorization.authorized(self.card, 'confirm', self.revision(), run='another-run',
                                              service=self.service)
        self.assertIn('authorization request 00000000000000000000000000000002', str(waiting.exception))
        self.assertEqual(self.service.asked, [])
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')
        self.assertEqual(self.card.read_bytes(), before)
        # At decision, a service that bound the request to another run answers mismatch.
        self.service.records['00000000000000000000000000000001']['zloop_run'] = 'another-run'
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001 does not match this scope')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'mismatch')

    def test_changed_card_revision_is_refused(self):
        self.confirm()
        self.service.answer = dict(APPROVED)
        self.card.write_text(self.card.read_text().replace('## Goal\nx', '## Goal\nchanged'))
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, 'authorization request 00000000000000000000000000000002')
        self.assertEqual([request for request, _ in self.service.asked], [])
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')

    def test_expired_request_is_refused(self):
        self.confirm()
        record = json.loads(self.record.read_text())
        now = int(time.time())
        record['requests']['00000000000000000000000000000001'].update(issued_at=now - 60, expires_at=now - 1)
        self.record.write_text(json.dumps(record))
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001 expired')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'expired')
        self.assertEqual(self.service.asked, [])
        self.assertEqual(len(self.service.opened), 1)
        self.assert_blocked(self.confirm(), before, 'authorization request 00000000000000000000000000000002')
        clock = [time.time()]
        self.service.on_decision = lambda: clock.__setitem__(0, clock[0] + 7200)
        with patch.object(external_authorization.time, 'time', side_effect=lambda: clock[0]):
            self.assert_blocked(self.confirm(), before, '00000000000000000000000000000002 expired')
        self.assertEqual(self.service.asked[-1][0], '00000000000000000000000000000002')
        self.assertEqual(self.requests()['00000000000000000000000000000002']['status'], 'expired')

    def test_replayed_request_or_statement_is_refused(self):
        self.confirm()
        self.service.answer = dict(APPROVED)
        original = self.card.read_bytes()
        self.assertEqual(self.confirm()[0], 0)
        self.card.write_bytes(original)
        self.service.ids = ['00000000000000000000000000000001']
        self.assert_blocked(self.confirm(), original, '00000000000000000000000000000001 was already used')
        self.service.ids = ['00000000000000000000000000000003']
        self.assert_blocked(self.confirm(), original, 'authorization request 00000000000000000000000000000003')
        self.assert_blocked(self.confirm(), original, 'statement 0000000000000000000000000000000000000000000000000000000000000001 already authorized')
        self.assertEqual(self.requests()['00000000000000000000000000000003']['status'], 'pending')

    def test_consumed_never_advances_a_pending_request(self):
        request = '00000000000000000000000000000001'
        consumed = dict(APPROVED, decision='consumed')
        self.confirm()
        self.service.answer = consumed
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, f'{request} was already consumed (a replay); refused')
        self.assertEqual(self.service.asked[-1][0], request)
        self.assertEqual(self.requests()[request]['status'], 'replayed')
        for name, answer in (('no statement', {key: value for key, value in consumed.items() if key != 'statement'}),
                             ('bad statement', dict(consumed, statement='bad:id')),
                             ('no origin', {key: value for key, value in consumed.items() if key != 'origin'}),
                             ('no human presence proved', {key: value for key, value in consumed.items()
                                                           if key != 'human_presence_proved'})):
            with self.subTest(malformed=name):
                self.record.unlink()
                self.service = FakeService()
                self.confirm()
                self.service.answer = answer
                before = self.card.read_bytes()
                self.assert_blocked(self.confirm(), before, 'authorization service unavailable')
                self.assertEqual(self.requests()[request]['status'], 'pending')

    def test_unknown_request_voids_the_record(self):
        self.confirm()
        request = '00000000000000000000000000000001'
        self.service.answer = external_authorization.authorizer_transport.Refused('unknown_request')

        def unknown():
            raise self.service.answer

        self.service.decision = lambda *_: unknown()
        before = self.card.read_bytes()
        code, _, err = self.confirm()
        self.assert_blocked((code, '', err), before, f'authorization request {request} is void')
        self.assertNotIn('refused', err)
        self.assertNotIn('rejected', err)
        self.assertEqual(self.requests()[request]['status'], 'void')
        del self.service.decision
        self.assert_blocked(self.confirm(), before, 'authorization request 00000000000000000000000000000002')
        self.assertEqual(self.service.opened[-1][0], self.service.opened[0][0])
        self.assertEqual([asked for asked, _ in self.service.asked], [])
        checked = subprocess.run([sys.executable, str(support.SCRIPTS / 'external_authorization.py'), 'requests',
                                  str(self.card), '--check'], env={}, capture_output=True, text=True, timeout=10)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)['requests'][request]['status'], 'void')

    def test_unapproved_decision_is_refused(self):
        self.confirm()
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001 is still pending')
        self.service.answer = dict(APPROVED, origin='api-authorized')
        self.assert_blocked(self.confirm(), before, 'not account-only')
        self.service.answer = dict(APPROVED, human_presence_proved=True)
        self.assert_blocked(self.confirm(), before, 'not account-only')
        self.service.answer = dict(decision='rejected', statement=None, origin=None, human_presence_proved=None)
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001 was rejected')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'rejected')

    def test_unavailable_service_is_refused(self):
        before = self.card.read_bytes()
        for failure in (ConnectionRefusedError('refused'), TimeoutError('timed out'),
                        external_authorization.Unavailable('down')):
            with self.subTest(failure=failure):
                self.service.failure = failure
                self.assert_blocked(self.confirm(), before, 'authorization service unavailable')
        self.service.failure = None
        now = int(time.time())
        valid = {'id': 'ffffffffffffffffffffffffffffffff', 'issued_at': now - 120, 'expires_at': now + 60,
                 'reused': False, 'notified': True}
        for answer in (dict(valid, expires_at=now - 120 + 3601),
                       dict(valid, id='bad id'),
                       dict(valid, expires_at=now - 60),
                       {key: value for key, value in valid.items() if key != 'reused'},
                       {key: value for key, value in valid.items() if key != 'notified'},
                       dict(valid, reused='no'),
                       dict(valid, notified=1)):
            with self.subTest(answer=answer):
                self.service.open_answer = answer
                self.assert_blocked(self.confirm(), before, 'malformed open answer')
        self.assertFalse(self.record.exists())
        self.service.open_answer = None
        self.service.ids = ['00000000000000000000000000000001']
        self.confirm()
        for answer in ({'decision': 'maybe'}, ['approved'], dict(APPROVED, statement='bad:id')):
            with self.subTest(answer=answer):
                self.service.answer = answer
                self.assert_blocked(self.confirm(), before, 'authorization service unavailable')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')
        plugin = self.root / 'plugin'
        shutil.copytree(support.SCRIPTS, plugin / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(support.ROOT / 'schemas', plugin / 'schemas')
        unconfigured = subprocess.run([sys.executable, str(plugin / 'scripts' / 'autopilot_card.py'), 'confirm',
                                       str(self.card), '--words', WORDS, '--authorize'],
                                      env={'XDG_CONFIG_HOME': str(self.root / 'unconfigured')}, capture_output=True,
                                      text=True, timeout=10)
        self.assert_blocked((unconfigured.returncode, unconfigured.stdout, unconfigured.stderr), before,
                            'authorization service unavailable')

    def test_requests_check_reads_the_record(self):
        self.confirm()
        script = support.SCRIPTS / 'external_authorization.py'
        checked = subprocess.run([sys.executable, str(script), 'requests', str(self.card), '--check'],
                                 env={}, capture_output=True, text=True, timeout=10)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout)['requests']['00000000000000000000000000000001']['status'], 'pending')
        self.record.write_text(json.dumps({'schema': 1, 'requests': {'00000000000000000000000000000001': {'status': 'approved'}}}))
        broken = subprocess.run([sys.executable, str(script), 'requests', str(self.card), '--check'],
                                env={}, capture_output=True, text=True, timeout=10)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn('invalid authorization request record', broken.stderr)

    def test_unmanaged_take_over_through_authorization(self):
        self.service.answer = dict(APPROVED, statement='0000000000000000000000000000000000000000000000000000000000000002')
        args = ('take-over', self.card, '--authorize', '--dispatch-effort', 'high')
        self.run_cli(autopilot_card, *args)
        self.assertEqual(self.service.opened[-1][0]['target'], {'dispatch_effort': 'high'})
        code, _, err = self.run_cli(autopilot_card, *args)
        self.assertEqual(code, 0, err)
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['dispatch-effort'], 'high')
        self.assertEqual(values['take-over-item'], 'authorized(00000000000000000000000000000001:0000000000000000000000000000000000000000000000000000000000000002:account-only:human-presence-unproved)')

    def adopt(self):
        self.service.answer = dict(APPROVED, statement='0000000000000000000000000000000000000000000000000000000000000003')
        self.confirm()
        self.assertEqual(self.confirm()[0], 0)
        code, out, err = self.run_cli(run_control, 'adopt', self.card, '--source', 'fixture confirmation')
        self.assertEqual(code, 0, err)
        return json.loads(out)['revision']

    def end(self, revision):
        code, out, err = self.run_cli(run_control, 'end', self.card, '--expect', revision, '--source', 'fixture',
                                      '--terminal', 'blocked', '--request-id', 'stop', '--reason', 'waiting')
        self.assertEqual(code, 0, err)
        return json.loads(out)['revision']

    def test_managed_take_over_records_authorized_source(self):
        revision = self.end(self.adopt())
        run_id = run_control.read(self.card)['run_id']
        self.service.answer = dict(APPROVED, statement='0000000000000000000000000000000000000000000000000000000000000004')
        args = ('resume', self.card, '--expect', revision, '--request-id', 'resume', '--reason', 'continue',
                '--authorize')
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(run_control, *args), before, 'authorization request 00000000000000000000000000000002')
        self.assertEqual(self.service.opened[-1][0],
                         self.fields('take-over', revision=f'rev-{revision:04d}', run=run_id))
        code, out, err = self.run_cli(run_control, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['last_event']['actor'], 'authorized')
        source = run_control.read(self.card)['events'][-1]['source']
        self.assertEqual(source, {'kind': 'authorized', 'card': str(self.card),
                                  'reference': 'authorized(00000000000000000000000000000002:0000000000000000000000000000000000000000000000000000000000000004:account-only:human-presence-unproved)'})
        self.assertNotIn('origin', source)
        self.assertEqual(state_files.state_fields(self.card.read_text())['terminal'], '')

    def test_a_managed_take_over_asks_without_its_card_file(self):
        revision = self.end(self.adopt())
        self.card.unlink()
        code, _, err = self.run_cli(run_control, 'resume', self.card, '--expect', revision, '--request-id', 'resume',
                                    '--reason', 'continue', '--authorize')
        self.assertEqual(code, 2)
        self.assertIn('authorization request 00000000000000000000000000000002', err)
        self.assertEqual(self.service.questions[-1], '要讓 zloop 接手並繼續這個任務嗎？')

    def test_a_merge_take_over_asks_about_the_merge_and_records_its_grant(self):
        revision = self.end(self.adopt())
        run_id = run_control.read(self.card)['run_id']
        self.service.answer = dict(APPROVED, statement='4'.zfill(64))
        target = {'repo': 'a/b', 'base': 'main', 'pr': 12}
        args = ('resume', self.card, '--expect', revision, '--request-id', 'resume', '--reason', 'continue',
                '--merge-pr', '12', '--authorize')
        with (patch.object(pr_safety, 'requested_target', return_value=target),
              patch.object(pr_safety, 'verify_target', return_value=(target, []))):
            self.assert_blocked(self.run_cli(run_control, *args), self.card.read_bytes(), 'authorization request ')
            self.assertTrue(self.service.questions[-1].startswith('要讓 zloop 接手並繼續這個任務，完成後自動合併嗎？'))
            self.assertEqual(self.service.opened[-1][0], self.fields('take-over', f'rev-{revision:04d}', run_id,
                                                                      dict(target, merge=True)))
            code, _, err = self.run_cli(run_control, *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(run_control.read(self.card)['merge_grant'], dict(target, authorization='resume'))

    def buildable(self):
        """Give the card what each phase checks besides authority: a ticket, its research, a publish probe."""
        support.research_fixture(self.card.parent, ['authorized-run/01'])
        support.ticket_file(self.root, 'authorized-run/01', touches='')
        self.card.write_text(run_control.fields(self.card.read_text(), {'delivery': 'pr-only', 'publish-probe': 'ok'}))

    def assert_phases_advance(self):
        """Every phase in turn, with no flag, message, session or service answer behind it."""
        opened = len(self.service.opened)
        self.service.failure = AssertionError('a phase advance asked the authorization service')
        with patch.object(run_control, 'delivery_problem', return_value=None):
            for value in ('refine', 'dispatch', 'pr'):
                code, _, err = self.run_cli(autopilot_card, 'phase', self.card, value)
                self.assertEqual((code, err), (0, ''))
                self.assertEqual(state_files.state_fields(self.card.read_text())['phase'], value)
        self.assertEqual(len(self.service.opened), opened)

    def test_a_managed_run_moves_through_its_phases_without_the_owner(self):
        self.buildable()
        self.adopt()
        self.assert_phases_advance()
        moves = [event for event in run_control.read(self.card)['events'] if event.get('phase')]
        self.assertEqual([(event['phase'], event['source']) for event in moves],
                         [(value, {'kind': 'phase'}) for value in ('refine', 'dispatch', 'pr')])

    def test_an_unmanaged_run_moves_through_its_phases_without_the_owner(self):
        self.buildable()
        self.service.answer = dict(APPROVED)
        self.confirm()
        self.assertEqual(self.confirm()[0], 0)
        self.assert_phases_advance()

    def test_a_phase_advance_cannot_ask_the_owner(self):
        before = self.card.read_bytes()
        for flags in (['--authorize'], ['--message', self.root / 'message.json']):
            with self.subTest(flags=flags):
                code, _, err = self.run_cli(autopilot_card, 'phase', self.card, 'refine', *flags)
                self.assertEqual(code, 2)
                self.assertIn('a phase needs no authorization', err)
        self.assertEqual((self.card.read_bytes(), self.service.opened), (before, []))

    def test_confirm_take_over_and_merge_still_refuse_without_proof(self):
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'confirm', self.card, '--words', WORDS), before, 'confirmation')
        self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card), before, 'take-over')
        self.buildable()
        self.card.write_text(run_control.fields(self.card.read_text(), {'confirmed': '2026-01-01 by rule "go"'}))
        before = self.card.read_bytes()
        code, _, err = self.run_cli(autopilot_card, 'phase', self.card, 'dispatch')
        self.assertEqual(code, 1)
        self.assertIn('was confirmed by rule, not by the user', err)
        self.assertEqual((self.card.read_bytes(), self.service.opened), (before, []))
        revision, opened = self.adopt(), len(self.service.opened)
        before = self.card.read_bytes()
        target = {'repo': 'a/b', 'base': 'main', 'pr': 12}
        for merge in ([], ['--merge-pr', '12']):
            with (self.subTest(merge=merge), patch.object(pr_safety, 'requested_target', return_value=target),
                  patch.object(pr_safety, 'verify_target', return_value=(target, []))):
                code, _, err = self.run_cli(run_control, 'resume', self.card, '--expect', revision, '--request-id',
                                            'resume', '--reason', 'continue', *merge)
                self.assertEqual(code, 2, err)
        state = run_control.read(self.card)
        self.assertEqual((self.card.read_bytes(), state['revision'], state.get('merge_grant')), (before, revision, None))
        self.assertEqual(len(self.service.opened), opened)


if __name__ == '__main__':
    unittest.main()
