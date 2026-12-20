---
name: research
description: "Build a cited Research Pack at Intent before choosing direction or cutting tickets. Answer direct questions from primary sources. Use when a plan, review or decision depends on a fact nobody has checked: documentation, an API, code usage or behavior."
argument-hint: "<question>"
---

# Research a question

First read: the runtime bootstrap (`../../bootstrap.md`), the host session part.

Read when a plan, review or blocked ticket depends on a fact nobody has checked:
the user's request, align, review and dispatch use it. The procedure gathers evidence;
the caller decides what to do with it.

## Rules

- Read primary sources: the project's own code, configuration and data, the official
  documentation, specifications and first-party interfaces of what it depends on.
  A secondary write-up is a lead to its source, not evidence.
- Cite every claim to the source that owns it: a path and line, a command and its
  output, or a link with the version it describes. A claim with no source is marked
  unverified, never stated as fact.
- Measure every real consumer, not one. When a fact is about how something is used,
  find all its callers, readers, inputs or users in scope and check each; a single
  sample shows only that one case. Name the ones that could not be checked.
- Settle every available fact before asking the user to choose. A question to the
  user carries only what the evidence cannot decide, [with context](../../runtime/ask/ask.md).
- No separate fact-checker is mandatory. The researcher's citations are the check;
  the caller adds an independent verification only where a wrong fact would be costly.

## Run

For one or two expected tickets with complete local coverage, no material fork
and no pause-list action, make a light pack inline from one or more retained
primary observations. Add no worker, model turn or owner prompt. Otherwise use
a full pack with alternatives and a distinguishing probe for each uncertainty.
For a full pack, run it as a background worker so the caller keeps working while it reads: the
registered [research job](jobs/research.md) of the researcher, on the cheapest
permitted model adequate for reading. Follow the shared launch, registration,
wait, collection and retirement contract; pass the absolute adapter, agent and job
paths with the job inputs. Count it in [shared capacity](../../runtime/resources/capacity.md)
and record it in the workstream's dispatch report when one exists, like any other worker. It reads and runs read-only
commands; it changes no code, configuration or tracker state.

Save the findings where the project already keeps such notes, following its
convention; with none, use the workstream's `.scratch/<slug>/` folder and say where.
Return the file's path, the answer in a few lines, and the open points with what
each would take to settle.

## Research Pack at Intent

The caller generates the pack in `reports/research.json` under the
workstream or topic using the [pack schema](../../schemas/research-pack.schema.json).
Follow [the shared procedure](../../runtime/interview/research.md). Retain the finding and
[attempt metadata](../../schemas/evidence.schema.json) separately. Record
question and hinge IDs, scoped consumer coverage, cited facts, gaps, decisions,
assumptions and readiness per outcome. Separate interpretation from observation.
If no facts survive, return a diagnostic and next probe.

Before settling direction, check the [ledger](../../runtime/interview/record.md).
The decision-maker records why the observation addresses the deciding premise.
A change needs new relevant evidence and a successor that supersedes the earlier
row for that same scope and hinge. Reject cycles and competing successors.
Reopen on contradiction and stop a choice when its kill condition holds.
A missing or stale pack is never ready. An unresolved material fact blocks dependent refine, dispatch and delivery.
Under `--assume`, record an authorized reversible policy default that preserves
existing behavior and proceed. It cannot settle an empirical premise.
Use `blocked` for missing proof once independent work and probes are exhausted.
Use `waiting-on-user` only for a required owner action under the card rules.
Keep independent work moving. A recorded grant can cover only recovery of
missing evidence, never readiness or wider investigation.

## Invoked directly

When the user asks for research, the user's question is the question and this session
is the caller. With no workstream under way and no notes convention, save the findings in
`.scratch/<topic>/`, named for the question. Record only the bounded finding as the decision. With a worker and no dispatch report, name the helper in the answer.
Then answer in the conversation: the answer with its citations, the file's path, and
the open points.
