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
        spent = patch.object(external_authorization, 'spent_folder', return_value=self.root / 'spent')
        spent.start()
        self.addCleanup(spent.stop)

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

    def test_the_approval_card_for_a_confirmation_names_what_its_grant_grants(self):
        # Rule: the owner's approval card names the actions, scope and expiry the confirmation pre-authorizes.
        self.local_card()
        grant = {'grant': 'take-over, local-delivery', 'grant-scope': 'local', 'grant-until': '2999-01-01T00:00:00Z'}
        self.card.write_text(self.card.read_text() + ''.join(f'{key}: {value}\n' for key, value in grant.items()))
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        entry = next(iter(self.requests().values()))
        self.assertEqual(entry['fields']['target'], {'grant': 'take-over, local-delivery', 'grant_scope': 'local',
                                                     'grant_until': '2999-01-01T00:00:00Z'})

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

    def test_every_wait_says_the_owners_own_message_also_answers(self):
        # The service ties an approval to the card's first direct reply. When the owner answered another post of the same
        # text, the card stays pending until it expires, so the wait itself must name the way that still takes the reply.
        confirm = (autopilot_card, 'confirm', self.card)
        before = self.card.read_bytes()
        reply = None
        for wait in ('waits for the owner', 'is still pending', 'expired'):
            with self.subTest(wait=wait):
                code, _, err = self.run_cli(*confirm, '--authorize')
                self.assertEqual(code, 2)
                self.assertIn(wait, err)
                self.assertIn('--message <file>', err)
            self.clock += 60 if reply is None else external_authorization.MAX_TTL
            reply = reply or self.relay('核准', reply='second-post-of-the-card')
        self.assertEqual(self.card.read_bytes(), before)
        self.ask(*confirm, '--authorize')
        self.service.answer = {'decision': 'expired'}
        self.assert_blocked(self.run_cli(*confirm, '--authorize'), before, '--message <file>')
        code, _, err = self.run_cli(*confirm, '--message', reply)
        self.assertEqual(code, 0, err)

    def test_one_message_authorizes_one_action(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assertEqual(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.relay())[0], 0)
        self.ask(autopilot_card, 'take-over', self.card, '--authorize')
        self.service.receipts = {key: self.clock for key in self.service.receipts}
        before = self.card.read_bytes()
        self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card, '--message',
                                         self.root / 'm1.json'), before, 'already')

    def test_another_checkout_cannot_spend_the_message_again(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assertEqual(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.relay())[0], 0)
        self.card = self.other_run('checkout/.scratch')
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.service.receipts = {key: self.clock for key in self.service.receipts}
        self.assert_blocked(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.root / 'm1.json'),
                            self.card.read_bytes(), 'already')

    def other_run(self, folder='.scratch'):
        card = self.root / folder / 'other-run' / 'autopilot.md'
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

    def test_a_run_that_changed_after_the_message_was_still_waiting_when_it_was_sent(self):
        first, self.card = self.card, self.other_run()
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        other, self.card = self.card, first
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        message = self.relay()
        other.write_text(other.read_text() + '\n')
        confirm = (autopilot_card, 'confirm', self.card, '--message', message)
        os.utime(other, (self.clock + 5, self.clock + 5))
        self.assert_blocked(self.run_cli(*confirm), self.card.read_bytes(), 'other-run')
        # One that had already moved on before the message was not waiting.
        os.utime(other, (self.clock - 5, self.clock - 5))
        code, _, err = self.run_cli(*confirm)
        self.assertEqual(code, 0, err)

    def test_a_message_stays_spent_when_the_state_folder_moves(self):
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assertEqual(self.run_cli(autopilot_card, 'confirm', self.card, '--message', self.relay())[0], 0)
        self.ask(autopilot_card, 'take-over', self.card, '--authorize')
        self.service.receipts = {key: self.clock for key in self.service.receipts}
        with patch.object(external_authorization, 'spent_folder', return_value=self.root / 'moved'):
            self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card, '--message',
                                             self.root / 'm1.json'), self.card.read_bytes(), 'already')

    def test_only_the_cards_latest_request_is_open(self):
        self.ask(autopilot_card, 'take-over', self.card, '--authorize')
        self.ask(autopilot_card, 'confirm', self.card, '--authorize')
        self.assert_blocked(self.run_cli(autopilot_card, 'take-over', self.card, '--message', self.relay()),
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

    def test_a_relayed_message_grants_the_merge_of_a_card_a_relay_confirmed(self):
        self.card.write_text(run_control.fields(self.card.read_text(), {
            'confirmed': '2026-01-01 "go"', 'delivery': 'pr-only', 'confirmed-by': 'relayed(Bot)'}))
        self.assertEqual(self.run_cli(run_control, 'adopt', self.card, '--source', 'fixture')[0], 0)
        target = {'repo': 'a/b', 'base': 'main', 'pr': 12}
        resume = (run_control, 'resume', self.card, '--expect', 1, '--request-id', 'merge', '--reason', 'grant',
                  '--merge-pr', '12')
        with (patch.object(pr_safety, 'requested_target', return_value=target),
              patch.object(pr_safety, 'verify_target', return_value=(target, ['docs']))):
            self.ask(*resume, '--authorize')
            code, _, err = self.run_cli(*resume, '--message', self.relay())
        self.assertEqual(code, 0, err)

    def test_a_relayed_grant_that_names_no_pull_request_merges_only_proven_work(self):
        # The owner answered after the request, so a request for an open pull request shows they could see its gaps.
        for name, target, option, said in (
                ('open', {'repo': 'a/b', 'base': 'main', 'pr': 12}, ('--merge-pr', '12'), None),
                ('planned', {'repo': 'a/b', 'base': 'main', 'pr': None, 'branch': 'feat/run'}, ('--merge-base', 'main'),
                 'delivery verification failed')):
            with self.subTest(name):
                self.card = support.run_card(self.root / name / '.scratch/run/autopilot.md', phase='pr')
                revision = run_control.adopt(self.card, 'fixture')['revision']
                resume = (run_control, 'resume', self.card, '--expect', revision, '--request-id', 'merge',
                          '--reason', 'grant', *option)
                with (patch.object(pr_safety, 'requested_target', return_value=target),
                      patch.object(pr_safety, 'verify_target', return_value=(target, ['docs']))):
                    self.ask(*resume, '--authorize')
                    code, _, err = self.run_cli(*resume, '--message', self.relay(f'{GRANT} {self.card.parent.name}', name))
                self.assertEqual(code, 0, err)
                report = self.card.with_name('reports') / 'spec-review.md'
                report.parent.mkdir(exist_ok=True)
                report.write_text(f'---\nreview_head: {"a" * 40}\n---\n')
                unproven = lambda card, completion=False: 'delivery verification failed' if completion else None
                with (patch.object(run_control, 'delivery_problem', side_effect=unproven),
                      patch.object(pr_safety, 'merge_target', return_value=dict(target, pr=12, head='a' * 40, method='squash')),
                      patch.object(pr_safety, 'require_passing', return_value=float(self.start - 60)),
                      patch.object(pr_safety, 'submit_merge') as submitted,
                      patch.object(pr_safety, 'read_merge_state', return_value='merged')):
                    merge = lambda: run_control.merge(self.card, revision + 1, 12, 'a' * 40, 'squash')
                    if said:
                        with self.assertRaisesRegex(ValueError, said):
                            merge()
                    else:
                        merge()
                self.assertEqual(submitted.called, said is None)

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

    def owner_row(self, kind, choice, **fields):
        source = {'actor': 'user', 'reference': 'relayed chat message'}
        row = {'kind': kind, 'source': source, 'scope': ['export'], 'evidence_ids': [], **fields}
        self.card.with_name('ledger.md').write_text(
            '# ledger\n\n| # | Decision | Hinge | Rejected |\n|---|---|---|---|\n'
            f'| U3 (user) | {choice} | {json.dumps(row)} | none |\n')
        import research_pack
        return research_pack.ledger(self.card.with_name('ledger.md').read_text())['U3']

    def granted(self, authorize, message):
        """Ask through `authorize`, then answer with the relayed message; both as the docs say to call it."""
        with patch.object(external_authorization, 'client', return_value=self.service):
            with self.assertRaisesRegex(ValueError, 'waits for the owner'):
                authorize(self.card, 'U3', authorize=True)
            self.clock += 60
            authorize(self.card, 'U3', message=self.relay(message=message))

    def test_a_relayed_message_grants_an_allowance(self):
        self.managed()
        row = self.owner_row('decision', 'Allow x/01 recall 80', question_id='Q', hinge_id='H', premise='p',
                             depends_on=[], reopen_if='r', kill_if='k', evidence_ids=['A'],
                             adjudication={'actor': 'user', 'reference': 'relayed chat message', 'rationale': 'yes',
                                           'evidence_ids': ['A']})
        self.assertFalse(run_control.approved_allowance(self.card, row))
        self.granted(run_control.authorize_allowance, 'allow')
        self.assertEqual(self.service.opened[-1][0]['target']['choice'], 'Allow x/01 recall 80')
        self.assertTrue(run_control.approved_allowance(self.card, row))
        self.assertFalse(run_control.approved_allowance(self.card, dict(row, choice='Allow x/01 recall 10')))
        self.assertEqual(run_control.read(self.card)['events'][-1]['source']['reference'], 'allow')

    def test_a_relayed_message_grants_one_recovery(self):
        self.managed()
        self.owner_row('override', 'Recover', gate='research', action='recover-evidence', probe='read log',
                       head='a' * 40, authorization_id='grant', reason='lost log', expires_at='2099-01-01T00:00:00Z')
        self.granted(run_control.authorize_recovery, 'recover')
        with patch.object(run_control, 'research_head', return_value='a' * 40):
            self.assertEqual(run_control.reserve_recovery(self.card, 'U3', 'a' * 40, ['export'], 'read log'), 'read log')
            with self.assertRaisesRegex(ValueError, 'already reserved'):
                run_control.reserve_recovery(self.card, 'U3', 'a' * 40, ['export'], 'read log')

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
