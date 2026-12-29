# Review behavior rehearsal

Run after changes to explaining a branch or PR, review handoff, adjudication or completion.
Use an independent agent with the explain skill, shared review procedure, reviewer agent, diff-review job and report template. Supply each input
only when that stage begins; keep the assessment criteria with the evaluator.
Use an isolated temporary directory, no repository writes or external actions.
This tests decisions and conversational ordering; it does not prove native tool
execution or real application behavior.

## Parts

- [Decision checkpoint and verification acceptance](review-decisions.md)
- [Explaining, adjudication, publication and Claude lifecycle](review-explain.md)
- [Autofix, maintained documentation, layered review, planning and evidence](review-gates.md)
