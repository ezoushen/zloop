# Code comments

Follow the project's comment and documentation conventions first: the documented
ones, or where none are documented, those evident in the surrounding code.
Within that convention, keep function/interface docs. Add any other comment only
for a constraint that cannot be encoded as a type, assertion, test or lint rule,
after trying to encode it. Non-obvious reasoning, an opaque algorithm or a
workaround alone does not justify a comment. Never narrate code or record history.
Apply this rule to changed code; do not purge unrelated existing comments.

Function/interface docs state what a caller needs (responsibility, result, inputs,
units, boundaries, failures, ownership or lifecycle), each claim supported by the
accepted contract and code. When code and docs disagree, report the mismatch
rather than invent a guarantee or weaken the docs to excuse a bug; a comments-only
assignment changes no runtime behavior. History, progress notes, review rounds and
ADR/ticket/PR identifiers belong in commit messages; an ADR identifier that names
the contract the code or test checks is a citation and stays. Preserve machine-consumed
syntax such as directives, pragmas, generated markers and license notices.
Check changed comments and docs: re-read them against the contract,
implementation and callers, and run the project's existing doc checks; prose
needs no runtime test.

The zloop reviewer owns the documentation gate; writing docs does not certify it.
Leave unrelated problems as scoped follow-ups.
