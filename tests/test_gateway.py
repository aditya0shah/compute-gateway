import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gateway  # noqa: E402


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.config = {'hub': 'hub', 'hub_command': '.local/bin/hub'}
        self.calls = []

        def fake_run(args, stdin=None, capture=True):
            self.calls.append((args, stdin))
            if args[-1] == 'bash -l -s' and 'HOME=' in (stdin or ''):
                return 'HOME=/home/me\n'
            return ''
        patches = [mock.patch.object(gateway, 'run', side_effect=fake_run),
                   mock.patch.object(gateway, 'connect'),
                   mock.patch.object(gateway, 'settings', return_value=self.config)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def commands(self):
        return [args[-1] for args, _ in self.calls]

    def test_exec_on_a_target_pipes_the_script_through_the_hub(self):
        gateway.main(['exec', 'klone', 'squeue --me'])
        args, stdin = self.calls[-1]
        self.assertEqual(args[:3], ['ssh', '-o', 'BatchMode=yes'])
        self.assertEqual(args[-1], '.local/bin/hub run klone')
        self.assertIn('squeue --me', stdin)

    def test_exec_on_the_hub_runs_a_login_shell(self):
        gateway.main(['exec', 'hub', 'nvidia-smi'])
        args, stdin = self.calls[-1]
        self.assertEqual(args[-1], 'bash -l -s')
        self.assertIn('nvidia-smi', stdin)

    def test_push_checks_the_target_then_stages_on_the_hub(self):
        with tempfile.TemporaryDirectory() as local:
            with mock.patch('builtins.print'):
                gateway.main(['push', 'klone', local, '/gscratch/me/project'])
        commands = self.commands()
        self.assertEqual(commands[0], '.local/bin/hub status klone')
        upload = next(args for args, _ in self.calls if args[0] == 'rsync')
        self.assertIn('--exclude', upload)
        self.assertIn('.env', upload)
        self.assertTrue(upload[-1].startswith('hub:/home/me/.cache/compute-gateway/staging/'))
        self.assertNotIn('--delete', upload)
        self.assertRegex(commands[-1], r'^\.local/bin/hub send klone /home/me/\.cache/compute-gateway/staging/\w+ /gscratch/me/project$')

    def test_pull_fetches_to_staging_then_copies_down(self):
        with tempfile.TemporaryDirectory() as local:
            with mock.patch('builtins.print') as printed:
                gateway.main(['pull', 'klone', '/gscratch/me/out', local])
            result = json.loads(printed.call_args[0][0])
        self.assertRegex(self.commands()[1], r'^\.local/bin/hub fetch klone /gscratch/me/out /home/me/')
        download = self.calls[-1][0]
        self.assertEqual(download[0], 'rsync')
        self.assertTrue(download[-2].startswith('hub:/home/me/.cache/compute-gateway/staging/'))
        self.assertEqual(result['target'], 'klone')

    def test_relay_quotes_arguments(self):
        gateway.main(['hub', 'deliver', '/home/me/results/run 1', 'a/b'])
        self.assertEqual(self.commands()[-1], ".local/bin/hub deliver '/home/me/results/run 1' a/b")

    def test_rejects_unsafe_remote_paths_and_names(self):
        for path in ('relative', '/a/../b', '/has space', '/'):
            with self.assertRaises(gateway.GatewayError):
                gateway.remote_path(path)
        for name in ('-oProxyCommand=x', 'a b', ''):
            with self.assertRaises(gateway.GatewayError):
                gateway.target_name(name)


if __name__ == '__main__':
    unittest.main()
