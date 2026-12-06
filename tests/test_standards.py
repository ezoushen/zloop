#!/usr/bin/env python3
"""The standards module holds criteria only: each kind has four sections and links no job or flow."""
import re
import unittest

import support

ROOT = support.ROOT
STANDARDS = ROOT / 'standards'
KIND_SECTIONS = ['Signal', 'Proof', 'Repair', 'Not a finding']
LINK = re.compile(r'\]\(([^)\s#]+)(?:#[^)\s]*)?\)')


class Standards(unittest.TestCase):
    def kinds(self):
        return sorted((STANDARDS / 'kinds').glob('*.md'))

    def test_the_kinds_are_the_two_built_in_ones(self):
        self.assertEqual([path.stem for path in self.kinds()], ['misleading-comments', 'tautological-tests'])

    def test_each_kind_has_exactly_the_four_sections(self):
        for path in self.kinds():
            with self.subTest(kind=path.name):
                headings = [line[3:].strip() for line in path.read_text().splitlines() if line.startswith('## ')]
                self.assertEqual(headings, KIND_SECTIONS)

    def test_a_kind_links_no_job_or_flow(self):
        for path in self.kinds():
            for target in LINK.findall(path.read_text()):
                with self.subTest(kind=path.name, target=target):
                    resolved = (path.parent / target).resolve().relative_to(ROOT)
                    self.assertNotIn(resolved.parts[0], {'skills', 'agents', 'bootstrap.md'})
                    self.assertNotIn('jobs', resolved.parts)

    def test_agent_docs_stay_language_neutral(self):
        extension = re.compile(r'`\.(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|mts|cts|sh|bash|zsh|sql|go|rs|swift|kt|java|cs|c|cpp|h|rb|php)`')
        docs = [ROOT / 'bootstrap.md'] + [path for folder in ('skills', 'runtime', 'standards', 'agents', 'hosts')
                                          for path in sorted((ROOT / folder).rglob('*.md'))]
        for path in docs:
            with self.subTest(doc=str(path.relative_to(ROOT))):
                text = path.read_text()
                self.assertIsNone(extension.search(text))
                self.assertNotIn('comment_audit', text)
        self.assertFalse((ROOT / 'scripts/comment_audit.py').exists())

    def test_the_comment_kind_alone_says_how_comment_candidates_are_found(self):
        # Rule: comment detection has one owner, the misleading-comments Signal; diff review links it, and the
        # doc checker's rule-restated refuses a sentence of it copied into another doc.
        kind = STANDARDS / 'kinds/misleading-comments.md'
        self.assertEqual(support.rule_owners('kinds.comment-candidates'), [(kind, None)])
        text = ' '.join(kind.read_text().split())
        signal = text[text.index('## Signal'):text.index('## Proof')]
        # Detection reads each file in its own language, counts a line inside an existing block comment and,
        # on a working-tree diff, takes in untracked files.
        for phrase in ('git diff -U0', "in each file's language", 'reading each added line in its file',
                       'count every comment in them as added', 'tokenizer or AST'):
            self.assertIn(phrase, signal)
        # Detection is read-only: untracked files are listed, never added to the index.
        self.assertNotIn('git add -N', signal)
        self.assertIn('](../../../standards/kinds/misleading-comments.md)',
                      (ROOT / 'skills/review/jobs/diff-review.md').read_text())

    def test_the_comment_standard_keeps_the_users_own_comment_rules(self):
        # A deletion guard: these rules are the user's, kept whatever a short trial measures.
        text = ' '.join((STANDARDS / 'code-comments.md').read_text().split())
        for rule in ("Follow the project's comment and documentation conventions first: the documented "
                     'ones, or where none are documented, those evident in the surrounding code',
                     'keep function/interface docs',
                     'only for a constraint that cannot be encoded as a type, assertion, test or lint rule',
                     'Never narrate code or record history',
                     'ADR/ticket/PR identifiers belong in commit messages',
                     'rather than invent a guarantee or weaken the docs to excuse a bug',
                     'Preserve machine-consumed syntax',
                     'The zloop reviewer owns the documentation gate',
                     'Leave unrelated problems as scoped follow-ups'):
            self.assertIn(rule, text)
        # The ticket job sends documentation-only work to these checks.
        self.assertIn("Documentation-only work uses code-comments' checks",
                      ' '.join((ROOT / 'skills/dispatch/jobs/ticket.md').read_text().split()))
        self.assertIn("re-read them against the contract, implementation and callers, and run the project's "
                      'existing doc checks', text)

    def test_a_scan_counts_its_items_and_asks_before_it_samples(self):
        # A per-item proof too large for the workers is the user's cost decision, not a silent sample.
        remediate = ' '.join((ROOT / 'skills/remediate/SKILL.md').read_text().split())
        self.assertIn('count the items the kind checks one by one: every test for tautological-tests, '
                      'every comment block or docstring for misleading-comments', remediate)
        self.assertIn('size the audit partitions by that count', remediate)
        self.assertIn('assign a reviewer the [audit](jobs/audit.md) job per module, split or merged by item count',
                      remediate)
        # The condition and the question are pinned together, so an inverted condition fails.
        self.assertIn('If those per-item checks (the Proof checklist for each test, the reading of each comment block '
                      'against its code) cannot be completed for every counted item with the available workers and '
                      'allowance, [ask the user](../../runtime/ask/ask.md) before detection', remediate)
        self.assertIn('An accepted sample becomes the inventory, and every item outside it is reported as unscanned.',
                      remediate)
        self.assertIn("Never sample, or screen by pattern, in place of the per-item checks without the user's "
                      'agreement.', remediate)

    def test_coverage_is_counted_per_item_and_a_generated_verdict_covers_nothing(self):
        # A file can be "inventoried" while most of its tests were never read.
        remediate = ' '.join((ROOT / 'skills/remediate/SKILL.md').read_text().split())
        self.assertIn("reconcile the inventory against the workers' coverage item by item", remediate)
        self.assertIn('a test without its checklist, or a comment block not read against its code, '
                      'is uncovered, not clean', remediate)
        self.assertIn('A generated or default verdict covers nothing.', remediate)
        audit = ' '.join((ROOT / 'skills/remediate/jobs/audit.md').read_text().split())
        self.assertIn('every item the kind checks one by one has a recorded observation', audit)
        self.assertIn("each item's recorded observation or the path of the file that holds them", audit)
        # An accepted sample is a list of items, so the job checks those items and no others.
        self.assertIn('or the items of a sample the user accepted, which bounds the job', audit)
        self.assertIn('the location of every item without one; a generated or default verdict is not an observation',
                      audit)

    def test_comment_signal_names_the_claims_that_go_stale_first(self):
        kind = ' '.join((STANDARDS / 'kinds/misleading-comments.md').read_text().split())
        signal = kind[kind.index('## Signal'):kind.index('## Proof')]
        self.assertIn('Numbers, counts and absolute words (all, every, only, never) go stale first', signal)

    def test_a_failing_hosted_check_is_reproduced_where_it_fails_before_product_changes(self):
        # Rule: a repair for a hosted-only failure starts from that runner's environment or its log, not a local guess.
        text = support.prose('standards/pr.md').lower()
        self.assertIn('reproduce it where it fails, in an environment matching that runner or with the job\'s own '
                      'commands, or confirm its cause from the job\'s log, before changing product code', text)
        self.assertNotIn('reproduce the full failing ci job locally', text)

    def test_the_three_standards_exist(self):
        for name in ('code-comments.md', 'documentation.md', 'pr.md'):
            self.assertTrue((STANDARDS / name).is_file(), name)

    def test_the_comment_rules_have_no_separate_sources_file(self):
        self.assertFalse((STANDARDS / 'code-comments-sources.md').exists())
        self.assertNotIn('code-comments-sources', (STANDARDS / 'code-comments.md').read_text())

    def test_the_comment_rules_reach_writers_and_reviewers_as_a_core_skill_not_a_skill_folder(self):
        import agent_defs
        agents = agent_defs.load(ROOT)['agents']
        for name in ('builder', 'reviewer'):
            self.assertIn('standards/code-comments.md', agents[name]['core_skills'], name)
        self.assertFalse((ROOT / 'skills/code-comments').exists())

    def test_housekeeping_points_at_the_documentation_standard(self):
        skill = (ROOT / 'skills/housekeeping/SKILL.md').read_text()
        self.assertIn('](../../standards/documentation.md)', skill)
        self.assertNotIn('A dated correction appended below stale guidance', skill)


if __name__ == '__main__':
    unittest.main()
