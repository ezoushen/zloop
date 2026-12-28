#!/usr/bin/env python3
"""Model definitions, bindings, roles, thinking inheritance, transports, and direct T3 routes."""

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


models = support.load_script('agent_models.py', 'models')


class Catalog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='zloop catalog ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.user = self.root / 'user.json'
        self.project = self.root / '.zloop/executors.json'
        self.project.parent.mkdir()
        env = patch.dict(os.environ, {'HERDR_ENV': '', 'ZLOOP_PROFILE': '',
                                     'ZLOOP_SESSION': '', 'XDG_STATE_HOME': str(self.root / 'state'),
                                     'CODEX_HOME': str(self.root / 'codex-home')})
        env.start()
        self.addCleanup(env.stop)
        self.data = {
            'transports': {
                'codex': ['subagent', 'herdr'],
                'pi': ['subagent', 'herdr'],
            },
            'models': {
                'sol': {
                    'description': 'Implementation and repair.',
                    'thinking': {'default': 'medium', 'allowed': ['medium', 'high']},
                    'bindings': [{'runtime': 'codex', 'id': 'gpt-6.1-sol'}],
                },
                'local': {
                    'description': 'Heavy local tasks.',
                    'bindings': [{'runtime': 'pi', 'id': 'local/glm'}],
                },
            },
            'agents': {
                'builder': {'candidates': ['sol', 'local']},
                'reviewer': {'model': 'sol'},
            },
        }
        self.save()

    def save(self):
        self.user.write_text(json.dumps(self.data))

    def resolve(self, host='codex', role='builder', **kwargs):
        return models.resolve_execution(self.root, self.user, host, role, {}, **kwargs)

    def test_native_same_host_and_herdr_cross_host(self):
        result = self.resolve()
        self.assertTrue(result['native_dispatch'])
        self.assertEqual(result['settings'], {'model': 'gpt-6.1-sol', 'effort': 'medium'})
        self.assertEqual(result['executor_context'], 'codex')
        self.assertIn('local', result['unavailable_candidates'])
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            self.assertTrue(self.resolve(candidate='sol')['native_dispatch'])
            result = self.resolve(host='claude', candidate='sol')
            self.assertEqual(result['executor_type'], 'herdr')
            self.assertEqual(result['executor_context'], 'herdr')
            self.assertEqual(self.resolve(eligible_candidates=['local'])['settings']['model'], 'local/glm')
        with self.assertRaises(ValueError):
            self.resolve(host='claude')

    def test_missing_route_excluded_without_losing_inspection(self):
        self.assertEqual(self.resolve()['candidate'], 'sol')
        listing = self.resolve(host='claude', list_candidates=True)
        self.assertEqual(listing['candidates'], {})
        self.assertEqual(set(listing['unavailable_candidates']), {'sol', 'local'})
        with self.assertRaises(ValueError):
            self.resolve(candidate='local')

    def test_profile_name_does_not_supply_a_runtime(self):
        self.data['profiles'] = {'herdr': {}}
        self.save()
        result = self.resolve(host='claude', config_profile='herdr', list_candidates=True)
        self.assertEqual(result['candidates'], {})
        with self.assertRaises(ValueError):
            self.resolve(host='claude', config_profile='herdr')
        with self.assertRaises(ValueError):
            self.resolve(candidate='local')

    def test_definition_replacement_and_source_across_layers(self):
        replacement = {'description': 'Project serving configuration.',
                       'bindings': [{'runtime': 'codex', 'id': 'project-sol'}]}
        self.project.write_text(json.dumps({'models': {'sol': replacement}}))
        result = self.resolve(role='reviewer')
        self.assertEqual(result['settings'], {'model': 'project-sol'})
        self.assertEqual(result['model_definition_source'], f'{self.project}:models.sol')
        self.assertEqual(result['sources']['model'], f'{self.project}:models.sol.bindings[0].id')
        models.save_session(self.root, 'one', {
            'models': {'sol': dict(replacement, bindings=[{'runtime': 'codex', 'id': 'session-sol'}])}})
        self.assertEqual(self.resolve(session_id='one')['settings'], {'model': 'session-sol'})
        self.assertEqual(self.resolve()['settings'], {'model': 'project-sol'})
        self.project.write_text(json.dumps({
            'models': {'sol': replacement},
            'transports': {'codex': ['subagent']},
        }))
        # Project transports.codex replaces user transports.codex whole, dropping its herdr entry; built-in Herdr stays.
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            result = self.resolve(host='claude', candidate='sol')
            self.assertEqual((result['executor_source'], result['settings']['model']), ('built-in', 'project-sol'))

    def test_thinking_recommendation_after_catalog_expansion(self):
        result = self.resolve(selection={'candidate': 'sol', 'thinking': 'high', 'reason': 'Task fits.'})
        self.assertEqual(result['settings']['effort'], 'high')
        self.assertEqual(result['candidate_pool']['candidates']['sol']['description'], 'Implementation and repair.')
        result = self.resolve(selection={'candidate': 'sol', 'thinking': 'max', 'reason': 'Guess.'})
        self.assertEqual(result['status'], 'selection_required')
        self.assertIn('selection_error', result)

    def test_bad_catalog_references_and_invalid_schemas_fail(self):
        self.project.write_text(json.dumps({'agents': {'builder': {'candidates': ['typo', 'sol']}}}))
        with self.assertRaisesRegex(ValueError, 'Unknown model'):
            self.resolve()
        for data in (
            {'agents': {'builder': {'default': 'sol', 'candidates': ['sol']}}},
            {'agents': {'builder': {'candidates': ['sol', 'sol']}}},
            {'models': {'sol': {'description': 'Task fit.', 'bindings': []}}},
            {'models': {'sol': {'description': 'Task fit.', 'bindings': [{'runtime': 'unknown', 'id': 'x'}]}}},
            {'models': {'sol': {'description': 'Task fit.', 'thinking': {'default': 'low', 'allowed': ['high']},
                                'bindings': [{'runtime': 'pi', 'id': 'id'}]}}},
            {'models': {'sol': {'description': 'Task fit.', 'bindings': [{
                'runtime': 'pi', 'id': 'id', 'thinking': {'default': 'low', 'allowed': ['high']}}]}}},
            {'models': {'old': {'model': 'old', 'description': 'Old layout.', 'executors': {'pi': {'type': 'subagent'}}}}},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                executor_config.validate_execution_config(data, 'test')

    def test_herdr_is_the_built_in_provider_for_every_runtime(self):
        self.data['transports']['codex'] = ['subagent']
        self.save()
        with self.assertRaises(ValueError):
            self.resolve(host='claude', candidate='sol')
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            result = self.resolve(host='claude', candidate='sol')
        self.assertEqual((result['executor_type'], result['executor_context'], result['native_dispatch']),
                         ('herdr', 'herdr', False))
        self.assertEqual(result['executor_source'], 'built-in')
        self.assertEqual(result['executor_guide'], str(models.ROOT / 'hosts/herdr.md'))
        self.assertIn('launch', result)

    def test_a_pi_host_in_herdr_prefers_herdr_unless_explicit_transports_order_subagent_first(self):
        del self.data['transports']['pi']
        self.save()
        result = self.resolve(host='pi', candidate='local')
        self.assertEqual((result['executor_context'], result['native_dispatch']), ('pi', True))
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            result = self.resolve(host='pi', candidate='local')
        self.assertEqual((result['executor_type'], result['executor_context'], result['native_dispatch']),
                         ('herdr', 'herdr', False))
        self.assertEqual(result['settings'], {'model': 'local/glm'})

    def test_ordered_transports_named_subagent_and_callers_restriction(self):
        self.data['transports']['pi'] = [
            {'type': 'subagent', 'agent': 'claude-pi-bridge', 'callers': ['claude']},
            {'type': 'subagent', 'agent': 'pi-named'},
            'subagent',
            'herdr',
        ]
        self.save()
        # Claude uses the caller-specific delegate even in Herdr because it precedes herdr.
        for managed in ('', '1'):
            with patch.dict(os.environ, {'HERDR_ENV': managed}):
                claude_res = self.resolve(host='claude', candidate='local')
                self.assertEqual(claude_res['executor_type'], 'subagent')
                self.assertEqual(claude_res['executor_config'], {'agent': 'claude-pi-bridge'})
                self.assertFalse(claude_res['native_dispatch'])
                self.assertEqual(claude_res['executor_context'], 'claude')
                self.assertEqual(claude_res['executor_source'], f'{self.user}:transports.pi')
        # Pi skips the Claude-only entry, and matches the caller-less named entry only for same-host Pi.
        pi_res = self.resolve(host='pi', candidate='local')
        self.assertEqual(pi_res['executor_config'], {'agent': 'pi-named'})
        # Codex matches neither named entry (one restricts to claude, the other has no callers -> pi only).
        with self.assertRaises(ValueError):
            self.resolve(host='codex', candidate='local')
        # Reordering transports changes preference cleanly.
        self.data['transports']['pi'] = ['herdr', {'type': 'subagent', 'agent': 'claude-pi-bridge', 'callers': ['claude']}]
        self.save()
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            self.assertEqual(self.resolve(host='claude', candidate='local')['executor_type'], 'herdr')

    def test_binding_ids_and_thinking_are_runtime_specific(self):
        self.data['models']['local'] = {
            'description': 'Multi-runtime local model.',
            'bindings': [
                {'runtime': 'codex', 'id': 'codex-local', 'thinking': {'default': 'medium', 'allowed': ['medium', 'high']}},
                {'runtime': 'pi', 'id': 'pi-local', 'thinking': {'default': 'xhigh', 'allowed': ['xhigh']}},
            ],
        }
        self.save()
        result = self.resolve(host='pi', candidate='local')
        self.assertEqual(result['settings'], {'model': 'pi-local', 'effort': 'xhigh'})
        self.assertEqual(result['thinking_allowed'], ['xhigh'])
        result = self.resolve(candidate='local')
        self.assertEqual(result['settings'], {'model': 'codex-local', 'effort': 'medium'})
        with self.assertRaises(ValueError):
            self.resolve(host='pi', candidate='local', adaptive_thinking='high')
        self.data['transports']['codex'] = ['subagent']
        self.save()
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            result = self.resolve(host='claude', candidate='local')
            self.assertEqual((result['target_runtime'], result['executor_source']), ('codex', 'built-in'))

    def test_model_level_thinking_inheritance_override_and_null_opt_out(self):
        self.data['transports']['opencode'] = ['herdr']
        self.data['models']['argon'] = {
            'description': 'Shared thinking across bindings.',
            'thinking': {'default': 'high', 'allowed': ['low', 'medium', 'high']},
            'bindings': [
                {'runtime': 'codex', 'id': 'codex-argon'},
                {'runtime': 'pi', 'id': 'cursor/gemini-4-argon', 'thinking': None},
                {'runtime': 'opencode', 'id': 'cursorbridge/gemini-4-argon',
                 'thinking': {'default': 'low', 'allowed': ['low']}},
            ],
        }
        self.data['agents']['builder'] = {'model': 'argon'}
        self.save()
        codex_res = self.resolve(host='codex')
        self.assertEqual(codex_res['settings'], {'model': 'codex-argon', 'effort': 'high'})
        self.assertEqual(codex_res['thinking_allowed'], ['low', 'medium', 'high'])
        self.assertEqual(codex_res['sources']['effort'], f'{self.user}:models.argon.thinking')
        pi_res = self.resolve(host='pi')
        self.assertEqual(pi_res['settings'], {'model': 'cursor/gemini-4-argon'})
        self.assertIsNone(pi_res['thinking_baseline'])
        self.assertNotIn('thinking_allowed', pi_res)
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            oc_res = self.resolve(host='claude', target_runtime='opencode')
            self.assertEqual(oc_res['settings'], {'model': 'cursorbridge/gemini-4-argon', 'effort': 'low'})
            self.assertEqual(oc_res['thinking_allowed'], ['low'])
            self.assertEqual(oc_res['sources']['effort'], f'{self.user}:models.argon.bindings[2].thinking')

    def test_roles_derive_agent_and_job_pools_and_explicit_entries_override(self):
        self.data['transports']['claude'] = ['subagent', 'herdr']
        self.data['agents'] = {}
        self.data['models'] = {
            'sol': {'description': 'Builder & reviewer.', 'roles': ['builder', 'reviewer', 'repair'],
                    'bindings': [{'runtime': 'codex', 'id': 'codex-sol'}]},
            'opus': {'description': 'Builder only.', 'roles': ['builder'],
                     'bindings': [{'runtime': 'claude', 'id': 'claude-opus'}]},
            'luna': {'description': 'Repair specialist.', 'roles': ['repair'],
                     'bindings': [{'runtime': 'codex', 'id': 'codex-luna'}]},
        }
        self.save()
        # Agent role derives builder pool [sol, opus]; reviewer derives [sol].
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            builder_list = self.resolve(host='claude', role='builder', list_candidates=True)
            self.assertEqual(list(builder_list['candidates']), ['sol', 'opus'])
            self.assertEqual(builder_list['route_source'], 'models.roles.builder')
            reviewer_res = self.resolve(host='codex', role='reviewer')
            self.assertEqual(reviewer_res['candidate'], 'sol')
            self.assertEqual(reviewer_res['route_source'], 'models.roles.reviewer.candidates.sol')
            # Job roles override agent roles for that job; jobs without role entries inherit agent roles.
            repair_list = self.resolve(host='codex', role='builder', job='repair', list_candidates=True)
            self.assertEqual(list(repair_list['candidates']), ['sol', 'luna'])
            self.assertEqual(repair_list['route_source'], 'models.roles.repair')
            ticket_list = self.resolve(host='codex', role='builder', job='ticket', list_candidates=True)
            self.assertEqual(list(ticket_list['candidates']), ['sol', 'opus'])
            self.assertEqual(ticket_list['route_source'], 'models.roles.builder')
        # Explicit agents.<agent> overrides role-derived pool; null masks lower scopes & roles to native defaults.
        self.project.write_text(json.dumps({'agents': {'reviewer': {'model': 'opus'}}}))
        self.assertEqual(self.resolve(host='claude', role='reviewer')['settings'], {'model': 'claude-opus'})
        self.project.write_text(json.dumps({'agents': {'builder': None}}))
        native_res = self.resolve(host='claude', role='builder')
        self.assertTrue(native_res['native_dispatch'])
        self.assertEqual(native_res['executor'], 'native')

    def test_direct_t3_bindings_options_and_target_provider(self):
        home = self.root / 't3home/userdata'
        home.mkdir(parents=True)
        (home / 'server-runtime.json').write_text('{}')
        import stat
        bindir = self.root / 'bin'
        bindir.mkdir(exist_ok=True)
        t3 = bindir / 't3'
        t3.write_text('#!' + sys.executable + '\nimport json; print(json.dumps([{"threadId": "th-1"}]))\n')
        t3.chmod(stat.S_IRWXU)
        self.data['agents'] = {}
        self.data['models'] = {
            'gem': {
                'description': 'Gemini 4 direct T3 bindings.',
                'roles': ['builder'],
                'thinking': {'default': 'medium', 'allowed': ['low', 'medium', 'high']},
                'bindings': [
                    {'transport': 't3', 'provider': 'antigravity_antigravity_pro', 'id': 'gemini-4-hydrogen'},
                    {'transport': 't3', 'provider': 'cursor', 'id': 'gemini-4-hydrogen'},
                ],
            },
        }
        self.save()
        with patch.dict(os.environ, {'PATH': str(bindir) + os.pathsep + os.environ['PATH'],
                                     'T3CODE_HOME': str(self.root / 't3home')}):
            default_res = self.resolve(host='claude', job='ticket')
            self.assertEqual(default_res['executor_type'], 't3')
            self.assertEqual(default_res['t3_provider'], 'antigravity_antigravity_pro')
            self.assertEqual(default_res['t3_option'], 'thought_level')
            self.assertEqual(default_res['settings']['provider'], 'antigravity_antigravity_pro')
            self.assertEqual(default_res['settings']['effort'], 'medium')
            cursor_res = self.resolve(host='claude', job='ticket', target_provider='cursor')
            self.assertEqual(cursor_res['t3_provider'], 'cursor')
            self.assertEqual(cursor_res['t3_option'], 'reasoning_effort')
            self.assertEqual(cursor_res['settings']['provider'], 'cursor')
            with self.assertRaises(ValueError):
                self.resolve(host='claude', job='ticket', target_provider='unknown-provider')
        # Unknown provider with thinking requires explicit thinking_option; optional if omitted when thinking is null.
        bad = {'models': {'custom': {'description': 'x', 'thinking': {'default': 'high', 'allowed': ['high']},
                                     'bindings': [{'transport': 't3', 'provider': 'custom_p', 'id': 'm1'}]}}}
        with self.assertRaisesRegex(ValueError, 'thinking_option'):
            executor_config.validate_execution_config(bad, 'test')
        good = {'models': {'custom': {'description': 'x', 'thinking': {'default': 'high', 'allowed': ['high']},
                                      'bindings': [{'transport': 't3', 'provider': 'custom_p', 'id': 'm1',
                                                    'thinking_option': 'reasoningEffort'}]}}}
        executor_config.validate_execution_config(good, 'test')

    def test_catalog_cli_is_read_only_and_explains_exclusions(self):
        before = self.user.read_bytes()
        args = [sys.executable, '-B', str(models.ROOT / 'scripts/agent_models.py'),
                '--repo', str(self.root), '--host', 'codex', '--job', 'ticket',
                '--user-executors', str(self.user)]
        result = subprocess.run(args, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)['executor_context'], 'codex')
        result = subprocess.run(args + ['--list-candidates'], capture_output=True, text=True, check=True)
        listing = json.loads(result.stdout)
        self.assertEqual(listing['candidates']['sol']['description'], 'Implementation and repair.')
        self.assertIn('local', listing['unavailable_candidates'])
        self.assertEqual(before, self.user.read_bytes())
        self.assertFalse((self.root / 'state').exists())


if __name__ == '__main__':
    unittest.main()
