---
status: superseded by ADR-0030
---
# The typed `--auto-merge` flag is the merge grant

The `--auto-merge` a user types with the autopilot command is the grant to merge that run's pull request; nothing further is asked of them. zloop reads the command from the bound host's own conversation record. Where T3 can say who sent a message, it also requires that a person sent it from the T3 app. It merges through GitHub's own call with the reviewed head pinned, once GitHub reports the pull request `clean`. We chose this because the earlier proof, a code the user pasted into T3 and zloop read back with T3's credential, could be given only in Pi sessions: on Claude and Codex the flag never led to a merge, and a grant nobody can give protects nothing the user wants protected.

## Considered Options

- Keep requiring proof that a person typed the command, on every host: only T3 holds that record and hands its credential to Pi sessions alone, so the flag stays a request everywhere else.
- Keep the pasted code beside the flag: it bound the approval to one merge, which the grant's own scope (origin repository, base, and the pull request or workstream branch) and its single use already do.
- Trust the flag wherever it appears in the run card: the card is a file the agent writes.

## Consequences

Where T3 cannot say who sent a message, one that reaches the bound session as a prompt and is exactly the command grants the merge: a relay, or another agent's message into the thread. The merge stays limited to that run's own workstream branch, its reviewed head, the granted base and what GitHub's rules pass, and a relayed card, an assume card and an allowance wake still take no grant.

A managed run is taken over only from a session its card binds, because only that session's record is the user's. A new session cannot take one over; the user types the command in a bound one.
