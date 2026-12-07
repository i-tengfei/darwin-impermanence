"""Build a separate APFS tree and exchange it with a quiescent, user-owned root."""
import contextlib
import ctypes as c
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import uuid

from inventory import DATALESS, OPEN, canonical, kind_of
from reset import (REGISTRY, check_session, directory, identity, lookup, plan,
                   read_json, require, write_json)

LIB = c.CDLL(None, use_errno=True)
RENAME_SWAP = 2
CLONE_NOFOLLOW_ACL = 1 | 4
COPYFILE_METADATA = 7


def native(name, *args):
    if getattr(LIB, name)(*args):
        code = c.get_errno()
        raise OSError(code, name + ': ' + os.strerror(code))


def preflight(path, fd):
    # Darwin struct statfs64: f_fstypename[16] follows the 72-byte numeric prefix.
    buf = c.create_string_buffer(4096)
    native('fstatfs$INODE64' if hasattr(LIB, 'fstatfs$INODE64') else 'fstatfs', fd, buf)
    require(buf.raw[72:88].split(b'\0')[0] == b'apfs', 'apfs-swap 需要 APFS 卷')
    require(not os.path.ismount(path), '不能交换挂载点')
    require(os.access(Path(path).parent, os.W_OK | os.X_OK), '交换需要父目录写权限')


def tree(src, policy, target=None):
    """One native clone per inode. Re-link aliases only inside the retained tree."""
    device = os.fstat(src).st_dev
    digest = hashlib.sha256()
    links = {}

    def signature(path, st):
        require(st.st_dev == device and not getattr(st, 'st_flags', 0) & DATALESS,
                f'拒绝嵌套挂载或云占位项 {path!r}')
        fields = (path, st.st_ino, st.st_mode, st.st_size, st.st_uid, st.st_gid,
                  st.st_ctime_ns if path else None, st.st_mtime_ns, st.st_nlink, st.st_flags)
        digest.update(repr(fields).encode('utf-8', 'surrogateescape') + b'\0')

    def metadata(a, b, path):
        def info(s):
            return s.st_mode, s.st_uid, s.st_gid, s.st_flags
        require(info(a) == info(b), f'克隆元数据不一致 {path!r}')

    def walk(fd, dest, prefix):
        for name in sorted(os.listdir(fd)):
            path = prefix + name
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            signature(path, st)
            kind = kind_of(st)
            action, reason = policy.classify(path, kind)
            require(action != 'unknown', f'{path!r} {reason}')
            if action == 'drop':
                continue
            require(canonical(path) not in ('library/cloudstorage', 'library/mobile documents'),
                    '不能交换云同步根目录')
            require(st.st_uid == os.getuid(), f'不支持克隆其他账户的内容 {path!r}')
            if kind == 'dir':
                with contextlib.ExitStack() as stack:
                    child = stack.enter_context(directory(fd, [name]))
                    require(identity(os.fstat(child)) == identity(st), '克隆时目录变化')
                    out = None
                    if dest is not None:
                        os.mkdir(name, 0o700, dir_fd=dest)
                        out = stack.enter_context(directory(dest, [name]))
                    walk(child, out, path + '/')
            else:
                require(kind in ('file', 'link'), f'不支持克隆特殊文件 {path!r}')
                previous = None
                if st.st_nlink > 1:
                    require(kind == 'file', f'不支持多链接的软链接 {path!r}')
                    entry = links.setdefault(st.st_ino, [path, st.st_nlink, 0])
                    if entry[2]:
                        previous = entry[0]
                    entry[2] += 1
                if dest is not None:
                    if previous is None:
                        native('clonefileat', fd, os.fsencode(name), dest, os.fsencode(name),
                               CLONE_NOFOLLOW_ACL)
                    else:
                        os.link(previous, name, src_dir_fd=target, dst_dir_fd=dest,
                                follow_symlinks=False)
                    copy = os.stat(name, dir_fd=dest, follow_symlinks=False)
                    require(st.st_size == copy.st_size, '克隆长度不一致')
                    metadata(st, copy, path)
                    if kind == 'link':
                        require(os.readlink(name, dir_fd=fd) == os.readlink(name, dir_fd=dest),
                                '软链接发生变化')
        if dest is not None:
            native('fcopyfile', fd, dest, None, COPYFILE_METADATA)
            metadata(os.fstat(fd), os.fstat(dest), prefix)
            os.fsync(dest)
    signature('', os.fstat(src))
    walk(src, target, '')
    for path, count, seen in links.values():
        require(count == seen, f'硬链接跨越保留范围 {path!r}')
    return digest.digest()


@contextlib.contextmanager
def parent(path):
    base = os.open('/', OPEN)
    try:
        with directory(base, Path(path).parts[1:-1]) as fd:
            yield fd
    finally:
        os.close(base)


def exchange(fd, name, vault):
    native('renameatx_np', fd, os.fsencode(name), vault, b'tree', RENAME_SWAP)
    os.fsync(fd)
    os.fsync(vault)


def recover(path, state, reg):
    """Uncommitted resets go back to the original tree. Complete interrupted undo."""
    token = reg['pending']
    require(uuid.UUID(token).hex == token, '事务编号无效')
    name = Path(path).name
    with directory(state, [token]) as vault, parent(path) as fd:
        log = read_json(vault, 'plan.json')
        old, new = log['before'], log['after']
        require(log['root'] == path and log['uid'] == os.getuid(), '交换记录与目标不匹配')
        pair = (lookup(fd, name), lookup(vault, 'tree'))
        require(pair in ((old, new), (new, old)), '交换对象已变化，停止恢复')
        if pair == (new, old):
            exchange(fd, name, vault)
        require((lookup(fd, name), lookup(vault, 'tree')) == (old, new), '交换恢复校验失败')
        reg['binding'][2] = old
        reg.update(latest=log['previous'], pending=None, armed=False, ready=None)
        write_json(state, REGISTRY, reg)
    return {'result': 'restored', 'generation': token, 'armed': False}


def transact(path, root, state, reg, items, boot, snap, home, policy):
    token = uuid.uuid4().hex
    name = Path(path).name
    os.mkdir(token, 0o700, dir_fd=state)
    with directory(state, [token]) as vault, parent(path) as fd:
        os.mkdir('tree', 0o700, dir_fd=vault)
        with directory(vault, ['tree']) as stage:
            fcntl.flock(stage, fcntl.LOCK_EX | fcntl.LOCK_NB)
            initial = tree(root, policy, stage)
            require(not plan(stage, policy), '新目录含未声明数据')
            old, new = identity(os.fstat(root)), identity(os.fstat(stage))
            write_json(vault, 'plan.json', dict(root=path, uid=os.getuid(), before=old,
                       after=new, previous=reg['latest'], boot=boot, snapshot=snap,
                       policy=reg['policy']))
            require(initial == tree(root, policy) and items == plan(root, policy),
                    '源目录发生变化，请停止写入后重试')
            check_session(home)
            require((lookup(fd, name), lookup(vault, 'tree')) == (old, new), '目录被替换')
            reg.update(pending=token, ready=None)
            write_json(state, REGISTRY, reg)
            try:
                exchange(fd, name, vault)
                require((lookup(fd, name), lookup(vault, 'tree')) == (new, old), '交换校验失败')
                # rename changes the root's ctime. Recheck the old tree via its
                # pinned fd to catch writes between the last scan and the swap.
                require(initial == tree(root, policy) and items == plan(root, policy),
                        '交换期间源目录发生变化，撤销交换')
                check_session(home)
            except Exception:
                recover(path, state, reg)
                raise
            reg['binding'][2] = new
            reg.update(pending=None, latest=token, boot=boot, ready=boot)
            write_json(state, REGISTRY, reg)
    return {'result': 'reset', 'generation': token, 'backend': 'apfs-swap',
            'moved': len(items), 'snapshot': snap}
