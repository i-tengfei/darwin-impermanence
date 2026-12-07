# darwin-impermanence

为 macOS 声明重启后要保留的内容。默认只预览。启用开机任务后，APFS 工作树在登记后的下一次启动按清单重建，纯临时卷随重启清空。

**实验性项目，建议先在隔离目录中验收。** 对真实主目录启用前请阅读[使用限制](#真实主目录的限制)。没有任何内置个人规则。

## 选择后端

- 默认的 `apfs-swap` 适用于父目录可写、可暂停写入的独立 APFS 工作树。旧树完整存入同卷恢复区。需要隔离启动期间的访问时，配置 `publishAt` 并让应用只用其下的 `live` 路径。入口随重启消失，仅在本次重置完成后开放。
- `tmpfs` 适用于可完全丢失的缓存。不接受保留清单。支持多个具名根目录和等待指定目录就绪的前台服务。参见[双后端配置与启动隔离](BACKENDS.md)。

### 从旧版升级

`directory` 已移除。旧配置显式指定它时会报错。未指定后端的旧登记和缺少后端标识的记录也不会被当作 APFS 登记。仅使用预览的配置无需修改。

先停用旧启动任务并停止写入，用[最后支持原地重置的版本](https://github.com/i-tengfei/darwin-impermanence/tree/e2913ea0403e3a81c6f67cd213977f6bf3e4771c)检查历史，完成待恢复事务及所需回滚，再解除登记。保留原恢复区与备份。确认父目录可写、工作树能整体替换后，使用新空恢复区预览并重新登记。不要手改登记记录或放宽 `/Users` 权限。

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

## 在临时目录验证 APFS 交换

以下命令在 macOS 上运行，只有新建的测试目录会参与重置。这个例子直接操作独立工作树，未启用发布入口。保留目录中的隐藏文件会一并保留。单独保留文件时，仅留下通往它的必要父目录和已声明的同级对象。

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
- 存在未声明项时，克隆保留内容并交换整树。恢复区必须在同卷、权限为 0700。旧版本留在 `<事务编号>/tree`，不自动清理，也不承诺释放空间。
- `rollback` 按倒序回滚整个版本，包括声明文件后续的编辑。换出的版本仍在事务目录中。`recover` 处理未完成的事务。下次启动发现中断记录时仅尝试恢复。对象身份不符时停止。成功恢复后解除登记，发布入口关闭。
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

普通账号通常无法写入 `/Users`，无法交换整个真实主目录。建议在独立工作树中应用规则，真实主目录继续使用只读预览。不要把系统账号的 Home 改为临时入口。主目录内的子目录仍需 `allowHome = true` 和 `--allow-home`，恢复区须在 `/Users/Shared/` 下。检测到活动图形或终端会话时会拒绝重置。APFS 交换拒绝标准云同步根目录。

模块不拦截登录。直接访问底层目录、书签解析出的真实路径以及已经打开的文件描述符都可能绕过临时入口。先独立备份，停止其他写入者。模块不提供安全擦除或针对同一账号恶意进程的隔离。

### 可选整卷快照

默认关闭。选择 `snapshots.enable = true` 时，登记和手动重置也要传入 `--snapshot`。有待移动项时，先调用 `tmutil localsnapshot` 并确认目标卷出现新的 Time Machine 本地快照。命令可能覆盖其他可用卷，需要系统支持和权限。若快照不可用，重置会停止。系统可自动回收快照。工具的回滚只使用私有恢复区，不恢复整个卷，也不自动删除快照。

## 验证

```sh
python3 -B -m unittest discover -s tests -v
alejandra --check flake.nix module.nix examples/policy.nix tests/module.nix tests/boot.nix tests/backends.nix native/default.nix
# 若本地配置了 <nixpkgs>，可测试模块开关和生成的软件包。
nix-instantiate --eval --strict -E '(import ./tests/module.nix { pkgs = import <nixpkgs> {}; }).name'
```

测试在普通用户的临时目录执行，覆盖提前访问、发布重试、旧登记拒绝、中断恢复、重复启动、规则变更、挂载点和软链接。快照接口在单元测试中使用模拟返回值。签入的 tests/boot.nix 可用匹配的 nix-darwin、nixpkgs 源构建隔离启动项和命令，构建本身不安装任务。
