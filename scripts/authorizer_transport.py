#!/usr/bin/env python3
"""Call the authorization service's `open`, `decision` and `verify_observation` tools by MCP over streamable HTTP.

`authorizer_transport.py config --check` validates the client configuration and prints its `url`, `token_file` and
`ca`, never the token; it exits 0 for a valid configuration and 1 otherwise.

The configuration is `$XDG_CONFIG_HOME/zloop/authorizer.json` (`~/.config/zloop/authorizer.json` when that is unset or
empty or relative), mode 0600: `url` starts with `https://`, `token_file` is an absolute path to a 0600 file holding 64
lowercase hex characters and an optional trailing newline, and the optional `ca` is an absolute path to a PEM CA file
that is a regular file, not a symbolic link, owned by the user or root and writable by neither group nor others;
without it the system trust store checks the certificate. Each call is one stateless MCP session: `initialize`,
`notifications/initialized`, then `tools/call`, each a JSON `POST` with the bearer token, a `Host` equal to the URL's
authority, the `MCP-Protocol-Version` header of `PROTOCOL_VERSION` and no `Origin`, with no proxy and no redirect; an
`initialize` result naming another protocol version is unavailable. `open` gets 15 s and the others 20 s in all.

A timeout, connection or TLS failure, a 5xx or other unexpected status, a JSON-RPC error, a malformed result and the
tool errors `unavailable` and `denied` raise Unavailable: retry the same call. HTTP 401 and the tool errors
`invalid_arguments`, `unknown_request`, `card_too_long` and `DENIED` (no receipt for that message) raise Refused with
that code.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import human_intent  # noqa: E402

OPEN_TIMEOUT = 15
DECISION_TIMEOUT = 20
PROTOCOL_VERSION = '2025-06-18'
TOKEN = re.compile(r'[0-9a-f]{64}\n?')
RESPONSE_LIMIT = 1024 * 1024
RETRY = ('unavailable', 'denied')
REFUSE = ('invalid_arguments', 'unknown_request', 'card_too_long', 'DENIED')


class Unavailable(Exception):
    """The authorization service gave no usable answer; the same call may be retried."""


class Refused(Exception):
    """The service refused the call; `code` is `unauthorized` (HTTP 401) or the tool error's text."""

    def __init__(self, code):
        super().__init__(f'the authorization service refused the call ({code})')
        self.code = code


def config_path(environ=None):
    environ = os.environ if environ is None else environ
    base = environ.get('XDG_CONFIG_HOME', '')
    if not os.path.isabs(base):
        base = os.path.join(environ.get('HOME') or str(Path.home()), '.config')
    return Path(base) / 'zloop' / 'authorizer.json'


def private_file(path, label):
    """Read a regular file of mode 0600, refusing anything looser."""
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise Unavailable(f'{label} {path} must be a regular file of mode 0600')
        return Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        raise Unavailable(f'{label} {path} cannot be read') from None


def trusted_ca(path):
    """Return a CA file path that is a safe trust anchor: a regular file, not a symbolic link, owned by the user or
    root, writable by neither group nor others, and loadable as PEM certificates. Only the named file is checked, not
    its directories."""
    import ssl  # Loaded on a check only, as in post().

    try:
        info = os.lstat(path)
    except OSError:
        raise Unavailable(f'CA file {path} cannot be read') from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (os.getuid(), 0)
            or stat.S_IMODE(info.st_mode) & 0o022):
        raise Unavailable(f'CA file {path} must be a regular file, not a link, owned by the user or root and '
                          'writable by neither group nor others')
    try:
        ssl.create_default_context(cafile=path)
    except (OSError, ssl.SSLError, ValueError):
        raise Unavailable(f'CA file {path} does not load as PEM certificates') from None
    return path


def load_config():
    """The validated configuration with its token; raises Unavailable naming the broken rule, never the token."""
    path = config_path()
    text = private_file(path, 'authorization service configuration')
    try:
        config = json.loads(text, object_pairs_hook=human_intent.unique_object)
        human_intent.validate_schema(config, 'authorizer-config')
    except (ValueError, ImportError, RecursionError):
        raise Unavailable(f'authorization service configuration {path} is invalid') from None
    if 'ca' in config:
        trusted_ca(config['ca'])
    token = private_file(config['token_file'], 'authorization token file')
    if not TOKEN.fullmatch(token):
        raise Unavailable(f'authorization token file {config["token_file"]} must hold 64 lowercase hex characters')
    parts = urlsplit(config['url'])
    try:
        parts.port
    except ValueError:
        raise Unavailable(f'authorization service configuration {path} is invalid') from None
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise Unavailable(f'authorization service configuration {path} is invalid')
    return dict(config, token=token.strip())


def post(config, payload, session, deadline):
    """POST one JSON-RPC message; return (result or None, session id)."""
    import http.client  # Loaded on a call only: the scripts that import this module start many times a turn.
    import ssl

    parts = urlsplit(config['url'])
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise Unavailable('the authorization service timed out')
    headers = {'Host': parts.netloc, 'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream', 'Authorization': f'Bearer {config["token"]}',
               'MCP-Protocol-Version': PROTOCOL_VERSION}
    if session:
        headers['Mcp-Session-Id'] = session
    connection = None
    try:
        context = ssl.create_default_context(cafile=config.get('ca'))
        connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=remaining, context=context)
        connection.request('POST', parts.path or '/', json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        raw = response.read(RESPONSE_LIMIT + 1)
        kind = (response.getheader('Content-Type') or '').split(';')[0].strip().lower()
        session = response.getheader('Mcp-Session-Id') or session
    except (OSError, ssl.SSLError, http.client.HTTPException):
        raise Unavailable('the authorization service could not be reached') from None
    finally:
        if connection:
            connection.close()
    if time.monotonic() > deadline:
        raise Unavailable('the authorization service timed out')
    if response.status == 401:
        raise Refused('unauthorized')
    if 'id' not in payload:
        if not 200 <= response.status < 300:
            raise Unavailable(f'the authorization service answered HTTP {response.status}')
        return None, session
    if response.status != 200 or kind != 'application/json' or len(raw) > RESPONSE_LIMIT:
        raise Unavailable(f'the authorization service answered HTTP {response.status} {kind}'.rstrip())
    try:
        message = json.loads(raw)
    except ValueError:
        raise Unavailable('the authorization service answered malformed JSON') from None
    if not isinstance(message, dict) or message.get('id') != payload['id'] or not isinstance(message.get('result'), dict):
        raise Unavailable('the authorization service answered no result')
    return message['result'], session


def call(tool, arguments, timeout):
    """One stateless MCP session calling `tool`; returns the JSON object its one text content holds."""
    config = load_config()
    deadline = time.monotonic() + timeout
    initialized, session = post(config, {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {
        'protocolVersion': PROTOCOL_VERSION, 'capabilities': {}, 'clientInfo': {'name': 'zloop', 'version': '1'}}},
        None, deadline)
    if initialized.get('protocolVersion') != PROTOCOL_VERSION:
        raise Unavailable('the authorization service negotiated another MCP protocol version')
    post(config, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, session, deadline)
    result, _ = post(config, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                              'params': {'name': tool, 'arguments': arguments}}, session, deadline)
    content = result.get('content')
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get('type') != 'text' or not isinstance(content[0].get('text'), str)):
        raise Unavailable('the authorization service answered a malformed tool result')
    text = content[0]['text']
    if result.get('isError') is True:
        if text in REFUSE:  # The text is the code alone; anything else is a server fault.
            raise Refused(text)
        raise Unavailable(f'the authorization service answered {text if text in RETRY else "an unknown error"}')
    try:
        answer = json.loads(text)
    except ValueError:
        raise Unavailable('the authorization service answered a malformed tool result') from None
    if not isinstance(answer, dict):
        raise Unavailable('the authorization service answered a malformed tool result')
    return answer


class Service:
    """The service's tools for the zloop role."""

    def open(self, fields, ttl):
        return call('open', dict(fields, ttl=ttl), OPEN_TIMEOUT)

    def decision(self, request, fields):
        return call('decision', dict(fields, request=request), DECISION_TIMEOUT)

    def observe(self, message):
        """The receipt that the owner's account sent exactly this text under this ID and parent."""
        return call('verify_observation', {
            'messageId': message['messageId'], 'replyTo': message['replyTo'],
            'textSha256': hashlib.sha256(message['text'].encode()).hexdigest()}, DECISION_TIMEOUT)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    verbs = parser.add_subparsers(dest='command', required=True)
    config = verbs.add_parser('config', help='check and print the client configuration')
    config.add_argument('--check', action='store_true', required=True)
    parser.parse_args()
    try:
        loaded = load_config()
    except Unavailable as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps({key: loaded.get(key) for key in ('url', 'token_file', 'ca')}, indent=2))


if __name__ == '__main__':
    main()
