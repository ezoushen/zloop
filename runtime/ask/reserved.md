# Reserved decisions

The agent decides everything inside the mandate. It reaches the user for two things only:
context it lacks, a fact, observation or priority only the user holds, and authority it lacks, a
reserved decision. Low confidence, wanting approval and a reversible engineering choice
are neither: they go to a check, a reviewer or the ledger.

<!-- rule: ask.reserved-decisions -->
A decision is reserved when the mandate reserves it, or when it is one of two kinds:

- **Assumable:** the mandate is silent on it, and one option keeps what exists and can be
  undone. Goal detail, scope, behavior a user would notice, compatibility, a cost or
  resource boundary.
- **Grant-only:** it changes, or may change, what was agreed (accepted behavior or a
  public contract, an [ADR](../domain/adr.md)), weakens an acceptance criterion or its
  Verify, narrows a decision the user made, or cannot be undone or reaches outside the
  workstream (deleting data, a production change, spending money, credentials, a login or
  permission prompt, a merge, a missing approval, any action the mandate or run card
  leaves ungranted). An assumable decision with no option that keeps what exists is
  grant-only.

The owner's one confirmation of a run card can grant ahead what its `grant:` lists, among confirming the
unchanged card again, taking the run over, local delivery and one merge, within the grant's scope until its expiry.
Outside the grant each other action is asked as it would be without one; a local delivery the grant lists is refused instead. Deploy and publish are never granted ahead: each is asked at the exact head.

Research can replace a question; it cannot create authority:

| | In an interview or an ordinary command | In a hands-off run |
|---|---|---|
| Missing context | Look it up; ask only when the answer changes a reserved decision | Look it up; decide what cannot be found as an assumable decision |
| Assumable | Ask when plausible answers differ, [with context](ask.md) and a recommendation | Take the option that keeps what exists and can be undone, and record it in the ledger as an assumption with its hinge |
| Grant-only | Ask; act only on a grant the user gave | Stop the work that depends on it, finish independent work, then wait for the user's grant or ruling |

An assumption is the agent's decision, open to veto, never the user's approval.

A material assumption changes scope, approach, acceptance or reversibility. A reversible policy default may settle a preference under assume. It cannot establish a fact. Keep the affected choice provisional until observed.
