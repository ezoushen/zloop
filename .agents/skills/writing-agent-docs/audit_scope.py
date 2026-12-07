#!/usr/bin/env python3
"""List what a doc re-audit reads: the files changed since the newest audit/docs-* tag and the files naming them.

usage: audit_scope.py [--root DIR]

Each changed file is read whole, and so is every tracked file that names one by its path or by its basename, since
a claim about changed code can sit anywhere. Source files and Markdown files are printed on separate lines, one for
each remediate run (docs/doc-audit.md). Without an audit tag before HEAD it exits 2.
"""
import argparse
from collections import Counter
from pathlib import Path
import re
import subprocess
import sys


RECORDS = ('docs/adr/', 'docs/rehearsals/')  # read by an audit, never rewritten


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, text=True).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    root = parser.parse_args().root
    found = subprocess.run(['git', '-C', str(root), 'describe', '--tags', '--abbrev=0', '--match', 'audit/docs-*',
                            'HEAD'], capture_output=True, text=True)
    if found.returncode:
        print('audit_scope.py: no audit/docs-* tag before HEAD; audit the whole project instead '
              '(/zloop:remediate --project)', file=sys.stderr)
        return 2
    tag = found.stdout.strip()
    changed = git(root, 'diff', '--no-renames', '--name-only', tag, 'HEAD').split()  # a move is its old and new path
    tracked = git(root, 'ls-files').split()
    basenames = Counter(name.rsplit('/', 1)[-1] for name in tracked)
    terms = set(changed)
    for name in changed:
        base = name.rsplit('/', 1)[-1]
        if basenames[base] <= 1:  # a basename several files share, such as SKILL.md, names none of them
            terms.add(base)
    naming = re.compile(r'(?<![\w-])(?:' + '|'.join(map(re.escape, sorted(terms, key=len, reverse=True))) + r')(?![\w-])')
    tracked = [name for name in tracked if not name.startswith(RECORDS)
               and not (root / name).is_symlink() and (root / name).is_file()]
    read = set(changed) & set(tracked)
    for name in tracked:
        if name not in read and naming.search((root / name).read_text(errors='replace')):
            read.add(name)
    markdown = sorted(name for name in read if name.endswith('.md'))
    source = sorted(read - set(markdown))
    print(f'{tag}: {len(changed)} changed, {len(read)} to read')
    print(' '.join(['source:', *source]))
    print(' '.join(['markdown:', *markdown]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
