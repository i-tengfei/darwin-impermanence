"""默认只读。报告仅输出到 stdout，进度输出到 stderr。"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from inventory import Inventory, load_policy
import reset

HERE = Path(__file__).resolve().parent
LABELS = {'keep': '保留', 'drop': '丢弃', 'unknown': '未核实'}
# 关注项只为审阅排序，不影响保留声明。
REVIEW = {
    'Desktop': '桌面文件', 'Downloads': '下载内容',
    'Movies': '视频', 'Music': '音乐', 'Pictures': '照片与图库', 'Documents': '文稿',
    'Library/Group Containers/HUAQ24HBR6.dev.orbstack': 'OrbStack 虚拟磁盘',
    'Library/Containers/com.utmapp.UTM': 'UTM 虚拟机',
    'Library/Developer/CoreSimulator': '模拟器及应用数据',
    'Library/Containers/com.tencent.xinWeChat': '微信本地资料',
    'cert': '证书', '.asc': '开发者凭据', '.ssh': 'SSH', '.gnupg': '密钥', '.config/sops': 'SOPS',
    '.config/tokens': '令牌', '.config/gh': 'GitHub 登录', '.android': 'Android 密钥与模拟器',
    '.kube': '集群配置', '.aliyun': '云服务配置',
    '.orbstack': '虚拟机与容器', 'Developer': '开发资料', '.codex': '会话与配置',
    'Library/Developer/Xcode/UserData': 'Xcode 用户资料',
    'Library/Developer/Xcode/Archives': 'Xcode 归档',
    'Library/Application Support/MobileSync': '设备备份',
    'Library/Application Support/Syncthing': '同步身份和数据库',
    'Library/Application Support/Telegram Desktop': '聊天资料',
    'Library/Application Support/Code': '编辑器资料',
    'Library/Application Support/Codex': '应用数据',
    'Library/CloudStorage': '云同步目录', 'Library/Mobile Documents': 'iCloud 数据',
    'Library/Mail': '邮件', 'Library/Messages': '信息', 'Library/Safari': '浏览器数据',
    'Library/Keychains': '钥匙串', 'Library/Preferences': '应用偏好',
}


def size(n):
    for unit in ['B', 'KiB', 'MiB', 'GiB', 'TiB']:
        if n < 1024 or unit == 'TiB':
            return f'{n:.2f} {unit}' if unit != 'B' else f'{n} B'
        n /= 1024


def review(row):
    if row['action'] != 'drop':
        return ''
    p = row['path']
    for name, label in REVIEW.items():
        if p == name or p.startswith(name + '/'):
            return label
    if any(word in p.lower() for word in ('xinwechat', 'weworkmac', 'telegram', 'keychain', 'wallet')):
        return '聊天或身份资料'
    if row['bytes'] >= 1024**3:
        return '超过 1 GiB'
    return ''


def prepare(data):
    rows = data['rows']
    for r in rows:
        r['review'] = review(r)
    rows.sort(key=lambda r: (-r['bytes'], r['path']))
    data['totals'] = {key: sum(r['bytes'] for r in rows if r['action'] == key)
                      for key in ('keep', 'drop')}
    data['allocated'] = {key: sum(r['allocated'] for r in rows if r['action'] == key)
                         for key in ('keep', 'drop')}
    data['version'] = 1
    return data


def render(data, cmd, fmt):
    rows = data['rows']
    if cmd == 'diff':
        rows = [r for r in rows if r['previous'] != r['action']]
    if cmd == 'audit':
        rows = [r for r in rows if r['review'] or r['skipped'] or r['hardlinks']]
    if fmt == 'json':
        return json.dumps({**data, 'command': cmd, 'rows': rows}, indent=2)
    if fmt == 'html':
        # 不让文件名注入脚本、标签或远程资源。
        payload = json.dumps(data, separators=(',', ':')).replace('<', r'\u003c')
        return (HERE / 'report.html').read_text().replace('/*INVENTORY*/', payload)
    out = [f"只读模拟 · {data['root']!r} · {data['timestamp']}",
           f"已检查 {data['visited']:,} 项   保留 {size(data['totals']['keep'])}   "
           f"丢弃 {size(data['totals']['drop'])}   跳过或冲突 {sum(data['issues'].values()):,} 处",
           f"按路径累计分配量  保留 {size(data['allocated']['keep'])}   丢弃 {size(data['allocated']['drop'])}",
           "明细为普通文件逻辑大小。共享块、硬链接可重复计入，分配量不等于释放空间。"]
    if data['issues']:
        out.append('未完整核实 ' + str(data['issues']))
    if data['unseen']:
        out.append('未观察到的声明（可能不存在或无权检查） ' + repr(data['unseen']))
    if cmd == 'status':
        return '\n'.join(out)
    if cmd == 'diff':
        out.append('上方为当前规则全量统计。下方只列同一批路径在两份清单下的变化。')
    if cmd == 'audit':
        out.append('下方仅列建议复核的路径、硬链接和覆盖缺口，关注标签不改变规则。')
    for row in sorted(rows, key=lambda r: (r['action'] != 'keep', -r['bytes'])):
        desc = LABELS[row['action']]
        if cmd == 'diff':
            desc = LABELS[row['previous']] + ' → ' + desc
        notes = [row['review'], '软链接本身' if row['kind'] == 'link' else '',
                 f"未核实 {row['skipped']} 处" if row['skipped'] else '',
                 f"硬链接路径 {row['hardlinks']} 条" if row['hardlinks'] else '']
        out.append(f"{desc}  {size(row['bytes']):>12}  {row['path']!r}  " +
                   ' · '.join(filter(None, notes)))
    if not rows:
        out.append('没有匹配的路径')
    return '\n'.join(out)


def main():
    if len(sys.argv) > 1 and sys.argv[1] in reset.COMMANDS:
        return reset.run(sys.argv[1:])
    parser = argparse.ArgumentParser(epilog='独立写操作入口需先登记。详情见 enroll --help、reset --help、boot --help、rollback --help、recover --help、history、generations、ready、guard 和 disarm --help。', prog='darwin-impermanence',
        description='只读预览主目录重启时的保留范围。')
    parser.add_argument('command', choices=['status', 'audit', 'dry-run', 'diff'])
    parser.add_argument('--policy', default=os.environ.get('DI_POLICY'),
                        help='调用方的 Nix 或 JSON 清单，默认读取 DI_POLICY')
    parser.add_argument('--root', default='~', help='只读检查的主目录')
    parser.add_argument('--backend', choices=('apfs-swap', 'apfs-image'), default='apfs-swap')
    parser.add_argument('--format', choices=['text', 'json', 'html'], default='text')
    parser.add_argument('--expand', action='append', default=[], help='展开相对目录一层，可重复')
    parser.add_argument('--against', help='diff 的原始声明文件')
    parser.add_argument('--progress', action='store_true', help='向标准错误输出进度')
    args = parser.parse_args()
    if not args.policy:
        parser.error('请通过 --policy 或 DI_POLICY 指定保留清单')
    if bool(args.against) != (args.command == 'diff'):
        parser.error('只有 diff 需要指定 --against')
    if args.format == 'html' and args.command != 'dry-run':
        parser.error('HTML 仅支持 dry-run')
    try:
        rules = load_policy(args.policy)
        old = load_policy(args.against) if args.against else None
        metadata = None
        if args.backend == 'apfs-image':
            from image_worker import metadata, validate
            validate(rules)
            if old:
                validate(old)
        data = Inventory(args.root, rules, old, args.expand, args.progress, metadata).scan()
        print(render(prepare(data), args.command, args.format))
    except BrokenPipeError:
        return 0
    except (ValueError, OSError, subprocess.TimeoutExpired, RecursionError) as exc:
        print(f'无法完成预览 {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
