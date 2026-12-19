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
subprocess.run([sys.executable, '-c', 'import sys; print("child out"); print("child err", file=sys.stderr)'])
print('to stderr', file=sys.stderr)
sys.exit(sys.argv[1])
'''

    def test_a_probe_answers_the_same_in_process_and_as_a_process(self):
        probe = self.write('probe.py', self.PROBE)
        self.write('sibling.py', "NAME = 'found beside the script'\n")
        for argv, env in ((['3'], dict(os.environ, PROBE='given')), (['0'], {'PROBE': 'alone'}),
                          (['ends badly'], None)):
            with self.subTest(argv=argv):
                expected = spawned(probe, *argv, env=env, input='typed\n', cwd=self.base)
                got = support.run_cli(probe, *argv, env=env, input='typed\n', cwd=self.base)
                self.assertEqual((got.returncode, got.stdout, got.stderr),
                                 (expected.returncode, expected.stdout, expected.stderr))
        self.assertEqual(expected.returncode, 1)
        self.assertIn('ends badly', got.stderr)
        self.assertIn('child out', got.stdout)

    def test_the_caller_keeps_its_own_argv_environment_cwd_and_path(self):
        probe = self.write('probe.py', "import os, sys\nos.environ['LEAKED'] = '1'\nsys.path.append('/leaked')\n"
                                       "sys.argv.append('leaked')\nos.chdir('/')\n")
        before = (list(sys.argv), dict(os.environ), os.getcwd(), list(sys.path), sys.modules['__main__'])
        self.assertEqual(support.run_cli(probe, cwd=self.base, env={'PATH': os.environ['PATH']}).returncode, 0)
        self.assertEqual(support.run_cli(probe).returncode, 0)
        self.assertEqual((list(sys.argv), dict(os.environ), os.getcwd(), list(sys.path), sys.modules['__main__']),
                         before)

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
        # A new functools.cache or module-level memo must join the driver's reset list, or this names it.
        cached = set()
        for path in [*support.SCRIPTS.glob('*.py'), *support.HOOKS.glob('*.py')]:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.FunctionDef) and any(
                        ast.unparse(decorator) in ('cache', 'functools.cache', 'lru_cache', 'functools.lru_cache')
                        or ast.unparse(decorator).startswith(('lru_cache(', 'functools.lru_cache('))
                        for decorator in node.decorator_list):
                    cached.add((path.stem, node.name))
        self.assertEqual(cached, set(support.CACHED))


if __name__ == '__main__':
    unittest.main()
