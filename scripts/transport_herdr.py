"""Herdr worker transport implementation (ADR 0023)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time
from typing import Any, Callable, Mapping
import uuid

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from worker_transport import (LOOKUP_SECONDS, TransportCapabilities, TransportUnavailable,  # noqa: E402
                              require, text)

DEFAULT_SERVER = 'default'  # What Herdr names the server a shell reaches without `--session`.
TAB_RECIPE = "start the worker in a tab of its own with the Herdr guide's start command, then register it"
STARTUP_SECONDS = 45


def socket_server(environ: Mapping[str, str] | None = None) -> str | None:
    """The Herdr server session HERDR_SOCKET_PATH is the socket of, by Herdr's own layout (`<config>/herdr/herdr.sock`
    for the default server, `<config>/herdr/sessions/<name>/herdr.sock` for a named one), or None for any other path."""
    env = os.environ if environ is None else environ
    socket = Path(env.get('HERDR_SOCKET_PATH') or '')
    if socket.name != 'herdr.sock':
        return None
    if socket.parent.name == 'herdr':
        return DEFAULT_SERVER
    return (socket.parent.name
            if socket.parent.parent.name == 'sessions' and socket.parent.parent.parent.name == 'herdr'
            else None)


def own_server(environ: Mapping[str, str] | None = None) -> str:
    """The Herdr server a process of this environment talks to without `--session`: its socket's, else the default."""
    return socket_server(environ) or DEFAULT_SERVER


def server_option(session: str | None) -> list[str]:
    """Herdr's global option naming a server session, empty for none and for the server the caller's own socket is
    the socket of: `--session` looks the name up under the caller's config directory, which an isolated one (OpenCode's
    private server) does not hold, so that server is asked through the socket."""
    return ['--session', session] if session and session != socket_server() else []


def herdr(session: str | None, *args: str, timeout: float = 15) -> tuple[int, dict[str, Any]]:
    """(exit code, the JSON object Herdr answered with, from stdout else stderr) for `herdr [--session S] <args>` on a
    Herdr server session (None: the caller's own); ValueError when it does not answer within `timeout` seconds or not
    with a JSON object."""
    try:
        process = subprocess.run(['herdr', *server_option(session), *args], capture_output=True, text=True,
                                 timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError(f'Herdr did not answer {" ".join(args)} within {timeout} s') from None
    response = json.loads(process.stdout if process.stdout.strip() else process.stderr)
    require(isinstance(response, dict), 'Invalid native lifecycle response')
    return process.returncode, response


def herdr_get(session: str | None, kind: str, target: str, timeout: float) -> tuple[str, dict[str, Any], bool | None]:
    """(Herdr's answer to `<kind> get <target>` as one line, what it lists, whether the answer is a definite absence:
    the kind not found, or a server not running; None when the server gave no answer)."""
    command = f'herdr --session {session} {kind} get {target}'
    try:
        code, response = herdr(session, kind, 'get', target, timeout=timeout)
    except (OSError, ValueError) as error:
        return f'{command}: no answer ({error})', {}, None
    if code == 0:
        return f'{command}: listed', (response.get('result') or {}).get(kind) or {}, False
    error = response.get('error')
    answer = error.get('code') if isinstance(error, dict) else None
    return f'{command}: {answer}', {}, answer in (f'{kind}_not_found', 'server_not_running')


def caller_pane(session: str | None, purpose: str, timeout: float = 15) -> dict[str, Any] | None:
    """The calling pane where Herdr has it now, which follows a move; None outside Herdr or that session."""
    if not os.environ.get('HERDR_PANE_ID'):
        return None
    code, response = herdr(session, 'pane', 'current', '--current', timeout=timeout)
    if code == 0:
        return response['result']['pane']
    error = response.get('error')
    require(isinstance(error, dict) and error.get('code') == 'pane_not_found',
            f'Cannot resolve caller identity before {purpose}')
    return None


def named_session(identity: dict[str, Any], runtime: str | None) -> str | None:
    """The session a Herdr agent_session names: its ID, or the session its record path names once that record exists."""
    import native_settings

    value = identity.get('value')
    if not text(value) or identity.get('kind') not in ('id', 'path'):
        return None
    if identity['kind'] == 'id':
        return value
    try:
        return native_settings.session_id(value, runtime) if Path(value).is_file() else None
    except ValueError:
        return None


def conversation_named(saved: Mapping[str, Any], identity: Mapping[str, Any]) -> bool | None:
    """Whether Herdr's session identity names the attempt's native conversation (True), another one (False), or none it
    can tell apart (None): an ID is compared with the attempt's, a record path with the file its startup observed,
    however either path names it."""
    value, kind = identity.get('value'), identity.get('kind')
    source = (saved.get('startup_evidence') or {}).get('native_observation', {}).get('source')
    if not value:
        return None
    try:
        same_file = kind == 'path' and bool(source) and os.path.samefile(value, source)
    except OSError:  # A path that names no file is compared by its resolved spelling.
        same_file = bool(source) and os.path.realpath(value) == os.path.realpath(source)
    if value == saved['native_session'] or same_file:
        return True
    return False if kind == 'id' or kind == 'path' and source else None


def herdr_state(saved: Mapping[str, Any], session: str | None, pane: str, tab: str | None = None,
                deadline: float | None = None) -> tuple[str, str, dict[str, Any]]:
    """(Herdr's answer as one line, what it shows of the attempt's worker, the pane Herdr lists) for a pane and, when
    one is recorded, its tab; every closure of a Herdr worker judges it here. The state: `gone` (the pane and any
    recorded tab are confirmed absent), `replaced` (the pane holds another conversation), `exited` (the pane is listed
    with no agent), `mine` (it holds this attempt's conversation), `unsure` (it holds an agent whose conversation this
    attempt cannot tell from its own), `silent` (a server that did not answer) or `unknown` (any other answer, such as
    a tab still listed with no such pane). The pane is asked even if the recorded tab is absent or its lookup fails;
    `deadline` (a monotonic time) bounds the calls."""
    def budget() -> float:
        return min(LOOKUP_SECONDS, deadline - time.monotonic()) if deadline else LOOKUP_SECONDS

    line = None
    tab_absent = not tab
    if tab:
        line, _, tab_absent = herdr_get(session, 'tab', tab, budget())
    if budget() <= 0:
        return line or '', 'unknown', {}
    answer, held, absent = herdr_get(session, 'pane', pane, budget())
    line = line or answer
    if absent is None:
        return answer, 'silent', {}
    if absent:
        return (line, 'gone', {}) if tab_absent else (line, 'unknown', {})
    identity = held.get('agent_session') if isinstance(held.get('agent_session'), dict) else {}
    named = conversation_named(saved, identity)
    if not held:
        return answer, 'unknown', {}
    if named is False:
        return (f"herdr --session {session} pane get {pane}: holds another conversation ({identity['value']})",
                'replaced', held)
    return line, ('exited' if not held.get('agent') else 'mine' if named else 'unsure'), held


def herdr_prompt(argv: Any) -> tuple[str, list[str]] | None:
    """(The text, the options after it) of a Herdr `agent prompt` argv, or None for any other command."""
    if (not isinstance(argv, list) or not argv or not all(isinstance(arg, str) for arg in argv)
            or Path(argv[0]).name != 'herdr'):
        return None  # Not literal text: the wait's own validation reports it.
    # The command follows any global options (--session, --machine, --remote ...) and their values.
    index = next((index for index in range(1, len(argv) - 1) if argv[index:index + 2] == ['agent', 'prompt']), None)
    return None if index is None else ((argv[index + 3:index + 4] or [''])[0], argv[index + 4:])


def herdr_placement(data: dict[str, Any]) -> dict[str, Any]:
    """Confirm a worker's own tab, probe activity and session within bounded waits; fill an omitted native ID."""
    worker = data.get('worker')
    require(text(worker), 'Registration requires worker')
    claimed = dict(data['herdr']) if isinstance(data.get('herdr'), dict) else {}
    claimed.update({key: data[key] for key in ('runtime', 'native_session') if text(data.get(key))})
    require(text(claimed.get('session')), 'A Herdr worker registers with herdr.session, the Herdr session it runs in')
    session = claimed['session']
    code, response = herdr(session, 'agent', 'get', worker, timeout=LOOKUP_SECONDS)
    require(code == 0, f'Herdr cannot confirm worker {worker} in session {session}: '
                       f'{response.get("error", {}).get("code")}')
    agent = response['result']['agent']
    placed = dict(session=session, **{key: agent.get(key) for key in ('workspace_id', 'tab_id', 'pane_id', 'name')})
    if agent.get('agent') == 'codex' and agent.get('agent_status') == 'blocked':
        screen = subprocess.run(['herdr', *server_option(session), 'agent', 'read', placed['pane_id'],
                                 '--source', 'visible', '--lines', '200'], capture_output=True, text=True,
                                timeout=LOOKUP_SECONDS)
        require(screen.returncode == 0,
                f'Cannot read blocked Codex worker {worker}; inspect its pane {placed["pane_id"]}, then register again')
        if 'Trust this folder?' in screen.stdout:
            raise ValueError(f'Codex worker {placed["name"]} is blocked at folder trust in '
                             f'Herdr session {session}, pane {placed["pane_id"]}; not started. '
                             'Ask the user to trust the folder in that pane, then retry startup and registration; '
                             f'never answer the dialog.\n{screen.stdout}')
    # Herdr's agent kind is the runtime; only a session it reports as an ID is a native conversation ID.
    identity = agent.get('agent_session') or {}
    reported = dict(placed, runtime=agent.get('agent'),
                    native_session=identity.get('value') if identity.get('kind') == 'id'
                    and text(identity.get('value')) else None)
    for key in ('tab_id', 'pane_id', 'name', 'runtime', 'native_session'):
        require(key not in claimed or reported[key] is None or claimed[key] == reported[key],
                f'Registration names {key} {claimed.get(key)}, but Herdr reports {reported[key]} for {worker}')
    code, response = herdr(session, 'tab', 'get', placed['tab_id'], timeout=LOOKUP_SECONDS)
    require(code == 0, f'Herdr cannot confirm tab {placed["tab_id"]}: {response.get("error", {}).get("code")}')
    panes = response['result']['tab']['pane_count']
    require(panes <= 1, f'One worker per tab: {placed["tab_id"]} holds {panes} panes; {TAB_RECIPE}')
    # HERDR_TAB_ID can be stale; Herdr places the orchestrator's pane now, and an orchestrator outside this session
    # has no tab here to share.
    caller = caller_pane(session, 'registration', LOOKUP_SECONDS) or {}
    require(caller.get('tab_id') != placed['tab_id'],
            f"One worker per tab: {placed['tab_id']} is the orchestrator's own tab; {TAB_RECIPE}")
    require(agent.get('agent_status') in ('idle', 'done'),
            f'Herdr launch probe step requires an idle or done worker; inspect '
            f'`herdr --session {session} agent read {worker}`, let its current turn settle, then retry registration')
    code, response = herdr(session, 'agent', 'prompt', worker,
                           'Startup probe: reply with exactly READY and use no tools.',
                           '--wait', '--timeout', str(STARTUP_SECONDS * 1000), timeout=STARTUP_SECONDS + LOOKUP_SECONDS)
    require(code == 0, f'Herdr launch probe step failed for {worker}: {response.get("error", {}).get("code")}; '
                       f'inspect `herdr --session {session} agent read {worker}` before retrying registration')
    supplied = claimed.get('native_session')
    supplied_id = text(supplied) and not Path(supplied).is_absolute()
    deadline = time.monotonic() + STARTUP_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        require(remaining > 0, f'Herdr launch session step timed out for {worker} after {STARTUP_SECONDS} s; '
                              f'inspect `herdr --session {session} agent get {worker}` and its integration, then retry registration')
        code, response = herdr(session, 'agent', 'get', worker, timeout=LOOKUP_SECONDS)
        require(code == 0, f'Herdr cannot confirm worker {worker} in session {session}: '
                           f'{response.get("error", {}).get("code")}')
        agent = response['result']['agent']
        require(agent.get('agent_status') in ('idle', 'done'),
                f'Herdr launch probe step did not settle idle or done for {worker}: {agent.get("agent_status")}; '
                f'inspect `herdr --session {session} agent read {worker}` before retrying registration')
        identity = agent.get('agent_session') or {}
        native_session = named_session(identity, agent.get('agent'))
        if (native_session or identity.get('kind') == 'path'
                and (supplied_id or agent.get('agent') not in ('claude', 'codex', 'pi'))):
            break
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    require(native_session is None or supplied in (None, native_session, identity.get('value')),
            f'Registration names native_session {claimed.get("native_session")}, but Herdr reports {native_session} for {worker}')
    if native_session:
        data['native_session'] = native_session
    return placed


def _unified_state(detail: str, held: Mapping[str, Any]) -> str:
    """Map Herdr's detailed pane/tab state into the shared 5-state vocabulary."""
    if detail in ('gone', 'replaced'):
        return 'gone'
    if detail in ('silent', 'unknown', 'unsure'):
        return 'silent'
    if detail == 'exited':
        return 'idle'
    agent_status = held.get('agent_status')
    if agent_status in ('working', 'starting'):
        return 'busy'
    if agent_status == 'blocked':
        return 'waiting'
    return 'idle'


class HerdrTransport:
    """Built-in worker transport for Herdr panes."""

    name = 'herdr'
    guide_path = 'hosts/herdr.md'
    resource_noun = 'pane'
    extra_setting_keys: tuple[str, ...] = ()
    supports_native_wait = False
    capabilities = TransportCapabilities(
        controls_argv=True,
        controls_worktree_path=True,
        owns_session_record=False,
        supports_stop=True,
        supports_effort_readback=False,
        supports_remote_env=False,
        ambient_session=True,
        submits_after_register=True,
    )

    def detect_session(self, env: Mapping[str, str] | None = None) -> bool:
        return (os.environ if env is None else env).get('HERDR_ENV') == '1'

    def session_start_hint(self, host: str, root: Path) -> str | None:
        if host == 'antigravity':
            return None
        return (f' Herdr environment detected: before delegation also read {root}/{self.guide_path} '
                'for routing, waits and cleanup.')

    def matches_route(self, route: Mapping[str, Any]) -> bool:
        skill = str((route.get('executor_config') or {}).get('skill', ''))
        return ('herdr' in (route.get('executor_context'), route.get('executor_type'))
                or skill.rpartition(':')[2] == 'herdr')

    def matches_submit_argv(self, argv: Any) -> bool:
        return herdr_prompt(argv) is not None

    def validate_config(self, data: dict[str, Any], location: str) -> None:
        return None

    def expand_binding(self, binding: dict[str, Any], definition: dict[str, Any],
                       models_policy: dict[str, Any], sources: dict[str, str],
                       *, target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        return None

    def expand_entry(self, entry: dict[str, Any], runtime: str, definition: dict[str, Any],
                     models_policy: dict[str, Any], sources: dict[str, str],
                     *, host: str, env: Mapping[str, str],
                     target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        if host == 'antigravity' or target_provider is not None or not self.detect_session(env):
            return None
        instance = {'executor': {'type': 'herdr'}, 'description': definition['description'], 'models': models_policy}
        return instance, {'executor_context': 'herdr', 'target_runtime': runtime, **sources}

    def preflight(self, repo: Path, executor: dict[str, Any], metadata: dict[str, Any],
                  settings: dict[str, Any], *, writes: str, offline: bool = False) -> dict[str, Any]:
        if not self.detect_session(os.environ):
            raise TransportUnavailable('Herdr transport requires HERDR_ENV=1')
        return {}

    def verify_placement(self, data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
        return herdr_placement(data)

    def prepare_submit(self, saved: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        prompt_text, flags = herdr_prompt(request.get('argv')) or (None, None)
        # Plain --wait returns when the worker's turn settles, which would hold the orchestrator for the whole job.
        require(flags is None or '--wait' in flags and ('--until=working' in flags or any(
            pair == ('--until', 'working') for pair in zip(flags, flags[1:]))),
                'A Herdr submit returns once the worker is working: use `herdr agent prompt <worker> <assignment> '
                '--wait --until working --until blocked --timeout 45000`; once its receipt is reconciled, arm '
                '`watch` with `herdr agent wait <worker>` and notify for its completion')
        if prompt_text is not None:
            # The acceptance a submit records is the packet's: any other text would let a later prompt stand for it.
            packet = Path(saved.get('packet') or '')
            require(packet.is_file() and prompt_text.strip() == packet.read_text(errors='replace').strip(),
                    f'A Herdr submit sends the registered packet: prompt the text of {packet}; a worker that already '
                    'has it is recorded with `record` of `submitted` and the evidence that it does')
        require('observed' not in request and 'evidence' not in request,
                'submit takes native: the absolute worker session record, not observed or evidence')
        return request

    def watch_env(self, saved: dict[str, Any], env: Mapping[str, str] | None = None) -> dict[str, str] | None:
        return None

    def notify_hint(self, saved: dict[str, Any], notify: dict[str, Any],
                    env: Mapping[str, str] | None = None) -> None:
        return None

    def poll_state(self, saved: dict[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
        placed = saved.get('herdr') or {}
        deadline = time.monotonic() + budget if budget is not None else None
        line, detail, held = herdr_state(saved, placed.get('session'), placed.get('pane_id', ''),
                                         placed.get('tab_id'), deadline)
        return line, _unified_state(detail, held), {'pane': held, 'herdr_state': detail}

    def wait_target(self, target: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        raise ValueError('Herdr workers wait through `herdr agent wait`, not native_wait.py')

    def wait_exit_code(self, state: str, raw: dict[str, Any]) -> int | None:
        if state in ('busy', 'silent'):
            return None
        return int(state != 'idle')

    def option_hint(self, execution: Mapping[str, Any]) -> str | None:
        return None

    def observe_record(self, path: Path, session: str, worktree: str | None,
                       *, option_hint: str | None = None) -> dict[str, Any]:
        raise ValueError('Herdr does not own session records; observe the worker agent runtime record')

    def packet_reply(self, path: Path, session: str, attempt: str,
                     *, packet: str = '') -> tuple[bool, bool]:
        raise ValueError('Herdr does not own session records; read the worker agent runtime record')

    def collect_check(self, saved: dict[str, Any]) -> list[str]:
        return []

    def is_working(self, saved: dict[str, Any], timeout: float = 0.5) -> bool:
        placed = saved.get('herdr') or {}
        if not placed:
            return False
        _, agent, _ = herdr_get(placed['session'], 'agent', placed['pane_id'], timeout=timeout)
        return agent.get('agent_status') == 'working'

    def require_ended(self, saved: dict[str, Any], retire_cmd: str) -> None:
        placed = saved['herdr']
        pane = placed['pane_id']
        line, found, held = herdr_state(saved, placed['session'], pane, placed.get('tab_id'))
        identity = held.get('agent_session') if isinstance(held.get('agent_session'), dict) else {}
        named = ''.join(f'{word} ' for word in server_option(placed['session']))
        require(found not in ('unknown', 'silent'),
                f"Herdr cannot confirm whether pane {pane} still holds this attempt's conversation ({line}); record the "
                f'closure once it does, or retire the worker with {retire_cmd}')
        require(found != 'unsure',
                f"Herdr pane {pane} in tab {placed['tab_id']} holds a conversation "
                f"({identity.get('value') or 'Herdr names none'}) this attempt cannot tell from its own: "
                "once you have checked it is this attempt's worker, close it with "
                f'`herdr {named}pane close {pane}`, then record the closure')
        require(found not in ('mine', 'exited'),
                f"Herdr pane {pane} in tab {placed['tab_id']} "
                + ("still holds this attempt's conversation, so its worker has not ended"
                   if found == 'mine' else 'is open with no worker in it')
                + f': retire it with {retire_cmd}, which '
                + ('closes that pane and records the closure' if saved['owned'] else
                   'records its release and leaves the pane open'))

    def reap_check(self, saved: dict[str, Any], deadline: float, silent: set[str]) -> tuple[str, bool, str]:
        placed = saved['herdr']
        server = placed['session']
        if server in silent:  # Asked once: a server that does not answer is not asked for each of its workers.
            return f'herdr --session {server}: no answer earlier', False, ''
        evidence, found, _ = herdr_state(saved, server, placed['pane_id'], placed.get('tab_id'), deadline)
        gone = found in ('gone', 'replaced')
        why = 'its Herdr tab is gone' if found == 'gone' else 'its Herdr pane holds another conversation'
        if found == 'silent':
            silent.add(server)
        return evidence, gone, why

    def retire(self, saved: dict[str, Any], state_file: Path, request: dict[str, Any], *,
               require_closable: Callable[[], None], recheck_closable: Callable[[], None],
               script_path: Path) -> tuple[list[str], str | list[str]]:
        session, pane = request.get('session'), request.get('pane')
        require(text(session) and text(pane), 'Retirement requires explicit Herdr session and pane')
        require(pane != os.environ.get('HERDR_PANE_ID'), 'Caller pane is not a cleanup target')
        require((caller_pane(session, 'retirement') or {}).get('pane_id') != pane, 'Caller pane is not a cleanup target')
        evidence = request.get('jobs_evidence')
        require(isinstance(evidence, list) and evidence and all(text(x) for x in evidence),
                'Retirement requires reconciled owned-job evidence')
        require_closable()
        placed = saved.get('herdr') or {}
        recorded = (session, pane) == (placed.get('session'), placed.get('pane_id'))
        line, found, held = herdr_state(saved, session, pane, placed.get('tab_id') if recorded else None)
        script, quoted = shlex.quote(str(script_path)), shlex.quote(str(state_file.resolve()))
        if found == 'replaced' and recorded:
            # Another worker started in the recorded pane: closing the pane would close that one, and reap closes this.
            raise ValueError(f"Pane {pane} now holds another conversation ({held['agent_session'].get('value')}), so "
                             f"this attempt's worker is gone: close it with `python3 {script} reap --state {quoted}`")
        require(found not in ('replaced', 'unsure'), 'Native conversation no longer matches the attempt')
        unconfirmed = 'Native closure is not confirmed (%s): close the remaining panes or the tab, then retire again'
        require(found not in ('unknown', 'silent'),
                f'Native closure is not confirmed ({line}): restore its server connection or reconcile the pane and '
                'tab, then retire again')
        require(found == 'mine' or recorded,
                f"Pane {pane} is not this attempt's recorded Herdr pane, so Herdr's answer for it ({line}) does not "
                'end its '
                + (f"worker: retire again with session: {placed['session']} and pane: {placed['pane_id']} in the request"
                   if placed else 'worker: inspect and close its actual pane, then record its closure with `record`'))
        if found == 'mine':
            require(held.get('agent') == saved['runtime'], 'Native pane no longer holds the registered runtime')
            require(held.get('agent_status') in ('idle', 'done'),
                    'Native worker is active or blocked; retain it for inspection')
        if found != 'gone':
            recheck_closable()
            code, response = herdr(session, 'pane', 'close', pane)
            require(code == 0 and response.get('result', {}).get('type') == 'ok',
                    'Native close failed; retire it again once the pane is reconciled')
            line, found, _ = herdr_state(saved, session, pane, placed.get('tab_id') if recorded else None)
        require(found == 'gone', unconfirmed % line)
        directory = state_file.parent / (state_file.name + '.native')
        directory.mkdir(mode=0o700, exist_ok=True)
        proof = directory / (uuid.uuid4().hex + '.json')
        proof.write_text(json.dumps(dict(session=session, pane=pane, confirmation=line, jobs_evidence=evidence),
                                    indent=2) + '\n')
        return [str(proof), *evidence], str(proof)
