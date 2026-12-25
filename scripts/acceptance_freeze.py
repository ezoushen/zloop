"""Seal a ticket's acceptance contract at dispatch and check a returned diff against it.

A freeze records the acceptance section's digest, each code criterion's `Verify` line, test claim and named test
paths, the assigned base, and the Git mode and blob each named path holds there. Verification refuses a changed
contract, a commit not based on that base, and any byte, mode, removal or rename of a named path; it lets other
tests, new named paths and implementation changes pass."""
from functools import cache
import hashlib
from itertools import chain, takewhile
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import subprocess


def valid_claim(value):
    """A test ID fits on one result line and has no ambiguous outer whitespace."""
    return bool(value and value.isprintable() and value == value.strip())


# A Gradle test source set such as `iosTest` or `testDebug`, directly under `src`. Deeper, `hitTest` is product code.
SOURCE_SET = re.compile(r'(?:test|[a-z]\w*Test)(?:[A-Z]\w*)?')


def valid_test_file(value):
    """A declared exception is one normalized, repo-relative conventional test file."""
    path = PurePosixPath(value)
    if (not valid_claim(value) or path.is_absolute() or path.as_posix() != value
            or '..' in path.parts or '\\' in value):
        return False
    folders = path.parts[:-1]
    return (any(part in ('test', 'tests', '__tests__', 'spec', 'specs') or part.endswith('Tests') for part in folders)
            or any(parent == 'src' and SOURCE_SET.fullmatch(part) for parent, part in zip(folders, folders[1:]))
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


# Match raw words before unquoting. A hash inside a word is not a comment.
SHELL_TOKEN = re.compile(
    r"""(?P<comment>#[^\n]*)|(?P<operator>&&|\|\||;;|[();|&]|[0-9]*(?:<<-?|<>|<&|>&|>>|>\||[<>]))"""
    r"""|(?:[^\s();<>|&'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""")
SHELL_ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z_0-9]*=')
COMMAND_PREFIX = {'if', 'then', 'elif', 'else', 'do', 'while', 'until', '{', '!'}
SHELL_LIST = {'&&', '||', ';', ';;', '|', '&', '(', ')'}


def shell_tokens(command):
    """Yield each token's unquoted text and whether it is an actual shell operator."""
    end = 0
    for token in SHELL_TOKEN.finditer(command):
        if command[end:token.start()].strip():
            raise ValueError('incomplete shell word')
        if token.lastgroup == 'comment':
            return
        operator = token.lastgroup == 'operator'
        yield token[0] if operator else shlex.split(token[0])[0], operator
        end = token.end()
    if command[end:].strip():
        raise ValueError('incomplete shell word')


def literal_directory(directory, operands):
    """Resolve one literal POSIX cd operand within the worktree, if its starting directory is known."""
    if operands[:1] in (['--'], ['-L']):
        operands = operands[1:]
    if (directory is None or len(operands) != 1 or operands[0].startswith(('/', '-', '~'))
            or re.search(r'[$*?\[]', operands[0]) or not operands[0]):
        return None
    destination = posixpath.normpath(posixpath.join(directory, operands[0]))
    return None if PurePosixPath(destination).parts[:1] == ('..',) else destination


def commands_with_directory(command, criterion):
    """Yield simple steps and their directory. A literal cd followed by && fixes the directory on that success path,
    unless it follows || (it may not have run) or | (a pipeline runs it in a subshell). Parentheses isolate the working
    directory. Other joins after a change can leave the directory unknown."""
    directory, scopes, words, joined = '', [], [], None
    redirect, inputs = None, []
    for word, operator in chain(shell_tokens(command), [(';', True)]):
        if not operator:
            if redirect is None:
                words.append(word)
            elif redirect.lstrip('0123456789') in ('<', '<>'):
                inputs.append(word)
            redirect = None
            continue
        if word not in SHELL_LIST:
            redirect = word
            continue
        if words:
            first = next((i for i, token in enumerate(words)
                          if token not in COMMAND_PREFIX and not SHELL_ASSIGNMENT.match(token)), len(words))
            prefix, step = words[:first], words[first:]
            words = []
            while step and step[0] in ('command', 'builtin', 'time'):
                wrapper, *step = step
                if wrapper in ('command', 'time') and step[:1] == ['-p']:
                    step = step[1:]
                if step[:1] == ['--']:
                    step = step[1:]
            executable = PurePosixPath(step[0]).name if step else ''
            options = takewhile(lambda word: word.startswith('-') and word != '--', step[1:])
            if executable == 'eval' or (executable in ('sh', 'ash', 'bash', 'dash', 'ksh', 'zsh')
                                        and any(re.fullmatch(r'-[A-Za-z]*c[A-Za-z]*', option) for option in options)):
                raise ValueError(f'criterion {criterion}: inline shell commands cannot be frozen; '
                                 'write the Verify steps directly')
            if step[:1] == ['cd']:
                direct = '!' not in prefix and not any(token.startswith('CDPATH=') and token != 'CDPATH='
                                                        for token in prefix)
                directory = (literal_directory(directory, step[1:])
                             if word == '&&' and direct and joined not in ('||', '|') else None)
            elif executable in ('pushd', 'popd', 'source') or step[:1] == ['.']:
                directory = None
            elif step:
                yield step + inputs, directory
        redirect, inputs = None, []
        if word == '(':
            scopes.append(directory)
        elif word == ')' and scopes:
            directory = scopes.pop()
        elif word not in ('&&', ')') and directory != '':
            directory = None
        joined = word


def test_operands(step):
    """Yield file operands and mark dotted unittest names. Inline Python and test filters are data."""
    executable = PurePosixPath(step[0]).name
    python = bool(re.fullmatch(r'python(?:[0-9]+(?:\.[0-9]+)*)?', executable))
    runner = executable if executable == 'pytest' else None
    words = iter(step[1:])
    options = True
    yield step[0], False
    for word in words:
        flag = re.fullmatch(r'-[bBdEiIOPqRsSuvx]*([cmWX])(.*)', word) if python and options else None
        if flag:
            option, value = flag.groups()
            value = value or next(words, None)
            if option in ('c', 'm'):
                runner = value if option == 'm' and value in ('pytest', 'unittest') else None
                python = False
            continue
        if options and word == '--':
            options = False
            continue
        if not word.startswith('-'):
            python = False
        selection = re.fullmatch(r'-[bfcqsvx]*([km])(.*)', word) if runner and options else None
        if selection and (selection[1] == 'k' or runner == 'pytest'):
            if not selection[2]:
                next(words, None)
            continue
        if options and word == '--filter':
            next(words, None)
            continue
        if options and runner == 'unittest' and word in (
                '-s', '-p', '-t', '--start-directory', '--pattern', '--top-level-directory'):
            next(words, None)
            continue
        if runner == 'unittest' and word == 'discover':
            continue
        unittest_name = (runner == 'unittest' and not word.endswith('.py')
                         and re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*', word) is not None)
        yield word, unittest_name


def unittest_source(name, directory, declared, tracked):
    """Resolve a dotted unittest selector to its module relative to the command's directory."""
    parts = name.split('.')
    candidates = {}
    for length in range(len(parts), 0, -1):
        module = '/'.join(parts[:length])
        for source in (module + '/__init__.py', module + '.py'):
            path = posixpath.normpath(posixpath.join(directory, source))
            if valid_test_file(path):
                candidates[path] = source
    return (next((source for path, source in candidates.items() if tracked(path)), None)
            or next((source for path, source in candidates.items() if path in declared), None))


def contract(document, root, base, entry=None):
    """Each code criterion's frozen contract, from a ticket's text: the exact Verify line (its command and expected
    evidence), the test claim, and the repo-relative test paths it names (its Test file and the test files in its
    backticked command). A path outside the repository or outside a test location is not named. `entry` reads a
    path's (mode, oid) at base, so a caller that reads them too shares what it read."""
    entry = entry or cache(lambda path: entry_at(root, base, path))

    def tracked(path):
        return entry(path)[1] is not None

    section = acceptance_section(document)
    checks = []
    for number, item in enumerate(acceptance_items(section or ''), 1):
        verify = re.search(r'^\s*Verify \(code\):[ \t]*(.*)$', item, re.M)
        if not verify:
            continue
        verification = verify[1].strip()
        if not verification:
            raise ValueError(f'criterion {number}: blank Verify (code)')
        claim = re.findall(r'^\s*Test claim:[ \t]*(.*)$', item, re.M)
        files = re.findall(r'^\s*Test file:[ \t]*(.*)$', item, re.M)
        if len(files) > 1:
            raise ValueError(f'criterion {number}: declare one repo-relative Test file in a test location')
        declared = {line.strip() for line in files if valid_test_file(line.strip())}
        adjusted = set()
        named = declared.copy()
        for command in re.findall(r'`([^`\n]+)`', verification):
            for step, directory in commands_with_directory(command, number):
                for word, unittest_name in test_operands(step):
                    filename, selector, _ = word.partition('::')
                    path = PurePosixPath(filename)
                    direct = valid_test_file(posixpath.normpath(path.as_posix()))
                    if path.is_absolute() or filename.startswith('-'):
                        continue
                    if directory is None:
                        if direct or unittest_name or (selector and path.suffix):
                            raise ValueError(f'criterion {number}: cannot resolve the working directory for {path}; '
                                             'use a literal cd followed by && or run from the worktree root')
                        continue
                    if unittest_name:
                        source = unittest_source(word, directory, declared, tracked)
                        if source is None:
                            raise ValueError(f'criterion {number}: cannot resolve unittest selector {word} '
                                             'to a tracked or declared test file; use a test file path')
                        filename = source
                    normalized = posixpath.normpath(posixpath.join(directory, filename))
                    if not (unittest_name or direct or (directory and path.suffix and valid_test_file(normalized))):
                        continue
                    if directory or '..' in path.parts:
                        adjusted.add(normalized)
                    named.add(normalized)
        if adjusted and not adjusted & declared:
            raise ValueError(f'criterion {number}: ambiguous test path; declare Test file: {", or ".join(sorted(adjusted))}')
        for path in sorted(named - declared):
            if not tracked(path):
                raise ValueError(f'criterion {number}: test path {path} is absent at the assigned base; '
                                 'correct Verify or declare the new Test file')
        checks.append(dict(criterion=number, verify=verification, claim=claim[0].strip() if len(claim) == 1 else '',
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
    entry = cache(lambda path: entry_at(worktree, base, path))
    sealed = contract(Path(ticket).read_text(), worktree, base, entry)
    for check in sealed['checks']:
        check['tests'] = [dict(path=path, **dict(zip(('mode', 'blob'), entry(path)))) for path in check['tests']]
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
        root = sealed['worktree']
        now = contract(Path(ticket or sealed['ticket']).read_text(), root, sealed['base'])
        then = [dict(check, tests=[entry['path'] for entry in check['tests']]) for check in sealed['checks']]
        if now['criteria'] != sealed['criteria'] or now['checks'] != then:
            problems.append('acceptance criteria, command or expected evidence changed since dispatch')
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
                elif current != (entry['mode'], entry['blob']):
                    problems.append(f'{entry["path"]} changed since dispatch')
        return list(dict.fromkeys(problems))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        return [f'cannot verify the acceptance freeze: {error}']
