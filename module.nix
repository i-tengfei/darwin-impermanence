# 默认安装只读预览入口。只有显式选择启动模式才注册目标用户的任务。
{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.darwin-impermanence;
  inline = cfg.directories != [] || cfg.files != [];
  absolute =
    lib.types.addCheck lib.types.str (path:
      lib.hasPrefix "/" path && path != "/" && !(builtins.hasContext path));
  # 外部清单只传入路径字符串，私有明细由目标用户在运行时读取。
  policy =
    if cfg.policyFile != null
    then cfg.policyFile
    else
      pkgs.writeText "darwin-impermanence.json" (builtins.toJSON {
        inherit (cfg) directories files;
      });
  cli = pkgs.writeShellScriptBin "darwin-impermanence" ''
    export DI_POLICY=${lib.escapeShellArg (toString policy)}
    export PATH=${lib.makeBinPath [pkgs.nix]}:/usr/bin:/bin:/usr/sbin:/sbin
    exec ${pkgs.python3}/bin/python3 -EsB ${./src}/main.py "$@"
  '';
  onBoot = cfg.mode == "onBoot";
  # 登记与启动使用相同的目标和策略。登记当次启动只记录，不做重置。
  args =
    [
      "--root"
      cfg.root
      "--state"
      cfg.stateDirectory
      "--confirm"
    ]
    ++ lib.optional cfg.allowHome "--allow-home" ++ lib.optional cfg.snapshots.enable "--snapshot";
  ready = cfg.user != null && cfg.root != null && cfg.stateDirectory != null;
in {
  options.programs.darwin-impermanence = {
    enable = lib.mkEnableOption "主目录预览及可恢复重置命令";
    mode = lib.mkOption {
      type = lib.types.enum ["preview" "onBoot"];
      default = "preview";
      description = "使用 onBoot 时还需手动登记，切换配置不会重置主目录。";
    };
    user = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "[a-zA-Z_][a-zA-Z0-9_.-]*");
      default = null;
      description = "启动任务使用的非特权本地账户。";
    };
    root = lib.mkOption {
      type = lib.types.nullOr absolute;
      default = null;
      description = "该账户的主目录或专用测试目录的规范绝对路径。";
    };
    stateDirectory = lib.mkOption {
      type = lib.types.nullOr absolute;
      default = null;
      description = "与目标同卷，位于目标之外的独立私有目录，保存事务和移出的数据。";
    };
    allowHome = lib.mkEnableOption "允许已手动登记的真实主目录作为启动目标";
    snapshots.enable = lib.mkEnableOption "重置前要求成功创建并核验 Time Machine 本地快照";
    policyFile = lib.mkOption {
      type = lib.types.nullOr absolute;
      default = null;
      description = "运行时读取的 Nix 或 JSON 清单绝对路径字符串，与内联规则互斥。";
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
        message = "请指定 policyFile 或非空的 directories / files，只能选一种方式。";
      }
      {
        assertion = !onBoot || (ready && cfg.user != "root" && cfg.root != cfg.stateDirectory);
        message = "onBoot 需要非 root 的 user、root 和独立的 stateDirectory。";
      }
      {
        assertion = onBoot || !(cfg.allowHome || cfg.snapshots.enable);
        message = "allowHome 和 snapshots.enable 仅用于 onBoot 模式。";
      }
    ];
    environment.systemPackages = [cli];
    # 由系统域调度，进程以目标用户运行。等待 Nix 卷，禁止循环重试。
    launchd.daemons.darwin-impermanence = lib.mkIf (onBoot && ready) {
      command = lib.escapeShellArgs (["${cli}/bin/darwin-impermanence" "boot"] ++ args);
      serviceConfig = {
        UserName = cfg.user;
        RunAtLoad = true;
        KeepAlive = false;
      };
    };
  };
}
