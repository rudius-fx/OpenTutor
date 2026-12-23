# Local SQLite upgrades

> 本 fork 在上游说明之后追加了「前进路径与拒降级」一节（中文），其余为上游原文。

With `APP_AUTO_CREATE_TABLES=true`, startup checks the existing local schema and
upgrades it before seeding data or starting background workers. New databases
and upgraded databases record a local revision in `opentutor_schema_version`.
`alembic upgrade head` uses the same SQLite upgrade path; PostgreSQL still uses
the existing Alembic revisions.

The first local revision repairs missing model tables and supported columns,
query indexes, and the current foreign-key deletion rules. Existing source data,
custom indexes and triggers are retained. Scalar model defaults backfill missing
columns; nullable columns and server defaults retain their normal semantics.

Before changing a populated file database, the upgrader creates a consistent
SQLite backup, including WAL contents, in `backups/` beside the database. The
backup filename includes the database name, target revision and timestamp. The
file is created with owner-only permissions on POSIX systems; Windows uses the
directory's inherited access controls. Backups are never automatically deleted.
In-memory databases do not create backup files.

The upgrade holds a database write lock and applies schema changes in one
transaction. If copying rows or checking foreign keys fails, all schema/data
changes roll back, and foreign-key enforcement is restored. Repeating startup
on a successfully upgraded database does not rebuild tables or create another
backup.

An upgrade stops rather than guessing if it encounters a newer local revision,
custom columns/constraints on a table that requires rebuilding, required fields
without a safe backfill, or orphaned references. The original database is kept;
the error identifies the unsupported case. Resolve that case with a targeted
migration before retrying. This is forward-only migration, not an automatic
downgrade facility.
The SQLite CLI accepts `alembic upgrade head`; other online Alembic operations
are rejected without modifying the database. Use `/api/health` for local schema
status.

Health checks inspect actual schema requirements and the local revision. An
unprepared database reports `migration_required=true` even if it is reachable.
When automatic table creation is disabled, run `alembic upgrade head` explicitly
before starting the application.

For recovery, stop all processes using the database before restoring a verified
backup with SQLite's restore tooling. Keep the original database and its WAL
files together until recovery has been verified. Backups can contain private
course data and should stay outside public repositories.

---

## 前进路径与拒降级（本 fork 新增，2026-12-11）

上游只说「遇到更新的 revision 就停」。本 fork 把它改成**显式的版本历史**：每次发版都可能重建表，
若只认最新 revision，一次回滚就再也起不来。

`apps/api/services/sqlite_migrations.py`：

```python
REVISION_HISTORY = ("sqlite_20261029_01",)   # 认得的历史版本，仍然可以往前升
REVISION = "sqlite_20261211_01"              # 本构建写进库里的版本
KNOWN_REVISIONS = (*REVISION_HISTORY, REVISION)
```

| 库里 `opentutor_schema_version` 记录的值 | 行为 |
|---|---|
| 无记录（新库 / 未标记） | 正常升级，完成后写入 `REVISION` |
| 在 `KNOWN_REVISIONS` 里 | **继续前进** —— 这就是"前进路径"的意义 |
| 不在 `KNOWN_REVISIONS` 里 | **拒绝启动**：`Unsupported SQLite schema revision {rev}; refusing a downgrade (this build knows …)` |

**只拒"未知"、不拒"更旧"**：未知版本可能是**更新构建**写的 schema，静默"升级"它等于降级并可能毁数据；
而认得出来的旧版本只是落后，往后推是安全的。

**重建表的触发条件与雷区**

当目标表缺列、且该列 `NOT NULL` 又没有 `server_default` 时才走 `_rebuild`。有数据时会直接抛：

```
Cannot backfill required column {table}.{column}; original data retained
```

→ 加必填列的顺序**只能是**「先可空 → 回填写满 → 再加约束」。顺序反了，进程起不来。
（`content.py` 的 `identity_key` / `content_sha` / `retired_at` 就是按这个规则先加成可空的。）

**升级前的备份**：`_backup()` 在重建任何表之前把库文件（含 WAL）复制到同目录 `backups/`，
文件名带目标 revision + 时间戳 + 8 位随机后缀，POSIX 上 0600，**从不自动删除**。
入口是 `upgrade_sqlite(engine)`，在 `services/app_lifecycle.py` 启动时调用，返回备份路径并记日志。

**健康检查**：`/api/health` 的 `migration_required` / `migration_current_revisions` / `migration_expected_revisions`。
线上 2026-12-11 实测 `migration_current_revisions=["sqlite_20261029_01"]` —— 这条正是「线上还没吃到新迁移」的判据，
部署那一节（`docs/ops/DEPLOY.md` §0.1）用的就是它。

### 关键版本台账（2026-12-22 更新）

| Revision | 对应版本 | 核心变更与幂等回填 |
|---|---|---|
| `sqlite_20261222_01` | `v0.42.0` | 多用户三角色、`courses.visibility`、`user_flashcard_srs`、`problem_srs.review_suspended` |
| `sqlite_20261222_02` | `v0.43.0` | 个人加密 BYOK（`user_ai_credentials`）、`users.allow_shared_ai`、`usage_events.credential_source` |
| `sqlite_20261222_03` | `v0.44.0` | 独立题目集底座（`problem_sets`、`problem_set_sections`、`course_problem_sets`、`course_problem_bindings`、`user_problem_set_preferences`）；放开 `practice_problems`/`problem_srs`/`wrong_answers`/`quiz_rounds` 的 `course_id` 可空与 `ON DELETE SET NULL`，新增 `problem_set_id`（按「先可空 → 回填写满 → 下版加 NOT NULL」铁律）、修复 `quiz_rounds` NULL 部分唯一索引；`_backfill_v0440_problem_sets()` 无损回填存量课程题库与作者试卷（显式不回填课程级 `quiz_rounds.problem_set_id`） |
| `sqlite_20261222_04` | `v0.45.0` | 公共课程彻底退役（`_retire_public_courses_v0450()` 严格排在 `_backfill_v0440_problem_sets()` 之后）：将存量所有非 `private` 课程收敛为 `visibility='private'` 并清理 `metadata.guest_accessible`；保留存量未归档默认题集的可见性与精选状态绝不覆写；若默认题集已被软归档则安全替换为新 `private` 默认题集 |
| `sqlite_20261222_05` | `v0.47.0` | 新增独立表 `user_paper_preferences`（`user_id`, `target_type ['section'\|'course_paper']`, `target_id`, `shield_override ['lock'\|'unlock']`）支撑 R5 全链路单套卷模考保护个人覆盖；纯 `CreateTable`，零旧表重建 |
