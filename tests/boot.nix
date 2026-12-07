# 使用真实 nix-darwin 模块生成隔离测试用启动项，构建此文件不会安装或启动服务。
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
          inherit user;
          root = base + "/home";
          stateDirectory = base + "/state";
          directories = ["Documents"];
          files = [".config/example/settings.json"];
        };
        # 与正常安装的任务使用不同名称，便于单独验收。
        launchd.daemons.darwin-impermanence.serviceConfig.Label = "org.nixos.darwin-impermanence.validation";
      }
    ];
  };
  cfg = system.config;
  service = cfg.launchd.daemons.darwin-impermanence.serviceConfig;
  package = builtins.head (builtins.filter (p: (p.name or "") == "darwin-impermanence") cfg.environment.systemPackages);
  plist = pkgs.writeText "validation.plist" (pkgs.lib.generators.toPlist {escape = true;} service);
in
  assert service.UserName == user && service.RunAtLoad && !service.KeepAlive;
  assert pkgs.lib.hasPrefix "/Users/Shared/di-validation." base;
    pkgs.linkFarm "darwin-impermanence-validation" [
      {
        name = "preview";
        path = "${package}/bin/darwin-impermanence";
      }
      {
        name = "job.plist";
        path = plist;
      }
    ]
