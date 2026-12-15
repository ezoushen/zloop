"""Instruction v2 wire format. No policy or executed actions."""
from base64 import urlsafe_b64encode, b64decode
from hashlib import sha256
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
import rfc8785


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), 'duplicate key')
    return result


def _reject(value):
    raise ValueError('invalid number')


def parse(raw):
    data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique, parse_float=_reject, parse_constant=_reject)
    rfc8785.dumps(data)  # Reject lone surrogates and unsafe integers even inside params.
    return data


def _schema(name):
    return parse((Path(__file__).resolve().parents[1] / 'schemas' / f'{name}.schema.json').read_bytes())


INSTRUCTION = Draft202012Validator(_schema('instruction'))
_REGISTRY = Registry().with_resource(INSTRUCTION.schema['$id'], Resource.from_contents(INSTRUCTION.schema))
ENVELOPE = Draft202012Validator(_schema('envelope'), registry=_REGISTRY)


def encode(raw):
    return urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def decode(text):
    raw = b64decode(text + '=' * (-len(text) % 4), altchars=b'-_', validate=True)
    require(encode(raw) == text, 'noncanonical base64url')
    return raw


def message(domain, value):
    return domain.encode('ascii') + b'\0' + rfc8785.dumps(value)


def digest(instruction):
    body = {k: v for k, v in instruction.items() if k != 'digest'}
    return sha256(message('instruction/v2', body)).hexdigest()


def validate(instruction):
    require(INSTRUCTION.is_valid(instruction), 'invalid instruction')
    require(len(rfc8785.dumps(instruction)) <= 262144, 'instruction exceeds signer limit')
    require(instruction['digest'] == digest(instruction), 'digest mismatch')
    require(0 < instruction['expiresAt'] - instruction['issuedAt'] <= 300, 'invalid validity interval')


def challenge(approval):
    context = {k: v for k, v in approval.items() if k not in ('approvedAt', 'uv', 'assertionSha256')}
    return sha256(message('instruction/uv/v2', context)).digest()
