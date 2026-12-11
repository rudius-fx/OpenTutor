# Release Closeout Runbook (Local Single-User Beta)

> ⚠️ **这不是这台机器的发版流程。** 本文件是**上游公测**的清单（打 tag → GitHub release → 归零 TODO），
> 本机发版看 [`docs/ops/DEPLOY.md`](DEPLOY.md) §3。两边的关系：

| 本文件里的步骤 | 本机怎么做 |
|---|---|
| Preflight（`AUTH_ENABLED=false`、`DEPLOYMENT_MODE=single_user`） | ⚠️ **不成立**：线上是 `production` + `AUTH_ENABLED=true`。核的是 `/api/health` 的 `auth_enabled` 与 `migration_required` |
| `.venv/bin/python -m pytest tests -q` | 用 `apps/api/.venv/Scripts/python.exe`，预期 `7 failed, 1509 passed`（见 HANDOFF §4.5） |
| `bash scripts/dev_local.sh verify-host --ci-parity` | 本机可用；但它是给 Linux/Docker 环境设计的 |
| Playwright E2E | 没在这台机器上跑过 |
| 手动冒烟（建课/上传/提问/答题/导出） | ✅ 照做 |
| 更新 `CHANGELOG.md` | ⚠️ `CHANGELOG.md` 停在上游 `0.1.1-alpha`，我们已经 `v0.9.3` —— 现在是**不维护**状态 |
| 打 annotated tag 并 push | ✅ 照做，规矩见 `DEPLOY.md` §6 |
| 回滚 | 本机不是 `rollback_to_tag.sh`，而是 `release.sh <旧tag>` + `bash /root/opentutor-restart.sh`（`DEPLOY.md` §4） |

---

Use this checklist before tagging a public beta release.

## 1. Preflight

- Sync latest `main`
- Ensure `.env` is in local single-user mode:
  - `AUTH_ENABLED=false`
  - `DEPLOYMENT_MODE=single_user`
- Ensure Python 3.11 and Node 20 are available

## 2. Automated Gates

Run from repository root:

```bash
.venv/bin/python -m pytest tests -q
cd apps/web && npm run lint && npx vitest run
```

Then run CI-parity host verification:

```bash
bash scripts/dev_local.sh verify-host --ci-parity
```

## 3. Browser Regression

Run Playwright E2E:

```bash
npx playwright test --project=chromium --ignore-snapshots
```

## 4. Smoke Flow (Manual)

- Create a course
- Upload one document
- Ask one grounded chat question
- Complete one quiz/flashcard interaction
- Open analytics/progress pages
- Export at least one artifact

## 5. Docs and Versioning

- ~~Update `CHANGELOG.md`~~ → **不要更新**：`CHANGELOG.md` 停在上游 `0.1.1-alpha`，本 fork 的版本历史 = `git tag` + `git log` + `docs/plans/HANDOFF-archive-2026-12.md`（见 `CHANGELOG.md` 顶部说明）
- Verify README feature and setup sections are current
- Ensure release notes reference existing docs only

## 6. Tag and Publish

- Create annotated tag（规矩见 `DEPLOY.md` §6）
- Push tag
- ~~Publish GitHub release notes from `CHANGELOG.md`~~ → release notes 直接取 `git log --oneline <上一个 tag>..<新 tag>`

## 7. Rollback Readiness

- Confirm previous stable tag exists
- Confirm rollback helper works:

```bash
bash scripts/rollback_to_tag.sh <stable-tag>
```
