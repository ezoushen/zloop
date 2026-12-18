"""Run a scoped Pi take-over on the one legacy card bound to this T3 thread in the cwd's checkout, or in the
checkouts under a T3 scratch cwd."""
import os
from pathlib import Path
import sys

import autopilot_card
import run_control
from worker_lifecycle import state_fields

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'hooks'))
import yield_gate  # noqa: E402


def main():
    thread = os.environ.get('T3CODE_THREAD_ID')
    if not thread or not os.environ.get('PI_SESSION_ID'):
        sys.exit('Missing Pi session or T3 thread.')
    cwd = Path.cwd()
    root = yield_gate.main_checkout(cwd)
    candidates = []
    for repo in [root] if root else yield_gate.nested_checkouts(cwd):
        for card in run_control.cards(repo):
            if (card.is_symlink() or card.parent.is_symlink() or card.parent.parent.is_symlink()
                    or not card.is_file() or run_control.location(card).exists()):
                continue
            if state_fields(card.read_text()).get('intent-thread') == thread:
                candidates.append(card)
    if len(candidates) != 1:
        sys.exit(f'Found {len(candidates)} legacy cards bound to this T3 thread; take-over needs exactly one: '
                 + (', '.join(map(str, candidates)) or 'none'))
    card = candidates[0]
    autopilot_card.main(['take-over', str(card)])
    print(card)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
