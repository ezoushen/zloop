---
status: superseded by ADR-0033
supersedes: ADR-0026, ADR-0028
---
# The owner's message counts, whoever relays it

A message the owner sent authorizes any gate, local delivery and the merge grant included, whichever bot or tool carried it to the run, once the gate itself has checked with the authorization service that the owner's account sent that exact text. What the owner types still counts as before: the text the gate asks for, `autopilot --take-over` or `--auto-merge`, read back from T3 where the session holds its credential and from the session's own conversation record elsewhere. We chose this because the owner works in chat and had to repeat in T3 what they had already said there: the channel proved nothing about who decided, and the message can.

## Considered Options

- Trust the relaying bot's word: any agent could then grant itself a merge.
- Accept only the approval card's fixed reply: strict, but the owner's own words would still not count.
- Require the message to reply to the request or quote its code: a plain "I authorize you to merge" would be refused.
- Let one message cover a whole run: confirming a run would then also authorize its merge.

## Consequences

The gate records the waiting action, card revision and target before it asks. A message counts only when it is newer than that, the card has not changed, it names its run if another run of the checkout was or may have been waiting when it was sent, and it has not authorized anything before in the checkout or, by the account's state folder, on the machine. The words themselves are not checked by a script: the agent judges that they mean yes, and the record keeps them.

The check proves the account, not that a person was at the keyboard. A `relayed(...)` card without it is only the relay's claim: it delivers PR-only. A card whose confirmation a relay brought, proven or not, takes no merge grant from a conversation record alone, since the relay writes there too: that grant needs T3's own answer or a proven message. By-rule and assume runs still take no grant from their own confirmation.

A merge stays limited to the run's own workstream branch, its reviewed head, the granted base and what GitHub's rules pass, and an allowance wake grants none. A typed command takes a managed run over only from a session its card binds. A typed proof must be newer than the card's last change. A record proves a local delivery's confirmation only in a session hosted by the T3 conversation the card names.

T3 marks the messages it delivers for an agent, except the one an agent launched a thread with, so that one does not count as typed. Codex, Pi and OpenCode records carry no such mark of their own, and an injected row quoted whole still counts there.
