#!/usr/bin/env python3
"""Managed controls reject invented user pauses, stale writes and diverged views."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import support


class RunControl(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.card = support.run_card(self.root / 'autopilot.md', phase='align', **{'intent-thread': 'host-1'})
        self.control = support.load_script('run_control.py')

    def user(self, text, role='user', session='host-1'):
        path = self.root / 'native.jsonl'
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        rows = [{'type': 'session_meta', 'payload': {'id': session}},
                {'type': 'response_item', 'timestamp': stamp,
                 'payload': {'type': 'message', 'role': role,
                             'content': [{'type': 'input_text', 'text': text}]}}]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return self.control.user_source(path, 'codex', ['host-1'], 'pause', 0)

    def test_managed_end_timer_and_narrow_timed_resume(self):
        # Rule: only an allowance pause that still waits on its timer resumes on `--timed`, from a bound session.
        command = [sys.executable, '-B', str(support.SCRIPTS / 'run_control.py')]
        support.run_card(self.card, phase='align', **{'dispatch-effort': 'medium', 'review-effort': 'high'})
        self.control.adopt(self.card, 'confirmed run')

        def run(*args, session='host-1'):
            env = support.without_host_sessions()
            env.pop('T3CODE_THREAD_ID', None)
            env['CODEX_SESSION_ID'] = session
            return subprocess.run([*command, *args], capture_output=True, text=True, timeout=30, env=env)

        def state():
            return self.control.state_files.state_fields(self.control.read(self.card)['card_text'])

        def request(name):
            revision = self.control.read(self.card)['revision']
            return '--expect', str(revision), '--request-id', name, '--reason', name

        def end(terminal, name, *extra):
            result = run('end', str(self.card), '--terminal', terminal, '--source', 'gate', *request(name), *extra)
            self.assertEqual(result.returncode, 0, result.stderr)

        def resume(name, *extra, session='host-1'):
            return run('resume', str(self.card), '--timed', *request(name), *extra, session=session)

        def refused(name, message, *extra, session='host-1'):
            before = self.card.read_bytes()
            result = resume(name, *extra, session=session)
            self.assertEqual((result.returncode, self.card.read_bytes()), (2, before), result.stderr)
            self.assertIn(message, result.stderr)

        refused('active', 'not paused-allowance')
        end('paused-allowance', 'no-timer')
        refused('empty', 'no `timer:`')
        end('paused-allowance', 'timed', '--timer', '2027-01-01T06:05Z job-1', '--resume', '`autopilot --take-over`')
        self.assertEqual((state()['timer'], state()['resume']), ('2027-01-01T06:05Z job-1', '`autopilot --take-over`'))
        refused('unbound', 'does not bind', session='another')
        refused('merge', '--timed', '--merge-base', 'main')
        result = resume('wake')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state()['terminal'], state()['timer'], state()['auto-merge']), ('', '', 'no'))
        self.assertEqual((state()['dispatch-effort'], state()['review-effort']), ('medium', 'high'))
        for terminal in ('waiting-on-user', 'blocked'):
            end(terminal, terminal, '--timer', '2027-01-01T06:05Z job-1')
            refused(f'{terminal}-wake', 'not paused-allowance')

    def test_a_timed_resume_refuses_every_other_ended_state_and_an_unreconciled_merge(self):
        values = dict(terminal='paused-allowance', timer='job-1', session='host-1')
        with mock.patch.dict(os.environ, {'CODEX_SESSION_ID': 'host-1'}):
            self.assertIsNone(self.control.timed_problem(values))
            for terminal in ('paused-by-user', 'waiting-on-user', 'blocked', 'delivered', 'delivered-local', 'merged', ''):
                self.assertIn('not paused-allowance', self.control.timed_problem(dict(values, terminal=terminal)) or '')
        self.control.adopt(self.card, 'confirmed run')
        self.control.transition(self.card, 'paused-allowance', {'kind': 'host', 'reference': 'gate'}, 'low', 1, 'p',
                                {'timer': 'job-1'})
        record = self.card.with_name('autopilot-control.json')
        state = json.loads(record.read_text())
        record.write_text(json.dumps(dict(state, merge_submission={'outcome': 'uncertain'})))
        with mock.patch.dict(os.environ, {'CODEX_SESSION_ID': 'host-1'}):
            with self.assertRaisesRegex(ValueError, 'not reconciled'):
                self.control.transition(self.card, '', {'kind': 'timed', 'reference': 'timed'}, 'wake', 2, 'w')

    def test_only_an_active_or_allowance_paused_run_pauses_for_allowance(self):
        # Rule: a run waiting on the user or blocked is never relabelled into one a resume timer reopens.
        self.control.adopt(self.card, 'confirmed run')
        host = {'kind': 'host', 'reference': 'gate'}

        def end(terminal, timer=None):
            state = self.control.read(self.card)
            return self.control.transition(self.card, terminal, host, 'gate', state['revision'],
                                           f'end-{state["revision"]}', {'timer': timer} if timer else None)

        end('paused-allowance', 'job-1')
        end('paused-allowance', 'job-2')
        self.assertIn('\ntimer: job-2\n', self.card.read_text())
        for terminal in ('waiting-on-user', 'blocked'):
            end(terminal)
            before = self.card.read_bytes()
            with self.assertRaisesRegex(ValueError, f'Run is {terminal}; only an active or allowance-paused run'):
                end('paused-allowance', 'job-3')
            self.assertEqual(self.card.read_bytes(), before)

    def test_level_options_on_a_typed_or_timed_resume_never_replace_the_typed_levels(self):
        # Rule: a typed take-over takes only the levels its command gave; a timer and an ending take none.
        self.card = support.run_card(self.root / 'levels' / 'autopilot.md', phase='align',
                                     **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.control.adopt(self.card, 'confirmed run')
        env = support.without_host_sessions()
        env.pop('T3CODE_THREAD_ID', None)

        def run(command, *args):
            revision = self.control.read(self.card)['revision']
            return subprocess.run([sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'), command,
                                   str(self.card), '--expect', str(revision), '--request-id', 'levels',
                                   '--reason', 'levels', *args], capture_output=True, text=True, timeout=30, env=env)

        native = str(self.typed('autopilot --take-over --effort high'))
        before = self.card.read_bytes()
        for command, args, message in (
                ('resume', ('--runtime', 'codex', '--native', native, '--effort', 'low'), "not the typed command's"),
                ('resume', ('--runtime', 'codex', '--native', native, '--review-effort', 'high'),
                 "not the typed command's"),
                ('resume', ('--timed', '--effort', 'high'), 'level options are only supported'),
                ('resume', ('--wake', 'queue', '--event-id', 'e', '--dispatch-effort', 'high'),
                 'level options are only supported'),
                ('end', ('--terminal', 'blocked', '--source', 'gate', '--review-effort', 'high'),
                 'level options are only supported')):
            with self.subTest(command=command, args=args):
                result = run(command, *args)
                self.assertEqual((result.returncode, self.card.read_bytes()), (2, before), result.stderr)
                self.assertIn(message, result.stderr)
        result = run('resume', '--runtime', 'codex', '--native', native, '--effort', 'high')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('\ndispatch-effort: high\nreview-effort: high\n', self.card.read_text())

    def test_a_wake_the_pi_timer_typed_neither_proves_nor_withdraws_a_take_over(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        row = lambda ident, parent, args: {
            'type': 'message', 'id': ident, 'parentId': parent, 'timestamp': stamp,
            'message': {'role': 'user',
                        'content': f'<skill name="autopilot" location="/p/SKILL.md">\nbody\n</skill>\n\n{args}'}}
        path = self.root / 'pi.jsonl'

        def proof(*commands):
            rows = [{'type': 'session', 'id': 'host-1'}]
            rows += [row(f'm{i}', f'm{i - 1}' if i else None, args) for i, args in enumerate(commands)]
            path.write_text(''.join(json.dumps(line) + '\n' for line in rows))
            return self.control.user_source(path, 'pi', ['host-1'], 'resume', 0)

        wake = '--take-over --timed [zloop_wake]'
        self.assertEqual(proof('--take-over --auto-merge', wake)['flags'], ['--take-over', '--auto-merge'])
        with self.assertRaisesRegex(ValueError, 'No recent explicit user command'):
            proof('--take-over [zloop_wake]')

    def test_double_space_timed_is_rejected_by_take_over_flags(self):
        flags = self.control.take_over_flags
        self.assertIsNone(flags('/zloop:autopilot --take-over  --timed'))
        self.assertIsNone(flags('/zloop:autopilot --take-over --effort high \t --timed'))
        self.assertIsNone(flags('/zloop:autopilot  --take-over  --timed --auto-merge'))
        self.assertEqual(flags('/zloop:autopilot --take-over  keep going'), ['--take-over'])

    def test_only_the_bound_users_explicit_command_can_pause(self):
        self.control.adopt(self.card, 'confirmed run')
        for text, role, session in [('Stopping now leaves gaps', 'user', 'host-1'),
                                    ('autopilot --pause', 'tool', 'host-1'),
                                    ('autopilot --pause', 'user', 'another-host')]:
            with self.subTest(text=text, role=role, session=session):
                with self.assertRaises(ValueError):
                    self.user(text, role, session)
        proof = self.user('autopilot --pause')
        paused = self.control.transition(self.card, 'paused-by-user', proof, 'user took control', 1, 'pause-1')
        self.assertEqual(paused['revision'], 2)
        with self.assertRaisesRegex(ValueError, 'paused-by-user'):
            self.control.require_active(self.card)

    def test_duplicate_requests_converge_but_stale_or_changed_requests_fail(self):
        self.control.adopt(self.card, 'confirmed run')
        proof = self.user('autopilot --pause')
        first = self.control.transition(self.card, 'paused-by-user', proof, 'pause', 1, 'p1')
        again = self.control.transition(self.card, 'paused-by-user', proof, 'pause', 1, 'p1')
        self.assertEqual(again, first)
        with self.assertRaisesRegex(ValueError, 'request'):
            self.control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'gate'}, 'blocked', 2, 'p1')
        with self.assertRaisesRegex(ValueError, 'revision'):
            self.control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'gate'}, 'blocked', 1, 'b1')

    def test_interrupted_transition_retry_publishes_the_view_once(self):
        for interrupted in ('autopilot-control.json', 'autopilot.md'):
            with self.subTest(interrupted=interrupted):
                card = support.run_card(self.root / f'crash-{interrupted}' / 'autopilot.md', phase='align')
                self.control.adopt(card, 'confirmed run')
                before = card.read_text()
                replace = os.replace

                def interrupt(source, destination):
                    if destination.name == interrupted:
                        raise OSError('interrupted replacement')
                    replace(source, destination)

                request = (card, 'blocked', {'kind': 'host', 'reference': 'gate'}, 'blocked', 1, 'b1')
                with mock.patch('os.replace', side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, 'interrupted replacement'):
                        self.control.transition(*request)
                self.assertEqual(card.read_text(), before)
                try:
                    result = self.control.transition(*request)
                except ValueError as error:
                    self.fail(f'Retrying the interrupted request should publish its view: {error}')
                self.assertEqual(result['revision'], 2)
                self.assertEqual([event['id'] for event in result['events']], ['adopt', 'b1'])
                self.assertIn('terminal: blocked\n', card.read_text())
                self.assertEqual(self.control.read(card), result)

    def test_manual_divergence_is_unknown_and_legacy_cards_are_not_adopted_implicitly(self):
        self.assertIsNone(self.control.read(self.card))
        self.control.adopt(self.card, 'confirmed run')
        self.card.write_text(self.card.read_text().replace('terminal:', 'terminal: paused-by-user'))
        with self.assertRaisesRegex(ValueError, 'diverged'):
            self.control.require_active(self.card)
        manual = self.card.read_text()
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.control.restore_view(self.card, 'wrong-hash', 'reviewed diff', 'r1')
        restored = self.control.restore_view(self.card, self.control.digest(manual), 'reviewed diff', 'r1')
        self.assertEqual(restored['events'][-1]['displaced_view'], manual)
        self.control.require_active(self.card)

    def test_end_cli_requires_proof_for_legacy_and_pr_delivery(self):
        command = [sys.executable, '-B', str(support.SCRIPTS / 'run_control.py')]
        for delivery, terminal, reason in (
                ('pr-only', 'delivered-local', 'PR-only delivery requires a pull request'),
                (None, 'delivered-local', 'local delivery verification failed, check --local-evidence'),
                ('pr-only', 'delivered', 'delivery verification failed')):
            with self.subTest(delivery=delivery, terminal=terminal):
                card = support.run_card(self.card.parent / f'{delivery}-{terminal}' / 'autopilot.md',
                                        phase='pr', **({'delivery': delivery} if delivery else {}))
                adopted = subprocess.run([*command, 'adopt', str(card), '--source', 'confirmed run'],
                                         capture_output=True, text=True)
                self.assertEqual(adopted.returncode, 0, adopted.stderr)
                record = card.with_name('autopilot-control.json')
                before = card.read_bytes(), record.read_bytes()
                end = subprocess.run([*command, 'end', str(card), '--terminal', terminal,
                                      '--source', 'delivery proof', '--reason', 'verified delivery',
                                      '--expect', '1', '--request-id', 'delivery'],
                                     capture_output=True, text=True)
                if reason:
                    self.assertEqual(end.returncode, 2)
                    self.assertIn(reason, end.stderr)
                    self.assertEqual((card.read_bytes(), record.read_bytes()), before)
                else:
                    self.assertEqual(end.returncode, 0, end.stderr)
                status = subprocess.run([*command, 'status', str(card)], capture_output=True, text=True)
                self.assertEqual(status.returncode, 0, status.stderr)
                view = json.loads(status.stdout)
                self.assertEqual((view['terminal'], view['revision'], view['last_event']['id']),
                                 ('', 1, 'adopt') if reason else (terminal, 2, 'delivery'))

    def test_status_reads_the_committed_transition_without_republishing_the_view(self):
        self.control.adopt(self.card, 'confirmed run')
        before = self.card.read_bytes()
        replace = os.replace

        def interrupt(source, destination):
            if destination == self.card:
                raise OSError('interrupted projection')
            replace(source, destination)

        with mock.patch('os.replace', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, 'interrupted projection'):
                self.control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'gate'}, 'blocked', 1, 'b1')
        record = self.card.with_name('autopilot-control.json')
        saved = record.read_bytes()
        for present in (True, False):
            with self.subTest(present=present):
                if not present:
                    self.card.unlink()
                result = subprocess.run([sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'),
                                         'status', str(self.card)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                status = json.loads(result.stdout)
                self.assertEqual((status['revision'], status['terminal'], status['last_event']['id']), (2, 'blocked', 'b1'))
                with self.assertRaisesRegex(ValueError, 'Run is blocked'):
                    self.control.require_active(self.card)
                self.assertEqual(record.read_bytes(), saved)
                if present:
                    self.assertEqual(self.card.read_bytes(), before)
                else:
                    self.assertFalse(self.card.exists())

    def test_restore_requires_a_review_of_the_current_bytes_and_discards_forged_authority(self):
        self.control.adopt(self.card, 'confirmed run')
        canonical = self.card.read_bytes()
        manual = (canonical.replace(b'phase: align', b'phase: pr')
                  .replace(b'terminal:\n', b'terminal: paused-by-user\n')
                  .replace(b'auto-merge: no', b'auto-merge: yes'))
        reviewed = hashlib.sha256(manual).hexdigest()
        current = manual.replace(b'\n', b'\r\n')
        self.card.write_bytes(current)
        request = (self.card, 'merged', {'kind': 'host', 'reference': 'gate'}, 'merge', 1, 'm1')
        with self.assertRaisesRegex(ValueError, 'diverged'):
            self.control.transition(*request)
        with self.assertRaisesRegex(ValueError, 'Manual view changed'):
            self.control.restore_view(self.card, reviewed, 'reviewed diff', 'r1')
        self.assertEqual(self.card.read_bytes(), current)
        restored = self.control.restore_view(self.card, hashlib.sha256(current).hexdigest(), 'fresh review', 'r1')
        self.assertEqual(restored['events'][-1]['displaced_view'].encode(), current)
        self.assertEqual(self.card.read_bytes(), canonical)
        with self.assertRaisesRegex(ValueError, 'new merge grant'):
            self.control.transition(*request[:4], 2, request[-1])

    def test_restore_cli_preserves_reviewed_malformed_utf8_bytes(self):
        self.control.adopt(self.card, 'confirmed run')
        canonical = self.card.read_bytes()
        manual = canonical + b'\r\nReviewed edit: \xff\x80\xe2\x82\r\n'
        self.card.write_bytes(manual)
        reviewed = hashlib.sha256(manual).hexdigest()
        record = self.card.with_name('autopilot-control.json')
        command = [sys.executable, '-B', str(support.SCRIPTS / 'run_control.py')]
        restore = command + ['restore-view', str(self.card), '--source', 'reviewed bytes',
                             '--request-id', 'restore-1', '--expect-view', reviewed]

        result = subprocess.run(restore, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        event = json.loads(record.read_bytes())['events'][-1]
        self.assertEqual(event['view_hash'], reviewed)
        self.assertEqual(event['displaced_view'].encode('utf-8', errors='surrogateescape'), manual)
        self.assertEqual(self.card.read_bytes(), canonical)

        changed = manual.replace(b'\xff', b'\xfe')
        self.card.write_bytes(changed)
        saved = record.read_bytes()
        result = subprocess.run(command + ['status', str(self.card)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('diverged', result.stderr)
        result = subprocess.run(restore, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('Manual view changed', result.stderr)
        self.assertEqual(self.card.read_bytes(), changed)
        self.assertEqual(record.read_bytes(), saved)

    def handoff(self, action, card=None):
        command = [sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'), action, str(card or self.card)]
        return subprocess.run(command, capture_output=True, text=True)

    def test_managed_refine_requires_matching_empty_tracker(self):
        board = 'https://tracker.example/run'
        support.run_card(self.card, phase='align',board=board)
        support.research_fixture(self.root, [])
        self.control.adopt(self.card,'confirmed')
        state = self.control.read(self.card)
        target = self.control.fields(state['card_text'],dict(phase='refine'))
        with mock.patch.dict(os.environ,ZLOOP_NATIVE_BOARD='{}'):
            with self.assertRaisesRegex(ValueError,'Refresh'):
                self.control.phase(self.card,target,state['revision'])
            os.environ['ZLOOP_NATIVE_BOARD'] = json.dumps(dict(board=board,tickets={}))
            result = self.control.phase(self.card,target,state['revision'])
            self.assertEqual(result['card_text'],target)

    def test_missing_projection_keeps_managed_phase_and_tracker(self):
        from unittest.mock import patch
        board = 'https://tracker.example/run'
        support.run_card(self.card, phase='dispatch',board=board)
        self.control.adopt(self.card,'confirmed')
        self.card.unlink()
        with self.assertRaisesRegex(ValueError,'alignment'):
            self.control.pack_handoff(self.card)
        with patch.dict(os.environ,ZLOOP_NATIVE_BOARD=json.dumps(dict(board=board,tickets={'X-1':[]}))):
            self.assertEqual(self.control.native_dependencies(self.root),{'X-1':[]})
        (self.root/'alignment.md').write_text('restored')
        self.control.pack_handoff(self.card)
        (self.root/'alignment.md').unlink()
        self.assertFalse(self.control.verify_handoff(self.card)['ok'])

    def test_handoff_rejects_changed_bytes_or_revision(self):
        # Rule: a pack records the workstream's card, ledger, reports and tickets by exact-byte SHA-256 under the
        # revision; verification exits 1 for any changed byte (a CRLF change included), missing or extra file or
        # stale revision, and exits 2 for a path outside the workstream.
        from jsonschema import Draft202012Validator
        schema = Draft202012Validator(json.loads((support.ROOT / 'schemas/handoff.schema.json').read_text()))
        state = {'ledger.md': b'# Ledger\r\nU1 keep\r\n', 'reports/01.md': b'base: abc\n',
                 'reports/evidence/01/note.md': b'\xff\xfe raw\n', 'issues/01-x.md': b'---\nticket: x/01\n---\n'}
        manifest = self.root / 'handoff.json'

        def reset(managed):
            for name, data in state.items():
                (self.root / name).parent.mkdir(parents=True, exist_ok=True)
                (self.root / name).write_bytes(data)
            (self.root / 'reports/02.md').unlink(missing_ok=True)
            manifest.unlink(missing_ok=True)
            if managed:
                self.control.adopt(self.card, 'confirmed run')
            return {**state, 'autopilot.md': self.card.read_bytes()}

        for managed, revision in ((False, None), (True, 'control:1')):
            with self.subTest(managed=managed):
                original = reset(managed)
                revision = revision or 'card:' + hashlib.sha256(original['autopilot.md']).hexdigest()
                packed = self.handoff('pack')
                self.assertEqual(packed.returncode, 0, packed.stderr)
                recorded = json.loads(manifest.read_bytes())
                schema.validate(recorded)
                self.assertEqual(recorded['revision'], revision)
                self.assertEqual({entry['path']: entry['sha256'] for entry in recorded['files']},
                                 {name: hashlib.sha256(data).hexdigest() for name, data in original.items()})
                self.assertEqual({name: (self.root / name).read_bytes() for name in original}, original)
                good = self.handoff('verify')
                self.assertEqual(good.returncode, 0, good.stderr)
                self.assertEqual(json.loads(good.stdout), dict(ok=True, stale=False, changed=[], missing=[], extra=[]))

                def verdict(**expected):
                    result = self.handoff('verify')
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout),
                                     dict(ok=False, stale=False, changed=[], missing=[], extra=[]) | expected)

                (self.root / 'reports/01.md').write_bytes(b'base: abd\n')
                verdict(changed=['reports/01.md'])
                (self.root / 'reports/01.md').write_bytes(original['reports/01.md'])
                (self.root / 'ledger.md').write_bytes(original['ledger.md'].replace(b'\r\n', b'\n'))
                verdict(changed=['ledger.md'])
                (self.root / 'ledger.md').write_bytes(original['ledger.md'])
                (self.root / 'issues/01-x.md').unlink()
                verdict(missing=['issues/01-x.md'])
                (self.root / 'issues/01-x.md').write_bytes(original['issues/01-x.md'])
                (self.root / 'reports/02.md').write_bytes(b'new\n')
                verdict(extra=['reports/02.md'])
                (self.root / 'reports/02.md').unlink()
                recorded['revision'] = 'control:9' if managed else 'card:' + '0' * 64
                manifest.write_text(json.dumps(recorded))
                verdict(stale=True)

                (self.root / 'reports/link.md').symlink_to(self.root / 'ledger.md')
                self.assertEqual(self.handoff('pack').returncode, 2)
                self.assertEqual(self.handoff('verify').returncode, 2)
                (self.root / 'reports/link.md').unlink()
                recorded['files'][0]['path'] = '../outside.md'
                manifest.write_text(json.dumps(recorded))
                self.assertEqual(self.handoff('verify').returncode, 2)

    def test_handoff_verdicts_a_deleted_card_and_refuses_invalid_manifests(self):
        # Rule: a deleted legacy card is a verdict (missing, and the revision no longer matches), not a crash; a
        # manifest the handoff schema refuses (schema true, an extra key) is invalid and exits 2.
        manifest = self.root / 'handoff.json'
        (self.root / 'ledger.md').write_text('# Ledger\n')
        self.assertEqual(self.handoff('pack').returncode, 0)
        recorded = json.loads(manifest.read_bytes())
        card = self.card.read_bytes()
        self.card.unlink()
        result = self.handoff('verify')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         dict(ok=False, stale=True, changed=[], missing=['autopilot.md'], extra=[]))
        self.card.write_bytes(card)
        self.assertEqual(self.handoff('verify').returncode, 0)
        for name, broken in (('schema true', dict(recorded, schema=True)), ('schema 1.0', dict(recorded, schema=1.0)),
                             ('extra key', dict(recorded, note='x')),
                             ('extra file key', dict(recorded, files=[dict(recorded['files'][0], size=1)]))):
            with self.subTest(manifest=name):
                manifest.write_text(json.dumps(broken))
                result = self.handoff('verify')
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('Invalid handoff manifest', result.stderr)

    def test_handoff_covers_durable_report_state_of_any_extension(self):
        # Rule: every durable file under reports/ is handed off whatever its extension (machine state, nested receipts,
        # worker database and its WAL); only lock, shared-memory and atomic-write staging files are left out.
        from jsonschema import Draft202012Validator
        schema = Draft202012Validator(json.loads((support.ROOT / 'schemas/handoff.schema.json').read_text()))
        durable = {'reports/orchestrator.json': json.dumps({'pane': 'p1', 'sessions': ['host-1']}).encode(),
                   'reports/blockers.json': json.dumps({'blockers': []}).encode(),
                   'reports/evidence/04/1/abc/receipt.json': b'{"exit": 0}\n',
                   'reports/deps.lock/data.json': b'{"durable": true}\n',
                   'reports/deps.lock/cache-shm/.staged.tmp/data.json': b'{"nested": true}\n',
                   'reports/workers.sqlite': b'SQLite format 3\x00 rows', 'reports/workers.sqlite-wal': b'\x37\x7f wal'}
        transient = {'reports/orchestrator.json.lock': b'', 'reports/workers.sqlite-shm': b'shm',
                     'reports/.orchestrator.json.k3j.tmp': b'half'}
        for name, data in (durable | transient).items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(data)
        self.assertEqual(self.handoff('pack').returncode, 0)
        recorded = json.loads((self.root / 'handoff.json').read_bytes())
        schema.validate(recorded)
        for path in (*transient, 'reports/deps.lock/../data.json', 'reports/deps.lock/./data.json'):
            self.assertFalse(schema.is_valid(dict(recorded, files=[{'path': path, 'sha256': '0' * 64}])), path)
        self.assertEqual({entry['path']: entry['sha256'] for entry in recorded['files']},
                         {name: hashlib.sha256(data).hexdigest() for name, data in durable.items()}
                         | {'autopilot.md': hashlib.sha256(self.card.read_bytes()).hexdigest()})
        for name in transient:
            (self.root / name).write_bytes(b'changed while idle')
        self.assertEqual(self.handoff('verify').returncode, 0)

        def verdict(**expected):
            result = self.handoff('verify')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout),
                             dict(ok=False, stale=False, changed=[], missing=[], extra=[]) | expected)

        for name in ('reports/orchestrator.json', 'reports/evidence/04/1/abc/receipt.json', 'reports/workers.sqlite-wal'):
            (self.root / name).write_bytes(durable[name] + b' ')
            verdict(changed=[name])
            (self.root / name).write_bytes(durable[name])
        (self.root / 'reports/blockers.json').unlink()
        verdict(missing=['reports/blockers.json'])
        (self.root / 'reports/blockers.json').write_bytes(durable['reports/blockers.json'])
        (self.root / 'reports/factory.json').write_bytes(b'{}')
        verdict(extra=['reports/factory.json'])

    def test_handoff_refuses_empty_and_dangling_directory_links(self):
        self.assertEqual(self.handoff('pack').returncode, 0)  # Both optional roots are absent.
        empty = self.root / 'empty-target'
        empty.mkdir()
        manifest = self.root / 'handoff.json'
        before = manifest.read_bytes()
        for name in ('reports', 'issues'):
            path = self.root / name
            for target in (empty, self.root / 'missing-target'):
                with self.subTest(root=name, target=target.name):
                    path.symlink_to(target, target_is_directory=True)
                    try:
                        for action in ('pack', 'verify'):
                            result = self.handoff(action)
                            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                            self.assertIn(f'Handoff refuses a symlink: {name}', result.stderr)
                        self.assertEqual(manifest.read_bytes(), before)
                    finally:
                        path.unlink()
        self.assertEqual(self.handoff('verify').returncode, 0)

    def test_handoff_refuses_unreadable_directories_and_preserves_the_manifest(self):
        if os.geteuid() == 0:
            self.skipTest('root can read directories regardless of their mode')
        for name in ('issues/01.md', 'reports/root.json', 'reports/archive/state.json'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('initial state')
        self.assertEqual(self.handoff('pack').returncode, 0)
        manifest = self.root / 'handoff.json'
        before = manifest.read_bytes()
        for name in ('reports/archive', 'reports', 'issues'):
            for action in ('pack', 'verify'):
                with self.subTest(directory=name, action=action):
                    path = self.root / name
                    path.chmod(0)
                    try:
                        result = self.handoff(action)
                        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                        self.assertIn(str(path), result.stderr)
                        self.assertEqual(manifest.read_bytes(), before)
                    finally:
                        path.chmod(0o755)
                manifest.write_bytes(before)
        self.assertEqual(self.handoff('verify').returncode, 0)

    def test_interrupted_reconciliation_archives_manual_edit_only_once(self):
        self.control.adopt(self.card, 'confirmed run')
        canonical = self.card.read_bytes()
        manual = canonical + b'\nUnrelated edit: \xff\x80\n'
        self.card.write_bytes(manual)
        record = self.card.with_name('autopilot-control.json')
        replace = os.replace

        for step in ('publish view', 'clear pending'):
            with self.subTest(step=step):
                self.card.write_bytes(manual)
                request = (self.card, hashlib.sha256(manual).hexdigest(), 'reviewed diff', step)
                events_before = len(json.loads(record.read_bytes())['events'])

                def interrupt(source, destination):
                    if (step == 'publish view' and destination == self.card
                            or step == 'clear pending' and destination == record and self.card.read_bytes() == canonical):
                        raise OSError('interrupted reconciliation')
                    replace(source, destination)

                with mock.patch('os.replace', side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, 'interrupted reconciliation'):
                        self.control.restore_view(*request)
                self.assertEqual(self.card.read_bytes(), manual if step == 'publish view' else canonical)
                try:
                    result = self.control.read(self.card)
                except ValueError as error:
                    self.fail(f'Reading the interrupted reconciliation should accept the reviewed predecessor: {error}')
                self.assertEqual(len(result['events']), events_before + 1)
                displaced = result['events'][-1]['displaced_view']
                self.assertEqual(displaced.encode('utf-8', errors='surrogateescape'), manual)
                self.assertEqual(result['revision'], events_before + 1)
                recovered = self.control.restore_view(*request)
                self.assertEqual(recovered['events'], result['events'])
                self.assertEqual(self.card.read_bytes(), canonical)
                self.card.write_bytes(manual)
                with self.assertRaisesRegex(ValueError, 'Manual view changed'):
                    self.control.restore_view(*request)

    def test_an_old_restore_request_does_not_overwrite_a_newer_reviewed_view(self):
        self.control.adopt(self.card, 'confirmed run')
        canonical = self.card.read_bytes()
        first = canonical + b'\nEarlier manual view.\n'
        self.card.write_bytes(first)
        old_request = (self.card, hashlib.sha256(first).hexdigest(), 'first review', 'r1')
        self.control.restore_view(*old_request)
        second = canonical + b'\nLater manual view.\n'
        self.card.write_bytes(second)
        new_request = (self.card, hashlib.sha256(second).hexdigest(), 'second review', 'r2')
        replace = os.replace

        def interrupt(source, destination):
            if destination == self.card:
                raise OSError('interrupted later reconciliation')
            replace(source, destination)

        with mock.patch('os.replace', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, 'interrupted later reconciliation'):
                self.control.restore_view(*new_request)
        with self.assertRaisesRegex(ValueError, 'Manual view changed'):
            self.control.restore_view(*old_request)
        self.assertEqual(self.card.read_bytes(), second)
        self.control.restore_view(*new_request)
        self.assertEqual(self.card.read_bytes(), canonical)

    def test_host_assertions_cannot_be_labeled_user_pause(self):
        self.control.adopt(self.card, 'confirmed run')
        with self.assertRaisesRegex(ValueError, 'user command'):
            self.control.transition(self.card, 'paused-by-user', {'kind': 'host', 'reference': 'hook diagnostic'},
                                    'pause', 1, 'p1')
        self.control.require_active(self.card)

    def resume(self, native, revision, request='resume', runtime='codex'):
        source = {'kind': 'user', 'command': 'resume', 'native': str(native), 'runtime': runtime}
        with mock.patch.dict(os.environ, support.without_host_sessions(), clear=True):
            return self.control.transition(self.card, '', source, 'requested take-over', revision, request)

    def test_a_takeover_older_than_the_user_pause_cannot_resume_it(self):
        self.control.adopt(self.card, 'confirmed run')
        native = self.typed('autopilot --take-over', 'autopilot --pause')
        pause = self.control.user_source(native, 'codex', ['host-1'], 'pause', 0)
        self.control.transition(self.card, 'paused-by-user', pause, 'actual pause', 1, 'pause')
        with self.assertRaisesRegex(ValueError, 'No recent explicit user command --take-over'):
            self.resume(native, 2)
        with self.assertRaisesRegex(ValueError, 'paused-by-user'):
            self.control.require_active(self.card)
        resumed = self.resume(self.typed('autopilot --take-over', 'autopilot --pause', 'autopilot --take-over'), 2)
        self.assertEqual(resumed['events'][-1]['source']['origin'], 'unverified')
        self.control.require_active(self.card)

    def test_managed_resume_applies_validated_effort_flags(self):
        # Rule: the level flags the user typed with a take-over set the card's levels, a split flag winning over
        # `--effort` for its own step; a word outside the five levels takes nothing over.
        self.card = support.run_card(self.root / 'effort' / 'autopilot.md', phase='align',
                                     **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.control.adopt(self.card, 'confirmed run')
        before = self.card.read_text()
        for flags in ('--effort ultra', '--auto-merge --review-effort hihg'):
            refused = None
            try:
                self.resume(self.typed(f'autopilot --take-over {flags}'), 1)
            except ValueError as error:
                refused = str(error)
            self.assertIn('No recent explicit user command --take-over', str(refused), flags)
        self.assertEqual(self.card.read_text(), before)
        host = {'kind': 'host', 'reference': 'report'}
        revision = 1
        for flags, dispatch, review in (('--effort high --dispatch-effort low', 'low', 'high'),
                                        ('--review-effort max --effort xhigh', 'xhigh', 'max'),
                                        ('--dispatch-effort medium', 'medium', 'max'),
                                        ('', 'medium', 'max')):
            resumed = self.resume(self.typed(f'autopilot --take-over {flags}'.strip()), revision, f'resume-{revision}')
            text = self.card.read_text()
            self.assertIn(f'\ndispatch-effort: {dispatch}\n', text, flags)
            self.assertIn(f'\nreview-effort: {review}\n', text, flags)
            self.control.transition(self.card, 'blocked', host, 'next round', resumed['revision'], f'block-{revision}')
            revision = resumed['revision'] + 1

    def test_an_empty_native_record_waits_on_the_user_instead_of_failing(self):
        # Rule: a native record that cannot be read is no take-over; the run waits on the user's typed command.
        self.control.adopt(self.card, 'confirmed run')
        empty = self.root / 'empty.jsonl'
        empty.write_text('')
        with self.assertRaisesRegex(self.control.human_intent.WaitingOnUser, 'the native record is unreadable'):
            self.resume(empty, 1, runtime='pi')
        self.assertEqual(self.control.read(self.card)['revision'], 1)

    def test_a_timestamp_too_large_for_a_float_waits_on_the_user_instead_of_failing(self):
        # Rule: a native record whose time cannot be read is no take-over; the run waits on the user's typed command.
        self.control.adopt(self.card, 'confirmed run')
        native = self.typed('autopilot --take-over', runtime='pi')
        rows = [json.loads(line) for line in native.read_text().splitlines()]
        rows[-1]['timestamp'] = 10 ** 400
        native.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        with self.assertRaisesRegex(self.control.human_intent.WaitingOnUser, 'the native record is unreadable'):
            self.resume(native, 1, runtime='pi')
        self.assertEqual(self.control.read(self.card)['revision'], 1)

    def test_pause_from_an_unreadable_native_record_fails_closed_without_a_traceback(self):
        # Rule: a pause the native record cannot prove changes nothing and exits with the record's reason.
        self.control.adopt(self.card, 'confirmed run')
        huge = self.typed('autopilot --pause', runtime='pi')
        rows = [json.loads(line) for line in huge.read_text().splitlines()]
        rows[-1]['timestamp'] = 10 ** 400
        huge.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        empty = self.root / 'empty.jsonl'
        empty.write_text('')
        dangling = self.root / 'dangling.jsonl'
        dangling.write_text(huge.read_text().replace('"parentId": null', '"parentId": "missing"'))
        for name, native in (('empty', empty), ('huge timestamp', huge), ('dangling parent', dangling)):
            with self.subTest(record=name):
                result = subprocess.run([sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'), 'pause',
                                         str(self.card), '--native', str(native), '--runtime', 'pi',
                                         '--expect', '1', '--request-id', 'pause', '--reason', 'user took control'],
                                        capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stderr), (2, 'the native record is unreadable\n'))
                self.assertEqual(self.control.read(self.card)['revision'], 1)

    def test_pause_after_a_user_decision_fails_closed_on_an_unreadable_older_row(self):
        # Rule: a pause the record cannot prove after the run's last user decision changes nothing and exits with the
        # record's reason, even when an older pause the run already passed is readable.
        broken = {'huge timestamp': {'timestamp': 10 ** 400}, 'null message': {'message': None},
                  'non-iterable content': {'message': {'role': 'user', 'content': 5}}}
        for name, fields in broken.items():
            with self.subTest(row=name):
                self.card = support.run_card(self.root / name / 'autopilot.md', phase='align',
                                             **{'intent-thread': 'host-1'})
                self.control.adopt(self.card, 'confirmed run')
                time.sleep(0.05)
                stamp = lambda at: datetime.datetime.fromtimestamp(at, datetime.timezone.utc).isoformat()
                message = lambda text: {'role': 'user', 'content': [{'type': 'text', 'text': text}]}
                rows = [{'type': 'session', 'id': 'host-1'},
                        dict({'type': 'message', 'id': 'u0', 'parentId': None, 'timestamp': stamp(time.time() - 60),
                              'message': message('hello')}, **fields),
                        {'type': 'message', 'id': 'u1', 'parentId': 'u0', 'timestamp': stamp(time.time() - 0.02),
                         'message': message('autopilot --pause')},
                        {'type': 'message', 'id': 'u2', 'parentId': 'u1', 'timestamp': stamp(time.time()),
                         'message': message('autopilot --take-over')}]
                native = self.root / name / 'native.jsonl'
                native.write_text(''.join(json.dumps(row) + '\n' for row in rows))
                self.assertEqual(self.resume(native, 1, runtime='pi')['revision'], 2)
                result = subprocess.run([sys.executable, '-B', str(support.SCRIPTS / 'run_control.py'), 'pause',
                                         str(self.card), '--native', str(native), '--runtime', 'pi',
                                         '--expect', '2', '--request-id', 'pause', '--reason', 'user took control'],
                                        capture_output=True, text=True)
                self.assertEqual((result.returncode, result.stderr), (2, 'the native record is unreadable\n'))
                self.assertEqual(self.control.read(self.card)['revision'], 2)
                self.control.require_active(self.card)

    def test_a_typed_take_over_changes_one_run_once(self):
        self.control.adopt(self.card, 'confirmed run')
        host = {'kind': 'host', 'reference': 'report'}
        before = self.typed('autopilot --take-over')
        self.control.transition(self.card, 'blocked', host, 'no option fits', 1, 'block')
        with self.assertRaisesRegex(ValueError, 'No recent explicit user command --take-over'):
            self.resume(before, 2)
        native = self.typed('autopilot --take-over')
        self.assertEqual(self.resume(native, 2)['revision'], 3)
        self.assertEqual(self.resume(native, 2)['revision'], 3)  # The same request converges.
        self.control.transition(self.card, 'blocked', host, 'no option fits again', 3, 'block-2')
        with self.assertRaisesRegex(ValueError, 'No recent explicit user command --take-over'):
            self.resume(native, 4, 'resume-2')
        self.assertEqual(self.control.read(self.card)['revision'], 4)

    def test_a_typed_command_is_spent_across_the_runs_of_a_repository(self):
        cards = [support.run_card(self.root / 'repo/.scratch' / slug / 'autopilot.md', terminal='waiting-on-user',
                                  evidence='PR open') for slug in ('first', 'second')]
        for card in cards:
            self.control.adopt(card, 'confirmed run')
        time.sleep(0.01)
        native = self.typed('autopilot --take-over')
        self.card = cards[0]
        self.resume(native, 1)
        self.card = cards[1]
        with self.assertRaisesRegex(ValueError, 'already changed a run'):
            self.resume(native, 1)

    def test_a_run_that_has_not_ended_is_not_taken_over_by_its_starting_command(self):
        self.control.adopt(self.card, 'confirmed run')
        with self.assertRaisesRegex(ValueError, 'does not take this run over'):
            self.resume(self.typed('/zloop:autopilot fix the login bug --auto-merge'), 1)
        with self.assertRaisesRegex(ValueError, 'typed autopilot command'):
            self.control.transition(self.card, '', {'kind': 'host', 'reference': 'report'}, 'resume', 1, 'host')
        typed = {'kind': 'user', 'command': 'resume', 'native': str(self.typed('autopilot --take-over')), 'runtime': 'codex'}
        with self.assertRaisesRegex(ValueError, 'retains the bound session, phase'):
            self.control.transition(self.card, '', typed, 'resume', 1, 'phase', updates={'phase': 'pr'})
        self.assertEqual(self.resume(typed['native'], 1)['revision'], 2)
        self.assertNotRegex(self.card.read_text(), r'(?m)^history:.*\d')

    def test_a_host_decision_cannot_replace_an_explicit_user_pause(self):
        self.control.adopt(self.card, 'confirmed recovery grant', allow_resume=True)
        proof = self.user('autopilot --pause')
        self.control.transition(self.card, 'blocked', {'kind': 'host', 'reference': 'diagnostic'},
                                'host decision before pause was processed', 1, 'block')
        paused = self.control.transition(self.card, 'paused-by-user', proof, 'pause', 2, 'pause')
        for terminal in self.control.TERMINAL_STATES:
            if terminal == 'paused-by-user':
                continue
            with self.subTest(terminal=terminal):
                with self.assertRaisesRegex(ValueError, 'paused-by-user'):
                    self.control.transition(self.card, terminal, {'kind': 'host', 'reference': 'diagnostic'},
                                            'host decision', 3, 'host-' + terminal)
        self.assertEqual(self.control.read(self.card), paused)

    def test_delivered_state_cannot_invent_a_merge_grant(self):
        self.control.adopt(self.card, 'confirmed run')
        with self.assertRaisesRegex(ValueError, 'merge grant'):
            self.control.transition(self.card, 'merged', {'kind': 'host', 'reference': 'report'},
                                    'delivered', 1, 'merge')

    def test_phase_keeps_user_control_and_a_paused_run_cannot_advance(self):
        support.research_fixture(self.root, [])
        state = self.control.adopt(self.card, 'confirmed run')
        text = self.card.read_text().replace('phase: align', 'phase: refine')
        self.control.phase(self.card, text, state['revision'])
        self.assertEqual(self.control.read(self.card)['revision'], 2)
        proof = self.user('autopilot --pause')
        self.control.transition(self.card, 'paused-by-user', proof, 'pause', 2, 'pause')
        with self.assertRaisesRegex(ValueError, 'paused-by-user'):
            self.control.phase(self.card, text, 3)

    def test_retrying_phase_command_republishes_without_recording_the_phase_twice(self):
        support.research_fixture(self.root, [])
        self.control.adopt(self.card, 'confirmed run')
        replace = os.replace

        def interrupt(source, destination):
            if destination == self.card:
                raise OSError('interrupted phase publication')
            replace(source, destination)

        text = self.card.read_text().replace('phase: align', 'phase: refine')
        with mock.patch('os.replace', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, 'interrupted phase publication'):
                self.control.phase(self.card, text, 1)
        self.card.unlink()
        result = subprocess.run([sys.executable, '-B', str(support.SCRIPTS / 'autopilot_card.py'),
                                 'phase', str(self.card), 'refine'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.control.read(self.card)
        self.assertEqual(state['revision'], 2)
        self.assertEqual([event.get('phase') for event in state['events']], [None, 'refine'])
        self.assertIn('phase: refine\n', self.card.read_text())

    def typed(self, *commands, runtime='codex'):
        """A native record holding these user messages in order, oldest first."""
        path = self.root / f'typed-{runtime}.jsonl'
        start = time.time() - (len(commands) - 1)
        stamp = lambda index: datetime.datetime.fromtimestamp(start + index, datetime.timezone.utc).isoformat()
        if runtime == 'pi':
            rows = [{'type': 'session', 'id': 'host-1'}]
            rows += [{'type': 'message', 'id': f'u{index}', 'parentId': f'u{index - 1}' if index else None,
                      'timestamp': stamp(index), 'message': {'role': 'user', 'content': [{'type': 'text', 'text': text}]}}
                     for index, text in enumerate(commands)]
        else:
            rows = [{'type': 'session_meta', 'payload': {'id': 'host-1'}}]
            rows += [{'type': 'response_item', 'timestamp': stamp(index),
                      'payload': {'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}}
                     for index, text in enumerate(commands)]
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return path

    def test_the_latest_typed_autopilot_command_decides_a_take_over(self):
        def flags(*commands, runtime='codex'):
            return self.control.user_source(self.typed(*commands, runtime=runtime), runtime, ['host-1'], 'resume', 0)['flags']

        self.assertEqual(flags('$zloop:autopilot --take-over --auto-merge'), ['--take-over', '--auto-merge'])
        self.assertEqual(flags('autopilot --take-over --effort high --auto-merge'),
                         ['--take-over', '--effort', 'high', '--auto-merge'])
        # Words the user adds after a take-over's flags are instructions, not flags.
        self.assertEqual(flags('$zloop:autopilot --take-over --auto-merge - Ensure the PR has an adversarial review'),
                         ['--take-over', '--auto-merge'])
        self.assertEqual(flags('/zloop:autopilot --take-over and mind the --auto-merge note'), ['--take-over'])
        # The command that started the run carries the flag too, before or after its goal.
        self.assertEqual(flags('/zloop:autopilot fix the login bug\nand its test --auto-merge'), ['--auto-merge'])
        self.assertEqual(flags('/zloop:autopilot --auto-merge --effort high fix the login bug'), ['--auto-merge'])
        self.assertEqual(flags('/zloop:autopilot fix the login bug --auto-merge --review-effort low'), ['--auto-merge'])
        # A goal's own words are never flags: a start command takes no run over.
        self.assertEqual(flags('$zloop:autopilot explain this example:\n  autopilot --take-over --auto-merge'),
                         ['--auto-merge'])
        self.assertEqual(flags('$zloop:autopilot --take-over --auto-merge', 'why did that not merge?'),
                         ['--take-over', '--auto-merge'])
        # A later command without the flag withdraws an earlier one with it.
        self.assertEqual(flags('$zloop:autopilot --take-over --auto-merge', '$zloop:autopilot --take-over'),
                         ['--take-over'])
        for commands in [('$zloop:autopilot --take-over --auto-merge', '$zloop:autopilot --pause'),
                         ('$zloop:autopilot --take-over --auto-merge', '$zloop:autopilot --take-over --timed'),
                         ('$zloop:autopilot --take-over --auto-merge', '/zloop:autopilot fix the login bug'),
                         ('autopilot fix the login bug --auto-merge',),
                         ('/zloop:autopilot fix the login bug --auto-merge-later',),
                         ('$zloop:autopilot --take-over --auto-merge-later',),
                         ('$zloop:autopilot explain what --take-over and --auto-merge do in a goal',),
                         ('autopilot --take-over is what I typed, with --auto-merge',),
                         ('please run $zloop:autopilot --take-over --auto-merge',)]:
            with self.subTest(commands=commands):
                with self.assertRaisesRegex(ValueError, 'No recent explicit user command'):
                    flags(*commands)

    def test_a_typed_command_keeps_its_identity_however_many_rows_the_record_shows(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        row = lambda role, text: {'type': 'response_item', 'timestamp': stamp,
                                  'payload': {'role': role, 'content': [{'type': 'input_text', 'text': text}]}}
        keys = set()
        for name, earlier in (('whole', [row('assistant', 'earlier')] * 3), ('tail', [])):
            path = self.root / name
            rows = [{'type': 'session_meta', 'payload': {'id': 'host-1'}}, *earlier, row('user', 'autopilot --take-over')]
            path.write_text(''.join(json.dumps(line) + '\n' for line in rows))
            keys.add(self.control.user_source(path, 'codex', ['host-1'], 'resume', 0)['key'])
        self.assertEqual(len(keys), 1)

    def test_a_sub_agents_record_and_text_the_host_inserted_are_not_the_users_command(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        typed = {'type': 'response_item', 'timestamp': stamp,
                 'payload': {'role': 'user', 'content': [{'type': 'input_text', 'text': 'autopilot --take-over'}]}}
        spawned = self.root / 'spawned.jsonl'
        for source, accepted in (('vscode', True), ({'subagent': {'thread_spawn': {'parent_thread_id': 'p'}}}, False)):
            with self.subTest(source=source):
                meta = {'type': 'session_meta', 'payload': {'id': 'host-1', 'source': source}}
                spawned.write_text(json.dumps(meta) + '\n' + json.dumps(typed) + '\n')
                if accepted:
                    self.control.user_source(spawned, 'codex', ['host-1'], 'resume', 0)
                else:
                    with self.assertRaisesRegex(ValueError, 'sub-agent'):
                        self.control.user_source(spawned, 'codex', ['host-1'], 'resume', 0)
        inserted = {'type': 'text', 'text': 'autopilot --take-over', 'synthetic': True}
        exported = self.root / 'exported.json'
        for parts, accepted in (([inserted], False),
                                ([{'type': 'text', 'text': 'autopilot --take-over'},
                                  dict(inserted, text='Attached file: notes.md')], True)):
            with self.subTest(parts=parts):
                exported.write_text(json.dumps({'info': {'id': 'host-1'}, 'messages': [
                    {'info': {'role': 'user'}, 'timestamp': stamp, 'parts': parts}]}))
                if accepted:
                    self.control.user_source(exported, 'opencode', ['host-1'], 'resume', 0)
                else:
                    with self.assertRaisesRegex(ValueError, 'No recent explicit user command'):
                        self.control.user_source(exported, 'opencode', ['host-1'], 'resume', 0)

    def test_opencode_records_a_typed_command_after_the_skill_mention(self):
        exported = self.root / 'exported.json'
        def source(text, action):
            exported.write_text(json.dumps({'info': {'id': 'host-1'}, 'messages': [
                {'id': 'msg-1', 'type': 'user', 'time': {'created': time.time() * 1000}, 'text': text, 'files': [],
                 'agents': [], 'skills': [{'id': 'autopilot', 'name': 'autopilot', 'text': '# autopilot'}]}]}))
            return self.control.user_source(exported, 'opencode', ['host-1'], action, 0)

        self.assertEqual(source('@autopilot  --take-over --auto-merge', 'resume')['flags'], ['--take-over', '--auto-merge'])
        self.assertEqual(source('@autopilot  add a --version flag to the greet CLI --auto-merge', 'resume')['flags'],
                         ['--auto-merge'])
        self.assertEqual(source('@autopilot --pause', 'pause')['command'], 'pause')
        for text in ('@dispatch --take-over', '@autopilot  add a --version flag to the greet CLI --assume'):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError, 'No recent explicit user command'):
                    source(text, 'resume')

    def test_pi_records_a_typed_skill_command_as_its_expanded_block(self):
        block = ('<skill name="autopilot" location="/plugin/skills/zloop/autopilot/SKILL.md">\n'
                 'References are relative to /plugin/skills/zloop/autopilot.\n\n# autopilot\n</skill>\n\n{}')
        def source(text, action):
            return self.control.user_source(self.typed(text, runtime='pi'), 'pi', ['host-1'], action, 0)

        self.assertEqual(source(block.format('--take-over --auto-merge'), 'resume')['flags'],
                         ['--take-over', '--auto-merge'])
        self.assertEqual(source(block.format('fix the login bug --auto-merge'), 'resume')['flags'], ['--auto-merge'])
        self.assertEqual(source(block.format('--pause'), 'pause')['command'], 'pause')
        for text, action in [(block.format('--take-over').replace('name="autopilot"', 'name="dispatch"'), 'resume'),
                             ('I typed ' + block.format('--take-over'), 'resume'),
                             (block.format('--take-over'), 'pause')]:
            with self.subTest(text=text[:40], action=action):
                with self.assertRaises(ValueError):
                    source(text, action)

    def test_supported_native_shapes_keep_user_role_and_session_checks(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        message = {'role': 'user', 'content': [{'type': 'text', 'text': '/zloop:autopilot --pause'}]}
        cases = {
            'claude': [{'type': 'user', 'sessionId': 'host-1', 'timestamp': stamp, 'message': message}],
            'pi': [{'type': 'session', 'id': 'host-1'},
                   {'type': 'message', 'id': 'u', 'parentId': None, 'timestamp': stamp, 'message': message}],
            'opencode': {'info': {'id': 'host-1'}, 'messages': [
                {'info': {'role': 'user'}, 'timestamp': stamp, 'parts': message['content']}]},
            't3': {'thread': {'threadId': 'host-1'}, 'messages': [
                {'role': 'user', 'timestamp': stamp, 'text': 'autopilot --pause'}]},
        }
        for runtime, content in cases.items():
            with self.subTest(runtime=runtime):
                path = self.root / runtime
                path.write_text(json.dumps(content) if isinstance(content, dict) else
                                ''.join(json.dumps(row) + '\n' for row in content))
                self.assertEqual(self.control.user_source(path, runtime, ['host-1'], 'pause', 0)['kind'], 'user')

    def test_the_users_exact_words_are_found_in_each_hosts_record_and_nothing_else_is(self):
        # Rule: in every host's record the proof of free words is a user message that is exactly those words, typed
        # after the given time; the newest one counts, and no other role's row or other words do. A row of another
        # role is skipped unread, whatever it holds, and a record line ends only at a newline.
        now = time.time()

        def stamp(offset):
            return datetime.datetime.fromtimestamp(now + offset, datetime.timezone.utc).isoformat()

        def rows(runtime):
            said = [('assistant', 'Confirm the card', 5), ('assistant', None, 4), ('user', 'Confirm  the\ncard', -5),
                    ('user', 'thanks\x85a lot\u2028bye', 3), ('user', 'Confirm the card', -50)]
            if runtime == 'claude':
                return [{'type': role, 'sessionId': 'host-1', 'timestamp': stamp(at), 'uuid': f'r{at}',
                         'message': {'role': role, 'content': text}} for role, text, at in said]
            if runtime == 'codex':
                return [{'type': 'session_meta', 'payload': {'id': 'host-1'}}] + [
                    {'type': 'response_item', 'timestamp': stamp(at),
                     'payload': {'type': 'reasoning', 'content': None} if text is None else
                     {'role': role, 'content': [{'type': 'input_text', 'text': text}]}}
                    for role, text, at in said]
            if runtime == 'pi':
                chain, parent = [{'type': 'session', 'id': 'host-1'}], None
                for role, text, at in reversed(said):
                    chain.append({'type': 'message', 'id': f'r{at}', 'parentId': parent, 'timestamp': stamp(at),
                                  'message': {'role': role, 'content': text and [{'type': 'text', 'text': text}]}})
                    parent = f'r{at}'
                return chain
            return {'info': {'id': 'host-1'}, 'messages': [
                {'info': {'role': role}, 'timestamp': stamp(at), 'parts': text and [{'type': 'text', 'text': text}]}
                for role, text, at in reversed(said)]}

        for runtime in ('claude', 'codex', 'pi', 'opencode'):
            with self.subTest(runtime=runtime):
                content = rows(runtime)
                path = self.root / f'words-{runtime}'
                path.write_text(json.dumps(content, ensure_ascii=False) if isinstance(content, dict) else
                                ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in content))
                found = self.control.typed_words(path, runtime, ['host-1'], 'Confirm the card', now - 20)
                self.assertEqual((found['session'], round(found['at'] - now)), ('host-1', -5))
                with self.assertRaisesRegex(ValueError, 'before the card last changed'):
                    self.control.typed_words(path, runtime, ['host-1'], 'Confirm the card', now)
                with self.assertRaisesRegex(ValueError, 'no message the user typed in this session is exactly'):
                    self.control.typed_words(path, runtime, ['host-1'], 'Confirm', 0)
                with self.assertRaisesRegex(ValueError, 'not bound to this run'):
                    self.control.typed_words(path, runtime, ['host-2'], 'Confirm the card', 0)

    def test_native_claude_slash_command_rows_are_exact_user_commands(self):
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        tags = ('<command-message>zloop:autopilot</command-message>\n<command-name>/zloop:autopilot</command-name>\n'
                '<command-args>{}</command-args>')

        def source(content, action='pause', **row):
            path = self.root / 'claude.jsonl'
            body = dict(type='user', sessionId='host-1', timestamp=stamp,
                        message={'role': 'user', 'content': content})
            body.update(row)
            bound = dict(type='user', sessionId='host-1', timestamp=stamp,
                         message={'role': 'user', 'content': 'hello'})
            path.write_text(json.dumps(bound) + '\n' + json.dumps(body) + '\n')
            return self.control.user_source(path, 'claude', ['host-1'], action, 0)

        self.assertEqual(source(tags.format('--pause'))['command'], 'pause')
        self.assertEqual(source([{'type': 'text', 'text': tags.format('--pause')}])['command'], 'pause')
        resumed = source(tags.format('--take-over --auto-merge'), 'resume')
        self.assertEqual((resumed['command'], resumed['flags']), ('resume', ['--take-over', '--auto-merge']))
        self.assertEqual(source(tags.format('--take-over'), 'resume')['flags'], ['--take-over'])
        self.assertEqual(source(tags.format('fix the login bug\nand its test --auto-merge'), 'resume')['flags'],
                         ['--auto-merge'])
        self.assertEqual(source(tags.format('--pause'), origin={'kind': 'human'})['command'], 'pause')
        for content, action, row in [
                (tags.format('--pause --auto-merge'), 'pause', {}),
                (tags.format('--pause now'), 'pause', {}),
                (tags.format('--take-over --other'), 'resume', {}),
                (tags.format('--take-over --timed'), 'resume', {}),
                (tags.format('--pause'), 'resume', {}),
                (tags.format('--pause').replace('/zloop:autopilot', '/zloop:other'), 'pause', {}),
                ('I typed ' + tags.format('--pause'), 'pause', {}),
                (tags.format('--pause') + '\n' + tags.format('--pause'), 'pause', {}),
                (tags.format('--pause'), 'pause', {'sessionId': 'another'}),
                (tags.format('--pause'), 'pause', {'isSidechain': True}),
                (tags.format('--pause'), 'pause', {'agentId': 'a1'}),
                (tags.format('--pause'), 'pause', {'isMeta': True}),
                (tags.format('--take-over'), 'resume', {'origin': {'kind': 'peer'}}),
                (tags.format('--take-over --auto-merge'), 'resume', {'origin': {'kind': 'task-notification'}}),
                (tags.format('--take-over'), 'resume', {'isCompactSummary': True}),
                (tags.format('--take-over'), 'resume', {'sourceToolUseID': 'toolu_1'})]:
            with self.subTest(content=content, action=action, row=row):
                with self.assertRaises(ValueError):
                    source(content, action, **row)
        path = self.root / 'late.jsonl'
        path.write_text(json.dumps(dict(type='user', sessionId='host-1', timestamp=stamp,
                                        message={'role': 'user', 'content': tags.format('--pause')})) + '\n')
        with self.assertRaises(ValueError):
            self.control.user_source(path, 'claude', ['host-1'], 'pause', time.time() + 100)


if __name__ == '__main__':
    unittest.main()
