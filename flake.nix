{
  # 模块复用调用方的 nixpkgs，无需为预览与恢复额外引入一套依赖。
  description = "darwin-impermanence · 声明式主目录持久化";
  outputs = {self}: {
    darwinModules.default = import ./module.nix;
    darwinModules.darwin-impermanence = self.darwinModules.default;
  };
}
