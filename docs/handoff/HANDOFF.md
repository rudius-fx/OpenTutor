# HANDOFF — 自用学习系统（OpenTutor fork）当前进度与交接

> **写给谁**：接手这个仓库的下一个人 / 下一个 AI。
> **阅读顺序**：本文 → `docs/archive/PRD.md`（上游原意）→ `apps/api/services/progress/tracker.py`（第一刀改动所在）。
> **不在本文的东西**：部署发版 → `docs/ops/DEPLOY.md`；三层信息架构 → `docs/design/INFORMATION-ARCHITECTURE.md`；规则 vs LLM 边界 → `docs/design/rule-vs-llm-boundary.md`；
> 概念驱动调度 → `docs/design/CONCEPT-SCHEDULING-DESIGN.md`；多用户三期演进决策 → `docs/decisions/DECISIONS-2026-12-22.md`；题目集工坊与课程解耦决策 → `docs/decisions/DECISIONS-2026-12-22-PROBLEM-SETS.md`；历史快照与逐提交证据 → `docs/plans/HANDOFF-archive-2026-12.md`；
> 所有文档的时效台账 → `docs/README.md`。
> **最后核对 2026-12-22**：`v0.10.0`–`v0.27.0`（M1a–M1d、三层 IA/LOOM 转正、独立题库与模拟考、P2–P8 核心路线图）全部上线；`v0.31.0`–`v0.41.0` 落地了统一多文件导入中心、访客本地存储、题库页完整批量管理与多用户三期决策沉淀；`v0.42.0` 落地多用户核心底座与公开课独立云端学习（`sqlite_20261222_01`）；`v0.43.0`–`v0.43.1` 落地个人加密 BYOK（LLM/MinerU）、管理员按用户共享 AI 授权开关与 `contextvars` 全链路分人用量治理（`sqlite_20261222_02`）；`v0.44.0` 落地独立题目集数据底座（`sqlite_20261222_03`）、存量无损回填、P6 今日队列严隔离与独立「题库工坊 `/sets` & `/sets/[id]`」刷题广场；**`v0.45.0` 已落地课程挂载/Fork/章节映射与单题隐藏、统一导入中心支持独立题目集（`course_id=None`）与课内建集挂载、公共课程彻底退役（`sqlite_20261222_04`）与 P9 首页双模式自适应**。

## 0. 一句话现状

**地基打完了，第一层不仅用起来了，还能按考试日期调优先级。**

```
能跑通：上传/导入 → 出题 → 答题 → FSRS 排期 → 统计 → 今日队列（首页第一屏）
已修好：题目级 FSRS（problem_srs），4 道题 = 4 条独立记忆状态
已接通：GET /api/today 读双轨（problem_srs + user_flashcard_srs，含自有课挂载轨 + 主动开启的独立题集轨）+ 概念驱动调度 M1a–M1d（全局开关维持 False）+ 三层 IA/LOOM 合并 + 独立题库（/course/[id]/bank）完整批量管理与多维组合练习 + 模拟考试与试卷库（/course/[id]/exam）+ 统一多文件导入中心（支持课程默认题集/独立新建题集/追加已有题集）+ 访客本地存储隔离 + 统一题型与结构化 Rubric 判分 + 本地代码练习插件 + 多用户三角色治理（v0.42.0）+ 个人加密 BYOK（LLM/MinerU）、单用户共享 AI 授权与 contextvars 全链路分人用量看板（v0.43.0）+ 独立题目集数据底座与「题库工坊 /sets & /sets/[id]」三模式独立刷题/套卷模考/错题复盘（v0.44.0）+ 课程动态挂载/Fork/章节映射/课程级单题隐藏、公共课程彻底退役（纯私有课程）与 P9 首页双模式自适应（v0.45.0）
剩余：题目集工坊第三期（`v0.46.0` 双栏可视化组卷工作台 + 真题集整卷导入整合，详见 `decisions/DECISIONS-2026-12-22-PROBLEM-SETS.md`）与少量运维部署债（见 `ops/DEPLOY.md` §0.1）
```

## 1. 仓库关系（先搞清楚，否则一定推错地方）

| 远端 | 地址 | 用途 |
|---|---|---|
| `origin` | `github.com/rudius-fx/OpenTutor` | **我自己的 fork**。所有改动只进这里。 |
| `upstream` | `github.com/zijinz456/OpenTutor` | 上游。只读、只拉、不推。 |

- 拉更新只从 `upstream`，推送只到 `origin`。
- 永远不要 `git reset --hard upstream/main` —— 会静默丢掉 `dab833d`（以及后续所有改动）。
- 合并上游用 `git merge upstream/main`，冲突优先保留本地 `problem_srs` 相关改动。
- 最近上游同步点：`upstream/main` @ `39fd008`（2026-12-17 合入，共 35 commits）。

## 2. 决策纪要（D1–D12）

改代码前先看这里，避免重复推翻已经想清楚的事。

| # | 决策点 | 结论 |
|---|---|---|
| D1 | 定位 | 通用学习系统：**长线与短线并存**，背记与计算通吃，**手机为主但不弱化电脑** |
| D2 | 基底 | fork OpenTutor（MIT，FastAPI + Next.js） |
| D3 | 调度 | **单轨 FSRS + 冲刺覆盖层**；冲刺只做队列筛选/排序，**不改写间隔与历史**（被否：另建一套冲刺算法） |
| D4 | 计算题 | 已通过 `calculation` 独立题型（数值快路径 + `structured_grader.py` 结构化 Rubric 判分，P2 `v0.23.0`）落地，不引 SymPy / go-judge |
| D5 | 代码题 | 出题+排期+追踪在 OpenTutor，做题在本地，结果回填（方向已改，见 `design/CODE-PRACTICE-PLUGIN.md`） |
| D6 | 首页 | **今日队列**；原 block workspace 降级到课程详情页 |
| D7 | 端 | 首版只做响应式 Web，**PWA / App 不做** |
| D8 | 回填 | CLI + 配置文件（`baseUrl` + `token`，**不存密码**）；回填失败不阻塞归档 |
| D9 | 记录 | 文本 + 图片（VLM 直读）+ 链接；**语音不做** |
| D10 | 题库输入 | JSON/CSV + Word/PDF + Anki `.apkg`（手写解析） |
| D11 | 掌握度 | 5 级离散 → 连续概率；**「无证据」写 `null`，绝不写 0** |
| D12 | FSRS 粒度 | **自建题目级 `problem_srs`**，与上游 `learning_progress`（知识点级）并行 |

**冲刺覆盖层的边界**：允许调队列的入选与排序（临考科目提前、保持率低于阈值提前）；禁止改 `fsrs.py` 公式、
改历史 `next_review_at`、改 `stability`；考后必须能一键重排（`post-exam-reset`），否则冲刺期高频复习会让保持率虚高。

**许可证**：只接受 MIT / BSD-2 / BSD-3 / Apache-2.0 / ISC，**拒绝 GPL / AGPL / SSPL，包括「只引一个文件」**。
三个陷阱：Anki（AGPL）的卡片模板、H5P core（GPL-3.0）、GPL 的 apkg 解析库 → 所以 **`.apkg` 解析必须手写**。

## 3. 四个必须先知道的架构事实

不先看这四条，接手后大概率写出「看起来对、结果是假的」的功能。

### 3.1 上游 FSRS 是「知识点级」，不是「题目级」

- `learning_progress` 唯一键 = `(user_id, course_id, content_node_id)`；`practice_problems` **没有任何 FSRS 字段**
- 当 `content_node_id IS NULL`（导入题和 demo 题的默认值），所有题用 `IS NULL` 撞到**同一行**

**实测证据（修复前，demo 课 8 题，节点全 NULL）：**

| 动作 | `learning_progress` 行数 | 该行状态 |
|---|---|---|
| 题① 答错 | 1 | `reps=1, diff=4.93, stab=0.4, mastery=0.103` |
| 题① 答对 | 1 | `reps 1→2, state→review, mastery→0.536` |
| **题② 答错** | **1（同一行）** | `reps 2→3, state→relearning, mastery→0.489` |

两道完全不同的题共用一条记忆状态，互相污染。**已修，见 §4。**

### 3.2 闪卡 FSRS 已于 `v0.42.0` 独立拆表为 `user_flashcard_srs`

早期上游将闪卡 FSRS 写回 `generated_assets.content.cards[i].fsrs`（JSON 字段内部），导致公开课多人共用同一批次时会互相覆盖。`v0.42.0`（`sqlite_20261222_01`）已新增 `user_flashcard_srs` 表按 `(user_id, batch_id, card_index)` 彻底隔离每名用户的闪卡排期（并在迁移中自动回填旧 JSON 数据），读路径绝不再回退共享 JSON 残留 FSRS；`GET /api/today` 聚合 `problem_srs` 与 `user_flashcard_srs` 两条用户级 SQL 轨道。

### 3.3 `free_response` 与 `calculation` 分工（已于 P2 / P3 收口）

上游提交（`4530cb1` / `d1b6472`）拒绝 `free_response` 自动判分。本 fork 已按方案 ① 在 `v0.22.0`–`v0.23.0` 完成收口：计算题走独立注册的 `calculation` 题型（数值快路径 + `structured_grader.py` 逐条 Rubric 判分）；`free_response` 在题型注册表（`services/practice/question_types/registry.py`）中明确为 `supports_auto_grading=False`（`judge_mode="manual"`），前端提供「查看参考答案与解析」自测。

### 3.4 LLM 全局配置与个人 BYOK 隔离架构（`v0.42.0`–`v0.43.0` 已闭环）

`services/llm/local_config.py` 负责站点全局共享 AI 配置，仅对 `admin` 开放（`require_admin` / `require_jwt_admin`）。`v0.43.0`（`sqlite_20261222_02`）已落地个人加密 BYOK（`user_ai_credentials`，服务端 `ENCRYPTION_KEY` Fernet 严格 Fail-Closed 加密，仅允许云端/公网 HTTPS 自定义端点并配 `PublicHTTPTransport(allow_private=False, require_https=True)` 与 `skip_ping=True`）、管理员按用户共享 AI 开关（`users.allow_shared_ai`）、纯 ASGI 最内层 `LLMContextResetMiddleware` 与 `contextvars` 全链路（HTTP/SSE/Durable Task/异步导入/APScheduler/抓取循环）凭据注入，以及并发安全 `ScopedProviderRegistry` / `MeteredLLMClient` 和管理员分人用量看板（`GET /api/admin/usage/users`）。

## 4. 已完成：题目级 FSRS、今日队列、登录页

逐提交清单、本机实测表和登录页端点表在 `docs/plans/HANDOFF-archive-2026-12.md`。

### 4.1 `problem_srs` 表设计要点

```python
__tablename__ = "problem_srs"
UniqueConstraint("user_id", "problem_id")          # 一道题一条记忆状态
Index("ix_problem_srs_user_course_due", "user_id", "course_id", "next_review_at")
Index("ix_problem_srs_user_due", "user_id", "next_review_at")
```

- FSRS 字段命名与 `learning_progress` 对齐：`fsrs_difficulty / fsrs_stability / fsrs_reps / fsrs_lapses / fsrs_state`
- `course_id` 是**反范式冗余**，为的是让今日队列成为**单表扫描**，不用 join `practice_problems`
- `last_rating / total_reviews / total_correct` 只给分析用，不参与调度

### 4.2 双轨写入：**顺序**和**容错**都不能错**

```python
if problem_id is not None:
    await _apply_problem_fsrs_review(db, user_id, course_id, problem_id, is_correct)  # 本 fork 新增
_apply_fsrs_review(progress, is_correct)                                               # 上游原样（同步）
```

1. **先**写题目级 `problem_srs`（`problem_id is None` 时整段跳过）
2. **再**跑上游原有的知识点级 `learning_progress`（**一字未改**，签名也回到上游的样子）
3. 题目级那段包在 `try/except (SQLAlchemyError, ValueError, TypeError)` 里 —— **失败只记日志，不让答题主流程 500**

> 这是一次「加表 + 加写」，**不是替换**。上游所有分析（mastery / BKT / gap）继续读 `learning_progress`。

### 4.3 `GET /api/today`：那两条轨道的读侧

```
GET /api/today?limit=200&course_id=<uuid>&ahead_hours=0&new_cards=20&sprint=true
→ { generated_at, counts{due,overdue,upcoming,cards_due,cards_new,cards_held_back,total_due},
    est_minutes, due[], upcoming[], cards[], cards_implemented,
    sprint{enabled,active,courses[]}, by_course[] }
```

- `kind`：`"problem"` / `"card"`，前端据此决定跳 quiz 还是 flashcards
- `due_at`：统一叫 `due_at`（题目来自 `problem_srs.next_review_at`，卡片来自 JSON 的 `fsrs.due`）。**早期版本叫 `next_review_at`**
- `overdue`：`now - due_at > 24h`（`OVERDUE_THRESHOLD`），刚到期不算逾期
- `accuracy`：`total_correct / total_reviews`；**0 次作答是 `null`**（D11），卡片恒为 `null`
- `est_seconds`：`tf` 20s / `mc` 45s / `fill_blank` 60s / `short_answer` 120s / `free_response` 180s / 卡片 25s

排序（`services/sprint.rank_key`）：`(冲刺排名, 距考试天数, due_at, fsrs_stability, kind)`。
**这是冲刺覆盖层唯一被允许动手的地方：只改排序，绝不改存储的排期**（有测试断言）。

**已知缺口（故意留的，不是 bug）**：① 卡片上限是「全局每请求」不是「每天累计」；② 卡片按 `batch_id + index` 认身份，没有自己的 id，batch 重建会索引错位；③ SQLite 取出来是 naive，统一按 UTC 附回 tzinfo（`_as_aware`），**别用无 tz 的 `datetime.now()` 去比**。

### 4.4 登录页（v0.2.0）

`auth` router **无条件挂载**：`AUTH_ENABLED=false` 时三个 token 端点返回 **503** 而不是 404。
生产环境三个 env 缺一不可（生成方式见 `docs/ops/DEPLOY.md` §7.1）：`AUTH_ENABLED=true` + `JWT_SECRET_KEY` + `ENCRYPTION_KEY`。
**开鉴权后的第一件事**：打开 `/login` 创建账号 —— 会**收养**线上那个 `Local User`（id 不变、课程全保留），之后注册立即关闭。

**四个会复发的坑**：① `lib/auth.ts` 按固定顺序取第一个非空 token key，新增存储别碰那 8 个 key；② 重试循环里复用循环外的 header = 用旧 token 重试；③ CSRF 恢复必须「先删 cookie，再发一次 GET」；④ 测试里 `useRouter` 每次 render 返回新对象会让 effect 反复重跑、把 mock 序列吃乱，要返回**稳定对象**。

### 4.5 测试基线（改前先看这个）

```bash
cd <repo root> && apps/api/.venv/Scripts/python.exe -m pytest tests -q --no-cov
# 2026-12-11 实测：7 failed, 1509 passed
```

那 7 个**改之前就有**，判断标准因此是：**失败数 > 7，或出现新文件名 → 有回归**。
① `test_optimization_features.py::TestTeachingAgentPrompt` ×4：`read_text()` 没写 `encoding="utf-8"`，Windows 按 GBK 解码炸（M10-12）；
② `test_url_validation.py` ×3：本机 DNS 解析不出 `example.com`，数量随网络在 1～3 浮动。

前端：`vitest run` **56 files / 365 passed**、`tsc --noEmit` 0、`eslint` 干净、`madge --circular` 0 循环、`check-i18n` 0 缺失、`npm run gen:api` 与 `next build` 通过。

> 想自己确认基线：`git worktree add <临时目录> <改动前的 commit>`，跑同一条命令，跑完 `git worktree remove`（**不要加 `--force`**）。

## 5. 待办（按优先级，直接可开工）

**P2（✅ 已于 v0.23.0 完成）评分模型 + 结构化判分（M4 / A5 / D4）**：✅ `PracticeResult` 新增 4 个可空列（`result_score` / `quality_score` / `judge_points` / `judge_mode`，SQLite revision 推进至 `sqlite_20261219_01`）；✅ 全量 5 个 LLM 客户端透传 `temperature=0.0`；✅ 新增 `services/diagnosis/structured_grader.py`（逐条打勾 + `hit_ratio >= 0.8` 确定性收敛 + 旧 JSON 格式平滑回退）；✅ 注册 `calculation` 计算题型（`calc`/`计算`/`计算题` 别名、数值快路径 + 结构化判分、访客模式零 LLM 禁用）；✅ 前端 `QuizResult` 展示得分徽章与逐条 ✓/✗ 判分要点清单。

**P3（✅ 已于 v0.22.0 完成）题型注册表（M3）**：✅ 后端已建立 `apps/api/services/practice/question_types/`（统一规格/别名/判分器/耗时估算/准入判断），收口 `grading.py`、`quiz_rounds.py`、`question_bank.py`、`exam_papers.py`、`exam_service.py`、`quiz_submission.py`、`queue_builder.py`、`concept_queue.py`；✅ 前端已扩展 `lib/question-types.ts` 并抽离统一 `QuestionInputRenderer`，重构 `quiz-view.tsx`、`bank-practice-runner.tsx` 与 `bank-practice-setup-dialog.tsx`。

**P4（✅ 已于 v0.16.0 完成）冲刺覆盖层（M2 / A2 / D3）**：✅ 配置走 `Course.metadata_` JSON（`exam_date` / `sprint_window_days` / `sprint: true`），✅ 只在队列排序生效，✅ `POST /api/courses/{id}/post-exam-reset` 考后解除冲刺与双轨平滑重排已上线。
> 配置放 JSON 不放列：`app_auto_create_tables` 只跑 `create_all`，**不会 ALTER 已存在的表**；加列会让已有安装缺列报错。

**P5（✅ 已于 v0.26.0 完成）本地代码练习插件**：✅ 服务端零执行用户代码，零 SQLite schema 变更；✅ 新增 `services/practice/problem_codes.py`、`POST /api/quiz/problems/{id}/code`（懒生成 `CD-XXXXXX` 存于 `problem_metadata["problem_code"]`）与 `GET /api/quiz/resolve?code=...`（严格白名单不泄题、支持 `ot_dev_` 长期设备令牌）；✅ `POST /api/quiz/submit` 并置判分：带 `execution_evidence` 时零 LLM 确定性判分（`judge_mode="local_execution"`）并支持 `problem_version`/`content_hash` 漂移检测，不带时回退既有 LLM 判分；✅ 新增零依赖本地 CLI `tools/otp_cli/otp.py`（`pair`/`do`/`submit`）；✅ 前端 `QuizView` 编程题新增「获取/复制题号（`otp do <CODE>`）」与可折叠「粘贴本地测试结果（可选）」兜底回填入口。设计见 `docs/design/CODE-PRACTICE-PLUGIN.md`。

**P6（✅ 已于 v0.24.0 完成）输入扩展（M6 / D10）**：✅ Excel `.xlsx`（`openpyxl` MIT，复用表头别名与独立选项列，零 LLM）；✅ Anki `.apkg` 100% 手写解析（`zipfile` + `sqlite3` + `zstandard` BSD-3-Clause，支持 `collection.anki21b`/Basic/Cloze，支持导入题库与 `POST /api/flashcards/import-apkg` 一键导入闪卡）；✅ 图片（`.png/.jpg/.jpeg/.webp`）Pillow 归一化 + 多模态 VLM 直读提题（补齐 `LiteLLMClient` 视觉通道、非视觉模型 400 自动恢复 `mark_healthy()` 防误熔断）。

**P7（✅ 已于 v0.25.0 完成）掌握度口径 + 出题约束（M5 / M7 / D11）**：✅ 统一 `has_progress_evidence` 判定，课程进度/全局总览/趋势/周报无作答证据一律返回 `null`（绝不写 `0`），前端 8 处消费点（含 `WeeklyStatsSection`、`courseSummaryLine`、`progress-view.tsx` 缩放修复）安全显示 `—`；✅ `services/parser/quiz.py` 注入不超纲/覆盖率自检/不照本宣科硬约束与 `calculation` 支持，4 处出题/修复调用统一透传 `temperature=0.0`；✅ `extract_quiz` / `save_generated_quiz` 落库前离线对照 `CourseContentTree` 自检写入 `note_coverage` 并对低重叠题输出 `course_content_self_check` 告警。

**P8（✅ 已于 v0.27.0 完成）中文化（M8）**：✅ `en.json` / `zh.json` 达 **2044/2044** 零缺失，默认语言切换中文；✅ 清理全局壳层/toast、首页、`/analytics`、错题本、模拟考、遗忘预测、认知误区、搜索弹窗与课程子页壳硬编码英文并统一术语（「模板」「可检索性」「闪卡」「服务商 / API Key」）；✅ 顺手修复实机验收发现的 `useAuthRole` 访客水合报错（#418）与题库练习模式 `BankPracticeRunner` 接入 `LocalCodingToolbar`。

**多用户三期演进（决策已锁定，见 `docs/decisions/DECISIONS-2026-12-22.md`）**：
- **Milestone 1（✅ 已于 `v0.41.0` 完成）**：题库页完整批量管理（顶栏全课智能匹配章节、未归属章节筛选、选中 5 项批量管理与分片容错）+ 台账文档同步与多用户决策沉淀。
- **Milestone 2（⏳ 待开工，`v0.42.0`）**：多用户核心底座 —— 显式 `users.role` 与多管理员防锁死守卫、三档可配注册（默认 `invite_only` 邀请码）、管理员用户管理与改密、课程三档可见性（`private` / `internal_public` / `guest_public`）、公开课实时同步与独立云端学习进度（含新增用户级闪卡 FSRS 表与公开课个人私有章节笔记）。
- **Milestone 3（⏳ 待开工，`v0.43.0`）**：个人加密 BYOK（LLM + MinerU）、管理员按用户授权共享默认 AI 开关、`contextvars` 集中采集 LLM 调用至 `usage_events`（区分 `personal` / `shared`）与管理员分人用量看板。

**部署债**：已迁到 `docs/ops/DEPLOY.md` §0.1（线上版本、进程托管、发版顺序、欠账清单）。

## 6. 已知坑清单（M10）

| ID | 状态 | 问题 | 修法 |
|---|---|---|---|
| M10-1 | ✅ | `content_node_id` 为 NULL → 所有题共用一条 FSRS | `problem_srs` 按 `problem_id` 独立 |
| M10-2 | ✅ | 无题目级 FSRS | D12：自建 `problem_srs` |
| M10-3 | ✅ | 三条轨道无法统一聚合 | `/api/today` 读题目轨与卡片轨；`learning_progress` 仍只是概念级信号，不进队列 |
| M10-4 | ⏳ | `esbuild` / `unrs-resolver` 的 postinstall 被 npm 11 `allowScripts` 挡 | dev 可用（Turbopack）；**`next build` 前必须补** |
| M10-5 | 📝 | `/courses` `/dashboard` `/review` 均 404 | 真实路由：`/`、`/course/[id]`、`/course/[id]/practice`、`/analytics`、`/new`、`/settings`、`/onboarding`、`/setup` |
| M10-6 | 📝 | 宝塔环境的 npm cache 指向 root 拥有的目录 | `export npm_config_cache=<repo>/.npm-cache` |
| M10-7 | ⚠️ | `next dev` 默认绑 `0.0.0.0` | 必须加 `--hostname 127.0.0.1`，否则安全组一放通就裸奔公网 |
| M10-8 | 🔁 | 沙箱里 `nohup &` 会被 `--die-with-parent` 杀 | 用托管后台任务 / tmux / systemd |
| M10-9 | 📝 | 数据库不在仓库里，在 `~/.opentutor/data.db` | **备份必须单独覆盖这个路径** |
| M10-10 | ✅ | 无 LLM 时错题分类降级未捕获 `LLMConfigurationError` 导致 503 | 已于 `v0.26.0` 在 `quiz_submission.py` 捕获降级，不再阻断提交 |
| M10-11 | ✅ | `free_response` 被上游硬拒（`4530cb1`） | 已于 P2/P3 收口：计算题走 `calculation` 结构化判分，`free_response` 走自测看解析（§3.3） |
| M10-12 | 🐞 | `services/agent/agents/prompts.py` 的 `read_text()` 没写 `encoding`，Windows 按 GBK 解码炸（4 个测试红） | 改成 `read_text(encoding="utf-8")`；会动上游文件，暂时**只记不修**，Linux 无影响 |
| M10-13 | ✅ | `demo_course.py` 播种用 `asset_type="flashcard"`（单数），9 处读取全用复数 → demo 卡片对所有接口不可见 | 改成复数；`/api/today` 同时接受两种拼写兼容旧数据 |
| M10-14 | ✅ | **构建期依赖 Google Fonts**：`next/font/google` 拉 `Space_Grotesk`，`next build` 硬失败（`EAI_AGAIN`），`next dev` 只是宽限 | 删掉 `next/font/google`；`globals.css` 把 `var(--font-space-grotesk)` 换成字面量（**第二处不能漏**，未定义变量会让整条声明失效） |
| M10-15 | ✅ | **文件上传 500**：`settings.upload_dir` 默认 `./uploads` 在仓库内，发版 `chown -R dsh:dsh` 后 API（`www`）无权限写 | 上传目录搬出仓库：`UPLOAD_DIR=/home/www/.opentutor/uploads`。**以后任何「进程要写的路径」都不许放在仓库里** |

## 7. 环境与运行

### 7.1 本机（Windows）—— 后端已验证可跑

```powershell
# Python 必须是 3.12：tiktoken==0.7.0 没有 3.14 的 wheel
uv python install 3.12; cd apps\api; uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-core.txt --index-url https://mirrors.tencent.com/pypi/simple
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
# 前端：cd apps\web && npm run dev -- --hostname 127.0.0.1   （脚本自带 --port 3001）
```

### 7.2 服务器

**当前形态见 `docs/ops/DEPLOY.md` §0.0 / §3.2**（宝塔托管、`www` 运行、8008/3003、`/root/opentutor-restart.sh`）。
早先记的 8000/3001 + 源码直跑是 2026-12-07 的形态，**已废弃**；`docker-compose.prod.yml` 声明 5G 而机器只有 3.6G，本 fork 从不走 compose。

### 7.3 数据与备份

数据库 `~/.opentutor/data.db`（**不在仓库里**）。备份必须同时覆盖：代码（已在 GitHub）+ 这个库文件（数据**只有这一份**）。

### 7.4 监听地址（规则保留）

`next dev` / `next start` 默认都绑 `0.0.0.0` → 必须 `--hostname 127.0.0.1`，由 nginx 反代；重启时**必须带上**，否则会悄悄退回裸奔状态。

### 7.5 GitHub 不通时怎么发版

```bash
# 本地
git bundle create /tmp/x.bundle main --not <服务器当前 HEAD>
# 服务器（文件用 Remote Host 上传到 /home/dsh/x.bundle）
git fetch /home/dsh/x.bundle main && git merge --ff-only FETCH_HEAD && rm -f /home/dsh/x.bundle
```

bundle 自带前置校验（`git bundle verify` 会告诉你需要哪个 commit），比 zip 一层目录靠谱得多。

## 8. 验证剧本（改完任何东西都跑一遍）

### 8.1 题目级调度是否还活着

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/health   # 期望 200
# 对两道**不同**的题各提交一次答题，然后：
python3 -c "import sqlite3,os;c=sqlite3.connect(os.path.expanduser('~/.opentutor/data.db'));print(c.execute('select count(*) from problem_srs').fetchone());print(list(c.execute('select problem_id,fsrs_state,fsrs_reps from problem_srs')));print(c.execute('select count(*) from learning_progress').fetchone())"
```

**通过标准**：两道题 → `problem_srs` **2 行**、`problem_id` 不同、`fsrs_state` 各自独立；`learning_progress` 仍是 1 行（NULL 节点）。
**失败信号**：只有 1 行 → `problem_id` 没传下去，查 `quiz_submission.py`。

### 8.2 上游行为没被破坏

`learning_progress` 行数应与改动前一致（无节点时恒为 1 行/课程），`MasterySnapshot` 继续增长。

### 8.3 今日队列是否真的读到了那张表

```bash
curl -s http://127.0.0.1:8000/api/today | python3 -m json.tool | head -30
```

- `counts.due` == `problem_srs` 里 `next_review_at <= now` 的行数
- `counts.cards_due` + `counts.cards_held_back` == 所有 batch 里「没有 fsrs 或 fsrs.due <= now」的卡片数
- 每条 `kind == "problem"` 的 `problem_id` 都能在 `problem_srs` 里查到；`cards_implemented` 是 `true`，`cards` 每项都有 `batch_id` + `card_index`
- 库里 0 行时 → `due: []`、`est_minutes: 0`、`by_course: []`，返回 200 而不是报错

**冲刺覆盖层**（可选）：给课程 `metadata` 加 `{"exam_date": "<今天+3天>"}` 再请求一次 —— `sprint.active=true`、
该课条目整体排到队首、**`problem_srs` 一行都不应变化**（D3 硬性要求，有测试）。

**前端**：打开 `http://127.0.0.1:3001/`，第一屏应有 "Today's review / 今日复习" 卡且 `counts` 与 curl 一致；题目行跳 `?tab=quiz`，卡片行跳 `?tab=flashcards`。

> 别被 PowerShell 骗了：`Invoke-RestMethod | ConvertTo-Json` 会把 ISO 字符串解析成 DateTime 再按本地时区重序列化，
> 看起来像 API 返回了 `+08:00`。要核对时间就用 `(Invoke-WebRequest).Content` 看原始字符串。

## 9. 禁止事项（血泪清单）

| 禁止 | 原因 |
|---|---|
| ❌ 引入 GPL / AGPL / SSPL 依赖，哪怕一个文件 | Git 历史里有了就撤不回来，整仓被迫传染 |
| ❌ 改 `services/spaced_repetition/fsrs.py` 的公式 | 那是 FSRS 4.5 的标准实现，改了就失去可比性 |
| ❌ 用 `fsrs.py` 之外的「简化间隔算法」 | 两套算法必然打架，见 D3 |
| ❌ `git reset --hard upstream/main` | 静默丢掉 `dab833d` 及后续改动 |
| ❌ 把 `next dev` 绑 `0.0.0.0` | 安全组一放通即裸奔 |
| ❌ 把 API key / token 提交进仓库 | `.env` 在 `.gitignore` 里，别绕过它 |
| ❌ 掌握度写 0 表示「不知道」 | 会污染时间序列，必须 `null` |
| ❌ 在 `quiz-view.tsx` 或 `bank-practice-runner.tsx` 上叠硬编码题型 `else if` | 统一走 P3 题型注册表（`question_types/` 与 `QuestionInputRenderer`） |

## 10. 上游可信度提示

别把这个仓库当成「1092 文件 + 全套 CI」的成熟项目：`zijinz456` 210 提交、**`claude`（GitHub bot）65 提交（约 21%）**、
`tongshu2023` 14；197 星、10+ fork、**零二次开发**（全是未改动的镜像）。现象是**覆盖率高于可用性** —— 大量「看起来实现了、实际跑不通」的模块。

→ **任何功能先跑再做，不要读 README 下结论**（`/courses` `/dashboard` `/review` 就是这么发现 404 的）。
→ 已抓到两个「看起来能用其实是坏的」：`demo_course.py` 的 `asset_type` 单复数（M10-13）、`prompts.py` 的 `read_text()` 缺 encoding（M10-12）。**这类问题还有更多，别信代码形状。**
