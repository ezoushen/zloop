#!/usr/bin/env python3
"""Schema validation, transports, bounded thinking, profiles, and native subagent dispatch."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jsonschema import Draft202012Validator

import support
import executor_config


models = support.load_script('agent_models.py', 'agent_models')


def fails(operation):
    try:
        operation()
    except ValueError:
        return
    raise AssertionError('Expected validation failure')


class Executors(unittest.TestCase):
    """Executor configuration, routing profiles, and transport/thinking enforcement."""

    def setUp(self):
        machine = tempfile.TemporaryDirectory(prefix='zloop machine ')
        self.addCleanup(machine.cleanup)
        environment = patch.dict(os.environ, support.isolated_env(machine.name))
        environment.start()
        self.addCleanup(environment.stop)

    def test_opencode_t3_transport_and_binding_refused(self):
        # Rule: OpenCode workers launch only through Herdr's sandbox, so no configuration may put one on T3.
        def binding(provider):
            return {'models': {'worker': {'description': 'Worker', 'bindings': [
                {'transport': 't3', 'provider': provider, 'id': 'openai/gpt-new'}]}}}

        refused = [
            {'transports': {'opencode': ['t3']}},
            {'transports': {'opencode': ['herdr', {'type': 't3', 'provider': 'custom'}]}},
            {'transports': {'pi': [{'type': 't3', 'provider': 'opencode'}]}},
            binding('opencode'),
            binding('opencode_work'),
        ]
        for data in refused:
            with self.assertRaisesRegex(ValueError, r'OS sandbox.*Herdr.*ADRs 0021 and 0022', msg=data):
                executor_config.validate_execution_config(data, 'test')
        executor_config.validate_execution_config({'transports': {'opencode': ['herdr'], 'pi': ['t3']}}, 'test')
        executor_config.validate_execution_config(binding('cursor'), 'test')

    def test_routing_profiles_select_validate_and_reject_unknown(self):
        with tempfile.TemporaryDirectory(prefix='zloop profiles ') as tmp:
            root = Path(tmp)
            user = root / 'user.json'
            data = {'profiles': {'balanced': {}}}
            user.write_text(json.dumps(data))
            cli = [sys.executable, '-B', str(models.ROOT / 'scripts/agent_models.py'), '--repo', str(root),
                   '--user-executors', str(user), '--host', 'claude', '--job', 'diff-review',
                   '--config-profile', 'balanced']
            with patch.dict(os.environ, {'ZLOOP_PROFILE': '', 'ZLOOP_SESSION': '', 'HERDR_ENV': ''}):
                result = subprocess.run(cli, capture_output=True, text=True, check=True)
                resolved = json.loads(result.stdout)
                assert resolved['config_profile'] == 'balanced'
                assert resolved['router'] == {'type': 'profile', 'profile': 'balanced'}
                assert resolved['executor'] == 'native'
                result = subprocess.run(cli[:-1] + ['missing'], capture_output=True, text=True)
                assert result.returncode != 0 and 'Unknown routing profile' in result.stderr
            for invalid in ({'profiles': {'': {}}}, {'profiles': {'balanced': {'unknown': {}}}},
                            {'profiles': {'balanced': {'agents': {}}}}):
                fails(lambda invalid=invalid: executor_config.validate_execution_config(invalid, 'test'))

    def test_the_resolver_takes_the_host_and_refuses_the_old_flag(self):
        with tempfile.TemporaryDirectory(prefix='zloop host flag ') as tmp:
            root = Path(tmp)
            cli = [sys.executable, '-B', str(models.ROOT / 'scripts/agent_models.py'), '--repo', str(root),
                   '--user-executors', str(root / 'absent.json'), '--agent', 'reviewer']
            with patch.dict(os.environ, {'ZLOOP_PROFILE': '', 'ZLOOP_SESSION': '', 'HERDR_ENV': ''}):
                accepted = subprocess.run(cli + ['--list-candidates', '--host', 'codex'],
                                          capture_output=True, text=True)
                assert accepted.returncode == 0, accepted.stderr
                resolved = json.loads(accepted.stdout)
                assert resolved['host'] == 'codex' and support.RETIRED_HOST_WORD not in resolved
                refused = subprocess.run(cli + ['--host', 'codex', f'--{support.RETIRED_HOST_WORD}', 'codex'],
                                         capture_output=True, text=True)
                assert refused.returncode == 2 and f'unrecognized arguments: --{support.RETIRED_HOST_WORD}' in refused.stderr, refused.stderr

    def test_schemas_precedence_thinking_bounds_and_native_profiles(self):
        for path in (models.ROOT / 'schemas').rglob('*.schema.json'):
            Draft202012Validator.check_schema(json.loads(path.read_text()))
        with tempfile.TemporaryDirectory(prefix='zloop executors ') as tmp, \
                patch.dict(os.environ, {'ZLOOP_PROFILE': '', 'HERDR_ENV': '1'}):
            root = Path(tmp)
            user = root / 'user/executors.json'
            project = root / '.zloop/executors.json'

            def resolve(host='claude', agent='reviewer', adaptive_thinking=None, **task):
                return models.resolve_execution(root, user, host, agent, task,
                                                adaptive_thinking=adaptive_thinking,
                                                worktree=root / 'worktree', reports=root / 'reports')

            for host in ('claude', 'codex', 'pi'):
                for agent in models.AGENTS:
                    result = resolve(host, agent)
                    assert result['executor'] == 'native' and result['native_dispatch']
                    assert result['settings'] == {}
            assert list(root.iterdir()) == []
            fails(lambda: resolve(adaptive_thinking='high'))
            user.parent.mkdir()
            project.parent.mkdir()

            adaptive_model = {
                'description': 'Bounded reviewer.',
                'thinking': {'default': 'high', 'allowed': ['low', 'medium', 'high', 'xhigh']},
                'bindings': [{'runtime': host, 'id': 'chosen-model'} for host in ('claude', 'codex', 'pi', 'opencode')],
            }
            locked_model = {
                'description': 'Locked reviewer.',
                'thinking': {'default': 'high', 'allowed': ['high']},
                'bindings': [{'runtime': host, 'id': 'chosen-model'} for host in ('claude', 'codex', 'pi', 'opencode')],
            }
            user.write_text(json.dumps({
                'transports': {'claude': ['subagent'], 'codex': ['subagent'], 'pi': ['subagent'], 'opencode': ['herdr']},
                'models': {'adapt': adaptive_model, 'locked': locked_model},
                'agents': {'reviewer': {'model': 'adapt'}},
            }))
            before = user.read_bytes()

            for host in models.WORKER_RUNTIMES:
                result = resolve(host, adaptive_thinking='xhigh')
                assert result['settings'] == {'model': 'chosen-model', 'effort': 'xhigh'}
                assert result['thinking_baseline'] == 'high'
                assert result['sources']['effort'] == 'adaptive thinking'
                assert resolve(host)['settings']['effort'] == 'high'
                assert Path(result['executor_guide']).is_file()
                assert result['host'] == host and support.RETIRED_HOST_WORD not in result
            fails(lambda: resolve(adaptive_thinking='xhigh', effort='low'))
            fails(lambda: resolve(adaptive_thinking='native'))
            fails(lambda: resolve(adaptive_thinking='bad label'))

            project.write_text(json.dumps({'agents': {'reviewer': {'model': 'locked'}}}))
            fails(lambda: resolve(adaptive_thinking='xhigh'))
            assert resolve()['settings']['effort'] == 'high'
            fails(lambda: resolve(effort='low'))

            project.write_text(json.dumps({'agents': {'reviewer': None}}))
            assert resolve()['native_dispatch'] and resolve()['settings'] == {}

            project.write_text('{broken')
            fails(resolve)
            project.write_text('{}')
            assert user.read_bytes() == before

            named = {'transports': {'claude': [{'type': 'subagent', 'agent': 'plugin:delegate'}]},
                     'models': {'adapt': adaptive_model}, 'agents': {'reviewer': {'model': 'adapt'}}}
            user.write_text(json.dumps(named))
            cli = [sys.executable, '-B', str(models.ROOT / 'scripts/agent_models.py'),
                   '--repo', str(root), '--user-executors', str(user), '--host', 'claude', '--job', 'diff-review']
            # Non-native named delegates and Herdr refuse --profile.
            assert subprocess.run(cli + ['--profile'], capture_output=True).returncode != 0
            user.write_text(json.dumps({'transports': {'claude': ['subagent']},
                                        'models': {'adapt': {'description': 'd', 'bindings': [{'runtime': 'claude', 'id': 'opus'}]}},
                                        'agents': {'reviewer': {'model': 'adapt'}}}))
            profiled = subprocess.run(cli + ['--profile'], capture_output=True, text=True, check=True)
            assert 'model: "opus"' in json.loads(profiled.stdout)['native_profile']['content']

            invalid = [
                [],
                {'agents': {'unknown-role': {'model': 'sol'}}},
                {'schema': {}},
                {'executors': {}},
                {'routes': {'reviewer': {'executor': 'herdr'}}},
                {'executor_types': {}},
                {'runtimes': {'codex': {'executors': {}}}},
                {'models': {'m': {'description': 'd', 'bindings': [{'runtime': 'codex', 'id': 'bad\n'}]}}},
                {'transports': {'claude': [{'type': 'subagent', 'agent': ''}]}},
                {'transports': {'claude': [{'type': 'skill'}]}},
                {'transports': {'claude': [{'type': 'bash'}]}},
                {'models': {'m': {'description': 'd', 'thinking': 'high', 'bindings': [{'runtime': 'codex', 'id': 'x'}]}}},
            ]
            for value in invalid:
                fails(lambda value=value: executor_config.validate_execution_config(value, 'test'))
            # An editor's $schema value cannot replace bundled validation or trigger a fetch.
            executor_config.validate_execution_config({'$schema': 'https://invalid.example/schema',
                                                       'agents': {'builder': None}}, 'test')


if __name__ == '__main__':
    unittest.main()
