#!/usr/bin/env python3
"""Verify a GitHub merge target and submit the reviewed head through GitHub's own merge call."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import quote

import state_files
from human_intent import WaitingOnUser


MERGE_METHODS = ('merge', 'squash', 'rebase')
REVIEWED_HEAD = re.compile(r'[0-9a-f]{40}')


def command(*args, cwd=None, timeout=30):
    """Read a bounded Git or GitHub CLI response, without interactive prompts."""
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              cwd=cwd, timeout=timeout, check=True).stdout
    except (OSError, UnicodeError, subprocess.SubprocessError) as error:
        raise WaitingOnUser(f'cannot verify GitHub merge evidence ({args[0]} {args[1]})') from error


def repository(*, cwd=None, timeout=30):
    """Resolve the local origin, independent of the GitHub CLI's default repo."""
    origin = command('git', 'remote', 'get-url', 'origin', cwd=cwd, timeout=timeout).strip()
    match = re.fullmatch(r'(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)'
                         r'([\w.-]+/[\w.-]+?)(?:\.git)?/?', origin, re.ASCII)
    if not match:
        raise WaitingOnUser('cannot verify a GitHub repository from origin')
    return match[1]


def api(path, *flags):
    """Read one GitHub REST response, or all pages when the caller requests them."""
    try:
        return json.loads(command('gh', 'api', '--hostname', 'github.com', *flags, path))
    except ValueError as error:
        raise WaitingOnUser(f'cannot verify GitHub response for {path}') from error


def pull_base(repo, pr, head=None, *, workstream_branch=None):
    """Return the open PR's base and verify any expected head commit and source branch."""
    pull = api(f'repos/{repo}/pulls/{pr}')
    try:
        base = pull['base']
        if (type(pull['number']) is not int or pull['number'] != pr or pull['state'] != 'open'
                or base['repo']['full_name'].casefold() != repo.casefold()
                or not isinstance(base['ref'], str) or not base['ref'].strip()
                or head is not None and pull['head']['sha'] != head):
            raise ValueError('mismatch')
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise WaitingOnUser(f'cannot verify open PR {repo}#{pr}, its base, or its reviewed head') from error
    if workstream_branch is not None:
        try:
            matches = (pull['head']['ref'] == workstream_branch
                       and pull['head']['repo']['full_name'].casefold() == repo.casefold())
        except (AttributeError, KeyError, TypeError):
            matches = False
        if not matches:
            raise WaitingOnUser('the PR head does not match the verified workstream branch')
    return base['ref']


def required_checks(repo, base):
    """Require named checks in verified classic protection or active rules for this exact branch."""
    command('git', 'check-ref-format', f'refs/heads/{base}')
    ref = quote(base, safe='')
    branch = api(f'repos/{repo}/branches/{ref}')
    pages = api(f'repos/{repo}/rules/branches/{ref}', '--paginate', '--slurp')
    try:
        protection = branch['protection']
        if (branch['name'] != base or type(branch['protected']) is not bool
                or type(protection['enabled']) is not bool
                or protection['enabled'] and not branch['protected']):
            raise ValueError('branch mismatch')
        legacy = protection.get('required_status_checks', {})
        contexts = legacy.get('contexts', [])
        level = legacy.get('enforcement_level')
        if (level not in (None, 'off', 'non_admins', 'everyone')
                or not isinstance(contexts, list) or not all(isinstance(c, str) and c.strip() for c in contexts)):
            raise ValueError('invalid protection')
        checks = set(contexts) if protection['enabled'] and level in ('non_admins', 'everyone') else set()
        if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
            raise ValueError('invalid rule pages')
        for page in pages:
            for rule in page:
                if not isinstance(rule['type'], str) or not rule['type']:
                    raise ValueError('invalid rule')
                if rule['type'] != 'required_status_checks':
                    continue
                scope = {'Repository': repo, 'Organization': repo.split('/')[0]}.get(rule['ruleset_source_type'])
                ruleset = rule['ruleset_id']
                if (type(ruleset) is not int or ruleset < 1
                        or not scope or rule['ruleset_source'].casefold() != scope.casefold()):
                    raise ValueError('unverified ruleset scope')
                entries = rule['parameters']['required_status_checks']
                if not isinstance(entries, list) or not all(isinstance(c['context'], str) and c['context'].strip()
                                                            for c in entries):
                    raise ValueError('invalid required checks')
                checks.update(c['context'] for c in entries)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise WaitingOnUser(f'cannot verify required checks for {repo}:{base}') from error
    if not checks:
        raise WaitingOnUser(f'no required checks apply to {repo}:{base}')
    return sorted(checks)


def require_merge_authority(values):
    """Refuse GitHub auto-merge when the delivery mode or confirmation forbids it."""
    if values.get('delivery') == 'local':
        raise WaitingOnUser('delivery: local cannot authorize auto-merge')
    confirmed_by = values.get('confirmed-by')
    if confirmed_by is not None:
        state_files.validate_confirmation_source(confirmed_by)
        if confirmed_by.startswith('attested('):
            raise WaitingOnUser('attested confirmation cannot authorize auto-merge')
        if confirmed_by.startswith('authorized('):
            raise WaitingOnUser('externally authorized confirmation cannot authorize auto-merge')
        if confirmed_by != 'human':
            raise WaitingOnUser('relayed confirmation cannot authorize auto-merge')
    if values.get('mode') == 'assume':
        raise WaitingOnUser('an assume run delivers its PR for the user to merge: auto-merge takes a full run the user '
                            'confirmed')


def requested_target(base=None, pr=None, workstream=None):
    """Resolve the exact origin and base for an existing PR or planned workstream branch; with the run's own
    `workstream` branch, require the PR's head or the checked-out branch to be it."""
    if (base is None) == (pr is None) or pr is not None and pr < 1 or base is not None and not base.strip():
        raise WaitingOnUser('the intended GitHub base branch or PR is required')
    target = dict(repo=repository().casefold(), base=base, pr=pr)
    if pr is not None:
        target['base'] = pull_base(target['repo'], pr, workstream_branch=workstream)
    else:
        message = 'the planned merge grant requires a checked-out workstream branch'
        try:
            ref = command('git', 'symbolic-ref', '--quiet', 'HEAD').strip()
        except WaitingOnUser as error:
            raise WaitingOnUser(message) from error
        if not ref.startswith('refs/heads/'):
            raise WaitingOnUser(message)
        target['branch'] = ref.removeprefix('refs/heads/')
        if workstream not in (None, target['branch']):
            raise WaitingOnUser("the checked-out branch is not this run's workstream branch")
    return target


def verify_target(target):
    """Verify required checks for the scoped destination and recheck any existing PR's base."""
    repo, base, pr = target['repo'], target['base'], target['pr']
    checks = required_checks(repo, base)
    if pr is not None and pull_base(repo, pr) != base:
        raise WaitingOnUser(f'PR {repo}#{pr} changed base during verification')
    return target, checks


def merge_target(pr, head, method, grant):
    """Check origin, repository policy and the exact approved target and head."""
    if pr is None or pr < 1 or not REVIEWED_HEAD.fullmatch(head or ''):
        raise WaitingOnUser('a GitHub PR number and reviewed head commit are required')
    if method not in MERGE_METHODS:
        raise WaitingOnUser('the approved GitHub merge method is required')
    repo = repository()
    if repo.casefold() != grant['repo'] or grant['pr'] not in (None, pr):
        raise WaitingOnUser('the PR does not match the verified merge grant')
    branch = grant.get('branch')
    base = pull_base(repo, pr, head, workstream_branch=branch)
    if base != grant['base']:
        raise WaitingOnUser('the PR base does not match the verified merge grant')
    required_checks(repo, base)
    if pull_base(repo, pr, head, workstream_branch=branch) != base:
        raise WaitingOnUser(f'PR {repo}#{pr} changed base during verification')
    return dict(repo=grant['repo'], base=base, pr=pr, head=head, method=method)


def read_pull(target):
    """Read the PR from GitHub once: its state for this target, distinguishing missing proof and changed targets, and in
    that same answer GitHub's own readiness and when the PR opened."""
    try:
        answer = api(f"repos/{target['repo']}/pulls/{target['pr']}")
    except WaitingOnUser:
        return 'unavailable', None, None
    try:
        same = (type(answer['number']) is int and answer['number'] == target['pr']
                and answer['base']['repo']['full_name'].casefold() == target['repo']
                and answer['base']['ref'] == target['base'] and answer['head']['sha'] == target['head'])
        state = 'merged' if answer.get('merged') is True else answer['state']
    except (AttributeError, KeyError, TypeError):
        return 'mismatch', None, None
    return (state if same and state in ('open', 'merged') else 'mismatch'), answer.get('mergeable_state'), answer.get('created_at')


def read_merge_state(target):
    """The PR's state for this target alone."""
    return read_pull(target)[0]


def require_merge_state(observed, expected):
    """Defer when the fresh GitHub readback cannot prove the expected PR state."""
    if observed != expected:
        detail = {
            'unavailable': 'fresh GitHub pull request readback is unavailable',
            'mismatch': 'readback does not match the reviewed pull request',
            'open': 'the reviewed pull request is still open',
            'merged': 'the reviewed pull request is already merged',
        }[observed]
        raise WaitingOnUser(detail)


def require_passing(target, wait=2):
    """Defer unless one GitHub answer shows this target open and ready under its base's rules, so an account that may
    bypass a rule still merges only what the rules pass. GitHub computes readiness on demand: a first read can say
    `unknown`. Returns the seconds since the epoch when the PR opened, None where the answer does not say."""
    for attempt in range(3):
        if attempt:
            time.sleep(wait)
        state, ready, opened = read_pull(target)
        require_merge_state(state, 'open')
        if ready != 'unknown':
            break
    if ready != 'clean':
        raise WaitingOnUser(f'GitHub reports the pull request `{ready}`, not `clean`: its required checks, approvals '
                            'or branch state do not allow the merge yet')
    return opened and github_seconds(opened)


def github_seconds(stamp):
    """A time as GitHub writes it, in seconds since the epoch."""
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()


def submit_merge(target):
    """Ask GitHub once to merge the reviewed head by the approved method; the readback after it decides the outcome."""
    try:
        command('gh', 'api', '--hostname', 'github.com', '--method', 'PUT',
                f"repos/{target['repo']}/pulls/{target['pr']}/merge",
                '-f', f"sha={target['head']}", '-f', f"merge_method={target['method']}")
    except WaitingOnUser:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='command', required=True)
    grant = modes.add_parser('grant')
    target = grant.add_mutually_exclusive_group(required=True)
    target.add_argument('--base')
    target.add_argument('--pr', type=int)
    merge = modes.add_parser('merge')
    merge.add_argument('--pr', type=int, required=True)
    merge.add_argument('--head', required=True, help='reviewed PR head commit')
    merge.add_argument('--method', choices=MERGE_METHODS, required=True)
    for command in (grant, merge):
        command.add_argument('--card', type=Path, help='legacy autopilot run card')
    args = parser.parse_args()
    try:
        if args.command == 'merge' or args.card is not None:
            raise WaitingOnUser('automated merge authority requires a managed run and the grant its control record holds')
        _, checks = verify_target(requested_target(args.base, args.pr))
        print(json.dumps({'required_checks': checks}))
    except (OSError, ValueError) as error:
        parser.exit(2, f'waiting-on-user: {error}\n')


if __name__ == '__main__':
    main()
