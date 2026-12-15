"""Real stdio sessions with a synthetic paired endpoint and a temporary Git repository."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from threading import Barrier, Event
import unittest
from unittest.mock import Mock, patch

import test_instruction_adapter as fixture
from instruction_v2 import parse
import mcp_host

HAS_SDK = importlib.util.find_spec('mcp') is not None
if HAS_SDK:
    import instruction_mcp as server

CHILD = """
import asyncio, json, logging, sys
logging.disable(logging.WARNING)
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import instruction_mcp as server
root = Path(sys.argv[2])
def call(rid, operation, body=None):
    with (root / 'calls').open('a') as f:
        print(operation, file=f)
    if operation == 'outcome':
        return json.dumps(dict(status=body['status'])).encode()
    return (root / operation).read_bytes()
server.channel = lambda config: call
asyncio.run(server.serve(root / 'host.json'))
"""


@unittest.skipUnless(HAS_SDK, 'install requirements-mcp.txt for stdio tests')
class Host(unittest.TestCase):
    def setUp(self):
        t = self.t = fixture.Adapter()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.root = t.root.resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('remote', 'add', 'origin', 'local:test')
        (self.repo / 'file').write_bytes(b'payload')
        self.git('add', 'file')
        self.git('commit', '-qm', 'base')
        self.rid = t.ctx['requestId']
        self.args = dict(requestId=self.rid)
        t.pins['roles'] = ['reader']
        self.binding = dict(workspace=str(self.repo), origin='local:test', repo='local:test', repoId='zloop',
                            pins=str(self.root / 'pins'), plan=str(self.root / 'plan'))
        self.config = dict(cert='cert', key='key', installationId=t.pins['installationId'], ledger=str(t.db),
                           bindings={t.pins['audience']: self.binding})
        self.save('host.json', self.config)
        self.save('pins', t.pins)
        self.save('plan', dict(text='Read file', params=dict(profile='zloop.read/2', resource='file')))
        self.plan = server.observed(self.binding)
        t.item.update(fixture.deepcopy(self.plan))
        self.save('proof', t.sign())
        (self.root / 'consume').write_bytes(t.consume(dict(requestId=self.rid, **{
            k: t.item[k] for k in ('digest', 'audience', 'nonce')})))

    def git(self, *args):
        subprocess.check_call(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.test',
                               '-c', 'commit.gpgsign=false', *args], cwd=self.repo)

    def save(self, name, obj):
        (self.root / name).write_bytes(fixture.pack(obj))

    def rpc(self, calls):
        requests = [('initialize', dict(protocolVersion='2025-11-25', capabilities={},
                                        clientInfo=dict(name='test', version='1'))),
                    ('notifications/initialized', {}), *calls]
        with subprocess.Popen([sys.executable, '-c', CHILD, str(Path(server.__file__).parent), str(self.root)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            results = []
            try:
                for i, (method, params) in enumerate(requests):
                    msg = dict(jsonrpc='2.0', method=method, params=params)
                    if i != 1:
                        msg['id'] = i
                    print(json.dumps(msg), file=child.stdin, flush=True)
                    if i != 1:
                        reply = json.loads(child.stdout.readline())
                        self.assertEqual(reply['id'], i)
                        if i:
                            results.append(reply)
            finally:
                child.stdin.close()
                child.wait(timeout=15)
        self.assertEqual(child.returncode, 0)
        return results

    def call(self, name, **args):
        return 'tools/call', dict(name='instruction_' + name, arguments=args)

    def receive(self):
        reply, = self.rpc([self.call('receive', **self.args)])
        return reply['result']['structuredContent']

    def test_stdio_contract(self):
        tools, unknown, *calls = self.rpc([
            ('tools/list', {}), ('invalid/method', {}), self.call('status', **self.args),
            self.call('receive', **self.args, workspace='/tmp'), self.call('list', thread='fake'),
            self.call('receive', requestId='BAD'), self.call('other'), self.call('list')])
        request = dict(type='object', properties={'requestId': {'type': 'string', 'pattern': '^[0-9a-f]{64}$'}},
                       required=['requestId'], additionalProperties=False)
        empty = dict(type='object', properties={}, required=[], additionalProperties=False)
        entries = tools['result']['tools']
        self.assertEqual(len(entries), 3)
        self.assertEqual({t['name']: t['inputSchema'] for t in entries},
                         {'instruction_receive': request, 'instruction_status': request, 'instruction_list': empty})
        self.assertEqual(unknown['error']['code'], -32602)
        for reply, code in zip(calls[:-1], ['NOT_FOUND_OR_DENIED'] + ['INVALID_ARGUMENT'] * 3 + ['UNKNOWN_TOOL']):
            self.assertTrue(reply['result']['isError'])
            self.assertEqual(reply['result']['structuredContent'], dict(code=code))
        self.assertEqual(calls[-1]['result']['structuredContent'], dict(claims=[]))
        self.assertFalse((self.root / 'calls').exists())

    def test_two_processes_and_restart(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.receive(), range(2)))
        self.assertCountEqual([r.get('code', 'OK') for r in results], ['SPENT', 'OK'])
        self.assertEqual((self.root / 'calls').read_text().splitlines().count('consume'), 1)
        self.assertEqual(self.t.stages(), ['uncertain', 'consumed', 'executing', 'succeeded'])
        status, listing = self.rpc([self.call('status', **self.args), self.call('list')])
        row = status['result']['structuredContent']
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(listing['result']['structuredContent']['claims'], [row])
        self.assertEqual(server.claims(dict(self.config, bindings={'other': {}})), [])

    def test_recovery_ignores_unrelated_inactive_pairing(self):
        row = self.dispatch_local(self.endpoint)
        self.assertEqual(row['status'], 'succeeded')
        other = self.t.pins['audience'].replace(':zloop:', ':other:')
        self.save('inactive', dict(self.t.pins, audience=other, active=False))
        self.config['bindings'][other] = dict(self.binding, repoId='other', pins=str(self.root / 'inactive'))
        self.save('host.json', self.config)
        other_id = 'f1' * 32
        with fixture.closing(fixture.adapter.connect(self.t.db)) as db, db:
            db.execute("INSERT INTO claims (rid,audience,stage) VALUES (?,?,'succeeded')", (other_id, other))
        status, listing, hidden = self.rpc([self.call('status', **self.args), self.call('list'),
                                            self.call('status', requestId=other_id)])
        self.assertEqual(status['result']['structuredContent'], row)
        self.assertEqual(listing['result']['structuredContent'], dict(claims=[row]))
        self.assertEqual(hidden['result']['structuredContent'], dict(code='NOT_FOUND_OR_DENIED'))
        self.assertFalse((self.root / 'calls').exists())

    def test_receive_uses_only_valid_repo_credentials(self):
        other = self.t.pins['audience'].replace(':zloop:', ':other:')
        self.config['bindings'][other] = dict(self.binding, repoId='other', pins=str(self.root / 'missing'))
        self.binding.update(cert='active-cert', key='active-key')
        self.save('host.json', self.config)
        with patch.object(server, 'channel', return_value=self.endpoint) as channel:
            result = server.invoke(self.root / 'host.json', 'instruction_receive', self.args)
        self.assertEqual(result['status'], 'succeeded')
        channel.assert_called_once()
        self.assertEqual(channel.call_args.args[0]['cert'], 'active-cert')

    def test_cli_parity(self):
        self.save('plan', self.plan)
        for proof, expected in [(self.t.sign(flags=1), 'PROOF_INVALID'), (self.t.sign(), 'POLICY_DENIED')]:
            self.save('proof', proof)
            self.save('pins', dict(self.t.pins, roles=[]))
            cli = subprocess.run([sys.executable, fixture.adapter.__file__, 'verify', '--ledger', self.t.db,
                                  '--pins', self.root / 'pins', '--plan', self.root / 'plan',
                                  '--envelope', self.root / 'proof'], capture_output=True)
            self.assertEqual(parse(cli.stdout)['code'], expected)
            self.assertEqual(self.receive()['code'], expected)
        self.assertEqual(self.t.stages(), [])

    def test_target_drift_and_host_mismatch(self):
        path = self.root / 'host.json'
        with patch.object(server, 'channel', return_value=lambda *args: (self.root / 'proof').read_bytes()):
            for field, wrong in [('workspace', '/tmp'), ('repo', 'other'), ('commit', '0'*40)]:
                self.t.item['params'] = dict(self.plan['params'], **{field: wrong})
                self.save('proof', self.t.sign())
                with self.assertRaises(server.Denied):
                    server.invoke(path, 'instruction_receive', self.args)
            self.save('host.json', dict(self.config, installationId='other'))
            with self.assertRaisesRegex(ValueError, 'wrong binding'):
                server.invoke(path, 'instruction_receive', self.args)
        self.assertEqual(self.t.stages(), [])
        (self.repo / 'file').unlink()
        (self.repo / 'file').symlink_to(self.root / 'pins')
        with self.assertRaises(server.Denied):
            server.observed(self.binding)

    def test_multi_repo_only_uses_unique_paired_channel(self):
        aud = self.t.pins['audience']
        other = aud.replace(':zloop:', ':other:')
        proof = (self.root / 'proof').read_bytes()
        self.binding.update(cert='one', key='first')
        self.config['bindings'][other] = dict(self.binding, cert='two', key='second')
        first = Mock(return_value=proof)
        second = Mock(side_effect=server.ProofDenied())
        with patch.object(server, 'channel', side_effect=lambda c: {'one': first, 'two': second}[c['cert']]):
            self.assertEqual(server.lookup(self.config, self.rid), (aud, first, proof))
            second.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                server.lookup(self.config, self.rid)
            second.side_effect = None
            second.return_value = fixture.pack(dict(approval=dict(audience=other, requestId=self.rid)))
            self.assertIsNone(server.lookup(self.config, self.rid))
            for endpoint in (first, second):
                self.assertEqual([c.args for c in endpoint.call_args_list], [(self.rid, 'proof')] * 3)

    def prepare_install(self):
        driver = self.root / 'driver'
        params = parse(fixture.FIXTURE.read_bytes())['instruction']['params']
        params['profile'] = 'zloop.plugin.install/2'
        self.save('recipe', params)
        driver.write_text('#!/bin/sh\ncase "$1" in\nplan) cat "${0%/*}/recipe" ;;\n'
                          'execute) cat > "${0%/*}/executed"; echo true ;;\nesac\n')
        driver.chmod(0o700)
        self.binding.update(driver=str(driver), repo=params['repo'])
        self.save('host.json', self.config)
        self.save('pins', dict(self.t.pins, roles=['admin']))
        self.save('plan', dict(text='Install', params=dict(profile=params['profile'])))
        self.t.item.update(server.observed(self.binding))
        self.save('proof', self.t.sign())
        (self.root / 'consume').write_bytes(self.t.consume(dict(requestId=self.rid, **{
            k: self.t.item[k] for k in ('digest', 'audience', 'nonce')})))

    def test_driver_receives_only_verified_install_params(self):
        self.prepare_install()
        self.assertEqual(self.receive()['status'], 'succeeded')
        self.assertEqual(parse((self.root / 'executed').read_bytes()), self.t.item['params'])

    def dispatch_local(self, call):
        with patch.object(server, 'channel', return_value=call):
            return server.invoke(self.root / 'host.json', 'instruction_receive', self.args)

    def endpoint(self, rid, operation, body=None):
        if operation == 'outcome':
            return fixture.pack(dict(status=body['status']))
        return (self.root / operation).read_bytes()

    def test_no_slow_plan_after_final_clock_check(self):
        self.prepare_install()
        driver = server.run_driver
        operations = []
        dispatch = fixture.adapter.dispatch
        now = self.t.now
        launches = []

        def traced(path, operation, data):
            nonlocal now
            stage = self.t.stages()[-1:]
            operations.append((operation, stage))
            if operation == 'plan' and stage == ['executing']:
                now = self.t.item['expiresAt']
            if operation == 'execute':
                launches.append(now)
            return driver(path, operation, data)

        with patch.object(server, 'run_driver', traced), patch.object(
                fixture.adapter, 'dispatch', lambda *a, **kw: dispatch(*a, clock=lambda: now, **kw)):
            self.assertEqual(self.dispatch_local(self.endpoint)['status'], 'succeeded')
        self.assertEqual(launches, [self.t.now])
        self.assertEqual(operations, [('plan', []), ('plan', ['consumed']), ('execute', ['executing'])])

    def test_delayed_final_plan_refuses_expired_install(self):
        self.prepare_install()
        driver = server.run_driver
        dispatch = fixture.adapter.dispatch
        now = self.t.now

        def delayed(path, operation, data):
            nonlocal now
            if operation == 'plan' and self.t.stages():
                now = self.t.item['expiresAt']
            return driver(path, operation, data)

        with patch.object(server, 'run_driver', delayed), patch.object(
                fixture.adapter, 'dispatch', lambda *a, **kw: dispatch(*a, clock=lambda: now, **kw)):
            reply = self.dispatch_local(self.endpoint)
        self.assertEqual((reply['status'], reply['code']), ('refused', 'EXPIRED'))
        self.assertFalse((self.root / 'executed').exists())
        self.assertEqual(self.t.stages(), ['uncertain', 'consumed', 'refused'])

    def test_multiple_fetch_urls(self):
        self.git('remote', 'set-url', 'origin', 'local:changed')
        self.git('config', '--add', 'remote.origin.url', 'local:test')
        with self.assertRaises(server.Denied):
            server.observed(self.binding)

    def test_rewritten_fetch_url(self):
        self.git('config', 'url.local:changed.insteadOf', 'local:test')
        with self.assertRaises(server.Denied):
            server.observed(self.binding)

    def check_race(self, counter):
        barrier = Barrier(2)
        proof = fixture.pack(self.t.sign(count=counter))
        consumes = []

        def call(rid, operation, body=None):
            if operation == 'proof':
                barrier.wait(timeout=10)
                return proof
            if operation == 'consume':
                consumes.append(rid)
            return self.endpoint(rid, operation, body)

        with patch.object(server, 'channel', return_value=call), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: server.invoke(self.root / 'host.json', 'instruction_receive',
                                                           self.args), range(2)))
        self.assertEqual(consumes, [self.rid])
        self.assertCountEqual([r.get('code', 'OK') for r in results], ['OK', 'SPENT'])

    def test_late_proof_denial_returns_concurrent_claim(self):
        waiting, release = Event(), Event()
        path = self.root / 'host.json'

        def denied(rid, operation, body=None):
            self.assertEqual(operation, 'proof')
            waiting.set()
            self.assertTrue(release.wait(timeout=10))
            raise server.ProofDenied()

        with patch.object(server, 'channel', side_effect=[denied, self.endpoint]), ThreadPoolExecutor(1) as pool:
            delayed = pool.submit(server.invoke, path, 'instruction_receive', self.args)
            try:
                self.assertTrue(waiting.wait(timeout=10))
                winner = server.invoke(path, 'instruction_receive', self.args)
            finally:
                release.set()
            self.assertEqual(winner['status'], 'succeeded')
            self.assertEqual(delayed.result(), dict(winner, code='SPENT'))
        self.assertEqual(self.t.stages(), ['uncertain', 'consumed', 'executing', 'succeeded'])

    def test_proof_denial_without_claim_stays_denied(self):
        with patch.object(server, 'channel', return_value=Mock(side_effect=server.ProofDenied())):
            reply = server.invoke(self.root / 'host.json', 'instruction_receive', self.args)
        self.assertEqual(reply, dict(code='NOT_FOUND_OR_DENIED'))
        self.assertEqual(self.t.stages(), [])

    def test_zero_counter_race(self):
        self.check_race(0)

    def test_advancing_counter_race(self):
        self.check_race(2)

    def test_lost_outcome_is_not_a_replay(self):
        def call(rid, operation, body=None):
            if operation == 'outcome':
                raise TimeoutError
            return self.endpoint(rid, operation, body)

        reply = self.dispatch_local(call)
        self.assertEqual((reply['status'], reply['code']), ('succeeded', 'CHECK_STATUS'))
        self.assertEqual(self.dispatch_local(call)['code'], 'SPENT')

    def test_file_changed_during_consume(self):
        def call(rid, operation, body=None):
            if operation == 'consume':
                (self.repo / 'file').write_bytes(b'changed')
            return (self.root / operation).read_bytes()

        with patch.object(server, 'channel', return_value=call):
            reply = server.invoke(self.root / 'host.json', 'instruction_receive', self.args)
        self.assertEqual(reply['code'], 'POLICY_DENIED')
        self.assertEqual(self.t.stages(), ['uncertain', 'consumed', 'refused'])

    def test_doctor_checks_pins_without_disclosing_keys(self):
        from io import StringIO
        path = self.root / 'host.json'
        with patch.object(server, 'channel'), patch.object(sys, 'argv', ['host', 'doctor', '--config', str(path)]):
            for valid in (True, False):
                if not valid:
                    self.save('pins', dict(self.t.pins, cose='AAAA'))
                with patch('sys.stdout', new_callable=StringIO) as output:
                    self.assertEqual(server.main(), int(not valid))
                    report = json.loads(output.getvalue())
                    self.assertIs(report['ok'], valid)
                    self.assertNotIn(self.t.pins['public'], output.getvalue())
                    if valid:
                        self.assertIn(self.t.pins['audience'], report['audiences'])
                        self.assertEqual(report['version'], server.VERSION)

    def check_bad_config(self):
        from io import StringIO
        path = self.root / 'host.json'
        with patch.object(server, 'channel'), patch.object(sys, 'argv', ['host', 'doctor', '--config', str(path)]), \
                patch('sys.stdout', new_callable=StringIO) as output:
            self.assertEqual(server.main(), 1)
            self.assertEqual(json.loads(output.getvalue())['code'], 'CONFIG_INVALID')

    def check_extra_column(self, table):
        from io import StringIO
        with fixture.closing(fixture.adapter.connect(self.t.db)) as db:
            db.execute(f'ALTER TABLE {table} ADD COLUMN note TEXT')
        path = self.root / 'host.json'
        with patch.object(server, 'channel'), patch.object(sys, 'argv', ['host', 'doctor', '--config', str(path)]), \
                patch('sys.stdout', new_callable=StringIO) as output:
            self.assertEqual(server.main(), 0)
            self.assertTrue(json.loads(output.getvalue())['ok'])
        self.assertEqual(self.t.stages(), [])
        self.assertEqual(self.dispatch_local(self.endpoint)['status'], 'succeeded')
        self.assertEqual(self.t.stages(), ['uncertain', 'consumed', 'executing', 'succeeded'])

    def test_doctor_then_dispatch_with_extra_audit_column(self):
        self.check_extra_column('audit')

    def test_doctor_then_dispatch_with_extra_claims_column(self):
        self.check_extra_column('claims')

    def test_doctor_missing_counter(self):
        del self.t.pins['counter']
        self.save('pins', self.t.pins)
        self.check_bad_config()

    def test_doctor_missing_audit(self):
        with fixture.closing(fixture.adapter.connect(self.t.db)) as db:
            db.execute('DROP TABLE audit')
        self.check_bad_config()

    def test_doctor_unwritable_ledger(self):
        with fixture.closing(fixture.adapter.connect(self.t.db)) as db:
            db.execute('PRAGMA query_only=ON')
            with patch.object(fixture.adapter, 'connect', return_value=db):
                self.check_bad_config()

    def test_registration_requires_restricted_launcher(self):
        with patch.object(mcp_host.subprocess, 'run'), patch.object(sys, 'argv', [
                'host', 'install', '--home', str(self.root)]), patch('sys.stderr'), patch('sys.stdout'):
            with self.assertRaises(SystemExit):
                mcp_host.main()
        self.assertFalse((self.root / 'current').exists())

    def test_upgrade_failure_and_uninstall_preserve_ledger(self):
        with patch.object(mcp_host.subprocess, 'run') as run:
            launcher = Path('/usr/local/bin/zloop-stdio')
            payload = mcp_host.change(self.root, 'install', launcher)
            self.assertEqual(payload, dict(name='zloop', server=dict(command=str(launcher), args=[])))
            old = (self.root / 'current').resolve()
            run.side_effect = OSError
            with self.assertRaises(OSError):
                mcp_host.change(self.root, 'upgrade', launcher)
            self.assertEqual((self.root / 'current').resolve(), old)
            run.side_effect = None
            mcp_host.change(self.root, 'upgrade', launcher)
            self.assertNotEqual((self.root / 'current').resolve(), old)
            self.assertIsNone(mcp_host.change(self.root, 'uninstall')['server'])
            self.assertFalse((self.root / 'current').is_symlink())
            self.assertEqual(self.t.stages(), [])
            self.assertTrue((self.root / 'pins').is_file())


if __name__ == '__main__':
    unittest.main()
