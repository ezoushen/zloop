"""Local execution profiles. The receiver resolves current targets independently of the signed text."""
import re

import rfc8785


class Denied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Denied(reason)


PROFILES = {
    'zloop.read/2': 'reader',
    'zloop.plugin.install/2': 'admin',
    'zloop.read/1': 'reader',
    'zloop.plugin.install/1': 'admin',
    'zloop.merge/1': None,  # Requires native authorization, head/base, reviews, CI and branch checks.
    'zloop.deploy/1': None,  # Requires environment approval, artifact, window and rollback checks.
}
INSTALL_STEPS = ['stage-clean-export', 'backup-target', 'replace-target', 'rebuild-target-venv-offline',
                 'verify', 'restore-on-failure', 'cleanup-staging']
EXCLUSIONS = ['marketplace-change', 'hook-trust', 'config-change', 'checkout-write', 'executors.json',
              'other-plugins', 'run-state', 'push', 'merge', 'deploy', 'CT-100']


def check(item, pins, expected):
    """expected is the host's exact current plan (text and params), never copied from the proposal."""
    params = item['params']
    profile = params.get('profile')
    role = PROFILES.get(profile) if isinstance(profile, str) else None
    require(role is not None and isinstance(pins['roles'], list) and role in pins['roles'], 'profile denied')
    require(rfc8785.dumps(expected) == rfc8785.dumps({'text': item['text'], 'params': params}),
            'current plan mismatch')
    if profile.endswith('/2'):
        require(isinstance(params.get('workspace'), str) and params['workspace'].startswith('/'),
                'invalid workspace')
        params = params.copy()
        del params['workspace']
        if profile == 'zloop.read/2':
            require(isinstance(params.get('repo'), str) and params.pop('repo'), 'missing repo')
            require(re.fullmatch('[0-9a-f]{40}', params.pop('commit', '')), 'invalid commit')
    if profile in ('zloop.read/1', 'zloop.read/2'):
        require(set(params) == {'profile', 'resource', 'revisionSha256'}, 'invalid read scope')
        require(isinstance(params['resource'], str) and params['resource'], 'missing resource')
        require(re.fullmatch('[0-9a-f]{64}', params['revisionSha256']), 'invalid revision')
        return
    require(set(params) == {'profile', 'repo', 'commit', 'tree', 'sourceSha256', 'target', 'beforeSha256',
                            'python', 'dependencies', 'wheelLockSha256', 'recipeSha256', 'allow', 'exclude'},
            'invalid install scope')
    require(params['allow'] == INSTALL_STEPS and params['exclude'] == EXCLUSIONS, 'invalid operation list')
    require(params['repo'] == 'local:ezou/zloop' and params['target'] ==
            '/Users/ezou/.codex/plugins/cache/zloop-dev/zloop/0.3.0', 'invalid target')
    for field in ('commit', 'tree'):
        require(re.fullmatch('[0-9a-f]{40}', params[field]), 'invalid git object')
    for field in ('sourceSha256', 'beforeSha256', 'wheelLockSha256', 'recipeSha256'):
        require(re.fullmatch('[0-9a-f]{64}', params[field]), 'invalid manifest')
    dependencies = params['dependencies']
    require(isinstance(dependencies, dict) and {'jsonschema', 'Pillow', 'cryptography'} <= dependencies.keys(),
            'missing dependencies')
    for version in [params['python'], *dependencies.values()]:
        require(re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', version), 'unlocked dependency')
