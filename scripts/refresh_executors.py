#!/usr/bin/env python3
"""Detect the executors this machine can run, propose an executors.json from them, and write it after checks.

usage: refresh_executors.py detect  --repo <project> [--t3-catalog <file>] [--save]
       refresh_executors.py propose --repo <project> [--t3-catalog <file>] [--scope user|project]
       refresh_executors.py apply   --repo <project> --proposal <file> --host <host>... [--scope user|project]
                                    [--write --base-sha256 <hash>]
(each also takes --user-executors <path>, default ~/.config/zloop/executors.json)

`detect` prints each source (the claude, codex, pi and opencode CLIs, the T3 catalog, local backends and Herdr) and
each model it lists as available, unavailable or unknown with evidence, as capability_probe.py does, then marks every
configured binding and lists what changed since the saved snapshot. It runs no command that refreshes a credential or
catalog, repairs or starts anything, and writes nothing; `--save` replaces only the snapshot
$XDG_STATE_HOME/zloop/executors-detection.json. T3 has no command that lists providers: `--t3-catalog` is a JSON
list of `{"search": <text or null>, "answer": <orchestrator_capabilities result>}` saved by a T3-hosted session.

`propose` prints the target layer as the refresh would write it: on a machine with no executors.json, a starter
holding every available current model named by its id, with no roles; otherwise the target file with each binding
id its source has replaced renamed to the successor. Availability stays in the snapshot, never in the file.

`apply` validates the proposal against the schema, resolves every agent, job and profile through agent_models.py
with it in place from each `--host` the user runs zloop in, refuses while a managed run of the repository holds a route receipt over the target, and prints the
diff and the target's current sha256. Only `--write` with that sha256 replaces the file, atomically.
Exit status: 0 done, 1 refused, 2 usage or unreadable input.
"""
import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import capacity  # noqa: E402
import executor_config  # noqa: E402
import native_settings  # noqa: E402
import state_files  # noqa: E402
import transport_t3  # noqa: E402
import worker_transport  # noqa: E402

TIMEOUT = 15  # seconds one probe command may run
HOSTS = ('claude', 'codex', 'pi', 'opencode')
DISABLED = 'Provider instance is disabled.'
# T3's own instance of a host runtime runs that runtime, whose own listing the starter uses; only Claude, which has no
# listing, takes its models from T3. Other instances (Cursor, Antigravity, a second Pi) get direct T3 bindings.
T3_RUNTIMES = {provider: runtime for runtime, provider in transport_t3.DEFAULT_T3_PROVIDERS.items()}


def run(argv):
    """The finished command, or the reason it could not run."""
    path = shutil.which(argv[0])
    if not path:
        return None, f'{argv[0]} is not on PATH'
    try:
        return subprocess.run([path, *argv[1:]], capture_output=True, text=True, timeout=TIMEOUT), None
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f'`{" ".join(argv)}` could not run: {error}'


def detail(process):
    return ((process.stderr.strip() or process.stdout.strip() or 'no output').splitlines() or ['no output'])[0]


def item(id_, status, evidence, **extra):
    return dict(id=id_, status=status, evidence=evidence, **extra)


def judged(models, status, why):
    """Each listed model takes its source's sign-in status; the listing stays the evidence."""
    return [dict(model, status=status, evidence=f'{model["evidence"]}; {why}') for model in models]


def claude_source(t3):
    process, why = run(['claude', 'auth', 'status'])
    if why:
        status, evidence = 'unknown', why
    else:
        try:
            answer = json.loads(process.stdout)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            status, evidence = 'unknown', f'`claude auth status` exited {process.returncode}: {detail(process)}'
        elif answer.get('loggedIn') is True:
            status, evidence = 'available', f'`claude auth status` reports loggedIn ({answer.get("authMethod")})'
        else:
            status, evidence = 'unavailable', f'`claude auth status` reports loggedIn {answer.get("loggedIn")!r}'
    listed = (t3.get('providers') or {}).get(transport_t3.DEFAULT_T3_PROVIDERS['claude'])
    if not listed:
        return dict(status=status, evidence=evidence, models=None,
                    models_evidence='Claude Code has no model list command; a T3 catalog lists its models')
    models = [dict(model, current=True) for model in listed['models']]
    # The CLI also takes aliases (opus, sonnet) that T3 does not list, so an id missing here is unknown.
    return dict(status=status, evidence=evidence, models=judged(models, status, evidence), complete=False)


def codex_source():
    process, why = run(['codex', 'login', 'status'])
    if why:
        status, evidence = 'unknown', why
    else:
        shown = f'`codex login status` exited {process.returncode}: {detail(process)}'
        status, evidence = ('available' if process.returncode == 0 else 'unavailable'), shown
    cache = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'models_cache.json'
    try:
        catalog = json.loads(cache.read_text())
        source = f'listed in {cache} (fetched {catalog.get("fetched_at")})'
        if not isinstance(catalog['models'], list):
            raise TypeError('`models` is not a list')
        models = []
        for model in catalog['models']:
            successor = (model.get('upgrade') or {}).get('model')
            extra = {'successor': successor} if successor else {}
            models.append(item(model['slug'], status, source,
                               current=model.get('visibility') == 'list' and not successor,
                               label=model.get('display_name') or model['slug'], **extra))
    # AttributeError: an entry or its `upgrade` that is not an object.
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return dict(status=status, evidence=evidence, models=None,
                    models_evidence=f'cannot read the Codex model cache {cache}: {error}')
    return dict(status=status, evidence=evidence, models=judged(models, status, evidence), complete=True)


def pi_source():
    process, why = run(['pi', '--list-models'])
    if why or process.returncode:
        reason = why or f'`pi --list-models` exited {process.returncode}: {detail(process)}'
        return dict(status='unknown', evidence=reason, models=None, providers={})
    rows = [line.split() for line in process.stdout.splitlines()[1:] if len(line.split()) >= 2]
    providers, models = {}, []
    for provider, model, *_ in rows:
        if provider not in providers:
            providers[provider] = pi_auth(provider)
        state = providers[provider]
        models.append(item(f'{provider}/{model}', state['status'], f'listed by `pi --list-models`; {state["evidence"]}',
                           current=True))
    return dict(status='available', evidence='`pi --list-models` exited 0', models=models, providers=providers,
                complete=True)


def pi_auth(provider):
    argv = ['pi', 'auth', 'check', '--provider', provider, '--no-refresh', '--json']
    process, why = run(argv)
    if why:
        return dict(status='unknown', evidence=why)
    try:
        answer = json.loads(process.stdout)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        answer = {}
    shown = f'`{" ".join(argv)}` answered {answer.get("status")!r}'
    if answer.get('status') == 'ready':
        return dict(status='available', evidence=shown)
    if answer.get('status') in ('not_ready', 'invalid'):
        return dict(status='unavailable', evidence=f'{shown} ({answer.get("reason")})')
    return dict(status='unknown', evidence=f'`{" ".join(argv)}` exited {process.returncode}: {detail(process)}')


def opencode_source():
    process, why = run(['opencode', 'service', 'status'])
    if why or process.returncode or not process.stdout.strip().startswith('http'):
        reason = why or f'`opencode service status` exited {process.returncode}: {detail(process)}'
        return dict(status='unknown', evidence=f'{reason}; `opencode models` would need that server', models=None)
    server = f'the background server answers at {process.stdout.strip().splitlines()[0]}'
    listed, why = run(['opencode', 'models'])
    if why or listed.returncode:
        return dict(status='unknown', evidence=why or f'`opencode models` exited {listed.returncode}: {detail(listed)}',
                    models=None)
    models = [item(line.strip(), 'available', f'listed by `opencode models`; {server}', current=True)
              for line in listed.stdout.splitlines() if '/' in line.strip()]
    return dict(status='available', evidence=server, models=models, complete=True)


def t3_source(path):
    """Providers and models from saved orchestrator_capabilities answers. A provider's list is complete only when an
    unfiltered answer omitted none of its models."""
    if path is None:
        return dict(status='unknown', providers={},
                    evidence='T3 lists providers only through the in-session orchestrator_capabilities tool; '
                             'pass its answers with --t3-catalog from a T3-hosted session')
    answers = json.loads(Path(path).read_text())
    if not isinstance(answers, list) or not answers:
        raise ValueError(f'{path}: expected a list of {{"search", "answer"}} entries')
    providers = {}
    for entry in answers:
        search, answer = entry['search'], entry['answer']
        for provider in answer['providers']:
            name = provider['providerInstanceId']
            found = providers.setdefault(name, dict(driver=provider.get('driverKind'), constraints=[], models={},
                                                    complete=False))
            found['constraints'] = sorted(set(found['constraints']) | set(provider.get('constraints') or ()))
            if search is None and not provider.get('omittedModels'):
                found['complete'] = True
            for model in provider.get('models') or ():
                found['models'].setdefault(model['id'], model.get('label') or model['id'])
    report = {}
    for name, found in providers.items():
        if DISABLED in found['constraints']:
            status, evidence = 'unavailable', f'T3 provider {name}: {DISABLED}'
        else:
            status, evidence = 'available', f'T3 provider {name} is enabled'
        report[name] = dict(status=status, evidence=evidence, driver=found['driver'], complete=found['complete'],
                            models=[item(id_, status, f'listed by T3 provider {name}', label=label, current=True)
                                    for id_, label in found['models'].items()])
    return dict(status='available', evidence=f'{len(answers)} orchestrator_capabilities answers from {path}',
                providers=report)


def local_source(layers):
    backends = {}
    for _, data in layers:
        backends.update(data.get('capacity', {}))
    models = {}
    for _, data in layers:
        for name, definition in data.get('models', {}).items():
            if definition.get('backend'):
                models.setdefault(definition['backend'], []).append(name)
    report = {}
    for name, config in backends.items():
        if not config.get('health'):
            status, evidence = 'unknown', 'no health URL configured under capacity'
        else:
            try:
                capacity.check(name, {'health': config['health']})
                status, evidence = 'available', f'{config["health"]} answered 200'
            except ValueError as error:
                status, evidence = 'unavailable', str(error)
        report[name] = dict(status=status, evidence=evidence, models=sorted(set(models.get(name, ()))))
    return dict(backends=report)


def herdr_source():
    if worker_transport.get('herdr').detect_session(os.environ):
        status, evidence = 'available', 'HERDR_ENV=1: inside a Herdr session'
    else:
        status, evidence = 'unavailable', 'HERDR_ENV is not 1: the Herdr transport works only inside a Herdr session'
    return dict(status=status, evidence=evidence, models=[])


def read_layers(repo, user):
    return [(Path(path), executor_config.read_executors(Path(path)))
            for path in (user, repo / '.zloop/executors.json')]


def lookup(sources, binding):
    """(models, complete, name) of the source a binding launches through; models is None when it cannot be listed."""
    if binding.get('transport') == 't3':
        provider = sources['t3']['providers'].get(binding['provider'])
        name = f't3:{binding["provider"]}'
        return (provider['models'], provider['complete'], name) if provider else (None, False, name)
    if binding.get('transport') == 'orca':
        return None, False, f'orca:{binding["agent"]}'
    source = sources[binding['runtime']]
    return source.get('models'), source.get('complete', False), binding['runtime']


def configured(layers, sources):
    """Each configured binding marked from the source it launches through."""
    marks = []
    for path, data in layers:
        for name, definition in data.get('models', {}).items():
            for index, binding in enumerate(definition['bindings']):
                models, complete, source = lookup(sources, binding)
                match = next((model for model in models or () if model['id'] == binding['id']), None)
                if match:
                    status, evidence = match['status'], match['evidence']
                elif models is not None and complete:
                    status, evidence = 'unavailable', f'not in the complete model list of {source}'
                else:
                    status, evidence = 'unknown', f'{source} gave no complete model list to check {binding["id"]}'
                mark = dict(layer=str(path), model=name, binding=index, source=source, id=binding['id'],
                            status=status, evidence=evidence)
                if match and match.get('successor'):
                    mark['successor'] = match['successor']
                marks.append(mark)
    return marks


def items(sources):
    """Every detected model as `source:id` (`t3:<provider>:id` for T3) to its status."""
    found = {}
    for name in HOSTS:
        for model in sources[name].get('models') or ():
            found.setdefault(f'{name}:{model["id"]}', model['status'])
    for provider, entry in sources['t3']['providers'].items():
        for model in entry['models']:
            found[f't3:{provider}:{model["id"]}'] = model['status']
    for backend, entry in sources['local']['backends'].items():
        found[f'local:{backend}'] = entry['status']
    found['herdr'] = sources['herdr']['status']
    return found


def snapshot_path():
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state').expanduser()
    if not state.is_absolute():
        raise ValueError('XDG_STATE_HOME must be an absolute directory')
    return state / 'zloop/executors-detection.json'


def unread(sources):
    """The sources whose model lists could not be read this time: they change nothing and keep their last readings."""
    hosts = {name for name in HOSTS if sources[name].get('models') is None}
    return hosts | ({'t3'} if sources['t3']['status'] == 'unknown' else set())


def previous():
    path = snapshot_path()
    return json.loads(path.read_text()) if path.is_file() else None


def changes(before, sources):
    if before is None:
        return dict(since=None, added=[], removed=[], changed=[])
    old, new = items(before['sources']), items(sources)
    skipped = unread(sources)
    return dict(since=before['detected_at'], added=sorted(set(new) - set(old)),
                removed=sorted(key for key in set(old) - set(new) if key.split(':', 1)[0] not in skipped),
                changed=[dict(item=key, **{'from': old[key], 'to': new[key]})
                         for key in sorted(set(old) & set(new)) if old[key] != new[key]])


def detect(repo, user, catalog):
    layers = read_layers(repo, user)
    t3 = t3_source(catalog)
    sources = dict(claude=claude_source(t3), codex=codex_source(), pi=pi_source(), opencode=opencode_source(),
                   t3=t3, local=local_source(layers), herdr=herdr_source())
    report = dict(detected_at=datetime.now(timezone.utc).isoformat(timespec='seconds'), sources=sources,
                  configured=configured(layers, sources))
    report['changes'] = changes(previous(), sources)
    return report


def save_snapshot(report):
    """Replace the snapshot; a source unread this time keeps the readings the last snapshot had for it."""
    path = snapshot_path()
    before = previous()
    sources = dict(report['sources'])
    for name in unread(sources) if before else ():
        sources[name] = before['sources'][name]
    path.parent.mkdir(parents=True, exist_ok=True)
    state_files.write_atomic(path, json.dumps(dict(detected_at=report['detected_at'], sources=sources,
                                                   configured=report['configured']), indent=2) + '\n')
    return path


class Refused(ValueError):
    """A check the refresh must pass before it may write."""


def target_for(repo, user, scope):
    """(scope, path) of the layer a refresh writes: the one asked for, else project when it exists, else user."""
    project = repo / '.zloop/executors.json'
    scope = scope or ('project' if project.exists() else 'user')
    # Resolved, as route receipts record it; writing the resolved path keeps a symlink in place.
    return scope, (project if scope == 'project' else user).resolve()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else 'absent'


def starter(sources):
    """Every available current model, one entry per id across sources, with only a description and bindings. Pi and
    OpenCode do not mark legacy models; an id Codex's catalog hides or replaces is legacy through them too."""
    found = {}
    legacy = {model['id'] for model in sources['codex'].get('models') or () if not model['current']}

    def add(model, binding, via):
        name = model['id'].rsplit('/', 1)[-1]
        # `default` is a provider's own automatic choice, not a model.
        if name in legacy or name == 'default':
            return
        entry = found.setdefault(name, dict(label=model.get('label') or model['id'], via=[], bindings=[]))
        if binding not in entry['bindings']:
            entry['bindings'].append(binding)
        if via not in entry['via']:
            entry['via'].append(via)

    for runtime in HOSTS:
        for model in sources[runtime].get('models') or ():
            if model['status'] == 'available':
                add(model, {'runtime': runtime, 'id': model['id']}, runtime)
    for provider, entry in sorted(sources['t3']['providers'].items()):
        if provider in T3_RUNTIMES or entry['driver'] == 'opencode':
            continue
        for model in entry['models']:
            if model['status'] == 'available':
                add(model, {'transport': 't3', 'provider': provider, 'id': model['id']}, f'T3 {provider}')
    return {'models': {name: {'description': f'{entry["label"]}, detected through {", ".join(entry["via"])}. '
                                             'Describe the work it fits before giving it roles.',
                              'bindings': entry['bindings']}
                       for name, entry in found.items()}}


def renamed(config, sources):
    """The config with each binding id whose source names a listed successor renamed to it, and the renames."""
    config, renames = json.loads(json.dumps(config)), []
    for name, definition in config.get('models', {}).items():
        for index, binding in enumerate(definition['bindings']):
            models, _, _ = lookup(sources, binding)
            listed = {model['id']: model for model in models or ()}
            successor = listed.get(binding['id'], {}).get('successor')
            if successor in listed:
                renames.append({'model': name, 'binding': index, 'from': binding['id'], 'to': successor})
                binding['id'] = successor
    return config, renames


def propose(repo, user, catalog, scope):
    scope, target = target_for(repo, user, scope)
    project = repo / '.zloop/executors.json'
    sources = detect(repo, user, catalog)['sources']
    first_run = not user.exists() and not project.exists()
    if first_run:
        config, renames = starter(sources), []
    else:
        config, renames = renamed(executor_config.read_executors(target), sources)
    return dict(scope=scope, target=str(target), first_run=first_run, base_sha256=sha256(target), config=config,
                renames=renames)


def resolves(repo, user, target, config, hosts):
    """Resolve every agent, job and profile from each of hosts with config in place of the target layer; raise Refused
    naming the first that does not resolve."""
    import agent_models  # Here, not at the top: detection does not need the resolver.
    project = repo / '.zloop/executors.json'
    with tempfile.TemporaryDirectory(prefix='zloop-refresh-') as scratch:
        scratch = Path(scratch)
        layers = {scratch / 'user.json': user, scratch / 'repo/.zloop/executors.json': project}
        for copy, real in layers.items():
            copy.parent.mkdir(parents=True, exist_ok=True)
            # The target is resolved, so a symlinked layer matches it only once resolved too.
            if real.resolve() == target:
                copy.write_text(json.dumps(config))
            elif real.exists():
                copy.write_text(real.read_text())
        names = set()
        for copy, real in layers.items():
            if copy.exists():
                # The sibling layer is read through its own validation, so a file that is not an object is refused.
                layer = config if real.resolve() == target else executor_config.read_executors(real)
                names |= set(layer.get('profiles', {}))
        saved = {key: os.environ.pop(key) for key in ('ZLOOP_SESSION', 'ZLOOP_PROFILE') if key in os.environ}
        try:
            for host in hosts:
                for profile in (None, *sorted(names)):
                    for job in (None, *sorted(agent_models.JOBS)):
                        for agent in ((agent_models.JOBS[job]['agent'],) if job else agent_models.AGENTS):
                            try:
                                result = agent_models.resolve_execution(
                                    scratch / 'repo', scratch / 'user.json', host, agent, {}, profile, job=job,
                                    list_candidates=True, offline=True)
                                # Inspection lists a pool's unreachable candidates instead of refusing them.
                                if result.get('unavailable_candidates') and not result.get('candidates'):
                                    raise ValueError('no candidate can launch: ' + '; '.join(
                                        f'{name}: {why}' for name, why in result['unavailable_candidates'].items()))
                            except ValueError as error:
                                message = str(error)
                                for copy, real in layers.items():
                                    message = message.replace(str(copy), str(real))
                                where = f'host {host}, {"job " + job if job else "agent " + agent}'
                                raise Refused(f'{where}{", profile " + profile if profile else ""}: {message}') from None
        finally:
            os.environ.update(saved)


def holding_runs(repo, target):
    """(card, attempts) for each managed run of repo that has not ended and holds a route receipt over target. Receipts
    live only in the dispatch state, so a run without one holds nothing; one whose state cannot be read holds target."""
    import dispatch_state  # Here, not at the top: only a write needs the run state.
    import run_control
    held = []
    for card in run_control.cards(repo):
        try:
            if not dispatch_state.location(card).exists():
                continue
            state = run_control.read(card)  # None for a legacy card; a managed one without its record raises.
            if state is None or state_files.state_fields(state['card_text']).get('terminal') in run_control.ENDED:
                continue
            # dispatch_state.read refuses routes that are not an object; a receipt that is not one raises TypeError.
            routes = dispatch_state.read(card, state)['routes']
            if any(not isinstance(receipt['configuration'], dict) for receipt in routes.values()):
                raise ValueError('a route receipt whose configuration is not an object')
            attempts = sorted(attempt for attempt, receipt in routes.items() if str(target) in receipt['configuration'])
        except (OSError, ValueError, KeyError, TypeError) as error:
            attempts = [f'unreadable run state: {error}']
        if attempts:
            held.append((card, attempts))
    return held


def apply(repo, user, scope, proposal, hosts, write, base):
    scope, target = target_for(repo, user, scope)
    config = json.loads(Path(proposal).read_text())
    try:
        executor_config.validate_execution_config(config, str(target))
    except ValueError as error:
        raise Refused(f'schema: {error}') from None
    resolves(repo, user, target, config, hosts)
    current = target.read_text() if target.exists() else ''
    text = json.dumps(config, indent=2, ensure_ascii=False) + '\n'
    diff = ''.join(difflib.unified_diff(current.splitlines(True), text.splitlines(True), str(target),
                                        f'{target} (proposed)'))
    answer = dict(scope=scope, target=str(target), base_sha256=sha256(target), diff=diff, written=False)
    held = holding_runs(repo, target)
    if held:
        runs = '; '.join(f'{card.resolve()} ({", ".join(attempts)})' for card, attempts in held)
        problem = (f'{target} is part of the route receipts of a managed run of this project that is not delivered '
                   f'or merged: {runs}. Writing it would change the configuration hash those receipts carry, so their '
                   'launches would be refused. Refresh again once the run is delivered or merged.')
        if write:
            raise Refused(problem)
        answer['blocked'] = problem
    if write:
        if base != answer['base_sha256']:
            raise Refused(f'{target} changed since sha256 {base} was shown (now {answer["base_sha256"]}); '
                          'run apply again and review the new diff')
        target.parent.mkdir(parents=True, exist_ok=True)
        state_files.write_atomic(target, text)
        answer['written'] = True
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    verbs = parser.add_subparsers(dest='verb', required=True)
    for verb in ('detect', 'propose', 'apply'):
        command = verbs.add_parser(verb)
        command.add_argument('--repo', required=True, type=Path, help='canonical project checkout')
        command.add_argument('--user-executors', type=Path, default=Path.home() / '.config/zloop/executors.json')
        if verb != 'apply':
            command.add_argument('--t3-catalog', type=Path, help='saved orchestrator_capabilities answers')
        if verb == 'detect':
            command.add_argument('--save', action='store_true', help='replace the detection snapshot')
        if verb != 'detect':
            command.add_argument('--scope', choices=('user', 'project'), help='the layer to write')
        if verb == 'apply':
            command.add_argument('--proposal', required=True, type=Path, help='the config JSON to write')
            command.add_argument('--host', required=True, action='append', choices=tuple(native_settings.HOST_SESSIONS),
                                 help='a host to resolve from; repeat for each host the user runs zloop in')
            command.add_argument('--write', action='store_true', help='replace the target file')
            command.add_argument('--base-sha256', help="the target's sha256 the diff was shown against, or absent")
    args = parser.parse_args()
    try:
        repo, user = args.repo.resolve(), args.user_executors.expanduser().resolve()
        if not repo.is_dir():
            raise ValueError(f'project directory does not exist: {repo}')
        if args.verb == 'detect':
            report = detect(repo, user, args.t3_catalog)
            if args.save:
                report['snapshot'] = str(save_snapshot(report))
            print(json.dumps(report, indent=2))
            return 0
        if args.verb == 'propose':
            print(json.dumps(propose(repo, user, args.t3_catalog, args.scope), indent=2))
            return 0
        if args.write and not args.base_sha256:
            raise ValueError('--write needs --base-sha256, the sha256 apply printed with the diff')
        print(json.dumps(apply(repo, user, args.scope, args.proposal, args.host, args.write, args.base_sha256), indent=2))
        return 0
    except Refused as error:
        print(f'{error}', file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f'{error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
