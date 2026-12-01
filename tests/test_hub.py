"""End-to-end tests of the hub helper, with ssh and rsync replaced by local stubs."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HUB = Path(__file__).resolve().parent.parent / 'hub/hub'

SSH_STUB = r'''#!/bin/bash
# -O check/exit: a host is "open" when listed in $OPEN_HOSTS. Otherwise run the command locally.
args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -O) op=$2; shift 2 ;;
    -o|-S|-i|-p) shift 2 ;;
    -*) shift ;;
    *) args+=("$1"); shift ;;
  esac
done
host=${args[0]}
if [[ -n "${op:-}" ]]; then
  [[ " $OPEN_HOSTS " == *" $host "* ]]; exit
fi
[[ " ${DOWN_HOSTS:-} " == *" $host "* ]] && exit 255
cd "$HOME" && bash -c "${args[*]:1}"
'''

RSYNC_STUB = r'''#!/bin/bash
# Copy SRC/ into DST/ locally. "host:" prefixes are stripped; hosts in $DOWN_HOSTS fail.
src=${@: -2:1}
dst=${@: -1}
for spec in "$src" "$dst"; do
  if [[ "$spec" == *:* ]]; then
    [[ " ${DOWN_HOSTS:-} " == *" ${spec%%:*} "* ]] && exit 255
  fi
done
src=${src#*:}
dst=${dst#*:}
mkdir -p "$dst"
cp -R "$src". "$dst"
[[ -n "${RSYNC_TRUNCATE:-}" ]] && : > "$dst/$RSYNC_TRUNCATE"
exit 0
'''


class HubTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.home = root / 'home'
        self.bin = root / 'bin'
        self.laptop = root / 'laptop/results'
        (self.home / '.config/compute-gateway').mkdir(parents=True)
        self.bin.mkdir()
        for name, body in (('ssh', SSH_STUB), ('rsync', RSYNC_STUB)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        config = self.home / '.config/compute-gateway'
        (config / 'targets').write_text('# name alias\nklone klone\ngpu lab-gpu\n')
        (config / 'client').write_text('DEST=me@laptop\nROOT=%s\n' % self.laptop)
        self.env = dict(os.environ, HOME=str(self.home), PATH='%s:%s' % (self.bin, os.environ['PATH']),
                        OPEN_HOSTS='klone', DOWN_HOSTS='')

    def tearDown(self):
        self.tmp.cleanup()

    def hub(self, *args, stdin=None, **env):
        return subprocess.run(['bash', str(HUB), *args], input=stdin, capture_output=True, text=True,
                              env=dict(self.env, **env))

    def results(self, files):
        source = Path(self.tmp.name) / 'hub-results'
        source.mkdir(exist_ok=True)
        for name, text in files.items():
            (source / name).write_text(text)
        return source

    def test_targets_show_open_and_closed(self):
        out = self.hub('targets').stdout
        self.assertRegex(out, r'klone\s+klone\s+open')
        self.assertRegex(out, r'gpu\s+lab-gpu\s+closed')

    def test_closed_target_refuses_and_says_how_to_log_in(self):
        result = self.hub('run', 'gpu', 'hostname')
        self.assertEqual(result.returncode, 3)
        self.assertIn('hub login gpu', result.stderr)

    def test_unknown_target(self):
        result = self.hub('run', 'nope', 'true')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown target 'nope'", result.stderr)

    def test_run_reads_a_script_from_stdin(self):
        result = self.hub('run', 'klone', stdin='echo from-script\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'from-script')

    def test_send_and_fetch_copy_directory_contents(self):
        source = self.results({'a.txt': 'alpha'})
        remote = Path(self.tmp.name) / 'cluster/project'
        self.assertEqual(self.hub('send', 'klone', str(source), str(remote)).returncode, 0)
        self.assertEqual((remote / 'a.txt').read_text(), 'alpha')
        back = Path(self.tmp.name) / 'fetched'
        self.assertEqual(self.hub('fetch', 'klone', str(remote), str(back)).returncode, 0)
        self.assertEqual((back / 'a.txt').read_text(), 'alpha')

    def test_paths_are_validated(self):
        for bad in ('relative/path', '/tmp/has space', '/tmp/../etc'):
            result = self.hub('send', 'klone', bad, '/tmp/x')
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertIn('path must be absolute', result.stderr)

    def test_deliver_copies_and_verifies(self):
        source = self.results({'loss.png': 'png', 'log.txt': 'log'})
        result = self.hub('deliver', str(source), 'klone/proj/run-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('delivered 2 files', result.stdout)
        self.assertEqual((self.laptop / 'klone/proj/run-1/loss.png').read_text(), 'png')

    def test_offline_laptop_queues_then_retry_delivers(self):
        source = self.results({'loss.png': 'png'})
        result = self.hub('deliver', str(source), 'klone/proj/run-2', DOWN_HOSTS='me@laptop')
        self.assertEqual(result.returncode, 75)
        self.assertIn('queued', result.stderr)
        self.assertIn('klone/proj/run-2', self.hub('pending').stdout)
        self.assertFalse((self.laptop / 'klone/proj/run-2').exists())
        retry = self.hub('deliver', '--retry')
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertTrue((self.laptop / 'klone/proj/run-2/loss.png').exists())
        self.assertEqual(self.hub('pending').stdout.strip(), 'nothing pending')

    def test_size_mismatch_is_not_reported_as_delivered(self):
        source = self.results({'video.mp4': 'frames'})
        result = self.hub('deliver', str(source), 'klone/proj/run-3', RSYNC_TRUNCATE='video.mp4')
        self.assertEqual(result.returncode, 75)
        self.assertIn('size check failed', result.stderr)
        self.assertNotIn('delivered', result.stdout)

    def test_subpath_cannot_escape_the_results_root(self):
        source = self.results({'a': 'a'})
        for bad in ('/abs', '../up', 'a/../../b'):
            self.assertNotEqual(self.hub('deliver', str(source), bad).returncode, 0, bad)


if __name__ == '__main__':
    unittest.main()
