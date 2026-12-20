# Inspect a copied verification report offline

Use a synthetic accepted ticket with a required publication comparison and
a required completion check. The observer sees “loading” in the baseline and
“loaded” in the candidate. Keep the hosted check pending. Record open, close,
open as the manual steps. Follow the [inventory procedure](../../runtime/checks/verification.md).

Keep inventory.json and observations.json in reports. Before export a reviewer
inspects the private snapshot returned by resolve and the exact final bytes.
Write reports/approval.json with version 1, audience owner, reviewer identity,
snapshot (canonical private report digest), fields (all reviewed top-level
keys including their contents), rerun (safe steps by evidence ID) and exports
(by original digest). Each entry names sha256, media_type and adequate true.
Keep the approved bytes under reports/exports named by sha256. For images
encode RGBA PNG without metadata, inspect the final pixels and record
pixels_reviewed true. Never grant approval based on a filename. Approval
covers local inspection only.

Run render and check with the same absolute root and target. Copy just
verification.html to an empty directory. Open it with networking disabled at
1280 and 375 pixels. Expect VERIFIED for publication and a pending completion
row. Follow the comparison link and check the labels, both digests, original
revision and all three steps. Follow the pending gap and find the CI probe.
Require zero remote requests, no clipped content and working fragment links.
Keep the screenshots and tested copy in the private rehearsal directory.
Repeat after removing the candidate. Check must fail without writing.

The reviewer can inspect the retained owner-local copy in the main checkout
under `.scratch/r0-research-gate/reports/r2-verification/`. Compare
`inspection.html`, `1280.png` and `375.png` with `inspection.sha256`.
The local scripts `offline.py` and `check_page.py` reproduce the fixture
and check fragment navigation, network isolation and viewport width.
Do not upload the private directory.
