# darwin-impermanence

为 macOS 本地用户模拟一次按声明重建主目录的结果。第一阶段只读。命令不含清理、移动、挂载、登录钩子或重启功能，不需要 sudo。重启电脑不会触发任何行为。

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
- 每个汇总行的建议复核标签只由名称和大小推断。未带标签的文件也可能非常重要。工具不是备份，也不提供实际的重启还原能力。

## 可选 nix-darwin 模块

Flake 导出 `darwinModules.default`。模块复用宿主的 nixpkgs，只安装预览命令。启用后选择一种方式提供保留规则。两种方式混用或均未提供时，模块断言失败。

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

## 验证

```sh
python3 -B -m unittest discover -s tests -v
alejandra --check flake.nix module.nix examples/policy.nix tests/module.nix
# 若本地配置了 <nixpkgs>，可测试模块开关和生成的软件包。
nix-instantiate --eval --strict -E '(import ./tests/module.nix { pkgs = import <nixpkgs> {}; }).name'
```

测试使用独立模拟目录，不读取真实主目录内容，也不运行系统激活。
