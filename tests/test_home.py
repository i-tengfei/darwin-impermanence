"""The real /Users tree is never modified by unit tests."""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import reset
import test_reset


class AccountAlias(unittest.TestCase):
    user = argparse.Namespace(pw_dir='/Users/example', pw_name='example')
    gate = '/opt/di-test'

    def check(self, owner=0, link='/opt/di-test/live', parent_mode=0o755, writable=False):
        parent = argparse.Namespace(st_uid=0, st_mode=stat.S_IFDIR | parent_mode)
        alias = argparse.Namespace(st_uid=owner, st_mode=stat.S_IFLNK | 0o755)
        with patch('pathlib.Path.lstat', side_effect=[parent, alias]), \
             patch('reset.os.access', return_value=writable), \
             patch('reset.os.readlink', return_value=link):
            return reset.account_alias(self.user, self.gate)

    def test_exact_trusted_link(self):
        self.assertEqual(self.check(), '/Users/example')
        for overrides in [dict(owner=501), dict(link='/opt/other/live'),
                          dict(parent_mode=0o775), dict(writable=True)]:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.check(**overrides)

    def test_reject_nonstandard_account_paths(self):
        for path in ['/Users/other', '/private/tmp/example', '/Users/../Users/example']:
            user = argparse.Namespace(pw_name='example', pw_dir=path)
            with self.assertRaises(ValueError):
                reset.account_alias(user, self.gate)
        with self.assertRaises(ValueError):
            reset.account_alias(self.user, None)

    def test_external_policy_only(self):
        paths = ('/Users/example', '/Users/Shared/d/data', '/Users/Shared/d/state', self.gate)
        reset.validate_alias_policy('/nix/store/example.json', *paths)
        for path in (*paths, '/users/EXAMPLE'):
            with self.assertRaises(ValueError):
                reset.validate_alias_policy(path+'/policy.nix', *paths)


@unittest.skipUnless(sys.platform == 'darwin' and os.getuid() != 0, 'unprivileged Darwin user')
class HomeGuard(unittest.TestCase):
    setUp = test_reset.Reset.setUp

    def test_home_protection_required_before_enrollment(self):
        for options in [dict(home_alias=True), dict(home_alias=True, allow_home=True),
                        dict(home_alias=True, allow_home=True, publish_at='/opt/no-such-gate')]:
            with self.assertRaises((ValueError, OSError)):
                test_reset.Reset.action(self, 'enroll', **options)
        self.assertFalse(self.state.exists())

    def test_existing_gate_cannot_be_used_as_unprotected_root(self):
        account = self.base/'account'
        account.symlink_to('/opt/di-test/live')
        with patch('reset.pwd.getpwuid', return_value=argparse.Namespace(pw_dir=str(account))), \
             self.assertRaisesRegex(ValueError, 'home-alias'):
            test_reset.Reset.action(self, 'enroll', publish_at='/opt/di-test')
        self.assertFalse(self.state.exists())

    def test_recorded_alias_cannot_be_omitted(self):
        test_reset.Reset.action(self, 'enroll')
        path = self.state/'enrollment.json'
        reg = json.loads(path.read_text())
        reg['homeAlias'] = '/Users/example'
        path.write_text(json.dumps(reg))
        for cmd in ['reset', 'boot', 'rollback', 'disarm', 'enroll']:
            with self.assertRaisesRegex(ValueError, '入口与登记不符'):
                test_reset.Reset.action(self, cmd)
        self.assertEqual(json.loads(path.read_text()), reg)

    def test_session_started_while_alias_closed_blocks_publication(self):
        # Exercise the transaction code with a synthetic enrollment, real descriptors
        # and no access to the machine's account database or /Users hierarchy.
        test_reset.Reset.action(self, 'enroll')
        path = self.state/'enrollment.json'
        reg = json.loads(path.read_text())
        gate = '/opt/di-test'
        alias = str(self.base/'closed')
        reg.update(homeAlias=alias, publishAt=gate, ready='one')
        path.write_text(json.dumps(reg))
        args = argparse.Namespace(root=str(self.root), policy=str(self.policy),
                                  publish_at=gate, snapshot=False)
        with patch('reset.account_alias', return_value=alias), \
             patch('reset.check_session', side_effect=ValueError('active session')), \
             patch('publication.update') as publish:
            for cmd in ['boot', 'enroll', 'disarm', 'reset']:
                args.command = cmd
                fd = os.open(self.root, reset.OPEN)
                state = os.open(self.state, reset.OPEN)
                try:
                    with self.assertRaisesRegex(ValueError, 'active session'):
                        reset.operate(args, fd, state, True, alias)
                finally:
                    os.close(state)
                    os.close(fd)
            publish.assert_not_called()
        self.assertEqual(json.loads(path.read_text()), reg)
