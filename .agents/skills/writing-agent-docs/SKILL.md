---
name: writing-agent-docs
description: Checks and guides changes to the agent-facing Markdown and the module architecture in this repository (skills, agents, jobs, runtime docs, hosts, scripts and hooks). Use when adding, splitting, moving or editing these docs, their links or the scripts' imports, and before committing such changes.
---

# Writing agent docs

Agents load these files at run time, so their size, links and wording are behavior.
Run the checker on every change, then apply the [practices](practices.md) to what it reports.

Contents:
- [Run the checker](#run-the-checker)
- [Fix what it reports](#fix-what-it-reports)
- [Extend the architecture](#extend-the-architecture)

## Run the checker

```sh
python3 .agents/skills/writing-agent-docs/check_docs.py --changed main   # while changing docs
python3 .agents/skills/writing-agent-docs/check_docs.py                  # whole repository
```

Errors exit 1, invalid input (config, base or repository) exits 2; warnings are
smells to judge. `--changed <base>` limits per-file rules to files changed since that
base, plus untracked files, and flags references such as `the example above` on
added lines; renamed files keep their old lines. Links, anchors, orphans and code paths are always checked repo-wide,
because moving a file breaks the files that link it. `--json` prints findings for
scripts. Three hooks run it, so the architecture rules hold all the time: in Claude
Code, [edit_check.py](edit_check.py) runs after every Edit or Write
(`.claude/settings.json`) and reports the architecture errors the tree now has; the
pre-commit hook runs it with `--changed HEAD`; the pre-push hook runs the
whole-repository check on each pushed commit, as does `tests/test_cross_host.py`.
Other hosts rely on the Git hooks: enable them once per clone with
`git config core.hooksPath .githooks`.

Comments outside Markdown and JSON are held by [check_comments.py](check_comments.py): the pre-commit hook and the
suite refuse provenance labels (review rounds, runs, dates) in them. [audit_scope.py](audit_scope.py) lists what the
periodic doc re-audit (`docs/doc-audit.md`) reads.

[config.json](config.json) says which files are agent docs, which files' links
count, where code names doc paths, the byte budget, the recorded debt and the `glossary` files, one
vocabulary split by context, whose `_Avoid_` phrases agent docs must not use.

A rule an agent doc owns carries `<!-- rule: <id> -->`, or `<!-- rule: <id> = <value> -->`, on the line
before its paragraph or list item; the ID is `module.kebab-name`, unique repo-wide. Another agent doc that
restates the rule puts `<!-- rule-ref: <id> -->`, with the same optional value, before a paragraph that links
the owner's file. These rule checks run repo-wide, like links. A restatement in other words, unmarked, is out of
their reach: the check finds only copied sentences.
A contract test for a rule a script also enforces asserts the rule's owner (`rule_owners` in
`tests/support.py`) and the script's behaviour, never the doc's wording, so rewording passes and moving the
marker or breaking the script fails.

[architecture.json](architecture.json) holds the module architecture: ordered levels
(top may depend on lower ones and on itself, never on a sibling or a higher level),
which files each module owns, the first-read budget and the debt for that contract.
Debt entries only shrink: one entry covers every link between its two files, a violation
between any other pair is an error, and a fixed one is `stale-debt`.
A doc, or a script or hook under `owned_code`, that no module owns is `unmapped`, so a new
folder needs a module before its files pass.

The same levels apply to the imports of `scripts/` and `hooks/`, including imports
inside functions (`import-direction`, also in `tests/test_import_direction.py`). A doc
path named in text counts like a link, and one named in code counts from the code's
module, except for a module injected by path (`unlinked`). To prove a restructuring lost nothing
run `check_fold.py --base <commit>`: it reports every body line (link targets ignored)
and every skill, agent, job, kind, decision family, hook event and script command that
differs from the base; list deliberate edits in a JSON file passed with `--allow`.

## Fix what it reports

Each finding prints its code and its fix; apply the fix. Judge warnings against the
[practices](practices.md). Recorded debt only shrinks: never raise it to make room. To
name an `_Avoid_` phrase rather than use it, quote it in backticks or a fenced block; a
link target is not a use, a link title is.

## Extend the architecture

Layers, top first: this repository's project skills (`.agents/skills/`), hooks and
`bootstrap.md` (injected by path, so skills name it rather than link it); skills
(`skills/<skill>/`, in their own order);
`agents/`; `standards/`; `hosts/`; `runtime/` modules. Skills are what the user types or the
agent loads; the layers under them are internal, and nothing below the skills links one. A doc
or script depends on its own module or a lower level, never on a sibling or a higher level: a
skill may read a lower skill's procedure, and a project skill links no other skill. No two modules depend on each other,
directly or through others (`cycle`). **Strict:** these direction rules, the first-read budget, the host
shape, shared sections and unmapped docs are errors with no recorded debt. **Room:** a new module
joins `architecture.json` in a level of its own or beside siblings that need not link
each other, so the order grows without loosening a rule. Run the checker and the affected
tests after each addition ([check tiers](../../../runtime/checks/accept.md)).

- **Add a host:** create `hosts/<host>/` holding exactly `session.md` (read at session
  start) and `workers.md` (read when launching); add the name to `HOSTS` in
  `scripts/agent_models.py`, register its session hint in the bootstrap or hook, and
  never link the host files from shared docs (the `hosts` module is `unlinked`).
- **Add an executor:** write `hosts/executors/<type>.md` and list it in that folder's
  README; shared docs name an executor only through the configuration.
- **Add an agent:** write `agents/<name>.md` with permissions, principles ending in
  `shown by:` and core skills; the agent holds only what every one of its jobs shares.
  Add its principles to the required reading in `do`.
- **Add a job:** write `skills/<command>/jobs/<job>.md` naming its agent, inputs, finish
  line and return; the name is unique across commands. Detail only some jobs need
  belongs here, not in the agent.
- **Add a kind:** write `standards/kinds/<kind>.md` and link it from the agent or
  job that applies it.
- **Add a standard:** write `standards/<name>.md`, mapped to the `standards` module,
  and link it from the agents and commands that follow it. Index each standard and
  kind in the method index for `do` unless it is already required reading there.
- **Add a runtime module:** text several commands or agents share and none owns goes in
  `runtime/<module>/`, named with a noun (`board`, `interview`, `checks`), mapped in
  `architecture.json` at a level below every module that reads it; a procedure commands
  share is also named in the pipeline map (`skills/brief/pipeline.md`).
- **Add a command:** create `skills/<command>/SKILL.md` holding its procedure, after a
  `First read:` paragraph naming the bootstrap and host session part, with its other
  docs and `jobs/` beside it. Map `skills/<command>/**/*.md` as a module at its level
  (`entry-doc`), name it in the pipeline map and add it to the README's command table.
  A skill the agent loads itself by its trigger does the same and sets
  `user-invocable: false`; add one only when its trigger must fire outside the commands.
  A skill both the user types and the agent loads by its trigger
  (`diagnose`, `research`, `prototype`, `explain`, `system-design`, `tdd`, `housekeeping`) sets neither that nor
  `disable-model-invocation`, and `allow_implicit_invocation: true` in `agents/openai.yaml`;
  its description is its trigger. Text agents read by link, or a runtime doc needs, is a
  `runtime/` module or a standard, named in an agent's `core_skills` when every job needs it;
  a procedure the user may also run alone is a skill at a lower level than those that read it.
  A skill that launches nothing (`huh`, `explain`, `system-design`) skips the bootstrap; `huh`, which only
  re-pitches the conversation, also skips the procedure size floor; keep its trigger short.
