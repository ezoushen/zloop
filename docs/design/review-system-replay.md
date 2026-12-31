# Phase 3 replay: two full reads, then deltas

Phase 3 of the [plan](review-system-dev-plan.md), measured on 2026-12-31 and 2027-01-01 on the
[eleven reviews](review-system-baseline.md#the-eleven-reviews), with Opus at effort `medium` and level `high`, three runs a side,
scored blind. The bar was no fewer finds and at least 25% fewer tokens as the host reports them. If the host's figure and real
usage disagreed about the 25%, the owner would decide. Today's rule is the review text of `cdfcda82`. The new rule is
`1fbe561f`, a local commit that isn't published.

**The new rule found more, and the two token figures disagree.** Today's rule stays until the owner decides.

| Measure | Today's rule | New rule | Change |
|---|---|---|---|
| Finds, of 252 (84 findings, three runs) | 142 | 168 | +26 |
| Finds per run, of 84 | 47, 47, 48 | 51, 59, 58 | |
| Tokens the host reports | 60,974,489 | 47,241,908 | **−22.5%** |
| Real usage, weighted | 170,362,487 | 124,136,419 | **−27.1%** |

The host's figure is a pass's final context size. Real usage sums each call: cache writes times 1.25, cache reads times 0.1,
output times 5. The pass rule set no weights; unweighted, usage falls by 30.3%. Rounds that are full reads under both rules
ran once and count on both sides. Those both rules read differently took 247,186 host tokens and 6.5 minutes under today's
rule, and 168,264 and 4.3 minutes as delta passes (mean tokens, median minutes).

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

- **One review carries much of it.** `zloop-19`, the longest, gives 15 of the 26 extra finds. Without it the counts are 125
  and 136 of 198, host tokens fall by 15.9% and real usage by 20.1%.
- **One review went the other way.** In `zloop-28`, today's rule found R14 in two of three runs, the new rule in none.
- **Neither rule finds everything:** 56% and 67% of the possible finds.
- **A moved merge base starts again with a full read,** as the plan says. That left 58 delta rounds, not 62, and
  426 passes. This was corrected after `zloop-27` was counted and before the other ten ran. It raises the new rule's tokens.
- **Reruns:** two usage limits cut off 27 more passes, and each ran again once with the same assignment. The tokens of the
  cut-off attempts are not counted.
- **Limits:** one model. Repairs are the historical ones on both sides, and only the 84 known findings are scored, so false or
  other new findings aren't compared. The author of the new text had read them, and a row's wording could hint at its side. In `private-11`, 8 passes had their context
  shortened, which makes the host's figure too low. With each pass's largest context instead, the total falls by 22.7%.

[review-system-replay.json](review-system-replay.json) holds every counted pass and every find. The runs in `finds` give the round that found
the defect, or `null`.
