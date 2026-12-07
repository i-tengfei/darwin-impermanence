# 在真实 nix-darwin 求值环境中同时构建两个后端。仅导出样例任务，不安装。
{
  darwin,
  nixpkgs,
  base,
  user,
}: let
  pkgs = import nixpkgs {};
  system = import (darwin + "/eval-config.nix") {
    inherit (pkgs) lib;
    modules = [
      ../module.nix
      {
        nixpkgs.hostPlatform = pkgs.stdenv.hostPlatform.system;
        nixpkgs.source = nixpkgs;
        system.stateVersion = 6;
        programs.darwin-impermanence = {
          enable = true;
          mode = "onBoot";
          roots.work = {
            inherit user;
            backend = "apfs-swap";
            root = base + "/live";
            stateDirectory = base + "/vault";
            directories = ["keep"];
          };
          roots.cache = {
            inherit user;
            backend = "tmpfs";
            root = "/opt/di-unmounted-example";
            sizeMiB = 16;
          };
          services.writer = {
            inherit user;
            requires = ["work"];
            programArguments = ["/bin/sh" "-c" ''printf 'started' > "$1"; /bin/sleep 2'' "writer" (base + "/started")];
            timeoutSeconds = 15;
          };
          services.both = {
            inherit user;
            requires = ["work" "cache"];
            programArguments = ["/usr/bin/false"];
            timeoutSeconds = 2;
          };
        };
      }
    ];
  };
  cfg = system.config;
  job = name: cfg.launchd.daemons."darwin-impermanence-${name}";
  package = name: builtins.head (builtins.filter (p: (p.name or "") == name || (p.pname or "") == name) cfg.environment.systemPackages);
in
  assert (job "root-cache").serviceConfig.UserName == "root";
  assert (job "root-work").serviceConfig.UserName == user;
  assert (job "service-writer").serviceConfig.UserName == user;
  assert pkgs.lib.hasPrefix "/Users/Shared/di-" base;
    pkgs.linkFarm "di-backend-test" [
      {
        name = "work";
        path = "${package "di-work"}/bin/di-work";
      }
      {
        name = "tmpfs";
        path = "${package "darwin-impermanence-tmpfs"}/bin/di-tmpfs";
      }
      {
        name = "writer";
        path = (job "service-writer").command;
      }
      {
        name = "both";
        path = (job "service-both").command;
      }
      {
        name = "boot";
        path = pkgs.writeShellScript "di-boot-test" (job "root-work").command;
      }
    ]
