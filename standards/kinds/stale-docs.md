# Stale docs

A maintained document is stale where following it today would mislead its reader. The
[documentation standard](../documentation.md) tells maintained guidance, agent
instructions included, from historical records.

## Signal

Read each document in scope whole, and check every claim a reader would act on
against what it describes: counts, versions and absolute words first. Look for:

- a command, option, default, path, name, version, count or behavior that the code,
  the configuration or the rule's owner contradicts;
- instructions for a tool, agent framework or process the project no longer uses;
- a finished plan, a closed problem or a progress note presented as current;
- two documents that answer one question, differently or twice;
- a link or named path whose target is gone, or no longer holds what the text promises.

On a diff, read the documents it changes, untracked ones too when it reaches the
working tree, and those that name a file it changes, moves or deletes, by its path or
by a file name no other file shares. On a wider scan, list every maintained document
among the tracked files, whatever its format, and keep that list with the report.

## Proof

Quote the text with its line, and beside it what decides: the contradicting lines, the
owner's current text, or the documented command's own output. Read a command's
definition instead of running it when a run would change anything.

When the text and the code disagree, find which was meant: a test, commit, changelog
or contract showing that this very behavior is intended makes the text stale; one
showing only that the code around it changed does not. When nothing settles it, the
candidate is UNVERIFIED: report unresolved intent or a suspected bug.

To cut a section or a document, also show why it was added, from its history in version
control; what names or reads it, in documents, code, scripts and tests; and any reason,
decision or unfinished work in it that nothing else records. Age, length or a missing
link proves nothing.

## Repair

Make the smallest change that makes the text true, in place, in the document that owns
the answer; a second one links it. Keep every rule and reason that still holds. Update
what names a path or heading you change, then check each changed claim against its
proof and run the project's existing doc checks.

Removing, merging or moving a whole document, or replacing its body with a link or a
summary, waits for the user to confirm that finding, whatever the scope: list it with
its proof and what would be lost. If the text is right and the code is wrong, report a
suspected bug and change neither.

## Not a finding

A style preference, text a reader follows correctly, or a document that is missing. A
record of what was true at its date: a decision record, a released version's changelog,
a journal, retained evidence. Guidance for a version still supported, when it names
that version. Generated text is repaired at its source, never in the output.
