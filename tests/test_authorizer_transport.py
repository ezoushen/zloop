"""The authorization service transport: MCP over streamable HTTP to a fake service on loopback TLS."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import support
import authorizer_transport
import autopilot_card
import external_authorization
import state_files
from fake_authorizer import FakeAuthorizer, authority

FIELDS = {'zloop_run': 'run-1', 'action': 'confirm', 'card': '/work/run-1/autopilot.md', 'revision': 'rev-0001',
          'target': None}


class ServiceCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.fake = FakeAuthorizer(self.root)
        self.addCleanup(self.fake.close)
        self.home = self.root / 'config'
        self.config = self.fake.configure(self.home)
        environment = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.service = authorizer_transport.Service()


class Transport(ServiceCase):
    def test_calls_carry_the_pinned_headers(self):
        opened = self.service.open(FIELDS, 3600)
        self.assertEqual(set(opened), {'id', 'issued_at', 'expires_at', 'reused', 'notified'})
        self.assertEqual(self.service.open(FIELDS, 3600)['id'], opened['id'])
        decided = self.service.decision(opened['id'], FIELDS)
        self.assertEqual(decided, {'request': opened['id'], 'decision': 'pending'})
        self.assertEqual(self.fake.calls, [('open', dict(FIELDS, ttl=3600)), ('open', dict(FIELDS, ttl=3600)),
                                           ('decision', dict(FIELDS, request=opened['id']))])
        self.assertEqual(len(self.fake.headers), 9)
        for headers in self.fake.headers:
            self.assertEqual(headers['host'], self.fake.host)
            self.assertEqual(headers['authorization'], f'Bearer {self.fake.token}')
            self.assertNotIn('origin', headers)
            self.assertEqual(headers['content-type'], 'application/json')
        sent = []

        def capture(_connection, _method, _url, _body, headers):
            sent.append(headers)
            raise OSError('not sent')

        self.fake.configure(self.home, url='https://authorizer.example:443/mcp')
        with patch.object(http.client.HTTPSConnection, 'request', capture), \
                self.assertRaises(authorizer_transport.Unavailable):
            self.service.open(FIELDS, 3600)
        self.assertEqual(sent[0]['Host'], 'authorizer.example:443')

    def test_protocol_version_is_negotiated(self):
        self.service.open(FIELDS, 3600)
        self.assertEqual(len(self.fake.headers), 3)
        self.assertEqual([headers.get('mcp-protocol-version') for headers in self.fake.headers[1:]],
                         ['2025-06-18', '2025-06-18'])
        self.fake.headers.clear()
        for version in ('2025-11-25', '2024-11-05', '', 20250618):
            with self.subTest(version=version):
                self.fake.protocol = version
                calls = len(self.fake.calls)
                with self.assertRaises(authorizer_transport.Unavailable) as raised:
                    self.service.open(FIELDS, 3600)
                self.assertIn('protocol version', str(raised.exception))
                self.assertEqual(len(self.fake.calls), calls)
                self.assertEqual(len(self.fake.headers), 1)
                self.fake.headers.clear()

    def test_untrusted_certificate_is_unavailable(self):
        _, _, other = authority(self.root, 'other-ca')
        self.fake.configure(self.home, ca=str(other))
        with self.assertRaises(authorizer_transport.Unavailable):
            self.service.open(FIELDS, 3600)
        self.assertEqual(self.fake.headers, [])
        self.fake.configure(self.home, ca=None)
        with self.assertRaises(authorizer_transport.Unavailable):
            self.service.open(FIELDS, 3600)
        self.assertEqual(self.fake.headers, [])

    def test_http_signals_are_classified(self):
        token = self.home / 'zloop' / 'wrong.token'
        token.write_text('0' * 64)
        os.chmod(token, 0o600)
        self.fake.configure(self.home, token_file=str(token))
        with self.assertRaises(authorizer_transport.Refused) as refused:
            self.service.open(FIELDS, 3600)
        self.assertEqual(refused.exception.code, 'unauthorized')
        self.assertNotIn('0' * 64, str(refused.exception))
        self.fake.configure(self.home)
        for failure in (500, 503, 404, ('raw', {'content': []}), ('raw', {'content': [{'type': 'text', 'text': '[]'}]}),
                        ('raw', {'content': [{'type': 'text', 'text': '{}'}, {'type': 'text', 'text': '{}'}]}),
                        ('raw', {'content': [{'type': 'text', 'text': 'not json'}]}), ('tool', 'something_else')):
            with self.subTest(failure=failure):
                self.fake.failure = failure
                with self.assertRaises(authorizer_transport.Unavailable):
                    self.service.decision('0' * 32, FIELDS)
        for text, kind, code in (('unavailable', authorizer_transport.Unavailable, None),
                                 ('denied', authorizer_transport.Unavailable, None),
                                 ('invalid_arguments', authorizer_transport.Refused, 'invalid_arguments'),
                                 ('unknown_request', authorizer_transport.Refused, 'unknown_request'),
                                 ('card_too_long', authorizer_transport.Refused, 'card_too_long')):
            with self.subTest(text=text):
                self.fake.failure = ('tool', text)
                with self.assertRaises(kind) as raised:
                    self.service.decision('0' * 32, FIELDS)
                if code:
                    self.assertEqual(raised.exception.code, code)

    def test_error_text_must_be_exactly_a_code(self):
        for text in ('unknown_request extra server detail', 'unknown_request ', ' unknown_request', 'unknown_request\n',
                     'card_too_long detail', 'unavailable later', ''):
            with self.subTest(text=text):
                self.fake.failure = ('tool', text)
                with self.assertRaises(authorizer_transport.Unavailable) as raised:
                    self.service.decision('0' * 32, FIELDS)
                self.assertIn('answered an unknown error', str(raised.exception))

    def test_unusable_ca_at_call_time_is_unavailable(self):
        config = authorizer_transport.load_config()
        for name, ca in (('absent', str(self.root / 'absent.pem')), ('not pem', str(self.config))):
            with self.subTest(ca=name):
                with self.assertRaises(authorizer_transport.Unavailable):
                    authorizer_transport.post(dict(config, ca=ca), {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize'},
                                              None, time.monotonic() + 5)
        self.assertEqual(self.fake.headers, [])

    def test_timeout_is_unavailable(self):
        self.assertEqual((authorizer_transport.OPEN_TIMEOUT, authorizer_transport.DECISION_TIMEOUT), (15, 20))
        self.fake.failure = 'stall'
        self.fake.stall = 1.5
        with patch.object(authorizer_transport, 'DECISION_TIMEOUT', 0.5), \
                patch.object(authorizer_transport, 'OPEN_TIMEOUT', 0.5):
            for call in (lambda: self.service.open(FIELDS, 3600), lambda: self.service.decision('0' * 32, FIELDS)):
                started = time.monotonic()
                with self.assertRaises(authorizer_transport.Unavailable):
                    call()
                self.assertLess(time.monotonic() - started, self.fake.stall)


class Configuration(ServiceCase):
    def check(self, env=None):
        return subprocess.run([sys.executable, str(support.SCRIPTS / 'authorizer_transport.py'), 'config', '--check'],
                              env=env or {'XDG_CONFIG_HOME': str(self.home)}, capture_output=True, text=True,
                              timeout=10)

    def test_each_rule_refuses_before_sending(self):
        valid = self.check()
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertEqual(json.loads(valid.stdout)['url'], self.fake.url)
        self.assertNotIn(self.fake.token, valid.stdout + valid.stderr)
        token = self.home / 'zloop' / 'authorizer.token'

        def config(**overrides):
            return lambda: self.fake.configure(self.home, **overrides)

        breaks = {
            'missing file': self.config.unlink,
            'config mode': lambda: os.chmod(self.config, 0o644),
            'http url': config(url=self.fake.url.replace('https://', 'http://')),
            'relative token file': config(token_file=os.path.relpath(token)),
            'missing token file': config(token_file=str(self.home / 'absent.token')),
            'token mode': lambda: os.chmod(token, 0o640),
            'uppercase token': lambda: token.write_text(self.fake.token.upper()),
            'short token': lambda: token.write_text(self.fake.token[:63]),
            'two newlines': lambda: token.write_text(self.fake.token + '\n\n'),
            'relative ca': config(ca=os.path.relpath(self.fake.ca_path)),
            'extra key': config(proxy='https://elsewhere'),
            'not an object': lambda: self.config.write_text('[]'),
        }
        for name, apply in breaks.items():
            with self.subTest(rule=name):
                self.fake.configure(self.home)
                apply()
                with self.assertRaises(authorizer_transport.Unavailable) as raised:
                    self.service.open(FIELDS, 3600)
                self.assertNotIn(self.fake.token, str(raised.exception))
                checked = self.check()
                self.assertEqual(checked.returncode, 1, checked.stdout)
                self.assertNotIn(self.fake.token, checked.stdout + checked.stderr)
                self.assertEqual(self.fake.headers, [])
        self.assertEqual(authorizer_transport.config_path({'XDG_CONFIG_HOME': '/x'}), Path('/x/zloop/authorizer.json'))
        self.assertEqual(authorizer_transport.config_path({'XDG_CONFIG_HOME': 'relative', 'HOME': '/h'}),
                         Path('/h/.config/zloop/authorizer.json'))
        self.assertEqual(authorizer_transport.config_path({'HOME': '/h'}), Path('/h/.config/zloop/authorizer.json'))


    def refused(self, reason):
        """Assert a call and `config --check` both refuse the configuration before anything is sent."""
        with self.assertRaises(authorizer_transport.Unavailable) as raised:
            self.service.open(FIELDS, 3600)
        self.assertIn(reason, str(raised.exception))
        checked = self.check()
        self.assertEqual(checked.returncode, 1, checked.stdout)
        self.assertEqual(self.fake.headers, [])

    def test_ca_file_must_be_a_safe_trust_anchor(self):
        ca = self.fake.ca_path
        for mode in (0o664, 0o646, 0o666, 0o620):
            with self.subTest(mode=oct(mode)):
                os.chmod(ca, mode)
                self.refused('CA file')
        for mode in (0o644, 0o600, 0o400):
            with self.subTest(mode=oct(mode)):
                os.chmod(ca, mode)
                self.assertEqual(self.check().returncode, 0)
                self.service.open(FIELDS, 3600)
        os.chmod(ca, 0o644)
        link = self.root / 'linked-ca.pem'
        link.symlink_to(ca)
        self.fake.headers.clear()
        self.fake.configure(self.home, ca=str(link))
        with self.subTest(case='symbolic link'):
            self.refused('CA file')
        self.fake.configure(self.home, ca=str(self.root))
        with self.subTest(case='directory'):
            self.refused('CA file')
        self.fake.configure(self.home)
        owner = os.stat(ca).st_uid
        with self.subTest(case='another owner'), patch.object(authorizer_transport.os, 'getuid',
                                                             return_value=owner + 1):
            with self.assertRaises(authorizer_transport.Unavailable) as raised:
                self.service.open(FIELDS, 3600)
            self.assertIn('CA file', str(raised.exception))
            self.assertEqual(self.fake.headers, [])
        with self.subTest(case='root owner'), patch.object(authorizer_transport.os, 'lstat',
                                                           side_effect=lambda path: os.stat_result(
                                                               (0o100644, 0, 0, 1, 0, 0, 1, 0, 0, 0))):
            self.assertEqual(authorizer_transport.trusted_ca(str(ca)), str(ca))
        with self.subTest(case='absent'):
            self.fake.configure(self.home, ca=str(self.root / 'absent.pem'))
            self.refused('CA file')

    def test_ca_file_must_load_as_pem(self):
        ca = self.root / 'not-a-ca.pem'
        for name, content in (('text', 'not a certificate\n'), ('empty', ''),
                              ('truncated', '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n')):
            with self.subTest(ca=name):
                ca.write_text(content)
                os.chmod(ca, 0o644)
                self.fake.configure(self.home, ca=str(ca))
                self.refused('CA file')
        self.fake.configure(self.home)
        self.assertEqual(self.check().returncode, 0)

    def test_unusable_xdg_config_home_falls_back(self):
        home = self.root / 'home'
        self.fake.configure(home / '.config')
        for value in (None, '', 'relative/config', './config'):
            with self.subTest(xdg=value):
                environ = {'HOME': str(home)} if value is None else {'HOME': str(home), 'XDG_CONFIG_HOME': value}
                self.assertEqual(authorizer_transport.config_path(environ), home / '.config' / 'zloop' / 'authorizer.json')
                checked = self.check(dict(environ, PATH=os.environ.get('PATH', '')))
                self.assertEqual(checked.returncode, 0, checked.stderr)
                self.assertEqual(json.loads(checked.stdout)['url'], self.fake.url)
                with patch.dict(os.environ, environ, clear=True):
                    self.service.open(FIELDS, 3600)


class Gate(ServiceCase):
    """The card gate end to end: autopilot_card.py with --authorize, the real transport and the fake service."""

    def opening(self, fields):
        """The `open` call for `fields`, with the question their action puts to the owner."""
        ask = external_authorization.question(self.card, fields['action'], fields['target'])
        return 'open', dict(fields, ttl=3600, ask=ask)

    def setUp(self):
        super().setUp()
        self.card = self.root / '.scratch' / 'authorized-run' / 'autopilot.md'
        support.research_fixture(self.card.parent, [])
        support.run_card(self.card, mode='full', phase='align', confirmed='no',
                         **{'dispatch-effort': 'medium', 'review-effort': 'medium'})
        self.record = self.card.with_name('authorizations.json')
        self.post = authorizer_transport.post

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        env = {key: os.environ[key] for key in ('PATH', 'HOME') if key in os.environ}
        env['XDG_CONFIG_HOME'] = str(self.home)
        with (patch.object(sys, 'argv', ['autopilot_card.py', *map(str, args)]), redirect_stdout(out),
              redirect_stderr(err), patch.dict(os.environ, env, clear=True)):
            try:
                autopilot_card.main()
                code = 0
            except SystemExit as exit:
                code = exit.code if isinstance(exit.code, int) else 1
                if not isinstance(exit.code, int) and exit.code is not None:
                    err.write(str(exit.code))
        return code, out.getvalue(), err.getvalue()

    def confirm(self):
        return self.run_cli('confirm', self.card, '--words', 'Approve this card', '--authorize')

    def blocked(self, text, *args):
        """Run the gate (confirm by default), assert it stayed blocked naming `text` with the card bytes unchanged."""
        before = self.card.read_bytes()
        code, _, err = self.run_cli(*args) if args else self.confirm()
        self.assertEqual(code, 2, err)
        self.assertIn('waiting-on-user', err)
        self.assertIn(text, err)
        self.assertEqual(self.card.read_bytes(), before)
        self.assertNotIn(self.fake.token, err)
        return err

    def requests(self):
        return json.loads(self.record.read_text())['requests']

    def fields(self, action='confirm', target=None):
        return {'zloop_run': 'authorized-run', 'action': action, 'card': str(self.card.resolve()),
                'revision': hashlib.sha256(self.card.read_bytes()).hexdigest(), 'target': target}

    def latest(self):
        """The id of the request the service made last."""
        return list(self.fake.requests)[-1]

    def test_a_test_file_run_on_its_own_never_reaches_the_users_service(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import support; '
                'done = support.run_cli(support.script("autopilot_card.py"), *sys.argv[2:]); '
                'print(done.stderr); sys.exit(done.returncode)')
        alone = subprocess.run([sys.executable, '-B', '-c', code, str(Path(__file__).resolve().parent), 'confirm',
                                str(self.card), '--words', 'go', '--authorize'], capture_output=True, text=True, timeout=30,
                               env=dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(self.home)))
        self.assertEqual((alone.returncode, self.fake.calls), (2, []), alone.stdout + alone.stderr)
        self.assertIn('authorization service unavailable', alone.stdout)

    def test_approved_decision_advances_once(self):
        fields = self.fields()
        self.blocked('authorization request ')
        request = self.latest()
        self.assertEqual(self.fake.calls, [self.opening(fields)])
        self.assertEqual(self.requests()[request]['status'], 'pending')
        statement = 'ab' * 32
        self.fake.approve(request, statement)
        original = self.card.read_bytes()
        code, _, err = self.confirm()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.fake.calls[-1], ('decision', dict(fields, request=request)))
        values = state_files.state_fields(self.card.read_text())
        self.assertEqual(values['confirmed-by'],
                         f'authorized({request}:{statement}:account-only:human-presence-unproved)')
        stored = self.requests()[request]
        self.assertEqual((stored['status'], stored['statement'], stored['origin'], stored['human_presence_proved']),
                         ('consumed', statement, 'account-only', False))
        self.card.write_bytes(original)
        self.blocked('authorization request ')
        self.assertNotEqual(self.latest(), request)
        self.assertEqual(self.fake.calls[-1][0], 'open')

    def test_final_decisions_block_and_record(self):
        expectations = {'expired': ('was expired; the gate is blocked', 'expired'),
                        'revoked': ('was revoked; the gate is blocked', 'revoked'),
                        'invalidated': ('was invalidated; the gate is blocked', 'invalidated'),
                        'rejected': ('was rejected; refused', 'rejected')}
        for decision, (text, status) in expectations.items():
            with self.subTest(decision=decision):
                self.blocked('authorization request ')
                request = self.latest()
                self.fake.state[request] = decision
                self.blocked(f'{request} {text}')
                self.assertEqual(self.requests()[request]['status'], status)
        with self.subTest(case='wrong run (mismatch)'):
            self.blocked('authorization request ')
            request = self.latest()
            self.fake.approve(request)
            self.fake.requests[request]['fields']['zloop_run'] = 'another-run'
            self.blocked(f'{request} does not match this scope (mismatch); refused')
            self.assertEqual(self.requests()[request]['status'], 'mismatch')
        with self.subTest(case='wrong action'):
            self.blocked('authorization request ')
            request = self.latest()
            self.fake.approve(request)
            self.blocked('authorization request ', 'take-over', self.card, '--authorize')
            self.assertEqual(self.fake.calls[-1], self.opening(self.fields('take-over')))
            self.assertEqual(self.requests()[request]['status'], 'pending')
            self.assertEqual(self.fake.state[request], 'approved')
        with self.subTest(case='card revision changed'):
            self.card.write_text(self.card.read_text().replace('## Goal\nx', '## Goal\nchanged'))
            self.blocked('authorization request ')
            self.assertEqual(self.fake.calls[-1][0], 'open')
            self.assertNotIn(('decision', dict(self.fields(), request=request)), self.fake.calls)
            self.assertEqual(self.requests()[request]['status'], 'pending')

    def test_retryable_answers_change_nothing(self):
        self.blocked('authorization request ')
        request = self.latest()
        self.blocked(f'{request} is still pending')
        record = self.record.read_bytes()
        with patch.object(authorizer_transport, 'DECISION_TIMEOUT', 0.5):
            self.fake.stall = 1.5
            for failure in (('tool', 'unavailable'), ('tool', 'denied'), 503, 'stall'):
                with self.subTest(failure=failure):
                    self.fake.failure = failure
                    self.blocked('authorization service unavailable')
                    self.assertEqual(self.record.read_bytes(), record)
        self.fake.failure = None
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            closed = probe.getsockname()[1]
        self.fake.configure(self.home, url=f'https://127.0.0.1:{closed}/mcp')
        self.blocked('authorization service unavailable')
        self.assertEqual(self.record.read_bytes(), record)
        self.fake.configure(self.home)
        calls = len(self.fake.calls)
        self.blocked(f'{request} is still pending')
        self.assertEqual(self.fake.calls[calls:], [('decision', dict(self.fields(), request=request))])
        self.record.unlink()
        self.fake.failure = 503
        self.blocked('authorization service unavailable')
        self.assertFalse(self.record.exists())
        self.fake.failure = None
        self.blocked(f'authorization request {request} ')
        self.assertEqual(self.fake.calls[-2:], [self.opening(self.fields())] * 2)

    def test_credential_refusals_block(self):
        self.blocked('authorization request ')
        request = self.latest()
        record = self.record.read_bytes()
        send = http.client.HTTPSConnection.request

        def with_origin(connection, method, url, body, headers):
            return send(connection, method, url, body, dict(headers, Origin='https://elsewhere.example'))

        cases = {'wrong Host': patch.object(self.fake, 'host', 'authorizer.example:8443'),
                 'bad token': patch.object(self.fake, 'token_digest', hashlib.sha256(b'0' * 64).hexdigest()),
                 'Origin header present': patch.object(http.client.HTTPSConnection, 'request',
                                                       with_origin)}
        for name, context in cases.items():
            with self.subTest(case=name), context:
                self.blocked('the authorization service refused the call (unauthorized)')
                self.assertEqual(self.record.read_bytes(), record)
                self.assertEqual(self.requests()[request]['status'], 'pending')

    def test_refusals_and_bad_scopes_block(self):
        for code in ('invalid_arguments', 'unknown_request', 'card_too_long'):
            with self.subTest(code=code, call='open'):
                self.fake.failure = ('tool', code)
                self.blocked(f'the authorization service refused the call ({code})')
                self.assertFalse(self.record.exists())
        self.fake.failure = None
        self.blocked('authorization request ')
        record = self.record.read_bytes()
        for code in ('invalid_arguments',):
            with self.subTest(code=code, call='decision'):
                self.fake.failure = ('tool', code)
                self.blocked(f'the authorization service refused the call ({code})')
                self.assertEqual(self.record.read_bytes(), record)
        self.fake.failure = None
        calls = len(self.fake.calls)
        revision = hashlib.sha256(self.card.read_bytes()).hexdigest()
        long_card = self.root / ('d' * 250) / 'autopilot.md'
        for name, card, arguments in (
                ('card path over 256 characters', long_card, {'revision': revision}),
                ('control character', self.card, {'revision': 'rev-0001\n'}),
                *((f'hidden character U+{ord(hidden):04X}', self.card,
                   {'revision': revision, 'target': {'choice': f'a{hidden}b'}}) for hidden in '\u200d\u2028\u2029\ufeff\ud83d'),
                ('empty run', self.card, {'revision': revision, 'run': ''}),
                ('nine target keys', self.card, {'revision': revision, 'target': {f'k{n}': 'v' for n in range(9)}}),
                ('nested target', self.card, {'revision': revision, 'target': {'k': {'nested': 1}}}),
                ('bad target key', self.card, {'revision': revision, 'target': {'bad key': 'v'}}),
                ('float target value', self.card, {'revision': revision, 'target': {'k': 1.5}})):
            with self.subTest(scope=name), self.assertRaises(external_authorization.human_intent.WaitingOnUser) as raised:
                external_authorization.authorized(card, 'confirm', arguments['revision'],
                                                  run=arguments.get('run', 'authorized-run'),
                                                  target=arguments.get('target'))
            self.assertIn("breaks the service's field rules; nothing was sent", str(raised.exception))
        self.assertEqual(len(self.fake.calls), calls)
        self.assertEqual(self.record.read_bytes(), record)

    def test_unknown_request_voids_and_reopens(self):
        fields = self.fields()
        self.blocked('authorization request ')
        request = self.latest()
        self.fake.requests.clear()  # The service lost its state: it no longer knows the request.
        self.fake.state.clear()
        err = self.blocked(f'authorization request {request} is void')
        self.assertNotIn('refused', err)
        self.assertNotIn('rejected', err)
        self.assertEqual(self.requests()[request]['status'], 'void')
        self.assertEqual(self.fake.calls[-1], ('decision', dict(fields, request=request)))
        self.blocked('authorization request ')
        reopened = self.latest()
        self.assertNotEqual(reopened, request)
        self.assertEqual(self.fake.calls[-1], self.opening(fields))
        self.blocked(f'{reopened} is still pending')
        self.fake.approve(reopened)
        self.assertEqual(self.confirm()[0], 0)
        sent = [arguments.get('request') for name, arguments in self.fake.calls if name == 'decision']
        self.assertEqual(sent.count(request), 1)
        self.assertEqual(self.requests()[request]['status'], 'void')

    def test_malformed_unknown_request_text_leaves_the_request_pending(self):
        self.blocked('authorization request ')
        request = self.latest()
        self.fake.failure = ('tool', 'unknown_request extra server detail')
        self.blocked('authorization service unavailable')
        self.assertEqual(self.requests()[request]['status'], 'pending')
        self.fake.failure = None
        self.blocked(request)
        self.assertEqual(self.fake.calls[-1], ('decision', dict(self.fields(), request=request)))

    def test_lost_approval_cannot_be_recovered(self):
        fields = self.fields()
        self.blocked('authorization request ')
        request = self.latest()
        statement = 'cd' * 32
        self.fake.approve(request, statement)
        with patch.object(authorizer_transport, 'post', side_effect=lambda *args: self.lose(*args)):
            self.blocked('authorization service unavailable')  # The service consumed it; the answer was lost.
        self.assertEqual(self.fake.state[request], 'consumed')
        self.assertEqual(self.requests()[request]['status'], 'pending')
        original = self.card.read_bytes()
        self.blocked(f'{request} was already consumed (a replay)')
        self.assertEqual(self.fake.calls[-1], ('decision', dict(fields, request=request)))
        self.assertEqual(self.requests()[request]['status'], 'replayed')
        self.blocked('authorization request ')
        self.assertNotEqual(self.latest(), request)
        self.assertEqual(self.card.read_bytes(), original)

    def lose(self, config, payload, session, deadline):
        """Deliver the call but drop the tool result, as a client timeout after the service answered would."""
        answer = self.post(config, payload, session, deadline)
        if payload.get('method') == 'tools/call':
            raise authorizer_transport.Unavailable('the authorization service timed out')
        return answer

    def test_recheck_results_at_decision(self):
        for decision in ('invalidated', 'revoked'):
            with self.subTest(decision=decision):
                self.blocked('authorization request ')
                request = self.latest()
                self.fake.approve(request)
                with patch.object(authorizer_transport, 'post', side_effect=lambda *args: self.lose(*args)):
                    self.blocked('authorization service unavailable')
                self.fake.state[request] = decision  # The re-check of the consumed statement failed.
                self.blocked(f'{request} was {decision}; the gate is blocked')
                self.assertEqual(self.requests()[request]['status'], decision)
        with self.subTest(decision='unavailable'):
            self.blocked('authorization request ')
            request = self.latest()
            self.fake.approve(request)
            record = self.record.read_bytes()
            self.fake.failure = ('tool', 'unavailable')
            self.blocked('authorization service unavailable')
            self.assertEqual(self.record.read_bytes(), record)
            self.fake.failure = None
            self.assertEqual(self.confirm()[0], 0)
            self.assertEqual([arguments['request'] for name, arguments in self.fake.calls[-2:]], [request, request])

    def test_unnotified_request_is_reopened(self):
        self.fake.notified = False
        self.blocked('authorization request ')
        request = self.latest()
        self.assertIs(self.requests()[request]['notified'], False)
        self.fake.notified = True
        self.blocked(f'{request} is still pending')
        fields = self.fields()
        self.assertEqual(self.fake.calls, [self.opening(fields), self.opening(fields),
                                           ('decision', dict(fields, request=request))])
        self.assertIs(self.requests()[request]['notified'], True)


if __name__ == '__main__':
    unittest.main()
