#!/usr/bin/env python3
"""Resolve a review target or start its bound report and reviewer workflow."""
import argparse
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

import agent_models
import run_control
import state_files
import t3_preflight
import worker_lifecycle

ROOT = Path(__file__).resolve().parent.parent


def run(repo, *args):
    result = subprocess.run(args, cwd=repo, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError(result.stderr.strip() or f'{args[0]} failed')
    return result.stdout.rstrip('\n')


@cache
def layout(repo):
    """(the top of repo's checkout, its main checkout), read with one rev-parse once a process."""
    top, common = run(repo, 'git', 'rev-parse', '--show-toplevel', '--path-format=absolute',
                      '--git-common-dir').splitlines()
    return Path(top), Path(common).parent


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument('target', help='branch, PR number, or HTTPS PR URL')
    p.add_argument('--repo', type=Path, required=True)
    p.add_argument('--autofix', action='store_true')
    p.add_argument('--comments', choices=('draft', 'confirm', 'post'), default='draft',
                   help='keep local drafts, preview before posting, or authorize direct posting')
    p.add_argument('--base', help='explicit comparison ref')
    p.add_argument('--host', choices=agent_models.HOSTS, help='host named by SessionStart')
    p.add_argument('--workstream', help='explicit workstream slug; otherwise start a standalone review')
    p.add_argument('--gate-log', type=Path,
                   help='a workstream review: the run_check.py --gate log of the full gate at the integrated head')
    p.add_argument('--resolve', action='store_true', help='print the target resolution without starting a review')
    p.add_argument('--effort', choices=('low', 'medium', 'high', 'xhigh', 'max'), default='high',
                   help='review thoroughness, independent of the reviewer model thinking setting')
    return p


def pr_target(target):
    if re.fullmatch(r'[1-9][0-9]*', target):
        return True
    if '://' not in target:
        return False
    url = urlsplit(target)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or not re.fullmatch(r'/[^/]+/[^/]+/pull/[1-9][0-9]*(?:/files)?/?', url.path)):
        raise ValueError('expected an HTTPS repository pull-request URL')
    return True


def repository_url(url):
    if '://' not in url:
        url = 'ssh://' + url.replace(':', '/', 1)
    parsed = urlsplit(url)
    return parsed.hostname, tuple(parsed.path.strip('/').removesuffix('.git').lower().split('/')[:2])


def resolve(args):
    repo = args.repo.resolve()
    if layout(repo)[0].resolve() != repo:
        raise ValueError('--repo must be the checkout root')
    target = args.target
    is_pr = pr_target(target)
    pr = None
    if is_pr or (not args.base and shutil.which('gh')):
        repository = json.loads(run(repo, 'gh', 'repo', 'view', '--json', 'url,defaultBranchRef'))
        remotes = run(repo, 'git', 'remote').splitlines()
        identities = {repository_url(run(repo, 'git', 'remote', 'get-url', remote)) for remote in remotes}
        if repository_url(repository['url']) not in identities:
            raise ValueError('GitHub repository is not a checkout remote; select the correct repository first')
        if is_pr:
            if '://' in target and repository_url(target) != repository_url(repository['url']):
                raise ValueError('PR belongs to a different repository; select its checkout first')
            selector = target
        else:
            branch = target.removeprefix('refs/heads/')
            candidates = json.loads(run(repo, 'gh', 'pr', 'list', '--head', branch,
                                        '--state', 'open', '--json', 'number', '--limit', '100'))
            if len(candidates) > 1:
                raise ValueError('branch matches multiple PRs; use a PR number or URL')
            selector = str(candidates[0]['number']) if candidates else None
        if selector:
            pr = json.loads(run(repo, 'gh', 'pr', 'view', selector, '--json',
                                'number,url,title,body,baseRefName,baseRefOid,headRefName,headRefOid'))
            if repository_url(pr['url']) != repository_url(repository['url']):
                raise ValueError('resolved PR repository differs from checkout repository')
        default = (repository.get('defaultBranchRef') or {}).get('name')
    else:
        default = None

    def commit(ref):
        return run(repo, 'git', 'rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}')

    if is_pr:
        head = commit(pr['headRefOid'])
        base_ref = args.base or pr['baseRefOid']
    else:
        # Full refs also disambiguate a numeric branch from a PR number.
        ref = target if target.startswith(('refs/heads/', 'refs/remotes/')) else f'refs/heads/{target}'
        head = commit(ref)
        if pr and head != pr['headRefOid']:
            raise ValueError('local branch and PR head differ; choose PR number/URL or explicit --base for local review')
        base_ref = args.base or (pr['baseRefOid'] if pr else None)
        if not base_ref:
            if default:
                base_ref = f'refs/heads/{default}'
            else:
                remotes = run(repo, 'git', 'remote').splitlines()
                if len(remotes) != 1:
                    raise ValueError('default base is ambiguous; supply --base')
                base_ref = run(repo, 'git', 'symbolic-ref', f'refs/remotes/{remotes[0]}/HEAD')
    base = commit(base_ref)
    merge_bases = run(repo, 'git', 'merge-base', '--all', base, head).splitlines()
    if len(merge_bases) != 1:
        raise ValueError('review requires one unambiguous merge base')
    diff_base = merge_bases[0]
    files = run(repo, 'git', 'diff', '--no-ext-diff', '--name-only', '-z', diff_base, head).split('\0')
    return dict(repo=str(repo), target=target, pr=pr, base=base, head=head,
                diff_base=diff_base, files=[f for f in files if f],
                autofix=args.autofix, comments=args.comments, review_level=args.effort)


def integrated_binding(main, slug, resolved, gate_log):
    """The workstream's integrated head with the full-gate run on it, or why the review cannot be bound to it."""
    branch = run_control.workstream_branch(main / '.scratch' / slug)
    head = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}^{{commit}}'], cwd=main,
                          capture_output=True, text=True).stdout.strip()
    if not head:
        raise ValueError(f'workstream {slug} has no local integrated branch {branch}; integrate its tickets first')
    if resolved['head'] != head:
        raise ValueError(f'target head {resolved["head"]} does not match the integrated branch {branch} at {head}')
    return dict(branch=branch, **gate_at_commit(main, head, gate_log))


def gate_at_commit(main, head, gate_log):
    """Validate retained runner records at their original commit without asserting branch freshness."""
    if not gate_log or not gate_log.is_absolute():
        raise ValueError(f'a workstream review requires --gate-log, the absolute log of the full gate run at {head}')
    receipt = Path(f'{gate_log}.summary.json')
    try:
        summary = json.loads(receipt.read_text())
        log = gate_log.read_bytes()
    except (OSError, ValueError):
        raise ValueError(f'gate receipt: cannot read {gate_log} and its summary') from None
    if not isinstance(summary, dict) or 'gate' not in summary:
        raise ValueError(f'gate receipt: {gate_log} is not a full-gate run (run_check.py --gate)')
    if summary.get('exit_code') != 0:
        raise ValueError(f'gate receipt: the full gate exited {summary.get("exit_code")}')
    if not summary.get('head'):
        raise ValueError('gate receipt: the full gate recorded no clean commit (a dirty or moving checkout)')
    if summary['head'] != head:
        raise ValueError(f'gate receipt: the full gate ran at {summary["head"]}, not the integrated head {head}')
    command = state_files.full_gate_command(main)
    if command is None:
        raise ValueError('gate receipt: configure the repository-local zloop.fullGate command before review')
    if not isinstance(summary['gate'], dict) or summary['gate'].get('command') != command:
        raise ValueError('gate receipt: command does not match the configured full gate')
    schema = json.loads((ROOT / 'schemas/gate-receipt.schema.json').read_text())
    problem = next(iter(Draft202012Validator(schema).iter_errors(summary)), None)
    if problem or summary['log'] != str(gate_log):
        raise ValueError(f'gate receipt: not a valid full-gate receipt ({problem.message if problem else "log path"})')
    if hashlib.sha256(log).hexdigest() != summary['gate']['log_sha256']:
        raise ValueError(f'gate receipt: the log changed since the gate ran: {gate_log}')
    record = state_files.full_gate_records(main) / f"{summary['gate']['run_id']}.json"
    try:
        matched = json.loads(record.read_bytes()) == summary
    except (OSError, ValueError):
        matched = False
    if not matched:
        raise ValueError('gate receipt: no matching runner record in the repository Git directory')
    return dict(head=head, receipt=str(receipt), command=summary['gate']['command'],
                cwd=summary['gate']['cwd'], log_sha256=summary['gate']['log_sha256'], run_id=summary['gate']['run_id'])


def orphaned_binding(report, main):
    """The binding of a report left without one (its start stopped between the two writes), with no session bound
    yet; a report that is not whole is refused."""
    try:
        resolution = json.loads(re.search(r'```json\n(.*?)\n```', report.read_text(), re.S)[1])
        return dict(repo=str(main), target=resolution['target'], sessions=[], resolution=resolution)
    except (TypeError, ValueError, KeyError):
        raise ValueError(f'{report}: not a whole review report; remove it and rerun the same start command') from None


def start(args):
    """Resolve and bind one review, returning its report, route and lifecycle commands."""
    resolved = resolve(args)
    if not args.host:
        raise ValueError('starting a review requires --host from the SessionStart hint')
    sessions = worker_lifecycle.host_sessions()
    if args.host == 'antigravity' and not os.environ.get('ANTIGRAVITY_CONVERSATION_ID'):
        raise ValueError('start the review from Antigravity with ANTIGRAVITY_CONVERSATION_ID')
    pane = os.environ.get('HERDR_PANE_ID')
    if not sessions and not pane:
        raise ValueError('no host session ID or Herdr pane; the review stop hold cannot bind this session')
    if args.workstream is not None and not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', args.workstream):
        raise ValueError('--workstream must be a filesystem-safe slug')
    repo = Path(resolved['repo'])
    main = layout(repo)[1]
    if args.workstream is None and args.gate_log:
        raise ValueError('--gate-log belongs to a workstream review (--workstream)')
    integrated = integrated_binding(main, args.workstream, resolved, args.gate_log) if args.workstream else None
    identity = hashlib.sha256((str(main) + '\0' + args.target).encode()).hexdigest()[:20]
    directory = (main / '.scratch' / args.workstream / 'reports' if args.workstream
                 else main / '.scratch/reviews' / identity)
    report = directory / ('spec-review.md' if args.workstream else 'review.md')
    state, binding_path = directory / 'workers.sqlite', directory / 'review.json'
    route = agent_models.ask_route(main, args.host, directory, 30, cwd=repo)
    if args.host == 'antigravity':
        problem = route.get('reason')
        if route['status'] == 'selection_required':  # The router checks T3 only once a candidate is chosen.
            verdict = t3_preflight.verify(main)
            problem = None if verdict['ok'] else f"T3 preflight failed at {verdict['reason']}: {verdict['detail']}"
        if problem:
            raise ValueError(f'Antigravity needs a T3 reviewer: {problem}')
    lifecycle = [sys.executable, str(ROOT / 'scripts/worker_lifecycle.py')]
    commands = {'route': shlex.join(agent_models.route_argv(main, args.host, directory))}
    for action, verb in (('register', 'record'), ('submit', 'submit'), ('collect', 'collect')):
        commands[action] = shlex.join(lifecycle + [verb, '--state', str(state),
                                                  *([] if action == 'register' else ['--attempt', '<attempt>']),
                                                  '--input', str(directory / f'{action}.json')])
    directory.mkdir(parents=True, exist_ok=True)
    with state_files.locked(binding_path):
        previous, _ = state_files.read_binding(binding_path)
        if binding_path.is_file() and (previous is None or not isinstance(previous.get('resolution'), dict)
                                       or 'repo' not in previous or 'target' not in previous):
            raise ValueError(f'{binding_path}: not a whole review binding; remove it and rerun the same start command '
                             '(the report is kept)')
        if previous is None and report.is_file():
            previous = orphaned_binding(report, main)
        if (report.exists() or previous) and (
                not previous or previous.get('repo') != str(main) or previous.get('target') != args.target):
            raise ValueError(f'{report}: existing report belongs to a different target; choose another --workstream')
        if previous:
            sessions = list(dict.fromkeys(previous['sessions'] + sessions))
        template = (ROOT / 'skills/review/report.md').read_text().split('```markdown\n', 1)[1].split('```', 1)[0]
        front, body = template.split('\n---\n', 1)
        fields = dict(review_head=resolved['head'], review_base=resolved['base'], review_diff_base=resolved['diff_base'],
                      autofix=str(args.autofix).lower(), review_level=resolved['review_level'])
        for key, value in fields.items():
            front = re.sub(rf'(?m)^{key}: .*$', f'{key}: {value}', front)
        headings = re.findall(r'(?m)^#{2,3} .+$', body)
        content = front + '\n---\n\n' + '\n\n'.join(headings) + '\n'
        content = content.replace('## Scope and priorities\n', '## Scope and priorities\n\n```json\n'
                                  + json.dumps(resolved, indent=2) + '\n```\n', 1)
        if previous and report.is_file():
            parts = report.read_text().split('\n---\n', 1)
            if len(parts) != 2:
                raise ValueError(f'{report}: not a whole review report; remove it and rerun the same start command')
            front, body = parts
            refresh = dict(fields, review_status='incomplete', documentation_status='incomplete', review_by='none',
                           blocker='none', e2e_status='not-run', e2e_head='none', e2e_by='none')
            for key, value in refresh.items():
                front = re.sub(rf'(?m)^{key}:[^\n]*(?:\n[ \t]+-[^\n]*)*', f'{key}: {value}', front)
            body = re.sub(r'(## Scope and priorities\n\n```json\n).*?(\n```)',
                          lambda match: match[1] + json.dumps(resolved, indent=2) + match[2], body, count=1, flags=re.S)
            content = front + '\n---\n' + body
        if not report.is_file() or not previous or previous['resolution'] != resolved:
            state_files.write_atomic(report, content)
        binding = dict(pane=pane, sessions=sessions, report=str(report), state=str(state), repo=str(main),
                       target=args.target, resolution=resolved, host=args.host, route=route, next_commands=commands)
        if integrated:
            binding['integrated'] = integrated
        state_files.write_atomic(binding_path, json.dumps(binding, indent=2) + '\n')
        if 'result' in route:
            state_files.write_atomic(directory / 'execution.json', json.dumps(route['result'], indent=2) + '\n')
    return dict(resolved, report=str(report), state=str(state), binding=str(binding_path), route=route,
                review_worktree=str(agent_models.review_worktree(main, directory)), next_commands=commands)


if __name__ == '__main__':
    p = parser()
    try:
        args = p.parse_args()
        print(json.dumps(resolve(args) if args.resolve else start(args), indent=2))
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        p.exit(2, f'review target: {error}\n')
