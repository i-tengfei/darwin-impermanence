# 只构建隔离验收命令，不安装账号、链接、挂载点或启动项。
{
  darwin,
  nixpkgs,
  base,
  user,
  gate,
}: let
  pkgs = import nixpkgs {};
  cfg =
    (import (darwin + "/eval-config.nix") {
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
            roots.home = {
              inherit user;
              root = base + "/data";
              stateDirectory = base + "/vault";
              publishAt = gate;
              allowHome = true;
              homeAlias = true;
              directories = ["Documents"];
              files = [".config/keep"];
            };
          };
        }
      ];
    }).config;
  package = name: builtins.head (builtins.filter (p: (p.name or "") == name || (p.pname or "") == name) cfg.environment.systemPackages);
  job = name: cfg.launchd.daemons."darwin-impermanence-${name}";
in
  assert (job "gate-home").serviceConfig.UserName == "root";
  assert (job "root-home").serviceConfig.UserName == user;
  assert pkgs.lib.hasPrefix "/Users/Shared/di-store." base;
  assert pkgs.lib.hasPrefix "/opt/di-home-" gate;
  assert pkgs.lib.hasPrefix "di" user;
    pkgs.linkFarm "di-home-validation" [
      {
        name = "work";
        path = "${package "di-home"}/bin/di-home";
      }
      {
        name = "tmpfs";
        path = "${package "darwin-impermanence-tmpfs"}/bin/di-tmpfs";
      }
      {
        name = "boot";
        path = (job "root-home").command;
      }
    ]
