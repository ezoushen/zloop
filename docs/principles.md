# Principles

Which side wins when two good things conflict in zloop. The owner accepts and changes these. How to build is in the
[engineering standard](../standards/engineering.md), and settled decisions are in the [decision index](adr/README.md).

1. **Workflow scope over convenience.** A fault in a project that uses zloop is fixed in that project, even when a fix
   in zloop would be quicker.
2. **A small whole over full coverage.** A real but rare problem is declined if fixing it needs new machinery.
3. **Evidence from past runs over a plausible improvement.** A new check or instruction ships only if it beats today's
   behaviour on real past work.
4. **Finished work over complete proof.** An unproven acceptance criterion is listed in the pull request and never holds back
   opening it; a missing review or verification gate is not such a gap. `delivered`,
   and a merge granted before the PR opened, still need every criterion proven
   ([ADR 0031](adr/0031-reviewers-prove-criteria-the-pr-lists-gaps.md)).
5. **Refusal over a weakened run.** If permission or isolation can't be shown, stop. This beats principle 4.
6. **The same behaviour on every host over the best on one.**
7. **Targeted re-checks over repeating everything.** After a late fix, rerun only the verification checks it could
   affect, and review only the changes once [the full reads](../skills/review/levels.md#full-reads-and-delta-passes)
   are done.
