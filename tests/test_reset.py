import argparse
import json
import os
import pwd
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import reset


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
        self.assertTrue((self.root/'new').exists())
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

    def test_error_restores_prefix(self):
        self.action('enroll')
        real = reset.move
        def fail(src, name, dst, target):
            if name == 'cache':
                raise OSError('interrupted')
            real(src, name, dst, target)
        with patch('reset.move', side_effect=fail), self.assertRaises(OSError):
            self.action('reset')
        self.assertTrue((self.root/'.config/drop').exists())
        self.assertIsNone(self.action('history')['pending'])

    def test_crash_recovery_without_policy(self):
        self.action('enroll')
        real = reset.move
        def interrupt(*args):
            real(*args)
            raise SystemExit()
        with patch('reset.move', side_effect=interrupt), self.assertRaises(SystemExit):
            self.action('reset')
        self.assertTrue(self.action('history')['pending'])
        self.assertFalse((self.root/'.config/drop').exists())
        self.policy.unlink()
        self.assertEqual(self.action('boot')['result'], 'restored')
        self.assertTrue((self.root/'.config/drop').exists())
        self.assertEqual(self.action('recover')['result'], 'nothing-to-recover')

    def test_rollback_never_overwrites(self):
        self.action('enroll')
        self.action('reset')
        new = self.root/'loose'
        new.write_text('new data')
        with self.assertRaises(ValueError):
            self.action('rollback')
        self.assertEqual(new.read_text(), 'new data')
        self.assertTrue((self.root/'cache/data').exists())
        new.rename(self.root/'renamed')
        self.action('recover')
        self.assertEqual(new.read_text(), 'loose')

    def test_symlink_parent_on_restore(self):
        self.action('enroll')
        self.action('reset')
        (self.root/'.config').rename(self.root/'real')
        (self.root/'.config').symlink_to(self.base)
        with self.assertRaises(ValueError):
            self.action('rollback')
        self.assertFalse((self.base/'drop').exists())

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

    def test_exclusive_move(self):
        fd = os.open(self.root, reset.OPEN)
        try:
            with self.assertRaises(FileExistsError):
                reset.move(fd, 'loose', fd, 'pointer')
            self.assertTrue((self.root/'pointer').is_symlink())
            self.assertTrue((self.root/'loose').exists())
        finally:
            os.close(fd)

    def test_lock_across_states(self):
        self.action('enroll')
        fd = os.open(self.root, reset.OPEN)
        try:
            reset.fcntl.flock(fd, reset.fcntl.LOCK_EX | reset.fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.action('reset')
        finally:
            os.close(fd)
