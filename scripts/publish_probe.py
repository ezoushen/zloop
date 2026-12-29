#!/usr/bin/env python3
"""Learn whether a run can publish its work before it does the work: `publish_probe.py <card>`.

A human-confirmed local board in its supported main checkout with a commit can deliver locally: automatically with no
remotes, or with remotes when the card chooses `delivery: local`, which never touches the network. Otherwise checks, from the repository holding the card's `.scratch/<slug>/` folder and without changing anything, local or
remote, that `origin` names a GitHub repository, that `git push --dry-run --no-verify` (no push hook runs) of the
workstream branch (`HEAD` while the branch does not exist yet) to `origin` succeeds over the SSH command the user
configured, else over `ssh -o BatchMode=yes`, and that GitHub grants write permission on the repository, which opening a
pull request needs. Records and prints `publish-probe: <ok|failed> <UTC time> <route or reason>` and exits 1 on failure.
A local success sets `publish-route: local`. Failure with a local receipt sets `pending-local` and blocks delivery.
`autopilot_card.py phase <card> dispatch` and `... pr` refuse a card whose
line is missing or failed.
"""
import argparse
import datetime
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import human_intent  # noqa: E402
import pr_safety  # noqa: E402
import run_control  # noqa: E402
import state_files  # noqa: E402

KEY = 'publish-probe'


def first_line(error):
    """The first line git or gh printed to stderr behind a failed `pr_safety.command`, else the error's own text."""
    lines = (getattr(error.__cause__, 'stderr', None) or '').strip().splitlines()
    return lines[0].strip() if lines else str(error)


def ssh_is_configured(repo):
    """Whether pushes from `repo` already name their SSH command: `GIT_SSH_COMMAND`, `GIT_SSH` or `core.sshCommand`."""
    if os.environ.get('GIT_SSH_COMMAND') or os.environ.get('GIT_SSH'):
        return True
    done = subprocess.run(['git', 'config', '--get', 'core.sshCommand'], cwd=repo, capture_output=True, text=True,
                          timeout=30)
    return bool(done.stdout.strip())


def probe(card):
    """Return success with the GitHub owner/repository or local, otherwise failure with its reason."""
    card = Path(card)
    repo, branch = card.resolve().parents[2], run_control.workstream_branch(card.parent)
    managed = run_control.read(card)
    fields = state_files.state_fields(managed['card_text'] if managed else card.read_text())
    if fields.get('delivery') == 'local':
        if state_files.local_eligible(card, fields):
            return True, 'local'
        return False, (state_files.local_grant_refusal(card, fields)
                       or 'delivery: local needs a human-confirmed local board in its main checkout')
    try:
        remote = pr_safety.repository(cwd=repo)
    except human_intent.WaitingOnUser as error:
        # get-url exits 2 for a missing remote. Other lookup failures cannot select a local route.
        if not isinstance(error.__cause__, subprocess.CalledProcessError) or error.__cause__.returncode != 2:
            return False, 'origin is not a GitHub repository'
        if state_files.local_eligible(card, fields):
            return True, 'local'
        # The local route failed: an expired grant that listed it names the owner's next step.
        return False, state_files.local_grant_refusal(card, fields) or 'origin is not a GitHub repository'
    if not ssh_is_configured(repo):
        os.environ['GIT_SSH_COMMAND'] = 'ssh -o BatchMode=yes'
    try:
        pr_safety.command('git', 'show-ref', '--verify', '--quiet', f'refs/heads/{branch}', cwd=repo)
        source = f'refs/heads/{branch}'
    except human_intent.WaitingOnUser:
        source = 'HEAD'
    try:
        pr_safety.command('git', 'push', '--dry-run', '--no-verify', 'origin', f'{source}:refs/heads/{branch}',
                          cwd=repo)
    except human_intent.WaitingOnUser as error:
        return False, f'git push --dry-run of {source} to origin failed: {first_line(error)}'
    try:
        permitted = pr_safety.api(f'repos/{remote}')['permissions']['push'] is True
    except (human_intent.WaitingOnUser, KeyError, TypeError):
        return False, f'gh cannot read the permissions on {remote}'
    return (True, remote) if permitted else (False, f'gh reports no write permission on {remote}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('card', type=Path)
    args = parser.parse_args()
    # Nothing may wait for a person: git and gh fail instead of prompting.
    os.environ.update(GIT_TERMINAL_PROMPT='0', GH_PROMPT_DISABLED='1')
    ok, detail = probe(args.card)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    value = f'{"ok" if ok else "failed"} {stamp} {" ".join(detail.split())}'
    run_control.record_field(args.card, KEY, value)
    print(f'{KEY}: {value}')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
