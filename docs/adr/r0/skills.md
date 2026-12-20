# R0 draft · Two independent skills

[Decision](decision.md) · [Data contract](schema.md) · [Integration tickets](slices.md)

## One example across both calls

Illustrative — outcome O1 depends on D4, whose assumption U2 concerns a second client. U2 blocks O1 and its tickets but leaves O2 free. A retained probe E7 resolves U2 via D5. If it overturns D4, append D6 superseding D4 with E7 and recut O1. Later ticket T1 criterion 2 requires a comparison. With only a candidate, the row reads NOT VERIFIED, missing baseline. A retained baseline that never reaches the trigger changes that to INCONCLUSIVE. Only a comparable run meeting the agreed rule can verify it.

## Installation boundary

These are proposed entry points only. R1 revises [research](../../../skills/research/SKILL.md) and R2 adds `skills/verification/SKILL.md`. Both may be called directly or selected by the model through the description. Omit both `disable-model-invocation` and `user-invocable`. Keep [research's implicit policy](../../../skills/research/agents/openai.yaml) and give verification its own `agents/openai.yaml` with `policy.allow_implicit_invocation: true` and a matching prompt. Follow the [command registration rules](../../../.agents/skills/writing-agent-docs/SKILL.md#extend-the-architecture). The proposed scripts and runtime links inside the skeletons become available in their implementation rounds.

## R1 · /zloop:research

```markdown
---
name: research
description: "Build a cited Research Pack before settling a design or cutting tickets, when a premise changes, or when a question needs primary evidence."
argument-hint: "<question or workstream>"
---

# Research a question

First read: the runtime bootstrap (../../bootstrap.md), the host session part,
and the research contract in ../../runtime/interview/research.md.

Answer the bounded question. A direct call needs no plan, board or running
autopilot. Save the findings with project notes or under .scratch/<topic>/
and return the answer, citations, pack path, limitations and next probe.
Research grants no permission to refine or implement.

## Rules

Read primary code, configuration, records, specifications or first-party
interfaces at a pinned version. Check every real consumer in scope and name
any you could not inspect. Retain the decisive observations and their sources.
Keep inference separate. Identify the question whose answers would change
the choice, the cheapest observation that separates them and the condition
that would rule the choice out. Ask only for unresolved owner decisions.

For one or two expected tickets with no material fork, pause-list action or
unexamined consumer, project a light pack inline from current local evidence.
Keep at least one fact, its retained source, a decision and its reversal
condition. Escalate if the scope or uncertainty grows.

For a full investigation use the registered background research job in
jobs/research.md under the shared launch, capacity, collection and retirement
rules. Supply pinned worktree, question, consumers and report destination.
The researcher reads only and returns findings. The caller records the
worker, imports retained evidence and owns ledger writes. A helper never
launches another helper.

## Gate 1

Project reports/research.json through research_pack.py. Evaluate
each outcome before align adopts WHAT, WHY or HOW, before refine accepts
a cut and before dispatch starts dependent work. Return the blocking row
IDs and what would resolve them. An unresolved material assumption is an
unknown even in assume mode. Leave independent outcomes available.

On contrary evidence reopen the affected scope. Preserve the previous row.
To change direction cite the new evidence IDs, name the decision superseded
and explain which hinge changed. Stop an approach when its kill condition
fires. Return owner choices to their owner. Record any authorized exception
and its reason before acting. A missing pack never counts as ready.
```

The light path deliberately changes the [background worker rule](../../../skills/research/SKILL.md#run) only for projecting available local evidence. A fresh investigation keeps the [research job](../../../skills/research/jobs/research.md). Refer a question requiring a throwaway experiment to [prototype](../../../skills/prototype/SKILL.md) and return its retained verdict to the ledger. [System design](../../../skills/system-design/SKILL.md) continues to own the architectural choice.

## R2 · Proposed slash command /zloop\:verification

```markdown
---
name: verification
description: "Check claims against retained evidence and produce an offline visual report on request, when observations arrive or before delivery."
argument-hint: "<workstream or expected-claims file> [head]"
---

# Verify the claimed outcomes

First read: the runtime bootstrap (../../bootstrap.md), the host session part,
and ../../runtime/checks/verification.md.

Resolve the accepted scope and target commit. On a direct call use the
supplied scope and retained evidence without starting dispatch, review,
publication or new executions. Report missing scope explicitly. When called
from the loop include every required outcome, even those never run.

Supply only claim wording and clearly labeled interpretation to the generator.
Use verification.py to check and render the accepted inventory,
receipts and retained artifacts. Never author a link, verdict or observed
result. An unretained artifact automatically creates a gap and its claim
cannot pass. Explain what is missing and the smallest check that would
settle it. Return the exact head, verdict, report paths and required gaps.

Before delivery validate the current report against the same inputs again.
A report cannot grant approval or substitute for independent review.
```

## Deterministic renderer contract for R2

Proposed interface for both callers, with absolute paths and a resolved target SHA.

```sh
scripts_dir="$plugin_root/scripts"
python3 "$scripts_dir/verification.py" render --root "$workstream" --head "$head"
python3 "$scripts_dir/verification.py" check --root "$workstream" --head "$head"
```

Standalone mode also takes `--expected <file>` with the [claim keys and requirements](schema.md) and uses a separate output root. Workstream mode derives the inventory from authoritative inputs. The model may pass plain text keyed by an existing claim ID. Save this wording and interpretation with the report inputs for reproducibility. Ignore markup and refuse supplied evidence fields. Collector bindings and validated records alone determine IDs, paths, observations, verdicts and links.

**Render** reads the expected set, ledger, target identity, environment, attempt metadata, retained bytes, review bindings and applicable receipts. Validate first, then generate both views from one resolved snapshot. Order by canonical claim key, attempt and artifact digest. Use fixed UTF-8 serialization, UTC input times, stable anchors and versioned inline styles. Exclude wall clock, random IDs and machine-specific output paths. Stage both files, recheck input identity and publish by atomic file replacement. A partial pair fails validation. **Check** recomputes in memory and compares both files without writes. Return 0 for a current VERIFIED result, 1 for required gaps or stale output, 2 for unusable inputs or rendering failure. Write a diagnostic report on 1 when rendering is possible.

**One offline HTML file** opens directly with networking disabled. Lead with target, scope, verdict and required gaps. Show a claim × evidence matrix with text verdicts, expected and observed signals, environment and original revisions. Anchor each cell to artifact cards with source, run, digest, embedded proof and rerun command or manual steps. Pair labeled baseline and candidate side by side, stacked on narrow screens. Show an explicit missing side and keep prior failures accessible. Include the gap reason and next probe beside the claim.

Escape all text. Embed only approved inert representations such as text and PNG, with no remote loads, scripts, live HTML or automatic command execution. Show omissions and redactions. Keep originals under retention policy. If the embedded evidence cannot independently support a required claim, block delivery and request an adequate safe export. An offline copy describes its pinned snapshot only.
