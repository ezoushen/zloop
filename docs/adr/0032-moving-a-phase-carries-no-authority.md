---
status: superseded by ADR-0033
---
# Moving a phase carries no authority

A run moves from align to refine, dispatch and pr without asking anyone: no approval card, relayed message, typed command or other proof from the owner. Only irreversible actions, and the decisions that open the way to them, carry authority: confirming a card, taking a run over, local delivery, merging, deploying and publishing. We chose this because a phase is progress inside a mandate the owner already gave, and asking again stops the run for a decision that decides nothing.

## Considered Options

- Keep the request optional, behind a flag: the flag was already optional, and the control guide told runs to add it.
- Ignore the flag on a phase: a run would believe the owner had approved something.

## Consequences

The phase command refuses `--authorize` and `--message`. It still checks what is not a matter of authority: tickets, research, criteria, the publish probe and a run that is paused or ended. A full card confirmed by rule still enters neither dispatch nor pr until the owner's own words confirm it, because that gate is the confirmation, not the phase.

[ADR 0030](0030-the-owners-message-counts-whoever-relays-it.md) stands whole: it says whose word passes a gate, and never named a phase as one.
