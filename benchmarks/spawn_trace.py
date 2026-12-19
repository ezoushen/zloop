"""Python audit hook used only during isolated spawn counting."""
import os
import sys

# Read once and made absolute: a test that runs a script in-process replaces os.environ and may change the
# directory for the run, all in the test process.
LOG = os.path.abspath(os.environ['SPAWN_LOG'])


def record(event, args):
    if event != 'subprocess.Popen':
        return
    program, argv = args[:2]
    name = os.path.basename(os.fsdecode(program))
    if name.startswith('python'):
        key = 'python'
    elif name == 'git':
        words = iter(argv[1:])
        for word in words:
            word = os.fsdecode(word)
            if word in ('-C', '-c', '--git-dir', '--work-tree', '--namespace', '--config-env'):
                next(words, None)
            elif not word.startswith('-'):
                key = 'git ' + word
                break
        else:
            key = 'git options'
    else:
        return
    with open(LOG, 'a') as stream:
        stream.write(key + '\n')


sys.addaudithook(record)
