#!/usr/bin/env python3
"""Exercise authorization at CLI boundaries with a local T3 read and fake GitHub."""
import datetime
import json
import os
import re
import unittest

import support
import test_pr_safety
from test_pr_safety import BASE, BRANCH, PULL, REPO, SHA, SUBMIT
from t3_intent_fixture import T3Read


class HumanIntent(unittest.TestCase):
    THREAD = 't3-bound-thread'
    COMMAND = 'autopilot --take-over --auto-merge'

    def setUp(self):
        self.github = test_pr_safety.PRSafety()
        self.github.setUp()
        self.addCleanup(self.github.doCleanups)
        self.root = self.github.root
        self.env = self.github.env
        for key in ('T3_MCP_URL', 'T3_MCP_BEARER_TOKEN', 'T3_ACP_MCP_ENDPOINT', 'T3_ACP_MCP_AUTHORIZATION',
                    'T3CODE_HOME', 'T3CODE_THREAD_ID'):
            self.env.pop(key, None)
        self.env.update(HOME=str(self.root), T3CODE_THREAD_ID=self.THREAD, CODEX_SESSION_ID=self.THREAD)
        self.github.pull_from(self.root / 'autopilot.md')
        self.github.replies[f'api --hostname github.com {BRANCH}'] = {
            'name': BASE, 'protected': True, 'protection': {'enabled': True,
                'required_status_checks': {'enforcement_level': 'everyone', 'contexts': ['tests']}}}

    def host(self, *, acp=False):
        self.github.t3 = T3Read(self, self.root, self.env, self.THREAD, acp=acp)
        return self.github.t3

    def card(self, *, confirmed='2026-10-27 "go"', **extra):
        return support.run_card(self.root / 'autopilot.md', phase='pr', confirmed=confirmed,
                                session=self.THREAD, mode='full',
                                **{'dispatch-effort': 'medium', 'review-effort': 'medium', **extra})

    def adopt(self, card):
        result = self.cli('run_control.py', 'adopt', card, '--source', 'existing run')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def cli(self, script, *args):
        return self.github.run_cli(script, *[str(arg) for arg in args])

    def confirm(self, card, *args):
        return self.cli('autopilot_card.py', 'confirm', card, '--words', 'Confirm this card', *args)

    def typed(self, command=None):
        """The bound Pi session's record, with `command` as the user message sent just now."""
        native = self.root / 'session.jsonl'
        native.write_text('\n'.join(map(json.dumps, [
            {'type': 'session', 'id': self.THREAD},
            {'type': 'message', 'id': 'typed', 'parentId': None,
             'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
             'message': {'role': 'user', 'content': [{'type': 'text', 'text': command or self.COMMAND}]}}])))
        return native

    def resume(self, card, revision, request, *args, native=None):
        return self.cli('run_control.py', 'resume', card, '--expect', revision, '--request-id', request,
                        '--reason', 'resume the checked run', '--native', native or self.typed(), '--runtime', 'pi',
                        *args)

    def merge(self, card, revision, pr=12, head=SHA):
        return self.cli('run_control.py', 'merge', card, '--expect', revision, '--merge-pr', pr,
                        '--head', head, '--method', 'squash')

    def control(self, card):
        return card.with_name('autopilot-control.json')

    def assert_waiting(self, result, detail):
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('waiting-on-user:', result.stderr)
        self.assertIn(detail, result.stderr)

    def request_text(self, result, words):
        self.assert_waiting(result, 'human intent')
        match = re.search(rf'(?m)^{re.escape(words)}\nzloop-intent: [0-9a-f]{{64}}$', result.stderr)
        self.assertIsNotNone(match, result.stderr)
        return match[0]

    def github_calls(self):
        return [json.loads(line) for line in self.github.calls.read_text().splitlines()]

    def merge_calls(self):
        if not self.github.calls.exists():
            return []
        return [call for call in self.github_calls() if 'PUT' in call]

    def test_where_t3_can_say_a_command_no_person_sent_changes_nothing(self):
        card = self.card(**{'intent-thread': self.THREAD})
        self.adopt(card)
        native = self.typed()
        args = ('--merge-pr', 12)
        before = card.read_bytes(), self.control(card).read_bytes()
        host = self.host()
        for item in (host.item(self.COMMAND, source='mcp', author='agent'),
                     host.item(self.COMMAND, source='mcp', author='user'),
                     host.item(self.COMMAND, source='web', author='agent'),
                     host.item(self.COMMAND, source='provider', author='user'),
                     dict(host.item(self.COMMAND), visibility='synthetic'),
                     host.item('Summarize the run.'),
                     host.item('autopilot --take-over'),
                     {'role': 'user', 'text': self.COMMAND}):
            with self.subTest(item=item):
                host.readback(item)
                self.assert_waiting(self.resume(card, 1, 'injected', *args, native=native), 'traced to a person')
                self.assertEqual((card.read_bytes(), self.control(card).read_bytes()), before)
        host.readback(host.item(self.COMMAND))
        self.env['T3CODE_THREAD_ID'] = 'another-thread'
        self.assert_waiting(self.resume(card, 1, 'unbound-thread', *args, native=native), 'no current T3 thread is bound')
        self.env['T3CODE_THREAD_ID'] = self.THREAD
        runtime = host.runtime.read_text()
        host.runtime.write_text(json.dumps({'origin': 'http://127.0.0.1:1', 'pid': os.getpid(), 'port': 1}))
        reads = list(host.reads)
        self.assert_waiting(self.resume(card, 1, 'unbound-endpoint', *args, native=native), 'traced to a person')
        self.assertEqual(host.reads, reads)
        self.assertEqual((card.read_bytes(), self.control(card).read_bytes()), before)
        host.runtime.write_text(runtime)
        granted = self.resume(card, 1, 'person', *args, native=native)
        self.assertEqual(granted.returncode, 0, granted.stderr)
        origin = json.loads(self.control(card).read_text())['events'][-1]['source']['origin']
        self.assertEqual((origin['origin'], origin['thread'], origin['item']), ('web', self.THREAD, 'fixture-item'))
        self.assertEqual(self.merge_calls(), [])

    def test_authoritative_human_intent_is_bound(self):
        host = self.host()
        card = self.card(confirmed='no')
        words = self.request_text(self.confirm(card, '--confirmed-by', 'human'), 'Confirm this card')
        host.readback(host.item(words))
        confirmed = self.confirm(card, '--confirmed-by', 'human')
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        self.assertIn('confirmed-by: human\n', card.read_text())
        self.assert_waiting(self.confirm(card, '--confirmed-by', 'human'), 'human intent')
        self.adopt(card)
        args = ('--merge-pr', 12)
        self.github.replies[f'api --hostname github.com repos/{REPO}/pulls/13'] = dict(
            self.github.replies[f'api --hostname github.com {PULL}'], number=13)
        native = self.typed()
        before = self.control(card).read_bytes()
        for items, thread, run in (
                ([host.item(self.COMMAND, thread='different')], None, None),
                ([host.item(self.COMMAND)], 'different', None),
                ([host.item(self.COMMAND)], None, 'superseded'),
                ([host.item(self.COMMAND), host.item(self.COMMAND, item='another')], None, None)):
            with self.subTest(thread=thread, run=run, items=items):
                host.readback(*items, thread=thread, run=run)
                self.assert_waiting(self.resume(card, 1, 'mismatch', *args, native=native), 'traced to a person')
                self.assertEqual(self.control(card).read_bytes(), before)
        host.readback(host.item(self.COMMAND, source='mobile', item='merge-item'))
        wrong_rev = self.resume(card, 2, 'wrong-revision', *args, native=native)
        self.assert_waiting(wrong_rev, 'revision')
        accepted = self.resume(card, 1, 'verified', *args, native=native)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(json.loads(accepted.stdout)['revision'], 2)
        self.assertTrue(all(call['arguments']['threadId'] == self.THREAD for call in host.reads), host.reads)
        self.assert_waiting(self.resume(card, 2, 'replay', *args, native=native), 'No recent explicit user command')
        self.assert_waiting(self.merge(card, 2, pr=13), 'does not match')
        self.assert_waiting(self.merge(card, 2, head='b' * 40), 'reviewed head')
        copied = self.root / 'copied' / card.name
        copied.parent.mkdir()
        copied.write_bytes(card.read_bytes())
        self.control(copied).write_bytes(self.control(card).read_bytes())
        self.assert_waiting(self.merge(copied, 2), 'new merge grant')
        self.assertNotIn(SUBMIT.split(), self.github_calls())
        self.github.structure_delivered(card)
        self.github.mergeable()
        submitted = self.merge(card, 2)
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        self.assertEqual(json.loads(submitted.stdout)['outcome'], 'merged')
        self.assert_waiting(self.merge(card, 3), 'consumed')
        self.assertEqual(self.merge_calls(), [SUBMIT.split()])

    def test_the_gate_prints_the_text_to_send_only_when_a_message_could_pass(self):
        # Rule: the gate asks the user to send its text only after reading T3 and finding no fresh matching message.
        # When this session cannot read its conversation, nothing the user sends can pass, so the refusal names the
        # cause and prints no code.
        host = self.host()
        card = self.card(confirmed='no')

        def confirm():
            return self.confirm(card, '--confirmed-by', 'human')

        for name, items in (('the command that started the turn', [host.item('autopilot fix the typo')]),
                            ('a question answered in the same turn',
                             [host.item('autopilot fix the typo'), host.item('Confirm this card', item='answer')]),
                            ('no message in the turn', [])):
            with self.subTest(name):
                host.readback(*items)
                self.request_text(confirm(), 'Confirm this card')
        host.readback(host.item('autopilot fix the typo'))
        runtime, token = host.runtime.read_text(), self.env['T3_MCP_BEARER_TOKEN']

        def elsewhere():
            host.runtime.write_text(json.dumps({'origin': 'http://127.0.0.1:1', 'pid': os.getpid(), 'port': 1}))

        def malformed():
            host.answer = {}

        for name, arrange, cause in (
                ('the runtime is another endpoint', elsewhere, 'the local T3 listener does not belong to the T3 runtime'),
                ('the credential is refused', lambda: self.env.update(T3_MCP_BEARER_TOKEN='revoked'),
                 'the T3 MCP credential was refused'),
                ('the answer is incomplete', malformed, 'the T3 provenance read is unavailable or incomplete')):
            with self.subTest(name):
                arrange()
                refused = confirm()
                host.runtime.write_text(runtime)
                self.env['T3_MCP_BEARER_TOKEN'] = token
                host.readback(host.item('autopilot fix the typo'))
                self.assert_waiting(refused, f'cannot be verified from this session ({cause}')
                self.assertIn('No message the user sends can pass until that is fixed', refused.stderr)
                self.assertNotIn('zloop-intent', refused.stderr)
                self.assertIn('confirmed: no\n', card.read_text())
        # A card bound to another conversation cannot be decided from this one, whatever is sent here.
        bound = self.card(confirmed='2026-10-27 by rule "go"', **{'intent-thread': 'another-thread'})
        refused = self.confirm(bound, '--confirmed-by', 'human')
        self.assert_waiting(refused, 'cannot be verified from this session (no current T3 thread is bound to this card)')
        self.assertNotIn('zloop-intent', refused.stderr)

    def test_relay_and_unattested_grants_cannot_merge(self):
        card = self.card(confirmed='no')
        confirmed = self.confirm(card, '--confirmed-by', 'relayed(Grok Bot)')
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        self.assertIn('delivery: pr-only\n', card.read_text())
        self.adopt(card)
        self.assert_waiting(self.merge(card, 1), 'new merge grant')
        self.assertEqual(self.merge_calls(), [])
        legacy = self.root / 'legacy.md'
        legacy.write_text(card.read_text().replace('confirmed-by: relayed(Grok Bot)', 'confirmed-by: human')
                          .replace('auto-merge: no', 'auto-merge: yes')
                          .split('control:', 1)[0])
        other = self.root / 'legacy'
        other.mkdir()
        legacy = legacy.rename(other / 'autopilot.md')
        self.assertFalse(self.control(legacy).exists())
        command = ('merge', '--pr', 12, '--head', SHA, '--method', 'squash')
        self.assert_waiting(self.cli('pr_safety.py', *command, '--card', legacy), 'managed')
        self.assert_waiting(self.cli('pr_safety.py', *command), 'managed')
        self.assert_waiting(self.cli('run_control.py', 'adopt', legacy, '--source', 'legacy grant', '--merge-pr', 12),
                            'verified merge grant')
        record = self.control(card)
        saved = json.loads(record.read_bytes())
        saved['card_text'] = saved['card_text'].replace('confirmed-by: relayed(Grok Bot)', 'confirmed-by: human')
        saved['card_text'] = saved['card_text'].replace('auto-merge: no', 'auto-merge: yes')
        saved['merge_grant'] = {'repo': REPO, 'base': BASE, 'pr': 12}
        card.write_text(saved['card_text'])
        record.write_text(json.dumps(saved))
        self.assert_waiting(self.merge(card, 1), 'new merge grant')
        self.assertEqual(self.merge_calls(), [])

    def test_antigravity_acp_t3_credential_proves_confirm_take_over_and_managed_resume(self):
        self.env.pop('CODEX_SESSION_ID', None)
        app_data = self.root / 'antigravity-acp'
        record = app_data / 'brain/agy-1/.system_generated/logs/transcript_full.jsonl'
        record.parent.mkdir(parents=True)
        record.write_text('')
        self.env.update(ANTIGRAVITY_APP_DATA_DIR=str(app_data), ANTIGRAVITY_CONVERSATION_ID='agy-1',
                        T3CODE_CLI_PATH='/t3/bin/t3')
        host = self.host(acp=True)
        self.assertNotIn('T3_MCP_BEARER_TOKEN', self.env)
        probe = self.cli('autopilot_card.py', 'intent-probe')
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout)['proof'], 't3')
        self.assertEqual(host.reads[-1]['arguments'].get('runLimit'), 50)
        # A queued follow-up run listed ahead of activeRunId in recentRuns must not hide the active run.
        host.answer['recentRuns'].insert(0, {'runId': 'queued-next', 'status': 'queued',
                                             'requestedAt': datetime.datetime.now(datetime.timezone.utc).isoformat()})
        queued_probe = self.cli('autopilot_card.py', 'intent-probe')
        self.assertEqual(queued_probe.returncode, 0, queued_probe.stderr)
        self.assertEqual(json.loads(queued_probe.stdout)['proof'], 't3')

        card = self.card(confirmed='no')
        words = self.request_text(self.confirm(card, '--confirmed-by', 'human'), 'Confirm this card')
        host.readback(host.item(words, item='agy-confirm'))
        confirmed = self.confirm(card, '--confirmed-by', 'human')
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        text = card.read_text()
        self.assertIn('confirmed-by: human\n', text)
        self.assertIn(f'intent-thread: {self.THREAD}\n', text)
        self.assertIn(f'session: agy-1, {self.THREAD}\n', text)

        os.utime(card, (1, 1))
        host.readback(host.item('autopilot --take-over', source='mcp', author='agent', item='bot-takeover'))
        self.assert_waiting(self.cli('autopilot_card.py', 'take-over', card), 'traced to a person')
        host.readback(host.item('autopilot --take-over', item='human-takeover'))
        taken = self.cli('autopilot_card.py', 'take-over', card)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        self.assertIn('take-over-item: human-takeover\n', card.read_text())

        self.adopt(card)
        resume_args = ('run_control.py', 'resume', card, '--expect', '1', '--request-id', 'agy-resume',
                       '--reason', 'resume from T3', '--merge-pr', '12')
        with_native = self.cli(*resume_args, '--native', record, '--runtime', 'antigravity')
        self.assert_waiting(with_native, 'omit --native and --runtime')
        for bad in (host.item(self.COMMAND, source='mcp', author='agent', item='bad-1'),
                    host.item('autopilot --take-over', item='bad-2')):
            host.readback(bad)
            self.assert_waiting(self.cli(*resume_args), 'traced to a person')
        host.readback(host.item(self.COMMAND, source='web', item='agy-merge-turn'))
        mismatch = self.cli(*resume_args, '--effort', 'low')
        self.assert_waiting(mismatch, "level flags passed here are not the typed command's")
        resumed = self.cli(*resume_args)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        source = json.loads(self.control(card).read_text())['events'][-1]['source']
        self.assertEqual((source['origin']['origin'], source['origin']['item']), ('web', 'agy-merge-turn'))
        self.assertEqual(source['flags'], ['--take-over', '--auto-merge'])
        replay = self.cli('run_control.py', 'resume', card, '--expect', '2', '--request-id', 'agy-replay',
                          '--reason', 'replay', '--merge-pr', '12')
        self.assert_waiting(replay, "came before the card's last change")
        host.readback(host.item(self.COMMAND, source='web', item='agy-merge-turn'))
        same_item = self.cli('run_control.py', 'resume', card, '--expect', '2', '--request-id', 'agy-replay-2',
                             '--reason', 'replay same item', '--merge-pr', '12')
        self.assert_waiting(same_item, 'already changed a run')
        self.github.structure_delivered(card)
        self.github.mergeable()
        merged = self.merge(card, 2)
        self.assertEqual(merged.returncode, 0, merged.stderr)
        self.assertEqual(self.merge_calls(), [SUBMIT.split()])

    def test_malformed_or_mismatched_acp_credential_fails_closed(self):
        host = self.host(acp=True)
        card = self.card(confirmed='no')
        endpoint, auth = self.env['T3_ACP_MCP_ENDPOINT'], self.env['T3_ACP_MCP_AUTHORIZATION']
        for name, changes, cause, expect_read in (
                ('non-bearer scheme', {'T3_ACP_MCP_AUTHORIZATION': 'Basic fixture-token'},
                 'the local T3 read credential is malformed', False),
                ('bearer without token', {'T3_ACP_MCP_AUTHORIZATION': 'Bearer'},
                 'the local T3 read credential is malformed', False),
                ('whitespace auth', {'T3_ACP_MCP_AUTHORIZATION': '   '},
                 'the local T3 read credential is malformed', False),
                ('missing endpoint', {'T3_ACP_MCP_ENDPOINT': ''},
                 'the MCP endpoint does not match the local T3 runtime', False),
                ('wrong endpoint', {'T3_ACP_MCP_ENDPOINT': 'http://127.0.0.1:1/mcp'},
                 'the MCP endpoint does not match the local T3 runtime', False),
                ('revoked token', {'T3_ACP_MCP_AUTHORIZATION': 'Bearer revoked'},
                 'the T3 MCP credential was refused', True)):
            with self.subTest(name):
                self.env.update(changes)
                reads = len(host.reads)
                probe = self.cli('autopilot_card.py', 'intent-probe')
                refused = self.confirm(card, '--confirmed-by', 'human')
                self.env.update(T3_ACP_MCP_ENDPOINT=endpoint, T3_ACP_MCP_AUTHORIZATION=auth)
                self.assertEqual(probe.returncode, 1, probe.stdout + probe.stderr)
                self.assertIn(cause, json.loads(probe.stdout)['reason'])
                self.assert_waiting(refused, f'cannot be verified from this session ({cause}')
                self.assertNotIn('zloop-intent', refused.stderr)
                if not expect_read:
                    self.assertEqual(len(host.reads), reads)

    def test_t3_turn_cannot_be_replayed_across_t3_only_and_native_resume_paths(self):
        host = self.host()
        card = self.card(**{'intent-thread': self.THREAD})
        self.adopt(card)
        host.readback(host.item(self.COMMAND, source='web', item='shared-turn'))
        resumed = self.cli('run_control.py', 'resume', card, '--expect', '1', '--request-id', 't3-only',
                           '--reason', 'resume via T3', '--merge-pr', '12')
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.github.structure_delivered(card)
        self.github.mergeable()
        self.assertEqual(self.merge(card, 2).returncode, 0)
        # Replaying the same T3 turn via --native with a newer native timestamp must be refused.
        native = self.typed(self.COMMAND)
        before = self.control(card).read_bytes()
        cross = self.resume(card, 3, 'native-replay', '--merge-pr', '12', native=native)
        self.assert_waiting(cross, 'already changed a run')
        self.assertEqual(self.control(card).read_bytes(), before)

        # Reverse order: native+T3 resume first, then T3-only resume on the same T3 item must be refused.
        card2 = support.run_card(self.root / 'second/autopilot.md', phase='pr', confirmed='2026-10-27 "go"',
                                 session=self.THREAD, mode='full',
                                 **{'dispatch-effort': 'medium', 'review-effort': 'medium',
                                    'intent-thread': self.THREAD})
        self.github.pull_from(card2)
        self.adopt(card2)
        host.readback(host.item(self.COMMAND, source='web', item='native-first-turn'))
        first = self.resume(card2, 1, 'native-first', '--merge-pr', '12', native=self.typed(self.COMMAND))
        self.assertEqual(first.returncode, 0, first.stderr)
        host.readback(host.item(self.COMMAND, source='web', item='native-first-turn'))
        second = self.cli('run_control.py', 'resume', card2, '--expect', '2', '--request-id', 't3-second',
                          '--reason', 't3 replay', '--merge-pr', '12')
        self.assert_waiting(second, 'already changed a run')

    def test_t3_only_resume_accepts_start_command_merge_grant_only_before_adoption_on_active_run(self):
        host = self.host(acp=True)
        start = '/zloop:autopilot fix the typo --auto-merge'
        card = self.card(**{'intent-thread': self.THREAD})
        self.adopt(card)
        created = json.loads(self.control(card).read_text())['created_at']
        earlier = datetime.datetime.fromtimestamp(created - 10, datetime.timezone.utc).isoformat()
        later = datetime.datetime.fromtimestamp(created + 10, datetime.timezone.utc).isoformat()
        # Start command requested after adoption cannot grant a merge on an active run.
        host.readback(host.item(start, source='web', item='start-after'))
        host.answer['recentRuns'][0]['requestedAt'] = later
        self.assert_waiting(self.cli('run_control.py', 'resume', card, '--expect', '1', '--request-id', 'late-start',
                                     '--reason', 'late start', '--merge-pr', '12'),
                            'does not take this run over')
        # Start command requested before adoption carries the merge grant on an active run.
        host.readback(host.item(start, source='web', item='start-before'))
        host.answer['recentRuns'][0]['requestedAt'] = earlier
        granted = self.cli('run_control.py', 'resume', card, '--expect', '1', '--request-id', 'early-start',
                           '--reason', 'start grant', '--merge-pr', '12')
        self.assertEqual(granted.returncode, 0, granted.stderr)
        self.assertEqual(json.loads(self.control(card).read_text())['events'][-1]['source']['flags'], ['--auto-merge'])
        # On an ended run, a start command never counts.
        ended = self.cli('run_control.py', 'end', card, '--expect', '2', '--request-id', 'end-run',
                         '--terminal', 'waiting-on-user', '--source', 'test', '--reason', 'pause')
        self.assertEqual(ended.returncode, 0, ended.stderr)
        host.readback(host.item(start, source='web', item='start-ended'))
        host.answer['recentRuns'][0]['requestedAt'] = later
        self.assert_waiting(self.cli('run_control.py', 'resume', card, '--expect', '3', '--request-id', 'ended-start',
                                     '--reason', 'ended start', '--merge-pr', '12'),
                            'traced to a person')

    def test_current_t3_schema_verifies_confirm_and_human_turn_while_rejecting_unsafe_items(self):
        self.env.pop('CODEX_SESSION_ID', None)
        app_data = self.root / 'antigravity-acp'
        (app_data / 'brain/agy-current/.system_generated/logs').mkdir(parents=True)
        self.env.update(ANTIGRAVITY_APP_DATA_DIR=str(app_data), ANTIGRAVITY_CONVERSATION_ID='agy-current',
                        T3CODE_CLI_PATH='/t3/bin/t3')
        host = self.host(acp=True)
        card = self.card(confirmed='no')

        # A thread launched by another agent starts with a relayed, truncated MCP item; intent-probe still
        # reports T3 proof and confirm prints the scoped challenge.
        relayed_launch = host.current_item('/zloop:autopilot run task', source='mcp', author='agent',
                                           item='launch-item', senderThreadId='parent-thread',
                                           textTruncated=True, nextTextOffset=500)
        host.readback(relayed_launch)
        probe = self.cli('autopilot_card.py', 'intent-probe')
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout)['proof'], 't3')
        words = self.request_text(self.confirm(card, '--confirmed-by', 'human'), 'Confirm this card')

        unsafe = [
            ('senderThreadId-other', dict(senderThreadId='other-thread')),
            ('senderThreadId-self', dict(senderThreadId=self.THREAD)),
            ('senderThreadId-empty', dict(senderThreadId='')),
            ('sourceThreadId-other', dict(sourceThreadId='other-thread')),
            ('sourceThreadId-empty', dict(sourceThreadId='')),
            ('truncated-true', dict(textTruncated=True, nextTextOffset=len(words))),
            ('truncated-int-1', dict(textTruncated=1)),
            ('truncated-int-0', dict(textTruncated=0)),
            ('truncated-str', dict(textTruncated='false')),
            ('visibility-synthetic', dict(visibility='synthetic')),
            ('visibility-empty', dict(visibility='')),
            ('agent-author', dict(author='agent')),
            ('mcp-source', dict(source='mcp')),
            ('provider-source', dict(source='provider')),
        ]
        before = card.read_bytes()
        for label, overrides in unsafe:
            with self.subTest(phase='confirm', case=label):
                host.readback(host.current_item(words, item=f'bad-confirm-{label}', **overrides))
                self.assert_waiting(self.confirm(card, '--confirmed-by', 'human'), 'human intent')
                self.assertEqual(card.read_bytes(), before)

        # Prior relayed launch turn plus current-schema mobile user confirmation passes.
        host.readback(
            dict(relayed_launch, runId='prior-launch-run', position=0),
            host.current_item(words, source='mobile', item='mobile-confirm-item', position=155),
        )
        confirmed = self.confirm(card, '--confirmed-by', 'human')
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        card_text = card.read_text()
        self.assertIn('confirmed-by: human\n', card_text)
        self.assertIn('confirmation-item: mobile-confirm-item\n', card_text)
        self.assertIn(f'intent-thread: {self.THREAD}\n', card_text)
        # Replaying the same current-schema confirmation item is still rejected.
        self.assert_waiting(self.confirm(card, '--confirmed-by', 'human'), 'human intent')

        # Take-over (human_turn) rejects the same unsafe payloads and accepts current-schema local items.
        os.utime(card, (1, 1))
        before_takeover = card.read_bytes()
        for label, overrides in unsafe:
            with self.subTest(phase='take-over', case=label):
                host.readback(host.current_item('autopilot --take-over', item=f'bad-takeover-{label}', **overrides))
                self.assert_waiting(self.cli('autopilot_card.py', 'take-over', card), 'traced to a person')
                self.assertEqual(card.read_bytes(), before_takeover)
        host.readback(host.current_item('autopilot --take-over', source='mobile', item='mobile-takeover-item'))
        taken = self.cli('autopilot_card.py', 'take-over', card)
        self.assertEqual(taken.returncode, 0, taken.stderr)
        self.assertIn('take-over-item: mobile-takeover-item\n', card.read_text())

        # Managed resume (human_turn) rejects unsafe payloads and accepts current-schema & explicit-null items.
        self.adopt(card)
        resume_args = ('run_control.py', 'resume', card, '--expect', '1', '--request-id', 'current-resume',
                       '--reason', 'resume from current T3 schema', '--merge-pr', '12')
        before_control = self.control(card).read_bytes()
        for label, overrides in unsafe:
            with self.subTest(phase='resume', case=label):
                host.readback(host.current_item(self.COMMAND, item=f'bad-resume-{label}', **overrides))
                self.assert_waiting(self.cli(*resume_args), 'traced to a person')
                self.assertEqual(self.control(card).read_bytes(), before_control)
        host.readback(host.current_item(self.COMMAND, source='mobile', item='mobile-resume-item'))
        resumed = self.cli(*resume_args)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        origin = json.loads(self.control(card).read_text())['events'][-1]['source']['origin']
        self.assertEqual((origin['origin'], origin['thread'], origin['item']),
                         ('mobile', self.THREAD, 'mobile-resume-item'))

        # Explicit null optional fields (when serialized as JSON null) also pass on current schema.
        card_null = support.run_card(self.root / 'null-optional/autopilot.md', phase='pr', confirmed='no',
                                     session=self.THREAD, mode='full',
                                     **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        null_words = self.request_text(self.confirm(card_null, '--confirmed-by', 'human'), 'Confirm this card')
        host.readback(host.current_item(null_words, source='web', item='null-optional-confirm',
                                        sourceThreadId=None, senderThreadId=None,
                                        textTruncated=None, visibility=None))
        null_confirmed = self.confirm(card_null, '--confirmed-by', 'human')
        self.assertEqual(null_confirmed.returncode, 0, null_confirmed.stderr)
        self.assertIn('confirmation-item: null-optional-confirm\n', card_null.read_text())
        os.utime(card_null, (1, 1))
        host.readback(host.current_item('autopilot --take-over', source='web', item='null-optional-takeover',
                                        sourceThreadId=None, senderThreadId=None,
                                        textTruncated=None, visibility=None))
        null_taken = self.cli('autopilot_card.py', 'take-over', card_null)
        self.assertEqual(null_taken.returncode, 0, null_taken.stderr)
        self.assertIn('take-over-item: null-optional-takeover\n', card_null.read_text())


if __name__ == '__main__':
    unittest.main()
