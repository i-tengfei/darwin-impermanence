#!/bin/sh
# 在新建的隔离目录中测试，挂载与卸载由外部授权脚本处理。
set -eu
umask 077
case "$PWD" in /Users/Shared/di-gate.*) ;; *) exit 2 ;; esac
gate=/opt/di-gate-${PWD##*.}
export PATH="$PWD:$PATH"
di-tmpfs gate-ready "$gate" "$(id -un)" 1
test ! -e "$gate/live"
test -L "$gate/live"
if mkdir -p "$gate/live/early" 2>/dev/null; then exit 1; fi
mkdir data
echo keep > data/keep
echo old > data/old
echo '{"files":["keep"]}' > policy.json
di() {
  python3 -EsB src/main.py "$1" --root "$PWD/data" --policy "$PWD/policy.json" \
    --state "$PWD/state" --publish-at "$gate" --confirm
}
di enroll
di boot
test ! -e "$gate/live"
di reset
di ready
test "$(cat "$gate/live/keep")" = keep
test ! -e "$gate/live/old"
echo same-boot > "$gate/live/new"
di boot
test "$(cat "$gate/live/new")" = same-boot
di rollback
test ! -e "$gate/live"
test "$(cat data/old)" = old
echo 'PASS: blocked early access, publication, repeat boot, rollback and withdrawal'
