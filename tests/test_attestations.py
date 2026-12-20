"""Remote human intent verification against a locally signed fixture."""
import datetime
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import support
import autopilot_card
import human_intent
import run_control
import state_files


PROVIDER = 'fixture'
WORDS = 'Approve this card'
REGISTRY = Path('runtime/resources/attestation-providers.md')


def signed_message(payload):
    return ('{provider}|{card}|{action}|{scope_sha256}|{issued_at}|{expires_at}|{nonce}|{chat_message_id}'
            .format(**payload).encode('utf-8'))


class Attestations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        fixture = Path(directory.name)
        cls.key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        cls.public_key = cls.key.public_key().public_bytes_raw().hex()
        cls.plugin = fixture / 'plugin'
        shutil.copytree(support.SCRIPTS, cls.plugin / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(support.ROOT / 'schemas', cls.plugin / 'schemas')
        cls.registry = cls.plugin / REGISTRY
        cls.registry.parent.mkdir(parents=True)
        cls.registry.write_text('```json\n' + json.dumps({PROVIDER: cls.public_key}) + '\n```\n')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.card = self.root / '.scratch' / 'attested-run' / 'autopilot.md'
        self.card.parent.mkdir(parents=True)
        support.research_fixture(self.card.parent, [])
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.proof = self.root / 'attestation.json'
        self.ledger = self.card.with_name('attestations.json')

    def sign(self, action='confirm', *, revision=None, key=None, **changes):
        card = str(self.card.resolve())
        if revision is None:
            revision = hashlib.sha256(self.card.read_bytes()).hexdigest()
        issued_at = int(time.time()) - 1
        scope_bytes = json.dumps({'card': card, 'action': action, 'revision': revision},
                                 sort_keys=True, separators=(',', ':')).encode('utf-8')
        scope = hashlib.sha256(scope_bytes).hexdigest()
        payload = {'provider': PROVIDER, 'card': card, 'action': action, 'scope_sha256': scope,
                   'issued_at': issued_at, 'expires_at': issued_at + 1800, 'nonce': uuid.uuid4().hex,
                   'chat_message_id': 'approval-訊息'}
        payload.update(changes)
        signature = (key or self.key).sign(signed_message(payload))
        self.proof.write_text(json.dumps(dict(payload, signature=signature.hex())))
        return payload

    def cli(self, module, *args, plugin=None):
        script = (plugin or self.plugin) / 'scripts' / f'{module.__name__}.py'
        return subprocess.run([sys.executable, str(script), *map(str, args)], env={}, capture_output=True,
                              text=True, timeout=10)

    def confirm(self, *args):
        return self.cli(autopilot_card, 'confirm', self.card, '--words', WORDS, *args)

    def test_scope_hash_preserves_field_boundaries(self):
        self.assertNotEqual(human_intent.attestation_scope_hash('card|confirm', 'merge', '7'),
                            human_intent.attestation_scope_hash('card', 'confirm|merge', '7'))

    def test_registry_path_defaults_when_the_override_is_unset_or_empty(self):
        probe = [sys.executable, '-c', 'import human_intent; print(human_intent.PROVIDER_REGISTRY)']
        for env in ({}, {'ZLOOP_ATTESTATION_REGISTRY': ''}):
            with self.subTest(env=env):
                resolved = subprocess.run(probe, cwd=self.plugin / 'scripts', env=env,
                                          capture_output=True, text=True, timeout=10)
                self.assertEqual(resolved.returncode, 0, resolved.stderr)
                self.assertEqual(Path(resolved.stdout.strip()), self.registry)

    def test_committed_signing_vector(self):
        fixture = support.ROOT / 'tests' / 'fixtures' / 'attestation-vector.json'
        vector = json.loads(fixture.read_text(encoding='utf-8'))
        proof = vector['proof']
        revision = vector['revision']
        self.assertEqual(self.public_key, vector['public_key'])
        self.assertEqual(self.key.sign(signed_message(proof)).hex(), proof['signature'])
        self.proof.write_text(json.dumps(proof))
        card = Mock(spec=Path)
        card.resolve.return_value = Path(proof['card'])
        with (patch.object(human_intent, 'PROVIDER_REGISTRY', self.registry),
              patch.object(human_intent, 'ledger_path', return_value=self.ledger),
              patch.object(human_intent.time, 'time', return_value=proof['issued_at'])):
            accepted = human_intent.attested(self.proof, card, proof['action'], revision)
        self.assertEqual(accepted['scope_sha256'], proof['scope_sha256'])
        self.assertEqual(human_intent.attestation_scope_hash(proof['card'], proof['action'], revision),
                         proof['scope_sha256'])

    def test_valid_attestation_unlocks_confirm_and_consumes_nonce(self):
        proof = self.sign()
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 0, result.stderr)
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['confirmed-by'],
                         f"attested(fixture:confirm:{proof['scope_sha256']}:{proof['issued_at']}:{proof['nonce']})")
        self.assertTrue(values['confirmed'].endswith(f' "{WORDS}"'))
        self.assertEqual(values['auto-merge'], 'no')
        self.assertEqual(values['delivery'], 'pr-only')
        entry = {'provider': PROVIDER, 'action': 'confirm', 'chat_message_id': 'approval-訊息'}
        expected = {'schema': 2, 'nonces': {proof['nonce']: entry}}
        self.assertEqual(json.loads(self.ledger.read_text()), expected)
        checked = self.cli(human_intent, 'attestations', self.card, '--check')
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(json.loads(checked.stdout), expected)

    def test_ledger_message_id_recovers_the_conversation_record(self):
        conversation = self.root / 'conversation.jsonl'
        approval = {'id': 'msg-audit-nondefault-001', 'role': 'user', 'content': WORDS}
        messages = [{'id': 'approval-訊息', 'role': 'user', 'content': 'Wait'}, approval]
        conversation.write_text(''.join(json.dumps(message) + '\n' for message in messages))
        proof = self.sign(chat_message_id=approval['id'])
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 0, result.stderr)

        checked = self.cli(human_intent, 'attestations', self.card, '--check')
        self.assertEqual(checked.returncode, 0, checked.stderr)
        entry = json.loads(checked.stdout)['nonces'][proof['nonce']]
        records = {message['id']: message for message in map(json.loads, conversation.read_text().splitlines())}
        self.assertEqual(records[entry['chat_message_id']], approval)

    def test_bare_provenance_cannot_confirm(self):
        proof = self.sign()
        before = self.card.read_bytes()
        source = f"attested(fixture:confirm:{proof['scope_sha256']}:{proof['issued_at']}:{proof['nonce']})"
        state_files.validate_confirmation_source(source)
        result = self.confirm('--confirmed-by', source)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('requires --attestation', result.stderr)
        self.assertEqual(self.card.read_bytes(), before)

    def test_invalid_confirmation_source(self):
        for invalid in ('wrong', 'attested(fixture:unknown:' + 'a' * 64 + ':42:' + 'b' * 32 + ')',
                        'attested(fixture:merge:' + 'a' * 64 + ':42:' + 'b' * 32 + ')',
                        'attested(fixture:confirm:' + 'a' * 64 + ':042:' + 'b' * 32 + ')',
                        'attested(fixture:confirm:' + 'A' * 64 + ':42:' + 'b' * 32 + ')'):
            with self.subTest(source=invalid), self.assertRaisesRegex(ValueError, 'Invalid confirmed-by'):
                state_files.validate_confirmation_source(invalid)

    def test_replayed_nonce(self):
        self.sign()
        first = self.confirm('--attestation', self.proof)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assert_replay_refused('confirm', '--words', WORDS)

    def test_replayed_nonce_with_multiple_ledger_entries(self):
        first = self.sign()
        confirmed = self.confirm('--attestation', self.proof)
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        before = self.card.read_bytes()
        second = self.sign('phase-advance', chat_message_id='phase-approval')
        advanced = self.cli(autopilot_card, 'phase', self.card, 'align', '--attestation', self.proof)
        self.assertEqual(advanced.returncode, 0, advanced.stderr)
        self.assertEqual(self.card.read_bytes(), before)
        nonces = json.loads(self.ledger.read_text())['nonces']
        self.assertEqual(set(nonces), {first['nonce'], second['nonce']})
        self.assert_replay_refused('phase', 'align')

    def test_legacy_ledger_nonce_stays_consumed(self):
        proof = self.sign()
        self.ledger.write_text(json.dumps({'schema': 1, 'nonces': [proof['nonce']]}))
        self.assert_replay_refused('confirm', '--words', WORDS)
        self.sign()
        confirmed = self.confirm('--attestation', self.proof)
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        self.assertIsNone(json.loads(self.ledger.read_text())['nonces'][proof['nonce']])

    def assert_replay_refused(self, command, *args):
        before = self.card.read_bytes(), self.ledger.read_bytes()
        replay = self.cli(autopilot_card, command, self.card, *args, '--attestation', self.proof)
        self.assertEqual(replay.returncode, 2, replay.stderr)
        self.assertEqual(replay.stderr.strip(), 'waiting-on-user: attestation nonce already consumed')
        self.assertEqual((self.card.read_bytes(), self.ledger.read_bytes()), before)

    def test_invalid_ledger(self):
        self.sign()
        self.ledger.write_text('{"schema":2,"nonces":{"invalid":{}}}')
        before = self.card.read_bytes(), self.ledger.read_bytes()
        checked = self.cli(human_intent, 'attestations', self.card, '--check')
        self.assertEqual(checked.returncode, 1, checked.stderr)
        self.assertIn('invalid attestation replay ledger', checked.stderr)
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('invalid attestation replay ledger', result.stderr)
        self.assertEqual((self.card.read_bytes(), self.ledger.read_bytes()), before)

    def test_unregistered_provider(self):
        self.sign(provider='unregistered')
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('unregistered attestation provider', result.stderr)
        self.assertFalse(self.ledger.exists())

    def test_shipped_registry_has_no_fixture_key(self):
        self.sign()
        for plugin, expected in ((self.plugin, [PROVIDER]), (support.ROOT, [])):
            checked = self.cli(human_intent, 'providers', '--check', plugin=plugin)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(json.loads(checked.stdout), expected)
        result = self.cli(autopilot_card, 'confirm', self.card, '--words', WORDS,
                          '--attestation', self.proof, plugin=support.ROOT)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('unregistered attestation provider', result.stderr)
        self.assertFalse(self.ledger.exists())

    def adopt(self):
        result = self.cli(run_control, 'adopt', self.card, '--source', 'fixture confirmation')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['revision']

    def test_phase_attestation(self):
        for managed in (False, True):
            with self.subTest(managed=managed):
                revision = None
                if managed:
                    self.sign()
                    confirmed = self.confirm('--attestation', self.proof)
                    self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
                    revision = f'rev-{self.adopt():04d}'
                self.sign('phase-advance', revision=revision)
                result = self.cli(autopilot_card, 'phase', self.card, 'refine', '--attestation', self.proof)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(state_files.state_fields(self.card.read_text())['phase'], 'refine')

    def test_take_over_attestation(self):
        self.sign('take-over')
        result = self.cli(autopilot_card, 'take-over', self.card, '--attestation', self.proof,
                          '--dispatch-effort', 'high')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(state_files.state_fields(self.card.read_text())['dispatch-effort'], 'high')

    def test_managed_take_over_attestation(self):
        self.sign()
        confirmed = self.confirm('--attestation', self.proof)
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        revision = self.adopt()
        ended = self.cli(run_control, 'end', self.card, '--expect', revision, '--source', 'fixture',
                         '--terminal', 'blocked', '--request-id', 'stop', '--reason', 'waiting')
        self.assertEqual(ended.returncode, 0, ended.stderr)
        revision = json.loads(ended.stdout)['revision']
        args = ('resume', self.card, '--expect', revision, '--request-id', 'resume', '--attestation', self.proof)
        before = self.card.read_bytes()
        self.sign('take-over', revision='rev-0001')
        stale = self.cli(run_control, *args, '--reason', 'continue')
        self.assertEqual(stale.returncode, 2, stale.stderr)
        self.assertIn('attestation scope does not match', stale.stderr)
        self.assertEqual(self.card.read_bytes(), before)
        self.sign('take-over', revision=f'rev-{revision:04d}')
        merge = self.cli(run_control, *args, '--reason', 'continue', '--merge-base', 'main')
        self.assertEqual(merge.returncode, 2, merge.stderr)
        self.assertIn('attestations cannot authorize merge', merge.stderr)
        self.assertEqual(self.card.read_bytes(), before)
        result = self.cli(run_control, *args, '--reason', 'continue')
        self.assertEqual(result.returncode, 0, result.stderr)
        status = json.loads(result.stdout)
        self.assertEqual(status['revision'], revision + 1)
        self.assertEqual(status['last_event']['actor'], 'attested')
        self.assertEqual(status['terminal'], '')

    def test_attested_take_over_supersedes_older_typed_command(self):
        support.run_card(self.card, mode='full', phase='align', session='host-1')
        revision = self.adopt()
        record = self.root / 'session.jsonl'
        record.write_text('\n'.join(map(json.dumps, [
            {'type': 'session', 'id': 'host-1'},
            {'type': 'message', 'id': 'older-command',
             'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
             'message': {'role': 'user', 'content': 'autopilot --take-over'}},
        ])))
        self.sign('take-over', revision=f'rev-{revision:04d}')
        resumed = self.cli(run_control, 'resume', self.card, '--expect', revision, '--request-id', 'remote',
                           '--reason', 'new decision', '--attestation', self.proof)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        before = self.card.read_bytes()
        old = self.cli(run_control, 'resume', self.card, '--expect', revision + 1, '--request-id', 'older',
                       '--reason', 'old decision', '--native', record, '--runtime', 'pi')
        self.assertEqual(old.returncode, 2, old.stderr)
        self.assertIn('No recent explicit user command --take-over', old.stderr)
        self.assertEqual(self.card.read_bytes(), before)

    def test_signed_irreversible_actions_are_refused(self):
        for action in ('merge', 'deploy', 'production-change'):
            with self.subTest(action=action):
                self.sign(action)
                self.assert_confirmation_refused('attestation cannot authorize an irreversible action')

    def test_confirmation_cannot_unlock_merge(self):
        self.card.write_text(self.card.read_text().replace('phase: align', 'phase: pr'))
        self.sign()
        confirmed = self.confirm('--attestation', self.proof)
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        revision = self.adopt()
        before = self.card.read_bytes(), self.ledger.read_bytes()
        result = self.cli(run_control, 'merge', self.card, '--expect', revision, '--merge-pr', 1,
                          '--head', 'a' * 40, '--method', 'squash')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('attested confirmation cannot authorize auto-merge', result.stderr)
        self.assertEqual((self.card.read_bytes(), self.ledger.read_bytes()), before)

    def assert_confirmation_refused(self, reason):
        before = self.card.read_bytes()
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr.strip(), f'waiting-on-user: {reason}')
        self.assertEqual(self.card.read_bytes(), before)
        self.assertFalse(self.ledger.exists())

    def test_flipped_signature_byte(self):
        self.sign()
        proof = json.loads(self.proof.read_text())
        signature = bytearray.fromhex(proof['signature'])
        signature[0] ^= 1
        proof['signature'] = signature.hex()
        self.proof.write_text(json.dumps(proof))
        self.assert_confirmation_refused('attestation signature verification failed')

    def test_signature_from_different_seed(self):
        self.sign(key=Ed25519PrivateKey.generate())
        self.assert_confirmation_refused('attestation signature verification failed')

    def test_message_id_is_signed(self):
        self.sign()
        proof = json.loads(self.proof.read_text())
        proof['chat_message_id'] = 'altered-message'
        self.proof.write_text(json.dumps(proof))
        self.assert_confirmation_refused('attestation signature verification failed')

    def test_revision_mismatch(self):
        self.sign(revision='rev-0001')
        with patch.object(human_intent, 'PROVIDER_REGISTRY', self.registry):
            with self.assertRaisesRegex(human_intent.WaitingOnUser,
                                        '^attestation scope does not match the requested action and card revision$'):
                human_intent.attested(self.proof, self.card, 'confirm', 'rev-9999')
        self.assertFalse(self.ledger.exists())

    def test_edited_card_scope_mismatch(self):
        self.sign()
        self.card.write_bytes(self.card.read_bytes().replace(b'\n', b'\r\n'))
        self.assert_confirmation_refused('attestation scope does not match the requested action and card revision')

    def test_expired_at_window_end(self):
        now = int(time.time())
        self.sign(issued_at=now - 1800, expires_at=now)
        self.assert_confirmation_refused('attestation expired')

    def test_future_issuance(self):
        issued_at = int(time.time()) + 60
        self.sign(issued_at=issued_at, expires_at=issued_at + 1800)
        self.assert_confirmation_refused('attestation not yet valid')

    def test_fresh_for_thirty_minutes(self):
        issued_at = int(time.time()) - 1790
        self.sign(issued_at=issued_at, expires_at=issued_at + 1800)
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_attestation(self):
        for data in ('{"schema":1}', '{"schema":1,"schema":1}', '{"signature":null}'):
            with self.subTest(data=data):
                self.proof.write_text(data)
                self.assert_confirmation_refused('invalid attestation object or unavailable schema validation')


if __name__ == '__main__':
    unittest.main()
