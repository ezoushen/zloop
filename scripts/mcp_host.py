"""Install the plugin's receiver separately from the host's pairing and ledger."""
import argparse
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def registration(home, remove=False):
    server = dict(command=str(home / 'current/bin/python'),
                  args=['-I', str(home / 'current/serve.py'), 'serve', '--config', str(home / 'host.json')])
    return dict(name='zloop', server=None if remove else server)


def change(home, action):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    current = home / 'current'
    with (home / 'install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if current.exists() and not current.is_symlink():
            raise FileExistsError(current)
        if action == 'uninstall':
            current.unlink(missing_ok=True)
            for release in home.glob('release-*'):
                if (release / '.zloop-mcp').is_file() and not release.is_symlink():
                    shutil.rmtree(release)
            return registration(home, remove=True)
        if action == 'install' and current.is_symlink():
            raise FileExistsError('already installed, use upgrade')
        release = Path(tempfile.mkdtemp(dir=home, prefix='release-'))
        try:
            subprocess.run([sys.executable, '-m', 'venv', release], check=True)
            python = release / 'bin/python'
            subprocess.run([python, '-m', 'pip', 'install', '-r', ROOT / 'requirements-mcp.txt'],
                           stdout=sys.stderr, check=True)
            for file in ('plugin.json', 'schemas/instruction.schema.json', 'schemas/envelope.schema.json'):
                (release / file).parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / file, release / file)
            (release / 'scripts').mkdir()
            for source in (ROOT / 'scripts').glob('instruction_*.py'):
                shutil.copyfile(source, release / 'scripts' / source.name)
            (release / 'serve.py').write_text(
                'import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "scripts"))\n'
                'from instruction_mcp import main\nraise SystemExit(main())\n')
            subprocess.run([python, '-I', release / 'serve.py', '--help'], stdout=subprocess.DEVNULL, check=True)
            (release / '.zloop-mcp').touch()
            link = home / '.next'
            link.unlink(missing_ok=True)
            link.symlink_to(release)
            link.replace(current)
        except BaseException:
            if current.resolve() != release:
                shutil.rmtree(release)
            raise
        return registration(home)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['install', 'upgrade', 'uninstall', 'doctor', 'serve'])
    parser.add_argument('--home', type=Path, default=Path.home() / '.local/share/zloop-mcp')
    args = parser.parse_args()
    home = args.home.resolve()
    if args.action in ('doctor', 'serve'):
        command = registration(home)['server']
        command['args'][2] = args.action
        return subprocess.call([command['command'], *command['args']])
    print(json.dumps(change(home, args.action)))


if __name__ == '__main__':
    raise SystemExit(main())
