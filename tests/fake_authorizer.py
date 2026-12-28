"""A fake authorization service: MCP over streamable HTTP on loopback TLS, with a test CA generated per instance."""
import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
import threading
import time
import unicodedata

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

FIELDS = ('zloop_run', 'action', 'card', 'revision', 'target')


def shown(arguments):
    """Whether every text of an `open` with a question keeps the service's rules: 1-256 characters, none hidden."""
    target = arguments['target']
    values = [arguments[key] for key in ('ask', *FIELDS) if key != 'target']
    values += [value for value in (target.values() if isinstance(target, dict) else [target]) if isinstance(value, str)]
    return all(1 <= len(value) <= 256 and not any(unicodedata.category(character) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp')
                                                  for character in value) for value in values)


def certificate(name, key, issuer, issuer_key, *, ca):
    """A certificate that passes the strict X.509 checks of current Python defaults."""
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
               .issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=1))
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                              critical=False))
    if ca:
        builder = builder.add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False),
                                        critical=True)
    else:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]),
                                        critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


def authority(directory, name):
    """Write a CA certificate and return (key, certificate, pem path)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = certificate(name, key, subject, key, ca=True)
    path = Path(directory) / f'{name}.pem'
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert, path


class FakeAuthorizer:
    """Answers `open` and `decision` as the interface document defines them. Tests set `state[request]` to a decision,
    `failure` to a signal ('stall', an HTTP status, or ('tool', text)), `protocol` to the version `initialize` answers,
    and read `calls` and `headers`. A request answered `approved` is `consumed` afterwards and names its statement."""

    def __init__(self, directory):
        directory = Path(directory)
        self.ca_key, self.ca_cert, self.ca_path = authority(directory, 'test-ca')
        server_key = ec.generate_private_key(ec.SECP256R1())
        server_cert = certificate('127.0.0.1', server_key, self.ca_cert.subject, self.ca_key, ca=False)
        chain = directory / 'server.pem'
        chain.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM)
                          + server_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption()))
        self.token = secrets.token_hex(32)
        self.token_digest = hashlib.sha256(self.token.encode()).hexdigest()
        self.requests, self.state, self.calls, self.headers = {}, {}, [], []
        self.failure = None
        self.stall = 2.0
        self.notified = True
        self.protocol = None
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                try:
                    fake.handle(self)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The client hung up first, as it does after a stall outlasts its deadline.

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.host = f'127.0.0.1:{self.server.server_address[1]}'
        self.url = f'https://{self.host}/mcp'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def configure(self, config_home, **overrides):
        """Write a 0600 client configuration and token file under `config_home`; return the configuration path."""
        folder = Path(config_home) / 'zloop'
        folder.mkdir(parents=True, exist_ok=True)
        token = folder / 'authorizer.token'
        token.write_text(self.token + '\n')
        os.chmod(token, 0o600)
        config = dict({'url': self.url, 'token_file': str(token), 'ca': str(self.ca_path)}, **overrides)
        path = folder / 'authorizer.json'
        path.write_text(json.dumps({key: value for key, value in config.items() if value is not None}))
        os.chmod(path, 0o600)
        return path

    def send(self, handler, status, body=None, content_type='application/json'):
        data = b'' if body is None else json.dumps(body).encode()
        handler.send_response(status)
        if data:
            handler.send_header('Content-Type', content_type)
        handler.send_header('Content-Length', str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def handle(self, handler):
        headers = {key.lower(): value for key, value in handler.headers.items()}
        body = handler.rfile.read(int(headers.get('content-length', 0)))
        with self.lock:
            self.headers.append(headers)
        bearer = headers.get('authorization', '')
        token = bearer[len('Bearer '):] if bearer.startswith('Bearer ') else ''
        if (hashlib.sha256(token.encode()).hexdigest() != self.token_digest or headers.get('host') != self.host
                or 'origin' in headers):
            return self.send(handler, 401)
        message = json.loads(body)
        method, ident = message.get('method'), message.get('id')
        if method == 'notifications/initialized':
            return self.send(handler, 202)
        if method == 'initialize':
            return self.send(handler, 200, {'jsonrpc': '2.0', 'id': ident, 'result': {
                'protocolVersion': message['params']['protocolVersion'] if self.protocol is None else self.protocol, 'capabilities': {'tools': {}},
                'serverInfo': {'name': 'fake-authorizer', 'version': '1'}}})
        if method != 'tools/call':
            return self.send(handler, 200, {'jsonrpc': '2.0', 'id': ident,
                                            'error': {'code': -32601, 'message': 'method not found'}})
        name, arguments = message['params']['name'], message['params'].get('arguments', {})
        with self.lock:
            self.calls.append((name, arguments))
            failure = self.failure
        if failure == 'stall':
            time.sleep(self.stall)  # Then answer as usual: only the client's deadline can make the call unavailable.
        if isinstance(failure, int):
            return self.send(handler, failure)
        if isinstance(failure, tuple) and failure[0] == 'tool':
            return self.result(handler, ident, failure[1], error=True)
        if isinstance(failure, tuple) and failure[0] == 'raw':
            return self.send(handler, 200, {'jsonrpc': '2.0', 'id': ident, 'result': failure[1]})
        if name == 'open' and set(arguments) - {'ask'} == set(FIELDS) | {'ttl'}:
            if 'ask' in arguments and not shown(arguments):
                return self.result(handler, ident, 'invalid_arguments', error=True)
            return self.result(handler, ident, self.open(arguments))
        if name == 'decision' and set(arguments) == set(FIELDS) | {'request'}:
            answer = self.decide(arguments)
            return self.result(handler, ident, answer, error=isinstance(answer, str))
        return self.result(handler, ident, 'invalid_arguments', error=True)

    def result(self, handler, ident, value, error=False):
        text = value if error else json.dumps(value)
        self.send(handler, 200, {'jsonrpc': '2.0', 'id': ident, 'result': {
            'content': [{'type': 'text', 'text': text}], 'isError': error}})

    def open(self, arguments):
        fields = {key: arguments[key] for key in FIELDS}
        now = int(time.time())
        with self.lock:
            for request, entry in self.requests.items():
                if (entry['fields'] == fields and self.state[request] in ('pending', 'approved')
                        and now < entry['expires_at']):
                    return dict(id=request, issued_at=entry['issued_at'], expires_at=entry['expires_at'], reused=True,
                                notified=self.notified)
            request = secrets.token_hex(16)
            self.requests[request] = {'fields': fields, 'issued_at': now, 'expires_at': now + arguments['ttl']}
            self.state[request] = 'pending'
        return dict(id=request, issued_at=now, expires_at=now + arguments['ttl'], reused=False, notified=self.notified)

    def approve(self, request, statement=None):
        self.state[request] = 'approved'
        self.requests[request]['statement'] = statement or secrets.token_hex(32)

    def decide(self, arguments):
        request = arguments['request']
        with self.lock:
            entry = self.requests.get(request)
            if entry is None:
                return 'unknown_request'
            if entry['fields'] != {key: arguments[key] for key in FIELDS}:
                return {'request': request, 'decision': 'mismatch'}
            state = self.state[request]
            if state in ('approved', 'consumed'):
                self.state[request] = 'consumed'
                entry.setdefault('statement', secrets.token_hex(32))
                return {'request': request, 'decision': state, 'statement': entry['statement'],
                        'origin': 'account-only', 'human_presence_proved': False}
            return {'request': request, 'decision': state}
