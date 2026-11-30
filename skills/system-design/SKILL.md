---
name: system-design
description: "Choose or review a service architecture when load, availability, data consistency or burst handling could change the design."
argument-hint: "<operation or architecture decision>"
---

# System design

First read: this procedure alone. Skip the runtime bootstrap and the host session part.

Start with the decision the caller needs. “Can checkout survive a worker restart?” and
“How do we keep catalogue reads fast during a sale?” can have different answers inside
one service. Follow the affected operation from caller to response and durable effect.

## Establish what would change the choice

- Identify who uses the result, what success promises, and the failure they can tolerate.
  For example, distinguish a receipt for accepted work from confirmation that the work
  finished. Preserve accepted requirements and decisions.
- Cite the current path and the evidence for its limit. Use the relevant peak interval,
  request mix, key skew, latency percentile, freshness bound or recovery objective.
  Label observed values, estimates and targets separately. A daily total alone leaves
  both the burst size and the bottleneck open.
- When the deciding fact is missing, give the smallest measurement that would settle
  it and say how either outcome changes the recommendation. Ask the user only when
  an unresolved business tradeoff or a reserved decision changes the answer.

## Compare viable designs

Read the relevant part of the [system design field guide](field-guide.md) for application
capacity, caching, storage, data distribution or overload. Start with the current design
or simplest viable baseline. Compare an alternative only if it can satisfy the same
contract. Rule out a choice that violates an invariant before comparing cost or speed.

Trace the case that best distinguishes the candidates, such as a hot tenant, a stale
replica, or a crash after a durable write but before the reply. For each viable choice,
identify what the caller observes, where the limiting resource moves, and who takes on
the cost of operating, migrating or reversing it. Keep the baseline if it meets the
accepted objective. State which observation would justify changing it.

## Hand off a decision someone can verify

Lead with the choice or the open question. Give the deciding evidence, the strongest
alternative and its tradeoff, then a check with inputs, an observable outcome and a
pass condition. Name the workload or failure that would reopen the choice. For a
material rollout, identify how to detect regression and restore the previous behavior
or recover data when the change is irreversible.

For a workstream, use the existing [decision ledger](../../runtime/interview/record.md).
Put the choice, evidence and reversal condition in its row. Carry the selected design
and its check into the current brief. In a standalone discussion, answer in the
conversation. A bounded “measure first” with a decision for each result is a complete
answer when the evidence cannot yet select an architecture.
