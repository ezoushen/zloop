#!/usr/bin/env python3
"""Resolve worker choices; session state is written only by explicit save/reset options."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import subprocess
import sys
import time
import agent_defs
import allowance
import capacity
import decisions
import dispatch_state
import front_matter
import journal_store
import native_settings
import outcomes
from executor_config import (read_executors, read_session, reset_session, save_session, session_path,
                             validate_schema, validate_settings)

from decisions import systemone_request


ROOT = Path(__file__).resolve().parents[1]
WORKER_RUNTIMES = ('claude', 'codex', 'pi', 'opencode')
HOSTS = tuple(native_settings.HOST_SESSIONS)
OPENCODE_NATIVE_REFUSAL = ('native OpenCode dispatch is not supported; use the Herdr route '
                           'in hosts/opencode/workers.md (top-level workers)')
# Herdr is zloop's built-in worker provider: in a Herdr session each supported worker runtime is reachable, and a host
# whose own delegation would come from a third-party extension (Pi) prefers it. Its procedure is hosts/herdr.md. T3 Code
# is the other built-in provider, selected explicitly in `transports` or a direct T3 model binding; its procedure is
# hosts/t3.md.
BUILT_IN_GUIDES = {'herdr': 'hosts/herdr.md', 't3': 'hosts/t3.md'}
EXTENSION_DELEGATION = ('pi',)
DEFINITIONS = agent_defs.load()
AGENTS = tuple(sorted(DEFINITIONS['agents']))
JOBS = DEFINITIONS['jobs']
DEFAULT_ROUTER = {'type': 'host'}
ALLOWANCE_KEYS = {'claudeAgent': 'claude'}


def check_thinking(policy, value):
    thinking = policy.get('thinking')
    if not isinstance(thinking, dict):
        raise ValueError('model binding does not configure thinking overrides')
    if value not in thinking['allowed']:
        raise ValueError(f'thinking {value!r} is outside allowed {thinking["allowed"]}')


QUALITY_SIGNALS = {'review_defects': 'review defects', 'repair_rounds': 'repair rounds',
                   'reverts': 'reverts', 'owner_defects': 'owner-found defects'}


def state_prefix(agent, job):
    """The decision state's first lines, which outcome history and the outcome ledger read back."""
    return f'Agent: {agent}\nJob: {job}\n'


def outcome_history(trace, agent, job):
    """Summarize earlier worker outcomes in this journal: per actual model/effort for the agent's job, plus gaps."""
    path = Path(trace['path']) if trace else None
    if path is None or not path.is_file():
        return [], 0
    rows = journal_store.read(path)
    latest = {}
    for row in rows:
        if row['event'] in ('execution', 'outcome'):
            latest.setdefault(row['decision_id'], {})[row['event']] = row
    counts, signals, missing = {}, {}, 0
    for row in rows:
        if row['event'] != 'decision' or row['request'].get('family') != 'worker-selection':
            continue
        if row.get('assignment') == trace.get('assignment'):
            continue
        events = latest.get(row['decision_id'], {})
        if 'outcome' not in events:
            missing += 1
        if not row['request'].get('state', '').startswith(state_prefix(agent, job)) or 'execution' not in events:
            continue
        observed = events['execution'].get('observed') or {}
        key = ' '.join(str(observed[k]) for k in ('model', 'effort') if observed.get(k))
        status = events.get('outcome', {}).get('status', 'no outcome')
        counts.setdefault(key, {}).setdefault(status, 0)
        counts[key][status] += 1
        # Quality signals attributed after acceptance; elapsed time is not one.
        for metric, value in events.get('outcome', {}).get('metrics', {}).items():
            if metric in QUALITY_SIGNALS:
                signals.setdefault(key, {}).setdefault(metric, 0)
                signals[key][metric] += value
    lines = []
    for key, statuses in sorted(counts.items()):
        quality = [f'{QUALITY_SIGNALS[metric]}: {value:g}' for metric, value in signals.get(key, {}).items() if value]
        lines.append(f'- {key}: ' + ', '.join(f'{n} {status}' for status, n in sorted(statuses.items()))
                     + ('; ' + ', '.join(quality) if quality else ''))
    return lines, missing


def recorded_state(trace):
    """The request state of this assignment's earlier worker-selection decision, if any."""
    path = Path(trace['path']) if trace else None
    if path is None or not path.is_file():
        return None
    for row in journal_store.read(path):
        if (row['event'] == 'decision' and row['request'].get('family') == 'worker-selection'
                and all(row.get(key) == trace.get(key) for key in ('repo', 'session', 'assignment'))):
            return row['request'].get('state', '')
    return None


def decision_levels(instance, name, task, eligible_thinking):
    """Thinking choices that remain for a candidate under the task and runtime preflight."""
    policy = instance['models']
    if 'model' in task and task['model'] != policy.get('model'):
        return []
    thinking = policy.get('thinking')
    levels = thinking['allowed'] if isinstance(thinking, dict) else [None]
    if 'effort' in task:
        try:
            check_thinking(policy, task['effort'])
        except ValueError:
            return []
        levels = [task['effort']]
    if name in (eligible_thinking or {}):
        levels = [level for level in levels if level in eligible_thinking[name]]
    return levels


def decision_model_selection(router, candidates, definitions, agent, job, host, assignment, task, *, decision_policy=None, context=None, eligible_thinking=None, trace=None, excluded=None, failure=None, transport=None):
    """Score permitted model/effort pairs together; the service never supplies launch settings."""
    if not isinstance(assignment, str) or not assignment.strip() or len(assignment) > 16000:
        raise ValueError('Decision model requires a nonempty assignment of at most 16000 characters')
    if not decision_policy or 'backend' not in decision_policy:
        raise ValueError('Decision-model router requires decisions.backend configuration')
    options, criteria = {}, {}
    for name, instance in candidates.items():
        for level in decision_levels(instance, name, task, eligible_thinking):
            policy = instance.get('models', {})
            key = f'option_{len(options)}'
            options[key] = {'candidate': name, **({'thinking': level} if level is not None else {})}
            route = definitions.get(name, {})
            criteria[key] = json.dumps({
                **options[key], 'model': policy['model'],
                'runtime': route.get('target_runtime', 'executor-defined'),
                'route': route.get('executor_context', instance['executor']['type']),
                'task_fit': instance.get('description', 'No task-fit description configured.')})
    if not options:
        raise ValueError('No permitted model/thinking pairs remain for the explicit task settings')
    if len(options) > 254:
        raise ValueError('System One permits at most 254 worker options plus abstention; narrow the eligible pool')
    if len(options) == 1:
        # Nothing to choose: settle without inference and keep the phase accounted for.
        reason = 'Only one permitted model/thinking option remains.'
        record = {'status': 'skipped', 'family': 'worker-selection', 'choice': None, 'warnings': [],
                  'skip_reason': 'settled', 'reason': reason}
        if trace is not None:
            record = decisions.checkpoint(decision_policy, 'worker-selection', None, context=context, trace=trace,
                                          skip='settled', reason=reason,
                                          evidence=['agent-models:option_0 ' + criteria['option_0']])
        record['proposer'] = 'resolver'
        record['options'] = options
        return dict(options['option_0'], reason=reason), record
    instructions = ('Choose one worker and thinking setting to complete the assignment efficiently. '
                    'Use the supplied task-fit descriptions and evidence, considering correctness, '
                    'repair/review cost and runtime startup. Honor the assignment\'s user priorities, '
                    'including remaining allowance and optional work. For well-understood work with '
                    'reliable failure checks, prefer the lightest adequate pair. Do not infer subscription '
                    'credits from token counts or treat synthetic scores as measured completion quality. '
                    'Avoid guessing model capabilities. '
                    'Abstain if the evidence is insufficient.')
    history, missing = outcome_history(trace, agent, job)
    heading = f'Earlier {agent} {job} outcomes in this journal (actual model and effort):\n'
    history = heading + '\n'.join(history) + '\n' if history else ''
    previous = recorded_state(trace)
    if previous is not None:
        # A resume reuses the history its decision first saw, so the checkpoint key stays stable.
        history = previous[previous.index(heading):previous.index('Assignment:\n')] if heading in previous else ''
    state = state_prefix(agent, job) + f'Caller: {host}\n'
    if failure:
        # Before the history, which a resume reuses from the first request.
        state += f'Earlier attempt failed: {failure}\n'
    if excluded:
        state += 'Configured candidates excluded by the host:\n' + ''.join(
            f'- {name}: {reason}\n' for name, reason in excluded.items())
    state += history
    request = {'family': 'worker-selection',
               'state': state + f'Assignment:\n{assignment}',
               'instruction': instructions, 'options': criteria}
    if trace is None:
        record = decisions.decide(decision_policy, request, context=context, transport=transport or systemone_request)
    else:
        record = decisions.checkpoint(decision_policy, 'worker-selection', request, context=context,
                                      transport=transport or systemone_request, trace=trace)
    record['options'] = options
    if missing:
        record.setdefault('warnings', []).append({'code': 'missing_outcomes', 'message': (
            f'{missing} earlier worker decision(s) in this journal have no outcome; record them with '
            'decision_journal.py outcome when their work is accepted or rejected.')})
    if record['status'] != 'recommended':
        return None, record
    return dict(options[record['choice']],
                reason=f'System One selected {record["choice"]} using {record["model"]}.'), record


# Shadow scoring: what a worker spends, as a weight against its chance of acceptance. A subscription's
# weight rises with its provider's allowance pressure; an unknown reading keeps the base weight.
COSTS = {'subscription': 1.0, 'free': 0.0, 'local': 0.0}
COST_WEIGHT = 0.15
PRESSURE_WEIGHTS = {'normal': COST_WEIGHT, 'elevated': 0.4, 'critical': 1.0}


def allowance_levels():
    """Each subscription provider's pressure level; a reader failure leaves every provider unknown."""
    try:
        readings = allowance.status(allowance.codex_sessions(), time.time(), persist=False)['providers']  # Routing stays read-only.
        return {name: value['level'] for name, value in readings.items()}
    except (OSError, ValueError, KeyError) as error:
        return {'error': str(error)}


CRITICAL = ('{provider} allowance is critical; a subscription candidate on it is excluded unless a configuration '
            'layer sets include_critical_allowance')
TRAINING = 'Model trains on prompts; this repository does not allow training endpoints (allow_training)'


def shadow_selection(names, catalog, agent, job, seed, levels=None):
    """What a cost-aware policy would choose: per candidate, a Thompson sample of its acceptance rate in this
    agent's recorded outcomes for this job, less the cost weight for subscription spend (an undeclared cost counts as subscription). It never changes the route."""
    try:
        counts = outcomes.summary(agent, job).get(agent, {}).get(job, {})
    except (OSError, ValueError, sqlite3.Error) as error:
        return {'status': 'unavailable', 'error': str(error)}
    scored = {}
    for name in names:
        definition = catalog[name][0] if name in catalog else {}
        # Attempts registered without a candidate name are known by their model ID.
        known = {name} | {binding['id'] for binding in definition.get('bindings', ())}
        successes = sum(counts.get(key, {}).get('successes', 0) for key in known)
        failures = sum(counts.get(key, {}).get('failures', 0) for key in known)
        cost = definition.get('cost')
        draw = random.Random(f'{seed}|{name}').betavariate(1 + successes, 1 + failures)
        scored[name] = {'cost': cost or 'unknown', 'successes': successes, 'failures': failures,
                        'mean': round((1 + successes) / (2 + successes + failures), 3), 'sample': round(draw, 3),
                        'utility': round(draw - weight(names[name], levels or {}) * COSTS.get(cost, 1.0), 3)}
    choice = max(scored, key=lambda name: scored[name]['utility']) if scored else None
    try:
        quality = outcomes.quality_report(agent, job)
    except (OSError, ValueError, sqlite3.Error) as error:
        quality = {'status': 'unavailable', 'error': str(error)}
    return {'policy': 'thompson-cost-v1', 'cost_weight': COST_WEIGHT, 'allowance': levels or {},
            'candidates': scored, 'choice': choice, 'quality_history': quality}


def backend_unavailable(backend, backends, *, offline=False, require_url=None):
    """Why a model's local backend cannot take a worker now (no free slot, unhealthy, short of memory), or None.
    In offline mode the HTTP check is skipped."""
    if backend not in backends:
        return None
    config = backends[backend]
    try:
        held = capacity.in_use(backend)
        slots = config['slots']
        if held >= slots:
            return f'Backend {backend} is at capacity ({held}/{slots})'
        capacity.check(backend, dict(config, health=None) if offline else config, require_url=require_url)
    except ValueError as error:
        return str(error)
    except (OSError, sqlite3.Error):
        return None  # The lease is still checked when the worker registers.
    return None


def allowance_refusal(unavailable):
    """Refuse a job left with no eligible candidate when an allowance exclusion was among the reasons."""
    reasons = {name: reason for name, reason in unavailable.items() if reason.endswith('include_critical_allowance')}
    if reasons:
        raise ValueError('No eligible candidates remain; allowance exclusion: ' + '; '.join(
            f'{name}: {reason}' for name, reason in reasons.items()))


def weight(runtime, levels):
    return PRESSURE_WEIGHTS.get(levels.get(ALLOWANCE_KEYS.get(runtime, runtime)), COST_WEIGHT)


def select_candidate(pool, candidate, recommendation, eligible_candidates, task,
                     *, overrides=None, configured_candidates=None):
    """Validate a recommendation, profile override or pin; never infer runtime support from model names."""
    candidates = pool['candidates']
    eligible = list(candidates) if eligible_candidates is None else eligible_candidates
    if (not isinstance(eligible, list) or any(not isinstance(name, str) or name not in candidates
                                              for name in eligible) or len(set(eligible)) != len(eligible)):
        raise ValueError('eligible candidates must be a unique list of configured candidate IDs')
    info = {'eligible_candidates': eligible}
    pinned = candidate is not None
    thinking = None
    if not eligible:
        if pinned:
            raise ValueError(f'candidate {candidate!r} is not eligible; explicit choice prevents fallback')
        raise ValueError('No eligible candidates remain; configured alternatives are exhausted')
    if candidate is not None:
        source, reason = 'user', 'Explicit candidate choice.'
        if candidate not in eligible:
            raise ValueError(f'candidate {candidate!r} is not eligible; explicit choice prevents fallback')
    elif recommendation is not None:
        try:
            if isinstance(recommendation, str):
                recommendation = json.loads(recommendation)
            validate_schema(recommendation, 'selection', 'selection.schema.json')
            if recommendation['candidate'] is not None:
                if recommendation['candidate'] not in eligible:
                    raise ValueError('recommended candidate is not eligible')
        except ValueError as error:
            if (isinstance(recommendation, dict) and isinstance(recommendation.get('candidate'), str)
                    and recommendation['candidate'] in (configured_candidates or candidates)
                    and recommendation['candidate'] not in eligible and not pool.get('fallback', True)):
                raise ValueError('Selected candidate is not eligible; policy prevents fallback') from error
            info['selection_error'] = str(error)
            return None, None, dict(info, status='selection_required')
        else:
            if recommendation['candidate'] is None:
                raise ValueError('No suitable candidate: ' + recommendation['reason'])
            candidate, source, reason = recommendation['candidate'], 'selector', recommendation['reason']
            thinking = recommendation.get('thinking')
    else:
        source, reason = 'sole-candidate', 'Only one eligible candidate remains.'
    override = dict(overrides or {}) if not pinned else {}
    if 'candidate' in override:
        preferred = override['candidate']
        if preferred not in eligible:
            if not pool.get('fallback', True):
                raise ValueError(f'profile candidate {preferred!r} is not eligible; policy prevents fallback')
            info['fallback_from'] = preferred
            override = {}
            if candidate is None:
                return None, None, dict(info, status='selection_required')
        else:
            candidate, source, reason = preferred, 'profile', 'Configured profile choice.'
    if candidate is None:
        if len(eligible) != 1:
            return None, None, dict(info, status='selection_required')
        candidate = eligible[0]
    if 'thinking' in override:
        thinking = override['thinking']
        info['profile_thinking'] = thinking
    instance = candidates[candidate]
    policy = instance['models']
    if thinking is not None and 'effort' not in task:
        try:
            check_thinking(policy, thinking)
        except ValueError as error:
            return None, None, dict(info, status='selection_required', selection_error=str(error))
        if thinking == (policy.get('thinking') or {}).get('default'):
            thinking = None
    else:
        thinking = None
    if 'model' in task and task['model'] != policy.get('model'):
        raise ValueError('task model conflicts with candidate; select a candidate')
    info.update(candidate=candidate, selection_source=source, selection_reason=reason)
    return instance, thinking, info


def expand_model(name, catalog, transports, host, target_runtime=None, target_provider=None):
    """Resolve a model's ordered bindings and launch transport available to this caller."""
    if name not in catalog:
        raise ValueError(f'Unknown model definition {name!r}')
    definition, source = catalog[name]
    model_thinking = definition.get('thinking')
    indexed = list(enumerate(definition['bindings']))
    ordered = ([pair for pair in indexed if pair[1].get('runtime') == host]
               + [pair for pair in indexed if pair[1].get('runtime') != host])
    if target_runtime is not None:
        ordered = [pair for pair in ordered if pair[1].get('runtime') == target_runtime]
    opencode_blocked = opencode_t3_blocked = False
    for index, binding in ordered:
        effective_thinking = binding['thinking'] if 'thinking' in binding else model_thinking
        thinking_source = f'{source}.bindings[{index}].thinking' if 'thinking' in binding else f'{source}.thinking'
        binding_source = f'{source}.bindings[{index}]'
        models_policy = {'model': binding['id'],
                         **({'thinking': effective_thinking} if effective_thinking is not None else {})}
        if binding.get('transport') == 't3':
            provider = binding['provider']
            if target_provider is not None and provider != target_provider:
                continue
            if native_settings.opencode_provider(provider):
                opencode_t3_blocked = True
                continue
            t3_opt = binding.get('thinking_option') or native_settings.t3_option(provider)
            executor = {'type': 't3', **({'environment': binding['environment']} if binding.get('environment') else {})}
            instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
            return instance, {'executor_context': 't3', 'target_runtime': provider,
                              't3_provider': provider, **({'t3_option': t3_opt} if t3_opt else {}),
                              'model_definition_source': source, 'model_binding_source': binding_source,
                              'thinking_source': thinking_source, 'executor_source': binding_source}
        runtime = binding['runtime']
        if runtime == 'opencode' and target_provider is None and host == 'opencode':
            opencode_blocked = True
        default_transports = [] if runtime == 'opencode' else ['subagent']
        raw_list, transport_source = transports.get(runtime, (default_transports, 'built-in'))
        entries = [(dict(type=entry) if isinstance(entry, str) else dict(entry), transport_source)
                   for entry in raw_list]
        if os.environ.get('HERDR_ENV') == '1' and not any(entry['type'] == 'herdr' for entry, _ in entries):
            if host in EXTENSION_DELEGATION and runtime == host and transport_source == 'built-in':
                entries.insert(0, ({'type': 'herdr'}, 'built-in'))
            else:
                entries.append(({'type': 'herdr'}, 'built-in'))
        for entry, entry_source in entries:
            kind = entry['type']
            if (host == 'antigravity' or target_provider is not None) and kind != 't3':
                continue
            if kind == 'subagent':
                if runtime == 'opencode':
                    opencode_blocked = True
                    continue
                agent_name = entry.get('agent')
                if agent_name:
                    allowed_callers = entry.get('callers') or (runtime,)
                    if host not in allowed_callers:
                        continue
                    executor = {'type': 'subagent', 'config': {'agent': agent_name}}
                else:
                    if host != runtime:
                        continue
                    executor = {'type': 'subagent'}
                context = host
                metadata = {}
            elif kind == 'herdr':
                if os.environ.get('HERDR_ENV') != '1':
                    continue
                executor = {'type': 'herdr'}
                context = 'herdr'
                metadata = {}
            else:  # t3
                provider = entry.get('provider') or native_settings.DEFAULT_T3_PROVIDERS[runtime]
                if target_provider is not None and provider != target_provider:
                    continue
                if runtime == 'opencode' or native_settings.opencode_provider(provider):
                    opencode_t3_blocked = True
                    continue
                t3_opt = entry.get('thinking_option') or native_settings.t3_option(provider, runtime)
                executor = {'type': 't3',
                            **({'environment': entry['environment']} if entry.get('environment') else {})}
                context = 't3'
                metadata = {'t3_provider': provider, **({'t3_option': t3_opt} if t3_opt else {})}
            instance = {'executor': executor, 'description': definition['description'], 'models': models_policy}
            return instance, {'executor_context': context, 'target_runtime': runtime,
                              'model_definition_source': source, 'model_binding_source': binding_source,
                              'thinking_source': thinking_source, 'executor_source': entry_source, **metadata}
    if opencode_t3_blocked:
        return None, native_settings.OPENCODE_T3_REFUSAL
    if opencode_blocked:
        return None, OPENCODE_NATIVE_REFUSAL
    return None, f'No configured route from {host!r} for model {name!r} in this environment'


class NoRoute(ValueError):
    """The one refusal, by its exit status, under which a review may be local: no reachable runtime."""
    exit_status = 3

    def __init__(self, message, *, pin=None):
        super().__init__(message)
        self.pin = pin


def review_worktree(repo, reports):
    """The review's own worktree: .worktrees/review-<workstream>, or review-<id> for a standalone review's reports."""
    reports = Path(reports)
    return Path(repo) / '.worktrees' / f"review-{reports.parent.name if reports.name == 'reports' else reports.name}"


def route_argv(repo, host, reports):
    """The command asking the router for `host`'s diff-review, on the plugin's python, which has jsonschema; it names
    the review's worktree, which a reviewer that starts its own process needs for its launch controls."""
    python = Path(__file__).resolve().parents[1] / '.venv/bin/python'
    return [str(python) if python.is_file() else sys.executable, str(Path(__file__).resolve()), '--repo', str(repo),
            '--host', host, '--job', 'diff-review', '--worktree', str(review_worktree(repo, reports)),
            '--reports', str(reports)]


def ask_route(repo, host, reports, timeout, cwd=None):
    """What the router says of `host`'s diff-review: {'status': 'resolved' | 'selection_required', 'result'} or {'status':
    'no_route', 'reason'}; any other failure raises ValueError, a router silent past `timeout` s TimeoutExpired."""
    routed = subprocess.run(route_argv(repo, host, reports), cwd=cwd, capture_output=True, text=True, timeout=timeout)
    reason = routed.stderr.strip() or routed.stdout.strip() or f'agent_models.py exited {routed.returncode}'
    if routed.returncode == NoRoute.exit_status:
        return {'status': 'no_route', 'reason': reason}
    if routed.returncode:
        raise ValueError(reason)
    result = json.loads(routed.stdout)
    return {'status': result.get('status', 'resolved'), 'result': result}


def profile_entry(profile, agent, job, pool_candidates=None):
    """A routing profile's overrides for this job, or else for its agent. When the job has its own pool,
    an agent-level override applies only where its candidate belongs to that pool."""
    if job in profile:
        return profile[job]
    entry = profile.get(agent, {})
    if pool_candidates is None:
        return entry
    if 'candidate' in entry and entry['candidate'] not in pool_candidates:
        return {}
    return entry


def resolve_execution(repo, user_executors, host, agent, task, config_profile=None,
                      adaptive_thinking=None, *, job=None, session_id=None, candidate=None, selection=None,
                      eligible_candidates=None, list_candidates=False, target_runtime=None, target_provider=None,
                      assignment=None, eligible_thinking=None, journal=None, assignment_id=None,
                      excluded_candidates=None, after_failure=None, worktree=None, reports=None, offline=False,
                      deny_hosts=()):
    if job is not None:
        if job not in JOBS:
            raise ValueError(f'Unknown job {job!r}; jobs: {", ".join(sorted(JOBS))}')
        if JOBS[job]['agent'] != agent:
            raise ValueError(f'Job {job!r} is done by {JOBS[job]["agent"]}, not {agent}')
    layers = [(path, read_executors(path))
              for path in (user_executors, repo / '.zloop/executors.json')]
    session_id = session_id if session_id is not None else os.environ.get('ZLOOP_SESSION') or None
    trace = journal_store.trace_config(journal, repo, assignment_id, session_id)
    session = {}
    if session_id is not None:
        path = session_path(repo, session_id)
        layers.append((path, read_session(repo, session_id)))
        session = {'session': {'id': session_id, 'repo': str(repo.resolve()), 'path': str(path)}}
    profiles = {name: (value, f'{path}:profiles.{name}')
                for path, data in layers for name, value in data.get('profiles', {}).items()}
    router, router_source = DEFAULT_ROUTER, 'built-in'
    for path, data in layers:
        if 'router' in data:
            router, router_source = data['router'], f'{path}:router'
    decision_policy = decisions.effective_policy(layers, router)
    decision_context = decisions.decision_context(layers)
    profile = config_profile if config_profile is not None else os.environ.get('ZLOOP_PROFILE') or None
    if profile is not None:
        router = {'type': 'profile', 'profile': profile}
        router_source = 'argument' if config_profile is not None else 'environment'
    profile = router.get('profile')
    for name in (profile, router.get('fallback_profile')):
        if name is not None and name not in profiles:
            raise ValueError(f'Unknown routing profile {name!r}; define it in executors.json')
    overrides = profile_entry(profiles[profile][0], agent, job) if profile is not None else {}
    metadata = {'config_profile': profile, 'profile_source': profiles[profile][1] if profile else None,
                'router': router, 'router_source': router_source, 'profile_overrides': overrides,
                'decision_policy': decision_policy, **session}
    offline = offline or list_candidates or os.environ.get('ZLOOP_NO_NETWORK') == '1'
    if offline:
        metadata['availability'] = 'unchecked'
    require_url = dispatch_state.destination_check(deny_hosts)
    catalog = {name: (definition, f'{path}:models.{name}')
               for path, data in layers for name, definition in data.get('models', {}).items()}
    transports = {name: (entries, f'{path}:transports.{name}')
                  for path, data in layers for name, entries in data.get('transports', {}).items()}
    allow_training, include_critical, backends, checked = False, False, {}, {}
    for _, data in layers:
        allow_training = data.get('allow_training', allow_training)
        include_critical = data.get('include_critical_allowance', include_critical)
        backends.update(data.get('capacity', {}))
    pressure = {} if include_critical else allowance_levels()

    def check_backend(backend):
        if backend not in checked:
            checked[backend] = backend_unavailable(backend, backends, offline=offline,
                                                   require_url=require_url)
        return checked[backend]

    def route_decision(backend, payload):
        if offline:
            raise OSError('Decision backend availability is unchecked in offline routing')
        if require_url is not None:
            require_url(backend['endpoint'])
        return systemone_request(backend, payload)

    def mandate_exclusion(backend):
        health = backends.get(backend, {}).get('health')
        if require_url is not None and health:
            try:
                require_url(health)
            except ValueError as error:
                return str(error)
        return None

    def spent(name, runtime):
        # A subscription model, or one that declares no cost, spends an allowance; free and local ones do not. A model names the reading it
        # spends (`allowance`), else its worker runtime/provider does.
        definition = catalog[name][0]
        key = definition.get('allowance', ALLOWANCE_KEYS.get(runtime, runtime))
        return pressure.get(key) == 'critical' and COSTS.get(definition.get('cost'), 1.0) > 0

    def critical(name, runtime):
        key = catalog[name][0].get('allowance', ALLOWANCE_KEYS.get(runtime, runtime))
        return CRITICAL.format(provider=key)

    instance, source, explicit_found = None, None, False
    # Layers run user -> project -> session; within one layer a job's entry wins over its agent's.
    for path, data in layers:
        if job in data.get('jobs', {}):
            instance, source, explicit_found = data['jobs'][job], f'{path}:jobs.{job}', True
        elif agent in data.get('agents', {}):
            instance, source, explicit_found = data['agents'][agent], f'{path}:agents.{agent}', True
    if not explicit_found:
        if job is not None and any(job in (defn.get('roles') or ()) for defn, _ in catalog.values()):
            role_candidates = [name for name, (defn, _) in catalog.items() if job in (defn.get('roles') or ())]
            role_source = f'models.roles.{job}'
        else:
            role_candidates = [name for name, (defn, _) in catalog.items() if agent in (defn.get('roles') or ())]
            role_source = f'models.roles.{agent}'
        if role_candidates:
            instance, source = {'candidates': role_candidates}, role_source
    pooled = instance is not None and 'candidates' in instance
    configured_candidates = list(instance['candidates']) if pooled else []
    job_pool = configured_candidates if (pooled and (':jobs.' in (source or '') or source == f'models.roles.{job}')) else None
    if profile is not None and job_pool is not None:
        overrides = metadata['profile_overrides'] = profile_entry(profiles[profile][0], agent, job, job_pool)
    definitions = {}
    if target_runtime is not None and target_runtime not in WORKER_RUNTIMES:
        raise ValueError(f'Unknown target runtime {target_runtime!r}')
    if (target_runtime is not None or target_provider is not None) and instance is None:
        raise ValueError('An explicit target runtime or provider requires a configured model or pool')
    if pooled:
        if eligible_candidates is not None and (
                not isinstance(eligible_candidates, list)
                or any(not isinstance(name, str) or name not in configured_candidates for name in eligible_candidates)
                or len(set(eligible_candidates)) != len(eligible_candidates)):
            raise ValueError('eligible candidates must be a unique list of configured candidate IDs')
        if isinstance(excluded_candidates, dict):
            both = [name for name in eligible_candidates or [] if name in excluded_candidates]
            if both:
                raise ValueError('candidates cannot be both eligible and excluded: ' + ', '.join(both))
            if eligible_candidates is None:
                eligible_candidates = [name for name in configured_candidates if name not in excluded_candidates]
        if 'candidate' in overrides:
            name = overrides['candidate']
            if name not in configured_candidates:
                raise ValueError(f'Profile candidate {name!r} is outside the pool at {source}')
            if name not in catalog:
                raise ValueError(f'Unknown model definition {name!r}')
            if 'thinking' in overrides:
                probe, _ = expand_model(name, catalog, transports, host, target_runtime, target_provider)
                if probe is not None:
                    check_thinking(probe['models'], overrides['thinking'])
                else:
                    check_thinking(catalog[name][0], overrides['thinking'])
        expanded, unavailable = {}, {}
        for name in configured_candidates:
            if name in catalog and catalog[name][0].get('data') == 'trains' and not allow_training:
                unavailable[name] = TRAINING
                continue
            resolved, detail = expand_model(name, catalog, transports, host, target_runtime, target_provider)
            if resolved is None:
                unavailable[name] = detail
            elif spent(name, detail['target_runtime']):
                unavailable[name] = critical(name, detail['target_runtime'])
            else:
                backend = catalog[name][0].get('backend')
                if blocked := mandate_exclusion(backend):
                    unavailable[name] = blocked
                    continue
                if list_candidates and (full := check_backend(backend)):
                    unavailable[name] = full
                    continue
                expanded[name], definitions[name] = resolved, detail
                if backend in backends:
                    # The lifecycle takes this backend's lease when the worker registers.
                    definitions[name].update(backend=backend, capacity=backends[backend])
        metadata['unavailable_candidates'] = unavailable
        metadata['candidate_routes'] = definitions
        instance = dict(instance, candidates=expanded)
    elif instance is not None and 'model' in instance:
        name = instance['model']
        if name in catalog and catalog[name][0].get('data') == 'trains' and not allow_training:
            raise ValueError(f'Model {name!r}: {TRAINING}')
        resolved, detail = expand_model(name, catalog, transports, host, target_runtime, target_provider)
        if resolved is None:
            raise NoRoute(f'Model {name!r}: {detail}', pin=name)
        if spent(name, detail['target_runtime']):
            raise ValueError(f'Model {name!r}: {critical(name, detail["target_runtime"])}')
        instance = resolved
        metadata.update(detail)
        backend = catalog[name][0].get('backend')
        if backend in backends:
            if blocked := mandate_exclusion(backend):
                raise ValueError(f'Model {name!r}: {blocked}')
            metadata.update(backend=backend, capacity=backends[backend])
    if eligible_thinking is not None:
        if not pooled or not isinstance(eligible_thinking, dict):
            raise ValueError('eligible thinking requires a candidate pool and a JSON candidate-to-levels object')
        for name, levels in eligible_thinking.items():
            if (name not in configured_candidates or not isinstance(levels, list)
                    or any(level is not None and (not isinstance(level, str) or not level) for level in levels)
                    or len(set(levels)) != len(levels)):
                raise ValueError('eligible thinking requires configured candidate IDs and unique levels')
            if name in instance['candidates']:
                baseline = instance['candidates'][name]['models'].get('thinking')
                permitted = baseline['allowed'] if isinstance(baseline, dict) else [None]
                if any(level not in permitted for level in levels):
                    raise ValueError(f'eligible thinking for {name!r} exceeds configured thinking choices')
        metadata['eligible_thinking'] = eligible_thinking
        eligible_candidates = [name for name in (eligible_candidates if eligible_candidates is not None
                                                 else instance['candidates'])
                               if name not in eligible_thinking or eligible_thinking[name]]
    if list_candidates:
        return dict(metadata, host=host, agent=agent, job=job, route_source=source,
                    candidates=instance['candidates'] if pooled else {},
                    instance=None if pooled else instance)
    if pooled:
        validate_settings(task, 'task', runtime_labels=True)
        decision_route = router['type'] == 'decision-model' and candidate is None and selection is None
        decision_requested = decision_route and assignment is not None
        if 'unavailable_candidates' in metadata:
            unavailable = metadata['unavailable_candidates']
            expanded = instance['candidates']
            for name in list(expanded):
                if candidate is not None or (eligible_candidates is not None and name not in eligible_candidates):
                    continue
                if not decision_levels(expanded[name], name, task, eligible_thinking):
                    continue
                full = check_backend(catalog[name][0].get('backend'))
                if full:
                    unavailable[name] = full
                    del expanded[name], definitions[name]
            if candidate is not None and candidate in unavailable:
                raise ValueError(f'candidate {candidate!r} is not eligible; {unavailable[candidate]}')
            if not expanded:
                allowance_refusal(unavailable)
                if candidate is not None:
                    raise ValueError(f'candidate {candidate!r} is not eligible; explicit choice prevents fallback')
                raise ValueError('No eligible candidates remain; ' +
                                 '; '.join(f'{name}: {reason}' for name, reason in unavailable.items()))
        metadata['candidate_pool'] = instance
        pool = instance
        # Shadow scoring weighs every reachable candidate the host did not exclude, whatever the targeted runtime.
        competing = {}
        for name in configured_candidates:
            if ((eligible_candidates is None or name in eligible_candidates) and name in catalog
                    and (catalog[name][0].get('data') != 'trains' or allow_training)
                    and not checked.get(catalog[name][0].get('backend'))
                    and not mandate_exclusion(catalog[name][0].get('backend'))):
                reachable, route = expand_model(name, catalog, transports, host)
                if reachable is not None and not spent(name, route['target_runtime']):
                    competing[name] = route['target_runtime']
        if eligible_candidates is not None:
            eligible_candidates = [name for name in eligible_candidates if name in pool['candidates']]
            if not eligible_candidates:
                allowance_refusal(metadata.get('unavailable_candidates', {}))
        if decision_route and router.get('consult') == 'after-failure' and after_failure is None:
            # Rule first: the configured profile settles routine routes; System One sees failures.
            rule_profile = router.get('fallback_profile')
            if rule_profile is None:
                raise ValueError('router consult "after-failure" needs a fallback_profile as its rule route')
            rule = profile_entry(profiles[rule_profile][0], agent, job, configured_candidates)
            if rule.get('candidate') in (eligible_candidates or pool['candidates']):
                try:
                    settled = select_candidate(pool, None, None, eligible_candidates, task,
                                               overrides=rule, configured_candidates=configured_candidates)[2]
                except ValueError:
                    settled = {}  # The rule cannot route this assignment; consult as usual.
                if settled.get('selection_source') == 'profile':
                    overrides, decision_requested = rule, False
                    metadata.update(config_profile=rule_profile, profile_source=profiles[rule_profile][1],
                                    profile_overrides=rule, rule_route=True)
        if decision_requested:
            if adaptive_thinking is not None:
                raise ValueError('Use decision-model thinking selection or --adaptive-thinking, not both')
            eligible = list(pool['candidates']) if eligible_candidates is None else eligible_candidates
            if not eligible:
                raise ValueError('No eligible candidates remain; configured alternatives are exhausted')
            if excluded_candidates is not None and not (isinstance(excluded_candidates, dict) and all(
                    name in configured_candidates for name in excluded_candidates)):
                unknown = sorted(set(excluded_candidates) - set(configured_candidates)) \
                    if isinstance(excluded_candidates, dict) else []
                raise ValueError('excluded candidates must map configured candidate IDs to reasons'
                                 + (f'; unknown: {", ".join(unknown)}' if unknown else '')
                                 + f'; configured: {", ".join(sorted(configured_candidates))}')
            excluded = {}
            for name in pool['candidates']:
                if name in eligible:
                    continue
                if (eligible_thinking or {}).get(name) == []:
                    excluded[name] = 'no eligible thinking level after runtime preflight'
                elif isinstance((excluded_candidates or {}).get(name), str) and excluded_candidates[name].strip():
                    excluded[name] = excluded_candidates[name].strip()
            unexplained = [name for name in pool['candidates'] if name not in eligible and name not in excluded]
            if unexplained:
                raise ValueError('Give a reason for each configured candidate you exclude from this decision '
                                 '(--excluded-candidates \'{"<id>": "<reason>"}\'): ' + ', '.join(unexplained))
            try:
                selection, record = decision_model_selection(
                    router, {name: pool['candidates'][name] for name in eligible}, definitions,
                    agent, job, host, assignment, task, decision_policy=decision_policy, context=decision_context,
                    eligible_thinking=eligible_thinking, trace=trace, excluded=excluded, failure=after_failure,
                    transport=route_decision)
                metadata['decision_model'] = record
                metadata['decision_warnings'] = record['warnings']
                if selection is None:
                    raise ValueError(record.get('error', 'Decision model abstained; use host judgment'))
            except (OSError, ValueError) as error:
                fallback = router.get('fallback_profile')
                # Only a backend outage/abstention/invalid answer falls back; configuration or journal errors do not.
                if fallback is None or 'decision_model' not in metadata:
                    return dict(metadata, status='selection_required', selection_error=str(error),
                                host=host, agent=agent, job=job, route_source=source,
                                eligible_candidates=eligible, candidates=pool['candidates'],
                                selection_router=DEFAULT_ROUTER)
                # Deterministic recovery: apply the configured profile before asking the host.
                overrides = profile_entry(profiles[fallback][0], agent, job, configured_candidates)
                metadata.update(config_profile=fallback, profile_source=profiles[fallback][1],
                                profile_overrides=overrides, selection_error=str(error))
                metadata['decision_warnings'] = metadata['decision_warnings'] + [{
                    'code': 'decision_fallback',
                    'message': f'Decision backend did not select ({error}); applied fallback profile {fallback!r}.'}]
                decision_requested, selection = False, None
        instance, recommended_thinking, info = select_candidate(
            pool, candidate, selection, eligible_candidates, task,
            overrides=overrides, configured_candidates=configured_candidates)
        metadata.update(info)
        if info.get('status') == 'selection_required':
            return dict(metadata, host=host, agent=agent, job=job, route_source=source,
                        candidates=pool['candidates'],
                        selection_router=DEFAULT_ROUTER if router['type'] == 'profile'
                        or 'selection_error' in info or 'selection_error' in metadata else router)
        metadata.update(definitions.get(info['candidate'], {}))
        if 'selection_error' in metadata and metadata.get('selection_source') == 'profile':
            metadata['selection_source'] = 'fallback-profile'
        if metadata.pop('rule_route', False):
            metadata['selection_source'] = 'rule-profile'
        if decision_requested:
            metadata['selection_source'] = ('sole-option' if metadata['decision_model']['status'] == 'skipped'
                                            else 'decision-model')
        if isinstance(configured_candidates, list) and configured_candidates:
            shadow = shadow_selection(competing, catalog, agent, job,
                                      f'{agent}|{job}|{assignment_id or assignment or ""}', allowance_levels())
            if shadow.get('choice') is not None:
                shadow['agrees'] = shadow['choice'] == info['candidate']
            metadata['shadow_selection'] = shadow
        source += '.candidates.' + info['candidate']
        if recommended_thinking is not None:
            if adaptive_thinking is not None:
                raise ValueError('use selection thinking or adaptive thinking, not both')
            adaptive_thinking = recommended_thinking
    elif any(value is not None for value in (candidate, selection, eligible_candidates)):
        raise ValueError('candidate selection requires a configured candidate pool')
    if instance is None:
        if host == 'antigravity':
            raise NoRoute('Antigravity requires a configured T3 worker route')
        if host == 'opencode':
            raise NoRoute(OPENCODE_NATIVE_REFUSAL)
        if not include_critical and pressure.get(host) == 'critical':
            raise ValueError(f'Native route: {CRITICAL.format(provider=host)}')
        if adaptive_thinking is not None:
            raise ValueError('adaptive thinking requires a configured model with bounded thinking')
        validate_settings(task, 'task', runtime_labels=True)
        settings = {key: value for key, value in task.items() if value is not None}
        sources = {key: 'task' for key in task}
        return dict(host=host, agent=agent, job=job, settings=settings, sources=sources, files=[],
                    executor='native', executor_type='subagent', executor_config={}, native_dispatch=True,
                    route_source=source, **metadata,
                    executor_guide=str(ROOT / 'hosts/executors/subagent.md'))
    executor = instance['executor']
    kind, config = executor['type'], executor.get('config', {})
    native = kind == 'subagent' and not config.get('agent')
    if native and metadata.get('target_runtime', host) == 'opencode':
        raise NoRoute(OPENCODE_NATIVE_REFUSAL)
    policy = instance['models']
    validate_settings(task, 'task', runtime_labels=True)
    thinking = policy.get('thinking')
    bounded = isinstance(thinking, dict)
    if 'model' in task and task['model'] != policy['model']:
        raise ValueError('task model conflicts with configured model binding')
    if 'effort' in task:
        check_thinking(policy, task['effort'])
    if adaptive_thinking is not None:
        if not bounded:
            raise ValueError('model binding does not configure thinking overrides')
        if 'effort' in task:
            raise ValueError('explicit user thinking takes precedence; omit adaptive thinking')
        validate_settings({'effort': adaptive_thinking}, 'adaptive thinking', runtime_labels=True)
        if adaptive_thinking == 'native':
            raise ValueError('adaptive thinking requires a runtime label, not native')
        check_thinking(policy, adaptive_thinking)
    settings = {'model': policy['model']}
    sources = {'model': metadata.get('model_binding_source', source) + '.id'}
    if bounded:
        settings['effort'] = thinking['default']
        sources['effort'] = metadata.get('thinking_source', source)
    for key, value in task.items():
        if value is None:
            settings.pop(key, None)
        else:
            settings[key] = value
        sources[key] = 'task'
    if adaptive_thinking is not None:
        settings['effort'] = adaptive_thinking
        sources['effort'] = 'adaptive thinking'
    selected = metadata.get('candidate')
    if selected in (eligible_thinking or {}) and settings.get('effort') not in eligible_thinking[selected]:
        raise ValueError(f'candidate {selected!r} thinking {settings.get("effort")!r} failed runtime preflight; '
                         'choose an eligible setting or verify registration before retrying')
    runtime = metadata.get('target_runtime', host if native else None)
    if native and runtime == 'claude' and settings.get('effort') is not None:
        if os.environ.get('HERDR_ENV') != '1':
            raise ValueError('Claude native subagents inherit session effort; '
                             'start the orchestrator in Herdr and resolve again to launch at the route effort, '
                             f'or remove the effort that {sources.get("effort")} sets to run natively at the session effort')
        kind, config, native = 'herdr', {}, False
        metadata.update(target_runtime='claude', executor_context='herdr', executor_source='built-in')
    # A native child takes no flags; a worker started as its own runtime process gets them explicitly.
    launch = (launch_controls(runtime, agent, settings, repo.resolve(), worktree, reports)
              if not native and kind != 't3' and runtime in WORKER_RUNTIMES else None)
    if 'backend' in metadata and not (launch or {}).get('missing'):
        full = check_backend(metadata['backend'])
        if full:
            if pooled:
                raise ValueError(f'candidate {selected!r} is not eligible; {full}')
            raise ValueError(f'Model {name!r}: {full}')
    environment = None
    if kind == 't3':
        if offline:
            raise ValueError('T3 environment availability is unchecked in offline routing')
        # The explicit t3 gate includes the environment: the layered preflight runs at resolution, before any
        # launch, and its layer's reason (home/server/project/environment) refuses the route. A route naming a
        # linked environment also needs that environment linked, answering and at or above the agent's writes
        # need; its refusal names the environment layer and its problem (unlinked/unreachable/ceiling).
        import t3_preflight
        verdict = t3_preflight.verify(repo.resolve())
        if not verdict['ok']:
            raise NoRoute(f'T3 environment preflight failed at {verdict["reason"]}: {verdict.get("detail", "")}')
        environment = executor.get('environment')
        if environment is not None:
            verdict = t3_preflight.verify_environment(environment, DEFINITIONS['agents'][agent]['writes'])
            if not verdict['ok']:
                raise NoRoute(f'T3 environment preflight failed at {verdict["reason"]}: '
                              f'{verdict.get("detail", "")}')
        provider = metadata.get('t3_provider')
        if provider:
            settings = {**settings, 'provider': provider}
        if 'effort' in settings and not (metadata.get('t3_option') or native_settings.t3_option(provider, runtime)):
            raise NoRoute(f'T3 route for provider {provider!r} sets thinking without a known thinking_option')
    return {'host': host, 'agent': agent, 'job': job,
            'settings': settings, 'sources': sources, 'files': [],
            'executor': 'native' if native else kind, 'executor_type': kind,
            'executor_config': config, 'native_dispatch': native,
            **({'environment': verdict['environment']['id'],
                'environment_access': verdict['environment']} if environment is not None else {}),
            'thinking_baseline': thinking['default'] if bounded else None,
            **({'thinking_allowed': thinking['allowed']} if bounded else {}),
            'route_source': source, **metadata, **({'launch': launch} if launch else {}),
            'executor_guide': str(ROOT / BUILT_IN_GUIDES.get(kind, f'hosts/executors/{kind}.md'))}


PI_TOOLS = {'none': ('read', 'grep', 'find', 'ls', 'bash'), 'worktree': ('read', 'bash', 'edit', 'write', 'grep', 'find', 'ls')}
OPENCODE_DENY = {'none': ('edit', 'subagent'), 'worktree': ('subagent',)}  # `none` keeps the shell for checks.


def git_dir(checkout, which='--git-common-dir'):
    """The git directory a checkout's linked worktrees share, also when `checkout` is itself a linked worktree; with
    `--git-dir`, the checkout's own one (.git/worktrees/<name> for a linked worktree)."""
    process = subprocess.run(['git', '-C', str(checkout), 'rev-parse', '--path-format=absolute', which],
                             capture_output=True, text=True)
    if process.returncode:
        raise ValueError(f'{checkout} is not a git checkout: {process.stderr.strip()}')
    return str(Path(process.stdout.strip()).resolve())


def launch_controls(runtime, agent, settings, repo, worktree=None, reports=None):
    """Flags for a worker started as its own runtime process: the agent's write scope and the resolved model and
    effort, each passed explicitly because every user default allows full writes. `verify` holds the native
    record's values that the worker lifecycle's submit compares. A read-only worker keeps a shell for checks; the
    read-only worktree check at collection covers what a shell writes. A launch that needs the absolute worktree
    or reports directory and lacks it names them in `missing` instead."""
    definition = DEFINITIONS['agents'][agent]
    writes = definition['writes']
    model, effort = settings.get('model'), settings.get('effort')
    needs = {('claude', 'none'): ('worktree', 'reports'), ('codex', 'none'): ('reports',),
             ('codex', 'worktree'): ('worktree', 'reports'), ('opencode', 'none'): ('reports',),
             ('opencode', 'worktree'): ('worktree', 'reports')}.get((runtime, writes), ())
    missing = [f'--{name}' for name, value in (('worktree', worktree), ('reports', reports))
               if name in needs and value is None]
    if missing:
        return {'writes': writes, 'missing': missing}
    if runtime == 'claude':
        # dontAsk denies whatever the allowlist leaves out. A read-only agent may edit its reports but nothing under the
        # worktree: absolute rules (`//` + path), deny beating allow, which also cover the shell's redirects.
        denied = set(agent_defs.tool_set(definition.get('disallowedTools')))
        tools = [tool.strip() for tool in definition['tools'].split(',') if tool.strip() not in denied]
        argv = ['--permission-mode', 'dontAsk', '--allowedTools', ','.join(tools)]
        if writes == 'none':
            if reports == worktree or worktree in reports.parents:
                raise ValueError('A read-only Claude worker could never write its report: the reports directory is '
                                 'inside the worktree, whose edit deny beats the reports allow; review from a separate '
                                 'worktree, such as .worktrees/review-<slug>, with the reports outside it')
            rules = {'deny': [f'Edit(/{worktree}/**)'], 'allow': [f'Edit(/{reports}/**)']}
            argv += ['--settings', json.dumps({'permissions': rules}, separators=(',', ':'))]
        argv += (['--model', model] if model else []) + (['--effort', effort] if effort else [])
        return {'writes': writes, 'argv': argv, 'verify': {'permission_mode': 'dontAsk'}}
    if runtime == 'pi':
        # An allowlist: an exclude list leaves extension shells such as bg_run; it keeps MCP tools, hence --no-mcp.
        # `none` keeps bash for checks; the read-only worktree check at collection covers its writes.
        tools = PI_TOOLS[writes]
        provider, _, name = model.partition('/') if model and '/' in model else ('', '', model)
        argv = ['--tools', ','.join(tools), '--no-mcp'] + (['--provider', provider] if provider else []) + (
            ['--model', name] if name else []) + (['--thinking', effort] if effort else [])
        return {'writes': writes, 'argv': argv, 'verify': {'tools': sorted(tools)}}
    if runtime == 'opencode':
        # The TUI has no --agent or -m: the session is created with them. A denied agent still writes through the
        # general subagent unless subagent is denied too.
        rules = [{'action': action, 'resource': '*', 'effect': 'deny'} for action in OPENCODE_DENY[writes]]
        body = {'agent': 'build', 'permissions': rules}
        if model:
            provider, _, name = model.partition('/')
            body['model'] = dict(providerID=provider, id=name, **({'variant': effort} if effort else {}))
        return {'writes': writes, 'reports': str(reports), 'api': {'method': 'POST', 'path': '/api/session', 'body': body},
                'verify': {'permissions': rules}}
    # A permissions profile given with -c applies over the user's sandbox_mode and is recorded as a workspace-write
    # policy with its entries. Both scopes read everything and write temporary files and the reports; `worktree` also
    # writes the worktree and the main checkout's .git, where a linked worktree's commits land, and the worktree's own
    # git directory, which Codex keeps read-only under the common one.
    writable = [':tmpdir', str(reports)]
    if writes == 'worktree':
        writable += dict.fromkeys([str(worktree), git_dir(repo), git_dir(worktree, '--git-dir')])
    profile = f'zloop_{writes}'
    table = ','.join(['":root"="read"'] + [f'{json.dumps(path)}="write"' for path in writable])
    argv = ['-c', f'default_permissions="{profile}"', '-c', f'permissions.{profile}.filesystem={{{table}}}',
            '-a', 'never'] + (['-m', model] if model else []) + (
        ['-c', f'model_reasoning_effort={json.dumps(effort)}'] if effort else [])
    return {'writes': writes, 'argv': argv, 'verify': {
        'sandbox': 'workspace-write', 'approval': 'never',
        'filesystem': sorted(['read :root'] + [f'write {path}' for path in writable])}}


def native_profile(result):
    host, agent, settings = result['host'], result['agent'], result['settings']
    if host != 'claude':
        raise ValueError('--profile is only for Claude')
    if not settings:
        return None
    fields, body = front_matter.split((ROOT / 'agents' / f'{agent}.md').read_text())
    body = '\n' + body
    for key in ('name', 'writes', 'core_skills'):
        fields.pop(key)  # Claude reads its own keys; these are zloop's.
    if 'maxTurns' in fields:
        fields['maxTurns'] = int(fields['maxTurns'])
    fields.update(settings)
    if 'effort' in settings and settings['effort'] not in ('low', 'medium', 'high', 'xhigh', 'max'):
        raise ValueError('Claude does not support this effort level')
    folder = '.claude/agents'
    # JSON strings are YAML scalars, including model IDs with punctuation.
    header = '\n'.join(f'{key}: {json.dumps(value)}' for key, value in fields.items())
    digest = hashlib.sha256((header + body).encode()).hexdigest()[:12]
    name = f'zloop-{agent}-{digest}'
    content = (f'---\nname: {name}\n{header}\n---\n'
               '<!-- Generated by zloop agent_models.py; settings snapshot. -->' + body)
    return {'name': name, 'path': f'{folder}/{name}.md', 'content': content}


def json_argument(value, flag, kind, example):
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        raise ValueError(f'{flag} expects inline JSON, for example {example}') from None
    if not isinstance(parsed, kind):
        raise ValueError(f'{flag} expects inline JSON, for example {example}')
    return parsed


def assignment_text(path):
    try:
        return path.expanduser().read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        raise ValueError('--assignment requires a readable UTF-8 text file path, not inline prose; '
                         'write the brief to a file and pass --assignment /absolute/path/assignment.txt') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, type=Path,
                        help='canonical project checkout, not the worker worktree')
    parser.add_argument('--host', required=True, choices=HOSTS)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument('--agent', choices=AGENTS, help='inspect or edit settings for an agent')
    who.add_argument('--job', choices=sorted(JOBS), help='the job to launch; selects its agent')
    parser.add_argument('--model', help='explicit task override; native masks saved overrides')
    parser.add_argument('--thinking', '--effort', dest='effort',
                        help='explicit thinking label within bounds; native removes an unbounded override')
    parser.add_argument('--adaptive-thinking', help='agent-chosen thinking label; requires bounded thinking')
    parser.add_argument('--profile', action='store_true', help='also render a native profile; no writes')
    parser.add_argument('--config-profile', help='select a named configuration profile')
    parser.add_argument('--target-runtime', choices=WORKER_RUNTIMES,
                        help='worker host runtime for binding selection')
    parser.add_argument('--target-provider', help='T3 provider instance id for binding selection')
    parser.add_argument('--offline', action='store_true', help='resolve without network checks')
    parser.add_argument('--user-executors', type=Path,
                        default=Path.home() / '.config/zloop/executors.json')
    parser.add_argument('--candidate', help='explicit user pin to a configured candidate')
    parser.add_argument('--selection', help='JSON candidate/thinking/reason recommendation')
    parser.add_argument('--assignment', type=Path, metavar='PATH',
                        help='compact assignment text file for the decision-model router')
    parser.add_argument('--eligible-candidates', help='inline JSON array of candidate IDs, e.g. ["luna","sol"]')
    parser.add_argument('--excluded-candidates',
                        help='JSON object giving a reason for each configured candidate left out of --eligible-candidates; '
                             'alone, it removes those candidates')
    parser.add_argument('--eligible-thinking',
                        help='JSON candidate-to-thinking-level lists from runtime preflight; null means inherited')
    parser.add_argument('--session', help='root session ID; defaults to ZLOOP_SESSION')
    parser.add_argument('--after-failure', metavar='EVIDENCE',
                        help='retry after a failed attempt: consult the decision model with this failure evidence')
    parser.add_argument('--journal', type=Path, help='absolute session journal for decision-model calls')
    parser.add_argument('--worktree', type=Path, help='the worker\'s worktree, for launch controls')
    parser.add_argument('--reports', type=Path, help='the reports directory a worker writes, for launch controls')
    parser.add_argument('--assignment-id', help='stable assignment/attempt identity; required with --journal')
    parser.add_argument('--dispatch-card', type=Path, help='apply a managed autopilot card and record launch routes')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--list-candidates', action='store_true', help='inspect the effective pool without selecting')
    actions.add_argument('--save-session', type=Path, help='replace session overrides from a validated config JSON file')
    actions.add_argument('--reset-session', action='store_true', help='remove only this session override record')
    args = parser.parse_args()
    if args.profile and args.host != 'claude':
        parser.error('--profile is only for Claude')
    try:
        repo = args.repo.resolve()
        if not repo.is_dir():
            raise ValueError(f'project directory does not exist: {repo}')
        task = {key: None if value == 'native' else value
                for key, value in {'model': args.model, 'effort': args.effort}.items()
                if value is not None}
        pool_options = (args.candidate, args.selection, args.eligible_candidates, args.eligible_thinking,
                        args.session, args.assignment, args.excluded_candidates, args.after_failure)
        session_action = args.save_session is not None or args.reset_session
        if (args.journal or args.assignment_id) and (args.list_candidates or session_action):
            raise ValueError('Decision recording cannot be used for inspection/session edits')
        if (args.list_candidates or session_action) and (args.profile or task
                or args.assignment is not None or args.adaptive_thinking is not None
                or any(value is not None for value in pool_options[:4])):
            raise ValueError('inspection/session edits cannot be combined with launch overrides or --profile')
        if session_action:
            session_id = args.session if args.session is not None else os.environ.get('ZLOOP_SESSION') or None
            if session_id is None:
                raise ValueError('session edits require --session or ZLOOP_SESSION')
            if args.save_session is not None:
                config = json.loads(args.save_session.expanduser().read_text())
                path = save_session(repo, session_id, config)
            else:
                path = reset_session(repo, session_id)
                config = {}
            print(json.dumps({'session': {'id': session_id, 'repo': str(repo), 'path': str(path)},
                              'config': config}, indent=2))
            return
        if args.dispatch_card is not None:
            if session_action:
                raise ValueError('--dispatch-card cannot be used for session edits')
            if not args.list_candidates and (not args.assignment_id or args.assignment is None or args.worktree is None):
                raise ValueError('Managed launch routing requires --assignment-id, --assignment and --worktree')
        agent = JOBS[args.job]['agent'] if args.job else args.agent
        if not args.list_candidates and args.job is None:
            raise ValueError('a launch route requires --job; use --agent only to inspect or edit settings')
        configuration = [args.user_executors.expanduser().resolve(), repo / '.zloop/executors.json']
        card = args.dispatch_card.expanduser().resolve() if args.dispatch_card else None
        route_session, deny_hosts, revision = (dispatch_state.routing_context(card, args.session)
                                               if card else (args.session, (), None))
        if route_session:
            configuration.append(session_path(repo, route_session))
        issue_receipt = card is not None and not args.list_candidates
        before_configuration = dispatch_state.files(configuration) if issue_receipt else None
        result = resolve_execution(repo, args.user_executors.expanduser().resolve(),
                                   args.host, agent, task, args.config_profile,
                                   args.adaptive_thinking, job=args.job, session_id=route_session, candidate=args.candidate,
                                   selection=args.selection,
                                   eligible_candidates=json_argument(args.eligible_candidates, '--eligible-candidates', list,
                                                                     '\'["luna","sol"]\''),
                                   eligible_thinking=json_argument(args.eligible_thinking, '--eligible-thinking', dict,
                                                                   '\'{"opus":["medium"]}\''),
                                   list_candidates=args.list_candidates, target_runtime=args.target_runtime,
                                   target_provider=args.target_provider,
                                   assignment=assignment_text(args.assignment) if args.assignment else None,
                                   journal=args.journal,
                                   assignment_id=(args.assignment_id if args.journal or not args.dispatch_card else None),
                                   after_failure=args.after_failure, offline=args.offline, deny_hosts=deny_hosts,
                                   # Canonical, as Codex records resolved paths (/private/var for /var).
                                   worktree=args.worktree.expanduser().resolve() if args.worktree else None,
                                   reports=args.reports.expanduser().resolve() if args.reports else None,
                                   excluded_candidates=json_argument(args.excluded_candidates, '--excluded-candidates',
                                                                     dict, '\'{"luna":"quota exhausted"}\''))
        if result.get('launch', {}).get('missing'):
            raise ValueError(f'This {result["target_runtime"]} route starts its own process, and its launch controls '
                             f'need {", ".join(result["launch"]["missing"])}: pass the absolute paths')
        if args.profile:
            if result.get('status') == 'selection_required':
                raise ValueError('Select a candidate before rendering a native profile')
            if result.get('executor', 'native') != 'native':
                raise ValueError('external executors own their launch settings; do not use native child profiles')
            result['native_profile'] = native_profile(result)
        if issue_receipt:
            if before_configuration != dispatch_state.files(configuration):
                raise ValueError('Routing configuration changed during resolution; resolve routing again')
            result = dispatch_state.issue_route(card, repo, args.assignment_id,
                args.assignment.resolve(), args.worktree.resolve(), result, configuration,
                expected_revision=revision)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError) as error:
        parser.exit(getattr(error, 'exit_status', 2), f'{error}\n')


if __name__ == '__main__':
    main()
