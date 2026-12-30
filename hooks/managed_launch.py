#!/usr/bin/env python3
"""Require a checked managed batch before a worker launch receives its exact assignment packet, and claim it.

A launch is a native worker tool, T3's `delegate_task` or `t3_thread_launch`, or a shell `t3 thread start`. With no
argument it answers Claude's and Codex's PreToolUse, `antigravity` reads that host's payload, and `check` prints the
verdict as JSON for Pi and OpenCode.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
# Hooks run under the host's `python3`, which may lack jsonschema; re-exec the plugin venv when present.
_VENV_PYTHON = ROOT / '.venv/bin/python'
if __name__ == '__main__' and importlib.util.find_spec('jsonschema') is None and _VENV_PYTHON.is_file():
    if Path(sys.executable) != _VENV_PYTHON:
        os.execv(str(_VENV_PYTHON), [str(_VENV_PYTHON), '-B', *sys.argv])
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'hooks'))
import dispatch_state  # noqa: E402
import herdr_launch  # noqa: E402
import pr_body  # noqa: E402
import run_control  # noqa: E402
import transport_t3  # noqa: E402
import yield_gate  # noqa: E402

SHELL_TOOLS = ('Bash', 'bash', 'bg_run', 'shell', 'run_command')
T3_PROBE_TOOLS = ('delegate_task', 't3_thread_launch', 't3 thread start')  # Each may start with the startup probe.
# `t3 thread start` options without a value.
T3_SWITCHES = ('--generate-title', '--wait', '--json', '--help', '-h', '--version', '-v', '--wizard')


def thread_starts(command):
    """Yield (message, options) for each `t3 thread start <project> <message>` the command runs, `bash -c` included.
    Heredocs and command substitutions are not expanded, so a message must be written in the command itself."""
    for tokens, _ in pr_body.logical_lines(command):
        start = 0
        for index, token in enumerate(tokens + [';']):
            if token not in pr_body.SEPARATORS and index < len(tokens):
                continue
            words, start = herdr_launch.runs(tokens[start:index]), index + 1
            if words and Path(words[0]).name in herdr_launch.SHELLS:
                for at, word in enumerate(words[1:-1], 1):
                    if re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', word):
                        yield from thread_starts(words[at + 1])
                        break
                continue
            if not words or Path(words[0]).name != 't3' or words[1:3] != ['thread', 'start']:
                continue
            positional, options, rest = [], {}, iter(words[3:])
            for word in rest:
                flag, joined, value = word.partition('=')
                if not flag.startswith('-'):
                    positional.append(word)
                    continue
                if not joined:
                    value = True if flag in T3_SWITCHES else next(rest, '')
                options.setdefault(flag, []).append(value)
            if len(positional) > 1 and not {'--help', '-h'} & set(options):
                yield positional[1], options


def prompts(event):
    name = re.split(r'__|\.', event.get('tool_name', ''))[-1]
    data = event.get('tool_input') or {}
    if name in SHELL_TOOLS:
        command = data.get('command') or ''
        launches = [(message, 't3 thread start', options) for message, options in
                    (thread_starts(command) if 't3' in command else ())]
        return launches or None
    if name == 't3_thread_launch':
        return [(data.get('message', ''), name, data)]
    if name in ('Agent', 'Task'):
        return [(data.get('prompt', ''), name, data)]
    if name in ('spawn_agent', 'delegate_task'):
        return [(data.get('message', data.get('task', '')), name, data)]
    if name == 'followup_task':
        return [(data.get('message', ''), name, data)]
    if name == 'subagent' and (data.get('workflow') or data.get('task') is not None or data.get('tasks') is not None
                              or data.get('action') in ('dispatch', 'resume', 'parallel', 'chain')):
        if isinstance(data.get('tasks'), list):
            return [(task.get('task', ''), name, dict(data, **task)) for task in data['tasks']]
        return [(data.get('task', data.get('message', '')), name, data)]
    return None


def field(prompt, name):
    match = re.search(rf'^{name}:[ \t]*(.+)$', prompt, re.M)
    return match[1].strip() if match else None


def settings(name, data, execution, receipt):
    expected = execution['settings']
    runtime = execution.get('target_runtime') or execution['host']
    native = execution.get('native_dispatch')
    if name in T3_PROBE_TOOLS:
        dispatch_state.require(execution.get('executor_type') == 't3', 'T3 launch requires a selected T3 route')
        # Each T3 launch names its target, thinking options and separate worktree in its own shape.
        if name == 'delegate_task':
            target = data.get('target') or {}
            options = target.get('options') or {}
            arguments, isolated = ('model', 'providerInstanceId'), data.get('isolation') == 'worktree'
        elif name == 't3_thread_launch':
            target = data.get('modelSelection') or {}
            options = target.get('options') or {}
            arguments = ('model', 'instanceId')
            isolated = (data.get('workspaceStrategy') or {}).get('type') == 'worktree'
        else:
            target = {flag[2:]: values[-1] for flag, values in data.items()}
            options = dict(value.split('=', 1) for value in data.get('--option', []) if '=' in value)
            arguments, isolated = ('model', 'provider'), '--worktree' in data
        for setting, argument in zip(('model', 'provider'), arguments):
            dispatch_state.require(target.get(argument) == expected.get(setting),
                                   f'T3 {argument} differs from resolved settings')
        if 'effort' in expected:
            if isinstance(options, list):
                options = {row['id']: row['value'] for row in options}
            option = execution.get('t3_option') or transport_t3.t3_option(
                expected.get('provider'), runtime)
            dispatch_state.require(option and options.get(option) == expected['effort'],
                                   'T3 thinking differs from resolved settings')
        if dispatch_state.agent_defs.load()['agents'][execution['agent']]['writes'] != 'none':
            dispatch_state.require(isolated, 'T3 writers require worktree isolation')
        return
    actual_runtime = 'pi' if name == 'subagent' else 'claude' if name in ('Agent', 'Task') else 'codex'
    dispatch_state.require(native and runtime == actual_runtime, 'Native tool differs from selected executor/runtime')
    if name == 'subagent':
        model, effort = expected.get('model'), expected.get('effort')
        supplied = data.get('model')
        if model:
            wanted = model + (f':{effort}' if effort else '')
            dispatch_state.require(supplied == wanted, 'Pi model/thinking differs from resolved settings')
        elif effort:
            dispatch_state.require(isinstance(supplied, str) and supplied.endswith(f':{effort}')
                                   and supplied != f'inherit:{effort}', 'Pi thinking needs its verified native model')
        else:
            dispatch_state.require(supplied in (None, 'inherit'), 'Inherited Pi route cannot substitute a model')
        dispatch_state.require(data.get('cwd') and Path(data['cwd']).resolve() == Path(receipt['worktree'])
                               and data.get('worktree') is False, 'Pi must use the assigned worktree with worktree: false')
    else:
        profile = execution.get('native_profile') or {}
        using_profile = name in ('Agent', 'Task') and data.get('subagent_type') == profile.get('name') and profile.get('name')
        if not using_profile:
            dispatch_state.require('model' not in expected or data.get('model') == expected['model'],
                                   'Native model differs from resolved settings')
        if actual_runtime == 'codex':
            dispatch_state.require(data.get('reasoning_effort') == expected.get('effort')
                                   and ('model' in expected or 'model' not in data), 'Codex settings differ from resolved route')
            dispatch_state.require(not expected or data.get('fork_turns') == 'none', 'Explicit Codex settings need fresh context')


def check_event(event):
    tasks = prompts(event)
    if tasks is None:
        return
    session = event.get('session_id') or os.environ.get('CODEX_SESSION_ID') or os.environ.get('ZLOOP_SESSION')
    root = yield_gate.main_checkout(event.get('cwd') or os.getcwd())
    cards = []
    for path in run_control.cards(root) if root else []:
        if not run_control.location(path).exists():
            continue
        view = run_control.observed(path, errors='replace') or ''
        try:
            state = run_control.canonical(path)
        except (OSError, ValueError):
            if session in run_control.sessions(view):
                raise
            continue
        if session in run_control.sessions(state['card_text']) or session in run_control.sessions(view):
            run_control.read(path)
            cards.append(path.resolve())
    if not cards:
        return  # Unmanaged sessions and unrelated sessions keep their native behavior.
    dispatch_state.require(tasks, 'Managed launch has no assignment packets')
    launches, inputs = [], {}
    for task, name, data in tasks:
        dispatch_state.require(not data.get('workflow'),
            'Managed dispatch needs individual routed packets; workflow scripts hide their child launch inputs')
        dispatch_state.require(isinstance(task, str), 'Managed launch requires assignment text')
        card, execution_path = field(task, 'dispatch_card'), field(task, 'execution')
        dispatch_state.require(card and Path(card).resolve() in cards and execution_path and Path(execution_path).is_absolute(),
            'Managed worker needs dispatch_card: and execution: in its routed assignment packet; '
            'complete agent_models.py --dispatch-card and dispatch_state.py plan first')
        execution = json.loads(Path(execution_path).read_text())
        receipt = execution.get('dispatch') or {}
        packet = receipt.get('packet')
        probe = name in T3_PROBE_TOOLS and task.strip() == dispatch_state.startup_probe(card, execution_path, receipt)
        dispatch_state.require(packet and (probe or task.strip() == Path(packet).read_text().strip()),
                               'Launch must send the exact routed assignment packet')
        settings(name, data, execution, receipt)
        launches.append((Path(card).resolve(), receipt['attempt'], execution, packet, receipt['worktree']))
        inputs[(Path(card).resolve(), receipt['attempt'])] = name, data
    dispatch_state.require(len({(row[0], row[1]) for row in launches}) == len(launches),
                           'A native batch cannot launch an attempt twice')
    call = event.get('tool_use_id') or event.get('tool_call_id')
    dispatch_state.require(call, 'Managed launch needs the native tool call ID to prevent duplicate children')
    for card in dict.fromkeys(row[0] for row in launches):
        with dispatch_state.state_files.locked(card):
            # Check the whole native batch before claiming any member, so a rejected sibling consumes nothing.
            selected = [row for row in launches if row[0] == card]
            control = dispatch_state.managed(card)
            saved = dispatch_state.read(card, control)
            tickets = dispatch_state.launch_tickets(card, saved, [row[1] for row in selected])
            claims = {}
            for row in selected:
                item = dispatch_state.checked(*row, tickets=tickets)
                name, data = inputs[(row[0], row[1])]
                if len(saved['batch']['launch']) > 1:
                    background = (data.get('async') is not False if name == 'subagent' else
                                  data.get('run_in_background') is True if name in ('Agent', 'Task') else
                                  '--wait' not in data if name == 't3 thread start' else
                                  data.get('mode') != 'wait')
                    dispatch_state.require(background, 'Selected independent siblings require background launch calls')
                claims[row[1]] = dispatch_state.claim_receipt(saved, row[1], item, row[2], call)
                dispatch_state.require(row[1] not in {r['attempt'] for r in dispatch_state.snapshot(card)['rows']},
                                       'Attempt already registered; reconcile rather than relaunch')
            saved['claims'].update(claims)
            dispatch_state.save(card, saved)


def antigravity(payload):
    """Antigravity's PreToolUse payload as the other hosts' event. It reaches an MCP tool through `call_mcp_tool`, or
    as `mcp_<server>_<tool>` when the server is eager, and its shell is `run_command` with `CommandLine`."""
    call = payload.get('toolCall') or {}
    name, data = call.get('name', ''), call.get('args') or {}
    if name == 'call_mcp_tool':
        name, data = data.get('ToolName', ''), data.get('Arguments') or {}
        data = json.loads(data) if isinstance(data, str) else data
    elif name == 'run_command':
        data = dict(command=data.get('CommandLine'))
    else:
        eager = re.fullmatch(r'mcp_.+?_(delegate_task|t3_thread_launch)', name)
        name = eager[1] if eager else name
    session, step = payload.get('conversationId'), payload.get('stepIdx')
    return dict(tool_name=name, tool_input=data, session_id=session,
                cwd=payload.get('cwd') or next(iter(payload.get('workspacePaths') or []), None),
                tool_use_id=call.get('id') or (f'{session}-{step}' if step is not None else None))


def main():
    host = sys.argv[1:]
    try:
        event = json.load(sys.stdin)
        check_event(antigravity(event) if host == ['antigravity'] else event)
        result = {'block': False}
    except Exception as error:
        result = {'block': True, 'reason': f'Managed dispatch: {error}'}
    if host == ['check']:
        print(json.dumps(result))
    elif host == ['antigravity']:
        print(json.dumps({'decision': 'deny', 'reason': result['reason']} if result['block'] else {}))
    elif result['block']:
        print(json.dumps({'hookSpecificOutput': dict(hookEventName='PreToolUse', permissionDecision='deny',
                                                    permissionDecisionReason=result['reason'])}))


if __name__ == '__main__':
    main()
