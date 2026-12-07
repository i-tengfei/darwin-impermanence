"""Opt-in, unprivileged home resets. The journal and recovery data live outside HOME."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import pwd
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from inventory import DATALESS, OPEN, canonical, components, kind_of, load_policy

COMMANDS = ('enroll', 'reset', 'boot', 'recover', 'rollback', 'history', 'disarm')
REGISTRY = 'enrollment.json'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def boot_id():
    value = subprocess.check_output(['/usr/sbin/sysctl', '-n', 'kern.bootsessionuuid'],
                                    text=True, timeout=10).strip()
    return str(uuid.UUID(value))


def snapshot(root):
    """Require a new, visible Time Machine snapshot on the target volume."""
    def names():
        out = subprocess.check_output(['/usr/bin/tmutil', 'listlocalsnapshots', root],
                                      text=True, timeout=30)
        return {s for s in out.splitlines() if s.startswith('com.apple.TimeMachine.')}
    before = names()
    subprocess.run(['/usr/bin/tmutil', 'localsnapshot'], check=True, timeout=180,
                   stdout=subprocess.DEVNULL)
    added = names() - before
    require(added, '未能验证目标卷的新快照，停止重置')
    return sorted(added)[-1]


def fingerprint(policy):
    return hashlib.sha256(json.dumps(policy.spec, sort_keys=True).encode()).hexdigest()


def identity(st):
    # Device numbers can change across boots. All live moves are separately confined
    # to the current volume. Birth time also distinguishes recycled inode numbers.
    return [st.st_ino, getattr(st, 'st_birthtime', None), stat.S_IFMT(st.st_mode)]


@contextlib.contextmanager
def directory(base, parts):
    fd = os.dup(base)
    try:
        for part in parts:
            require(part not in ('', '.', '..') and '/' not in part, '非法目录分量')
            child = os.open(part, OPEN, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_json(fd, name):
    f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(f, 'rb') as stream:
        st = os.fstat(f)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1,
                '不可信的事务记录')
        return json.load(stream)


def write_json(fd, name, value):
    tmp = '.new-' + uuid.uuid4().hex
    f = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
    with os.fdopen(f, 'w') as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(f)
    os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    os.fsync(fd)


def lookup(fd, name):
    try:
        return identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
    except FileNotFoundError:
        return None


def move(src, name, dst, target):
    # Never use os.rename as a fallback: on Darwin it can overwrite a new file.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = libc.renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(src, os.fsencode(name), dst, os.fsencode(target), 0x00000004):  # RENAME_EXCL
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), name)
    os.fsync(src)
    os.fsync(dst)


def plan(rootfd, policy):
    """Prune kept trees. Inspect discarded trees for nested volumes and cloud data."""
    device = os.fstat(rootfd).st_dev
    items, matched = [], set()

    def walk(fd, prefix, discarded=False):
        for name in sorted(os.listdir(fd)):
            path = prefix + name
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            kind = kind_of(st)
            action, why = ('drop', '') if discarded else policy.classify(path, kind)
            require(action != 'unknown', f'{path!r} {why}')
            if action == 'keep':
                matched.add(path)
                continue
            require(st.st_dev == device, f'遇到挂载点 {path!r}')
            require(not getattr(st, 'st_flags', 0) & DATALESS, f'云占位项 {path!r}')
            require(canonical(path) not in ('library/cloudstorage', 'library/mobile documents'),
                    f'请明确保留云同步目录 {path!r}')
            if kind == 'dir':
                with directory(fd, [name]) as child:
                    require(identity(os.fstat(child)) == identity(st), '扫描期间目录变化')
                    walk(child, path + '/', action == 'drop')
            if action == 'drop' and not discarded:
                items.append([path, identity(st), identity(os.fstat(fd))])
    walk(rootfd, '')
    require(matched, '没有任何保留声明命中，拒绝重置')
    return items


def check_session(home):
    if not home:
        return
    # A GUI bootstrap can outlive the console owner during fast user switching.
    gui = subprocess.run(['/bin/launchctl', 'print', f'gui/{os.getuid()}'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    require(gui.returncode != 0, '目标用户的图形会话仍在运行')
    user = pwd.getpwuid(os.getuid()).pw_name
    sessions = subprocess.check_output(['/usr/bin/who'], text=True, timeout=5)
    require(os.stat('/dev/console').st_uid != os.getuid()
            and not any(line.split()[:1] == [user] for line in sessions.splitlines()),
            '目标用户已经登录，停止重置')


def transfer(root, vault, index, item, reverse):
    path, expected, parent = item
    parts = components(path)
    slot = str(index)
    with directory(root, parts[:-1]) as fd:
        require(identity(os.fstat(fd)) == parent, f'父目录变化 {path!r}')
        entry, saved = lookup(fd, parts[-1]), lookup(vault, slot)
        if reverse:
            if saved is None and entry == expected:
                return  # Not moved, or already restored before interruption.
            require(saved == expected and entry is None, f'恢复冲突，保留双方 {path!r}')
            move(vault, slot, fd, parts[-1])
        else:
            require(entry == expected and saved is None, f'执行期间路径变化 {path!r}')
            move(fd, parts[-1], vault, slot)
            require(lookup(vault, slot) == expected, f'移动时对象变化 {path!r}')


def restore(root, state, reg):
    token = reg['pending']
    require(uuid.UUID(token).hex == token, '事务编号无效')
    with directory(state, [token]) as vault:
        journal = read_json(vault, 'plan.json')
        require(journal['binding'] == reg['binding'], '事务绑定不匹配')
        items = journal['items']
        # Restore every unambiguous entry even if another name has been reused.
        failures = []
        for i in reversed(range(len(items))):
            try:
                transfer(root, vault, i, items[i], True)
            except (ValueError, OSError) as e:
                failures.append(str(e))
        require(not failures, f'恢复存在 {len(failures)} 处冲突，解决后执行 recover。{failures[:2]}')
    reg.update(pending=None, latest=journal['previous'], armed=False)
    write_json(state, REGISTRY, reg)
    return {'result': 'restored', 'generation': token, 'armed': False}


def transact(root, state, reg, items, boot, snap, home, policy):
    token = uuid.uuid4().hex
    os.mkdir(token, 0o700, dir_fd=state)
    with directory(state, [token]) as vault:
        journal = dict(binding=reg['binding'], boot=boot, items=items, snapshot=snap,
                       previous=reg['latest'], policy=reg['policy'])
        write_json(vault, 'plan.json', journal)
        reg.update(pending=token)
        write_json(state, REGISTRY, reg)
        try:
            for i, item in enumerate(items):
                if i % 32 == 0:
                    check_session(home)
                transfer(root, vault, i, item, False)
            check_session(home)
            require(not plan(root, policy), '重置期间出现新的未声明项')
        except Exception:
            restore(root, state, reg)
            raise
        reg.update(pending=None, latest=token, boot=boot)
        write_json(state, REGISTRY, reg)
    return {'result': 'reset', 'moved': len(items), 'generation': token, 'snapshot': snap}


def operate(args, root, state, home):
    base = os.fstat(root)
    binding = [args.root, os.getuid(), identity(base)]
    cmd = args.command
    if lookup(state, REGISTRY) is None:
        require(cmd == 'enroll' and not os.listdir(state), '请先使用空的私有状态目录执行 enroll')
        reg = dict(binding=binding, pending=None, latest=None)
    else:
        reg = read_json(state, REGISTRY)
        require(reg['binding'] == binding, '登记的目录或用户已变化')
    if cmd == 'history':
        return reg
    if cmd == 'disarm':
        reg.update(armed=False)
        write_json(state, REGISTRY, reg)
        return {'result': 'disarmed'}
    if reg['pending']:
        require(cmd in ('recover', 'boot'), '上次事务未完成，请先执行 recover')
        if cmd == 'boot':
            check_session(home)
        return restore(root, state, reg)
    if cmd == 'recover':
        return {'result': 'nothing-to-recover'}
    if cmd == 'rollback':
        require(reg['latest'], '没有可回滚的事务')
        reg.update(pending=reg['latest'], armed=False)
        write_json(state, REGISTRY, reg)
        return restore(root, state, reg)
    boot = boot_id()
    if cmd != 'enroll':
        require(reg['armed'], '已解除登记，请重新 enroll')
        if cmd == 'boot' and reg['boot'] == boot:
            return {'result': 'already-processed', 'boot': boot}
        check_session(home)
    require(args.policy, '缺少 --policy 或 DI_POLICY')
    policy = load_policy(args.policy)
    digest = fingerprint(policy)
    if cmd != 'enroll':
        require(reg['policy'] == digest and reg['snapshot'] == args.snapshot,
                '规则或快照选项已改变，请复核并重新 enroll')
    # An in-home policy must survive its own reset. Require exact filesystem spelling.
    file = Path(args.policy).absolute()
    for p in (file, file.parent / 'policy.local.json'):
        if p.exists():
            for candidate in (p, p.resolve()):
                if candidate.is_relative_to(args.root):
                    rel = str(candidate.relative_to(args.root))
                    require(policy.classify(rel, 'file')[0] == 'keep', '清单自身不在保留范围')
    items = plan(root, policy)
    if cmd == 'enroll':
        reg.update(armed=True, boot=boot, policy=digest, snapshot=args.snapshot)
        write_json(state, REGISTRY, reg)
        return {'result': 'enrolled', 'wouldMove': len(items), 'boot': boot}
    if not items:
        reg.update(boot=boot)
        write_json(state, REGISTRY, reg)
        return {'result': 'unchanged', 'boot': boot}
    snap = snapshot(args.root) if args.snapshot else None
    return transact(root, state, reg, items, boot, snap, home, policy)


def execute(args):
    require(sys.platform == 'darwin' and os.geteuid() == os.getuid() != 0,
            '重置仅允许 macOS 普通用户执行')
    require(args.command == 'history' or args.confirm, '写操作需要 --confirm')
    root, state = Path(args.root), Path(args.state)
    for p in (root, state):
        require(p.is_absolute() and p.resolve() == p and '..' not in p.parts,
                '请使用无软链接的规范绝对路径')
    require(not root.is_relative_to(state) and not state.is_relative_to(root),
            '状态目录与目标目录必须独立')
    account = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    home = root.samefile(account)
    require(not home or args.allow_home, '真实主目录需要 --allow-home')
    require(home or (len(root.parts) >= 4 and str(root).startswith(
        ('/private/tmp/', '/private/var/folders/', '/Users/Shared/'))),
        '仅支持自己的主目录或独立测试目录')
    require(not account.is_relative_to(root) or home, '拒绝主目录的祖先')
    require(not (home and state.is_relative_to(account)), '状态目录不能放在主目录内')
    require(not home or canonical(str(state)).startswith('/users/shared/'),
            '真实主目录的恢复区需位于 /Users/Shared 下')
    with contextlib.ExitStack() as stack:
        system = os.open('/', OPEN)
        stack.callback(os.close, system)
        rfd = stack.enter_context(directory(system, root.parts[1:]))
        if args.command == 'enroll' and not state.exists():
            with directory(system, state.parts[1:-1]) as parent:
                os.mkdir(state.name, 0o700, dir_fd=parent)
        sfd = stack.enter_context(directory(system, state.parts[1:]))
        rs, ss = os.fstat(rfd), os.fstat(sfd)
        require(rs.st_uid == ss.st_uid == os.getuid(), '目标及状态目录必须属于当前用户')
        require(stat.S_IMODE(ss.st_mode) == 0o700 and rs.st_dev == ss.st_dev, '状态目录需为同卷 0700')
        for path, disallowed in ((root, ss), (state, rs)):
            require(not any(os.path.samestat(p.stat(), disallowed) for p in [path, *path.parents]),
                    '状态目录与目标目录不能重叠')
        # Serialize even across two independently enrolled state paths.
        fcntl.flock(rfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(sfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return operate(args, rfd, sfd, home)


def run(argv):
    parser = argparse.ArgumentParser(prog='darwin-impermanence', description='可恢复的主目录重置')
    parser.add_argument('command', choices=COMMANDS)
    parser.add_argument('--root', required=True, help='规范绝对路径')
    parser.add_argument('--state', required=True, help='同卷的独立私有目录')
    parser.add_argument('--policy', default=os.environ.get('DI_POLICY'))
    parser.add_argument('--confirm', action='store_true')
    parser.add_argument('--allow-home', action='store_true', help='允许已登记的当前账号主目录')
    parser.add_argument('--snapshot', action='store_true', help='要求可核验的新 Time Machine 快照')
    args = parser.parse_args(argv)
    try:
        result = execute(args)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f'未完成操作 {error}', file=sys.stderr)
        return 2
