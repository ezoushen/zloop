"""Installing one pinned provider key into the registry the verifier reads."""
from concurrent.futures import ThreadPoolExecutor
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

    def cli(self, script, *args, env=None, timeout=10):
        return subprocess.run([sys.executable, str(self.plugin / 'scripts' / script), *map(str, args)], env=env or {},
                              capture_output=True, text=True, timeout=timeout)

    def pin(self, *args, env=None, timeout=10):
        return self.cli('attestation_pin.py', *args, env=env, timeout=timeout)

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
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o644)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        cleared = self.pin('clear', '--provider', PROVIDER)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(self.registry.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o644)

    def test_concurrent_installs_share_one_lock_across_temp_dirs(self):
        temp_dirs = [self.root / name for name in ('temp-a', 'temp-b')]
        for temp_dir in temp_dirs:
            temp_dir.mkdir()
        pins = {f'provider-{index}': f'{index:064x}' for index in range(8)}
        with ThreadPoolExecutor(max_workers=len(pins)) as pool:
            # The lock serializes these, so the queue's tail waits on every predecessor: one
            # install costs seconds on a slow host, and eight exceed the default budget.
            installs = [pool.submit(self.pin, 'set', '--provider', provider, '--key', key,
                                    env={'TMPDIR': str(temp_dirs[index % 2])}, timeout=120)
                        for index, (provider, key) in enumerate(pins.items())]
        for install in installs:
            result = install.result()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.blocks()[0]), pins)
        for temp_dir in temp_dirs:
            self.assertEqual(list(temp_dir.iterdir()), [])

    def test_replacing_a_pin_preserves_the_registry_mode(self):
        installed = self.pin('set', '--provider', PROVIDER, '--key', '0' * 64)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.registry.chmod(0o640)
        replaced = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, '--replace')
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o640)

    def test_accepts_crlf_and_preserves_line_endings(self):
        original = self.shipped.replace(b'\n', b'\r\n')
        self.registry.write_bytes(original)
        verified = self.providers()
        self.assertEqual(verified.returncode, 0, verified.stderr)
        installed = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        body = json.dumps({PROVIDER: self.public_key}, indent=2).replace('\n', '\r\n').encode() + b'\r\n'
        self.assertEqual(self.registry.read_bytes(), original.replace(b'{}\r\n', body))
        verified = self.providers()
        self.assertEqual((verified.returncode, json.loads(verified.stdout)), (0, [PROVIDER]), verified.stderr)
        cleared = self.pin('clear', '--provider', PROVIDER)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(self.registry.read_bytes(), original)

    def test_installs_through_a_registry_symlink(self):
        target = self.root / 'provider-pins.md'
        self.registry.rename(target)
        self.addCleanup(self.registry.unlink)
        self.registry.symlink_to(target)
        installed = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertTrue(self.registry.is_symlink())
        self.assertEqual(self.registry.readlink(), target)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        self.assertTrue(target.with_name(target.name + '.lock').is_file())

    def test_registry_override_reads_and_writes_outside_the_checkout(self):
        deployed = self.root / 'deploy' / 'attestation-providers.md'
        deployed.parent.mkdir()
        deployed.write_bytes(self.shipped)
        env = {'ZLOOP_ATTESTATION_REGISTRY': str(deployed)}
        installed = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, env=env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(json.loads(installed.stdout)['registry'], str(deployed))
        self.assertEqual(self.registry.read_bytes(), self.shipped)
        listed = self.cli('human_intent.py', 'providers', '--check', env=env)
        self.assertEqual((listed.returncode, json.loads(listed.stdout)), (0, [PROVIDER]), listed.stderr)
        cleared = self.pin('clear', '--provider', PROVIDER, env=env)
        self.assertEqual(cleared.returncode, 0, cleared.stderr)
        self.assertEqual(deployed.read_bytes(), self.shipped)

    def test_registry_override_with_a_missing_parent_fails_naming_the_path(self):
        deployed = self.root / 'absent' / 'attestation-providers.md'
        env = {'ZLOOP_ATTESTATION_REGISTRY': str(deployed)}
        refused = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, env=env)
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn(str(deployed), refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)
        self.assertFalse(deployed.parent.exists())
        self.assertEqual(self.registry.read_bytes(), self.shipped)

    def test_registry_override_through_a_symlink_into_a_missing_directory_fails_naming_the_target(self):
        link = self.root / 'pins.md'
        target = self.root / 'absent' / 'attestation-providers.md'
        link.symlink_to(target)
        env = {'ZLOOP_ATTESTATION_REGISTRY': str(link)}
        refused = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, env=env)
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn(f'attestation registry {target} has no parent directory {target.parent}', refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)
        self.assertFalse(target.parent.exists())
        self.assertEqual(self.registry.read_bytes(), self.shipped)

    def test_reinstalling_the_same_key_writes_nothing(self):
        self.assertEqual(self.pin('set', '--provider', PROVIDER, '--key', self.public_key).returncode, 0)
        before = self.registry.read_bytes()
        before_stat = self.registry.stat()
        again = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(self.registry.read_bytes(), before)
        after_stat = self.registry.stat()
        self.assertEqual((after_stat.st_ino, after_stat.st_mtime_ns), (before_stat.st_ino, before_stat.st_mtime_ns))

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
        self.assertEqual(refused.stderr.strip(), f'{PROVIDER} is already pinned; pass --replace to install a different key')
        self.assertEqual(self.registry.read_bytes(), before)
        replaced = self.pin('set', '--provider', PROVIDER, '--key', self.public_key, '--replace')
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertEqual(json.loads(self.blocks()[0]), {PROVIDER: self.public_key})
        before = self.registry.read_bytes()
        missing = self.pin('clear', '--provider', 'unpinned')
        self.assertEqual(missing.returncode, 1, missing.stderr)
        self.assertEqual(missing.stderr.strip(), 'unpinned is not pinned')
        self.assertEqual(self.registry.read_bytes(), before)

    def test_refuses_a_registry_that_is_not_exactly_one_block(self):
        text = self.shipped.decode('utf-8')
        block = '```json\n{}\n```\n'
        fence_error = 'the registry must hold exactly one fenced json block'
        object_error = 'the registry json block is not one valid object'
        for name, content, error in (('no block', text.replace(block, ''), fence_error),
                                     ('two blocks', text + '\n' + block, fence_error),
                                     ('invalid json', text.replace(block, '```json\n{,\n```\n'), object_error),
                                     ('duplicate key', text.replace(block, '```json\n{"fixture":"' + '0' * 64
                                                                     + '","fixture":"' + '0' * 64 + '"}\n```\n'),
                                      object_error),
                                     ('not an object', text.replace(block, '```json\n[]\n```\n'), object_error),
                                     ('unterminated', '```json\n{}\n', fence_error)):
            with self.subTest(name=name):
                self.registry.write_bytes(content.encode('utf-8'))
                before = self.registry.read_bytes()
                refused = self.pin('set', '--provider', PROVIDER, '--key', self.public_key)
                self.assertEqual(refused.returncode, 1, refused.stderr)
                self.assertEqual(refused.stderr.strip(), error)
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
