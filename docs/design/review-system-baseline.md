# Review system: baseline

How review works today, and the counts and test sets behind the [development plan](review-system-dev-plan.md). The
[data file](review-system-baseline.json) lists every review, finding and test change, and the counts here follow from it
unless a line says otherwise. The plan defines *round*, *full read*, *delta pass* and *class*. Line numbers are at
`48c101bb`, and paths start at the repository root, `scripts/` or `skills/review/`.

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
exists (`agents/reviewer.md:43`). A common cause is required only before a third chained repair
(`worker_lifecycle.py:1290`).

## Which reviews count

The scan ran on 2026-12-24 at 13:50 (UTC+8) on one machine. It took every review state, a `workers.sqlite` under
`.scratch/<name>/reports/` or `.scratch/reviews/<id>/`, in the two folders that hold project checkouts. One state is one
review, so `private-76` and `private-77`, two copies of the same reports, count twice. A review counts when an
independent `diff-review` attempt completed with a recorded commit.

| States | |
|---|---|
| Found | 162 |
| Without a `diff-review` attempt | 44 |
| With none completed | 1 |
| From zloop's live checks on throwaway repositories | 3 |
| **Counted** | **114**: 35 of zloop, 79 of private repositories |

The rule decides the result. The outcome ledger also names fixture repositories, where most reviews have one round:

| | This page | Every state the ledger names |
|---|---|---|
| Reviews | 114 | 161 |
| Median rounds | 2 | 1 |
| With two or more rounds | 62 | 66 |
| With four or more rounds | 22 | 24 |
| Rounds after the first | 199 | 210 |

The 161 are the 114, plus the three live checks, minus two states the ledger doesn't name, plus 46 outside the scan:
36 fixture repositories, nine throwaway clones and one checkout. The scan table and the ledger column are not in the
data file.

## Rounds and reads

`passes` has one group per round: `f` is a full read, `d` a delta pass. A pass is a delta when its diff starts at a
commit that an earlier round reviewed. `split_read` names rounds that share one full read: `zloop-08` spread its second
over rounds 4 to 6.

- The 114 reviews have 313 rounds. Of the 199 after the first, 184 had a full read and 15 only delta passes.
- There were 23 delta passes, in 17 rounds. Two of those rounds also had a full read.
- Times are not in the data file. In the 62 reviews with later rounds, a first read took a median of 10.5 minutes (71 of
  83 have a time), a repeated full read 4.7 (153 of 207) and a delta pass 14.8 (16 of 23). The states hold no token
  counts.
- Two rounds of delta passes missed one regression (SL-1). The first repair in `zloop-08` made a busy registration fail
  instead of wait. The full read in round 4 found it: of 30 registrations, started six at a time, 10 failed, against
  none at the base commit.

## Causes of later findings

`sorted` marks the 43 of those 62 reviews that can still be read: their commits exist, and all reports but at most one
later one match the digest taken at collection. They hold 130 of the 199 later rounds.

A later finding is one first confirmed after round 1, or one confirmed still open after a repair, so the same finding
can count in several rounds. One that only waits for the owner doesn't count. A script proposed them. One reader
compared them with the findings that each later report lists, added those the script had missed, and sorted all from
their text and `git blame` of the cited line. In the data, `type` is `doc` for documentation and comments, else `test`
or `code`. Of the 182, six stayed unclear. The other 176 are 163 different findings. By the read that reported them:

| Cause | Second full read | Third | Later | Delta passes only | All |
|---|---|---|---|---|---|
| Introduced by a repair or merge | 21 | 11 | 24 | 5 | 61 |
| Left by an incomplete repair | 20 | 12 | 21 | 5 | 58 |
| Same class as an earlier finding | 12 | 2 | 11 | 1 | 26 |
| Plainly missed | 28 | 3 | 0 | 0 | 31 |
| **All** | 81 | 28 | 56 | 11 | 176 |
| *Rounds with such a read* | 43 | 23 | 50 | 14 | 130 |

The 182 fill 78 rounds. In 46 of these every finding came from a repair, in 59 from a repair or a known class, and in
five every finding was plainly missed. One review holds half of the second reads' 28 misses: in `zloop-08` a second
model family read the whole change again and found 14.

## Other counts the plan uses

None of these is in the data file. All but the last come from the same states.

- Of the 313 reports in the 62 reviews with later rounds, 77 no longer match the digest taken at collection.
- 13 of the 22 reviews with four or more rounds recorded no repair job. One of the 114 used the `findings` store, and
  two the angles.
- An area is a top-level directory. 95 of the 114 reviews can still be measured. They changed 432 areas, and without
  context lines the diff of 319 fits 16,000 characters.
- The outcome ledger held 1,884 rows at the scan. `import` can't read `zloop-35`, whose attempt was recorded by hand
  without a field it needs (`outcomes.py:163`).
- In runs for the earlier design, one reviewer per kind found 16 of 19 known defects. One reviewer answering for every
  kind found 14 and used 220,000 to 390,000 fewer tokens per review. No run covered `broken-lifetimes`.

## Test sets

### The eleven reviews

Every review in which a third or later full read reported a finding with a clear cause:

| Review | Rounds | Findings | Introduced | Incomplete | Same class | Missed |
|---|---|---|---|---|---|---|
| `zloop-27` | 16 | 24 | 5 | 6 | 12 | 1 |
| `zloop-10` | 9 | 22 | 3 | 18 | 0 | 1 |
| `zloop-19` | 20 | 18 | 12 | 6 | 0 | 0 |
| `zloop-07` | 7 | 5 | 4 | 1 | 0 | 0 |
| `zloop-20` | 6 | 4 | 3 | 0 | 1 | 0 |
| `private-10` | 6 | 3 | 3 | 0 | 0 | 0 |
| `zloop-28` | 3 | 3 | 2 | 1 | 0 | 0 |
| `zloop-06` | 5 | 2 | 2 | 0 | 0 | 0 |
| `private-11` | 3 | 1 | 0 | 1 | 0 | 0 |
| `private-31` | 5 | 1 | 0 | 0 | 0 | 1 |
| `zloop-17` | 4 | 1 | 1 | 0 | 0 | 0 |
| **All** | 84 | 84 | 35 | 33 | 13 | 3 |

The 84 count a finding once per round in which such a read reported it, and the replay scores them the same way. They
are 76 different findings: one that a repair left open counts again, as R7 of `zloop-19` does in rounds 3 to 7.

Under decision 1, 62 of the 84 rounds become delta passes. To save a quarter of the tokens, a delta may then cost at
most about two thirds of the full read it replaces.

### The repeated class

The first round of `zloop-27` named a class in LD-01 and LD-02: a local run may stop before its delivery is verified,
mostly because a check passes when something it reads is missing or unreadable. Rounds 2 to 14 then reported thirteen
more cases, one or two at a time (`repeated_class`). Each cites a line that was already there in round 1. Before the
test, check which of the thirteen can be reproduced at that commit; only those count.

### Ten repairs that broke docs

Repairs introduced 33 defects in documentation or comments. The set (`repairs`) is the ten oldest zloop repairs whose
own changed line is such a defect by `git blame`. They hold twelve. Each repair runs from the commit `from` to `to`.

### The 27 known defects

Five changes whose defects were written down before the runs (`known_defects`). They hold 23 defects. The plugin's four
count twice, because each text reviewed it twice.

| Change | Known | Today's text | With kinds |
|---|---|---|---|
| Private graphics library | 6 | 3 | 3 |
| Private binding library | 3 | 1 | 3 |
| zloop: completion waits and worker panel | 6 | 2 | 4 |
| zloop: first OpenCode plugin, two runs | 8 | 7 | 8 |
| Private app: new renderer | 4 | 0 | 4 |
| **All** | 27 | 13 | 22 |

Limits: one model, and one run a side except for the plugin. The kinds were written after reading three of the changes.
The list for the first zloop change came from a reviewer that already used a kind.

### The 30 changes for choosing kinds

`kind_choice` has four sets. A reviewer said for each change whether it touches concurrency or replaces drawn output.

| Set | Rule | Changes | Answered yes | Matched by two drafts of patterns |
|---|---|---|---|---|
| Concurrency | A concurrency defect is known | 10 | 10 | 8 and 9 |
| Drawing | Drawn output was replaced; one is also in the first set | 2 | 2 | 2 and 2 |
| Quiet | Drawn at random (seed 20261224) from reviewed changes that one draft didn't match | 15 | 8 | 0, by selection, and 2 |
| Pattern only | Drawn the same way from those it did match, no defect known | 4 | 4 | 4, by selection |

Two of the eight quiet changes with a yes were then reviewed in full (`read_in_full`). They gave no wrong finding and
used 5% more tokens.

## Phase 2 result

Measured 2026-12-25 for PR #69, three runs a side, scored blind:

| Half | Bar | New text | Earlier text |
|---|---|---|---|
| Builder: defects caught, of 12 | 6 | 9.0 | 6.67 |
| Reviewer: later cases listed, of 13 | 10.4 | 1 to 2 per run | 1 to 3 per run |

The reviewer half showed no gain. On 2026-12-25 the owner dropped its text, "Close the class" in `method.md`.

## Sources

Neither source is public, so there is no link. These are the points the plan weighs.

- **The research:** an internal report of 2026-12-24 on how frontier models review code: general guidelines plus
  conditional concern points, deduplication and completeness in one pass. Its figures are not checked here.
  - A second, independent model family adds most: coverage rose from 47% to 72%. Use it on high-risk changes only. The
    plan does, and also gives it the second full read.
  - List the candidates first, then judge them: 10.85 points more exact matches on Go code. This is phase 1.
  - Drop a candidate only on a concrete counter-argument, which zloop does today. Report a class once, with every case:
    phase 2 tried this, and [the text was dropped](#phase-2-result). Never report a closed finding again, which is
    phase 1.
  - Let signals in the diff pick two or three kinds of defect. The plan departs from this: the reviewer answers for
    every kind (decision 3).
  - Stop after three rounds, then review only changes. The plan reviews only changes after the second full read
    (decision 1), and round four goes on with a new approach (decision 2).
- **The earlier design:** "Review lenses", a draft of 2026-12-24 on the local branch `docs/review-lenses-design`,
  neither committed nor pushed. The plan takes the `applies` sentence, the first three kinds, a new reader after
  repairs, and the known defects and the 30 changes above. Missing evidence keeps a review open in both; the plan sends
  a job for it instead of another round.

## Private and missing data

- A private review or change has only a `digest`: the first 12 hex digits of the SHA-256 of a full commit hash. For a
  review that is the first reviewed commit, for a test change its head. Whoever has the repository can match it.
- Reports, and the descriptions of the 13 private known defects, stay on the scanned machine.
- 15 of the 176 reviewed zloop commits are not on GitHub (`not_on_github`), and five of those are lost. Of the
  eleven reviews this affects only `zloop-19`, whose three still exist on that machine.
