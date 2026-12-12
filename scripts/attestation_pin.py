#!/usr/bin/env python3
"""Install or remove one pinned provider key in the attestation provider registry.

usage: attestation_pin.py set --provider <id> --key <64 lowercase hex> [--replace]
       attestation_pin.py clear --provider <id>

The installed registry runtime/resources/attestation-providers.md holds one fenced
JSON block mapping provider IDs to raw Ed25519 public keys. `set` writes exactly the
pin you pass and `clear` removes one, keeping every byte outside that block as it
was. The resulting registry is validated against
schemas/attestation-providers.schema.json before the file is replaced whole, so an
interrupted or refused install leaves the old pins. Replacement preserves the
registry's mode. Edits acquire a persistent sibling lock at the resolved path.

The deployment supplies both values; this command names no chat product. `set`
refuses a key that is not 64 lowercase hex digits, a provider ID outside
`^[a-z0-9][a-z0-9_-]{0,63}$`, a registry that is not exactly one JSON block, and a
different key already pinned unless you pass --replace. Reinstalling the same key
changes nothing and exits 0. `clear` refuses a provider that is not pinned. A
refused command exits 1 and leaves the registry bytes unchanged.

Prints JSON {"provider", "registry", "pins"}.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import human_intent  # noqa: E402
import state_files  # noqa: E402

PROVIDER_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
KEY = re.compile(r'[0-9a-f]{64}')
# One fenced block; the JSON body is group 1, including its trailing newline.
BLOCK = re.compile(rb'^```json\r?\n(.*?)^```\r?$', re.M | re.S)


def validate(pins):
    """Refuse anything the verifier would refuse to load."""
    try:
        human_intent.validate_schema(pins, 'attestation-providers')
    except ImportError:
        raise ValueError('attestation provider schema validation is unavailable') from None
    except ValueError:
        raise ValueError('the registry does not match attestation-providers.schema.json') from None


def read_registry(path):
    """The registry bytes, its pins and the JSON block span, refusing anything but exactly one valid block."""
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ValueError(f'cannot read the attestation provider registry: {error.strerror}') from None
    blocks = list(BLOCK.finditer(raw))
    if len(blocks) != 1:
        raise ValueError('the registry must hold exactly one fenced json block')
    try:
        pins = json.loads(blocks[0].group(1).decode('utf-8'), object_pairs_hook=human_intent.unique_object)
    except (UnicodeDecodeError, ValueError):
        raise ValueError('the registry json block is not one valid object') from None
    if not isinstance(pins, dict):
        raise ValueError('the registry json block is not one valid object')
    validate(pins)
    return raw, pins, blocks[0].span(1)


def check_provider(provider):
    if not PROVIDER_ID.fullmatch(provider):
        raise ValueError('the provider ID must match ^[a-z0-9][a-z0-9_-]{0,63}$')


def check_key(key):
    if not KEY.fullmatch(key):
        raise ValueError('the key must be exactly 64 lowercase hex digits')


def replace_block(path, raw, pins, span):
    """Rewrite only the JSON block: bytes outside it are the caller's, unchanged."""
    start, end = span
    body = json.dumps(pins, indent=2, sort_keys=True).encode('utf-8') + b'\n'
    if raw.endswith(b'\r\n', 0, start):
        body = body.replace(b'\n', b'\r\n')
    data = raw[:start] + body + raw[end:]
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def install(path, provider, key, replace):
    """Pin one provider key, or leave the registry untouched and refuse."""
    check_provider(provider)
    check_key(key)
    path = path.resolve()
    with state_files.locked(path):
        raw, pins, span = read_registry(path)
        pinned = pins.get(provider)
        if pinned == key:
            return pins
        if pinned is not None and not replace:
            raise ValueError(f'{provider} is already pinned; pass --replace to install a different key')
        pins[provider] = key
        validate(pins)
        replace_block(path, raw, pins, span)
    return pins


def clear(path, provider):
    """Remove one pinned provider key, or leave the registry untouched and refuse."""
    check_provider(provider)
    path = path.resolve()
    with state_files.locked(path):
        raw, pins, span = read_registry(path)
        if provider not in pins:
            raise ValueError(f'{provider} is not pinned')
        del pins[provider]
        validate(pins)
        replace_block(path, raw, pins, span)
    return pins


def main():
    parser = argparse.ArgumentParser(description='Install or remove a pinned attestation provider key.')
    verbs = parser.add_subparsers(dest='command', required=True)
    pin = verbs.add_parser('set', help='pin one provider key')
    pin.add_argument('--provider', required=True)
    pin.add_argument('--key', required=True)
    pin.add_argument('--replace', action='store_true', help='install a different key over an existing pin')
    unpin = verbs.add_parser('clear', help='remove one provider pin')
    unpin.add_argument('--provider', required=True)
    args = parser.parse_args()
    # install() and clear() resolve before locking, so the precondition must judge the path they will write.
    registry = human_intent.PROVIDER_REGISTRY.resolve()
    if not registry.parent.is_dir():
        parser.exit(1, f'attestation registry {registry} has no parent directory {registry.parent}; '
                       'create it or point ZLOOP_ATTESTATION_REGISTRY at an existing directory\n')
    try:
        pins = (install(registry, args.provider, args.key, args.replace) if args.command == 'set'
                else clear(registry, args.provider))
        print(json.dumps({'provider': args.provider, 'registry': str(registry), 'pins': sorted(pins)}, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
