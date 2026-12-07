#!/usr/bin/env bash
# Restart hook for release.sh.
#
# This is the ONLY environment-specific piece of the release flow. It does not
# care how the two processes are supervised — it reads commands from
# deploy/selfhost/services.env and runs them as the current user.
#
# Usage:
#   restart.sh check     # verify every configured command exists/runs
#   restart.sh restart   # restart both services (or wait for a manual click)
#   restart.sh status    # run the optional status commands
#
# If a command is not configured, `restart` asks the operator to restart the
# projects from the control panel and waits for confirmation. That keeps the
# release one command long even when the panel owns the processes.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "${HERE}/../.." && pwd)"
CONF="${HERE}/services.env"

API_RESTART=""
WEB_RESTART=""
API_STATUS=""
WEB_STATUS=""

if [[ -f "${CONF}" ]]; then
  # shellcheck disable=SC1090
  . "${CONF}"
else
  echo "warn: ${CONF} 不存在，将走「手动重启」模式。" >&2
  echo "      cp ${HERE}/services.env.example ${CONF}  然后按需填写。" >&2
fi

run_cmd() {
  local label="$1" cmd="$2"
  [[ -z "${cmd}" ]] && return 0
  echo "  -> ${label}: ${cmd}"
  if ! bash -lc "${cmd}"; then
    echo "  !! ${label} 执行失败" >&2
    return 1
  fi
}

check_one() {
  local label="$1" cmd="$2"
  if [[ -z "${cmd}" ]]; then
    echo "  [skip] ${label} 未配置"
    return 0
  fi
  echo "  [test] ${label}: ${cmd}"
  if bash -lc "${cmd}" >/dev/null 2>&1; then
    echo "         ok"
  else
    echo "         FAILED (rc=$?)"
    return 1
  fi
}

case "${1:-}" in
  check)
    echo "configured commands:"
    rc=0
    check_one "API_STATUS" "${API_STATUS}" || rc=1
    check_one "WEB_STATUS" "${WEB_STATUS}" || rc=1
    if [[ -z "${API_RESTART}" && -z "${WEB_RESTART}" ]]; then
      echo
      echo "两个 RESTART 都是空的 —— 会走手动重启模式（发版时需在面板点两下）。"
      echo "如果想让发版全自动，把能重启项目的命令填进 ${CONF}。"
    fi
    exit "${rc}"
    ;;

  status)
    run_cmd "API_STATUS" "${API_STATUS}" || true
    run_cmd "WEB_STATUS" "${WEB_STATUS}" || true
    ;;

  restart)
    echo "restarting services..."
    failed=0
    run_cmd "API_RESTART" "${API_RESTART}" || failed=1
    run_cmd "WEB_RESTART" "${WEB_RESTART}" || failed=1

    if [[ -z "${API_RESTART}" && -z "${WEB_RESTART}" ]]; then
      cat <<'EOF'

  ── 需要手动重启 ────────────────────────────────────────────────
  宝塔面板 → 网站 → Python项目 / Node项目 → 分别点「重启」
  （两个项目：后端 uvicorn :8000、前端 next start :3001）

  完成后回到这里按回车，脚本会继续做健康检查。
  ────────────────────────────────────────────────────────────────
EOF
      if [[ ! -t 0 ]]; then
        echo "非交互环境且未配置重启命令，无法继续。" >&2
        exit 2
      fi
      read -r _
    fi

    if [[ "${failed}" -ne 0 ]]; then
      exit 1
    fi
    ;;

  *)
    echo "Usage: $0 {check|restart|status}" >&2
    exit 64
    ;;
esac
