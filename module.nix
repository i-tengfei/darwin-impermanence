# 只安装主目录预览命令，不注册启动项。保留范围完全由调用方提供。
{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.darwin-impermanence;
  inline = cfg.directories != [] || cfg.files != [];
  # 外部清单只传入路径字符串，避免在系统求值或构建时读取私有明细。
  policy =
    if cfg.policyFile != null
    then cfg.policyFile
    else
      pkgs.writeText "darwin-impermanence.json" (builtins.toJSON {
        inherit (cfg) directories files;
      });
  cli = pkgs.writeShellScriptBin "darwin-impermanence" ''
    export DI_POLICY=${lib.escapeShellArg (toString policy)}
    export PATH=${lib.makeBinPath [pkgs.nix]}:$PATH
    exec ${pkgs.python3}/bin/python3 -B ${./src}/main.py "$@"
  '';
in {
  options.programs.darwin-impermanence = {
    enable = lib.mkEnableOption "只读的主目录重启预览命令";
    policyFile = lib.mkOption {
      type =
        lib.types.nullOr (lib.types.addCheck lib.types.str (path:
            lib.hasPrefix "/" path && !(builtins.hasContext path)));
      default = null;
      description = "运行时读取的 Nix 或 JSON 清单。填写绝对路径字符串，与内联规则互斥。";
    };
    directories = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [];
      description = "相对主目录递归保留的目录。内联路径会进入 Nix Store。";
    };
    files = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [];
      description = "相对主目录逐个保留的普通文件。内联路径会进入 Nix Store。";
    };
  };
  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = (cfg.policyFile != null) != inline;
        message = "请为 darwin-impermanence 指定 policyFile 或非空的 directories / files，只能选一种方式。";
      }
    ];
    environment.systemPackages = [cli];
  };
}
