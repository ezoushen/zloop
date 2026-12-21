#!/usr/bin/env python3
"""The in-process CLI driver: a script run through it answers as the same script run as its own process."""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

import support

ROOT = support.ROOT


def spawned(script, *argv, env=None, input=None, cwd=None):
    """The script run as its own Python process, the way the converted tests ran it before."""
    return subprocess.run([sys.executable, '-B', str(script), *argv], capture_output=True, text=True, env=env,
                          input=input, cwd=cwd, timeout=60)


class Fixture(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='zloop driver ')
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()

    def write(self, name, text):
        path = self.base / name
        path.write_text(text)
        return path


class Fidelity(Fixture):
    """Rule: argv, exit status, stdout, stderr, stdin, cwd and environment reach and leave the script as a process."""

    PROBE = '''
import os, pickle, subprocess, sys
import sibling
class Saved:
    pass
pickle.dumps(Saved())  # Pickling finds the class through sys.modules['__main__'], as dataclasses do.
print('argv', sys.argv[1:], 'main', __name__, 'cwd', os.getcwd(), 'env', os.environ.get('PROBE'), os.environ.get('HOME'))
print('sibling', sibling.NAME)
print('stdin', sys.stdin.read().strip())
print('before child', file=sys.stderr)
subprocess.run([sys.executable, '-c', 'import sys; print("child out"); print("child err", file=sys.stderr)'])
print('to stderr', file=sys.stderr)
sys.exit(sys.argv[1])
'''

    def test_a_probe_answers_the_same_in_process_and_as_a_process(self):
        probe = self.write('probe.py', self.PROBE)
        self.write('sibling.py', "NAME = 'found beside the script'\n")
        self.addCleanup(sys.modules.pop, 'sibling', None)
        # Block-buffered stdout and line-buffered stderr, as through a pipe, or neither with PYTHONUNBUFFERED.
        for argv, env in ((['3'], dict(os.environ, PROBE='given')), (['0'], {'PROBE': 'alone'}),
                          (['4'], {'PROBE': 'unbuffered', 'PYTHONUNBUFFERED': '1'}), (['ends badly'], None)):
            with self.subTest(argv=argv):
                expected = spawned(probe, *argv, env=env, input='typed\n', cwd=self.base)
                got = support.run_cli(probe, *argv, env=env, input='typed\n', cwd=self.base)
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (expected.returncode, expected.stdout, expected.stderr))
        self.assertEqual(expected.returncode, 1)
        self.assertIn('ends badly', got.stderr)
        self.assertIn('child out', got.stdout)

    def test_a_child_the_script_spawns_reads_the_given_input_from_descriptor_0(self):
        probe = self.write('probe.py', "import subprocess, sys\n"
                                       "subprocess.run([sys.executable, '-c', 'import sys; print(sys.stdin.read())'])\n")
        expected = spawned(probe, input='typed for the child\n')
        got = support.run_cli(probe, input='typed for the child\n')
        self.assertEqual((got.returncode, got.stdout, got.stderr), (0, 'typed for the child\n\n', ''))
        self.assertEqual((got.returncode, got.stdout, got.stderr), (expected.returncode, expected.stdout, expected.stderr))

    def test_the_caller_keeps_its_own_argv_environment_cwd_and_path(self):
        probe = self.write('probe.py', "import os, sys\nos.environ['LEAKED'] = '1'\nsys.path.append('/leaked')\n"
                                       "sys.argv.append('leaked')\nos.chdir('/')\n")
        before = (list(sys.argv), dict(os.environ), os.getcwd(), list(sys.path), sys.modules['__main__'])
        self.assertEqual(support.run_cli(probe, cwd=self.base, env={'PATH': os.environ['PATH']}).returncode, 0)
        self.assertEqual(support.run_cli(probe).returncode, 0)
        self.assertEqual((list(sys.argv), dict(os.environ), os.getcwd(), list(sys.path), sys.modules['__main__']),
                         before)

    def test_an_exit_status_past_255_wraps_and_undecodable_stderr_is_escaped_as_the_interpreter_does(self):
        probe = self.write('probe.py', "import os, sys\nif sys.argv[1] == 'code':\n    sys.exit(258)\n"
                                       "sys.exit(os.fsdecode(b'bad \\xff name'))\n")
        for argv in ('code', 'text'):
            with self.subTest(argv=argv):
                expected = spawned(probe, argv)
                got = support.run_cli(probe, argv)
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (expected.returncode, expected.stdout, expected.stderr))

    def test_a_run_past_its_timeout_ends_the_test_process_with_its_traceback(self):
        # The hang guard a spawned run had in subprocess.run's timeout: here the test process itself is ended.
        probe = self.write('probe.py', 'import time\ntime.sleep(30)\n')
        runner = (f'import sys; sys.path.insert(0, {str(support.ROOT / "tests")!r}); import support; '
                  f'support.run_cli({str(probe)!r}, timeout=1)')
        ended = subprocess.run([sys.executable, '-B', '-c', runner], capture_output=True, text=True, timeout=20)
        self.assertNotEqual(ended.returncode, 0)
        self.assertIn('Timeout', ended.stderr)
        self.assertIn(f'{probe}", line 2', ended.stderr)

    def test_warnings_a_process_ignores_by_default_stay_out_of_stderr(self):
        # unittest shows every warning; a script's own process ignores a dropped file and a library's deprecation.
        self.write('old_library.py', "import warnings\nwarnings.warn('old', DeprecationWarning)\n")
        self.addCleanup(sys.modules.pop, 'old_library', None)
        probe = self.write('probe.py', 'import gc\nimport old_library\nopen(__file__)\ngc.collect()\n')
        expected = spawned(probe)
        got = support.run_cli(probe)
        self.assertEqual((got.returncode, got.stdout, got.stderr), (expected.returncode, expected.stdout, ''))

    def test_the_spawn_tracer_counts_a_run_whose_environment_was_replaced(self):
        # benchmarks/spawn_trace.py, loaded as sitecustomize, counts the test process's spawns; a run_cli env= must
        # neither break nor hide them.
        traced = self.base / 'traced'
        traced.mkdir()
        (traced / 'sitecustomize.py').write_text((ROOT / 'benchmarks/spawn_trace.py').read_text())
        log = self.base / 'events'
        log.touch()
        probe = self.write('probe.py', "import subprocess\nsubprocess.run(['git', 'version'], check=True)\n")
        # The log is named relative to the test process's directory, and the run moves to another.
        runner = (f'import sys; sys.path.insert(0, {str(ROOT / "tests")!r}); import support; '
                  f'sys.exit(support.run_cli({str(probe)!r}, env={{"PATH": {os.environ["PATH"]!r}}}, '
                  f'cwd={str(traced)!r}).returncode)')
        done = subprocess.run([sys.executable, '-B', '-c', runner], capture_output=True, text=True, timeout=60,
                              cwd=self.base, env=dict(os.environ, PYTHONPATH=str(traced), SPAWN_LOG='events'))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(log.read_text().splitlines(), ['git version'])

    def test_an_uncaught_error_exits_1_with_its_traceback_as_the_interpreter_does(self):
        probe = self.write('probe.py', "raise LookupError('no such thing')\n")
        got = support.run_cli(probe)
        self.assertEqual(got.returncode, 1)
        self.assertIn('LookupError: no such thing', got.stderr)
        self.assertIn('Traceback', got.stderr)

    def test_module_level_state_starts_afresh_each_run(self):
        # A script reads its environment at import (as next_tickets reads TICKET_PRIORITY), and keeps globals.
        probe = self.write('probe.py', "import os\nSEEN = []\nSEEN.append(os.environ.get('PROBE'))\nprint(SEEN)\n")
        self.assertEqual(support.run_cli(probe, env=dict(os.environ, PROBE='a')).stdout, "['a']\n")
        self.assertEqual(support.run_cli(probe, env=dict(os.environ, PROBE='b')).stdout, "['b']\n")

    def test_another_thread_is_refused(self):
        # argv, the environment and the standard streams are the process's: two runs at once would share them.
        probe = self.write('probe.py', 'pass\n')
        errors = []
        thread = threading.Thread(target=lambda: errors.append(self.refused(probe)))
        thread.start()
        thread.join()
        self.assertEqual(errors, [True])

    @staticmethod
    def refused(probe):
        try:
            support.run_cli(probe)
        except RuntimeError:
            return True
        return False


class Memos(Fixture):
    """Rule: a per-process memo a script's sibling module keeps never carries one case's Git answer into the next."""

    def stand_in(self, body):
        """A CLI that imports a real sibling module by name, as the converted CLIs do, and prints what it answers."""
        return self.write('stand_in.py', f'import sys\nsys.path.insert(0, {str(support.SCRIPTS)!r})\n{body}\n')

    def moved(self, checkout):
        """Replace the checkout at path with a fresh repository whose Git directory lives elsewhere."""
        import shutil
        shutil.rmtree(checkout)
        support.git(self.base, 'init', '-q', '--separate-git-dir', str(self.base / 'elsewhere.git'), str(checkout))

    def test_the_common_directory_memo_is_read_afresh_in_the_next_case(self):
        checkout = self.base / 'checkout'
        support.git(self.base, 'init', '-q', str(checkout))
        cli = self.stand_in('import dispatch_state\nprint(dispatch_state.common_dir(sys.argv[1]))')
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, f'{checkout}/.git\n')
        self.moved(checkout)
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, f"{self.base / 'elsewhere.git'}\n")

    def test_the_review_layout_memo_is_read_afresh_in_the_next_case(self):
        checkout = self.base / 'checkout'
        support.git(self.base, 'init', '-q', str(checkout))
        cli = self.stand_in('import review_target\nprint(review_target.layout(__import__("pathlib").Path(sys.argv[1]))[1])')
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, f'{checkout}\n')
        self.moved(checkout)
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, f'{self.base}\n')

    def test_the_board_branch_listing_and_route_answers_are_read_afresh_in_the_next_case(self):
        checkout = self.base / 'checkout'
        support.git(self.base, 'init', '-q', '-b', 'main', str(checkout))
        support.git(checkout, 'commit', '-q', '--allow-empty', '-m', 'one')
        # A caller that holds the board by name (as panel_state does) and leaves a listing and a route answer behind.
        cli = self.stand_in('import next_tickets\nfrom pathlib import Path\n'
                            'next_tickets.ROOT = Path(sys.argv[1])\n'
                            'print(next_tickets.BRANCH_NAMES is None, next_tickets.ROUTED == {}, '
                            'bool(next_tickets.branch_ref("feature")))\n'
                            'next_tickets.BRANCH_NAMES = {}\nnext_tickets.branch_ref("feature")\n'
                            'next_tickets.ROUTED["codex"] = ["stale"]')
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, 'True True False\n')
        support.git(checkout, 'branch', 'feature')
        self.assertEqual(support.run_cli(cli, str(checkout)).stdout, 'True True True\n')

    def test_the_stop_memo_of_a_gate_held_by_name_ends_with_its_case(self):
        cli = self.stand_in(f'sys.path.insert(0, {str(support.HOOKS)!r})\nimport yield_gate\n'
                            'print(yield_gate.STOP, yield_gate.script.cache_info().currsize)\n'
                            'yield_gate.STOP = {"common": {}, "branches": {}}\nyield_gate.script("front_matter")')
        self.assertEqual(support.run_cli(cli).stdout, 'None 0\n')
        self.assertEqual(support.run_cli(cli).stdout, 'None 0\n')

    def test_every_memo_in_the_plugin_code_is_one_the_driver_resets(self):
        # A new functools.cache or lru_cache must join the driver's reset list, or this names it.
        cached = set()
        for path in [*support.SCRIPTS.glob('*.py'), *support.HOOKS.glob('*.py')]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.FunctionDef) and any(
                        ast.unparse(decorator) in ('cache', 'functools.cache', 'lru_cache', 'functools.lru_cache')
                        or ast.unparse(decorator).startswith(('lru_cache(', 'functools.lru_cache('))
                        for decorator in node.decorator_list):
                    cached.add((path.stem, node.name))
        self.assertEqual(cached, set(support.CACHED))


class Smoke(Fixture):
    """Rule: each CLI the suite runs in-process answers the same as its own process: argv, exit status, stdout and
    stderr, with an environment of its own that the test process does not share."""

    def same(self, script, *argv, env, input=None):
        """Run argv both ways under env (which the test process does not hold) and assert one answer; that answer."""
        for name, value in env.items():
            self.assertNotEqual(os.environ.get(name), value, f'{name} must be the command\'s own')
        env = dict(support.without_host_sessions(support.isolated_env(self.base)), **env)
        expected = spawned(script, *argv, env=env, input=input, cwd=self.base)
        got = support.run_cli(script, *argv, env=env, input=input, cwd=self.base)
        self.assertEqual((got.returncode, got.stdout, got.stderr), (expected.returncode, expected.stdout, expected.stderr))
        return got

    def board(self):
        repo = self.base / 'repo'
        support.git(self.base, 'init', '-q', '-b', 'main', str(repo))
        for name in ('alpha/01', 'beta/01'):
            support.research_fixture(repo/'.scratch'/name.split('/')[0], [name])
            support.ticket_file(repo, name, touches=name.split('/')[0])
        return repo

    def test_the_board_cli(self):
        repo = self.board()
        # The workstream order comes from TICKET_PRIORITY, read at import.
        ready = self.same(support.script('next_tickets.py'), '--repo', str(repo), env={'TICKET_PRIORITY': 'beta'})
        self.assertEqual([entry['ticket'] for entry in json.loads(ready.stdout)], ['beta/01', 'alpha/01'])
        refused = self.same(support.script('next_tickets.py'), '--repo', str(repo), '--set', 'alpha/01',
                            'status=reviewing', env={'TICKET_PRIORITY': 'beta'})
        self.assertEqual((refused.returncode, refused.stderr), (1, 'alpha/01: cannot change status from ready to reviewing\n'))
        usage = self.same(support.script('next_tickets.py'), '--repo', str(repo), '--max-live', '0', env={'MAX_LIVE': '2'})
        self.assertEqual(usage.returncode, 2)
        self.assertIn('--max-live must be positive', usage.stderr)

    def test_the_lifecycle_cli(self):
        state = self.base / 'workers.sqlite'
        lifecycle = support.script('worker_lifecycle.py')
        empty = self.same(lifecycle, 'gate', '--state', str(state), '--stage', 'yield', env={'ZLOOP_SMOKE': '1'})
        self.assertEqual((empty.returncode, json.loads(empty.stdout)), (0, {'complete': True, 'missing': []}))
        refused = self.same(lifecycle, 'record', '--state', str(state), env={'ZLOOP_SMOKE': '1'})
        self.assertEqual((refused.returncode, refused.stderr), (2, 'This operation requires --input\n'))

    def test_the_stop_gate_cli(self):
        gate = support.HOOKS / 'yield_gate.py'
        repo = self.board()
        checked = self.same(gate, 'check', str(repo), env={'HERDR_PANE_ID': 'w9:p9'})
        self.assertEqual((checked.returncode, json.loads(checked.stdout)['missing']), (0, []))
        # Switched off, the hook ends before it reads its input, so even unreadable input passes.
        off = self.same(gate, 'claude', input='not a payload', env={'ZLOOP_YIELD_HOOK': 'off'})
        self.assertEqual((off.returncode, off.stdout), (0, ''))
        usage = self.same(gate, 'nonsense', env={'HERDR_PANE_ID': 'w9:p9'})
        self.assertEqual(usage.returncode, 1)
        self.assertIn('usage: yield_gate.py claude|codex', usage.stderr)

    def test_the_review_start_cli(self):
        repo = self.board()
        (repo / 'inner').mkdir()
        refused = self.same(support.script('review_target.py'), '--repo', str(repo / 'inner'), 'feature', '--base',
                            'main', env={'CODEX_SESSION_ID': 'smoke-session'})
        self.assertEqual((refused.returncode, refused.stderr), (2, 'review target: --repo must be the checkout root\n'))

    def test_the_decision_clis(self):
        usage = self.same(support.script('decisions.py'), 'classify-wake', '--capture', 'x', env={'ZLOOP_SMOKE': '1'})
        self.assertEqual(usage.returncode, 2)
        self.assertIn('decisions.py: error: the following arguments are required: --repo', usage.stderr)
        missing = self.base / 'missing.jsonl'
        refused = self.same(support.script('decision_journal.py'), 'inspect', '--journal', str(missing), '--decision-id',
                            'd1', env={'ZLOOP_SMOKE': '1'})
        self.assertEqual((refused.returncode, refused.stderr), (2, f'[Errno 2] No such file or directory: {str(missing)!r}\n'))

    def test_the_spend_cli(self):
        state = self.base / 'workers.sqlite'
        support.write_attempts(state, [])
        report = self.same(support.script('workstream_spend.py'), '--state', str(state), '--claude-root', str(self.base),
                           '--codex-root', str(self.base), '--pi-root', str(self.base), env={'ZLOOP_SMOKE': '1'})
        self.assertEqual(report.returncode, 0)
        self.assertEqual(json.loads(report.stdout)['state'], str(state))

    def test_the_route_cli(self):
        usage = self.same(support.script('agent_models.py'), '--repo', str(self.base), env={'ZLOOP_SMOKE': '1'})
        self.assertEqual(usage.returncode, 2)
        self.assertIn('agent_models.py: error: the following arguments are required: --host', usage.stderr)


if __name__ == '__main__':
    unittest.main()
