#!/bin/sh
# Run from a private, fresh fixture directory. Never mount a volume or load a daemon.
set -eu
case "$PWD" in /Users/Shared/di-*) ;; *) exit 2 ;; esac
test ! -e live && test ! -e vault && test ! -e started || exit 2
umask 077
mkdir -p live/keep
echo keep > live/keep/file
echo old > live/extra
./bundle/work enroll --confirm
./bundle/boot
test -e live/extra
./bundle/writer &
pid=$!
sleep 1
test ! -e started
./bundle/work reset --confirm
test ! -e live/extra
for i in 1 2 3 4 5; do
  test ! -e started || break
  sleep 1
done
test "$(cat started)" = started
if ./bundle/work reset --confirm 2>blocked; then echo 'reset while service active' >&2; exit 1; fi
grep -E 'temporarily unavailable|would block' blocked
wait "$pid"
./bundle/work ready
./bundle/both && exit 1 || test "$?" = 75
./bundle/work rollback --confirm
test "$(cat live/extra)" = old
echo 'PASS: delayed service, lock while running, absent tmpfs blocks startup, rollback'
