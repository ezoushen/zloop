"""Seal a ticket's acceptance contract at dispatch and check a returned diff against it.

A freeze records each code criterion's `Verify` line (command and expected evidence), test claim and named test
paths with the blobs they hold at the assigned base; verification reports an altered contract and any edited, removed
or renamed frozen test, and lets added tests and implementation changes pass."""
import ast
from collections import Counter
import copy
import hashlib
import itertools
from pathlib import Path, PurePosixPath
import re
import subprocess


def valid_claim(value):
    """A test ID fits on one result line and has no ambiguous outer whitespace."""
    return bool(value and value.isprintable() and value == value.strip())


def valid_test_file(value):
    """A declared exception is one normalized, repo-relative conventional test file."""
    path = PurePosixPath(value)
    if (not valid_claim(value) or path.is_absolute() or path.as_posix() != value
            or '..' in path.parts or '\\' in value):
        return False
    return (any(part in ('test', 'tests', '__tests__', 'spec', 'specs') for part in path.parts[:-1])
            or path.name.startswith('test_') or path.stem.endswith(('_test', '.test', '.spec')))


def git(root, *args):
    """Read Git state without external diffs or text conversion."""
    return subprocess.run(['git', '-C', str(root), *args], check=True,
                          capture_output=True, stdin=subprocess.DEVNULL).stdout


def acceptance_section(document):
    """The text of a ticket's `## Acceptance criteria` section, or None."""
    section = re.search(r'^## Acceptance criteria[ \t]*\n(.*?)(?=^## |\Z)', document, re.M | re.S)
    return section[1] if section else None


def acceptance_items(section):
    """The checkbox items of an acceptance section, in order; criterion N is item N."""
    return re.split(r'^\s*[-*] \[[ xX]\][ \t]+', section, flags=re.M)[1:]


def blob_at(root, rev, path):
    """The bytes of `path` at `rev`, or None when that revision has no such file."""
    found = subprocess.run(['git', '-C', str(root), 'cat-file', 'blob', f'{rev}:{path}'],
                           capture_output=True, stdin=subprocess.DEVNULL)
    return found.stdout if found.returncode == 0 else None


def contract(document):
    """Each code criterion's frozen contract, from a ticket's text: the exact Verify line (its command and expected
    evidence), the test claim, and the repo-relative test paths it names (its Test file and the test files in its
    backticked command). A path outside the repository or outside a test location is not named."""
    section = acceptance_section(document)
    checks = []
    for number, item in enumerate(acceptance_items(section or ''), 1):
        verify = re.search(r'^\s*Verify \(code\):[ \t]*(.*)$', item, re.M)
        if not verify:
            continue
        claim = re.findall(r'^\s*Test claim:[ \t]*(.*)$', item, re.M)
        named = [line.strip() for line in re.findall(r'^\s*Test file:[ \t]*(.*)$', item, re.M)]
        for command in re.findall(r'`([^`\n]+)`', verify[1]):
            named += [word.strip('\'"') for word in command.split()]
        checks.append(dict(criterion=number, verify=verify[1].strip(), claim=claim[0].strip() if len(claim) == 1 else '',
                           tests=sorted({path for path in named if valid_test_file(path)})))
    return {'criteria': hashlib.sha256((section or '').encode()).hexdigest(), 'checks': checks}


def freeze(ticket, worktree):
    """Seal a ticket's acceptance contract at the worktree's HEAD, its assigned base: each named test path keeps its
    blob there, or None when the base lacks it."""
    base = git(worktree, 'rev-parse', '--verify', 'HEAD').decode().strip()
    sealed = contract(Path(ticket).read_text())
    for check in sealed['checks']:
        check['tests'] = [dict(path=path, blob=subprocess.run(
            ['git', '-C', str(worktree), 'rev-parse', '--verify', '-q', f'{base}:{path}'],
            capture_output=True, text=True).stdout.strip() or None) for path in check['tests']]
    return dict(schema=1, ticket=str(Path(ticket).resolve()), base=base, worktree=str(Path(worktree).resolve()),
                **sealed)


def members(source):
    """A Python module's statements as a multiset of (scope, kind, nth same-named sibling, dump) entries; a class
    contributes its header and, in its own scope, its members, so adding a member leaves the others' entries intact."""
    found = Counter()

    def walk(body, scope):
        seen = Counter()
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                seen[node.name] += 1
                header = copy.copy(node)
                if isinstance(node, ast.ClassDef):
                    header.body = []
                found[(scope, node.name, seen[node.name], ast.dump(header))] += 1
                if isinstance(node, ast.ClassDef):
                    walk(node.body, f'{scope}{node.name}.')
            else:
                found[(scope, '', 0, ast.dump(node))] += 1

    walk(ast.parse(source).body, '')
    return found


def changed_test(worktree, base_blob, head, path):
    """Why a frozen test path no longer holds what dispatch froze at `head`, or None."""
    current = blob_at(worktree, head, path)
    original = subprocess.run(['git', '-C', str(worktree), 'cat-file', 'blob', base_blob], capture_output=True).stdout
    if current is None:
        return f'{path} was removed or renamed since dispatch'
    if current == original:
        return None
    if path.endswith('.py'):
        try:
            if not members(original.decode()) - members(current.decode()):
                return None  # Only additions: a frozen test's statements are all still there.
        except (SyntaxError, ValueError):
            pass
    return f'{path} has frozen tests that changed since dispatch'


def freeze_problems(sealed, head, ticket=None):
    """What differs between the acceptance freeze and the ticket now and the tests at `head`: an altered command,
    expected evidence or named test path, and an edited, removed or renamed frozen test. Added tests and
    implementation changes pass."""
    try:
        required = ('schema', 'ticket', 'base', 'worktree', 'criteria', 'checks')
        if not isinstance(sealed, dict) or sealed.get('schema') != 1 or any(key not in sealed for key in required):
            return ['the acceptance freeze is unreadable']
        now = contract(Path(ticket or sealed['ticket']).read_text())['checks']
        then = [dict(check, tests=[entry['path'] for entry in check['tests']]) for check in sealed['checks']]
        problems = [f'acceptance command or expected evidence of criterion {(a or b)["criterion"]} changed since dispatch'
                    for a, b in itertools.zip_longest(then, now) if a != b]
        for check in sealed['checks']:
            for entry in check['tests']:
                problem = entry['blob'] and changed_test(sealed['worktree'], entry['blob'], head, entry['path'])
                if problem and problem not in problems:
                    problems.append(problem)
        return problems
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return [f'cannot verify the acceptance freeze: {error}']
