"""Receiver-side Instruction v2 adapter. Only the trusted host can supply consume and execute."""
import argparse
from contextlib import closing
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from webauthn.helpers.exceptions import WebAuthnException

import instruction_policy
from instruction_v2 import decode, message, parse, require
from instruction_verify import verify


INSERT_CLAIM = 'INSERT INTO claims (rid,audience,nonce,digest,credential,counter,stage)'
INSERT_AUDIT = 'INSERT INTO audit (at,rid,event,details)'


def initialize(path):
    """Provision once in a protected directory, outside the plugin and checkout."""
    if path.exists():
        raise FileExistsError(path)
    # Publish the complete schema without replacing a concurrent initializer's ledger.
    with tempfile.NamedTemporaryFile(dir=path.parent) as pending:
        with closing(connect(Path(pending.name))) as db:
            db.executescript("""
                BEGIN;
                CREATE TABLE claims (
                    rid TEXT PRIMARY KEY, audience TEXT, nonce TEXT, digest TEXT, credential TEXT,
                    counter INTEGER, stage TEXT, UNIQUE(audience, nonce)
                );
                CREATE TABLE audit (at INTEGER, rid TEXT, event TEXT, details TEXT);
                COMMIT;
            """)
        path.with_name(path.name + '.lock').touch(mode=0o600, exist_ok=True)
        os.link(pending.name, path)


def connect(path):
    db = sqlite3.connect(path.absolute().as_uri() + '?mode=rw', uri=True)
    db.execute('PRAGMA synchronous=FULL')
    return db


def record(db, now, rid, event, **details):
    db.execute(INSERT_AUDIT + ' VALUES (?,?,?,?)', (now, rid, event, json.dumps(details, sort_keys=True)))


def inspect(db, envelope, pins, now, *, offline=False):
    # Historical proofs must still pass signature and pairing checks, without competing with their own counter.
    count = 0
    if not offline:
        count = db.execute('SELECT max(counter) FROM claims WHERE credential=?', (pins['credentialId'],)).fetchone()[0]
    new_count = verify(envelope, pins, now, count or 0)
    item = envelope['instruction']
    rid = envelope['approval']['requestId']
    spent = db.execute('SELECT stage FROM claims WHERE rid=? OR (audience=? AND nonce=?)',
                       (rid, item['audience'], item['nonce'])).fetchone()
    return new_count, spent is not None


def transition(db, rid, now, before, after, **details):
    with db:
        require(db.execute('UPDATE claims SET stage=? WHERE rid=? AND stage=?',
                           (after, rid, before)).rowcount == 1, 'invalid transition')
        record(db, now, rid, after, **details)


def dispatch(path, raw, pairing, current_plan, consume, execute, clock=time.time, *, outcome=None):
    """Serialize this receiver. The host excludes external target writers during dispatch."""
    with path.with_name(path.name + '.lock').open('rb') as lock, closing(connect(path)) as db:
        fcntl.flock(lock, fcntl.LOCK_EX)
        envelope = parse(raw)
        item, approval = envelope['instruction'], envelope['approval']
        pins = deepcopy(pairing())
        with db:
            db.execute('BEGIN IMMEDIATE')
            now = int(clock())
            previous = db.execute("SELECT max(at) FROM audit WHERE event != 'denied'").fetchone()[0]
            require(previous is None or previous <= now, 'clock moved backwards')
            rid = approval['requestId']
            require(db.execute('SELECT 1 FROM claims WHERE rid=?', (rid,)).fetchone() is None,
                    'already claimed')
            count, spent = inspect(db, envelope, pins, now)
            instruction_policy.check(item, pins, current_plan())
            require(not spent, 'already claimed')
            claimed_at = int(clock())
            require(now <= claimed_at < item['expiresAt'], 'expired before claim')
            db.execute(INSERT_CLAIM + ' VALUES (?,?,?,?,?,?,?)',
                       (rid, item['audience'], item['nonce'], item['digest'], pins['credentialId'],
                        count, 'uncertain'))
            record(db, claimed_at, rid, 'uncertain', digest=item['digest'], audience=item['audience'],
                   proposer=item['proposer'], approvedAt=approval['approvedAt'], owner=pins['ownerId'],
                   keyId=pins['signerId'], credentialHash=approval['keySha256'], policy=1,
                   before=item['params'].get('beforeSha256'))

        query = dict(requestId=rid, digest=item['digest'], audience=item['audience'], nonce=item['nonce'])
        signed = parse(consume(dict(query)))
        require(set(signed) == {'receipt', 'seal'}, 'invalid signed receipt')
        receipt = signed['receipt']
        seal = decode(signed['seal'])
        signer = Ed25519PublicKey.from_public_bytes(decode(pins['public']))
        signer.verify(seal, message('instruction/receipt/v2', receipt))
        require(receipt == dict(query, status='spent', consumedAt=receipt['consumedAt'],
                                receiptId=receipt['receiptId']), 'wrong receipt')
        require(re.fullmatch('[0-9a-f]{64}', receipt['receiptId']), 'invalid receipt id')
        require(type(receipt['consumedAt']) is int, 'invalid receipt timestamp')
        now = int(clock())
        transition(db, rid, now, 'uncertain', 'consumed', signedReceipt=signed)
        reason = 'pairing'
        try:
            require(pairing() == pins, 'pairing changed')
            reason = 'policy'
            instruction_policy.check(item, pins, current_plan())
            reason = 'validity'
            checked_at = int(clock())
            require(checked_at >= now >= claimed_at, 'clock moved backwards')
            require(approval['approvedAt'] <= receipt['consumedAt'] <= checked_at < item['expiresAt'],
                    'stale receipt')
        except Exception:
            transition(db, rid, int(clock()), 'consumed', 'refused', reason=reason)
            raise
        transition(db, rid, checked_at, 'consumed', 'executing')
        outcome_data = dict(query, receiptId=receipt['receiptId'])
        started_at = int(clock())
        if not checked_at <= started_at < item['expiresAt']:
            transition(db, rid, started_at, 'executing', 'refused', reason='validity')
            if outcome:
                outcome(dict(outcome_data, status='FAILED'))
            raise ValueError('invalid time before execution')
        try:
            result = execute(item['params'])
            after_hash = isinstance(result, str) and re.fullmatch('[0-9a-f]{64}', result)
            require(type(result) is bool or after_hash, 'ambiguous executor result')
        except Exception:
            transition(db, rid, int(clock()), 'executing', 'recovery_required')
            if outcome:
                outcome(dict(outcome_data, status='UNKNOWN'))
            raise
        status = 'FAILED' if result is False else 'EXECUTED'
        transition(db, rid, int(clock()), 'executing', 'failed' if result is False else 'succeeded',
                   afterSha256=result if after_hash else None)
        if outcome:
            require(parse(outcome(dict(outcome_data, status=status))) == {'status': status},
                    'outcome not acknowledged')
        return result


def rejection(error):
    if isinstance(error, instruction_policy.Denied):
        return 'POLICY_DENIED'
    if isinstance(error, (OSError, sqlite3.Error)):
        return 'UNAVAILABLE'
    return {'already claimed': 'SPENT', 'outside validity interval': 'EXPIRED',
            'expired before claim': 'EXPIRED', 'invalid time before execution': 'EXPIRED',
            'stale receipt': 'EXPIRED'}.get(str(error), 'PROOF_INVALID')


def main():
    parser = argparse.ArgumentParser(description='Offline diagnostics only. Never authorizes execution.')
    parser.add_argument('command', choices=['verify'])
    for name in ('envelope', 'pins', 'plan', 'ledger'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    report = dict(proofValid=False, policyAllowed=False, spent=None, onlineStatus='unchecked', executionAuthorized=False)
    try:
        envelope = parse(args.envelope.read_bytes())
        pins = parse(args.pins.read_bytes())
        plan = parse(args.plan.read_bytes())
        with closing(connect(args.ledger)) as db:
            _, spent = inspect(db, envelope, pins, int(time.time()), offline=True)
        report.update(proofValid=True, spent=spent, **{key: envelope['approval'][key] for key in
                      ('digest', 'audience', 'proposer', 'requestId', 'approvedAt', 'ownerId', 'signerId')})
        instruction_policy.check(envelope['instruction'], pins, plan)
        report['policyAllowed'] = True
        if spent:
            report['code'] = 'SPENT'
        print(json.dumps(report))
        return int(spent)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, InvalidSignature, WebAuthnException,
            sqlite3.Error, RecursionError) as error:
        report['code'] = rejection(error)
        print(json.dumps(report))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
