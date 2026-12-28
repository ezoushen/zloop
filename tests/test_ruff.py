#!/usr/bin/env python3
"""No tracked Python file holds an unused import, an unused variable or a redefinition, by the pinned ruff."""
from importlib.metadata import version
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import support

# Unused import, unused local variable, redefinition of an unused name.
RULES = ('F401', 'F841', 'F811')


def ruff(paths, cwd=support.ROOT):
    """Report, never repair, what RULES find in paths; no user configuration or cache takes part."""
    return subprocess.run([sys.executable, '-m', 'ruff', 'check', '--isolated', '--no-cache', '--output-format', 'concise',
                           '--select', ','.join(RULES), '--', *paths], cwd=cwd, capture_output=True, text=True)


class Ruff(unittest.TestCase):
    def test_the_tracked_python_files_are_clean(self):
        # Named files, so no exclude or ignore rule can leave one out.
        files = subprocess.run(['git', 'ls-files', '-z', '--', '*.py'], cwd=support.ROOT, capture_output=True, text=True,
                               check=True).stdout.split('\0')[:-1]
        self.assertIn('tests/test_ruff.py', files)
        found = ruff([name for name in files if (support.ROOT / name).exists()])
        self.assertEqual(found.returncode, 0, found.stdout + found.stderr)

    def test_each_rule_fails_on_its_own_violation(self):
        for rule, source in (('F401', 'import os\n'),
                             ('F841', 'def f():\n    unused = 1\n'),
                             ('F811', 'def f():\n    pass\n\n\ndef f():\n    pass\n')):
            with self.subTest(rule), tempfile.TemporaryDirectory() as folder:
                Path(folder, 'seeded.py').write_text(source)
                found = ruff(['seeded.py'], cwd=folder)
                self.assertEqual((found.returncode, re.findall(r'F\d+', found.stdout)), (1, [rule]),
                                 found.stdout + found.stderr)
                self.assertEqual(Path(folder, 'seeded.py').read_text(), source)

    def test_the_test_requirements_pin_the_ruff_that_runs(self):
        pins = re.findall(r'(?m)^ruff==(\S+)$', (support.ROOT / 'tests/requirements.txt').read_text())
        self.assertEqual(pins, [version('ruff')])


if __name__ == '__main__':
    unittest.main()
