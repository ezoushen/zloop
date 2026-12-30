#!/usr/bin/env python3
"""Executor detection reports what this machine can run, with evidence, and changes nothing it reads; the refresh
writes executors.json only after the schema, the resolver and the run guard pass, and only when asked to."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support

SCRIPT = support.script('refresh_executors.py')
CODEX_CACHE = {'fetched_at': '2026-12-18T19:28:24Z', 'models': [
    {'slug': 'gpt-new', 'visibility': 'list', 'display_name': 'GPT New'},
    {'slug': 'gpt-old', 'visibility': 'hide', 'upgrade': {'model': 'gpt-new', 'retirement_at': '2026-12-23T20:00:00Z'}},
    {'slug': 'gpt-hidden', 'visibility': 'hide'},
]}
PI_MODELS = ('provider  model  context  max-out  thinking  images\n'
             'dgx       deep-flash  1.0M  384K  yes  yes\n'
             'gone      other-model  1.0M  384K  yes  yes\n')
T3_ANSWER = {'providers': [
    {'providerInstanceId': 'claudeAgent', 'driverKind': 'claudeAgent', 'displayName': 'Claude', 'constraints': [],
     'models': [{'id': 'claude-big', 'label': 'Claude Big'}]},
    {'providerInstanceId': 'cursor', 'driverKind': 'cursor', 'displayName': 'Cursor', 'constraints': [],
     'models': [{'id': 'default', 'label': 'Auto'}, {'id': 'gem-neon', 'label': 'Gem Neon'}], 'omittedModels': 3},
    {'providerInstanceId': 'antigravity', 'driverKind': 'antigravity', 'displayName': 'Antigravity', 'constraints': [],
     'models': [{'id': 'gem-neon', 'label': 'Gemini Neon'}]},
    {'providerInstanceId': 'kiro', 'driverKind': 'kiro', 'displayName': 'Kiro',
     'constraints': ['Provider instance is disabled.'], 'models': [{'id': 'default'}]},
]}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='zloop refresh ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.user = self.root / 'config/zloop/executors.json'
        self.codex_home = self.root / 'codex'
        self.codex_home.mkdir()
        self.state = self.root / 'state'
        self.log = self.root / 'calls.log'
        self.stub('python3', f'exec {sys.executable} "$@"')

    def stub(self, name, body):
        path = self.bin / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{body}\n')
        path.chmod(0o755)

    def stub_hosts(self, *, claude=True, codex=True, opencode_server=True):
        """Every host CLI answering as a signed-in machine, unless a flag says otherwise."""
        self.stub('claude', 'echo \'{"loggedIn": %s, "authMethod": "claude.ai", "email": "secret@example.com"}\'; exit %d'
                  % (('true', 0) if claude else ('false', 1)))
        self.stub('codex', 'echo "Logged in using ChatGPT"; exit 0' if codex else 'echo "Not logged in" >&2; exit 1')
        (self.codex_home / 'models_cache.json').write_text(json.dumps(CODEX_CACHE))
        self.stub('pi', f'''case "$*" in
  "--list-models") printf '%s' '{PI_MODELS}';;
  *"--provider dgx"*) echo '{{"status":"ready","provider":"dgx"}}';;
  *"--provider gone"*) echo '{{"status":"not_ready","provider":"gone","reason":"no_credentials"}}'; exit 1;;
esac''')
        status = 'echo http://127.0.0.1:4096' if opencode_server else 'echo "not running" >&2; exit 1'
        self.stub('opencode', f'''case "$*" in
  "service status") {status};;
  "models") printf 'openai/gpt-new\\nopenai/gpt-old\\nopencode/free-one\\n';;
esac''')

    def write(self, path, data):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + '\n')
        return path

    def run_script(self, *args, check=True, env=None):
        process = subprocess.run(
            [sys.executable, '-B', str(SCRIPT), *args, '--repo', str(self.repo), '--user-executors', str(self.user)],
            capture_output=True, text=True, cwd=self.root,
            env=dict(support.without_host_sessions(), PATH=str(self.bin), XDG_STATE_HOME=str(self.state),
                     CODEX_HOME=str(self.codex_home), HOME=str(self.root), **(env or {})))
        if check:
            self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        return process

    def detect(self, *args, **kwargs):
        return json.loads(self.run_script('detect', *args, **kwargs).stdout)

    def catalog(self, answers=None):
        return self.write(self.root / 't3.json', answers or [{'search': None, 'answer': T3_ANSWER}])


class Detection(Fixture):
    def test_each_host_reports_its_own_models_with_the_sign_in_status(self):
        # Rule: a listed model is available only while its source is signed in, and says where it was listed.
        self.stub_hosts()
        report = self.detect()
        sources = report['sources']
        self.assertEqual(sources['codex']['status'], 'available')
        codex = {item['id']: item for item in sources['codex']['models']}
        self.assertEqual(set(codex), {'gpt-new', 'gpt-old', 'gpt-hidden'})
        self.assertEqual((codex['gpt-new']['status'], codex['gpt-new']['current']), ('available', True))
        self.assertEqual((codex['gpt-old']['current'], codex['gpt-old']['successor']), (False, 'gpt-new'))
        self.assertFalse(codex['gpt-hidden']['current'])
        self.assertIn('models_cache.json', codex['gpt-new']['evidence'])
        pi = {item['id']: item['status'] for item in sources['pi']['models']}
        self.assertEqual(pi, {'dgx/deep-flash': 'available', 'gone/other-model': 'unavailable'})
        self.assertIn('no_credentials', sources['pi']['providers']['gone']['evidence'])
        self.assertEqual([item['id'] for item in sources['opencode']['models']],
                         ['openai/gpt-new', 'openai/gpt-old', 'opencode/free-one'])
        self.assertEqual(sources['claude']['status'], 'available')
        self.assertNotIn('secret@example.com', json.dumps(report))

    def test_a_signed_out_host_marks_its_models_unavailable(self):
        # Rule: signing out makes the host's listed models unavailable, never removes them from the report.
        self.stub_hosts(codex=False, claude=False)
        sources = self.detect()['sources']
        self.assertEqual(sources['codex']['status'], 'unavailable')
        self.assertEqual({item['status'] for item in sources['codex']['models']}, {'unavailable'})
        self.assertEqual(sources['claude']['status'], 'unavailable')

    def test_a_source_that_cannot_be_read_is_unknown_never_unavailable(self):
        # Rule: a missing CLI, no Claude model list and no T3 catalog are unknown, each with its reason.
        sources = self.detect()['sources']
        for name in ('claude', 'codex', 'pi', 'opencode'):
            with self.subTest(source=name):
                self.assertEqual(sources[name]['status'], 'unknown')
                self.assertIn('not on PATH', sources[name]['evidence'])
        self.assertIsNone(sources['claude']['models'])
        self.assertEqual(sources['t3']['status'], 'unknown')
        self.assertIn('orchestrator_capabilities', sources['t3']['evidence'])

    def test_an_unexpected_answer_shape_leaves_its_source_unread_without_stopping_detection(self):
        # Rule: a cache or CLI answer of an unexpected shape makes that source unread with its reason; detection goes on.
        self.stub_hosts()
        self.stub('pi', f"""case "$*" in
  "--list-models") printf '%s' '{PI_MODELS}';;
  *) echo null;;
esac""")
        for listed in (['gpt-new'], [{'slug': 'gpt-old', 'upgrade': 'gpt-new'}], 'gpt-new', '', {}):
            with self.subTest(models=listed):
                (self.codex_home / 'models_cache.json').write_text(json.dumps({'models': listed}))
                sources = self.detect()['sources']
                self.assertIsNone(sources['codex']['models'])
                self.assertIn('cannot read the Codex model cache', sources['codex']['models_evidence'])
                self.assertEqual(sources['pi']['providers']['dgx']['status'], 'unknown')

    def test_opencode_models_are_read_only_from_a_server_that_already_answers(self):
        # Rule: `opencode models` talks to the background server, so it never runs while that server is down.
        self.stub_hosts(opencode_server=False)
        opencode = self.detect()['sources']['opencode']
        self.assertEqual(opencode['status'], 'unknown')
        self.assertIsNone(opencode['models'])
        self.assertNotIn('opencode models', self.log.read_text())

    def test_probes_run_no_command_that_refreshes_repairs_or_starts_anything(self):
        # Rule: detection never refreshes a credential or catalog, repairs T3 or starts a server.
        self.stub_hosts()
        self.stub('t3', 'exit 0')
        self.detect('--t3-catalog', str(self.catalog()))
        calls = self.log.read_text().splitlines()
        self.assertEqual(sorted(calls), sorted([
            'claude auth status', 'codex login status', 'pi --list-models',
            'pi auth check --provider dgx --no-refresh --json', 'pi auth check --provider gone --no-refresh --json',
            'opencode service status', 'opencode models']))
        self.assertFalse(self.state.exists())
        self.assertFalse(self.user.exists())

    def test_t3_providers_come_from_the_in_session_catalog(self):
        # Rule: a disabled provider is unavailable; an id missing from a short list stays unknown.
        self.stub_hosts()
        t3 = self.detect('--t3-catalog', str(self.catalog()))['sources']['t3']
        providers = t3['providers']
        self.assertEqual(providers['kiro']['status'], 'unavailable')
        self.assertIn('disabled', providers['kiro']['evidence'])
        self.assertEqual(providers['cursor']['status'], 'available')
        self.assertFalse(providers['cursor']['complete'])
        self.assertTrue(providers['antigravity']['complete'])
        self.assertEqual([item['id'] for item in providers['cursor']['models']], ['default', 'gem-neon'])
        claude = self.detect('--t3-catalog', str(self.catalog()))['sources']['claude']
        self.assertEqual([(item['id'], item['status']) for item in claude['models']], [('claude-big', 'available')])

    def test_a_filtered_search_adds_models_but_never_completes_a_provider(self):
        # Rule: only an unfiltered answer with nothing omitted proves a provider's list complete.
        self.stub_hosts()
        searched = {'providers': [{'providerInstanceId': 'cursor', 'driverKind': 'cursor', 'constraints': [],
                                   'models': [{'id': 'gem-argon'}]}]}
        cursor = self.detect('--t3-catalog', str(self.catalog([
            {'search': None, 'answer': T3_ANSWER}, {'search': 'argon', 'answer': searched}])))['sources']['t3']['providers']['cursor']
        self.assertEqual([item['id'] for item in cursor['models']], ['default', 'gem-neon', 'gem-argon'])
        self.assertFalse(cursor['complete'])

    def test_herdr_lists_no_models(self):
        # Rule: Herdr declares no models; it reports only whether this is a Herdr session.
        self.assertEqual(self.detect(env={'HERDR_ENV': '1'})['sources']['herdr'],
                         {'status': 'available', 'evidence': 'HERDR_ENV=1: inside a Herdr session', 'models': []})
        self.assertEqual(self.detect()['sources']['herdr']['status'], 'unavailable')

    def test_a_local_backend_is_judged_by_its_health_url(self):
        # Rule: a capacity backend is available only when its health URL answers 200; without one it is unknown.
        self.write(self.user, {'capacity': {'dgx': {'slots': 1, 'health': 'http://127.0.0.1:9/health'},
                                            'box': {'slots': 1}},
                               'models': {'deep': {'description': 'x', 'backend': 'dgx',
                                                   'bindings': [{'runtime': 'pi', 'id': 'dgx/deep-flash'}]}}})
        backends = self.detect()['sources']['local']['backends']
        self.assertEqual(backends['dgx']['status'], 'unavailable')
        self.assertEqual(backends['dgx']['models'], ['deep'])
        self.assertEqual(backends['box']['status'], 'unknown')


class Snapshot(Fixture):
    def test_saved_detection_shows_what_changed_since_the_last_run(self):
        # Rule: --save keeps one snapshot; the next run lists added, removed and changed items against it.
        self.stub_hosts()
        first = self.detect('--save')
        self.assertEqual(first['changes'], {'since': None, 'added': [], 'removed': [], 'changed': []})
        saved = json.loads((self.state / 'zloop/executors-detection.json').read_text())
        self.assertEqual(saved['detected_at'], first['detected_at'])
        self.stub('codex', 'echo "Not logged in" >&2; exit 1')
        (self.codex_home / 'models_cache.json').write_text(json.dumps(dict(CODEX_CACHE, models=CODEX_CACHE['models'][:2])))
        second = self.detect()
        self.assertEqual(second['changes']['since'], first['detected_at'])
        self.assertEqual(second['changes']['removed'], ['codex:gpt-hidden'])
        self.assertEqual(second['changes']['changed'], [
            {'item': 'codex:gpt-new', 'from': 'available', 'to': 'unavailable'},
            {'item': 'codex:gpt-old', 'from': 'available', 'to': 'unavailable'}])
        self.assertEqual(json.loads((self.state / 'zloop/executors-detection.json').read_text())['detected_at'],
                         first['detected_at'])

    def test_a_source_that_cannot_be_read_now_keeps_its_last_known_models(self):
        # Rule: an unreadable source is not a removal; the snapshot keeps its last readings for the next comparison.
        self.stub_hosts()
        self.detect('--save', '--t3-catalog', str(self.catalog()))
        self.stub_hosts(opencode_server=False)
        later = self.detect('--save')
        self.assertEqual(later['changes']['removed'], [])
        saved = json.loads((self.state / 'zloop/executors-detection.json').read_text())['sources']
        self.assertEqual([item['id'] for item in saved['opencode']['models']],
                         ['openai/gpt-new', 'openai/gpt-old', 'opencode/free-one'])
        self.assertIn('gem-neon', [item['id'] for item in saved['t3']['providers']['antigravity']['models']])
        self.stub('opencode', 'case "$*" in "service status") echo http://127.0.0.1:4096;; "models") echo openai/gpt-new;; esac')
        self.assertEqual(self.detect()['changes']['removed'], ['opencode:openai/gpt-old', 'opencode:opencode/free-one'])

    def test_configured_bindings_are_marked_and_a_vanished_pin_stays_in_the_config(self):
        # Rule: a binding missing from a complete list is unavailable in the report; the config is not touched.
        self.stub_hosts()
        config = {'models': {'old': {'description': 'x', 'bindings': [{'runtime': 'codex', 'id': 'gpt-gone'}]},
                             'neon': {'description': 'x', 'bindings': [
                                 {'transport': 't3', 'provider': 'antigravity', 'id': 'gem-neon'},
                                 {'transport': 't3', 'provider': 'cursor', 'id': 'gem-argon'}]},
                             'big': {'description': 'x', 'bindings': [{'runtime': 'claude', 'id': 'claude-big'},
                                                                      {'runtime': 'claude', 'id': 'big'}]}},
                  'agents': {'reviewer': {'model': 'old'}}}
        self.write(self.user, config)
        before = self.user.read_bytes()
        marks = {(mark['model'], mark['id']): mark['status']
                 for mark in self.detect('--save', '--t3-catalog', str(self.catalog()))['configured']}
        # The Claude CLI also takes aliases T3 does not list, so a Claude id T3 lacks is unknown, never unavailable.
        self.assertEqual(marks, {('old', 'gpt-gone'): 'unavailable', ('neon', 'gem-neon'): 'available',
                                 ('neon', 'gem-argon'): 'unknown', ('big', 'claude-big'): 'available',
                                 ('big', 'big'): 'unknown'})
        self.assertEqual(self.user.read_bytes(), before)


class Propose(Fixture):
    def propose(self, *args):
        return json.loads(self.run_script('propose', '--t3-catalog', str(self.catalog()), *args).stdout)

    def test_a_first_run_starts_from_every_available_current_model_named_by_its_id(self):
        # Rule: with no executors.json anywhere, the starter holds each available current model under its own id,
        # one entry per id across sources, with no roles, thinking, pins or transports. A model Codex's catalog
        # hides or replaces is legacy wherever else it is listed (here openai/gpt-old through OpenCode).
        self.stub_hosts()
        proposal = self.propose()
        self.assertEqual((proposal['scope'], proposal['target'], proposal['first_run']),
                         ('user', str(self.user.resolve()), True))
        self.assertEqual(proposal['base_sha256'], 'absent')
        config = proposal['config']
        self.assertEqual(set(config), {'models'})
        bindings = {name: definition['bindings'] for name, definition in config['models'].items()}
        self.assertEqual(bindings, {
            'claude-big': [{'runtime': 'claude', 'id': 'claude-big'}],
            'gpt-new': [{'runtime': 'codex', 'id': 'gpt-new'}, {'runtime': 'opencode', 'id': 'openai/gpt-new'}],
            'deep-flash': [{'runtime': 'pi', 'id': 'dgx/deep-flash'}],
            'free-one': [{'runtime': 'opencode', 'id': 'opencode/free-one'}],
            'gem-neon': [{'transport': 't3', 'provider': 'antigravity', 'id': 'gem-neon'},
                         {'transport': 't3', 'provider': 'cursor', 'id': 'gem-neon'}]})
        for definition in config['models'].values():
            self.assertEqual(set(definition), {'description', 'bindings'})
        self.assertFalse(self.user.exists())

    def test_a_starter_offers_no_t3_binding_for_an_opencode_instance(self):
        # Rule: validation refuses OpenCode on T3, so the starter never proposes it, whatever the instance is named.
        self.stub_hosts()
        answer = {'providers': [
            {'providerInstanceId': name, 'driverKind': 'opencode', 'displayName': name, 'constraints': [],
             'models': [{'id': 't3-only', 'label': 'T3 Only'}]}
            for name in ('opencode_work', 'my-zen')]}
        with patch.dict(T3_ANSWER, answer):
            self.assertNotIn('t3-only', self.propose()['config']['models'])

    def test_a_starter_description_names_each_source_once(self):
        # Rule: two ids of one source under the same name add a binding each, but name that source once.
        self.stub_hosts()
        self.stub('opencode', '''case "$*" in
  "service status") echo http://127.0.0.1:4096;;
  "models") printf 'openai/gpt-new\\nopencode/gpt-new\\n';;
esac''')
        gpt_new = self.propose()['config']['models']['gpt-new']
        self.assertEqual(len(gpt_new['bindings']), 3)
        self.assertIn('detected through codex, opencode.', gpt_new['description'])

    def test_an_existing_config_gets_only_the_successor_renames(self):
        # Rule: a binding id its source has replaced is renamed; pins, roles and everything else stay as written.
        self.stub_hosts()
        config = {'models': {'sol': {'description': 'x', 'roles': ['builder'],
                                     'bindings': [{'runtime': 'codex', 'id': 'gpt-old'}]},
                             'gone': {'description': 'x', 'bindings': [{'runtime': 'codex', 'id': 'gpt-gone'}]}},
                  'agents': {'reviewer': {'model': 'gone'}}}
        self.write(self.user, config)
        proposal = self.propose()
        self.assertFalse(proposal['first_run'])
        self.assertEqual(proposal['base_sha256'], hashlib.sha256(self.user.read_bytes()).hexdigest())
        self.assertEqual(proposal['renames'], [{'model': 'sol', 'binding': 0, 'from': 'gpt-old', 'to': 'gpt-new'}])
        expected = json.loads(json.dumps(config))
        expected['models']['sol']['bindings'][0]['id'] = 'gpt-new'
        self.assertEqual(proposal['config'], expected)

    def test_the_project_layer_is_the_default_target_once_it_exists(self):
        # Rule: user scope by default, project scope when <repo>/.zloop/executors.json exists, or the scope asked for.
        self.stub_hosts()
        self.write(self.user, {})
        project = self.write(self.repo / '.zloop/executors.json', {})
        self.assertEqual(self.propose()['target'], str(project.resolve()))
        self.assertEqual(self.propose('--scope', 'user')['target'], str(self.user.resolve()))


class Apply(Fixture):
    VALID = {'models': {'sol': {'description': 'x', 'roles': ['builder'],
                                'bindings': [{'runtime': 'claude', 'id': 'claude-big'}]}}}

    def proposal(self, config):
        return self.write(self.root / 'proposal.json', config)

    def apply(self, config, *args, check=False):
        return self.run_script('apply', '--proposal', str(self.proposal(config)), '--host', 'claude', *args, check=check)

    def test_a_dry_run_shows_the_diff_and_writes_nothing(self):
        # Rule: without --write the file is untouched; the answer carries the diff and the sha256 to write against.
        self.write(self.user, {})
        before = self.user.read_bytes()
        answer = json.loads(self.apply(self.VALID, check=True).stdout)
        self.assertEqual(answer['base_sha256'], hashlib.sha256(before).hexdigest())
        self.assertIn('+    "sol": {', answer['diff'])
        self.assertFalse(answer['written'])
        self.assertEqual(self.user.read_bytes(), before)

    def test_antigravity_can_validate_t3_routes_without_a_native_worker_runtime(self):
        self.assertEqual(self.apply(self.VALID, '--host', 'antigravity').returncode, 1)
        configured = dict(self.VALID, transports={'claude': ['t3']})
        result = self.apply(configured, '--host', 'antigravity')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_write_replaces_the_target_only_against_the_shown_sha256(self):
        # Rule: a write names the sha256 it was shown; a file changed since then is refused untouched.
        self.write(self.user, {})
        refused = self.apply(self.VALID, '--write', '--base-sha256', 'f' * 64)
        self.assertEqual(refused.returncode, 1)
        self.assertIn('changed since', refused.stderr)
        self.assertEqual(json.loads(self.user.read_text()), {})
        base = hashlib.sha256(self.user.read_bytes()).hexdigest()
        answer = json.loads(self.apply(self.VALID, '--write', '--base-sha256', base, check=True).stdout)
        self.assertTrue(answer['written'])
        self.assertEqual(self.user.read_text(), json.dumps(self.VALID, indent=2) + '\n')
        self.assertEqual(sorted(path.name for path in self.user.parent.iterdir()), ['executors.json'])

    def test_a_first_write_creates_the_user_file(self):
        # Rule: an absent target is written against the sha256 `absent`.
        answer = json.loads(self.apply(self.VALID, '--write', '--base-sha256', 'absent', check=True).stdout)
        self.assertTrue(answer['written'])
        self.assertEqual(json.loads(self.user.read_text()), self.VALID)

    def test_a_schema_error_is_refused_before_any_write(self):
        # Rule: the schema check runs through executor_config and names the broken field.
        refused = self.apply({'models': {'sol': {'bindings': [{'runtime': 'codex', 'id': 'gpt-new'}]}}},
                             '--write', '--base-sha256', 'absent')
        self.assertEqual(refused.returncode, 1)
        self.assertIn(f"schema: {self.user.resolve()}.models.sol: 'description' is a required property", refused.stderr)
        self.assertFalse(self.user.exists())

    def test_a_config_that_does_not_resolve_is_refused(self):
        # Rule: the merged layers must resolve every agent and job through agent_models.py from each host named.
        self.write(self.repo / '.zloop/executors.json', {'agents': {'reviewer': {'model': 'sol'}}})
        refused = self.apply({}, '--scope', 'user', '--write', '--base-sha256', 'absent')
        self.assertEqual(refused.returncode, 1)
        self.assertIn("host claude, agent reviewer: Unknown model definition 'sol'", refused.stderr)
        self.assertFalse(self.user.exists())
        codex_only = {'models': {'sol': {'description': 'x', 'bindings': [{'runtime': 'codex', 'id': 'gpt-new'}]}}}
        refused = self.apply(codex_only, '--scope', 'user')
        self.assertEqual(refused.returncode, 1)
        self.assertIn("No configured route from 'claude' for model 'sol'", refused.stderr)
        self.assertEqual(self.apply(self.VALID, '--scope', 'user').returncode, 0)

    def test_a_sibling_layer_that_is_not_an_object_is_unreadable_input(self):
        # Rule: the other configuration layer is read through its validation, so a file that is not an object stops
        # apply as unreadable input, not with a traceback.
        (self.repo / '.zloop').mkdir()
        (self.repo / '.zloop/executors.json').write_text('[]')
        refused = self.apply(self.VALID, '--scope', 'user')
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertIn(str((self.repo / '.zloop/executors.json').resolve()), refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)
        self.assertFalse(self.user.exists())

    def test_a_role_pool_that_no_named_host_can_reach_is_refused(self):
        # Rule: a configured pool must keep a candidate from each host named; a pool with none cannot launch there.
        codex_only = {'models': {'sol': {'description': 'x', 'roles': ['builder'],
                                         'bindings': [{'runtime': 'codex', 'id': 'gpt-new'}]}}}
        refused = self.apply(codex_only)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("host claude, agent builder: no candidate can launch: sol: No configured route from 'claude'",
                      refused.stderr)
        self.assertEqual(self.run_script('apply', '--proposal', str(self.proposal(codex_only)), '--host', 'codex',
                                         check=False).returncode, 0)

    def managed_run(self, terminal=''):
        """An adopted run card of the repository holding one route receipt over both configuration layers."""
        control = support.load_script('run_control.py')
        dispatch = support.load_script('dispatch_state.py')
        card = support.run_card(self.repo / '.scratch/run/autopilot.md', phase='dispatch', **{'intent-thread': 'host-1'})
        control.adopt(card, 'approved', allow_resume=True)
        worktree = self.root / 'worktree'
        worktree.mkdir()
        packet = self.root / 'packet.txt'
        packet.write_text('assignment: a  attempt: a/1\n')
        execution = dict(host='claude', agent='builder', job='ticket', settings={})
        dispatch.issue_route(card, self.repo, 'a/1', packet, worktree, execution,
                             [self.user, self.repo / '.zloop/executors.json'])
        if terminal:
            state = control.read(card)
            state['card_text'] = state['card_text'].replace('terminal:\n', f'terminal: {terminal}\n')
            control.write_control(card, state)
            card.write_text(state['card_text'])
        return card

    def test_a_run_holding_a_route_receipt_over_the_target_stops_the_write(self):
        # Rule: a write would change the configuration hash a managed run's receipts carry, so it is refused.
        card = self.managed_run()
        refused = self.apply(self.VALID, '--write', '--base-sha256', 'absent')
        self.assertEqual(refused.returncode, 1)
        self.assertIn(str(card.resolve()), refused.stderr)
        self.assertIn('a/1', refused.stderr)
        self.assertFalse(self.user.exists())

    def symlinked_project(self):
        real = self.write(self.root / 'shared/executors.json', {})
        link = self.repo / '.zloop/executors.json'
        link.parent.mkdir()
        link.symlink_to(real)
        return real, link

    def test_a_symlinked_project_file_is_validated_and_written_through_the_link(self):
        # Rule: the proposal stands in for the file the link names, so an unresolvable one is refused, and a write
        # replaces that file and keeps the link.
        real, link = self.symlinked_project()
        base = hashlib.sha256(real.read_bytes()).hexdigest()
        refused = self.apply({'agents': {'reviewer': {'model': 'does-not-exist'}}}, '--write', '--base-sha256', base)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("Unknown model definition 'does-not-exist'", refused.stderr)
        self.assertEqual(json.loads(real.read_text()), {})
        self.apply(self.VALID, '--write', '--base-sha256', base, check=True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(json.loads(real.read_text()), self.VALID)

    def test_a_symlinked_project_file_is_held_by_the_file_it_names(self):
        # Rule: receipts record resolved paths, so the guard compares the resolved target.
        real, _ = self.symlinked_project()
        self.managed_run()
        refused = self.apply(self.VALID, '--write', '--base-sha256', hashlib.sha256(real.read_bytes()).hexdigest())
        self.assertEqual(refused.returncode, 1)
        self.assertIn('a/1', refused.stderr)

    def test_an_unreadable_run_state_holds_the_target(self):
        # Rule: a run whose dispatch state cannot be read may hold receipts, so it stops the write.
        card = self.managed_run()
        (card.parent / 'dispatch-state.json').write_text('{')
        refused = self.apply(self.VALID, '--write', '--base-sha256', 'absent')
        self.assertEqual(refused.returncode, 1)
        self.assertIn('unreadable run state', refused.stderr)
        self.assertFalse(self.user.exists())

    def test_a_managed_run_whose_state_is_missing_or_malformed_holds_the_target(self):
        # Rule: a managed run with dispatch state may hold receipts, so a missing control record or dispatch state of an
        # unexpected shape stops the write.
        card = self.managed_run()
        control, routes = card.with_name('autopilot-control.json'), card.with_name('dispatch-state.json')
        saved = json.loads(routes.read_text())
        for case in ('no control record', 'routes not an object', 'null receipt', 'configuration []',
                     'configuration ""'):
            with self.subTest(case=case):
                if case == 'no control record':
                    kept = control.read_bytes()
                    control.unlink()
                elif case.startswith('configuration'):
                    receipt = dict(saved['routes']['a/1'], configuration=[] if case.endswith('[]') else '')
                    routes.write_text(json.dumps(dict(saved, routes={'a/1': receipt})))
                else:
                    broken = dict(saved, routes=[] if case == 'routes not an object' else {'a/1': None})
                    routes.write_text(json.dumps(broken))
                refused = self.apply(self.VALID, '--write', '--base-sha256', 'absent')
                self.assertEqual(refused.returncode, 1, refused.stderr)
                self.assertIn('unreadable run state', refused.stderr)
                self.assertNotIn('Traceback', refused.stderr)
                self.assertFalse(self.user.exists())
                if case == 'no control record':
                    control.write_bytes(kept)

    def test_a_run_without_dispatch_state_does_not_hold_the_target(self):
        # Rule: route receipts live only in the dispatch state, so a run without one holds nothing, even when its card
        # cannot be read.
        support.run_card(self.repo / '.scratch/run/autopilot.md', **{'confirmed-by': 'unrecognised(source)'})
        written = self.apply(self.VALID, '--write', '--base-sha256', 'absent')
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertEqual(json.loads(self.user.read_text()), self.VALID)

    def test_an_ended_run_no_longer_holds_the_target(self):
        # Rule: only a run that has ended (delivered or merged) releases its receipts.
        self.managed_run(terminal='merged')
        self.assertEqual(self.apply(self.VALID, '--write', '--base-sha256', 'absent').returncode, 0)


if __name__ == '__main__':
    unittest.main()
