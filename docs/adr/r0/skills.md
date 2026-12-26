# Offline renderer for R2

[Research](../../../skills/research/SKILL.md) and verification (removed by [ADR 0031](../0031-reviewers-prove-criteria-the-pr-lists-gaps.md)) own the callable procedures. R0 supports manual inspection and export. The following automation remains in R2.

## Deterministic renderer contract for R2

Proposed interface for both callers, with absolute paths and a resolved target SHA.

```sh
scripts_dir="$plugin_root/scripts"
python3 "$scripts_dir/verification.py" render --root "$workstream" --head "$head"
python3 "$scripts_dir/verification.py" check --root "$workstream" --head "$head"
```

Standalone mode also takes `--expected <file>` with the [claim keys and requirements](verification.md) and uses a separate output root. Workstream mode derives the inventory from authoritative inputs. The model may pass plain text keyed by an existing claim ID. Keep wording and interpretation in private inputs for reproducibility. Ignore markup and refuse supplied evidence fields. Collector bindings and validated records alone determine IDs, paths, observations, verdicts and links.

**Render** reads the expected set, ledger, target identity, environment, attempt metadata, retained bytes, review bindings and applicable receipts. Validate first, then generate both views from one resolved snapshot. Use [canonical JSON](schema.md#shared-vocabulary-and-durable-inputs) for both data and hashes. Keep rerun instructions in recorded order, including repetitions, in JSON and HTML. Order claims by ticket, criteria digest and numeric ordinal, evidence by assignment, attempt and evidence ID, exports by original and export digest, gaps by ID. Compare strings by UTF-8 bytes and break remaining ties by canonical record bytes. Reject duplicate identities before sorting. Use UTC input times, stable anchors and versioned inline styles. Exclude wall clock, random IDs and machine-specific output paths. Stage both files, recheck input identity and publish by atomic file replacement. A partial pair fails validation. **Check** recomputes in memory and compares both files without writes. Return 0 for a current VERIFIED result, 1 for required gaps or stale output, 2 for unusable inputs or rendering failure. Only render may write diagnostic files on exit 1. Check reports diagnostics to stderr only on every failure and creates no files or directories.

**One offline HTML file** opens directly with networking disabled. Lead with target, scope, verdict and required gaps. Show a claim × evidence matrix with text verdicts, expected and observed signals, environment and original revisions. Anchor each cell to artifact cards with source, run, digest, embedded proof and rerun command or manual steps. Pair labeled baseline and candidate side by side, stacked on narrow screens. Show an explicit missing side and keep prior failures accessible. Include the gap reason and next probe beside the claim.

## Safe export

Keep originals and approval records private. Before either JSON or HTML, require a recorded reviewer or approved deterministic export policy binding original digest, transformed digest, permitted fields, audience and policy version. Recheck both digests and eligibility on every build. Start with no fields allowed. Admit only reviewed labels, opaque IDs, pins, digests, verdicts, sanitized signals, environment summaries and safe rerun instructions. Review every free-text field including gaps and model wording. Strip credentials, URL parameters, local paths, raw arguments and environment values. Require explicit visual inspection of the final image pixels and strip metadata. Use opaque references in place of private locations. Withhold unapproved content from both outputs, including diagnostics, and record a gap if proof is lost. Separate authorization is required to share any export.

Escape all text. Embed only approved inert representations such as text and PNG, with no remote loads, scripts, live HTML or automatic command execution. Show omissions and redactions. Keep originals under retention policy. If the embedded evidence cannot independently support a required claim, block delivery and request an adequate safe export. An offline copy describes its pinned snapshot only.
