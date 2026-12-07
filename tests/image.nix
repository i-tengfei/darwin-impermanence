# 仅构建一次性账号的隔离验收命令和启动项，不安装或激活。
{
  darwin,
  nixpkgs,
  user,
}: let
  pkgs = import nixpkgs {};
  inherit (pkgs) lib;
  root = "/Users/${user}";
  label = "org.nixos.di-image.${user}";
  # macOS 可能限制后台服务读取文稿。文稿由独立的交互式探针验证。
  writer = pkgs.writeShellScript "di-image-writer" ''
    set -eu
    cd ${root}
    test "$(cat .config/keep)" = config
    test ! -e old
    test ! -e .config/drop
    test ! -L link
    test ! -e early
    /usr/sbin/sysctl -n kern.bootsessionuuid > guarded.ok
  '';
  cfg =
    (import (darwin + "/eval-config.nix") {
      inherit lib;
      modules = [
        ../module.nix
        {
          nixpkgs.hostPlatform = pkgs.stdenv.hostPlatform.system;
          nixpkgs.source = nixpkgs;
          system.stateVersion = 6;
          programs.darwin-impermanence = {
            enable = true;
            mode = "onBoot";
            roots.home = {
              inherit user root;
              backend = "apfs-image";
              stateDirectory = "/opt/di-image-${user}";
              sizeMiB = 192;
              allowHome = true;
              directories = ["Documents"];
              files = [".config/keep"];
            };
            services.writer = {
              inherit user;
              requires = ["home"];
              programArguments = [(toString writer)];
              timeoutSeconds = 180;
            };
          };
        }
      ];
    }).config;
  job = name: cfg.launchd.daemons."darwin-impermanence-${name}";
  package = builtins.head (builtins.filter (p: (p.name or "") == "di-home") cfg.environment.systemPackages);
  plist = n: {
    name = "${n}.plist";
    path = pkgs.writeText "di-image-${n}.plist" (lib.generators.toPlist {escape = true;} ((job n).serviceConfig
      // {
        Label = "${label}.${n}";
      }
      // lib.optionalAttrs (n == "root-home") {
        StandardOutPath = "/opt/di-image-${user}/boot.log";
        StandardErrorPath = "/opt/di-image-${user}/boot.err";
      }));
  };
in
  assert builtins.match "di[a-z0-9]{8}" user != null;
  assert (job "root-home").serviceConfig.UserName == "root";
  assert (job "service-writer").serviceConfig.UserName == user;
    pkgs.linkFarm "di-image-accept" (map plist ["root-home" "service-writer"]
      ++ [
        {
          name = "work";
          path = "${package}/bin/di-home";
        }
        {
          name = "boot";
          path = pkgs.writeShellScript "di-image-boot" (job "root-home").command;
        }
      ])
