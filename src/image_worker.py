"""Unprivileged policy evaluation and descriptor-relative pruning of a private clone."""
import json
import os
import sys
from collections import Counter
from pathlib import Path

from inventory import DATALESS, Policy, canonical, kind_of, load_policy
from reset import directory, identity, lookup, require

# Only authenticated volume metadata is exempt. A user-created lookalike stops reset.
METADATA = {'.fseventsd', '.Spotlight-V100', '.Trashes', '.TemporaryItems', '.DocumentRevisions-V100'}


def validate(policy):
    reserved = {canonical(s) for s in METADATA}
    require(not any(canonical(p.split('/')[0]) in reserved for p in policy.rules),
            '不能声明卷内部元数据')
    return policy


def metadata(name, st):
    if name not in METADATA:
        return False
    require(kind_of(st) == 'dir' and st.st_uid == 0 and not st.st_mode & 0o022,
            f'卷元数据不受保护 {name!r}')
    return True


def prune(root, policy, apply):
    validate(policy)
    device = os.fstat(root).st_dev
    matched, items, counts, links = set(), [], Counter(), {}

    def walk(fd, prefix, inherited=None):
        for name in sorted(os.listdir(fd)):
            path = prefix + name
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            kind = kind_of(st)
            require(st.st_dev == device and not getattr(st, 'st_flags', 0) & DATALESS,
                    f'嵌套卷或云占位项 {path!r}')
            if not prefix and metadata(name, st):
                continue
            require(canonical(path) not in ('library/cloudstorage', 'library/mobile documents'),
                    f'不支持同步根目录 {path!r}')
            if inherited:
                action = inherited
            else:
                action, reason = policy.classify(path, kind)
                require(action != 'unknown', f'{path!r} {reason}')
                if action == 'keep':
                    matched.add(path)
            if kind == 'dir':
                with directory(fd, [name]) as child:
                    require(identity(os.fstat(child)) == identity(st), '目录发生变化')
                    walk(child, path + '/', None if action == 'parent' else action)
            elif st.st_nlink > 1:
                key = (action, st.st_ino)
                counts[key] += 1
                links[key] = st.st_nlink
            if action == 'drop':
                items.append((path, identity(st), identity(os.fstat(fd)), kind))
    walk(root, '')
    require(matched, '没有任何保留声明命中，拒绝重置')
    require(counts == links, '硬链接跨越保留范围')
    if apply:
        for path, entry, parent, kind in items:
            *parts, name = path.split('/')
            with directory(root, parts) as fd:
                require(identity(os.fstat(fd)) == parent and lookup(fd, name) == entry,
                        '候选卷内容已变化')
                (os.rmdir if kind == 'dir' else os.unlink)(name, dir_fd=fd)
        require(not prune(root, policy, False), '候选卷仍含未声明数据')
    return len(items)


if __name__ == '__main__':
    require(os.geteuid() == os.getuid() != 0, '清单与清理必须由普通用户执行')
    action, arg = sys.argv[1:]
    if action == 'policy':
        print(json.dumps(validate(load_policy(Path(arg))).spec))
    else:
        require(action in ('scan', 'prune'), '未知操作')
        print(prune(int(arg), Policy(json.load(sys.stdin)), action == 'prune'))
