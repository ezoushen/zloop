# zloop

The language for coordinating work from an agreed goal through implementation,
review and delivery. Each concept has one name across commands, agents and hosts.

Contents:
- [Language](#language)
- [Intent and decisions](#intent-and-decisions)
- [People and execution](#people-and-execution)
- [Verification and delivery](#verification-and-delivery)

## Language

**Workstream**:
A body of work organized around one goal, containing its alignment, tickets, assignments and evidence.
_Avoid_: effort, effort branch, effort worktree, effort slug, effort spend

**Ticket**:
A bounded deliverable within a workstream, with acceptance criteria and dependencies, recorded on its tracker.
_Avoid_: none

**Assignment**:
A bounded responsibility given to one worker under an agent and job, with inputs and a required return.
_Avoid_: none

**Attempt**:
One execution of an assignment by a worker; a replacement execution is another attempt of the same assignment.
_Avoid_: run

**Project**:
The repository and its governing conventions in which a workstream is carried out.
_Avoid_: none

**Milestone**:
A tracker grouping or delivery boundary used to select a set of tickets within a project.
_Avoid_: none

**Issue**:
A tracker's record of a work item; a ticket may be represented by an issue.
_Avoid_: none

**Slug**:
A stable, filesystem-safe name identifying a workstream and its shared records.
_Avoid_: none

**Board**:
The coordination view of tickets, dependencies and progress for a workstream, backed by its tracker.
_Avoid_: none

**Tracker**:
The project's authoritative store of work items, either an external service or local Markdown tickets.
_Avoid_: none

## Intent and decisions

**Goal**:
The outcome the user wants a workstream or command to achieve, or a measurable target maintained for the project.
_Avoid_: none

**Human intent**:
A verified user decision for a specific pending action and scope.
_Avoid_: none

**Relay**:
A bot or intermediary carrying a user's message to a gate, counting as theirs only once verified for the owner's account.
_Avoid_: none

**Principle**:
A user-owned priority for a project or workstream that decides which side wins when options conflict.
_Avoid_: none

**Constraint**:
A boundary set by the mandate.
_Avoid_: none

**Scope**:
The agreed boundary of implementation, review or repair.
_Avoid_: none

**Mandate**:
The user's goal, principles, constraints and reserved decisions that bound the agent's authority.
_Avoid_: none

**Interview**:
The conversation that settles the mandate and material choices.
_Avoid_: none

**Alignment**:
The agreed WHAT, WHY and HOW of a workstream, grounded in its mandate and ledger.
_Avoid_: none

**Research Pack**:
A cited record of primary-source facts, consumer coverage, gaps and readiness required before direction or refinement.
_Avoid_: none

**Decision**:
A choice made within the mandate or reserved for the user, with its reason and supporting evidence.
_Avoid_: none

**Hinge**:
The fact or priority a decision turns on, including what would change that choice.
_Avoid_: none

**Ledger**:
A workstream's record of the mandate, consequential decisions, their hinges and standing directives.
_Avoid_: none

**Veto**:
The user's rejection or revision of an agent decision recorded in the ledger.
_Avoid_: none

**Standing directive**:
A user instruction in the ledger governing later work and decisions.
_Avoid_: none

**Reserved decision**:
A decision that is the user's to make: one the mandate reserves, an assumable one the mandate is silent on, or a grant-only one that changes what was agreed, cannot be undone or reaches outside the workstream.
_Avoid_: none

**Grant**:
Explicit user authority for a bounded reserved action (re-confirmation, take-over, local delivery, merge or one-shot recovery) within its scope and any expiry.
_Avoid_: none

**Assumption**:
An agent's decision on an assumable reserved decision, recorded in the ledger with its hinge and open to veto.
_Avoid_: none

**Escalation**:
Handing a choice up between agents: a worker's hold to the orchestrator, or a saved choice to a stronger model, more thinking or a narrower assignment. A question for the user is a reserved decision, not an escalation.
_Avoid_: none

**Autopilot**:
The hands-off workstream command, without further questions: an interview (skipped for a small change, or by `--assume`), a confirmed run card, refine, dispatch with autofix, review, PR.
_Avoid_: none

**Run card**:
An autopilot run's agreement, user-confirmed or by rule (direct or assume path): scope, stop, reserved actions and any pre-authorized grants.
_Avoid_: none

**Control record**:
The machine-owned authoritative state of a managed autopilot run, from which its run card view is projected.
_Avoid_: none

**Run**:
An autopilot execution governed by a confirmed run card, spanning its phases until a stop condition is reached.
_Avoid_: none

**Stop condition**:
The agreed outcome or boundary at which an autopilot run ends or returns control under its run card.
_Avoid_: none

**Take-over**:
Transferring or resuming ownership of an active, paused or ended autopilot run or workstream from this session.
_Avoid_: none

**Phase**:
A stage of a workstream's workflow, such as alignment, refinement, implementation, review or delivery.
_Avoid_: none

**Checkpoint**:
A decision boundary where current evidence is assessed before a phase, worker or recovery action proceeds.
_Avoid_: none

**Decision family**:
A named class of judgment with a shared input and result contract, used by checkpoints.
_Avoid_: none

**Journal**:
The retained record of decision requests, results and outcomes used for inspection and calibration.
_Avoid_: none

**Case**:
A bounded example with an expected decision, used to evaluate or replay a decision family.
_Avoid_: none

**Calibration**:
Evaluation of a decision policy against cases and observed outcomes before relying on its judgments.
_Avoid_: none

**ADR**:
An architecture decision record preserving an accepted structural decision and its reason for later work.
_Avoid_: none

## People and execution

**Agent**:
A role definition supplying permissions and principles shared by its jobs; builder, researcher, reviewer and verifier are agents.
_Avoid_: none

**Builder**:
The agent that implements, tests and documents within an assigned job.
_Avoid_: none

**Researcher**:
The read-only agent that gathers primary-source evidence for a bounded question without changing the subject.
_Avoid_: none

**Reviewer**:
The agent that assesses a change against its requirements, standards and evidence.
_Avoid_: none

**Verifier**:
The agent that independently exercises assigned checks and reports observed results.
_Avoid_: none

**Job**:
A contract under an agent defining the inputs, finish line and return for one kind of assignment.
_Avoid_: none

**Worker**:
An executing agent instance for one bounded assignment and its attempts, checks and report.
_Avoid_: none

**Expert**:
An agent with the skills one kind of work needs.
_Avoid_: specialist, persona

**Crew**:
The experts one workstream needs, named in its alignment.
_Avoid_: none

**Crew profile**:
The project's `.scratch/crew.md`: each area's expert and skills, updated at delivery.
_Avoid_: none

**Orchestrator**:
The coordinating session that schedules workers, worktrees, integration and board updates.
_Avoid_: coordinator

**Host**:
The app running the current session and supplying its interaction and tool interface.
_Avoid_: harness

**Runtime**:
The environment in which a worker actually executes, which may differ from the orchestrator's host.
_Avoid_: none

**Session**:
A continuing conversation in a host or worker runtime, carrying its identity and context across turns.
_Avoid_: none

**Skill**:
A loadable procedure with a defined trigger; a user-invocable skill is exposed as a command.
_Avoid_: none

**Command**:
A user-facing invocation of a skill, with arguments selecting its goal, target or operating policy.
_Avoid_: none

**Hook**:
A host event handler that supplies context or enforces a workflow rule at a session or tool boundary.
_Avoid_: none

**Yield gate**:
The stop-boundary check keeping an orchestrator session alive while a worker could finish unseen or a card requirement stays open.
_Avoid_: none

**Worktree**:
An isolated checkout for a worker or workstream, so its changes are checked and integrated separately.
_Avoid_: none

**Branch**:
The named line of changes for a workstream or ticket that review and integration target.
_Avoid_: none

**Panel**:
The host's progress view of the active workstream, including its tickets or worker assignments.
_Avoid_: none

## Verification and delivery

**Report**:
An assignment's durable return recording its result, decisions, checked inputs and supporting evidence.
_Avoid_: none

**Evidence**:
Retained observations and artifacts tied to the inputs checked, supporting a report's claims.
_Avoid_: none

**Acceptance criterion**:
A verifiable outcome a workstream or ticket must satisfy, judged by an independent reviewer from observed evidence.
_Avoid_: none

**Check tier**:
The focused, affected or full-gate scope of a check, with an assigned owner and acceptance condition.
_Avoid_: none

**Full gate**:
The project's complete required verification on the final integrated candidate, owned by its integrator or verifier.
_Avoid_: none

**E2E**:
End-to-end verification of observable behavior through applicable real entry points beyond the full gate; at `xhigh` and above it also covers criteria that CI covers.
_Avoid_: none

**Review**:
Assessment of direction, scope and implementation against the mandate, accepted requirements and evidence.
_Avoid_: none

**Effort level**:
The thoroughness a step runs at, from `low` to `max`: a review's reviewers, findings and verification, and a dispatch's checks beyond the project's required checks.
Not Effort, the model's reasoning effort, a routing term.
_Avoid_: none

**Review layer**:
One of the ordered levels a review assesses: direction (why, what, how), scope, then implementation; an unresolved decision pauses only the review that depends on it.
_Avoid_: none

**Review angle**:
One of the six fixed perspectives at `xhigh` and `max`: Standards, Spec, Security, Testability, Integrity and Maintainability.
_Avoid_: none

**Autofix**:
The review setting that permits scoped local repairs of confirmed findings and applicable E2E, never publication.
_Avoid_: none

**Review target**:
The branch or PR whose change range and supporting evidence a review assesses.
_Avoid_: none

**Comment policy**:
The review setting that keeps comments as local drafts, requires confirmation or authorizes posting them.
_Avoid_: none

**Base**:
The reference defining the beginning of a change range for review or remediation.
_Avoid_: none

**Head**:
The candidate revision defining the end of a change range, or the working tree when explicitly selected.
_Avoid_: none

**Finding**:
A supported defect or standards violation reported against a specific part of the reviewed change.
_Avoid_: none

**Repair**:
A bounded correction of confirmed findings, checked against their original failure scenarios and required gates.
_Avoid_: none

**Kind**:
A named category of defect with a standard for recognizing, proving and repairing it in review or remediation.
_Avoid_: none

**Standard**:
A maintained engineering rule defining acceptable work for the agents and jobs to which it applies.
_Avoid_: none

**Focus**:
The part or question of a task that a command's answer should prioritize within its accepted scope.
_Avoid_: none

**Depth**:
The requested amount of explanation and supporting detail in an explanation command's answer.
_Avoid_: none

**PR**:
A pull request presenting a workstream's changes for review and integration after required evidence is current.
_Avoid_: none

**Approval path**:
A repository's branch rules, required checks and review requirements governing how a PR may merge.
_Avoid_: none

**Local delivery**:
Completing a workstream on its local branch without a PR when no PR host exists or a confirmed run card selects it.
_Avoid_: none
