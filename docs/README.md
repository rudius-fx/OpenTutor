# docs 索引与台账

本文件是 `docs/` 的唯一入口：**目录怎么分、每份文档什么来头、还能不能用、该不该拆**。

- 判断依据取自 git 历史与代码，不取自文档自称：`upstream/main` 与本地分叉点完全重合（`27ddd7d`），此后为本 fork 独立演进（截至 `v0.43.0` 已持续独立演进）。所以 **"上游继承" = 该文件存在于 `upstream/main`；"本地创建" = 不在**。
- 逐文件核对过：上游文档里我们**只改过一份**（`ops/local-single-user.md`，+20/−1）。
- 目录名用 ASCII（`handoff/design/ops/...`）而不是中文，是为了在终端里能直接敲、也避免 Windows 下 `git status` 把中文路径显示成 `\344\272\244` 这种八进制转义。中文类别名见下表第一列。

## 1. 目录结构

| 目录 | 中文名 | 放什么 | 判断标准 |
|---|---|---|---|
| `handoff/` | 交接与现状 | 接手的人第一份要读的东西 | 回答"现在是什么样、下一步做什么" |
| `design/` | 模块设计 | 单个模块的长期设计 | 回答"这块为什么这么设计" |
| `decisions/` | 决策记录 | 不可重开的结论、ADR | 回答"这件事定过了吗" |
| `reference/` | 契约与事实表 | 被代码和其他文档引用的事实 | 回答"接口/状态的准确值是什么" |
| `ops/` | 运维与部署 | 部署、发版、排障、升级 | 回答"怎么让它跑起来/修好" |
| `policies/` | 规范与边界 | 适用于全部代码的约定 | 回答"代码要满足什么约束" |
| `plans/` | 计划与报告 | 一次性产出：计划、dry-run、验证报告 | 做完即止，不再维护 |
| `archive/` | 归档 | 停更、只作历史背景 | 明确不再更新 |
| `assets/` | 截图 | README 引用的 16 张图 | 不是文档 |

## 2. 全量台账

`时效性`：**现行** = 与当前代码/线上一致；**部分过期** = 主体可用但有关键段落已错；**过期** = 结论已不成立；**已完成** = 目标已达成、留存为档案；**不适用** = 描述的场景不是我们这套部署。

| 文件 | 来源 | 时效性 | 保留 | 拆分 | 说明（证据） |
|---|---|---|---|---|---|
| `handoff/HANDOFF.md` | 本地 | **现行** | 保留 | 已拆分 | 2026-12-22 同步至 `v0.43.0`（含个人加密 BYOK、单用户共享 AI 开关、`contextvars` 分人用量治理与 `sqlite_20261222_02`）。**以后新内容先往外拆，别让它再长回 800 行** |
| `handoff/HANDOFF-AGENT-PROMPT.md` (118 行) | 本地 | **现行** | 保留 | 否 | 2026-12-11 重写：只留「环境硬约束 / 不要重开的决策 / 操作手册 / 坑 / 协作约定」，状态与待办交还 HANDOFF。顺手修掉写错的 `jam01/OpenTutor`（实际 `zijinz456/OpenTutor`） |
| `design/INFORMATION-ARCHITECTURE.md` | 本地 12-17 | **现行** | 保留 | 否 | 三层信息架构与作用域规范（全局 / 课程 / 章节）、首页仅列课程汇总、去硬预算配置与 LOOM 合并转正 |
| `design/CONCEPT-SCHEDULING-DESIGN.md` (319 行) | 本地 12-11 | **现行** | 保留 | 暂不拆 | 概念调度 v2：§0 纠错、§1 四轨真相表、§3 分期 M1a–M1d、§8/§9 前置规格。装着"设计+实施计划+验收"三种东西，等 M1a 落地后再拆 |
| `design/CODE-PRACTICE-PLUGIN.md` (163 行) | 本地 12-08 | **已实现（v0.26.0）** | 保留 | 否 | 方案 D 题码协议、`execution_evidence` 并置判分、零依赖 CLI `tools/otp_cli/otp.py` 与 Web 粘贴结果回填已上线 |
| `design/rule-vs-llm-boundary.md` (38 行) | 本地 12-11 | **现行** | 保留 | 否 | 从 HANDOFF §12 抽出：哪些点走「规则快速路径 + LLM 语义层」、哪些必须永久保留确定性规则 |
| `decisions/DECISIONS-2026-12-22-PROBLEM-SETS.md` | 本地 12-22 | **现行** | 保留 | 否 | P1–P9：题目集工坊（ProblemSet Workshop）与课程解耦三期架构决策（`v0.44.0`–`v0.46.0`），含数据模型蓝图与存量迁移策略 |
| `decisions/DECISIONS-2026-12-22.md` | 本地 12-22 | **现行** | 保留 | 否 | M1–M8：2026-12-22 八分支多用户与三期路线（`v0.41.0`–`v0.43.0`）已拍板决策，含线上事实核对表 |
| `decisions/DECISIONS-2026-12-11.md` (158 行) | 本地 | **现行** | 保留 | 否 | D1–D23，冲突时以它为准；已含 §0 事实纠错清单 |
| `decisions/architecture-decisions.md` (246 行) | 上游 | **现行**（已加注） | 保留 | 否 | 顶部加了「本 fork 状态注记」：ADR-003 LOOM 已于 `v0.14.0` 合并转正（`ENABLE_EXPERIMENTAL_LOOM=True`），ADR-004 LECTOR 等其余 5 个开关默认 `False` |
| `reference/sse-event-contract.md` (25 行) | 上游 | 现行 | 保留 | 否 | `block_update`（`orchestrator.py:177`）、`plan_step`（`task_planner.py:200`）仍在代码里 |
| `reference/quiz-answer-grading.md` | 上游 + 本地补 | **现行** | 保留 | 否 | 已同步 P2（`calculation` + 结构化 Rubric）、P3（`question_types/` 注册表）、P5（`coding` 本地执行并置判分）与访客零 LLM 判分契约 |
| `reference/experimental-status-matrix.md` | 上游 + 本地重写 | **现行** | 保留 | 否 | 状态由 `status_matrix.py` 按开关实时算：除 `loom` 已于 `v0.14.0` 转正外，其余 5 个开关均 `dormant` |
| `ops/DEPLOY.md` | 本地 12-22 | **现行** | 保留 | 可选 | 这台机器的部署唯一权威（§0.0 实际值、§0.1 线上版本 `v0.43.0` / `sqlite_20261222_02` 与部署债、§3.2 重启、§7.1 开鉴权、§9 权限模型） |
| `ops/deployment-guide.md` (931 行) | 上游 | **不适用**（已加 banner） | 归档参考 | 否 | 上游 Docker/PostgreSQL/TLS/Prometheus 指南。顶部加了章节对照表指向 `DEPLOY.md`；整份没有维护价值，拆分也没意义 |
| `ops/local-single-user.md` (154 行) | 上游 + 本地补 | **现行**（已加注） | 保留 | 否 | 顶部说明线上是 `production + AUTH_ENABLED=true + single_user`；`check_local_mode.sh` 里那条 `auth_enabled=false` 断言标注为**只对本地开发成立** |
| `ops/sqlite-upgrades.md` (90 行) | 上游 + 本地补 | **现行** | 保留 | 否 | 补了 `REVISION_HISTORY` / `KNOWN_REVISIONS` / 只拒未知版本 / 必填列的"先可空→回填→加约束"雷区 / 备份命名与 0600 |
| `ops/troubleshooting.md` (294 行) | 上游 + 本地补 | **现行** | 保留 | 否 | 2026-12-12 把 `## Docker Setup Issues`（4 小节）与 Windows 下的 `Docker Desktop` 小节**整段删除**；顶部换成适用性索引；末尾「本 fork 真实踩过的坑」6 条（上传 500 / GBK / Google Fonts / esbuild / 构建期端口 / 端口对照） |
| `ops/release-closeout-runbook.md` (80 行) | 上游 + 本地补 | **现行** | 保留 | 否 | 顶部加了与 `DEPLOY.md` 的逐步对照：preflight 的 `AUTH_ENABLED=false` 在本机**不成立**、回滚不是 `rollback_to_tag.sh`、`CHANGELOG.md` 已停更 |
| `ops/windows-native-support.md` (99 行) | 上游 | 现行 | 保留 | 否 | 本机 Windows 开发直接相关；`scripts/build-windows-package.py` 和 `tests/test_windows_repository_contract.py` 都按这个路径引用，**改路径会挂测试** |
| `plans/PLAN-2026-12-07.md` (155 行) | 本地 12-07 | **已完成** | 存档 | 否 | 阶段 A/B/C/D 全部落地，`v0.2.0` 已上线；顶部已标"不要再按它排期" |
| `plans/identity-dry-run-2026-12-11.md` + `.json` (54 行) | 本地 12-11 | **现行证据** | 保留 | 否 | M1a 身份匹配五场景结论，`CONCEPT-SCHEDULING-DESIGN.md` 引用它当判据 |
| `plans/HANDOFF-archive-2026-12.md` (143 行) | 本地 12-11 | **档案** | 保留 | 否 | 从 HANDOFF 拆出的历史：v0.5.0→v0.9.3 状态快照、12-07 快照、FSRS 实测数据、登录页端点表。平常不用读 |
| `policies/error-handling-policy.md` (32 行) | 上游 + 本地补 | **现行** | 保留 | 否 | 错误分级与禁裸 `except` 仍成立；顶部标了适用范围（"public beta channel"只是上游语境） |
| `policies/bug-triage-sla.md` (50 行) | 上游 + 本地补 | **不适用**（已加 banner） | 保留 | 否 | 单用户自用没有 SLA / 值班 / issue 队列；**只留 P0–P3 严重度定义**可用，响应时限不要当承诺 |
| `archive/SPEC.md` (725 行) | 上游 | **已归档** | 保留 | 否 | 顶部已加归档 banner。原本建议拆（只留 §4 架构 / §8 数据模型），**归档后拆分没有意义了** |
| `archive/PRD.md` (490 行) | 上游 | **已归档** | 背景 | 否 | 上游产品原意；本 fork 已偏离（双语、JWT、今日队列、题目级 FSRS 都是后来加的） |
| `archive/competitive-analysis.md` (458 行) | 上游 03-31 | **已归档** | 可删 | 否 | 上游市场分析，与自用无关 |
| `archive/code-cleanup-matrix.md` (45 行) | 上游 03-30 | **已归档** | 保留 | 否 | 一次性死代码清理清单，已执行完 |
| `archive/public-beta-release-notes.md` (55 行) | 上游 | **已归档** | 保留 | 否 | 描述上游"本地单用户公测"渠道，不是我们这套线上部署 |

## 3. `docs/` 之外、但同样叫"文档"的文件

| 位置 | 来源 | 处理 | 理由 |
|---|---|---|---|
| `README.md` / `README.zh-CN.md` | 上游 | **留在根目录，已更新 6 处 docs 链接** | GitHub 门面，位置不能动 |
| `CHANGELOG.md` | 上游 | 保留，**已明确停更** | 最后一条是 `0.1.1-alpha`（2026-03-12），而我们已演进至 `v0.43.0`。2026-12-12 决定**不补写**：版本历史改指 `git tag` + `git log` + `plans/HANDOFF-archive-2026-12.md`；发版流程里的「更新 CHANGELOG」那一步已删除 |
| `CONTRIBUTING.md` / `CODE_OF_CONDUCT.md` / `SECURITY.md` | 上游 | 可删 | 社区贡献流程，自用 fork 用不上（无成本，也可留着） |
| `AGENTS.md` | 本地 | 保留，已更新指向 | 给 AI agent 的入口，指向 `docs/handoff/HANDOFF.md` 与本文 |
| `apps/api/prompts/*.md`（6 个）、`apps/api/skills/*.md`（5 个） | 上游 | **禁止移动** | 这些是运行时 prompt 资源，不是文档；移动会让模型读不到 |
| `apps/api/requirements*.txt` | 上游 | 禁止移动 | 依赖清单 |
| `tests/e2e/fixtures/sample-course*.md` | 上游 | 禁止移动 | E2E 夹具 |
| `integrations/obsidian/README.md` | 本地 | 留在原位 | 代码目录内的模块说明，跟代码走 |
| `uploads/**`、`w/附件.txt` | 运行残留 | ✅ 已于 2026-12-12 删除 | 本来就没入库（`.gitignore` 里），是上传测试与临时文件留下的 |
| `scripts/windows/Node-LICENSE.txt` | 上游 | 保留 | 第三方许可证，打包要用 |

## 4. 新增文档放哪

| 你写的东西 | 放这 | 命名 |
|---|---|---|
| 一轮多轮讨论定下的决策 | `decisions/` | `DECISIONS-YYYY-MM-DD.md` |
| 一个新模块的设计 | `design/` | `<MODULE>.md` |
| 实施计划、分区、里程碑 | `design/` 或 `plans/`（一次性就放 `plans/`） | `PLAN-YYYY-MM-DD.md` |
| 验证报告、dry-run、对比数据 | `plans/` | `<主题>-YYYY-MM-DD.md` |
| 部署 / 发版 / 排障 / 升级 | `ops/` | 沿用现有名字 |
| 接口契约、状态表、判分规则 | `reference/` | 沿用现有名字 |
| 全仓库都要遵守的约定 | `policies/` | 沿用现有名字 |
| 停更但还要查的东西 | `archive/` | 用原名，并在文首加归档 banner |
| 交接给下一个 agent | `handoff/` | 覆盖 `HANDOFF.md`，不要新建第二份 |

**规矩**：`handoff/HANDOFF.md` 是全仓库唯一入口。任何新文档写完后，必须在本文 §2 加一行——否则它等于不存在。

## 5. 已经做过、还没有做的

**已做**（2026-12-11 搬迁）：25 份 md + 1 份 json 用 `git mv` 进了 8 个分类目录；更新 17 个文件的引用（`AGENTS.md`、两个 README、3 处代码注释、`scripts/build-windows-package.py`、`tests/test_windows_repository_contract.py`、以及全部文档交叉链接）；修好 2 处相对链接。

**已做**（2026-12-11 拆分 `HANDOFF.md`，796 → 298 行）：§11 → `ops/DEPLOY.md §0.1`（合并两段重复的「部署债」，`v0.1.2` 说法换成 `v0.9.3` + 线上证据）、§12 → `design/rule-vs-llm-boundary.md`、快照与逐提交证据 → `plans/HANDOFF-archive-2026-12.md`。

**已做**（2026-12-11 修复全部失真文档）：

| 文档 | 原来错在哪 | 怎么修的 |
|---|---|---|
| `reference/experimental-status-matrix.md` | 把 `loom`/`lector` 标成 `active`，与代码和线上都相反 | 按 `status_matrix.py` + 线上 `/api/features`（六个全 `false`）重写 |
| `reference/quiz-answer-grading.md` | 完全没写语义判分层，还断言"不调用模型" | 补判分顺序表与该层契约（含失败回落） |
| `decisions/architecture-decisions.md` | 8 条 ADR 全写 `Accepted`，读起来像都启用着 | 顶部加本 fork 状态注记，逐条给证据 |
| `ops/local-single-user.md` | 开头写 `AUTH_ENABLED=false`，线上却是 `true` | 顶部区分「本地开发形态」与「线上形态」 |
| `ops/sqlite-upgrades.md` | 没写本 fork 的版本前进路径与拒降级 | 补 `KNOWN_REVISIONS`、重建雷区、备份命名 |
| `ops/troubleshooting.md` | 4 节 Docker 内容对本机完全不适用，却没有任何提示 | 2026-12-11 先加适用性索引；**2026-12-12 把那 4 节整段删掉** |
| `ops/release-closeout-runbook.md` | 与 `DEPLOY.md` 两套发版流程并存、互相矛盾 | 顶部加逐步对照表 |
| `handoff/HANDOFF-AGENT-PROMPT.md` | 停在 `v0.3.2`、上游地址写错、抄了一份 HANDOFF | 重写为"只放硬约束+手册+坑" |
| `ops/deployment-guide.md` / `policies/bug-triage-sla.md` | 假设 Docker 栈 / 有人值班 | 顶部加 banner 说明不适用 + 指出仍可用的部分 |
| `plans/PLAN-2026-12-07.md`、`archive/*`（5 份） | 已完成/已归档却没有任何标记 | 各加一行状态 banner |

**已做**（2026-12-12 清理）：`git rm -r marketing/`（70 文件 / 12,431 行，约 965KB）+ 删掉磁盘上的 `uploads/`（81 个测试残留，未入库）与 `w/附件.txt`；`ops/troubleshooting.md` 把 Docker 那 4 节与 Windows 下的 Docker Desktop 小节整段删除（355 → 294 行），不是标记而是不留。

**已做**（2026-12-12 定案 `CHANGELOG.md`）：选**方案 B —— 不补写**。`CHANGELOG.md` 顶部加停更说明并把版本历史指向 `git tag`（`v0.1.0`→`v0.9.3` 共 27 个）+ `git log` + `plans/HANDOFF-archive-2026-12.md`；`ops/release-closeout-runbook.md` §5/§6 里「更新 CHANGELOG」「从 CHANGELOG 发 release notes」两步改成取 `git log`。

**当前状态（2026-12-22，`v0.41.0`）**：统一多文件导入中心、访客本地存储、题库页完整批量管理与本台账均已同步更新；下一阶段按 `decisions/DECISIONS-2026-12-22.md` 依次推进 `v0.42.0`（多用户核心与公开课独立进度）与 `v0.43.0`（个人加密 BYOK 与分人用量治理）。
