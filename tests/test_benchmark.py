"""Exercise the benchmark against a tiny pinned checkout with known child processes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class PerformanceContract(unittest.TestCase):
    def test_isolated_spawn_counts(self):
        tool = Path(__file__).resolve().parents[1] / 'benchmarks/test_cost.py'
        with tempfile.TemporaryDirectory() as root:
            def run(*args):
                return subprocess.run(args, cwd=root, capture_output=True, text=True)

            tests = Path(root, 'tests')
            tests.mkdir()
            (tests / 'run_all.py').write_text(
                'import subprocess, sys\nsubprocess.check_call([sys.executable, sys.argv[1]])\n')
            for name in ('status', 'rev-parse'):
                (tests / f'test_{name}.py').write_text(
                    'import subprocess\nfrom unittest.mock import patch\n'
                    'with patch("builtins.print", side_effect=AssertionError):\n'
                    f'    subprocess.check_call(["git", "-C", ".", "{name}"])\n')
            for args in (('init',), ('add', '.'), ('-c', 'user.name=t', '-c', 'user.email=t@example.org',
                                                    'commit', '-m', 'fixture')):
                run('git', *args).check_returncode()
            sha = run('git', 'rev-parse', 'HEAD').stdout.strip()
            files = ['tests/test_status.py', 'tests/test_rev-parse.py']
            result = run(sys.executable, tool, sha, '--trace', *files)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([r['counts'] for r in rows],
                             [{'python': 1, 'git status': 1}, {'python': 1, 'git rev-parse': 1}])
            self.assertTrue(all(r['wall'] > 0 and r['user'] + r['sys'] > 0 for r in rows))
            self.assertNotEqual(run(sys.executable, tool, '0' * 40, *files).returncode, 0)
            (tests / 'run_all.py').write_text('pass')
            self.assertNotEqual(run(sys.executable, tool, sha, *files).returncode, 0)


if __name__ == '__main__':
    unittest.main()
