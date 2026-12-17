"""Seal a ticket's acceptance contract at dispatch and check a returned diff against it.

A freeze records the acceptance section's digest, each code criterion's `Verify` line, test claim and named test
paths, the assigned base, and the Git mode and blob each named path holds there. Verification refuses a changed
contract, a commit not based on that base, and any byte, mode, removal or rename of a named path; it lets other
tests, new named paths and implementation changes pass."""
import hashlib
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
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


# A hash begins a shell comment only at the start of an unquoted word.
SHELL_WORD = re.compile(r"""#[^\n]*|(?:[^\s();<>|&'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""")


def verify_words(command):
    comment = next((word.start() for word in SHELL_WORD.finditer(command) if word[0].startswith('#')), len(command))
    words = shlex.shlex(command[:comment], posix=True, punctuation_chars=True)
    words.whitespace_split = True
    words.commenters = ''
    return words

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
        declared = {line.strip() for line in re.findall(r'^\s*Test file:[ \t]*(.*)$', item, re.M)}
        named = {path for path in declared if valid_test_file(path)}
        for command in re.findall(r'`([^`\n]+)`', verify[1]):
            for word in verify_words(command):
                path = PurePosixPath(word.partition('::')[0])
                normalized = posixpath.normpath(path.as_posix())
                if valid_test_file(normalized):
                    if '..' in path.parts and normalized not in declared:
                        raise ValueError(f'criterion {number}: ambiguous test path {path}; declare Test file: {normalized}')
                    named.add(normalized)
        checks.append(dict(criterion=number, verify=verify[1].strip(), claim=claim[0].strip() if len(claim) == 1 else '',
                           tests=sorted(named)))
    return {'criteria': hashlib.sha256((section or '').encode()).hexdigest(), 'checks': checks}


def entry_at(root, rev, path):
    """`path`'s Git mode and object ID at `rev` as (mode, oid), or (None, None) when `rev` has no such path."""
    found = git(root, '--literal-pathspecs', 'ls-tree', '-z', rev, '--', path).decode()
    if not found:
        return None, None
    details, _, name = found.rstrip('\0').partition('\t')
    mode, _, oid = details.split()
    return (mode, oid) if name == path else (None, None)


def freeze(ticket, worktree):
    """Seal a ticket's acceptance contract at the worktree's HEAD, its assigned base: the digest of its whole
    acceptance section, each criterion's contract, and each named path's Git mode and blob there (None when the base
    lacks it)."""
    base = git(worktree, 'rev-parse', '--verify', 'HEAD').decode().strip()
    sealed = contract(Path(ticket).read_text())
    for check in sealed['checks']:
        check['tests'] = [dict(path=path, **dict(zip(('mode', 'blob'), entry_at(worktree, base, path))))
                          for path in check['tests']]
    return dict(schema=1, ticket=str(Path(ticket).resolve()), base=base, worktree=str(Path(worktree).resolve()),
                **sealed)


def freeze_problems(sealed, head, ticket=None):
    """What differs from the acceptance freeze: the ticket's acceptance section, command, expected evidence or named
    paths changed since dispatch; a commit not based on the frozen base; a path the acceptance names that exists at
    the base and now differs in any byte or mode, was removed or was renamed. A path the base lacks, and tests
    outside the named paths, may be added."""
    try:
        required = ('schema', 'ticket', 'base', 'worktree', 'criteria', 'checks')
        if not isinstance(sealed, dict) or sealed.get('schema') != 1 or any(key not in sealed for key in required):
            return ['the acceptance freeze is unreadable']
        problems = []
        now = contract(Path(ticket or sealed['ticket']).read_text())
        then = [dict(check, tests=[entry['path'] for entry in check['tests']]) for check in sealed['checks']]
        if now['criteria'] != sealed['criteria'] or now['checks'] != then:
            problems.append('acceptance criteria, command or expected evidence changed since dispatch')
        root = sealed['worktree']
        if subprocess.run(['git', '-C', root, 'merge-base', '--is-ancestor', sealed['base'], head],
                          capture_output=True).returncode != 0:
            problems.append(f'{head} is not based on the frozen base {sealed["base"]}')
            return problems
        for check in sealed['checks']:
            for entry in check['tests']:
                if entry['blob'] is None:
                    continue
                current = entry_at(root, head, entry['path'])
                if current == (None, None):
                    problems.append(f'{entry["path"]} was removed or renamed since dispatch')
                elif current != (entry['mode'], entry['blob']) and f'{entry["path"]} changed' not in problems:
                    problems.append(f'{entry["path"]} changed since dispatch')
        return problems
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return [f'cannot verify the acceptance freeze: {error}']
