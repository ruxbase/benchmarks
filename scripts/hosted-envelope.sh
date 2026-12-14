#!/usr/bin/env bash
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${BENCH_SHARED_ENVELOPE:-}" = true
marker="$RUNNER_TEMP/rbbench-envelope-owned"
unit=/run/systemd/system/rbbenchbudget.slice
case "${1:-}" in
  setup)
    test -z "$(docker ps -aq)"
    test "$(docker info --format '{{.CgroupDriver}}')" = systemd
    test ! -e "$unit"
    test ! -e /sys/fs/cgroup/rbbenchbudget.slice
    (set -o noclobber; : > "$marker")
    printf '[Unit]\nDescription=Disposable full-stack benchmark\n[Slice]\nCPUAccounting=yes\nMemoryAccounting=yes\nCPUQuota=300%%\nMemoryMax=6442450944\nMemorySwapMax=0\n' | sudo tee "$unit" >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl start rbbenchbudget.slice
    ;;
  cleanup)
    if test -f "$marker"; then
      test -z "$(docker ps -aq)"
      if test "$(systemctl show rbbenchbudget-trailbase.service -p LoadState --value)" != not-found; then
        sudo systemctl stop rbbenchbudget-trailbase.service
      fi
      sudo systemctl stop rbbenchbudget.slice
      sudo rm -f "$unit"
      sudo systemctl daemon-reload
      test ! -e /sys/fs/cgroup/rbbenchbudget.slice
      rm "$marker"
    fi
    ;;
  *) exit 2 ;;
esac
