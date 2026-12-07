# 挂载程序不读取用户策略，不设置 setuid，只有启动任务以管理员身份挂载。
{pkgs}:
pkgs.stdenv.mkDerivation {
  pname = "darwin-impermanence-tmpfs";
  version = "1";
  src = ./tmpfs.c;
  dontUnpack = true;
  buildPhase = ''
    $CC -x c -Wall -Wextra -Werror -O2 "$src" -o di-tmpfs
  '';
  installPhase = ''
    install -Dm755 di-tmpfs "$out/bin/di-tmpfs"
  '';
}
