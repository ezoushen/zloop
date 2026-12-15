"""Host-wide stdio entry point for the paired Instruction receiver."""
import argparse
import asyncio
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import os
import pwd
from pathlib import Path
import re
import sqlite3
import ssl
import subprocess

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
import rfc8785
from webauthn.helpers.decode_credential_public_key import decode_credential_public_key
from webauthn.helpers.decoded_public_key_to_cryptography import decoded_public_key_to_cryptography

import instruction_adapter as adapter
from instruction_policy import Denied
from instruction_receiver import ProofDenied, receiver
from instruction_v2 import INSTRUCTION, decode, parse, require

ROOT = Path(__file__).resolve().parents[1]
VERSION = parse((ROOT / 'plugin.json').read_bytes())['version']
TOOLS = {'instruction_receive': 'Verify and dispatch a single signed instruction.',
         'instruction_status': 'Read one local claim without contacting the signer.',
         'instruction_list': 'Read the last 50 local claims for configured repositories.'}


def channel(config):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.minimum_version = ssl.TLSVersion.TLSv1_3
    tls.load_verify_locations(config['ca'])
    tls.load_cert_chain(config['cert'], config['key'], password=lambda: b'')
    require(re.fullmatch('[0-9a-f]{64}', config['serverPin']), 'invalid TLS pin')
    return receiver(config['host'], tls, config['serverPin'])


def channels(config):
    bindings = config['bindings']
    require(1 <= len(bindings) <= 8, 'invalid binding count')
    for audience, binding in bindings.items():
        credentials = binding if len(bindings) > 1 or 'cert' in binding else config
        yield audience, channel(dict(config, cert=credentials['cert'], key=credentials['key']))


def lookup(config, rid):
    match = None
    for audience, call in channels(config):
        try:
            raw = call(rid, 'proof')
        except ProofDenied:
            continue
        approval = parse(raw)['approval']
        if match or approval['requestId'] != rid or approval['audience'] != audience:
            return None
        match = audience, call, raw
    return match


def pairing(config, audience):
    binding = config['bindings'][audience]
    pins = parse(Path(binding['pins']).read_bytes())
    require(re.fullmatch(INSTRUCTION.schema['properties']['audience']['pattern'], audience), 'bad audience')
    parts = audience.split(':')
    require(parts[3] == config['installationId'] == pins['installationId'] and
            parts[5] == binding['repoId'] and audience == pins['audience'], 'wrong binding')
    require(all(isinstance(pins.get(k), str) and pins[k] for k in ('ownerId', 'signerId', 'origin', 'rpId'))
            and type(pins.get('counter')) is int and 0 <= pins['counter'] <= 0xffffffff
            and isinstance(pins.get('roles'), list) and all(isinstance(r, str) for r in pins['roles']),
            'invalid pairing fields')
    require(pins['active'] is True and len(decode(pins['public'])) == 32 and
            decode(pins['cose']) and decode(pins['credentialId']), 'invalid pins')
    decoded_public_key_to_cryptography(decode_credential_public_key(decode(pins['cose'])))
    return pins


def observed(binding):
    """Resolve only host-owned paths. Never run Git with a caller's index or worktree."""
    root = Path(binding['workspace'])

    def git(*args):
        return subprocess.check_output(['/usr/bin/git', '--no-replace-objects', '-C', str(root), *args],
                                       env={'PATH': '/usr/bin:/bin', 'HOME': pwd.getpwuid(os.geteuid()).pw_dir},
                                       stdin=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=10).decode().removesuffix('\n')

    try:
        if (str(root.resolve(strict=True)) != binding['workspace'] or
                git('rev-parse', '--show-toplevel') != str(root) or
                git('config', '--local', '--null', '--get-all', 'remote.origin.url') != binding['origin'] + '\0' or
                git('remote', 'get-url', '--all', 'origin') != binding['origin']):
            raise Denied('workspace mismatch')
        commit = git('rev-parse', '--verify', 'HEAD^{commit}')
        plan = parse(Path(binding['plan']).read_bytes())
        params = plan['params']
        if params['profile'] == 'zloop.read/2':
            resource = root / params['resource']
            if (not resource.is_relative_to(root) or resource.resolve(strict=True) != resource or
                    not resource.is_file() or Path(params['resource']).is_absolute()):
                raise Denied('invalid resource')
            params['revisionSha256'] = sha256(resource.read_bytes()).hexdigest()
        elif params['profile'] == 'zloop.plugin.install/2':
            driver = Path(binding['driver'])
            if not driver.is_absolute() or driver.resolve().is_relative_to(root):
                raise Denied('invalid driver')
            params = plan['params'] = parse(run_driver(driver, 'plan', b''))
            if params['profile'] != 'zloop.plugin.install/2':
                raise Denied('wrong driver profile')
            params['recipeSha256'] = sha256(driver.read_bytes()).hexdigest()
            params['tree'] = git('rev-parse', 'HEAD^{tree}')
        else:
            raise Denied('unsupported host profile')
        params.update(repo=binding['repo'], workspace=str(root), commit=commit)
        return plan
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        raise Denied('target unavailable') from error


def run_driver(driver, operation, data):
    return subprocess.check_output([str(driver), operation], input=data, cwd='/', timeout=300,
                                   env={'PATH': '/usr/bin:/bin'}, stderr=subprocess.DEVNULL)


def execute(binding, params):
    # dispatch rechecks the complete plan under lock before its final clock sample.
    # Never run another potentially blocking plan between that check and driver launch.
    if params['profile'] == 'zloop.read/2':
        return params['revisionSha256']
    return parse(run_driver(binding['driver'], 'execute', rfc8785.dumps(params)))


def claims(config, rid=None):
    audiences = tuple(config['bindings'])
    sql = 'SELECT rid, digest, stage FROM claims WHERE audience IN (' + ','.join('?' * len(audiences)) + ')'
    if rid:
        sql += ' AND rid=?'
        audiences += (rid,)
    uri = Path(config['ledger']).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return [dict(requestId=r, digest=d, status=s) for r, d, s in
                db.execute(sql + ' ORDER BY rowid DESC LIMIT 50', audiences)]


def invoke(path, name, args):
    if name not in TOOLS:
        return dict(code='UNKNOWN_TOOL')
    rid = args.get('requestId')
    listing = name == 'instruction_list'
    if set(args) != (set() if listing else {'requestId'}):
        return dict(code='INVALID_ARGUMENT')
    if not listing and (not isinstance(rid, str) or not re.fullmatch('[0-9a-f]{64}', rid)):
        return dict(code='INVALID_ARGUMENT')
    config = parse(path.read_bytes())
    # Filter before the list limit. Dispatch still revalidates the selected pairing under lock.
    active = {}
    pairing_error = None
    for audience, binding in config['bindings'].items():
        try:
            pairing(config, audience)
        except Exception as error:
            pairing_error = error
            continue
        active[audience] = binding
    scoped = dict(config, bindings=active)
    if len(config['bindings']) > 1:
        # Filtering must never enable the single-repository TLS credential fallback.
        scoped.pop('cert', None)
        scoped.pop('key', None)
    rows = claims(scoped, rid)
    if listing:
        return dict(claims=rows)
    if name == 'instruction_status':
        return rows[0] if rows else dict(code='NOT_FOUND_OR_DENIED')
    if rows:
        return dict(rows[0], code='SPENT')
    if not active and pairing_error:
        raise pairing_error
    match = lookup(scoped, rid)
    if not match:
        # The signer may have spent the proof while this caller was waiting for it.
        rows = claims(scoped, rid)
        return dict(rows[0], code='SPENT') if rows else dict(code='NOT_FOUND_OR_DENIED')
    audience, call, raw = match
    binding = config['bindings'][audience]

    def pins():
        require(parse(path.read_bytes()) == config, 'configuration changed')
        return pairing(config, audience)

    try:
        result = adapter.dispatch(Path(config['ledger']), raw, pins, lambda: observed(binding),
                                  lambda query: call(rid, 'consume', query),
                                  lambda params: execute(binding, params),
                                  outcome=lambda body: call(rid, 'outcome', body))
    except Exception as error:
        rows = claims(scoped, rid)
        if not rows:
            raise
        code = adapter.rejection(error)
        if code not in ('SPENT', 'POLICY_DENIED', 'EXPIRED'):
            code = 'CHECK_STATUS'
        return dict(rows[0], code=code)
    row = claims(scoped, rid)[0]
    return row if result is not False else dict(row, code='EXECUTION_FAILED')


async def serve(path):
    server = Server('zloop', version=VERSION)

    @server.list_tools()
    async def tools():
        result = []
        for name, description in TOOLS.items():
            properties = {} if name == 'instruction_list' else {
                'requestId': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}}
            result.append(types.Tool(name=name, description=description, inputSchema=dict(
                type='object', properties=properties, required=list(properties), additionalProperties=False)))
        return result

    @server.call_tool(validate_input=False)
    async def handle(name, arguments):
        try:
            data = await asyncio.to_thread(invoke, path, name, arguments)
        except Exception as error:
            data = dict(code=adapter.rejection(error))
        return types.CallToolResult(isError='code' in data, structuredContent=data,
                                    content=[types.TextContent(type='text', text=json.dumps(data))])

    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['doctor', 'serve'])
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'serve':
        asyncio.run(serve(args.config))
        return
    report = dict(version=VERSION, adapter=adapter.__file__, ok=False)
    try:
        config = parse(args.config.read_bytes())
        list(channels(config))
        claims(config)
        ledger = Path(config['ledger'])
        with ledger.with_name(ledger.name + '.lock').open('rb') as lock, closing(adapter.connect(ledger)) as db:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            db.execute('BEGIN IMMEDIATE')
            db.execute(adapter.INSERT_CLAIM + ' SELECT NULL,NULL,NULL,NULL,NULL,NULL,NULL WHERE 0')
            db.execute(adapter.INSERT_AUDIT + ' SELECT NULL,NULL,NULL,NULL WHERE 0')
            db.rollback()
        report['audiences'] = {a: pairing(config, a)['signerId'] for a in config['bindings']}
        require(report['audiences'], 'no bindings')
        report['ok'] = True
    except BlockingIOError:
        report['code'] = 'BUSY'
    except Exception:
        report['code'] = 'CONFIG_INVALID'
    print(json.dumps(report))
    return int(not report['ok'])


if __name__ == '__main__':
    raise SystemExit(main())
