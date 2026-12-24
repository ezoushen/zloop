# Review system: development plan

Design only, 2026-12-24. The [baseline](review-system-baseline.md) holds every count and test set. Line numbers are at
`48c101bb`, and paths start at the repository root, `scripts/` or `skills/review/`.

## In short

- **Extra rounds come mostly from repairs.** 114 past reviews took a median of two rounds, but 22 took four or more. Of
  176 traced findings after round 1, 119 came from a repair or merge, 26 were more cases of a mistake already named, and
  31 were plainly missed.
- **Repeated reading comes from one rule.** Delivery needs a full read at the exact final commit, so each late fix
  triggers another. 184 of the 199 later rounds had one.
- **Missed defects need a better question or a different reader**, not another round.

zloop has most of the [research](review-system-baseline.md#sources)'s advice as prose, but no script-readable record of
each finding, so nothing enforces or measures it. The plan adds no object or store, only six fields (one each on ledger
rows, jobs, kinds, project settings, models and `review.json`), one job input, one schema, one rules file and four
kinds. The owner settled [four questions](#decisions); a small one is open.

## Terms

A *round* is one commit that a reviewer finished reading. A *full read* covers the whole change, a *delta pass* only
what changed since the last round and what that affects. A *class* is one mistake that several findings share.

## The plan

Phases 0 and 1 measure, 2 and 3 cut rounds and repeated reading, and 4 to 6 widen what a review catches.

A prompt says what good work is; a script checks only that something exists and matches. No rule is written in both.

### 0. Count rounds, keep every report

`quality_report` reads only ledger rows (`outcomes.py:107`), and no row says which commit was reviewed (`:150`). The
review's state file does. `attempt_row` should copy it, and `import` (`:225`) fills it in for states still on disk. The
report can then count reviews and rounds. Causes stay hand-sorted until phase 1 records them.

Collection pins a digest of each report (`worker_lifecycle.py:1364`), yet in multi-round reviews 77 of 313 no longer
match. It should keep a copy, as it does at startup (`:1314`). *New:* the commit on a ledger row.

### 1. Give each finding a record

Two parts, tested apart:

- **The record.** The report ends with one JSON row per candidate: ID, class, verdict, anchor (file, line, quoted text),
  other instances, the search that finds them, and evidence. The script refuses an anchor missing at that commit, and
  two rows that share anchor and class. A closed finding returns only under its own ID with new evidence. Confirmed rows
  become the repair plan. Every later phase uses the record, so it must pass its test before phase 2.
- **List, then judge.** The reviewer lists every candidate before judging any. If this finds fewer defects, it is
  dropped and the record stays.

*Lives in* `agent_defs.load`, `return_check` and the `findings` store; `method.md` owns "list, then judge". *New:* a
schema, and the job field that names it. `returns` can only require a heading (`agent_defs.py:149`). *Replaces* the
findings table and cause note (`report.md:79-90`), the cause label (`layers.md:70`) and the count of unproven candidates
(`jobs/diff-review.md:86`).

### 2. Close the whole class

The reviewer reports one finding per class with every instance. The builder settles them all and repeats the search.
Before returning, it applies both built-in kinds to its own change. Of the 61 defects that past repairs introduced, 33
were in documentation or comments, yet its core skills lack the comment kind (`agents/builder.md:5`).

*Lives in* `method.md`, `jobs/repair.md` and `require_settled` (`worker_lifecycle.py:222`). *New: nothing.*

### 3. Two full reads, then deltas

Second full reads found 28 of the 31 plain misses, third ones the other 3, and the 50 later ones whose reports survive
none. Today's rule (`repair.md:58`) was never measured: the gate refused delta passes, and `e2b19a52` changed the text
to match. Once this phase's replay passes (decision 1), the gate accepts a chain of passes:

1. The passes' commit ranges join end to end, from the merge base to the branch head. A moved merge base starts a new
   chain.
2. A later pass or a recorded decision closes every confirmed finding.
3. If the first pass confirmed anything, another session does a full read after the repairs. It also checks the repairs,
   so an ordinary review still takes two rounds.

From the fourth round, phase 1's record also needs the common cause and the new approach (decision 2). A report without
them goes back for correction.

*Lives in* `structural_problems` and `review_by_problems`, using stored fields (`worker_lifecycle.py:459`). `levels.md`
owns the number of full reads. *New:* the cause and approach, in phase 1's schema.

Repeated full reads should fall from 184 to about 62, one per multi-round review. That is expected, not a test. Whether
it costs less is open: past delta passes took a median of 14.8 minutes against 4.7 for repeated full reads, and two
rounds of them missed a regression.

### 4. Kinds say when they apply

A kind gains `applies`, one sentence saying which changes touch its risk. In every round the reviewer answers for each
kind (decision 3), names the deciding line and checks each yes. For each area on phase 5's risk list, it names the
answer that covers it, or says none does. A missing answer or a yes without evidence keeps the review open.

One pass checks at most three yes answers besides the built-in two. This limits the checks, never the answers. A yes
left over gets another pass at the same commit, even when round 1 found nothing.

- *Lives in* `standards/kinds/`. `review_target.start` lists the kinds, phase 1's record holds the answers, and
  `review_by_problems` compares them.
- *New:* `applies`, the answers in phase 1's schema, and four kinds: `unsafe-concurrency`, `broken-lifetimes`,
  `visual-drift`, and checks that pass when their input is missing, the class that `zloop-27` repeated.
- *Also changes:* the built-in two gain front matter. The job points to the list instead of linking each kind
  (`jobs/diff-review.md:75`, `:82`), so the rule to link them changes
  (`.agents/skills/writing-agent-docs/SKILL.md:103`), as do the tests that pin that link and the set of two
  (`tests/test_standards.py:60`, `:18`).

### 5. A risk list, and a second model family

Before any reviewer starts, `review_target.start` lists the change's high-risk areas with reasons (decision 4). If the
project's settings name such areas, it lists those the change touches. If not, the decision backend judges each changed
area (`levels.md:34`):

- *Input:* the area's diff, the directory tree around it, and `risk.md`, an internal rules file (not a skill) of
  possible reasons, such as "a mistake here loses stored data". A question holds 16,000 characters, enough for 319 of
  432 past areas. A larger one sends its file list and the changed lines that fit.
- *Output:* one of those reasons or `ordinary` per area, saved in `review.json`. The backend only picks from given
  options (`decisions.py:138`).
- *Used for:* the kind answers and round 1's readers. If any area is listed, a second family reads too, so its findings
  join the first repairs.
- *On failure* (backend off, slow, undecided or invalid): no retry. The area is saved as "not judged" with the cause,
  never as `ordinary`, and doesn't count as listed. With no area listed, the review starts as it does today.
- *Lives in* the review start, as one `review-triage` checkpoint per area and commit (`decisions.py:472`). The
  assignment ID is `<review>/risk/<area>/<commit>`, because an ID holds one checkpoint per family
  (`journal_store.py:151`).
- *New:* `risk.md`, `high_risk` on a project's `jobs.diff-review` entry (which already names the allowed models),
  `family` on a model definition (`schemas/executors.schema.json`), and the list as a diff-review input that
  registration requires (`worker_lifecycle.py:1185`).
- *Also changes:* `review-triage` is defined as running after a review layer. `runtime/decisions/phases.md:29` and
  `coverage.md:17` must name this use too.

The second full read also goes to another family (`agent_models.py:1094`), which adds no pass. At `xhigh` and `max` the
sweep changes family. With one family configured, another session reads and the report says so.

### 6. Learn from what escapes

`attribute` can store a defect's class, but of 1,884 outcomes none has one and none is an owner-found defect. The script
copies the class from phase 1's record and refuses an owner-found defect without one. A second miss, or one that reached
the owner, opens a kind, or a check if a script can catch it. *New: nothing.*

## Not built

- **A lens object, more angles, personas:** kinds do this; 2 of 114 reviews used the angles.
- **A list-only agent, one reviewer per kind:** both read everything again. The second found 16 defects against 14, for
  at least 220k more tokens.
- **Model-based dedupe, confidence scores, mutation tools:** no evidence of need.

## Decisions

Settled by the owner on 2026-12-24. The baseline says where they depart from the research.

1. **One full read in round 1 and one after the repairs, then only the changes.** Today's rule stays until phase 3's
   replay shows that this finds no fewer defects. The bar is the 84 findings that third or later full reads reported, in
   [eleven reviews](review-system-baseline.md#the-eleven-reviews). Delta passes must catch the 68 about repairs, phase 2
   the 13 of a known class, and the second full read the 3 plain misses.
2. **Round four doesn't block delivery.** The reviewer first writes the earlier rounds' common cause, then changes
   approach instead of repeating a request. An open confirmed finding still blocks.
3. **In every round, the reviewer answers for each kind on the list whether the change touches its risk.** No script
   picks kinds from the diff. Reviews that asked found 22 of 27 known defects, against 13 with today's text.
4. **Project settings decide the high-risk areas and the second family. Without them, the decision backend, not the
   round-1 reviewer, lists the risks before each review.**

**Open for the owner: does `low` keep its single pass?** `levels.md:10` allows it one, and phases 3 to 5 can each add
one. The decisions name no exception, so the plan makes none.

## Proving each phase

Fix the pass rule first. Run each side three times, score blind and take the average. Thresholds are proposals.

| Phase | Test | Passes when |
|---|---|---|
| 0 | Import the baseline's 114 states into an empty ledger | It names the one it can't read, and counts 113 reviews, 312 rounds, 62 reviews with two or more and 22 with four or more |
| 1: record | Review the five known-defect changes with and without it | A script reads every row and finds every anchor. No fewer defects |
| 1: list, then judge | The same, with the record on both sides | No fewer defects, at most 10% more tokens |
| 2 | Read the first commit of `zloop-27`. Redo the ten repairs that broke docs | The report lists 80% of its class's later cases. The builder catches six of the twelve defects before returning |
| 3 | Replay the eleven reviews commit by commit under both rules, both with phases 1 and 2: about 500 passes | **The new rule finds no fewer of the 84 defects.** Its passes use at least 25% fewer tokens in total, as the host reports them |
| 4 | The known-defect changes, the 15 quiet ones, and the next five changes once the kinds are frozen | At least 22 of 27 found, none wrong on quiet ones, and no fewer than today on the five |
| 5 | The risk list on phase 4's changes. The known-defect changes read twice by one family, and once each by two | The list names two thirds of the defects' areas and is empty on half the quiet changes. The mixed pair finds more |
| 6 | When five classes have escaped, seed each again in a fresh change, with and without its new kind or check | At least four are caught, and fewer without. Before that, the phase is unproven |

After each phase, compare 30 new reviews with the baseline: rounds, causes, false remarks, owner-found defects, tokens.
