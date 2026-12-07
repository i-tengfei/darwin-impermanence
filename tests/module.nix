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
