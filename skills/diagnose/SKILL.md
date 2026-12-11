---
name: diagnose
description: "Find the cause of a bug, failing check or regression: build a failing command, shrink the case and test ranked hypotheses. Use when the user reports something broken, throwing or failing, or a performance regression; unmeasured bottleneck questions start with observation."
argument-hint: "[<symptom, failing command or issue>]"
---

# Diagnose a defect

First read: the runtime bootstrap (`../../bootstrap.md`), the host session part.

Read when a defect needs its cause established: the user's request, review's
reproduce job and dispatch's blocked-ticket step use it. The procedure establishes the
cause and a reproducer; whoever owns the repair applies the fix.

Contents:
- [Rules](#rules)
- [Take in a report](#take-in-a-report)
- [Build the loop](#build-the-loop)
- [Reproduce and shrink](#reproduce-and-shrink)
- [Rank hypotheses](#rank-hypotheses)
- [Return](#return)
- [Invoked directly](#invoked-directly)

## Rules

- Diagnose only, never repair: edit no product code, test or configuration to make
  the defect go away. A workaround that removes the symptom does not establish the cause.
- One reproducer per finding. A batch of findings gets one reproducer each, so each
  verdict stands or falls alone.
- Redact every secret before showing a command, its output or a captured artifact:
  write `<REDACTED>` in its place, keep credentials in the environment rather than in
  the command, and quote only the lines that carry the signal. When the redacted
  output cannot show the defect, say so and [ask with context](../../runtime/ask/ask.md).
- Ask the user before touching their devices, accounts or running services, naming
  what the step changes and how it is undone. Reading them is not consent to change them.

## Take in a report

When the symptom arrives as a written report that makes more than one claim, list the
claims before building the loop. Work from the report alone: reading code at this point
is still forming a theory. Give each claim an ID and sort it by what settles it:

- **Symptom:** what was observed. The failing command settles it.
- **Condition:** an input, version, environment or step the report says the failure
  needs, or a build it says worked. Shrinking settles it: remove or swap it and rerun.
- **Cause:** the reporter's explanation. It enters the ranking as one hypothesis, with
  no head start.
- **Fact:** the expected behavior, the impact or anything else said about the system.
  The source that owns it settles it, cited by path and line, command and output, or
  link and version.

Locate the governing contract by file name or documentation search. Defer reading the
suspect implementation and commit history until a reported symptom survives the contract check.
Settle the expected behavior first, from the requirement, specification or document
that owns it rather than the code under suspicion. Confirm an observation only with output
from the exact reported call or an existing execution trace. Without either, mark the
observation UNVERIFIED even when the contract predicts it.

For each reported symptom the contract explains, record the citation and skip the defect
loop. If it explains them all, stop and return the claim verdicts. Leave untested explanations
UNVERIFIED. Do not inspect the implementation or history, vary the inputs, or search for another defect.
Otherwise, build the loop only for the remaining reported symptoms.

A caller that assigns findings has already listed the claims; keep its IDs and skip
this step.

## Build the loop

For a performance regression, identify the baseline, workload, environment and
discriminating failure signal from the reported symptom or accepted requirements.
For a cost or latency bottleneck question without an established violation, first
produce an observational measurement report: inputs, timing or cost definitions,
sources, observed values and gaps. Return that report if no violation is established;
do not invent a failing threshold. Unsupported causal explanations stay hypotheses.
Once the reported violation has a repeatable signal, continue with the defect loop.

First build one fast, repeatable command that fails on this bug, before any theory.
Reading code to form a theory before that command exists is the failure this
procedure prevents. The command:

- drives the code path the symptom comes from and checks the symptom as reported,
  not merely that something ran;
- gives the same verdict every run; for an intermittent defect, raise and record
  the failure rate until it can be debugged;
- finishes in seconds where the project allows, and runs unattended.

Use the project's own test runner, entry point or a small script with a fixed input.
Run it under check [planning](../../runtime/checks/plan.md) and [execution](../../runtime/checks/run.md),
with stable input identity. When no such command can be built, stop and report what
was tried; hypotheses without one are not evidence.

## Reproduce and shrink

Run the command and confirm it fails with the reported symptom, not a nearby failure.
Then shrink it to the smallest case that still fails: remove inputs, callers,
configuration and steps one at a time, rerunning after each cut, until every
remaining part is needed for the failure.

## Rank hypotheses

Then rank 3–5 falsifiable hypotheses before testing any. Each states its prediction:
"if X is the cause, changing Y makes the failure disappear". Test them in rank order,
one variable per probe, and tag any temporary instrumentation so it can be found and
removed. Remove it before returning.

## Return

For a confirmed defect, report the cause with the evidence that separates it from the other
hypotheses, the redacted command and its output, and the shrunk case. The failing case
is kept as the regression test: hand it to the repair owner, who turns it into a
failing test at the seam where the defect occurs before fixing. When no seam can hold
it, report that as a finding.

When a report was taken in, add every claim's ID and verdict with its deciding evidence:
CONFIRMED, FALSE-POSITIVE with the disproof, or UNVERIFIED with what was tried and what
is missing. Judge what happened separately from what should have happened. A reproduced
observation is CONFIRMED even when the behavior is intended. A symptom that could not
be reproduced is UNVERIFIED, never disproved.

## Invoked directly

When the user asks for a diagnosis, take in their report and return from intake when the
contract explains every reported symptom. Otherwise follow the defect loop. When they also asked for
the fix, this session owns the repair, and it starts only after the confirmed cause is
reported: the shrunk case becomes the failing test at the seam where the defect occurs,
and the fix follows [test-first development](../../standards/tdd.md) with the user in
place of the ticket, as `/zloop:tdd` works it: confirm the seam with the user before
the test, and offer a refactor wider than the fix rather than making it. A fix the user
did not ask for is offered, not applied.
