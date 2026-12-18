"""Python audit hook used only during isolated spawn counting."""
import os
import sys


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
    with open(os.environ['SPAWN_LOG'], 'a') as stream:
        stream.write(key + '\n')


sys.addaudithook(record)
