# R0 draft · Research Pack and Verification Report contracts

[Decision](decision.md) · [Skill interfaces](skills.md) · [Tickets](slices.md)

## What exists at 9025f591858355e58a337a0801685e087f88c879

| Authority | Contract read in this checkout |
|---|---|
| Intent | [Pipeline map](../../../skills/brief/pipeline.md) places align and refine at Intent. [Ledger](../../../runtime/interview/record.md) defines a Markdown table with ID, decision, hinge and alternatives. [Candidate ADR validation](../../../scripts/next_tickets.py#L442) reads the first cell. [Decision schema](../../../schemas/decision.schema.json) describes a bounded request to a backend. I found no generic ledger-row or artifact-ID schema in [schemas](../../../schemas/). |
| Acceptance | [Refine](../../../skills/refine/SKILL.md#process) requires a Verify line per criterion. [Acceptance freeze](../../../schemas/acceptance-freeze.schema.json) carries a criteria digest and checks with criterion, verify, claim and tests. [Test claims](../../../runtime/checks/test-claims.md) apply to registered managed local attempts. [Receipt validation](../../../scripts/check_receipts.py#L192) checks collected summaries, logs, identities and red/green/revert ordering. Inline work follows ordinary test-first evidence. |
| Execution | [Retention](../../../runtime/checks/evidence.md) specifies files outside disposable trees, per attempt and head. [Runner](../../../scripts/run_check.py#L171) writes summaries. [Integrated binding](../../../scripts/review_target.py#L143) checks the [full-gate receipt](../../../schemas/gate-receipt.schema.json), configured command, head, log digest and Git-side record. [Acceptance](../../../runtime/checks/accept.md) requires actual activity and allows justified reuse. |
| Delivery | [Board](../../../runtime/board/board.md#delivery-gate-for-either-board) specifies both paths. [Local delivery](../../../scripts/next_tickets.py#L357) checks status and attribution in the [review report](../../../skills/review/report.md). Remote issues stay canonical. [PR](../../../skills/pr/SKILL.md) also covers local delivery. [Brief](../../../skills/brief/SKILL.md#preserve-the-workflow) reads without launching checks. [Handoff](../../../scripts/run_control.py#L196) inventories ledger and durable reports, including non-Markdown files. |

Everything below is proposed. Paths resolve from the main checkout's workstream directory, normally `.scratch/<slug>/`. Both views can be regenerated. An edited view has no authority.

## Who writes what

| Boundary | Input → effect |
|---|---|
| Intent | Mandate + tentative outcomes → research records primary observations and unknowns. Evaluate Gate 1 before adopting each design choice, before refine writes tickets and on direct entry from a chat plan. |
| Action | Pass decision IDs and the accepted Verify descriptions with dispatch context. Check dependencies again before claim, inline execution, launch and acceptance, including resume. Preserve the original acceptance identity. |
| Observation | Join all expected outcomes to retained results as they arrive. Dispatch supplies attempts, review supplies integrated coverage. A partial report can be opened immediately. |
| Delivery | Regenerate against current scope and pins before PR or local delivery. Recheck at terminal transition. Brief reads the same validation without writing. A stale view cannot justify “done”. |
| Adjust | Report the first missing input and affected IDs. Repair proof or rerun only invalidated checks. A contradicted premise reopens Intent for its dependents. Keep prior attempts and decisions visible. |

## Shared vocabulary and durable inputs

UTF-8 JSON v1. Fields required unless marked `?`. IDs are nonempty strings unique within a workstream and kind. Lists may be empty unless marked `+`. Digests are lowercase SHA-256 hex over exact bytes, Git identities are full resolved object IDs. Times are UTC RFC 3339. Reject duplicate keys, unsupported versions, broken references and ambiguous joins. A broken input yields a diagnostic and blocks its scope even when no view can be built.

- Extend the **existing ledger** in place. Keep its four columns. In the hinge cell append one machine-readable inline JSON object with no literal pipes or line breaks. The first cell supplies `id`, the second supplies the choice or question. Common fields are `kind`, `source` (user or agent plus attributable reference), `scope[]+` (stable outcome IDs), `evidence_ids[]`. A choice needs at least one supporting ID. Use one writer and append rows, preserving standing directives.
  - `decision` adds `depends_on[]` (row IDs), `reopen_if`, `kill_if`, optional `supersedes` and, for a successor, required `why_changed`. A kill condition names the observation that rules out the option.
  - `unknown` or `assumption` adds `material` (boolean), `impact`, `probe` and `reopen_if`. A resolution is a new `decision` referencing that row via `supersedes`. Keep a declared assumption visible until tested. A new contradiction appends an unknown referencing the affected decision via `reopens`.
  - `override` adds `gate`, `reason`, `action`, `head`, `expires_at` and attributable owner authorization in `source`. A missing-pack exception authorizes only the named recovery probe, once, at that head. Record use as a ledger row with `kind: use` and `override_id` before acting. Refuse on expiry, scope drift, repeat use or failed write. An exception makes no claim true.
- Map outcomes in **alignment.md**, one structured row per outcome with `outcome`, `decision_ids[]+`, `tickets[]` (canonical IDs, empty before slicing). Once cut require both directions to resolve. Validate against the live board, including splits and external dependencies. On handoff re-read alignment from the source checkout or restore its verified copy before continuing.
- Add **evidence metadata** beside retained bytes under `reports/evidence/<assignment>/<attempt>/<head>/`. One `evidence.json` per immutable attempt, written after retention, describes sources and joins the existing receipts cannot express. The collector assigns IDs and computes digests from files. Never accept paths supplied in claim prose.

| Record | Required content and limits |
|---|---|
| Attempt | `schema: 1`, `assignment`, `attempt`, `base`, `head`, `observed_at`, `environment` (platform, tool names and versions, input digests, target/device identity when relevant), `items[]+`. Include `snapshot_sha256` for dirty or transported inputs per [executed inputs](../../../runtime/checks/plan.md). |
| Item | `evidence_id`, `level`, `source` (pinned path and lines, versioned URL or run reference), `observed`, `artifacts[]+`, `rerun`, `covers[]` (criterion keys or research question IDs). Each artifact has `path` relative to the attempt, `sha256`, `media_type`, `role` (source, log, receipt, baseline, candidate or observation). Require regular files inside the retained root, no symlinks. |
| Rerun | For execution retain `command` (argv), `cwd`, `preconditions[]`, `exit_code` and duration. For a manual check or source read retain `steps[]+` and the observer or source version. No secrets. Keep receipt references when applicable, including `gate.run_id` or `tdd.claim`. Existing validators decide receipt validity. A command hash alone cannot reconstruct argv. |
| Evidence levels | `source` supports a pinned fact, `execution` a measured command outcome, `observation` a scenario or attributable human readback. These are kinds of support, independent of effort level. Record the required kinds with Verify. Require all applicable kinds, including matched baseline and candidate for comparisons. Inference and assumption are interpretations and cannot satisfy a missing kind. |

## Research Pack · reports/research.json

Required fields are `schema: 1`, `slug`, `head` (research revision), `mode` (light or full), `question`, `scope[]+`, `consumers[]+` (name, coverage, evidence IDs or gap), `facts[]+` (statement and supporting IDs), `decisions[]`, `unknowns[]`, `assumptions[]` (ledger projections), `gaps[]`, `input_sha256` and `outcomes[]+` (outcome, state, blocking row IDs). Derive the question, consumers and facts from the retained research finding with those fields in the research attempt. Include `interpretation?` separately. Recompute the input digest over a sorted list of source names and digests, including scoped ledger rows, mapping, findings and pinned inputs. Verify actual bytes on use.

Per outcome evaluate the closure of decision dependencies and ticket predecessors. Missing pack, stale inputs, unmapped scope, cycles, missing required facts or an unresolved material row give **blocked**. New contradiction gives **reopened**, equally blocking. A kill observation gives **stopped** for that choice. Otherwise the outcome is **ready** if it has a supported active decision. A successor must name its predecessor and add relevant evidence with different underlying content or a newly observed result that changes the hinge. Renaming an artifact fails. Competing successors block until reconciled. A changed head prompts a relevance check, retaining the original pin and evidence of equivalence or reopening affected rows.

Light has the same minimum fields. Limit it to one or two expected tickets, no material fork, no pause-list action and complete local coverage. Full records the viable alternatives in the ledger and a discriminating probe for each uncertainty. A blocked attempt with zero facts returns a diagnostic, never an empty valid pack.

## Verification Report · reports/verification.json and verification.html

Root fields are `schema: 1`, `slug`, `base`, `head` (target), `review_head`, `e2e_head`, `input_sha256`, `claims[]+`, `evidence[]` (resolved items with original attempt and environment), `gaps[]`, `verdict`. Missing review or E2E pins use explicit nulls and gaps while pending. Hash the canonical inventory, ledger dependencies, attempt metadata, artifacts, review bindings and renderer version in sorted order. Rebuild and compare both outputs before delivery.

Enumerate the expected set first from accepted criteria, required project checks and applicable review/E2E obligations. Use `(ticket, criteria, criterion)` with the acceptance-section digest and one-based ordinal, retaining `claim` as the exact test ID where present. For remote work pin native ID and digest of the accepted criteria. For workstream checks use the slug, contract digest and ordinal. A standalone run supplies an explicit expected set and target and cannot certify a workstream by selecting a subset.

Each claim has that key, `wording`, `required` (boolean from scope), `verify`, `levels[]+`, `expected`, `observed` (null if absent), `evidence_ids[]`, `decision_ids[]`, `verdict`, `gap_ids[]`, optional `interpretation` and `equivalence` (required for permitted reuse across inputs). Gaps in either view have `id`, `scope`, `reason` and `next_probe`. Validate missing proof even for optional claims. Never infer a join from similar text.

| Verdict in precedence order | Rule for a claim |
|---|---|
| NOT VERIFIED | Valid current observation contradicts the criterion, or required retained proof is absent, unreadable, mismatched or altered. Emit a gap for every missing artifact. |
| INCONCLUSIVE | Retained evidence exists but cannot decide, e.g. baseline did not reproduce, activity is ambiguous or the observer has not adjudicated an available recording. |
| VERIFIED | All required support resolves, the accepted check or named observer establishes the expected result and no current contradiction remains. |

Aggregate by worst required verdict. Empty or incomplete inventory fails closed as NOT VERIFIED. Preserve optional gaps and prior failures separately. A later valid rerun can replace an invalidated attempt only with its recorded disposition. Fresh-head requirements still bind, including integrated gate and review. For direct work on moving main report only the reviewed ancestor under the [board rule](../../../runtime/board/board.md#delivery-gate-for-either-board).
