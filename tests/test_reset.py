import argparse
import json
import os
import pwd
from pathlib import Path
import sys
import subprocess
import time
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import reset
import apfs


@unittest.skipUnless(sys.platform == 'darwin' and os.getuid() != 0, 'Darwin user required')
class Reset(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.root = self.base/'home'
        self.state = self.base/'vault'
        self.policy = self.base/'policy.json'
        self.policy.write_text(json.dumps({'directories':['Documents'], 'files':['.config/keep']}))
        for path in ['Documents/中文', '.config/keep', '.config/drop', 'cache/data', 'loose']:
            file = self.root/path
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(path)
        self.outside = self.base/'outside'
        self.outside.write_text('safe')
        (self.root/'pointer').symlink_to(self.outside)
        (self.root/'dangling').symlink_to('missing')
        self.identity = (self.root/'cache/data').stat().st_ino
        mock = patch('reset.boot_id', return_value='one')
        self.boot = mock.start()
        self.addCleanup(mock.stop)

    def action(self, cmd, **kwargs):
        opts = dict(command=cmd, root=str(self.root), state=str(self.state),
                    policy=str(self.policy), confirm=True, allow_home=False, snapshot=False)
        opts.update(kwargs)
        return reset.execute(argparse.Namespace(**opts))

    def test_boot_once_and_restore(self):
        self.assertEqual(self.action('enroll')['wouldMove'], 5)
        self.assertEqual(self.action('boot')['result'], 'already-processed')
        self.boot.return_value = 'two'
        self.assertEqual(self.action('boot')['moved'], 5)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['.config', 'Documents'])
        self.assertEqual((self.root/'.config/keep').read_text(), '.config/keep')
        self.assertEqual((self.root/'Documents/中文').read_text(), 'Documents/中文')
        self.assertEqual(self.outside.read_text(), 'safe')
        (self.root/'new').touch()
        self.assertEqual(self.action('boot')['result'], 'already-processed')
        self.action('rollback', policy=None)
        self.assertFalse((self.root/'new').exists())
        self.assertTrue((self.root/'dangling').is_symlink())
        self.assertEqual((self.root/'cache/data').stat().st_ino, self.identity)
        self.assertFalse(self.action('history')['armed'])

    def test_no_implicit_enrollment_or_home(self):
        with self.assertRaises(ValueError):
            self.action('enroll', confirm=False)
        with self.assertRaises(ValueError):
            self.action('enroll', root=pwd.getpwuid(os.getuid()).pw_dir)
        with self.assertRaises(ValueError):
            self.action('enroll', root='/')
        with self.assertRaises(ValueError):
            self.action('enroll', state=str(self.root/'nested'))
        with self.assertRaises(OSError):
            self.action('boot')
        self.assertFalse(self.state.exists())

    def test_changed_policy_or_unmatched(self):
        self.action('enroll')
        self.policy.write_text('{"files":["missing"]}')
        for command in ['enroll','reset']:
            with self.assertRaises(ValueError):
                self.action(command)
        self.assertTrue((self.root/'loose').exists())

    def test_replaced_root_and_links(self):
        self.action('enroll')
        old = self.base/'old'
        self.root.rename(old)
        self.root.mkdir()
        with self.assertRaises(ValueError):
            self.action('reset')
        self.root.rmdir()
        self.root.symlink_to(old)
        with self.assertRaises(ValueError):
            self.action('reset')
        self.assertTrue((old/'loose').exists())

    def test_type_mismatch_and_spelling(self):
        for name in ['documents', 'Documents', 'pointer', 'pointer/key']:
            self.policy.write_text(json.dumps({'files':[name,'.config/keep']}))
            with self.assertRaises(ValueError):
                self.action('enroll')

    def test_exchange_error_restores_source(self):
        self.action('enroll')
        real = apfs.exchange
        def fail(*args):
            real(*args)
            if not (self.root/'loose').exists():
                raise OSError('interrupted')
        with patch('apfs.exchange', side_effect=fail), self.assertRaises(OSError):
            self.action('reset')
        self.assertTrue((self.root/'.config/drop').exists())
        self.assertIsNone(self.action('history')['pending'])

    def test_crash_recovery_without_policy(self):
        self.action('enroll')
        real = apfs.exchange
        def interrupt(*args):
            real(*args)
            raise SystemExit()
        with patch('apfs.exchange', side_effect=interrupt), self.assertRaises(SystemExit):
            self.action('reset')
        self.assertTrue(self.action('history')['pending'])
        self.assertFalse((self.root/'.config/drop').exists())
        self.policy.unlink()
        self.assertEqual(self.action('boot')['result'], 'restored')
        self.assertTrue((self.root/'.config/drop').exists())
        self.assertEqual(self.action('recover')['result'], 'nothing-to-recover')

    def test_rollback_preserves_new_tree(self):
        self.action('enroll')
        generation = self.action('reset')['generation']
        (self.root/'loose').write_text('new data')
        self.action('rollback')
        self.assertEqual((self.root/'loose').read_text(), 'loose')
        self.assertEqual((self.state/generation/'tree/loose').read_text(), 'new data')

    def test_replaced_archive_is_rejected(self):
        self.action('enroll')
        archive = self.state/self.action('reset')['generation']/'tree'
        archive.rename(archive.with_name('saved'))
        archive.symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.action('rollback')
        self.assertTrue(archive.is_symlink())
        self.assertFalse((self.root/'loose').exists())

    def test_multiple_generations(self):
        self.action('enroll')
        self.action('reset')
        (self.root/'new').touch()
        self.action('reset')
        self.action('rollback')
        self.assertTrue((self.root/'new').exists())
        self.assertFalse((self.root/'loose').exists())
        self.action('rollback')
        self.assertTrue((self.root/'loose').exists())

    def test_snapshot_failure_and_disarm(self):
        self.action('enroll', snapshot=True)
        with patch('reset.snapshot', side_effect=OSError('denied')), self.assertRaises(OSError):
            self.action('reset', snapshot=True)
        self.assertTrue((self.root/'loose').exists())
        with self.assertRaises(ValueError):
            self.action('reset')
        self.action('disarm')
        with self.assertRaises(ValueError):
            self.action('reset', snapshot=True)

    def test_snapshot_must_be_new(self):
        with patch('reset.subprocess.check_output', return_value='com.apple.TimeMachine.old'), \
             patch('reset.subprocess.run'), self.assertRaises(ValueError):
            reset.snapshot(self.root)
        with patch('reset.subprocess.check_output', side_effect=['', 'com.apple.TimeMachine.new']), \
             patch('reset.subprocess.run'):
            self.assertEqual(reset.snapshot(self.root), 'com.apple.TimeMachine.new')

    def test_policy_must_survive(self):
        p = self.root/'policy.json'
        p.write_bytes(self.policy.read_bytes())
        with self.assertRaises(ValueError):
            self.action('enroll', policy=str(p))

    def test_nested_external_mount_is_blocked(self):
        original = reset.os.stat
        def mounted(name, *args, **kwargs):
            st = original(name, *args, **kwargs)
            if name == 'data':
                fields = list(st)
                fields[2] += 1
                return os.stat_result(fields)
            return st
        with patch('reset.os.stat', side_effect=mounted), self.assertRaises(ValueError):
            self.action('enroll')

    def test_real_home_session_guard(self):
        with patch('reset.subprocess.run', return_value=argparse.Namespace(returncode=1)), \
             patch('reset.subprocess.check_output', return_value=pwd.getpwuid(os.getuid()).pw_name+' ttys000'), \
             self.assertRaises(ValueError):
            reset.check_session(True)

    def test_gui_session_guard(self):
        with patch('reset.subprocess.run', return_value=argparse.Namespace(returncode=0)), \
             self.assertRaises(ValueError):
            reset.check_session(True)

    def test_invalid_enrollment_backend_leaves_state_intact(self):
        self.action('enroll')
        path = self.state/'enrollment.json'
        reg = json.loads(path.read_text())
        del reg['backend']
        for invalid in (reg, dict(reg, backend='tmpfs')):
            path.write_text(json.dumps(invalid))
            original = path.read_bytes()
            for cmd in set(reset.COMMANDS) - set(reset.IMAGE_ONLY):
                with self.assertRaisesRegex(ValueError, '后端无效'):
                    self.action(cmd)
            self.assertEqual(original, path.read_bytes())
            self.assertTrue((self.root/'loose').exists())

    def test_tmpfs_has_no_apfs_transactions(self):
        with self.assertRaisesRegex(ValueError, 'apfs-swap'):
            self.action('enroll', backend='tmpfs')
        self.assertFalse(self.state.exists())

    def test_boot_waits_for_concurrent_ready(self):
        self.action('enroll')
        self.boot.return_value = 'two'
        # Signal from boot_id, after the real ready command has taken its locks.
        code = """
import reset, sys
def pause():
    print('locked', flush=True)
    sys.stdin.readline()
    return 'two'
reset.boot_id = pause
sys.exit(reset.run(['ready', '--root', sys.argv[1], '--state', sys.argv[2],
                    '--policy', sys.argv[3]]))
"""
        with subprocess.Popen([sys.executable, '-B', '-c', code, self.root, self.state, self.policy],
                              cwd=Path(reset.__file__).parent, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as reader:
            try:
                self.assertEqual(reader.stdout.readline().strip(), 'locked')
                sleep = time.sleep
                def release(delay):
                    if reader.poll() is None:
                        reader.stdin.write('done\n')
                        reader.stdin.flush()
                        reader.wait(timeout=5)
                    sleep(delay)
                with patch('reset.sleep', side_effect=release) as wait:
                    self.assertEqual(self.action('boot')['result'], 'reset')
                    self.assertTrue(wait.called)
                self.assertEqual(reader.returncode, 2)
                self.assertIn('尚未完成重置', reader.stderr.read())
            finally:
                if reader.poll() is None:
                    reader.kill()
        self.assertEqual(self.action('ready')['result'], 'ready')
        self.assertEqual(len(self.action('generations')['generations']), 1)

    def test_boot_lock_timeout_preserves_state_and_releases_root(self):
        self.action('enroll')
        self.boot.return_value = 'two'
        for path in (self.root, self.state):
            with self.subTest(path=path):
                fd = os.open(path, reset.OPEN)
                try:
                    reset.fcntl.flock(fd, reset.fcntl.LOCK_SH | reset.fcntl.LOCK_NB)
                    with patch('reset.BOOT_LOCK_TIMEOUT', 0.05), self.assertRaises(TimeoutError):
                        self.action('boot')
                    self.assertTrue((self.root/'loose').exists())
                    self.assertIsNone(self.action('history')['ready'])
                finally:
                    os.close(fd)
        self.assertEqual(self.action('boot')['result'], 'reset')

    def test_boot_never_retries_transaction(self):
        self.action('enroll')
        self.boot.return_value = 'two'
        with patch('apfs.transact', side_effect=BlockingIOError()) as txn:
            with self.assertRaises(BlockingIOError):
                self.action('boot')
            txn.assert_called_once()

    def test_lock_across_states(self):
        self.action('enroll')
        fd = os.open(self.root, reset.OPEN)
        try:
            reset.fcntl.flock(fd, reset.fcntl.LOCK_EX | reset.fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.action('reset')
        finally:
            os.close(fd)
