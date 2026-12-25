"""A message ztatement proves the owner sent authorizes any gate, whoever relays it; nothing else relayed does."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

import support
import test_external_authorization as fixtures
import authorizer_transport
import autopilot_card
import external_authorization
import pr_safety
import publish_probe
import run_control
import state_files

GRANT = '授權你合併'


class Service(fixtures.FakeService):
    """The service with receipts for the owner's own messages; any other message is denied."""

    def __init__(self):
        super().__init__()
        self.receipts = {}
        self.change = {}

    def observe(self, message):
        text = hashlib.sha256(message['text'].encode()).hexdigest()
        created = self.receipts.get((message['messageId'], message['replyTo'], text))
        if created is None:
            raise authorizer_transport.Refused('DENIED')
        return {'observed': True, 'origin': 'account-only', 'messageId': message['messageId'],
                'replyTo': message['replyTo'], 'created': created, 'expires': created + 1209600,
                'executionGranted': False, 'humanPresenceProved': False, **self.change}


class RelayedMessage(fixtures.ExternalAuthorization):
    def setUp(self):
        super().setUp()
        self.service = Service()
        self.start = int(time.time())
        self.clock = self.start
        clock = patch.object(external_authorization.time, 'time', side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        open_request = self.service.open

        def opened(fields, ttl):
            answer = open_request(fields, ttl)
            return dict(answer, issued_at=self.clock, expires_at=self.clock + ttl)
        self.service.open = opened

    def relay(self, text=GRANT, message='m1', reply='', sent=None, receipt=True):
        """The file a relay's message leaves for the gate; `receipt` when the owner's account really sent it."""
        if receipt:
            digest = hashlib.sha256(text.encode()).hexdigest()
            self.service.receipts[message, reply, digest] = self.clock if sent is None else sent
        path = self.root / f'{message}.json'
        path.write_text(json.dumps({'messageId': message, 'replyTo': reply, 'text': text}))
        return path

    def ask(self, *args):
        """Run a gate that has no answer yet: it records its request and waits."""
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(*args), before, 'waits for the owner')
        self.clock += 60

    def local_card(self):
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.root)], check=True)
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'x'],
                       cwd=self.root, check=True)
        subprocess.run(['git', 'remote', 'add', 'origin', 'git@github.com:a/b.git'], cwd=self.root, check=True)
        support.run_card(self.card, mode='full', phase='align', confirmed='no', delivery='local',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})

    def test_the_owners_relayed_message_passes_the_local_delivery_gate(self):
        self.local_card()
        confirm = (autopilot_card, 'confirm', self.card)
        self.ask(*confirm, '--authorize')
        code, _, err = self.run_cli(*confirm, '--message', self.relay())
        self.assertEqual(code, 0, err)
        values = state_files.state_fields(self.card.read_text())
        self.assertTrue(values['confirmed'].endswith(f' "{GRANT}"'))
        self.assertEqual(values['delivery'], 'local')
        self.assertEqual(self.run_cli(publish_probe, self.card)[0], 0)
        self.assertTrue(state_files.local_eligible(self.card, state_files.state_fields(self.card.read_text())))
        entry = next(iter(self.requests().values()))
        self.assertEqual((entry['status'], entry['message']['messageId'], entry['message']['text']),
                         ('consumed', 'm1', GRANT))

    def test_a_message_the_owner_did_not_send_is_refused(self):
        self.local_card()
        confirm = (autopilot_card, 'confirm', self.card)
        self.ask(*confirm, '--authorize')
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay(message='bot', receipt=False)), before,
                            'no receipt')
        # The owner's message with other words, or a receipt that is not for this message, proves nothing either.
        self.relay(message='m2')
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay('合併全部', 'm2', receipt=False)), before,
                            'no receipt')
        for change in ({'observed': False}, {'origin': 'bot'}, {'messageId': 'other'}, {'replyTo': 'other'},
                       {'created': True}, {'expires': self.clock}, {'created': self.clock + 60}):
            with self.subTest(change=change):
                self.service.change = change
                self.assert_blocked(self.run_cli(*confirm, '--message', self.relay(message='m3')), before, 'waiting')
        self.assertFalse(self.card.with_name('local-confirmation.json').exists())

    def test_a_message_counts_only_after_the_request_it_answers(self):
        confirm = (autopilot_card, 'confirm', self.card)
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay()), before, 'no request')
        self.ask(*confirm, '--authorize')
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay(sent=self.start)), before, 'before')
        # The card changed since the request, so the request is no longer the one that was asked.
        self.card.write_text(self.card.read_text() + '\n')
        changed = self.card.read_bytes()
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay()), changed, 'no request')

    def test_an_expired_request_still_takes_a_later_message(self):
        # The approval card ends after an hour; the owner may answer in their own words later.
        confirm = (autopilot_card, 'confirm', self.card)
        self.ask(*confirm, '--authorize')
        self.clock += 2 * external_authorization.MAX_TTL
        code, _, err = self.run_cli(*confirm, '--message', self.relay())
        self.assertEqual(code, 0, err)

    def test_one_message_authorizes_one_action(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assertEqual(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.relay())[0], 0)
        self.ask(autopilot_card, 'phase', self.card, 'refine', '--authorize')
        self.service.receipts = {key: self.clock for key in self.service.receipts}
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--message',
                                         self.root / 'm1.json'), before, 'already')
        # Another run of the repository cannot spend it again.
        first, self.card = self.card, self.other_run()
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.service.receipts = {key: self.clock for key in self.service.receipts}
        self.assert_blocked(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.root / 'm1.json'),
                            self.card.read_bytes(), 'already')
        self.card = first

    def other_run(self):
        card = self.root / '.scratch' / 'other-run' / 'autopilot.md'
        support.research_fixture(card.parent, [])
        return support.run_card(card, mode='full', phase='align', confirmed='no',
                                **{'dispatch-effort': 'medium', 'review-effort': 'medium'})

    def test_a_message_names_its_run_when_another_was_waiting(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        first, self.card = self.card, self.other_run()
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        confirm = (autopilot_card, 'confirm', self.card)
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay()), before, 'other-run')
        unnamed = self.relay(message='m2')
        self.clock += 60
        second, self.card, named = self.card, first, self.relay('授權你合併authorized-run這個', 'm3')
        code, _, err = self.run_cli(autopilot_card, 'confirm', self.card, '--message', named)
        self.assertEqual(code, 0, err)
        # The first run has since moved on, but it was waiting when this message was sent.
        self.card = second
        self.assert_blocked(self.run_cli(*confirm, '--message', unnamed), before, 'other-run')

    def test_only_the_cards_latest_request_is_open(self):
        self.ask(autopilot_card, 'phase', self.card, 'refine', '--authorize')
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assert_blocked(self.run_cli(autopilot_card, 'phase', self.card, 'refine', '--message', self.relay()),
                            self.card.read_bytes(), 'later request')

    def managed(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assertEqual(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.relay(message='c'))[0], 0)
        self.clock += 60
        code, out, err = self.run_cli(run_control, 'adopt', self.card, '--source', 'fixture')
        self.assertEqual(code, 0, err)
        return json.loads(out)['revision']

    def test_a_relayed_message_is_the_merge_grant_of_a_managed_run(self):
        revision = self.managed()
        target = {'repo': 'a/b', 'base': 'main', 'pr': 12}
        resume = (run_control, 'resume', self.card, '--expect', revision, '--request-id', 'merge', '--reason', 'grant',
                  '--merge-pr', '12')
        with (patch.object(pr_safety, 'requested_target', return_value=target),
              patch.object(pr_safety, 'verify_target', return_value=(target, ['docs']))):
            self.ask(*resume, '--authorize')
            self.assertEqual(self.service.opened[-1][0]['target'], dict(target, merge=True))
            # A take-over without the merge is another action.
            self.assert_blocked(self.run_cli(*resume[:-2], '--message', self.relay()), self.card.read_bytes(),
                                'no request')
            code, _, err = self.run_cli(*resume, '--message', self.relay())
        self.assertEqual(code, 0, err)
        state = run_control.read(self.card)
        values = state_files.state_fields(state['card_text'])
        self.assertEqual(values['auto-merge'], 'yes')
        self.assertEqual(run_control.require_grant(self.card, state, values), dict(target, authorization='merge'))

    def test_a_target_github_refuses_leaves_the_message_unspent(self):
        revision = self.managed()
        target = {'repo': 'a/b', 'base': 'main', 'pr': 12}
        resume = (run_control, 'resume', self.card, '--expect', revision, '--request-id', 'merge', '--reason', 'grant',
                  '--merge-pr', '12')
        with (patch.object(pr_safety, 'requested_target', return_value=target),
              patch.object(pr_safety, 'verify_target', return_value=(target, ['docs'])) as verified):
            self.ask(*resume, '--authorize')
            verified.side_effect = external_authorization.human_intent.WaitingOnUser('no required checks')
            message = self.relay()
            self.assert_blocked(self.run_cli(*resume, '--message', message), self.card.read_bytes(), 'required checks')
            verified.side_effect = None
            self.assertEqual(self.run_cli(*resume, '--message', message)[0], 0)

    def test_a_relayed_message_grants_an_allowance_and_a_recovery(self):
        self.managed()
        state = run_control.read(self.card)
        for action in ('allowance', 'recover-evidence'):
            with self.subTest(action=action), patch.object(external_authorization, 'client', return_value=self.service):
                words = f'Allow {action}'
                with self.assertRaisesRegex(ValueError, 'waits for the owner'):
                    run_control.owner_decision(self.card, state, action, words, authorize=True)
                self.clock += 60
                proof = run_control.owner_decision(self.card, state, action, words, message=self.relay(message=action))
                self.assertEqual((proof['kind'], proof['reference']), ('authorized', action))

    def test_a_service_role_without_the_tool_says_so(self):
        confirm = (autopilot_card, 'confirm', self.card)
        self.ask(*confirm, '--authorize')
        self.service.observe = lambda message: (_ for _ in ()).throw(authorizer_transport.Refused('invalid_arguments'))
        self.assert_blocked(self.run_cli(*confirm, '--message', self.relay()), self.card.read_bytes(),
                            'verify_observation')

    def test_a_malformed_message_file_is_refused_before_any_call(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        path = self.root / 'bad.json'
        for body in ('[]', '{}', '{"messageId": "m", "replyTo": "", "text": ""}',
                     '{"messageId": "a b", "replyTo": "", "text": "x"}',
                     '{"messageId": "m", "replyTo": "", "text": "x", "owner": true}'):
            with self.subTest(body=body):
                path.write_text(body)
                self.assert_blocked(self.run_cli(autopilot_card, 'confirm', self.card, '--message', path),
                                    self.card.read_bytes(), 'messageId')


for name in dir(fixtures.ExternalAuthorization):  # Only this file's cases: the base's run in their own file.
    if name.startswith('test_') and name not in vars(RelayedMessage):
        setattr(RelayedMessage, name, None)


class LaunchedThread(unittest.TestCase):
    def rows(self, thread, *texts):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / 'record.jsonl'
            record.write_text('\n'.join(json.dumps(
                {'type': 'user', 'sessionId': 's', 'uuid': str(at), 'timestamp': at + 1,
                 'message': {'role': 'user', 'content': text}}) for at, text in enumerate(texts)))
            with patch.dict(os.environ, {'T3CODE_THREAD_ID': thread, 'CLAUDE_CODE_SESSION_ID': 's'}):
                return [row['text'] for row in run_control.user_messages(record, 'claude', ['s'])]

    def test_the_message_an_agent_launched_a_thread_with_is_not_the_users(self):
        start = '/zloop:autopilot --auto-merge fix it'
        self.assertEqual(self.rows('mcp:launch:abc', start), [])
        self.assertEqual(self.rows('mcp:launch:abc', start, 'autopilot --take-over'), ['autopilot --take-over'])
        self.assertEqual(self.rows('5d82824d-dcf6-4950-ae66-4d18c5118fe8', start), [start])


if __name__ == '__main__':
    unittest.main()
