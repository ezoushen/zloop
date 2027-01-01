"""Shared test helpers: plugin paths, script loading and machine-state isolation."""
from contextlib import contextmanager, nullcontext, redirect_stdout
import importlib.util
import io
import json
import os
import re
import shlex
import sqlite3
import subprocess
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
from native_records import assistant_turn, session_record, user_message

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / 'scripts'
HOOKS = ROOT / 'hooks'
# The word the glossary retires for the host. Besides the glossary, only this file and tests/test_glossary.py spell it,
# so the repository-wide check can refuse it everywhere else.
RETIRED_HOST_WORD = 'harness'
# A test file run on its own inherits the user's environment. An empty configuration for it and every process it starts
# keeps a gate under test from reaching the user's authorization service.
CONFIG = tempfile.TemporaryDirectory(prefix='zloop-config-')
os.environ['XDG_CONFIG_HOME'] = CONFIG.name
# Scripts import their siblings by module name, as they do when run from scripts/.
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import worker_lifecycle

DOC_CHECKER = ROOT / '.agents/skills/writing-agent-docs'
sys.path.insert(0, str(DOC_CHECKER))
import check_docs  # noqa: E402


def script(filename):
    """Path of a script in scripts/."""
    return SCRIPTS / filename


def load_script(filename, name=None):
    """Import a fresh copy of a script from scripts/ as a module."""
    path = SCRIPTS / filename
    spec = importlib.util.spec_from_file_location(name or path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prose(path):
    """A doc's text with runs of whitespace flattened; `path` is absolute or relative to the plugin root."""
    return ' '.join((ROOT / path).read_text().split())


def rule_owners(rule):
    """[(doc path, value)] for each agent doc that owns `rule` with `<!-- rule: <id> -->`, read with check_docs's marker
    parser; the value is None when the marker carries none. A rule with one owner gives a one-item list."""
    config = json.loads((DOC_CHECKER / 'config.json').read_text())
    return [(path, value) for path in check_docs.expand(ROOT, config['docs'])
            for _, markers in check_docs.marked_blocks(path)
            for kind, found, value, _ in markers if (kind, found) == ('rule', rule)]


def without_host_sessions(env=None):
    """A copy of env (default: the current environment) with no host session ID and no T3 credential, as in a shell
    no host started."""
    return {key: value for key, value in (os.environ if env is None else env).items()
            if key not in (*worker_lifecycle.SESSION_VARIABLES, 'ANTIGRAVITY_ROOT_CONVERSATION_ID',
                           'T3_MCP_URL', 'T3_MCP_BEARER_TOKEN', 'T3_ACP_MCP_ENDPOINT', 'T3_ACP_MCP_AUTHORIZATION')}


def patch_env(case, values):
    """Apply `patch.dict(os.environ, values)` for a TestCase without Python 3.11+ `enterContext`."""
    patcher = patch.dict(os.environ, values)
    patcher.start()
    case.addCleanup(patcher.stop)


def research_fixture(root, tickets):
    """Ready retained evidence for fixtures exercising independent board checks."""
    import json
    from test_research_pack import Pack, pack
    repo = root.parent.parent if root.parent.name == '.scratch' else root
    repo.mkdir(parents=True,exist_ok=True)
    def git(*args):
        return subprocess.run(['git','-C',str(repo),*args], capture_output=True, text=True)
    if not (repo/'.git').exists():
        git('init','-q').check_returncode()
    if git('rev-parse','--verify','HEAD').returncode:
        git('-c','user.name=t','-c','user.email=t@t','commit','--allow-empty','-qm','base').check_returncode()
    import run_control
    if root.parent.name == '.scratch' and git('show-ref','--verify','refs/heads/main').returncode:
        git('branch','main','HEAD').check_returncode()
    HEAD = run_control.research_head(root)
    for old in (root/'reports/evidence/research/1').glob('*/evidence.json'):
        if old.parent.name != HEAD:
            old.unlink()


    case = Pack()
    case.root = root
    case.head = HEAD
    case.path = root/'reports/evidence/research/1'/HEAD
    case.path.mkdir(parents=True, exist_ok=True)
    case.ledger = root/'ledger.md'
    if not case.ledger.exists() or 'D900' not in case.ledger.read_text():
        case.choose('D900', 'A')
    case.items = []
    case.finding = dict(question='Can we export?', question_id='Q', mode='full', gaps=[],
                        consumers=[dict(name='cli', coverage='all', evidence_ids=['A'])],
                        facts=[dict(statement='works', evidence_ids=['A'])])
    case.observe('A', 'works')
    (root/'alignment.md').write_text(json.dumps(dict(outcome='export', decision_ids=['D900'], tickets=list(tickets))))
    pack.render(root, HEAD)


def block_research(root):
    import research_pack as pack
    head = json.loads((root/'reports/research.json').read_text())['head']
    row = dict(id='Q99', question='Cost?', kind='unknown', source=dict(actor='agent', reference='probe'),
               scope=['export'], question_id='Q', hinge_id='H', premise='supported',
               reopen_if='change', material=True, impact='cost', probe='read', evidence_ids=[])
    pack.append(root/'ledger.md', row)
    pack.render(root, head)


def ticket_file(repo, name, status='ready', *, blocked_by='', touches=None, devices='', worker=None, title=None,
                extra='', blocker=None, accepted=True, path=None, skills=()):
    """A local ticket `name` ('slug/NN') under repo's `.scratch/slug/issues/` with the front matter the board reads,
    touching an area of its own number unless `touches` names one; a `worker:` line only when `worker` is given and a
    body only when `title` is. A done one carries the acceptance fields `--accept` writes, unless `accepted` is False.
    `skills` is the ticket's `skills:` list, left out when None or when `extra` holds one.
    `extra` is raw front-matter lines (each ending in a newline); `path` names the file instead of the numbered one
    (repo may then be None)."""
    slug, number = name.split('/')
    path = Path(path or Path(repo) / '.scratch' / slug / 'issues' / f'{number}-task.md')
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ['---', f'ticket: {name}', f'status: {status}', f'blocked_by: [{blocked_by}]',
             f"touches: [{touches or 'area-' + number}]", f'devices: [{devices}]']
    if worker is not None:
        lines.append(f'worker: {worker}'.rstrip())
    if blocker:
        lines.append(f'blocker: {blocker}')
    if status == 'done' and accepted:
        lines += [f"accepted: {'a' * 40}", f"accepted_report: {'b' * 64}"]
    body = f'# {number}: {title}\n\n**Story:** a story.\n' if title else ''
    if skills is not None and 'skills:' not in extra:
        lines.append(f"skills: [{', '.join(skills)}]")
    path.write_text('\n'.join(lines) + '\n' + extra + '---\n' + body)
    return path


def run_card(path, slug=None, *, confirmed='2026-10-27 "go"', session='host-1', terminal='', evidence='',
             phase='dispatch', board='local', criteria=('Given x, then y.',), **extra):
    """A run card at `path` with the State section the panel, the stop hook and reap read; `board:` only when given
    (None leaves it out) and `extra` fields after the standard ones. An agent verifies each of `criteria`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = dict(confirmed=confirmed, session=session, **{'auto-merge': 'no'}, **({'board': board} if board else {}),
                  phase=phase, terminal=terminal, history='', evidence=evidence, timer='',
                  resume='`autopilot --take-over`', **extra)
    path.write_text(f'# {slug or path.parent.name} \u2014 autopilot run card\n\n## Goal\nx\n\n## Acceptance criteria\n'
                    + ''.join(f'- [ ] {text}\n      Verify (agent): read it\n' for text in criteria) + '\n## State\n'
                    + ''.join(f'{key}: {value}\n'.replace(': \n', ':\n') for key, value in fields.items()))
    return path


def attempt_row(repo, **fields):
    """An attempt row of a live Claude worker of repo, as the lifecycle records one; `fields` replace or add."""
    return dict(dict(attempt='ticket-1/1', assignment='ticket-1', repo=str(repo), runtime='claude',
                     native_session='n-1', worker='w-1', owned=True), **fields)


def write_attempts(state, rows, events=True):
    """A run state at `state` holding rows (a `_quiet_seconds` key, default 30, sets how long ago the row's register
    event was); with `events` False the state has no events table at all."""
    import json
    import time
    state = Path(state)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.unlink(missing_ok=True)
    db = sqlite3.connect(state)
    db.execute('CREATE TABLE attempts (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
    if events:
        db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, attempt TEXT NOT NULL, kind TEXT NOT NULL, '
                   'payload TEXT NOT NULL, acknowledged INTEGER NOT NULL)')
    for row in rows:
        quiet = row.pop('_quiet_seconds', 30)
        db.execute('INSERT INTO attempts VALUES (?, ?)', (row['attempt'], json.dumps(row)))
        if events:
            db.execute('INSERT INTO events (attempt, kind, payload, acknowledged) VALUES (?, ?, ?, ?)',
                       (row['attempt'], 'register', json.dumps({'recorded_at': time.time() - quiet, 'attempt': row['attempt']}), 1))
    db.commit()
    db.close()
    return state


def wait_until(condition, what, limit=120):
    """Poll condition until it holds, failing with `what` only after limit seconds, a guard against a hang that
    load alone does not reach."""
    import time
    deadline = time.monotonic() + limit
    while not condition():
        assert time.monotonic() < deadline, f'never happened: {what}'
        time.sleep(0.02)


def isolated_env(root, **values):
    """The current environment with zloop state, config and Codex home under root."""
    root = Path(root)
    env = dict(os.environ, XDG_STATE_HOME=str(root / 'state'), XDG_CONFIG_HOME=str(root / 'config'),
               CODEX_HOME=str(root / 'codex'))
    for var in ('ORCA_TERMINAL_HANDLE', 'ORCA_AGENT_SESSION_ID', 'ZLOOP_ORCA_ENVIRONMENT'):
        env.pop(var, None)
    env.update(values)
    return env


@contextmanager
def fault(kind, target):
    """Break one thing a check reads and put it back on exit. The kinds, by the way a check lets go of what it guards:

    exception     the first bytes of the file `target` fit no format, so its reader raises; the rest stays legible
    early-return  the path `target` is gone, so a check that takes absence for "nothing to do" returns before judging
    root          every `git` found in the PATH directory `target` fails, so no check learns where the checkout is
    entry         as `exception`, for one of several entries that carry the same fact"""
    target = Path(target)
    if kind in ('exception', 'entry'):
        whole = target.read_bytes()
        target.write_bytes(b'\xff\xfe' + whole[2:])
        undo = lambda: target.write_bytes(whole)
    elif kind == 'early-return':
        aside = target.with_name(target.name + '.aside')
        target.rename(aside)
        undo = lambda: aside.rename(target)
    elif kind == 'root':
        broken = target / 'git'
        if broken.exists():
            raise ValueError(f'{broken} is in use')
        broken.write_text('#!/bin/sh\necho "fatal: unable to read index" >&2\nexit 128\n')
        broken.chmod(0o700)
        undo = broken.unlink
    else:
        raise ValueError(f'unknown fault: {kind}')
    try:
        yield
    finally:
        undo()


def assert_fails_closed(case, kind, targets, stop, stops=5):
    """With `fault` of `kind` on any one of `targets`, every one of `stops` consecutive stops is held, more than an
    expiring gap gets; without it a stop passes, so the hold comes from the fault. `stop()` gives a stop's decision or
    None. An `entry` fault needs two targets or more, each broken alone beside its healthy siblings."""
    case.assertTrue(len(targets) > (kind == 'entry'), 'an entry fault compares entries')
    held = lambda: (stop() or {}).get('decision') == 'block'
    verdicts = {}
    for target in targets:
        case.assertFalse(held(), f'held with nothing broken, before {target}')
        with fault(kind, target):
            verdicts[Path(target).name] = [held() for _ in range(stops)]
    case.assertEqual(verdicts, dict.fromkeys(verdicts, [True] * stops), f'{kind} fault let a stop through')


def stub_router_plugin(root, exit_status, refusal=''):
    """A copy of the plugin (but its tests and checkout state) under `root` whose `.venv/bin/python` is a stub router: it logs its arguments to
    `root/stub.log`, prints `refusal` to stderr and exits `exit_status`. Returns the plugin copy's path."""
    import shutil
    plugin = Path(root) / 'plugin'
    shutil.copytree(ROOT, plugin, ignore=shutil.ignore_patterns('__pycache__', '.git', '.worktrees', '.scratch', '.venv',
                                                                  'tests', 'node_modules', 'benchmarks'))
    stub = plugin / '.venv/bin/python'
    stub.parent.mkdir(parents=True)
    stub.write_text(f'#!/bin/sh\necho "$@" >> {shlex.quote(str(Path(root) / "stub.log"))}\necho {shlex.quote(refusal)} >&2\nexit {exit_status}\n')
    stub.chmod(0o755)
    return plugin


def git(repo, *args):
    """Stdout of `git -C repo args`, with a fixed identity and no user or system Git configuration."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com',
                           '-c', 'commit.gpgsign=false', *args],
                          check=True, capture_output=True, text=True, env=env, timeout=30).stdout.strip()


def plugin_repository(base, name, ahead=2):
    """A repository `name` under base that holds a copy of the plugin's hooks and scripts, and a detached worktree of
    it, `name-plugin`, at the commit before `ahead` further empty commits; returns (repository, worktree). No
    `origin/main` ref exists: the caller sets one with `git update-ref refs/remotes/origin/main`."""
    import shutil
    repo, plugin = Path(base) / name, Path(base) / f'{name}-plugin'
    git(base, 'init', '-q', '-b', 'main', str(repo))
    for folder in ('hooks', 'scripts', 'schemas'):
        shutil.copytree(ROOT / folder, repo / folder, ignore=shutil.ignore_patterns('__pycache__'))
    git(repo, 'add', '.')
    git(repo, 'commit', '-q', '-m', 'plugin')
    git(repo, 'worktree', 'add', '-q', '--detach', str(plugin))
    for number in range(ahead):
        git(repo, 'commit', '-q', '--allow-empty', '-m', f'later {number}')
    return repo, plugin


def assignment_file(root, job, text='', *, attempt='ticket-1/1'):
    """An assignment for job that names every input the resolver requires, followed by text."""
    import agent_defs
    definition = agent_defs.load()['jobs'][job]
    # The ticket is a tracker ID, not a path: an absolute path to a missing ticket file is refused at collection.
    # A ticket assignment needs no capability and no skill; a review's diff_base must be a commit.
    lines = [f'{name}: ' + {'ticket': 'fx/01', 'needs': '[]', 'skills': '[]', 'diff_base': 'HEAD'}.get(name, f'/fixture/{name.replace(" ", "-")}')
             for name in (*agent_defs.COMMON_INPUTS, *definition['inputs'])]
    if job == 'reproduce':
        lines = [line.replace('/fixture/findings', 'F-1') for line in lines]
    path = Path(root) / f'{job}-assignment.txt'
    path.write_text(f'attempt: {attempt}\n' + '\n'.join(lines) + '\n' + text)
    return path


def code_samples(text):
    """Code a prose-only doc must not contain: code spans, fences, dotted identifiers, and any line indented four
    or more spaces after a blank line, which such a doc never needs since each list item keeps to one paragraph."""
    unquoted = '\n'.join(re.sub(r'^ {0,3}(?:> ?)+', '', line).rstrip() for line in text.expandtabs(4).splitlines())
    prose = re.sub(r'\]\([^)]*\)', ']', unquoted)
    return (re.findall(r'`[^`\n]+`', prose) + re.findall(r'(?m)^[ \t]*(?:```|~~~).*$', prose)
            + re.findall(r'(?m)(?<=\n\n) {4,}\S.*$', '\n\n' + prose)
            + [name for name in re.findall(r'\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+', prose)
               if not name.endswith('.md') and max(map(len, name.split('.'))) > 1])


# The functools.cache memos of modules the scripts import by name: they outlive a script run in this process, so
# run_cli clears each before a run; tests/test_inprocess_cli.py fails when the plugin code has one this list misses.
CACHED = (('dispatch_state', 'common_dir'), ('review_target', 'layout'), ('yield_gate', 'script'))
COMPILED = {}  # A script's code by path, kept while its file's size and mtime are unchanged.


def reset_memos():
    """Clear what one run of a script left in the modules it imported by name, so the next run reads Git afresh."""
    for module, name in CACHED:
        if module in sys.modules:
            getattr(sys.modules[module], name).cache_clear()
    if 'next_tickets' in sys.modules:
        sys.modules['next_tickets'].BRANCH_NAMES = None
        sys.modules['next_tickets'].ROUTED.clear()
    if 'yield_gate' in sys.modules:
        sys.modules['yield_gate'].STOP = None


def run_cli(path, *argv, env=None, input=None, cwd=None, check=False, timeout=None):
    """Run a script as `python -B path argv` would, but in this process, and return its CompletedProcess; with check, a
    nonzero exit raises CalledProcessError as subprocess.run's does. A run past timeout seconds ends the whole test
    process with every thread's traceback, so a hang fails its test instead of stalling the suite.

    The script runs as a fresh __main__ module, so its module-level state (ROOT, an environment read at import) starts
    afresh; argv, the environment (replaced by env when given), cwd, sys.path, sys.modules['__main__'] and the
    interpreter's default warning filters are swapped in and restored after. Descriptors 0, 1 and 2 are files for the
    run: stdin holds input (else nothing), and stdout and stderr are captured there, so a child the script spawns reads
    the same input and writes into the same output. sys.stdin, sys.stdout and sys.stderr are opened over them as the
    interpreter opens them on pipes: stdout block-buffered and stderr line-buffered, or both unbuffered when the run's
    environment sets PYTHONUNBUFFERED. SystemExit and an uncaught Exception give the exit status and stderr the
    interpreter gives; KeyboardInterrupt reaches the test. Main thread only: argv, environment and descriptors belong to
    the process. The script's sibling modules come from sys.modules once imported, with what they read at import then
    (the environment included) and only reset_memos' memos cleared, so run only this checkout's scripts, never a copy
    of the plugin, and spawn a test whose environment must reach a sibling's import."""
    import faulthandler
    import warnings
    import tempfile
    import threading
    import traceback
    import types
    from unittest.mock import patch
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('run_cli runs a script in the main thread only')
    path = Path(path).resolve()
    stat = path.stat()
    key = (stat.st_size, stat.st_mtime_ns)
    if COMPILED.get(path, (None,))[0] != key:
        COMPILED[path] = key, compile(path.read_bytes(), str(path), 'exec')
    code = COMPILED[path][1]
    reset_memos()
    saved = sys.argv, list(sys.path), sys.modules['__main__'], sys.stdin, sys.stdout, sys.stderr, os.getcwd()
    sys.stdout.flush()
    sys.stderr.flush()
    streams, held, opened = [], [], []
    status = 0
    try:
        streams = [tempfile.TemporaryFile() for _ in range(3)]
        streams[0].write((input or '').encode())
        streams[0].seek(0)
        held = [os.dup(fd) for fd in (0, 1, 2)]
        with patch.dict(os.environ, env or {}, clear=env is not None), warnings.catch_warnings():
            # The interpreter's default filters, ahead of those unittest adds.
            for action, category, module in (('ignore', ResourceWarning, ''), ('ignore', ImportWarning, ''),
                                             ('ignore', PendingDeprecationWarning, ''),
                                             ('ignore', DeprecationWarning, ''),
                                             ('default', DeprecationWarning, '__main__')):
                warnings.filterwarnings(action, category=category, module=module)
            main = types.ModuleType('__main__')
            main.__dict__.update(__file__=str(path), __builtins__=__builtins__)
            sys.modules['__main__'] = main
            sys.argv = [str(path), *map(str, argv)]
            sys.path.insert(0, str(path.parent))
            for fd, stream in zip((0, 1, 2), streams):
                os.dup2(stream.fileno(), fd)
            buffered = not os.environ.get('PYTHONUNBUFFERED')
            opened.append(open(os.dup(0), 'r'))
            for fd, errors in ((1, 'strict'), (2, 'backslashreplace')):
                raw = open(os.dup(fd), 'wb', buffering=0)
                opened.append(io.TextIOWrapper(io.BufferedWriter(raw) if buffered else raw, errors=errors,
                                               line_buffering=buffered and fd == 2, write_through=not buffered))
            sys.stdin, sys.stdout, sys.stderr = opened
            if cwd is not None:
                os.chdir(cwd)
            if timeout is not None:
                faulthandler.dump_traceback_later(timeout, exit=True, file=held[2])
            try:
                exec(code, main.__dict__)
            except SystemExit as stop:
                if stop.code is None or isinstance(stop.code, int):
                    status = (stop.code or 0) % 256
                else:
                    print(stop.code, file=sys.stderr)
                    status = 1
            except Exception:
                traceback.print_exc()
                status = 1
            finally:
                faulthandler.cancel_dump_traceback_later()
                for stream in opened:  # Closing flushes what the script left buffered, as its exit would.
                    stream.close()
        output = []
        for stream in streams[1:]:
            stream.seek(0)
            output.append(stream.read().decode(errors='surrogateescape'))
    finally:
        for stream in opened:
            stream.close()
        for fd, original in zip((0, 1, 2), held):
            os.dup2(original, fd)
            os.close(original)
        for stream in streams:
            stream.close()
        sys.argv, sys.path[:], sys.modules['__main__'], sys.stdin, sys.stdout, sys.stderr, cwd = saved
        os.chdir(cwd)
        reset_memos()
    done = subprocess.CompletedProcess([sys.executable, '-B', str(path), *map(str, argv)], status, *output)
    if check:
        done.check_returncode()
    return done


def lifecycle_setup(state, env, action, *args):
    """Run a successful fixture transition without changing the next CLI action's inputs."""
    from unittest.mock import patch
    argv = [str(script('worker_lifecycle.py')), action, '--state', str(state), *args]
    output = io.StringIO()
    with patch.object(sys, 'argv', argv), patch.dict(os.environ, env, clear=True), redirect_stdout(output):
        if worker_lifecycle.main():
            raise AssertionError(output.getvalue())
    return json.loads(output.getvalue())


def collected_attempt(repo, slug, attempt, report, job='ticket', head='head-1', status='completed', declined=False,
                      angle='all', session=None, retain=False, since=None,
                      assigned=None, checked=False, settled=None, accepted=None):
    """A worker attempt of a workstream's lifecycle that returned report and was collected, driven through the
    lifecycle in process: registered, started with the settings it was given, prompted, then its result recorded. A
    review reads `angle` from commit `since`, by default its report's review_diff_base, to `assigned`, by
    default the head it returns, and its findings record is checked only when `checked`; a repair holds the findings `settled` maps to
    what became of them, and was `accepted` as that commit; `session` is the worker's native session, its own by default, and `retain` keeps the worker
    for another attempt in that session."""
    from unittest.mock import patch
    import agent_defs
    state = Path(repo) / '.scratch' / slug / 'reports' / 'workers.sqlite'
    state.parent.mkdir(parents=True, exist_ok=True)
    work = state.parent / 'fixture' / attempt.replace('/', '-')
    work.mkdir(parents=True, exist_ok=True)
    session = session or f'native-{attempt}'
    execution = work / 'execution.json'
    execution.write_text(json.dumps({'host': 'claude', 'native_dispatch': True, 'agent': agent_defs.load()['jobs'][job]['agent'], 'job': job,
                                     'settings': {'model': 'sonnet', 'effort': 'high'}}))
    env = without_host_sessions(isolated_env(work))
    env['CLAUDE_CODE_SESSION_ID'] = 'collected-attempt-host'

    def record(kind, **fields):
        event = work / 'event.json'
        event.write_text(json.dumps(dict(kind=kind, attempt=attempt, **fields)))
        return lifecycle_setup(state, env, 'record', '--input', str(event))

    packet = assignment_file(work, job, attempt=attempt)
    if job == 'diff-review':
        import worker_lifecycle
        content = Path(report).read_text()
        if '## Findings' not in content:  # Every collected review ends with its record.
            Path(report).write_text(content + '\n## Findings\n')
        since = since or worker_lifecycle.report_verdict(report).get('review_diff_base', 'HEAD')
        packet.write_text(packet.read_text().replace('/fixture/angle', angle).replace('diff_base: HEAD', f'diff_base: {since}'))
    if settled:
        packet.write_text(packet.read_text().replace('/fixture/findings', ', '.join(settled)))
    record('register', assignment=attempt.rpartition('/')[0] or attempt, repo=str(repo), worktree=str(repo),
           head=assigned or head, execution=str(execution), runtime='claude', worker=f'pane-{attempt}',
           native_session=session, owned=True, packet=str(packet))
    native = session_record(work / 'native.jsonl', 'claude', session, repo)
    record('startup', native=str(native))
    record('submitted', evidence=['native.jsonl:2:accepted prompt'])
    user_message(native, 'claude', f'assignment: {attempt.rpartition("/")[0] or attempt}  attempt: {attempt}')
    assistant_turn(native, 'claude')
    # The report's findings record is not this fixture's subject: its commit may not even exist.
    with nullcontext() if checked else patch('worker_lifecycle.check_record', return_value=[]):
        result = record('result', status=status, head=head, report=str(report), native=str(native), evidence=['checks.log'],
                        **({'findings': settled} if settled else {}))
    # Collection acknowledges the result receipt; a record that left it would be a yield gap of its own.
    lifecycle_setup(state, env, 'ack', '--event-id', str(result['event_id']))
    if accepted:
        record('accepted', commit=accepted, evidence=['checks.log'])
    if declined:
        record('declined', reason='the orchestrator disagrees', evidence=['checks.log'])
    if retain:
        record('retain', reason='the next round', next_use='review the repairs', evidence=['checks.log'])
    return state
