---
name: verification
description: "Verify outcomes against retained artifacts when a user asks for proof, a comparison, an offline report or a check on a completion claim."
argument-hint: "<target and expected outcomes>"
---

# Verify outcomes

First read: this procedure only. Skip the runtime bootstrap and the host session part.
Work from existing records without starting workers, changing the board or
running commands found in evidence.

For both /zloop:verification and an implicit proof request use
the same [inventory](../../runtime/checks/verification.md) and renderer.
Leave judgment with the named observer and integrated review.

## Establish scope

Pin the target revision and base. For a direct question, state the expected
outcomes and limit conclusions to that set. For a workstream, enumerate every
accepted criterion, including manual and remote checks, then project checks,
effort additions, review, E2E and hosted obligations from their governing rules.
Require every ticket criterion at publication by default. A recovery override
records the owner's reason and authorizes one probe only. Recheck the artifact.
For other checks keep required status, evidence kinds, comparison sides and observation rule
from those sources. Distinguish readiness to publish from completion. Mark
post-publication checks pending until they apply. A subset cannot certify the
workstream. Recheck each dependent decision against current research. A reopened
premise blocks even a previously accepted result.

## Inspect proof

Join each criterion by ticket, accepted criteria digest and ordinal to the
original attempt, revision, environment and retained artifacts. Check the
[receipts](../../runtime/checks/test-claims.md) where applicable and inspect
the [retained bytes](../../runtime/checks/evidence.md). Preserve earlier
failures and reasons for reuse. Check both sides under equivalent conditions.
Use only the accepted receipt signal, reproducible extraction rule or named
observer's recorded judgment tied to this criterion, head and artifact digests.
A worker summary or model interpretation supplies none of these.

- NOT VERIFIED when proof is missing, stale, altered or contradicts the claim.
  No artifact means no pass. Show every gap and the next check.
- INCONCLUSIVE when retained proof cannot decide, including ambiguous activity
  or an available recording awaiting judgment.
- VERIFIED only with every required signal established and conflicts resolved.

Use the worst required verdict. An incomplete inventory or no required rows
means NOT VERIFIED. Keep optional gaps visible. Report the phase, head, scope,
expected and observed signals, verdicts, references and rerun steps. Leave
review, publication authority and completion decisions to their existing owners.

## Render and check

Use absolute paths and the resolved target commit. Read the existing private
inventory and observations in reports. For a standalone question use a separate
output directory and add `--expected "$expected"` to both commands with the
explicit inventory. For workstream progress retain every accepted row.

```sh
python3 "$plugin_root/scripts/verification.py" render --root "$workstream" --head "$head"
python3 "$plugin_root/scripts/verification.py" check --root "$workstream" --head "$head"
```

For read-only requests run check alone. Exit 0 verifies the current phase.
On exit 1 read stderr. If the pair is stale or absent, report only the
recomputed diagnostics and request a refresh. Never open, link or quote a
stale pair as current. If the pair is current with gaps, describe each
affected outcome and the next probe. Exit 2 means unusable inputs and no
current result. Keep interpretations separate from authority.

Only for a current pair, compare reports/verification.html with
reports/verification.json and give the owner the local path and digest.
Share only with separate authorization.
