"""只读遍历。规则祖先分层列出，其余子树按路径聚合，内存与文件总数无关。"""
import errno
import json
import os
import stat
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

OPEN = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
DATALESS = getattr(stat, 'SF_DATALESS', 0x40000000)
# 展开常见混合用途目录，便于看见声明遗漏，不改变规则。
EXPAND = {'.config', '.ssh', '.local', 'Library', 'Library/Developer',
          'Library/Developer/Xcode', 'Library/Application Support',
          'Library/Application Support/Google', 'Library/Android',
          'Library/Containers', 'Library/Group Containers'}


def canonical(s):
    return unicodedata.normalize('NFD', s).casefold()


def components(path):
    if not isinstance(path, str) or any(not x or x in ('.', '..', '~')
                                       for x in path.split('/')) or '\x00' in path:
        raise ValueError(f'需要相对于主目录的有效路径 {path!r}')
    return path.split('/')


def parents(name):
    parts = components(name)
    return {'/'.join(parts[:i]) for i in range(1, len(parts))}


def load_policy(file):
    data = Path(file).read_bytes()
    if str(file).endswith('.json'):
        return Policy(json.loads(data))
    cmd = ['nix-instantiate', '--eval', '--strict', '--json', '--restrict-eval',
           '--store', 'dummy://', '--readonly-mode', '--option', 'flake-registry', '',
           '--option', 'allow-import-from-derivation', 'false', '-']
    # 相对路径以清单所在目录为准，只放行同目录的本机明细，不开放整个主目录。
    directory = Path(file).resolve().parent
    local = directory / 'policy.local.json'
    if local.is_file() and not local.is_symlink():
        cmd[-1:-1] = ['-I', str(local)]
    proc = subprocess.run(cmd, input=data, cwd=directory, capture_output=True, timeout=20,
                          env={**os.environ, 'NIX_PATH': ''})
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors='replace')[:1500])
    return Policy(json.loads(proc.stdout))


class Policy:
    def __init__(self, spec):
        if not isinstance(spec, dict) or set(spec) - {'files', 'directories'}:
            raise ValueError('声明只接受 directories 和 files')
        self.rules, self.spelling, self.branches = {}, {}, set()
        for group, kind in [('directories', 'dir'), ('files', 'file')]:
            if not isinstance(spec.get(group, []), list):
                raise ValueError(f'{group} 必须为列表')
            for path in spec.get(group, []):
                prefixes = parents(path)
                if path in self.rules or path in self.branches or prefixes & self.rules.keys():
                    raise ValueError(f'声明重复或嵌套 {path!r}')
                for part in prefixes | {path}:
                    if self.spelling.setdefault(canonical(part), part) != part:
                        raise ValueError(f'路径大小写或 Unicode 拼写冲突 {part!r}')
                self.rules[path] = kind
                self.branches.update(prefixes)
        if not self.rules:
            raise ValueError('拒绝空清单，请至少声明一个保留项')
        self.spec = spec

    def classify(self, name, kind):
        for path in sorted(parents(name) | {name}, key=len):
            if self.spelling.get(canonical(path), path) != path:
                return 'unknown', '路径大小写或 Unicode 拼写不一致'
            rule = self.rules.get(path)
            if rule:
                if (path == name and kind != rule) or (path != name and rule != 'dir'):
                    return 'unknown', '声明类型与实际对象冲突'
                return 'keep', path
        if name in self.branches:
            if kind != 'dir':
                return 'unknown', '声明的父路径并非真实目录'
            return 'parent', '只需要目录结构'
        return 'drop', '未声明'


def kind_of(st):
    mode = st.st_mode
    return ('dir' if stat.S_ISDIR(mode) else 'file' if stat.S_ISREG(mode)
            else 'link' if stat.S_ISLNK(mode) else 'special')


class Inventory:
    def __init__(self, root, policy, before=None, expand=(), progress=False, metadata=None):
        self.metadata = metadata
        self.root = os.path.abspath(os.path.expanduser(root))
        self.policy, self.before = policy, before
        self.split = EXPAND | policy.branches | (before.branches if before else set())
        for name in expand:
            self.split |= parents(name) | {name}
        self.rows = []
        self.issues = Counter()
        self.samples = []
        self.seen = set()
        self.visits = 0
        self.progress = progress
        self.last = 0

    def issue(self, path, reason, row=None):
        self.issues[reason] += 1
        if len(self.samples) < 100:
            self.samples.append([path, reason])
        if row is not None:
            row['skipped'] += 1
            row['problems'][reason] += 1
        else:
            self.rows.append(dict(path=path, kind='unknown', action='unknown',
                                  reason=reason, previous='unknown', count=0, bytes=0, allocated=0,
                                  skipped=1, problems={reason: 1}, links=0, hardlinks=0))

    def scan(self):
        start = time.monotonic()
        root = os.open(self.root, OPEN)
        try:
            self.device = os.fstat(root).st_dev
            self.walk(root, '', None)
        finally:
            os.close(root)
        if self.progress:
            print(f'已检查 {self.visits:,} 个目录项', file=sys.stderr)
        return dict(root=self.root, policy=self.policy.spec, rows=self.rows,
                    previousPolicy=self.before.spec if self.before else None,
                    unseen=sorted(self.policy.rules.keys() - self.seen),
                    issues=dict(self.issues), samples=self.samples, visited=self.visits,
                    seconds=round(time.monotonic()-start, 2),
                    timestamp=time.strftime('%Y-%m-%d %H:%M:%S %z'))

    def walk(self, fd, prefix, aggregate):
        with os.scandir(fd) as entries:
            for ent in entries:
                self.visits += 1
                if self.progress and self.visits % 8192 == 0 and time.monotonic()-self.last > 3:
                    self.last = time.monotonic()
                    print(f'检查中 {self.visits:,} 项 · {prefix.split("/")[0]!r}', file=sys.stderr, flush=True)
                path = prefix + '/' + ent.name if prefix else ent.name
                try:
                    st = ent.stat(follow_symlinks=False)
                except OSError as e:
                    self.issue(path, errno.errorcode.get(e.errno, 'IO'), aggregate)
                    continue
                kind = kind_of(st)
                if st.st_dev != self.device or (kind == 'dir' and getattr(st, 'st_flags', 0) & DATALESS):
                    self.issue(path, '外部挂载' if st.st_dev != self.device else '未下载的云目录', aggregate)
                    continue
                if not prefix and self.metadata and self.metadata(ent.name, st):
                    continue
                row = aggregate
                if row is None:
                    self.seen.add(path)
                    action, reason = self.policy.classify(path, kind)
                    previous = self.before.classify(path, kind)[0] if self.before else action
                    if kind == 'dir' and path in self.split and action != 'unknown':
                        # 细分时只统计子项，空目录自身仍应在预览中可见。
                        start = len(self.rows)
                        self.enter(fd, ent.name, path, st, None)
                        if len(self.rows) != start or action == 'parent':
                            continue
                        if previous == 'parent':
                            previous = 'drop'
                    row = dict(path=path, kind=kind, action=action, reason=reason,
                               previous=previous, count=0, bytes=0, allocated=0, skipped=0,
                               problems=Counter(), links=0, hardlinks=0)
                    self.rows.append(row)
                    if action == 'unknown':
                        self.issue(path, reason, row)
                        continue
                    if previous == 'unknown':
                        self.issue(path, '旧清单冲突', row)
                row['count'] += 1
                if kind == 'file':
                    row['bytes'] += st.st_size
                    row['allocated'] += st.st_blocks * 512
                    row['hardlinks'] += int(st.st_nlink > 1)
                elif kind == 'link':
                    row['links'] += 1
                elif kind == 'dir':
                    self.enter(fd, ent.name, path, st, row)

    def enter(self, fd, name, path, prev, row):
        try:
            child = os.open(name, OPEN, dir_fd=fd)
            try:
                now = os.fstat(child)
                if (prev.st_dev, prev.st_ino) != (now.st_dev, now.st_ino):
                    self.issue(path, '扫描中路径变化', row)
                    return
                self.walk(child, path, row)
            finally:
                os.close(child)
        except OSError as e:
            self.issue(path, errno.errorcode.get(e.errno, 'IO'), row)
