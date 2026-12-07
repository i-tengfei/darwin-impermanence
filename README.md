# darwin-impermanence

为 macOS 用户声明重启后要保留的主目录内容。默认只预览。选择启动模式并完成登记后，工具会在下一次启动把未声明项移到主目录外的私有恢复区。

**实验性项目，建议先在隔离目录中验收。** 对真实主目录启用前请阅读[使用限制](#真实主目录的限制)。没有任何内置个人规则。

## 选择后端

默认的 `directory` 后端维持原地重置。可写父目录下的独立 APFS 工作树可选 `apfs-swap`，每次准备一个仅含保留项的新版本。纯临时缓存可选限额 `tmpfs`。支持多个具名根目录和等待这些目录就绪的前台服务。参见[双后端配置、登录时序与恢复边界](BACKENDS.md)。

## 查看结果

需要 Python 3.9+。使用 Nix 清单时需要 nix-instantiate，JSON 清单无此依赖。无需安装 Python 第三方包。在调用方准备一份独立清单，可参考 [示例](examples/policy.nix)。以下命令假设清单位于用户配置目录，从项目根目录运行。

```sh
export DI_POLICY="$HOME/.config/darwin-impermanence/policy.nix"
./darwin-impermanence status --progress
./darwin-impermanence audit
./darwin-impermanence dry-run --expand Documents
```

每次命令重新遍历指定主目录，较大的目录可能需要几分钟。进度只发到标准错误。默认检查当前用户的主目录，也可以使用 `--root /path/to/mock-home` 指定测试目录。普通文件只读取元数据，额外读取命令自身、模板和显式指定的声明文件。不会读取个人文档内容。Nix 清单应来自可信来源，命令按独立表达式限制求值，关闭导入派生和默认搜索路径。

## 修改保留声明

显式传入 `--policy` 时优先使用该文件，否则读取 `DI_POLICY`。两者都没有时在扫描前退出。工具不会自动加载仓库里的示例。JSON 和 Nix 清单都只接受 `directories` 和 `files`。

Nix 清单可用 `builtins.fromJSON (builtins.readFile ./policy.local.json)` 引用同目录的私有明细。受限求值只额外放行这个常规文件，不接受指向其他位置的软链接。清单依赖的明细缺失时预览失败。请独立备份私有明细，避免提交到 Git。

只列出要保留的路径。目录包含所有子项，包括隐藏文件、构建产物和缓存。单文件仅匹配同名普通文件。同名符号链接或类型冲突标为未核实。父目录不因此整棵保留。路径相对主目录，区分实际拼写，不支持通配符、嵌套声明或空清单。

```nix
# 示例仅保留文稿和一个应用设置文件。
{
  directories = ["Documents"];
  files = [".config/example/settings.json"];
}
```

可以复制一份清单进行比较。以下命令同时评估两份规则，只遍历一次。diff 比较同一批现存路径在两份规则下的命运，不比较历史磁盘快照。

```sh
candidate="$(dirname "$DI_POLICY")/candidate.nix"
cp -n "$DI_POLICY" "$candidate"
# 编辑同目录的 candidate.nix 后查看旧规则到新规则的变化。
./darwin-impermanence diff --against "$DI_POLICY" --policy "$candidate" --progress
```

JSON 清单使用相同字段。status 返回总量，audit 列出关注路径、硬链接和扫描缺口，dry-run 列全部汇总行。所有命令支持 `--format json`。dry-run 还支持离线 HTML。可重复使用 `--expand` 展开某个相对目录，默认已展开 Library 和常见的混合目录。

## 生成新的离线报告

报告只输出到标准输出。以下示例通过 shell 创建独立结果文件。建议将含有主目录路径的报告保存在本地，避免提交或分享。示例将报告放在用户自己的目录中。

```sh
umask 077
mkdir -p "$HOME/Reports"
./darwin-impermanence dry-run --format html --progress > "$HOME/Reports/preview-$(date +%Y%m%d-%H%M%S).html"
```

- 清单之外标为“丢弃”仅指未被声明保留。登录、云同步与 Home Manager 可能重新生成其中的内容。本工具无法预测云端行为。
- 按普通文件路径相加逻辑大小与分配量（st_blocks × 512）。目录开销和链接本身不计。APFS 克隆、硬链接、稀疏映像和占位文件会使合计与磁盘用量不同，两列都不能预测可释放空间。
- 遍历使用目录文件描述符，不跟随子项软链接，不进入其他设备的挂载点或标记为未下载的云目录。未下载的普通文件可计入逻辑大小。工具无法识别所有同设备挂载别名。扫描不是原子快照，文件变化会产生缺口。
- 未核实的条目不会按已确认的零大小处理。汇总行存在跳过项时仅统计可见部分。报告展示跳过原因和最多 100 个样例。声明未观察到可能源于缺失、权限或挂载。退出码 0 表示生成报告，使用自动化时另查 issues 和 unseen。无效清单和根目录不可访问时返回 2。
- 每个汇总行的建议复核标签只由名称和大小推断。未带标签的文件也可能非常重要。请在操作前独立备份。

## 可选 nix-darwin 模块

Flake 导出 `darwinModules.default`。模块复用宿主的 nixpkgs，默认只安装命令，不会自动操作任何目录。启用后选择一种方式提供保留规则。两种方式混用或均未提供时，模块断言失败。

对包含私人路径的规则，建议由调用方传递 `policyFile`。这里使用没有 Nix 上下文的绝对路径字符串。构建时只有文件位置进入启动脚本，运行时再读取清单。请将私有明细和报告置于 Flake 源之外或由 Git 忽略，并使用 Git 源，避免把整个目录复制到 Nix Store。

```nix
# 主机选择自己的保留清单，修改清单后重新运行预览即可。
{inputs, ...}: {
  imports = [inputs.darwin-impermanence.darwinModules.default];
  programs.darwin-impermanence = {
    enable = true;
    policyFile = "/Users/example/.config/darwin-impermanence/policy.nix";
  };
}
```

公开规则也可以直接写在调用方模块中。这种方式会把展开的路径列表放入 Nix Store。

```nix
# 对无需保密的路径，在主机配置中内联声明。
{inputs, ...}: {
  imports = [inputs.darwin-impermanence.darwinModules.default];
  programs.darwin-impermanence = {
    enable = true;
    directories = ["Documents"];
    files = [".config/example/settings.json"];
  };
}
```

## 在临时目录验证默认 directory 后端

以下命令在 macOS 上运行，只有新建的测试目录会参与重置。在全新的测试目录中将 `--backend apfs-swap` 加到下面的 di 函数即可测试整树交换。保留目录中的隐藏文件会一并保留。单独保留文件时，仅留下通往它的必要父目录和已声明的同级对象。

```sh
set -eu
umask 077
base=$(mktemp -d /Users/Shared/di-demo.XXXXXXXX)
mkdir -p "$base/home/Documents" "$base/home/.config/example"
echo keep > "$base/home/Documents/note"
echo '{}' > "$base/home/.config/example/settings.json"
echo temporary > "$base/home/.config/example/session"
export DI_POLICY="$PWD/examples/policy.nix"
di() { ./darwin-impermanence "$1" --root "$base/home" --state "$base/state" --confirm; }
./darwin-impermanence dry-run --root "$base/home"
di enroll
di reset
test ! -e "$base/home/.config/example/session"
di history
di rollback
test -e "$base/home/.config/example/session"
```

- `enroll` 登记当前用户、目录身份、规则摘要、快照选项和本次启动 UUID。登记会做预检，不会移动数据。修改保留规则后需要重新审阅并登记。
- `reset` 立即执行一次。`boot` 是启动任务的入口，同一次启动只成功处理一次。初次登记时本次启动已记为处理完毕。没有登记、路径拼写冲突、类型不符、零命中、遇到不可访问的待移目录、跨设备挂载或云占位项时停止。未命中的单条规则可由 `status` 返回的报告复核。
- `history` 查看当前登记、最近一次事务和未完成事务的编号。`disarm` 停止后续重置。请保留状态目录，直到确认不再需要恢复数据。
- 每次重置先写入完整移动计划，再把未声明项逐个原子改名到独立的私有恢复区。恢复区与目标同卷，权限必须为 0700。其下的 `<事务编号>/plan.json` 映射原路径和数字槽位。移动不释放磁盘空间，工具不会自动清空恢复区。
- `rollback` 按倒序恢复最近一次事务，支持连续回滚。`recover` 处理未完成的事务。下次启动发现中断记录时仅尝试恢复。遇到同名文件、父目录被换成软链接等冲突，会保留数据并停止，先另存冲突文件再执行 `recover`。成功恢复后会解除登记。已声明文件之后的编辑不属于回滚范围。
- 写命令都要求 `--confirm`，必须显式传入规范的 `--root` 和 `--state` 绝对路径。只允许 macOS 非 root 用户操作自己的主目录或指定测试区下的自有目录。测试区包括 `/Users/Shared/`、`/private/tmp/` 和 `/private/var/folders/`，请始终使用新建的私有子目录。

## 开机重置

调用方在 Flake 中添加 `inputs.darwin-impermanence.url = "github:i-tengfei/darwin-impermanence";`，并将输入传给主机模块。以下示例仅适用于刚刚创建的专用测试目录。请将示例用户名和路径换成本机对应值。

```nix
# 仅针对隔离目录，每次启动最多重置一次。
{inputs, ...}: {
  imports = [inputs.darwin-impermanence.darwinModules.default];
  programs.darwin-impermanence = {
    enable = true;
    mode = "onBoot";
    user = "example";
    root = "/Users/Shared/di-demo.example/home";
    stateDirectory = "/Users/Shared/di-demo.example/state";
    directories = ["Documents"];
    files = [".config/example/settings.json"];
  };
}
```

系统加载任务后，先以目标用户执行已安装的 `darwin-impermanence dry-run --root "$base/home"`，复核后执行 `darwin-impermanence enroll --root "$base/home" --state "$base/state" --confirm`。首次实际重置发生在下一次启动。可用 `darwin-impermanence history --root "$base/home" --state "$base/state"` 核对启动记录。任务通过系统 LaunchDaemon 调度，按配置的用户身份运行。它等待 Nix 卷，并且不常驻、不循环重试。

### 真实主目录的限制

这是实验性功能。先独立备份数据并验证恢复。使用真实主目录还需要设置 `allowHome = true`，在每条事务命令中传 `--allow-home`，恢复区必须位于 `/Users/Shared/` 下。主目录中存放的清单及其私有明细都需要明确保留。注意 SSH 密钥、Home Manager 链接、钥匙串、应用沙盒、云盘和同步客户端。工具拒绝直接移走标准 iCloud 和 CloudStorage 目录，无法推断其他同步服务的远端删除语义。请完整保留同步根目录。

macOS 不保证 LaunchDaemon 严格先于用户登录。检测到目标用户的图形或终端会话时会拒绝真实主目录重置。登录与重置仍存在竞态，隐私权限、未挂载的卷、运行中的服务和文件系统变化也可能阻止执行。单次移动原子化，整批操作依靠事务恢复。数据被移出主目录后，系统和应用仍可重新创建文件。项目不修改系统卷、不阻塞登录、不保证安全擦除，也不提供恶意并发写入下的安全隔离。

### 可选整卷快照

默认关闭。选择 `snapshots.enable = true` 时，登记和手动重置也要传入 `--snapshot`。有待移动项时，先调用 `tmutil localsnapshot` 并确认目标卷出现新的 Time Machine 本地快照。命令可能覆盖其他可用卷，需要系统支持和权限。若快照不可用，重置会停止。系统可自动回收快照。工具的回滚只使用私有恢复区，不恢复整个卷，也不自动删除快照。

## 验证

```sh
python3 -B -m unittest discover -s tests -v
alejandra --check flake.nix module.nix examples/policy.nix tests/module.nix tests/boot.nix tests/backends.nix native/default.nix
# 若本地配置了 <nixpkgs>，可测试模块开关和生成的软件包。
nix-instantiate --eval --strict -E '(import ./tests/module.nix { pkgs = import <nixpkgs> {}; }).name'
```

测试在普通用户的临时目录执行，覆盖中断恢复、同名冲突、重复启动、规则变更、挂载点和软链接。快照接口在单元测试中使用模拟返回值。签入的 tests/boot.nix 可用匹配的 nix-darwin、nixpkgs 源构建隔离启动项和命令，构建本身不安装任务。
