# Verification Report · reports/verification.json and verification.html

Removed by [ADR 0031](../0031-reviewers-prove-criteria-the-pr-lists-gaps.md). See the [shared contract](schema.md).

Root fields are `schema: 1`, `slug`, `base`, `head` (target), `review_head`, `e2e_head`, `input_sha256`, `claims[]+`, `evidence[]` (approved projections of original attempts and environments under the [export boundary](skills.md#safe-export)), `gaps[]`, `verdict`. Missing review or E2E pins use explicit nulls and gaps while pending. Include the current scoped pack input identity as `research_sha256`. Hash it with the canonical inventory, ledger dependencies, attempt metadata, artifacts, review bindings and renderer version in sorted order. Rebuild and compare both outputs before delivery.

Enumerate the expected set first from accepted criteria, required project checks and applicable review/E2E obligations. Use `(ticket, criteria, criterion)` with the acceptance-section digest and one-based ordinal, retaining `claim` as the exact test ID where present. For remote work pin native ID and digest of the accepted criteria. For workstream checks use the slug, contract digest and ordinal. For standalone work with no research dependencies, hash the empty dependency list. A standalone run supplies an explicit expected set and target and cannot certify a workstream by selecting a subset.

Freeze a complete inventory alongside acceptance before execution. For each row pin the governing source digest, phase, required flag, levels, comparison requirement and authority plus rule or observer identity. Preserve the code freeze as a subset. Only explicit optional scope makes a row optional. Missing or conflicting requirements block until resolved. Reconcile against current sources before each transition. A claim’s phase is the first phase in which it counts. Publication evaluates publication rows. Completion evaluates both phases.

Keep a future hosted check in the same inventory with `phase: completion`, its original required flag, `verdict: NOT VERIFIED`, null observation, empty evidence IDs and a gap ID pointing to the pending check and next probe. Omit adjudication until available. At completion that pending required row prevents VERIFIED. Once proof arrives, update the same row with the observation, evidence IDs, adjudication and verdict and clear the resolved gap.

| Source | Publication | Completion additions |
|---|---|---|
| Accepted local or native criteria including manual and inline | Every Verify in source order. Pinned facts need source, commands execution, scenarios observation. Combine applicable kinds. Comparisons require both sides. | Recheck scope and pins |
| Project checks and effort additions | All configured applicable checks and selected effort obligations with their prescribed signals | Any explicitly deferred checks |
| Review and E2E | Required integrated review judgment and E2E observations at prescribed heads | Refresh changed bindings |
| Hosted policy | Check policy and any already required preflight. Record future checks without requiring a PR yet. | Validate required checks on published revision, all when none designated. Local-only work excludes hosted obligations unless mandated. |

Each claim has that key, `wording`, `required` (boolean from scope), `verify`, `levels[]+`, `expected`, `observed` (null if absent), `evidence_ids[]`, `decision_ids[]`, `verdict`, `gap_ids[]`, optional `interpretation` and `equivalence` (required for permitted reuse across inputs). Gaps in either view have `id`, `scope`, `reason` and `next_probe`. Validate missing proof even for optional claims. Never infer a join from similar text.

Derive `covers` and `observed` from the frozen rule against original bytes. Validate exact receipt and activity, rerun the pinned extraction or comparison over identified artifacts, or verify an attributable judgment by the designated observer. Bind each adjudication to the claim key, attempt, rule, revision, artifact digests, result and disposition in a durable record. Match the report reference to it. Reject a mismatched join or invented signal even with a genuine log. Keep every conflict visible. Only an authorized documented invalidation with cause and a valid replacement can retire a contradiction. Pending judgment on available evidence is inconclusive.

**Independent veto.** A non-ready decision in the current dependency closure makes the affected claim NOT VERIFIED even with fresh report bytes. Recompute immediately before publication and completion, including tracker URLs, legacy cards and [yield checks](../../../hooks/yield_gate.py). Unavailable authoritative state blocks. Publication readiness never implies completion.

| Verdict in precedence order | Rule for a claim |
|---|---|
| NOT VERIFIED | Valid current observation contradicts the criterion, or required retained proof is absent, unreadable, mismatched or altered. Emit a gap for every missing artifact. |
| INCONCLUSIVE | Retained evidence exists but cannot decide, e.g. baseline did not reproduce, activity is ambiguous or the observer has not adjudicated an available recording. |
| VERIFIED | All required support resolves, the accepted check or named observer establishes the expected result and no current contradiction remains. |

Aggregate by worst applicable required verdict. No applicable required rows or incomplete inventory fails closed as NOT VERIFIED. Preserve optional gaps and prior failures separately. A later valid rerun can replace an invalidated attempt only with its recorded disposition. Fresh-head requirements still bind, including integrated gate and review. For direct work on moving main report only the reviewed ancestor under the [board rule](../../../runtime/board/board.md#delivery-gate-for-either-board).
