# Doc audit

The last `audit/docs-<date>` tag on `main`'s history marks the last commit at which every comment block, docstring
and Markdown doc was read against [code comments](../standards/code-comments.md) and the
[agent-doc practices](../.agents/skills/writing-agent-docs/practices.md). Between audits the pre-commit hook refuses
history labels in comments ([development](development.md)); a claim that went stale when other code changed is
found only by reading, so the audit is repeated over what changed.

## When

`pre-push` prints that a re-audit is due once 25 files changed since the tag. Audit the whole project instead
(`/zloop:remediate misleading-comments --project`, and the Markdown goal below with `--project`) when no tag exists
or when `standards/code-comments.md` or the practices changed, since they judge every file.

## Run

1. On `main`, note the commit (`git rev-parse HEAD`) and list the scope:
   `python3 .agents/skills/writing-agent-docs/audit_scope.py`. It prints the files changed since the tag and every
   tracked file that names one by its path, by a basename no other file shares or by a Markdown link. Renamed and
   deleted paths are searched too. ADRs and rehearsals are left out: they record what was decided or seen then and
   are never rewritten. Source and Markdown files are printed on separate lines, quoted for a shell. The files
   naming a central script can outnumber the changed files, so expect the scope to be several times the change.
2. `/zloop:remediate misleading-comments <source files>`. Its paths scope reads every comment in those files,
   not only changed lines. Skip this step, and the next, when its list is empty: with no paths, remediate reads
   the current diff instead.
3. `/zloop:remediate "<the Markdown goal below>" <Markdown files>`.
4. Once the repairs are merged and every listed file's items have a verdict, tag the commit noted in step 1, not
   the merged head, since a change that landed meanwhile was not read, and push the tag:
   `git tag -a audit/docs-<date> <noted commit> -m "<what was read and repaired>"`. The repairs' own files come back
   in the next scope. A partial run gets no tag, since the next scope starts from it.

## The Markdown goal

Applies to the Markdown files in an assigned inventory, read whole at the pinned head, against the writing skill and
its practices, `standards/code-comments.md` (no narration or history) and the code the docs describe.

- **Signal.**
  - A stale or wrong fact: a statement about code, scripts, commands, flags, options, defaults, file paths,
    counts, hook behaviour, job inputs or returns that the code or the rule's owner contradicts. Absolute words
    (all, every, only, never) and numbers go stale first.
  - A practice broken: host-specific detail in a shared doc, identity phrasing, a skill description that is not
    a trigger, time-bound wording, a link whose target no longer holds what its sentence promises, prose
    restating a check a script already enforces.
  - A rule restated outside its owner (`<!-- rule: id -->`) with no `<!-- rule-ref: id -->`, or with a
    different value.
  - Narration or history: progress notes, review rounds, ticket or PR identifiers used as history.
- **Proof.** Quote the doc text with file:line and the deciding evidence: the contradicting code lines or command
  output, the owner's text, or the practice it breaks. A finding the evidence cannot decide is UNVERIFIED.
- **Not a finding.** A style preference; text a reader follows correctly; anything `check_docs.py` reports; the size
  of a doc that loads on every run (a cut there needs measured arms); a superseded detail in an ADR or rehearsal.
- **Allowed repair.** The smallest wording change that makes the text true, links the owner, removes narration or
  applies the practice, keeping every rule the text holds; a wording a test pins changes with its pin, and moves
  keep every body line (`check_fold.py`). Not allowed: changing what a rule requires, cutting always-loaded text
  except to correct a false statement, editing ADRs or rehearsals, touching runtime code.
