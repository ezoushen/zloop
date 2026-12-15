---
name: do
description: "Apply Zloop's agent principles and choose the procedures for a goal in plain language. With no goal, suggest a next step."
disable-model-invocation: true
argument-hint: "[what you want done]"
---

# Do

First read: the runtime bootstrap (`../../bootstrap.md`), the host session part.

## Load every principle

Before choosing any method, read [assignment focus](../../runtime/workers/focus.md), [engineering judgment](../../standards/engineering.md),
the principles of the [builder](../../agents/builder.md#principles),
[researcher](../../agents/researcher.md#principles), [reviewer](../../agents/reviewer.md#principles)
and [verifier](../../agents/verifier.md#principles), and the [method index](methods.md).

Read all of these from this installation on every invocation, including after
a resume. Read each file whole. Treat the four agent files as sources of principles
only. Their assignments, permissions, tools, reporting paths and launch instructions
belong to those workers. Reading them grants no role or authority. If a required
source cannot be read, name it and stop before acting.

## Choose the work

Take the user's words after `do` as the desired outcome. Resolve references such
as "this plan" from the conversation and the current project. With no argument,
suggest one useful next action and explain why. If there is no context, offer
examples such as "grill this plan" and "improve these agent instructions".
Wait for a choice without changing anything or resuming a run.

For a stated goal, identify the deliverable, scope and observable check. Look up
facts first. Ask only when a missing decision would change the outcome or authority.
Select by intent from the index. Read the selected sources in full before using
them, including any prerequisites they name. Combine methods only when each adds
something the goal needs. Tell the user briefly what you chose and proceed without
asking them to name a method.

## Apply and check

Work directly within the request. A request to explain, assess or draft stays
within that boundary. A request to improve a file includes the edit and its checks.
Follow the bootstrap triggers throughout. Preserve existing work and apply the
evidence requirements of each relevant principle to the result.

Do not turn a method into a workflow. Only the user's own explicit command can
start a command reserved for direct invocation. For example, drafting a PR body
does not publish it, and slicing a plan does not open issues. If the goal needs a
reserved command, explain the handoff and give its exact invocation for the active
host. Never manufacture a user command or infer permission to launch workers.

Check the actual deliverable against the goal. Report the result, the evidence and
any remaining gap. For an interview, ask the first consequential question and wait
for the answer. For other work, finish the requested outcome without adding a board,
a report file or a delivery phase unless requested.
