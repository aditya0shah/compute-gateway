#!/usr/bin/env python3
"""Drive remote machines from your laptop through an always-on hub.

Laptop -> hub -> targets. The hub holds one shared SSH connection per target
(a cluster login node, a lab GPU box), so you and your agents never log in to
a target from the laptop. Python standard library only.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid

CONFIG = Path(os.environ.get('COMPUTE_GATEWAY_CONFIG', Path.home() / '.config/compute-gateway')) / 'client.json'
# Never upload secrets, local environments, or version-control metadata.
EXCLUDES = ['.git', '.env', '.env.*', '.ssh', '.aws', '*.pem', '*.key',
            '.venv', 'venv', 'node_modules', '__pycache__', '.DS_Store']
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]*')


class GatewayError(Exception):
    pass


def settings():
    if not CONFIG.exists():
        raise GatewayError('No client configuration. Run: python3 install.py client --help')
    config = json.loads(CONFIG.read_text())
    config.setdefault('hub', 'hub')
    # Relative to the hub's home directory, where SSH commands start.
    config.setdefault('hub_command', '.local/bin/hub')
    return config


def emit(value):
    print(json.dumps(value, indent=2), flush=True)


def remote_path(value):
    if not re.fullmatch(r'/[A-Za-z0-9_./-]+', value) or '..' in value.split('/') or value == '/':
        raise GatewayError("Remote paths must be absolute and use only letters, digits, '_', '.', '-' and '/'")
    return value.rstrip('/')


def target_name(value):
    if not NAME.fullmatch(value):
        raise GatewayError('Invalid target name: ' + value)
    return value


def ssh(hub, *extra):
    # BatchMode: fail instead of prompting. The shared connection comes from ~/.ssh/config.
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', *extra, hub]


def run(args, stdin=None, capture=True):
    result = subprocess.run(args, input=stdin, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        detail = (result.stderr or '').strip() if capture else ''
        raise GatewayError(detail or 'Command failed with exit code %d: %s' % (result.returncode, shlex.join(args[:3])))
    return result.stdout if capture else ''


def connected(hub):
    return subprocess.run(['ssh', '-O', 'check', hub], capture_output=True).returncode == 0


def connect(config, interactive=False):
    hub = config['hub']
    if connected(hub):
        return
    if interactive and not sys.stdin.isatty():
        raise GatewayError('Run connect --interactive from a terminal so you can answer SSH prompts')
    extra = [] if interactive else ['-o', 'BatchMode=yes']
    run(['ssh', *extra, '-o', 'ControlMaster=yes', '-o', 'ControlPersist=yes', '-MNf', hub], capture=False)


def hub_call(config, *argv, stdin=None, capture=True):
    """Run the hub helper with arguments, quoted for the hub's shell."""
    connect(config)
    command = shlex.join([config['hub_command'], *argv])
    return run(ssh(config['hub'], '-T') + [command], stdin=stdin, capture=capture)


def hub_shell(config, script):
    connect(config)
    return run(ssh(config['hub'], '-T') + ['bash -l -s'], stdin='set -e\n' + script + '\n')


def hub_home(config):
    lines = [l for l in hub_shell(config, 'printf "HOME=%s\\n" "$HOME"').splitlines() if l.startswith('HOME=')]
    if len(lines) != 1:
        raise GatewayError('Could not read the hub home directory')
    return remote_path(lines[0][5:])


def rsync(source, destination, hub, excludes=()):
    args = ['rsync', '-rlt', '--partial', '--safe-links',
            '-e', shlex.join(['ssh', '-o', 'BatchMode=yes'])]
    for pattern in excludes:
        args += ['--exclude', pattern]
    run(args + ['--', source, destination], capture=False)


def staging(config):
    return hub_home(config) + '/.cache/compute-gateway/staging/' + uuid.uuid4().hex


def push(config, target, local, remote):
    local = Path(local).expanduser().resolve()
    if not local.is_dir():
        raise GatewayError('Upload source must be a local directory: ' + str(local))
    remote = remote_path(remote)
    hub = config['hub']
    if target == 'hub':
        hub_shell(config, 'mkdir -p -- ' + shlex.quote(remote))
        rsync(str(local) + '/', hub + ':' + remote + '/', hub, EXCLUDES)
        return {'target': target, 'local': str(local), 'remote': remote}
    # Check the target before copying anything, then go laptop -> hub staging -> target.
    hub_call(config, 'status', target)
    stage = staging(config)
    hub_shell(config, 'mkdir -p -- ' + shlex.quote(stage))
    rsync(str(local) + '/', hub + ':' + stage + '/', hub, EXCLUDES)
    hub_call(config, 'send', target, stage, remote, capture=False)
    # Staging stays on the hub so a failed hop can resume from there.
    return {'target': target, 'local': str(local), 'remote': remote, 'hub_staging': stage}


def pull(config, target, remote, local):
    remote = remote_path(remote)
    local = Path(local).expanduser().resolve()
    local.mkdir(parents=True, exist_ok=True)
    hub = config['hub']
    if target == 'hub':
        rsync(hub + ':' + remote + '/', str(local) + '/', hub)
        return {'target': target, 'remote': remote, 'local': str(local)}
    stage = staging(config)
    hub_call(config, 'fetch', target, remote, stage, capture=False)
    rsync(hub + ':' + stage + '/', str(local) + '/', hub)
    return {'target': target, 'remote': remote, 'local': str(local), 'hub_staging': stage}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    connect_parser = commands.add_parser('connect', help='open the shared connection to the hub')
    connect_parser.add_argument('--interactive', action='store_true', help='allow SSH prompts (run in a terminal)')
    commands.add_parser('status', help='show the hub connection and every target')
    execution = commands.add_parser('exec', help="run a shell command on 'hub' or a target")
    execution.add_argument('target')
    execution.add_argument('shell_command')
    for name, first, second in (('push', 'local_dir', 'remote_dir'), ('pull', 'remote_dir', 'local_dir')):
        p = commands.add_parser(name, help='copy directory contents %s a target (merges, never deletes)'
                                % ('to' if name == 'push' else 'from'))
        p.add_argument('target')
        p.add_argument(first)
        p.add_argument(second)
    relay = commands.add_parser('hub', help='run the hub helper, for example: hub targets, hub deliver --retry')
    relay.add_argument('argv', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    config = settings()

    if args.command == 'connect':
        connect(config, args.interactive)
        emit({'hub': config['hub'], 'connected': connected(config['hub'])})
    elif args.command == 'status':
        if not connected(config['hub']):
            try:
                connect(config)
            except GatewayError:
                emit({'hub': config['hub'], 'connected': False,
                      'fix': 'python3 gateway.py connect --interactive'})
                return 3
        print('hub: %s (connected)' % config['hub'])
        print(hub_call(config, 'targets'), end='')
    elif args.command == 'exec':
        target = target_name(args.target)
        if target == 'hub':
            print(hub_shell(config, args.shell_command), end='')
        else:
            print(hub_call(config, 'run', target, stdin='set -e\n' + args.shell_command + '\n'), end='')
    elif args.command == 'push':
        emit(push(config, target_name(args.target), args.local_dir, args.remote_dir))
    elif args.command == 'pull':
        emit(pull(config, target_name(args.target), args.remote_dir, args.local_dir))
    elif args.command == 'hub':
        argv = args.argv[1:] if args.argv[:1] == ['--'] else args.argv
        if not argv:
            raise GatewayError('Give the hub command, for example: hub targets')
        hub_call(config, *argv, capture=False)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (GatewayError, OSError, ValueError) as error:
        print('gateway: ' + str(error), file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)
