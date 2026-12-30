#!/usr/bin/env python3
"""Business-rule tests for the Orca orchestration worker transport (ADR 0023)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import support
from lifecycle_case import WorkerLifecycleCase

import agent_models
import dispatch_state
import executor_config
import native_settings
import native_wait
import refresh_executors
import run_control
import transport_orca
import worker_transport
from worker_transport import TransportUnavailable


def _show_payload(
    dispatch_id: str = 'dsp-1',
    *,
    worker_state: str = 'succeeded',
    stage: str = 'settled',
    release_state: str = 'not_requested',
    agent: str = 'claude',
    model: str | None = 'claude-sonnet-4-6',
    effort: str | None = 'high',
    admitted_model: str | None = None,
    admitted_effort: str | None = None,
    followed_by: str | None = None,
    follow_up_of: str | None = None,
    handed_on_to: str | None = None,
    agent_wait: dict | None = None,
    attention: dict | None = None,
    last_report: str | None = 'READY',
    worktree_id: str = 'repo-1::/tmp/wt',
    requested_only: bool = False,
) -> dict:
    effective = {'agent': agent}
    if model is not None:
        effective['model'] = model
    if effort is not None:
        effective['effort'] = effort
    if requested_only:
        start_options: dict = {'launch': {'requested': dict(effective)}}
        provider_obj: dict = {'id': agent}
    else:
        start_options = {'launch': {'effective': effective, 'requested': dict(effective)}}
        provider_obj = {'id': agent, 'model': model}
    if admitted_model is not None or admitted_effort is not None:
        runtime_cfg: dict = {'source': 'admitted'}
        if admitted_model is not None:
            runtime_cfg['model'] = admitted_model
        if admitted_effort is not None:
            runtime_cfg['effort'] = admitted_effort
        start_options['runtime'] = runtime_cfg
    result: dict = {
        'dispatch': {
            'id': dispatch_id,
            'taskId': 'tsk-1',
            'runId': 'run-1',
            'status': 'completed' if worker_state == 'succeeded' else 'dispatched',
            'followUpOf': follow_up_of,
            'followedBy': followed_by,
        },
        'worker': {
            'dispatchId': dispatch_id,
            'state': worker_state,
            'stage': stage,
            'startOptions': start_options,
            'agentTerminalHandle': 'term_1',
            'worktreeId': worktree_id,
        },
        'projection': {
            'runId': 'run-1',
            'provider': provider_obj,
            'host': {'id': 'local'},
            'workspace': {'id': worktree_id},
            'liveness': {'verdict': 'exited' if release_state == 'released' else 'live'},
            'stage': {'activity': 'idle' if worker_state in ('succeeded', 'failed') else 'working'},
            'nextAction': {'argv': []},
            **({'attention': attention} if attention is not None else {}),
        },
        'terminalResource': {
            'releaseState': release_state,
            'terminalHandle': 'term_1',
        },
        'handedOnTo': handed_on_to,
        'observation': {'agentWait': agent_wait},
        'lastReport': last_report,
    }
    return {'ok': True, 'result': result}


def _read_payload(
    dispatch_id: str = 'dsp-1',
    *,
    messages: list[dict] | None = None,
    agent: str = 'claude',
    next_cursor: str = 'cursor-1',
    limited: bool = False,
) -> dict:
    return {
        'ok': True,
        'result': {
            'dispatchId': dispatch_id,
            'source': 'transcript',
            'sourceIdentity': 'session-1',
            'provider': agent,
            'transcript': {
                'messages': messages if messages is not None else [],
                'nextCursor': next_cursor,
                'limited': limited,
                'returnedMessageCount': len(messages or []),
            },
            'cursor': next_cursor,
            'status': {'worker': 'succeeded', 'terminal': 'live'},
            'fallbackReason': None,
            'warnings': [],
        },
    }


def _write_orca_stub(
    directory: Path,
    *,
    name: str = 'orca',
    shows: dict[str, dict] | None = None,
    reads: dict[str, dict] | None = None,
    paged_reads: dict[str, dict[str, dict]] | None = None,
    briefs: dict[str, dict] | None = None,
    status_body: dict | None = None,
    installed_agents: list[str] | None = None,
    environments: list[dict] | None = None,
    release_result: dict | None = None,
    send_result: dict | None = None,
    start_result: dict | None = None,
    fail_with: str | None = None,
    log_path: Path | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / name
    shows_map = shows if shows is not None else {'dsp-1': _show_payload('dsp-1')}
    reads_map = reads if reads is not None else {'dsp-1': _read_payload('dsp-1'), 'dsp-2': _read_payload('dsp-2')}
    paged_map = paged_reads if paged_reads is not None else {}
    briefs_map = briefs if briefs is not None else {}
    status_obj = status_body if status_body is not None else {
        'ok': True,
        'result': {
            'runtime': {'reachable': True, 'state': 'ready'},
            'graph': {'state': 'ready'},
        },
    }
    agents_obj = {
        'ok': True,
        'result': {'agents': [{'id': a, 'name': a.title()} for a in (installed_agents or ['claude', 'codex'])]},
    }
    envs_obj = {'ok': True, 'result': {'environments': environments if environments is not None else []}}
    rel_obj = release_result if release_result is not None else {
        'ok': True,
        'result': {'dispatchId': 'dsp-1', 'state': 'released', 'processAction': 'closed_agent_terminal'},
    }
    snd_obj = send_result if send_result is not None else {
        'ok': True,
        'result': {'dispatchId': 'dsp-2', 'followUpOf': 'dsp-1', 'delivery': 'follow_up'},
    }
    srt_obj = start_result if start_result is not None else {
        'ok': True,
        'result': {'dispatchId': 'dsp-1', 'state': 'ready'},
    }
    stub.write_text('#!' + sys.executable + '\n' + f'''
import json, sys
args = sys.argv[1:]
log_path = {str(log_path) if log_path else None!r}
if log_path:
    with open(log_path, 'a', encoding='utf-8') as fh:
        fh.write(json.dumps(args) + '\\n')
fail_with = {fail_with!r}
if fail_with:
    print(fail_with, file=sys.stderr)
    sys.exit(1)

def flag_val(name):
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(name + '='):
            return arg.split('=', 1)[1]
    return None

if args and args[0] == 'status':
    print(json.dumps({status_obj!r}))
    sys.exit(0)
if args[:2] == ['agent', 'installed']:
    print(json.dumps({agents_obj!r}))
    sys.exit(0)
if args[:2] == ['environment', 'list']:
    print(json.dumps({envs_obj!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-start']:
    print(json.dumps({srt_obj!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-show']:
    dsp = flag_val('--dispatch')
    shows = {shows_map!r}
    if dsp in shows:
        payload = shows[dsp]
        print(json.dumps(payload))
        sys.exit(0 if payload.get('ok', True) else 1)
    print(json.dumps({{'ok': False, 'error': {{'code': 'dispatch_not_found', 'message': f'Dispatch {{dsp}} was not found.'}}}}))
    sys.exit(1)
if args[:2] == ['orchestration', 'worker-read']:
    dsp = flag_val('--dispatch')
    cur = flag_val('--cursor') or '__none__'
    paged = {paged_map!r}
    if dsp in paged and cur in paged[dsp]:
        print(json.dumps(paged[dsp][cur]))
        sys.exit(0)
    reads = {reads_map!r}
    if dsp in reads:
        print(json.dumps(reads[dsp]))
        sys.exit(0)
    print(json.dumps({{'ok': False, 'error': {{'code': 'dispatch_not_found', 'message': 'missing'}}}}))
    sys.exit(1)
if args[:2] == ['orchestration', 'brief']:
    dsp = flag_val('--dispatch')
    briefs = {briefs_map!r}
    if dsp in briefs:
        print(json.dumps(briefs[dsp]))
        sys.exit(0)
    print(json.dumps({{'ok': False, 'error': {{'code': 'not_found', 'message': 'no brief'}}}}))
    sys.exit(1)
if args[:2] == ['orchestration', 'send']:
    print(json.dumps({snd_obj!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-release']:
    payload = {rel_obj!r}
    print(json.dumps(payload))
    state = (payload.get('result') or {{}}).get('state')
    sys.exit(1 if state == 'release_unknown' or not payload.get('ok', True) else 0)
sys.exit(3)
''')
    stub.chmod(stat.S_IRWXU)
    return stub


class OrcaTransportRules(WorkerLifecycleCase):
    """Orca-specific transport rules beyond the shared ADR 0023 conformance matrix."""

    def setUp(self):
        super().setUp()
        for var in ('ORCA_CLI_COMMAND', 'ORCA_TERMINAL_HANDLE', 'ORCA_AGENT_SESSION_ID',
                    'ORCA_ENVIRONMENT', 'ORCA_PAIRING_CODE', 'ZLOOP_ORCA_ENVIRONMENT'):
            os.environ.pop(var, None)

    def _set_orca_route(self, stub: Path, *, model: str = 'claude-sonnet-4-6', effort: str | None = 'high') -> dict:
        settings = {'model': model, 'provider': 'claude', **({'effort': effort} if effort else {})}
        execution = {
            'host': 'claude',
            'target_runtime': 'claude',
            'executor': 'orca',
            'executor_context': 'orca',
            'executor_type': 'orca',
            'executor_config': {},
            'native_dispatch': False,
            'agent': 'builder',
            'job': 'ticket',
            'settings': settings,
        }
        self.execution.write_text(json.dumps(execution))
        self.native_env = dict(os.environ, ORCA_CLI_COMMAND=str(stub), PATH=str(stub.parent) + os.pathsep + os.environ['PATH'])
        return execution

    def test_cli_discovery_prefers_orca_cli_command_then_path_then_macos_bundle(self):
        # Rule: CLI resolution checks ORCA_CLI_COMMAND ahead of PATH (`orca` then `orca-ide`), then macOS Orca.app.
        custom = self.root / 'custom-orca'
        custom.write_text('#!/bin/sh\nexit 0\n')
        custom.chmod(stat.S_IRWXU)

        bin_dir = self.root / 'path-bin'
        bin_dir.mkdir()
        path_orca = bin_dir / 'orca'
        path_orca.write_text('#!/bin/sh\nexit 0\n')
        path_orca.chmod(stat.S_IRWXU)
        path_ide = bin_dir / 'orca-ide'
        path_ide.write_text('#!/bin/sh\nexit 0\n')
        path_ide.chmod(stat.S_IRWXU)

        # With BOTH ORCA_CLI_COMMAND and PATH present, ORCA_CLI_COMMAND must win.
        self.assertEqual(
            transport_orca.orca_bin({'ORCA_CLI_COMMAND': str(custom), 'PATH': str(bin_dir)}),
            str(custom),
        )
        # Without ORCA_CLI_COMMAND, PATH `orca` wins over `orca-ide`.
        self.assertEqual(transport_orca.orca_bin({'PATH': str(bin_dir)}), str(path_orca))
        # When `orca` is absent from PATH, `orca-ide` is found.
        path_orca.unlink()
        self.assertEqual(transport_orca.orca_bin({'PATH': str(bin_dir)}), str(path_ide))
        # When PATH is empty and ORCA_CLI_COMMAND is unset on macOS, the Orca.app bundle is used.
        with patch.object(transport_orca.sys, 'platform', transport_orca.MACOS_PLATFORM), \
                patch.object(transport_orca.os, 'access', side_effect=lambda p, m: p == transport_orca.MACOS_ORCA_BIN):
            self.assertEqual(transport_orca.orca_bin({'PATH': ''}), transport_orca.MACOS_ORCA_BIN)
            # An explicit empty ORCA_CLI_COMMAND disables the bundle fallback.
            self.assertIsNone(transport_orca.orca_bin({'PATH': '', 'ORCA_CLI_COMMAND': ''}))

    def test_session_detection_requires_orchestration_identity_marker(self):
        # Rule: ORCA_TERMINAL_HANDLE or ORCA_AGENT_SESSION_ID proves an ambient Orca session; ORCA_CLI_COMMAND alone does not.
        orca = worker_transport.get('orca')
        self.assertIsNotNone(orca)
        self.assertFalse(orca.detect_session({}))
        self.assertFalse(orca.detect_session({'ORCA_CLI_COMMAND': '/Applications/Orca.app/Contents/Resources/bin/orca'}))
        self.assertTrue(orca.detect_session({'ORCA_TERMINAL_HANDLE': 'term_abc'}))
        self.assertTrue(orca.detect_session({'ORCA_AGENT_SESSION_ID': 'sess-123'}))
        self.assertIsNotNone(orca.session_start_hint('claude', support.ROOT))
        self.assertIsNone(orca.session_start_hint('antigravity', support.ROOT))

    def test_schema_accepts_orca_entries_and_direct_bindings_and_refresh_lookup_handles_them(self):
        # Rule: executors.schema.json accepts both transports.<runtime> orca entries and direct transport: "orca" bindings.
        config = {
            'transports': {
                'claude': ['orca', {'type': 'orca', 'agent': 'claude', 'environment': 'mac-studio'}],
            },
            'models': {
                'sonnet-orca': {
                    'description': 'Claude via Orca',
                    'thinking': {'default': 'medium', 'allowed': ['medium', 'high']},
                    'bindings': [
                        {'transport': 'orca', 'agent': 'claude', 'id': 'claude-sonnet-4-6', 'environment': 'mac-studio'},
                    ],
                },
            },
            'agents': {'builder': {'model': 'sonnet-orca'}},
        }
        executor_config.validate_execution_config(config, 'test')
        models, complete, source = refresh_executors.lookup({}, config['models']['sonnet-orca']['bindings'][0])
        self.assertEqual((models, complete, source), (None, False, 'orca:claude'))

    def test_claude_host_with_effort_uses_ambient_orca_and_antigravity_skips_direct_orca_binding(self):
        # Rule: a Claude host inside Orca with explicit effort resolves ambiently to Orca; Antigravity never resolves
        # direct Orca bindings (preventing a launch that registration would later refuse).
        stub = _write_orca_stub(self.root / 'orca-bin', installed_agents=['claude', 'opencode'])
        machine = tempfile.TemporaryDirectory(prefix='zloop orca route ')
        self.addCleanup(machine.cleanup)

        # 1. Claude host + Claude model with effort + ORCA_TERMINAL_HANDLE -> ambient Orca route.
        claude_cfg = self.root / 'claude-effort.json'
        claude_cfg.write_text(json.dumps({
            'models': {
                'sonnet': {
                    'description': 'Sonnet with effort',
                    'thinking': {'default': 'high', 'allowed': ['high']},
                    'bindings': [{'runtime': 'claude', 'id': 'claude-sonnet-4-6'}],
                },
            },
            'agents': {'builder': {'model': 'sonnet'}},
        }))
        env = support.isolated_env(
            machine.name,
            ZLOOP_PROFILE='',
            HERDR_ENV='',
            ORCA_TERMINAL_HANDLE='term_coord',
            ORCA_CLI_COMMAND=str(stub),
        )
        with patch.dict(os.environ, env, clear=True):
            route = agent_models.resolve_execution(
                self.root, claude_cfg, 'claude', 'builder', {}, job='ticket',
                worktree=self.root, reports=self.root / 'reports')
        self.assertEqual(route['executor_type'], 'orca')
        self.assertEqual(route['settings']['effort'], 'high')

        # 2. Antigravity host + direct transport: "orca" binding must not resolve to Orca.
        ag_cfg = self.root / 'ag-direct-orca.json'
        ag_cfg.write_text(json.dumps({
            'models': {
                'sonnet-orca': {
                    'description': 'Direct Orca binding',
                    'bindings': [{'transport': 'orca', 'agent': 'claude', 'id': 'claude-sonnet-4-6'}],
                },
            },
            'agents': {'builder': {'model': 'sonnet-orca'}},
        }))
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ValueError):
                agent_models.resolve_execution(
                    self.root, ag_cfg, 'antigravity', 'builder', {}, job='ticket',
                    worktree=self.root, reports=self.root / 'reports')

        # 3. OpenCode workers are refused on Orca (config validation, ambient sessions, and direct bindings)
        # to preserve ADR 0021/0022 OS sandbox containment.
        with self.assertRaisesRegex(ValueError, 'OpenCode workers never run on Orca'):
            executor_config.validate_execution_config({
                'transports': {'opencode': ['orca']},
                'models': {'oc': {'description': 'OpenCode', 'bindings': [{'runtime': 'opencode', 'id': 'openai/gpt-5'}]}},
                'agents': {'builder': {'model': 'oc'}},
            }, 'test')
        with self.assertRaisesRegex(ValueError, 'OpenCode workers never run on Orca'):
            executor_config.validate_execution_config({
                'models': {'oc': {'description': 'Direct Orca OpenCode',
                                  'bindings': [{'transport': 'orca', 'agent': 'opencode', 'id': 'openai/gpt-5'}]}},
                'agents': {'builder': {'model': 'oc'}},
            }, 'test')
        oc_cfg = self.root / 'opencode-orca.json'
        oc_cfg.write_text(json.dumps({
            'models': {
                'oc-ambient': {
                    'description': 'OpenCode model',
                    'bindings': [{'runtime': 'opencode', 'id': 'openai/gpt-5'}],
                },
            },
            'agents': {'builder': {'model': 'oc-ambient'}},
        }))
        with patch.dict(os.environ, env, clear=True):
            for caller in ('claude', 'opencode', 'codex', 'pi'):
                with self.assertRaises(ValueError) as ctx:
                    agent_models.resolve_execution(
                        self.root, oc_cfg, caller, 'builder', {}, job='ticket',
                        worktree=self.root, reports=self.root / 'reports')
                self.assertIn('OpenCode', str(ctx.exception))
                self.assertNotIn('not installed', str(ctx.exception))

    def test_preflight_refuses_offline_unreachable_uninstalled_agent_and_unknown_environment(self):
        # Rule: Orca preflight fails closed on offline mode, unreachable runtime, missing agent, or missing remote environment.
        orca = worker_transport.get('orca')
        stub = _write_orca_stub(
            self.root / 'orca-bin',
            installed_agents=['claude'],
            environments=[{'id': 'env-1', 'name': 'studio'}],
        )
        with self.assertRaisesRegex(ValueError, 'offline'):
            orca.preflight(self.root, {'type': 'orca'}, {'orca_agent': 'claude'}, {'model': 'sonnet'},
                           writes='worktree', offline=True)

        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            res = orca.preflight(self.root, {'type': 'orca', 'environment': 'studio'}, {'orca_agent': 'claude'},
                                 {'model': 'sonnet'}, writes='worktree')
            self.assertEqual(res['settings']['provider'], 'claude')
            self.assertEqual(res['extra']['environment'], 'env-1')

            with self.assertRaisesRegex(TransportUnavailable, 'agent'):
                orca.preflight(self.root, {'type': 'orca'}, {'orca_agent': 'codex'}, {'model': 'gpt-5'},
                               writes='worktree')

            with self.assertRaisesRegex(TransportUnavailable, 'environment'):
                orca.preflight(self.root, {'type': 'orca', 'environment': 'missing-box'}, {'orca_agent': 'claude'},
                               {'model': 'sonnet'}, writes='worktree')

        down_stub = _write_orca_stub(
            self.root / 'down-bin',
            status_body={'ok': True, 'result': {'runtime': {'reachable': False}, 'graph': {'state': 'disconnected'}}},
        )
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(down_stub)}):
            with self.assertRaisesRegex(TransportUnavailable, 'runtime'):
                orca.preflight(self.root, {'type': 'orca'}, {'orca_agent': 'claude'}, {'model': 'sonnet'},
                               writes='worktree')

    def test_placement_refuses_follow_up_registration_and_local_worktree_mismatch(self):
        # Rule: follow-up dispatches cannot register as a fresh identity (preserving same-conversation and
        # independent_of guards), and local workers must match the assigned worktree path.
        shows = {
            'dsp-1': _show_payload('dsp-1', worker_state='succeeded', followed_by='dsp-2',
                                   worktree_id=f'repo-1::{self.root}'),
            'dsp-2': _show_payload('dsp-2', worker_state='succeeded', follow_up_of='dsp-1',
                                   worktree_id=f'repo-1::{self.root}'),
            'dsp-wrong-wt': _show_payload('dsp-wrong-wt', worker_state='succeeded',
                                          worktree_id='repo-1::/tmp/some-other-worktree'),
        }
        stub = _write_orca_stub(self.root / 'orca-bin', shows=shows)
        self._set_orca_route(stub)

        # Follow-up dispatch dsp-2 is refused as a new registration identity.
        err = self.register(code=2, worker='dsp-2', runtime='orca', session='dsp-2', orca={'dispatch': 'dsp-2'})
        self.assertIn('follow-up', err)

        # Local worktree mismatch is refused at registration (both with omitted environment and explicit "local").
        err_wt = self.register(code=2, worker='dsp-wrong-wt', runtime='orca', session='dsp-wrong-wt',
                               orca={'dispatch': 'dsp-wrong-wt'})
        self.assertIn('does not match assigned worktree', err_wt)
        err_wt_local = self.register(code=2, worker='dsp-wrong-wt', runtime='orca', session='dsp-wrong-wt',
                                     orca={'dispatch': 'dsp-wrong-wt', 'environment': 'local'})
        self.assertIn('does not match assigned worktree', err_wt_local)

        # Root dispatch dsp-1 registers cleanly (even with settled follow-up dsp-2).
        self.register(worker='dsp-1', runtime='orca', session='dsp-1', orca={'dispatch': 'dsp-1'})

    def test_submit_enforces_absolute_body_file_resolves_bare_orca_and_verifies_follow_up_receipt(self):
        # Rule: submit refuses relative --body-file paths, resolves bare `orca` via ORCA_CLI_COMMAND (including
        # `orca-dev`) when PATH is empty, and fails closed if send exits 0 without a follow-up dispatchId.
        orca = worker_transport.get('orca')
        shows = {'dsp-1': _show_payload('dsp-1', worktree_id=f'repo-1::{self.root}')}
        dev_stub = _write_orca_stub(self.root / 'dev-bin', name='orca-dev', shows=shows)
        self._set_orca_route(dev_stub)
        self.register(worker='dsp-1', runtime='orca', session='dsp-1', orca={'dispatch': 'dsp-1'})
        packet = self.packet('ticket-1/1')
        native = self.root / 'startup-orca.json'
        native.write_text(json.dumps({'show': shows['dsp-1'], 'read': _read_payload('dsp-1')}))

        # Relative --body-file is refused even if it exists in cwd.
        rel_copy = Path('relative-packet.txt')
        saved = {'orca': {'dispatch': 'dsp-1'}, 'packet': str(packet), 'runtime': 'orca', 'native_session': 'dsp-1'}
        with self.assertRaisesRegex(ValueError, 'absolute'):
            orca.prepare_submit(saved, {
                'argv': ['orca', 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                         '--body-file', str(rel_copy), '--json'],
            })

        # Bare `orca` works via ORCA_CLI_COMMAND=orca-dev even when `orca` is absent from PATH.
        self.native_env = dict(os.environ, ORCA_CLI_COMMAND=str(dev_stub), PATH='/usr/bin:/bin')
        submit_in = self.root / 'submit-bare.json'
        submit_in.write_text(json.dumps({
            'native': str(native),
            'argv': ['orca', 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                     '--body-file', str(packet), '--json'],
            'timeout': 10,
        }))
        receipt = self.cli('submit', '--attempt', 'ticket-1/1', '--input', str(submit_in))
        self.assertEqual(receipt['reason'], 'settled')

        # If send exits 0 without a follow-up dispatchId, submit-send exits non-zero (fail closed).
        no_followup_stub = _write_orca_stub(
            self.root / 'no-followup-bin',
            shows=shows,
            send_result={'ok': True, 'result': {'delivery': 'queued'}},
        )
        proc = subprocess.run(
            [sys.executable, str(support.ROOT / 'scripts/transport_orca.py'), 'submit-send',
             '--root-dispatch', 'dsp-1', '--', str(no_followup_stub), 'orchestration', 'send',
             '--to', 'dispatch:dsp-1', '--body-file', str(packet), '--json'],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('follow-up', proc.stderr)

        # If initial worker-read fails or returns non-transcript fallback, submit-send warns explicitly on stderr.
        terminal_read = _read_payload('dsp-2')
        terminal_read['result']['source'] = 'terminal'
        warn_stub = _write_orca_stub(
            self.root / 'warn-seed-bin',
            shows=shows,
            reads={'dsp-2': terminal_read},
        )
        warn_record = self.root / 'warn-record.json'
        warn_record.write_text(json.dumps({'show': shows['dsp-1'], 'read': _read_payload('dsp-1')}))
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(warn_stub)}):
            warn_proc = subprocess.run(
                [sys.executable, str(support.ROOT / 'scripts/transport_orca.py'), 'submit-send',
                 '--root-dispatch', 'dsp-1', '--record', str(warn_record), '--',
                 str(warn_stub), 'orchestration', 'send', '--to', 'dispatch:dsp-1',
                 '--body-file', str(packet), '--json'],
                capture_output=True, text=True,
            )
        self.assertEqual(warn_proc.returncode, 0)
        self.assertIn('could not seed the initial transcript cursor', warn_proc.stderr)

    def test_submit_send_and_capture_preserve_packet_across_60_message_cursor_paged_turn(self):
        # Rule: Orca's unpaged worker-read returns only the newest 40 messages; submit-send seeds the opening page
        # and capture pages forward via --cursor so long turns keep the packet message for ADR 0016 verification.
        packet = self.packet('ticket-1/1')
        packet_text = packet.read_text()
        all_msgs = [{'id': 'm-0', 'role': 'user',
                     'blocks': [{'type': 'text', 'text': f'=== TASK ===\n{packet_text}\n=== END ==='}]}]
        all_msgs.extend({'id': f'm-{i}', 'role': 'assistant', 'blocks': [{'type': 'text', 'text': f'step {i}'}]}
                        for i in range(1, 61))

        # First, prove unpaged newest-40 alone fails packet_reply.
        unpaged_path = self.root / 'unpaged.json'
        unpaged_path.write_text(json.dumps({
            'show': _show_payload('dsp-2', follow_up_of='dsp-1', worktree_id=f'repo-1::{self.root}'),
            'read': _read_payload('dsp-2', messages=all_msgs[-40:]),
        }))
        self.assertEqual(
            native_settings.packet_reply(unpaged_path, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (False, False),
        )

        # Now run submit-send when dsp-2 has only message 0 (initial seed), then capture after 60 assistant turns.
        shows = {
            'dsp-1': _show_payload('dsp-1', followed_by='dsp-2', worktree_id=f'repo-1::{self.root}'),
            'dsp-2': _show_payload('dsp-2', follow_up_of='dsp-1', worktree_id=f'repo-1::{self.root}',
                                   last_report='Done after 60 turns'),
        }
        seed_stub = _write_orca_stub(
            self.root / 'seed-bin',
            shows=shows,
            paged_reads={'dsp-2': {'__none__': _read_payload('dsp-2', messages=all_msgs[:1],
                                                             next_cursor='cur-1', limited=False)}},
        )
        record = self.root / 'long-record.json'
        record.write_text(json.dumps({'show': shows['dsp-1'], 'read': _read_payload('dsp-1')}))
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(seed_stub)}):
            proc = subprocess.run(
                [sys.executable, str(support.ROOT / 'scripts/transport_orca.py'), 'submit-send',
                 '--root-dispatch', 'dsp-1', '--record', str(record), '--',
                 str(seed_stub), 'orchestration', 'send', '--to', 'dispatch:dsp-1',
                 '--body-file', str(packet), '--json'],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        # After 60 assistant messages: unpaged returns only newest 40, cursor pages forward 1..50 then 51..60.
        capture_stub = _write_orca_stub(
            self.root / 'capture-bin',
            shows=shows,
            paged_reads={
                'dsp-2': {
                    '__none__': _read_payload('dsp-2', messages=all_msgs[-40:], next_cursor='cur-end', limited=True),
                    'cur-1': _read_payload('dsp-2', messages=all_msgs[1:51], next_cursor='cur-2', limited=True),
                    'cur-2': _read_payload('dsp-2', messages=all_msgs[51:], next_cursor='cur-end', limited=False),
                },
            },
        )
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(capture_stub)}):
            transport_orca.capture_record('dsp-1', record)

        self.assertEqual(
            native_settings.packet_reply(record, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (True, True),
        )

    def test_multi_hop_follow_up_lineage_observed_and_tampered_chain_refused(self):
        # Rule: Orca's `followedBy` points straight to the newest dispatch (skipping dsp-2), while `followUpOf` names
        # the immediate parent; capture_record walks `followUpOf` back to dsp-1 so observe_record and packet_reply
        # verify dsp-3 against registered session dsp-1, while broken links fail closed.
        packet_text = self.packet('ticket-1/1').read_text()
        shows = {
            'dsp-1': _show_payload('dsp-1', followed_by='dsp-3', worktree_id=f'repo-1::{self.root}'),
            'dsp-2': _show_payload('dsp-2', follow_up_of='dsp-1', followed_by='dsp-3',
                                   worktree_id=f'repo-1::{self.root}'),
            'dsp-3': _show_payload('dsp-3', follow_up_of='dsp-2', worktree_id=f'repo-1::{self.root}',
                                   last_report='Third hop done'),
        }
        reads = {
            'dsp-3': _read_payload('dsp-3', messages=[
                {'id': 'u1', 'role': 'user', 'blocks': [{'type': 'text', 'text': f'=== TASK ===\n{packet_text}'}]},
                {'id': 'a1', 'role': 'assistant', 'blocks': [{'type': 'text', 'text': 'Done on hop 3.'}]},
            ]),
        }
        stub = _write_orca_stub(self.root / 'hop-bin', shows=shows, reads=reads)
        record = self.root / 'hop3.json'
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            captured = transport_orca.capture_record('dsp-1', record)
        self.assertEqual([entry['result']['dispatch']['id'] for entry in captured['lineage']], ['dsp-1', 'dsp-2', 'dsp-3'])
        obs = native_settings.observe(record, 'orca', 'dsp-1', None)
        self.assertEqual(obs['observed']['model'], 'claude-sonnet-4-6')
        self.assertEqual(
            native_settings.packet_reply(record, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (True, True),
        )

        # Tampering with the middle link breaks lineage verification.
        broken = json.loads(record.read_text())
        broken['lineage'][1]['result']['dispatch']['followUpOf'] = 'dsp-OTHER'
        broken_path = self.root / 'hop3-broken.json'
        broken_path.write_text(json.dumps(broken))
        with self.assertRaisesRegex(ValueError, 'lineage'):
            native_settings.observe(broken_path, 'orca', 'dsp-1', None)

    def test_observe_record_never_reports_host_typed_requested_settings(self):
        # Rule: ADR 0016 forbids treating host-typed `requested` settings as observed evidence.
        record = self.root / 'requested-only.json'
        record.write_text(json.dumps({
            'show': _show_payload('dsp-1', model='typed-model', effort='high', requested_only=True),
            'read': _read_payload('dsp-1'),
        }))
        obs = native_settings.observe(record, 'orca', 'dsp-1', None)['observed']
        self.assertNotIn('model', obs)
        self.assertNotIn('effort', obs)

    def test_managed_start_records_launch_claim_and_passes_resolved_settings(self):
        # Rule: `transport_orca.py start` records a real managed dispatch_state claim before calling worker-start
        # with the resolved agent, model, effort, --keep-open, and --worktree path:<worktree>.
        repo = self.root / 'managed-repo'
        repo.mkdir()
        self.git(repo, 'init', '-q', '-b', 'main')
        with (repo / '.git/info/exclude').open('a') as excludes:
            excludes.write('\n.scratch/\n.worktrees/\n')
        self.git(repo, 'commit', '-qm', 'base', '--allow-empty')
        wt = repo / '.worktrees/a'
        self.git(repo, 'worktree', 'add', '-q', '--detach', str(wt), 'HEAD')
        card = support.run_card(repo / '.scratch/run/autopilot.md', phase='dispatch',
                                **{'intent-thread': 'host-1'})
        run_control.adopt(card, 'approved managed orca launch', allow_resume=True)
        support.research_fixture(card.parent, ['run/01'])
        support.ticket_file(repo, 'run/01', touches='a')

        packet = repo / 'a.txt'
        route_path = repo / 'a.json'
        complete = support.assignment_file(wt, 'ticket', attempt='a/1').read_text().replace('ticket: fx/01', 'ticket: run/01')
        packet.write_text(f'assignment: a  attempt: a/1\ndispatch_card: {card}\nexecution: {route_path}\n{complete}\n')
        execution = {
            'host': 'claude',
            'target_runtime': 'claude',
            'executor': 'orca',
            'executor_context': 'orca',
            'executor_type': 'orca',
            'executor_config': {},
            'native_dispatch': False,
            'agent': 'builder',
            'job': 'ticket',
            'settings': {'provider': 'claude', 'model': 'claude-sonnet-4-6', 'effort': 'high'},
        }
        routed = dispatch_state.issue_route(card, repo, 'a/1', packet, wt, execution, [])
        route_path.write_text(json.dumps(routed))
        proof = repo / 'capacity.txt'
        proof.write_text('capacity verified: 1 free slot\n')
        dispatch_state.plan(
            card,
            {
                'assignments': [{'assignment': 'a', 'attempt': 'a/1', 'job': 'ticket',
                                 'packet': str(packet), 'execution': str(route_path),
                                 'worktree': str(wt), 'depends_on': [], 'touches': ['a']}],
                'launch': ['a/1'],
                'deferred': {},
                'capacity': {'limit': 1, 'evidence': [str(proof)]},
                'decomposition': 'one approved managed Orca ticket',
                'integration_owner': 'host-1',
            },
            expected_revision=run_control.read(card)['revision'],
        )

        log = self.root / 'start-calls.jsonl'
        stub = _write_orca_stub(self.root / 'start-bin', log_path=log)
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            code = transport_orca.main(['start', '--route', str(route_path), '--worktree', str(wt),
                                        '--call-id', 'orca-call-1'])
        self.assertEqual(code, 0)
        claim = dispatch_state.matching_claim(card, 'a/1', {'assignment': 'a'}, routed)
        self.assertIsNotNone(claim)
        self.assertEqual(claim['call_id'], 'orca-call-1')
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(calls[0][:3], ['orchestration', 'worker-start', '--keep-open'])
        self.assertIn('--model', calls[0])
        self.assertIn('claude-sonnet-4-6', calls[0])
        self.assertIn('--effort', calls[0])
        self.assertIn('high', calls[0])
        self.assertIn(f'path:{wt.resolve()}', calls[0])

    def test_follow_up_lineage_tracks_submit_poll_wait_collect_and_retire(self):
        # Rule: submitting a packet via `orca orchestration send --to dispatch:<id> --body-file <packet>` onto a settled
        # --keep-open worker creates a follow-up dispatch linked by `followedBy`, and poll/wait/collect/retire follow it.
        orca = worker_transport.get('orca')
        log = self.root / 'orca-calls.jsonl'
        packet = self.packet('ticket-1/1')
        shows = {
            'dsp-1': _show_payload('dsp-1', worker_state='succeeded', followed_by='dsp-2', handed_on_to='dsp-2'),
            'dsp-2': _show_payload('dsp-2', worker_state='ready', follow_up_of='dsp-1', last_report=None),
        }
        stub = _write_orca_stub(self.root / 'orca-bin', shows=shows, log_path=log)
        saved = {'orca': {'dispatch': 'dsp-1'}, 'packet': str(packet), 'runtime': 'orca', 'native_session': 'dsp-1'}

        # Submit validates --body-file against the registered packet and refuses --delivery immediate.
        with self.assertRaisesRegex(ValueError, 'immediate'):
            orca.prepare_submit(saved, {
                'argv': [str(stub), 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                         '--body-file', str(packet), '--delivery', 'immediate', '--json'],
            })
        prepared = orca.prepare_submit(saved, {
            'argv': [str(stub), 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                     '--body-file', str(packet), '--json'],
        })
        self.assertIn('--body-file', prepared['argv'])
        self.assertIn('submit-send', prepared['argv'])

        # Poll follows dsp-1 -> dsp-2 and sees dsp-2 busy while ready.
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            line, state, raw = orca.poll_state(saved)
            self.assertEqual(state, 'busy')
            self.assertEqual(raw['active_dispatch'], 'dsp-2')
            self.assertIsNone(orca.wait_exit_code(state, raw))
            self.assertIn('dsp-2', line)

        # Waiting-on-human via observation.agentWait or projection.attention maps to waiting (exit 1).
        shows['dsp-2'] = _show_payload('dsp-2', worker_state='ready', follow_up_of='dsp-1',
                                       agent_wait={'source': 'hook', 'reason': 'permission prompt'})
        stub = _write_orca_stub(self.root / 'orca-bin', shows=shows)
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            _, state, raw = orca.poll_state(saved)
            self.assertEqual(state, 'waiting')
            self.assertEqual(orca.wait_exit_code(state, raw), 1)

        shows['dsp-2'] = _show_payload('dsp-2', worker_state='ready', follow_up_of='dsp-1',
                                       attention={'categories': ['approval'], 'requiresAction': True})
        stub = _write_orca_stub(self.root / 'orca-bin', shows=shows)
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            _, state, _ = orca.poll_state(saved)
            self.assertEqual(state, 'waiting')

        # A worker that called worker_done (state=succeeded) while still emitting its final reply (activity=working)
        # stays busy until projection.stage.activity leaves working.
        still_replying = _show_payload('dsp-2', worker_state='succeeded', follow_up_of='dsp-1', last_report=None)
        still_replying['result']['projection']['stage']['activity'] = 'working'
        shows['dsp-2'] = still_replying
        stub = _write_orca_stub(self.root / 'orca-bin', shows=shows)
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            _, state, raw = orca.poll_state(saved)
            self.assertEqual(state, 'busy')
            self.assertIsNone(orca.wait_exit_code(state, raw))

        # Once dsp-2 succeeds and its turn goes idle, poll returns idle (exit 0), collect_check passes, and retire releases dsp-2.
        shows['dsp-2'] = _show_payload('dsp-2', worker_state='succeeded', follow_up_of='dsp-1',
                                       last_report='Implemented ticket-1')
        stub = _write_orca_stub(
            self.root / 'orca-bin',
            shows=shows,
            release_result={'ok': True, 'result': {'dispatchId': 'dsp-2', 'state': 'released',
                                                   'processAction': 'closed_agent_terminal'}},
            log_path=log,
        )
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            _, state, raw = orca.poll_state(saved)
            self.assertEqual(state, 'idle')
            self.assertEqual(orca.wait_exit_code(state, raw), 0)
            code, answer = native_wait.transport_turn(orca, 'dsp-1')
            self.assertEqual(code, 0)
            self.assertIn('dsp-2', answer)
            evidence = orca.collect_check(saved)
            self.assertTrue(any('dsp-2' in item for item in evidence))
            # Retirement refuses missing, empty, or non-list evidence.
            for bad_req in ({}, {'evidence': []}, {'evidence': 'not-a-list'}):
                with self.assertRaisesRegex(ValueError, 'evidence'):
                    orca.retire(saved, self.state, bad_req, require_closable=lambda: None,
                                recheck_closable=lambda: None, script_path=Path(__file__))
            ev, _ = orca.retire(saved, self.state, {'evidence': ['worker-show dsp-2: succeeded']},
                                require_closable=lambda: None, recheck_closable=lambda: None,
                                script_path=Path(__file__))
            self.assertTrue(any('dsp-2' in item and 'released' in item for item in ev))

        calls = [json.loads(line) for line in log.read_text().splitlines()]
        release_calls = [c for c in calls if c[:2] == ['orchestration', 'worker-release']]
        self.assertTrue(release_calls and 'dsp-2' in release_calls[-1])

    def test_observe_record_and_packet_reply_verify_admitted_settings_lineage_and_preamble_wrapped_packet(self):
        # Rule: observe_record prefers admitted runtime settings over effective/configured, validates follow-up lineage,
        # and packet_reply accepts packets wrapped inside Orca's dispatch preamble when attempt header matches.
        packet_text = self.packet('ticket-1/1').read_text()
        record = self.root / 'orca-record.json'
        record.write_text(json.dumps({
            'rootDispatchId': 'dsp-1',
            'show': _show_payload(
                'dsp-2',
                worker_state='succeeded',
                follow_up_of='dsp-1',
                model='claude-sonnet-4-6',
                effort='medium',
                admitted_model='claude-sonnet-4-6',
                admitted_effort='high',
                last_report='Done',
            ),
            'read': _read_payload('dsp-2', messages=[
                {'role': 'user', 'blocks': [{'type': 'text', 'text': f'=== TASK ===\n{packet_text}\n=== END ==='}]},
                {'role': 'assistant', 'blocks': [{'type': 'text', 'text': 'Finished ticket-1 and wrote report.'}]},
            ]),
        }))
        obs = native_settings.observe(record, 'orca', 'dsp-1', None)
        self.assertEqual(obs['observed']['runtime'], 'orca')
        self.assertEqual(obs['observed']['provider'], 'claude')
        self.assertEqual(obs['observed']['model'], 'claude-sonnet-4-6')
        self.assertEqual(obs['observed']['effort'], 'high')
        self.assertEqual(
            native_settings.packet_reply(record, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (True, True),
        )

        # Unrelated dispatch fails closed.
        with self.assertRaisesRegex(ValueError, 'does not belong'):
            native_settings.observe(record, 'orca', 'dsp-OTHER', None)

        # Missing assistant reply returns (True, False).
        no_reply = self.root / 'orca-no-reply.json'
        no_reply.write_text(json.dumps({
            'rootDispatchId': 'dsp-1',
            'show': _show_payload('dsp-2', worker_state='ready', follow_up_of='dsp-1', last_report=None),
            'read': _read_payload('dsp-2', messages=[
                {'role': 'user', 'blocks': [{'type': 'text', 'text': f'=== TASK ===\n{packet_text}\n=== END ==='}]},
            ]),
        }))
        self.assertEqual(
            native_settings.packet_reply(no_reply, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (True, False),
        )

    def test_packet_reply_verifies_truncated_worker_read_via_orchestration_brief(self):
        # Rule: when Orca's worker-read truncates long preamble-wrapped user messages, `brief` proves the full packet
        # only when brief.dispatchId/taskId match the show record and the user message in read is its delivered prefix.
        packet_text = self.packet('ticket-1/1').read_text()
        full_preamble = (
            'You are working inside Orca, a multi-agent IDE. You are a dispatched worker.\n'
            'Your task ID is: tsk-1\n'
            + ('x' * 1300) + '\n' + packet_text
        )
        truncated_user = full_preamble[:1200] + '\n… (truncated)'
        record = self.root / 'orca-truncated.json'
        record.write_text(json.dumps({
            'rootDispatchId': 'dsp-1',
            'show': _show_payload('dsp-2', worker_state='succeeded', follow_up_of='dsp-1', last_report='Done'),
            'read': _read_payload('dsp-2', messages=[
                {'role': 'user', 'blocks': [{'type': 'text', 'text': truncated_user}]},
                {'role': 'assistant', 'blocks': [{'type': 'text', 'text': 'Finished ticket-1.'}]},
            ]),
            'brief': {'ok': True, 'result': {'dispatchId': 'dsp-2', 'taskId': 'tsk-1', 'preamble': full_preamble}},
        }))
        self.assertEqual(
            native_settings.packet_reply(record, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
            (True, True),
        )
        # Mismatched brief dispatchId (including the older root dispatch) or unverified followUpOf fails closed.
        for bad_id in ('dsp-OTHER', 'dsp-1'):
            bad_brief = json.loads(record.read_text())
            bad_brief['brief']['result']['dispatchId'] = bad_id
            bad_path = self.root / f'orca-bad-brief-{bad_id}.json'
            bad_path.write_text(json.dumps(bad_brief))
            self.assertEqual(
                native_settings.packet_reply(bad_path, 'orca', 'dsp-1', 'ticket-1/1', packet=packet_text),
                (False, False),
            )
        unrelated_follow_up = json.loads(record.read_text())
        unrelated_follow_up['show']['result']['dispatch']['followUpOf'] = 'dsp-UNRELATED'
        unrelated_path = self.root / 'orca-unrelated-followup.json'
        unrelated_path.write_text(json.dumps(unrelated_follow_up))
        with self.assertRaisesRegex(ValueError, 'does not belong'):
            native_settings.observe(unrelated_path, 'orca', 'dsp-1', None)

    def test_retire_refuses_release_unknown_and_failed_worker_returns_nonzero_wait(self):
        # Rule: release_unknown fails retirement closed; a failed worker exits native_wait with code 1.
        orca = worker_transport.get('orca')
        shows = {'dsp-1': _show_payload('dsp-1', worker_state='failed', last_report='error')}
        stub = _write_orca_stub(
            self.root / 'orca-fail',
            shows=shows,
            release_result={'ok': True, 'result': {'dispatchId': 'dsp-1', 'state': 'release_unknown',
                                                   'lastError': 'process exit unconfirmed'}},
        )
        saved = {'orca': {'dispatch': 'dsp-1'}, 'runtime': 'orca', 'native_session': 'dsp-1'}
        with patch.dict(os.environ, {'ORCA_CLI_COMMAND': str(stub)}):
            _, state, raw = orca.poll_state(saved)
            self.assertEqual(state, 'idle')
            self.assertEqual(orca.wait_exit_code(state, raw), 1)
            with self.assertRaisesRegex(ValueError, 'release_unknown|unconfirmed'):
                orca.retire(saved, self.state, {'evidence': ['worker-show dsp-1: failed']},
                            require_closable=lambda: None, recheck_closable=lambda: None,
                            script_path=Path(__file__))


if __name__ == '__main__':
    unittest.main()
