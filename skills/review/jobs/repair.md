---
name: repair
agent: builder
inputs: ["worktree", "branch", "head", "report", "findings", "allowed changes", "test seams", "authorization"]
returns: ["## Fixed round"]
independent_of: []
acceptance: false
---

# repair

Fix confirmed in-scope findings on an assigned local branch and record regression
evidence. Review assigns it under `--autofix`; remediation assigns it after proof.

## Inputs

The assignment names the `worktree`, `branch` and starting `head`; the `report`;
the confirmed finding IDs (`findings`) in priority order; the `allowed changes`
(files and behaviors); any priority sources; the accepted `test seams`; and its
`authorization`: an explicit `--autofix` review, or a remediation scope whose
confirmation rule has been met. A remediation repair changes tests and
documentation only.

## Finish line

Read scope and priorities from the report. Fix only the assigned in-scope findings,
in that order. Follow-ups, unverified claims, provisional design choices and
personal preferences are not repair instructions. If the minimal fix needs a
materially wider change, report the boundary and wait for human alignment; don't
refactor around it. Preserve unrelated work.

A finding is its whole class. Repair its anchor and every place its row lists under `instances`, then repeat its `search`
on the repaired tree and look past the hits for the same mistake written another way. Repair each further case within
the allowed changes; with one left outside them, the finding stays open at that boundary.

Use the [TDD standard](../../../standards/tdd.md) at accepted public seams for behavioral repairs; reuse
already accepted project/brief decisions instead of asking again. If a seam/API
choice is genuinely new, obtain that decision before implementing it. Verify
documentation repairs using code-comments and the original finding's evidence. A
comment correction needs no artificial runtime test. For a compatible batch,
establish each behavioral defect's original repro red, apply the smallest repairs
and show those repros green. A remediation test repair follows its kind's Repair
section instead: an expected result from an independent source, run against the
real implementation; if it fails there, stop and report a suspected runtime bug.
Run the checks the assignment tiers for you once for the completed batch: affected
suites, and the full gate only when the assignment names you for it; repeat only
checks invalidated by subsequent changes. Follow check
[planning](../../../runtime/checks/plan.md) and [execution](../../../runtime/checks/run.md)
for snapshot proof, execution output and project-required resource coordination;
do not commit temporary probes just for identity. A repair that introduces or changes a
domain term updates the [glossary](../../../runtime/domain/glossary.md) in the same commit that introduces or changes it.

Before returning, review your own change as if someone else had written it: past repairs broke documentation and
comments more often than code. From the diff against the starting `head`, take every added or changed line and apply:

- [misleading-comments](../../../standards/kinds/misleading-comments.md) to each comment, docstring and documentation
  sentence: open the code it describes and look for the case that makes it false. Do the same for unchanged text that
  your change made false.
- [tautological-tests](../../../standards/kinds/tautological-tests.md) to each test.

Correct what they prove, then check the corrected lines the same way.

Done when every assigned finding is repaired with evidence, or its boundary is
reported, and your own change has passed both kinds.

## Return

Commit scoped repairs on the assigned local branch. Append finding IDs, commits,
commands/results and any unresolved boundaries under `## Fixed round N` in the
existing report, saying of each assigned finding whether it is repaired, open at a
reported boundary or a suspected runtime bug. Under each, name every instance as its row does (`file:line`), with what
closed it, outside any code fence, and give the repeated search with its output in a fence; collection checks the
section as a whole (not per finding, so a place shared by two findings counts once named), refuses a repaired finding
that leaves an instance out, and reads no fenced line as naming one. Add what you checked under both kinds and what that corrected. Never replace the initial evidence or clear the follow-up list.
Return the new head and evidence; only a reviewer closes findings, after checking
the repair. No publication or remote comment submission.
