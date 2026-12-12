"""Installing one pinned provider key into the registry the verifier reads."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import support
import human_intent


PROVIDER = 'fixture'
REGISTRY = Path('runtime/resources/attestation-providers.md')
WORDS = 'Approve this card'


def signed_message(payload):
    return ('{provider}|{card}|{action}|{scope_sha256}|{issued_at}|{expires_at}|{nonce}|{chat_message_id}'
            .format(**payload).encode('utf-8'))


class ProviderPin(unittest.TestCase):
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
        shutil.copytree(support.ROOT / 'runtime' / 'resources', cls.plugin / 'runtime' / 'resources')
        cls.registry = cls.plugin / REGISTRY
        cls.shipped = cls.registry.read_bytes()

    def setUp(self):
        self.registry.write_bytes(self.shipped)
        os.chmod(self.registry, 0o644)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.card = self.root / '.scratch' / 'pinned-run' / 'autopilot.md'
        self.card.parent.mkdir(parents=True)
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.proof = self.root / 'attestation.json'

    def cli(self, script, *args):
        return subprocess.run([sys.executable, str(self.plugin / 'scripts' / script), *map(str, args)], env={},
                              capture_output=True, text=True, timeout=10)

    def pin(self, *args):
        return self.cli('attestation_pin.py', *args)

    def providers(self):
        return self.cli('human_intent.py', 'providers', '--check')

    def sign(self, *, key=None, **changes):
        revision = hashlib.sha256(self.card.read_bytes()).hexdigest()
        issued_at = int(time.time()) - 1
        scope = hashlib.sha256(json.dumps({'card': str(self.card.resolve()), 'action': 'confirm',
                                           'revision': revision}, sort_keys=True,
                                          separators=(',', ':')).encode('utf-8')).hexdigest()
        payload = {'provider': PROVIDER, 'card': str(self.card.resolve()), 'action': 'confirm',
                   'scope_sha256': scope, 'issued_at': issued_at, 'expires_at': issued_at + 1800,
                   'nonce': uuid.uuid4().hex, 'chat_message_id': 'approval-訊息'}
        payload.update(changes)
        signature = (key or self.key).sign(signed_message(payload))
        self.proof.write_text(json.dumps(dict(payload, signature=signature.hex())))
        return payload, revision

    def attested(self, proof, revision):
        with (patch.object(human_intent, 'PROVIDER_REGISTRY', self.registry),
              patch.object(human_intent.time, 'time', return_value=json.loads(proof.read_text())['issued_at'])):
            return human_intent.attested(proof, self.card, 'confirm', revision)

    def blocks(self):
        return re.findall(rb'^```json\n(.*?)^```$', self.registry.read_bytes(), re.M | re.S)

    def test_installed_pin_is_listed_and_verified_then_cleared(self):
        installed = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(json.loads(installed.stdout)['pins'], [PROVIDER])
        listed = self.providers()
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(json.loads(listed.stdout), [PROVIDER])

        _, revision = self.sign()
        accepted = self.attested(self.proof, revision)
        self.assertEqual(accepted['provider'], PROVIDER)
        payload = json.loads(self.proof.read_text())
        self.assertEqual(accepted['scope_sha256'], payload['scope_sha256'])
        ledger = self.card.with_name('attestations.json')
        entry = json.loads(ledger.read_text())['nonces'][payload['nonce']]
        self.assertEqual(entry, {'provider': PROVIDER, 'action': 'confirm', 'chat_message_id': 'approval-訊息'})

        cleared = self.pin('clear', '--provider', PROVIDER)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(json.loads(cleared.stdout)['pins'], [])
        self.assertEqual(json.loads(self.providers().stdout), [])
        before = ledger.read_bytes()
        with self.assertRaisesRegex(human_intent.WaitingOnUser, '^unregistered attestation provider$'):
            self.attested(self.proof, revision)
        self.assertEqual(ledger.read_bytes(), before)

    def test_only_the_json_block_changes_and_clear_round_trips(self):
        original = self.registry.read_bytes()
        (match,) = list(re.finditer(rb'^```json\n(.*?)^```$', original, re.M | re.S))
        start, end = match.span(1)
        self.assertEqual(original[start:end], b'{}\n')
        installed = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        written = self.registry.read_bytes()
        (changed,) = list(re.finditer(rb'^```json\n(.*?)^```$', written, re.M | re.S))
        self.assertEqual(written[:changed.start(1)], original[:start])
        self.assertEqual(written[changed.end(1):], original[end:])
        self.assertNotEqual(written[changed.start(1):changed.end(1)], original[start:end])
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        cleared = self.pin('clear', '--provider', PROVIDER)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(self.registry.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o600)

    def test_reinstalling_the_same_key_writes_nothing(self):
        self.assertEqual(self.pin('set', '--provider', PROVIDER, '--key', self.public_key).returncode, 0)
        before = self.registry.read_bytes()
        again = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_refuses_an_invalid_key_or_provider_id(self):
        before = self.registry.read_bytes()
        for args in (('--provider', PROVIDER, '--key', 'A' * 64),
                     ('--provider', PROVIDER, '--key', '0' * 63),
                     ('--provider', PROVIDER, '--key', '0' * 65),
                     ('--provider', PROVIDER, '--key', 'g' * 64),
                     ('--provider', 'Fixture', '--key', self.public_key),
                     ('--provider', 'pin ned', '--key', self.public_key),
                     ('--provider', '9' * 65, '--key', self.public_key)):
            with self.subTest(args=args):
                refused = self.pin('set', *args)
                self.assertEqual(refused.returncode, 1, refused.stderr)
                self.assertNotIn('Traceback', refused.stderr)
                self.assertEqual(self.registry.read_bytes(), before)

    def test_refuses_overwrite_without_replace_and_clear_of_an_unpinned_provider(self):
        self.assertEqual(self.pin('set', '--provider', PROVIDER, '--key', '0' * 64).returncode, 0)
        before = self.registry.read_bytes()
        refused = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn('already pinned', refused.stderr)
        self.assertEqual(self.registry.read_bytes(), before)
        replaced = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, '--replace')
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        missing = self.pin('clear', '--provider', 'unpinned')
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertIn('not pinned', missing.stderr)

    def test_refuses_a_registry_that_is_not_exactly_one_block(self):
        text = self.shipped.decode('utf-8')
        block = '```json\n{}\n```\n'
        for name, content in (('no block', text.replace(block, '')),
                              ('two blocks', text + '\n' + block),
                              ('invalid json', text.replace(block, '```json\n{,\n```\n')),
                              ('duplicate key', text.replace(block, '```json\n{"fixture":"' + '0' * 64
                                                              + '","fixture":"' + '0' * 64 + '"}\n```\n')),
                              ('not an object', text.replace(block, '```json\n[]\n```\n')),
                              ('unterminated', text.replace(block, '```json\n{}\n'))):
            with self.subTest(name=name):
                self.registry.write_bytes(content.encode('utf-8'))
                before = self.registry.read_bytes()
                refused = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
                self.assertEqual(refused.returncode, 1, refused.stderr)
                self.assertEqual(self.registry.read_bytes(), before)

    def test_refuses_a_registry_that_violates_the_provider_schema(self):
        block = '```json\n{}\n```'
        for name, pins in (('uppercase key', {PROVIDER: 'A' * 64}),
                           ('short key', {PROVIDER: '0' * 63}),
                           ('invalid id', {'Fixture': self.public_key})):
            with self.subTest(name=name):
                content = self.shipped.decode('utf-8').replace(block, '```json\n'
                                                              + json.dumps(pins) + '\n```')
                self.registry.write_bytes(content.encode('utf-8'))
                before = self.registry.read_bytes()
                refused = self.pin('set', '--provider', 'other', '--key', self.public_key)
                self.assertEqual(refused.returncode, 1, refused.stderr)
                self.assertIn('schema', refused.stderr)
                self.assertEqual(self.registry.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
