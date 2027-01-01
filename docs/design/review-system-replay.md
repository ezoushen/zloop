# Phase 3 replay: two full reads, then deltas

Phase 3 of the [plan](review-system-dev-plan.md), measured on 2026-12-31 and 2027-01-01 on the
[eleven reviews](review-system-baseline.md#the-eleven-reviews), with `claude-opus-5-6` at effort `medium` and level `high`, three
runs a side, scored blind. Today's rule is the review text of `cdfcda82`. The new rule is the text this
change adds to [levels.md](../../skills/review/levels.md#full-reads-and-delta-passes), before its last paragraph.

The plan's bar is no fewer finds and at least 25% fewer tokens as the host reports them. **The new rule missed it: 22.5%.**
The replay's own pass rule, fixed before the first run and not part of the plan, adds: "Real usage (cache writes, cache reads
and output, summed over each run's calls) is reported beside it. If the two disagree about the 25%, the owner decides."

**The new rule found more, and the two token figures disagree.** With both in view, the owner chose real usage on 2027-01-01,
so the new rule replaces today's. The host's figure still misses the plan's bar.

| Measure | Today's rule | New rule | Change |
|---|---|---|---|
| Finds, of 252 (84 findings, three runs) | 142 | 168 | +26 |
| Finds per run, of 84 | 47, 47, 48 | 51, 59, 58 | |
| Tokens the host reports | 60,974,489 | 47,241,908 | **−22.5%** |
| Real usage, weighted | 170,362,487 | 124,136,419 | **−27.1%** |

The host's figure is a pass's final context size. Rounds that are full reads under both rules ran once and count on both
sides. Those both rules read differently took 247,186 host tokens and 6.5 minutes under today's rule, and 168,264 and 4.3
minutes as delta passes (mean tokens, median minutes).

Real usage sums each call: cache writes times 1.25, cache reads times 0.1, output times 5. The pass rule set no weights. These
are the usual ratios of [Claude's API prices](https://platform.claude.com/docs/en/about-claude/pricing) to uncached input,
with five-minute cache writes, the only kind used. Uncached input is left out: 10,662 tokens over all 426 passes. The saving
depends on the weights:

| Weights | All | Without `zloop-19` |
|---|---|---|
| As above | −27.1% | −20.1% |
| Cache reads at 0.05, the listed ratio for this model | −26.4% | −19.9% |
| Cache writes at 2, the ratio for one-hour writes | −26.6% | −19.7% |
| Cache reads at 0 | −25.2% | −19.4% |
| Cache writes alone | −24.4% | −18.1% |
| No weights | −30.3% | −21.3% |

| Review | Finds possible | Today | New | Host tokens today | Host tokens new | Change | Usage change |
|---|---|---|---|---|---|---|---|
| `zloop-27` | 72 | 30 | 36 | 9,650,593 | 8,424,813 | −12.7% | −15.5% |
| `zloop-10` | 66 | 56 | 58 | 6,415,030 | 5,433,670 | −15.3% | −16.8% |
| `zloop-19` | 54 | 17 | 32 | 17,605,833 | 10,785,600 | −38.7% | −44.9% |
| `zloop-07` | 15 | 9 | 10 | 5,450,765 | 4,343,325 | −20.3% | −24.7% |
| `zloop-20` | 12 | 8 | 9 | 4,480,880 | 3,343,469 | −25.4% | −30.7% |
| `private-10` | 9 | 5 | 6 | 4,382,117 | 3,649,436 | −16.7% | −22.0% |
| `zloop-28` | 9 | 8 | 6 | 1,513,116 | 1,380,949 | −8.7% | −13.3% |
| `zloop-06` | 6 | 6 | 6 | 3,451,659 | 2,848,878 | −17.5% | −21.5% |
| `zloop-17` | 3 | 0 | 1 | 2,249,077 | 1,983,143 | −11.8% | −17.2% |
| `private-11` | 3 | 3 | 3 | 1,821,152 | 1,750,841 | −3.9% | −20.4% |
| `private-31` | 3 | 0 | 1 | 3,954,267 | 3,297,784 | −16.6% | −18.6% |

| Cause | Finds possible | Today | New |
|---|---|---|---|
| Introduced | 105 | 53 | 72 |
| Incomplete | 99 | 73 | 77 |
| Same class | 39 | 13 | 15 |
| Missed | 9 | 3 | 4 |

- **How finds count:** an open row counts when it names the finding's place, or its cause and wrong result, in the finding's own
  round or an earlier one. A finding whose ID an earlier round had already reported counts only in its own round.
  - Earlier rounds give 69 of the 142 and 66 of the 168. Counting only the finding's own round gives 73 and 102.
  - Passes shared by both sides give 65 finds to each. The passes that differ give 77 and 103.
  - `zloop-20` D3 and `zloop-28` R12 are labelled introduced by a repair, yet count as found in round 1. There, rows named the
    same wrong result at another line, which the rule accepts. Every run of both sides also found them in round 3.
- **One review carries much of it.** `zloop-19`, the longest, gives 15 of the 26 extra finds. Without it the counts are 125
  and 136 of 198, and host tokens fall by 15.9%. No weighting above then reaches 25%.
- **One review went the other way.** In `zloop-28`, today's rule found R14 in two of three runs, the new rule in none.
- **Neither rule finds everything:** 56% and 67% of the possible finds.
- **A moved merge base starts again with a full read,** as the plan says. That left 58 delta rounds, not 62, and
  426 passes. This amended the pass rule after `zloop-27` was counted and before the other ten ran. `zloop-27` is unaffected,
  since its merge base never moved. The change raises the new rule's tokens.
- **Reruns:** two usage limits cut off 27 more passes, and each ran again once with the same assignment. The tokens of the
  cut-off attempts are not counted.
- **Shortened contexts:** 8 passes of `private-11` had their context shortened, which makes the host's figure too low. With
  their largest context instead, the total falls by 22.7%.
- **Limits:** one model. Repairs are the historical ones on both sides, and only the 84 known findings are scored, so false or
  other new findings aren't compared. The author of the new text had read them, and a row's wording could hint at its side.

[review-system-replay.json](review-system-replay.json) holds every counted pass and every find, the largest context of the 8
shortened passes and the number of cut-off passes per review. The three values under `today` and `new` give the round in which
each run found the defect, or `null`. Uncached input is not in it.
