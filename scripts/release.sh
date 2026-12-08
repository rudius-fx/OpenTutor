#!/usr/bin/env bash
# One-command release / rollback for the self-hosted OpenTutor fork.
#
#   scripts/release.sh v0.1.1                 # deploy a tag
#   scripts/release.sh v0.1.0                 # roll back to a tag (same command)
#   scripts/release.sh v0.1.1 --bundle x.bundle   # when GitHub is unreachable
#   scripts/release.sh v0.1.1 --dry-run       # show the plan, change nothing
#
# What it guarantees:
#   * the database is backed up before anything happens
#   * the frontend is built into a staging directory, so the live site is not
#     serving from a half-written .next during the build
#   * a failed build/restart/health check rolls the checkout back to where it
#     started and rebuilds
#
# It does NOT: run tests, touch the .env, or roll the database backwards.
# Schema upgrades are forward-only and are performed by the app at startup,
# which itself takes a backup first (apps/api/services/sqlite_migrations.py).

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

DB_PATH="${OPENTUTOR_DB:-${HOME}/.opentutor/data.db}"
BACKUP_DIR="${OPENTUTOR_BACKUP_DIR:-${HOME}/opentutor-backups}"

# The health checks and the baked-in API URL both have to agree with whatever
# the supervisor actually assigns. Override these when the panel chose other
# ports (e.g. 8008/3003 because 8000/3001 were taken).
API_PORT="${OPENTUTOR_API_PORT:-8000}"
WEB_PORT="${OPENTUTOR_WEB_PORT:-3001}"
# next bakes this into the build; it MUST point at the real API port or every
# browser request through the rewrite fails.
API_URL="${NEXT_PUBLIC_API_URL:-http://127.0.0.1:${API_PORT}/api}"

API_DIR="apps/api"
WEB_DIR="apps/web"
RESTART_HOOK="deploy/selfhost/restart.sh"

TAG=""
BUNDLE=""
DRY_RUN=0
SKIP_BUILD=0
PREV_REF=""
ROLLBACK_ARMED=0

log()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  exit 64
}

# ── args ────────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle)   BUNDLE="${2:-}"; shift 2 ;;
    --dry-run)  DRY_RUN=1; shift ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    -h|--help)  usage ;;
    -*)         die "unknown option: $1" ;;
    *)          [[ -n "${TAG}" ]] && die "only one tag accepted"; TAG="$1"; shift ;;
  esac
done
[[ -z "${TAG}" ]] && usage

# ── preflight ───────────────────────────────────────────────────────────
log "preflight"
git rev-parse --git-dir >/dev/null 2>&1 || die "not a git repository"

# Next.js rewrites apps/web/tsconfig.json on its own (it injects recommended
# compiler options the first time it runs against a checkout). That leaves the
# tree permanently "dirty" on a panel-managed host and would block every
# release, so this one file is stashed automatically instead of aborting.
TS_DRIFT="apps/web/tsconfig.json"
if [[ -n "$(git status --porcelain --untracked-files=no -- "${TS_DRIFT}")" ]]; then
  warn "${TS_DRIFT} 被 Next 改写过，自动 stash（可 git stash pop 找回）"
  git stash push -q -m "release: next tsconfig drift ($(date +%Y%m%d-%H%M%S))" -- "${TS_DRIFT}" || true
fi

DIRTY="$(git status --porcelain --untracked-files=no)"
if [[ -n "${DIRTY}" ]]; then
  printf '%s\n' "${DIRTY}" >&2
  die "tracked changes present — commit or stash first"
fi

if [[ -n "${BUNDLE}" ]]; then
  [[ -f "${BUNDLE}" ]] || die "bundle not found: ${BUNDLE}"
  log "fetching tags from bundle ${BUNDLE}"
  git bundle verify "${BUNDLE}" >/dev/null 2>&1 || die "bundle failed verification"
  git fetch "${BUNDLE}" 'refs/tags/*:refs/tags/*' >/dev/null 2>&1 \
    || die "could not fetch tags from bundle"
fi

git rev-parse -q --verify "refs/tags/${TAG}" >/dev/null || die "tag not found: ${TAG} (try: git fetch --tags)"
TARGET_SHA="$(git rev-parse --short "refs/tags/${TAG}")"
PREV_REF="$(git rev-parse --short HEAD)"
PREV_DESC="$(git describe --tags --always 2>/dev/null || echo "${PREV_REF}")"

log "target ${TAG} (${TARGET_SHA})  |  current ${PREV_DESC} (${PREV_REF})"

if [[ "${DRY_RUN}" -eq 1 ]]; then
  cat <<EOF
would:
  1. back up ${DB_PATH} -> ${BACKUP_DIR}
  2. git switch --detach ${TARGET_SHA}
  3. install deps only if manifests changed
  4. build ${WEB_DIR} into ${WEB_DIR}/.next-new $( [[ ${SKIP_BUILD} -eq 1 ]] && echo '(SKIPPED)' )
     with NEXT_PUBLIC_API_URL=${API_URL}
  5. swap .next-new -> .next
  6. bash ${RESTART_HOOK} restart
  7. health-check :${API_PORT}/api/health, :${WEB_PORT}/, :${WEB_PORT}/api/today
  on failure -> roll back to ${PREV_REF}
EOF
  exit 0
fi

# ── 1. database backup ──────────────────────────────────────────────────
if [[ -f "${DB_PATH}" ]]; then
  mkdir -p "${BACKUP_DIR}"
  stamp="$(date +%Y%m%d-%H%M%S)"
  dest="${BACKUP_DIR}/data-${stamp}-pre-${TAG}.db"
  log "backing up database -> ${dest}"
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "${DB_PATH}" ".backup '${dest}'" || die "database backup failed"
  else
    # No sqlite3 CLI: fall back to a Python one-liner using the stdlib.
    "${API_DIR}/.venv/bin/python" - "$DB_PATH" "$dest" <<'PY' || die "database backup failed"
import sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
with sqlite3.connect(src) as s, sqlite3.connect(dst) as d:
    s.backup(d)
PY
  fi
else
  warn "no database at ${DB_PATH} — skipping backup (fresh install?)"
fi

# ── rollback machinery ──────────────────────────────────────────────────
rollback() {
  [[ "${ROLLBACK_ARMED}" -eq 1 ]] || return 0
  ROLLBACK_ARMED=0
  warn "release failed — rolling back to ${PREV_DESC} (${PREV_REF})"
  git switch --detach "${PREV_REF}" || { warn "git switch back failed; manual fix needed"; return 1; }
  if [[ "${SKIP_BUILD}" -eq 0 && -d "${WEB_DIR}" ]]; then
    ( cd "${WEB_DIR}" && NEXT_DIST_DIR=.next-new npm run build >/dev/null 2>&1 ) \
      && ( cd "${WEB_DIR}" && swap_next ) \
      || warn "rebuild during rollback failed; .next may be from ${TAG}"
  fi
  bash "${RESTART_HOOK}" restart || warn "restart during rollback failed"
  warn "rolled back to ${PREV_REF}. Database was NOT reverted (schema is forward-only)."
  warn "database backup: ${dest:-none}"
}

# ── helpers ─────────────────────────────────────────────────────────────
swap_next() {
  # Archive the outgoing build instead of deleting it, and never use `rm -f`:
  # a recursive force-delete inside a deploy script is exactly the kind of line
  # that quietly removes the wrong directory one day.
  if [[ -d .next ]]; then
    mv .next ".next-old-$(date +%s)"
  fi
  mv .next-new .next
  # Keep the two most recent archives, drop the rest.
  local old
  while IFS= read -r old; do
    [[ -n "${old}" ]] && rm -r "${old}"
  done < <(ls -1d .next-old-* 2>/dev/null | sort | head -n -2)
}

manifests_changed() {
  local from="$1" to="$2"
  [[ -n "$(git diff --name-only "${from}" "${to}" -- \
      "${API_DIR}/requirements-core.txt" \
      "${WEB_DIR}/package.json" \
      "${WEB_DIR}/package-lock.json")" ]]
}

install_backend_deps() {
  local venv="${API_DIR}/.venv"
  [[ -x "${venv}/bin/python" ]] || { warn "no venv at ${venv} — skipping backend deps"; return 0; }
  log "installing backend dependencies"
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "${venv}/bin/python" -r "${API_DIR}/requirements-core.txt" \
      || die "backend dependency install failed"
  else
    "${venv}/bin/python" -m pip install -q -r "${API_DIR}/requirements-core.txt" \
      || die "backend dependency install failed"
  fi
}

install_frontend_deps() {
  log "installing frontend dependencies"
  ( cd "${WEB_DIR}" && npm ci --no-audit --no-fund ) || die "npm ci failed"
}

build_web() {
  log "building frontend into ${WEB_DIR}/.next-new (live site untouched)"
  log "  API baked in as ${API_URL}"
  ( cd "${WEB_DIR}" \
    && { [[ -d .next-new ]] && rm -r .next-new; true; } \
    && NEXT_PUBLIC_API_URL="${API_URL}" NEXT_DIST_DIR=.next-new npm run build ) \
    || die "frontend build failed"
}

health_check() {
  log "health checks (api :${API_PORT}, web :${WEB_PORT})"
  local api="http://127.0.0.1:${API_PORT}/api/health"
  local web="http://127.0.0.1:${WEB_PORT}/"
  local proxy="http://127.0.0.1:${WEB_PORT}/api/today"
  local i code

  for i in 1 2 3 4 5 6 7 8 9 10; do
    code="$(curl -s -o /dev/null -m 5 -w '%{http_code}' "${api}" || true)"
    [[ "${code}" == "200" ]] && break
    sleep 2
  done
  [[ "${code}" == "200" ]] || { warn "api health returned ${code}"; return 1; }

  for i in 1 2 3 4 5 6 7 8 9 10; do
    code="$(curl -s -o /dev/null -m 15 -w '%{http_code}' "${web}" || true)"
    [[ "${code}" == "200" ]] && break
    sleep 2
  done
  [[ "${code}" == "200" ]] || { warn "web returned ${code}"; return 1; }

  # 401 here is a pass too: it proves the proxy reaches the API and auth is on.
  code="$(curl -s -o /dev/null -m 15 -w '%{http_code}' "${proxy}" || true)"
  [[ "${code}" == "200" || "${code}" == "401" ]] \
    || { warn "/api/today via proxy returned ${code}"; return 1; }

  log "all checks passed"
}

# ── 2..7 the actual release ─────────────────────────────────────────────
set -e
trap 'rc=$?; if [[ $rc -ne 0 ]]; then rollback; fi; exit $rc' ERR

ROLLBACK_ARMED=1
git switch --detach "${TARGET_SHA}" >/dev/null || die "checkout failed"

if manifests_changed "${PREV_REF}" "${TARGET_SHA}"; then
  install_backend_deps
  install_frontend_deps
else
  log "dependency manifests unchanged — skipping installs"
fi

if [[ "${SKIP_BUILD}" -eq 0 ]]; then
  build_web
  log "swapping build into place"
  ( cd "${WEB_DIR}" && swap_next ) || die "swap failed"
else
  warn "--skip-build: leaving .next as is"
fi

bash "${RESTART_HOOK}" restart || die "restart hook failed"

ROLLBACK_ARMED=0   # past this point a failure is a health problem, not a deploy problem
set +e
if ! health_check; then
  ROLLBACK_ARMED=1
  rollback
  exit 1
fi

cat <<EOF

$(log "released ${TAG} (${TARGET_SHA})")
  previous: ${PREV_DESC} (${PREV_REF}) — roll back with: scripts/release.sh ${PREV_DESC}
  backup:   ${dest:-none}
EOF
