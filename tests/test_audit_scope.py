#!/usr/bin/env python3
"""audit_scope.py lists what a doc re-audit reads: each rule on a small fixture repository with an audit tag."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import support

SCOPE = support.ROOT / '.agents/skills/writing-agent-docs/audit_scope.py'
IDENTITY = ['-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'commit.gpgsign=false', '-c', 'tag.gpgsign=false']


class Fixture(unittest.TestCase):
    """A repository audited at a tagged commit, then changed."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='audit scope ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git('init', '-q', '-b', 'main')
        self.files({'scripts/send.py': 'def send():\n    pass\n',
                    'docs/guide.md': '# Guide\n\nRun `scripts/send.py` to send.\n',
                    'tests/test_send.py': '# send.py keeps the order.\n',
                    'docs/other.md': '# Other\n\nNothing about sending.\n',
                    'tools/resend.py': '# resend.py and data_send.py are other files.\n',
                    'notes/run.md': 'python3 "<plugin_root>/scripts/send.py"\n',
                    'tools/links.py': '# docs/other.md lists the rest.\n',
                    'tools/cache.py': '# scripts/send.pyc, send.py-old and pre-send.py are other files.\n'})
        self.commit()
        self.git('tag', '-a', 'audit/docs-2026-01-01', '-m', 'audited')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), *IDENTITY, *args], check=True, capture_output=True,
                              text=True).stdout

    def files(self, contents):
        for name, text in contents.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def commit(self):
        self.git('add', '-A')
        self.git('commit', '-qm', 'change')

    def scope(self, root=None):
        return subprocess.run([sys.executable, str(SCOPE), '--root', str(root or self.root)], capture_output=True,
                              text=True)


class Scope(Fixture):

    def test_the_changed_files_and_the_files_naming_them_are_listed_by_kind(self):
        # Rule: a re-audit reads each changed file whole and every tracked file that names one by its path or its
        # basename, since a claim about changed code can sit anywhere; source and Markdown go to different kinds.
        # The last audit/docs-* tag decides, a lightweight one too, whatever other tags come later, and a file that
        # is not UTF-8 is still read.
        (self.root / 'tools/latin.py').write_bytes(b'# caf\xe9: scripts/send.py\n')
        self.commit()
        self.git('tag', 'audit/docs-2026-02-01')
        self.files({'scripts/send.py': 'def send(retries=3):\n    pass\n'})
        self.commit()
        self.git('tag', '-a', 'v1', '-m', 'a release')
        for root in (self.root, self.root / 'docs'):  # a folder inside the repository lists from its top
            with self.subTest(root=root):
                result = self.scope(root)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(),
                                 ['audit/docs-2026-02-01: 1 changed, 5 to read',
                                  'source: scripts/send.py tests/test_send.py tools/latin.py',
                                  'markdown: docs/guide.md notes/run.md'])

    def test_nothing_changed_since_the_tag_lists_nothing(self):
        # Rule: with no changed file there is no name to look for, so nothing else is read either.
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['audit/docs-2026-01-01: 0 changed, 0 to read', 'source:',
                                                      'markdown:'])

    def test_a_path_with_a_space_or_a_non_ascii_letter_is_listed_whole_and_quoted(self):
        # Rule: git quotes such paths in its plain output; they are read and printed whole, quoted for a shell.
        self.files({'tools/sp ace.py': 'x = 1\n', 'docs/\u00e9t\u00e9.md': '# Summer\n\nSee tools/sp ace.py.\n'})
        self.commit()
        self.git('tag', '-a', 'audit/docs-2026-02-01', '-m', 'audited')
        self.files({'tools/sp ace.py': 'x = 2\n'})
        self.commit()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['audit/docs-2026-02-01: 1 changed, 2 to read',
                                                      "source: 'tools/sp ace.py'", "markdown: 'docs/\u00e9t\u00e9.md'"])


    def test_a_renamed_or_deleted_file_s_old_path_still_finds_the_files_naming_it(self):
        # Rule: a file that names a moved or deleted file now points nowhere, so it is read; the gone path is not.
        self.git('mv', 'scripts/send.py', 'scripts/post.py')
        self.git('rm', '-q', 'docs/other.md')
        self.commit()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ['audit/docs-2026-01-01: 3 changed, 5 to read',
                          'source: scripts/post.py tests/test_send.py tools/links.py',
                          'markdown: docs/guide.md notes/run.md'])

    def test_a_basename_several_tracked_files_share_matches_only_by_its_full_path(self):
        # Rule: a shared name such as SKILL.md says nothing about which file is meant, so only the path counts.
        self.files({'guides/a/SKILL.md': '# A\n', 'guides/b/SKILL.md': '# B\n',
                    'docs/index.md': 'Every SKILL.md is a skill.\n', 'docs/map.md': 'See guides/a/SKILL.md.\n'})
        self.commit()
        self.git('tag', '-a', 'audit/docs-2026-02-01', '-m', 'audited')
        self.files({'guides/a/SKILL.md': '# A, changed\n'})
        self.commit()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ['audit/docs-2026-02-01: 1 changed, 2 to read', 'source:',
                          'markdown: docs/map.md guides/a/SKILL.md'])

    def test_records_are_not_read_again_even_when_they_name_or_are_a_changed_file(self):
        # Rule: ADRs and rehearsals record what was decided or seen then and are never rewritten, so a re-audit
        # leaves them out.
        self.files({'docs/adr/0001-send.md': '# Send retries\n\nscripts/send.py retries.\n',
                    'docs/rehearsals/first.md': '# First\n\nsend.py ran.\n'})
        self.commit()
        self.git('tag', '-a', 'audit/docs-2026-02-01', '-m', 'audited')
        self.files({'scripts/send.py': 'def send(retries=3):\n    pass\n',
                    'docs/adr/0001-send.md': '# Send retries\n\nscripts/send.py retries three times.\n'})
        self.commit()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ['audit/docs-2026-02-01: 2 changed, 4 to read',
                          'source: scripts/send.py tests/test_send.py', 'markdown: docs/guide.md notes/run.md'])

    def test_only_regular_files_on_disk_are_read(self):
        # Rule: a tracked symlink, to a folder or to a file, is read through its target alone, and a file deleted on
        # disk has nothing to read; neither stops the listing.
        (self.root / 'docs/linked').symlink_to('../scripts')
        (self.root / 'alias.py').symlink_to('tests/test_send.py')
        self.git('add', 'docs/linked', 'alias.py')
        self.files({'scripts/send.py': 'def send(retries=3):\n    pass\n'})
        self.commit()
        (self.root / 'docs/other.md').unlink()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         ['audit/docs-2026-01-01: 3 changed, 4 to read',
                          'source: scripts/send.py tests/test_send.py', 'markdown: docs/guide.md notes/run.md'])

    def test_without_an_audit_tag_the_whole_project_is_audited_instead(self):
        # Rule: with no audited head there is nothing to diff against, so the listing refuses and says what to run.
        self.git('tag', '-d', 'audit/docs-2026-01-01')
        result = self.scope()
        self.assertEqual((result.returncode, result.stdout), (2, ''), result.stderr)
        self.assertEqual(result.stderr.strip(), 'audit_scope.py: no audit/docs-* tag before HEAD; audit the whole '
                                                'project instead (docs/doc-audit.md)')

    def test_a_relative_markdown_link_names_its_target_and_a_longer_name_does_not(self):
        # Rule: a link such as ../SKILL.md names the file it resolves to, even under a shared basename, read as the
        # doc checker reads a link (angle brackets, a reference definition, escapes, a query or an anchor); a path
        # that continues into a longer name (SKILL.md.bak) names another file.
        self.files({'guides/a/SKILL.md': '# A\n', 'guides/a/jobs/run.md': 'Back to [the skill](../SKILL.md).\n',
                    'guides/a/jobs/angle.md': 'Back to [the skill](<../SKILL.md>).\n',
                    'guides/a/jobs/ref.md': 'Back to [the skill].\n\n[the skill]: ../SKILL.md\n',
                    'guides/a/jobs/escaped.md': 'Back to [the skill](../SKIL%4C.md).\n',
                    'guides/a/jobs/query.md': 'Back to [the skill](../SKILL.md?plain=1#a).\n',
                    'guides/b/SKILL.md': '# B\n', 'guides/b/jobs/x.md': 'Back to [the skill](../SKILL.md).\n',
                    'notes/bak.md': 'An old copy: guides/a/SKILL.md.bak\n'})
        self.commit()
        self.git('tag', '-a', 'audit/docs-2026-02-01', '-m', 'audited')
        self.files({'guides/a/SKILL.md': '# A, changed\n'})
        self.commit()
        result = self.scope()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'audit/docs-2026-02-01: 1 changed, 6 to read', 'source:',
            'markdown: guides/a/SKILL.md guides/a/jobs/angle.md guides/a/jobs/escaped.md guides/a/jobs/query.md '
            'guides/a/jobs/ref.md guides/a/jobs/run.md'])


if __name__ == '__main__':
    unittest.main()
