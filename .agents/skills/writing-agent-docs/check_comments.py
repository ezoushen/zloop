#!/usr/bin/env python3
"""Report provenance labels in this repository's comments: review rounds, live runs, incidents and attempt names.

usage: check_comments.py [--root DIR]

standards/code-comments.md puts history in commit messages; a comment states the rule it protects. Every tracked
file is read from the working tree, with no language list, through the common comment markers (#, //, /*, *, --
and docstring quotes); Markdown and JSON belong to check_docs.py, and a symlink is read through its target. A
finding exits 1; a root outside a git repository exits 2.
"""
import argparse
from pathlib import Path
import re
import subprocess
import sys

FIX = 'state the rule the comment protects and put its history in the commit message (standards/code-comments.md)'
# A comment's text: after a marker that opens the line, else after code and whitespace, string literals skipped.
OPENER = re.compile(r'\s*(?:#(?!!)|//+|/\*+|\*(?!\*)|--(?=\s)|"""|\'\'\')\s*(.*)')
INLINE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`|\s(?:#|//|/\*)\s*(.*)')
KEY = r'(?:Re-?review|Review|Live(?: checks?)?|Seen live|(?:Codex|Sonnet|Claude|Opus|Pi) review)'
TAGGED = r'(?:User|Audit|Incident|Retro)'  # a label only with an attribution or number
IDS = r'(?:,?\s+(?:[a-z][\w-]*\s+)?[A-Z]*\d[\w.\'/-]*)+'
PAREN = r'\s*\([^)\n]{1,60}\)'
SUFFIX = f'(?:{IDS}(?:{PAREN})?|{PAREN})'
# Inside a rule's parentheses: a review round, ledger row, run, card or item number, or a run's own note ("x: ...").
ORIGIN = r'(?i:\breview|\bledger\b|\blive\b|\bretro|\boutcome\b|\bcard-|\bcodex\b|\bsonnet\b|\bclaude\b|\bpi\b)|\b[TRGF]\d|:(?=\s)'
LABEL = re.compile('|'.join((
    f'{KEY}(?:{SUFFIX})?\\s*:|(?:{KEY}|{TAGGED}){SUFFIX}(?:\\s*:|\\.?\\s*$)',
    r'Rule\s*\((?=[^)\n]*?(?:' + ORIGIN + r'))(?:[^)\n]*\)\s*:|[^)\n:]*:)',
    r'(?:Decision|Gap|Finding|Follow-up) \d+\b[^:\n]{0,40}:',
    r'E\d+(?: D\d+)?(?:\s*:|(?: \w+)? (?:builder|reviewer|verifier)\b[^:\n]{0,20}:)',
)))
# Anywhere in a comment's text: a date, a ledger row, a review attribution, an item number, a live run.
EMBEDDED = re.compile('|'.join((
    r'\b20\d\d-[01]\d-[0-3]\d(?!\d)',
    r'\bledger [A-Z]\d+\b',
    r'\((?:(?:Codex|Sonnet|Claude|Opus|Pi) review|Re-?review|Review\b)[^)\n]{0,40}\)?',
    r'\(T\d+(?:\.\d+)?[),]',
    r'\bLive \([^)\n]{1,50}\):',
)))


def comment_text(line):
    match = OPENER.match(line)
    if match:
        return match.group(1)
    return next((token.group(1) for token in INLINE.finditer(line) if token.group(1) is not None), None)


def labels(text):
    """(line number, label) for each comment line in the text that carries a provenance label."""
    for number, line in enumerate(text.splitlines(), 1):
        body = comment_text(line)
        match = body is not None and (LABEL.match(body) or EMBEDDED.search(body))
        if match:
            yield number, match.group(0).rstrip()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    root = parser.parse_args().root
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], capture_output=True)
    if listed.returncode:
        print(f'check_comments.py: not a git repository: {root}', file=sys.stderr)
        return 2
    found = 0
    for name in sorted(listed.stdout.decode().split('\0')):
        path = root / name
        if not name or path.suffix in ('.md', '.json') or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b'\0' in data:  # binary
            continue
        for number, label in labels(data.decode('utf-8', 'replace')):
            print(f'{name}:{number}: error provenance-label "{label}": {FIX}')
            found += 1
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
