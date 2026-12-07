#!/usr/bin/env python3
"""List what a doc re-audit reads: the files changed since the last audit/docs-* tag and the files naming them.

usage: audit_scope.py [--root DIR]

Each changed file is read whole, and so is every tracked file that names one by its path, by a basename no other
tracked file has, or by a relative Markdown link, since a claim about changed code can sit anywhere; a move counts as its old and its new path. Source files and Markdown
files are printed on separate lines, quoted for a shell, one for each remediate run (docs/doc-audit.md). Without an
audit tag before HEAD it exits 2.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys


RECORDS = ('docs/adr/', 'docs/rehearsals/')  # what was decided or seen then: never rewritten, so never listed
LINK = re.compile(r'\]\(([^)\s#]+)')


def paths(root, *args):
    """The NUL-separated paths a git command prints, whole: no quoting, spaces kept."""
    out = subprocess.run(['git', '-C', str(root), *args, '-z'], check=True, capture_output=True).stdout
    return [name for name in out.decode('utf-8', 'surrogateescape').split('\0') if name]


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
    changed = paths(root, 'diff', '--no-renames', '--name-only', tag, 'HEAD')
    tracked = paths(root, 'ls-files')
    basenames = Counter(name.rsplit('/', 1)[-1] for name in tracked)
    terms = set(changed)
    for name in changed:
        base = name.rsplit('/', 1)[-1]
        if basenames[base] <= 1:  # a basename several files share, such as SKILL.md, names none of them
            terms.add(base)
    # A name continuing into a longer one, such as SKILL.md.bak, is another file.
    naming = re.compile(r'(?<![\w-])(?:' + '|'.join(map(re.escape, sorted(terms, key=len, reverse=True)))
                        + r')(?![\w-]|\.\w)')
    tracked = [name for name in tracked if not name.startswith(RECORDS)
               and not (root / name).is_symlink() and (root / name).is_file()]
    read = set(changed) & set(tracked)
    for name in tracked if terms else ():  # with no term the pattern would match every file
        text = (root / name).read_text(errors='replace')
        linked = name.endswith('.md') and any(os.path.normpath(os.path.join(os.path.dirname(name), target)) in changed
                                              for target in LINK.findall(text))
        if name not in read and (linked or naming.search(text)):
            read.add(name)
    markdown = sorted(name for name in read if name.endswith('.md'))
    source = sorted(read - set(markdown))
    print(f'{tag}: {len(changed)} changed, {len(read)} to read')
    print(' '.join(['source:', *map(shlex.quote, source)]))
    print(' '.join(['markdown:', *map(shlex.quote, markdown)]))
    return 0


if __name__ == '__main__':
    sys.exit(main())
