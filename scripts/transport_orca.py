"""Orca orchestration worker transport implementation (ADR 0023)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Mapping
import uuid

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from worker_transport import (LOOKUP_SECONDS, TransportCapabilities, TransportRefused,  # noqa: E402
                              TransportUnavailable, has_attempt, require, text)

DEFAULT_ORCA_AGENTS = dict(claude='claude', codex='codex', pi='pi')
OPENCODE_ORCA_REFUSAL = ('OpenCode workers never run on Orca: they need the OS sandbox only the Herdr route '
                         'provides (ADRs 0021 and 0022); see hosts/opencode/workers.md (top-level workers)')


def opencode_agent(agent: str | None) -> bool:
    """Whether an Orca agent id names OpenCode: `opencode`, `opencode2`, or an `opencode_` variant."""
    return agent in ('opencode', 'opencode2') or (bool(agent) and agent.startswith('opencode_'))
ORCA_UNSETTLED = ('starting', 'ready', 'stopping', 'start_unknown')
ORCA_ACTIVE_ACTIVITY = ('working', 'starting', 'running')
ORCA_GONE_STATES = ('stopped', 'abandoned')
ORCA_SETTLED_STATES = ('succeeded', 'failed')
ORCA_RELEASED_STATES = ('released', 'already_released')
ORCA_ATTENTION_WAIT = ('input', 'approval')
ORCA_CLI_NAMES = ('orca', 'orca-ide', 'orca-dev')
MACOS_PLATFORM = 'darwin'
MACOS_ORCA_BIN = '/Applications/Orca.app/Contents/Resources/bin/orca'
PREFLIGHT_LOOKUP_SECONDS = 20
MAX_FOLLOW_UP_HOPS = 8
MAX_LINEAGE_DEPTH = 128
MAX_READ_PAGES = 40
READ_PAGE_LIMIT = 50


def _is_remote_environment(environment: str | None) -> bool:
    return bool(text(environment) and str(environment).strip() != 'local')


def orca_bin(env: Mapping[str, str] | None = None) -> str | None:
    """Resolve the Orca CLI executable: ORCA_CLI_COMMAND, PATH (`orca`, `orca-ide`), or macOS Orca.app."""
    environ = os.environ if env is None else env
    explicit = environ.get('ORCA_CLI_COMMAND')
    if text(explicit):
        return explicit.strip()
    search_path = environ.get('PATH')
    for candidate in ('orca', 'orca-ide'):
        found = shutil.which(candidate, path=search_path)
        if found:
            return found
    # An explicit empty ORCA_CLI_COMMAND disables the macOS bundle fallback (used by isolated tests).
    if explicit is None and sys.platform == MACOS_PLATFORM and os.access(MACOS_ORCA_BIN, os.X_OK):
        return MACOS_ORCA_BIN
    return None


def _is_orca_argv0(argv0: str) -> bool:
    name = Path(argv0).name
    if name in ORCA_CLI_NAMES:
        return True
    explicit = os.environ.get('ORCA_CLI_COMMAND')
    return bool(text(explicit) and name == Path(explicit.strip()).name)


def _has_flag(args: tuple[str, ...] | list[str], name: str) -> bool:
    return any(arg == name or arg.startswith(name + '=') for arg in args)


def _flag_value(args: list[str], name: str) -> str | None:
    for index, arg in enumerate(args):
        if arg == name and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith(name + '='):
            return arg.split('=', 1)[1]
    return None


def _replace_flag_value(args: list[str], name: str, value: str) -> list[str]:
    updated = list(args)
    for index, arg in enumerate(updated):
        if arg == name and index + 1 < len(updated):
            updated[index + 1] = value
            return updated
        if arg.startswith(name + '='):
            updated[index] = f'{name}={value}'
            return updated
    return updated


def _unwrap(response: Any) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """Return `(ok, result_dict, error_dict)` from an Orca CLI JSON envelope or unwrapped object."""
    if not isinstance(response, dict):
        return False, {}, {}
    if 'ok' in response:
        ok = bool(response.get('ok'))
        result = response.get('result') if isinstance(response.get('result'), dict) else {}
        error = response.get('error') if isinstance(response.get('error'), dict) else {}
        return ok, result, error
    return True, response, {}


def orca(*args: str, environment: str | None = None, timeout: float = LOOKUP_SECONDS) -> tuple[int, Any]:
    """Run an Orca CLI command and return `(exit_code, parsed_json)`; ValueError when missing, slow, or non-JSON."""
    binary = orca_bin()
    if not binary:
        raise ValueError('orca CLI is not installed or not on PATH (set ORCA_CLI_COMMAND or install Orca)')
    argv = [binary, *args]
    if text(environment) and not _has_flag(argv, '--environment'):
        argv.extend(['--environment', str(environment)])
    try:
        process = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError(f'orca did not answer {" ".join(args)} within {timeout} s') from None
    except FileNotFoundError:
        raise ValueError(f'orca executable not found: {binary}') from None
    document = process.stdout.strip() or process.stderr.strip()
    try:
        parsed = json.loads(document)
    except ValueError:
        raise ValueError(f'orca {" ".join(args)} answered no JSON: {document[:200]}') from None
    return process.returncode, parsed


def orca_environment(data: Mapping[str, Any]) -> str | None:
    """The saved Orca environment an attempt targets, or None for the local Orca runtime."""
    route = data.get('execution_snapshot') if isinstance(data.get('execution_snapshot'), dict) else None
    execution = data.get('execution') if isinstance(data.get('execution'), dict) else None
    placed = data.get('orca') if isinstance(data.get('orca'), dict) else None
    for source in (data.get('environment'), (placed or {}).get('environment'), (route or {}).get('environment'),
                   (execution or {}).get('environment'),
                   ((route or {}).get('executor_config') or {}).get('environment')):
        if text(source):
            return str(source)
    return None


def verify(environment: str | None = None, agent: str | None = None,
           timeout: float = PREFLIGHT_LOOKUP_SECONDS) -> dict[str, Any]:
    """Layered preflight for an Orca route: environment (when remote), runtime reachability/graph, and agent."""
    resolved_env: dict[str, Any] | None = None
    if _is_remote_environment(environment):
        try:
            code, response = orca('environment', 'list', '--json', timeout=timeout)
        except (OSError, ValueError) as error:
            return {'ok': False, 'reason': 'environment', 'detail': str(error)}
        ok, result, err = _unwrap(response)
        entries = result.get('environments') if isinstance(result.get('environments'), list) else None
        if code != 0 or not ok or entries is None:
            return {'ok': False, 'reason': 'environment',
                    'detail': err.get('message') or 'orca environment list did not answer'}
        match = next((e for e in entries if isinstance(e, dict)
                      and environment in (e.get('id'), e.get('name'))), None)
        if match is None:
            return {'ok': False, 'reason': 'environment',
                    'detail': f'saved Orca environment {environment!r} was not found'}
        resolved_env = {'id': match.get('id') or environment, 'name': match.get('name') or environment}
    try:
        code, response = orca('status', '--json', environment=environment, timeout=timeout)
    except (OSError, ValueError) as error:
        return {'ok': False, 'reason': 'runtime', 'detail': str(error)}
    ok, result, err = _unwrap(response)
    runtime = result.get('runtime') if isinstance(result.get('runtime'), dict) else {}
    graph = result.get('graph') if isinstance(result.get('graph'), dict) else {}
    if code != 0 or not ok or runtime.get('reachable') is not True:
        detail = err.get('message') or f'runtime reachable={runtime.get("reachable")!r}, state={runtime.get("state")!r}'
        return {'ok': False, 'reason': 'runtime', 'detail': detail}
    if graph.get('state') != 'ready':
        return {'ok': False, 'reason': 'runtime', 'detail': f'Orca graph state is {graph.get("state")!r}, not ready'}
    if text(agent):
        try:
            code, response = orca('agent', 'installed', '--json', environment=environment, timeout=timeout)
        except (OSError, ValueError) as error:
            return {'ok': False, 'reason': 'agent', 'detail': str(error)}
        ok, result, err = _unwrap(response)
        agents = result.get('agents') if isinstance(result.get('agents'), list) else None
        if code != 0 or not ok or agents is None:
            return {'ok': False, 'reason': 'agent',
                    'detail': err.get('message') or 'orca agent installed did not answer'}
        installed = {entry.get('id') for entry in agents if isinstance(entry, dict) and text(entry.get('id'))}
        if agent not in installed:
            return {'ok': False, 'reason': 'agent',
                    'detail': f'agent {agent!r} is not installed in Orca (installed: {", ".join(sorted(installed))})'}
    return {'ok': True, 'reason': None, **({'environment': resolved_env} if resolved_env else {})}


def _worker_settings(show: Mapping[str, Any]) -> dict[str, str]:
    """Extract observed provider, model, and effort from Orca `worker-show` (never host-typed `requested` values)."""
    worker = show.get('worker') if isinstance(show.get('worker'), dict) else {}
    projection = show.get('projection') if isinstance(show.get('projection'), dict) else {}
    provider_obj = projection.get('provider') if isinstance(projection.get('provider'), dict) else {}
    start_options = worker.get('startOptions') if isinstance(worker.get('startOptions'), dict) else {}
    launch = start_options.get('launch') if isinstance(start_options.get('launch'), dict) else {}
    effective = launch.get('effective') if isinstance(launch.get('effective'), dict) else {}
    runtime_cfg = start_options.get('runtime') if isinstance(start_options.get('runtime'), dict) else {}
    admitted = runtime_cfg if runtime_cfg.get('source') == 'admitted' else {}
    settings = show.get('settings') if isinstance(show.get('settings'), dict) else {}
    s_runtime = settings.get('runtime') if isinstance(settings.get('runtime'), dict) else {}
    s_config = settings.get('configured') if isinstance(settings.get('configured'), dict) else {}

    def first(*values: Any) -> str | None:
        return next((v.strip() for v in values if isinstance(v, str) and v.strip()), None)

    extracted = {
        'provider': first(provider_obj.get('id'), effective.get('agent'), show.get('agent')),
        'model': first(admitted.get('model'), s_runtime.get('model'), effective.get('model'),
                       s_config.get('model'), provider_obj.get('model')),
        'effort': first(admitted.get('effort'), s_runtime.get('effort'), effective.get('effort'),
                        s_config.get('effort')),
    }
    return {k: v for k, v in extracted.items() if v}


def orca_show(data: Mapping[str, Any], dispatch: str, budget: float | None = None) -> tuple[int, Any]:
    """Query `orca orchestration worker-show --dispatch <dispatch> --json --full`."""
    return orca('orchestration', 'worker-show', '--dispatch', dispatch, '--json', '--full',
                environment=orca_environment(data), timeout=budget or LOOKUP_SECONDS)


def orca_latest_show(data: Mapping[str, Any], dispatch: str,
                     budget: float | None = None) -> tuple[int, Any, str, list[str]]:
    """Follow `dispatch.followedBy` / `handedOnTo` to the newest Dispatch in this worker's lineage."""
    deadline = time.monotonic() + budget if budget is not None else None
    current = dispatch
    lineage: list[str] = [current]
    visited = {current}
    for _ in range(MAX_FOLLOW_UP_HOPS):
        remaining = max(0.25, deadline - time.monotonic()) if deadline is not None else LOOKUP_SECONDS
        code, response = orca_show(data, current, budget=remaining)
        ok, result, _ = _unwrap(response)
        if code != 0 or not ok:
            return code, response, current, lineage
        disp = result.get('dispatch') if isinstance(result.get('dispatch'), dict) else {}
        nxt = disp.get('followedBy') or result.get('handedOnTo')
        if not text(nxt) or nxt in visited:
            return code, response, current, lineage
        current = str(nxt)
        visited.add(current)
        lineage.append(current)
    return code, response, current, lineage


def _collect_parent_lineage(data: Mapping[str, Any], root_dispatch: str,
                            active_id: str, latest_show: dict[str, Any]) -> list[dict[str, Any]]:
    """Walk `dispatch.followUpOf` backward from `active_id` to `root_dispatch` so multi-hop records keep every link."""
    # Orca's `followedBy` points straight to the newest dispatch, skipping intermediate hops, while `followUpOf`
    # always names the immediate parent dispatch.
    chain: list[dict[str, Any]] = [latest_show]
    cur_id = active_id
    cur_show = latest_show
    visited = {cur_id}
    for _ in range(MAX_LINEAGE_DEPTH):
        if cur_id == root_dispatch:
            chain.reverse()
            return chain
        _, res, _ = _unwrap(cur_show)
        disp = res.get('dispatch') if isinstance(res.get('dispatch'), dict) else {}
        parent = disp.get('followUpOf') or res.get('followUpOf')
        require(text(parent),
                f'Orca dispatch {cur_id} has no followUpOf link back to registered dispatch {root_dispatch}')
        parent_id = str(parent)
        require(parent_id not in visited,
                f'Orca followUpOf cycle detected at {parent_id} while resolving lineage for {root_dispatch}')
        visited.add(parent_id)
        p_code, p_show = orca_show(data, parent_id)
        p_ok, _, p_err = _unwrap(p_show)
        require(p_code == 0 and p_ok,
                f'Orca worker-show for lineage parent {parent_id} failed: '
                f'{p_err.get("message") or p_err.get("code")}')
        chain.append(p_show)
        cur_id = parent_id
        cur_show = p_show
    raise ValueError(f'Orca followUpOf chain for {active_id} exceeded {MAX_LINEAGE_DEPTH} hops without reaching '
                     f'{root_dispatch}')


def _is_waiting_on_human(result: Mapping[str, Any]) -> str | None:
    """Return a short wait description when Orca reports the worker is parked on a human prompt or approval."""
    observation = result.get('observation') if isinstance(result.get('observation'), dict) else {}
    wait = observation.get('agentWait')
    if isinstance(wait, dict) and wait:
        reason = wait.get('reason') or 'interactive prompt'
        source = wait.get('source')
        return f'{reason} (via {source})' if text(source) else str(reason)
    projection = result.get('projection') if isinstance(result.get('projection'), dict) else {}
    attention = projection.get('attention') if isinstance(projection.get('attention'), dict) else {}
    cats = [c for c in (attention.get('categories') or ()) if c in ORCA_ATTENTION_WAIT]
    if attention.get('requiresAction') and cats:
        return f'attention: {", ".join(cats)}'
    return None


def orca_state(saved: Mapping[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
    """Map Orca `worker-show` (following `followedBy` lineage) onto zloop's 5-state vocabulary."""
    root_dispatch = saved['orca']['dispatch']
    try:
        code, response, active_id, lineage = orca_latest_show(saved, root_dispatch, budget)
    except (OSError, ValueError) as error:
        return f'orca orchestration worker-show --dispatch {root_dispatch}: no answer ({error})', 'silent', {}
    command = f'orca orchestration worker-show --dispatch {active_id}'
    ok, result, err = _unwrap(response)
    if code != 0 or not ok:
        if err.get('code') == 'dispatch_not_found':
            return f'{command}: dispatch_not_found', 'gone', {'active_dispatch': active_id, 'lineage': lineage}
        detail = err.get('code') or err.get('message') or 'not confirmed'
        return f'{command}: {detail}', 'silent', {'active_dispatch': active_id, 'lineage': lineage}
    disp = result.get('dispatch') if isinstance(result.get('dispatch'), dict) else {}
    worker = result.get('worker') if isinstance(result.get('worker'), dict) else {}
    resource = result.get('terminalResource') if isinstance(result.get('terminalResource'), dict) else {}
    if disp.get('id') != active_id:
        return f'{command}: mismatched dispatch {disp.get("id")!r}', 'silent', {}
    w_state = worker.get('state')
    release_state = resource.get('releaseState')
    raw = {
        'active_dispatch': active_id,
        'lineage': lineage,
        'state': w_state,
        'release_state': release_state,
        'result': result,
    }
    if release_state == 'released' or w_state in ORCA_GONE_STATES:
        detail = 'released' if release_state == 'released' else str(w_state)
        return f'{command}: {w_state} ({detail})', 'gone', raw
    waiting = _is_waiting_on_human(result)
    if waiting:
        return f'{command}: {w_state}, waiting ({waiting})', 'waiting', raw
    projection = result.get('projection') if isinstance(result.get('projection'), dict) else {}
    stage_obj = projection.get('stage') if isinstance(projection.get('stage'), dict) else {}
    activity = stage_obj.get('activity')
    # worker_done flips worker.state to succeeded before the agent finishes emitting its final reply turn;
    # keep reporting busy while projection.stage.activity still shows the agent working.
    if w_state in ORCA_UNSETTLED or (w_state == 'succeeded' and activity in ORCA_ACTIVE_ACTIVITY):
        detail = f'{w_state} ({activity})' if w_state == 'succeeded' else str(w_state)
        return f'{command}: {detail}', 'busy', raw
    if w_state in ORCA_SETTLED_STATES:
        return f'{command}: {w_state}', 'idle', raw
    return f'{command}: {w_state or "unknown"}', 'silent', raw


def orca_send(argv: Any) -> tuple[str, str | None, str | None, list[str]] | None:
    """Parse an `orca orchestration send` argv into `(dispatch_id, body, body_file, flags)` or None."""
    if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
        return None
    if not _is_orca_argv0(argv[0]):
        return None
    index = next((i for i in range(1, len(argv) - 1) if argv[i:i + 2] == ['orchestration', 'send']), None)
    if index is None:
        return None
    flags = argv[index + 2:]
    delivery = _flag_value(flags, '--delivery')
    require(delivery != 'immediate',
            'An Orca submit to a settled --keep-open worker starts a follow-up turn: omit `--delivery immediate` '
            '(default queue) so Orca delivers the packet cleanly')
    to_addr = _flag_value(flags, '--to')
    require(text(to_addr) and str(to_addr).startswith('dispatch:'),
            'An Orca submit targets the registered worker via `--to dispatch:<dispatch_id>`')
    dispatch_id = str(to_addr).split(':', 1)[1]
    require(text(dispatch_id), 'An Orca submit requires a non-empty dispatch ID after `dispatch:`')
    body = _flag_value(flags, '--body')
    body_file = _flag_value(flags, '--body-file')
    return dispatch_id, body, body_file, flags


def _workspace_path(workspace: str | None) -> str | None:
    """Extract the filesystem path from an Orca `<repo-id>::<path>` worktreeId, or None."""
    if not text(workspace) or '::' not in str(workspace):
        return None
    path = str(workspace).split('::', 1)[1]
    return path if Path(path).is_absolute() else None


def orca_placement(data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
    """Verify Orca worker placement at registration and return the dict stored under `saved['orca']`."""
    placed_in = data.get('orca') if isinstance(data.get('orca'), dict) else {}
    dispatch = placed_in.get('dispatch')
    require(text(dispatch), 'An Orca worker registers with orca.dispatch, the dispatch ID returned by worker-start')
    require(data.get('runtime') == 'orca',
            f'An Orca worker registers as runtime "orca", not {data.get("runtime")}: its identity is dispatch '
            f'{dispatch}, which is also its native_session')
    require(data.get('native_session') == dispatch,
            f'Orca native_session must name its registered dispatch {dispatch}')
    environment = orca_environment(dict(data, execution_snapshot=execution or {}))
    lookup = dict(data, environment=environment)
    code, response = orca_show(lookup, dispatch)
    ok, result, err = _unwrap(response)
    if code != 0 or not ok:
        reason = err.get('code') or err.get('message') or 'Orca runtime did not confirm dispatch'
        raise ValueError(f'Orca cannot confirm dispatch {dispatch}: {reason}')
    disp = result.get('dispatch') if isinstance(result.get('dispatch'), dict) else {}
    require(disp.get('id') == dispatch,
            f'Orca worker-show named {disp.get("id")!r}, not registered dispatch {dispatch!r}')
    # Follow-up dispatches share the root dispatch's conversation: registering one as a new identity would
    # bypass same-conversation and independent_of guards.
    require(not text(disp.get('followUpOf')),
            f'Orca dispatch {dispatch} is a follow-up of {disp.get("followUpOf")}: register the worker under its '
            'root dispatch ID (or start a fresh worker for an independent assignment)')
    # Check the latest dispatch in the conversation so reuse of the root dispatch sees current status.
    code, latest_resp, latest_id, _ = orca_latest_show(lookup, dispatch)
    latest_ok, latest_res, latest_err = _unwrap(latest_resp)
    if code != 0 or not latest_ok:
        reason = latest_err.get('code') or latest_err.get('message') or 'Orca runtime did not confirm latest dispatch'
        raise ValueError(f'Orca cannot confirm active dispatch {latest_id}: {reason}')
    latest_disp = latest_res.get('dispatch') if isinstance(latest_res.get('dispatch'), dict) else {}
    worker = latest_res.get('worker') if isinstance(latest_res.get('worker'), dict) else {}
    resource = latest_res.get('terminalResource') if isinstance(latest_res.get('terminalResource'), dict) else {}
    projection = latest_res.get('projection') if isinstance(latest_res.get('projection'), dict) else {}
    require(resource.get('releaseState') != 'released' and worker.get('state') not in ORCA_GONE_STATES,
            f'Orca dispatch {latest_id} is already released or stopped: start a fresh worker with --keep-open')
    require(worker.get('state') == 'succeeded',
            f'Orca dispatch {latest_id} is {worker.get("state")!r}: register it once the turn settles '
            'with worker_done --outcome succeeded')
    stage_obj = projection.get('stage') if isinstance(projection.get('stage'), dict) else {}
    require(stage_obj.get('activity') not in ORCA_ACTIVE_ACTIVITY,
            f'Orca dispatch {latest_id} is still {stage_obj.get("activity")!r}: register it once the turn goes idle')
    settings = _worker_settings(latest_res)
    workspace = ((projection.get('workspace') or {}).get('id') if isinstance(projection.get('workspace'), dict)
                 else None) or worker.get('worktreeId')
    if not _is_remote_environment(environment) and text(data.get('worktree')):
        ws_path = _workspace_path(workspace)
        require(ws_path is not None,
                f'Orca worker-show for {latest_id} did not report a local worktree path (got {workspace!r}); '
                f'start the worker with `--worktree path:{data["worktree"]}`')
        require(os.path.realpath(ws_path) == os.path.realpath(str(data['worktree'])),
                f'Orca worker workspace {ws_path} does not match assigned worktree {data["worktree"]}; '
                f'start the worker with `--worktree path:{data["worktree"]}`')
    terminal = worker.get('agentTerminalHandle') or resource.get('terminalHandle')
    placed = {
        'dispatch': dispatch,
        'run_id': latest_disp.get('runId') or projection.get('runId'),
        'terminal': terminal,
        'workspace': workspace,
        'agent': settings.get('provider'),
        'model': settings.get('model'),
        'effort': settings.get('effort'),
        'environment': environment,
    }
    return {k: v for k, v in placed.items() if text(v)}


def _extract_show_block(document: Mapping[str, Any]) -> dict[str, Any]:
    raw_show = document.get('show') if 'show' in document else document
    ok, result, _ = _unwrap(raw_show)
    if not ok:
        raise ValueError('Orca record show payload reported an error')
    return result


def _verify_record_lineage(document: Mapping[str, Any], show: Mapping[str, Any], session: str) -> str:
    """Confirm `show` belongs to `session` directly, as direct `followUpOf`, or via verified `lineage` chain."""
    disp = show.get('dispatch') if isinstance(show.get('dispatch'), dict) else {}
    dispatch_id = disp.get('id') or show.get('dispatchId')
    if not text(dispatch_id):
        raise ValueError('Orca record is missing dispatch.id')
    if dispatch_id == session:
        return str(dispatch_id)
    follow_up_of = disp.get('followUpOf') or show.get('followUpOf')
    if follow_up_of == session:
        return str(dispatch_id)
    raw_lineage = document.get('lineage')
    if isinstance(raw_lineage, list) and raw_lineage:
        prev_id: str | None = None
        for entry in raw_lineage:
            e_ok, e_res, _ = _unwrap(entry)
            if not e_ok:
                raise ValueError('Orca record lineage contains an invalid worker-show entry')
            e_disp = e_res.get('dispatch') if isinstance(e_res.get('dispatch'), dict) else {}
            e_id = e_disp.get('id') or e_res.get('dispatchId')
            e_parent = e_disp.get('followUpOf') or e_res.get('followUpOf')
            if not text(e_id):
                raise ValueError('Orca record lineage entry is missing dispatch.id')
            if prev_id is None:
                if e_id != session:
                    raise ValueError(f'Orca record lineage starts at {e_id!r}, not registered dispatch {session!r}')
            elif e_parent != prev_id:
                raise ValueError(f'Orca record lineage link {e_id!r} does not follow {prev_id!r}')
            prev_id = str(e_id)
        if prev_id == dispatch_id or follow_up_of == prev_id:
            return str(dispatch_id)
    raise ValueError(f'Orca native record dispatch {dispatch_id!r} does not belong to registered dispatch {session!r}')


def observe_orca_record(path: Path, session: str, worktree: str | None,
                        *, option_hint: str | None = None) -> dict[str, Any]:
    """Parse an Orca combined `worker-show --full` + `worker-read` JSON record."""
    document = json.loads(path.read_bytes())
    if not isinstance(document, dict):
        raise ValueError('Orca native record must be a JSON object')
    show = _extract_show_block(document)
    _verify_record_lineage(document, show, session)
    worker = show.get('worker') if isinstance(show.get('worker'), dict) else {}
    observed: dict[str, Any] = {'runtime': 'orca', 'status': worker.get('state') or show.get('state')}
    observed.update(_worker_settings(show))
    observed = {key: value for key, value in observed.items() if isinstance(value, str) and value.strip()}
    return {'observed': observed, 'cwd': None, 'source': str(path)}


def _message_text(message: Mapping[str, Any]) -> str:
    """Extract concatenated text from a `NativeChatMessage` (`blocks` or plain `text`)."""
    blocks = message.get('blocks')
    if isinstance(blocks, list):
        parts = [b.get('text', '') for b in blocks if isinstance(b, dict) and b.get('type') == 'text'
                 and isinstance(b.get('text'), str)]
        if parts:
            return '\n'.join(parts)
    body = message.get('text')
    return body if isinstance(body, str) else ''


def _read_messages(read_obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    _, result, _ = _unwrap(read_obj)
    transcript = result.get('transcript') if isinstance(result.get('transcript'), dict) else None
    if transcript and isinstance(transcript.get('messages'), list):
        return [m for m in transcript['messages'] if isinstance(m, dict)]
    if isinstance(result.get('messages'), list):
        return [m for m in result['messages'] if isinstance(m, dict)]
    return []


def _brief_matches_user(body: str, preamble: str, task_id: str | None) -> bool:
    """Whether a truncated `worker-read` user message is the delivered prefix of `brief.preamble`."""
    prefix = body
    for suffix in ('\n… (truncated)', '… (truncated)', '\n... (truncated)', '... (truncated)'):
        if prefix.endswith(suffix):
            prefix = prefix[:-len(suffix)]
            break
    prefix = prefix.strip()
    if len(prefix) < 40 or not preamble.lstrip().startswith(prefix):
        return False
    return not text(task_id) or str(task_id) in prefix


def packet_reply_orca(path: Path, session: str, attempt: str, *, packet: str = '') -> tuple[bool, bool]:
    """Verify packet delivery (direct or via truncated `worker-read` + `orchestration brief`) and a subsequent reply."""
    document = json.loads(path.read_bytes())
    if not isinstance(document, dict):
        return False, False
    target_id = session
    show: dict[str, Any] = {}
    show_task_id: str | None = None
    if 'show' in document or 'dispatch' in document:
        show = _extract_show_block(document)
        target_id = _verify_record_lineage(document, show, session)
        disp = show.get('dispatch') if isinstance(show.get('dispatch'), dict) else {}
        show_task_id = disp.get('taskId') if text(disp.get('taskId')) else None
    read_block = document.get('read') if isinstance(document.get('read'), dict) else document
    ok, read_res, _ = _unwrap(read_block)
    if not ok:
        return False, False
    read_dispatch = read_res.get('dispatchId')
    if text(read_dispatch) and read_dispatch != target_id:
        return False, False
    needle = packet.strip()
    # Optional `brief` (`orca orchestration brief --dispatch <id> --json`) supplies the full untruncated dispatch text
    # when `worker-read` truncates long preamble-wrapped user messages; bind its dispatchId and taskId to the record.
    brief_preamble: str | None = None
    brief_task_id: str | None = None
    if isinstance(document.get('brief'), dict):
        b_ok, b_res, _ = _unwrap(document['brief'])
        b_dispatch = b_res.get('dispatchId') if b_ok else None
        b_task = b_res.get('taskId') if b_ok else None
        b_text = b_res.get('preamble') if b_ok else None
        if (b_ok and b_dispatch == target_id
                and (not show_task_id or not text(b_task) or b_task == show_task_id)
                and isinstance(b_text, str) and needle and needle in b_text and has_attempt(b_text, attempt)):
            brief_preamble = b_text
            brief_task_id = str(b_task) if text(b_task) else show_task_id
    sent = False
    reply = False
    for message in _read_messages(read_block):
        role = message.get('role')
        body = _message_text(message)
        if role == 'user' and needle:
            direct = needle in body and has_attempt(body, attempt)
            via_brief = brief_preamble is not None and _brief_matches_user(body, brief_preamble, brief_task_id)
            if direct or via_brief:
                sent, reply = True, False
        elif role == 'assistant' and sent and body.strip():
            reply = True
    # A worker that concluded solely via `worker_done` tool call records its reply in `show.lastReport`.
    if sent and not reply and show:
        worker = show.get('worker') if isinstance(show.get('worker'), dict) else {}
        if worker.get('state') == 'succeeded' and text(show.get('lastReport')):
            reply = True
    return sent, reply


def _merge_messages(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Append `incoming` messages without duplicating entries already present by message `id`."""
    merged = list(existing)
    seen = {m.get('id') for m in merged if isinstance(m, dict) and text(m.get('id'))}
    for msg in incoming:
        if not isinstance(msg, dict):
            continue
        mid = msg.get('id')
        if text(mid) and mid in seen:
            continue
        if text(mid):
            seen.add(mid)
        merged.append(msg)
    return merged


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp')
    tmp.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def _capture_initial_read(dispatch_id: str, environment: str | None) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Capture the initial transcript `worker-read` page for a newly started follow-up dispatch."""
    for _ in range(3):
        try:
            code, resp = orca('orchestration', 'worker-read', '--dispatch', dispatch_id,
                              '--limit', str(READ_PAGE_LIMIT), '--json', environment=environment)
        except (OSError, ValueError):
            return [], None, None
        ok, res, _ = _unwrap(resp)
        if code == 0 and ok and res.get('source') == 'transcript':
            msgs = _read_messages(resp)
            transcript = res.get('transcript') if isinstance(res.get('transcript'), dict) else {}
            cursor = transcript.get('nextCursor') or res.get('cursor')
            if msgs or text(cursor):
                return msgs, str(cursor) if text(cursor) else None, resp
        time.sleep(0.25)
    return [], None, None


def capture_record(root_dispatch: str, record_path: Path, *, environment: str | None = None) -> dict[str, Any]:
    """Capture the full collection record (`show`, `lineage`, cursor-paged `read`, and `brief`) into `record_path`."""
    saved_doc: dict[str, Any] = {}
    if record_path.is_file():
        try:
            loaded = json.loads(record_path.read_bytes())
            if isinstance(loaded, dict):
                saved_doc = loaded
        except ValueError:
            saved_doc = {}
    lookup = {'environment': environment} if text(environment) else {}
    code, latest_show, active_id, _ = orca_latest_show(lookup, root_dispatch)
    ok, _, err = _unwrap(latest_show)
    require(code == 0 and ok, f'Orca worker-show for {active_id} failed: {err.get("message") or err.get("code")}')
    lineage_shows = _collect_parent_lineage(lookup, root_dispatch, active_id, latest_show)
    # Seed messages and cursor from the initial page saved by `submit-send` for this exact dispatch so long turns
    # (>40/50 messages) never lose the packet message off the newest-first window.
    seed = saved_doc.get('capture_seed') if isinstance(saved_doc.get('capture_seed'), dict) else {}
    messages: list[dict[str, Any]] = []
    cursor: str | None = None
    last_read: dict[str, Any] | None = None
    if seed.get('dispatchId') == active_id:
        messages = [m for m in (seed.get('messages') or ()) if isinstance(m, dict)]
        cursor = seed.get('cursor') if text(seed.get('cursor')) else None
        last_read = seed.get('read') if isinstance(seed.get('read'), dict) else None
    for _ in range(MAX_READ_PAGES):
        args = ['orchestration', 'worker-read', '--dispatch', active_id, '--limit', str(READ_PAGE_LIMIT), '--json']
        if text(cursor):
            args.extend(['--cursor', str(cursor)])
        r_code, r_resp = orca(*args, environment=environment)
        r_ok, r_res, r_err = _unwrap(r_resp)
        if r_code != 0 or not r_ok:
            if r_err.get('code') in ('source_changed', 'cursor_dispatch_mismatch') and text(cursor):
                cursor = None
                continue
            require(last_read is not None,
                    f'Orca worker-read for {active_id} failed: {r_err.get("message") or r_err.get("code")}')
            break
        last_read = r_resp
        messages = _merge_messages(messages, _read_messages(r_resp))
        transcript = r_res.get('transcript') if isinstance(r_res.get('transcript'), dict) else {}
        nxt = transcript.get('nextCursor') or r_res.get('cursor')
        if not transcript.get('limited') or not text(nxt) or nxt == cursor:
            cursor = str(nxt) if text(nxt) else cursor
            break
        cursor = str(nxt)
    require(last_read is not None, f'Orca worker-read returned no transcript for {active_id}')
    merged_read = json.loads(json.dumps(last_read))
    _, m_res, _ = _unwrap(merged_read)
    if isinstance(m_res.get('transcript'), dict):
        m_res['transcript']['messages'] = messages
        m_res['transcript']['returnedMessageCount'] = len(messages)
        if text(cursor):
            m_res['transcript']['nextCursor'] = cursor
    else:
        m_res['messages'] = messages
    if text(cursor):
        m_res['cursor'] = cursor
    b_code, b_resp = orca('orchestration', 'brief', '--dispatch', active_id, '--json', environment=environment)
    b_ok, _, _ = _unwrap(b_resp)
    output: dict[str, Any] = {
        'show': latest_show,
        'read': merged_read,
        **({'brief': b_resp} if b_code == 0 and b_ok else {}),
        **({'lineage': lineage_shows} if len(lineage_shows) > 1 else {}),
        'capture_seed': {'dispatchId': active_id, 'cursor': cursor, 'messages': messages},
    }
    _write_json_atomic(record_path, output)
    return output


class OrcaTransport:
    """Built-in worker transport for Orca supervised orchestration workers."""

    name = 'orca'
    guide_path = 'hosts/orca.md'
    resource_noun = 'worker'
    extra_setting_keys: tuple[str, ...] = ('provider',)
    supports_native_wait = True
    capabilities = TransportCapabilities(
        controls_argv=False,
        controls_worktree_path=True,
        owns_session_record=True,
        supports_effort_readback=True,
        supports_remote_env=True,
        ambient_session=True,
        stamps_packet_attempt=False,
    )

    def detect_session(self, env: Mapping[str, str] | None = None) -> bool:
        environ = os.environ if env is None else env
        return bool(text(environ.get('ORCA_TERMINAL_HANDLE')) or text(environ.get('ORCA_AGENT_SESSION_ID')))

    def session_start_hint(self, host: str, root: Path) -> str | None:
        if host == 'antigravity':
            return None
        return (f' Orca environment detected: before delegation also read {root}/{self.guide_path} '
                'for routing, waits and cleanup.')

    def matches_route(self, route: Mapping[str, Any]) -> bool:
        return 'orca' in (route.get('executor_context'), route.get('executor_type'))

    def matches_submit_argv(self, argv: Any) -> bool:
        if not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv):
            return False
        if not _is_orca_argv0(argv[0]):
            return False
        return any(argv[i:i + 2] == ['orchestration', 'send'] for i in range(1, len(argv) - 1))

    def validate_config(self, data: dict[str, Any], location: str) -> None:
        for runtime, entries in data.get('transports', {}).items():
            for entry in entries:
                entry = {'type': entry} if isinstance(entry, str) else entry
                if entry['type'] == 'orca' and (runtime == 'opencode' or opencode_agent(entry.get('agent'))):
                    raise ValueError(f'{location}: transports.{runtime}: {OPENCODE_ORCA_REFUSAL}')
        for name, definition in data.get('models', {}).items():
            for index, binding in enumerate(definition['bindings']):
                if binding.get('transport') == 'orca' and opencode_agent(binding.get('agent')):
                    raise ValueError(f'{location}: models.{name}.bindings[{index}]: {OPENCODE_ORCA_REFUSAL}')

    def expand_binding(self, binding: dict[str, Any], definition: dict[str, Any],
                       models_policy: dict[str, Any], sources: dict[str, str],
                       *, target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        agent = binding['agent']
        if target_provider is not None and agent != target_provider:
            return None
        if opencode_agent(agent):
            raise TransportRefused(OPENCODE_ORCA_REFUSAL)
        executor = {'type': 'orca', **({'environment': binding['environment']} if binding.get('environment') else {})}
        instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
        return instance, {'executor_context': 'orca', 'target_runtime': agent, 'orca_agent': agent, **sources}

    def expand_entry(self, entry: dict[str, Any], runtime: str, definition: dict[str, Any],
                     models_policy: dict[str, Any], sources: dict[str, str],
                     *, host: str, env: Mapping[str, str],
                     target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if host == 'antigravity':
            return None
        agent = entry.get('agent') or DEFAULT_ORCA_AGENTS.get(runtime, runtime)
        if target_provider is not None and agent != target_provider:
            return None
        if runtime == 'opencode' or opencode_agent(agent):
            raise TransportRefused(OPENCODE_ORCA_REFUSAL)
        executor = {'type': 'orca', **({'environment': entry['environment']} if entry.get('environment') else {})}
        instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
        return instance, {'executor_context': 'orca', 'target_runtime': runtime, 'orca_agent': agent, **sources}

    def preflight(self, repo: Path, executor: dict[str, Any], metadata: dict[str, Any],
                  settings: dict[str, Any], *, writes: str, offline: bool = False) -> dict[str, Any]:
        if offline:
            raise ValueError('Orca runtime availability is unchecked in offline routing')
        environment = executor.get('environment')
        runtime = metadata.get('target_runtime')
        agent = metadata.get('orca_agent') or (DEFAULT_ORCA_AGENTS.get(runtime, runtime) if text(runtime) else None)
        if runtime == 'opencode' or opencode_agent(agent):
            raise TransportRefused(OPENCODE_ORCA_REFUSAL)
        verdict = verify(environment=environment, agent=agent)
        if not verdict['ok']:
            raise TransportUnavailable(
                f'Orca preflight failed at {verdict["reason"]}: {verdict.get("detail", "")}')
        updated_settings = {**settings, 'provider': agent} if text(agent) else dict(settings)
        extra: dict[str, Any] = {}
        if verdict.get('environment'):
            extra['environment'] = verdict['environment']['id']
        elif text(environment):
            extra['environment'] = str(environment)
        return {'settings': updated_settings, 'extra': extra}

    def verify_placement(self, data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
        return orca_placement(data, execution)

    def prepare_submit(self, saved: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        parsed = orca_send(request.get('argv'))
        require(parsed is not None,
                'An Orca worker submits through `orca orchestration send --to dispatch:<id> --subject <text> '
                '--body-file <packet>`; this argv is not an Orca orchestration send')
        dispatch_id, body, body_file, _ = parsed
        placed = saved.get('orca') or {}
        require(placed.get('dispatch') == dispatch_id,
                f'An Orca submit targets the registered dispatch {placed.get("dispatch")}, not {dispatch_id}')
        packet = Path(saved.get('packet') or '')
        require(packet.is_file(), f'Registered packet file is missing: {packet}')
        expected = packet.read_text(errors='replace').strip()
        argv = list(request['argv'])
        if body_file is not None:
            require(body_file != '-', 'An Orca submit cannot use `--body-file -`; pass the registered packet file path')
            sent_path = Path(body_file)
            require(sent_path.is_absolute(),
                    f'An Orca submit requires an absolute `--body-file` path: pass `--body-file {packet.resolve()}`')
            require(sent_path.is_file() and sent_path.read_text(errors='replace').strip() == expected,
                    f'An Orca submit sends the registered packet: pass `--body-file {packet.resolve()}`')
            argv = _replace_flag_value(argv, '--body-file', str(packet.resolve()))
        else:
            require(body is not None and body.strip() == expected,
                    f'An Orca submit sends the registered packet: send the text of {packet}')
        require('observed' not in request and 'evidence' not in request,
                'submit takes the Orca send argv, not observed or evidence')
        # Resolve bare `orca` / `orca-ide` via orca_bin() so macOS app-bundle installs work without PATH setup.
        if not Path(argv[0]).is_file():
            resolved = orca_bin()
            require(text(resolved), 'orca CLI is not installed or not on PATH (set ORCA_CLI_COMMAND or install Orca)')
            argv[0] = str(resolved)
        if not _has_flag(argv, '--json'):
            argv.append('--json')
        environment = orca_environment(saved)
        if text(environment) and not _has_flag(argv, '--environment'):
            argv.extend(['--environment', str(environment)])
        wrapper = [sys.executable, str(Path(__file__).resolve()), 'submit-send', '--root-dispatch', dispatch_id]
        if text(request.get('native')):
            wrapper.extend(['--record', str(Path(str(request['native'])).resolve())])
        if text(environment):
            wrapper.extend(['--environment', str(environment)])
        wrapper.extend(['--', *argv])
        return dict(request, argv=wrapper)

    def watch_env(self, saved: dict[str, Any], env: Mapping[str, str] | None = None) -> dict[str, str] | None:
        base = os.environ if env is None else env
        return dict(base, ZLOOP_ORCA_ENVIRONMENT=orca_environment(saved) or '')

    def notify_hint(self, saved: dict[str, Any], notify: dict[str, Any],
                    env: Mapping[str, str] | None = None) -> None:
        return None

    def poll_state(self, saved: dict[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
        return orca_state(saved, budget)

    def wait_target(self, target: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        environ = os.environ if env is None else env
        return {'orca': {'dispatch': target}, 'environment': environ.get('ZLOOP_ORCA_ENVIRONMENT')}

    def wait_exit_code(self, state: str, raw: dict[str, Any]) -> int | None:
        if state in ('busy', 'silent'):
            return None
        return int(state != 'idle' or raw.get('state') != 'succeeded')

    def option_hint(self, execution: Mapping[str, Any]) -> str | None:
        return None

    def observe_record(self, path: Path, session: str, worktree: str | None,
                       *, option_hint: str | None = None) -> dict[str, Any]:
        return observe_orca_record(path, session, worktree, option_hint=option_hint)

    def packet_reply(self, path: Path, session: str, attempt: str,
                     *, packet: str = '') -> tuple[bool, bool]:
        return packet_reply_orca(path, session, attempt, packet=packet)

    def collect_check(self, saved: dict[str, Any]) -> list[str]:
        line, found, raw = orca_state(saved)
        active_id = raw.get('active_dispatch') or saved['orca']['dispatch']
        require(found != 'silent', f'Orca cannot confirm dispatch {active_id} at collection ({line}); '
                                   'reconcile it and collect again')
        require(found != 'waiting',
                f'Orca dispatch {active_id} waits for a human answer ({line}): answer or decline it in Orca')
        require(found != 'busy',
                f'Orca dispatch {active_id} is still running ({line}); let its turn settle, then collect again')
        require(found == 'idle' and raw.get('state') == 'succeeded',
                f'Orca dispatch {active_id} did not settle succeeded ({line})')
        result = raw.get('result') if isinstance(raw.get('result'), dict) else {}
        summary = result.get('lastReport')
        if not text(summary):
            code, read_resp = orca('orchestration', 'worker-read', '--dispatch', active_id, '--json',
                                   environment=orca_environment(saved))
            if code == 0:
                messages = _read_messages(read_resp)
                summary = next((_message_text(m) for m in reversed(messages)
                                if m.get('role') == 'assistant' and text(_message_text(m))), None)
        require(text(summary),
                f'Orca dispatch {active_id} settled with no report or assistant reply; inspect worker-read first')
        return [f'{line}; reply: {str(summary).strip()[:120]}']

    def is_working(self, saved: dict[str, Any], timeout: float = 0.5) -> bool:
        if not saved.get('orca'):
            return False
        _, state, _ = orca_state(saved, budget=timeout)
        return state == 'busy'

    def require_ended(self, saved: dict[str, Any], retire_cmd: str) -> None:
        dispatch = saved['orca']['dispatch']
        line, found, _ = orca_state(saved)
        require(found != 'silent', f'Orca cannot confirm whether dispatch {dispatch} is released ({line}); '
                                   f'record the closure once it does, or retire the worker with {retire_cmd}')
        require(found == 'gone', f'Orca still lists active/open worker for dispatch {dispatch} ({line}), '
                                 f'so its worker has not ended: retire it with {retire_cmd}')

    def reap_check(self, saved: dict[str, Any], deadline: float, silent: set[str]) -> tuple[str, bool, str]:
        evidence, found, _ = orca_state(saved, min(LOOKUP_SECONDS, deadline - time.monotonic()))
        return evidence, found == 'gone', 'its Orca worker is released'

    def retire(self, saved: dict[str, Any], state_file: Path, request: dict[str, Any], *,
               require_closable: Callable[[], None], recheck_closable: Callable[[], None],
               script_path: Path) -> tuple[list[str], str | list[str]]:
        require_closable()
        evidence = request.get('evidence')
        require(isinstance(evidence, list) and evidence and all(text(x) for x in evidence),
                'Orca retirement requires evidence naming how the worker was reconciled before release')
        line, found, raw = orca_state(saved)
        active_id = raw.get('active_dispatch') or saved['orca']['dispatch']
        require(found != 'silent',
                f'Orca cannot confirm dispatch {active_id} for retirement ({line}); reconcile it and retire again')
        require(found not in ('busy', 'waiting'),
                f'Orca dispatch {active_id} is {found} ({line}); let it settle or resolve its prompt, then retire again')
        if found == 'gone':
            combined = [line, *evidence]
            return combined, combined
        recheck_closable()
        code, response = orca('orchestration', 'worker-release', '--dispatch', active_id, '--json',
                              environment=orca_environment(saved))
        ok, rel, err = _unwrap(response)
        rel_state = rel.get('state')
        require(code == 0 and ok and rel_state in (*ORCA_RELEASED_STATES, 'release_pending'),
                f'Orca worker-release for {active_id} did not confirm closure: '
                f'{rel_state or err.get("code") or "release_unknown"} '
                f'({rel.get("lastError") or err.get("message") or "unconfirmed"})')
        if rel_state == 'release_pending':
            deadline = time.monotonic() + LOOKUP_SECONDS
            while time.monotonic() < deadline:
                _, poll, _ = orca_state(saved, budget=max(0.25, deadline - time.monotonic()))
                if poll == 'gone':
                    break
                time.sleep(0.2)
            else:
                raise ValueError(f'Orca worker-release for {active_id} remained release_pending; reconcile and retire again')
        release_line = f'orca orchestration worker-release --dispatch {active_id}: {rel_state}'
        combined = [release_line, *evidence]
        return combined, combined


def _cmd_submit_send(args: argparse.Namespace) -> int:
    send_argv = args.cmd[1:] if args.cmd and args.cmd[0] == '--' else list(args.cmd)
    require(bool(send_argv), 'submit-send requires an Orca send command after `--`')
    proc = subprocess.run(send_argv, capture_output=True, text=True)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        return proc.returncode
    body = (proc.stdout or proc.stderr or '').strip()
    try:
        parsed = json.loads(body)
    except ValueError:
        print('Orca submit-send answered no JSON receipt', file=sys.stderr)
        return 1
    ok, res, err = _unwrap(parsed)
    new_dispatch = res.get('dispatchId')
    if not ok or not text(new_dispatch):
        detail = err.get('message') or err.get('code') or 'send receipt did not confirm a started follow-up dispatchId'
        print(f'Orca submit-send did not start a follow-up dispatch: {detail}', file=sys.stderr)
        return 1
    if text(args.record):
        record_path = Path(args.record)
        msgs, cursor, raw_read = _capture_initial_read(str(new_dispatch), args.environment)
        if msgs or cursor:
            saved_doc: dict[str, Any] = {}
            if record_path.is_file():
                try:
                    loaded = json.loads(record_path.read_bytes())
                    if isinstance(loaded, dict):
                        saved_doc = loaded
                except ValueError:
                    saved_doc = {}
            saved_doc['capture_seed'] = {
                'dispatchId': str(new_dispatch),
                'cursor': cursor,
                'messages': msgs,
                **({'read': raw_read} if raw_read else {}),
            }
            _write_json_atomic(record_path, saved_doc)
        else:
            print(f'Warning: Orca submit-send could not seed the initial transcript cursor for {new_dispatch}; '
                  'run `transport_orca.py capture` early if the turn may exceed 40 messages.', file=sys.stderr)
    return 0


def _cmd_capture(args: argparse.Namespace) -> int:
    result = capture_record(args.dispatch, Path(args.record), environment=args.environment)
    disp_id = ((result.get('show') or {}).get('result') or {}).get('dispatch', {}).get('id')
    msg_count = len(_read_messages(result.get('read') or {}))
    print(json.dumps({'ok': True, 'dispatchId': disp_id, 'messages': msg_count, 'record': str(args.record)}))
    return 0


DEFAULT_STARTUP_PROBE = (
    'Startup probe: reply READY and call '
    'orca orchestration send --type worker_done --subject READY --outcome succeeded --body READY.'
)


def _cmd_start(args: argparse.Namespace) -> int:
    import dispatch_state

    route = json.loads(Path(args.route).read_text(encoding='utf-8'))
    require(route.get('executor_type') == 'orca', 'Orca start requires a resolved Orca execution route')
    worktree = str(Path(args.worktree).resolve())
    receipt = route.get('dispatch')
    if receipt is not None:
        require(dispatch_state.check(Path(receipt['card']), receipt['attempt'], route, receipt['packet'],
                                     worktree, call_id=args.call_id or f'orca-{uuid.uuid4().hex}'),
                'Managed Orca launch requires an adopted dispatch card')
    binary = orca_bin()
    require(text(binary), 'orca CLI is not installed or not on PATH (set ORCA_CLI_COMMAND or install Orca)')
    settings = route.get('settings') if isinstance(route.get('settings'), dict) else {}
    agent = settings.get('provider') or route.get('orca_agent') or DEFAULT_ORCA_AGENTS.get(
        str(route.get('target_runtime') or ''), route.get('target_runtime'))
    require(text(agent), 'Resolved Orca route is missing target agent/provider')
    start_argv = [str(binary), 'orchestration', 'worker-start', '--keep-open', '--agent', str(agent)]
    if text(settings.get('model')):
        start_argv.extend(['--model', str(settings['model'])])
    if text(settings.get('effort')):
        start_argv.extend(['--effort', str(settings['effort'])])
    selector = args.worktree_selector if text(args.worktree_selector) else f'path:{worktree}'
    start_argv.extend(['--worktree', str(selector)])
    environment = args.environment if text(args.environment) else orca_environment({'execution_snapshot': route})
    if text(environment):
        start_argv.extend(['--environment', str(environment)])
    if text(args.from_handle):
        start_argv.extend(['--from', str(args.from_handle)])
    start_argv.extend(['--spec', args.spec if text(args.spec) else DEFAULT_STARTUP_PROBE, '--json'])
    proc = subprocess.run(start_argv, capture_output=True, text=True)
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Orca worker transport helper (start, submit-send, capture).')
    sub = parser.add_subparsers(dest='command', required=True)

    p_send = sub.add_parser('submit-send', help='Run Orca send, verify follow-up receipt, and seed capture cursor.')
    p_send.add_argument('--root-dispatch', required=True)
    p_send.add_argument('--record')
    p_send.add_argument('--environment')
    p_send.add_argument('cmd', nargs=argparse.REMAINDER)

    p_cap = sub.add_parser('capture', help='Capture full cursor-paged worker-show, worker-read, lineage, and brief.')
    p_cap.add_argument('--dispatch', required=True)
    p_cap.add_argument('--record', required=True)
    p_cap.add_argument('--environment')

    p_start = sub.add_parser('start', help='Record any managed launch claim and launch an Orca worker from a route.')
    p_start.add_argument('--route', required=True)
    p_start.add_argument('--worktree', required=True)
    p_start.add_argument('--worktree-selector')
    p_start.add_argument('--environment')
    p_start.add_argument('--from', dest='from_handle')
    p_start.add_argument('--spec')
    p_start.add_argument('--call-id')

    parsed = parser.parse_args(argv)
    try:
        if parsed.command == 'submit-send':
            return _cmd_submit_send(parsed)
        if parsed.command == 'capture':
            return _cmd_capture(parsed)
        return _cmd_start(parsed)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
