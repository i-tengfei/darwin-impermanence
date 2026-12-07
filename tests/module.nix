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
  assert invalidPath "relative.nix";
  assert invalidPath "${../examples/policy.nix}";
  assert valid enabled && valid external;
  assert builtins.length enabled.environment.systemPackages == 1;
  assert (builtins.head external.environment.systemPackages).name == "darwin-impermanence";
    builtins.head enabled.environment.systemPackages
