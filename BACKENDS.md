# 存储后端与启动顺序

| 后端 | 适用目录 | 何时可用 | 回滚范围 |
|---|---|---|---|
| [`apfs-image`](IMAGE.md) | 可直接挂载的全新目录或独立账号主目录 | 离线准备完成并挂载到原路径后 | 完整镜像代次 |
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
        # 专用目录直接挂载已完成重置的 APFS 镜像。
        backend = "apfs-image";
        root = "/opt/example-work";
        sizeMiB = 1024;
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
        "--data" "/opt/example-work"
        "--cache" "/opt/example-scratch"
      ];
    };
  };
}
```

`roots` 使用名称作为键。顶层目录使用保留名称 `default`。每个根目录及恢复区必须相互独立。持久化规则可以用 `policyFile` 代替内联列表，内容摘要发生变化后需要重新登记。受管服务的账号必须与所有依赖的所有者一致。

切换到 onBoot 配置会加载启动项，临时卷可能在激活时就挂载。镜像根需先由管理员初始化，再由目标用户填充至少一个声明项，审阅预览后登记。初始化仅接受此前不存在的目标和状态目录，详见 [镜像使用与恢复](IMAGE.md)。

```sh
di="$(command -v di-work)"
sudo "$di" init --confirm
sudo -u example mkdir /opt/example-work/projects
sudo -u example "$di" dry-run
sudo "$di" enroll --confirm
sudo "$di" history
```

登记仅记录本次启动标识。下次启动时自动处理。也可以在停止其他写入者后显式运行 `sudo "$di" reset --confirm`。若服务在激活时等待超时，需在就绪后重新启动该服务。

```sh
sudo -u example "$di" ready
sudo "$di" generations
di-tmpfs ready /opt/example-scratch example 256
```

## APFS 交换的边界

1. 先预检同卷、权限、声明命中、挂载和数据类型。真实主目录或其子目录需要 `allowHome`，且不得存在该用户的活动登录会话。普通账户通常无权写入 `/Users`，无法直接交换整个个人主目录。请采用可写父目录下的独立工作树。请勿放宽系统目录权限。
2. 在状态目录内准备新树。程序用 Darwin 的 `clonefileat` 逐文件克隆，使用 `fcopyfile` 复制目录元数据，在保留范围内重建硬链接，保留软链接自身。跨保留边界的硬链接、其他账户的文件、特殊文件、云占位符和不支持的权限会让操作停止。克隆可能改变 inode，不能依赖原文件 ID、已有书签或应用索引继续有效。
3. 重新核对源树和目录身份，先写事务记录，再以 `renameatx_np(RENAME_SWAP)` 交换同卷两个目录。交换后再次通过旧树描述符复查源数据，发现扫描与交换之间的变更时撤销交换。单次交换保证路径切换原子性。克隆和扫描不提供整个树的原子快照，必须让写入者静止。元数据越多，准备时间越长。切换前失败可能留下未启用的暂存树。
4. `rollback --confirm` 会交换回整个旧版本，切换之后对保留文件的编辑也会从当前路径移出。新版本保留在事务目录的 `tree` 中。启动中断时，程序会先按两个目录的身份判断交换是否发生，再恢复旧版本。恢复后解除登记。历史和暂存数据均占用空间，不会自动清除。

## tmpfs 约束

只允许 `/opt/` 下的新目录或权限为 0000 的 root 所有空目录。所有父目录须存在、属于 root、不能允许组或其他用户写入，也不接受扩展 ACL 和软链接。拒绝用临时卷覆盖已有数据。不要使用 Homebrew 管理的父目录。这个后端不接收保留规则、恢复区或快照选项。

挂载由没有 setuid 位的独立原生程序执行。仅挂载任务使用 root，程序不加载策略。挂载选项包含 `nosuid,nodev,noexec,nobrowse`。卷顶层为指定用户所有、权限 0700，底层空目录保持 0000。重复调用会验证现有挂载而不覆盖。出现错误先检查挂载状态，工具不会强制卸载已有卷。停用配置不会主动卸载在用卷，卸载前必须停用写入者并另存必要内容。容量上限不能保证系统内存充足。

## 访问时序

- `RunAtLoad` 不保证守护进程之间的启动顺序。受管服务通过显式检查本次启动 UUID、登记、事务、策略摘要和实际挂载状态来决定能否启动。超时退出码为 75，拒绝降级到未准备好的磁盘路径。
- 服务轮询 `ready` 时会短暂持有共享锁。`boot` 在开始事务前最多等待 10 秒取得目录锁，超时停止。手动重置遇到占用立即失败。事务开始后的错误不会触发自动重试。
- `guard` 在共享锁内复核持久化目录，运行前台子进程并保持锁。镜像后端以状态目录作为跨挂载的锁，并在服务运行时持有卷根描述符。只要监督进程持有锁，同一登记的交换、恢复和重置就会失败。独立调用 `ready` 只能观察瞬时状态。服务派生后台进程后自行退出、外部卸载或绕过监督直接访问都不在保证范围内。
- 已打开的文件描述符在交换后仍指向旧对象。没有参与等待的数据库、同步程序、登录会话和系统服务都可能提前访问。模块不修改 PAM、AuthorizationDB 或其他服务，不拦截 GUI 和 SSH 登录。请勿用于整个 Data 卷、系统目录、数据库热切换或无法停止写入的目录。
- 所有启动任务仍依赖挂载后的 Nix Store。多个根目录分别提交，不提供跨卷、跨目录的统一事务。

## 测试范围

`tests/backends.nix` 使用真实 nix-darwin 构建两个后端及服务入口。将构建结果链接到专用测试目录的 `bundle` 后，从该目录运行 `tests/integration.sh`。脚本验证服务等待、持锁互斥、缺少临时卷时阻止服务及整树回滚。它不会以管理员身份挂载卷或安装系统任务。镜像后端的隔离构建和原生账号探针分别见 [image.nix](tests/image.nix) 和 [image-probe.m](tests/image-probe.m)。实际验收范围和隐私限制见 [镜像使用与恢复](IMAGE.md)。
