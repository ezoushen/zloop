# Research and verification implementation slices

[ADR 0029](../0029-bind-decisions-and-delivery-to-evidence.md) · [Research and evidence](schema.md) · [Verification](verification.md) · [Renderer](skills.md)

R0 supplies the accepted decision, three schemas, callable skills and registration tests. After it lands, start R1.1 and R2.1 in separate worktrees. Each maps its new script in `.agents/skills/writing-agent-docs/architecture.json` in a separate module entry. Reconcile those additive edits at integration. R2.1 uses schema fixtures for readiness until R2.4 joins the live evaluator. Estimates include focused tests in engineering days. Stage admission and handoff separately within R1.3, inventory and adjudication within R2.1.

## R1 · Decide only what the evidence supports

### R1.1 · Give ledger rows and retained observations identities · 2 days, after R0

Extend `runtime/interview/record.md` and `runtime/checks/evidence.md`. Use the R0 schemas and add `research_pack.py` under `scripts/`. Validate assembled ledger rows against the pack definitions. Keep the existing candidate ADR first-cell lookup intact.

**Accept when** a fixture regenerates the same pack from ledger, scope and retained inputs, even after deleting the view. Test absent, empty, corrupt, stale and ambiguous inputs. Every refusal names the affected outcome and next probe. A new ID for unchanged evidence cannot supersede a choice. A new decisive observation can, with the prior row still readable. Exercise reopening, a kill condition and concurrent conflicting successors. Reject unrelated or unadjudicated evidence, self-supersession, cross-scope resolution and cycles including reopening edges.

### R1.2 · Produce packs on demand and at Intent · 1–2 days, after R1.1

Connect the research skill and job to generation and serialized recovery in `scripts/run_control.py` and `runtime/workers/control.md`. Add `runtime/interview/research.md` and update `skills/align/SKILL.md` and `skills/brief/pipeline.md`. Use the common ledger writer for every caller. Test annotated IDs, candidate ADR lookup, verbatim directives, concurrent appends and owner-only metric allowances in `scripts/next_tickets.py`. A standalone topic can record a bounded finding as its decision about the question, without adopting an implementation.

**Accept when** direct and implicit calls return the same supported facts, citations, gaps and pack location. A material unknown keeps the affected design provisional. Test partial consumer coverage, unavailable evidence, a fresh prototype verdict and a light pack based on one retained source. A missing pack blocks even a small goal. Show an attributable, reasoned, single-use recovery override in the ledger. Reject missing reasons, self-authorization, pending, denied, expired or mismatched grants, duplicate authorization under another row, racing consumers and replay after interruption. Dependent work remains blocked until a valid pack resolves its premises.

### R1.3 · Carry the gate through refine, dispatch and resume · 4–5 days, after R1.2

Update `skills/refine/SKILL.md`, `skills/refine/chat-plan.md`, `skills/dispatch/iteration.md`, `skills/autopilot/SKILL.md`, `skills/autopilot/run-card.md` and `runtime/board/board.md`. Call the same evaluator from `scripts/autopilot_card.py` at phase advance and `scripts/next_tickets.py` at local selection, claim and acceptance. Apply it directly to refreshed native IDs on remote boards. Bind scoped research identity in `scripts/dispatch_state.py` at batch creation and guarded admission. Clarify material assumptions in `runtime/ask/reserved.md`. Update the handoff contract in `runtime/workers/control.md`. Include alignment in `schemas/handoff.schema.json` and the verified handoff via `scripts/run_control.py` so transfer preserves the mapping.

**Accept when** a blocked outcome prevents its cut, launch and transitive dependents while a disjoint ticket can run. Include chat-plan entry, a preexisting ticket, scope change between selection and launch, split, direct, full, assume and take-over paths. Test relocated and retired paths with restoration or refreeze and rerun. Distinguish reversible policy defaults from unresolved facts. Change inputs under the admission guard and on resume. Require fresh validation before acceptance. An already running worker's output stays unaccepted on reopen. No duplicate interview, remote ticket mirror or new permission. If all work is blocked, report the unresolved rows and follow the [card's stop rules](../../../skills/autopilot/SKILL.md#stop).

### R1.4 · Replay two historical cases · 1–2 days, after R1.3

Add pinned fixtures and a short assessment under `docs/rehearsals/`, following the [planning rehearsal](../../rehearsals/planning.md). Replay from the parent with only information available then. Unlock later evidence separately. These are **candidate missing questions inferred from changes**, not assertions about what anyone privately knew.

| Case and historical evidence | Probe and expected difference |
|---|---|
| Direction reversal. `git show 5bdc7b45 -- hosts/pi/bootstrap.ts` adds handling for a two-line T3 take-over via the historical helper `pi_take_over.py`. `git show 009940f8 -- hosts/pi/bootstrap.ts` removes that route. [ADR 0027](../0027-a-session-record-proves-human-intent.md) was superseded by [0028](../0028-a-persons-typed-take-over-proves-it-in-t3.md). | Starting at `5bdc7b45^`, ask which hosts can attribute the initiating turn and how many messages a second take-over needs after a card write. Trace two consecutive requests with recorded or synthetic host fixtures, labeling which. Block adopting the mechanism until that cost and coverage are known. Show the later observation that would support a successor row. Preserve the distinct full-card confirmation requirement. |
| Small fix. `git show 702cf139 -- benchmarks/spawn_trace.py tests/test_inprocess_cli.py` changes when the tracer reads its log path. | At `702cf139^`, ask whether the path survives a CLI replacing its environment. A single local reproduction can settle this factual gap. After that, expect no material fork, one light pack and no extra worker or owner exchange. Confirm the tracer still counts the spawn at the fix. |

**Accept when** both replays retain original refs, commands, evidence IDs, the earliest overlooked question, before/after decisions and affected tickets. Show where the gate would intervene and where it would add no value. If earlier records already answer a question, say so and replace the fixture with a documented case that exercises the missing condition. Do not claim saved time from a counterfactual.

For the small case, compare the same local Intent-to-ready path with and without Gate 1, alternating order over 30 warm pairs on the same machine and inputs. Retain raw durations, median and p95 paired overhead, worker launches, model turns and prompts. The accepted limit is **≤1 second p95 added time and zero extra workers, model turns or owner prompts**. Include obtaining a fresh local observation, evidence retention and rendering of the pack. If it misses, reduce redundant reads and repeat. Block rollout until it passes.

## R2 · Make each outcome inspectable

### R2.1 · Resolve the complete claim inventory · 4–5 days, after R0

Use the R0 report schema. Add `verification.py` under `scripts/` and `runtime/checks/verification.md`. Update `runtime/checks/README.md`, `runtime/checks/accept.md`, `skills/dispatch/handoff.md` and `skills/review/report.md` to capture assignments, original check commands, dispositions and criterion joins while evidence exists. Reuse `scripts/check_receipts.py`, `scripts/review_target.py` and `scripts/run_check.py`. Keep `schemas/acceptance-freeze.schema.json`, `schemas/gate-receipt.schema.json` and `schemas/decision.schema.json` unchanged.

**Accept when** managed, inline, manual, remote and standalone fixtures enumerate all expected rows, including unrun criteria. Cover all three verdicts. Delete a log after a green run, alter a file, substitute a different attempt, omit a comparison side and try a stale head. Each missing or invalid proof yields an explicit gap and never passes. Preserve a legitimate reuse reason and the original pin. Check the phase matrix including all-optional inventories and the same required hosted row pending at publication, blocking premature completion and passing with proof. Reject false observations with genuine logs, wrong criterion joins and unresolved contrary reruns. Ambiguous activity or missing observer judgment cannot pass. Failed historical attempts remain visible.

### R2.2 · Render an offline report · 2 days, after R2.1

Implement the [renderer interface](skills.md#deterministic-renderer-contract-for-r2) in `verification.py` under `scripts/`. Add fixture-based rendering tests and an offline inspection case in `docs/rehearsals/`.

**Accept when** shuffled set inputs and tied sort keys produce byte-identical JSON and HTML across two output roots. Preserve repeated rerun steps in order in both outputs. Verify check never writes diagnostics. Open the single copied HTML file offline at desktop and narrow widths. From each matrix row reach the correct artifact, before/after pair or gap and rerun instructions. Verify text labels without color, safe escaping of hostile titles, no external requests, no exposed secrets and no executable evidence. Reject broken anchors, stale or partial output, and a required visual claim with only a filename. Check both JSON and HTML against sensitive text, image pixels, URL parameters, arguments, environment and local paths. Require approved exports bound to original digests. Retain screenshots and the tested HTML for review.

### R2.3 · Connect verification to Observation · 1–2 days, after R2.2

Connect `skills/verification/SKILL.md` to the renderer. Update `skills/dispatch/SKILL.md` and `skills/review/SKILL.md`. Keep review responsible for judgment.

**Accept when** both the slash command and implicit selection work without starting a workflow. Dispatch can render partial progress and review can refresh it at the integrated head. An omitted criterion stays visible. Model prose cannot supply a verdict, change scope or create an evidence URL. Run the doc checker and cross-host discovery tests.

### R2.4 · Enforce delivery and link the owner view · 2–3 days, after R1.3 and R2.3

Update `runtime/board/board.md`, `scripts/next_tickets.py` delivery checks, `scripts/run_control.py` terminal checks, `skills/autopilot/SKILL.md`, `skills/pr/SKILL.md`, `standards/pr.md` and `skills/brief/SKILL.md`. Apply both gates in `hooks/yield_gate.py` and `scripts/autopilot_card.py` including tracker URLs and legacy terminals. PR and brief show verdict, head, gaps and a verified authorized report link. With only local access, link the file in the owner's briefing and identify it by digest and availability in the PR. Never publish private files implicitly, consistent with [PR guidance](../../../skills/pr/SKILL.md#description).

**Accept when** missing, stale or failed required proof refuses publication and delivered states through local and remote paths, including interrupted handoff. A current report still cannot waive review, E2E, required hosted checks or authority. Reopen after acceptance and immediately before publication with a fresh report. Block affected delivery. Distinguish pending hosted checks at publication from failed or missing results at completion. Require original receipt paths and Git bindings on transfer. Simulate loss of an artifact between render and delivery. Brief reports the gap without writes. Verify that an authorized reviewer link opens the pinned report, and that no private path leaks when sharing is unavailable. A mandate requiring remote access stays blocked until that access works.

## Rollout and limits

Keep each round reviewable as one coherent switch. Revert the affected round together if the replay budget fails or a false pass occurs. Preserve evidence for diagnosis. R3 should sample one small and one uncertain workstream with owner inspection before wider use. R4 is deferred.
