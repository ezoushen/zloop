#!/usr/bin/env python3
"""check_comments.py finds provenance labels in this repository's comments: each rule on a small fixture repository.

Fixture comments are assembled from a marker and a body, so this file's own lines never read as labelled comments.
"""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import support

CHECKER = support.ROOT / '.agents/skills/writing-agent-docs/check_comments.py'
FIX = 'state the rule the comment protects and put its history in the commit message (standards/code-comments.md)'


def comment(marker, body):
    return f'{marker} {body}\n'


class Fixture(unittest.TestCase):
    """A git repository whose tracked files the checker reads through its command line."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='comment check ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)

    def write(self, name, text, track=True):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if track:
            subprocess.run(['git', '-C', str(self.root), 'add', name], check=True)

    def check(self):
        return subprocess.run([sys.executable, str(CHECKER), '--root', str(self.root)], capture_output=True, text=True)


class Labels(Fixture):

    def test_a_comment_opening_with_a_provenance_label_is_reported_with_its_place_and_fix(self):
        # Rule: review rounds, live runs, incidents and attempt names are history, whatever the comment marker.
        cases = {
            'a.py': (comment('#', 'Review (Codex): a retried send keeps its id.'), 'Review (Codex):'),
            'b.js': (comment('//', 'Audit A5: the report names its target.'), 'Audit A5:'),
            'c.py': (comment('#', 'Re-review F1: the lock is held while reading.'), 'Re-review F1:'),
            'd.sh': (comment('#', 'Live (jose, Pi): a ticket is one file.'), 'Live (jose, Pi):'),
            'e.ts': (comment(' *', 'Codex review: the panel survives a restart.'), 'Codex review:'),
            'f.py': ('"""' + 'Review 6, gap 10: the stop waits once."""\n', 'Review 6, gap 10:'),
            'g.sql': (comment('--', 'Seen live: the index is rebuilt.'), 'Seen live:'),
            'h.py': (comment('#', 'Follow-up 1 (host checks): the blocker holds.'), 'Follow-up 1 (host checks):'),
            'i.py': (comment('#', 'Decision 2: the newest record wins.'), 'Decision 2:'),
            'j.py': (comment('#', 'E4 claude builder 01: the branch stays.'), 'E4 claude builder 01:'),
            'k.py': ('assert sent' + comment('  #', 'Review (Codex).'), 'Review (Codex).'),
            'l.py': (comment('#', 'User (a dated note): the card stays.'), 'User (a dated note):'),
            'm.py': (comment('#', "Re-review 3 (main's rule): the cwd decides."), "Re-review 3 (main's rule):"),
            'n.py': (comment('#', 'Review 1, re-review F1: the branch is gone.'), 'Review 1, re-review F1:'),
            'o.py': (comment('#', 'Gap 22 (gate half), audit A8: attribution decides.'),
                     'Gap 22 (gate half), audit A8:'),
            'p.py': (comment('#', 'Gap 17 on Pi: the extension obeys the check.'), 'Gap 17 on Pi:'),
            'q.py': ('x = 1 ' + '#' + 'Review (Codex): no space after the marker.\n', 'Review (Codex):'),
            'r.js': ('run();' + comment(' /*', 'Review (Codex): a block comment after code. */'), 'Review (Codex):'),
            's.js': ('run();' + comment(' //', 'Live (a run): a line comment after code.'), 'Live (a run):'),
            't.c': (comment('/*', 'Re-review 2: the buffer is freed. */'), 'Re-review 2:'),
            'u.py': ("'''" + "Review (Codex): a docstring in single quotes.'''\n", 'Review (Codex):'),
            'v.py': ('r"""' + 'Review (Codex): a raw docstring."""\n', 'Review (Codex):'),
            'w.py': ('half = n // 2' + comment('  #', 'Review (Codex): after floor division.'), 'Review (Codex):'),
            'x.py': (comment('#', 'Sonnet review: the order holds.'), 'Sonnet review:'),
            'y.py': (comment('#', 'Claude review: the order holds.'), 'Claude review:'),
            'z.py': (comment('#', 'Opus review: the order holds.'), 'Opus review:'),
            'za.py': (comment('#', 'Pi review: the order holds.'), 'Pi review:'),
            'zb.py': (comment('#', 'E4 D5: the builder writes the report.'), 'E4 D5:'),
            'zc.py': (comment('#', 'E4: the worker starts in its directory.'), 'E4:'),
            'zd.py': (comment('#', 'E2 pi reviewer 03: the verdict stands.'), 'E2 pi reviewer 03:'),
            'ze.py': (comment('#', 'E5 verifier: the gate ran.'), 'E5 verifier:'),
        }
        for name, (text, _) in cases.items():
            self.write(name, text)
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        for name, (_, label) in cases.items():
            with self.subTest(name=name):
                self.assertIn(f'{name}:1: error provenance-label "{label}": {FIX}', lines)
        self.assertEqual(len(lines), len(cases), result.stdout)

    def test_a_rule_tagged_with_its_origin_is_reported_and_one_naming_its_contract_stays(self):
        # Rule: a review round, ledger row, run or card named in a rule's parentheses is history; a bare rule, a
        # number or the contract it comes from is not (standards/code-comments.md keeps an ADR citation).
        tagged = {'a.py': 'Rule (second review):', 'b.py': 'Rule (ledger A1):', 'c.py': 'Rule (card-confirm):',
                  'd.py': 'Rule (T12.2):', 'e.py': 'Rule (live check):', 'f.py': 'Rule (outcome B):',
                  'f2.py': 'Rule (kit R06/R10):', 'f3.py': 'Rule (gap G7):', 'f4.py': 'Rule (F2 fix):',
                  'f5.py': 'Rule (on Pi):'}
        kept = {'g.py': 'Rule: a header has a type.', 'h.py': 'Rule 2: the newest record wins.',
                'i.py': 'Rule (standards/titles.md): a title names its outcome.',
                'j.py': "Rule (git's summary-line convention): at most 72 characters.",
                'k.py': 'Rule (ADR 0022): a sandbox is proven before launch.',
                'l.py': 'Rule (https://example.org/spec#retries): three retries.',
                'm.py': 'Rule (agents/reviewer.md): a finding quotes its evidence.',
                'n.py': 'Rule (ADR 0022: sandbox isolation): a sandbox is proven before launch.'}
        for name, body in {**tagged, **kept}.items():
            self.write(name, comment('#', body if body in kept.values() else body + ' the rule.'))
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'{name}:1: error provenance-label "{label}": {FIX}' for name, label in tagged.items()])

    def test_provenance_inside_a_comment_is_reported_and_the_same_text_in_code_is_not(self):
        # Rule: a date, a ledger row, a review attribution or an item number in a comment's text is history too; a
        # string or code holding the same text is no comment, though a comment follows it on the line.
        found = {'a.py': (comment('#', 'Kept since 2026-11-07, when the runner moved.'), '2026-11-07'),
                 'a2.py': (comment('#', 'Seen at 2026-11-07T10:00Z on the runner.'), '2026-11-07'),
                 'b.py': (comment('#', 'The order matters (ledger R17).'), 'ledger R17'),
                 'c.js': (comment('//', 'A retry keeps its id (Codex review: lost ids).'), '(Codex review: lost ids)'),
                 'd.py': (comment('#', 'The lock is held while reading (T10).'), '(T10)'),
                 'd2.py': (comment('#', 'The session alone decides (T10, replacing the cwd).'), '(T10,'),
                 'e.py': (comment('#', 'The pane closes first; Live (a run): the tab stayed.'), 'Live (a run):')}
        for name, (text, _) in found.items():
            self.write(name, text)
        self.write('f.py', 'DATE = "2026-11-07"\nprint("Review (Codex): rerun")\nROW = "ledger R17 (T10)"\n'
                   'MSG = "see # Review (Codex): x"\nPATH = \'a // 2026-11-07 here\'\n')
        self.write('h.js', 'const x = `see // Review (Codex): an example`;\n')
        found['g.py'] = ('print("it\'s")' + comment('  #', 'Review (Codex): the quote is closed.'), 'Review (Codex):')
        self.write('g.py', found['g.py'][0])
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [f'{name}:1: error provenance-label "{label}": {FIX}' for name, (_, label) in found.items()])

    def test_every_staged_text_file_is_read_whatever_its_language_and_markdown_json_binaries_untracked_are_not(self):
        # Rule: no language list decides what is read, since a list silently skips every language it lacks;
        # Markdown is check_docs.py's and JSON has no comments, what the index holds is judged (what the next commit records,
        # whatever the working tree says), and a symlink is read through its target alone.
        found = {'tool': '#!/bin/sh\n' + comment('#', 'Review (Codex): the flag is required.'),
                 'src/lib.rs': comment('//', 'Audit A5: the buffer is bounded.'),
                 'ci.yaml': comment('#', 'Live (a run): the cache is keyed by version.'),
                 'staged.py': comment('#', 'Review (Codex): staged, then cleaned on disk.'),
                 'gone.py': comment('#', 'Review (Codex): deleted on disk, still staged')}
        for name, text in found.items():
            self.write(name, text)
        (self.root / 'staged.py').write_text('clean = True\n')
        (self.root / 'gone.py').unlink()
        self.write('edited.py', 'clean = True\n')
        (self.root / 'edited.py').write_text(comment('#', 'Review (Codex): not staged yet'))
        self.write('notes.md', comment('#', 'Review (Codex): a heading'))
        self.write('GUIDE.MD', comment('#', 'Review (Codex): a heading'))
        self.write('data.json', '{"a": 1}' + comment(' #', 'Review (Codex): x'))
        self.write('LIST.JSON', '{"a": 1}' + comment(' #', 'Review (Codex): x'))
        (self.root / 'blob.bin').write_bytes(b'\0\1\n' + comment('#', 'Review (Codex): x').encode())
        subprocess.run(['git', '-C', str(self.root), 'add', 'blob.bin'], check=True)
        self.write('draft.py', comment('#', 'Review (Codex): not added yet'), track=False)
        (self.root / 'alias.rs').symlink_to('src/lib.rs')
        subprocess.run(['git', '-C', str(self.root), 'add', 'alias.rs'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'update-index', '--add', '--cacheinfo',
                        '160000,' + '1' * 40 + ',vendor/lib'], check=True)  # a submodule whose commit is elsewhere
        result = self.check()
        self.assertEqual((result.returncode, result.stderr), (1, ''), result.stdout)
        self.assertEqual(sorted(line.split(':')[0] for line in result.stdout.splitlines()), sorted(found))
        self.assertIn('tool:2: error provenance-label', result.stdout)

    def test_a_comment_that_only_starts_with_a_label_word_is_not_a_label(self):
        # Rule: the label shape is the word with an attribution, a number or nothing before its colon (User and
        # Audit need an attribution or number); a sentence that begins with the word is a comment's ordinary text.
        for name, text in {'a.py': comment('#', 'Review target: the pinned base and head.'),
                           'b.py': comment('#', 'User-facing text: what the panel prints.'),
                           'c.py': comment('#', 'Live processes are listed first: newest at the top.'),
                           'd.py': '"""Decision table: one row per state."""\n',
                           'e.py': comment('#', 'Reviewer (any): the one that collected.'),
                           'f.py': comment('#', 'the report goes back for') + comment('#', 'review.'),
                           'g.py': comment('#', 'Users (several): each keeps a row.'),
                           'h.py': comment('#', 'User: the account that owns the token.'),
                           'j.py': comment('#', 'Audit: the log keeps every write.'),
                           'k.py': comment('#', 'Finding 0 rows: the query matched nothing.')}.items():
            self.write(name, text)
        result = self.check()
        self.assertEqual((result.returncode, result.stdout), (0, ''), result.stderr)

    def test_python_docstring_continuations_report_provenance_at_the_actual_line(self):
        self.write('lifecycle.py', (
            'def t3_mcp():\n'
            '    """Return the structured result for an environment-targeted thread, or\n'
            '    raise ValueError when the credential is missing or expired\n'
            '    (ledger A2)."""\n'
        ))
        self.write('test_lifecycle.py', (
            'class LinkedThread:\n'
            '    """A route targeting a linked environment:\n'
            '    (the local CLI answers only local threads — ledger A1); the endpoint is addressed by T3_MCP_URL, and the\n'
            '    call arguments carry only thread-scoped fields (no environmentId — ledger A8)."""\n'
        ))
        self.write('literal.py', (
            'fixture = """An ordinary string carrying sample data.\n'
            'ledger A2\n'
            '"""\n'
        ))
        self.write('contract.py', (
            '"""The worker checks its launch contract.\n'
            'See ADR 0022 for the sandbox requirement.\n'
            '"""; fixture = "ledger A8"\n'
        ))
        result = self.check()
        self.assertEqual((result.returncode, result.stderr), (1, ''), result.stdout)
        self.assertEqual(result.stdout.splitlines(), [
            f'lifecycle.py:4: error provenance-label "ledger A2": {FIX}',
            f'test_lifecycle.py:3: error provenance-label "ledger A1": {FIX}',
            f'test_lifecycle.py:4: error provenance-label "ledger A8": {FIX}',
        ])

    def test_a_comment_between_concatenated_docstring_literals_is_still_checked(self):
        self.write('receipt.py', (
            'def render():\n'
            '    ("Return the text "\n'
            + comment('     #', 'Review R2: keep the space between words.')
            + '     "for the receipt.")\n'
        ))
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f'receipt.py:3: error provenance-label "Review R2:": {FIX}',
        ])

    def test_a_line_number_counts_newlines_only_and_a_byte_order_mark_or_a_non_utf8_name_is_read(self):
        # Rule: a report names the line an editor shows, so only a newline ends a line (a form feed does not); a
        # byte order mark is no text, and a file name git stores in bytes that are not UTF-8 is still read.
        self.write('a.py', 'a = 1  \x0c\n' + comment('#', 'Review (Codex): the second line.'))
        (self.root / 'b.py').write_bytes(b'\xef\xbb\xbf' + comment('#', 'Review (Codex): the first line.').encode())
        subprocess.run(['git', '-C', str(self.root), 'add', 'b.py'], check=True)
        blob = subprocess.run(['git', '-C', str(self.root), 'hash-object', '-w', '--stdin'], check=True,
                              input=comment('#', 'Audit A5: named in Latin-1.').encode(), capture_output=True)
        subprocess.run(['git', '-C', str(self.root), 'update-index', '--add', '--cacheinfo',
                        b'100644,' + blob.stdout.strip() + b',caf\xe9.py'], check=True)
        result = self.check()
        self.assertEqual((result.returncode, result.stderr), (1, ''), result.stdout)
        self.assertEqual(result.stdout.splitlines(), [
            f'a.py:2: error provenance-label "Review (Codex):": {FIX}',
            f'b.py:1: error provenance-label "Review (Codex):": {FIX}',
            f'caf\ufffd.py:1: error provenance-label "Audit A5:": {FIX}'])

    def test_a_root_outside_a_git_repository_is_invalid_input(self):
        # Rule: the checker judges what git tracks, so without a repository it reports nothing and exits 2.
        with tempfile.TemporaryDirectory(prefix='not a repo ') as other:
            Path(other, 'a.py').write_text(comment('#', 'Review (Codex): x'))
            result = subprocess.run([sys.executable, str(CHECKER), '--root', other], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout), (2, ''), result.stderr)
        self.assertIn('check_comments.py: not a git repository:', result.stderr)


class Repository(unittest.TestCase):

    def test_this_repository_s_comments_carry_no_provenance_label(self):
        # Rule: the suite runs at each pushed commit and in CI, so a label committed past the pre-commit hook stops
        # the push and fails the pull request.
        result = subprocess.run([sys.executable, str(CHECKER), '--root', str(support.ROOT)], capture_output=True,
                                text=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

if __name__ == '__main__':
    unittest.main()
