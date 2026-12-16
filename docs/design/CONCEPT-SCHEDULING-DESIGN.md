# 概念驱动调度 · 设计规格与实施计划（v2，经严审修订）

> 状态：**M1a（含 step-3 唯一索引）、M1b（多锚点 + 离线增量概念抽取 + D7 概念管理 API）与 M1d（`quiz_rounds` 轮次表 + 移除前端 24h localStorage 已答锁）均已完成实现与测试；仅余最后阶段 M1c（概念级 FSRS 调度切换）**
> 更新日期：2026-12-17
> v1 被独立严审判为「不通过」，本版按审查意见重切分期、修正事实错误、补齐缺失设计。
> 决策来源：[`docs/decisions/DECISIONS-2026-12-11.md`](../decisions/DECISIONS-2026-12-11.md)（D1–D23，冲突以该文件为准）

---

## 0. v1 的事实错误（已更正）

| v1 的说法 | 实际 | 影响 |
|---|---|---|
| `ConceptMastery` 只有 `mastery_score`/`last_practiced_at` | 早就有 `next_review_at`、`stability_days`、`practice_count`、`correct_count`、`wrong_count` | 不能"加 FSRS 字段"，必须先决定与既有列的关系 |
| 概念层缺代码 | `services/loom_mastery.py:159-161` 已在写概念 FSRS，`:169-170` 回灌 `learning_progress` | 存在**第二个写者**，直接另写会双写打架 |
| 日粒度只是"改语义" | FSRS 间隔整数天、最小 1 天（`fsrs.py:292-300`） | 与 1/10 分钟重试冲突，需显式的 learning-step 通道 |
| `stable_key` 加唯一约束即可 | `sqlite_migrations.py:185-186` 对有数据 + NOT NULL + 无默认值的列直接 `raise` | 迁移必须拆成三步 |
| 删前端锁无害 | `ProblemResponse` 不返回作答状态 | 必须先补读侧 |
| 数据基数 25/20/135/10 | 服务器库：25 节点 / 20 活跃题 / 135 归档 / 10 free_response（本机 dev 库是 3/8） | 验收必须在服务器副本上做 |

---

## 1. 四轨真相表（v1 缺失，最关键）

系统里同时存在四条排期状态。**必须先定义谁是 due 的唯一真相**，否则一切"统一口径"都是空话。

| 轨道 | 存储 | 现状 | M1 后 |
|---|---|---|---|
| 题目级 | `problem_srs.next_review_at` | 队列的**唯一驱动** | **降级为冷却**：决定"这道题多久内不再出现"，不再决定"什么时候复习" |
| 知识点级 | `concept_mastery.next_review_at` + `stability_days` | 已由 `loom_mastery` 写入，但**无节点时静默丢弃** | **成为 due 唯一真相**（日粒度） |
| 知识点→进度镜像 | `learning_progress.next_review_at` | 被 `loom_mastery._sync_to_learning_progress` 回灌 | **冻结为派生值**：只读、不再作为排期依据；何时下线单独立项 |
| 卡片轨 | `generated_assets.content.fsrs.due` | 与题目轨并列进队列 | 保持独立（闪卡自己的 FSRS），本次不动 |

**结论**：M1 之后"今天该复习什么"只由 `concept_mastery` 决定；题目与卡片只提供"可以用哪道题/哪张卡"。

---

## 2. 不可回避的四个前置决策（v1 漏掉）

### P1 身份键：如何让节点跨更新稳定

v1 的 `hash(路径+锚点)` 在五种情况下三种失效（改名、移动、同名空节、无标题、拆节）。且 `_thin_tree` 会按 token 合并节点——**节点边界本身随全文长度漂移**，任何由"路径+内容"推导的键在构造上就不稳定。

三个候选（需用户拍板）：

| 方案 | 做法 | 代价 |
|---|---|---|
| A 写进源 | Obsidian 插件给每个标题写 front-matter `ot_id` | 会改用户笔记；LiveSync 同步出去可能产生冲突 |
| B 旁挂映射 | 插件维护 sidecar 映射（path+标题 → ot_id） | 不改笔记；映射文件损坏后需重建 |
| C 同步时匹配 + 别名表 | 每次替换前读旧节点树，用"标题 + 内容指纹 + 父级顺序"匹配，产出 `old_key → new_key` 别名表并落库；对不上的进对账报告 | 不改笔记、不加文件；但匹配失败时仍会失联，只能靠对账兜底 |

**已定：方案 C**（2026-12-11 用户拍板）——同步时匹配 + 别名表 + 对账；不改源、不加文件，符合 D8 与"非必要不改源"，B 作为后续可选增强。

### P2 概念抽取与 LOOM 的归属

`loom_mastery` 已是写者。两个选项（需用户拍板）：

| 选项 | 做法 | 代价 |
|---|---|---|
| 复用 | 保留 `loom_mastery` 作为唯一写者，M1 只补"概念节点创建 + 锚点" | 改动小；但要接受它的 BKT + 题型 guess/slip 语义 |
| 替换 | M1 内下掉 `loom_mastery`，改由新的 `concept_scheduler` 写 | 语义统一；但要同时处理 `learning_progress` 回灌的冻结 |

**已定：复用**（2026-12-11 用户拍板）——先让它有节点可写（这正是缺口），`loom_mastery` 保持唯一写者；语义（BKT + 题型 guess/slip）本期不动，日后统一时再单独评估。

### P3 概念到期但唯一那道题在冷却中

这是审查发现的设计漏洞。资格谓词必须写成一句话并落成测试：

```
due 概念 = concept.next_review_at <= 今天日切点
          AND 存在可用题：problem.cooldown <= now AND NOT suspended AND NOT out_of_scope
```

若概念到期但无可用题，按确定性次序处理：
1. 有错题且未掌握 → 用错题（忽略冷却，`learning_step` 不前进）
2. 有变式 → 用变式
3. 都没有 → **降级到原题**（允许重做，但本次不推进概念 FSRS，只记录"证据不足"）
4. 仍无 → 该概念进入 `no_available_problem` 计数（观测项），不进队列

### P4 日粒度的落地约定

- 新增配置：`day_cutoff_hour`（默认 4）、`timezone`（默认 `Asia/Shanghai`）
- `concept_mastery.due_date` 存**本地日期**（不是 UTC 瞬时），避免跨时区歧义
- 逾期语义：`overdue = 今天 - due_date > 0`（**按天**）；`OVERDUE_THRESHOLD` 与 `overdue_days` 改为天数单位
- 队列入参 `ahead_hours` 保留，但内部换算为"提前到哪一天的日切"

---

## 3. 实施分期（v2 重切，v1 的 M1 过大）

顺序：**M1a → M1b → M1d → M1c**。

### M1a 身份与摄取（不碰 LLM）

**进展（2026-12-11，代码已完成、未部署）**

| 步骤 | 状态 | 证据 |
|---|---|---|
| 修 REVISION 前进路径 | ✅ | `sqlite_migrations.py`：`REVISION_HISTORY` + `is_supported_revision`，已知旧版本可升级、未知版本仍 fail closed；`tests/test_sqlite_revision_forward_path.py` 3 条 |
| 三步迁移第一步（只加可空列） | ✅ | `course_content_tree.identity_key / content_sha / retired_at`，`REVISION = sqlite_20261211_01`；**尚未接业务代码** |
| 身份匹配器（纯函数） | ✅ | `services/ingestion/identity_match.py`；`tests/test_identity_match.py` 11 条 |
| dry_run + 真实数据报告 | ✅ | `scripts/dry_run_identity_match.py` → `docs/plans/identity-dry-run-2026-12-11.md` |
| 真实库副本升级演练 | ✅ | 25 节点 / 155 题 / 41 结果 / 24 调度行 / 7 错题 全部保留，孤儿 0，身份列 NULL |
| 失败门禁（409 + force + 软退役 + content_sync_run） | ⬜ 未开始 | 下一步 |
| 两个入口改 upsert | ⬜ 未开始 | 下一步 |

- 定稿 P1 方案 → 五情况策略（改名/移动/同名/无标题/拆节）+ 别名表 + 对账报告
- 两个入口（`replace_markdown_content_nodes`、`dispatch_content`）改为按身份 upsert
- 迁移拆三步：**可空列** → **CLI 回填** → **唯一约束**；同时修 `sqlite_migrations` 的 REVISION 前进路径（当前任何已盖章旧库在新版本下拒绝启动）
- 验收：v1→改一段→v2 推送，断言节点 id/键不变、题目/进度/卡片绑定不变；另加改名/移动/同名三条用例

#### ⏸ 待决策（2026-12-11 末，用户压缩上下文前留下）

**唯一悬而未决的事：第一步是否现在部署上线。**

| 选项 | 后果 |
|---|---|
| A 先部署这一步 | 线上库先完成「加可空列 + 版本号前进」，后续开发不必再担心迁移；代价是一次表重建（带自动备份，已在服务器库副本上演练：25 节点/155 题/41 结果/24 调度行/7 错题 全部无损、孤儿 0） |
| B 攒到 M1a 全部做完再部署 | 少一次停机；代价是迁移风险与失败门禁、upsert 等改动混在同一次发布里 |

> 当前 `main` 已含 `REVISION = sqlite_20261211_01`，**任何一次部署都会触发表重建**。
> 也就是说：不主动选 A，就会被下一次任意发布顺带执行。

**下次开工从这里继续（顺序不要跳）：**

1. 失败门禁：未匹配且有引用（active problems / knowledge_nodes / 非空 learning_progress / 卡片引用）→ **409 + 报告**，`force=true` 才继续；配套 `content_sync_run` 表、别名表 append-only、`retired_at` 软退役
2. 两个入口改 upsert：`replace_markdown_content_nodes`、`dispatch_content`；改完必须跑 §8.5 的「0 NULL 校验」，否则第三步的唯一约束会让服务器起不来
3. 完成后才允许加唯一约束（迁移第三步）

**当前不要做的事**（用户明确要求暂停）：不要动摄取路径的删除/重建逻辑，不要加唯一约束，不要部署。

### M1b 概念层离线化（不接队列）
- 抽取做 **CLI + 只读 API**，不进入摄取事务；先人工抽查质量
- 同一变更内做掉 D7 的最小切片（概念改名/合并/删除），否则概念重复无法闭环
- 定多锚点模型（`UniqueConstraint(course_id, name)` 与"同一概念出现在两章"冲突）
- 增量抽取：按 key + 内容指纹只抽变动节点；现有抽取器"有概念就整课跳过"，必须绕开

### M1d 轮次与去锁（与调度解耦，可并行）
- 先补读侧：`quiz_round` 的 item 状态 / `last_answered_at`，再删 localStorage 锁
- 轮次表补：`status`（进行中/已放弃/已完成）、item 级 `answered_at`、`expires_at`
- 唯一约束：`(user_id, course_id, kind) WHERE status = 'in_progress'`（相对初稿 `WHERE completed_at IS NULL` 修正，确保 `abandoned` 轮次不阻塞新开轮次）
- 验收：**行为断言**（不是 grep）——同行重复提交被拒、整轮完成才归档

### M1c 调度切换（最后做，先对账）
- 加只读的「概念队列 vs 题目队列差异报告」，跑一周再开开关
- 开关：`CONCEPT_SCHEDULING_ENABLED`（全局 + 课程级），切换后已有轮次与排队状态保留
- 资格谓词（P3）、冷却冲突、退场阀（Easy/Suspend 目前写 `problem_srs`，需概念级替代）、卡片轨/冲刺/折叠/配额/预算的保留，全部写成测试
- 注意：`queue_builder` 是 687 行 7 步流水线，新读路径必须继续满足既有不变量（例如生成队列前后 `problem_srs` 逐字节不变）

---

## 4. 迁移与回填

### 4.1 三步走（替代 v1 的一步到位）

1. **加可空列**（`stable_key`、`content_sha`、`concept_ids` 等），不设唯一约束
2. **一次性 CLI 回填**：按服务器库副本执行，输出报告
3. **加唯一约束**（在回填校验通过后）

### 4.2 回填必须处理的引用（v1 只写了两条）

| 表 | 处置 |
|---|---|
| `practice_problems.content_node_id` | 按旧 id → 新 key 映射回挂；无节点的 2 道按 `knowledge_points` 标签建概念 |
| `practice_results` | **无概念归属**，需从 `problem → 概念` 反向聚合出概念初始 `reps/correct_count`，不能一律 `due=明天` |
| `wrong_answers` | 存了 `knowledge_points` **快照**，概念改名后需重算或标记过期 |
| `mastery_snapshots.content_node_id` | **无外键**，节点换 id 后永久悬空，需回填或显式置空 |
| `learning_progress` | `content_node_id` 是 **CASCADE**，按 key upsert 后需决定保留/冻结 |
| `practice_problems.parent_problem_id` | 诊断对，迁移需一并映射 |
| 卡片 JSON 内 `content_node_id` | 一并映射 |

### 4.3 迁移运维

- 回填前 `sqlite3 .backup`；回填在副本上先跑只读预检（同名标题数、空正文数、无概念题目数、无题目概念数）
- 回填脚本幂等、可重跑；失败停在"可空列"状态，应用仍可运行（旧路径）
- 回滚：恢复备份 = 回到旧 revision；注意 `sqlite_migrations` 的 revision 守卫，回滚后应用版本必须一并回退

---

## 5. 观测与护栏（v1 缺失）

| 指标 | 用途 |
|---|---|
| `concepts_without_problem` | 概念无可用题——队列缺口的直接度量 |
| `problems_without_concept` | 题目无概念——抽取/挂接遗漏 |
| `concept_extraction_failures` | 抽取失败率（LLM 不可用、锚点校验失败） |
| `cooldown_conflicts` | 概念到期但题在冷却的比率（P3 的触发频次） |
| `queue_length_p50/p95` | 队列健康度 |
| `queue_empty_alert` | 队伍为空且存在 due 概念 → 报警 |

---

## 6. 验收标准（重写）

1. **身份稳定**：v1 笔记 → 改一段正文 → v2 推送，断言节点 id/`stable_key` 不变、题目与进度绑定不变；另测改名、移动、同名三例并写明期望
2. **概念产出**：新导入笔记 → 产出 ≥1 概念，每个带 `source_anchor` 且锚点能在原文检索到
3. **排期正确**：作答后概念 `due_date` 按日切更新；答错写入 `learning_step` 且刷新/重启后仍在
4. **轮次**：整轮答完 → `completed_at` 有值、题移入往次记录；未答完可续做；同批题不能开两轮
5. **去锁**：行为断言——同一轮内重复提交被拒（不是 grep 本地存储）
6. **迁移对账**：迁移前后 `content_tree / practice_problems(active) / problem_srs / 引用完整性` 计数对照 + 回填报告
7. **队列不变量**：`concepts_without_problem` 为 0 或被显式计数展示；生成队列前后 `problem_srs` 逐字节不变
8. **测试**：新增失败 0（基线 7 failed 是环境/上游问题，见 HANDOFF §6）
9. **工程门禁**：新增响应字段需 `npm run gen:api`；新文案过 `check-i18n.mjs`（1430/1430）

---

## 7. 仍缺、需在 M1a 前补齐的文档

1. 前端交互定义：D18「整轮」在 UI 上长什么样、与章节树/题目的关系、放弃与恢复入口
2. `enable_experimental_loom` 的处置（默认 False，所有知识图谱端点 404）
3. 降级开关的具体形态（配置名、默认值、全局/课程粒度、切换后已有状态怎么办）
4. 并发与幂等：Obsidian 连续同步同一文件、SQLite 写锁；upsert 的冲突目标必须是 `(course_id, stable_key)`（两门课可以都有 `408/OS/vm.md`）
5. 概念抽取的增量策略与成本上限（每轮最多 N 个概念）
6. `docs/handoff/HANDOFF.md` 同步项：§3 三轨改四轨、`docs/design/rule-vs-llm-boundary.md` §3 登记 LLM 例外、§6 增加"内容节点身份漂移 / 轮次悬空"
7. 回滚定义：恢复到哪个 schema revision 之后应用仍能启动

---

## 8. M1a 前置规格（严审第 2 轮要求，已补）

### 8.1 匹配域：课程级，不是单源

单源匹配救不了**改文件名**：`dispatch.py:363-370` 只按 `source_file ==` 取旧节点，插件又不监听 rename/delete，于是旧 path 的子树会原样留下 → 整篇笔记重复、题目挂在旧树上。

- 匹配读**整课节点**（不只同 `source_file`），用「强内容指纹（非空且满足最小长度或短正文+标题唯一一致）」跨源匹配，杜绝纯标题 `0.90` 跨文件误抢同名节；整文件改名把旧源剩余节点并入 `unmatched_old` 走同一门禁与软退役，局部迁移残留活跃子节点触发 `cross-source-split-children` 409 阻断
- 新增 `content_source_alias`（旧 path → 新 path，append-only）处理跨文件移动
- 源级对账边界说明：单文件推送 `POST /api/content/markdown` 仅携带单篇笔记，报告已覆盖 `cross_source_moves` 并落库别名；「整库缺失 source 列表对账（检测 Obsidian 本地已删除文件）」留待后续批量清单同步接口补齐

### 8.2 失败处置：从"报告"升级为"门禁"

| 情况 | 处置 |
|---|---|
| 未匹配且**无引用**的旧节点 | 允许删，进报告 |
| 未匹配且**有引用**的旧节点 | **不应用**，返回 409 + 报告；带 `force=true` 才继续 |
| 匹配置信度低于阈值 | 同上 |

"有引用"的判定范围：active `practice_problems`、`knowledge_nodes`（其下 `concept_mastery` 是 CASCADE）、非空 `learning_progress`、卡片 JSON 内的 `content_node_id`。

配套：
- `content_sync_run` 表：`run_id / source / old→new 映射 / confidence / needs_review`
- 别名表 **append-only**
- 未匹配节点 **软退役**（`retired_at`，N 天内可回退），不硬删

### 8.3 拆节 / 并节的映射方向

- **1 旧 → N 新**（拆节）：身份继承给**正文更多**的那个新节点；其余新节点进 `needs_problem`（无题可出，但不丢引用）
- **N 旧 → 1 新**（并节）：合并为一个身份，报告标注"来源多样性丢失"

### 8.4 首次同步必须 dry_run + 服务器副本 golden fixture

- 从**服务器库副本**（25 节点 / 24 条 `problem_srs`）导出 fixture，**不要用本机 dev 库**（3 节点 / 8 题）
- `MarkdownPushRequest` 目前没有 dry_run（`routers/upload.py:454-461`），参照 `routers/quiz_import.py` 的两步预览加
- 首个同步的映射报告**需人工签字**才放行——这是唯一能发现"静默匹配错"的关卡

### 8.5 发布门禁（step3 的顺序陷阱）

`stable_key`/`identity_key` 的**唯一约束必须在四条建树路径都开始写 key 之后**才能加：

1. `replace_markdown_content_nodes` → `_markdown_to_tree`
2. `replace_markdown_content_nodes` → 空树 fallback
3. `dispatch_content` → PPT 分片
4. `dispatch_content` → `_markdown_to_tree`

漏一条就写 NULL；而 step3 的整表重建遇到 NULL 会 `raise`（`sqlite_migrations.py:185-189`）→ **服务器起不来**。因此 step3 的发布门禁 = 一次 **0 NULL 校验** + 回填脚本可重跑。

回滚：恢复备份 + 回退代码 tag + **手工恢复 `opentutor_schema_version`**，三者成对，且必须实测一次（只回退代码会撞 REVISION 守卫）。

---

## 9. M1c 前置规格（延后，但必须先记，否则会踩雷）

### 9.1 两个时钟的列与谓词

| 列 | 类型 | 语义 |
|---|---|---|
| `next_review_at` | DATETIME | 保留为 FSRS 原始瞬时（审计/兼容），**不再作为日粒度真相** |
| `due_date` | DATE（本地） | 日粒度到期，概念排期的唯一真相 |
| `learning_step` | INT | 会话重试阶梯（D11） |
| `retry_at` | DATETIME | 会话内重试时刻 |
| `degraded_evidence` | BOOL | 是否走过"降级原题"路径 |

队列谓词（两段式）：
```
(due_date <= today AND (retry_at IS NULL OR retry_at <= now))
```
`OVERDUE_THRESHOLD` / `overdue_days` 改为**天数**；`ahead_hours` 换算成"提前到哪一天的日切"。

### 9.2 一个会 500 的雷（必须先拆）

`loom_mastery.py:351-353` 把 `ConceptMastery` 的到期时间与 `learning_progress.next_review_at`（datetime）比较。若把 `date` 赋给它 → `TypeError`；而 `:360` 只 catch `(SQLAlchemyError, OSError)`、`quiz_submission.py:389` 只 catch `(SQLAlchemyError, ValueError, KeyError)` → **答题主事务 500 回滚，这次作答丢失**。

处置：`_sync_to_learning_progress` 只比较 `next_review_at`（或显式日期比较），**绝不拿 `due_date` 参与比较**。

### 9.3 P3 的三条防活锁判定

1. **单调证据**：任何作答落到该概念的任一道题（含错题重做、含变式）都要推进概念 FSRS，但按证据质量调 rating——新鲜题 3、重复题（冷却内/同轮重复）2，同题每轮最多曝光 2 次
2. **降级有界**：真走到"降级原题"时 `due_date = today + 1` 并记 `degraded_evidence`；连续 3 次 → 概念标 `needs_variant` 进待审/观测
3. **反向指标**：`concept_stuck_days = today - due_date` 分布、`cooldown_conflicts / concepts_due` 比率

### 9.4 错题重做路径必须喂概念

`routers/wrong_answers.py:153-157` 只调 `update_quiz_result`（写 `problem_srs` + `learning_progress`），**不调 `update_concept_mastery`** → 重做对了概念 due 一步不动，下一轮直接落"降级"活锁。M1c 必须收口到统一入口。

### 9.5 概念写入入口从字符串改成 concept_ids

`loom_mastery.py:98-106` 用 `func.lower(name) == lower(concept_name)` 匹配。LLM 造的概念名差一个字符 → 概念永不推进、队列天天返同一概念；且**大小写不敏感的查询撞上大小写敏感的 UNIQUE** 会 `MultipleResultsFound`，被 `:389` 吞成 warning 后静默不更新。

- 入口改传 `concept_ids`
- 概念名做 canonical 化（trim / 大小写 / NFKC）
- 一题多概念时，**只有主概念（`knowledge_points[0]`）推进排期**，其余只更新 mastery

### 9.6 卡片轨也要写进四轨表

闪卡已经在写概念（`flashcards.py:127-139`，`question_type` 伪造成 `free_response`）。M1c 后它是题目队列的隐性输入——做一轮闪卡会推后一批概念的 due、从而少出题。二选一并写进四轨表：接受，或给闪卡来源的概念更新打标记并排除出排期。

### 9.7 死代码与守卫

- `lector.record_review_outcome`（`lector.py:284-353`）直写 `ConceptMastery` 但**无调用方**——M1b 顺手删掉或加守卫
- 照抄 `tests/test_architecture_guards.py` 的 AST 守卫，加一条"只有 `loom_mastery` 可以写 `ConceptMastery`"
