#!/usr/bin/env python3
"""Set up the laptop (client) or the always-on hub.

Both commands print a plan and change nothing until you add --apply.
Changed files are backed up under ~/.config/compute-gateway/backups/.
"""
import argparse
import datetime
import json
from pathlib import Path
import re
import shlex
import shutil
import sys

BASE = Path(__file__).resolve().parent
SSH_START = '# compute-gateway:begin'
SSH_END = '# compute-gateway:end'
GUIDE_START = '<!-- compute-gateway:begin -->'
GUIDE_END = '<!-- compute-gateway:end -->'
NAME = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'

CLIENT_GUIDANCE = '''Remote work on the hub or its targets goes through the compute-gateway skill.
Topology: this laptop -> the always-on hub -> targets (clusters, GPU machines).
Read {skill} before remote work, and run `{launcher} status` to see the targets.
'''
HUB_GUIDANCE = '''This machine is a compute-gateway hub. Before work on any target, read
{workflow} and follow it, including delivering results to the laptop.
'''


def ssh_block(host, hostname, user, identity=None, persist=True):
    lines = ['Host ' + host, '  HostName ' + hostname]
    if user:
        lines.append('  User ' + user)
    if identity:
        lines.append('  IdentityFile "%s"' % identity)
    # Connection sharing: the first login opens a master, later commands reuse it.
    lines += ['  ControlMaster auto', '  ControlPath ~/.ssh/control/%C',
              '  ControlPersist ' + ('yes' if persist else '10m'),
              '  ServerAliveInterval 30', '  ServerAliveCountMax 3', '  ForwardAgent no']
    return '\n'.join(lines) + '\n'


def merge_ssh(original, block, aliases):
    if original.count(SSH_START) != original.count(SSH_END) or original.count(SSH_START) > 1:
        raise ValueError('Malformed compute-gateway block in ~/.ssh/config')
    unmanaged = re.sub(re.escape(SSH_START) + r'.*?' + re.escape(SSH_END) + r'\n?', '', original, flags=re.S)
    for line in unmanaged.splitlines():
        words = line.split('#', 1)[0].split()
        if words and words[0].lower() == 'host' and set(words[1:]) & set(aliases):
            raise ValueError('~/.ssh/config already defines one of %s. Remove it, or pass --keep-ssh to use yours.'
                             % ', '.join(sorted(aliases)))
    # OpenSSH takes the first value it reads, so the managed block goes first.
    return SSH_START + '\n' + block.rstrip() + '\n' + SSH_END + '\n' + unmanaged.lstrip('\n')


def merge_guidance(original, block):
    managed = GUIDE_START + '\n' + block + GUIDE_END
    if original.count(GUIDE_START) != original.count(GUIDE_END) or original.count(GUIDE_START) > 1:
        raise ValueError('Malformed compute-gateway block in agent instructions')
    if GUIDE_START in original:
        return re.sub(re.escape(GUIDE_START) + r'.*?' + re.escape(GUIDE_END), lambda _: managed, original, flags=re.S)
    return original.rstrip() + ('\n\n' if original.strip() else '') + managed + '\n'


def agent_files(home, block):
    files = {}
    for path in (home / '.claude/CLAUDE.md', home / '.codex/AGENTS.md'):
        files[path] = merge_guidance(path.read_text() if path.exists() else '', block)
    return files


def parse_target(spec):
    """NAME uses an existing SSH alias. NAME=[USER@]HOST also writes the alias."""
    name, _, host = spec.partition('=')
    if not re.fullmatch(NAME, name) or name == 'hub':
        raise ValueError('Invalid target name: ' + name)
    if not host:
        return name, None, None
    user, _, hostname = host.rpartition('@')
    if not re.fullmatch(NAME, hostname) or (user and not re.fullmatch(NAME, user)):
        raise ValueError('Invalid target host: ' + host)
    return name, user or None, hostname


def plan_client(args, home):
    for value in (args.hub_host, args.hub_user, args.alias):
        if not re.fullmatch(NAME, value):
            raise ValueError('Invalid host, user or alias: ' + value)
    files = {}
    identity = Path(args.identity).expanduser()
    if not args.keep_ssh:
        ssh_path = home / '.ssh/config'
        block = ssh_block(args.alias, args.hub_host, args.hub_user, identity)
        files[ssh_path] = merge_ssh(ssh_path.read_text() if ssh_path.exists() else '', block, [args.alias])
    config_dir = home / '.config/compute-gateway'
    files[config_dir / 'client.json'] = json.dumps({'hub': args.alias, 'hub_command': '.local/bin/hub'}, indent=2) + '\n'
    launcher = home / '.local/bin/compute-gateway'
    files[launcher] = '#!/bin/sh\nexec ' + shlex.join([sys.executable, str(BASE / 'gateway.py')]) + ' "$@"\n'
    skill = BASE / 'skills/compute-gateway'
    files.update(agent_files(home, CLIENT_GUIDANCE.format(skill=skill / 'SKILL.md', launcher=launcher)))
    links = [home / '.claude/skills/compute-gateway', home / '.agents/skills/compute-gateway']
    for link in links:
        if (link.exists() or link.is_symlink()) and not (link.is_symlink() and link.resolve() == skill):
            raise ValueError('Refusing to replace existing skill: ' + str(link))
    return files, {launcher: 0o755}, links, skill


def plan_hub(args, home):
    files = {}
    targets = [parse_target(spec) for spec in args.target]
    if not targets:
        raise ValueError('Give at least one --target')
    config_dir = home / '.config/compute-gateway'
    files[config_dir / 'targets'] = '# name  ssh-alias\n' + ''.join('%s %s\n' % (name, name) for name, _, _ in targets)
    blocks = [ssh_block(name, hostname, user) for name, user, hostname in targets if hostname]
    if blocks and not args.keep_ssh:
        ssh_path = home / '.ssh/config'
        aliases = [name for name, _, hostname in targets if hostname]
        files[ssh_path] = merge_ssh(ssh_path.read_text() if ssh_path.exists() else '', '\n'.join(blocks), aliases)
    client, root = args.client, args.client_root
    if bool(client) != bool(root):
        raise ValueError('--client and --client-root go together')
    if client:
        user, _, host = client.rpartition('@')
        if not re.fullmatch(NAME, host) or (user and not re.fullmatch(NAME, user)):
            raise ValueError('Invalid --client: ' + client)
        if not re.fullmatch(r'/[A-Za-z0-9_./-]+', root) or '..' in root:
            raise ValueError('--client-root must be an absolute path on the laptop, like /Users/you/results')
        files[config_dir / 'client'] = 'DEST=%s\nROOT=%s\n' % (client, root.rstrip('/'))
    helper = home / '.local/bin/hub'
    files[helper] = (BASE / 'hub/hub').read_text()
    workflow = config_dir / 'AGENT_WORKFLOW.md'
    names = ', '.join('`%s`' % name for name, _, _ in targets)
    files[workflow] = ((BASE / 'hub/AGENT_WORKFLOW.md').read_text()
                       .replace('@TARGETS@', names)
                       .replace('@CLIENT@', client or 'not configured; ask the user')
                       .replace('@ROOT@', root or 'not configured'))
    files.update(agent_files(home, HUB_GUIDANCE.format(workflow=workflow)))
    return files, {helper: 0o755}, [], None


def apply(home, files, modes, links, skill):
    backups = home / '.config/compute-gateway/backups' / datetime.datetime.now().strftime('%Y%m%dT%H%M%S%f')
    for index, (path, content) in enumerate(files.items()):
        if path.exists() and path.read_text() != content:
            backups.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backups / ('%d-%s' % (index, path.name)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(modes.get(path, 0o600))
    for directory in (home / '.ssh', home / '.ssh/control'):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    for link in links:
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink():
            link.symlink_to(skill, target_is_directory=True)
    return str(backups) if backups.exists() else None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sides = parser.add_subparsers(dest='side', required=True)
    client = sides.add_parser('client', help='set up the laptop you drive from')
    client.add_argument('--hub-host', required=True, help='hub hostname or IP, for example a Tailscale name')
    client.add_argument('--hub-user', required=True, help='your account on the hub')
    client.add_argument('--alias', default='hub', help='SSH alias for the hub (default: hub)')
    client.add_argument('--identity', default='~/.ssh/id_ed25519', help='SSH key for the hub')
    hub = sides.add_parser('hub', help='set up the always-on hub')
    hub.add_argument('--target', action='append', default=[], metavar='NAME[=[USER@]HOST]',
                     help='a machine the hub reaches. NAME alone uses your existing SSH alias NAME. Repeat per target.')
    hub.add_argument('--client', help='laptop SSH destination for result delivery, like you@laptop')
    hub.add_argument('--client-root', help='absolute results folder on the laptop')
    for p in (client, hub):
        p.add_argument('--apply', action='store_true', help='make the changes (otherwise only print the plan)')
        p.add_argument('--keep-ssh', action='store_true', help='leave ~/.ssh/config alone')
        p.add_argument('--home', type=Path, default=Path.home(), help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    home = args.home.expanduser().resolve()
    files, modes, links, skill = (plan_client if args.side == 'client' else plan_hub)(args, home)
    plan = {'side': args.side, 'files': [str(p) for p in files], 'skill_links': [str(p) for p in links],
            'applied': args.apply}
    if args.apply:
        plan['backups'] = apply(home, files, modes, links, skill)
    print(json.dumps(plan, indent=2))
    if not args.apply:
        print('Nothing changed. Add --apply to write these files.', file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        print('install: ' + str(error), file=sys.stderr)
        sys.exit(2)
