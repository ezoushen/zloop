---
supersedes: ADR-0010, ADR-0030, ADR-0032
---
# One confirmation pre-authorizes the run; deploy and publish are asked each time

The owner's one confirmation of a run card is also its pre-authorization: the card's State lists the actions it grants (`grant:`, any of re-confirming the unchanged card, taking the run over, local delivery and merging), the scope they hold in (`grant-scope:`, the origin repository and base for a merge, `local` for local delivery) and when they end (`grant-until:`, an explicit UTC time). `confirm` binds the grant to what the owner confirmed: the goal, the criteria, the granted actions, the confirmation and the three lines. While the binding holds and the grant has not expired, each covered action proceeds with no further ask. The merge stays pinned to the reviewed head at submission, not to a head fixed when the grant was given, so a head that a review fix moved merges once the new head is reviewed. Deploy and publish are never granted ahead: each is asked at the exact head it acts on. We chose this because the owner decided it on 2026-12-27: each irreversible step asked again for a mandate they had already given, and a review fix that moved the head asked for the merge again.

## Considered Options

- Keep one ask per action, as ADR 0010, ADR 0030 and ADR 0032 had it: the owner answered the same mandate up to four times, and a moved head reopened a merge they had granted.
- A grant typed with the start command, before any card exists: the owner would never see the criteria the run is judged by.
- A grant with no expiry, or a default one in code: an authority nobody set would outlive the owner's attention.
- Pre-granting deploy and publish too: they reach production or the public at a head that does not exist when the run is confirmed.

## Consequences

Outside the grant every gate asks as before: an action it does not list, a target outside its scope, a grant past its expiry, a card whose goal, criteria, granted actions or grant lines changed since the confirmation, and any take-over of a run the user paused. The owner renews a grant by confirming the card again with a later expiry. A by-rule, assume or unproven relayed confirmation grants nothing: `confirm` refuses grant lines on it. An expired or out-of-scope grant stops local delivery until the owner confirms again.

What stands from ADR 0010: autopilot merges only through the repository's normal path, after the required checks and the approval path are satisfied, never by an admin override or by approving its own PR, and a missing approval ends the run waiting on the user; the merge is granted by `--auto-merge` or by a grant that lists it.

What stands from ADR 0030: a message the owner sent counts at every gate whoever relays it, once the gate has checked with the authorization service that the owner's account sent that exact text after the action was asked for; one such message passes one gate, and the grant is what one confirmation carries; the check proves the account, not a person's presence; a `relayed(...)` card without it delivers PR-only; a merge is limited to the run's own workstream branch, the granted base and what GitHub's rules pass, and an allowance wake grants none.

What stands from ADR 0032: moving a phase carries no authority and asks no one; the phase command refuses `--authorize` and `--message`; a full card confirmed by rule enters neither dispatch nor pr until the owner's own words confirm it. ADR 0025 stands whole: an assume run delivers only a PR and takes no merge grant.
