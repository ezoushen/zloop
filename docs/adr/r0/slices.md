# R0 draft · Implementation slices and evidence of success

[Decision](decision.md) · [Data contract](schema.md) · [Skill skeletons](skills.md)

R0 stops at design. The 2026-12-21 owner brief scopes R1 and R2 for implementation, R3 to a small pilot and R4 out of this round. Estimates below are engineering days including focused tests, excluding review queues. The paths are proposed change sites, relative to the repository root. No ticket creation is implied.

## R1 · Decide only what the evidence supports

### R1.1 · Give ledger rows and retained observations identities · 2 days

Extend `runtime/interview/record.md` and `runtime/checks/evidence.md`. Add `schemas/research-pack.schema.json`, `schemas/evidence.schema.json` and a new `research_pack.py` under `scripts/`. Define hinge objects in the pack schema's definitions and validate them directly from the ledger. Keep the existing candidate ADR first-cell lookup intact.

**Accept when** a fixture regenerates the same pack from ledger, scope and retained inputs, even after deleting the view. Test absent, empty, corrupt, stale and ambiguous inputs. Every refusal names the affected outcome and next probe. A new ID for unchanged evidence cannot supersede a choice. A new decisive observation can, with the prior row still readable. Exercise reopening, a kill condition and concurrent conflicting successors.

### R1.2 · Produce packs on demand and at Intent · 1–2 days, after R1.1

Revise `skills/research/SKILL.md`, its `agents/openai.yaml` prompt and `jobs/research.md`. Add `runtime/interview/research.md` and update `skills/align/SKILL.md` and `skills/brief/pipeline.md`. The caller writes accepted direction to the ledger. A standalone topic can record a bounded finding as its decision about the question, without adopting an implementation.

**Accept when** direct and implicit calls return the same supported facts, citations, gaps and pack location. A material unknown keeps the affected design provisional. Test partial consumer coverage, unavailable evidence, a fresh prototype verdict and a light pack based on one retained source. A missing pack blocks even a small goal. Show an attributable, reasoned, single-use recovery override in the ledger. Reject missing reasons, self-authorization and reuse. Dependent work remains blocked until a valid pack resolves its premises.

### R1.3 · Carry the gate through refine, dispatch and resume · 2–3 days, after R1.2

Update `skills/refine/SKILL.md`, `skills/refine/chat-plan.md`, `skills/dispatch/iteration.md`, `skills/autopilot/SKILL.md`, `skills/autopilot/run-card.md` and `runtime/board/board.md`. Call the same evaluator from `scripts/autopilot_card.py` at phase advance and `scripts/next_tickets.py` at local selection, claim and acceptance. Apply it directly to refreshed native IDs on remote boards. Include alignment in the verified handoff via `scripts/run_control.py` so transfer preserves the mapping.

**Accept when** a blocked outcome prevents its cut, launch and transitive dependents while a disjoint ticket can run. Include chat-plan entry, a preexisting ticket, scope change between selection and launch, split, direct, full, assume and take-over paths. An already running worker's output stays unaccepted on reopen. No duplicate interview, remote ticket mirror or new permission. If all work is blocked, report the unresolved rows and follow the [card's stop rules](../../../skills/autopilot/SKILL.md#stop).

### R1.4 · Replay two historical cases · 1–2 days, after R1.3

Add pinned fixtures and a short assessment under `docs/rehearsals/`, following the [planning rehearsal](../../rehearsals/planning.md). Replay from the parent with only information available then. Unlock later evidence separately. These are **candidate missing questions inferred from changes**, not assertions about what anyone privately knew.

| Case and historical evidence | Probe and expected difference |
|---|---|
| Direction reversal. `git show 5bdc7b45 -- hosts/pi/bootstrap.ts` adds handling for a two-line T3 take-over via the historical helper `pi_take_over.py`. `git show 009940f8 -- hosts/pi/bootstrap.ts` removes that route. [ADR 0027](../0027-a-session-record-proves-human-intent.md) was superseded by [0028](../0028-a-persons-typed-take-over-proves-it-in-t3.md). | Starting at `5bdc7b45^`, ask which hosts can attribute the initiating turn and how many messages a second take-over needs after a card write. Trace two consecutive requests with recorded or synthetic host fixtures, labeling which. Block adopting the mechanism until that cost and coverage are known. Show the later observation that would support a successor row. Preserve the distinct full-card confirmation requirement. |
| Small fix. `git show 702cf139 -- benchmarks/spawn_trace.py tests/test_inprocess_cli.py` changes when the tracer reads its log path. | At `702cf139^`, ask whether the path survives a CLI replacing its environment. A single local reproduction can settle this factual gap. After that, expect no material fork, one light pack and no extra worker or owner exchange. Confirm the tracer still counts the spawn at the fix. |

**Accept when** both replays retain original refs, commands, evidence IDs, the earliest overlooked question, before/after decisions and affected tickets. Show where the gate would intervene and where it would add no value. If earlier records already answer a question, say so and replace the fixture with a documented case that exercises the missing condition. Do not claim saved time from a counterfactual.

For the small case, compare the same local Intent-to-ready path with and without Gate 1, alternating order over 30 warm pairs on the same machine and inputs. Retain raw durations, median and p95 paired overhead, worker launches, model turns and prompts. Proposed “not noticeably slower” target is **≤1 second p95 added time and zero extra workers, model turns or owner prompts**. Include evidence retention and rendering of the pack. If it misses, reduce redundant reads and repeat before rollout.

## R2 · Make each outcome inspectable

### R2.1 · Resolve the complete claim inventory · 2–3 days, after R1.1

Add `schemas/verification-report.schema.json`, `verification.py` under `scripts/` and `runtime/checks/verification.md`. Update `runtime/checks/README.md`, `runtime/checks/accept.md`, `skills/dispatch/handoff.md` and `skills/review/report.md` to capture assignments, original check commands, dispositions and criterion joins while evidence exists. Reuse `scripts/check_receipts.py`, `scripts/review_target.py` and `scripts/run_check.py`. Keep `schemas/acceptance-freeze.schema.json`, `schemas/gate-receipt.schema.json` and `schemas/decision.schema.json` unchanged.

**Accept when** managed, inline, manual, remote and standalone fixtures enumerate all expected rows, including unrun criteria. Cover all three verdicts. Delete a log after a green run, alter a file, substitute a different attempt, omit a comparison side and try a stale head. Each missing or invalid proof yields an explicit gap and never passes. Preserve a legitimate reuse reason and the original pin. Failed historical attempts remain visible.

### R2.2 · Render an offline report · 2 days, after R2.1

Implement the [renderer interface](skills.md#deterministic-renderer-contract-for-r2) in `verification.py` under `scripts/`. Add fixture-based rendering tests and an offline inspection case in `docs/rehearsals/`.

**Accept when** identical inputs produce byte-identical JSON and HTML across two output roots. Open the single copied HTML file offline at desktop and narrow widths. From each matrix row reach the correct artifact, before/after pair or gap and rerun instructions. Verify text labels without color, safe escaping of hostile titles, no external requests, no exposed secrets and no executable evidence. Reject broken anchors, stale or partial output, and a required visual claim with only a filename. Retain screenshots and the tested HTML for review.

### R2.3 · Register the skill and connect Observation · 1–2 days, after R2.2

Add `skills/verification/SKILL.md` and `skills/verification/agents/openai.yaml`. Update `.agents/skills/writing-agent-docs/architecture.json`, `tests/test_cross_host.py`, `README.md`, `skills/brief/pipeline.md`, `skills/dispatch/SKILL.md` and `skills/review/SKILL.md`. Map the new command below its callers. Keep review responsible for judgment.

**Accept when** both the slash command and implicit selection work without starting a workflow. Dispatch can render partial progress and review can refresh it at the integrated head. An omitted criterion stays visible. Model prose cannot supply a verdict, change scope or create an evidence URL. Run the doc checker and cross-host discovery tests.

### R2.4 · Enforce delivery and link the owner view · 2–3 days, after R1.3 and R2.3

Update `runtime/board/board.md`, `scripts/next_tickets.py` delivery checks, `scripts/run_control.py` terminal checks, `skills/autopilot/SKILL.md`, `skills/pr/SKILL.md`, `standards/pr.md` and `skills/brief/SKILL.md`. Use the same read-only report check on the remote path. PR and brief show verdict, head, gaps and a verified authorized report link. With only local access, link the file in the owner's briefing and identify it by digest and availability in the PR. Never publish private files implicitly, consistent with [PR guidance](../../../skills/pr/SKILL.md#description).

**Accept when** missing, stale or failed required proof refuses publication and delivered states through local and remote paths, including interrupted handoff. A current report still cannot waive review, E2E, required hosted checks or authority. Simulate loss of an artifact between render and delivery. Brief reports the gap without writes. Verify that an authorized reviewer link opens the pinned report, and that no private path leaks when sharing is unavailable. A mandate requiring remote access stays blocked until that access works.

## Rollout and limits

Keep each round reviewable as one coherent switch. Revert the affected round together if the replay budget fails or a false pass occurs. Preserve evidence for diagnosis. R3 should sample one small and one uncertain workstream with owner inspection before wider use. R4 is deferred.

R0 inspected repository contracts and Git history. It did not run either replay, benchmark the proposed gate, render HTML, verify live host behavior or test artifact sharing. The performance target, replay interpretation and pilot size are proposals.

## Open questions for Ezou or ZoZo

1. Is a missing-pack override limited to recovering evidence, or may the owner also authorize a named reversible investigation outside that scope? Dependent implementation stays blocked either way.
2. Is one second of p95 added latency with no extra turns the right small-work budget?
3. Which approved destination and audience should receive the HTML? When sharing is unavailable, is an owner-local copy plus a PR digest sufficient, or must reviewer access block publication?
