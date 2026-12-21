# Research before commitment

For a direct question or Intent, retain the finding and evidence, then follow
[the ledger format](record.md). The caller alone runs
`python3 scripts/research_pack.py append --root "$workstream" --row "$row"`
with a complete row file. Use the same writer for align, refine, chat plans and
autopilot. A topic decision answers the question without choosing an implementation.

Run `python3 scripts/research_pack.py render --root "$workstream" --head "$head"`.
Return the path, facts with citations and gaps. Use check in place of render
for a read-only briefing. Keep blocked choices provisional. Collect a fresh
prototype result for a material fork. Use light only with complete local coverage,
one or two expected tickets, no material fork and no pause action.

## Evidence recovery


For a missing pack the caller records a reasoned override in the ledger.
Use run_control.authorize_recovery with the bound native record. The owner types
`recover-evidence` and the canonical grant (override fields except id, plus
run_id, next revision and approved status). Call reserve_recovery with the row
ID, current head, outcomes and exact probe before acting. Only a successful
return permits that single probe. A reservation survives interruption. Reconcile
its use row on retry and stop. Rebuild the pack before dependent work.

## Reassessing a moved workstream

If the Git tree and retained inputs are unchanged, run
`python3 scripts/research_pack.py reassess --root "$workstream" --head "$head"`
with the new full workstream commit ID. This keeps the original pack and attempt
pinned. Admission verifies both trees and the input digest against
`reports/research-equivalence.json`. If the tree or a premise changed, reopen
affected decisions, gather fresh observations and render the pack again.
