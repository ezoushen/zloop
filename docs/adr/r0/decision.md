# Bind direction and completion to evidence the owner can inspect

**R0 draft ADR · 2026-12-21 Taipei · for discussion only.** This PR contains a candidate, outside the numbered [decision index](../README.md). On owner acceptance, assign the next free number, check it on main and update the index and its [test](../../../tests/test_repo_adrs.py) together per the [ADR rules](../../../runtime/domain/adr.md). R0 installs neither skill.

Thin research can leave a choice resting on an assumption that fails after tickets are cut, and a green summary can hide which outcome nobody observed. At **Intent**, require a Research Pack before align commits to WHAT, WHY and HOW or refine commits to a cut, so the deciding question can still change the design cheaply. At **Observation**, build a Verification Report while the output still exists, then revalidate it at **Delivery** before PR publication or a claim of completion in brief, so the owner can trace each outcome to the bytes that support it.

## Considered Options

- Keep citations and narrative reports alone. [Research](../../../skills/research/SKILL.md) already requires primary sources, [align](../../../skills/align/SKILL.md) reopens contradicted decisions and [retention](../../../runtime/checks/evidence.md) already rejects missing proof. Our inference is that a reader can still miss a consumer, an unexamined premise or an omitted criterion. A check over the expected set can expose omissions even when every reported item passed.
- Maintain separate approval records for the pack and report. That would make each easy to query but let an edited report disagree with the [ledger](../../../runtime/interview/record.md), [board](../../../runtime/board/board.md) or [receipts](../../../runtime/checks/test-claims.md). Instead both skills project the same records on demand. Deleting a view costs a rebuild. Deleting its evidence costs the claim.

## Consequences

**Gate 1 limits what can be decided.** A question is material if either answer changes scope, approach, acceptance or the ability to undo the change. Give the alternatives, assumptions and unresolved questions stable IDs and scope. An open material question blocks dependent refinement and dispatch, including downstream dependencies. Unrelated work with established boundaries can proceed. A missing or empty pack blocks by default. Small work can use one retained primary observation with a bounded decision and reversal condition, without another interview.

**A change needs a reason that can be checked.** A ledger row names its evidence IDs, deciding assumption, reopen trigger and kill criterion. A contradicted assumption, changed input or new owner constraint reopens the affected scope. A failed kill criterion stops that approach. Only fresh relevant evidence can support a successor row that explicitly supersedes the prior choice. Preserve the original and tell the owner when their decision is affected. Rewording the same opinion cannot restart design. This should reduce oscillation, a hypothesis for the [replays](slices.md).

**Gate 2 limits what can be claimed.** Missing retained proof always creates a visible gap. Required gaps prevent delivery even if the command exited zero. Keep failed attempts, show both sides of comparisons and link directly to the evidence in an offline report. Existing review, E2E, publication and authorization requirements still apply.

**Exceptions stay visible.** Record every override in the ledger with its reason, source, scope and expiry. The proposed missing-pack exception permits only bounded investigation to restore the pack. It cannot turn an unknown into a fact, a gap into a pass or a request into a grant.

See the [data contract](schema.md), [two callable skill drafts](skills.md) and [implementation slices and owner questions](slices.md).
