#!/usr/bin/env python3
"""zloop scheduler. Run from any directory; state stays in the main checkout.

  next_tickets.py --repo /path/to/repo [slug] [--max-live N] [action]

No action: JSON candidates. No slug: all workstreams. Other workstreams still hold locks.
Actions: --board, --blockers, --factory, --counts, --check, --lint, --accept TICKET,
         --can-verify TICKET, --delivery, --set TICKET status=VALUE (or worker=ID, start=SHA), --orchestrate.
--set TICKET status=blocked also needs blocker=REASON, which the ticket's front matter keeps. Entering implementing
records start: (the workstream branch head) when the ticket has none; start never changes once recorded. A passing
--accept records accepted: (the head it accepted); status=done needs it, landed on the workstream branch
(its commits there as they are or as patch-equivalent rebased copies).
--accept TICKET --delivered-by URL accepts it instead by the PRs gh reports merged and the CI runs gh reports
successful, recorded as delivered_by:; status=done asks gh again.
Only --set may be combined with --counts. --accept of a delegated ticket (its branch is not the workstream branch)
needs the report a collected worker attempt of the workstream returned completed, unchanged since. It also runs the
standing measurements (.scratch/<slug>/measurements.json) at the ticket head, in a clean checkout, and refuses a
missing or worse value.
--lint prints one line per acceptance criterion whose Verify line names no known observer (code, agent or user) or whose
code command cannot signal failure (it only succeeds, or masks failure with `|| true`, `; exit 0` and the like); it
never runs a command. Exit 0 when clean, 1 with findings, 2 for an invalid invocation.
--blockers prints a workstream's failing-gate evidence (reports/blockers.json, written by run_check.py --blockers).
--factory prints every workstream's phase, owner, blockers and live workers as JSON (schemas/factory.schema.json), whatever
session asks, and writes nothing; it takes no slug.
--delivery names each failing field. --orchestrate [--autofix [--no-e2e <reason>]] [--take-over] publishes the calling session (its Herdr
pane and host session IDs) and the repair authorization as the lease in .scratch/<slug>/reports/orchestrator.json for the
stop hooks (schemas/orchestrator.schema.json): the holder's bind renews it, another owner's is refused unless --take-over
transfers it; with no slug only workstreams with active work (a live workstream branch, or a ticket not done), and it
refuses a session it cannot identify.

Tickets: .scratch/<slug>/issues/NN-title.md, with restricted YAML front matter
(key: scalar and key: [a, b]). Only the orchestrator changes machine state.
Cross-workstream prerequisites require the entire source workstream done and its retained
branch merged into main and the target workstream branch. --check detects missing
edges and cycles between tickets or workstreams. One orchestrator per checkout.
"""
import argparse
import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import sys
import sqlite3
import subprocess
import time
from collections import namedtuple
from contextlib import closing, nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance_freeze  # noqa: E402
import capability_probe  # noqa: E402
import check_receipts  # noqa: E402
import dispatch_state  # noqa: E402
import factory_state  # noqa: E402
import finding_record  # noqa: E402
import front_matter  # noqa: E402
import pr_safety  # noqa: E402
import run_control  # noqa: E402
import run_criteria  # noqa: E402
import state_files  # noqa: E402
import title_rules  # noqa: E402
import worker_lifecycle  # noqa: E402

ROOT = Path.cwd()
BRANCH_NAMES = None
COMMAND = False  # Whether a CLI command runs (main): it exits when Git cannot list the branches.
ISSUES = ROOT / ".scratch"
LIVE = {"implementing", "reviewing", "fixing", "verifying"}
TEMPLATE = Path(__file__).resolve().parents[1] / "skills" / "refine" / "ticket-template.md"
# Seconds the router may take when a local review is judged: once per host in a process (ROUTED), and
# not again once it went unanswered, inside the hosts' 20 s stop hook and the panel's 8 s read.
ROUTE_TIMEOUT = 5
ROUTED = {}
PR_URL = re.compile(r"https://[^/\s]+/[^/\s]+/[^/\s]+/pull/[0-9]+")  # A pull request, by its own address.
RUN_URL = re.compile(r"https://([^/\s]+/[^/\s]+/[^/\s]+)/actions/runs/([0-9]+)")  # A CI run, by its own address.
TERMINAL = {"done"}
TRANSITIONS = {
    "ready": {"ready", "implementing", "blocked", "done"},
    "blocked": {"blocked", "ready", "implementing", "done"},
    "implementing": {"implementing", "ready", "reviewing", "fixing", "verifying", "blocked", "done"},
    "reviewing": {"reviewing", "implementing", "fixing", "verifying", "blocked", "done"},
    "fixing": {"fixing", "implementing", "reviewing", "verifying", "blocked", "done"},
    "verifying": {"verifying", "fixing", "blocked", "done"},
    "done": {"done", "verifying", "blocked"},
}
STATUSES = TRANSITIONS.keys()

MAX_LIVE = 8  # Tickets live at once, unless --max-live or MAX_LIVE in the environment says otherwise (main checks it).
# Critical path first. TICKET_PRIORITY=spec-a,spec-b names the specs to drain first; default is name order.
PRIORITY = [s for s in os.environ.get("TICKET_PRIORITY", "").split(",") if s]
MEASURE_TIMEOUT = 600  # seconds a measurement command may run unless its entry sets timeout_seconds
NO_CHECKS_AFTER = 120


# What makes the board invalid, and the workstreams it bears on; a refused file also names the tickets it may hold.
Problem = namedtuple("Problem", "text slugs unread", defaults=((),))


def load():
    """The board's tickets by name, and the ticket files it refuses as `Problem`s of their folder's workstream."""
    tickets, refused = {}, []
    for path in sorted(ISSUES.glob("*/issues/*.md")):
        refusal = None
        try:
            fm = front_matter.parse(path.read_text())
        except (OSError, ValueError) as error:  # Unreadable, or not text: refused like any other file.
            fm, refusal = None, f"{path}: cannot be read: {error}"
        if fm and "ticket" in fm:
            if not isinstance(fm["ticket"], str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*/[0-9]+", fm["ticket"]):
                refusal = f"{path}: invalid ticket id {fm['ticket']!r}"
            elif fm["ticket"] in tickets:
                refusal = f"{path}: duplicate ticket {fm['ticket']}"
            elif path.parent.parent.name != spec_of(fm["ticket"]):
                refusal = f"{path}: ticket workstream differs from its directory"
            else:
                refusal = next((f"{path}: {key} must be a bracketed list" for key in ("blocked_by", "touches", "devices")
                                if not isinstance(fm.get(key), list)), None)
        elif front_matter.ticket_candidate(fm):
            refusal = f"{path}: missing ticket front matter"
        if refusal:
            slug = path.parent.parent.name
            named = [fm["ticket"]] if fm and isinstance(fm.get("ticket"), str) else []
            refused.append(Problem(refusal, (slug,), (f"{slug}/{path.name.split('-')[0]}", *named)))
        elif fm and "ticket" in fm:
            fm["path"] = str(path.relative_to(ROOT))
            tickets[fm["ticket"]] = fm
    return tickets, refused


def load_whole():
    """The board's tickets; exits naming the first file it refuses."""
    tickets, refused = load()
    if refused:
        sys.exit(refused[0][0])
    return tickets


def delivered(fm):
    """The pull requests and CI runs a ticket's `delivered_by` names: its list, or its one value."""
    value = fm.get("delivered_by")
    return value if isinstance(value, list) else [value] if value else []


def accepted(fm):
    """Whether a ticket carries what only an acceptance writes: an accepted commit with its report's digest, or the
    pull requests and CI runs that delivered it. The form only; `--set status=done` judged the evidence."""
    urls = delivered(fm)
    return bool(re.fullmatch("[0-9a-f]{40}", str(fm.get("accepted") or ""))
                and re.fullmatch("[0-9a-f]{64}", str(fm.get("accepted_report") or ""))) or bool(
        urls and all(PR_URL.fullmatch(str(url)) or RUN_URL.fullmatch(str(url)) for url in urls))


def check(tickets, accepting=False):
    """Print what makes the board invalid; whether it is valid."""
    bad = problems(tickets, accepting=accepting)
    for problem in bad:
        print(problem.text, file=sys.stderr)
    return not bad


def bearing(found, slug):
    """The text of the problems among `found` that bear on workstream `slug`."""
    return [problem.text for problem in found if slug in problem.slugs]


def mine(ticket, text):
    return Problem(f"{ticket}: {text}", (spec_of(ticket),))


def problems(tickets, refused=(), accepting=False):
    """What makes the board invalid, [] when nothing does: the `refused` files `load` returned, then each problem. A
    done ticket needs its acceptance, except while `--accept` runs (`accepting`): it gives those tickets their
    acceptance, one at a time. A blocker a refused file may hold is not called missing: the board cannot tell."""
    unread = {name for problem in refused for name in problem.unread}
    bad = list(refused) + [mine(t, f"status {fm.get('status')!r} is not one of {sorted(STATUSES)}")
                           for t, fm in tickets.items() if not isinstance(fm.get('status'), str) or fm['status'] not in STATUSES]
    bad += [mine(t, f"status done with no acceptance; accept it with --accept {t}, or --accept {t} --delivered-by <url> "
                    "for a merged PR or successful CI run")
            for t, fm in tickets.items() if fm.get('status') == 'done' and not accepting and not accepted(fm)]
    bad += [mine(t, f"blocked_by {dep} does not exist") for t, fm in tickets.items()
            for dep in fm.get("blocked_by", []) if dep not in tickets and dep not in unread]
    allowed = ", ".join(capability_probe.NEEDS)
    for t, fm in tickets.items():
        if "needs" in fm and not isinstance(fm["needs"], list):
            bad.append(mine(t, f"needs must be a bracketed list of {allowed}"))
        else:
            bad += [mine(t, f"needs {need!r} is not one of {allowed}") for need in fm.get("needs", [])
                    if need not in capability_probe.NEEDS]
    bad += [mine(t, "no blocked_by key (write blocked_by: [] when nothing gates it)") for t, fm in tickets.items()
            if "blocked_by" not in fm]
    bad += [mine(t, "skills must be a bracketed list (write skills: [] when it names none)")
            for t, fm in tickets.items() if not isinstance(fm.get("skills", []), list)]
    bad += [mine(t, f"number differs from its filename {Path(fm['path']).name}") for t, fm in tickets.items()
            if not Path(fm["path"]).name.startswith(t.split("/")[-1] + "-")]
    graphs = {"ticket": {t: fm.get("blocked_by", []) for t, fm in tickets.items()},
              "workstream": {spec_of(t): set() for t in tickets}}
    for t, fm in tickets.items():
        graphs["workstream"][spec_of(t)].update(spec_of(d) for d in fm.get("blocked_by", [])
                                           if spec_of(d) != spec_of(t))
    for label, graph in graphs.items():
        bad += [Problem(f"{label} dependency cycle: {' -> '.join(cycle)}", tuple(sorted({spec_of(node) for node in cycle})))
                for cycle in cycles(graph)]
    return bad


def cycles(graph):
    """Cycles of `graph` (each node to the nodes it waits on) that together pass through every node on one, each a
    path of nodes, each blocking the next, back to its first: every ticket or workstream in a cycle is named."""
    after, left = {}, {node: set(blockers) for node, blockers in graph.items()}
    for node, blockers in graph.items():
        for blocker in blockers:
            after.setdefault(blocker, set()).add(node)
            left.setdefault(blocker, set())
    free = [node for node, blockers in left.items() if not blockers]
    while free:  # What can be ordered is on no cycle; what is left is on one or waits on one.
        node = free.pop()
        for waiter in after.get(node, set()):
            left[waiter].discard(node)
            if not left[waiter]:
                free.append(waiter)
        del left[node]
    found, named = [], set()
    for start in sorted(left):
        if start in named:
            continue
        came, queue = {start: None}, [start]
        for node in queue:  # Breadth first, the queue growing as it goes: the shortest way from start back to it.
            if start in after.get(node, set()):
                path = [node]
                while came[path[-1]] is not None:
                    path.append(came[path[-1]])
                found.append([*reversed(path), start])
                named.update(path)
                break
            for waiter in sorted(after.get(node, set()) & left.keys()):
                if waiter not in came:
                    came[waiter] = node
                    queue.append(waiter)
    return found


def undelivered(slug, board=None, *, local_evidence=None, phase='completion'):
    """What keeps workstream `slug` from delivered, [] when nothing does: its own problems on the board's check, its
    tickets not done, and the current evidence `--delivery` judges. `board` is `judged()` when the caller has it."""
    if run_control.card_fields(ISSUES/slug/'autopilot.md').get('board','local') != 'local':
        return delivery_problems(slug, local_evidence=local_evidence, phase=phase)
    tickets, refused, found = board or judged()
    if bearing(refused, slug):
        return [f"it cannot be checked: {text}" for text in bearing(refused, slug)]
    if not any(spec_of(name) == slug for name in tickets):
        new = shlex.join(["python3", str(Path(__file__).resolve()), "--repo", str(ROOT), slug, "--new", "<title>"])
        return [f"its local board has no tickets: write each with `{new}`"]
    problems = bearing(found, slug)
    undone = [f"{name} ({fm.get('status')})" for name, fm in tickets.items()
              if spec_of(name) == slug and fm.get('status') != 'done']
    problems += [f"tickets not done: {', '.join(undone)}"] if undone else []
    if not problems or undone:
        problems += delivery_problems(slug, local_evidence=local_evidence, phase=phase)
    return problems


def judged():
    """The board, its refused files and what its check refuses: (tickets, refused, problems)."""
    tickets, refused = load()
    return tickets, refused, problems(tickets, refused)


def spec_of(name):
    return name.split("/")[0]


def integrated(tickets, name, dependency):
    source = spec_of(dependency)
    if source == spec_of(name):
        return True
    if any(fm["status"] != "done" for t, fm in tickets.items() if spec_of(t) == source):
        return False
    if not delivery_evidence(source):
        return False
    prerequisite = branch_ref(workstream_branch(source))
    if prerequisite is None or not valid_branch_name(workstream_branch(spec_of(name))):
        return False
    target = branch_ref(workstream_branch(spec_of(name)))
    bases = ["refs/heads/main"] + ([target] if target and target != "refs/heads/main" else [])
    return all(subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", prerequisite, base],
                              capture_output=True).returncode == 0 for base in bases)


def review_front_matter(slug):
    return run_control.review_fields(ISSUES / slug)


def valid_branch_name(name):
    return isinstance(name, str) and bool(name) and name != "HEAD" and not name.startswith("-") \
        and "\0" not in name and subprocess.run(
        ["git", "check-ref-format", f"refs/heads/{name}"]).returncode == 0


def branch_ref(name):
    """refs/heads/<name> when name is an existing local branch, else None."""
    if not isinstance(name, str) or not name or name == "HEAD" or name.startswith("-") or "\0" in name:
        return None
    ref = f"refs/heads/{name}"
    return ref if os.fsencode(ref) in (branches() or {}) else None


def branch_head(ref):
    """The commit local branch `ref` (refs/heads/<name>) points at, as the branch listing has it, else None."""
    return (branches() or {}).get(os.fsencode(ref))


def branches():
    """{full ref name, as bytes: the commit it points at} of the local branches, read with one `for-each-ref`; None
    when Git cannot list them outside a command. Only one CLI command or one stop shares a listing (BRANCH_NAMES);
    long-lived panel readers need a fresh view."""
    listed = BRANCH_NAMES if BRANCH_NAMES is not None else {}
    if ROOT not in listed:
        listing = subprocess.run(["git", "-C", str(ROOT), "for-each-ref", "--format=%(objectname) %(refname)",
                                  "refs/heads/"], capture_output=True)
        if listing.returncode:
            if not COMMAND:
                return None
            sys.exit("cannot list local branches: " + os.fsdecode(listing.stderr))
        listed[ROOT] = {ref: os.fsdecode(sha)
                        for sha, ref in (line.split(b" ", 1) for line in listing.stdout.splitlines())}
    return listed[ROOT]


def workstream_branch(slug):
    """feat/<slug>, or main when the user had the workstream work directly on main."""
    return run_control.workstream_branch(ISSUES / slug)


def delivery_evidence(slug):
    return not structural_problems(slug)


def finished(slug):
    """Whether the board records a workstream as delivered and gone: its branch deleted, its reviewed head in main
    (local or the remote's) and a passing E2E recorded at a head in main."""
    fm = review_front_matter(slug) or {}
    return (branch_ref(workstream_branch(slug)) is None and fm.get('e2e_status') == 'passed'
            and all(merged(str(fm.get(key) or '')) for key in ('review_head', 'e2e_head')))


def merged(sha):
    """Whether sha is a 40-hex commit that local main, or the remote-tracking main as the repository has it, contains,
    asked of both in one call. It never fetches: the stop-hook checks that call it run under a time budget."""
    mains = {"refs/heads/main", "refs/remotes/origin/main"}
    if not re.fullmatch("[0-9a-f]{40}", sha):
        return False
    found = subprocess.run(["git", "-C", str(ROOT), "for-each-ref", "--contains", sha, "--format=%(refname)",
                            *sorted(mains)], capture_output=True, text=True)
    return found.returncode == 0 and bool(mains & set(found.stdout.split()))


def delivery_problems(slug, *, local_evidence=None, phase='completion'):
    """What keeps the workstream from its phase, read from this machine alone. A pull request (`publication`) needs the
    structural checks; a run that ends delivered (`completion`) also needs every criterion of its card settled and, unless
    it ends locally, its pull request's checks saved as passed."""
    problems = structural_problems(slug, local_evidence=local_evidence)
    card = ISSUES / slug / run_control.CARD_NAME
    if local_evidence is not None and card.is_file():  # An active run's local end is judged now, inside its grant.
        fields = run_control.card_fields(card)
        if problem := state_files.local_problem(card, fields) or run_control.unbound_local_end(fields):
            problems.append(problem)
    if problems or phase == 'publication':
        return problems
    root, head = ISSUES / slug, (review_front_matter(slug) or {}).get('review_head')
    try:
        problems = [f'criterion {number} is not proven: {title} ({why})' for number, title, why in unproven_criteria(slug)]
        if local_evidence is None and (root / run_control.CARD_NAME).is_file() and run_criteria.checks(root, head) is None:
            problems.append(f"no saved pass of the pull request's checks at {head}: once they pass, run "
                            f'next_tickets.py --repo {ROOT} {slug} --checks-passed <PR URL>')
        return problems
    except (OSError, ValueError) as error:
        return [str(error)]


def unproven_criteria(slug):
    """`run_criteria.unproven` at the workstream's reviewed commit; none for a workstream without a run card."""
    root = ISSUES / slug
    if not (root / run_control.CARD_NAME).is_file() and not run_criteria.saved(root):
        return []
    return run_criteria.unproven(root, workstream_attempts(slug), (review_front_matter(slug) or {}).get('review_head'))


def checks_passed(slug, url):
    """Save which of the PR's required checks passed at the reviewed commit, or of all its checks where none is required;
    exits naming one that is failing or pending. GitHub reports no checks for a moment after a push, as it always does
    where none runs, so no checks count only once the PR has been still for NO_CHECKS_AFTER seconds."""
    head = (review_front_matter(slug) or {}).get('review_head')

    def ask(*args):
        result = subprocess.run(['gh', 'pr', *args], capture_output=True, text=True, timeout=60)
        if result.returncode and re.match(r'no (required )?checks reported', result.stderr):
            return None
        if result.returncode:
            sys.exit(f'gh cannot read {url}: {result.stderr.strip()}')
        return json.loads(result.stdout)

    pull = ask('view', url, '--json', 'headRefOid,updatedAt')
    if pull['headRefOid'] != head:
        sys.exit(f"{url} is at {pull['headRefOid']}, not the reviewed {head}")
    checks = ask('checks', url, '--required', '--json', 'name,bucket') or ask('checks', url, '--json', 'name,bucket')
    if not checks and time.time() - pr_safety.github_seconds(pull['updatedAt']) < NO_CHECKS_AFTER:
        sys.exit(f'{url} reports no checks yet: run this again {NO_CHECKS_AFTER} seconds after its last change')
    if left := [f"{check['name']} is {check['bucket']}" for check in checks or ()
                if check['bucket'] not in ('pass', 'skipping')]:
        (ISSUES / slug / 'reports/checks.json').unlink(missing_ok=True)  # An earlier pass no longer holds.
        sys.exit(f"{url}: {', '.join(left)}")
    run_criteria.record_checks(ISSUES / slug, url, head,
                               [check['name'] for check in checks or () if check['bucket'] == 'pass'])


def structural_problems(slug, *, local_evidence=None):
    """Structural delivery gate: each recorded field that fails it, [] when none does. The orchestrator must also
    judge the recorded evidence.

    main keeps moving after a workstream delivered on it, so there the reviewed head only has to stay in main. A branch
    deleted once main holds its reviewed and E2E heads is judged at the reviewed head, except for a local end
    (`local_evidence`), which nothing merged.
    """
    fm = review_front_matter(slug)
    if fm is None:
        return [f'no review report at {ISSUES / slug / "reports" / "spec-review.md"}']
    problems = [f'{key}: {fm.get(key) or "missing"} (needs {value})' for key, value in
                (('review_status', 'clean'), ('documentation_status', 'passed'), ('e2e_status', 'passed'))
                if fm.get(key) != value]
    # The worker runs that produced the statuses; a host-written status alone is not evidence.
    unnamed = [key for key in VERDICTS if str(fm.get(key) or '').strip().lower()
               in ('', 'none', 'n/a', 'unknown', 'orchestrator', 'host')]
    problems += [f'{key}: {fm.get(key) or "missing"} names no worker run' for key in unnamed]
    # A status the report already fails is named once, above; one it records as met must be the worker's.
    met = [key for key in VERDICTS if key not in unnamed
           and all(fm.get(field) == required for field, required in VERDICTS[key].items() if required)]
    problems += [problem for key in met for problem in verdict_problems(slug, key, fm)]
    profile = ISSUES / 'crew.md'
    if not profile.is_file() or not re.search(rf'(?<![\w-]){re.escape(slug)}(?![\w-])', profile.read_text()):
        problems.append(f'{profile} does not name {slug}: write its entry in the handoff step that updates the crew '
                        f'profile (runtime/workers/skills.md, record and learn)')
    problems += adr_candidate_problems(slug)
    if worker_lifecycle.readiness_missing(ISSUES / slug / 'reports', workstream_attempts(slug)):
        problems.append('dispatch planned E2E under --autofix but no readiness attempt completed; launch the readiness '
                        'verifier named in dispatch Setup')
    branch = run_control.workstream_branch(ISSUES / slug, fm)
    if local_evidence is not None and local_evidence != f"{branch}: {fm.get('review_head')} delivery passed":
        problems.append('local delivery evidence must match the branch, reviewed head and passing delivery result')
    ref = branch_ref(branch)
    sha = branch_head(ref) if ref else local_evidence is None and finished(slug) and fm['review_head']
    if not sha:
        gone = [key for key in ('review_head', 'e2e_head')
                if re.fullmatch('[0-9a-f]{40}', str(fm.get(key) or '')) and not merged(str(fm[key]))]
        update = (f", and its {' and '.join(gone)} {'is' if len(gone) == 1 else 'are'} in no main; update local main "
                  f'from the remote (`git -C {ROOT} fetch origin main`, then fast-forward main to origin/main)'
                  if gone else '')
        return problems + [f'workstream branch {branch} is not an existing branch{update}']
    base = fm.get('review_base', '')
    if not isinstance(base, str) or not re.fullmatch('[0-9a-f]{40}', base):
        return problems + [f'review_base: {base or "missing"} is not a 40-hex commit']
    reviewed = str(fm.get('review_head') or '')
    if ref == 'refs/heads/main' and re.fullmatch('[0-9a-f]{40}', reviewed) and subprocess.run(
            ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', reviewed, sha]).returncode == 0:
        sha = reviewed
    problems += [f'{key}: {fm.get(key) or "missing"} is stale against {branch} head {sha}, so {step}'
                 for key, step in (('review_head', 'have that head reviewed, as the review levels say, and '
                                                   'name its reviewer attempts in review_by'),
                                   ('e2e_head', 'name in e2e_by a passing E2E run at that head, rerunning only the '
                                                'checks the commits since the last run can affect'))
                 if fm.get(key) != sha]
    if sha == base:
        problems.append(f'review_head: {sha} is review_base, so nothing was reviewed')
    merge_base = subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--all', base, sha],
                                capture_output=True, text=True)
    found = merge_base.stdout.splitlines()
    if merge_base.returncode or found != [fm.get('review_diff_base')]:
        problems.append(f'review_diff_base: {fm.get("review_diff_base") or "missing"} is not the merge base of '
                        f'review_base and {branch} head {sha}; record {", ".join(found) or "the one they have"}; when it '
                        'moved, the review starts again with a full read')
    return problems


def adr_candidate_problems(slug):
    """Why the dispatch report's candidate ADR list (runtime/domain/adr.md, deliver a workstream's decisions) does not
    count, [] when it does."""
    report = ISSUES / slug / 'reports' / 'dispatch.md'
    text = report.read_text() if report.is_file() else ''
    heading = re.search(r'(?mi)^(#{2,6})[ \t]+Candidate ADRs[ \t]*$', text)
    if not heading:
        return [f'{report} has no `## Candidate ADRs` section: list each ledger row that qualifies as a candidate ADR '
                f"on a line naming its ID, or write `None: <reason>` (runtime/domain/adr.md, deliver a workstream's "
                f'decisions)']
    section = re.split(rf'(?m)^#{{1,{len(heading.group(1))}}}[ \t]', text[heading.end():], maxsplit=1)[0]
    # Top-level lines only: an indented line is a candidate's context, and a deeper heading groups candidates.
    lines = [line.rstrip() for line in section.splitlines() if line.strip() and line[0] not in ' \t#']
    marker = r'(?:[-*+]|\d+[.)])[ \t]+'
    entries = [re.sub('^' + marker, '', line) for line in lines]
    nones = [re.match(r'(?i)none\b\W*(\w.*)?$', entry) for entry in entries]
    candidates = [entry for line, entry, none in zip(lines, entries, nones) if not none and re.match(marker, line)]
    if not candidates and not any(none and none.group(1) for none in nones):
        return [f'{report} lists no candidate ADR: name each qualifying ledger row by its ID, or give the reason none '
                f'qualifies as `None: <reason>`']
    ledger = ISSUES / slug / 'ledger.md'
    # A ledger row's ID is the first cell of its table row; the header's `#` is none.
    rows = set(re.findall(r'(?m)^\|[ \t]*([^|#\s-][^|]*?)[ \t]*\|', ledger.read_text())) if ledger.is_file() else set()
    rows.update(match[1] for row in list(rows)
                if (match := re.fullmatch(r'([a-zA-Z]+[0-9]+)\s*\([^()]+\)', row)))
    missing = '' if ledger.is_file() else ' (it does not exist)'
    return [f'{report}: candidate `{entry}` names no row ID of {ledger}{missing}' for entry in candidates
            if not any(re.search(rf'(?<![\w-]){re.escape(row)}(?![\w-])', entry) for row in rows)]


# The statuses each worker field vouches for: a required value, or None for the value the review report records.
VERDICTS = {"review_by": {"review_status": "clean", "documentation_status": "passed", "review_head": None},
            "e2e_by": {"e2e_status": "passed", "e2e_head": None}}


def review_by_problems(fm, attempts, binding=None):
    """Why review_by lacks completed collected diff-review attempts at review_head, or allowed local review."""
    if fm.get('review_by') == 'local':
        return local_review_problems(binding or {})
    collected = {saved['attempt']: saved for saved in attempts if saved.get('result')}
    names = fm.get('review_by') or 'missing'
    problems = []
    for name in names if isinstance(names, list) else [str(names).strip()]:
        saved = collected.get(name)
        if saved is None:
            problems.append(f'review_by: {name} names no collected worker attempt')
        elif saved['result']['status'] != 'completed':
            problems.append(f"review_by: {name} returned {saved['result']['status']}")
        elif saved.get('job') != 'diff-review':
            problems.append(f'review_by: {name} is not a diff-review attempt')
        elif saved['result'].get('head') != fm.get('review_head'):
            problems.append(f"review_by: {name} head {saved['result'].get('head')} is not review_head {fm.get('review_head')}")
    return problems


def chain_problems(slug, fm):
    """Why the collected review passes do not cover the change from its merge base to review_head with the full reads and
    delta passes the review levels ask for, or leave a confirmed finding open. A pass covers the commits from the
    `diff_base` to the head it was assigned."""
    base, head = fm.get('review_diff_base'), fm['review_head']
    names = fm['review_by'] if isinstance(fm['review_by'], list) else [str(fm['review_by']).strip()]
    state = ISSUES / slug / 'reports/workers.sqlite'
    try:
        with closing(sqlite3.connect(f'{state.resolve().as_uri()}?mode=ro', uri=True, timeout=10)) as db:
            results = db.execute("SELECT id, attempt FROM events WHERE kind = 'result' ORDER BY id").fetchall()
            collected = [worker_lifecycle.get(db, name) for _, name in results]
            planned = worker_lifecycle.planned_findings(db)
            plan_events = [(eid, json.loads(payload)) for eid, payload in
                           db.execute("SELECT id, payload FROM events WHERE kind = 'plan-findings' ORDER BY id")]
            registered = [worker_lifecycle.get(db, name) for (name,) in
                          db.execute("SELECT attempt FROM events WHERE kind = 'register' ORDER BY id")]
        collected = [(saved, saved['result'].get('resolved_head') or saved['result'].get('head')) for saved in collected]
        result_eids = [eid for eid, _ in results]
        eid_of = {name: eid for eid, name in results}
    except (OSError, sqlite3.Error) as error:
        return [f'review_by: the earlier reviews in {state} cannot be read ({error}): they need a new full read']
    reviews = [(saved, commit) for saved, commit in collected if saved['job'] == 'diff-review']
    if declined := [saved['attempt'] for saved, _ in reviews if saved['attempt'] in names and saved.get('declined')]:
        return [f"review_by: {', '.join(declined)} was declined"]
    passes = [dict(name=saved['attempt'], session=saved['native_session'], since=saved.get('diff_base'), head=commit,
                   whole=worker_lifecycle.text(saved.get('angle')) and worker_lifecycle.is_whole_range(saved))
              for saved, commit in reviews
              if not saved.get('declined') and saved['result']['status'] == 'completed'
              and commit == worker_lifecycle.resolve_commit(str(ROOT), saved['head'])
              and all((saved['result'].get('verdict') or {}).get(field) in finished for field, finished in
                      (('review_status', ('clean', 'findings')), ('documentation_status', ('passed', 'findings'))))]
    # An amend, a rebase or a reset can drop a reviewed commit: what was confirmed there stays, what was settled or read
    # there is no evidence for this branch.
    held = {commit: commit == head or worker_lifecycle.is_ancestor(str(ROOT), commit, head) for _, commit in collected}
    finished = [item for item in passes if item['since'] == base and item['whole']]
    full = [item for item in finished if held[item['head']]]
    records, record_eids, record_jobs, lost, disputed = [], [], [], [], set()
    for eid, (saved, commit) in zip(result_eids, collected):
        if (saved['job'] not in ('diff-review', 'reproduce') or saved['result']['status'] != 'completed'
                or saved.get('declined') and saved['job'] == 'reproduce'):
            continue
        try:
            report = Path(saved['result']['report_copy']).read_text(errors='replace')
            if saved['job'] == 'reproduce':
                record = finding_record.verdict_rows(report)
                finding_record.check_verdicts(record, saved['reproduces'])
            else:
                record = finding_record.read(report, strict=False)
        except (KeyError, OSError, TypeError, ValueError):
            record = None
        if saved.get('declined'):
            disputed.update(planned if record is None else (row['id'] for row in record))
            continue
        if record is None and not saved.get('reproduces'):
            lost.append((saved, commit))
        records.append((commit, record, saved.get('reproduces')))
        record_eids.append(eid)
        record_jobs.append(saved['job'])
    lost_eids = {eid for eid, (_, record, _) in zip(record_eids, records) if record is None}
    lost_assigned = {eid: assigned for eid, (_, record, assigned) in zip(record_eids, records) if record is None}
    # A lost report is judged by the worst it may have said: that each finding it was assigned, or for a review each one a
    # readable report lists or the state holds as planned, is confirmed and open.
    listed = list(dict.fromkeys([*(row['id'] for _, record, _ in records for row in record or ()), *planned,
                                 *(name for saved, _ in lost for name in saved['result'].get('planned', []))]))
    records = [(commit, [dict(id=name, verdict='CONFIRMED', **({} if assigned else {'disposition': 'comment'}))
                         for name in assigned or listed] if record is None else record)
               for commit, record, assigned in records]
    # A finding only a lost review listed needs what a confirmed one would: a later full read by a session that did not
    # review that commit, or, at the final commit, by one that lost no findings. It reads that commit or a newer one; the
    # final commit counts also where an amend or a rebase took that commit out of the branch.
    losers = {saved['native_session'] for saved, _ in lost}
    uncovered = [saved['attempt'] for saved, commit in lost if not any(
        eid_of[item['name']] > eid_of[saved['attempt']] and item['session'] not in losers
        and (item['head'] == head or worker_lifecycle.is_ancestor(str(ROOT), commit, item['head']))
        and (commit == item['head'] == head
             or item['session'] not in {other['native_session'] for other, at in reviews if at == commit})
        for item in full)]
    if uncovered:
        return [f"review_by: the findings of {', '.join(uncovered)} cannot be read: collect a new full read of {base}..{head} "
                'from a new session' + (f", which settles {', '.join(listed)}" if listed else '')]
    named = [item for item in passes if item['name'] in names]
    # Collection holds only such a pass to every finding still open and every criterion of the run.
    if not any(item['whole'] for item in named):
        return [f'review_by: no attempt with the angle `all` or `sweep` was assigned {head}']
    problems = []
    for item in named:
        joined, waiting = set(), [item['since']]
        while waiting:
            commit = waiting.pop()
            if commit not in joined:
                joined.add(commit)
                waiting += [other['since'] for other in passes if other['whole'] and other['head'] == commit]
        if base not in joined:
            problems.append(f"review_by: {item['name']} was assigned {item['since']}..{head}, and no collected passes join "
                            f"{base} to {item['since']}: review the commits between, or the whole change from {base} when "
                            'its merge base moved')
    raw_entries = [(eid, commit, job, record)
                   for eid, job, (commit, record) in zip(record_eids, record_jobs, records)]
    ordered = worker_lifecycle.order_earlier_records(
        [(commit, entry) for entry in raw_entries for commit in (entry[1],)], str(ROOT))
    counts = [held[commit] for _, commit, _, _ in ordered]
    ordered = [(eid, commit, job, rows) for (eid, commit, job, _), rows in zip(
        ordered, finding_record.with_dispositions([rows for _, _, _, rows in ordered], counts))]
    # A finding confirmed by any report, planned for repair or repaired was confirmed from the start, also where the
    # first read called it unproven.
    rows = [row for _, _, _, record in ordered for row in record]
    confirmed = {*planned, *(row['id'] for row in rows if row['verdict'] == 'CONFIRMED' or row['disposition'] == 'fixed')}
    # An audit's findings are planned by hand and stand in no review: the last repair to hold one settles it, when it
    # completed and its commit, or the one it was accepted as, is in the delivered branch. One a declined review raised
    # still needs a reviewer.
    repaired = {name: delivered_repair(saved, name, head) for saved in registered if not saved.get('declined')
                for name in saved.get('findings', [])}
    unlisted = [name for name in planned if name not in {row['id'] for row in rows}
                and (name in disputed or not repaired.get(name))]
    problems += [f'review_by: {name} is confirmed and still open: a pass at {head} must settle it'
                 for name in finding_record.still_open([record for _, _, _, record in ordered], confirmed, counts)]
    problems += [f'review_by: {name} is confirmed and still open, and no review lists it: a pass at {head} must settle it'
                 + ('' if name in disputed else ', or a completed repair whose commit, or the one whose hash was recorded '
                    'when it was `accepted`, is in the branch') for name in unlisted]

    started = worker_lifecycle.order_earlier_records(
        [(commit, commit) for saved, commit in reviews if saved.get('diff_base') == base and not saved.get('declined')],
        str(ROOT))
    planned_at = {}
    replaced_at = 0
    for eid, payload in plan_events:
        planned_ids = payload.get('findings') or []
        if payload.get('replace'):
            replaced_at = eid
            planned_at = {name: planned_at.get(name, eid) for name in planned_ids}
        else:
            for name in planned_ids:
                planned_at.setdefault(name, eid)

    if lost_eids:
        readable_only = [entry for entry in raw_entries if entry[0] not in lost_eids]
        readable_ordered = worker_lifecycle.order_earlier_records(
            [(entry[1], entry) for entry in readable_only], str(ROOT))
        readable_counts = [held[commit] for _, commit, _, _ in readable_ordered]
        readable_ordered = [(eid, commit, job, rows) for (eid, commit, job, _), rows in zip(
            readable_ordered,
            finding_record.with_dispositions([rows for _, _, _, rows in readable_ordered], readable_counts))]
    else:
        readable_ordered = ordered

    def confirm_eid(name, opened, view_entries):
        # Readable confirmations (and plans) establish when `name` was confirmed without letting a lost report's
        # synthetic row backdate confirmation before a pre-confirmation full read.
        eids = [eid for eid, _, _, record in view_entries if eid not in lost_eids
                and any(row['id'] == name and (row['verdict'] == 'CONFIRMED' or row.get('disposition') == 'fixed')
                        for row in record)]
        if name in planned:
            if name in planned_at:
                eids.append(planned_at[name])
            else:
                legacy_autofix = [eid for eid, (saved, _) in zip(result_eids, collected)
                                  if eid > replaced_at and name in (saved['result'].get('planned') or ())]
                if legacy_autofix:
                    eids += legacy_autofix
                else:
                    # Legacy states without plan-findings events: hold earlier reads to the first held readable
                    # settlement after opening (computed without synthetic rows so a lost report cannot leak a
                    # settlement into a readable UNVERIFIED reproduction).
                    floor = max(opened, replaced_at)
                    settled_at = min((eid for eid, at, _, record in readable_ordered
                                      if eid > floor and held[at]
                                      and any(row['id'] == name and finding_record.settles(row) for row in record)),
                                     default=None)
                    if settled_at is not None:
                        eids.append(settled_at)
        if eids:
            return min(eids)
        # Confirmed only by lost report(s): take the latest so losing an earlier report never pulls `since` backwards.
        lost_confirms = [eid for eid, _, _, record in view_entries if eid in lost_eids
                         and any(row['id'] == name and (row['verdict'] == 'CONFIRMED'
                                                        or row.get('disposition') == 'fixed')
                                 for row in record)]
        return max(lost_confirms, default=0)

    finished_heads = {item['head'] for item in finished}

    def second_read_problems(entries, ordered_view, view_confirmed):
        review_ids, reproduced_by = {}, {}
        for _, commit, job, record in entries:
            if job == 'diff-review':
                review_ids.setdefault(commit, set()).update(row['id'] for row in record)
            elif job == 'reproduce':
                reproduced_by.setdefault(commit, set()).update(
                    row['id'] for row in record if row['verdict'] == 'CONFIRMED')

        def review_open_at(commit):
            at_commit = [record for _, at, _, record in ordered_view if at == commit]
            if held[commit]:
                return [name for name in finding_record.still_open(at_commit, view_confirmed)
                        if name in review_ids.get(commit, ())]
            # On a dropped commit, settlements there cannot waive what was opened or confirmed there; a finding only
            # disproved or deferred as unproven there (and confirmed on another commit) was never raised open here.
            raised = {row['id'] for _, at, job, record in entries if at == commit and job == 'diff-review'
                      for row in record
                      if not finding_record.settles(row) or row['verdict'] == 'CONFIRMED' or row['disposition'] == 'fixed'}
            active = raised & view_confirmed
            return [name for name in dict.fromkeys(row['id'] for record in at_commit for row in record) if name in active]

        # A reproduce verdict yields to a full-read review only when some started review actually left that finding open,
        # not when a later pass merely settled it.
        opened_by_started = {name for commit in started for name in review_open_at(commit)}

        def open_at(commit):
            found = review_open_at(commit)
            extra = (reproduced_by.get(commit, set()) - opened_by_started) & view_confirmed
            if not extra:
                return found
            at_commit = [record for _, at, _, record in ordered_view if at == commit]
            still = set(finding_record.still_open(at_commit, view_confirmed)) if held[commit] else extra
            return list(dict.fromkeys([*found, *(name for name in dict.fromkeys(
                row['id'] for record in at_commit for row in record) if name in extra and name in still)]))

        confirmed_at = {commit: open_at(commit) for _, commit, _, _ in ordered_view}

        def opened_at(commit, name):
            opened = None
            if held[commit]:
                # A lost report at `commit` may have settled `name` (or been clean) before a later report opened it;
                # advance `opened` across lost entries so losing an earlier report never pulls `since` backwards.
                pending_reset = False
                for eid, at, _, record in ordered_view:
                    if at != commit:
                        continue
                    for row in record:
                        if row['id'] != name:
                            continue
                        if finding_record.settles(row):
                            opened = None
                            pending_reset = False
                        elif eid in lost_eids:
                            if opened is None or opened in lost_eids or pending_reset:
                                opened = eid
                            pending_reset = True
                        elif opened is None or pending_reset:
                            opened = eid
                            pending_reset = False
                return opened
            for eid, at, job, record in entries:
                if at != commit:
                    continue
                for row in record:
                    if row['id'] != name:
                        continue
                    if (job == 'diff-review' and (not finding_record.settles(row) or row['verdict'] == 'CONFIRMED'
                                                  or row['disposition'] == 'fixed')
                            or job == 'reproduce' and row['verdict'] == 'CONFIRMED' and name not in opened_by_started):
                        if eid not in lost_eids:
                            return eid
                        opened = eid
            return opened

        found_problems = []
        # The oldest full read that confirmed something, finished or not, and the oldest finished one that did.
        for first in dict.fromkeys(next(filter(found, started), None) for found in (
                confirmed_at.get, lambda commit: commit in finished_heads and bool(confirmed_at.get(commit)))):
            if not confirmed_at.get(first):
                continue
            readers = {saved['native_session'] for saved, commit in reviews if commit == first}
            # The second full read must follow both the raising at `first` and the first confirmation of each finding there.
            since = max(max(at, confirm_eid(name, at, entries))
                        for name in confirmed_at[first] for at in (opened_at(first, name),))
            if not any(item['session'] not in readers and eid_of[item['name']] >= since and (
                    worker_lifecycle.is_ancestor(str(ROOT), first, item['head']) if held[first]
                    else item['head'] == head) for item in full):
                found_problems.append(
                    f"review_by: the full read at {first} confirmed {', '.join(confirmed_at[first])}, and no other "
                    f'session read the whole change from {base} after the repairs' + (
                        '' if held[first] else f': {first} is no longer in the branch, so that read is of {head}'))
        return found_problems

    # Check the all-synthetic view, the readable-only view, and (when reports are lost) each candidate confirming
    # commit in a consistent world where earlier blockers clear what they can while the candidate's lost reports
    # confirm, so losing reports can never steal `first` or hide who read the repairs.
    problems += second_read_problems(raw_entries, ordered, confirmed)
    if lost_eids:
        readable_confirmed = {*planned, *(row['id'] for _, _, _, record in readable_ordered for row in record
                                          if row['verdict'] == 'CONFIRMED' or row['disposition'] == 'fixed')}
        for problem in second_read_problems(readable_only, readable_ordered, readable_confirmed):
            if problem not in problems:
                problems.append(problem)

        unique_started = list(dict.fromkeys(started))
        started_set = set(unique_started)
        ordered_raw = worker_lifecycle.order_earlier_records(
            [(entry[1], entry) for entry in raw_entries], str(ROOT))
        readable_confirmed_ids = {
            row['id'] for eid, _, _, record in raw_entries if eid not in lost_eids
            for row in record if row['verdict'] == 'CONFIRMED' or row.get('disposition') == 'fixed'}
        must_confirmed = {*planned, *readable_confirmed_ids}
        fixed_confirm_eid_ids = readable_confirmed_ids | (set(planned) & set(planned_at))
        max_any_eid = max([*record_eids, *result_eids, *(eid for eid, _ in plan_events)], default=0)

        def is_confirmed_dismissed(row):
            return bool(row and row['verdict'] == 'CONFIRMED' and row.get('disposition') == 'dismissed')

        def protected_kind(row):
            if not row:
                return None
            if row.get('disposition') == 'follow-up':
                return 'follow-up'
            return 'confirmed-dismissed' if is_confirmed_dismissed(row) else None

        def is_protected_row(row):
            return protected_kind(row) is not None

        def can_clear_review(commit, name):
            if not held[commit]:
                return not any(
                    eid not in lost_eids and at == commit and job == 'diff-review'
                    and any(row['id'] == name and (not finding_record.settles(row) or row['verdict'] == 'CONFIRMED'
                                                   or row.get('disposition') == 'fixed')
                            for row in record)
                    for eid, at, job, record in raw_entries)
            if not any(eid not in lost_eids and at == commit and job == 'diff-review'
                       and any(row['id'] == name for row in record)
                       for eid, at, job, record in raw_entries):
                return True
            is_open, protected = False, None
            for eid, at, job, record in raw_entries:
                if at != commit:
                    continue
                if eid in lost_eids:
                    if name not in (lost_assigned[eid] or listed):
                        continue
                    is_open = False
                    if job == 'diff-review':
                        protected = 'follow-up'
                    continue
                for row in record:
                    if row['id'] != name:
                        continue
                    if job == 'diff-review':
                        is_open = not finding_record.settles(row)
                        protected = protected_kind(row)
                    elif row['verdict'] == 'FALSE-POSITIVE':
                        is_open = False
                        if protected == 'confirmed-dismissed':
                            protected = None
                    elif row['verdict'] == 'CONFIRMED' and not protected:
                        is_open = True
            return not is_open

        def target_review_opens(target, name):
            if not held[target]:
                return any(
                    at == target and job == 'diff-review' and (
                        (eid in lost_eids and name in (lost_assigned[eid] or listed))
                        or (eid not in lost_eids and any(
                            row['id'] == name and (not finding_record.settles(row) or row['verdict'] == 'CONFIRMED'
                                                   or row.get('disposition') == 'fixed')
                            for row in record)))
                    for eid, at, job, record in raw_entries)
            has_review, is_open, protected = False, False, None
            for eid, at, job, record in raw_entries:
                if at != target:
                    continue
                if eid in lost_eids:
                    if name not in (lost_assigned[eid] or listed):
                        continue
                    if job == 'diff-review':
                        has_review, is_open, protected = True, True, None
                    elif not protected:
                        is_open = True
                    elif protected == 'confirmed-dismissed':
                        protected = None
                    continue
                for row in record:
                    if row['id'] != name:
                        continue
                    if job == 'diff-review':
                        has_review = True
                        is_open = not finding_record.settles(row)
                        protected = protected_kind(row)
                    elif row['verdict'] == 'FALSE-POSITIVE':
                        is_open = False
                        if protected == 'confirmed-dismissed':
                            protected = None
                    elif row['verdict'] == 'CONFIRMED' and not protected:
                        is_open = True
            return has_review and is_open

        def unsettled_readable_repro_at(commit, after_pos, name):
            """Whether `commit` (held) ends with a readable CONFIRMED reproduce after `after_pos` that no later
            entry at `commit` settles."""
            unsettled = False
            for pos, (r_eid, r_at, r_job, r_rec) in enumerate(ordered_raw):
                if r_at != commit:
                    continue
                if r_eid in lost_eids:
                    if name in (lost_assigned[r_eid] or listed):
                        unsettled = False
                    continue
                for row in r_rec:
                    if row['id'] != name:
                        continue
                    if r_job == 'reproduce' and row['verdict'] == 'CONFIRMED' and pos > after_pos:
                        unsettled = True
                    elif r_job == 'diff-review' or row['verdict'] == 'FALSE-POSITIVE':
                        unsettled = False
            return unsettled

        for idx, target in enumerate(unique_started):
            readers_target = {saved['native_session'] for saved, commit in reviews if commit == target}
            max_valid_eid = max((
                eid_of[item['name']] for item in full if item['session'] not in readers_target and (
                    worker_lifecycle.is_ancestor(str(ROOT), target, item['head']) if held[target]
                    else item['head'] == head)), default=-1)
            if max_valid_eid >= max_any_eid:
                continue
            blockers = {commit for commit in unique_started[:idx]
                        if target not in finished_heads or commit in finished_heads}
            safe_cache, opens_cache = {}, {}

            def safe_to_confirm(name):
                if name not in safe_cache:
                    safe_cache[name] = name in must_confirmed or all(can_clear_review(b, name) for b in blockers)
                return safe_cache[name]

            def opens_target_review(name):
                if name not in opens_cache:
                    opens_cache[name] = target_review_opens(target, name)
                return opens_cache[name]

            def later_settle_after_target_unv(commit, after_pos, name):
                """Whether a later lost or readable settling entry at held `commit` exists after `target`'s last
                readable UNVERIFIED reproduce reachable from `after_pos`, so `commit` can feed `target`'s UNVERIFIED
                reproduce and still settle afterward."""
                if not held[commit]:
                    return False
                for r_pos in range(after_pos + 1, len(ordered_raw)):
                    r_eid, r_at, r_job, r_rec = ordered_raw[r_pos]
                    if r_at != commit:
                        continue
                    if r_eid in lost_eids:
                        if name in (lost_assigned[r_eid] or listed) and not target_has_later_unv_repro(r_pos, name):
                            return True
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if ((r_job == 'diff-review' and finding_record.settles(row))
                                or (r_job == 'reproduce' and row['verdict'] == 'FALSE-POSITIVE')):
                            if not target_has_later_unv_repro(r_pos, name):
                                return True
                return False

            def target_has_later_confirmed_repro(name, after_pos):
                """Whether stripping `CONFIRMED dismissed` at `after_pos` lets a later CONFIRMED reproduce open `target`
                (directly at `target`, or at another commit—including a blocker settled afterward—whose reopened state a
                later UNVERIFIED reproduce at held `target` inherits) before any held diff-review resets
                `latest_in_view[name]`."""
                reopened = False
                for r_pos in range(after_pos + 1, len(ordered_raw)):
                    r_eid, r_at, r_job, r_rec = ordered_raw[r_pos]
                    if r_eid in lost_eids:
                        if r_job == 'reproduce' and name in (lost_assigned[r_eid] or ()):
                            if r_at == target:
                                return True
                            if held[target] and (
                                    (r_at not in blockers and r_at not in started_set)
                                    or later_settle_after_target_unv(r_at, r_pos, name)):
                                reopened = True
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if r_job == 'diff-review' and held[r_at]:
                            return False
                        if r_job == 'reproduce':
                            if row['verdict'] == 'CONFIRMED':
                                if r_at == target:
                                    return True
                                if held[target] and (
                                        r_at not in blockers
                                        or (held[r_at] and not unsettled_readable_repro_at(r_at, r_pos - 1, name))
                                        or (not held[r_at] and opens_target_review(name))):
                                    reopened = True
                            elif row['verdict'] == 'FALSE-POSITIVE' and held[r_at]:
                                reopened = False
                            elif row['verdict'] == 'UNVERIFIED' and r_at == target and held[target] and reopened:
                                return True
                return False

            def target_has_later_opener_past_max_valid(name, after_pos, at_target, initial_latest='settled'):
                """Whether emitting an unprotected settling row at `after_pos` (at or before `max_valid_eid`) lets held
                `target` avoid backdating `opened_at` before `max_valid_eid` and reopen after `max_valid_eid`."""
                if not held[target] or max_valid_eid < 0:
                    return False
                latest = initial_latest
                target_open_eid = None if at_target else (0 if commit_open.get((target, name), False) else None)
                for r_pos in range(after_pos + 1, len(ordered_raw)):
                    r_eid, r_at, r_job, r_rec = ordered_raw[r_pos]
                    if r_eid in lost_eids:
                        if name not in (lost_assigned[r_eid] or (listed if r_job == 'diff-review' else ())):
                            continue
                        if r_at == target:
                            if r_eid <= max_valid_eid:
                                if r_job == 'diff-review' or latest != 'follow-up':
                                    latest = 'settled'
                                target_open_eid = None
                            elif r_job == 'diff-review':
                                latest = 'open'
                                if target_open_eid is None:
                                    target_open_eid = r_eid
                            elif latest == 'confirmed-dismissed':
                                latest = 'settled'
                            elif latest != 'follow-up':
                                latest = 'open'
                                if target_open_eid is None:
                                    target_open_eid = r_eid
                        elif held[r_at]:
                            if r_job == 'diff-review' and latest in ('follow-up', 'confirmed-dismissed'):
                                latest = 'settled'
                            elif r_job == 'reproduce' and latest == 'confirmed-dismissed':
                                latest = 'settled'
                            elif ((r_at not in blockers and r_at not in started_set)
                                  or later_settle_after_target_unv(r_at, r_pos, name)):
                                if (r_job == 'diff-review' or latest not in ('follow-up', 'confirmed-dismissed')) \
                                        and target_has_later_unv_repro(r_pos, name):
                                    latest = 'open'
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if r_job == 'diff-review':
                            state = protected_kind(row) or ('settled' if finding_record.settles(row) else 'open')
                        elif row['verdict'] == 'UNVERIFIED':
                            state = latest
                        elif row['verdict'] == 'FALSE-POSITIVE':
                            state = 'follow-up' if latest == 'follow-up' else 'settled'
                        else:
                            state = latest if latest in ('follow-up', 'confirmed-dismissed') else 'open'
                        if held[r_at] or state == 'open':
                            latest = state
                        if r_at == target:
                            if state == 'open':
                                if target_open_eid is None:
                                    target_open_eid = r_eid
                            else:
                                target_open_eid = None
                return target_open_eid is not None and target_open_eid > max_valid_eid

            def target_relies_on_repro(name, after_pos):
                """Whether emitting a sticky follow-up at `after_pos` can leak into a reproduce that `target` relies on."""
                if opens_target_review(name):
                    return False
                for r_pos in range(after_pos + 1, len(ordered_raw)):
                    r_eid, r_at, r_job, r_rec = ordered_raw[r_pos]
                    if r_eid in lost_eids:
                        if r_at == target and r_job == 'reproduce' and name in (lost_assigned[r_eid] or ()):
                            return True
                        if (r_job == 'diff-review' and held[r_at] and r_at != target
                                and name in (lost_assigned[r_eid] or listed)
                                and not any(unsettled_readable_repro_at(b, r_pos, name) for b in blockers if held[b])
                                and not (r_at in started_set and unsettled_readable_repro_at(r_at, r_pos, name))):
                            return False
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if r_job == 'diff-review' and held[r_at]:
                            return False
                        if r_at == target and r_job == 'reproduce' and row['verdict'] == 'CONFIRMED':
                            return True
                return False

            def target_has_later_unv_repro(after_pos, name):
                """Whether held `target` has a later readable UNVERIFIED reproduce before any held diff-review resets
                `latest_in_view[name]`."""
                if not held[target]:
                    return False
                for r_eid, r_at, r_job, r_rec in ordered_raw[after_pos + 1:]:
                    if r_eid in lost_eids:
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if r_job == 'diff-review' and held[r_at]:
                            return False
                        if r_at == target and r_job == 'reproduce' and row['verdict'] == 'UNVERIFIED':
                            return True
                return False

            def leaks_settle_to_target_unv_repro(after_pos, name):
                """Whether emitting a settling row at `after_pos` would be inherited by a readable UNVERIFIED reproduce
                at `target` while `target` is open for `name`."""
                return commit_open.get((target, name), False) and target_has_later_unv_repro(after_pos, name)

            def dropped_target_has_later_lost_opener(after_eid, name):
                """Whether dropped `target` has a later lost entry past `max_valid_eid` that can open `name` without
                an earlier lost review at `target` pulling `opened_at` backwards."""
                if held[target] or after_eid > max_valid_eid:
                    return False
                for r_eid, r_at, r_job, _ in raw_entries:
                    if r_eid in lost_eids and r_at == target and r_eid > max_valid_eid:
                        if name in (lost_assigned[r_eid] or listed):
                            if r_job == 'diff-review':
                                return True
                            if r_job == 'reproduce' and all(
                                    can_clear_review(o_at, name) if (not held[o_at] or o_at in blockers)
                                    else (not any(o_eid not in lost_eids and at == o_at and o_job == 'diff-review'
                                                  and any(row['id'] == name for row in o_rec)
                                                  for o_eid, at, o_job, o_rec in raw_entries)
                                          or name not in finding_record.still_open(
                                              [rec for _, at, _, rec in readable_ordered if at == o_at], {name}))
                                    for o_at in started_set):
                                return True
                return False

            def later_safe_settle_at(commit, after_pos, name):
                """Whether a later lost or readable settling entry at `commit` can settle `name` without leaking into a
                readable UNVERIFIED reproduce at `target`."""
                for r_pos in range(after_pos + 1, len(ordered_raw)):
                    r_eid, r_at, r_job, r_rec = ordered_raw[r_pos]
                    if r_at != commit:
                        continue
                    if r_eid in lost_eids:
                        if name in (lost_assigned[r_eid] or listed) and not leaks_settle_to_target_unv_repro(r_pos, name):
                            return True
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if ((r_job == 'diff-review' and finding_record.settles(row))
                                or (r_job == 'reproduce' and row['verdict'] == 'FALSE-POSITIVE')):
                            if not leaks_settle_to_target_unv_repro(r_pos, name):
                                return True
                return False

            def blocker_has_unv_repro_inheriting_open(after_pos, name):
                """Whether a subsequent readable UNVERIFIED reproduce at a held blocker or non-target started commit
                would inherit a non-settling `latest_in_view[name]` and reopen it."""
                for r_eid, r_at, r_job, r_rec in ordered_raw[after_pos + 1:]:
                    if r_eid in lost_eids:
                        continue
                    for row in r_rec:
                        if row['id'] != name:
                            continue
                        if r_job == 'diff-review' and held[r_at]:
                            return False
                        if r_job == 'reproduce' and held[r_at]:
                            if row['verdict'] == 'FALSE-POSITIVE':
                                return False
                            if (row['verdict'] == 'UNVERIFIED' and r_at != target
                                    and (r_at in blockers or (r_at in started_set and not opens_target_review(name)))):
                                return True
                return False

            latest_in_view, commit_has_review, commit_open = {}, {}, {}

            def advance_state(commit, job, rows):
                for row in rows:
                    name = row['id']
                    last = latest_in_view.get(name)
                    if 'disposition' not in row:
                        keep = last and (row['verdict'] == 'UNVERIFIED' or is_protected_row(last))
                        filled = dict(row, disposition=last['disposition'] if keep else 'comment',
                                      verdict=last['verdict'] if last and row['verdict'] == 'UNVERIFIED'
                                      else row['verdict'])
                    else:
                        filled = row
                        commit_has_review[(commit, name)] = True
                    if held[commit] or not finding_record.settles(filled):
                        latest_in_view[name] = filled
                    if held[commit]:
                        commit_open[(commit, name)] = not finding_record.settles(filled)

            view_by_eid = {}
            for cur_pos, (eid, commit, job, record) in enumerate(ordered_raw):
                if eid not in lost_eids:
                    view_by_eid[eid] = record
                    advance_state(commit, job, record)
                    continue
                candidates = lost_assigned[eid] or listed
                synth = []
                for name in candidates:
                    if not safe_to_confirm(name):
                        if job == 'reproduce':
                            synth.append({'id': name, 'verdict': 'FALSE-POSITIVE'})
                        continue
                    last = latest_in_view.get(name)
                    if commit == target:
                        if job == 'diff-review' and dropped_target_has_later_lost_opener(eid, name):
                            continue
                        initial_latest = ('follow-up' if job == 'reproduce' and protected_kind(last) == 'follow-up'
                                          else 'settled')
                        if (held[commit] and eid <= max_valid_eid
                                and target_has_later_opener_past_max_valid(name, cur_pos, True, initial_latest)):
                            if job == 'reproduce':
                                synth.append({'id': name, 'verdict': 'FALSE-POSITIVE'})
                            else:
                                synth.append({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'fixed'}
                                             if name not in fixed_confirm_eid_ids
                                             else {'id': name, 'verdict': 'FALSE-POSITIVE', 'disposition': 'dismissed'})
                        elif (job == 'reproduce' and held[commit] and is_confirmed_dismissed(last)
                              and target_has_later_confirmed_repro(name, cur_pos)):
                            synth.append({'id': name, 'verdict': 'FALSE-POSITIVE'})
                        else:
                            synth.append({'id': name, 'verdict': 'CONFIRMED'} if job == 'reproduce'
                                         else {'id': name, 'verdict': 'CONFIRMED', 'disposition': 'comment'})
                        continue
                    last_protected = is_protected_row(last)
                    has_rev = commit_has_review.get((commit, name), False)
                    is_op = commit_open.get((commit, name), False)
                    feed_target_unv = (
                        target_has_later_unv_repro(cur_pos, name)
                        and (not last or finding_record.settles(last))
                        and not blocker_has_unv_repro_inheriting_open(cur_pos, name))
                    target_needs_early_settle = (
                        held[commit] and eid <= max_valid_eid
                        and (not last or not finding_record.settles(last))
                        and target_has_later_opener_past_max_valid(name, cur_pos, False))
                    if job == 'diff-review':
                        if held[commit]:
                            protects_blocker = (
                                any(unsettled_readable_repro_at(b, cur_pos, name) for b in blockers if held[b])
                                and not target_relies_on_repro(name, cur_pos))
                            same_unsettled_repro = unsettled_readable_repro_at(commit, cur_pos, name)
                            leaks_unv = leaks_settle_to_target_unv_repro(cur_pos, name)
                            defer_settle = leaks_unv and later_safe_settle_at(commit, cur_pos, name)
                            commit_needs_settle = (
                                not defer_settle and (
                                    (is_op and (commit in blockers
                                                or (commit in started_set and not opens_target_review(name))))
                                    or ((not last or not finding_record.settles(last))
                                        and not leaks_unv
                                        and blocker_has_unv_repro_inheriting_open(cur_pos, name))))
                            clear_inherited_fu = last_protected and target_relies_on_repro(name, cur_pos)
                            need_confirm = name not in fixed_confirm_eid_ids and not leaks_unv
                            settle_row = ({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'fixed'}
                                          if name not in fixed_confirm_eid_ids
                                          else {'id': name, 'verdict': 'FALSE-POSITIVE', 'disposition': 'dismissed'})
                            if protects_blocker:
                                synth.append({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'follow-up'})
                            elif same_unsettled_repro:
                                if (has_rev and commit in started_set and not opens_target_review(name)
                                        and not target_relies_on_repro(name, cur_pos)):
                                    synth.append({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'follow-up'})
                                elif commit_needs_settle or target_needs_early_settle or (
                                        clear_inherited_fu and commit not in started_set):
                                    synth.append(settle_row)
                            elif target_needs_early_settle:
                                synth.append(settle_row)
                            elif feed_target_unv and (
                                    (commit not in blockers and commit not in started_set)
                                    or later_settle_after_target_unv(commit, cur_pos, name)):
                                synth.append({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'comment'})
                            elif commit_needs_settle or clear_inherited_fu or need_confirm:
                                synth.append(settle_row)
                        elif ((name not in fixed_confirm_eid_ids or feed_target_unv) and commit not in blockers
                              and (commit not in started_set or opens_target_review(name))):
                            synth.append({'id': name, 'verdict': 'CONFIRMED', 'disposition': 'comment'})
                    else:
                        must_keep_closed = held[commit] and (
                            commit in blockers or (commit in started_set and not opens_target_review(name)))
                        leaks_unv = leaks_settle_to_target_unv_repro(cur_pos, name)
                        defer_settle = leaks_unv and later_safe_settle_at(commit, cur_pos, name)
                        need_settle_unv_blocker = (
                            held[commit] and (not last or not finding_record.settles(last))
                            and not leaks_unv
                            and blocker_has_unv_repro_inheriting_open(cur_pos, name))
                        strip_confirmed_dismissed = (
                            held[commit] and is_confirmed_dismissed(last)
                            and target_has_later_confirmed_repro(name, cur_pos)
                            and not any(unsettled_readable_repro_at(b, cur_pos, name) for b in blockers if held[b])
                            and not (commit in started_set and not opens_target_review(name)
                                     and unsettled_readable_repro_at(commit, cur_pos, name)))
                        can_feed_from_commit = (
                            feed_target_unv and not last_protected
                            and ((commit not in blockers and commit not in started_set)
                                 or later_settle_after_target_unv(commit, cur_pos, name)))
                        if ((must_keep_closed and not defer_settle
                             and (is_op or (has_rev and (not last or not finding_record.settles(last)))))
                                or need_settle_unv_blocker or strip_confirmed_dismissed or target_needs_early_settle):
                            synth.append({'id': name, 'verdict': 'FALSE-POSITIVE'})
                        elif (can_feed_from_commit
                              or ((name not in fixed_confirm_eid_ids)
                                  and not (must_keep_closed and has_rev and not last_protected)
                                  and (commit not in blockers or (opens_target_review(name) and not has_rev)))):
                            synth.append({'id': name, 'verdict': 'CONFIRMED'})
                        else:
                            synth.append({'id': name, 'verdict': 'UNVERIFIED'})
                view_by_eid[eid] = synth
                advance_state(commit, job, synth)

            view_entries = [(eid, commit, job, view_by_eid[eid]) for eid, commit, job, _ in raw_entries]
            ordered_view = [(eid, commit, job, view_by_eid[eid]) for eid, commit, job, _ in ordered_raw]
            view_counts = [held[commit] for _, commit, _, _ in ordered_view]
            ordered_view = [(eid, commit, job, rows) for (eid, commit, job, _), rows in zip(
                ordered_view,
                finding_record.with_dispositions([rows for _, _, _, rows in ordered_view], view_counts))]
            view_confirmed = {*planned, *(row['id'] for _, _, _, record in ordered_view for row in record
                                          if row['verdict'] == 'CONFIRMED' or row['disposition'] == 'fixed')}
            for problem in second_read_problems(view_entries, ordered_view, view_confirmed):
                if problem not in problems:
                    problems.append(problem)
    return problems


def delivered_repair(saved, finding, head):
    """Whether a repair attempt completed with the finding repaired, in a commit that `head` holds."""
    result = saved.get('result') or {}
    return (result.get('status') == 'completed' and (result.get('findings') or {}).get(finding) == 'repaired' and any(
        worker_lifecycle.is_ancestor(str(ROOT), commit, head)  # Only a hash: a name such as HEAD says nothing by now.
        for commit in (result.get('resolved_head') or result.get('head'), (saved.get('accepted') or {}).get('commit'))))


def local_review_problems(binding):
    """Why a review the orchestrator did itself does not count. It counts only where `review_target.py` found no
    reviewer route for its host and the router, asked again now, still finds none: a reviewer it routes, on the same
    host where it can, is the one to launch."""
    host, report = binding.get('host'), binding.get('report')
    if ((binding.get('route') or {}).get('status') != 'no_route' or host not in worker_lifecycle.TOP_LEVEL
            or not isinstance(report, str)):
        return ['review_by: local counts only where review_target.py found no reviewer route for its host; launch the '
                'reviewer it routes and name its attempt in review_by']
    if host not in ROUTED:
        ROUTED[host] = rerouted(host, Path(report).parent)
    return ROUTED[host]


def rerouted(host, reports):
    """What the router, asked now for `host`'s diff-review as `review_target.py` asks it, says of a local review: []
    when it still finds no reviewer, else why the review does not count."""
    silent = [f'review_by: local cannot be judged, the router did not answer within {ROUTE_TIMEOUT} s']
    if silent in ROUTED.values():  # One wait for a router that does not answer, however many hosts ask.
        return silent
    import agent_models
    try:
        route = agent_models.ask_route(ROOT, host, reports, ROUTE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return silent
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return [f'review_by: local cannot be judged, the router failed: {error}']
    found = route.get('result')
    if route['status'] == 'no_route':
        return []
    if route['status'] == 'selection_required':
        return [f"review_by: local, but the router has reviewers for {host} to choose from "
                f"({', '.join(found.get('eligible_candidates') or [])}): follow selection_router with "
                '--assignment for decision-model or --selection for host or skill routing, '
                'then launch the reviewer and name its attempt in review_by']
    where = (f'a {host} native subagent' if found.get('native_dispatch') else
             f"{found.get('target_runtime', 'its runtime')} ({(found.get('settings') or {}).get('model', 'its model')}) "
             f"through {found.get('executor')}")
    return [f'review_by: local, but the router now routes diff-review from {host} to {where}: launch that reviewer '
            'and name its attempt in review_by']


def verdict_problems(slug, key, fm):
    """Each status the review report records must be the one every named worker attempt returned, as collected,
    with its report still saying so. E2E counts only from a worker that did not write the change; run_check logs of
    checks the orchestrator ran count where `review_by: local` shows that no such worker can be launched and none reported
    at that head."""
    saved_attempts = workstream_attempts(slug)
    if key == 'review_by':
        binding_path = ISSUES / slug / 'reports' / 'review.json'
        binding = json.loads(binding_path.read_text()) if binding_path.is_file() else {}
        problems = review_by_problems(fm, saved_attempts, binding)
        if problems or fm.get('review_by') == 'local':
            return problems
    attempts = {saved["attempt"]: saved for saved in saved_attempts if saved.get("result")}
    own = fm.get('review_by') == 'local' and not any(
        saved.get('job') in run_criteria.JUDGES and saved['result'].get('head') == fm.get('e2e_head')
        for saved in attempts.values())
    problems = []
    for name in fm[key] if isinstance(fm[key], list) else [str(fm[key]).strip()]:
        saved = attempts.get(name)
        if saved is None and key == "e2e_by":
            ran = check_run_problems([name], str(fm.get("e2e_head") or ""))
            problems += ran if ran or own else [
                f"e2e_by: {name} is the orchestrator's own run: have an e2e-gate or diff-review worker confirm it at the "
                'head, and name that attempt']
        elif saved is None:
            problems.append(f"{key}: {name} names no collected worker attempt")
        elif saved["result"]["status"] != "completed":
            problems.append(f"{key}: {name} returned {saved['result']['status']}")
        elif key == 'e2e_by' and saved.get('job') not in run_criteria.JUDGES:
            problems.append(f"e2e_by: {name} is a {saved.get('job')} attempt: name an e2e-gate or diff-review one")
        elif key == 'e2e_by' and saved['result'].get('head') != fm.get('e2e_head'):
            problems.append(f"e2e_by: {name} was collected at {saved['result'].get('head')}, not e2e_head {fm.get('e2e_head')}")
        else:
            problems += returned_verdict_problems(key, name, saved, fm)
    if key == 'review_by' and not problems:
        problems = chain_problems(slug, fm)
    return problems


def returned_verdict_problems(key, name, saved, fm):
    returned = saved["result"].get("verdict") or {}
    report = Path(saved["result"]["report"])
    now = worker_lifecycle.report_verdict(report) if report.is_file() else {}
    problems = []
    for field, required in VERDICTS[key].items():
        wanted = required or str(fm.get(field) or "")
        value = returned.get(field, "missing")
        if value != wanted:
            problems.append(f"{key}: {name} returned {field}: {value}, not {wanted}")
        elif now.get(field, "missing") != value:
            problems.append(f"{key}: {name} report now says {field}: {now.get(field, 'missing')}, not {value}")
    return problems


def check_run_problems(logs, head):
    """E2E the orchestrator ran itself: each named run_check log passed, at the recorded E2E head."""
    problems = []
    for log in logs:
        summary = Path(f"{log}.summary.json")
        try:
            ran = json.loads(summary.read_text()) if Path(log).is_absolute() else None
        except (OSError, ValueError):
            ran = None
        if not isinstance(ran, dict):
            problems.append(f"e2e_by: {log} names no collected worker attempt or check run")
        elif ran.get("exit_code") != 0:
            problems.append(f"e2e_by: {log} exited {ran.get('exit_code')}")
        elif ran.get("head") != head:
            problems.append(f"e2e_by: {log} ran at {ran.get('head') or 'no commit'}, not {head}")
    return problems


def unblocked(tickets, name, known):
    """Whether the ticket's blockers let it start: each done, and one of another workstream also integrated. `known`
    keeps each integration verdict for the caller's pass over the board: it depends only on the two workstreams."""
    blockers = tickets[name].get("blocked_by", [])
    if not all(tickets[d]["status"] in TERMINAL for d in blockers):
        return False
    for dependency in blockers:
        pair = (spec_of(dependency), spec_of(name))
        if pair not in known:
            known[pair] = integrated(tickets, name, dependency)
        if not known[pair]:
            return False
    return True


def live_cap():
    """The positive live cap from MAX_LIVE, or the default; refuse an invalid setting."""
    value = os.environ.get('MAX_LIVE', MAX_LIVE)
    try:
        cap = int(value)
        if cap >= 1:
            return cap
    except ValueError:
        pass
    raise ValueError(f'MAX_LIVE must be a positive integer, got {value!r}')


def research_ticket(name, *, cutting=None):
    slug = spec_of(name)
    try:
        return run_control.research(ISSUES/slug, [name], cutting=cutting)
    except (OSError, ValueError) as error:
        sys.exit(f'{name}: {error}')


def ready(tickets, slug=None, max_live=MAX_LIVE):
    return _ready(tickets, slug, max_live, research_ticket)


def ungated_ready(tickets, slug=None, max_live=MAX_LIVE):
    return _ready(tickets, slug, max_live, None)


def _ready(tickets, slug, max_live, evaluate):
    live = [fm for fm in tickets.values() if fm["status"] in LIVE]
    busy_areas = {a for fm in live for a in fm.get("touches", [])}
    out, known = [], {}
    order = sorted(tickets, key=lambda n: (PRIORITY.index(n.split("/")[0]) if n.split("/")[0] in PRIORITY else 99, n))
    for name in order:
        if len(live) + len(out) >= max_live:
            break
        fm = tickets[name]
        if fm["status"] != "ready" or (slug and spec_of(name) != slug):
            continue
        if not unblocked(tickets, name, known):
            continue
        if busy_areas & set(fm.get("touches", [])):
            continue
        if evaluate:
            try:
                evaluate(name)
            except SystemExit as error:
                print(error, file=sys.stderr)
                continue
        branch = ticket_branch(spec_of(name), Path(fm["path"]))
        out.append({**fm, "branch": branch, "worktree": f".worktrees/{branch.replace('/', '--', 1)}"})
        busy_areas |= set(fm.get("touches", []))
    return out


def spec_devices(tickets, spec):
    """E2E runs once per spec, so a spec's run needs the union of its tickets' devices."""
    return {d for fm in tickets.values() if spec_of(fm["ticket"]) == spec for d in fm.get("devices", [])}


def can_verify(tickets, name):
    """A device is held only for the duration of a spec's `verifying` stage."""
    want = spec_devices(tickets, spec_of(name))
    held = {d: t for t, fm in tickets.items() if fm["status"] == "verifying" and spec_of(t) != spec_of(name)
            for d in spec_devices(tickets, spec_of(t))}
    clash = {d: held[d] for d in want & held.keys()}
    if clash:
        print(f"{name}: wait, {', '.join(f'{d} held by {t}' for d, t in sorted(clash.items()))}")
        return False
    print(f"{name}: devices free ({', '.join(sorted(want)) or 'none needed'})")
    return True


def report_problems(text):
    """The structural half of the Implementer exit criterion: what a report must carry before anyone reads it."""
    problems = []
    if not re.search(r"^base:\s*`?[0-9a-f]{40}`?", text, re.M):
        problems.append("no `base: <40-hex sha>` line")
    if "## Implemented" not in text:
        problems.append("no `## Implemented` section")
    if not re.search(r"- \[[ x]\]", text):
        problems.append("no ticket checkbox accounted for")
    return problems


def report_branch(slug, nn, text):
    """(branch, recorded): the branch a ticket report's header names under `branch:`, else <slug>/<its ticket file's
    stem without NN->."""
    header = text.split("\n## ", 1)[0]
    recorded = re.search(r"^branch:\s*`?([^\s`]+)`?\s*$", header, re.M)
    if recorded:
        return recorded.group(1), True
    return ticket_branch(slug, next((ISSUES / slug / "issues").glob(f"{nn}-*.md"), Path(f"{nn}-ticket.md"))), False


def ticket_branch(slug, path):
    """A delegated ticket's branch: <slug>/<its ticket file's stem without NN->; its worktree turns the / into --, which
    title words never hold, so two workstreams never share one."""
    return f"{slug}/{path.stem.partition('-')[2] or path.stem}"


OBSERVERS = ("code", "agent", "user")
CANNOT_FAIL = {"true", ":", "echo"}  # Commands that succeed whatever they are given.
EXACT_SUCCESS = (["true"], [":"], ["exit", "0"], ["return", "0"])  # The only steps recognized in unquoted text.


def always_succeeds(tokens, strict=False):
    """Whether a command, split into words, is one that cannot fail. `strict` recognizes only the exact
    steps of EXACT_SUCCESS, for text that may be prose; otherwise also `echo ...` and a `printf` whose words hold no `%`
    conversion (`printf '%d' nope` fails)."""
    if strict:
        return tokens in EXACT_SUCCESS
    return bool(tokens) and (tokens[0] in CANNOT_FAIL or tokens in EXACT_SUCCESS[2:]
                             or (tokens[0] == "printf" and not any("%" in word for word in tokens[1:])))


def masked_failure(command, strict=False):
    """Why `command` cannot signal failure, or None when it can, or when its shell syntax is too involved to say.
    Follow both success and failure through simple POSIX lists. Unknown commands can do either. `strict` is for
    unquoted text, which prose may be."""
    try:
        tokens = list(acceptance_freeze.shell_tokens(command))
    except ValueError:
        return None
    if tokens[-1:] == [(";", True)]:
        tokens.pop()
    steps, operators = [[]], []
    for token, operator in tokens:
        if not operator:
            steps[-1].append(token)
        elif token in ("||", "&&", ";", "|"):
            operators.append(token)
            steps.append([])
        else:
            return None
    if not all(steps):
        return None
    if any(step[0] in ("set", "trap", "eval", "exec") for step in steps):
        return None
    statuses, exited, masked = {True}, set(), None
    join = ";"
    for i, step in enumerate(steps):
        after = operators[i] if i < len(operators) else None
        if after == "|":
            continue  # In POSIX shell the last command supplies the pipeline's status.
        in_pipeline = i > 0 and operators[i - 1] == "|"
        eligible = statuses & ({"&&": {True}, "||": {False}}.get(join, {False, True}))
        if eligible:
            explicit_exit = step[0] == "exit" and len(step) == 2 and re.fullmatch(r"[0-9]{1,3}", step[1])
            if explicit_exit:
                possible = {int(step[1]) % 256 == 0}
            else:
                possible = ({True} if always_succeeds(step, strict) else {False} if step == ["false"] else {True, False})
            if possible == {True} and (False in eligible or in_pipeline):
                masked = ("|" if in_pipeline else join, ' '.join(step))
            statuses -= eligible
            if (explicit_exit or step == ["return", "0"]) and not in_pipeline:
                exited |= possible
            else:
                statuses |= possible
        join = after
    if statuses | exited != {True}:
        return None
    if masked:
        return f"`{command}` masks failure with `{masked[0]} {masked[1]}`"
    return f"`{command}` cannot signal failure"


def lint(tickets):
    """One finding per criterion with no known observer or a blank or always-successful code check, as
    (ticket, text). Reads the tickets' text only; no ticket command runs."""
    found = []
    for name, fm in sorted(tickets.items()):
        section = check_receipts.acceptance_section((ROOT / fm["path"]).read_text())
        for number, item in enumerate(check_receipts.acceptance_items(section or ""), 1):
            verify = re.search(r"^\s*Verify \(([^)\n]*)\):[ \t]*(.*)$", item, re.M)
            if not verify:
                found.append((name, f"criterion {number}: no `Verify (code|agent|user):` line"))
            elif verify[1] not in OBSERVERS:
                found.append((name, f"criterion {number}: unknown observer {verify[1]!r}; use one of {', '.join(OBSERVERS)}"))
            elif verify[1] == "code" and not verify[2].strip():
                found.append((name, f"criterion {number}: blank Verify (code)"))
            elif verify[1] == "code":
                command = re.search(r"`([^`\n]+)`", verify[2])
                reason = masked_failure(command[1].strip()) if command else masked_failure(verify[2].strip(), strict=True)
                if reason:
                    found.append((name, f"criterion {number}: {reason}"))
    return found


def accept(tickets, name, accept_unclaimed=None):
    """Accept local report and branch evidence, withdrawing earlier local acceptance on failure."""
    run_control.require_active(ISSUES / spec_of(name) / 'autopilot.md')
    fm = tickets[name]
    with state_files.locked(ROOT / fm["path"]):
        snapshot, fm = read_ticket(fm)
    fields, matched = verify(fm, accept_unclaimed)
    if fields is not None:
        publish_acceptance(fm, snapshot, fields, matched)
        print(f"{name}: report and branch carry the evidence; judge the content now")
        return True
    withdrawn = {"accepted": None, "accepted_report": None} if fm.get("accepted") else {}
    if fm.get("status") == "done" and not accepted({**fm, **withdrawn}):
        withdrawn.update(status="blocked", blocker="its acceptance failed again; restore the evidence, then --accept it")
    if withdrawn:
        publish_acceptance(fm, snapshot, withdrawn)
    return False


def publish_acceptance(fm, snapshot, fields, matched=None):
    """Commit acceptance against the ticket the checks used, while the managed run is active."""
    name = fm["ticket"]
    card = ISSUES / spec_of(name) / 'autopilot.md'
    state = card.parent / 'reports/workers.sqlite'
    connection = closing(worker_lifecycle.connect(state)) if matched else nullcontext()
    with connection as db:
        if db is not None:
            db.execute('BEGIN IMMEDIATE')
        with run_control.active_guard(card), state_files.locked(ROOT / fm["path"]):
            text, current = read_ticket(fm)
            if text != snapshot:
                sys.exit(f"{name}: ticket changed during --accept; reload and retry")
            if fields.get('accepted') or fields.get('delivered_by'):
                try:
                    research_ticket(name)
                    if matched:
                        attempt, reason = matched
                        saved = worker_lifecycle.get(db, attempt)
                        if (saved['result'].get('report_sha256') != fields['accepted_report'] or saved.get('declined')
                                or commit_of(saved['result']['head']) != fields['accepted']):
                            sys.exit(f'{attempt}: collected report changed during --accept; reload and retry')
                        dispatch_state.recheck_research(card, saved)
                        if reason:
                            worker_lifecycle.audit_unclaimed(db, saved, reason)
                            worker_lifecycle.save(db, saved)
                            db.commit()
                except (SystemExit, ValueError) as error:
                    if current.get('accepted') or current.get('delivered_by'):
                        reset = dict(accepted=None, accepted_report=None, delivered_by=None)
                        if current['status'] == 'done':
                            reset.update(status='blocked', blocker='Restore research and reaccept')
                        write_fields(current, reset, text)
                    sys.exit(str(error))
            write_fields(current, fields, text)


def verify(fm, accept_unclaimed):
    """Return the accepted report and branch fields when the evidence and measurements pass."""
    name = fm["ticket"]
    slug, nn = name.split("/")
    report = ISSUES / slug / "reports" / f"{nn}.md"
    if not report.exists():
        print(f"{name}: no report at {report}", file=sys.stderr)
        return None, None
    text = report.read_text()
    problems = report_problems(text)
    base = re.search(r"^base:\s*`?([0-9a-f]{40})", text, re.M)
    branch, recorded = report_branch(slug, nn, text)
    ref = branch_ref(branch)
    if base and ref is None:
        problems.append(f"branch {branch} is not an existing branch" if recorded else
                        f"branch {branch}, the board's name for this ticket, does not exist; name the ticket branch so, "
                        "or record its branch as `branch: <name>` in the report's first lines")
    elif base:
        # The commits only the branch has, then those only base has: base is an ancestor when it has none.
        count = subprocess.run(["git", "-C", str(ROOT), "rev-list", "--left-right", "--count",
                                f"{ref}...{base.group(1)}"], capture_output=True, text=True)
        past, behind = map(int, count.stdout.split()) if count.returncode == 0 else (0, 0)
        if count.returncode != 0:
            problems.append(f"branch {branch} or base not found: {count.stderr.strip()}")
        elif behind:
            problems.append(f"base is not an ancestor of {branch}")
        elif past == 0:
            problems.append(f"no commit past base on {branch}")
        elif recorded and not listed_commit_on(text, base.group(1), ref):
            problems.append(f"no listed commit under ## Implemented is past base on {branch}")
    notes, matched = [], None
    head = commit_of(ref) if not problems else None
    if not problems:
        problems, matched = returned_problems(slug, report, head, branch,
            delegated=ref != branch_ref(workstream_branch(slug)), accept_unclaimed=accept_unclaimed,
            ticket=ROOT / fm['path'], base=base.group(1))
    if not problems:
        problems, notes = measurement_results(fm, ref, head, text)
    if not problems and (head is None or head != commit_of(ref)):
        problems.append(f'branch {branch} changed during acceptance')
    for p in problems:
        print(f"{name}: {p}", file=sys.stderr)
    if problems:
        return None, None
    for note in notes:
        print(f"{name}: {note}")
    return {"accepted": head, "accepted_report": report_digest(report)}, matched


def workstream_attempts(slug):
    """The worker attempts the workstream's lifecycle state holds, collected or not; none without a state."""
    state = ISSUES / slug / "reports" / "workers.sqlite"
    if not state.is_file():
        return []
    db = sqlite3.connect(f"{state.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    try:
        return worker_lifecycle.attempts(db)
    finally:
        db.close()


def report_digest(report):
    """The sha256 of a report's bytes, or None when it is gone."""
    return hashlib.sha256(report.read_bytes()).hexdigest() if report.is_file() else None


def returned_problems(slug, report, head, branch, delegated, accept_unclaimed, ticket, base):
    """A delegated ticket's report, and any report a worker returned, must be one a collected worker attempt of the
    workstream returned completed, unchanged since and at the ticket head: the orchestrator judges a worker's evidence,
    it never writes it."""
    collected = [saved for saved in workstream_attempts(slug) if saved.get("result")]
    # A worker's report may be collected as an immutable snapshot: its content, not its path, vouches for the report.
    digest = report_digest(report)
    returned = [saved for saved in collected if saved["result"].get("report_sha256") == digest]
    shown = report.relative_to(ROOT) if report.is_relative_to(ROOT) else report
    if not returned:
        here = [saved for saved in collected if Path(saved["result"].get("report", "")).resolve() == report.resolve()]
        if here:
            return [f"{shown} changed after {here[-1]['attempt']} returned it"], None
        return ([f"no collected worker attempt returned {shown}"] if delegated else []), None
    completed = [saved for saved in returned if saved["result"]["status"] == "completed"]
    if not completed:
        return [f"{returned[-1]['attempt']} returned {returned[-1]['result']['status']}, not a completed ticket"], None
    same_head = [saved for saved in completed if re.fullmatch("[0-9a-f]{7,40}", saved["result"]["head"])
                 and commit_of(saved["result"]["head"]) == head]
    if not same_head:
        return [f"{completed[-1]['attempt']} returned its report at {completed[-1]['result']['head']}, not at "
                f"{branch} head {head}"], None
    managed = [saved for saved in same_head if saved['result'].get('checks_collected_ns')]
    if managed:
        checked = [(saved, check_receipts.problems(saved, head, ticket=ticket, base=base)) for saved in managed]
        same_head = [saved for saved, missing in checked if not missing]
        if not same_head:
            saved, missing = checked[-1]
            return [f"{saved['attempt']}: {problem}" for problem in missing], None
    for saved in reversed(same_head):
        if not worker_lifecycle.unclaimed_launch(saved):
            return [], (saved['attempt'], None) if saved.get('dispatch_assignment') else None
    attempt = same_head[-1]['attempt']
    if accept_unclaimed:
        return [], (attempt, accept_unclaimed)
    return [f'{attempt}: unclaimed-launch; accept with --accept-unclaimed <reason>'], None


def measurement_results(fm, ref, head, report):
    """Run the workstream's standing measurements at the ticket head, `head` of `ref`; (problems, notes on what the
    ticket's `allows` excused).

    A ticket may not change what measures a metric (its entry's `paths`) nor make a metric worse than its baseline,
    unless its `allows` covers that metric.
    """
    slug = spec_of(fm["ticket"])
    path = ISSUES / slug / "measurements.json"
    if not path.is_file():
        return [], []
    try:
        entries = read_measurements(path)
    except ValueError as error:
        return [f"measurements.json is unusable: {error}"], []
    branch = ref.removeprefix("refs/heads/")
    checkout = checkout_of(ref)
    if checkout is None:
        return [f"branch {branch} is checked out in no worktree; its head cannot be measured"], []
    problem = not_the_head(branch, checkout)
    if problem:
        return [problem], []
    problem = allowance_problem(fm, slug)
    if problem:
        return [problem], []
    allowed = allowance_pairs(str(fm["allows"])) if "allows" in fm else {}
    problems, notes = tool_changes(fm, entries, allowed, ref, head, report)
    if problems:
        return problems, notes
    try:
        evidence = evidence_dir(slug, fm["ticket"].split("/")[1], head)
    except OSError as error:
        return [f"cannot keep the measurement evidence: {error}"], []
    for number, entry in enumerate(entries, 1):
        blockers = (ISSUES / slug / "reports" / "blockers.json", str(fm.get("worker") or fm["ticket"]))
        value, text = measure(entry, checkout, evidence / f"{number}.log", blockers)
        problem = not_the_head(branch, checkout, after=True)
        if problem:
            problems.append(problem)
            break
        label = f"measurement {entry['name']!r}: {entry['metric']}"
        if value is None:
            problems.append(f"{label} {text}; baseline {entry['baseline']}")
            continue
        sign = 1 if entry["direction"] == "higher" else -1
        if sign * value < sign * entry["baseline"]:
            worse = f"{label} is {text}, worse than baseline {entry['baseline']}"
            bound = finite_number(allowed.get(entry["metric"], "tool"))
            if bound is None:
                problems.append(f"{worse} ({entry['direction']} is better)")
            elif sign * value < sign * bound:
                problems.append(f"{worse} and past the bound {allowed[entry['metric']]} that ledger row "
                                f"{fm['allows_source']} allows")
            else:
                notes.append(f"{worse}; allowed {'down' if sign > 0 else 'up'} to {allowed[entry['metric']]} "
                             f"by ledger row {fm['allows_source']}")
    return problems, notes


def tool_changes(fm, entries, allowed, ref, head, report):
    """(problems, notes) for tickets that changed files an entry lists in `paths`.

    A delegated ticket is compared with the merge-base with its workstream branch (main when the workstream has
    none): that excludes the workstream's own commits under a ticket rebased onto it, and a builder cannot hide an edit by moving `base:`. A
    stacked ticket changed a file only when it also differs from each dependency head its head contains, so a
    dependency's own change waits for that ticket's own acceptance. A ticket on the workstream branch itself (inline) is
    compared from the `start:` recorded when it moved into implementing, which the workstream branch must contain, with
    a commit the report lists past it. Only `allows: <metric> tool` with its ledger citation excuses an entry; the
    file names go in the problem or note.
    """
    slug = spec_of(fm["ticket"])
    workstream = branch_ref(workstream_branch(slug)) or "refs/heads/main"
    start = str(fm.get("start") or "")
    fix = f"record the workstream branch commit it started from with --set {fm['ticket']} start=<sha>"
    if ref == workstream and not start:
        return [f"an inline ticket is compared from its start:, and it has none; {fix}"], []
    if ref == workstream and not (re.fullmatch("[0-9a-f]{40}", start) and subprocess.run(
            ["git", "-C", str(ROOT), "merge-base", "--is-ancestor", start, ref], capture_output=True).returncode == 0):
        return [f"start: {start} is not an ancestor of {ref.removeprefix('refs/heads/')}; delete that line from the "
                f"ticket, then {fix}"], []
    if ref == workstream and not listed_commit_on(report, start, ref):
        return [f"no commit listed under ## Implemented is past start: {start} on {ref.removeprefix('refs/heads/')}; "
                "a start recorded after the ticket's commits would hide them"], []
    if ref != workstream:
        fork = subprocess.run(["git", "-C", str(ROOT), "merge-base", workstream, ref], capture_output=True, text=True)
        if fork.returncode:
            return [f"no workstream branch ({workstream_branch(slug)}) or main exists to compare "
                    f"{ref.removeprefix('refs/heads/')} with"], []
        start = fork.stdout.strip()
    changed = changed_files(start, ref)
    if ref != workstream:
        for dependency in dependency_heads(fm, ref, head, start):
            changed &= changed_files(dependency, ref)
    problems, notes = [], []
    for entry in entries:
        touched = sorted({f for f in changed for p in entry.get("paths", []) if f == p or f.startswith(p + "/")})
        label = f"measurement {entry['name']!r}"
        if touched and allowed.get(entry["metric"]) == "tool":
            notes.append(f"{label}: tool change ({', '.join(touched)}) allowed by ledger row {fm['allows_source']}")
        elif touched:
            problems.append(f"{label}: the ticket changed what measures {entry['metric']} ({', '.join(touched)}); "
                            f"that needs allows: {entry['metric']} tool citing a ledger row")
    return problems, notes


def changed_files(start, ref):
    """Paths whose content differs between start and ref; a rename counts as both of its paths."""
    return set(subprocess.run(["git", "-C", str(ROOT), "diff", "--name-only", "--no-renames", "-z", start, ref],
                              capture_output=True, text=True, check=True).stdout.split("\0"))


def dependency_heads(fm, ref, own, fork):
    """The branch heads of the ticket's same-workstream `blocked_by` tickets that ref contains and is not (its head is
    `own`), and that its fork with the workstream branch does not contain: a stacked ticket forks from them. Each branch
    is the one its report names, else <slug>/<its ticket file's stem without NN->."""
    slug = spec_of(fm["ticket"])
    heads = []
    for dependency in fm.get("blocked_by", []):
        if spec_of(dependency) != slug:
            continue
        nn = dependency.split("/")[1]
        report = ISSUES / slug / "reports" / f"{nn}.md"
        head = branch_ref(report_branch(slug, nn, report.read_text() if report.is_file() else "")[0])
        commit = head and branch_head(head)
        if commit and commit != own and all(subprocess.run(
                ["git", "-C", str(ROOT), "merge-base", "--is-ancestor", *pair], capture_output=True).returncode == want
                                            for pair, want in (((commit, ref), 0), ((commit, fork), 1))):
            heads.append(commit)
    return heads


def evidence_dir(slug, ticket_number, head):
    """A new `reports/evidence/<NN>/accept-<N>/<head>/` directory, as the evidence contract lays it out."""
    attempts = ISSUES / slug / "reports" / "evidence" / ticket_number
    path = attempts / f"accept-{len(list(attempts.glob('accept-*'))) + 1}" / head
    path.mkdir(parents=True)
    return path


def measure(entry, checkout, log, blockers=None):
    """Run one measurement command in checkout through the bounded runner, which keeps both streams in log and,
    when the command fails, records it in the workstream's blockers file (blockers: its path and the worker thread;
    a caller with no workstream passes none).

    (number, text as printed), or (None, why it has no value).
    """
    timeout = entry.get("timeout_seconds", MEASURE_TIMEOUT)
    runner = Path(__file__).resolve().with_name("run_check.py")
    try:
        run = subprocess.run([sys.executable, "-B", str(runner), "--timeout", str(timeout), "--log", str(log),
                              *(["--blockers", str(blockers[0]), "--kind", "measurement", "--thread", blockers[1]]
                                if blockers else []),
                              "--", "sh", "-c", entry["command"]],
                             cwd=checkout, capture_output=True, text=True)
        summary = json.loads(run.stdout)
    except (OSError, ValueError) as error:
        return None, f"has no value (the check runner failed: {error}; log {log})"
    if summary["timed_out"]:
        return None, f"has no value (its command timed out after {timeout:g} s; log {log})"
    if summary["exit_code"]:
        return None, f"has no value (its command exited {summary['exit_code']}; log {log})"
    lines = [l.split() for l in log.read_bytes().decode(errors="replace").splitlines()
             if l.split()[:1] == [entry["metric"]]]
    if not lines:
        return None, f"has no value (no `{entry['metric']} <number>` line in its output; log {log})"
    if len(lines) > 1:
        return None, f"has no single value (printed on {len(lines)} lines; log {log})"
    value = finite_number(lines[0][1]) if len(lines[0]) == 2 else None
    return (value, lines[0][1]) if value is not None else (
        None, f"is {' '.join(lines[0][1:])!r} (not a number; log {log})")


def allowance_problem(fm, slug):
    """Why the ticket's `allows` cannot excuse a regression, else None; it needs a ledger row as its source."""
    if "allows" not in fm:
        return None
    ledger = f".scratch/{slug}/ledger.md"
    if not fm.get("allows_source"):
        return f"allows: {fm['allows']} needs allows_source naming a row of {ledger}"
    if not ledger_row(slug, str(fm["allows_source"])):
        return f"allows_source {fm['allows_source']} is not a row of {ledger}"
    try:
        requested = allowance_pairs(str(fm["allows"]))
    except ValueError as error:
        return f"allows {fm['allows']!r} {error}"

    import research_pack
    rows = research_pack.ledger((ISSUES / slug / 'ledger.md').read_text())
    key = str(fm['allows_source'])
    row = rows.get(key, {})
    prefix = f"Allow {fm['ticket']} "
    choice = row.get('choice', '')
    if (row.get('kind') != 'decision' or row['source']['actor'] != 'user'
            or not row['source'].items() <= row['adjudication'].items()
            or set(row['evidence_ids']) != set(row['adjudication']['evidence_ids'])
            or any(key in (r.get('supersedes'), r.get('reopens')) for r in rows.values())
            or not run_control.approved_allowance(ISSUES / slug / 'autopilot.md', row)
            or not choice.startswith(prefix)
            or not {f'{k} {v}' for k,v in requested.items()} <= {p.strip() for p in choice[len(prefix):].split(',')}):
        return f'allows_source {key} needs an owner decision for this ticket and exact allowances'


def allowance_pairs(text):
    """{metric: bound or "tool"} from `allows: <metric> <bound or tool>[, ...]`; ValueError says what is wrong."""
    pairs = {}
    for pair in text.split(","):
        words = pair.split()
        if len(words) != 2 or (words[1] != "tool" and finite_number(words[1]) is None):
            raise ValueError("must read `<metric> <number>` or `<metric> tool`")
        if words[0] in pairs:
            raise ValueError(f"names {words[0]} more than once")
        pairs[words[0]] = words[1]
    return pairs


def ledger_row(slug, row):
    """Whether row, such as U3, opens a table row of the workstream's ledger: `| U3 (user) | ...`."""
    ledger = ISSUES / slug / "ledger.md"
    return bool(re.fullmatch(r"[A-Za-z]+[0-9]+", row) and ledger.is_file()
                and re.search(rf"^\|\s*{row}(?=[\s(|])", ledger.read_text(), re.M))


def read_measurements(path):
    """The entries of a measurements.json; ValueError says why the file cannot gate anything."""
    try:
        entries = json.loads(path.read_text())
    except json.JSONDecodeError:
        raise ValueError("not valid JSON") from None
    if not isinstance(entries, list):
        raise ValueError("not a JSON array of entries")
    for number, entry in enumerate(entries, 1):
        if not (isinstance(entry, dict)
                and all(isinstance(entry.get(key), str) and entry[key] for key in ("name", "command", "metric"))
                and entry["metric"].split() == [entry["metric"]]
                and isinstance(entry.get("baseline"), (int, float)) and not isinstance(entry["baseline"], bool)
                and math.isfinite(entry["baseline"]) and entry.get("direction") in ("higher", "lower")):
            raise ValueError(f"entry {number} needs a name, command, metric without spaces, "
                             "numeric baseline and a direction of higher or lower")
        if "," in entry["metric"]:
            raise ValueError(f"entry {number} needs a metric without a comma, which separates the pairs of allows:")
        timeout = entry.get("timeout_seconds", 1)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout < math.inf:
            raise ValueError(f"entry {number} needs timeout_seconds to be a positive number")
        paths = entry.get("paths", [])
        if not isinstance(paths, list) or not all(
                isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/")
                and posixpath.normpath(p) != "." for p in paths):
            raise ValueError(f"entry {number} needs paths to be a list of relative paths inside the project")
        entry["paths"] = [posixpath.normpath(p) for p in paths]  # git's spelling, so a path can match
    return entries


def finite_number(text):
    """text as a float when it reads as a finite number, else None."""
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def not_the_head(branch, checkout, after=False):
    """Why the checkout is not exactly the branch head, else None; `after` is a check made once a measurement ran."""
    try:
        changed = uncommitted(checkout)
    except ValueError as error:
        return f"branch {branch} has a worktree whose git status cannot be read: {error}"
    if changed and after:
        return (f"a measurement left uncommitted changes in branch {branch} ({', '.join(changed)}); "
                "declare its outputs in .gitignore")
    if changed:
        return (f"branch {branch} has uncommitted changes ({', '.join(changed)}); "
                "a measurement of it would not be of the ticket head")


def uncommitted(checkout):
    """Sorted paths with tracked changes, staged or not, or untracked and not ignored, in a checkout.

    ValueError carries git's message when the status cannot be read.
    """
    status = subprocess.run(["git", "-C", checkout, "status", "--porcelain", "--untracked-files=all"],
                            capture_output=True, text=True)
    if status.returncode:
        raise ValueError(status.stderr.strip())
    return sorted(line[3:] for line in status.stdout.splitlines())


def commit_of(rev):
    """The 40-hex commit rev names, else None."""
    named = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", "--end-of-options",
                            f"{rev}^{{commit}}"], capture_output=True, text=True)
    return named.stdout.strip() if named.returncode == 0 else None


def checkout_of(ref):
    """The worktree, the main checkout included, that has ref checked out, else None."""
    listing = subprocess.run(["git", "-C", str(ROOT), "worktree", "list", "--porcelain"],
                             capture_output=True, text=True).stdout
    for block in listing.split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines())
        if fields.get("branch") == ref:
            return fields["worktree"]


def listed_commit_on(text, base, ref):
    """A recorded branch can be shared, so a `Commit:` line of the report must name a commit on it past base."""
    implemented = text.split("## Implemented", 1)[-1].split("\n## ", 1)[0]
    lines = re.findall(r"^\s*(?:- )?Commits?:(.*)$", implemented, re.M)
    for sha in re.findall(r"\b[0-9a-f]{7,40}\b", " ".join(lines)):
        full = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"],
                              capture_output=True, text=True).stdout.strip()
        if full and not full.startswith(base) and all(
                subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", a, b]).returncode == 0
                for a, b in ((base, full), (full, ref))):
            return True
    return False


def unproven(urls):
    """Why each URL does not deliver a ticket: gh reports the PR not merged or the CI run not successful, or cannot
    read it; none when all hold."""
    problems = []
    for url in urls:
        run = RUN_URL.fullmatch(str(url))
        if not (run or PR_URL.fullmatch(str(url))):  # Never handed to gh: a number or a flag means something else there.
            problems.append(f"{url} is not a pull request's or a CI run's URL")
            continue
        command = (["gh", "run", "view", run[2], "-R", run[1], "--json", "status,conclusion"] if run
                   else ["gh", "pr", "view", url, "--json", "state,mergeCommit"])
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=60)
            found = json.loads(result.stdout) if result.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired, ValueError) as error:
            result, found = None, str(error)
        if not isinstance(found, dict):
            reason = found if isinstance(found, str) else (result.stderr or result.stdout).strip()
            problems.append(f"gh cannot read {url}: {reason}")
        elif run and (found.get("status"), found.get("conclusion")) != ("completed", "success"):
            ended = f" ({found['conclusion']})" if found.get("conclusion") else ""
            problems.append(f"{url} is {found.get('status')}{ended}, not a successful run")
        elif not run and found.get("state") != "MERGED":
            problems.append(f"{url} is {found.get('state')}, not merged")
        elif not run and not (found.get("mergeCommit") or {}).get("oid"):
            problems.append(f"{url} names no merge commit")
    return problems


def accept_delivered(tickets, name, urls):
    """Accept a ticket by the PRs and CI runs that deliver it, when gh reports each PR merged and each run successful;
    record them as `delivered_by`."""
    fm = tickets[name]
    with state_files.locked(ROOT / fm["path"]):
        snapshot, fm = read_ticket(fm)
    problems = unproven(urls)
    for problem in problems:
        print(f"{name}: {problem}", file=sys.stderr)
    if problems:
        return False
    publish_acceptance(fm, snapshot, {"delivered_by": f"[{', '.join(urls)}]"})
    print(f"{name}: delivered by merged or successful {', '.join(urls)}; judge the content now")
    return True


def new_ticket(slug, title, blocked_by, touches):
    """Write the workstream's next numbered ticket from the local ticket template, under the board's lock; its path.
    Exits, writing nothing, when the board with it would fail its check."""
    issues = ISSUES / slug / "issues"
    issues.mkdir(parents=True, exist_ok=True)
    with state_files.locked(ISSUES / ".new-ticket"):  # One lock for the whole board: its check spans workstreams.
        tickets = load_whole()  # Read under the lock: a parallel call wrote its ticket before letting go of it.
        nn = f"{max((int(t.split('/')[1]) for t in tickets if spec_of(t) == slug), default=0) + 1:02}"
        words = title_rules.title_words(title)
        path = issues / f"{nn}-{words}.md"
        taken = next((p for p in issues.glob(f"*-{words}.md") if p != path and p.stem.split("-", 1)[1] == words), None)
        if taken:  # The title words name the ticket's branch and worktree: two tickets would share them.
            print(f"--new wrote nothing: ticket {slug}/{taken.stem.split('-', 1)[0]} already has the title words "
                  f"{words}, which name its branch {slug}/{words}; reword the title", file=sys.stderr)
            sys.exit(2)
        fields = {"ticket": f"{slug}/{nn}", "status": "ready", "blocked_by": blocked_by, "touches": touches,
                  "devices": [], "needs": [], "skills": [], "path": str(path.relative_to(ROOT))}
        if not check({**tickets, fields["ticket"]: fields}):
            print("--new wrote nothing: the board with this ticket fails its check; fix what it names, then run it "
                  "again", file=sys.stderr)
            sys.exit(2)
        if not path.exists():
            research_ticket(fields['ticket'], cutting=blocked_by)
        block = TEMPLATE.read_text().split("```markdown\n", 1)[1].rsplit("```", 1)[0]
        body = block.split("\n---\n", 1)[1].replace("<slug>", slug)
        body = re.sub(r"^# NN: .*$", lambda _: f"# {nn}: {title}", body, count=1, flags=re.M)
        try:
            stream = path.open("x")
        except FileExistsError:
            print(f"--new wrote nothing: {path} is taken by a file that is no ticket on the board; rename or remove "
                  "it, then run it again", file=sys.stderr)
            sys.exit(2)
        with stream:
            stream.write("\n".join(["---", f"ticket: {slug}/{nn}", "status: ready",
                                    f"blocked_by: [{', '.join(blocked_by)}]", f"touches: [{', '.join(touches)}]",
                                    "devices: []", "needs: []", "skills: []", "model: standard", "worker:", "---", body]))
    return path


def set_field(tickets, name, assignments):
    """Write each `key=value` to the ticket's front matter; a blocked ticket keeps its reason as `blocker`.

    A ticket moving into implementing from a status that is not live records `start:`, the workstream head it starts
    from, unless it has one; `start` is written once and never changed.
    """
    fields = {}
    for assignment in assignments:
        key, equals, value = assignment.partition("=")
        # One line by every separator the front-matter reader splits on, so no value can add a field.
        if not equals or key not in {"status", "worker", "blocker", "start"} or len(f"{value}x".splitlines()) > 1:
            sys.exit(f"{name}: --set accepts one-line status=, worker=, blocker= or start= only")
        fields[key] = value.strip() if key == "blocker" else value
    if "status" in fields and fields["status"] not in STATUSES:
        sys.exit(f"{name}: status {fields['status']!r} is not one of {sorted(STATUSES)}")
    fm = tickets[name]
    with state_files.locked(ROOT / fm["path"]):
        text, current = read_ticket(fm)
        if fields.get('status') in LIVE | {'done'} or fields.get('worker'):
            research_ticket(name)
        set_status_fields(current, fields)
        write_fields(current, fields, text)
    for key, value in fields.items():
        if value is not None:
            print(f"{name}: {key} = {value}")


def set_status_fields(fm, fields):
    """Validate the update against the current ticket and add its dependent status fields."""
    name = fm["ticket"]
    origin = fm.get("status")
    target = fields.get("status")
    if target is not None and isinstance(origin, str) and origin in TRANSITIONS and target not in TRANSITIONS[origin]:
        sys.exit(f"{name}: cannot change status from {origin} to {target}")
    if "start" in fields:
        if fm.get("start"):
            sys.exit(f"{name}: start is {fm['start']} already and never changes")
        if not re.fullmatch("[0-9a-f]{40}", fields["start"]) or commit_of(fields["start"]) != fields["start"]:
            sys.exit(f"{name}: start={fields['start']} is not a 40-hex commit of this repository")
    elif fields.get("status") == "implementing" and not fm.get("start") and not (isinstance(origin, str) and origin in LIVE):
        workstream = workstream_branch(spec_of(name))
        fields["start"] = commit_of(branch_ref(workstream) or "refs/heads/main")
        if not fields["start"]:
            sys.exit(f"{name}: no workstream branch ({workstream}) or main to record the start of implementing from")
    if fields.get("status") == "done" and fm.get("status") != "done" and fm.get("delivered_by"):
        # Delivered by PRs and CI runs: gh says each is merged or successful now, whatever the front matter records.
        problems = unproven(delivered(fm))
        if problems:
            sys.exit("\n".join(f"{name}: {problem}" for problem in problems))
    elif fields.get("status") == "done" and fm.get("status") != "done":
        accepted = fm.get("accepted") or ""
        if not re.fullmatch("[0-9a-f]{40}", accepted) or not re.fullmatch("[0-9a-f]{64}", fm.get("accepted_report") or ""):
            sys.exit(f"{name}: status=done needs a passing --accept first")
        workstream = workstream_branch(spec_of(name))
        ref = branch_ref(workstream)
        if not ref or landed(accepted, ref) is not True:
            sys.exit(f"{name}: accepted {accepted} is not in {workstream}; rebase the ticket branch onto {workstream} "
                     f"and fast-forward {workstream} to it, or, when that rebase resolved a conflict, --accept its "
                     f"resolved head, before status=done")
        slug, nn = name.split("/")
        if report_digest(ISSUES / slug / "reports" / f"{nn}.md") != fm.get("accepted_report"):
            sys.exit(f"{name}: the report changed after its --accept; accept it again")
    if fields.get("status") == "blocked" and not fields.get("blocker"):
        stored = f", even with one stored ({fm['blocker']!r})" if fm.get("blocker") else ""
        sys.exit(f"{name}: status=blocked needs the reason too{stored}: "
                 f"--set {name} status=blocked blocker=<reason>")
    if fields.get("status", "blocked") != "blocked":
        # A ticket leaving `blocked` drops its reason.
        fields["blocker"] = None


def landed(sha, ref):
    """Whether every change of `sha` not reachable from `ref` is in `ref` as a commit with the same change: a ticket
    branch rebased onto the workstream and fast-forwarded gets new commit ids, and a clean rebase can move the lines
    around a change. Changes are compared without context (`-U0` patch ids), without attributes from the tree, the
    user's or the system's file (.git/info/attributes still applies), converters or GIT_DIFF_OPTS, and read as bytes,
    so only the changed content counts; a binary change keeps its blob ids. A commit that changes nothing carries
    nothing to land. Whether a commit changes anything is read with plumbing, so
    a change the log leaves out, or a git that cannot show it, refuses rather than passes."""
    git = ["git", "-C", str(ROOT)]
    if subprocess.run([*git, "merge-base", "--is-ancestor", sha, ref], capture_output=True).returncode == 0:
        return True  # Fast-forwarded as it was: no patch id needed, on any git.
    base = subprocess.run([*git, "merge-base", sha, ref], capture_output=True, text=True)
    if base.returncode != 0:
        return False
    fork = base.stdout.strip()
    empty = subprocess.run([*git, "hash-object", "-t", "tree", "/dev/null"], capture_output=True, text=True).stdout
    env = {**{k: v for k, v in os.environ.items() if k != "GIT_DIFF_OPTS"}, "GIT_ATTR_NOSYSTEM": "1"}

    def changes(tip):
        """{commit: patch id} for each commit between the fork and tip whose log shows a change."""
        log = subprocess.run(["git", f"--attr-source={empty.strip()}", "-c", "core.attributesFile=/dev/null",
                              "-C", str(ROOT), "log", "-p", "-U0",
                              "--no-textconv", "--no-color", "--no-ext-diff", "--submodule=short",
                              "--ignore-submodules=none", "--no-merges", "--format=commit %H", f"{fork}..{tip}"],
                             capture_output=True, check=True, env=env).stdout
        ids = subprocess.run(["git", "-C", str(ROOT), "patch-id", "--stable"], input=log, capture_output=True,
                             check=True).stdout.decode()
        return {commit: patch for patch, commit in (line.split() for line in ids.splitlines())}

    try:
        ours, theirs = changes(sha), set(changes(ref).values())
    except subprocess.CalledProcessError as error:  # Git could not show the changes: refuse, never pass.
        print(f"comparing rebased commits needs git 2.40 or newer (--attr-source); git said: "
              f"{error.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return False
    commits = subprocess.run([*git, "rev-list", "--no-merges", f"{fork}..{sha}"],
                             capture_output=True, text=True, check=True).stdout.split()
    changed = [c for c in commits if subprocess.run([*git, "diff-tree", "--quiet", "--ignore-submodules=none",
                                                     f"{c}^", c], capture_output=True).returncode != 0]
    return all(ours.get(c) in theirs for c in changed)


def read_ticket(fm):
    """Read the located ticket again under its lock, refusing a replaced or missing identity."""
    path = ROOT / fm["path"]
    try:
        text = path.read_text()
    except (OSError, ValueError) as error:
        sys.exit(f"{fm['ticket']}: cannot reread {path}: {error}")
    current = front_matter.parse(text)
    if not current or current.get("ticket") != fm["ticket"]:
        sys.exit(f"{fm['ticket']}: ticket changed identity at {path}; reload the board")
    current["path"] = fm["path"]
    return text, current


def write_fields(fm, fields, text):
    """Write each field to a ticket's front matter; None removes the field. Only status, blocker, start, accepted,
    accepted_report and delivered_by may be added; another key must already be in the ticket's front matter, as the
    template writes it."""
    path = ROOT / fm["path"]
    head = re.match(r"---\n.*?(?=\n---(?:\n|$))", text, re.S)[0]  # What front_matter.parse reads as the block.
    rest = text[len(head):]
    for key, value in fields.items():
        # A key's value runs on through a block list's `- item` lines, and the blank and comment lines between them.
        items = r"(?:(?:\n[ \t]*(?:#[^\n]*)?)*\n[ \t]*-[^\n]*)*"
        pattern = re.compile(rf"^({re.escape(key)}:)[^\n]*{items}", re.M)
        if value is None:
            head = re.sub(rf"\n{re.escape(key)}:[^\n]*{items}", "", head)
        elif pattern.search(head):
            head = pattern.sub(lambda match: f"{match[1]} {value}", head, count=1)
        elif key in ('status', 'blocker', 'start', 'accepted', 'accepted_report', 'delivered_by'):
            head += f'\n{key}: {value}'
        else:
            sys.exit(f"{fm['ticket']}: no front-matter key {key!r}")
    state_files.write_atomic(path, head + rest)


def orchestrate(slug, autofix, take_over, no_e2e=None):
    """Publish the session running this command as the workstream's orchestrator, which the stop hooks hold, as a
    lease (schemas/orchestrator.schema.json): its owner, its Herdr pane, the session IDs its hosts export (a host
    started inside another's shell inherits the outer one's), whether repairs are authorized until the review report
    records its own `autofix`, whether E2E is planned (under `autofix` without `no_e2e`, the reason none is), the
    heartbeat and a revision. The holder's bind renews it; another owner's is refused,
    leaving the file as it was, unless `take_over` transfers it and records both owners. The read, the refusal and
    the publication happen under one lock; nothing expires on its own. Returns the refusal, if any."""
    pane, sessions = os.environ.get("HERDR_PANE_ID"), worker_lifecycle.host_sessions()
    path = ISSUES / slug / "reports" / "orchestrator.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with state_files.locked(path):
        held, raw = state_files.read_binding(path)
        if held is not None and not state_files.is_lease(held):
            held = None
        if held is None and raw:
            if not take_over:
                return f"{slug}: {path} is not a whole binding; bind again with --take-over to replace it"
        owner = sessions[0] if sessions else f"pane:{pane}"
        lease = {"owner": owner, "sessions": sessions, "pane": pane, "autofix": autofix, "heartbeat": now,
                 "revision": 1}
        lease["e2e_planned"] = autofix and no_e2e is None
        if no_e2e is not None:
            lease["no_e2e_reason"] = no_e2e
        if held is not None:
            lease["revision"] = held["revision"] + 1
            if state_files.held_by(held, sessions, pane):
                lease["owner"] = held["owner"]
                if "transfer" in held:
                    lease["transfer"] = held["transfer"]
            elif take_over:
                lease["transfer"] = {"from": held["owner"], "to": owner,
                                     "revision": lease["revision"], "at": now}
            else:
                return (f"{slug}: held by {held['owner']} (revision {lease['revision'] - 1}); "
                        "bind again with --take-over to transfer it")
        state_files.write_atomic(path, json.dumps(lease) + "\n")
    print(f"{slug}: orchestrated by {lease['owner']} (revision {lease['revision']}), Herdr pane {pane}, "
          f"host sessions {sessions}, autofix {str(autofix).lower()}")


def counts(tickets):
    n = {s: sum(fm["status"] == s for fm in tickets.values()) for s in ("done", "blocked", "ready")}
    n["live"] = sum(fm["status"] in LIVE for fm in tickets.values())
    assert sum(n.values()) == len(tickets), "a ticket has a status outside the enum; see --board"
    return " · ".join(f"{v} {k}" for k, v in n.items())


def main(argv):
    global ROOT, ISSUES, BRANCH_NAMES, COMMAND
    previous = ROOT, ISSUES, BRANCH_NAMES, COMMAND
    BRANCH_NAMES, COMMAND = {}, True
    try:
        return run(argv)
    finally:
        ROOT, ISSUES, BRANCH_NAMES, COMMAND = previous


def run(argv):
    global ROOT, ISSUES
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, required=True, help="absolute main checkout path")
    parser.add_argument("slug", nargs="?", help="only this workstream; locks still include the whole board")
    parser.add_argument("--max-live", type=int)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--lint", action="store_true", help="reject criteria with no known observer or a check that cannot fail")
    actions.add_argument("--board", action="store_true")
    actions.add_argument("--accept", metavar="TICKET")
    actions.add_argument("--can-verify", metavar="TICKET")
    parser.add_argument('--completion', action='store_true', help="with --delivery: also require every criterion settled and the PR's checks passed")
    parser.add_argument("--local-evidence", help="bind --delivery to this local terminal's branch, SHA and result")
    actions.add_argument("--delivery", action="store_true", help="require done tickets and current review/E2E evidence")
    actions.add_argument("--criteria", action="store_true", help="print the run's numbered criteria and what is still missing for each")
    actions.add_argument("--checks-passed", metavar="PR_URL", help="save which of the PR's checks passed at the reviewed commit; refuses one failing or pending")
    actions.add_argument("--set", nargs="+", metavar=("TICKET", "ASSIGNMENT"))
    actions.add_argument("--blockers", action="store_true", help="print the workstream's failing-gate evidence")
    actions.add_argument("--factory", action="store_true", help="print every workstream's phase, owner, blockers and live workers")
    actions.add_argument("--orchestrate", action="store_true", help="bind this session as the workstreams' orchestrator")
    actions.add_argument("--new", metavar="TITLE", help="write the workstream's next ticket from the template")
    parser.add_argument("--blocked-by", action="append", default=[], metavar="TICKET", help="with --new")
    parser.add_argument("--delivered-by", action="append", default=[], metavar="URL",
                        help="with --accept: a PR gh reports merged or a CI run gh reports successful")
    parser.add_argument('--accept-unclaimed', metavar='REASON', help='with local --accept: audit a missing launch claim')
    parser.add_argument("--touches", action="append", default=[], metavar="AREA", help="with --new")
    parser.add_argument("--counts", action="store_true")
    parser.add_argument("--autofix", action="store_true", help="with --orchestrate: repairs are authorized")
    parser.add_argument("--take-over", action="store_true", help="with --orchestrate: transfer a workstream another owner holds")
    parser.add_argument("--no-e2e", metavar="REASON", help="with --orchestrate --autofix: no E2E is planned, and why")
    args = parser.parse_args(argv)
    if args.no_e2e is not None and not (args.orchestrate and args.autofix and args.no_e2e.strip()):
        parser.error("--no-e2e requires --orchestrate --autofix and a nonblank reason")
    if args.local_evidence is not None and not (args.delivery and args.slug):
        parser.error("--local-evidence requires --delivery and a workstream")
    if args.counts and any((args.check, args.lint, args.board, args.accept, args.can_verify, args.delivery, args.blockers, args.factory, args.orchestrate)):
        parser.error("--counts may only be combined with --set")
    if args.delivered_by and not args.accept:
        parser.error("--delivered-by goes with --accept")
    if args.accept_unclaimed is not None and (not args.accept or args.delivered_by or not args.accept_unclaimed.strip()):
        parser.error('--accept-unclaimed requires local --accept and a nonblank reason')
    if not all(PR_URL.fullmatch(url) or RUN_URL.fullmatch(url) for url in args.delivered_by):
        parser.error("--delivered-by takes a pull request's or a CI run's URL: "
                     "https://<host>/<owner>/<repo>/pull/<number> or "
                     "https://<host>/<owner>/<repo>/actions/runs/<number>")
    if args.max_live is None:
        try:
            args.max_live = live_cap()
        except ValueError as error:
            parser.error(str(error))
    if args.max_live < 1:
        parser.error("--max-live must be positive")
    if args.slug and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", args.slug):
        parser.error("slug must be kebab-case")
    ROOT = args.repo.resolve()
    ISSUES = ROOT / ".scratch"
    layout = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--show-toplevel", "--path-format=absolute",
                             "--git-common-dir"], capture_output=True, text=True)
    if layout.returncode or layout.stdout != f"{ROOT}\n{ROOT}/.git\n":
        parser.error("--repo must name the main Git checkout, not a subdirectory or linked worktree")
    if args.blockers:
        if not args.slug:
            parser.error("--blockers needs the workstream slug")
        path = ISSUES / args.slug / "reports" / "blockers.json"
        try:
            stored = path.read_text()
            state_files.validate_blockers(json.loads(stored))
        except FileNotFoundError:
            print(json.dumps({"blockers": []}))
            return
        except (OSError, ValueError) as error:
            sys.exit(f"{path}: {error}")
        print(stored, end="")
        return
    if args.factory:
        if args.slug:
            parser.error("--factory lists every workstream and takes no slug")
        print(json.dumps(factory_state.factory(ROOT, time.time()), indent=2))
        return
    if (args.criteria or args.checks_passed) and not args.slug:
        parser.error("--criteria and --checks-passed need the workstream slug")
    if args.checks_passed:
        if not PR_URL.fullmatch(args.checks_passed):
            parser.error("--checks-passed takes a pull request's URL")
        checks_passed(args.slug, args.checks_passed)
        return
    if args.criteria:
        try:
            left = {number: why for number, _, why in unproven_criteria(args.slug)}
            listed = run_criteria.required(ISSUES / args.slug)
        except (OSError, ValueError) as error:
            sys.exit(f'{args.slug}: {error}')
        for number, text in enumerate(listed, 1):
            print(f"{number}. {run_criteria.title(text)} | Verify ({text.partition(' Verify (')[2]} | "
                  + (f'not proven: {left[number]}' if number in left else 'settled'))
        return
    if args.delivery:  # The stop hold's reader, so another workstream's refused file or problem does not fail this one.
        board = judged()
        slugs = [args.slug] if args.slug else sorted({spec_of(t) for t in board[0]}.union(*(p.slugs for p in board[1])))
        if not slugs:
            parser.error(f"no tickets in requested scope under {ISSUES}")
        bad = [f'{slug}: {problem}' for slug in slugs for problem in
               undelivered(slug, board, local_evidence=args.local_evidence,
                           phase='completion' if args.completion or args.local_evidence is not None else 'publication')]
        if bad:
            sys.exit('\n'.join(bad))
        print('delivery evidence matches selected workstream heads; inspect the recorded artifacts')
        if args.slug and not args.completion:
            try:
                left = unproven_criteria(args.slug)
            except (OSError, ValueError) as error:
                sys.exit(f'{args.slug}: {error}')
            if left:
                print(f'Put this section in the pull request text:\n\n{run_criteria.UNPROVEN}\n')
                print('\n'.join(f'- {title} ({why})' for _, title, why in left))
        return
    tickets = load_whole()
    if args.new is not None:
        title = args.new.strip()
        if not args.slug:
            parser.error("--new needs the workstream slug")
        if not title or len(f"{title}x".splitlines()) > 1:
            parser.error("--new takes a one-line title")
        problems = title_rules.ticket_problems(title)
        for problem in problems:
            print(f"--new wrote nothing: the title {problem} ({title_rules.STANDARD})", file=sys.stderr)
        if problems:
            sys.exit(2)
        unknown = [name for name in args.blocked_by if name not in tickets]
        if unknown:
            parser.error(f"--blocked-by {', '.join(unknown)}: no such ticket on the board")
        if not all(re.fullmatch(r"[A-Za-z0-9._/-]+", area) for area in args.touches):
            parser.error("--touches takes area names of letters, digits, '.', '_', '/' and '-'")
        print(new_ticket(args.slug, title, args.blocked_by, args.touches))
        return
    selected = {t: fm for t, fm in tickets.items() if not args.slug or spec_of(t) == args.slug}
    if not selected:
        parser.error(f"no tickets in requested scope under {ISSUES}")
    for name in (args.accept, args.can_verify, args.set[0] if args.set else None):
        if name and name not in selected:
            parser.error(f"{name}: no such ticket in requested scope")
    if args.board:
        for name, fm in selected.items():
            deps = ",".join(fm.get("blocked_by", [])) or "-"
            print(f"{fm.get('status', '<missing>'):<12} {name:<52} touches={','.join(fm.get('touches', []))} blocked_by={deps}")
        return
    if args.orchestrate:
        if not os.environ.get("HERDR_PANE_ID") and not worker_lifecycle.host_sessions():
            names = ", ".join(worker_lifecycle.SESSION_VARIABLES)
            sys.exit(f"no Herdr pane (HERDR_PANE_ID) or host session ID ({names}) here: "
                     "the stop hold cannot bind this session")
        slugs = sorted({spec_of(t) for t in selected})
        if not args.slug:  # Only workstreams with active work: a live workstream branch, or a ticket not done.
            slugs = [slug for slug in slugs if branch_ref(workstream_branch(slug))
                     or any(fm['status'] != 'done' for t, fm in selected.items() if spec_of(t) == slug)]
            if not slugs:
                sys.exit('no selected workstream has work left to orchestrate')
        refused = [message for slug in slugs if (message := orchestrate(slug, args.autofix, args.take_over, args.no_e2e))]
        if refused:
            sys.exit("\n".join(refused))
        return
    if args.set:
        if len(args.set) < 2:
            parser.error("--set needs a ticket and at least one assignment")
        set_field(tickets, args.set[0], args.set[1:])
        if args.counts:
            board = load_whole()
            if not check(board):
                sys.exit(f"{args.set[0]}: set as asked; no counts while the board fails its check")
            print(counts({t: fm for t, fm in board.items() if t in selected}))
        return
    if args.lint:
        found = lint(selected)
        for name, text in found:
            print(f"{name}: {text}")
        sys.exit(1 if found else 0)
    if not check(tickets, bool(args.accept)):
        sys.exit(1)
    if args.check:
        return
    if args.accept and args.delivered_by:
        sys.exit(0 if accept_delivered(tickets, args.accept, args.delivered_by) else 1)
    if args.accept:
        sys.exit(0 if accept(tickets, args.accept, args.accept_unclaimed) else 1)
    if args.can_verify:
        sys.exit(0 if can_verify(tickets, args.can_verify) else 1)
    if args.counts:
        print(counts(selected))
        return
    print(json.dumps(ready(tickets, args.slug, args.max_live), indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
