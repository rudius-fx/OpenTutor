# HANDOFF 历史档案（2026-12）

> 这是从 `docs/handoff/HANDOFF.md` 拆出来的**历史部分**：状态快照、逐提交证据、已完成模块的细节。
> **平常不用读。** 只在追查「这件事当时是怎么做的 / 为什么这么做」时翻。
>
> 现状看 [../handoff/HANDOFF.md](../handoff/HANDOFF.md)；部署看 [../ops/DEPLOY.md](../ops/DEPLOY.md)；
> 规则 vs LLM 边界看 [../design/rule-vs-llm-boundary.md](../design/rule-vs-llm-boundary.md)。
> 拆分时间 2026-12-11，内容未改写（除小节标题重新编号）。

---

## A. 状态快照（`v0.5.0` → `v0.9.3`，最后更新 2026-12-10）

> **最新状态快照（2026-12-10，`v0.9.3` 测验/闪卡统一 Markdown + 重复选项校验 + 判分反馈 + 跨章节作答流转）**：
> - **已完成 `v0.9.3`（练习与闪卡渲染/判分/状态流转综合打磨）**：
>   1. **后端多行代码块保留、重复选项独立校验与判分反馈透传**：`annotation.py` 新增 `_clean_multiline` 保留题干/解析/编程答案多行围栏换行，新增 `mc`/`select_all` 独立重复选项强校验（剥离外层对称反引号+折叠空白，严守区分 `;`/`,` 与大小写）；修复 `grading.py` 读取 `text_grader` `feedback` 字段 bug，经 `AnswerResponse.grading_feedback` 全链路透传至前端。
>   2. **测验与闪卡全链路 Markdown 渲染 + 裸代码等宽兜底**：升级 `MarkdownRenderer`（模块级插件常量、`rehypeKatex strict:false`、修复 `pre`/`code`/`MermaidBlock` 嵌套、`inline` 全标签安全降级、`compact` 保留软换行、`disableLinks`）；新增 `lib/markdown/code-detect.ts` 自动识别裸代码选项与易误吞符号（如 `> 0`、`a*b + c*d`），`QuizOptions`/`QuizView`/`QuizResult`/`TodaySessionRunner`/`FlashcardCard` 全部接入；修复 `QuizResult` 把长简答/代码参考答案塞进红色徽章并强转大写的问题；`FlashcardCard` 改为 CSS Grid 3D 叠放 + 内层独立滚动 + `useSwipeGesture` 轴向锁（不裁切顶部、看代码块不误触评分）。
>   3. **跨子/父章节与今日队列作答状态流转**：`use-quiz-persistence.ts` 增加课程级共享作答存储 `opentutor_quiz_answers_<courseId>`，`use-quiz-session.ts` 按当前章节题目列表投影已作答状态（编辑/删除同步跨章节解锁），`TodaySessionRunner` 答题后同步写入共享状态，彻底修复子章节做完题回到父章节状态丢失。
> - **已完成 `v0.9.2`（题目、闪卡与 AI 笔记「举一反三 + 勘误避坑 + 紧邻延伸」）**：
>   1. **AI 笔记增强重构**（`services/parser/notes.py`、`auto_generation/notes.py`）：抽离 `build_notes_system_prompt(note_format, visual_preference)`，移除 `Do NOT add information` 禁令，升级为「通用原理抽象 + 全新场景举一反三 + 易错点与勘误 + 同一主题 `[延伸]` 紧邻延伸（<=30%）」，`summary` 采用紧凑版、`visual_preference="none"` 不强插 Mermaid、所有 `mindmap`/`graph TD` 节点禁代码与符号；后台自动生成单节点超时由 20s 提至 45s。
>   2. **闪卡与出题反照搬迁移**（`services/spaced_repetition/flashcards.py`、`services/parser/quiz.py`、`services/agent/agents/prompts.py`）：强制把原笔记示例视作载体而非考点本身，禁止照搬原文变量名/例题，改用全新等价场景考理解、排错与陷阱，并温和纠偏原笔记笔误；强制 `source_node_ref`、`knowledge_points[0]` 与 `core_concept` 锚定原笔记主题防章节归属失配；对齐 `validate_question_payload`（禁 `free_response`、单题型 <=60%、明确 `difficulty_layer` ↔ `bloom_level`）；扩充 `_QUIZ_RE` 兼容中文出题/闪卡触发词，并同步对齐 `_MODE_*` 与 `_REPAIR_PROMPT`/`_BATCH_REPAIR_PROMPT`。
>   3. **前端长生成接口防重试放大**（`apps/web/src/lib/api/courses.ts`、`practice.ts`）：`restructureNotes`、`extractQuiz`、`generateFlashcards`、`saveGeneratedQuiz`、`saveGeneratedFlashcards` 统一改为 `apiFetch(..., { timeoutMs: 120_000 })` 单次长超时，彻底杜绝 30s 超时触发最多 5 次非幂等重试落库。
> - **已完成 `v0.9.1`（出题与导入一次性批量生成答案和解析）**：
>   1. **共享批量答案/解析引擎**：`services/practice/explanation_service.py` 新增 `batch_complete_solutions`（每批 10 题、最多 3 并发、并发前 `MockLLMClient` 短路、按题型强校验答案且保留 `0`/`False` 与数值校验、严格绝不覆写原文自带答案/解析）与两阶段无锁 `complete_course_missing_solutions`（默认单次上限 100 题 + `remaining_missing`，0 缺漏 0 调用）；`annotation.py` 公开共享 `normalize_select_all_answer`、修复多选答案截断、白名单透传 `answer_source`/`explanation_source` 与 `knowledge_points`；`problem_repo.py` 编辑答案时对称维护 `answer_source`。
>   2. **AI 出题一次性输出 + 单次批量修复**：强化 `EXTRACTION_PROMPT` / `_QUIZ_INSTRUCTIONS` 一次生成 `correct_answer`/`explanation`/`knowledge_points`；`_prepare_question_batch` 将逐题循环修复重构为单次 `_repair_questions_batch`；`save_generated_quiz` 对缺漏项做 1 次批量补齐而非静默丢弃。
>   3. **导入与存量题库批量补全**：`importer.py` 修复无答案填空题（`fill_blank`）误判，新增 `auto_complete_solutions=True`（预览标注「待补答案/待补解析」不调补全 LLM，确认导入无写锁阶段先批量补全再做客观题复检、笔记覆盖与章节归属）；新增 `POST /api/quiz/{course_id}/batch-complete-solutions` 与前端题库工具栏「补全答案/解析」按钮、导入全失败保留输入保护及双语 i18n（1428/1428）。
> - **已完成 `v0.9.0`（阶段 2B 防雪崩复习调度 + `routers/today.py` 解耦）**：抽离 `services/review/queue_builder.py` 实现 7 步只读防雪崩队列（跳过已暂停/超纲、同考点折叠优先错题/原题、跨课 2:1 配额、每日时间预算裁剪）；新增 `services/practice/srs_actions.py` 与 `POST /api/quiz/problems/{id}/srs-action`（Easy/Suspend/Resume 退出阀）；抽离 `services/practice/grading.py` 统一答题与错题重做判分并回写 FSRS。
> - **已完成 `v0.8.4`（测验与闪卡动态章节归属与增量重算）**：新增 `services/content/chapter_assignment.py` 与 `POST /api/quiz/{course_id}/reconcile-chapters`，支持按知识点/内容动态归属最具体章节、章节变动时只重算受影响/未归属项，前端新增「未归属章节」筛选与一键「智能匹配章节」。
> - **已完成 `v0.8.3`（规则→LLM 混合止血）**：新增 `services/diagnosis/text_grader.py`，为 `fill_blank`/`short_answer`（非数值题）提供「精确快速路径 + LLM 语义等价判分」（兼容同义表述与括号备选答案如 `假（或 0）`，Mock/不可用时优雅降级不阻断离线作答）；移除 `services/ingestion/classification.py` 文件名正则中的裸 `test`，避免 `test*.md` 被误判为 `exam_schedule` 信息页；并在 `docs/design/rule-vs-llm-boundary.md` 完整沉淀全系统「规则匹配 vs LLM 边界决策清单」。
> - **已完成 `v0.8.2`（语义优先笔记覆盖核对）**：将导入题 ↔ 笔记覆盖核对升级为默认批量 LLM 语义核对（基于课程知识节点原文判断同义表述与代码示例覆盖，短编号 `N1..Nk` 防节点 ID 幻觉，附带一句简洁判定依据并在前端 `QuizCoverageBanner` 展示），离线无 LLM 时降级为词干 + 代码锚点共现增强匹配。
> - **已完成 `v0.8.1`（原题导入默认 LLM 切分修复）**：纯文本/文档原题导入改为默认优先 LLM 原样结构化切分（跳过章节大标题、分离同行答案与解析、规范化填空/编程题与学科考点词、支持超长文本分块、无 LLM 时自动降级加固规则解析器），前端导入弹窗默认开启 LLM 并在两步预览确认时直接复用结构化结果零二次调用；同步优化无标签覆盖核对的停用词与字面量过滤。
> - **已完成 `v0.8.0`（阶段 2A 垂直切片 + L2 热点 3 & 热点 4 顺手解耦）**：
>   1. **题源分级与每题一次持久化解析**：新增 `services/practice/source_policy.py`（`imported` 1.5x vs `ai_generated` 1.0x，兼容历史 `source` 值）与 `services/practice/explanation_service.py`；`POST /api/quiz/submit` 主事务先 `commit` 释放 SQLite 写锁，无解析时以 12s 短超时调用真实 LLM（严禁 `MockLLMClient` 污染缓存）生成一次并独立短事务回写 `PracticeProblem`/`PracticeResult`/`WrongAnswer`；新增按需补全端点 `POST /api/quiz/problems/{id}/explanation`。
>   2. **安全轻量原题导入 + Obsidian 同步保护**：新增 `services/practice/importer.py` 与 `routers/quiz_import.py`（`POST /api/quiz/import`、`POST /api/quiz/import-file`），支持结构化 `items` / `JSON` / `CSV`（含 UTF-8 BOM 与中文表头）/ 编号文本与 `.docx`/`.pdf` 内存安全提取（10MB 流式截断、magic bytes、`.docx` zip-bomb 防护、`pypdf` 页数上限，两步 `dry_run` 预览确认，库内+批内双去重，写入 `source="imported"` / `locked=True`）；修复 `services/ingestion/dispatch.py::replace_markdown_content_nodes`，开启 `archive_old_problems=True` 时自动保护 `imported`/`locked` 原题不归档并按唯一标题回挂。
>   3. **导入原题 ↔ 笔记覆盖核对（超纲 / 漏记闭环）**：新增 `services/practice/note_coverage.py`（排除考纲/日程 `INFO_CATEGORIES`，离线确定性匹配课程知识笔记）与 `PATCH /api/quiz/problems/{id}/coverage`（一键标「超纲」/「漏记」/「已覆盖」）、`POST /api/quiz/{course_id}/check-note-coverage`（补写笔记后批量复检并保留人工超纲裁决）；`GET /api/quiz/{course_id}` 支持 `source`（SQL 下推）与 `coverage_status`（排序过滤后切片防分页截断）。
>   4. **前端 L2 热点 3/4 同步拆解**：新建 `components/shell/course-subpage-shell.tsx` 合并 6 个 `/course/[id]/*` 子页并修复切课串课隐患；`QuizView` 抽离 `use-quiz-session.ts`、`quiz-import-dialog.tsx`、`quiz-coverage-banner.tsx`，接入常驻题源/覆盖筛选条、导入两步预览、`free_response` 按需查看参考答案与持久化解析生成；同步 `npm run gen:api` 与双语 i18n（1388/1388）。
> - **已完成 `v0.7.1`（L1 外科断环，为进入阶段 2 扫清前后端最大结构环）**：
>   1. **前端循环依赖清零（25 文件 / 10 包 → 0 环）**：将 `lib/block-system/registry.ts` 中 12 个 `React.lazy(() => import("@/components/blocks/blocks/*"))` 拆离至 `components/blocks/block-components.ts`，`registry.ts` 回归纯元数据；`block-wrapper.tsx` 从 `block-components.ts` 读取渲染器。`eslint.config.mjs` 新增 `opentutor/block-system-boundary` 零豁免守卫（含动态 `import()` 拦截）与 2 条自测。
>   2. **后端消除 `database ↔ models` 28 文件环（80 → 52 文件环）**：移除 `apps/api/database.py` 内反向 `import models`，将显式模型注册下沉到 `services/sqlite_migrations.py`、`services/app_lifecycle.py` 和 `tests/conftest.py`，清理空目录残存文件 `services/onboarding/__init__.py`，并在 `tests/test_architecture_guards.py` 增加 `test_database_does_not_import_models` AST 防复发守卫。
>   3. **阶段 2 剩余 2 个 L2 热点策略**：2B（`v0.9.0` 防雪崩复习调度）顺手拆 `routers/today.py`；2C（`v0.10.0` VLM 手写步骤判分）顺手拆 `problem_repo`/`quiz_submission` 判分策略。
> - **已完成 `v0.7.0`（进入阶段 2 前的架构地基加固）**：
>   1. **后端 Practice / Flashcard 统一领域层与子树公共收口**：新增 `services/spaced_repetition/flashcard_store.py`、`schemas/flashcards.py`、`services/practice/problem_repo.py`；`routers/flashcards.py`、`routers/today.py`、`services/export/anki_export.py`、`routers/quiz_submission.py`、`routers/export.py` 全部改走统一领域入口；`services/content/subtree.py` 收口 `resolve_allowed_node_ids` 与 `select_subtree_content_nodes`，清理死代码 `_datetime_serializer` 与跨包私有函数导入。
>   2. **前端底层解耦 + 全量响应式 i18n + 机械架构守卫**：切断 `lib/api/client.ts`（合并 `request`/`requestBlob` 重试循环、新增 `silent` 与 `setApiErrorNotifier`）和 `store/`（新增 `lib/ui-events.ts`、`lib/block-system/engagement.ts`）对 UI/Hooks 的逆向依赖；修齐 `components/blocks/`（4 个）与 `components/sections/`（9 个）全部 13 处静态 `t()` 调用；在 `apps/web/eslint.config.mjs` 落盘 3 组 0 豁免边界守卫（含动态 `import()` 拦截）及 `src/__tests__/architecture.test.ts` 自测；后端新增 `tests/test_architecture_guards.py` AST 双向棘轮守卫。
>   3. **OpenAPI → TypeScript 单一契约源**：新增离线环境隔离导出脚本 `scripts/export_openapi.py` 与前端 `npm run gen:api`（`openapi-typescript` 生成 `apps/web/src/lib/api/schema.d.ts`），并在 `lib/api/practice.ts` 接入闪卡管理端点契约作为首个消费示范。
> - **已完成 Step 0 & 阶段 1 & `v0.5.0`–`v0.6.1`**：每日宝塔原生 `sqlite3 .backup` 备份（`id=3`）+ `APP_AUTO_SEED_DEMO=false`；Obsidian 同步闭环 + 设备配对令牌 + 今日队列原地连刷；`v0.5.0` 全量 5 项 P0 止血与 4 项 P1 减负；`v0.6.0`/`v0.6.1` 方案 A 三栏独立滚动章节工作台 + 测验/闪卡章节子树作用域与单条编辑/软删/批量归档全链路闭环。
> - **路线图校准（2026-12-09 与用户确认）**：
>   - 先在 **PC 端**跑通完整闭环（手机端未来走独立 App，暂不投入移动端适配）；
>   - **阶段 2 剩余切片**：**2C（`v0.10.0`）** 手写解题图 VLM 逐条步骤判分 + 出题不超纲/覆盖率自检（并顺手拆 `problem_repo`/`quiz_submission` 判分策略）；
>   - **阶段 3**：本地代码练习插件（题码 + CLI + 并置判分，复用 M2 设备令牌）。
> - **最新测试基线**：前端 **56 files / 365 passed**（含架构守卫自测 10/10）、`madge --circular` **0 循环**、`tsc` 0、`eslint` 0、`check-i18n` 0 缺失（1430/1430）、`npm run gen:api` 与 `next build` 通过；后端全量 **1499 passed, 10 skipped**（含 `tests/test_generation_transfer_prompts.py` 20/20、`tests/test_batch_solutions.py` 7/7、`tests/test_architecture_guards.py` 5/5，仅既有 3 条 Windows DNS 环境失败，0 回归）。

---

## B. 历史状态快照（2026-12-07 18:40）

---

> **历史状态快照**：2026-12-07 18:40 (UTC+8)
> **分支**：`main` @ `10922af`（已推送到 `origin`）
>
> **这次更新做了什么**（在 12-07 上午那版之上）：
> 1. **卡片并入队列** —— `/api/today` 现在同时读 `problem_srs` 表和 `generated_assets` 里的卡片
>    FSRS（`cards_implemented: true`），新卡有每日上限；顺手修了 demo 播种用 `"flashcard"` 单数、
>    而九个读取处全用 `"flashcards"` 复数导致 demo 卡片对所有接口都不可见的 bug。
> 2. **冲刺覆盖层（D3）** —— 课程 `metadata` 里有 `exam_date` 且在窗口内，该课到期的条目整体提到队首。
>    **只改排序，不动任何存储的间隔**，有测试断言 `problem_srs` 在生成队列前后逐字节相同。
>
> **部署状态**：服务器已对齐 `52573b0`；`api_health=200`、`web_home=200`、`/api/today=200`、
> `cards_implemented: true`、**3001 只绑 `127.0.0.1`**。GitHub 出网当天断过两次，都是靠 `git bundle`
> 离线传过去的，做法见 `docs/handoff/HANDOFF.md` §7.5。
>
> **测试基线（重要，先看这个再跑 pytest）**：全量 `pytest tests -q --no-cov` =
> **5 failed, 1342 passed, 10 skipped**（这是 12-07 上午的基线，改动前就存在，已用干净 worktree 在
> `20fbb86` 上复现同一批）。现在新增了 42 条队列/冲刺测试，总数会变，但**失败的仍应只有那 5 个**。

---

## C. 题目级 FSRS 第一刀的实测证据（2026-12-05）

原 `HANDOFF.md` §4.3。结论已进正文 §4；这里是当时的实测数据与部署侧记录。

### 实测数据（本机真实 HTTP 提交，非单元测试）

| 提交 | `problem_srs` 结果 |
|---|---|
| 题① | `learning, reps=1, stability=0.4, difficulty=4.93, next_review=2026-12-05` |
| 题② | `relearning, reps=2, difficulty=5.85` |
| 题③ | `learning, reps=1, stability=0.4` |
| 题④ | `learning, reps=1, stability=0.4` |

**4 道题 → 4 行独立记录，`matched=4`。** 同时 `learning_progress` 仍只有 1 行（`content_node_id=NULL`）—— 上游行为未被破坏。

**部署侧**：服务器已对齐 `dab833d`，`problem_srs` 表已自动创建（表总数 34 → 35，15 列 + 2 索引），`/api/health` = 200。

---

## D. 登录页后端端点表与四个坑（阶段 B/C，2026-12-07 完成）

原 `HANDOFF.md` §4.7。三个必需 env 已进 `docs/ops/DEPLOY.md` §7.1，正文 §4.4 只留「四个会复发的坑」。


**后端（`routers/auth.py`）**

| 端点 | 行为 |
|---|---|
| `GET /api/auth/status` | 无鉴权：`{auth_enabled, has_accounts, needs_bootstrap}`，不含任何账号信息 |
| `GET /api/auth/me` | 走 `get_current_user`，返回 `{id, email, name}`，设置页用它显示邮箱 |
| `POST /api/auth/register` | 三个落点：无用户→插入；恰好 1 个无密码用户→**收养**（条件 UPDATE + rowcount 守卫）；已有密码用户→403 `registration_closed`。>1 个无密码行→500 并给出排查 SQL，绝不猜 |
| `POST /api/auth/login` / `refresh` | email 先 `strip().lower()`，查询用 `lower()` 兜住历史脏数据 |

`auth` router 现在**无条件挂载**（`services/router_registry.py`）：`AUTH_ENABLED=false` 时三个 token 端点返回
**503** 而不是 404 —— 旧行为把"功能存在但关着"伪装成"没有这个路由"。

**前端**

- `lib/auth-session.ts`：会话读写 + 刷新 + 跳转。**refresh token 单独存
  `opentutor_refresh_token`**，不能进 `lib/auth.ts` 的那 8 个 key —— 那个函数按顺序取第一个非空值，
  放进去会把 access token 顶掉。刷新是单飞（6 个请求只换 1 次 token）。
- `lib/api/fetch.ts`：**唯一**发 API 请求的地方。每次尝试都重建 header（旧 `request()` 在循环外建，
  重试必然带死 token）；401 → 刷新一次 → 重试一次；403 `csrf_error` → **先删 cookie 再 GET**
  （`middleware/csrf.py:139` 只在无 cookie 时才发新值）→ 重试一次。两种恢复各最多一次。
- `/login`：判定顺序即正确性 —— ① 鉴权关 → 回首页 ② 无主（含待认领）→ 创建表单 ③ 有主 → 登录表单
  ④ 读不到 status → 退化成登录表单。`next` 只接受同源路径。
- 设置页 `AccountSection`：显示邮箱 + 退出（`clearTokens()` + 硬跳 `/login`），无账号时整段不渲染。

**部署前必须改的三个 env**（缺一不可，否则进程起不来）：

```
AUTH_ENABLED=true
JWT_SECRET_KEY=<>=32 字符，随机>
ENCRYPTION_KEY=<Fernet key>    # 只要 ENVIRONMENT 不是 development 就必须有
```

**开鉴权后的第一件事**：打开 `/login` 创建账号。这一下会**收养**线上那个 `Local User`
（id 不变、课程全部保留），而不是新建第二个用户。之后注册立即关闭。

**踩过的坑（都会复发）**：

1. `lib/auth.ts` 按固定顺序取第一个非空 token key —— 新增 token 存储时别碰那 8 个 key。
2. 重试循环里复用循环外构建的 header = 用旧 token 重试。
3. CSRF 恢复必须"先删 cookie，再发一次 GET"，光重试拿不到新 cookie。
4. 测试里给 `useRouter` 每个 render 返回新对象，会让 `[router]` 依赖的 effect 反复重跑，
   把 mock 的响应序列吃乱 —— 返回**稳定对象**。
