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
from unittest.mock import patch
import uuid

import support
import autopilot_card
import human_intent
import run_control
import state_files


PROVIDER = 'fixture'
WORDS = 'Approve this card'
REGISTRY = Path('runtime/resources/attestation-providers.md')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('ascii')


class Attestations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        fixture = Path(directory.name)
        cls.key = fixture / 'private.pem'
        subprocess.run(['/usr/bin/openssl', 'genrsa', '-out', str(cls.key), '2048'],
                       capture_output=True, check=True)
        cls.public_key = subprocess.run(['/usr/bin/openssl', 'rsa', '-in', str(cls.key), '-pubout'],
                                        capture_output=True, text=True, check=True).stdout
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
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.proof = self.root / 'attestation.json'
        self.ledger = self.card.with_name('attestations.json')

    def sign(self, scope='confirm', *, revision=None, target=None, **changes):
        if target is None:
            target = {'words': WORDS, 'sessions': []}
        bindings = {'card': str(self.card.resolve()), 'action': scope, 'revision': revision,
                    'view': hashlib.sha256(self.card.read_bytes()).hexdigest(), 'target': target}
        payload = {'schema': 1, 'provider': PROVIDER, 'scope': scope,
                   'sha': hashlib.sha256(canonical(bindings)).hexdigest(),
                   'ts': int(time.time()) - 1, 'nonce': uuid.uuid4().hex}
        payload.update(changes)
        signature = subprocess.run(['/usr/bin/openssl', 'dgst', '-sha256', '-sign', str(self.key)],
                                   input=canonical(payload), capture_output=True, check=True).stdout
        self.proof.write_text(json.dumps(dict(payload, signature=signature.hex())))
        return payload

    def verify(self):
        with patch.object(human_intent, 'PROVIDER_REGISTRY', self.registry):
            return human_intent.attested(self.proof, self.card, self.card.read_bytes(), 'confirm', None,
                                         {'words': WORDS, 'sessions': []})

    def test_signed_attestation(self):
        payload = self.sign()
        self.assertEqual(self.verify(), payload)

    def cli(self, module, *args, plugin=None):
        script = (plugin or self.plugin) / 'scripts' / f'{module.__name__}.py'
        return subprocess.run([sys.executable, str(script), *map(str, args)], env={}, capture_output=True,
                              text=True, timeout=10)

    def confirm(self, *args):
        return self.cli(autopilot_card, 'confirm', self.card, '--words', WORDS, *args)

    def test_confirmation_records_provenance(self):
        proof = self.sign()
        result = self.confirm('--attestation', self.proof)
        self.assertEqual(result.returncode, 0, result.stderr)
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['confirmed-by'],
                         f"attested(fixture:confirm:{proof['sha']}:{proof['ts']}:{proof['nonce']})")
        self.assertTrue(values['confirmed'].endswith(f' "{WORDS}"'))
        self.assertEqual(values['auto-merge'], 'no')
        self.assertEqual(values['delivery'], 'pr-only')

    def test_bare_provenance_cannot_confirm(self):
        proof = self.sign()
        before = self.card.read_bytes()
        source = f"attested(fixture:confirm:{proof['sha']}:{proof['ts']}:{proof['nonce']})"
        result = self.confirm('--confirmed-by', source)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('requires --attestation', result.stderr)
        self.assertEqual(self.card.read_bytes(), before)

    def test_invalid_confirmation_source(self):
        for invalid in ('wrong', 'attested(fixture:unknown:' + 'a' * 64 + ':42:' + 'b' * 32 + ')',
                        'attested(fixture:confirm:' + 'a' * 64 + ':042:' + 'b' * 32 + ')',
                        'attested(fixture:confirm:' + 'A' * 64 + ':42:' + 'b' * 32 + ')'):
            with self.subTest(source=invalid), self.assertRaisesRegex(ValueError, 'Invalid confirmed-by'):
                state_files.validate_confirmation_source(invalid)

    def test_replayed_nonce(self):
        payload = self.sign()
        first = self.confirm('--attestation', self.proof)
        self.assertEqual(first.returncode, 0, first.stderr)
        checked = self.cli(human_intent, 'attestations', self.card, '--check')
        self.assertEqual(checked.returncode, 0, checked.stderr)
        expected = {'schema': 1, 'nonces': [payload['nonce']]}
        self.assertEqual(json.loads(checked.stdout), expected)
        self.assertEqual(json.loads(self.ledger.read_text()), expected)
        before = self.card.read_bytes(), self.ledger.read_bytes()
        self.sign(nonce=payload['nonce'])
        replay = self.confirm('--attestation', self.proof)
        self.assertEqual(replay.returncode, 2, replay.stderr)
        self.assertIn('attestation nonce already consumed', replay.stderr)
        self.assertEqual((self.card.read_bytes(), self.ledger.read_bytes()), before)

    def test_invalid_ledger(self):
        self.sign()
        self.ledger.write_text('{"schema":1,"nonces":["invalid"]}')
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
                    revision = self.adopt()
                self.sign('phase', target={'phase': 'refine'}, revision=revision)
                before = self.card.read_bytes()
                refused = self.cli(autopilot_card, 'phase', self.card, 'align', '--attestation', self.proof)
                self.assertEqual(refused.returncode, 2, refused.stderr)
                self.assertIn('attestation scope does not match', refused.stderr)
                self.assertEqual(self.card.read_bytes(), before)
                result = self.cli(autopilot_card, 'phase', self.card, 'refine', '--attestation', self.proof)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(state_files.state_fields(self.card.read_text())['phase'], 'refine')

    def test_take_over_attestation(self):
        target = {'dispatch_effort': 'high', 'review_effort': None, 'sessions': []}
        self.sign('take-over', target=target)
        before = self.card.read_bytes()
        refused = self.cli(autopilot_card, 'take-over', self.card, '--attestation', self.proof,
                           '--dispatch-effort', 'low')
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn('attestation scope does not match', refused.stderr)
        self.assertEqual(self.card.read_bytes(), before)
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
        target = {'reason': 'continue', 'request_id': 'resume', 'sessions': []}
        self.sign('take-over', revision=revision, target=target)
        args = ('resume', self.card, '--expect', revision, '--request-id', 'resume', '--attestation', self.proof)
        before = self.card.read_bytes()
        self.sign('take-over', revision=revision + 1, target=target)
        stale = self.cli(run_control, *args, '--reason', 'continue')
        self.assertEqual(stale.returncode, 2, stale.stderr)
        self.assertIn('attestation scope does not match', stale.stderr)
        self.assertEqual(self.card.read_bytes(), before)
        self.sign('take-over', revision=revision, target=target)
        refused = self.cli(run_control, *args, '--reason', 'changed')
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn('attestation scope does not match', refused.stderr)
        self.assertEqual(self.card.read_bytes(), before)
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
        self.sign('take-over', revision=revision,
                  target={'reason': 'new decision', 'request_id': 'remote', 'sessions': ['host-1']})
        resumed = self.cli(run_control, 'resume', self.card, '--expect', revision, '--request-id', 'remote',
                           '--reason', 'new decision', '--attestation', self.proof)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        before = self.card.read_bytes()
        old = self.cli(run_control, 'resume', self.card, '--expect', revision + 1, '--request-id', 'older',
                       '--reason', 'old decision', '--native', record, '--runtime', 'pi')
        self.assertEqual(old.returncode, 2, old.stderr)
        self.assertIn('No recent explicit user command --take-over', old.stderr)
        self.assertEqual(self.card.read_bytes(), before)

    def test_privileged_scope_is_refused(self):
        for scope in ('merge', 'production'):
            with self.subTest(scope=scope):
                self.sign(scope, target={})
                with patch.object(human_intent, 'PROVIDER_REGISTRY', self.registry):
                    with self.assertRaisesRegex(human_intent.WaitingOnUser, 'attestation scope is disabled'):
                        human_intent.attested(self.proof, self.card, self.card.read_bytes(), scope, None, {})
                self.assertFalse(self.ledger.exists())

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

    def test_forged_signature(self):
        self.sign()
        proof = json.loads(self.proof.read_text())
        proof['nonce'] = uuid.uuid4().hex
        self.proof.write_text(json.dumps(proof))
        self.assert_confirmation_refused('invalid attestation signature')

    def test_scope_mismatch(self):
        self.sign()
        self.card.write_bytes(self.card.read_bytes().replace(b'\n', b'\r\n'))
        self.assert_confirmation_refused('attestation scope does not match the requested action and card revision')

    def test_expired_window(self):
        now = int(time.time())
        for ts in (now - 300, now + 60):
            with self.subTest(ts=ts):
                self.sign(ts=ts)
                self.assert_confirmation_refused('attestation is outside the fresh window')

    def test_invalid_attestation(self):
        for data in ('{"schema":1}', '{"schema":1,"schema":1}', '{"signature":null}'):
            with self.subTest(data=data):
                self.proof.write_text(data)
                self.assert_confirmation_refused('invalid attestation object or unavailable schema validation')


if __name__ == '__main__':
    unittest.main()
