---
supersedes: ADR-0029
---
# Reviewers prove criteria, the PR lists gaps

An autopilot run's acceptance criteria are saved when building starts. A reviewer or verifier who did not write the change says, in a row per criterion, whether evidence it opened proves it. Missing proof never holds back the pull request, whose text lists it; `delivered`, and a merge whose user typed it before the pull request opened, need every criterion proven and the pull request's checks passed. We chose this because the proof package of [ADR 0029](0029-bind-decisions-and-delivery-to-evidence.md) had to be assembled by hand before execution and was first checked at the pull request: in its first five days none of 40 ended runs had one that passed, and finished runs stopped to ask the user to waive it.

## Considered Options

- Keep ADR 0029's inventory, freeze, observations and rendered report, and check them earlier: it asks each run for five linked records whose only reader is the check, and a run that misses one can only backdate it.
- Drop the proof and trust the review and E2E statuses: a run could then report done with a criterion nobody looked at, and the agent that ran the work could pass its own E2E.
- Require each criterion's evidence at the reviewed commit: 30 of the 52 check logs that finished runs relied on came from a commit before the delivered one. The reviewer decides whether such evidence still holds and says why. The full gate has the same limit: 3 of the 12 finished runs that recorded one ran it before the delivered commit.

## Consequences

Scripts check only what a script can: that a criterion saved at the start is still judged, that a named evidence file exists, and that E2E was confirmed by a worker who did not write the change. Whether the evidence shows the outcome is the reviewer's judgment, so a careless reviewer can still pass a criterion. Where no reviewer can be launched and no worker reported at the commit, the orchestrator's own check logs count for E2E, so the pull request can open, but no criterion is proven.

A criterion only the pull request's checks can prove waits for them. The script reads their result from GitHub once and saves it, so the stop hook, which rechecks every ended run, stays offline. A run that ends `merged` owes no further proof: its user had the list, or typed the merge beforehand and every criterion was proven. A grant the owner's relayed message gives ([ADR 0030](0030-the-owners-message-counts-whoever-relays-it.md)) follows the request it answers, so one that names the pull request counts as given after it opened.

ADR 0029's research rule stands unchanged. A Research Pack comes before direction or a cut is committed. An open material question blocks the work that depends on it. Entering the `pr` phase needs current readiness. Missing evidence is recovered only under a recorded owner grant used once.
