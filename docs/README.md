# docs 索引与台账

本文件是 `docs/` 的唯一入口：**目录怎么分、每份文档什么来头、还能不能用、该不该拆**。

- 判断依据取自 git 历史与代码，不取自文档自称：`upstream/main` 与本地分叉点完全重合（`27ddd7d`），其后 **117+ 个提交**全部是本 fork 的改动。所以 **"上游继承" = 该文件存在于 `upstream/main`；"本地创建" = 不在**。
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

`时效性`：**现行** = 与当前代码一致；**部分过期** = 主体可用但有关键段落已错；**过期** = 结论已不成立；**已完成** = 目标已达成、留存为档案；**不适用** = 描述的场景不是我们这套部署。

| 文件 | 来源 | 时效性 | 保留 | 拆分 | 说明（证据） |
|---|---|---|---|---|---|
| `handoff/HANDOFF.md` (298 行) | 本地 | **现行** | 保留 | 已拆分 | 2026-12-11 拆完：§11 部署并入 `ops/DEPLOY.md §0.1`（并删掉重复的两段「部署债」、把停在 `v0.1.2` 的说法改成 `v0.9.3` + 实测证据）、§12 抽成 `design/rule-vs-llm-boundary.md`、状态快照与逐提交证据进 `plans/HANDOFF-archive-2026-12.md`。**以后再加内容就往外拆，别让它再长回 800 行** |
| `handoff/HANDOFF-AGENT-PROMPT.md` (187 行) | 本地 12-09 | **过期** | 保留但重写 | 否 | 2026-12-09 快照，正文说 `v0.3.0/v0.3.2`；上游地址写成 `jam01/OpenTutor`，实际 remote 是 `zijinz456/OpenTutor`；与 HANDOFF 大段重复 |
| `design/CONCEPT-SCHEDULING-DESIGN.md` (319 行) | 本地 12-11 | **现行** | 保留 | 暂不拆 | 概念调度 v2：§0 纠错、§1 四轨真相表、§3 分期 M1a–M1d、§8/§9 前置规格。现在装着"设计+实施计划+验收"三种东西，等 M1a 落地后再拆 |
| `design/CODE-PRACTICE-PLUGIN.md` (163 行) | 本地 12-08 | **现行**（未实现） | 保留 | 否 | 结论型讨论记录，只记结论与依据；属于路线图"阶段 3" |
| `design/rule-vs-llm-boundary.md` (38 行) | 本地 12-11 | **现行** | 保留 | 否 | 从 HANDOFF §12 抽出：哪些点走「规则快速路径 + LLM 语义层」、哪些必须永久保留确定性规则 |
| `decisions/DECISIONS-2026-12-11.md` (158 行) | 本地 | **现行** | 保留 | 否 | D1–D23，冲突时以它为准；已含 §0 事实纠错清单 |
| `decisions/architecture-decisions.md` (230 行) | 上游 | **部分过期** | 保留（加注） | 否 | ADR-001~008。ADR-003 LOOM / ADR-004 LECTOR 仍写 `Status: Accepted`，但本 fork 的 `config.py` 里 `enable_experimental_loom` / `enable_experimental_lector` 默认 **false** |
| `reference/sse-event-contract.md` (25 行) | 上游 | 现行 | 保留 | 否 | `block_update`（`orchestrator.py:177`）、`plan_step`（`task_planner.py:200`）仍在代码里 |
| `reference/quiz-answer-grading.md` (25 行) | 上游 11-26 | **部分过期** | 保留（待补） | 否 | 只写了精确匹配与 `answer_type=number`；本 fork 的 `services/diagnosis/text_grader.py` LLM 语义判分、`fill_blank` 同义容错**没有写进去** |
| `reference/experimental-status-matrix.md` (18 行) | 上游 | **错误** | 保留（需更正） | 否 | 表里 `loom`/`lector` 标 `active`，与本机实际开关相反；README 还指着它当"feature flags"入口 |
| `ops/DEPLOY.md` (434 行) | 本地 12-11 | **现行** | 保留 | 可选 | 这台机器的部署唯一权威（§0.0 实际值、§0.1 线上版本与部署债、§3.2 重启、§7.1 开鉴权、§9 权限模型）。§3.1「v0.2.0 上线清单」已是一次性记录，可挪去 `plans/` |
| `ops/deployment-guide.md` (915 行) | 上游 | **不适用** | 保留作参考 | 是 | 26KB 上游指南：Docker、PostgreSQL、TLS、Prometheus。我们没有 Docker、用 SQLite、TLS 在宝塔上。真要用只能按 `docker / env / db / tls / monitor` 拆开 |
| `ops/local-single-user.md` (143 行) | 上游＋本地补丁 | **部分过期** | 保留（需重写） | 否 | 开头仍是"`AUTH_ENABLED=false` 本地单用户"，而线上已开鉴权（这就是我们 +20/−1 改的那份） |
| `ops/sqlite-upgrades.md` (45 行) | 上游 | 现行但缺 | 保留 | 否 | 没写本 fork 的 `REVISION_HISTORY` / 拒绝降级 / 重建表前 0 NULL 前置条件 |
| `ops/troubleshooting.md` (295 行) | 上游 | **部分过期** | 保留 | 是 | 大量 `docker compose` / Redis / 3001 端口内容与本机无关（我们用 8008/3003、无 Redis）；建议拆成"通用 / 本机部署"两份 |
| `ops/release-closeout-runbook.md` (64 行) | 上游 | 部分有效 | 保留 | 否 | 引用的 `scripts/dev_local.sh`、`scripts/rollback_to_tag.sh` 都还在；但与我们 `DEPLOY.md §3` 发版流程**两套并存**，需要合并 |
| `ops/windows-native-support.md` (99 行) | 上游 | 现行 | 保留 | 否 | 本机 Windows 开发直接相关；`scripts/build-windows-package.py` 和 `tests/test_windows_repository_contract.py` 都按这个路径引用，**改路径会挂测试** |
| `plans/PLAN-2026-12-07.md` (151 行) | 本地 12-07 | **已完成** | 保留作档案 | 否 | 阶段 A/B/C/D 全部落地，`v0.2.0`（登录页 + i18n）已上线，后续排期不再以它为依据 |
| `plans/identity-dry-run-2026-12-11.md` + `.json` | 本地 12-11 | **现行证据** | 保留 | 否 | M1a 身份匹配五场景结论，`CONCEPT-SCHEDULING-DESIGN.md` 引用它当判据 |
| `plans/HANDOFF-archive-2026-12.md` (143 行) | 本地 12-11 | **档案** | 保留 | 否 | 从 HANDOFF 拆出的历史：v0.5.0→v0.9.3 状态快照、12-07 快照、FSRS 实测数据、登录页端点表。平常不用读 |
| `policies/error-handling-policy.md` (28 行) | 上游 | 部分有效 | 保留 | 否 | 公测期约定（错误分级、禁裸 `except`），对本 fork 仍成立 |
| `policies/bug-triage-sla.md` (42 行) | 上游 | **不适用** | 归档候选 | 否 | 单用户自用没有 SLA / 值班；P0–P3 分级本身仍可借用 |
| `archive/SPEC.md` (723 行) | 上游 | **已归档** | 保留 | **是** | 标题自带 `(Archived Snapshot)`。40KB / 13 节里真正有用的是 §4 架构、§8 数据模型；建议只留这两节 |
| `archive/PRD.md` (488 行) | 上游 | 部分过期 | 保留作背景 | 否 | 上游产品原意；本 fork 已偏离（双语、JWT、今日队列、题目级 FSRS 都是后来加的） |
| `archive/competitive-analysis.md` (456 行) | 上游 03-31 | **过期** | 可删 | 否 | 上游市场分析，与自用无关，18KB |
| `archive/code-cleanup-matrix.md` (43 行) | 上游 03-30 | **已完成** | 保留 | 否 | 一次性死代码清理清单，已执行完 |
| `archive/public-beta-release-notes.md` (53 行) | 上游 | **过期** | 保留 | 否 | 描述的是上游"本地单用户公测"渠道，不是我们这套线上部署 |

## 3. `docs/` 之外、但同样叫"文档"的文件

| 位置 | 来源 | 处理 | 理由 |
|---|---|---|---|
| `README.md` / `README.zh-CN.md` | 上游 | **留在根目录，已更新 6 处 docs 链接** | GitHub 门面，位置不能动 |
| `CHANGELOG.md` | 上游 | 保留，但**已停更** | 最后一条是 `0.1.1-alpha`（2026-03-12），我们已经在 `v0.9.3`。要么补，要么在 README 注明"未维护" |
| `CONTRIBUTING.md` / `CODE_OF_CONDUCT.md` / `SECURITY.md` | 上游 | 可删 | 社区贡献流程，自用 fork 用不上（无成本，也可留着） |
| `AGENTS.md` | 本地 | 保留，已更新指向 | 给 AI agent 的入口，指向 `docs/handoff/HANDOFF.md` |
| `apps/api/prompts/*.md`（6 个）、`apps/api/skills/*.md`（5 个） | 上游 | **禁止移动** | 这些是运行时 prompt 资源，不是文档；移动会让模型读不到 |
| `apps/api/requirements*.txt` | 上游 | 禁止移动 | 依赖清单 |
| `tests/e2e/fixtures/sample-course*.md` | 上游 | 禁止移动 | E2E 夹具 |
| `integrations/obsidian/README.md` | 本地 | 留在原位 | 代码目录内的模块说明，跟代码走 |
| `marketing/**`（70 个文件，965KB） | 上游 | **建议整体删除**（待你确认） | 上游的周报 / 健康报告 / 社区帖，与功能无关，占了仓库文档体积的 90% |
| `uploads/**`（78 个 79 字节文件） | 运行残留 | 可删 | 已被 `.gitignore` 忽略、未入库，是上传测试留下的 |
| `w/附件.txt` | 临时 | 可删 | `.gitignore` 里的临时目录 |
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
| 停更但还要查的东西 | `archive/` | 用原名 |
| 交接给下一个 agent | `handoff/` | 覆盖 `HANDOFF.md`，不要新建第二份 |

**规矩**：`handoff/HANDOFF.md` 是全仓库唯一入口。任何新文档写完后，必须在本文 §2 加一行——否则它等于不存在。

## 5. 已经做过、还没有做的

**已做**（2026-12-11 搬迁）：25 份 md + 1 份 json 用 `git mv` 进了 8 个分类目录；更新 17 个文件的引用（`AGENTS.md`、两个 README、3 处代码注释、`scripts/build-windows-package.py`、`tests/test_windows_repository_contract.py`、以及全部文档交叉链接）；修好 2 处相对链接。

**已做**（2026-12-11 拆分 `HANDOFF.md`，796 → 298 行）：

- §11「部署状态与待办」→ `ops/DEPLOY.md` **§0.1**，两段重复的「仍然欠着的部署债」合并成一份，停在 `v0.1.2` 的说法换成 `v0.9.3` + 实测证据（线上 `/api/health` 的 schema revision 仍是旧的）
- §12「规则匹配 vs LLM 边界清单」→ `design/rule-vs-llm-boundary.md`
- 状态快照（v0.5.0→v0.9.3、12-07）与 §4.3/§4.7 的逐提交证据 → `plans/HANDOFF-archive-2026-12.md`
- 顺手修掉的另一处过期：§7.2/§7.4 里「服务器源码直跑 8000/3001」已改成指向 `DEPLOY.md`（现为宝塔托管 8008/3003）；`DEPLOY.md §0.0` 那行「鉴权还没打开」也改了（线上 `auth_enabled: true`）

**没做**（要你点头才动）：

1. **重写 `HANDOFF-AGENT-PROMPT.md`** —— 只留"读哪几份文件 + 硬约束"，不复制 HANDOFF。
2. **删 `marketing/`**（965KB / 70 文件）。
3. **拆 `deployment-guide.md`**（915 行，大部分不适用）。
4. **合并两套发版流程**（`ops/DEPLOY.md §3` 与 `ops/release-closeout-runbook.md`）。
5. **补 `reference/quiz-answer-grading.md`**（缺 `text_grader` 语义判分）。
