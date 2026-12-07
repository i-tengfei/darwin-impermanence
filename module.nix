# 统一管理顶层目录、具名目录与依赖这些目录的前台服务。
{
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.darwin-impermanence;
  inherit (lib) mkOption types;
  absolute = types.addCheck types.str (path:
    lib.hasPrefix "/" path
    && path != "/"
    && !(builtins.hasContext path)
    && builtins.all (part: !(builtins.elem part ["" "." ".."])) (builtins.tail (lib.splitString "/" path)));
  account = types.strMatching "[a-zA-Z_][a-zA-Z0-9_.-]*";
  label = types.strMatching "[a-zA-Z0-9_-]+";
  optional = type:
    mkOption {
      type = types.nullOr type;
      default = null;
    };
  rootOptions = {
    backend = mkOption {
      type = types.enum ["apfs-swap" "apfs-image" "tmpfs"];
      default = "apfs-swap";
      description = "APFS 同卷交换、独立稀疏镜像或纯临时内存卷。";
    };
    user = optional account;
    root = optional absolute;
    stateDirectory = optional absolute;
    # 应用只使用该目录下的 live，重启后必须重新发布才能访问工作树。
    publishAt = optional absolute;
    sizeMiB = optional (types.ints.between 1 1048576);
    # 仅接受已由管理员准备的账号路径，模块不迁移或替换现有主目录。
    homeAlias = lib.mkEnableOption "通过受保护的 /Users/<用户名> 链接发布实验账号的主目录";
    allowHome = lib.mkEnableOption "允许登记自己的主目录或其子目录";
    snapshots.enable = lib.mkEnableOption "要求先创建且核验 Time Machine 本地快照";
    policyFile = optional absolute;
    directories = mkOption {
      type = types.listOf types.str;
      default = [];
    };
    files = mkOption {
      type = types.listOf types.str;
      default = [];
    };
  };
  # 外部清单只传路径字符串，不在求值阶段展开用户数据。
  policy = r:
    if r.policyFile != null
    then r.policyFile
    else pkgs.writeText "darwin-impermanence.json" (builtins.toJSON {inherit (r) directories files;});
  engine = pkgs.writeShellScriptBin "darwin-impermanence" ''
    export PATH=${lib.makeBinPath ([pkgs.nix] ++ lib.optional needsGate tmpfs)}:/usr/bin:/bin:/usr/sbin:/sbin
    ${lib.optionalString (hasPolicy cfg) "export DI_POLICY=${lib.escapeShellArg (toString (policy cfg))}"}
    exec ${pkgs.python3}/bin/python3 -EsB ${./src}/main.py "$@"
  '';
  tmpfs = import ./native {inherit pkgs;};
  inline = r: r.directories != [] || r.files != [];
  hasPolicy = r: inline r || r.policyFile != null;
  isTmp = r: r.backend == "tmpfs";
  isImage = r: r.backend == "apfs-image";
  onBoot = cfg.mode == "onBoot";
  hasDefaultRoot =
    hasPolicy cfg
    || cfg.root != null
    || cfg.user != null
    || cfg.backend != "apfs-swap"
    || cfg.publishAt != null
    || cfg.stateDirectory != null
    || cfg.homeAlias
    || cfg.allowHome
    || cfg.snapshots.enable
    || cfg.sizeMiB != null;
  # 镜像与各代恢复文件放在 root 管理的内部目录，应用只使用原路径。
  roots = lib.mapAttrs (name: r:
    if isImage r
    then
      r
      // {
        stateDirectory =
          if r.stateDirectory == null
          then "/opt/darwin-impermanence-${name}"
          else r.stateDirectory;
        sizeMiB =
          if r.sizeMiB == null
          then 65536
          else r.sizeMiB;
      }
    else r) (cfg.roots // lib.optionalAttrs hasDefaultRoot {default = cfg;});
  values = builtins.attrValues roots;
  published = lib.filterAttrs (_: r: r.publishAt != null) roots;
  needsGate = published != {};
  valid = r:
    (
      if isImage r
      then
        (inline r != (r.policyFile != null))
        && !r.snapshots.enable
        && !r.homeAlias
        && r.publishAt == null
        && r.sizeMiB >= 128
        && lib.hasPrefix "/opt/" r.stateDirectory
        && (
          if onBoot
          then
            r.root
            != null
            && r.user != null
            && (lib.hasPrefix "/opt/" r.root || (r.allowHome && r.root == "/Users/${r.user}"))
            && (r.policyFile == null || lib.all (p: !(lib.hasPrefix "${lib.toLower p}/" "${lib.toLower r.policyFile}/")) [r.root r.stateDirectory])
          else !r.allowHome
        )
      else if isTmp r
      then
        onBoot
        && !hasPolicy r
        && r.stateDirectory == null
        && r.publishAt == null
        && !r.allowHome
        && !r.snapshots.enable
        && r.sizeMiB != null
        && r.root != null
        && lib.hasPrefix "/opt/" r.root
      else
        (inline r != (r.policyFile != null))
        && r.sizeMiB == null
        && (r.publishAt
          == null
          || (onBoot
            && lib.hasPrefix "/opt/" r.publishAt
            && !(lib.hasInfix "/." r.publishAt)))
        && (
          if onBoot
          then r.stateDirectory != null
          else !r.allowHome && !r.snapshots.enable
        )
    )
    && (!onBoot || (r.user != null && r.user != "root" && r.root != null))
    # 主目录入口关闭时，交换引擎仍须可读取工作树、恢复区和清单。
    && (!r.homeAlias
      || (
        onBoot
        && !isTmp r
        && r.allowHome
        && r.publishAt != null
        && lib.hasPrefix "/Users/Shared/" r.root
        && lib.hasPrefix "/Users/Shared/" r.stateDirectory
        && (r.policyFile
          == null
          || lib.all (p:
            !(lib.hasPrefix "${lib.toLower p}/" "${lib.toLower r.policyFile}/"))
          [r.root r.stateDirectory r.publishAt "/Users/${r.user}"])
      ));
  # 不允许将某个恢复区或挂载点置于另一个受管范围中。
  paths = builtins.filter (x: x != null) (lib.concatMap (r: [r.root r.stateDirectory r.publishAt]) values);
  disjoint = lib.all (p:
    builtins.length (builtins.filter
      (q: lib.hasPrefix "${lib.toLower p}/" "${lib.toLower q}/")
      paths)
    == 1)
  paths;
  serviceOK = s:
    s.user
    != "root"
    && s.requires != []
    && s.programArguments != []
    && lib.hasPrefix "/" (builtins.head s.programArguments)
    && lib.length (lib.unique s.requires) == lib.length s.requires
    && lib.all (n: roots ? ${n} && roots.${n}.user == s.user) s.requires;
  usable =
    values
    != []
    && !(cfg.roots ? default)
    && lib.all (n: label.check n) (builtins.attrNames (roots // cfg.services))
    && lib.all valid values
    # 每个账号只能绑定一个主目录入口。
    && (let
      users = map (r: r.user) (builtins.filter (r: r.homeAlias) values);
    in
      lib.length users == lib.length (lib.unique users))
    && disjoint
    && (onBoot || cfg.services == {})
    && lib.all serviceOK (builtins.attrValues cfg.services);
  # 镜像由管理员管理挂载，策略求值和卷内清理降权到目标用户。
  args = r: action:
    if isTmp r
    then ["${tmpfs}/bin/di-tmpfs" action r.root r.user (toString r.sizeMiB)]
    else
      [
        "${engine}/bin/darwin-impermanence"
        action
        "--backend"
        r.backend
        "--root"
        r.root
        "--state"
        r.stateDirectory
        "--policy"
        (toString (policy r))
      ]
      ++ lib.optionals (isImage r) ["--user" r.user "--size-mib" (toString r.sizeMiB)]
      ++ lib.optionals (r.publishAt != null) ["--publish-at" r.publishAt]
      ++ lib.optional r.allowHome "--allow-home"
      ++ lib.optional r.homeAlias "--home-alias"
      ++ lib.optional r.snapshots.enable "--snapshot"
      ++ lib.optional (action == "boot") "--confirm";
  # 特权任务只准备空的易失入口，策略求值和发布仍由普通用户完成。
  gateArgs = r: action: ["${tmpfs}/bin/di-tmpfs" action r.publishAt r.user "1"];
  gateJob = name: r:
    lib.nameValuePair "darwin-impermanence-gate-${name}" {
      command = lib.escapeShellArgs (gateArgs r "gate");
      serviceConfig = {
        UserName = "root";
        RunAtLoad = true;
        KeepAlive = false;
      };
    };
  # launchd 不保证各任务启动顺序。入口未就绪时不运行重置，也不降级到磁盘路径。
  bootCommand = name: r: let
    command = lib.escapeShellArgs (args r (
      if isTmp r
      then "mount"
      else "boot"
    ));
  in
    if r.publishAt == null
    then command
    else
      pkgs.writeShellScript "di-publish-${name}" ''
        deadline=$((SECONDS + 120))
        until ${lib.escapeShellArgs (gateArgs r "gate-ready")} >/dev/null 2>&1; do
          if (( SECONDS >= deadline )); then
            echo 'darwin-impermanence 等待发布入口超时' >&2
            exit 75
          fi
          /bin/sleep 1
        done
        exec ${command}
      '';
  rootJob = name: r:
    lib.nameValuePair
    (
      if name == "default"
      then "darwin-impermanence"
      else "darwin-impermanence-root-${name}"
    ) {
      command = toString (bootCommand name r);
      serviceConfig = {
        UserName =
          if isTmp r || isImage r
          then "root"
          else r.user;
        RunAtLoad = true;
        KeepAlive = false;
      };
    };
  # 生成各目录的管理入口，避免手动拼接登记和启动时的清单参数。
  management = name: r:
    pkgs.writeShellScriptBin "di-${name}" ''
      action="''${1:-}"
      shift || exit 2
      case "$action" in
        status|audit|dry-run|diff)
          exec ${engine}/bin/darwin-impermanence "$action" --backend ${r.backend} --root ${lib.escapeShellArg r.root} --policy ${lib.escapeShellArg (toString (policy r))} "$@" ;;
        *)
          exec ${engine}/bin/darwin-impermanence "$action" ${lib.escapeShellArgs (lib.drop 2 (args r "ready"))} "$@" ;;
      esac
    '';
  # 所有依赖均就绪后才执行服务。目录锁随前台进程继承，拒绝在运行期间交换。
  serviceJob = name: s: let
    deps = map (n: roots.${n}) s.requires;
    checks = lib.concatMapStringsSep " && " (r: lib.escapeShellArgs (args r "ready")) deps;
    guarded =
      lib.foldr (r: rest: args r "guard" ++ ["--"] ++ rest) s.programArguments
      (builtins.filter (r: !(isTmp r)) deps);
    start = pkgs.writeShellScript "di-start-${name}" ''
      deadline=$((SECONDS + ${toString s.timeoutSeconds}))
      until { ${checks}; } >/dev/null 2>&1; do
        if (( SECONDS >= deadline )); then
          echo 'darwin-impermanence 等待目录就绪超时' >&2
          exit 75
        fi
        /bin/sleep 1
      done
      exec ${lib.escapeShellArgs guarded}
    '';
  in
    lib.nameValuePair "darwin-impermanence-service-${name}" {
      command = toString start;
      serviceConfig = {
        UserName = s.user;
        RunAtLoad = true;
        KeepAlive = false;
      };
    };
in {
  options.programs.darwin-impermanence =
    rootOptions
    // {
      enable = lib.mkEnableOption "声明式目录预览及重置";
      mode = mkOption {
        type = types.enum ["preview" "onBoot"];
        default = "preview";
      };
      roots = mkOption {
        type = types.attrsOf (types.submodule {options = rootOptions;});
        default = {};
        description = "具名目录。default 保留给顶层目录配置。";
      };
      services = mkOption {
        type = types.attrsOf (types.submodule {
          options = {
            user = mkOption {type = account;};
            requires = mkOption {type = types.listOf label;};
            programArguments = mkOption {type = types.listOf types.str;};
            timeoutSeconds = mkOption {
              type = types.ints.between 1 3600;
              default = 120;
            };
          };
        });
        default = {};
        description = "等待受管目录就绪后才启动的同用户前台服务。";
      };
    };
  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = usable;
        message = "请检查后端、用户、规则、目录重叠和服务依赖。tmpfs 和 publishAt 仅支持 /opt 下的独立专用入口。homeAlias 需要 allowHome、publishAt 和 /Users/Shared 下的独立目录。";
      }
    ];
    environment.systemPackages =
      [engine]
      ++ lib.optionals (onBoot && usable) (
        lib.optional (needsGate || lib.any isTmp values) tmpfs
        ++ lib.mapAttrsToList management (lib.filterAttrs (_: r: !(isTmp r)) roots)
      );
    launchd.daemons = lib.mkIf (onBoot && usable) (
      lib.mapAttrs' rootJob roots // lib.mapAttrs' gateJob published // lib.mapAttrs' serviceJob cfg.services
    );
  };
}
