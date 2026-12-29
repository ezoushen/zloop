#!/usr/bin/env python3
"""Native unconfigured fallback, native Claude profiles, OpenCode sandbox rules, and CLI validation."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support
import executor_config


SCRIPT = support.script('agent_models.py')
models = support.load_script('agent_models.py', 'agent_models')


class NativeFallbackAndValidation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='zloop models ')
        self.addCleanup(tmp.cleanup)
        machine = tempfile.TemporaryDirectory(prefix='zloop machine ')
        self.addCleanup(machine.cleanup)
        environment = patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', HERDR_ENV=''))
        environment.start()
        self.addCleanup(environment.stop)
        self.root = Path(tmp.name)
        self.user = self.root / 'user/executors.json'

    def resolve(self, host='codex', agent='reviewer', **task):
        return models.resolve_execution(self.root, self.user, host, agent, task)

    def test_reads_without_configuration_use_native_and_write_nothing(self):
        for host in models.HOSTS:
            for agent in models.AGENTS:
                if host == 'antigravity':
                    with self.assertRaisesRegex(models.NoRoute, 'T3'):
                        self.resolve(host, agent)
                    continue
                if host == 'opencode':
                    with self.assertRaisesRegex(ValueError, 'native OpenCode dispatch is not supported'):
                        self.resolve(host, agent)
                    continue
                result = self.resolve(host, agent)
                assert result['executor'] == 'native' and result['native_dispatch'] is True
                assert result['settings'] == result['sources'] == {}
                if host == 'claude':
                    assert models.native_profile(result) is None
        assert list(self.root.iterdir()) == []  # Reads do not opt the user in.

    def test_invalid_configuration_is_rejected_and_left_unchanged(self):
        cfg = self.root / '.zloop/executors.json'
        cfg.parent.mkdir()
        for data in ('{broken', '[]', '{"models": []}', '{"agents":{"unknown":{}}}',
                     '{"models":{"m":{"description":"d","bindings":[]}}}',
                     '{"models":{"m":{"description":"d","bindings":[{"runtime":"codex","id":"bad\\nid"}]}}}'):
            cfg.write_text(data)
            with self.assertRaises(ValueError, msg=data):
                self.resolve()
            assert cfg.read_text() == data

    def test_claude_profiles_carry_agent_tools_principles_and_requested_settings(self):
        for agent in models.AGENTS:
            source = (models.ROOT / 'agents' / f'{agent}.md').read_text()
            _, header, body = source.split('---', 2)
            assert not any(line.startswith(('model:', 'effort:')) for line in header.splitlines())
            result = self.resolve('claude', agent, model='opus', effort='high')
            profile = models.native_profile(result)
            text = profile['content']
            assert 'model: "opus"' in text and 'effort: "high"' in text
            # The agent's own body is the system prompt; zloop's keys stay out of Claude's frontmatter.
            assert text.endswith(body) and '## Principles' in text
            assert '\nwrites:' not in text and '\ncore_skills:' not in text
            for line in source.splitlines():
                if line.startswith(('tools: ', 'disallowedTools: ')):
                    key, value = line.split(': ', 1)
                    assert f'{key}: {json.dumps(value)}' in text
            assert profile == models.native_profile(result)
            assert profile['name'] != models.native_profile(self.resolve('claude', agent, effort='low'))['name']
            model_only = models.native_profile(self.resolve('claude', agent, model='opus'))['content']
            assert 'model: "opus"' in model_only and '\neffort:' not in model_only
            effort_only = models.native_profile(self.resolve('claude', agent, effort='high'))['content']
            assert 'effort: "high"' in effort_only and '\nmodel:' not in effort_only
        with self.assertRaises(ValueError, msg='Claude accepted ultra'):
            models.native_profile(self.resolve('claude', effort='ultra'))

    def test_a_claude_profile_is_generated_from_an_agent_whose_list_fields_are_block_lists(self):
        agents = self.root / 'plugin/agents'
        agents.mkdir(parents=True)
        source = (models.ROOT / 'agents/builder.md').read_text()
        skills = [line for line in source.splitlines() if line.startswith('core_skills:')][0]
        block = 'core_skills:\n' + ''.join(f'  - {name}\n' for name in json.loads(skills.split(': ', 1)[1]))
        (agents / 'builder.md').write_text(source.replace(skills + '\n', block))
        with patch.object(models, 'ROOT', self.root / 'plugin'):
            text = models.native_profile(self.resolve('claude', 'builder', model='opus'))['content']
        assert 'model: "opus"' in text and '\ntools: "Read, Edit, Write' in text, text
        assert '\ncore_skills:' not in text and '  - ' not in text.split('\n---\n')[0], text

    def test_opencode_subagent_transport_is_refused_and_native_dispatch_blocked(self):
        for entry in ('subagent', {'type': 'subagent', 'agent': 'opencode-worker', 'callers': ['claude']}):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, 'native OpenCode dispatch is not supported'):
                executor_config.validate_execution_config({'transports': {'opencode': [entry]}}, 'test')
        config = self.root / 'executors.json'
        config.write_text(json.dumps({
            'models': {'worker': {'description': 'OpenCode worker',
                                  'bindings': [{'runtime': 'opencode', 'id': 'openai/gpt-5'}]}},
            'jobs': {'diff-review': {'candidates': ['worker']}}}))
        for host in models.HOSTS:
            with self.subTest(host=host):
                result = subprocess.run([
                    sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
                    '--user-executors', str(config), '--host', host, '--job', 'diff-review'],
                    capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                if host == 'opencode':
                    self.assertIn('native OpenCode dispatch is not supported', result.stderr)
                    self.assertIn('Herdr', result.stderr)
                    self.assertIn('hosts/opencode/workers.md', result.stderr)

    def test_opencode_herdr_candidate_keeps_its_api_launch(self):
        config = self.root / 'executors.json'
        config.write_text(json.dumps({
            'models': {'worker': {'description': 'OpenCode worker',
                                  'bindings': [{'runtime': 'opencode', 'id': 'openai/gpt-5'}]}},
            'transports': {'opencode': ['herdr']},
            'jobs': {'diff-review': {'candidates': ['worker']}}}))
        result = subprocess.run([
            sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
            '--user-executors', str(config), '--host', 'opencode', '--job', 'diff-review',
            '--reports', str(self.root / 'reports')],
            capture_output=True, text=True, env=dict(os.environ, HERDR_ENV='1'))
        self.assertEqual(result.returncode, 0, result.stderr)
        route = json.loads(result.stdout)
        self.assertEqual(route['executor'], 'herdr')
        self.assertEqual(route['target_runtime'], 'opencode')
        self.assertEqual(route['launch']['api'], {
            'method': 'POST', 'path': '/api/session', 'body': {
                'agent': 'build', 'model': {'providerID': 'openai', 'id': 'gpt-5'},
                'permissions': [{'action': action, 'resource': '*', 'effect': 'deny'}
                                for action in ('edit', 'subagent')]}})

    def test_opencode_default_native_route_is_refused(self):
        result = subprocess.run([
            sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
            '--user-executors', str(self.root / 'absent.json'),
            '--host', 'opencode', '--job', 'diff-review'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('native OpenCode dispatch is not supported', result.stderr)
        self.assertIn('Herdr', result.stderr)

    def test_opencode_host_cannot_render_a_native_profile(self):
        result = subprocess.run([
            sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
            '--user-executors', str(self.root / 'absent.json'),
            '--host', 'opencode', '--job', 'diff-review', '--profile'],
            capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('--profile is only for Claude', result.stderr)

    def test_cli_rejects_malformed_arguments(self):
        args = [sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
                '--user-executors', str(self.root / 'missing.json'),
                '--host', 'codex', '--agent', 'reviewer']
        cli = subprocess.run(args[:-2] + ['--job', 'diff-review', '--model', 'native'],
                             capture_output=True, text=True, check=True)
        assert json.loads(cli.stdout)['settings'] == {}
        assert subprocess.run(args + ['--profile'], capture_output=True).returncode != 0
        assignment = self.root / 'assignment.txt'
        assignment.write_text('Review the pinned range.\n')
        args = args[:-2] + ['--job', 'diff-review']
        for value in ('Assignment prose instead of a file path.', 'long assignment ' * 30, str(self.root)):
            failed = subprocess.run(args + ['--user-executors', str(self.root / 'missing.json'),
                                            '--assignment', value], capture_output=True, text=True)
            assert failed.returncode == 2, failed.stdout + failed.stderr
            assert '--assignment requires a readable UTF-8 text file path' in failed.stderr, failed.stderr
        for flag, values in (('--eligible-candidates', ('luna,sol', '"sol"', 'null')),
                             ('--eligible-thinking', ('opus=medium', '["medium"]'))):
            for value in values:
                failed = subprocess.run(args + ['--user-executors', str(self.root / 'missing.json'),
                                                '--assignment', str(assignment), flag, value],
                                        capture_output=True, text=True)
                assert failed.returncode == 2, failed.stdout + failed.stderr
                assert flag + ' expects inline JSON, for example' in failed.stderr, failed.stderr

    def test_a_launch_route_needs_a_job_which_selects_its_agent(self):
        base = [sys.executable, '-B', str(SCRIPT), '--repo', str(self.root),
                '--host', 'codex', '--user-executors', str(self.root / 'missing.json')]
        failed = subprocess.run(base + ['--agent', 'reviewer'], capture_output=True, text=True)
        assert failed.returncode == 2 and 'a launch route requires --job' in failed.stderr, failed.stderr
        listed = subprocess.run(base + ['--agent', 'reviewer', '--list-candidates'], capture_output=True, text=True)
        assert listed.returncode == 0, listed.stderr
        launched = json.loads(subprocess.run(base + ['--job', 'diff-review'], capture_output=True, text=True,
                                             check=True).stdout)
        assert (launched['agent'], launched['job']) == ('reviewer', 'diff-review')
        with self.assertRaisesRegex(ValueError, "Job 'ticket' is done by builder, not reviewer"):
            models.resolve_execution(self.root, self.root / 'missing.json', 'codex', 'reviewer', {}, job='ticket')


@unittest.skipUnless(os.environ.get('ZLOOP_NATIVE') == '1', 'set ZLOOP_NATIVE=1 to check installed CLIs')
class NativeProfiles(unittest.TestCase):
    def test_claude_validates_generated_profiles(self):
        with tempfile.TemporaryDirectory(prefix='zloop native models ') as tmp:
            root = Path(tmp)
            env = dict(os.environ)
            env['CLAUDE_CONFIG_DIR'] = str(root / 'claude-config')
            Path(env['CLAUDE_CONFIG_DIR']).mkdir()
            for agent in models.AGENTS:
                settings = {'model': 'opus', 'effort': 'high'}
                profile = models.native_profile({'host': 'claude', 'agent': agent, 'settings': settings})
                path = root / profile['path']
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(profile['content'])
                for partial in ({'model': 'opus'}, {'effort': 'high'}):
                    profile = models.native_profile({'host': 'claude', 'agent': agent, 'settings': partial})
                    (root / profile['path']).write_text(profile['content'])
            result = subprocess.run(['claude', 'plugin', 'validate', '--strict', str(root / '.claude/agents')],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            assert result.returncode == 0, result.stdout + result.stderr


if __name__ == '__main__':
    unittest.main()
