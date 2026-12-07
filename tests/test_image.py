import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import image
import image_worker
import reset
from inventory import Policy, OPEN


class Image(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.root = self.base / 'fixture'
        self.root.mkdir()
        self.fd = os.open(self.root, OPEN)
        self.addCleanup(os.close, self.fd)
        self.policy = Policy(dict(directories=['docs'], files=['.config/keep']))
        (self.root/'docs').mkdir()
        (self.root/'docs/retained').write_text('ok')
        (self.root/'.config').mkdir()
        (self.root/'.config/keep').write_text('config')
        (self.root/'.config/drop').write_text('other')
        (self.root/'old').mkdir()
        (self.root/'old/link').symlink_to(self.root/'docs')
        (self.root/'old/file').write_text('drop')

    def test_selective_pruning(self):
        keep = self.root/'docs/retained'
        before = keep.stat().st_ino
        self.assertEqual(image_worker.prune(self.fd, self.policy, False), 4)
        self.assertTrue((self.root/'old/link').exists())
        self.assertEqual(image_worker.prune(self.fd, self.policy, True), 4)
        self.assertEqual(before, keep.stat().st_ino)
        self.assertEqual((self.root/'.config/keep').read_text(), 'config')
        self.assertFalse((self.root/'.config/drop').exists())
        self.assertFalse((self.root/'old').exists())

    def test_ambiguous_and_empty_matches(self):
        for name in ['absent', 'DOCS', 'old/link', '.fseventsd/file']:
            with self.assertRaises(ValueError):
                image_worker.prune(self.fd, Policy(dict(files=[name])), True)
            self.assertTrue((self.root/'old/file').exists())

    def test_links_cannot_cross_boundary(self):
        os.link(self.root/'docs/retained', self.root/'loose')
        with self.assertRaisesRegex(ValueError, '硬链接'):
            image_worker.prune(self.fd, self.policy, True)
        self.assertTrue((self.root/'loose').exists())

    def test_no_metadata_spoof(self):
        (self.root/'.fseventsd').symlink_to(self.root/'docs')
        with self.assertRaisesRegex(ValueError, '元数据'):
            image_worker.prune(self.fd, self.policy, True)

    def test_inaccessible_or_cloud_stops_before_changes(self):
        (self.root/'Library/CloudStorage').mkdir(parents=True)
        with self.assertRaises(ValueError):
            image_worker.prune(self.fd, self.policy, True)
        self.assertTrue((self.root/'.config/drop').exists())

    def test_recover_either_side_of_swap(self):
        for swapped in [False, True]:
            token = uuid.uuid4().hex
            archive = token + '.asif'
            (self.root/image.ACTIVE).write_text('original')
            (self.root/archive).write_text('candidate')
            old, new = [reset.lookup(self.fd, name) for name in (image.ACTIVE, archive)]
            reg = dict(armed=True, pending=dict(before=old, after=new, generation=token, previous=None))
            if swapped:
                image.swap(self.fd, archive, old, new)
            image.undo(self.fd, reg)
            self.assertEqual((self.root/image.ACTIVE).read_text(), 'original')
            self.assertFalse(reg['armed'])
            self.assertIsNone(reg['pending'])

    def test_reject_wrong_image(self):
        with self.assertRaisesRegex(ValueError, '恢复对象'):
            image.undo(self.fd, dict(pending=dict(generation=uuid.uuid4().hex, before=[99])))

    def test_device_binding(self):
        info = dict(DeviceNode='/dev/disk8s1')
        with patch('image.file_id'), patch('image.volume', return_value=info), \
                patch('image.attachments', return_value=[[{'dev-entry':'/dev/disk7s1',
                                                           'mount-point':str(self.root)}]]):
            with self.assertRaisesRegex(ValueError, '设备映射'):
                image.verify(self.base, self.root, 501, 'same-uuid')

    def test_forbid_existing_root(self):
        with self.assertRaisesRegex(ValueError, '全新'):
            image.initialize(None, None, self.root, self.base/'state')
        self.assertFalse((self.base/'state').exists())

    def test_no_shared_or_home_policy(self):
        args = SimpleNamespace(root='/Users/example', state='/opt/di-check', allow_home=True,
                               policy='/Users/example/policy.json')
        user = SimpleNamespace(pw_dir=args.root, pw_name='example')
        with self.assertRaisesRegex(ValueError, '清单'):
            image.validate_paths(args, user)
        args.policy = None
        args.allow_home = False
        with self.assertRaisesRegex(ValueError, '许可'):
            image.validate_paths(args, user)

    def test_preview_excludes_only_verified_metadata(self):
        from inventory import Inventory
        self.assertTrue(image_worker.metadata('.fseventsd', SimpleNamespace(st_mode=0o40700, st_uid=0)))
        with self.assertRaises(ValueError):
            image_worker.metadata('.fseventsd', SimpleNamespace(st_mode=0o40700, st_uid=501))
        data = Inventory(self.root, self.policy, metadata=image_worker.metadata).scan()
        self.assertFalse(data['issues'])
        self.assertTrue(any(r['path'] == 'old' and r['action'] == 'drop' for r in data['rows']))

    def test_offline_stub_requires_exact_search_only_permissions(self):
        with patch('image.trusted') as trusted, patch('image.os.path.ismount', return_value=False):
            with self.assertRaisesRegex(ValueError, '为空'):
                image.stub(self.root)
            trusted.assert_called_once_with(self.root, 0o111)
            empty = self.base/'empty'
            empty.mkdir()
            self.assertEqual(image.stub(empty), reset.identity(empty.lstat()))

    def test_recover_before_clone_keeps_active_image(self):
        (self.root/image.ACTIVE).write_text('original')
        before = reset.lookup(self.fd, image.ACTIVE)
        reg = dict(armed=True, pending=dict(before=before, generation=uuid.uuid4().hex, previous=None))
        image.undo(self.fd, reg)
        self.assertFalse(reg['armed'])
        self.assertEqual(reset.lookup(self.fd, image.ACTIVE), before)

    def test_same_boot_before_first_reset_does_not_mount(self):
        user = SimpleNamespace(pw_uid=501, pw_name='example')
        args = SimpleNamespace(command='boot', size_mib=192, policy='/external.json')
        reg = dict(binding=[str(self.root),501,[],user.pw_name,192], backend='apfs-image',
                   pending=None, ready=None, active=[1], armed=True, boot='now',
                   policy=reset.fingerprint(self.policy))
        with patch('image.read_json', return_value=reg), patch('image.file_id', return_value=[1]), \
             patch('image.boot_id', return_value='now'), patch('image.worker', return_value=self.policy.spec), \
             patch('image.attach') as attach, patch('image.swap') as swap:
            result = image.operate(args, user, self.root, self.base, True, self.fd, self.fd)
            self.assertEqual(result['result'], 'already-processed')
            attach.assert_not_called()
            swap.assert_not_called()
            reg['policy'] = 'unexpected'
            with self.assertRaisesRegex(ValueError, '规则'):
                image.operate(args, user, self.root, self.base, True, self.fd, self.fd)
            attach.assert_not_called()
            swap.assert_not_called()
