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
import run_control
import state_files


WORDS = 'Approve this card'
APPROVED = {'decision': 'approved', 'statement': '0000000000000000000000000000000000000000000000000000000000000001', 'origin': 'account-only', 'human_presence_proved': False}


class FakeService:
    """An authorization service that binds each request to the fields it was opened with."""

    def __init__(self):
        self.records = {}
        self.opened = []
        self.asked = []
        self.answer = dict(decision='pending', statement=None, origin=None, human_presence_proved=None)
        self.failure = None
        self.ids = []
        self.on_decision = None
        self.open_answer = None

    def open(self, fields, ttl):
        if self.failure:
            raise self.failure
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
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.record = self.card.with_name('authorizations.json')
        self.service = FakeService()

    def run_cli(self, module, *args):
        """Run a script's entry point in this process with the fake service as its client."""
        out, err = io.StringIO(), io.StringIO()
        env = {key: os.environ[key] for key in ('PATH', 'HOME') if key in os.environ}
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
        self.assertEqual(values['delivery'], 'pr-only')
        stored = self.requests()['00000000000000000000000000000001']
        self.assertEqual((stored['status'], stored['statement']), ('consumed', '0000000000000000000000000000000000000000000000000000000000000001'))
        self.assertEqual(stored['origin'], 'account-only')
        self.assertIs(stored['human_presence_proved'], False)

    def test_wrong_action_is_refused(self):
        self.confirm()
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--authorize'), before,
                            'authorization request 00000000000000000000000000000002')
        self.assertEqual(self.service.opened[-1][0], self.fields('phase-advance', target='refine'))
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'pending')
        self.assertEqual(self.service.asked, [])

    def test_open_answer_times_are_bounded(self):
        before = self.card.read_bytes()
        now, ttl = int(time.time()), external_authorization.MAX_TTL
        for name, issued, expires in (('issued in the future', now + 120, now + 180),
                                      ('expires past the ceiling', now + 60, now + 60 + ttl)):
            with self.subTest(answer=name):
                self.service.open_answer = {'id': 'f' * 32, 'issued_at': issued, 'expires_at': expires,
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
        record['requests']['00000000000000000000000000000001']['expires_at'] = int(time.time()) - 1
        self.record.write_text(json.dumps(record))
        self.service.answer = dict(APPROVED)
        before = self.card.read_bytes()
        self.assert_blocked(self.confirm(), before, '00000000000000000000000000000001 expired')
        self.assertEqual(self.requests()['00000000000000000000000000000001']['status'], 'expired')
        self.assertEqual(self.service.asked, [])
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

    def test_consumed_needs_all_four_conditions(self):
        """A `consumed` answer is this client's own lost approval only when all four conditions hold; breaking any one
        alone makes it a replay that is refused without advancing."""
        request = '00000000000000000000000000000001'
        consumed = dict(APPROVED, decision='consumed')
        other = '00000000000000000000000000000009'

        def record(change):
            stored = json.loads(self.record.read_text())
            change(stored['requests'])
            self.record.write_text(json.dumps(stored))

        def not_pending(requests):  # (1) the local record already advanced the gate on this id
            requests[request]['consumed_at'] = int(time.time())

        def statement_used(requests):  # (2) the statement is recorded for another request
            requests[other] = dict(requests[request], status='consumed', statement=APPROVED['statement'],
                                   origin='account-only', human_presence_proved=False, consumed_at=int(time.time()))

        clock = [time.time()]
        cases = {
            '1 local record no longer pending': (not_pending, consumed, None),
            '2 statement already recorded': (statement_used, consumed, None),
            '3 local clock past expires_at': (None, consumed, lambda: clock.__setitem__(0, clock[0] + 7200)),
            '4 origin not account-only': (None, dict(consumed, origin='api-authorized'), None),
            '4 human presence proved': (None, dict(consumed, human_presence_proved=True), None),
        }
        for name, (change, answer, on_decision) in cases.items():
            with self.subTest(condition=name):
                if self.record.exists():
                    self.record.unlink()
                self.service = FakeService()
                self.confirm()
                if change:
                    record(change)
                self.service.answer = answer
                self.service.on_decision = on_decision
                clock[0] = time.time()
                before = self.card.read_bytes()
                with patch.object(external_authorization.time, 'time', side_effect=lambda: clock[0]):
                    self.assert_blocked(self.confirm(), before, f'{request} was already consumed (a replay); refused')
                self.assertEqual(self.service.asked[-1][0], request)
                self.assertEqual(self.requests()[request]['status'], 'replayed')
                self.assertEqual(state_files.state_fields(self.card.read_text())['confirmed'], 'no')
        with self.subTest(condition='all four hold'):
            self.record.unlink()
            self.service = FakeService()
            self.confirm()
            self.service.answer = consumed
            code, _, err = self.confirm()
            self.assertEqual(code, 0, err)
            self.assertEqual(state_files.state_fields(self.card.read_text())['confirmed-by'],
                             f'authorized({request}:{APPROVED["statement"]}:account-only:human-presence-unproved)')
            stored = self.requests()[request]
            self.assertEqual((stored['status'], stored['statement'], stored['origin'], stored['human_presence_proved']),
                             ('consumed', APPROVED['statement'], 'account-only', False))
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

    def test_unmanaged_phase_and_take_over_through_authorization(self):
        self.service.answer = dict(APPROVED)
        self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--authorize')
        code, _, err = self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--authorize')
        self.assertEqual(code, 0, err)
        self.assertEqual(state_files.state_fields(self.card.read_text())['phase'], 'refine')
        self.service.answer = dict(APPROVED, statement='0000000000000000000000000000000000000000000000000000000000000002')
        args = ('take-over', self.card, '--authorize', '--dispatch-effort', 'high')
        self.run_cli(autopilot_card, *args)
        self.assertEqual(self.service.opened[-1][0]['target'], {'dispatch_effort': 'high'})
        code, _, err = self.run_cli(autopilot_card, *args)
        self.assertEqual(code, 0, err)
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['dispatch-effort'], 'high')
        self.assertEqual(values['take-over-item'], 'authorized(00000000000000000000000000000002:0000000000000000000000000000000000000000000000000000000000000002:account-only:human-presence-unproved)')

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
        self.assertEqual(source, {'kind': 'authorized',
                                  'reference': 'authorized(00000000000000000000000000000002:0000000000000000000000000000000000000000000000000000000000000004:account-only:human-presence-unproved)'})
        self.assertNotIn('origin', source)
        self.assertEqual(state_files.state_fields(self.card.read_text())['terminal'], '')

    def test_managed_phase_through_authorization(self):
        revision = self.adopt()
        self.service.answer = dict(APPROVED, statement='0000000000000000000000000000000000000000000000000000000000000005')
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--authorize'), before,
                            'authorization request 00000000000000000000000000000002')
        self.assertEqual(self.service.opened[-1][0]['revision'], f'rev-{revision:04d}')
        code, _, err = self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--authorize')
        self.assertEqual(code, 0, err)
        self.assertEqual(state_files.state_fields(self.card.read_text())['phase'], 'refine')
        self.assertEqual(run_control.read(self.card)['events'][-1]['source']['reference'],
                         'authorized(00000000000000000000000000000002:0000000000000000000000000000000000000000000000000000000000000005:account-only:human-presence-unproved)')

    def test_authorization_cannot_merge(self):
        revision = self.end(self.adopt())
        opened = len(self.service.opened)
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(run_control, 'resume', self.card, '--expect', revision, '--request-id', 'r',
                                         '--reason', 'continue', '--authorize', '--merge-base', 'main'),
                            before, 'external authorization cannot authorize merge')
        self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card, '--authorize', '--auto-merge'),
                            before, 'external authorization cannot authorize merge')
        self.assertEqual(len(self.service.opened), opened)


if __name__ == '__main__':
    unittest.main()
