import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
EXAMPLE = BASE / 'examples' / 'policy.nix'
sys.path.insert(0, str(BASE / 'src'))
from inventory import Policy, Inventory, load_policy
from main import prepare, render


class Preview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base/'home'
        self.home.mkdir()
        for path in ('work/.git/HEAD', 'work/artifact', '.cfg/keep', '.cfg/extra', '.secret', '文 稿'):
            f = self.home/path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b'abc')
        (self.base/'external').write_bytes(b'outside')
        (self.home/'redirect').symlink_to(self.base)
        (self.home/'dangling').symlink_to(self.base/'absent')
        self.rules = Policy({'directories': ['work'], 'files': ['.cfg/keep', 'missing']})

    def scan(self, **kwargs):
        return prepare(Inventory(str(self.home), self.rules, **kwargs).scan())

    def test_preview_is_read_only(self):
        def snapshot():
            return [(str(p), p.lstat().st_ino, p.lstat().st_mtime_ns, p.lstat().st_mode)
                    for p in sorted(self.home.rglob('*'))]
        before = snapshot()
        d = self.scan()
        self.assertEqual(snapshot(), before)
        self.assertEqual(d['totals'], {'keep': 9, 'drop': 9})
        self.assertEqual(d['unseen'], ['missing'])
        self.assertEqual({r['path'] for r in d['rows'] if r['action']=='keep'}, {'work','.cfg/keep'})
        self.assertEqual(sum(r['links'] for r in d['rows']), 2)
        self.assertEqual((self.base/'external').read_bytes(), b'outside')

    def test_expand_and_diff(self):
        d = self.scan(before=Policy({'files':['work/artifact','.secret']}), expand=['work/.git'])
        self.assertEqual(d['totals'], {'keep':9,'drop':9})
        out = json.loads(render(d, 'diff', 'json'))
        self.assertEqual({r['path'] for r in out['rows']}, {'work/.git/HEAD','.secret','.cfg/keep'})

    def test_ambiguity_and_conflicts(self):
        self.rules = Policy({'files':['redirect/external','work','dangling','文 稿','missing']})
        d = self.scan()
        self.assertEqual(sum(d['issues'].values()), 3)
        self.assertEqual(d['totals']['keep'], 3)
        self.rules = Policy({'directories':['WORK']})
        self.assertEqual(self.scan()['totals']['keep'], 0)
        self.assertTrue(self.scan()['issues'])

    def test_bad_declarations(self):
        for paths in [[],[''],['/foo'],['..'],['a//b'],['.'],['abc/'],['~'],['a','a'],
                      ['a/b','a'],['a','a/b'],['A','a'],['é','e\u0301'],['a\0b']]:
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                Policy({'directories':paths})
        with self.assertRaises(ValueError):
            Policy({'file':['x']})

    def test_coverage_gaps(self):
        original = os.open
        def deny(path, *args, **kwargs):
            if path == 'work':
                raise PermissionError(13,'denied')
            return original(path,*args,**kwargs)
        with patch('inventory.os.open',side_effect=deny):
            result = self.scan()
        self.assertEqual(result['issues'], {'EACCES':1})
        self.assertEqual(result['totals']['keep'], 3)
        with patch('inventory.os.fstat',return_value=type('Other',(),{'st_dev':-1})):
            result = self.scan()
            self.assertEqual(result['totals'], {'keep':0,'drop':0})
            self.assertTrue(result['issues']['外部挂载'])

    def test_html_escape_and_hardlinks(self):
        (self.home/'<script>测试').touch()
        os.link(self.home/'work/artifact',self.home/'other')
        d = self.scan()
        self.assertEqual(sum(r['hardlinks'] for r in d['rows']),2)
        html = render(d,'dry-run','html')
        self.assertNotIn('<script>测试',html)
        self.assertIn(r'\u003cscript>',html)
        self.assertNotIn('/*INVENTORY*/',html)

    def test_cli(self):
        cli = str(BASE/'darwin-impermanence')
        for command in ('audit','status','dry-run','diff'):
            opts = ['--against',str(EXAMPLE)] if command == 'diff' else []
            result = subprocess.run([cli,command,'--policy',str(EXAMPLE),'--root',str(self.home),'--format','json',*opts],
                                    capture_output=True,check=True)
            d=json.loads(result.stdout)
            self.assertEqual(d['command'],command)
            if command=='diff':
                self.assertEqual(d['rows'],[])
        for command in ('clean','apply','reset'):
            self.assertNotEqual(subprocess.run([cli,command,'--root',str(self.home)],capture_output=True).returncode,0)

    def test_policy_is_supplied_by_caller(self):
        args = [str(BASE/'darwin-impermanence'), 'dry-run', '--root', str(self.home), '--format', 'json']
        env = os.environ.copy()
        env.pop('DI_POLICY', None)
        local = self.base/'policy.json'
        local.write_text(json.dumps(self.rules.spec))
        def run(*extra):
            return subprocess.run([*args, *extra], env=env, capture_output=True, cwd=self.base)
        missing = run()
        self.assertEqual(missing.returncode, 2)
        self.assertIn(b'--policy', missing.stderr)
        self.assertEqual(missing.stdout, b'')
        env['DI_POLICY'] = str(local)
        self.assertEqual(json.loads(run().stdout)['totals']['keep'], 9)
        self.assertEqual(json.loads(run('--policy', str(EXAMPLE)).stdout)['totals']['keep'], 0)
        self.assertEqual(run('--policy', 'missing.json').returncode, 2)

    def test_nix_and_json(self):
        rules=load_policy(EXAMPLE)
        target=self.base/'p.json'
        target.write_text(json.dumps(rules.spec))
        self.assertEqual(rules.rules,load_policy(target).rules)
        self.assertIn('Documents',rules.rules)

    def test_empty_directory_and_old_conflict(self):
        (self.home/'empty').mkdir()
        d = self.scan(before=Policy({'files':['work']}), expand=['empty'])
        self.assertEqual(d['totals'], {'keep':9,'drop':9})
        self.assertEqual(next(r for r in d['rows'] if r['path']=='empty')['action'], 'drop')
        self.assertEqual(d['issues'], {'旧清单冲突':1})

    def test_old_type_conflict_above_new_file(self):
        d = self.scan(before=Policy({'files':['.cfg']}))
        self.assertEqual(d['totals'], {'keep':9,'drop':9})
        self.assertIn('未核实', render(d,'diff','text'))

    def test_local_policy_scoped_to_its_directory(self):
        folder = self.base/'rules'
        folder.mkdir()
        rule = folder/'policy.nix'
        rule.write_text('builtins.fromJSON (builtins.readFile ./policy.local.json)')
        with self.assertRaises(ValueError):
            load_policy(rule)
        local = folder/'policy.local.json'
        local.write_text(json.dumps({'files':['私人文件']}))
        self.assertEqual(load_policy(rule).rules, {'私人文件':'file'})
        (folder/'other.json').write_text(json.dumps({'files':['not-allowed']}))
        rule.write_text('builtins.fromJSON (builtins.readFile ./other.json)')
        with self.assertRaises(ValueError):
            load_policy(rule)
