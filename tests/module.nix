# 通过 nixpkgs 的模块求值验证开关、断言和软件包，不激活系统。
{pkgs}: let
  inherit (pkgs) lib;
  evaluate = settings:
    (lib.evalModules {
      specialArgs = {inherit pkgs;};
      modules = [
        ../module.nix
        {
          options = {
            launchd.daemons = lib.mkOption {
              type = lib.types.attrsOf lib.types.attrs;
              default = {};
            };
            environment.systemPackages = lib.mkOption {
              type = lib.types.listOf lib.types.package;
              default = [];
            };
            assertions = lib.mkOption {
              type = lib.types.listOf lib.types.attrs;
              default = [];
            };
          };
          config.programs.darwin-impermanence = settings;
        }
      ];
    }).config;
  enabled = evaluate ((import ../examples/policy.nix) // {enable = true;});
  # 本机文件在构建机上可以不存在，只有实际运行时才读取。
  external = evaluate {
    enable = true;
    policyFile = "/some home/private/policy.nix";
  };
  # 使用含空格的路径验证命令参数转义和非特权任务。
  boot = {
    enable = true;
    mode = "onBoot";
    user = "example";
    root = "/Users/Shared/test home/root";
    stateDirectory = "/Users/Shared/test home/state";
    files = ["keep"];
  };
  dual = {
    enable = true;
    mode = "onBoot";
    roots.data = (builtins.removeAttrs boot ["enable" "mode"]) // {backend = "apfs-swap";};
    roots.tmp = {
      backend = "tmpfs";
      root = "/opt/scratch";
      user = "example";
      sizeMiB = 16;
    };
    services.demo = {
      user = "example";
      requires = ["data" "tmp"];
      programArguments = ["/usr/bin/true"];
    };
  };
  # 发布卷与工作树分别以管理员和普通用户运行，不允许复用缓存挂载点。
  gated = evaluate (lib.recursiveUpdate dual {roots.data.publishAt = "/opt/di-data";});
  # 只有受保护的 APFS 目录可绑定账号，策略应在入口关闭时仍可读取。
  withHome = extra:
    evaluate (boot
      // {
        allowHome = true;
        homeAlias = true;
        publishAt = "/opt/di-home";
      }
      // extra);
  # 镜像后端使用独立状态目录和特权挂载任务，用户服务不提权。
  image = extra:
    evaluate (boot
      // {
        backend = "apfs-image";
        allowHome = true;
        root = "/Users/example";
        stateDirectory = null;
      }
      // extra);
  modify = path: value: valid (evaluate (lib.recursiveUpdate dual (lib.setAttrByPath path value)));
  task = (evaluate boot).launchd.daemons.darwin-impermanence;
  valid = result: builtins.all (item: item.assertion) result.assertions;
  invalidPath = policyFile:
    !(builtins.tryEval (valid (evaluate {
      enable = true;
      inherit policyFile;
    }))).success;
in
  assert (evaluate {}).environment.systemPackages == [];
  assert !(valid (evaluate {enable = true;}));
  assert !(valid (evaluate {
    enable = true;
    policyFile = "/external.json";
    files = ["a"];
  }));
  assert enabled.launchd.daemons == {};
  assert valid (evaluate boot);
  assert valid (evaluate dual);
  assert valid (image {});
  assert (image {}).launchd.daemons.darwin-impermanence.serviceConfig.UserName == "root";
  assert lib.hasInfix "/opt/darwin-impermanence-default" (image {}).launchd.daemons.darwin-impermanence.command;
  assert !(valid (image {allowHome = false;}));
  assert !(valid (image {sizeMiB = 64;}));
  assert !(valid (image {root = "/Users/other";}));
  assert !(valid (image {stateDirectory = "/Users/Shared/store";}));
  assert !(valid (image {snapshots.enable = true;}));
  assert !(valid (image {
    files = [];
    policyFile = "/Users/EXAMPLE/policy.nix";
  }));
  assert valid gated;
  assert valid (withHome {});
  assert !(valid (withHome {allowHome = false;}));
  assert !(valid (withHome {publishAt = null;}));
  assert !(valid (withHome {root = "/Users/example";}));
  assert !(valid (withHome {
    files = [];
    policyFile = "/Users/EXAMPLE/policy.nix";
  }));
  assert !(modify ["roots" "tmp" "homeAlias"] true);
  assert gated.launchd.daemons.darwin-impermanence-gate-data.serviceConfig.UserName == "root";
  assert gated.launchd.daemons.darwin-impermanence-root-data.serviceConfig.UserName == "example";
  assert !(modify ["roots" "data" "publishAt"] "/opt/scratch/test");
  assert !(modify ["roots" "data" "publishAt"] "/Users/example/live");
  assert !(modify ["roots" "tmp" "publishAt"] "/opt/no");
  # 后端枚举应在求值阶段拒绝拼写错误。
  assert !(builtins.tryEval (modify ["roots" "data" "backend"] "apfs-swaap")).success;
  assert lib.hasInfix "apfs-swap" task.command;
  assert (evaluate dual).launchd.daemons.darwin-impermanence-root-tmp.serviceConfig.UserName == "root";
  assert !(modify ["roots" "tmp" "files"] ["bad"]);
  assert !(modify ["roots" "tmp" "root"] "/Users/example");
  assert !(modify ["roots" "data" "stateDirectory"] "/opt/Scratch/sub");
  assert !(modify ["services" "demo" "requires"] ["not-found"]);
  assert !(modify ["services" "demo" "user"] "other");
  assert !(modify ["services" "demo" "programArguments"] ["relative"]);
  assert !(valid (evaluate (boot // {user = "root";})));
  assert !(valid (evaluate (boot // {stateDirectory = null;})));
  assert !(valid (evaluate (boot // {stateDirectory = boot.root;})));
  assert task.serviceConfig.UserName == "example" && task.serviceConfig.RunAtLoad && !task.serviceConfig.KeepAlive;
  assert lib.hasInfix "'/Users/Shared/test home/root'" task.command;
  assert !(lib.hasInfix "--allow-home" task.command);
  assert invalidPath "relative.nix";
  assert invalidPath "${../examples/policy.nix}";
  assert valid enabled && valid external;
  assert builtins.length enabled.environment.systemPackages == 1;
  assert (builtins.head external.environment.systemPackages).name == "darwin-impermanence";
    builtins.head enabled.environment.systemPackages
