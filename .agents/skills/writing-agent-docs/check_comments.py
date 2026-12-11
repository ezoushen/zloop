#!/usr/bin/env python3
"""Report provenance labels in this repository's comments: review rounds, live runs, incidents and attempt names.

usage: check_comments.py [--root DIR]

standards/code-comments.md puts history in commit messages. The check reads common comment markers (#, //,
/*, *, -- and docstring quotes) from the index and uses Python syntax to read docstring continuation lines.
Markdown is checked by check_docs.py. JSON, symlinks and submodules are skipped.
A finding exits 1. A root outside a git repository exits 2.
"""
import argparse
import ast
from pathlib import Path
import re
import subprocess
import sys

FIX = 'state the rule the comment protects and put its history in the commit message (standards/code-comments.md)'
# A comment's text: after a marker that opens the line, else after each marker that follows code and whitespace (a
# floor division's // comes before a # comment), string literals skipped.
OPENER = re.compile(r'\s*(?:#(?!!)|//+|/\*+|\*(?!\*)|--(?=\s)|[rRbBuUfF]{0,2}(?:"""|\'\'\'))\s*(.*)')
INLINE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`|\s(?:#|//|/\*)\s*(?=(.*))')
NAMES = r'(?:Codex|Sonnet|Claude|Opus|Pi)'  # the hosts and models that review this project's changes
KEY = f'(?:Re-?review|Review|Live(?: checks?)?|Seen live|{NAMES} review)'
TAGGED = r'(?:User|Audit)'  # a label only with an attribution or number
IDS = r'(?:,?\s+(?:[a-z][\w-]*\s+)?[A-Z]*\d[\w.\'/-]*)+'
PAREN = r'\s*\([^)\n]{1,60}\)'
SUFFIX = f'(?:{IDS}(?:{PAREN})?|{PAREN})'
# Inside a rule's parentheses: a review round, ledger row, run, card or item number; a word in a path (after a slash)
# names a contract, such as standards/review.md.
ORIGIN = f'(?i:(?<!/)\\b(?:review|(?:ledger|live|outcome|{NAMES})\\b|card-))|\\b[TRGF]\\d'
LABEL = re.compile('|'.join((
    f'{KEY}(?:{SUFFIX})?\\s*:|(?:{KEY}|{TAGGED}){SUFFIX}(?:\\s*:|\\.?\\s*$)',
    r'Rule\s*\((?=[^)\n]*?(?:' + ORIGIN + r'))(?:[^)\n]*\)\s*:|[^)\n:]*:)',
    r'(?:Decision|Gap|Follow-up) \d+\b[^:\n]{0,40}:',
    r'E\d+(?: D\d+)?(?:\s*:|(?: \w+)? (?:builder|reviewer|verifier)\b[^:\n]{0,20}:)',
)))
# Anywhere in a comment's text: a date, a ledger row, a review attribution, an item number, a live run.
EMBEDDED = re.compile('|'.join((
    r'\b20\d\d-[01]\d-[0-3]\d',
    r'\bledger [A-Z]\d+\b',
    r'\((?:' + NAMES + r' review|Re-?review|Review\b)[^)\n]{0,40}\)?',
    r'\(T\d+(?:\.\d+)?[),]',
    r'\bLive \([^)\n]{1,50}\):',
)))


def comment_texts(line):
    match = OPENER.match(line)
    if match:
        return [match.group(1)]
    return [token.group(1) for token in INLINE.finditer(line) if token.group(1) is not None]


def docstring_continuations(text):
    """Map each Python docstring continuation line to its closing byte column, or None for the whole line."""
    if '\r' in text.replace('\r\n', ''):  # Python counts lone carriage returns as newlines, unlike this check.
        return {}
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {}
    continuations = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if ast.get_docstring(node, clean=False) is None:
            continue
        value = node.body[0].value
        if value.lineno < value.end_lineno:
            for number in range(value.lineno + 1, value.end_lineno):
                continuations[number] = None
            continuations[value.end_lineno] = value.end_col_offset
    return continuations


def labels(text, *, python_source=False):
    """(line number, label) for each comment line in the text that carries a provenance label."""
    continuations = docstring_continuations(text) if python_source else {}
    for number, line in enumerate(text.split('\n'), 1):  # only a newline ends a line in an editor's numbering
        if number in continuations:
            end = continuations[number]
            body, line = line, ''
            if end is not None:
                raw = body.encode('utf-8')
                body = raw[:end].decode('utf-8').removesuffix('"""').removesuffix("'''")
                line = raw[end:].decode('utf-8')
            body = body.lstrip()
            match = LABEL.match(body) or EMBEDDED.search(body)
            if match:
                yield number, match.group(0).rstrip()
                continue
        bodies = comment_texts(line)
        match = next(filter(None, map(LABEL.match, bodies)), None)
        if bodies and not match:
            match = EMBEDDED.search(bodies[0])
        if match:
            yield number, match.group(0).rstrip()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    root = parser.parse_args().root
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '--stage', '-z'], capture_output=True)
    if listed.returncode:
        print(f'check_comments.py: not a git repository: {root}', file=sys.stderr)
        return 2
    files = []  # (name, blob) of each regular file, in the index's order
    for entry in filter(None, listed.stdout.split(b'\0')):
        info, name = entry.split(b'\t', 1)
        mode, blob, _ = info.split()
        if mode in (b'100644', b'100755') and not name.lower().endswith((b'.md', b'.json')):
            files.append((name, blob))
    batch = subprocess.run(['git', '-C', str(root), 'cat-file', '--batch'], capture_output=True, check=True,
                           input=b''.join(blob + b'\n' for _, blob in files)).stdout
    found = start = 0
    for name, _ in files:  # each object: "<blob> blob <size>", its bytes, a newline
        end = batch.index(b'\n', start) + 1
        data = batch[end:end + int(batch[start:end].split()[2])]
        start = end + len(data) + 1
        if b'\0' in data:  # binary
            continue
        for number, label in labels(data.decode('utf-8-sig', 'replace'), python_source=name.lower().endswith(b'.py')):
            print(f'{name.decode("utf-8", "replace")}:{number}: error provenance-label "{label}": {FIX}')
            found += 1
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
