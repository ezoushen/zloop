#!/usr/bin/env python3
"""Classify a named reviewer before drafting the run card."""
import argparse
from pathlib import Path

import agent_models


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--host', choices=agent_models.HOSTS, required=True)
    parser.add_argument('name', type=str.strip)
    parser.add_argument('--evidence', type=str.strip, help='required evidence form for external review')
    args = parser.parse_args()
    if not args.name:
        parser.error('a reviewer name is required')
    try:
        route = agent_models.resolve_execution(args.repo.resolve(), Path.home() / '.config/zloop/executors.json',
                                               args.host, 'reviewer', {}, job='diff-review', list_candidates=True)
    except agent_models.NoRoute as error:
        if args.name == error.pin:
            parser.error(str(error))
        route = {'candidates': {}}
    except ValueError as error:
        parser.error(str(error))
    if args.name in route['candidates']:
        print(f'Reviewer candidate: {args.name}')
    elif args.name in route.get('unavailable_candidates', {}):
        parser.error(route['unavailable_candidates'][args.name])
    elif route.get('model_definition_source', '').endswith(f':models.{args.name}'):
        print(f'Reviewer pin: {args.name}')
    elif args.evidence:
        print(f'External reviewer: {args.name}. Required evidence: {args.evidence}')
    else:
        parser.error(f'{args.name} is outside the diff-review pool. Specify --evidence for external review.')


if __name__ == '__main__':
    main()
