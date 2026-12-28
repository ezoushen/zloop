#!/usr/bin/env python3
"""Candidate selection, role pools, and session isolation, without personal configuration or model calls."""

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


def model_def(model_id, default='medium', allowed=('medium', 'high'), *, runtime='codex', thinking=True):
    entry = {'description': f'{model_id} worker.',
             'bindings': [{'runtime': runtime, 'id': model_id}]}
    if thinking:
        entry['thinking'] = {'default': default, 'allowed': list(allowed)}
    return entry


class Pools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='zloop pools ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {'ZLOOP_PROFILE': '', 'HERDR_ENV': '',
                                          'ZLOOP_SESSION': '',
                                          'XDG_STATE_HOME': str(self.root / 'state'),
                                          'CODEX_HOME': str(self.root / 'codex-home')})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.user = self.root / 'user.json'
        self.project = self.root / '.zloop/executors.json'
        self.project.parent.mkdir()
        self.models = {
            'luna': model_def('luna', 'xhigh', ('xhigh', 'max')),
            'sol': model_def('sol'),
            'local': model_def('local/pi', runtime='pi', thinking=False),
        }
        self.transports = {
            'codex': ['subagent'],
            'pi': [{'type': 'subagent', 'agent': 'local-pi', 'callers': ['codex', 'pi']}],
        }
        self.pool = {'candidates': ['luna', 'sol', 'local']}
        self.project.write_text(json.dumps({
            'models': self.models, 'transports': self.transports, 'agents': {'builder': self.pool}}))

    def resolve(self, task=None, **kwargs):
        return models.resolve_execution(self.root, self.user, 'codex', 'builder', task or {}, **kwargs)

    def test_joint_choice_and_named_transport(self):
        result = self.resolve(candidate='luna')
        self.assertEqual(result['candidate'], 'luna')
        self.assertEqual(result['settings'], {'model': 'luna', 'effort': 'xhigh'})
        result = self.resolve(selection={'candidate': 'sol', 'thinking': 'high',
                                         'reason': 'Comparable task evidence.'})
        self.assertEqual(result['settings'], {'model': 'sol', 'effort': 'high'})
        self.assertEqual(result['selection_source'], 'selector')
        result = self.resolve(candidate='local')
        self.assertEqual(result['executor_config'], {'agent': 'local-pi'})
        self.assertEqual(result['settings'], {'model': 'local/pi'})
        self.assertEqual(result['host'], 'codex')
        self.assertFalse(result['native_dispatch'])
        self.assertNotIn(support.RETIRED_HOST_WORD, result)

    def test_invalid_recommendations_respect_eligibility(self):
        for selection in ({'candidate': 'outside', 'reason': 'Guess'},
                          {'candidate': 'sol', 'thinking': 'max', 'reason': 'Guess'},
                          {'candidate': 'local', 'thinking': 'high', 'reason': 'Guess'},
                          {'candidate': 'sol', 'reason': ''}, ['sol'], '{malformed'):
            with self.subTest(selection=selection):
                result = self.resolve(selection=selection)
                self.assertEqual(result['status'], 'selection_required')
                self.assertTrue(result['selection_error'])
                fallback = self.resolve(selection=selection, eligible_candidates=['sol'])
                self.assertEqual(fallback['status'], 'selection_required')
                self.assertNotIn('settings', fallback)
        with self.assertRaises(ValueError):
            self.resolve(selection={'candidate': None, 'reason': 'No suitable runtime.'})
        with self.assertRaises(ValueError):
            self.resolve(eligible_candidates=[])
        with self.assertRaises(ValueError):
            self.resolve(eligible_candidates=['invented'])
        with self.assertRaises(ValueError):
            self.resolve(candidate='local', eligible_candidates=['luna'])

    def test_remaining_candidates_need_selection_and_respect_fallback_policy(self):
        first = self.resolve(eligible_candidates=['sol', 'local'])
        self.assertEqual(first['status'], 'selection_required')
        self.assertEqual(self.resolve(eligible_candidates=['local'])['candidate'], 'local')
        with self.assertRaises(ValueError):
            self.resolve(eligible_candidates=[])
        self.pool['fallback'] = False
        self.project.write_text(json.dumps({
            'models': self.models, 'transports': self.transports, 'agents': {'builder': self.pool}}))
        with self.assertRaises(ValueError):
            self.resolve(selection={'candidate': 'luna', 'reason': 'Chosen before outage.'}, eligible_candidates=['sol'])

    def test_explicit_pins_and_bounds(self):
        result = self.resolve(candidate='sol', task={'effort': 'medium'},
                              selection={'candidate': 'outside', 'thinking': 'max', 'reason': 'Guess'})
        self.assertEqual(result['settings'], {'model': 'sol', 'effort': 'medium'})
        for options in ({'task': {'model': 'outside'}}, {'task': {'effort': 'low'}},
                        {'task': {'effort': None}}, {'adaptive_thinking': 'low'}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.resolve(candidate='luna', **options)
        self.assertEqual(self.resolve(candidate='luna', adaptive_thinking='max')['settings']['effort'], 'max')

    def test_locked_thinking_and_unbounded_models(self):
        self.models['locked'] = model_def('locked-id', 'high', ('high',))
        self.models['model-only'] = model_def('local/model', runtime='pi', thinking=False)
        self.pool = {'candidates': ['luna', 'sol', 'local', 'locked', 'model-only']}
        self.project.write_text(json.dumps({
            'models': self.models, 'transports': self.transports, 'agents': {'builder': self.pool}}))
        result = self.resolve(selection={'candidate': 'locked', 'thinking': 'high', 'reason': 'Pinned setting fits.'})
        self.assertEqual(result['settings'], {'model': 'locked-id', 'effort': 'high'})
        self.assertEqual(self.resolve(candidate='model-only')['settings'], {'model': 'local/model'})
        result = self.resolve(selection={'candidate': 'model-only', 'thinking': 'max', 'reason': 'Guess'})
        self.assertIn('selection_error', result)

    def test_profile_pool_and_session_null_mask(self):
        self.project.write_text(json.dumps({
            'models': self.models, 'transports': self.transports,
            'agents': {'builder': self.pool},
            'profiles': {'balanced': {'builder': {'candidate': 'luna'}}}}))
        self.assertEqual(self.resolve()['status'], 'selection_required')
        models.save_session(self.root, 'run', {'agents': {'builder': None}})
        result = self.resolve(session_id='run', config_profile='balanced')
        self.assertEqual(result['executor'], 'native')
        self.assertTrue(result['native_dispatch'])
        models.reset_session(self.root, 'run')
        result = self.resolve(session_id='run', config_profile='balanced', selection={
            'candidate': 'sol', 'reason': 'The assignment needs a native Codex worker.'})
        self.assertEqual(result['candidate'], 'luna')

    def test_frozen_route_keeps_settings_after_session_edit(self):
        models.save_session(self.root, 'run', {
            'models': {'before': model_def('before-id'), 'after': model_def('after-id')},
            'agents': {'builder': {'model': 'before'}}})
        frozen = self.resolve(session_id='run')
        models.save_session(self.root, 'run', {
            'models': {'before': model_def('before-id'), 'after': model_def('after-id')},
            'agents': {'builder': {'model': 'after'}}})
        self.assertEqual(frozen['settings']['model'], 'before-id')
        self.assertEqual(self.resolve(session_id='run')['settings']['model'], 'after-id')

    def test_validation_and_whole_entry_precedence(self):
        bad = [
            {'agents': {'builder': dict(self.pool, default='missing')}},
            {'agents': {'builder': {'candidates': []}}},
            {'agents': {'builder': dict(self.pool, executor={'type': 'subagent'})}},
            {'models': {'m': {'description': 'd', 'thinking': {'default': 'low', 'allowed': ['high']},
                              'bindings': [{'runtime': 'codex', 'id': 'x'}]}}},
            {'models': {'m': {'description': 'd', 'thinking': {'default': 'high', 'allowed': []},
                              'bindings': [{'runtime': 'codex', 'id': 'x'}]}}},
            {'models': {'m': {'description': 'd', 'thinking': {'default': 'high', 'allowed': ['high', 'high']},
                              'bindings': [{'runtime': 'codex', 'id': 'x'}]}}},
            {'models': {'m': {'description': 'd', 'bindings': [{'runtime': 'codex', 'id': 'x',
                                                                'allow_thinking_override': True}]}}},
        ]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                executor_config.validate_execution_config(value, 'test')
        self.user.write_text(json.dumps({'models': self.models, 'transports': self.transports,
                                         'agents': {'builder': self.pool}}))
        self.project.write_text(json.dumps({
            'models': {'proj': model_def('project')},
            'agents': {'builder': {'model': 'proj'}}}))
        self.assertEqual(self.resolve()['settings']['model'], 'project')
        with self.assertRaises(ValueError):
            self.resolve(candidate='sol')

    def test_session_resume_isolation_and_child_host(self):
        project_before = self.project.read_bytes()
        config = {'models': {'sm': model_def('session-model', runtime='codex')},
                  'agents': {'builder': {'model': 'sm'}}}
        missing = self.resolve(session_id='first')
        self.assertFalse(Path(missing['session']['path']).exists())
        models.save_session(self.root, 'first', config)
        frozen = self.resolve(session_id='first')
        self.assertEqual(frozen['settings']['model'], 'session-model')
        with patch.dict(os.environ, {'HERDR_ENV': '1'}):
            child = models.resolve_execution(self.root, self.user, 'claude', 'builder', {}, session_id='first')
        self.assertEqual(child['settings']['model'], 'session-model')
        self.assertEqual(self.resolve(session_id='second')['status'], 'selection_required')
        other = self.root / 'another-repo'
        other.mkdir()
        self.assertNotEqual(models.session_path(other, 'first'), models.session_path(self.root, 'first'))
        with patch.dict(os.environ, {'ZLOOP_SESSION': 'first'}):
            self.assertEqual(self.resolve()['settings']['model'], 'session-model')
            self.assertEqual(self.resolve(session_id='second')['status'], 'selection_required')
        models.save_session(self.root, 'first', {'models': {'sm': model_def('updated', runtime='codex')},
                                                'agents': {'builder': {'model': 'sm'}}})
        self.assertEqual(self.resolve(session_id='first')['settings']['model'], 'updated')
        self.assertEqual(frozen['settings']['model'], 'session-model')
        models.reset_session(self.root, 'first')
        self.assertEqual(self.resolve(session_id='first')['status'], 'selection_required')
        self.assertEqual(self.project.read_bytes(), project_before)
        self.assertFalse(self.user.exists())

    def test_session_validation_preserves_existing_state(self):
        path = models.save_session(self.root, 'run', {'agents': {'builder': self.pool}})
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            models.save_session(self.root, 'run', {'agents': {'builder': {'default': 'unknown'}}})
        self.assertEqual(path.read_bytes(), before)
        record = json.loads(before)
        record['repo'] = str(self.root / 'wrong')
        path.write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            self.resolve(session_id='run')
        with self.assertRaises(ValueError):
            models.reset_session(self.root, 'run')
        self.assertTrue(path.exists())
        with patch.dict(os.environ, {'XDG_STATE_HOME': 'relative'}), self.assertRaises(ValueError):
            models.session_path(self.root, 'run')

    def test_cli_inspection_and_session_write(self):
        args = [sys.executable, '-B', str(models.ROOT / 'scripts/agent_models.py'),
                '--repo', str(self.root), '--host', 'codex', '--job', 'ticket',
                '--user-executors', str(self.user)]
        def cli(*extra, ok=True):
            result = subprocess.run(args + list(extra), capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            return json.loads(result.stdout) if ok else result
        listing = cli('--list-candidates')
        self.assertEqual(set(listing['candidates']), {'luna', 'sol', 'local'})
        self.assertNotIn('default', listing)
        cli('--candidate', 'outside', ok=False)
        cli('--eligible-candidates', '', ok=False)
        config = self.root / 'session.json'
        config.write_text(json.dumps({'models': {'sm': model_def('session-model', runtime='codex')},
                                      'agents': {'builder': {'model': 'sm'}}}))
        cli('--session', 'run', '--save-session', str(config))
        self.assertEqual(cli('--session', 'run')['settings']['model'], 'session-model')
        cli('--session', 'run', '--reset-session')
        self.assertEqual(cli('--session', 'run')['status'], 'selection_required')
        cli('--save-session', str(config), ok=False)


if __name__ == '__main__':
    unittest.main()
