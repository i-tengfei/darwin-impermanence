# 存储后端与启动顺序

| 后端 | 适用目录 | 何时可用 | 回滚范围 |
|---|---|---|---|
| `apfs-swap` | 可暂停写入、父目录可写的 APFS 目录 | 准备新树并原子交换后 | 整个目录版本 |
| `tmpfs` | 可以完全丢失的缓存和构建临时数据 | 内存卷、容量、挂载选项和所有权全部核验后 | 无，卸载或重启即丢失 |

## 两个根目录和一个受管服务

以下配置仅为例子，调用方需提供真实的普通用户、空闲专用目录及前台服务程序。先停掉该程序原有的启动项，确保只有一个入口。如果使用同一用户的多个服务，可分别声明所需的根目录。

```nix
# 将服务数据和易失缓存分开。两个目录都通过就绪检查后才启动程序。
{inputs, ...}: {
  imports = [inputs.darwin-impermanence.darwinModules.default];
  programs.darwin-impermanence = {
    enable = true;
    mode = "onBoot";
    roots = {
      work = {
        user = "example";
        backend = "apfs-swap";
        # 工作树只供重置程序访问，应用使用下方临时入口。
        root = "/Users/Shared/example-worker/data";
        publishAt = "/opt/example-work";
        stateDirectory = "/Users/Shared/example-worker/vault";
        directories = ["projects"];
        files = ["config/settings.json"];
      };
      scratch = {
        user = "example";
        backend = "tmpfs";
        root = "/opt/example-scratch";
        sizeMiB = 256;
      };
    };
    services.worker = {
      user = "example";
      requires = ["work" "scratch"];
      timeoutSeconds = 120;
      programArguments = [
        "/opt/example/bin/worker"
        "--foreground"
        "--data" "/opt/example-work/live"
        "--cache" "/opt/example-scratch"
      ];
    };
  };
}
```

`roots` 使用名称作为键。顶层目录使用保留名称 `default`。每个根目录及恢复区必须相互独立。持久化规则可以用 `policyFile` 代替内联列表，内容摘要发生变化后需要重新登记。受管服务的账号必须与所有依赖的所有者一致。

切换到 onBoot 配置会加载启动项，临时卷可能在这次激活时就挂载。持久化目录仍需手动登记。先以目标用户准备私有父目录、目标目录和至少一个命中的保留项。新配置会为每个持久化根安装 `di-名称` 命令，例如：

```sh
di-work dry-run
di-work enroll --confirm
di-work history
```

登记只记录当前启动标识，不会标记为就绪。下次启动时自动处理。也可以在停止其他写入者后显式运行 `di-work reset --confirm`。若服务已在本次激活时等待超时，需在就绪后重新启动该服务。检查命令如下。

```sh
di-work ready
di-work generations
di-tmpfs ready /opt/example-scratch example 256
di-tmpfs gate-ready /opt/example-work example 1
```

## APFS 的可选启动隔离

`publishAt` 指定一个独立的、位于 `/opt/` 下的临时挂载点。启用后，应用应始终通过 `<publishAt>/live` 打开数据。底层 `root` 仍是同卷 APFS 目录，工作树大小不受这个 1 MiB 临时卷限制。未配置时不会额外挂载，直接路径必须由使用方协调访问。

1. 重启后上次的链接随临时卷消失。挂载前底层目录为空且权限为 0000。root 任务只负责创建受保护的 tmpfs 和固定链接 `live → .links/current`。卷根为 root 所有、权限 0711，只有目标用户能进入私有的 `.links`，此时 `current` 尚不存在。
2. 普通用户的启动任务最多等待挂载 120 秒，超时以 75 退出。重置或核验完成并写入事务记录后，普通用户原子创建 `current` 指向工作树。入口未发布时，通过 `live` 读写会失败。应用可重试，也可通过 `services.*.requires` 等待。不会拦截 GUI、SSH 或无关服务。
3. 登记绑定发布路径。使用生成的 `di-work` 命令会自动传入 `--publish-at`。独立调用时须在 PATH 提供模块构建的 `di-tmpfs`。改变发布路径前应先用原配置解除登记，保留历史，使用新空状态目录重新登记。登记、重置、解除登记和回滚需要已挂载的入口。
4. `gate-ready` 只核验挂载结构。应用应检查 `di-work ready`，它还验证启动标识、策略及实际链接。若交换已提交而创建链接失败，排除故障后运行 `di-work boot --confirm` 可在本次启动内重新发布，不重复交换。已有冲突对象会阻止发布，程序不会覆盖它。
5. 再次交换、解除登记和回滚会先撤下入口。应用已打开的描述符不会被强制撤销。停止配置前请先停止写入并解除登记，停用启动项不会自行卸载挂载。不要把底层路径交给应用，也要排查应用缓存的真实路径、书签及其他别名。此功能保护约定的入口，不能阻止同一用户直接访问底层工作树。

## 实验账号的标准主目录路径

仅在独立测试账号上使用 `homeAlias`。保持账号数据库中的 `/Users/<用户名>` 不变，由管理员在事先确认不存在的该路径准备一条 root 持有的绝对符号链接，目标必须恰好为 `<publishAt>/live`。模块只验证此链接，不负责创建账号、替换已有目录或迁移个人数据。不要将现有主账号改成这种布局。

```nix
# 调用方为独立测试账号提供专用工作树，主目录入口由管理员另行准备。
programs.darwin-impermanence = {
  enable = true;
  mode = "onBoot";
  roots.home = {
    user = "di_example";
    backend = "apfs-swap";
    root = "/Users/Shared/di-store.example/data";
    stateDirectory = "/Users/Shared/di-store.example/vault";
    publishAt = "/opt/di-home-example";
    homeAlias = true;
    allowHome = true;
    directories = ["Documents"];
    files = [".config/keep"];
  };
};
```

- 工作树与状态目录应位于 `/Users/Shared/` 下由测试用户独占的私有父目录。清单及其依赖必须在工作树、账号入口、挂载点和恢复区之外。启动时优先使用内联声明，避免依赖尚未发布的主目录。
- 每个账号只配置一个这样的入口。生成的 `di-home` 自动传入 `--home-alias --allow-home --publish-at`。预览读取底层工作树。登记绑定账号路径，关闭入口后仍执行主目录会话检查。入口未发布时读写会失败。若 GUI 或终端已登录，程序会拒绝重置，需在会话退出后处理。模块不会暂停登录。
- 普通应用按 `/Users/di_example` 访问，依次经过 `/opt/di-home-example/live` 和临时卷上的私有链接。入口就绪检查会比对账号路径和工作树身份。回滚或解除登记后入口关闭，重新登记不会立即发布。
- 在 macOS 26.3 的独立非登录账号上，验证了 `getpwuid`、`NSHomeDirectory`、`NSHomeDirectoryForUser`、`FileManager`、波浪号和环境变量。清除 HOME 后仍可通过原生 API 读取。验证还包括 Foundation 原子写入、卸载后阻止经账号路径读写、同次启动重新挂载与两代回滚。测试构建见 [home.nix](tests/home.nix)，非沙盒原生探针见 [home-probe.m](tests/home-probe.m)。
- **已复现的绕过路径**。在发布期间调用 `realpath` 可以得到底层 APFS 路径，入口关闭后同一用户依然能通过此路径读取数据。旧文件描述符、书签和缓存的物理路径不能靠符号链接撤销。该实验只覆盖路径透明性。未验证实际账号跨重启登录、SSH 登录、钥匙串、iCloud 或沙盒容器。[Apple 对 NSHomeDirectory 的说明](https://developer.apple.com/documentation/foundation/nshomedirectory%28%29)指出沙盒应用可能得到应用容器路径。

## APFS 交换的边界

1. 先预检同卷、权限、声明命中、挂载和数据类型。真实主目录或其子目录需要 `allowHome`，且不得存在该用户的活动登录会话。普通账户通常无权写入 `/Users`，无法直接交换整个个人主目录。请采用可写父目录下的独立工作树。请勿放宽系统目录权限。
2. 在状态目录内准备新树。程序用 Darwin 的 `clonefileat` 逐文件克隆，使用 `fcopyfile` 复制目录元数据，在保留范围内重建硬链接，保留软链接自身。跨保留边界的硬链接、其他账户的文件、特殊文件、云占位符和不支持的权限会让操作停止。克隆可能改变 inode，不能依赖原文件 ID、已有书签或应用索引继续有效。
3. 重新核对源树和目录身份，先写事务记录，再以 `renameatx_np(RENAME_SWAP)` 交换同卷两个目录。交换后再次通过旧树描述符复查源数据，发现扫描与交换之间的变更时撤销交换并停止发布。单次交换保证路径切换原子性。克隆和扫描不提供整个树的原子快照，必须让写入者静止。元数据越多，准备时间越长。切换前失败可能留下未启用的暂存树。
4. `rollback --confirm` 会交换回整个旧版本，切换之后对保留文件的编辑也会从当前路径移出。新版本保留在事务目录的 `tree` 中。启动中断时，程序会先按两个目录的身份判断交换是否发生，再恢复旧版本。恢复后解除登记。历史和暂存数据均占用空间，不会自动清除。

## tmpfs 约束

只允许 `/opt/` 下的新目录或权限为 0000 的 root 所有空目录。所有父目录须存在、属于 root、不能允许组或其他用户写入，也不接受扩展 ACL 和软链接。拒绝用临时卷覆盖已有数据。不要使用 Homebrew 管理的父目录。这个后端不接收保留规则、恢复区或快照选项。

挂载由没有 setuid 位的独立原生程序执行。仅挂载任务使用 root，程序不加载策略。挂载选项包含 `nosuid,nodev,noexec,nobrowse`。卷顶层为指定用户所有、权限 0700，底层空目录保持 0000。重复调用会验证现有挂载而不覆盖。出现错误先检查挂载状态，工具不会强制卸载已有卷。停用配置不会主动卸载在用卷，卸载前必须停用写入者并另存必要内容。容量上限不能保证系统内存充足。

## 访问时序

- `RunAtLoad` 不保证守护进程之间的启动顺序。受管服务通过显式检查本次启动 UUID、登记、事务、策略摘要和实际挂载状态来决定能否启动。超时退出码为 75，拒绝降级到未准备好的磁盘路径。
- 服务轮询 `ready` 时会短暂持有共享锁。`boot` 在开始事务前最多等待 10 秒取得工作树与状态目录的锁，超时停止。手动重置遇到占用立即失败。事务开始后的错误不会触发自动重试。
- `guard` 在共享锁内复核持久化目录，运行前台子进程并保持锁。只要监督进程持有锁，同一登记的交换、恢复和重置就会失败。独立调用 `ready` 只能观察瞬时状态。服务派生后台进程后自行退出、外部卸载或绕过监督直接访问都不在保证范围内。
- 已打开的文件描述符在交换后仍指向旧对象。没有参与等待的数据库、同步程序、登录会话和系统服务都可能提前访问。模块不修改 PAM、AuthorizationDB 或其他服务，不拦截 GUI 和 SSH 登录。请勿用于整个 Data 卷、系统目录、数据库热切换或无法停止写入的目录。
- 所有启动任务仍依赖挂载后的 Nix Store。多个根目录分别提交，不提供跨卷、跨目录的统一事务。

## 测试范围

`tests/backends.nix` 使用真实 nix-darwin 构建两个后端及服务入口。将构建结果链接到专用测试目录的 `bundle` 后，从该目录运行 `tests/integration.sh`。脚本验证服务等待、持锁互斥、缺少临时卷时阻止服务及整树回滚。它不会以管理员身份挂载卷或安装系统任务。`tests/gate.sh` 另行验证真实挂载。它要求在全新的 `/Users/Shared/di-gate.随机后缀` 下放置源码与原生助手，由管理员预先在 `/opt/di-gate-相同后缀` 准备 1 MiB 的 gate 卷，脚本本身以普通用户运行。完成后由挂载方卸载该测试卷。
