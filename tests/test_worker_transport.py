#!/usr/bin/env python3
"""Shared worker-transport conformance suite (ADR 0023).

Verifies that every registered WorkerTransport (herdr, t3, and any transport registered later)
honors the same protocol, capability declarations, and lifecycle rules across routing, placement,
submit, unified 5-state polling, observation/collection, retirement, and reap.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

import support
from lifecycle_case import WorkerLifecycleCase

import agent_models
import executor_config
import native_settings
import native_wait
import worker_lifecycle
import worker_transport
from worker_transport import (
    POLL_STATES,
    TransportCapabilities,
    TransportUnavailable,
    WorkerTransport,
)


class RegistryAndProtocolConformance(unittest.TestCase):
    """Every registered transport conforms to WorkerTransport and declares its capabilities explicitly."""

    def test_builtin_transports_are_registered_and_satisfy_protocol(self):
        names = worker_transport.names()
        self.assertEqual(set(names), {'herdr', 'orca', 't3'})
        for transport in worker_transport.all_transports():
            with self.subTest(transport=transport.name):
                self.assertIsInstance(transport, WorkerTransport)
                self.assertIsInstance(transport.capabilities, TransportCapabilities)
                self.assertTrue(transport.name.strip())
                self.assertTrue(transport.resource_noun.strip())
                self.assertIsInstance(transport.extra_setting_keys, tuple)
                self.assertTrue((support.ROOT / transport.guide_path).is_file(),
                                f'Guide file missing for {transport.name}: {transport.guide_path}')
                self.assertEqual(worker_transport.guide_path(transport.name), transport.guide_path)
        self.assertEqual(worker_transport.guide_path('subagent'), 'hosts/executors/subagent.md')

    def test_capability_declarations_match_adr_0023_rules(self):
        # Rule: capability flags declare where a transport has or lacks the means for each framework rule.
        herdr = worker_transport.get('herdr')
        t3 = worker_transport.get('t3')
        orca = worker_transport.get('orca')
        self.assertEqual(herdr.capabilities, TransportCapabilities(
            controls_argv=True,
            controls_worktree_path=True,
            owns_session_record=False,
            supports_effort_readback=False,
            supports_remote_env=False,
            ambient_session=True,
            stamps_packet_attempt=True,
        ))
        self.assertEqual(t3.capabilities, TransportCapabilities(
            controls_argv=False,
            controls_worktree_path=False,
            owns_session_record=True,
            supports_effort_readback=True,
            supports_remote_env=True,
            ambient_session=False,
            stamps_packet_attempt=False,
        ))
        self.assertEqual(orca.capabilities, TransportCapabilities(
            controls_argv=False,
            controls_worktree_path=True,
            owns_session_record=True,
            supports_effort_readback=True,
            supports_remote_env=True,
            ambient_session=True,
            stamps_packet_attempt=False,
        ))

    def test_session_detection_and_ambient_gating(self):
        # Rule: Herdr and Orca are ambient when their session markers are set; T3 is explicit even when T3CODE_CLI_PATH is present.
        herdr = worker_transport.get('herdr')
        t3 = worker_transport.get('t3')
        orca = worker_transport.get('orca')
        for transport in worker_transport.all_transports():
            self.assertFalse(transport.detect_session({}))
        self.assertTrue(herdr.detect_session({'HERDR_ENV': '1'}))
        self.assertFalse(herdr.detect_session({'HERDR_ENV': '0'}))
        self.assertTrue(t3.detect_session({'T3CODE_CLI_PATH': '/usr/local/bin/t3'}))
        self.assertTrue(orca.detect_session({'ORCA_TERMINAL_HANDLE': 'term_1'}))
        self.assertTrue(orca.detect_session({'ORCA_AGENT_SESSION_ID': 'sess-1'}))
        self.assertEqual(worker_transport.detect_sessions({'HERDR_ENV': '1', 'T3CODE_CLI_PATH': '/t3'},
                                                          ambient_only=True), (herdr,))
        self.assertEqual(set(worker_transport.detect_sessions({'HERDR_ENV': '1', 'ORCA_TERMINAL_HANDLE': 'term_1',
                                                               'T3CODE_CLI_PATH': '/t3'},
                                                              ambient_only=True)), {herdr, orca})
        self.assertEqual(set(worker_transport.detect_sessions({'HERDR_ENV': '1', 'T3CODE_CLI_PATH': '/t3'},
                                                              ambient_only=False)), {herdr, t3})
        self.assertIsNotNone(herdr.session_start_hint('claude', support.ROOT))
        self.assertIsNone(herdr.session_start_hint('antigravity', support.ROOT))
        self.assertIsNotNone(orca.session_start_hint('claude', support.ROOT))
        self.assertIsNone(orca.session_start_hint('antigravity', support.ROOT))
        self.assertIsNone(t3.session_start_hint('claude', support.ROOT))

    def test_register_rejects_invalid_objects_and_for_registration_rejects_conflicts(self):
        with self.assertRaises(TypeError):
            worker_transport.register(object())  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, 'multiple transports'):
            worker_transport.for_registration({'herdr': {'session': 's'}, 't3': {'thread': 'th-1'}}, {})
        with self.assertRaisesRegex(ValueError, 'resolved route requires herdr'):
            worker_transport.for_registration({'t3': {'thread': 'th-1'}},
                                              {'executor_type': 'herdr', 'executor_context': 'herdr'})

    def test_every_registered_transport_is_covered_by_the_conformance_matrix(self):
        # Rule: adding a new transport requires adding its conformance fixture here so ADR 0023 is verified.
        self.assertEqual(set(worker_transport.names()), set(TRANSPORT_FIXTURES))


class _HerdrFixture:
    """Test fixture driving Herdr through a stub `herdr` CLI."""

    name = 'herdr'

    def setup_route(self, case: WorkerLifecycleCase) -> dict:
        case.herdr_fixture()
        execution = {
            'host': 'claude',
            'target_runtime': 'claude',
            'executor': 'herdr',
            'executor_context': 'herdr',
            'executor_type': 'herdr',
            'executor_config': {},
            'native_dispatch': False,
            'agent': 'builder',
            'job': 'ticket',
            'settings': {'model': 'sonnet', 'effort': 'high'},
            'launch': {'writes': 'worktree', 'argv': ['--permission-mode', 'dontAsk'],
                       'verify': {'permission_mode': 'dontAsk'}},
        }
        case.execution.write_text(json.dumps(execution))
        return execution

    def register_fields(self, case: WorkerLifecycleCase, *, owned: bool = True) -> dict:
        return dict(worker='builder-1', runtime='claude', session='native-1',
                    owned=owned, herdr={'session': 'fixture-session'})

    def write_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> Path:
        return case.native(attempt)

    def complete_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> dict:
        return case.completion_evidence(attempt)

    def valid_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['herdr', '--session', 'fixture-session', 'agent', 'prompt', 'builder-1',
                packet.read_text(), '--wait', '--until', 'working', '--timeout', '5000']

    def bad_wait_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['herdr', '--session', 'fixture-session', 'agent', 'prompt', 'builder-1',
                packet.read_text(), '--wait']

    def retire_request(self, case: WorkerLifecycleCase) -> Path:
        path = case.root / 'herdr-retire.json'
        path.write_text(json.dumps({'session': 'fixture-session', 'pane': 'pane-1',
                                    'jobs_evidence': ['no owned jobs'],
                                    'acceptance': {'decision': 'deferred', 'reason': 'review pending'}}))
        return path

    def set_poll_state(self, case: WorkerLifecycleCase, state: str) -> None:
        closed_marker = case.root / 'native-closed'
        closed_marker.unlink(missing_ok=True)
        if state == 'gone':
            case.herdr_fixture()
            closed_marker.write_text('closed\n')
        elif state == 'idle':
            case.herdr_fixture(agent_status='idle', probe_status='idle')
        elif state == 'busy':
            case.herdr_fixture(agent_status='working', probe_status='working')
        elif state == 'waiting':
            case.herdr_fixture(agent_status='blocked', probe_status='blocked')
        elif state == 'silent':
            directory = case.root / 'silent-bin'
            directory.mkdir(exist_ok=True)
            stub = directory / 'herdr'
            stub.write_text('#!/bin/sh\necho "not-json" >&2\nexit 1\n')
            stub.chmod(stat.S_IRWXU)
            case.native_env = dict(os.environ, PATH=str(directory) + os.pathsep + os.environ['PATH'])
        else:
            raise AssertionError(f'Unknown poll state {state}')

    def route_config(self, case: WorkerLifecycleCase) -> tuple[dict, dict[str, str]]:
        return ({
            'models': {'sol': {'description': 'Test model',
                               'bindings': [{'runtime': 'claude', 'id': 'sonnet'}]}},
            'transports': {'claude': ['herdr']},
            'agents': {'builder': {'model': 'sol'}},
        }, {'HERDR_ENV': '1'})

    def unavailable_env(self, case: WorkerLifecycleCase) -> dict[str, str]:
        return {'HERDR_ENV': ''}


class _T3Fixture:
    """Test fixture driving T3 through a stub `t3` CLI."""

    name = 't3'

    def write_t3_stub(self, case: WorkerLifecycleCase, *, status: str = 'completed',
                      archived: bool = False, asks: int = 0, says: str | None = None,
                      messages: list[dict] | None = None) -> None:
        directory = case.root / 't3-bin'
        directory.mkdir(exist_ok=True)
        stub = directory / 't3'
        payload = {
            'thread': {'threadId': 'th-1', 'title': 'zloop/ws/ticket-1 builder',
                       'status': status, 'providerInstanceId': 'claude', 'model': 'sonnet',
                       'archived': archived, 'pendingRequestCount': asks},
            'messages': messages if messages is not None else [
                {'role': 'user', 'text': 'attempt: ticket-1/1'},
                {'role': 'assistant', 'text': 'assignment done'},
            ],
        }
        stub.write_text('#!' + sys.executable + '\n' + f'''
import json, sys
args = sys.argv[1:]
if args[:2] == ['thread', 'show'] and '--json' in args:
    if {says!r}:
        sys.exit({says!r})
    print(json.dumps({payload!r}))
    sys.exit(0)
if args[:2] == ['thread', 'send']:
    print(json.dumps({{'threadId': args[2], 'status': 'starting'}}))
    sys.exit(0)
if args[:2] == ['thread', 'list'] and '--json' in args:
    print(json.dumps([{{'threadId': 'th-1', 'status': {status!r}}}]))
    sys.exit(0)
sys.exit(3)
''')
        stub.chmod(stat.S_IRWXU)
        base_env = getattr(case, 'native_env', None) or os.environ
        env = dict(base_env, PATH=str(directory) + os.pathsep + base_env['PATH'])
        for marker in ('T3CODE_CLI_PATH', 'T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN'):
            env.pop(marker, None)
        case.native_env = env

    def setup_route(self, case: WorkerLifecycleCase) -> dict:
        self.write_t3_stub(case)
        execution = {
            'host': 'claude',
            'target_runtime': 'claude',
            'executor': 't3',
            'executor_context': 't3',
            'executor_type': 't3',
            'executor_config': {},
            'native_dispatch': False,
            'agent': 'builder',
            'job': 'ticket',
            'settings': {'model': 'sonnet', 'provider': 'claude'},
        }
        case.execution.write_text(json.dumps(execution))
        return execution

    def register_fields(self, case: WorkerLifecycleCase, *, owned: bool = True) -> dict:
        return dict(worker='th-1', runtime='t3', session='th-1',
                    owned=owned, t3={'thread': 'th-1'})

    def write_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> Path:
        path = case.root / (attempt.replace('/', '-') + '.json')
        path.write_text(json.dumps({
            'thread': {'threadId': 'th-1', 'status': 'completed',
                       'providerInstanceId': 'claude', 'model': 'sonnet'},
            'messages': [],
        }))
        return path

    def complete_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> dict:
        path = case.native_paths[attempt]
        record = json.loads(path.read_text())
        record['messages'] += [
            {'role': 'user', 'text': case.packet(attempt).read_text()},
            {'role': 'assistant', 'text': 'assignment done'},
        ]
        path.write_text(json.dumps(record))
        return {'native': str(path)}

    def valid_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['t3', 'thread', 'send', 'th-1', packet.read_text()]

    def bad_wait_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['t3', 'thread', 'send', 'th-1', packet.read_text(), '--wait']

    def retire_request(self, case: WorkerLifecycleCase) -> Path:
        path = case.root / 't3-retire.json'
        path.write_text(json.dumps({'evidence': ['t3 thread show th-1: completed'],
                                    'acceptance': {'decision': 'deferred', 'reason': 'review pending'}}))
        return path

    def set_poll_state(self, case: WorkerLifecycleCase, state: str) -> None:
        if state == 'gone':
            self.write_t3_stub(case, status='completed', archived=True)
        elif state == 'idle':
            self.write_t3_stub(case, status='completed', archived=False)
        elif state == 'busy':
            self.write_t3_stub(case, status='running')
        elif state == 'waiting':
            self.write_t3_stub(case, status='waiting', asks=1)
        elif state == 'silent':
            self.write_t3_stub(case, says='No running T3 Code server.')
        else:
            raise AssertionError(f'Unknown poll state {state}')

    def route_config(self, case: WorkerLifecycleCase) -> tuple[dict, dict[str, str]]:
        home = case.root / 't3home' / 'userdata'
        home.mkdir(parents=True, exist_ok=True)
        (home / 'server-runtime.json').write_text('{}')
        self.write_t3_stub(case)
        return ({
            'models': {'sol': {'description': 'Test model',
                               'bindings': [{'runtime': 'claude', 'id': 'sonnet'}]}},
            'transports': {'claude': ['t3']},
            'agents': {'builder': {'model': 'sol'}},
        }, {'PATH': case.native_env['PATH'], 'T3CODE_HOME': str(case.root / 't3home'), 'HERDR_ENV': ''})

    def unavailable_env(self, case: WorkerLifecycleCase) -> dict[str, str]:
        return {'T3CODE_HOME': str(case.root / 'missing-t3-home'), 'HERDR_ENV': ''}


class _OrcaFixture:
    """Test fixture driving Orca through a stub `orca` CLI."""

    name = 'orca'

    def write_orca_stub(self, case: WorkerLifecycleCase, *, worker_state: str = 'succeeded',
                        release_state: str = 'not_requested', agent_wait: dict | None = None,
                        says: str | None = None, last_report: str | None = 'assignment done') -> Path:
        directory = case.root / 'orca-bin'
        directory.mkdir(exist_ok=True)
        stub = directory / 'orca'
        workspace_id = f'repo-1::{case.root}'
        show_payload = {
            'ok': True,
            'result': {
                'dispatch': {'id': 'dsp-1', 'taskId': 'tsk-1', 'runId': 'run-1',
                             'status': 'completed' if worker_state == 'succeeded' else 'dispatched',
                             'followUpOf': None, 'followedBy': None},
                'worker': {'dispatchId': 'dsp-1', 'state': worker_state, 'stage': 'settled',
                           'startOptions': {'launch': {'effective': {'agent': 'claude', 'model': 'sonnet'}}},
                           'agentTerminalHandle': 'term_1', 'worktreeId': workspace_id},
                'projection': {'runId': 'run-1', 'provider': {'id': 'claude', 'model': 'sonnet'},
                               'host': {'id': 'local'}, 'workspace': {'id': workspace_id},
                               'liveness': {'verdict': 'exited' if release_state == 'released' else 'live'},
                               'stage': {'activity': 'idle' if worker_state == 'succeeded' else 'working'},
                               'nextAction': {'argv': []}},
                'terminalResource': {'releaseState': release_state, 'terminalHandle': 'term_1'},
                'handedOnTo': None,
                'observation': {'agentWait': agent_wait},
                'lastReport': last_report,
            },
        }
        status_payload = {'ok': True, 'result': {'runtime': {'reachable': True, 'state': 'ready'},
                                                 'graph': {'state': 'ready'}}}
        agents_payload = {'ok': True, 'result': {'agents': [{'id': 'claude', 'name': 'Claude'}]}}
        read_payload = {'ok': True, 'result': {'dispatchId': 'dsp-2', 'source': 'transcript',
                                               'transcript': {'messages': [], 'nextCursor': 'cur-1',
                                                              'limited': False, 'returnedMessageCount': 0},
                                               'cursor': 'cur-1'}}
        release_payload = {'ok': True, 'result': {'dispatchId': 'dsp-1', 'state': 'released',
                                                  'processAction': 'closed_agent_terminal'}}
        send_payload = {'ok': True, 'result': {'dispatchId': 'dsp-2', 'followUpOf': 'dsp-1', 'delivery': 'follow_up'}}
        stub.write_text('#!' + sys.executable + '\n' + f'''
import json, sys
args = sys.argv[1:]
if {says!r}:
    print({says!r}, file=sys.stderr)
    sys.exit(1)
if args and args[0] == 'status':
    print(json.dumps({status_payload!r}))
    sys.exit(0)
if args[:2] == ['agent', 'installed']:
    print(json.dumps({agents_payload!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-show']:
    print(json.dumps({show_payload!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-read']:
    print(json.dumps({read_payload!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'send']:
    print(json.dumps({send_payload!r}))
    sys.exit(0)
if args[:2] == ['orchestration', 'worker-release']:
    print(json.dumps({release_payload!r}))
    sys.exit(0)
sys.exit(3)
''')
        stub.chmod(stat.S_IRWXU)
        base_env = getattr(case, 'native_env', None) or os.environ
        env = dict(base_env, PATH=str(directory) + os.pathsep + base_env['PATH'], ORCA_CLI_COMMAND=str(stub))
        for marker in ('ORCA_TERMINAL_HANDLE', 'ORCA_AGENT_SESSION_ID', 'ZLOOP_ORCA_ENVIRONMENT'):
            env.pop(marker, None)
        case.native_env = env
        return stub

    def setup_route(self, case: WorkerLifecycleCase) -> dict:
        self.write_orca_stub(case)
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
            'settings': {'model': 'sonnet', 'provider': 'claude'},
        }
        case.execution.write_text(json.dumps(execution))
        return execution

    def register_fields(self, case: WorkerLifecycleCase, *, owned: bool = True) -> dict:
        return dict(worker='dsp-1', runtime='orca', session='dsp-1',
                    owned=owned, orca={'dispatch': 'dsp-1'})

    def write_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> Path:
        path = case.root / (attempt.replace('/', '-') + '-orca.json')
        path.write_text(json.dumps({
            'show': {'ok': True, 'result': {
                'dispatch': {'id': 'dsp-1', 'taskId': 'tsk-1', 'runId': 'run-1', 'status': 'completed'},
                'worker': {'dispatchId': 'dsp-1', 'state': 'succeeded',
                           'startOptions': {'launch': {'effective': {'agent': 'claude', 'model': 'sonnet'}}}},
                'projection': {'provider': {'id': 'claude', 'model': 'sonnet'}},
                'lastReport': 'READY',
            }},
            'read': {'ok': True, 'result': {
                'dispatchId': 'dsp-1', 'source': 'transcript',
                'transcript': {'messages': []},
            }},
        }))
        return path

    def complete_native(self, case: WorkerLifecycleCase, attempt: str = 'ticket-1/1') -> dict:
        path = case.native_paths[attempt]
        record = json.loads(path.read_text())
        packet_text = case.packet(attempt).read_text()
        record['read']['result']['transcript']['messages'] += [
            {'role': 'user', 'blocks': [{'type': 'text', 'text': f'=== TASK ===\n{packet_text}\n=== END ==='}]},
            {'role': 'assistant', 'blocks': [{'type': 'text', 'text': 'assignment done'}]},
        ]
        path.write_text(json.dumps(record))
        return {'native': str(path)}

    def valid_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['orca', 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                '--body-file', str(packet), '--json']

    def bad_wait_submit_argv(self, case: WorkerLifecycleCase, packet: Path) -> list[str]:
        return ['orca', 'orchestration', 'send', '--to', 'dispatch:dsp-1', '--subject', 'work',
                '--body-file', str(packet), '--delivery', 'immediate', '--json']

    def retire_request(self, case: WorkerLifecycleCase) -> Path:
        path = case.root / 'orca-retire.json'
        path.write_text(json.dumps({'evidence': ['orca worker-show dsp-1: succeeded'],
                                    'acceptance': {'decision': 'deferred', 'reason': 'review pending'}}))
        return path

    def set_poll_state(self, case: WorkerLifecycleCase, state: str) -> None:
        if state == 'gone':
            self.write_orca_stub(case, worker_state='succeeded', release_state='released')
        elif state == 'idle':
            self.write_orca_stub(case, worker_state='succeeded', release_state='not_requested')
        elif state == 'busy':
            self.write_orca_stub(case, worker_state='ready', release_state='not_requested')
        elif state == 'waiting':
            self.write_orca_stub(case, worker_state='ready',
                                 agent_wait={'source': 'hook', 'reason': 'approval prompt'})
        elif state == 'silent':
            self.write_orca_stub(case, says='Orca runtime unavailable.')
        else:
            raise AssertionError(f'Unknown poll state {state}')

    def route_config(self, case: WorkerLifecycleCase) -> tuple[dict, dict[str, str]]:
        stub = self.write_orca_stub(case)
        return ({
            'models': {'sol': {'description': 'Test model',
                               'bindings': [{'runtime': 'claude', 'id': 'sonnet'}]}},
            'transports': {'claude': ['orca']},
            'agents': {'builder': {'model': 'sol'}},
        }, {'PATH': case.native_env['PATH'], 'ORCA_CLI_COMMAND': str(stub), 'HERDR_ENV': ''})

    def unavailable_env(self, case: WorkerLifecycleCase) -> dict[str, str]:
        return {'PATH': '', 'ORCA_CLI_COMMAND': '', 'HERDR_ENV': ''}


TRANSPORT_FIXTURES = {'herdr': _HerdrFixture(), 't3': _T3Fixture(), 'orca': _OrcaFixture()}


class SharedTransportLifecycleConformance(WorkerLifecycleCase):
    """Run every ADR 0023 lifecycle stage across every registered transport."""

    def setUp(self):
        super().setUp()
        for marker in ('T3CODE_CLI_PATH', 'T3CODE_THREAD_ID', 'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN', 'HERDR_ENV',
                       'ORCA_CLI_COMMAND', 'ORCA_TERMINAL_HANDLE', 'ORCA_AGENT_SESSION_ID', 'ZLOOP_ORCA_ENVIRONMENT'):
            os.environ.pop(marker, None)

    def _register_and_ready(self, fixture, *, owned: bool = True):
        fixture.setup_route(self)
        self.register(**fixture.register_fields(self, owned=owned))
        native = fixture.write_native(self)
        self.record('startup', native=str(native))
        self.record('submitted', evidence=['transport: accepted'])
        return self.cli('status', '--attempt', 'ticket-1/1')['attempts'][0]

    def test_routing_and_preflight_follow_transport_capabilities(self):
        # Rule: resolved routes use each transport's guide and emit launch controls iff controls_argv is True;
        # unavailable environments fail preflight.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name):
                self.setUp()
                transport = worker_transport.get(name)
                config, env = fixture.route_config(self)
                user = self.root / 'executors.json'
                user.write_text(json.dumps(config))
                machine = tempfile.TemporaryDirectory(prefix='zloop conformance ')
                self.addCleanup(machine.cleanup)
                with patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', **env)):
                    route = agent_models.resolve_execution(
                        self.root, user, 'claude', 'builder', {}, job='ticket',
                        worktree=self.root, reports=self.root / 'reports')
                    self.assertEqual(route['executor_type'], transport.name)
                    self.assertEqual(route['executor_guide'], str(support.ROOT / transport.guide_path))
                    self.assertEqual('launch' in route, transport.capabilities.controls_argv)
                with patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='',
                                                                 **fixture.unavailable_env(self))):
                    with self.assertRaises(TransportUnavailable):
                        transport.preflight(self.root, {'type': name}, {}, {'model': 'sonnet'}, writes='worktree')

    def test_registration_stores_placement_and_enforces_packet_attempt_capability(self):
        # Rule: stamps_packet_attempt=True prepends attempt: to a packet lacking it; False refuses missing attempt:.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name):
                self.setUp()
                transport = worker_transport.get(name)
                fixture.setup_route(self)
                full_packet = self.packet('ticket-1/1').read_text()
                bare_packet = self.root / 'bare-packet.txt'
                bare_packet.write_text('\n'.join(
                    line for line in full_packet.splitlines() if not line.startswith('attempt:')) + '\n')
                fields = dict(fixture.register_fields(self), packet=str(bare_packet))
                if transport.capabilities.stamps_packet_attempt:
                    self.register(**fields)
                    saved = self.cli('status', '--attempt', 'ticket-1/1')['attempts'][0]
                    self.assertIn(name, saved)
                    self.assertIn('attempt: ticket-1/1', bare_packet.read_text())
                else:
                    error = self.register(code=2, **fields)
                    self.assertIn('attempt: ticket-1/1', error)
                    self.register(**fixture.register_fields(self))
                    saved = self.cli('status', '--attempt', 'ticket-1/1')['attempts'][0]
                    self.assertIn(name, saved)

    def test_cross_transport_registration_and_submit_mismatches_are_refused(self):
        # Rule: a registration field cannot override a resolved route's transport, Antigravity requires a T3 route,
        # and a worker registered on one transport cannot submit through another transport's argv.
        herdr_fix, t3_fix = TRANSPORT_FIXTURES['herdr'], TRANSPORT_FIXTURES['t3']

        # 1. T3 placement on a resolved Herdr route is refused.
        herdr_fix.setup_route(self)
        t3_fix.write_t3_stub(self)
        error = self.register(code=2, **t3_fix.register_fields(self))
        self.assertIn('resolved route requires herdr', error)

        # 2. T3 placement on a non-T3 Antigravity route is refused.
        execution = json.loads(self.execution.read_text())
        execution.update(host='antigravity', executor='bash', executor_context='antigravity', executor_type='bash')
        self.execution.write_text(json.dumps(execution))
        self.native_env['ANTIGRAVITY_CONVERSATION_ID'] = 'conv-1'
        error = self.register(code=2, **t3_fix.register_fields(self))
        self.assertIn('Antigravity requires a T3 worker', error)

        # 3. Herdr attempt submitted with a T3 thread send argv is refused.
        self.setUp()
        herdr_fix.setup_route(self)
        t3_fix.write_t3_stub(self)
        self.register(**herdr_fix.register_fields(self))
        native = herdr_fix.write_native(self)
        bad_cross = self.root / 'bad-cross-submit.json'
        bad_cross.write_text(json.dumps({
            'argv': ['t3', 'thread', 'send', 'th-OTHER', 'not the packet'],
            'timeout': 10,
            'native': str(native),
        }))
        error = self.cli('submit', '--attempt', 'ticket-1/1', '--input', str(bad_cross), code=2)
        self.assertIn('cannot submit through t3 argv', error)

    def test_submit_validates_packet_and_blocking_wait_flags_uniformly(self):
        # Rule: submit refuses blocking wait flags and mismatched packet text, and accepts the registered packet.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name):
                self.setUp()
                fixture.setup_route(self)
                self.register(**fixture.register_fields(self))
                native = fixture.write_native(self)
                packet = self.packet()

                # Blocking wait flag is refused before submission.
                bad_wait = self.root / 'bad-wait.json'
                bad_wait.write_text(json.dumps({
                    'argv': fixture.bad_wait_submit_argv(self, packet),
                    'timeout': 10,
                    'native': str(native),
                }))
                self.cli('submit', '--attempt', 'ticket-1/1', '--input', str(bad_wait), code=2)

                # Mismatched packet text is refused before submission.
                other_packet = self.root / 'other-packet.txt'
                other_packet.write_text('not the registered packet\n')
                bad_packet = self.root / 'bad-packet.json'
                bad_packet.write_text(json.dumps({
                    'argv': fixture.valid_submit_argv(self, other_packet),
                    'timeout': 10,
                    'native': str(native),
                }))
                self.cli('submit', '--attempt', 'ticket-1/1', '--input', str(bad_packet), code=2)

                # Registered packet succeeds and records submitted.
                good = self.root / 'good-submit.json'
                good.write_text(json.dumps({
                    'argv': fixture.valid_submit_argv(self, packet),
                    'timeout': 10,
                    'native': str(native),
                }))
                receipt = self.cli('submit', '--attempt', 'ticket-1/1', '--input', str(good))
                self.assertEqual(receipt['reason'], 'settled')
                self.assertTrue(self.cli('status', '--attempt', 'ticket-1/1')['attempts'][0]['verified'])

    def test_poll_state_and_is_working_converge_on_the_five_state_vocabulary(self):
        # Rule: every registered transport maps live worker status onto (gone | idle | busy | waiting | silent)
        # and reports is_working=True when busy and False when idle or silent.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name):
                self.setUp()
                transport = worker_transport.get(name)
                saved = self._register_and_ready(fixture)
                with closing(worker_lifecycle.connect(self.state)) as db:
                    full_saved = worker_lifecycle.get(db, 'ticket-1/1')
                for expected in POLL_STATES:
                    with self.subTest(transport=name, state=expected):
                        fixture.set_poll_state(self, expected)
                        with patch.dict(os.environ, self.native_env, clear=True):
                            line, state, raw = transport.poll_state(full_saved)
                            working = transport.is_working(full_saved, timeout=1.0)
                        self.assertIn(state, POLL_STATES)
                        self.assertEqual(state, expected, f'{name} returned {state!r} ({line})')
                        self.assertEqual(working, expected == 'busy')
                        self.assertIsInstance(line, str)
                        self.assertIsInstance(raw, dict)
                        exit_code = transport.wait_exit_code(state, raw)
                        if expected in ('busy', 'silent'):
                            self.assertIsNone(exit_code)
                        elif expected == 'idle':
                            self.assertEqual(exit_code, 0)
                        else:
                            self.assertEqual(exit_code, 1)
                self.assertIn(name, saved)

    def test_herdr_poll_state_treats_undetermined_and_exited_statuses_as_silent(self):
        # Rule: only confirmed idle or done Herdr agents map to idle; unknown, missing, or exited map to silent.
        herdr_fix = TRANSPORT_FIXTURES['herdr']
        transport = worker_transport.get('herdr')
        self._register_and_ready(herdr_fix)
        with closing(worker_lifecycle.connect(self.state)) as db:
            full_saved = worker_lifecycle.get(db, 'ticket-1/1')
        for label, kwargs in (('unknown', {'agent_status': 'unknown'}),
                              ('missing', {'agent_status': None}),
                              ('exited', {'agent_exited': True})):
            with self.subTest(case=label):
                self.herdr_fixture(**kwargs)
                with patch.dict(os.environ, self.native_env, clear=True):
                    _, state, raw = transport.poll_state(full_saved)
                self.assertEqual(state, 'silent')
                self.assertIsNone(transport.wait_exit_code(state, raw))

    def test_record_observation_and_collect_follow_owns_session_record_capability(self):
        # Rule: transports with owns_session_record=True handle observe_record, packet_reply, and collect_check;
        # transports with owns_session_record=False leave observation to the agent runtime.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name):
                self.setUp()
                transport = worker_transport.get(name)
                self._register_and_ready(fixture)
                evidence = fixture.complete_native(self)
                report = self.root / 'ticket-1-1.md'
                report.write_text('## Implemented\n\ndone\n')
                with closing(worker_lifecycle.connect(self.state)) as db:
                    full_saved = worker_lifecycle.get(db, 'ticket-1/1')
                if transport.capabilities.owns_session_record:
                    observed = native_settings.observe(evidence['native'], name, full_saved['native_session'],
                                                       full_saved['worktree'])
                    self.assertEqual(observed['observed']['runtime'], name)
                    self.assertEqual(
                        native_settings.packet_reply(evidence['native'], name, full_saved['native_session'],
                                                     'ticket-1/1', packet=self.packet().read_text()),
                        (True, True),
                    )
                    with patch.dict(os.environ, self.native_env, clear=True):
                        extra = transport.collect_check(full_saved)
                    self.assertTrue(extra)
                else:
                    with self.assertRaises(ValueError):
                        transport.observe_record(Path(evidence['native']), full_saved['native_session'],
                                                 full_saved['worktree'])
                    with self.assertRaises(ValueError):
                        transport.packet_reply(Path(evidence['native']), full_saved['native_session'], 'ticket-1/1')
                    self.assertEqual(transport.collect_check(full_saved), [])
                self.record('result', status='completed', head='head-1', report=str(report),
                            evidence=['checks.log@head-1'], **evidence)
                self.assertEqual(self.cli('status', '--attempt', 'ticket-1/1')['attempts'][0]['result']['status'],
                                 'completed')

    def test_retirement_unowned_release_require_ended_and_reap(self):
        # Rule: unowned workers record release with resource_noun; hand-closed attempts are refused while present;
        # owned workers retire through the transport; reap closes collected owned workers once gone.
        for name, fixture in TRANSPORT_FIXTURES.items():
            with self.subTest(transport=name, mode='unowned'):
                self.setUp()
                transport = worker_transport.get(name)
                self._register_and_ready(fixture, owned=False)
                report = self.root / 'ticket-1-1.md'
                report.write_text('## Implemented\n\ndone\n')
                self.record('result', status='completed', head='head-1', report=str(report),
                            evidence=['checks.log@head-1'], **fixture.complete_native(self))
                self.acknowledge()
                retired = self.cli('retire', '--attempt', 'ticket-1/1', '--input', str(fixture.retire_request(self)))
                self.assertTrue(retired['closed'])
                self.assertIn(f'its {transport.resource_noun} is left open', retired['evidence'][0])

            with self.subTest(transport=name, mode='require-ended-and-retire'):
                self.setUp()
                self._register_and_ready(fixture, owned=True)
                report = self.root / 'ticket-1-1.md'
                report.write_text('## Implemented\n\ndone\n')
                self.record('result', status='completed', head='head-1', report=str(report),
                            evidence=['checks.log@head-1'], **fixture.complete_native(self))
                self.acknowledge()
                # Hand-recorded closed is refused while worker is still idle/listed.
                self.record('closed', code=2, evidence=['manual close'],
                            acceptance={'decision': 'deferred', 'reason': 'later'})
                retired = self.cli('retire', '--attempt', 'ticket-1/1', '--input', str(fixture.retire_request(self)))
                self.assertTrue(retired['closed'])

            with self.subTest(transport=name, mode='reap'):
                self.setUp()
                self._register_and_ready(fixture, owned=True)
                report = self.root / 'ticket-1-1.md'
                report.write_text('## Implemented\n\ndone\n')
                self.record('result', status='completed', head='head-1', report=str(report),
                            evidence=['checks.log@head-1'], **fixture.complete_native(self))
                self.acknowledge()
                fixture.set_poll_state(self, 'idle')
                self.assertEqual(self.cli('reap')['closed'], [])
                fixture.set_poll_state(self, 'gone')
                self.assertEqual([row['attempt'] for row in self.cli('reap')['closed']], ['ticket-1/1'])


class _SyntheticRemoteTransport:
    """In-memory transport modeling a future CLI-driven local+remote transport (e.g. Orca).

    Exercises executor_config, agent_models, native_settings, native_wait, and worker_lifecycle
    (including collect_check, retire, and reap) through the WorkerTransport registry; schema
    entries in schemas/executors.schema.json are deferred to each real transport and stubbed here.
    """

    name = 'synth'
    guide_path = 'hosts/t3.md'
    resource_noun = 'session'
    extra_setting_keys = ('provider',)
    supports_native_wait = True
    capabilities = TransportCapabilities(
        controls_argv=False,
        controls_worktree_path=False,
        owns_session_record=True,
        supports_effort_readback=True,
        supports_remote_env=True,
        ambient_session=False,
        stamps_packet_attempt=False,
    )

    def __init__(self):
        self.state = 'idle'
        self.status = 'completed'
        self.stopped = []
        self.validated_configs = 0
        self.notify_checked = 0
        self.watch_env_calls = 0
        self.option_hint_calls = 0
        self.observed_calls = []

    def detect_session(self, env=None):
        return bool((os.environ if env is None else env).get('SYNTH_SESSION'))

    def session_start_hint(self, host, root):
        return None

    def matches_route(self, route):
        return self.name in (route.get('executor_context'), route.get('executor_type'))

    def matches_submit_argv(self, argv):
        return isinstance(argv, list) and len(argv) >= 3 and argv[0] == 'synth' and argv[1] == 'send'

    def validate_config(self, data, location):
        self.validated_configs += 1
        for name, definition in data.get('models', {}).items():
            for binding in definition.get('bindings', []):
                if binding.get('transport') == self.name and binding.get('id') == 'forbidden':
                    raise ValueError(f'{location}: models.{name}: forbidden synth binding')

    def expand_binding(self, binding, definition, models_policy, sources, *, target_provider=None):
        provider = binding['provider']
        if target_provider is not None and provider != target_provider:
            return None
        executor = {'type': self.name,
                    **({'environment': binding['environment']} if binding.get('environment') else {})}
        return ({'executor': executor, 'description': definition['description'], 'models': models_policy},
                {'executor_context': self.name, 'target_runtime': provider,
                 'synth_provider': provider, **sources})

    def expand_entry(self, entry, runtime, definition, models_policy, sources, *, host, env, target_provider=None):
        provider = entry.get('provider') or runtime
        if target_provider is not None and provider != target_provider:
            return None
        executor = {'type': self.name,
                    **({'environment': entry['environment']} if entry.get('environment') else {})}
        return ({'executor': executor, 'description': definition['description'], 'models': models_policy},
                {'executor_context': self.name, 'target_runtime': runtime,
                 'synth_provider': provider, **sources})

    def preflight(self, repo, executor, metadata, settings, *, writes, offline=False):
        if offline:
            raise ValueError('synth availability is unchecked in offline routing')
        if executor.get('environment') == 'bad-env':
            raise TransportUnavailable('synth preflight failed: bad-env unreachable')
        updated = {**settings, 'provider': metadata['synth_provider']} if metadata.get('synth_provider') else settings
        extra = {'environment': executor['environment']} if executor.get('environment') else {}
        return {'settings': updated, 'extra': extra}

    def verify_placement(self, data, execution=None):
        sid = (data.get(self.name) or {}).get('session')
        if not sid:
            raise ValueError('synth worker requires synth.session')
        return {'session': sid, 'environment': (execution or {}).get('environment')}

    def prepare_submit(self, saved, request):
        argv = request.get('argv')
        if not self.matches_submit_argv(argv) or argv[2] != saved[self.name]['session']:
            raise ValueError('synth submit must target the registered synth session')
        return dict(request, argv=[sys.executable, '-c', 'print("sent")'])

    def watch_env(self, saved, env=None):
        self.watch_env_calls += 1
        base = os.environ if env is None else env
        return dict(base, ZLOOP_SYNTH_ENV=saved[self.name].get('environment') or '')

    def notify_hint(self, saved, notify, env=None):
        self.notify_checked += 1

    def poll_state(self, saved, budget=None):
        sid = saved[self.name]['session']
        return f'synth show {sid}: {self.status}', self.state, {'session': sid, 'status': self.status}

    def wait_target(self, target, env=None):
        return {self.name: {'session': target}}

    def wait_exit_code(self, state, raw):
        if state in ('busy', 'silent'):
            return None
        return int(state != 'idle' or raw.get('status') != 'completed')

    def option_hint(self, execution):
        self.option_hint_calls += 1
        return execution.get('synth_option')

    def observe_record(self, path, session, worktree, *, option_hint=None):
        self.observed_calls.append((worktree, option_hint))
        doc = json.loads(path.read_bytes())
        if doc.get('session') != session:
            raise ValueError('synth record session mismatch')
        return {'observed': {'runtime': self.name, 'model': doc['model'], 'provider': doc['provider'],
                             **({'effort': doc['effort']} if doc.get('effort') else {})},
                'cwd': None, 'source': str(path)}

    def packet_reply(self, path, session, attempt, *, packet=''):
        doc = json.loads(path.read_bytes())
        msgs = doc.get('messages') or []
        has_pkt = any(m.get('role') == 'user' and m.get('text', '').strip() == packet.strip() for m in msgs)
        has_reply = any(m.get('role') == 'assistant' and m.get('text', '').strip() for m in msgs)
        return has_pkt, has_pkt and has_reply

    def collect_check(self, saved):
        if self.state != 'idle':
            raise ValueError('synth worker has not settled')
        return [f'synth show {saved[self.name]["session"]}: settled']

    def is_working(self, saved, timeout=0.5):
        return self.state == 'busy'

    def require_ended(self, saved, retire_cmd):
        if self.state != 'gone':
            raise ValueError(f'synth session still active; retire with {retire_cmd}')

    def reap_check(self, saved, deadline, silent):
        line, state, _ = self.poll_state(saved)
        return line, state == 'gone', 'its synth session is gone'

    def retire(self, saved, state_file, request, *, require_closable, recheck_closable, script_path):
        require_closable()
        recheck_closable()
        sid = saved[self.name]['session']
        self.stopped.append(sid)
        self.state = 'gone'
        ev = [f'synth stop {sid}: stopped']
        return ev, ev


class SyntheticTransportExtensibility(WorkerLifecycleCase):
    """A new CLI-driven remote transport integrates end-to-end through the registry (with schema validation stubbed)."""

    def setUp(self):
        super().setUp()
        self.synth = _SyntheticRemoteTransport()
        worker_transport.register(self.synth)
        self.addCleanup(worker_transport.unregister, self.synth.name)

    def test_new_transport_works_across_config_routing_lifecycle_native_settings_and_wait(self):
        # 1. Config validation hooks into executor_config via the registry (schema entry for a new transport is stubbed here).
        executor_config.validate_execution_config({}, 'test')
        self.assertGreaterEqual(self.synth.validated_configs, 1)
        with patch.object(executor_config, 'validate_schema', return_value=None):
            with self.assertRaisesRegex(ValueError, 'forbidden synth binding'):
                executor_config.validate_execution_config({
                    'models': {'bad': {'description': 'x',
                                       'bindings': [{'transport': 'synth', 'provider': 'claude', 'id': 'forbidden'}]}},
                }, 'test')

        # 2. agent_models expands both transport entries and direct bindings and runs preflight generically.
        catalog = {
            'entry-model': ({'description': 'Via entry', 'bindings': [{'runtime': 'claude', 'id': 'sonnet'}]}, 'u'),
            'direct-model': ({'description': 'Via binding', 'bindings': [
                {'transport': 'synth', 'provider': 'claude', 'id': 'sonnet', 'environment': 'remote-1'}]}, 'u'),
        }
        transports = {'claude': ([{'type': 'synth', 'environment': 'remote-1'}], 'u')}
        entry_inst, entry_meta = agent_models.expand_model('entry-model', catalog, transports, 'claude')
        self.assertEqual((entry_inst['executor'], entry_meta['executor_context']),
                         ({'type': 'synth', 'environment': 'remote-1'}, 'synth'))
        direct_inst, direct_meta = agent_models.expand_model('direct-model', catalog, {}, 'claude')
        self.assertEqual((direct_inst['executor'], direct_meta['executor_context']),
                         ({'type': 'synth', 'environment': 'remote-1'}, 'synth'))

        user_cfg = self.root / 'synth-executors.json'
        user_cfg.write_text(json.dumps({
            'models': {'direct-model': {'description': 'Via binding', 'bindings': [
                {'transport': 'synth', 'provider': 'claude', 'id': 'sonnet', 'environment': 'remote-1'}]}},
            'agents': {'builder': {'model': 'direct-model'}},
        }))
        machine = tempfile.TemporaryDirectory(prefix='zloop synth route ')
        self.addCleanup(machine.cleanup)
        with patch.object(executor_config, 'validate_schema', return_value=None), \
                patch.dict(os.environ, support.isolated_env(machine.name, ZLOOP_PROFILE='', HERDR_ENV='')):
            resolved = agent_models.resolve_execution(self.root, user_cfg, 'claude', 'builder', {}, job='ticket')
            self.assertEqual((resolved['executor_type'], resolved['environment']), ('synth', 'remote-1'))
            self.assertNotIn('launch', resolved)
            user_cfg.write_text(json.dumps({
                'models': {'direct-model': {'description': 'Via binding', 'bindings': [
                    {'transport': 'synth', 'provider': 'claude', 'id': 'sonnet', 'environment': 'bad-env'}]}},
                'agents': {'builder': {'model': 'direct-model'}},
            }))
            with self.assertRaises(agent_models.NoRoute):
                agent_models.resolve_execution(self.root, user_cfg, 'claude', 'builder', {}, job='ticket')

        # 3. Native wait helper polls any registered transport with supports_native_wait=True.
        self.synth.state, self.synth.status = 'busy', 'running'
        self.assertEqual(native_wait.transport_turn(self.synth, 's-1')[0], None)
        self.synth.state, self.synth.status = 'idle', 'completed'
        self.assertEqual(native_wait.transport_turn(self.synth, 's-1')[0], 0)

        # 4. Full lifecycle (register -> startup -> submit -> collect -> retire & reap) runs through the registry.
        self.execution.write_text(json.dumps(resolved))
        packet = self.packet('ticket-1/1')
        native_file = self.root / 'synth-record.json'
        native_file.write_text(json.dumps({
            'session': 's-1', 'model': 'sonnet', 'provider': 'claude',
            'messages': [{'role': 'user', 'text': packet.read_text()},
                         {'role': 'assistant', 'text': 'finished'}],
        }))
        report = self.root / 'ticket-1-1.md'
        report.write_text('## Implemented\n\ndone\n')

        with closing(worker_lifecycle.connect(self.state)) as db, db:
            worker_lifecycle.record(db, dict(kind='register', attempt='ticket-1/1', **self.registration(
                worker='s-1', runtime='synth', session='s-1',
                synth={'session': 's-1'}, packet=str(packet),
            )))
            status_row = worker_lifecycle.status(db, 'ticket-1/1')['attempts'][0]
            self.assertEqual(status_row['synth'], {'session': 's-1', 'environment': 'remote-1'})

            # Submit verifies startup via native_settings -> transport.observe_record and runs watch.
            receipt, code = worker_lifecycle.submit(db, self.state, 'ticket-1/1', {
                'argv': ['synth', 'send', 's-1'],
                'timeout': 10,
                'native': str(native_file),
            })
            self.assertEqual((code, receipt['reason']), (0, 'settled'))

            # Reconcile wait receipt, collect result (runs collect_check + observe_record + packet_reply).
            with db:
                db.execute("UPDATE events SET acknowledged = 1 WHERE attempt = 'ticket-1/1'")
            worker_lifecycle.record(db, {'kind': 'reconciled', 'attempt': 'ticket-1/1', 'evidence': ['settled']})
            worker_lifecycle.record(db, {
                'kind': 'result', 'attempt': 'ticket-1/1', 'status': 'completed',
                'head': 'head-1', 'report': str(report), 'native': str(native_file),
                'evidence': ['checks.log'],
            })
            with db:
                db.execute("UPDATE events SET acknowledged = 1 WHERE attempt = 'ticket-1/1'")
            collected = worker_lifecycle.status(db, 'ticket-1/1')['attempts'][0]['result']
            self.assertIn('synth show s-1: settled', collected['evidence'])

            # Hand-closed is refused while still idle.
            with self.assertRaisesRegex(ValueError, 'synth session still active'):
                worker_lifecycle.require_ended(db, 'ticket-1/1', {'decision': 'deferred', 'reason': 'later'})

            # Retire stops the worker through the transport.
            retired = worker_lifecycle.retire(db, self.state, 'ticket-1/1', {
                'acceptance': {'decision': 'deferred', 'reason': 'review pending'},
            })
            self.assertTrue(retired['closed'])
            self.assertEqual(self.synth.stopped, ['s-1'])

            # Reap leaves an idle synthetic attempt open and closes it once gone.
            self.synth.state = 'idle'
            packet2 = self.packet('ticket-2/1')
            native2 = self.root / 'synth-record-2.json'
            native2.write_text(json.dumps({
                'session': 's-2', 'model': 'sonnet', 'provider': 'claude',
                'messages': [{'role': 'user', 'text': packet2.read_text()},
                             {'role': 'assistant', 'text': 'finished'}],
            }))
            worker_lifecycle.record(db, dict(kind='register', attempt='ticket-2/1', **self.registration(
                attempt='ticket-2/1', assignment='ticket-2', worker='s-2', runtime='synth', session='s-2',
                synth={'session': 's-2'}, packet=str(packet2),
            )))
            worker_lifecycle.record(db, {'kind': 'startup', 'attempt': 'ticket-2/1', 'native': str(native2)})
            worker_lifecycle.record(db, {'kind': 'submitted', 'attempt': 'ticket-2/1', 'evidence': ['sent']})
            worker_lifecycle.record(db, {
                'kind': 'result', 'attempt': 'ticket-2/1', 'status': 'completed',
                'head': 'head-1', 'report': str(report), 'native': str(native2),
                'evidence': ['checks.log'],
            })
            with db:
                db.execute("UPDATE events SET acknowledged = 1 WHERE attempt = 'ticket-2/1'")
            self.assertEqual(worker_lifecycle.reap(db, self.state)['closed'], [])
            self.synth.state = 'gone'
            self.assertEqual([row['attempt'] for row in worker_lifecycle.reap(db, self.state)['closed']],
                             ['ticket-2/1'])

    def test_capability_flags_gate_lifecycle_hooks(self):
        # Lifecycle calls notify_hint/watch_env only when supports_remote_env is True, option_hint only when
        # supports_effort_readback is True, and passes worktree only when controls_worktree_path is True.
        execution = {
            'agent': 'builder', 'job': 'ticket', 'mode': 'override',
            'executor_type': 'synth', 'executor_context': 'synth', 'environment': 'remote-1',
            'synth_option': 'thinkingEffort',
            'settings': {'model': 'sonnet', 'provider': 'claude'},
        }
        self.execution.write_text(json.dumps(execution))
        packet = self.packet('ticket-cap/1')
        native_file = self.root / 'synth-cap.json'
        native_file.write_text(json.dumps({
            'session': 's-cap', 'model': 'sonnet', 'provider': 'claude',
            'messages': [{'role': 'user', 'text': packet.read_text()}, {'role': 'assistant', 'text': 'done'}],
        }))

        # With all three capability flags disabled, none of the gated hooks run and worktree is omitted.
        self.synth.capabilities = TransportCapabilities(
            controls_worktree_path=False, owns_session_record=True,
            supports_effort_readback=False, supports_remote_env=False,
        )
        with closing(worker_lifecycle.connect(self.state)) as db, db:
            worker_lifecycle.record(db, dict(kind='register', attempt='ticket-cap/1', **self.registration(
                attempt='ticket-cap/1', assignment='ticket-cap', worker='s-cap', runtime='synth', session='s-cap',
                synth={'session': 's-cap'}, packet=str(packet),
            )))
            saved = worker_lifecycle.get(db, 'ticket-cap/1')
            worker_lifecycle.linked_wake(saved, {'argv': ['echo', '{receipt}'], 'timeout': 5})
            self.assertEqual(self.synth.notify_checked, 0)
            receipt, code = worker_lifecycle.submit(db, self.state, 'ticket-cap/1', {
                'argv': ['synth', 'send', 's-cap'], 'timeout': 10, 'native': str(native_file),
            })
            self.assertEqual((code, receipt['reason']), (0, 'settled'))
            self.assertEqual((self.synth.watch_env_calls, self.synth.option_hint_calls), (0, 0))
            self.assertEqual(self.synth.observed_calls, [(None, None)])

        # With all three capability flags enabled, linked_wake, watch_env, option_hint, and worktree all run.
        self.synth.capabilities = TransportCapabilities(
            controls_worktree_path=True, owns_session_record=True,
            supports_effort_readback=True, supports_remote_env=True,
        )
        self.synth.observed_calls.clear()
        packet2 = self.packet('ticket-cap/2')
        native_file2 = self.root / 'synth-cap-2.json'
        native_file2.write_text(json.dumps({
            'session': 's-cap-2', 'model': 'sonnet', 'provider': 'claude',
            'messages': [{'role': 'user', 'text': packet2.read_text()}, {'role': 'assistant', 'text': 'done'}],
        }))
        with closing(worker_lifecycle.connect(self.state)) as db, db:
            worker_lifecycle.record(db, dict(kind='register', attempt='ticket-cap/2', **self.registration(
                attempt='ticket-cap/2', assignment='ticket-cap', worker='s-cap-2', runtime='synth', session='s-cap-2',
                synth={'session': 's-cap-2'}, packet=str(packet2),
            )))
            saved = worker_lifecycle.get(db, 'ticket-cap/2')
            worker_lifecycle.linked_wake(saved, {'argv': ['echo', '{receipt}'], 'timeout': 5})
            self.assertEqual(self.synth.notify_checked, 1)
            receipt, code = worker_lifecycle.submit(db, self.state, 'ticket-cap/2', {
                'argv': ['synth', 'send', 's-cap-2'], 'timeout': 10, 'native': str(native_file2),
            })
            self.assertEqual((code, receipt['reason']), (0, 'settled'))
            self.assertEqual((self.synth.watch_env_calls, self.synth.option_hint_calls), (1, 1))
            self.assertEqual(self.synth.observed_calls, [(saved['worktree'], 'thinkingEffort')])


if __name__ == '__main__':
    unittest.main()
