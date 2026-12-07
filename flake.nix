{
  # 模块复用调用方的 nixpkgs，无需为只读审计额外引入一套依赖。
  description = "darwin-impermanence · 只读主目录预览";
  outputs = {self}: {
    darwinModules.default = import ./module.nix;
    darwinModules.darwin-impermanence = self.darwinModules.default;
  };
}
