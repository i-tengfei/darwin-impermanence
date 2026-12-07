"""Opt-in, unprivileged home resets. The journal and recovery data live outside HOME."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import signal
import stat
import subprocess
import sys
from time import monotonic, sleep
import uuid
from pathlib import Path

from inventory import DATALESS, OPEN, canonical, kind_of, load_policy

IMAGE_ONLY = ('init', 'open', 'close')
COMMANDS = IMAGE_ONLY + ('enroll', 'reset', 'boot', 'recover', 'rollback', 'history', 'generations', 'disarm', 'ready', 'guard')
REGISTRY = 'enrollment.json'
BOOT_LOCK_TIMEOUT = 10.0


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


def generations(state, reg):
    """List the reachable rollback chain without trusting any unreferenced directory."""
    seen, result = set(), []
    token = reg['latest']
    while token:
        require(uuid.UUID(token).hex == token and token not in seen, '历史记录编号错误')
        seen.add(token)
        with directory(state, [token]) as vault:
            log = read_json(vault, 'plan.json')
            require(log['root'] == reg['binding'][0] and log['uid'] == os.getuid(),
                    '历史与登记对象不符')
            result.append(dict(generation=token, boot=log['boot'], snapshot=log['snapshot']))
            token = log['previous']
    return {'generations': result, 'pending': reg['pending']}


def supervise(program, root, state):
    # A foreground service can close inherited descriptors. Keep leases in the
    # supervisor as well as passing them through to the child.
    child = subprocess.Popen(program, pass_fds=(root, state))
    def forward(signum, frame):
        child.send_signal(signum)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, forward)
    code = child.wait()
    raise SystemExit(code if code >= 0 else 128 - code)


def account_alias(user, gate):
    """Never infer home protection from a symlink that disappears on reboot."""
    path = Path(user.pw_dir)
    require(gate and path.parent == Path('/Users') and path.name == user.pw_name
            and str(path) == user.pw_dir, '账号主目录必须为 /Users/<用户名>，并配置发布入口')
    parent = path.parent.lstat()
    require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == 0 and not parent.st_mode & 0o022
            and not os.access(path.parent, os.W_OK), '主目录的父目录不受保护')
    entry = path.lstat()
    require(stat.S_ISLNK(entry.st_mode) and entry.st_uid == 0
            and os.readlink(path) == str(Path(gate) / 'live'), '账号入口必须由 root 持有并指向指定的 live')
    return str(path)


def validate_alias_policy(file, alias, root, state, gate):
    # A policy under the alias cannot be re-read after withdrawal.
    for candidate in (Path(file).absolute(), Path(file).absolute().parent / 'policy.local.json'):
        for path in (candidate, candidate.resolve()):
            require(not any(canonical(str(path) + '/').startswith(canonical(str(p) + '/'))
                            for p in (alias, root, state, gate)),
                    '主目录发布需要独立于账号入口、工作树、恢复区和挂载点的清单')


def operate(args, root, state, home, alias=None):
    import apfs
    import publication
    gate = getattr(args, 'publish_at', None)
    base = os.fstat(root)
    binding = [args.root, os.getuid(), identity(base)]
    cmd = args.command
    if lookup(state, REGISTRY) is None:
        require(cmd == 'enroll' and not os.listdir(state), '请先使用空的私有状态目录执行 enroll')
        reg = dict(binding=binding, pending=None, latest=None, backend='apfs-swap', publishAt=gate, homeAlias=alias)
    else:
        reg = read_json(state, REGISTRY)
        require(reg.get('backend') == 'apfs-swap', '登记记录的后端无效')
        require(reg.get('homeAlias') == alias, '主目录入口与登记不符')
        require(reg.get('publishAt') == gate, '发布入口与登记不符，请检查 --publish-at')
        require(reg['binding'] == binding or
                (reg['pending'] and reg['binding'][:2] == binding[:2]),
                '登记的目录或用户已变化')

    def verify_alias():
        if alias:
            require(account_alias(pwd.getpwuid(os.getuid()), gate) == alias, '账号入口发生变化')

    def check_ready():
        require(reg['armed'] and not reg['pending'] and reg.get('ready') == boot_id(),
                '本次启动尚未完成重置')
        require(args.policy and fingerprint(load_policy(args.policy)) == reg['policy']
                and args.snapshot == reg['snapshot'], '就绪规则与登记不符')

    if cmd in ('ready', 'guard'):
        check_ready()
        if gate:
            publication.update(gate, args.root, 'check')
            if alias:
                require(os.path.samefile(alias, args.root), '主目录尚未就绪')
        if cmd == 'guard':
            require(args.program and os.path.isabs(args.program[0]), '需要绝对路径命令')
            supervise(args.program, root, state)
        return {'result': 'ready', 'boot': reg['ready']}
    if cmd == 'generations':
        return generations(state, reg)
    if cmd == 'history':
        return reg

    def close_gate():
        if gate:
            if alias:
                verify_alias()
                check_session(True)
            publication.update(gate, args.root, 'close')
            if reg.get('ready') is not None:
                reg.update(ready=None)
                write_json(state, REGISTRY, reg)

    def finish(result):
        # Registration is durable first. A failed link creation can be retried
        # with boot, without a second reset or losing same-boot writes.
        if gate:
            check_ready()
            verify_alias()
            if alias and not os.path.exists(alias):
                check_session(True)
            publication.update(gate, args.root, 'open')
        return result

    if cmd == 'disarm':
        close_gate()
        reg.update(armed=False)
        write_json(state, REGISTRY, reg)
        return {'result': 'disarmed'}
    if reg['pending']:
        require(cmd in ('recover', 'boot'), '上次事务未完成，请先执行 recover')
        check_session(home)
        close_gate()
        return apfs.recover(args.root, state, reg)
    if cmd == 'recover':
        return {'result': 'nothing-to-recover'}
    if cmd == 'rollback':
        check_session(home)
        require(reg['latest'], '没有可回滚的事务')
        close_gate()
        reg.update(pending=reg['latest'], armed=False)
        write_json(state, REGISTRY, reg)
        return apfs.recover(args.root, state, reg)
    boot = boot_id()
    if cmd != 'enroll':
        require(reg['armed'], '已解除登记，请重新 enroll')
        if cmd == 'boot' and reg['boot'] == boot:
            result = {'result': 'already-processed', 'boot': boot}
            return finish(result) if reg.get('ready') == boot else result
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
    apfs.preflight(args.root, root)
    items = plan(root, policy)
    if cmd == 'enroll':
        apfs.tree(root, policy)
        close_gate()
        reg.update(ready=None)
        reg.update(armed=True, boot=boot, policy=digest, snapshot=args.snapshot)
        write_json(state, REGISTRY, reg)
        return {'result': 'enrolled', 'wouldMove': len(items), 'boot': boot}
    close_gate()
    if not items:
        apfs.tree(root, policy)
        require(not plan(root, policy), '源目录发生变化')
        reg.update(boot=boot, ready=boot)
        write_json(state, REGISTRY, reg)
        return finish({'result': 'unchanged', 'boot': boot})
    snap = snapshot(args.root) if args.snapshot else None
    return finish(apfs.transact(args.root, root, state, reg, items, boot, snap, home, policy))


def acquire_locks(command, root, state):
    """A polling ready check may hold both shared locks as boot starts."""
    shared = command in ('guard', 'ready', 'history', 'generations')
    mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
    deadline = monotonic() + BOOT_LOCK_TIMEOUT
    # Always lock root first. Both descriptors are closed by execute on failure.
    # Retry only flock, never the transaction or an arbitrary EAGAIN from I/O.
    for fd in (root, state):
        if fd is None:
            continue
        while True:
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                if command != 'boot':
                    raise
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('启动等待目录锁超时，未执行重置') from error
                sleep(min(0.05, remaining))


def execute(args):
    if getattr(args, 'backend', None) == 'apfs-image':
        import image
        return image.execute(args)
    require(args.command not in IMAGE_ONLY and not getattr(args, 'user', None)
            and not getattr(args, 'size_mib', None), '仅镜像后端支持此操作或参数')
    require(getattr(args, 'backend', 'apfs-swap') == 'apfs-swap', '仅支持 apfs-swap 事务')
    require(sys.platform == 'darwin' and os.geteuid() == os.getuid() != 0,
            '重置仅允许 macOS 普通用户执行')
    require(args.command in ('history', 'generations', 'ready', 'guard') or args.confirm, '写操作需要 --confirm')
    root, state = Path(args.root), Path(args.state)
    for p in (root, state):
        require(p.is_absolute() and p.resolve() == p and '..' not in p.parts,
                '请使用无软链接的规范绝对路径')
    require(not root.is_relative_to(state) and not state.is_relative_to(root),
            '状态目录与目标目录必须独立')
    if getattr(args, 'publish_at', None):
        gate = Path(args.publish_at)
        require(gate.is_absolute() and str(gate) == args.publish_at and gate.is_relative_to('/opt')
                and len(gate.parts) > 2 and gate.resolve() == gate and
                all(not gate.is_relative_to(p) and not p.is_relative_to(gate) for p in (root, state)),
                '发布入口必须是 /opt 下独立的规范路径')
    user = pwd.getpwuid(os.getuid())
    account = Path(user.pw_dir)
    alias = None
    if getattr(args, 'home_alias', False):
        require(args.allow_home, '主目录入口需要 --allow-home')
        alias = account_alias(user, getattr(args, 'publish_at', None))
        require(all(p.is_relative_to('/Users/Shared') and len(p.parts) >= 5
                    for p in (root, state)), '主目录工作树与恢复区需位于 /Users/Shared 的专用子目录')
        if args.policy and args.command in ('enroll', 'boot', 'reset', 'ready', 'guard'):
            validate_alias_policy(args.policy, alias, root, state, gate)
        home = True
    else:
        # While live is dangling, samefile cannot identify a managed home.
        if account.is_symlink() and getattr(args, 'publish_at', None):
            require(canonical(os.readlink(account)) != canonical(str(gate / 'live')),
                    '账号入口需要 --home-alias')
        account = account.resolve()
        home = (account.exists() and root.samefile(account)) or root.is_relative_to(account)
        require(not home or args.allow_home, '真实主目录需要 --allow-home')
        require(home or (len(root.parts) >= 4 and str(root).startswith(
            ('/private/tmp/', '/private/var/folders/', '/Users/Shared/', '/opt/'))),
            '仅支持自己的主目录、自有子目录或指定区域下的专用目录')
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
        acquire_locks(args.command, rfd, sfd)
        require(os.path.samestat(root.stat(), rs) and os.path.samestat(state.stat(), ss),
                '目标或状态目录在取得锁之前发生变化')
        return operate(args, rfd, sfd, home, alias)


def run(argv):
    parser = argparse.ArgumentParser(prog='darwin-impermanence', description='可恢复的主目录重置')
    parser.add_argument('command', choices=COMMANDS)
    parser.add_argument('--root', required=True, help='规范绝对路径')
    parser.add_argument('--state', required=True, help='同卷的独立私有目录')
    parser.add_argument('--backend', choices=('apfs-swap', 'apfs-image'), default='apfs-swap')
    parser.add_argument('--publish-at', help='专用 tmpfs 发布目录，应用通过其 live 入口访问')
    parser.add_argument('--user')
    parser.add_argument('--size-mib', type=int, default=None)
    parser.add_argument('--policy', default=os.environ.get('DI_POLICY'))
    parser.add_argument('--confirm', action='store_true')
    parser.add_argument('--home-alias', action='store_true', help='校验并保护指向发布入口的账号主目录')
    parser.add_argument('--allow-home', action='store_true', help='允许已登记的当前账号主目录')
    parser.add_argument('--snapshot', action='store_true', help='要求可核验的新 Time Machine 快照')
    program = []
    if argv[0] == 'guard' and '--' in argv:
        index = argv.index('--')
        program, argv = argv[index+1:], argv[:index]
    args = parser.parse_args(argv)
    args.program = program
    try:
        result = execute(args)
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f'未完成操作 {error}', file=sys.stderr)
        return 2
