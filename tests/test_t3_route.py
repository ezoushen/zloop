#!/usr/bin/env python3
"""T3 transports and direct T3 bindings route workers through T3 Code with layered preflight."""

import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import support


models = support.load_script('agent_models.py', 'agent_models')


class T3Schema(unittest.TestCase):
    def test_schema_accepts_t3_transports_environments_and_direct_bindings(self):
        from executor_config import validate_execution_config, validate_schema
        validate_schema({'transports': {'pi': [{'type': 't3', 'environment': 'peer-host'}]}},
                        'test', 'executors.schema.json')
        validate_schema({'models': {'gem': {
            'description': 'Gemini 4',
            'bindings': [{'transport': 't3', 'provider': 'antigravity_antigravity_pro',
                          'id': 'gemini-4-neon', 'environment': 'peer-host', 'thinking_option': 'thought_level'}]}}},
            'test', 'executors.schema.json')
        for bad in (
            {'transports': {'pi': [{'type': 't3', 'environment': 7}]}},
            {'transports': {'pi': [{'type': 't3', 'environment': {'label': 'peer-host'}}]}},
            {'transports': {'pi': [{'type': 't3', 'environment': '   '}]}},
            {'models': {'gem': {'description': 'G', 'bindings': [
                {'transport': 't3', 'provider': 'antigravity_antigravity_pro', 'id': 'g', 'environment': '  '}]}}},
            {'executor_types': {'t3': {'type': 't3'}}},
            {'runtimes': {'pi': {'executors': {'t3': {'type': 't3'}}}}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_schema(bad, 'test', 'executors.schema.json')
        # Unknown provider with thinking needs thinking_option; known providers do not.
        with self.assertRaisesRegex(ValueError, 'thinking_option'):
            validate_execution_config({'models': {'x': {
                'description': 'x', 'thinking': {'default': 'high', 'allowed': ['high']},
                'bindings': [{'transport': 't3', 'provider': 'custom_provider', 'id': 'm1'}]}}}, 'test')

    def test_opencode_t3_route_refused(self):
        # Rule: resolution never picks T3 for an OpenCode worker, even for a catalog that skipped validation.
        def expand(host, bindings, transports):
            catalog = {'worker': ({'description': 'Worker', 'bindings': bindings}, 'test')}
            return models.expand_model('worker', catalog, transports, host)

        native = [{'runtime': 'opencode', 'id': 'openai/gpt-new'}]
        direct = [{'transport': 't3', 'provider': 'opencode', 'id': 'openai/gpt-new'}]
        cases = [(native, {'opencode': (['t3'], 'test')}),
                 (direct, {}),
                 ([{'runtime': 'pi', 'id': 'pi-model'}], {'pi': ([{'type': 't3', 'provider': 'opencode'}], 'test')})]
        for host in ('antigravity', 'claude', 'opencode'):
            for bindings, transports in cases:
                instance, reason = expand(host, bindings, transports)
                self.assertIsNone(instance, (host, bindings, transports))
                self.assertRegex(reason, r'OS sandbox.*Herdr.*ADRs 0021 and 0022')


class ExplicitGate(unittest.TestCase):
    """T3 routing activates only by transports or direct T3 bindings, never by environment detection."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop t3 gate ')
        self.addCleanup(tmp.cleanup)
        machine = tempfile.TemporaryDirectory(prefix='zloop machine ')
        self.addCleanup(machine.cleanup)
        env = patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', HERDR_ENV=''))
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(tmp.name)
        self.user = self.root / 'executors.json'
        self.user.write_text(json.dumps({
            'models': {'sol': {'description': 'Implementation and repair.',
                               'bindings': [{'runtime': 'pi', 'id': 'pi-sol'}]}},
            'transports': {'pi': ['t3']},
            'agents': {'reviewer': {'model': 'sol'}}}))
        home = self.root / 't3home' / 'userdata'
        home.mkdir(parents=True)
        (home / 'server-runtime.json').write_text('{}')
        import stat
        directory = self.root / 'bin'
        directory.mkdir(exist_ok=True)
        t3 = directory / 't3'
        t3.write_text('#!' + sys.executable + '\nimport json, sys\n'
                      'print(json.dumps([{"threadId": "th-1"}]))\n')
        t3.chmod(stat.S_IRWXU)
        env2 = patch.dict(os.environ, {'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                                       'T3CODE_HOME': str(self.root / 't3home')})
        env2.start()
        self.addCleanup(env2.stop)

    def resolve(self, host='codex', **task):
        return models.resolve_execution(self.root, self.user, host, 'reviewer', task)

    def test_a_configured_t3_transport_selects_without_any_environment_marker(self):
        result = self.resolve()
        self.assertEqual((result['executor_type'], result['executor_context']), ('t3', 't3'))
        self.assertEqual(result['settings'], {'model': 'pi-sol', 'provider': 'pi'})
        self.assertEqual(result['t3_option'], 'thinking')
        self.assertEqual(result['executor_guide'], str(models.ROOT / 'hosts/t3.md'))
        self.assertFalse(result['native_dispatch'])

    def test_earlier_transport_beats_t3_and_removing_t3_leaves_resolution_identical(self):
        config = {
            'models': {'sol': {'description': 'Implementation and repair.',
                               'bindings': [{'runtime': 'pi', 'id': 'pi-sol'}]}},
            'transports': {'pi': [{'type': 'subagent', 'agent': 'pi-bridge', 'callers': ['codex']}, 't3']},
            'agents': {'reviewer': {'model': 'sol'}}}
        self.user.write_text(json.dumps(config))
        with_t3 = self.resolve(host='codex')
        without = dict(config, transports={'pi': [config['transports']['pi'][0]]})
        self.user.write_text(json.dumps(without))
        result = self.resolve(host='codex')
        self.assertEqual((result['executor_type'], result['executor_context']), ('subagent', 'codex'))
        self.assertEqual(result, with_t3)
        self.assertFalse(result['native_dispatch'])

    def test_antigravity_dispatch_uses_only_t3_and_keeps_the_worker_provider(self):
        config = json.loads(self.user.read_text())
        config['models']['sol']['roles'] = ['builder', 'verifier']
        config['models']['direct'] = {'description': 'Reviewer', 'bindings': [
            {'transport': 't3', 'provider': 'antigravity', 'id': 'gemini-4-neon'}]}
        config['agents']['reviewer']['model'] = 'direct'
        config['transports']['pi'] = ['herdr', 'subagent', 't3']
        self.user.write_text(json.dumps(config))
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            self.assertEqual(self.resolve('antigravity')['t3_provider'], 'antigravity')
            for agent, job in (('builder', 'ticket'), ('verifier', 'e2e-gate')):
                route = models.resolve_execution(self.root, self.user, 'antigravity', agent, {},
                                                 job=job, candidate='sol')
                self.assertEqual((route['host'], route['executor_type'], route['target_runtime']),
                                 ('antigravity', 't3', 'pi'))
            config['transports']['pi'].remove('t3')
            self.user.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, 'No eligible candidates'):
                models.resolve_execution(self.root, self.user, 'antigravity', 'builder', {}, job='ticket')
            with self.assertRaisesRegex(ValueError, 'Unknown target runtime'):
                models.resolve_execution(self.root, self.user, 'pi', 'reviewer', {}, target_runtime='antigravity')

    def test_no_t3_transport_means_no_t3_even_inside_herdr(self):
        self.user.write_text(json.dumps({
            'models': {'sol': {'description': 'Implementation and repair.',
                               'bindings': [{'runtime': 'pi', 'id': 'pi-sol'}]}},
            'transports': {'pi': ['subagent', 'herdr']},
            'agents': {'reviewer': {'model': 'sol'}}}))
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            result = self.resolve()
        self.assertEqual((result['executor_type'], result['executor_context']), ('herdr', 'herdr'))

    def test_direct_t3_bindings_route_through_t3_and_carry_provider_options(self):
        import t3_preflight
        self.user.write_text(json.dumps({
            'models': {
                'gemini-neon': {
                    'description': 'Balanced frontier coding and review.',
                    'thinking': {'default': 'high', 'allowed': ['medium', 'high', 'xhigh']},
                    'bindings': [
                        {'transport': 't3', 'provider': 'antigravity_antigravity_pro', 'id': 'gemini-4-neon'},
                        {'transport': 't3', 'provider': 'cursor', 'id': 'gemini-4-neon'},
                    ],
                },
            },
            'agents': {'reviewer': {'model': 'gemini-neon'}},
        }))
        anti = models.resolve_execution(self.root, self.user, 'claude', 'reviewer', {}, job='diff-review',
                                        target_provider='antigravity_antigravity_pro')
        self.assertEqual((anti['executor_type'], anti['t3_provider']), ('t3', 'antigravity_antigravity_pro'))
        self.assertEqual(anti['settings'], {
            'model': 'gemini-4-neon', 'effort': 'high', 'provider': 'antigravity_antigravity_pro'})
        self.assertEqual(t3_preflight.launch_arguments(anti)['target'], {
            'providerInstanceId': 'antigravity_antigravity_pro', 'model': 'gemini-4-neon',
            'options': {'thought_level': 'high'}})
        cur = models.resolve_execution(self.root, self.user, 'codex', 'reviewer', {}, job='diff-review',
                                       target_provider='cursor')
        self.assertEqual((cur['executor_type'], cur['t3_provider']), ('t3', 'cursor'))
        self.assertEqual(t3_preflight.launch_arguments(cur)['target'], {
            'providerInstanceId': 'cursor', 'model': 'gemini-4-neon',
            'options': {'reasoning_effort': 'high'}})
        # Even inside Herdr, direct T3 bindings stay on T3 and never fall back to Herdr.
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            in_herdr = models.resolve_execution(self.root, self.user, 'pi', 'reviewer', {}, job='diff-review')
            self.assertEqual(in_herdr['executor_type'], 't3')
            self.assertEqual(in_herdr['t3_provider'], 'antigravity_antigravity_pro')


class ResolverPreflight(unittest.TestCase):
    """The resolver runs the layered T3 preflight before returning a t3 route; a failing environment refuses
    with the layer's reason."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop t3 resolver preflight ')
        self.addCleanup(tmp.cleanup)
        machine = tempfile.TemporaryDirectory(prefix='zloop machine ')
        self.addCleanup(machine.cleanup)
        env = patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', HERDR_ENV=''))
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(tmp.name)
        self.user = self.root / 'executors.json'
        self.user.write_text(json.dumps({
            'models': {'sol': {'description': 'Implementation and repair.',
                               'bindings': [{'runtime': 'pi', 'id': 'pi-sol'}]}},
            'transports': {'pi': ['t3']},
            'agents': {'reviewer': {'model': 'sol'}}}))

    def resolve(self):
        return models.resolve_execution(self.root, self.user, 'codex', 'reviewer', {})

    def stub_t3(self, *, server=True, project=True):
        import stat
        directory = self.root / 'bin'
        directory.mkdir(exist_ok=True)
        executable = directory / 't3'
        body = (json.dumps([{'threadId': 'th-1'}]) if server and project else
                ('No T3 Code project matches. Pass a project id or a path inside a project.' if server
                 else 'No running T3 Code server uses /home. Start T3 Code, then retry.'))
        code = 0 if server else 1
        executable.write_text('#!' + sys.executable + '\n' + f'''
import sys
print({body!r})
sys.exit({code})
''')
        executable.chmod(stat.S_IRWXU)
        return patch.dict(os.environ, {'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                                       'T3CODE_HOME': str(self.root / 't3home')})

    def home_marker(self):
        home = self.root / 't3home' / 'userdata'
        home.mkdir(parents=True, exist_ok=True)
        (home / 'server-runtime.json').write_text('{}')

    def test_a_dead_environment_refuses_with_the_layers_reason(self):
        self.home_marker()
        with self.stub_t3(server=False):
            with self.assertRaisesRegex(ValueError, 'server'):
                self.resolve()

    def test_a_missing_home_refuses_before_any_cli_call(self):
        with self.stub_t3():
            with self.assertRaisesRegex(ValueError, 'home'):
                self.resolve()


class EnvironmentTarget(unittest.TestCase):
    """A t3 transport or binding may name a linked environment."""

    PEER = {'environmentId': 'env-peer-1', 'label': 'peer', 'urls': ['https://peer.example:3773'],
            'access': 'approval-required', 'status': 'reachable'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop t3 environment ')
        self.addCleanup(tmp.cleanup)
        machine = tempfile.TemporaryDirectory(prefix='zloop machine ')
        self.addCleanup(machine.cleanup)
        env = patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', HERDR_ENV=''))
        env.start()
        self.addCleanup(env.stop)
        self.root = Path(tmp.name)
        self.user = self.root / 'executors.json'
        self.write_route(environment=None, agent='reviewer')

    def write_route(self, environment, agent='reviewer'):
        route = {'type': 't3'}
        if environment is not None:
            route['environment'] = environment
        self.user.write_text(json.dumps({
            'models': {'sol': {'description': 'Implementation and repair.',
                               'bindings': [{'runtime': 'pi', 'id': 'pi-sol'}]}},
            'transports': {'pi': [route]},
            'agents': {agent: {'model': 'sol'}}}))

    def stub_t3(self, links, *, environment_fails=False):
        import stat
        directory = self.root / 'bin'
        directory.mkdir(exist_ok=True)
        executable = directory / 't3'
        executable.write_text('#!' + sys.executable + '\n' + f'''
import json, sys
args = sys.argv[1:]
with open({str(self.root / 'argv.log')!r}, 'a') as log:
    log.write(' '.join(args) + chr(10))
if args[:2] == ['environment', 'list'] and '--json' in args:
    if {environment_fails!r}:
        sys.exit(3)
    print(json.dumps({links!r} if {links!r} is not None else []))
    sys.exit(0)
print(json.dumps([{{'threadId': 'th-1'}}]))
sys.exit(0)
''')
        executable.chmod(stat.S_IRWXU)
        env = patch.dict(os.environ, {'PATH': str(directory) + os.pathsep + os.environ['PATH'],
                                      'T3CODE_HOME': str(self.root / 't3home')})
        env.start()
        self.addCleanup(env.stop)
        home = self.root / 't3home' / 'userdata'
        home.mkdir(parents=True, exist_ok=True)
        (home / 'server-runtime.json').write_text('{}')

    def calls(self):
        log = self.root / 'argv.log'
        return log.read_text().splitlines() if log.exists() else []

    def resolve(self, agent='reviewer'):
        return models.resolve_execution(self.root, self.user, 'codex', agent, {})

    def test_a_route_naming_a_linked_environment_resolves_carrying_it(self):
        self.stub_t3([self.PEER])
        self.write_route('peer')
        result = self.resolve()
        self.assertEqual((result['executor_type'], result['executor_context']), ('t3', 't3'))
        self.assertEqual(result['environment'], 'env-peer-1')
        self.assertEqual((result['environment_access']['id'], result['environment_access']['label'],
                          result['environment_access']['access']), ('env-peer-1', 'peer', 'approval-required'))
        self.assertIn('environment list --json', self.calls())

    def test_a_route_naming_an_unlinked_environment_refuses_at_the_environment_layer(self):
        self.stub_t3([self.PEER])
        self.write_route('nowhere')
        with self.assertRaisesRegex(ValueError, "environment.*unlinked.*'nowhere'"):
            self.resolve()

    def test_a_route_naming_a_silent_environment_refuses_unreachable(self):
        self.stub_t3([dict(self.PEER, status='unreachable')])
        self.write_route('peer')
        with self.assertRaisesRegex(ValueError, 'environment.*unreachable'):
            self.resolve()

    def test_a_route_narrower_than_the_link_refuses_at_the_ceiling(self):
        self.stub_t3([self.PEER])
        self.write_route('peer', agent='builder')
        with self.assertRaisesRegex(ValueError, 'environment.*ceiling.*auto-accept-edits'):
            self.resolve(agent='builder')

    def test_without_an_environment_field_the_resolution_asks_the_environment_source_nothing(self):
        self.stub_t3([self.PEER])
        result = self.resolve()
        self.assertEqual((result['executor_type'], result['executor_context']), ('t3', 't3'))
        self.assertNotIn('environment', result)
        self.assertNotIn('environment list', ' '.join(self.calls()))


if __name__ == '__main__':
    unittest.main()
