# Review system: development plan

Design only, 2026-12-24. Line numbers are at `497b603c`. Files without a path are in `scripts/` or `skills/review/`.

## In short

- **Extra rounds come mostly from repairs.** 114 past reviews took a median of two rounds, but 22 took four or more. Of
  the findings after round 1, 72% came from a repair or merge, 14% were more cases of a mistake already named, and 14%
  were plainly missed.
- **Repeated reading comes from one rule.** Delivery needs a full read at the exact final commit, so each late fix
  triggers another. 184 of 199 later rounds were one.
- **Missed defects need a better question or a different reader**, not another round.

zloop has most of the research's advice as prose, but no script-readable record of each finding, so nothing enforces or
measures it. The plan adds four fields to existing job, kind and model definitions and one rules file, but no new object
or store. The owner settled its [four open questions](#decisions).

## What past reviews show

A *round* is one commit that a reviewer finished reading. A *full read* covers the whole change, a *delta pass* only what
changed since the last round and what that affects. A *class* is one mistake that several findings share.

- The shares above are of 114 later findings with a clear cause, from 43 of the 62 multi-round reviews. Repairs or
  merges introduced 50, 28 of them in documentation or comments. Incomplete repairs left 32.
- They fill 66 rounds. A perfect first pass would have saved 13, perfect repairs 38, and repairs that also close the
  class 50.
- All 16 plain misses surfaced in a repeated full read: 13 in the second, 3 in the third, none in the 51 after.
- In nine reviews, a third or later full read was first to report 69 findings: 54 about repairs, 12 more cases of a known
  class, and those 3 misses.
- *Limits:* one reader sorted the findings, from excerpts and `git blame`. Repeated full reads took a median of 4.7
  minutes against 10.5, so many may be full in name only.

## How review works today

Review is already a small object model: contracts in front matter, enforced by generic code, in modules that import only
downward.

| Object | Owns | Enforced by |
|---|---|---|
| Review target | base, head, files, level, gate run, route | `review_target.py:78`, `:155`, `:205` |
| Job, agent | inputs, returns, independence; permissions | `agent_defs.py:56`, `:87`, `worker_lifecycle.py:682`, `:1214` |
| Level, kind | how much is read; what proves a defect | prompt (`levels.md:8`, `standards/kinds/`), pinned by tests |
| Attempt, outcome | reader, commit, verdict; later defects | `worker_lifecycle.py:463`, `:514`, `outcomes.py:107` |
| Gate, stop hook | whether a review counts | `next_tickets.py:380`, `:481`, `hooks/yield_gate.py:289` |

Scripts know who read which commit and a one-word verdict. Findings are prose (`report.md:79`); the `findings` store
(`worker_lifecycle.py:95`) holds only typed IDs, and 1 of 114 reviews used it. Refute-only checking with three verdicts
exists (`agents/reviewer.md:43`).

## The plan

Phases 0 and 1 make the rest measurable. 2 and 3 cut rounds and repeated reading. 4 to 6 widen what a review catches.

A prompt says what good work is; a script checks only that something exists and matches. No rule is written in both.

### 0. Count rounds, keep every report

`quality_report` can derive rounds from stored attempts. Collection pins a digest of each report
(`worker_lifecycle.py:1364`), yet 77 of 313 no longer match. It should keep a copy, as for startup records (`:1314`).
*New: nothing.*

### 1. Give each finding a record

The reviewer lists every candidate, then judges each. Its report ends with one JSON row per candidate: ID, class,
verdict, anchor (file, line, quoted text), other instances, the search that finds them, and evidence. The script refuses
an anchor missing at that commit, and two rows that share anchor and class. A closed finding returns only under its
own ID with new evidence. Confirmed rows become the repair plan.

- *Lives in* `agent_defs.load`, `return_check` and the `findings` store. `method.md` owns "list, then judge".
- *New:* a job names the schema of the record it returns. `returns` can only require a heading (`agent_defs.py:149`).
- *Replaces* the findings table and cause note (`report.md:79-90`), the cause label (`layers.md:73`) and the count of
  unproven candidates (`jobs/diff-review.md:86`).

### 2. Close the whole class

The reviewer reports one finding per class with every instance. The builder settles them all and repeats the search.
Before returning, it applies both built-in kinds to its own change. Its core skills lack the comment kind
(`agents/builder.md:5`); adding it can ship first.

- *Lives in* `method.md`, `jobs/repair.md` and `require_settled` (`worker_lifecycle.py:222`). *New: nothing.*

### 3. Two full reads, then deltas

Today's rule (`repair.md:58`) was never measured: the gate refused delta passes, and `e2b19a52` changed the text to
match. Once decision 1's replay passes, the gate accepts a chain of passes:

1. The passes' commit ranges join end to end, from the merge base to the branch head. A moved merge base starts a new
   chain.
2. A later pass or a recorded decision closes every confirmed finding.
3. If the first pass confirmed anything, another session does a full read after the repairs. `low` is exempt.

That read also checks the repairs, so an ordinary review still takes two rounds.

From the fourth round, phase 1's record also needs the common cause and the new approach (decision 2), such as running
the code or questioning the design. A report without them goes back for correction. Today only a third chained repair
needs a common cause, from the orchestrator (`worker_lifecycle.py:1290`); 13 of the 22 longest reviews recorded no
repair.

- *Lives in* `structural_problems` and `review_by_problems`, using stored fields (`worker_lifecycle.py:459`). `levels.md`
  owns the number of full reads. *New: nothing.*
- *Unproven:* the 16 timed delta passes were no shorter than repeated full reads, and one missed a regression.

### 4. Kinds say when they apply

A kind gains `applies`, one sentence saying which changes touch its risk. In every round the reviewer answers for each
kind (decision 3), names the deciding line and checks each yes in the same pass. For each area on phase 5's risk list, it
names the answer that covers it, or says none does. From `medium` up, a missing answer or a yes without evidence
keeps the review open. One pass takes at most three kinds besides the built-in two; the rest go to a second full read.

- *Lives in* `standards/kinds/`. `review_target.start` lists the kinds, phase 1's record holds the answers, and
  `review_by_problems` compares them. The built-in two get `applies` too, so the job stops naming them.
- *New:* `applies`. *Seeds:* `unsafe-concurrency`, `broken-lifetimes` (untested), `visual-drift`. *First backfill:*
  checks that pass when their input is missing, about 17 findings in one review.

### 5. A risk list, and a second family

Before any reviewer starts, `review_target.start` lists the change's high-risk areas with reasons (decision 4). If the
project's settings name such areas, it lists those the change touches. If not, the decision backend judges each changed
area (`levels.md:34`):

- *Input:* the area's diff, the directory tree around it, and `risk.md`, a new internal rules file (not a skill) with
  possible reasons, such as "a mistake here loses stored data". A question holds 16,000 characters, enough for 319 of 432
  past areas; a larger one sends its file list and the changed lines that fit.
- *Output:* one of those reasons or `ordinary` per area, saved in `review.json`. The backend picks from given options and
  can't write a reason (`decisions.py:138`).
- *Used for:* the kind answers and round 1's readers. If any area is listed, a second family reads too, so its findings
  join the first repairs. `low` keeps one reader.
- *On failure* (backend off, slow, undecided or invalid): no retry. The area is saved as "not judged" with the cause,
  never as `ordinary`. With no area listed, the review starts as it does today.
- *Lives in* the review start, as one `review-triage` checkpoint per area (`decisions.py:472`). The list is a new input
  of the diff-review job; registration refuses an assignment without it (`worker_lifecycle.py:1185`).

The second full read also goes to another family, which adds no pass. The router leaves out the first reader's
(`--excluded-candidates`, `agent_models.py:1094`). At `xhigh` and `max` the sweep changes family. With only one
configured, another session of it reads, and the report says so.

- *New:* `high_risk` on a project's `jobs.diff-review` entry, which already names the allowed models, and `family` on a
  model definition (`schemas/executors.schema.json`).

### 6. Learn from what escapes

`attribute` can store a defect's class, but of 1,884 recorded outcomes none has one and none is an owner-found defect.
The script copies the class from phase 1's record and refuses an owner-found defect without one. A second miss, or one
that reached the owner, opens a kind, or a check if a script can catch it. *New: nothing.*

## Not built

- **A lens object, more angles, personas:** kinds do this; 2 of 114 reviews used the angles.
- **A list-only agent or one reviewer per kind:** both read everything again. The second found 16 defects against 14, for
  at least 220k more tokens.
- **Model-based dedupe, confidence scores, mutation tools:** no evidence of need.

## Decisions

Settled by the owner on 2026-12-24.

1. **One full read in round 1 and one after the repairs, then only the changes.** Today's rule stays until phase 2's
   replay shows that this finds no fewer defects. The bar is the 69 findings above: delta passes must catch the 54 about
   repairs, phase 2 the 12 of a known class, and the second full read the 3 misses.
2. **Round four doesn't block delivery.** The reviewer first writes the earlier rounds' common cause, then changes
   approach instead of repeating a request. An open confirmed finding still blocks. The research caps a review at three
   rounds. The earlier design blocks on missing evidence; here that starts a job, not a round.
3. **In every round, the reviewer answers for each kind on the list whether the change touches its risk.** The research
   would let a script pick kinds from the diff; here none does. Asking got a yes on all 10 concurrency changes, where
   patterns matched 8 or 9, but also on 8 of 15 *quiet* ones without that risk; two of those, read in full, gave no
   wrong finding. Reviews that asked found 22 of 27 known defects, against 13 with today's text.
4. **Project settings decide the high-risk areas and the second family. Without them, the decision backend, not the
   round-1 reviewer, lists the risks before each review.** The research uses a second family only at high risk, the
   earlier design a new reader after repairs; the plan does both.

## Proving each phase

Fix the pass rule first, run each side three times and score blind. Thresholds are proposals.

| Phase | Test on past reviews | Passes when |
|---|---|---|
| 0 | Recompute this page's counts | They match |
| 1 | Review the known-defect changes again | No fewer found, at most 10% more tokens |
| 2 | Read the nine reviews behind the 69 findings again, commit by commit, under both rules; redo ten repairs that broke docs | **The new rule finds no fewer defects**; one pass lists 80% of the repeated class; the builder catches half |
| 3 | Apply the chain to the 62 multi-round reviews | Repeated full reads fall from 184 to 62; tokens fall |
| 4 | The 27 known defects, quiet changes and unread ones | At least 22 found, none wrong on quiet changes |
| 5 | The risk list on phase 4's changes. One commit: one family twice, two families once each | The list names two thirds of the defects' areas and is empty on half the quiet changes. The mixed pair finds more |
| 6 | The next owner-found defects | Each has a class |

If phase 1 finds fewer defects, drop it; 2 and 3 work without it, less strictly. After each phase, compare 30 new
reviews with this page: rounds, causes, false remarks, owner-found defects, tokens.
