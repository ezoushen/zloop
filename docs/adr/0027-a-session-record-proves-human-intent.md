---
status: superseded by ADR-0028
---
# A session's own record proves human intent where T3 cannot say

A session that holds T3's credential still proves a full-card confirmation or a legacy take-over by the text the user sends in T3, read back with that credential; any other session proves it from its own conversation record: the user's message equal to the confirming words, or their typed `autopilot --take-over`, newer than the run card's last change. We chose this because T3 hands its credential to Pi sessions alone, so in any other session no message could ever confirm a full card and the run fell back to an ordinary session: a proof nobody can give protects nothing the user wants protected. It applies ADR 0026's proof to the two actions that ADR left with the pasted code.

## Considered Options

- Keep the read-back from T3 as the only proof: the full path of autopilot then works only in a Pi session that T3 hosts.
- Accept the answer to a question tool as the confirmation: each host records such an answer in its own shape, apart from the user's messages, so the reader would grow a case per host.
- Require the confirmation to be the user's latest message: a row the host adds after it would then refuse an honest user, and telling such rows apart differs per host.
- Trust the words written on the card: the card is a file the agent writes.

## Consequences

Where T3 cannot say who sent a message, one that reaches the session as the user's prompt and is exactly the words confirms the card, as ADR 0026 accepts for the merge grant. A row that Claude's record flags as written by its host never counts, nor does a message T3 marks as delivered for an agent or a tool; Codex, Pi and OpenCode records carry no such flag, and an injected row quoted whole still counts there.

The proof is ordered by the card file's last change, with no code for the user to carry: any later edit of the card needs a new message from them.

A card that names sessions or a T3 conversation is decided only from one of them. A card confirmed from a record takes the local delivery route only in a session hosted by the T3 conversation the card names, because the local receipt names that conversation; elsewhere a `delivery: local` card is refused at confirmation.
