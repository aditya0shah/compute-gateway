from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import install  # noqa: E402


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def run_install(self, *argv):
        with mock.patch('builtins.print'):
            install.main([*argv, '--home', str(self.home)])

    def test_plan_changes_nothing(self):
        self.run_install('client', '--hub-host', 'lab-pc', '--hub-user', 'me')
        self.assertEqual(list(self.home.iterdir()), [])

    def test_client_install_is_idempotent(self):
        (self.home / '.ssh').mkdir()
        (self.home / '.ssh/config').write_text('Host other\n  HostName example.org\n')
        (self.home / '.claude').mkdir()
        (self.home / '.claude/CLAUDE.md').write_text('My own notes.\n')
        for _ in range(2):
            self.run_install('client', '--hub-host', 'lab-pc', '--hub-user', 'me', '--apply')
        ssh = (self.home / '.ssh/config').read_text()
        self.assertEqual(ssh.count('Host hub'), 1)
        self.assertIn('ControlPath ~/.ssh/control/%C', ssh)
        self.assertIn('Host other', ssh)
        claude = (self.home / '.claude/CLAUDE.md').read_text()
        self.assertTrue(claude.startswith('My own notes.'))
        self.assertEqual(claude.count('compute-gateway:begin'), 1)
        self.assertTrue((self.home / '.claude/skills/compute-gateway/SKILL.md').exists())
        self.assertTrue((self.home / '.local/bin/compute-gateway').stat().st_mode & 0o100)

    def test_existing_alias_is_not_overwritten(self):
        (self.home / '.ssh').mkdir()
        (self.home / '.ssh/config').write_text('Host hub\n  HostName mine\n')
        with self.assertRaisesRegex(ValueError, 'keep-ssh'):
            self.run_install('client', '--hub-host', 'lab-pc', '--hub-user', 'me', '--apply')
        self.run_install('client', '--hub-host', 'lab-pc', '--hub-user', 'me', '--apply', '--keep-ssh')
        self.assertEqual((self.home / '.ssh/config').read_text(), 'Host hub\n  HostName mine\n')

    def test_hub_install_writes_targets_client_and_workflow(self):
        self.run_install('hub', '--target', 'klone=me@klone.hyak.uw.edu', '--target', 'gpu',
                         '--client', 'me@laptop', '--client-root', '/Users/me/results', '--apply')
        config = self.home / '.config/compute-gateway'
        self.assertEqual((config / 'targets').read_text().splitlines()[1:], ['klone klone', 'gpu gpu'])
        self.assertEqual((config / 'client').read_text(), 'DEST=me@laptop\nROOT=/Users/me/results\n')
        ssh = (self.home / '.ssh/config').read_text()
        self.assertIn('Host klone\n  HostName klone.hyak.uw.edu\n  User me', ssh)
        self.assertNotIn('Host gpu', ssh)
        workflow = (config / 'AGENT_WORKFLOW.md').read_text()
        self.assertIn('`klone`, `gpu`', workflow)
        self.assertIn('/Users/me/results', workflow)
        self.assertNotIn('@', workflow.replace('me@laptop', ''))
        self.assertTrue((self.home / '.local/bin/hub').stat().st_mode & 0o100)

    def test_hub_rejects_bad_input(self):
        for argv in (['--target', 'bad name'], ['--target', 'hub'],
                     ['--target', 'k', '--client', 'me@laptop'],
                     ['--target', 'k', '--client', 'me@laptop', '--client-root', '~/results']):
            with self.assertRaises(ValueError, msg=argv):
                self.run_install('hub', *argv)


if __name__ == '__main__':
    unittest.main()
