"""T3 Code worker transport implementation (ADR 0023)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, Mapping

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import agent_defs  # noqa: E402
from worker_transport import (LOOKUP_SECONDS, TransportCapabilities, TransportRefused,  # noqa: E402
                              TransportUnavailable, has_attempt, require, text)

DEFAULT_T3_PROVIDERS = dict(codex='codex', claude='claudeAgent', pi='pi', opencode='opencode')
T3_OPTIONS = dict(codex='reasoningEffort', claude='effort', claudeAgent='effort',
                  pi='thinking', opencode='variant',
                  antigravity='thought_level', cursor='reasoning_effort')
OPENCODE_T3_REFUSAL = ('OpenCode workers never run on T3: they need the OS sandbox only the Herdr route '
                       'provides (ADRs 0021 and 0022); see hosts/opencode/workers.md (top-level workers)')
T3_UNSETTLED = ('running', 'queued', 'starting', 'preparing', 'waiting')  # A T3 thread whose turn has not ended.
PREFLIGHT_LOOKUP_SECONDS = 20

# A link's access ladder (the v0.1.8 wire's `access` levels, narrowest first) and the floor each agent writes
# scope needs: a read-only link grants only the orchestration-read scope, so it cannot launch a thread there;
# a worktree-writing worker needs edits accepted, which approval-required does not cover.
ACCESS_RANK = {'read-only': 0, 'approval-required': 1, 'auto-accept-edits': 2, 'auto': 3, 'full-access': 4}
NEED_FLOOR = {'none': 'approval-required', 'worktree': 'auto-accept-edits'}


def opencode_provider(provider: str | None) -> bool:
    """Whether a T3 provider instance id names OpenCode: `opencode` or an `opencode_` instance of it."""
    return provider == 'opencode' or bool(provider) and provider.startswith('opencode_')


def t3_option(provider: str | None = None, runtime: str | None = None) -> str | None:
    """The T3 model-option id for a provider instance or runtime, or None when unknown."""
    for key in (provider, runtime):
        if not key:
            continue
        if key in T3_OPTIONS:
            return T3_OPTIONS[key]
        if key.startswith('antigravity_'):
            return T3_OPTIONS['antigravity']
    return None


def home_dir(home: Path | str | None = None) -> Path:
    """The environment's data directory: the override, T3CODE_HOME, or the default ~/.t3."""
    if home:
        return Path(home)
    return Path(os.environ.get('T3CODE_HOME') or Path.home() / '.t3')


def list_threads(project: Path | str, timeout: float = PREFLIGHT_LOOKUP_SECONDS) -> tuple[int | None, Any, str]:
    """(exit code, parsed body or None, stdout text) for `t3 thread list --json --project <project>`;
    (None, None, the error text) when t3 is missing or does not answer in time."""
    try:
        process = subprocess.run(['t3', 'thread', 'list', '--json', '--project', str(project)],
                                 capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError) as error:
        return None, None, str(error)
    body = process.stdout.strip()
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    return process.returncode, parsed, body


def verify(project: Path | str, home: Path | str | None = None) -> dict[str, Any]:
    """{ok, reason, ...} for the environment a t3 route needs; reason names the failing layer: home, server or
    project, or body when the thread list answered something that is not a JSON array. Never runs `t3 status` or `doctor`."""
    resolved = home_dir(home)
    if not (resolved / 'userdata' / 'server-runtime.json').is_file():
        return {'ok': False, 'reason': 'home', 'home': str(resolved),
                'detail': f'no server-runtime.json under {resolved}/userdata'}
    code, parsed, body = list_threads(project)
    if code == 1 or code is None:
        return {'ok': False, 'reason': 'server', 'home': str(resolved),
                'detail': body[:200] if body else 't3 thread list did not answer'}
    if not isinstance(parsed, list):
        # Exit 0 with the no-project message means the project is not registered; any other non-array body did not
        # parse — a distinct reason from the no-project message.
        return {'ok': False, 'reason': 'project' if 'No T3 Code project matches' in body else 'body',
                'home': str(resolved), 'detail': body[:200]}
    return {'ok': True, 'reason': None, 'home': str(resolved),
            'thread_list': {'ok': True, 'threads': len(parsed)}}


def _environment_problem(problem: str, target: str, detail: str) -> dict[str, Any]:
    """The environment layer's refusal: the layer reason, the distinct problem and the environment named."""
    return {'ok': False, 'reason': 'environment', 'problem': problem,
            'detail': f'{problem}: linked environment {target!r}: {detail}'}


def verify_environment(target: str, writes: str, timeout: float = PREFLIGHT_LOOKUP_SECONDS) -> dict[str, Any]:
    """{ok, reason, problem?, environment?} for the linked environment a t3 route names: `t3 environment list
    --json` must answer with a link matching `target` by label or environmentId whose status is reachable and
    whose access is at or above the `writes` scope's floor. The refusal is the environment layer's own, with a
    distinct problem per rule: unlinked, unreachable or ceiling."""
    floor = NEED_FLOOR.get(writes)
    if floor is None:
        raise ValueError(f'Unknown writes scope {writes!r}; the access floor is unknown')
    try:
        process = subprocess.run(['t3', 'environment', 'list', '--json'], capture_output=True, text=True,
                                 timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError) as error:
        return _environment_problem('unreachable', target, str(error))
    try:
        links = json.loads(process.stdout.strip())
    except ValueError:
        links = None
    if process.returncode != 0 or not isinstance(links, list):
        detail = (process.stdout.strip() or process.stderr.strip())[:200]
        return _environment_problem('unreachable', target, detail or 't3 environment list did not answer')
    for link in links:
        if not isinstance(link, dict) or target not in (link.get('label'), link.get('environmentId')):
            continue
        label, environment_id = link.get('label', target), link.get('environmentId', target)
        if link.get('status') != 'reachable':
            return _environment_problem('unreachable', target,
                                        f'{label} ({environment_id}) is {link.get("status")!r}')
        access = link.get('access')
        if ACCESS_RANK.get(access, -1) < ACCESS_RANK[floor]:
            return _environment_problem('ceiling', target, f'{label} grants {access!r} access; '
                                        f'a {writes!r} route needs {floor}')
        return {'ok': True, 'reason': None,
                'environment': {'id': environment_id, 'label': label, 'access': access}}
    return _environment_problem('unlinked', target, 'no linked environment matches it')


def diagnose(project: Path | str) -> dict[str, str]:
    """Read-only diagnostics for a failing gate: doctor --dry-run only, never a repair or a restart."""
    try:
        process = subprocess.run(['t3', 'doctor', '--dry-run'], capture_output=True, text=True,
                                 timeout=PREFLIGHT_LOOKUP_SECONDS)
    except (subprocess.TimeoutExpired, FileNotFoundError) as error:
        return {'doctor': str(error)}
    return {'doctor': (process.stdout + process.stderr).strip()[:500]}


def launch_arguments(execution: Mapping[str, Any]) -> dict[str, Any]:
    """The transport fields of a resolved route; no launch or provider selection occurs here."""
    if execution.get('executor_type') != 't3':
        raise ValueError('Expected a resolved T3 route')
    settings = execution['settings']
    target: dict[str, Any] = {argument: settings[setting] for setting, argument in
                              (('provider', 'providerInstanceId'), ('model', 'model')) if setting in settings}
    if 'effort' in settings:
        option = execution.get('t3_option') or t3_option(
            settings.get('provider'), execution.get('target_runtime') or execution.get('host'))
        if not option:
            raise ValueError('T3 route has effort without a known thinking_option')
        target['options'] = {option: settings['effort']}
    definitions = agent_defs.load()
    agent = definitions['agents'][definitions['jobs'][execution['job']]['agent']]
    return dict(target=target, isolation='shared' if agent['writes'] == 'none' else 'worktree', mode='async')


def t3(*args: str, timeout: float = LOOKUP_SECONDS) -> tuple[int, Any]:
    """(exit code, the JSON object the t3 CLI answered with, from stdout else stderr) for `t3 thread ...` on this
    machine's environment; ValueError with the reason when the CLI is absent, does not answer within `timeout` seconds,
    or answers without a JSON document."""
    try:
        process = subprocess.run(['t3', *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError(f't3 did not answer {" ".join(args)} within {timeout} s') from None
    except FileNotFoundError:
        raise ValueError('t3 is not on PATH: the t3 route needs the T3 Code CLI installed') from None
    document = process.stdout.strip() or process.stderr.strip()
    try:
        response = json.loads(document)
    except ValueError:
        raise ValueError(f't3 {" ".join(args)} answered no JSON: {document[:200]}') from None
    return process.returncode, response


def t3_environment(data: Mapping[str, Any]) -> str | None:
    """The linked environment a t3 attempt targets, or None for the local environment: the attempt's own
    `environment` key, else the resolved execution's top-level `environment` (its snapshot, or a registration's
    execution object), else the route's executor_config.environment."""
    route = data.get('execution_snapshot') if isinstance(data.get('execution_snapshot'), dict) else None
    execution = data.get('execution') if isinstance(data.get('execution'), dict) else None
    for source in (data.get('environment'), (route or {}).get('environment'),
                   (execution or {}).get('environment'),
                   ((route or {}).get('executor_config') or {}).get('environment')):
        if text(source):
            return source
    return None


def t3_mcp(data: Mapping[str, Any], tool: str, arguments: Mapping[str, Any],
           timeout: float = LOOKUP_SECONDS) -> tuple[int, dict[str, Any]]:
    """(0, the tool's structured result) through the T3 MCP server for an environment-targeted thread, or
    (1, {'error': {...}}) on any failure; ValueError names the fix when the credential is missing or expired."""
    import t3_mcp as t3_mcp_client

    url, token = os.environ.get('T3_MCP_URL', ''), os.environ.get('T3_MCP_BEARER_TOKEN', '')
    if not url or not token:
        raise ValueError('a linked-environment thread needs T3_MCP_URL and T3_MCP_BEARER_TOKEN in the '
                         'environment: run `t3 pair` on that environment and approve the zloop client')
    return t3_mcp_client.call(url, token, tool, arguments, timeout)


def t3_show(data: Mapping[str, Any], thread: str, budget: float | None = None) -> tuple[int, Any]:
    """(exit code, the thread-state object) for a t3 attempt's thread: the local CLI on this machine's
    environment, the MCP server for a linked one. `budget` is all the seconds a caller can spend on the
    answer, which the MCP server gives in three requests."""
    environment = t3_environment(data)
    if not environment:
        return t3('thread', 'show', '--json', thread, timeout=budget or LOOKUP_SECONDS)
    code, response = t3_mcp(data, 't3_thread_read', {'threadId': thread},
                            timeout=budget / 3 if budget else LOOKUP_SECONDS)
    if code == 0:
        # The MCP read carries `items`; fold them into the CLI's thread-state shape (messages beside thread)
        # so every consumer sees one shape.
        if isinstance(response, dict) and 'messages' not in response and isinstance(response.get('items'), list):
            messages = []
            for item in response['items']:
                role = {'user_message': 'user', 'assistant_message': 'assistant'}.get(item.get('type'))
                body = item.get('text')
                if role and text(body):
                    messages.append({'role': role, 'text': body})
            response = dict(response, messages=messages)
        return 0, response
    return 1, response


def t3_asks(placed: Mapping[str, Any]) -> Any:
    """How many answers a T3 thread waits for in the app. T3 counts them; its `waiting` status alone is also every
    turn's last moment, between its reply and its end (probed on T3 Code v0.1.9)."""
    return placed.get('pendingRequestCount')


def t3_state(saved: Mapping[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
    """(T3's answer as one line, what it shows of the attempt's worker, the thread as T3 reports it); every closure of
    a T3 worker judges it here. The state: `gone` (the thread is settled and archived, T3 having no stop, or its user
    deleted it), `idle` (settled, still listed), `busy` (a turn runs or is queued), `waiting` (it waits for an answer
    in the T3 app) or `silent` (T3 did not confirm the thread)."""
    thread = saved['t3']['thread']
    command = f't3 thread show --json {thread}'
    try:
        code, response = t3_show(saved, thread, budget)
    except (OSError, ValueError) as error:
        # The CLI answers for a deleted thread in these words, with no JSON; no running server reads otherwise.
        if f'Thread {thread} is no longer available' in str(error):
            return f'{command}: no longer available', 'gone', {}
        return f'{command}: no answer ({error})', 'silent', {}
    # The real CLI nests the thread under `thread` beside `messages`.
    placed = response.get('thread') if isinstance(response, dict) else None
    placed = placed if isinstance(placed, dict) else response
    if code != 0 or not isinstance(placed, dict) or placed.get('threadId') != thread:
        return f'{command}: not confirmed', 'silent', {}
    status = placed.get('status')
    if status in T3_UNSETTLED:
        asks = t3_asks(placed)
        return (f'{command}: {status}' + (f', {asks} answer{"s" * (asks != 1)} pending' if asks else ''),
                'waiting' if asks else 'busy', placed)
    return ((f'{command}: {status}, archived', 'gone', placed) if placed.get('archived') else
            (f'{command}: {status}', 'idle', placed))


def t3_send(argv: Any) -> tuple[str, str] | None:
    """(thread id, message text) of a `t3 thread send <thread> <message>` argv, or None for any other."""
    if (not isinstance(argv, list) or len(argv) < 5 or argv[0] != 't3'
            or argv[1:3] != ['thread', 'send']):
        return None
    # With --wait the send returns when the worker's turn settles, which would hold the orchestrator for the whole job.
    require(not any(option.split('=')[0] == '--wait' for option in argv[5:]),
            f'A T3 submit returns once the thread has the packet: use `t3 thread send {argv[3]} <assignment>` with no '
            f'`--wait`; once its receipt is reconciled, arm `watch` with `native_wait.py t3 {argv[3]}` for its completion')
    return argv[3], argv[4]


def t3_placement(data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
    """Where T3 Code itself placed a registration's worker: the state of the thread the registration names."""
    thread = data['t3'].get('thread') if isinstance(data.get('t3'), dict) else None
    require(text(thread), 'A T3 worker registers with t3.thread, the thread it runs in')
    # The thread is a T3 worker's identity: under a provider's runtime, startup and the packet reply would be read
    # from a session record of that provider, which need not be the thread.
    require(data.get('runtime') == 't3', f'A T3 worker registers as runtime "t3", not {data.get("runtime")}: its '
                                         f'identity is the thread {thread}, which is also its native_session')
    require(data.get('native_session') == thread, f'T3 native_session must name its registered thread {thread}')
    environment = t3_environment(dict(data, execution_snapshot=execution or {}))
    code, response = t3_show(dict(data, environment=environment), thread)
    if code != 0:
        reason = response.get('error', {}).get('code') if isinstance(response, dict) else response
        raise ValueError(f'T3 cannot confirm thread {thread}: {reason or "no running server answered"}')
    # The real CLI nests the thread under `thread` beside `messages`.
    placed = response.get('thread') if isinstance(response.get('thread'), dict) else response
    require(isinstance(placed, dict) and placed.get('threadId') == thread,
            f'T3 thread show named {placed.get("threadId")!r}, not the registered thread {thread!r}')
    require(not placed.get('archived'), f'T3 thread {thread} is archived, so its worker has left: start a fresh thread')
    # A turn still running would answer the packet with its own reply.
    require(placed.get('status') not in T3_UNSETTLED,
            f'T3 thread {thread} is {placed.get("status")}: register it once its turn has settled')
    if not environment and os.environ.get('T3CODE_CLI_PATH'):
        # T3 Code hosts this orchestrator (it puts its CLI's path in every session it starts), so the worker is a
        # child thread: only delegate_task makes one, `t3 thread start` makes a top-level thread. Claude and Codex
        # sessions also carry their own thread id, which then must be the parent.
        parent, own = placed.get('parentThreadId'), os.environ.get('T3CODE_THREAD_ID')
        require(parent, f'T3 thread {thread} is not a child thread: an orchestrator T3 Code hosts starts its '
                        'worker with delegate_task, then registers the child thread it returns')
        require(not own or parent == own, f"T3 thread {thread} is a child of {parent}, not of this orchestrator's "
                                          f'thread {own}: start the worker with delegate_task from this thread')
    return dict(thread=thread, status=placed.get('status'),
                runtime=placed.get('providerInstanceId'), model=placed.get('model'))


def observe_t3_record(path: Path, session: str, worktree: str | None,
                      *, option_hint: str | None = None) -> dict[str, Any]:
    """Parse a T3 thread-show JSON record written at startup or collection."""
    # A T3 worker's session record is the thread state `t3 thread show --json` wrote: the identity,
    # status and settings come from the thread itself.
    record = json.loads(path.read_bytes())
    thread = record.get('thread') if isinstance(record.get('thread'), dict) else record
    if thread.get('threadId') != session:
        raise ValueError('Native record does not belong to the registered T3 thread')
    observed = {'runtime': 't3', 'model': thread.get('model'), 'status': thread.get('status'),
                'provider': thread.get('providerInstanceId')}
    configuration = record.get('configuration')
    if isinstance(configuration, dict):
        selection = configuration.get('modelSelection') or {}
        if (configuration.get('threadId') != session
                or selection.get('instanceId') != observed['provider']
                or selection.get('model') != observed['model']):
            raise ValueError('T3 configuration does not belong to the registered thread and model')
        known_options = set(T3_OPTIONS.values()) | ({option_hint} if option_hint else set())
        for option in selection.get('options') or []:
            if option.get('id') in known_options:
                observed['effort'] = option.get('value')
    observed = {key: value for key, value in observed.items()
                if isinstance(value, str) and value.strip()}
    return {'observed': observed, 'cwd': None, 'source': str(path)}


def packet_reply_t3(path: Path, session: str, attempt: str, *, packet: str = '') -> tuple[bool, bool]:
    """Packet proof and reply from a T3 thread's messages: the packet is the last user text equal to the registered
    productive packet, ignoring outer whitespace, and naming the attempt; the reply is a non-empty assistant text
    after it."""
    document = json.loads(path.read_bytes())
    sent = False
    reply = False
    for message in document.get('messages') or []:
        role, body = message.get('role'), message.get('text') or ''
        if role == 'user' and body.strip() == packet.strip() and has_attempt(body, attempt):
            sent, reply = True, False
        elif role == 'assistant' and sent and body.strip():
            reply = True
    return sent, reply


class T3Transport:
    """Built-in worker transport for T3 Code threads (local and linked environments)."""

    name = 't3'
    guide_path = 'hosts/t3.md'
    resource_noun = 'thread'
    extra_setting_keys: tuple[str, ...] = ('provider',)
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

    def detect_session(self, env: Mapping[str, str] | None = None) -> bool:
        return bool((os.environ if env is None else env).get('T3CODE_CLI_PATH'))

    def session_start_hint(self, host: str, root: Path) -> str | None:
        return None

    def matches_route(self, route: Mapping[str, Any]) -> bool:
        return 't3' in (route.get('executor_context'), route.get('executor_type'))

    def matches_submit_argv(self, argv: Any) -> bool:
        return isinstance(argv, list) and len(argv) >= 5 and argv[0] == 't3' and argv[1:3] == ['thread', 'send']

    def validate_config(self, data: dict[str, Any], location: str) -> None:
        for runtime, entries in data.get('transports', {}).items():
            for entry in entries:
                entry = {'type': entry} if isinstance(entry, str) else entry
                if entry['type'] == 't3' and (runtime == 'opencode' or opencode_provider(entry.get('provider'))):
                    raise ValueError(f'{location}: transports.{runtime}: {OPENCODE_T3_REFUSAL}')
        for name, definition in data.get('models', {}).items():
            model_thinking = definition.get('thinking')
            for index, binding in enumerate(definition['bindings']):
                if binding.get('transport') == 't3' and opencode_provider(binding.get('provider')):
                    raise ValueError(f'{location}: models.{name}.bindings[{index}]: {OPENCODE_T3_REFUSAL}')
                thinking = binding['thinking'] if 'thinking' in binding else model_thinking
                if binding.get('transport') == 't3' and thinking is not None:
                    if not (binding.get('thinking_option') or t3_option(binding['provider'])):
                        raise ValueError(f'{location}: models.{name}.bindings[{index}] needs thinking_option for T3 '
                                         f'provider {binding["provider"]!r}')

    def expand_binding(self, binding: dict[str, Any], definition: dict[str, Any],
                       models_policy: dict[str, Any], sources: dict[str, str],
                       *, target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        provider = binding['provider']
        if target_provider is not None and provider != target_provider:
            return None
        if opencode_provider(provider):
            raise TransportRefused(OPENCODE_T3_REFUSAL)
        t3_opt = binding.get('thinking_option') or t3_option(provider)
        executor = {'type': 't3', **({'environment': binding['environment']} if binding.get('environment') else {})}
        instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
        return instance, {'executor_context': 't3', 'target_runtime': provider,
                          't3_provider': provider, **({'t3_option': t3_opt} if t3_opt else {}),
                          **sources}

    def expand_entry(self, entry: dict[str, Any], runtime: str, definition: dict[str, Any],
                     models_policy: dict[str, Any], sources: dict[str, str],
                     *, host: str, env: Mapping[str, str],
                     target_provider: str | None = None) -> tuple[dict[str, Any], dict[str, Any]] | None:
        provider = entry.get('provider') or DEFAULT_T3_PROVIDERS[runtime]
        if target_provider is not None and provider != target_provider:
            return None
        if runtime == 'opencode' or opencode_provider(provider):
            raise TransportRefused(OPENCODE_T3_REFUSAL)
        t3_opt = entry.get('thinking_option') or t3_option(provider, runtime)
        executor = {'type': 't3',
                    **({'environment': entry['environment']} if entry.get('environment') else {})}
        instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
        return instance, {'executor_context': 't3', 'target_runtime': runtime,
                          't3_provider': provider, **({'t3_option': t3_opt} if t3_opt else {}),
                          **sources}

    def preflight(self, repo: Path, executor: dict[str, Any], metadata: dict[str, Any],
                  settings: dict[str, Any], *, writes: str, offline: bool = False) -> dict[str, Any]:
        if offline:
            raise ValueError('T3 environment availability is unchecked in offline routing')
        # The explicit t3 gate includes the environment: the layered preflight runs at resolution, before any
        # launch, and its layer's reason (home/server/project/environment) refuses the route. A route naming a
        # linked environment also needs that environment linked, answering and at or above the agent's writes
        # need; its refusal names the environment layer and its problem (unlinked/unreachable/ceiling).
        verdict = verify(repo)
        if not verdict['ok']:
            raise TransportUnavailable(
                f'T3 environment preflight failed at {verdict["reason"]}: {verdict.get("detail", "")}')
        environment = executor.get('environment')
        extra: dict[str, Any] = {}
        if environment is not None:
            verdict = verify_environment(environment, writes)
            if not verdict['ok']:
                raise TransportUnavailable(
                    f'T3 environment preflight failed at {verdict["reason"]}: {verdict.get("detail", "")}')
            extra = {'environment': verdict['environment']['id'],
                     'environment_access': verdict['environment']}
        provider = metadata.get('t3_provider')
        updated_settings = {**settings, 'provider': provider} if provider else dict(settings)
        runtime = metadata.get('target_runtime')
        if 'effort' in updated_settings and not (metadata.get('t3_option') or t3_option(provider, runtime)):
            raise TransportUnavailable(
                f'T3 route for provider {provider!r} sets thinking without a known thinking_option')
        return {'settings': updated_settings, 'extra': extra}

    def verify_placement(self, data: dict[str, Any], execution: dict[str, Any] | None = None) -> dict[str, Any]:
        return t3_placement(data, execution)

    def prepare_submit(self, saved: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        t3_target = t3_send(request.get('argv'))
        require(t3_target is not None,
                'A t3 worker submits through `t3 thread send <thread> <assignment>`; this argv is not a t3 '
                'thread send')
        # The acceptance a t3 submit records is the packet's, sent to the registered thread.
        thread, message_text = t3_target
        placed = saved.get('t3') or {}
        require(placed.get('thread') == thread,
                f'A t3 submit sends the registered thread {placed.get("thread")}, not {thread}')
        packet = Path(saved.get('packet') or '')
        require(packet.is_file() and message_text.strip() == packet.read_text(errors='replace').strip(),
                f'A t3 submit sends the registered packet: send the text of {packet}; a worker that already has '
                'it is recorded with `record` of `submitted` and the evidence that it does')
        require('observed' not in request and 'evidence' not in request,
                'submit takes the t3 argv, not observed or evidence')
        if t3_environment(saved):
            # The local CLI answers only this machine's threads: a linked environment takes the packet on its MCP server.
            return dict(request, argv=[sys.executable, str(Path(__file__).with_name('t3_send.py')), thread, message_text])
        return request

    def watch_env(self, saved: dict[str, Any], env: Mapping[str, str] | None = None) -> dict[str, str] | None:
        # `native_wait.py t3` reads a T3 worker's thread where its route says it lives, whatever the caller's environment names.
        base = os.environ if env is None else env
        return dict(base, ZLOOP_T3_ENVIRONMENT=t3_environment(saved) or '')

    def notify_hint(self, saved: dict[str, Any], notify: dict[str, Any],
                    env: Mapping[str, str] | None = None) -> None:
        environ = os.environ if env is None else env
        environment = t3_environment(saved) if saved.get('t3') else None
        if not environment or not self.detect_session(environ):
            return
        # T3 hands a thread's result to its parent only, and a linked environment's thread has none: an orchestrator
        # T3 hosts gets this receipt as a message to its own thread. T3 names that thread to Claude and Codex sessions;
        # a Pi or OpenCode session reads it from T3, and no script can check the one it names.
        own = environ.get('T3CODE_THREAD_ID')
        require(notify['argv'][:3] == ['t3', 'thread', 'send'] and (not own or notify['argv'][3] == own),
                f'T3 thread {saved["t3"]["thread"]} runs on linked environment {environment}, where it is nobody\'s '
                'child, so T3 reports its result to no one: wake this orchestrator with notify argv '
                + (f'`t3 thread send {own} {{receipt}}`' if own else
                   '`t3 thread send <its own thread> {receipt}`, its thread being the `threadId` `t3_thread_configure` '
                   'answers with no arguments'))

    def poll_state(self, saved: dict[str, Any], budget: float | None = None) -> tuple[str, str, dict[str, Any]]:
        return t3_state(saved, budget)

    def wait_target(self, target: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
        environ = os.environ if env is None else env
        return {'t3': {'thread': target}, 'environment': environ.get('ZLOOP_T3_ENVIRONMENT')}

    def wait_exit_code(self, state: str, raw: dict[str, Any]) -> int | None:
        if state in ('busy', 'silent'):
            return None
        return int(state != 'idle' or raw.get('status') != 'completed')

    def option_hint(self, execution: Mapping[str, Any]) -> str | None:
        return execution.get('t3_option')

    def observe_record(self, path: Path, session: str, worktree: str | None,
                       *, option_hint: str | None = None) -> dict[str, Any]:
        return observe_t3_record(path, session, worktree, option_hint=option_hint)

    def packet_reply(self, path: Path, session: str, attempt: str,
                     *, packet: str = '') -> tuple[bool, bool]:
        return packet_reply_t3(path, session, attempt, packet=packet)

    def collect_check(self, saved: dict[str, Any]) -> list[str]:
        # The T3 thread itself is the completion evidence: its turn must have settled and answered.
        thread = saved['t3']['thread']
        code, response = t3_show(saved, thread)
        placed = (response.get('thread')
                  if isinstance(response, dict) and isinstance(response.get('thread'), dict) else response)
        require(code == 0 and isinstance(placed, dict) and placed.get('threadId') == thread,
                f'T3 cannot confirm thread {thread} at collection: reconcile it and collect again')
        status = placed.get('status')
        require(status not in T3_UNSETTLED or not t3_asks(placed),
                f'T3 thread {thread} waits for an answer in the T3 app: answer it or decline the worker there; '
                "the choice is not the orchestrator's")
        require(status not in T3_UNSETTLED,
                f'T3 thread {thread} is still {status}; let its turn settle, then collect again')
        messages = response.get('messages') or []
        reply = next((m.get('text') for m in reversed(messages) if m.get('role') == 'assistant'), None)
        require(text(reply), f'T3 thread {thread} answered no reply; let the worker answer, then collect again')
        return [f't3 thread show --json {thread}: {status}; reply: {reply[:120]}']

    def is_working(self, saved: dict[str, Any], timeout: float = 0.5) -> bool:
        if not saved.get('t3'):
            return False
        _, state, _ = t3_state(saved, budget=timeout)
        return state == 'busy'

    def require_ended(self, saved: dict[str, Any], retire_cmd: str) -> None:
        thread = saved['t3']['thread']
        line, found, _ = t3_state(saved)
        require(found != 'silent', f'T3 cannot confirm whether thread {thread} is archived ({line}); record the '
                                   f'closure once it does, or retire the worker with {retire_cmd}')
        require(found == 'gone', f'T3 still lists thread {thread} ({line}), so its worker has not ended: retire it '
                                 f'with {retire_cmd}')

    def reap_check(self, saved: dict[str, Any], deadline: float, silent: set[str]) -> tuple[str, bool, str]:
        evidence, found, _ = t3_state(saved, min(LOOKUP_SECONDS, deadline - time.monotonic()))
        return evidence, found == 'gone', 'its T3 thread is gone'

    def retire(self, saved: dict[str, Any], state_file: Path, request: dict[str, Any], *,
               require_closable: Callable[[], None], recheck_closable: Callable[[], None],
               script_path: Path) -> tuple[list[str], str | list[str]]:
        # T3 Code has no CLI stop: the thread stays, so retirement records its idle state as the closure evidence.
        require_closable()
        evidence = request.get('evidence')
        require(isinstance(evidence, list) and evidence and all(text(x) for x in evidence),
                'T3 retirement requires evidence naming how the thread was confirmed idle (t3 thread show --json)')
        line, found, placed = t3_state(saved)
        require(found != 'silent', f'T3 cannot confirm thread {saved["t3"]["thread"]} for retirement ({line}); '
                                   'reconcile it and retire again')
        require(found not in ('busy', 'waiting'),
                f'T3 thread {saved["t3"]["thread"]} is {placed.get("status")}'
                + ("; it waits for an answer in the T3 app, which is the user's decision — answer it or decline "
                   'the worker there, then retire again' if found == 'waiting'
                   else '; let its turn settle, then retire again'))
        if found == 'gone':
            # Archived, which is T3's only release, or deleted by its user: nothing is left to release.
            line = f'{line} (no CLI stop)'
        elif t3_environment(saved):
            # Panel hygiene is archive, not delete (hosts/t3.md): a remote thread is archived through its
            # environment's MCP server, reversibly and with history kept. A failed archive refuses retirement
            # rather than recording closure evidence that would be false.
            code, archived = t3_mcp(saved, 't3_thread_organize',
                                    {'threadId': saved['t3']['thread'], 'action': 'archive'})
            if code != 0:
                detail = archived.get('error', {}).get('message') if isinstance(archived, dict) else archived
                raise ValueError(f'T3 cannot archive thread {saved["t3"]["thread"]} on environment '
                                 f'{t3_environment(saved)}: {detail or "the MCP server refused"}; '
                                 'reconcile it and retire again')
            line = (f't3 thread show --json {saved["t3"]["thread"]}: {placed.get("status")}, left idle and '
                    f'archived through environment {t3_environment(saved)} (no CLI stop)')
        else:
            # The t3 CLI cannot archive, so an orchestrator T3 Code hosts archives its worker thread with T3's own
            # tool first; outside T3 nothing here can, and the thread is left idle.
            require(not self.detect_session(os.environ),
                    f'T3 thread {saved["t3"]["thread"]} is not archived: archive it with t3_thread_organize '
                    '(action "archive"), then retire again')
            line = f't3 thread show --json {saved["t3"]["thread"]}: {placed.get("status")}, left idle (no CLI stop)'
        combined = [line, *evidence]
        return combined, combined
