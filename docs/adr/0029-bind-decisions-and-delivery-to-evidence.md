---
status: superseded by ADR-0031
---
# Bind direction and completion to evidence the owner can inspect

Thin research can leave a choice resting on an assumption that fails after tickets are cut, and a green summary can hide which outcome nobody observed. At **Intent**, require a Research Pack before align commits to WHAT, WHY and HOW or refine commits to a cut, so the deciding question can still change the design cheaply. At **Observation**, build a Verification Report while the output still exists, then revalidate it at **Delivery** before PR publication or a claim of completion in brief, so the owner can trace each outcome to the bytes that support it.

## Considered Options

- Keep citations and narrative reports alone. [Research](../../skills/research/SKILL.md) already requires primary sources, [align](../../skills/align/SKILL.md) reopens contradicted decisions and [retention](../../runtime/checks/evidence.md) already rejects missing proof. Our inference is that a reader can still miss a consumer, an unexamined premise or an omitted criterion. A check over the expected set can expose omissions even when every reported item passed.
- Maintain separate approval records for the pack and report. That would make each easy to query but let an edited report disagree with the [ledger](../../runtime/interview/record.md), [board](../../runtime/board/board.md) or [receipts](../../runtime/checks/test-claims.md). Instead both skills project the same records on demand. Deleting a view costs a rebuild. Deleting its evidence costs the claim.

## Consequences

**Gate 1 limits what can be decided.** A question is material if either answer changes scope, approach, acceptance or the ability to undo the change. Give the alternatives, assumptions and unresolved questions stable IDs and scope. An open material question blocks dependent refinement and dispatch, including downstream dependencies. Unrelated work with established boundaries can proceed. A missing or empty pack blocks by default. Small work can use one retained primary observation with a bounded decision and reversal condition, without another interview.

**A change needs a reason that can be checked.** A ledger row names its evidence IDs, deciding assumption, reopen trigger and kill criterion. A contradicted assumption, changed input or new owner constraint reopens the affected scope. A failed kill criterion stops that approach. Only fresh relevant evidence can support a successor row that explicitly supersedes the prior choice. Preserve the original and tell the owner when their decision is affected. Rewording the same opinion cannot restart design. This should reduce oscillation, a hypothesis for the [replays](r0/slices.md).

**Gate 2 limits what can be claimed.** Missing retained proof always creates a visible gap. Required gaps prevent delivery even if the command exited zero. Keep failed attempts, show both sides of comparisons and link directly to the evidence in an offline report. Existing review, E2E, publication and authorization requirements still apply.

The decision-maker within the mandate adjudicates relevance to the deciding premise. A reserved choice stays with its owner. Under [ADR 0025](0025-the-user-is-reached-for-context-or-authority.md), `--assume` still records reversible defaults without an interview. It cannot establish a material fact. Dependent work waits for evidence even in hands-off runs.

Only a recorded owner grant consumed once can authorize recovery of missing evidence. Even a named reversible investigation beyond recovery needs a separate later decision. Existing permissions still apply.

At publication and again at completion, require current readiness for each dependent decision and proof from the accepted check or designated observer. Hosted results available only after publication gate completion. Keep reports local in `.scratch/` and link from the brief or an authorized PR. Never publish implicitly. An owner-local copy and PR digest suffice unless the mandate requires remote access.

Small work must add at most one second at p95 including fresh observation and retention, with zero additional workers, model turns or owner prompts. On a miss, reduce redundant reads and measure again. The pilot passed this budget.

## Default operation and rollback

Both gates are on by default. Ticket admission already checks the current pack
and delivery rebuilds the report. Neither requires a flag. Treat every ticket
criterion as required at publication, even if its inventory says optional or
later. Only separate obligations such as hosted CI may wait for completion.
Optional supplementary checks still show gaps.

For a recovery override, record the owner's reason, scope, probe, head, expiry
and authorization ID in an override row in ledger.md. Match the approved
managed event and call run_control.reserve_recovery before the probe. It
records consumption once. Rebuild the missing evidence and rerun both checks.
An override cannot waive proof or convert an unknown into a fact.

To disable both checks for new work, pin a separate local plugin checkout to
`96bbb17edec2be964b1acc3dea8377562ddafedf` (before ticket admission and
delivery enforcement) and reload the host from it. This also rolls back later
fixes. Keep active runs on their original version. Restore the current plugin
and reload to re-enable the defaults.

See the [contracts](r0/schema.md) and [implementation slices](r0/slices.md).
