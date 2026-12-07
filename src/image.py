"""Privileged ASIF lifecycle. Never evaluate a policy or walk user trees as root."""
import ctypes
import json
import os
import plistlib
import pwd
import stat
import subprocess
import sys
import uuid
from pathlib import Path

from apfs import LIB, native, RENAME_SWAP
from inventory import OPEN, Policy, canonical, load_policy
from reset import (REGISTRY, acquire_locks, boot_id, directory, fingerprint, identity,
                   lookup, read_json, require, supervise, write_json)

DISK = '/usr/sbin/diskutil'
ACTIVE = 'active.asif'
MARKER = 'ready.json'


def command(*args):
    return subprocess.check_output(args, timeout=180, stdin=subprocess.DEVNULL)


def attachments(image):
    images = plistlib.loads(command('/usr/bin/hdiutil', 'info', '-plist'))['images']
    return [d['system-entities'] for d in images if d.get('image-path') == str(image)]


def file_id(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
            and not s.st_mode & 0o077, '镜像文件不受保护')
    return identity(s)


def trusted(path, mode=None):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022
            and (mode is None or stat.S_IMODE(s.st_mode) == mode), f'不安全的目录 {path}')
    require(len(command('/bin/ls', '-lde', path).splitlines()) == 1, f'目录有额外 ACL {path}')


def stub(path):
    # XNU consults search permission on the covered vnode for mount-root/..
    # The offline stub is empty and unlistable, and accepts no user writes.
    trusted(path, 0o111)
    require(not os.path.ismount(path) and not any(path.iterdir()), '挂载点必须为空且未挂载')
    return identity(path.lstat())


def volume(mp, uid, expected=None):
    require(os.path.ismount(mp) and not mp.is_symlink(), '目标并非挂载点')
    v = plistlib.loads(command(DISK, 'info', '-plist', mp))
    require(v['BusProtocol'] == 'Disk Image' and v['FilesystemType'] == 'apfs'
            and v['GlobalPermissionsEnabled'] and v['MountPoint'] == str(mp)
            and v['WritableVolume'] and (not expected or v['VolumeUUID'] == expected),
            '镜像卷身份或权限错误')
    # statvfs drops MNT_NODEV on Darwin. Read f_flags from Darwin statfs64.
    buf = ctypes.create_string_buffer(4096)
    native('statfs$INODE64' if hasattr(LIB, 'statfs$INODE64') else 'statfs', os.fsencode(mp), buf)
    flags = int.from_bytes(buf.raw[64:68], 'little')
    required = 0x08 | 0x10  # MNT_NOSUID | MNT_NODEV
    require(flags & required == required, '需要 nodev 和 nosuid')
    if uid is not None:
        s = mp.lstat()
        require(s.st_uid == uid and stat.S_IMODE(s.st_mode) == 0o700, '卷根权限变化')
    return v


def verify(image, mp, uid, expected):
    file_id(image)
    v = volume(mp, uid, expected)
    groups = attachments(image)
    require(len(groups) == 1 and [(x['dev-entry'], x['mount-point']) for x in groups[0]
            if 'mount-point' in x] == [(v['DeviceNode'], str(mp))], '镜像与设备映射不匹配')
    return v


def eject(image, mp, expected):
    v = verify(image, mp, None, expected)
    command(DISK, 'eject', v['DeviceNode'])
    require(not attachments(image), '仍有镜像设备')
    stub(mp)


def attach(image, mp, uid, expected):
    stub(mp)
    file_id(image)
    require(not attachments(image), '镜像已附加，拒绝重复挂载')
    out = plistlib.loads(command(DISK, 'image', 'attach', '--nobrowse', '--mountOptions',
                                 'owners,nodev,nosuid', '--mountPoint', mp, '--plist', image))
    try:
        v = verify(image, mp, uid, expected)
        require([e['dev-entry'].split('/')[-1] for e in out['system-entities']
                 if e.get('mount-point') == str(mp)] == [v['DeviceIdentifier']], '挂载设备变化')
        return v
    except Exception:
        # Only eject a device whose mapping back to this private image is proven.
        eject(image, mp, None)
        raise


def worker(user, action, arg, policy=None):
    fds = () if action == 'policy' else (arg,)
    proc = subprocess.run([sys.executable, '-EsB', str(Path(__file__).with_name('image_worker.py')),
                           action, str(arg)], user=user.pw_uid, group=user.pw_gid, extra_groups=[],
                          env={'PATH': os.environ['PATH'], 'HOME': user.pw_dir, 'USER': user.pw_name},
                          cwd='/', pass_fds=fds, input=json.dumps(policy), text=True,
                          stdout=subprocess.PIPE, check=True, timeout=3600)
    return json.loads(proc.stdout)


def validate_paths(args, user):
    root, state = Path(args.root), Path(args.state)
    for p, raw in ((root, args.root), (state, args.state)):
        require(p.is_absolute() and str(p) == raw and '..' not in p.parts and p.resolve() == p
                and not any(x.startswith('.') for x in p.parts), '请使用无链接的规范路径')
    home = str(root) == user.pw_dir
    require((home and args.allow_home and root == Path('/Users') / user.pw_name)
            or (not home and root.is_relative_to('/opt') and len(root.parts) >= 3),
            '仅支持 /opt 下的专用目录或明确许可的标准账号主目录')
    require(state.is_relative_to('/opt') and len(state.parts) >= 3, '状态目录必须位于 /opt 下')
    def within(a, b):
        return canonical(str(a) + '/').startswith(canonical(str(b) + '/'))
    require(not within(root, state) and not within(state, root), '目录重叠')
    if args.policy:
        p = Path(args.policy)
        require(p.is_absolute() and p.resolve() == p and not within(p, root)
                and not within(p, state), '清单需要独立的规范绝对路径')
    for p in set(root.parents) | set(state.parents):
        if p != Path('/'):
            trusted(p)
    return root, state, home


def check_session(user, home):
    if not home:
        return
    gui = subprocess.run(['/bin/launchctl', 'print', f'gui/{user.pw_uid}'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    require(gui.returncode and os.stat('/dev/console').st_uid != user.pw_uid
            and not any(s.split()[:1] == [user.pw_name] for s in
                        command('/usr/bin/who').decode().splitlines()), '目标账号已登录')


def swap(state, name, before, after):
    require((lookup(state, ACTIVE), lookup(state, name)) == (before, after), '镜像代次不匹配')
    native('renameatx_np', state, os.fsencode(ACTIVE), state, os.fsencode(name), RENAME_SWAP)
    os.fsync(state)
    require((lookup(state, ACTIVE), lookup(state, name)) == (after, before), '镜像交换校验失败')


def undo(state, reg):
    tx = reg['pending']
    token = tx['generation']
    require(uuid.UUID(token).hex == token, '代次编号无效')
    name = token + '.asif'
    old, new = tx['before'], tx.get('after')
    pair = lookup(state, ACTIVE), lookup(state, name)
    if new and pair == (new, old):
        swap(state, name, new, old)
    else:
        require(pair[0] == old and (not new or pair[1] == new), '无法确认恢复对象')
    reg.update(active=old, pending=None, ready=None, armed=False, latest=tx['previous'])
    write_json(state, REGISTRY, reg)
    return {'result': 'restored', 'generation': token, 'armed': False}


def ready(args, user, root, state, lock):
    require(os.getuid() == user.pw_uid, '请以目标用户检查就绪状态')
    path = state / MARKER
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022, '就绪记录不可信')
    mark = json.loads(path.read_bytes())
    require(mark['boot'] == boot_id() and mark['root'] == str(root) and mark['uid'] == os.getuid()
            and mark['policy'] == fingerprint(load_policy(args.policy))
            and mark['size'] == args.size_mib, '本轮尚未就绪或规则不符')
    v = volume(root, user.pw_uid, mark['uuid'])
    require(v['DeviceIdentifier'] == mark['device'] and root.stat().st_dev == mark['dev'],
            '挂载已变化')
    if args.command == 'guard':
        require(args.program and os.path.isabs(args.program[0]), '需要绝对路径命令')
        # The shared state lease protects swapping. Pin the actual volume too.
        mounted = os.open(root, OPEN)
        try:
            require(os.fstat(mounted).st_dev == mark['dev'], '挂载发生变化')
            supervise(args.program, mounted, lock)
        finally:
            os.close(mounted)
    return {'result': 'ready', 'boot': mark['boot']}


def initialize(args, user, root, state):
    require(not os.path.lexists(state) and not os.path.lexists(root),
            '初始化要求全新的目标和状态路径，拒绝覆盖任何现有对象')
    state.mkdir(0o700)
    vault = state / 'private'
    vault.mkdir(0o700)
    stage = vault / 'stage'
    stage.mkdir(0)
    root.mkdir(0)
    for point in (root, stage):
        point.chmod(0o111)
    binding = [str(root), user.pw_uid, stub(root), user.pw_name, args.size_mib]
    active = vault / ACTIVE
    command(DISK, 'image', 'create', 'blank', '--format', 'ASIF', '--size',
            f'{args.size_mib}MiB', '--volumeName', 'DI-' + uuid.uuid4().hex[:12], active)
    active.chmod(0o600)
    v = attach(active, stage, None, None)
    try:
        stage.chmod(0o700)
        os.chown(stage, user.pw_uid, user.pw_gid)
    finally:
        eject(active, stage, v['VolumeUUID'])
    reg = dict(binding=binding, backend='apfs-image', uuid=v['VolumeUUID'], active=file_id(active),
               armed=False, ready=None, latest=None, pending=None)
    fd = os.open(vault, OPEN)
    try:
        write_json(fd, REGISTRY, reg)
    finally:
        os.close(fd)
    state.chmod(0o755)
    attach(active, root, user.pw_uid, reg['uuid'])
    return {'result': 'initialized', 'armed': False}


def operate(args, user, root, state, home, fd, lock):
    vault = state / 'private'
    active, stage = vault / ACTIVE, vault / 'stage'
    reg = read_json(fd, REGISTRY)
    cmd, uid = args.command, user.pw_uid
    require(reg['backend'] == 'apfs-image' and reg['binding'] ==
            [str(root), uid, reg['binding'][2], user.pw_name, args.size_mib], '镜像登记对象不符')
    if cmd == 'history':
        return reg
    if cmd == 'generations':
        token, rows, seen = reg['latest'], [], set()
        while token:
            require(uuid.UUID(token).hex == token and token not in seen, '历史链错误')
            seen.add(token)
            tx = read_json(fd, token + '.json')
            require(tx['generation'] == token and file_id(vault / (token + '.asif')) == tx['before'],
                    '历史镜像不符')
            rows.append({'generation': token, 'boot': tx['boot']})
            token = tx['previous']
        return {'generations': rows, 'pending': reg['pending']}

    def save():
        write_json(fd, REGISTRY, reg)

    def withdraw():
        (state / MARKER).unlink(missing_ok=True)
        os.fsync(lock)

    def closed():
        require(stub(root) == reg['binding'][2], '底层挂载点发生变化')
        require(not attachments(active), '当前镜像在其他位置附加')

    def close():
        withdraw()
        if os.path.ismount(root):
            eject(active, root, reg['uuid'])
        closed()

    def publish():
        if not os.path.ismount(root):
            closed()
            attach(active, root, uid, reg['uuid'])
        v = verify(active, root, uid, reg['uuid'])
        require(file_id(active) == reg['active'], '镜像已替换')
        if reg['armed'] and reg['ready'] == current:
            write_json(lock, MARKER, dict(boot=current, uid=uid, uuid=reg['uuid'], root=str(root),
                       policy=reg['policy'], size=args.size_mib, dev=root.stat().st_dev,
                       device=v['DeviceIdentifier']))
            (state / MARKER).chmod(0o644)

    if reg['pending']:
        require(cmd in ('boot', 'recover'), '事务未完成，请先 recover')
        check_session(user, home)
        tx = reg['pending']
        require(uuid.UUID(tx['generation']).hex == tx['generation'], '事务编号错误')
        candidate = vault / (tx['generation'] + '.asif')
        closed()
        if os.path.ismount(stage):
            eject(candidate, stage, reg['uuid'])
        require(not attachments(candidate), '候选镜像仍在使用')
        withdraw()
        result = undo(fd, reg)
        require(cmd != 'boot', '上轮中断，已恢复原代并解除登记，请人工复核')
        return result
    require(file_id(active) == reg['active'], '当前镜像已被替换')
    if cmd == 'recover':
        return {'result': 'nothing-to-recover'}
    current = boot_id()
    if cmd in ('boot', 'reset', 'enroll'):
        require(args.policy, '缺少保留规则')
        policy = worker(user, 'policy', args.policy)
        digest = fingerprint(Policy(policy))
        if cmd != 'enroll':
            require(reg['armed'] and digest == reg['policy'], '未登记或规则已变化')
            if cmd == 'boot' and current == reg['boot']:
                if reg['ready'] == current:
                    publish()
                return {'result': 'already-processed', 'boot': current}
    check_session(user, home)
    if cmd == 'enroll':
        require(os.path.ismount(root), '请先初始化或显式打开已解除登记的镜像')
        verify(active, root, uid, reg['uuid'])
        rfd = os.open(root, OPEN)
        try:
            count = worker(user, 'scan', rfd, policy)
        finally:
            os.close(rfd)
        withdraw()
        reg.update(armed=True, ready=None, boot=current, policy=digest)
        save()
        return {'result': 'enrolled', 'wouldMove': count, 'boot': current}
    if cmd == 'open':
        require(not reg['armed'], '仅可手动打开已解除登记的镜像')
        publish()
        return {'result': 'opened'}
    if cmd == 'rollback':
        require(reg['latest'], '没有可回滚的代次')
        token = reg['latest']
        require(uuid.UUID(token).hex == token, '代次错误')
        tx = read_json(fd, token + '.json')
        archive = vault / (token + '.asif')
        require(tx['generation'] == token and tx['after'] == reg['active']
                and file_id(archive) == tx['before'] and not attachments(archive), '历史镜像不符')
        close()
        reg.update(pending=tx, ready=None, armed=False)
        save()
        result = undo(fd, reg)
        publish()
        return result
    if cmd in ('close', 'disarm'):
        close()
        if cmd == 'disarm':
            reg.update(ready=None, armed=False)
            save()
        return {'result': 'closed' if cmd == 'close' else 'disarmed'}
    require(cmd in ('boot', 'reset'), '未知镜像操作')
    close()
    token = uuid.uuid4().hex
    candidate = vault / (token + '.asif')
    tx = dict(generation=token, before=reg['active'], previous=reg['latest'], boot=current)
    reg.update(pending=tx, ready=None)
    save()
    native('clonefileat', fd, os.fsencode(ACTIVE), fd, os.fsencode(candidate.name), 1)
    tx['after'] = file_id(candidate)
    save()
    attach(candidate, stage, uid, reg['uuid'])
    try:
        rfd = os.open(stage, OPEN)
        try:
            count = worker(user, 'prune', rfd, policy)
        finally:
            os.close(rfd)
    finally:
        eject(candidate, stage, reg['uuid'])
    check_session(user, home)
    closed()
    require(not attachments(candidate), '候选镜像仍在使用')
    write_json(fd, token + '.json', tx)
    swap(fd, candidate.name, tx['before'], tx['after'])
    reg.update(active=tx['after'], pending=None, boot=current, ready=current, latest=token)
    save()
    publish()
    return {'result': 'reset', 'generation': token, 'backend': 'apfs-image', 'moved': count}


def execute(args):
    require(sys.platform == 'darwin' and args.user and not args.snapshot
            and not getattr(args, 'publish_at', None) and not getattr(args, 'home_alias', False)
            and args.size_mib and 128 <= args.size_mib <= 1048576, '镜像参数无效')
    user = pwd.getpwnam(args.user)
    require(user.pw_uid != 0 and os.getuid() == os.geteuid(), '账号不合法')
    read = args.command in ('ready', 'guard')
    if not read:
        require(os.getuid() == 0, '镜像管理需要管理员权限')
        require(args.command in ('history', 'generations') or args.confirm, '写操作需要 --confirm')
        os.umask(0o077)
    root, state, home = validate_paths(args, user)
    if args.command == 'init':
        check_session(user, home)
        return initialize(args, user, root, state)
    trusted(state, 0o755)
    lock = os.open(state, OPEN)
    try:
        acquire_locks(args.command, lock, None)
        require(os.path.samestat(os.fstat(lock), state.lstat()), '状态目录发生变化')
        if read:
            return ready(args, user, root, state, lock)
        trusted(state / 'private', 0o700)
        with directory(lock, ['private']) as vault:
            return operate(args, user, root, state, home, vault, lock)
    finally:
        os.close(lock)
