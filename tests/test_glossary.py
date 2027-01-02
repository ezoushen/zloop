#!/usr/bin/env python3
"""Domain terms settle into the repository's GLOSSARY.md, and every phase uses them."""
import json
import re
import subprocess
import sys
import unittest

import support
from support import prose

ROOT = support.ROOT
CHECKER = ROOT / '.agents/skills/writing-agent-docs'
sys.path.insert(0, str(CHECKER))
import check_docs  # noqa: E402
GLOSSARY = ROOT / 'runtime/domain/glossary.md'
MAP = ROOT / 'GLOSSARY-MAP.md'
# zloop's vocabulary is split by reader: the workflow's terms at the root, routing's beside the routing docs.
GLOSSARIES = [ROOT / name for name in json.loads((CHECKER / 'config.json').read_text())['glossary']]


def vocabulary():
    """[(term, body)] of every glossary, in the order the checker reads them."""
    return [entry for glossary in GLOSSARIES
            for entry in re.findall(r'^\*\*([^*\n]+)\*\*:\n(.*?)(?=^\*\*|^#|\Z)', glossary.read_text(), re.M | re.S)]


class ZloopGlossary(unittest.TestCase):
    def test_effort_is_model_reasoning_and_maps_to_routing_thinking(self):
        entries = dict(vocabulary())
        definition = ' '.join(entries['Effort'].partition('_Avoid_:')[0].split())
        for meaning in ("model's reasoning effort", 'routing configuration', '`thinking`'):
            with self.subTest(meaning=meaning):
                self.assertIn(meaning, definition)

    def test_an_effort_level_is_a_steps_thoroughness_not_the_models_effort(self):
        text = (ROOT / 'GLOSSARY.md').read_text()
        entries = dict(re.findall(r'^\*\*([^*\n]+)\*\*:\n(.*?)(?=^\*\*|^#|\Z)', text, re.M | re.S))
        definition = ' '.join(entries['Effort level'].partition('_Avoid_:')[0].split())
        for meaning in ('thoroughness', '`low`', '`max`', "a review's", "a dispatch's",
                        "model's reasoning effort"):
            with self.subTest(meaning=meaning):
                self.assertIn(meaning, definition)

    def test_drifted_words_are_avoided_under_their_canonical_terms(self):
        text = (ROOT / 'GLOSSARY.md').read_text()
        entries = dict(re.findall(r'^\*\*([^*\n]+)\*\*:\n(.*?)(?=^\*\*|^#|\Z)', text, re.M | re.S))
        for term, word in (('Workstream', 'effort'), ('Host', 'harness'), ('Attempt', 'run'), ('Orchestrator', 'coordinator')):
            with self.subTest(term=term):
                avoided = entries[term].partition('_Avoid_:')[2].strip().split(', ')
                self.assertIn(word, avoided)

    def test_expert_crew_and_crew_profile_are_defined_once_each(self):
        # Rule: an expert is an agent with the skills one kind of work needs; a crew is the experts one workstream
        # needs; the crew profile is the project's record of which expert and skills each area used.
        text = (ROOT / 'GLOSSARY.md').read_text()
        entries = dict(re.findall(r'^\*\*([^*\n]+)\*\*:\n(.*?)(?=^\*\*|^#|\Z)', text, re.M | re.S))
        for term, meaning in (('Expert', 'agent with the skills'), ('Crew', 'experts'),
                              ('Crew profile', '.scratch/crew.md')):
            with self.subTest(term=term):
                self.assertIn(meaning, entries[term].partition('_Avoid_:')[0])
                self.assertIn('_Avoid_:', entries[term])

    def test_each_domain_concept_has_one_definition_and_avoid_list(self):
        entries = vocabulary()
        terms = [term for term, _ in entries]
        required = {
            'Workstream', 'Ticket', 'Assignment', 'Attempt', 'Job', 'Agent',
            'Builder', 'Researcher', 'Reviewer', 'Verifier', 'Worker', 'Orchestrator', 'Host',
            'Runtime', 'Transport', 'Executor', 'Route', 'Candidate', 'Pool', 'Profile',
            'Router', 'Thinking', 'Effort', 'Effort level', 'Mandate', 'Ledger', 'Alignment',
            'Research Pack', 'Run card', 'Control record', 'Run', 'Phase', 'Checkpoint', 'Decision family', 'Report',
            'Evidence', 'Acceptance criterion', 'Check tier', 'Full gate', 'E2E', 'Board', 'Tracker',
            'Slug', 'Panel', 'Allowance', 'Kind', 'Standard', 'ADR',
            'Goal', 'Human intent', 'Relay', 'Principle', 'Constraint', 'Decision', 'Hinge', 'Veto',
            'Interview', 'Skill', 'Command', 'Session', 'Hook', 'Yield gate', 'Model',
            'Runtime binding', 'Executor type', 'Provider', 'Backend', 'Capacity',
            'Configuration scope', 'Calibration', 'Journal', 'Case', 'Review',
            'Finding', 'Repair', 'Review target', 'Base', 'Head', 'Worktree',
            'Branch', 'PR', 'Approval path', 'Local delivery', 'Project', 'Milestone', 'Issue', 'Focus', 'Depth',
            'Scope', 'Comment policy', 'Standing directive', 'Stop condition', 'Take-over',
            'Autopilot', 'Autofix', 'Review layer', 'Review angle',
            'Reserved decision', 'Grant', 'Assumption', 'Escalation',
        }
        self.assertFalse(required - set(terms), f'missing terms: {sorted(required - set(terms))}')
        self.assertEqual(len(terms), len({term.casefold() for term in terms}),
                         'each concept has one canonical entry')
        for term, body in entries:
            with self.subTest(term=term):
                definition, marker, avoided = body.partition('_Avoid_:')
                self.assertTrue(definition.strip(), 'the term needs a definition')
                self.assertEqual(marker, '_Avoid_:', 'the term needs an Avoid list')
                self.assertTrue(avoided.strip(), 'use none when there are no avoided words')

    def test_routing_and_agent_definitions_match_current_architecture(self):
        # Rule: Agent names all four built-in agents; Transport and Executor type name all four built-in transports
        # (no retired skill/program executors); Profile is flat by agent or job rather than nested by worker runtime.
        entries = dict(vocabulary())
        agent = entries['Agent'].partition('_Avoid_:')[0]
        for role in ('builder', 'researcher', 'reviewer', 'verifier'):
            self.assertIn(role, agent)
        transports = ('`subagent`', '`herdr`', '`t3`', '`orca`')
        transport = entries['Transport'].partition('_Avoid_:')[0]
        exec_type = entries['Executor type'].partition('_Avoid_:')[0]
        for kind in transports:
            self.assertIn(kind, transport)
            self.assertIn(kind, exec_type)
        self.assertNotIn('skill or program', exec_type)
        profile = entries['Profile'].partition('_Avoid_:')[0]
        self.assertIn('flat', profile)
        self.assertNotIn('worker runtime', profile)


class Glossary(unittest.TestCase):
    def test_the_glossary_doc_states_the_format_and_upkeep(self):
        text = prose(GLOSSARY)
        for rule in ('`GLOSSARY.md` at the repository root',
                     '`GLOSSARY-MAP.md` at the root lists the contexts, where each glossary lives and how the contexts relate',
                     '`_Avoid_:`', 'one or two sentences saying what the term is, not what it does',
                     'Only terms specific to this domain', 'no implementation detail',
                     'Create it lazily, when the first term settles',
                     'update it the moment a term settles, never in a batch',
                     "A project's existing glossary convention wins"):
            self.assertIn(rule, text)

    def test_each_phase_writes_or_reads_the_glossary_for_its_part(self):
        link = '](../domain/glossary.md)'
        self.assertIn('add the term to the [glossary' + link + ' the moment it settles',
                      prose('runtime/interview/grilling.md'))
        self.assertIn('[glossary' + link, prose('runtime/interview/authority.md'))
        self.assertIn('[glossary' + link, prose('runtime/interview/record.md'))
        self.assertIn("Use the glossary's terms and avoid its `_Avoid_` words", prose('skills/explain/SKILL.md'))
        ask = prose('runtime/ask/ask.md')
        self.assertIn("the glossary's term in place of an `_Avoid_` word", ask[ask.index('## Re-pitch'):])
        self.assertIn('domain', prose('README.md')[prose('README.md').index('interview, board'):][:200])
        jobs = '](../../../runtime/domain/glossary.md)'
        for job in ('skills/dispatch/jobs/ticket.md', 'skills/review/jobs/repair.md'):
            with self.subTest(job=job):
                text = prose(job)
                self.assertIn(jobs, text)
                self.assertIn('in the same commit that introduces or changes it', text)
        self.assertIn('a term used against its glossary definition, or one of its `_Avoid_` words',
                      prose('skills/review/method.md'))
        for skill in ('skills/align/SKILL.md', 'skills/refine/SKILL.md'):
            self.assertIn('](../../runtime/domain/glossary.md)', prose(skill))

    def test_refine_tells_the_reader_to_take_ticket_words_from_the_glossary(self):
        self.assertIn("Use the project's [glossary](../../runtime/domain/glossary.md) for the words.",
                      prose('skills/refine/SKILL.md'))

    def test_the_readme_concepts_section_links_the_glossary(self):
        readme = (ROOT / 'README.md').read_text()
        concepts = readme.split('## Concepts', 1)[1].split('\n## ', 1)[0]
        self.assertIn('](GLOSSARY.md)', concepts)

    def test_nothing_outside_the_glossary_and_history_says_harness(self):
        found = subprocess.run(
            ['git', 'grep', '-n', '-I', '-i', 'harness',
             '--', '.', ':!journals', ':!GLOSSARY.md', ':!tests/test_glossary.py', ':!tests/support.py'],
            cwd=ROOT, capture_output=True, text=True)
        self.assertIn(found.returncode, (0, 1), found.stderr)
        self.assertEqual('', found.stdout)

    def test_no_script_hook_or_test_uses_an_avoided_identifier_form(self):
        # Rule: a term's avoided word must not survive as an identifier (effort_branch, effortBranch,
        # coordinator_pane). Hyphenated and spaced phrases are the doc checker's; the glossary, this test, history
        # and the one test that asserts a renamed module is gone are the places that name them.
        forms = r'effort_(branch|worktree|slug|spend)|effort(Branch|Worktree|Slug|Spend)|coordinator[_A-Z]'
        found = subprocess.run(
            ['git', 'grep', '-n', '-I', '-E', forms,
             '--', 'scripts', 'hooks', 'tests', ':!tests/test_glossary.py', ':!tests/test_workstream_spend.py'],
            cwd=ROOT, capture_output=True, text=True)
        self.assertIn(found.returncode, (0, 1), found.stderr)
        self.assertEqual('', found.stdout)

    def test_the_doc_checker_reads_the_glossary_and_avoids_the_words_it_lists(self):
        # Rule: the checker is configured with GLOSSARY.md; "effort" and "run" are terms too, so only the longer
        # phrases and "harness" are matched.
        self.assertEqual(GLOSSARIES, [ROOT / 'GLOSSARY.md', ROOT / 'runtime/routing/GLOSSARY.md'])
        avoided = {phrase: term for phrase, term, _ in check_docs.avoided_words(GLOSSARIES)}
        self.assertEqual(avoided['harness'], 'Host')
        self.assertEqual({phrase: avoided[phrase] for phrase in ('effort branch', 'effort worktree', 'effort slug',
                                                                  'effort spend')}, {
            'effort branch': 'Workstream', 'effort worktree': 'Workstream',
            'effort slug': 'Workstream', 'effort spend': 'Workstream'})
        self.assertFalse({'effort', 'run', 'none'} & set(avoided))

    def test_the_map_lists_each_glossary_and_each_fits_one_read(self):
        # Rule: with several contexts, the map at the root lists each context's glossary (the glossary doc's own
        # convention), and each glossary stays within the size every agent doc is held to.
        limit = json.loads((CHECKER / 'config.json').read_text())['max_bytes']
        listed = re.findall(r'\]\(([^)]*GLOSSARY\.md)\)', MAP.read_text())
        self.assertEqual([MAP.parent / name for name in listed], GLOSSARIES)
        for glossary in GLOSSARIES:
            with self.subTest(glossary=glossary.name):
                self.assertLessEqual(len(glossary.read_bytes()), limit)

    def test_no_doc_names_the_old_glossary_file(self):
        found = subprocess.run(
            ['git', 'grep', '-n', '-I', '-E', r'CONTEXT\.md',
             '--', '.', ':!journals', ':!tests/test_glossary.py'],
            cwd=ROOT, capture_output=True, text=True)
        self.assertIn(found.returncode, (0, 1), found.stderr)
        self.assertEqual('', found.stdout)


if __name__ == '__main__':
    unittest.main()
