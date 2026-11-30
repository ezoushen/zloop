# Reserved decisions

The agent decides everything inside the mandate. It reaches the user for two things only:
context it lacks, a fact or priority only the user holds, and authority it lacks, a
reserved decision. Low confidence, wanting approval and a reversible engineering choice
are neither: they go to a check, a reviewer or the ledger.

<!-- rule: ask.reserved-decisions -->
A decision is reserved when the mandate reserves it, or when it is one of two kinds:

- **Assumable:** the mandate is silent on it, and one option keeps what exists and can be
  undone. Goal detail, scope, behavior a user would notice, compatibility, a cost or
  resource boundary.
- **Grant-only:** it changes what was agreed (accepted behavior or a public contract, an
  [ADR](../domain/adr.md), an acceptance criterion or its Verify, a decision the user
  made), or it cannot be undone or reaches outside the workstream (deleting data, a
  production change, spending money, credentials, a login or permission prompt, a merge,
  a missing approval, any action the mandate leaves ungranted). An assumable decision
  with no option that keeps what exists is grant-only.

Research can replace a question; it cannot create authority:

| | The user is answering | The run is hands-off |
|---|---|---|
| Missing context | Look it up; ask only when the answer changes a reserved decision | Look it up, then decide |
| Assumable | Ask, [with context](ask.md) and a recommendation | Take the option that keeps what exists and can be undone, and record it in the ledger as an assumption with its hinge |
| Grant-only | Ask; act only on a grant the user gave | Stop the work that depends on it and wait for the user's grant or ruling; independent work continues |

An assumption is the agent's decision, open to veto, never the user's approval.
