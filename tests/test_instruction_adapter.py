"""Synthetic WebAuthn ceremony through the zloop policy and single-use dispatch boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import cbor2
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
import rfc8785
from webauthn.helpers.exceptions import WebAuthnException

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import instruction_adapter as adapter
import instruction_policy as policy
import instruction_receiver as receiver
from instruction_v2 import challenge, digest, encode, message, parse
from instruction_verify import verify

FIXTURE = Path(__file__).parent / 'fixtures/instruction-v2/reinstall.json'
pack = rfc8785.dumps


class Adapter(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / 'ledger'
        adapter.initialize(self.db)
        self.now = int(time.time())
        self.signer = ed25519.Ed25519PrivateKey.generate()
        self.key = ec.generate_private_key(ec.SECP256R1())
        point = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, 'big'), -3: point.y.to_bytes(32, 'big')})
        data = parse(FIXTURE.read_bytes())
        self.item = data['instruction']
        self.item.update(issuedAt=self.now - 1, expiresAt=self.now + 299)
        self.ctx = data['context']
        self.ctx.update(keySha256=sha256(cose).hexdigest())
        self.pins = {k: self.ctx[k] for k in ('audience', 'installationId', 'ownerId', 'credentialId',
                                              'origin', 'rpId', 'signerId')}
        self.pins.update(active=True, public=encode(self.signer.public_key().public_bytes_raw()),
                         cose=encode(cose), counter=0, roles=['admin'])
        self.plan = deepcopy({k: self.item[k] for k in ('text', 'params')})
        self.calls = []
        self.env = self.sign()

    def sign(self, flags=5, rp='example.test', count=0, **client_changes):
        self.item['digest'] = digest(self.item)
        ctx = dict(self.ctx, digest=self.item['digest'], nonce=self.item['nonce'])
        client = pack(dict(type='webauthn.get', origin=ctx['origin'], challenge=encode(challenge(ctx)),
                           crossOrigin=False) | client_changes)
        auth = sha256(rp.encode()).digest() + bytes([flags]) + count.to_bytes(4, 'big')
        sig = self.key.sign(auth + sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        raw = pack(dict(id=ctx['credentialId'], rawId=ctx['credentialId'], type='public-key',
                        response=dict(clientDataJSON=encode(client), authenticatorData=encode(auth),
                                      signature=encode(sig), userHandle=ctx['ownerId'])))
        approval = dict(ctx, approvedAt=self.now, uv=True, assertionSha256=sha256(raw).hexdigest())
        return dict(version=2, approval=approval, assertion=encode(raw), instruction=deepcopy(self.item),
                    seal=encode(self.signer.sign(message('instruction/seal/v2', approval))))

    def consume(self, query):
        self.calls.append('consume')
        receipt = dict(query, receiptId='ef'*32, consumedAt=self.now, status='spent')
        self.signed = dict(receipt=receipt, seal=encode(self.signer.sign(message('instruction/receipt/v2', receipt))))
        return pack(self.signed)

    def run_once(self, **options):
        args = dict(path=self.db, raw=pack(self.env), pairing=lambda: deepcopy(self.pins),
                    current_plan=lambda: self.plan, consume=self.consume,
                    execute=lambda params: self.calls.append('execute') or True, clock=lambda: self.now)
        return adapter.dispatch(**(args | options))

    def stages(self):
        with closing(adapter.connect(self.db)) as db:
            return [r[0] for r in db.execute('SELECT event FROM audit ORDER BY rowid')]

    def test_cli_then_dispatch_then_replay(self):
        self.check_cli_replay()

    def test_cli_replay_with_advancing_counter(self):
        self.env = self.sign(count=2)
        self.check_cli_replay()

    def check_cli_replay(self):
        command = [sys.executable, adapter.__file__, 'verify', '--ledger', str(self.db)]
        for name, data in [('envelope', self.env), ('pins', self.pins), ('plan', self.plan)]:
            path = self.root / name
            path.write_bytes(pack(data))
            command.extend(['--' + name, str(path)])
        self.assertFalse(parse(subprocess.check_output(command))['executionAuthorized'])
        self.assertEqual(self.stages(), [])
        self.run_once()
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, 1)
        report = parse(result.stdout)
        self.assertIs(report['spent'], True)
        self.assertIs(report['proofValid'], True)
        self.assertIs(report['executionAuthorized'], False)
        with self.assertRaises((ValueError, WebAuthnException)):
            self.run_once()
        self.assertEqual(self.calls, ['consume', 'execute'])
        self.assertEqual(self.stages(), ['uncertain', 'consumed', 'executing', 'succeeded'])

    def test_bad_credentials_and_seal(self):
        for key in ('public', 'signerId', 'ownerId', 'credentialId', 'rpId', 'origin', 'audience',
                    'installationId', 'cose', 'active'):
            with self.subTest(key=key), self.assertRaises((ValueError, InvalidSignature)):
                verify(self.env, self.pins | {key: encode(bytes(32))}, self.now, 0)
        for env in (self.sign(flags=1), self.sign(flags=4), self.sign(rp='other.test'),
                    self.sign(origin='https://other.test'), self.sign(crossOrigin=True),
                    self.sign(challenge='AQID'), self.env | {'assertion': 'AQID'},
                    self.env | {'seal': encode(bytes(64))}, self.env | {'version': 1},
                    self.env | {'approval': self.env['approval'] | {'uv': False}}):
            with self.assertRaises((ValueError, InvalidSignature, WebAuthnException)):
                self.run_once(raw=pack(env))
        self.assertFalse(self.calls)

    def test_expiry_and_clock_rollback(self):
        for moment in (self.now - 1, self.now + 299):
            with self.assertRaises(ValueError):
                self.run_once(clock=lambda: moment)
        self.run_once(clock=lambda: self.now + 1)
        with self.assertRaisesRegex(ValueError, 'clock moved backwards'):
            self.run_once()

    def test_counter(self):
        self.run_once(raw=pack(self.sign(count=2)))
        self.item['nonce'] = 'ab' * 31 + '01'
        self.ctx['requestId'] = 'ba' * 32
        with self.assertRaises(WebAuthnException):
            self.run_once(raw=pack(self.sign(count=1)))

    def test_policy_refusal_does_not_advance_clock_or_write(self):
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        for pins, plan in ((self.pins | {'roles': ['reader']}, self.plan),
                           (self.pins, self.plan | {'text': 'different plan'})):
            with self.assertRaisesRegex(ValueError, 'profile denied|current plan mismatch'):
                self.run_once(pairing=lambda: pins, current_plan=lambda: plan, clock=lambda: self.now + 60)
            self.assertEqual(self.calls, [])
            self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)
            with closing(adapter.connect(self.db)) as db:
                self.assertEqual(db.execute('SELECT * FROM claims').fetchall(), [])
                self.assertEqual(db.execute('SELECT * FROM audit').fetchall(), [])
        self.run_once()
        self.assertEqual(self.calls, ['consume', 'execute'])

    def test_legacy_denials_do_not_set_clock_boundary(self):
        with closing(adapter.connect(self.db)) as db, db:
            adapter.record(db, self.now + 60, None, 'denied')
        self.run_once()
        self.assertEqual(self.calls, ['consume', 'execute'])
        self.assertEqual(self.stages()[0], 'denied')

    def test_policy(self):
        self.pins['roles'] = ['reader']
        with self.assertRaises(ValueError):
            self.run_once()
        self.pins['roles'] = ['admin', 'reader']
        for patch in ({'profile': 'zloop.merge/1'}, {'profile': 'zloop.deploy/1'}, {'profile': 'unknown'},
                      {'target': '/other'}, {'exclude': []}, {'allow': ['shell']}, {'dependencies': {}}):
            item = self.item | {'params': self.item['params'] | patch}
            with self.assertRaises(ValueError):
                policy.check(item, self.pins, dict(text=item['text'], params=item['params']))
        self.item['params'] = dict(profile='zloop.read/1', resource='fixture', revisionSha256='af'*32)
        self.item['text'] = 'Read fixture'
        self.env = self.sign()
        with self.assertRaises(ValueError):
            self.run_once()
        self.plan = {k: self.item[k] for k in ('text', 'params')}
        self.run_once()
        self.assertEqual(self.calls, ['consume', 'execute'])

    def test_ambiguous_consume_never_retries(self):
        def lost(query):
            self.consume(query)
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.run_once(consume=lost)
        self.ctx['requestId'] = '00'*32
        with self.assertRaises(ValueError):
            self.run_once(raw=pack(self.sign()))
        self.assertEqual(self.calls, ['consume'])
        self.assertEqual(self.stages(), ['uncertain'])

    def test_signed_malformed_timestamp_is_not_consumed(self):
        for timestamp in (str(self.now), True):
            with self.subTest(timestamp=timestamp):
                self.ctx['requestId'] = self.item['nonce'] = sha256(pack(timestamp)).hexdigest()

                def malformed(query):
                    receipt = dict(query, receiptId='ef'*32, consumedAt=timestamp, status='spent')
                    seal = self.signer.sign(message('instruction/receipt/v2', receipt))
                    return pack(dict(receipt=receipt, seal=encode(seal)))

                with self.assertRaises(ValueError):
                    self.run_once(raw=pack(self.sign()), consume=malformed)
                with closing(adapter.connect(self.db)) as db:
                    rid = self.ctx['requestId']
                    self.assertEqual(db.execute('SELECT stage FROM claims WHERE rid=?', (rid,)).fetchone(),
                                     ('uncertain',))
                    self.assertEqual(db.execute('SELECT event FROM audit WHERE rid=?', (rid,)).fetchall(),
                                     [('uncertain',)])
        self.assertFalse(self.calls)

    def test_wrong_receipt(self):
        with self.assertRaises(ValueError):
            self.run_once(consume=lambda q: self.consume(q | {'nonce': 'ef'*32}))
        self.assertEqual(self.calls, ['consume'])
        self.assertEqual(self.stages(), ['uncertain'])

    def check_refusal(self, reason, *, after_executing=False):
        rid = self.ctx['requestId']
        with closing(adapter.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT rid, stage FROM claims').fetchall(), [(rid, 'refused')])
            rows = db.execute('SELECT event, details FROM audit WHERE rid=? ORDER BY rowid', (rid,)).fetchall()
        expected = ['uncertain', 'consumed'] + (['executing'] if after_executing else []) + ['refused']
        self.assertEqual([event for event, _ in rows], expected)
        self.assertEqual(parse(rows[1][1].encode())['signedReceipt'], self.signed)
        self.assertEqual(parse(rows[-1][1].encode())['reason'], reason)
        self.pins['active'] = True
        self.plan['params'] = self.item['params']
        if reason == 'validity':
            self.now = self.item['expiresAt']
            self.item.update(issuedAt=self.now, expiresAt=self.now + 300)
            self.ctx['requestId'] = 'fa'*32
            self.env = self.sign()
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.run_once()
        self.assertEqual(self.calls, ['consume'])

    def test_drift_after_consume(self):
        def drift(query):
            self.plan['params']['beforeSha256'] = 'aa'*32
            return self.consume(query)

        with self.assertRaises(ValueError):
            self.run_once(consume=drift)
        self.check_refusal('policy')

    def test_execution_failure(self):
        def fail(params):
            raise OSError

        with self.assertRaises(OSError):
            self.run_once(execute=fail)
        self.assertEqual(self.stages()[-1], 'recovery_required')
        with self.assertRaises(ValueError):
            self.run_once()

    def test_false_result_is_reported_as_failed(self):
        statuses = []

        def outcome(body):
            statuses.append(body['status'])
            return pack({'status': body['status']})

        self.assertFalse(self.run_once(execute=lambda _: False, outcome=outcome))
        self.assertEqual(statuses, ['FAILED'])
        self.assertEqual(self.stages()[-1], 'failed')

    def test_revocation_in_flight(self):
        def revoke(query):
            self.pins['active'] = False
            return self.consume(query)

        with self.assertRaises(ValueError):
            self.run_once(consume=revoke, pairing=lambda: self.pins)
        self.check_refusal('pairing')

    def test_rollback_from_validated_claim_time(self):
        moments = iter([self.now, self.now + 1] + [self.now] * 4)
        with self.assertRaisesRegex(ValueError, 'clock moved backwards'):
            self.run_once(clock=lambda: next(moments))
        self.assertEqual(self.calls, ['consume'])
        with closing(adapter.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT at FROM audit WHERE event='uncertain'").fetchone(),
                             (self.now + 1,))
        self.check_refusal('validity')

    def test_expiry_during_consume(self):
        moments = iter([self.now, self.now])
        with self.assertRaises(ValueError):
            self.run_once(clock=lambda: next(moments, self.item['expiresAt']))
        self.check_refusal('validity')

    def test_expiry_after_executing_is_a_known_refusal(self):
        self.check_final_clock(self.item['expiresAt'])

    def test_rollback_after_executing_is_a_known_refusal(self):
        self.check_final_clock(self.now - 1)

    def check_final_clock(self, changed_time):
        statuses = []

        def clock():
            return changed_time if self.stages()[-1:] == ['executing'] else self.now

        def outcome(body):
            statuses.append(body['status'])
            return pack({'status': body['status']})

        with self.assertRaises(ValueError):
            self.run_once(clock=clock, outcome=outcome)
        self.check_refusal('validity', after_executing=True)
        self.assertEqual(statuses, ['FAILED'])

    def test_interrupted_provisioning_retries_without_overwriting_claims(self):
        path = self.root / 'new'
        with patch.object(adapter, 'connect', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                adapter.initialize(path)
        self.assertFalse(path.exists())
        with patch.object(adapter.os, 'link', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                adapter.initialize(path)
        self.assertFalse(path.exists())
        adapter.initialize(path)
        self.run_once(path=path)
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            adapter.initialize(path)
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'already claimed'):
            self.run_once(path=path)
        self.assertEqual(self.calls, ['consume', 'execute'])

    def test_ledger_rollback_on_missing_audit(self):
        with closing(adapter.connect(self.db)) as db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON audit WHEN NEW.event='uncertain' "
                       "BEGIN SELECT RAISE(ABORT, 'audit failure'); END")
        with self.assertRaises(adapter.sqlite3.IntegrityError):
            self.run_once()
        with closing(adapter.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM claims').fetchone()[0], 0)
        self.assertFalse(self.calls)

    def test_receiver_checks_requested_id_and_outcome(self):
        def call(rid, operation, body=None):
            if operation == 'proof':
                self.calls.append(operation)
                return pack(self.env)
            if operation == 'consume':
                return self.consume(body)
            self.calls.append(operation)
            self.assertEqual(body['receiptId'], 'ef'*32)
            return pack({'status': body['status']})

        args = (call, self.db, lambda: self.pins, lambda: self.plan, lambda _: True)
        with self.assertRaisesRegex(ValueError, 'wrong request id'):
            receiver.receive('00'*32, *args)
        self.assertTrue(receiver.receive(self.ctx['requestId'], *args))
        self.assertEqual(self.calls, ['proof', 'proof', 'consume', 'outcome'])

    def test_ambiguous_executor_is_not_success(self):
        with self.assertRaisesRegex(ValueError, 'ambiguous executor result'):
            self.run_once(execute=lambda _: None)
        self.assertEqual(self.stages()[-1], 'recovery_required')

    def test_racing_claims(self):
        def attempt(_):
            try:
                self.run_once()
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(8))), 1)
        self.assertEqual(self.calls, ['consume', 'execute'])


if __name__ == '__main__':
    unittest.main()
