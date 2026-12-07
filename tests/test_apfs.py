import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import apfs
import reset
import test_reset


@unittest.skipUnless(sys.platform == 'darwin' and os.getuid() != 0, 'unprivileged Darwin user')
class APFS(unittest.TestCase):
    setUp = test_reset.Reset.setUp

    def action(self, cmd, **kwargs):
        return test_reset.Reset.action(self, cmd, backend='apfs-swap', **kwargs)

    def test_metadata_swap_and_history(self):
        doc = self.root/'Documents/中文'
        doc.chmod(0o640)
        alias = doc.with_name('alias')
        os.link(doc, alias)
        ref = doc.with_name('ref')
        ref.symlink_to(self.outside)
        subprocess.run(['/usr/bin/xattr','-w','com.example.test','data',doc],check=True)
        before = self.root.stat().st_ino
        self.action('enroll')
        with self.assertRaises(ValueError):
            self.action('ready')
        with doc.open('a') as old:
            result = self.action('reset')
            old.write('old handle')
        self.assertNotEqual(self.root.stat().st_ino, before)
        self.assertTrue(doc.samefile(alias))
        self.assertEqual(doc.stat().st_mode & 0o777,0o640)
        self.assertTrue(ref.is_symlink())
        self.assertEqual(self.outside.read_text(),'safe')
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr','-p','com.example.test',doc]).strip(),b'data')
        self.assertEqual(doc.read_text(), 'Documents/中文')
        self.assertFalse((self.root/'loose').exists())
        self.assertEqual(self.action('ready')['result'],'ready')
        self.assertEqual(self.action('boot')['result'],'already-processed')
        doc.write_text('new data')
        self.action('rollback')
        self.assertEqual(self.root.stat().st_ino, before)
        self.assertTrue(doc.read_text().endswith('old handle'))
        self.assertEqual((self.state/result['generation']/'tree/Documents/中文').read_text(),'new data')
        with self.assertRaises(ValueError):
            self.action('ready')

    def test_guard_rejects_stale_boot_and_policy(self):
        self.action('enroll')
        self.action('reset')
        self.boot.return_value='two'
        with self.assertRaises(ValueError):
            self.action('ready')
        self.assertEqual(self.action('boot')['result'],'unchanged')
        self.policy.write_text('{"files":["different"]}')
        with self.assertRaises(ValueError):
            self.action('ready')
        with self.assertRaises(ValueError):
            test_reset.Reset.action(self,'reset')

    def test_crash_after_exchange(self):
        self.action('enroll')
        exchange = apfs.exchange
        def interrupt(*args):
            exchange(*args)
            raise SystemExit()
        with patch('apfs.exchange',side_effect=interrupt), self.assertRaises(SystemExit):
            self.action('reset')
        self.assertFalse((self.root/'loose').exists())
        self.action('recover')
        self.assertTrue((self.root/'loose').exists())
        self.assertFalse(self.action('history')['armed'])

    def test_crash_before_exchange(self):
        self.action('enroll')
        with patch('apfs.exchange',side_effect=SystemExit), self.assertRaises(SystemExit):
            self.action('reset')
        self.assertTrue((self.root/'loose').exists())
        self.action('recover')
        self.assertTrue((self.root/'loose').exists())

    def test_multiple_swaps(self):
        self.action('enroll')
        self.action('reset')
        (self.root/'new').touch()
        self.action('reset')
        self.assertEqual(len(self.action('generations',confirm=False)['generations']), 2)
        self.action('rollback')
        self.assertEqual(len(self.action('generations',confirm=False)['generations']), 1)
        self.assertTrue((self.root/'new').exists())
        self.action('rollback')
        self.assertFalse((self.root/'new').exists())
        self.assertTrue((self.root/'loose').exists())

    def test_external_hardlink(self):
        os.link(self.root/'Documents/中文', self.base/'outside-link')
        with self.assertRaisesRegex(ValueError,'硬链接'):
            self.action('enroll')

    def test_clone_error_keeps_original(self):
        self.action('enroll')
        with patch('apfs.native',side_effect=OSError('denied')), self.assertRaises(OSError):
            self.action('reset')
        self.assertTrue((self.root/'loose').exists())
        self.assertIsNone(self.action('history')['pending'])

    def test_mutation_prevents_cutover(self):
        self.action('enroll')
        tree = apfs.tree
        def mutate(src, policy, target=None):
            out = tree(src,policy,target)
            if target is not None:
                (self.root/'.config/keep').write_text('changed')
            return out
        with patch('apfs.tree', side_effect=mutate), self.assertRaisesRegex(ValueError,'源目录'):
            self.action('reset')
        self.assertTrue((self.root/'loose').exists())

    def test_directory_and_file_acl_and_xattr(self):
        folder = self.root/'Documents'
        for entry in (folder, folder/'中文'):
            subprocess.run(['/bin/chmod','+a','everyone allow readattr',entry], check=True)
        def acl(entry):
            return subprocess.check_output(['/bin/ls','-lde',entry], text=True).splitlines()[1:]
        original = {entry: acl(entry) for entry in (folder, folder/'中文')}
        subprocess.run(['/usr/bin/xattr','-w','com.example.folder','directory',folder],check=True)
        self.action('enroll')
        self.action('reset')
        for entry in (folder, folder/'中文'):
            self.assertIn('allow readattr', str(original[entry]))
            self.assertEqual(acl(entry), original[entry])
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr','-p','com.example.folder',folder]).strip(),b'directory')
