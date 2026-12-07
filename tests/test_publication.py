"""Use real APFS swaps and child processes. Only the tmpfs mount check is stubbed."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import apfs
import publication
import test_reset


@unittest.skipUnless(sys.platform == 'darwin' and os.getuid() != 0, 'unprivileged Darwin user')
class Publication(unittest.TestCase):
    def setUp(self):
        test_reset.Reset.setUp(self)
        self.mount = self.base/'gate'
        self.links = self.mount/'.links'
        self.links.mkdir(parents=True)
        self.live = self.mount/'live'
        self.live.symlink_to('.links/current')
        self.gate = '/opt/test-publication'
        original = publication.update
        def fixture(gate, backing, action):
            self.assertEqual(gate, self.gate)
            return original(self.mount, backing, action)
        for mock in (patch('publication.update', side_effect=fixture),
                     patch('publication.verify')):
            mock.start()
            self.addCleanup(mock.stop)

    def action(self, cmd, **kwargs):
        return test_reset.Reset.action(self, cmd, publish_at=self.gate, **kwargs)

    def test_first_access_during_swap_and_next_boot(self):
        self.action('enroll')
        self.assertFalse(self.live.exists())
        self.boot.return_value = 'two'
        real = apfs.exchange
        probe = """
from pathlib import Path
import sys
live = Path(sys.argv[1])
for attempt in [lambda: (live/'loose').read_text(),
                lambda: (live/'.config/keep').write_text('v2'),
                lambda: (live/'other').mkdir(parents=True)]:
    try:
        attempt()
    except (FileNotFoundError, FileExistsError, PermissionError):
        continue
    raise AssertionError('early access succeeded')
"""
        def exchange(*args):
            subprocess.run([sys.executable, '-B', '-c', probe, str(self.live)], check=True)
            real(*args)
            self.assertFalse(self.live.exists())
        with patch('apfs.exchange', side_effect=exchange) as swap:
            self.action('boot')
            swap.assert_called_once()
        self.assertTrue(self.live.samefile(self.root))
        self.assertFalse((self.live/'loose').exists())
        (self.live/'.config/keep').write_text('v3')
        (self.live/'extra').write_text('same boot')
        self.action('boot')
        self.assertTrue((self.live/'extra').exists())
        (self.links/'current').unlink()  # the prior tmpfs disappears
        self.boot.return_value = 'three'
        with self.assertRaises(ValueError):
            self.action('ready')
        self.action('boot')
        self.assertEqual((self.live/'.config/keep').read_text(), 'v3')
        self.assertFalse((self.live/'extra').exists())
        self.action('rollback')
        self.assertFalse(self.live.exists())
        self.assertTrue((self.root/'extra').exists())

    def test_writer_bypassing_gate_causes_undo(self):
        self.action('enroll')
        real = apfs.exchange
        def exchange(*args):
            if (self.root/'loose').exists():
                subprocess.run([sys.executable, '-B', '-c',
                                "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text('v2')",
                                str(self.root/'.config/keep')], check=True)
            real(*args)
        with patch('apfs.exchange', side_effect=exchange), self.assertRaisesRegex(ValueError, '撤销交换'):
            self.action('reset')
        self.assertEqual((self.root/'.config/keep').read_text(), 'v2')
        self.assertFalse(self.live.exists())
        self.assertFalse(self.action('history')['armed'])

    def test_publish_failure_retries_only_link(self):
        self.action('enroll')
        with patch('publication.os.symlink', side_effect=OSError('full')), self.assertRaises(OSError):
            self.action('reset')
        with self.assertRaises(OSError):
            self.action('ready')
        (self.root/'later').touch()
        self.action('boot')
        self.assertTrue((self.live/'later').exists())
        self.assertEqual(len(self.action('generations')['generations']), 1)
        self.action('disarm')
        self.assertFalse(self.live.exists())

    def test_crash_does_not_expose_tree(self):
        self.action('enroll')
        self.action('reset')
        (self.live/'extra').touch()
        with patch('apfs.exchange', side_effect=SystemExit), self.assertRaises(SystemExit):
            self.action('reset')
        self.assertFalse(self.live.exists())
        self.action('recover')
        self.assertFalse(self.live.exists())

    def test_gate_must_match_and_be_mounted(self):
        self.action('enroll')
        with self.assertRaisesRegex(ValueError, '发布入口'):
            test_reset.Reset.action(self, 'reset')
        with patch('publication.verify', side_effect=OSError('not mounted')), self.assertRaises(OSError):
            self.action('reset')
        self.assertTrue((self.root/'loose').exists())
        (self.links/'current').symlink_to(self.outside)
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.action('reset')
        self.assertTrue(self.live.samefile(self.outside))

    def test_unchanged_tree_still_publishes(self):
        self.action('enroll')
        self.action('reset')
        (self.links/'current').unlink()
        self.boot.return_value = 'two'
        self.assertEqual(self.action('boot')['result'], 'unchanged')
        self.assertEqual(self.action('ready')['result'], 'ready')
        self.assertTrue(self.live.samefile(self.root))
