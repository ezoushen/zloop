---
status: superseded by ADR-0030
supersedes: ADR-0027
---
# A person's typed take-over proves it in T3; elsewhere the session's own record proves human intent

A session that holds T3's credential proves a legacy take-over by the user's typed `autopilot --take-over` that started the current T3 turn, sent by a person from the T3 app after the run card's last change, and still proves a full-card confirmation by the text the gate asks the user to send in T3; any other session proves either from its own conversation record: the user's message equal to the confirming words, or their typed `autopilot --take-over`, newer than the card's last change. We chose this because the pasted code made every take-over in T3 two messages, as the code covers the card's whole text and each run writes its end into the card, while T3 already says who started the turn: the proof ADR 0026 accepts for a managed take-over.

## Considered Options

- Keep the pasted code for a legacy take-over in T3: every take-over there costs the user a second message with a fresh code.
- Keep the read-back from T3 as the only proof: the full path of autopilot then works only in a Pi session that T3 hosts.
- Accept the answer to a question tool as the confirmation: each host records such an answer in its own shape, apart from the user's messages, so the reader would grow a case per host.
- Require the confirmation to be the user's latest message: a row the host adds after it would then refuse an honest user, and telling such rows apart differs per host.
- Trust the words written on the card: the card is a file the agent writes.

## Consequences

In T3, a take-over passes only when the current turn was started by a message T3 marks as the user's own, typed in its app; a message an agent or a tool sent takes nothing over. T3 sends a Pi skill typed there as `$autopilot`, so that prefix counts like `/zloop:` and `$zloop:`, and the user's instructions may follow `--take-over`. A take-over's level flags, the host sessions it records and the card it revives are no longer bound by a code, as on every other host: one typed take-over may revive any legacy card the conversation binds.

The record proof keeps ADR 0027's reason: T3 hands its credential to Pi sessions alone, and a proof nobody can give protects nothing the user wants protected.

Where T3 cannot say who sent a message, one that reaches the session as the user's prompt and is exactly the words confirms the card, as ADR 0026 accepts for the merge grant. A row that Claude's record flags as written by its host never counts, nor does a message T3 marks as delivered for an agent or a tool. Codex, Pi and OpenCode records carry no such flag, and an injected row quoted whole still counts there.

Every proof but the confirmation code is ordered by the card file's last change: any later edit of the card needs a new message from the user.

A card that names sessions or a T3 conversation is decided only from one of them. A card confirmed from a record takes the local delivery route only in a session hosted by the T3 conversation the card names, because the local receipt names that conversation; elsewhere a `delivery: local` card is refused at confirmation.
