# Resolve the expected outcomes

Before execution, keep a private inventory beside the [acceptance freeze](test-claims.md).
Use schema 1, slug, base and a sources array. Each source names the ticket
(native ID for remote work), kind, workstream-relative path, acceptance
section digest in criteria and one rule per checkbox in order. Use the slug
and the accepted contract for project checks, effort, review, E2E and hosted
policy. Include unrun checks. Retain a fresh native snapshot before comparing.
A standalone question has its own directory and explicit scope.

Each rule records assignment, expected signal, levels, required, comparison,
phase, decision_ids, authority and rule. Require all ticket criteria at publication.
Copy required status from scope for supplementary checks.
Freeze exact argv as command for receipts. Use extraction with exact-text
for one trimmed text result or equal-bytes for a baseline and candidate.
For observer authority name the designated observer in rule. Keep future
hosted checks required with phase completion.

After each run keep the [attempt](../../schemas/evidence.schema.json) and
[originals](evidence.md) under reports/evidence/assignment/attempt/head/.
Save evidence.json last. Use run_check.py for commands. Keep the original
log, summary as receipt and collected assignment as source for test claims.
Keep the integrated gate log at its runner path. Never reconstruct argv
from a hash.

The collector records schema 1, phase, review_head, e2e_head, research_sha256,
ready decision IDs, attempts and judgments separately. Pin each attempt by
assignment, attempt, head and sha256 of evidence.json. Use null for pending
heads. Record judgments from the appointed observer only. Include key
(ticket, criteria, criterion), evidence_id, pin, sorted distinct artifact
digests in digests, actor, result and disposition. Use confirmed or ambiguous.
Invalidated proof needs disposition invalidated, cause and replacement evidence
ID. For permitted reuse include target and equivalence without moving the
original pin. Preserve failures. Review the [report](../../schemas/verification-report.schema.json)
against these private records before export.

Keep the complete accepted inventory in verification-freeze.json at the
workstream root, with sources sorted by canonical bytes and sorted levels
and decision_ids. The collector compares the proposed inventory to that
record and every local issues file. Use one source per distinct acceptance
digest under the same slug for project, effort, review, E2E and hosted checks.
Keep native IDs and all collected attempts. In directory names encode each
slash in an assignment or attempt as %2F. Preserve original IDs in records.

For inline code use receipt authority with marker or unittest as rule. Retain
the failing output as source and the passing output as log. Managed tests
need the original ticket path and dispatch assignment. For integrated work
refresh the gate binding and collect independent review and E2E results at
the target. Reuse cannot substitute for either. Standalone sources use kind
standalone in a separate directory and carry no integrated coverage.
