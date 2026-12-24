# Implementation review method

The implementation-review owner applies this method once to the eligible batch.
It has two axes, reported separately: **Standards** (does the change follow the
project's documented rules?) and **Spec** (does it do what was accepted?). A change
can pass one and fail the other; merging or reranking them lets one mask the other.

## Pin the range

Use the assignment's pinned `diff_base` and `head`: the change is
`git diff <diff_base>..<head>`, its commits `git log --oneline <diff_base>..<head>`.
Confirm both resolve and the diff is non-empty before reviewing. A tool's default
range or working directory does not establish the target.

## List, then judge

Read the whole range first and list every candidate, on either axis, before you judge any: its class, its anchor and
the question that would settle it, in a file in your evidence directory. A doubt is a reason to list a candidate, not
to leave it out. Then settle each with its repro, trace or disproof; one you meet while judging joins the list. Every
listed candidate ends as a row of the [record](report.md#the-findings-record); at `low`, only the reported ones do.

## Close the class

One mistake in several places is one finding, not one finding per place or per round. When you confirm a candidate:

1. Name its class as the rule it breaks, in words that fit every case, not as what is wrong with one line.
2. Find every other case before you go on. A text search finds only the cases written alike, so also list what must keep
   that rule in the change and in the code it affects (each entry point, path, state and failure exit), and try to break
   the rule at each one. Judge every case like any candidate.
3. Report them in one row: the clearest case as the anchor, every other as an instance, and as the search what finds them
   again. Give each case its own failing path in the axis section, so that a repair can close it.

A case that only a later round names is one this step missed.

## Standards

Sources, in order of authority:

1. The project's documented rules: coding-standards and contributing files, agent
   instruction files (`AGENTS.md`, `CLAUDE.md` and equivalents), and conventions
   recorded in its docs or decisions. A change that contradicts an accepted ADR
   ([ADRs](../../runtime/domain/adr.md)) is a finding, cited with the ADR.
2. zloop's built-in rules, which a documented project rule overrides:
   [code-comments](../../standards/code-comments.md) and
   [tautological-tests](../../standards/kinds/tautological-tests.md), applied as the
   [reviewer](../../agents/reviewer.md) agent describes.
3. The project's [glossary](../../runtime/domain/glossary.md): a term used against its
   glossary definition, or one of its `_Avoid_` words, in names, docs or messages the
   change adds, cited with the glossary line.
4. Simplicity within the change: logic the diff duplicates, and parameters,
   branches or abstractions it adds that nothing in the accepted scope uses.

Skip what the project's tooling already enforces. Each finding cites its source
(file and rule, or the built-in rule) and the hunk, with proof: for duplication,
both hunks; for unused additions, the search showing no caller. A preference
without a documented rule or proof is not a finding.

## Spec

Use the supplied brief, ticket, alignment or accepted decisions. A PR description
is evidence of intent, not an approved requirement. Without a spec, report the axis
as limited and invent no requirements.

Report, quoting the spec line for each:

- requirements missing or only partly implemented;
- behavior the change adds that was not asked for;
- requirements that appear implemented but behave wrongly, each with an executed
  reproduction or a traced failure path.

## Report

Write `## Standards` and `## Spec` as complete sections, then one summary line per
axis: finding count and the most severe finding. Do not pick one winner across
axes. A return-summary length limit applies to the summary only, never to findings
or coverage.
