# Review effort levels

<!-- rule: review.default-level = high -->
A review runs at one effort level: the thoroughness of the review, not the model's
reasoning effort. [`--effort`](SKILL.md) selects it, a missing level is `high`, and the
shared procedure reads this table when it plans reviewers.

| Level | Reviewers | Findings reported | Verification | Extra pass |
|---|---|---|---|---|
| low | one reviewer pass, both axes | only findings the reviewer proved itself, at most 4, surest first, and how many candidates it left out | the reviewer's own executed reproduction or traced failure path; assigns no reproduce job | none |
| medium | one reviewer pass, both axes | every finding, each with the reviewer's own verdict: CONFIRMED with its evidence, else UNVERIFIED | the reviewer's own; assigns no reproduce job | none |
| high (default) | one exhaustive pass, both axes | every finding | disputed or hard findings go to a reproduce job | none |
| xhigh | one reviewer per angle | every finding | every finding reproduced, one finding per job: CONFIRMED and UNVERIFIED kept, FALSE-POSITIVE dropped with its verdict recorded | one sweep reviewer given the verified list; its new findings are reproduced too |
| max (only when the user asks) | one reviewer per angle and module | every finding | as xhigh | as xhigh |

Repair and clean rules hold at every level: only CONFIRMED findings are repaired and an
UNVERIFIED one keeps its usual handling. `review_status: clean` at `low` means its reported
findings are closed, and the report names what the level left out.

## Full reads and delta passes

A full read covers the change from its merge base. Round 1 is one. When it left a confirmed finding open, another session
does a second after the repairs. Every later round is a delta pass: its `diff_base` is the head the round before reviewed. A
moved merge base starts again with a full read. An amend, rebase or reset that drops a reviewed commit drops what was
settled there: the next pass lists those findings again.

A delta pass applies the whole job, both axes and the documentation gate, to `diff_base..head` and what that affects:

- **Each earlier finding still open:** check its anchor and every instance at this head, then repeat its `search` over the
  whole tree and look past the hits for the same mistake reached another way, in unchanged code too.
- **Each changed line:** follow its callers and consumers, and find unchanged comments, documentation and tests that the
  change made false.
- Leave the rest of the change unread; the full reads cover it. Coverage names only the changed files and what they affect.

From the fourth round on, first write the earlier rounds' common cause and an approach not tried yet, then review by that
approach. Each open row carries both, as `common_cause` and `approach`.

The orchestrator assigns the rounds:

- **Second full read:** a new reviewer session, never a retained one.
- **Every later round:** the assignment names the round number and the findings still open, with their rows. A
  [reproduce](jobs/reproduce.md) job's verdict counts like a reviewer's, from the round that first listed the finding.
- **Delta pass:** it gets the `changed files` of its own range. After a round that ends `incomplete`, the next pass starts
  where that one did.
- **In every round,** one pass has the `angle` `all` or `sweep`.

Delivery joins the passes by the `diff_base` and `head` each was assigned, from the merge base to the final head. It
refuses a gap, a missing second full read and a confirmed finding that no later pass closed or made a follow-up, and sets
no limit on rounds.

## Angles

A per-angle review splits by this fixed list, one reviewer each: **Standards** and
**Spec**, the [method](method.md)'s two axes, then the [layers](layers.md)' cross-cutting
lenses **Security**, **Testability**, **Integrity** and **Maintainability**. Six angles,
countable; none is added, split or merged by a reviewer. A lens angle (Security,
Testability, Integrity, Maintainability) applies both axes through that lens. The
documentation gate and the tautological-test and comment checks belong to the Standards
angle, and the sweep re-checks them with the verified list. The sweep looks for what the
angles missed. At `xhigh` and `max` every angle reviewer and the sweep set `review_status` and
`documentation_status` for their own assignment: Standards runs the documentation gate over its
assignment, the assigned range at `xhigh` and its module at `max`, a lens angle checks documentation
through its angle and returns `passed` when that check finds no defect, and the sweep re-checks
the gate over the assigned range with the verified list. `review_by` names
every angle and sweep attempt that reviewed the final head. `max` splits each angle by module. A module is one of the project's areas the changed
files fall in: its area or `touches` convention, else top-level directories.

## The floor every level keeps

No level relaxes the [engineering judgment](../../standards/engineering.md) floor or an
accepted [ADR](../../runtime/domain/adr.md): a reviewer other than the author gives a
verdict per finding, every acceptance criterion maps to evidence that reviewer observed,
and the review says what it did not run. Verification at `low` and `medium`, the
per-angle split at `high` and the per-module split at `xhigh` are what a level leaves
out; the [review report](report.md) records them beside the level it ran at.
