---
supersedes: ADR-0010, ADR-0030, ADR-0032
---
# One confirmation pre-authorizes the run; deploy and publish are asked each time

The owner's one confirmation of a run card also grants what its State lists in `grant:` (re-confirming the unchanged card, taking the run over, local delivery, one merge), within `grant-scope:` (the origin repository and base for the merge, `local` for local delivery) until `grant-until:` (an explicit UTC time), bound by `confirm` to the goal, criteria, granted actions, confirmation and those lines. Inside the grant each covered action proceeds with no further ask from a session or T3 conversation the card binds, and the merge is pinned to the reviewed head at submission rather than to a head fixed at grant time, so a head a review fix moved merges once reviewed; deploy and publish are never granted ahead, each is asked at the exact head it acts on. We chose this because the owner decided it on 2026-12-27: each irreversible step asked again for a mandate they had already given, and a moved head asked for the merge again.

## Considered Options

- Keep one ask per action, as ADR 0010, ADR 0030 and ADR 0032 had it: the owner answered the same mandate up to four times, and a moved head reopened a merge they had granted.
- A grant typed with the start command, before any card exists: the owner would never see the criteria the run is judged by.
- A grant with no expiry, or a default one in code: an authority nobody set would outlive the owner's attention.
- A merge grant good for any number of merges until it expires: a take-over clears the submission record, so one confirmation could merge again after a later change.
- Pre-granting deploy and publish too: they reach production or the public at a head that does not exist when the run is confirmed.

## Consequences

Outside the grant every gate asks as it would without one: an action the grant does not list, a target outside its scope, a grant past its expiry, a card whose goal, criteria, granted actions or grant lines changed since the confirmation, a session the card does not bind, a second merge, and any take-over of a run the user paused. A grant that does not list local delivery leaves it to the owner's confirmation as before; one that lists it holds it to the grant's time, and a delivery finished inside it stays delivered. The owner renews a grant by confirming the card again with a later expiry. A by-rule, assume or unproven relayed confirmation grants nothing: `confirm` refuses grant lines on it. The binding is a digest in a file the agent can write, as the confirmation lines already were; it is not a cryptographic authority.

What stands from ADR 0010: autopilot merges only through the repository's normal path, after the required checks and the approval path are satisfied, never by an admin override or by approving its own PR, and a missing approval ends the run waiting on the user; the merge is granted by `--auto-merge`, the owner's proven message, or a grant that lists it.

What stands from ADR 0030: what the owner types counts, read back from T3 where the session holds its credential and from the session's own conversation record elsewhere, newer than the card's last change; a message the owner sent counts at every gate whoever relays it, once the gate has checked with the authorization service that the owner's account sent that exact text. The gate records the waiting action, card revision and target before it asks; the message must be newer than that, the card unchanged, it names its run when another may have been waiting, and it has not authorized anything before; the words are judged by the agent and kept in the record. The check proves the account, not a person's presence. A `relayed(...)` card without it delivers PR-only, and a card a relay confirmed takes no merge grant from a conversation record alone. A typed command takes a managed run over only from a session its card binds, and a record proves a local delivery's confirmation only in a session hosted by the T3 conversation the card names. A merge stays limited to the run's own workstream branch, the granted base and what GitHub's rules pass, and an allowance wake grants none. T3 marks the messages it delivers for an agent, except the one an agent launched a thread with, which does not count as typed.

What stands from ADR 0032: moving a phase carries no authority and asks no one; the phase command refuses `--authorize` and `--message`; a full card confirmed by rule enters neither dispatch nor pr until the owner's own words confirm it. ADR 0025 stands whole: an assume run delivers only a PR and takes no merge grant.
