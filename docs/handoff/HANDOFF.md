# HANDOFF — 自用学习系统（OpenTutor fork）当前进度与交接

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
> - **已完成 `v0.8.3`（规则→LLM 混合止血）**：新增 `services/diagnosis/text_grader.py`，为 `fill_blank`/`short_answer`（非数值题）提供「精确快速路径 + LLM 语义等价判分」（兼容同义表述与括号备选答案如 `假（或 0）`，Mock/不可用时优雅降级不阻断离线作答）；移除 `services/ingestion/classification.py` 文件名正则中的裸 `test`，避免 `test*.md` 被误判为 `exam_schedule` 信息页；在本文 §12 完整沉淀全系统「规则匹配 vs LLM 边界决策清单」。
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
> 离线传过去的，做法见 §7.5。
>
> **测试基线（重要，先看这个再跑 pytest）**：全量 `pytest tests -q --no-cov` =
> **5 failed, 1342 passed, 10 skipped**（这是 12-07 上午的基线，改动前就存在，已用干净 worktree 在
> `20fbb86` 上复现同一批）。现在新增了 42 条队列/冲刺测试，总数会变，但**失败的仍应只有那 5 个**。
> **本文写给谁**：接手这个仓库的下一个人 / 下一个 AI。
> **阅读顺序**：本文 → `docs/archive/PRD.md`（上游原意）→ `apps/api/services/progress/tracker.py`（第一刀改动所在）

---

## 0. 一句话现状

**地基打完了，第一层不仅用起来了，还能按考试日期调优先级。**

```
能跑通：上传/导入 → 出题 → 答题 → FSRS 排期 → 统计 → **今日队列（首页第一屏）**
已修好：题目级 FSRS（problem_srs），4 道题 = 4 条独立记忆状态
已接通：GET /api/today 读两条轨道（表 + JSON）→ 一个合并队列；冲刺窗口内按考试日期重排
还没做：题型注册表、结构化判分、practice-loop 回填、中文化收尾、部署长驻
```

---

## 1. 仓库关系（先搞清楚，否则一定推错地方）

| 远端 | 地址 | 用途 |
|---|---|---|
| `origin` | `github.com/rudius-fx/OpenTutor` | **我自己的 fork**。所有改动只进这里。 |
| `upstream` | `github.com/zijinz456/OpenTutor` | 上游。只读、只拉、不推。 |

**铁律：**

- 拉更新只从 `upstream`，推送只到 `origin`。
- 永远不要 `git reset --hard upstream/main` —— 会静默丢掉 `dab833d`（以及后续所有改动）。
- 合并上游时用 `git merge upstream/main`，冲突优先保留本地 `problem_srs` 相关改动。

---

## 2. 决策纪要（D1–D12）

这一节是整轮讨论的结论沉淀。**改代码前先看这里**，避免重复推翻已经想清楚的事。

### 2.1 产品定位

| # | 决策点 | 结论 | 为什么 |
|---|---|---|---|
| D1 | 定位 | 通用学习系统：**长线与短线并存**，背记与计算通吃，**手机为主但不弱化电脑** | 自用科目是混合型，单一形态撑不住 |
| D2 | 基底 | fork OpenTutor（MIT，FastAPI + Next.js） | 唯一同时具备 FSRS + BKT + 知识图谱 + 题库 + AI 出题的开源项目 |
| D6 | 首页 | **今日队列**。原 block workspace 降级到课程详情页 | 手机第一屏只能有一个动作：「开始」 |
| D7 | 端 | 首版只做响应式 Web，**PWA / App 不做** | 先验证内容与调度，别在壳上烧时间 |

### 2.2 调度（最容易走错的地方）

| # | 决策点 | 结论 | 被否掉的方案 |
|---|---|---|---|
| D3 | 调度模型 | **单轨 FSRS + 冲刺覆盖层**。冲刺只做「队列筛选/排序」，**不改写间隔与历史** | ❌ 双轨（另建一套冲刺算法）：两套记忆状态必然打架 |
| D12 | FSRS 粒度 | **自建题目级 `problem_srs`**，与上游 `learning_progress`（知识点级）并行 | ❌ 接受知识点级：见 §3.1，实测会把不同题目串成一条记忆 |

**冲刺覆盖层的边界**（写代码时别越界）：
- 允许：调整今日队列的**入选与排序**（临考科目提前、保持率低于阈值提前）
- 禁止：改 `fsrs.py` 的公式、改历史 `next_review_at`、改 `stability`
- 考后必须能一键重排（`post-exam-reset`），否则冲刺期的高频复习会让保持率虚高

### 2.3 判分与题型

| # | 决策点 | 结论 | 备注 |
|---|---|---|---|
| D4 | 计算题 | 一期**纯 AI 判分**，不引 SymPy / go-judge | ⚠️ 见 §3.3：`free_response` 当前被硬拒，D4 的实现路径要先改 |
| D5 | 代码题 | OpenTutor 出题+排期+追踪，practice-loop 在本地做题，结果回填 | 见 §5 的 P5 |
| D11 | 掌握度 | 5 级离散 → 连续概率；**「无证据」写 `null`，绝不写 0** | 写 0 会污染 `MasterySnapshot` 时间序列 |

### 2.4 输入与记录

| # | 决策点 | 结论 |
|---|---|---|
| D8 | 回填 | CLI 脚本 + 配置文件（`baseUrl` + `token`，**不存密码**）；回填失败不阻塞归档 |
| D9 | 记录 | 文本 + 图片（VLM 直读）+ 链接；**语音不做** |
| D10 | 题库 | JSON/CSV + Word/PDF + Anki `.apkg` |

### 2.5 许可证（自用项目也值得守住）

- 最终仓库 = **MIT**：基底 MIT + 新增依赖仅 `openpyxl`（MIT）+ 所有 GPL/AGPL 项目**只读了设计、没抄代码**。
- **零件准入规则**：只接受 MIT / BSD-2 / BSD-3 / Apache-2.0 / ISC；**拒绝 GPL / AGPL / SSPL，包括「只引一个文件」**。
- 三个具体陷阱：抄 Anki（AGPL）的卡片模板、引 H5P core（GPL-3.0）、用 GPL 的 apkg 解析库。
  → 所以 **`.apkg` 解析必须手写**（`zipfile` + `sqlite3`，约 200 行）。

---

## 3. 四个必须先知道的架构事实

不先看这四条，接手后大概率写出「看起来对、结果是假的」的功能。

### 3.1 上游 FSRS 是「知识点级」，不是「题目级」

- `learning_progress` 唯一键 = `(user_id, course_id, content_node_id)`
- `practice_problems` **没有任何 FSRS 字段**
- 当 `content_node_id IS NULL`（导入题和 demo 题的默认值），所有题用 `IS NULL` 撞到**同一行**

**实测证据（修复前，demo 课 8 题，节点全 NULL）：**

| 动作 | `learning_progress` 行数 | 该行状态 |
|---|---|---|
| 题① 答错 | 1 | `reps=1, diff=4.93, stab=0.4, mastery=0.103` |
| 题① 答对 | 1 | `reps 1→2, state→review, mastery→0.536` |
| **题② 答错** | **1（同一行）** | `reps 2→3, state→relearning, mastery→0.489` |

两道完全不同的题共用一条记忆状态，互相污染。**这是阻断级缺陷，已经修好，见 §4。**

### 3.2 卡片走的是**第二套完全独立的 FSRS**，而且存在 JSON 里

`routers/flashcards.py` 把 FSRS 结果写回 `generated_assets.content.cards[i].fsrs`（**JSON 字段内部**），再经 `knowledge_points` 桥到 `concept_mastery`。

**后果：系统里有三条互不相通的复习轨道**

| 轨道 | 存储位置 | 怎么查 |
|---|---|---|
| 题目（新） | `problem_srs` 表 | SQL，带索引 |
| 知识点（上游） | `learning_progress` 表 | SQL |
| 卡片（上游） | `generated_assets.content` JSON | 需要遍历 JSON |

→ **「今日队列」必须同时聚合 SQL 和 JSON**，这是它比看起来麻烦的主要原因。

### 3.3 `free_response` 题型当前被硬拒

上游最近两个提交（`4530cb1` / `d1b6472`）主动**拒绝不支持的 free-response 判分**，并在判分失败时「保留不确定性」。

→ D4 说「计算题一期走 AI 判分」，但**走 `free_response` 这条路当前是堵死的**。要做之前必须先决定：
1. 新增一个题型（如 `calculation`）+ 自己的结构化判分器（推荐，见 §5 P2）
2. 还是恢复 `free_response` 的 AI 判分路径

### 3.4 LLM 配置是**进程级全局**，不支持多用户

`services/llm/local_config.py` 直接写 `apps/api/.env`（`set_key`）、改全局 `settings`、重置全局 `llm_router._registry`；
`routers/preferences_llm.py` 里连写四行 `_ = user  # for single-user setups`。

→ 目前是「**一台机器一个 API key**」。多用户 BYOK 需要新增 `user_llm_credential` 表 + `get_registry_for(user_id)`（§5 的 X1）。

---

## 4. 已完成的第一刀：题目级 FSRS

**提交**：`dab833d feat(fsrs): per-problem scheduling via problem_srs`（5 文件，+258 / −5）

| 文件 | 变化 |
|---|---|
| `apps/api/models/problem_srs.py` | **新增** 89 行，`ProblemSRS` 表 |
| `apps/api/alembic/versions/20261204_0027_add_problem_srs.py` | **新增** 85 行，`down_revision = "20261028_0026"` |
| `apps/api/models/__init__.py` | +2，注册模型 |
| `apps/api/services/progress/tracker.py` | +86 / −5，`_apply_fsrs_review` 改成双轨 |
| `apps/api/routers/quiz_submission.py` | +1，把 `problem_id` 传下去 |

### 4.1 表设计要点

```python
# apps/api/models/problem_srs.py
__tablename__ = "problem_srs"
UniqueConstraint("user_id", "problem_id")          # 一道题一条记忆状态
Index("ix_problem_srs_user_course_due", "user_id", "course_id", "next_review_at")  # 课程内到期
Index("ix_problem_srs_user_due", "user_id", "next_review_at")                      # 今日队列（跨课程）
```

- FSRS 字段命名与 `learning_progress` 对齐：`fsrs_difficulty / fsrs_stability / fsrs_reps / fsrs_lapses / fsrs_state`
- `course_id` 是**反范式冗余**，为的是让今日队列成为**单表扫描**，不用 join `practice_problems`
- `last_rating / total_reviews / total_correct` 是给分析用的，不参与调度

### 4.2 双轨写法（关键：**顺序**和**容错**）

后来又被拆成两个函数（`e242a06`），为的是**让上游函数保持原样**、方便合并 upstream：

```python
# tracker.py 里现在的样子
if problem_id is not None:
    await _apply_problem_fsrs_review(db, user_id, course_id, problem_id, is_correct)  # 本 fork 新增
_apply_fsrs_review(progress, is_correct)                                                # 上游原样（同步）
```

1. **先**写题目级 `problem_srs`（`problem_id is None` 时整段跳过）
2. **再**跑上游原有的知识点级 `learning_progress`（**一字未改**，签名也回到上游的样子）
3. 题目级那段包在 `try/except (SQLAlchemyError, ValueError, TypeError)` 里 —— **失败只记日志，不让答题主流程 500**

> 设计意图：这是一次「加表 + 加写」，**不是替换**。上游所有分析（mastery / BKT / gap）继续读 `learning_progress`。
> 回归风险已用测试证明：见 §5 T0 与 §4.5。

### 4.3 验证证据

**本机实测（真实 HTTP 提交，非单元测试）：**

| 提交 | `problem_srs` 结果 |
|---|---|
| 题① | `learning, reps=1, stability=0.4, difficulty=4.93, next_review=2026-12-05` |
| 题② | `relearning, reps=2, difficulty=5.85` |
| 题③ | `learning, reps=1, stability=0.4` |
| 题④ | `learning, reps=1, stability=0.4` |

**4 道题 → 4 行独立记录，`matched=4`。** 同时 `learning_progress` 仍只有 1 行（`content_node_id=NULL`）—— 上游行为未被破坏。

**部署侧**：服务器已对齐 `dab833d`，`problem_srs` 表已自动创建（表总数 34 → 35，15 列 + 2 索引），`/api/health` = 200。

### 4.4 一个容易踩的坑：迁移是摆设，建表靠 `create_all`

`config.py` 的 `app_auto_create_tables = True` → 启动时 `Base.metadata.create_all`。
上游的 Alembic 迁移**大多是 `pass` 空壳**。

→ 表「自动出现」是正常的，**不要以为迁移跑了**。
→ 但 `20261204_0027` 是**认真写过的**，生产环境若关掉 `app_auto_create_tables`，必须真的执行迁移。

### 4.5 读侧：`GET /api/today`（`98bc125` → `10922af`）

**为什么要有它**：`problem_srs` 之前是"只写不读"——每答一次题都更新它，但系统里没有任何代码把它
查出来，所以「今日该复习什么」根本无从显示。这个接口就是那张表的读侧；后来又把**卡片那条 JSON 轨道**
（§3.2）也并了进来。

```
GET /api/today?limit=200&course_id=<uuid>&ahead_hours=0&new_cards=20&sprint=true
→ {
    generated_at,
    counts: {due, overdue, upcoming,        # 题目（due/overdue/upcoming 只统计题目）
             cards_due, cards_new, cards_held_back,
             total_due},                     # 题目 + 卡片
    est_minutes,                             # 两条轨道合计
    due:      [ item, ... ],                 # 已到期，混合并排好序
    upcoming: [ item, ... ],                 # 只有 ahead_hours>0 时才非空
    cards:    [ {..原始卡片.., batch_id, card_index}, ... ],   # 可直接回投 /flashcards/review
    cards_implemented: true,
    sprint:   {enabled, active, courses: [{course_id, exam_date, days_to_exam, window_days}]},
    by_course: [{course_id, course_name, due, overdue, upcoming, cards_due, sprint, days_to_exam}]
  }
```

**item 有两种，用 `kind` 区分**（`"problem"` / `"card"`）：

| 字段 | 口径 |
|---|---|
| `kind` | `"problem"` 或 `"card"`。前端据此决定跳 quiz 还是 flashcards 标签页 |
| `due_at` | 统一叫 `due_at`（题目来自 `problem_srs.next_review_at`，卡片来自 JSON 里的 `fsrs.due`）。**注意：早期版本叫 `next_review_at`** |
| `overdue` | `now - due_at > 24h`（`OVERDUE_THRESHOLD`）。刚到期不算逾期 |
| `overdue_days` | 浮点天数，前端再格式化 |
| `accuracy` | `total_correct / total_reviews`；**0 次作答时是 `null`**，不是 0（D11）。卡片恒为 `null`（没有对错） |
| `new` | 仅卡片：**从没复习过**，没有任何排期。这类卡片受 `new_cards` 上限约束 |
| `est_seconds` | 按题型的粗估：`tf` 20s、`mc` 45s、`fill_blank` 60s、`short_answer` 120s、`free_response` 180s；卡片 25s |
| `fsrs_stability` / `fsrs_difficulty` | 出参时四舍五入过，否则会漏出 `5.849943999999999` 这种浮点噪声 |
| `sprint` / `days_to_exam` | 该条所属课程是否在冲刺窗口内 |

**排序**（`services/sprint.rank_key`）：
`(冲刺排名, 距考试天数, due_at, fsrs_stability, kind)` —— 冲刺中的课程整体靠前（考试越近越前），
其余按等得最久的排。**这是冲刺覆盖层唯一被允许动手的地方：只改排序，绝不改存储的排期**（有测试断言）。

**卡片轨道的两个设计决定：**

- **新卡有每日上限**（`new_cards`，默认 20）。从没复习过的卡片没有排期，不放上限的话一生成就全进队列，
  「今日」就没有意义了。被挡下的数量写在 `counts.cards_held_back`，**不静默丢弃**。
- **`cards` 数组返回的是原始卡片对象** + `batch_id` + `card_index`，因为
  `POST /api/flashcards/review` 就需要这个形状，队列可以直接拿来用。

**已知缺口（故意留的，不是 bug）：**

- **卡片上限是"全局每请求"，不是"每天累计"**。刷新页面不会重复计数，但同一天多次请求都会各给 20 张。
  要严格限流得引入"今日已引入新卡"的持久记录（Anki 的做法）。
- **卡片按 `batch_id + index` 认身份**，卡片本身没有 id。如果某个 batch 被重新生成并替换，
  索引会错位。真要长期使用，卡片应该有自己的 id。
- 时区：SQLite 取出来是 naive，统一按 UTC 附回 tzinfo（`_as_aware`）。**别用 `datetime.now()` 无 tz 版本去比**

**前端落点**：`apps/web/src/components/sections/today-queue-section.tsx`，在首页 `page.tsx` 里排第一块（D6）。
首页标题也从 `dashboard.title` 换成了 `today.pageTitle`（"Today" / "今日"）。
题目点进去跳 `?tab=quiz`，卡片跳 `?tab=flashcards`。

**测试**：`tests/test_today_queue.py` 27 条 + `tests/test_sprint_overlay.py` 15 条，
覆盖空队列 / 分桶 / 逾期阈值 / 排序 / 课程筛选 / limit / archived 排除 / accuracy 为 null / 用户隔离 /
卡片合并 / 新卡上限 / 旧单数 asset_type 兼容 / 冲刺激活与失效 / **冲刺不改排期**。

### 4.6 回归证据（T0 的答案已经有了）

| 项 | 结果 |
|---|---|
| 全量后端 `pytest tests -q --no-cov`（做完 A5–A8 + B + C 后） | **7 failed, 1407 passed, 10 skipped** |
| 干净 worktree 在改动前 `20fbb86` 上跑同 5 个用例 | **同样 5 failed, 21 passed** |
| 结论 | 失败全部是**环境/上游的老问题**，本次改动 **0 回归** |

那 7 个是：

1. `test_optimization_features.py::TestTeachingAgentPrompt` ×4 —— `UnicodeDecodeError: 'gbk' codec`
   读 `apps/api/prompts/teaching_strategies.md`。**代码里 `read_text()` 没写 `encoding="utf-8"`**，
   在 Windows 上按 ANSI 解码就炸；Linux CI 默认 UTF-8 所以上游一直没发现。→ 记为 **M10-12**
2. `test_url_validation.py` ×3 —— 全都是 DNS 解析：这台机器上 `example.com` 解析不出来，
   URL 先被判定为 "Internal URLs are not allowed"，走不到 "resolved" 分支。
   **这一组会随网络状态在 1～3 个之间浮动**（代理关掉时是 1 个），不是代码问题。

前端：`vitest run` = **47 files / 298 tests 全过**；`tsc --noEmit` 无输出；`eslint` 干净；
`npm run build` 通过（`/login` 是静态路由）。

### 4.7 登录页（A5–A8 + 阶段 B/C，已完成）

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

---

## 5. 待办清单（按优先级，直接可开工）

### T0（已完成，别重复劳动）—— 测试基线已经拿到

```bash
cd <repo root> && apps/api/.venv/Scripts/python.exe -m pytest tests -q --no-cov
# 期望：7 failed, 1407 passed, 10 skipped
```

这 7 个失败**改之前就有**（§4.6 有干净 worktree 的复现证据）。判断标准因此变成：

- **失败数 > 7，或出现新的文件名** → 有回归，先查
- 仍然是那 4 个 GBK + 那组 DNS → 正常，别去修（GBK 那 4 个是上游 Windows 编码 bug，
  修了会动到上游文件；DNS 那组数量随网络在 1～3 之间浮动）

> 想自己确认基线：`git worktree add <临时目录> <改动前的 commit>`，在那边跑同一条命令，
> 跑完 `git worktree remove <临时目录>`（**不要加 `--force`**，安全策略会拦）。

### P1（已完成 `98bc125` → 两个增量在 `198537b` / `10922af`）—— `GET /api/today` + 首页今日队列（A1 / M1 / D6）

已经交付，细节见 §4.5。**不要再重写它。** 两个增量也做完了：

1. ~~卡片并入队列~~ → `cards_implemented: true`（`198537b`）
2. ~~冲刺覆盖层的插入点~~ → `services/sprint.py` 的 `rank_key()`（`10922af`）

剩下可做的只有打磨，不是功能缺口：

- 首页现在是"标题 + 队列卡 + 原仪表盘"。要彻底贯彻 D6，得把仪表盘其余板块收进 `/analytics` 或折叠区，
  首页只留队列 + 课程入口。
- 新卡上限目前是"每次请求"，不是"每天累计"（§4.5 已知缺口）。

### P2（2 天）—— 评分模型扩展 + 结构化判分（M4 / A5 / D4）

- `PracticeResult` 加：`result_score` / `quality_score` / `judge_points` / `judge_mode`
- 判分器输出固定 schema，`temperature=0`：
  ```json
  { "points": [{"id": "p1", "hit": true, "note": "..."}],
    "result_score": 0.75, "quality_score": 0.6, "feedback": "..." }
  ```
- **判分点是逐条打勾，不是让模型自由给分** —— 这是「同一答案两次判分不同」的唯一有效解药。

### P3（2–3 天）—— 题型注册表重构（M3）

`apps/web/src/components/sections/practice/quiz-view.tsx`（16KB）现在是 if-else 长链，每加一种题型就长一截。

- **先抽注册表，再动题型。** 顺序反了会冲突到崩溃。
- 目标形态：`question_types/<type>/{renderer, grader}`,前后端各一套注册。

### P4（已完成 `10922af`，只差考后补偿）—— 冲刺覆盖层（M2 / A2 / D3）

- ✅ 配置走 `Course.metadata_` JSON：`exam_date` / `sprint_window_days` / `sprint: true`（见 `services/sprint.py`）
- ✅ 只在**队列排序**时生效，**不碰 `fsrs.py`**，也不改任何存储的排期
- ⏳ 还差 `POST /api/courses/{id}/post-exam-reset`：考完按低保持率强制重排一轮（A3）。
  没有它的话，冲刺期的高频复习会让考后一段时间的保持率虚高

> 为什么配置放 JSON 不放数据库列：`app_auto_create_tables` 只跑 `create_all`，**不会 ALTER 已存在的表**。
> 加列会让所有已有安装（包括有真实复习记录的那台）缺列而报错。JSON 字段零迁移。

### P5（2–3 天）—— practice-loop 回填（A6 / A7 / A8 / A9 / A10 / D5 / D8）

> ⚠️ **方向已变更（2026-12-08）**：本条目原计划把 practice-loop 的工作流**做进 OpenTutor**。
> 现在的决定是：通用部分留 OpenTutor，**做题与代码执行留在本地**，形态是「题码 + 本地 CLI + 可选 agent 适配」，
> 且**不修改 `.agents/skills/practice-loop`、不满足它的目录契约**（只参考其方法论）。
> 设计依据与结论见 **`docs/design/CODE-PRACTICE-PLUGIN.md`**；下面三条端点设想只保留"长期 token"这一条仍有参考价值。

> practice-loop 是一个已有的本地练习工作流：领域包 → 出题 → 批改 → `掌握度档案.md`（P01、P02… 逐轮累积）。

- `POST /api/practice-rounds/ingest`（Bearer token）
- `POST /api/auth/tokens`（长期 token，**不存密码**）
- CLI：`report.js --round P03` → 读 `批改-P03-*.md` + `掌握度档案.md` → POST
- **兜底入口先做「粘贴结果页」**（5 分钟的事），CLI 可以后补

### P6（2–3 天）—— 输入扩展（A11 / A12 / M6 / D10）

- 图片 → VLM 直读 → 结构化知识点/题目（**这比上 OCR 引擎省事得多**）
- `.apkg` 手写解析（`zipfile` + `sqlite3`）
- Excel/CSV 用 `openpyxl`（MIT）

### P7（2–3 天）—— 掌握度口径 + 出题约束（M5 / M7 / A13 / A14 / D11）

- 掌握度：**「无证据」写 `null`，不写 0**
- 出题 prompt 注入硬约束：不超纲 / 覆盖率自检 / 不照本宣科 + JSON schema + `temperature=0`
- 覆盖率自检：出题后对照 `CourseContentTree`

### P8（2 天）—— 中文化（M8）

已有 `useT()`，加 zh-CN 资源即可。

### X1（3–5 天，扩展项）—— LLM 多用户 BYOK

见 §3.4。`user_llm_credential` 表 + `get_registry_for(user_id)` + 把那四个 `_ = user` 接上。
**如果这台机器只给自己用，这一条可以永久搁置。**

### 部署项（0.5 天，但会反复咬人）

- [ ] 两个进程现在是**会话级托管任务**，会话一断就死 → 需要 tmux / systemd
- [ ] `next build` 大概率因 `esbuild` 二进制缺失失败（npm 11 `allowScripts` 拦了 postinstall）→ 生产构建前要先解决
- [ ] 前端至今**只验证到 HTTP 200**，没有真正在浏览器里点过一遍

---

## 6. 已知坑清单（M10，更新后）

| ID | 状态 | 问题 | 修法 |
|---|---|---|---|
| M10-1 | ✅ 已解决 | `content_node_id` 为 NULL → 所有题共用一条 FSRS | `problem_srs` 按 `problem_id` 独立 |
| M10-2 | ✅ 已决策 + 实现 | 无题目级 FSRS | D12：自建 `problem_srs` |
| M10-3 | ✅ 已解决 | 三条轨道（`problem_srs` / `learning_progress` / JSON 卡片）无法统一聚合 | `/api/today` 同时读前两条中的**题目轨**和**卡片轨**并合并排序；`learning_progress` 仍只是概念级信号，不进队列（符合 D12） |
| M10-4 | ⏳ 待处理 | `esbuild@0.28.2` / `unrs-resolver` 的 postinstall 被 npm 11 `allowScripts` 挡 | dev 可用（Turbopack）；**`next build` 前必须补** |
| M10-5 | 📝 记录 | 路由与直觉不符：`/courses` `/dashboard` `/review` 均 404 | 真实路由：`/`、`/course/[id]`、`/course/[id]/practice`、`/analytics`、`/new`、`/settings`、`/onboarding`、`/setup` |
| M10-6 | 📝 记录 | 宝塔环境的 npm cache 指向 root 拥有的目录 | `export npm_config_cache=<repo>/.npm-cache` |
| M10-7 | ⚠️ 安全 | `next dev` 默认绑 `0.0.0.0` | 必须加 `--hostname 127.0.0.1`，否则安全组一放通就裸奔公网 |
| M10-8 | 🔁 复现 | 沙箱里 `nohup &` 会被 `--die-with-parent` 杀 | 用托管后台任务 / tmux / systemd |
| M10-9 | 📝 记录 | 数据库不在仓库里，在 `~/.opentutor/data.db` | **备份必须单独覆盖这个路径** |
| M10-10 | 🔍 观察 | 无 LLM 时**首次**答题提交可能返回 503，重试即 200 | 大概率是 LLM 分类器冷启动 + 熔断器切换；**配好 key 后需复查是否消失** |
| M10-11 | ⚠️ 阻断 | `free_response` 被上游硬拒（`4530cb1`） | D4 的实现路径要重选（§3.3） |
| M10-12 | 🐞 上游 bug | `services/agent/agents/prompts.py:46` 用 `md_path.read_text()` **没写 `encoding="utf-8"`**，Windows 上按 GBK 解码 → `UnicodeDecodeError`（4 个测试因此红） | 改成 `read_text(encoding="utf-8")`。会动上游文件，所以暂时**只记录不修**；Linux 上无影响 |
| M10-13 | ✅ 已修 `198537b` | `services/templates/demo_course.py` 播种卡片用 `asset_type="flashcard"`（单数），而 `routers/flashcards.py`、anki 导出、agent 工具等 **9 处读写全用 `"flashcards"`（复数）** → demo 卡片对所有接口都不可见，整条卡片链路看起来像坏的 | 改成复数；`/api/today` 另外同时接受两种拼写，兼容已播种的旧数据 |
| M10-14 | ✅ 已修 `v0.1.2` | **构建期依赖 Google Fonts**：`app/layout.tsx` 用 `next/font/google` 加载 `Space_Grotesk`，`next build` 会在构建时去 `fonts.googleapis.com` 下载字体文件。`next dev` 只是宽限（回退系统字体 + 告警），**只有 build 会硬失败**（`EAI_AGAIN`），所以「dev 能跑」不能证明「能发版」。这台机器访问不了 Google，`release.sh` 的第 5 步会直接卡住 | 删掉 `next/font/google` 与 `Space_Grotesk` 常量；`globals.css` 把 `var(--font-space-grotesk)` 换成字面量 `"Space Grotesk"`。**第二处不能漏**：`var()` 引用未定义变量会让整条声明失效，字体退化成衬线体。若要恢复原字形，用 `next/font/local` 把 woff2 提交进仓库 |
| M10-15 | ✅ 已修 2026-12-11 | **文件上传 500（`An unexpected error occurred`）**：`settings.upload_dir` 默认 `./uploads`（仓库内相对路径），而每次发版的 `chown -R dsh:dsh <repo>` 把它变成 `dsh:dsh 755`；API 以 `www` 运行 → `[Errno 13] Permission denied`。日志特征：`Unhandled error: [Errno 13] Permission denied: 'uploads/<hash>_<name>'`。**markdown 推送不受影响**（只写库不落文件），所以现象是「Obsidian 同步正常、手动上传必挂」 | 上传目录搬出仓库：面板项目 34 的 `env_list` 增加 `UPLOAD_DIR=/home/www/.opentutor/uploads`（`www:www 750`）。**以后任何「进程要写的路径」都不许放在仓库里**，否则必然被发版的 chown 打掉 |

---

## 7. 环境与运行

### 7.1 本机（Windows）—— 后端已验证可跑

```powershell
# Python 必须是 3.12：tiktoken==0.7.0 没有 3.14 的 wheel
uv python install 3.12
cd apps\api
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -r requirements-core.txt `
  --index-url https://mirrors.tencent.com/pypi/simple
# 91 个包，约 5 秒，零编译

.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

- `/api/health` → 200，`/docs` → 200
- **前端本机已装好**（`apps/web/node_modules`，`npm ci` 约 1 分钟 / 962 包）。跑法：
  ```powershell
  cd apps\web
  npm run dev -- --hostname 127.0.0.1      # 脚本自带 --port 3001
  ```
  验证过：`tsc --noEmit` 无输出、`vitest run` 252 全过、`eslint` 干净、`/` 200、`/api/health` 经 rewrite 200

### 7.2 服务器（Linux，长期运行位置）

- 系统：OpenCloudOS 9.4，**2 核 / 3.6G**（MemAvailable ≈ 1.67G）
- 用户：普通用户（**无 sudo**，agent 沙箱里 `sudo` 被 `PR_SET_NO_NEW_PRIVS` 挡住）
- Python 3.11.6 系统自带；Node 由面板提供
- 源码位置：`$HOME/OpenTutor`
- 端口：**80/443/3000 已被占用**，8080 在 loopback，**8000 / 3001 空闲**

```bash
export npm_config_cache="$HOME/OpenTutor/.npm-cache"   # 否则 npm ci 直接 rc=254
cd "$HOME/OpenTutor/apps/api" && .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
cd "$HOME/OpenTutor/apps/web" && npm run dev -- --hostname 127.0.0.1 --port 3001
```

**部署形态（已实测）：**

```
nginx（面板）──反代──> 127.0.0.1:3001 (Next.js)
                            │
                            └─ rewrites /api/* ──> 127.0.0.1:8000 (FastAPI)
```

→ **只需要反代 3001 一个端口。** `/api/health` 经前端转发返回后端真实 JSON 已验证。

> ⚠️ `docker-compose.prod.yml` 声明 `api: 4G + web: 1G = 5G`，**超过这台机器的 3.6G**，物理上跑不起来。
> 所以走的是**源码直跑**这条路，不是 compose。

### 7.3 数据与备份

- 数据库：`~/.opentutor/data.db`（**不在仓库里**）
- 备份必须同时覆盖：`$HOME/OpenTutor`（代码，已在 GitHub）+ `~/.opentutor/data.db`（数据，**只有这一份**）

### 7.4 `next dev` 的监听地址（已修，规则保留）

**2026-12-07 复测：服务器上已经是 `127.0.0.1:3001`。** 之前是 `*:3001`，靠安全组没放通兜着。

```
LISTEN  127.0.0.1:8000     ← 后端
LISTEN  127.0.0.1:3001     ← 前端（原来是 *:3001）
```

规则不要忘：`next dev` / `next start` 默认都绑 `0.0.0.0`。

→ 正确做法：`npm run dev -- --hostname 127.0.0.1 --port 3001`，由 nginx 反代。
→ 重启服务时**必须带上 `--hostname 127.0.0.1`**，否则会悄悄退回裸奔状态。

### 7.5 一次真实的重启序列（2026-12-07 用过，可照抄）

```bash
# 后端
cd /home/dsh/OpenTutor/apps/api
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000   # 用托管后台任务起

# 前端
cd /home/dsh/OpenTutor/apps/web
export npm_config_cache=/home/dsh/OpenTutor/.npm-cache
export NODE_OPTIONS=--max-old-space-size=1024
export NEXT_PUBLIC_API_URL=http://127.0.0.1:8000/api
npm run dev -- --hostname 127.0.0.1 --port 3001                    # 用托管后台任务起
```

**GitHub 出网断的时候怎么部署**（当天就是这种情况，`SSL_ERROR_SYSCALL` / DNS 被污染）：

```bash
# 本地
git bundle create /tmp/x.bundle main --not <服务器当前 HEAD>
# 传到服务器 /home/dsh/x.bundle（用 Remote Host 的文件上传）

# 服务器
git fetch /home/dsh/x.bundle main
git merge --ff-only FETCH_HEAD     # 前置条件对得上就会快进
rm -f /home/dsh/x.bundle
```

bundle 自带前置校验（`git bundle verify` 会告诉你需要哪个 commit），比 zip 一层目录靠谱得多。

---

## 8. 验证剧本（改完任何东西都跑一遍）

### 8.1 题目级调度是否还活着

```bash
# 1) 确认服务在
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/health   # 期望 200

# 2) 对两道**不同**的题各提交一次答题（用 /docs 或前端操作）

# 3) 看结果
python3 - <<'PY'
import sqlite3, os
c = sqlite3.connect(os.path.expanduser('~/.opentutor/data.db'))
print('problem_srs rows :', c.execute('select count(*) from problem_srs').fetchone()[0])
for r in c.execute('select problem_id, fsrs_state, fsrs_reps, fsrs_stability, next_review_at from problem_srs'):
    print(r)
print('learning_progress:', c.execute('select count(*) from learning_progress').fetchone()[0], '(应为 1，NULL 节点)')
PY
```

**通过标准**：两道题 → `problem_srs` **2 行**，`problem_id` 不同，`fsrs_state` 各自独立。
**失败信号**：仍是 1 行（说明 `problem_id` 没被传下去，去查 `quiz_submission.py:149` 附近）。

### 8.2 上游行为没被破坏

`learning_progress` 行数应与改动前一致（无节点时恒为 1 行/课程），`MasterySnapshot` 继续增长。

### 8.3 表结构自检

```bash
python3 -c "import sqlite3,os;c=sqlite3.connect(os.path.expanduser('~/.opentutor/data.db'));print(sorted(r[0] for r in c.execute(\"select name from sqlite_master where type='table'\")))"
# 期望包含 problem_srs
```

### 8.4 今日队列是否真的读到了那张表

```bash
curl -s http://127.0.0.1:8000/api/today | python3 -m json.tool | head -30
```

**通过标准**（和 8.1 的库对得上）：

- `counts.due` == `problem_srs` 里 `next_review_at <= now` 的行数
- `counts.cards_due` + `counts.cards_held_back` == 所有 batch 里「没有 fsrs 或 fsrs.due <= now」的卡片数
- 每条 `kind == "problem"` 的 item 的 `problem_id` 都能在 `problem_srs` 里查到
- `cards_implemented` 是 `true`；`cards` 数组里每项都有 `batch_id` 和 `card_index`
- 库里 0 行时 → `due: []`、`est_minutes: 0`、`by_course: []`，返回 200 而不是报错

**冲刺覆盖层**（可选）：给课程 `metadata` 加 `{"exam_date": "<今天+3天>"}`，再请求一次：

- `sprint.active` = `true`，`sprint.courses[0].days_to_exam` = 3
- 该课的条目整体排到队首，且每条 `sprint: true`
- **`problem_srs` 表里一行都不应变化**（这是 D3 的硬性要求，`tests/test_today_queue.py::test_sprint_does_not_touch_the_schedule` 就在测这个）
- 加 `&sprint=false` 后排序应恢复成"等得最久的先来"

**前端**：浏览器打开 `http://127.0.0.1:3001/`，第一屏应有 "Today's review / 今日复习" 卡，
`counts` 与 curl 一致；题目行点进去跳 `?tab=quiz`，卡片行（带 `card` 徽标）跳 `?tab=flashcards`。
冲刺激活时标题下方应出现琥珀色的 "Sprint: … exam in N days" 胶囊。

> 别被 PowerShell 骗了：`Invoke-RestMethod | ConvertTo-Json` 会把 ISO 字符串**解析成 DateTime 再按本地时区
> 重新序列化**，看起来像 API 返回了 `+08:00`。要核对时间就用 `(Invoke-WebRequest).Content` 看原始字符串。

---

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
| ❌ 在 `quiz-view.tsx` 上叠第 17 个 `else if` | 先做 P3 的注册表重构 |

---

## 10. 上游可信度提示

别把这个仓库当成「1092 文件 + 全套 CI」的成熟项目：

- 贡献者结构：`zijinz456` 210 提交、**`claude`（GitHub bot）65 提交（约 21%）**、`tongshu2023` 14
- 197 星、10+ fork、**零二次开发**（全是未改动的镜像）
- 现象：**覆盖率高于可用性** —— 有大量「看起来实现了、实际跑不通」的模块

→ 所以：**任何功能先跑再做，不要读 README 下结论。**（`/courses` `/dashboard` `/review` 三个路由就是这么发现是 404 的。）
→ 目前已经亲手抓到的两个"看起来能用其实是坏的"：`demo_course.py` 的 `asset_type` 单复数不一致（M10-13）、
`prompts.py` 的 `read_text()` 缺 encoding（M10-12）。**这个类型的问题还有更多，别信代码形状。**

---

## 11. 部署状态与待办

> **2026-12-08：服务器改由宝塔项目管理器托管。** 下面这张表是那一刻之后的真实形态，
> 和 §7 里「源码直跑的会话任务」那套已经不一样了。

| 项 | 状态 |
|---|---|
| 服务器代码 | **`4bdb058`（= `v0.1.2`）** |
| 进程托管 | **宝塔面板的 Python / Node 项目**，运行用户 **`www`**（不是 `dsh`，改 dsh 起不来） |
| 端口 | **API `127.0.0.1:8008`、Web `127.0.0.1:3003`**。<br>8000/3001 **不能用**——被别的服务占着。面板当初就是因此跳到 8008/3003 |
| 前端产物 | `NEXT_PUBLIC_API_URL=http://127.0.0.1:8008/api` **烧进构建**（`8008 命中 6 处 / 8000 命中 0 处`） |
| 代码目录属主 | **`dsh:dsh`**，`/home/dsh` 是 **711**。宝塔建项目时会 chown 成 `www`，那会让 `dsh` **失去构建设能力**（`npm run build` 静默 `Permission denied`）→ 每次改完面板项目都要重跑 §9 的 chown |
| 数据库 | `~/.opentutor/data.db`，`problem_srs` 0 行，1 个 demo 课程 + 1 批卡片 |
| GitHub 出网 | 断过多次（`SSL_ERROR_SYSCALL` / `Connection was reset`），都用 `git bundle` 绕过，见 §7.5 |
| 已知事故 | 宝塔用 **pnpm** 装过依赖，删了 `package-lock.json`、改了 `tsconfig.json`、加了 `pnpm-lock.yaml`。已 `git stash` 收起（`bt-pnpm-drift-*`），面板已切回 **npm** |

**发版就用 `release.sh`，端口用环境变量覆盖**（脚本已经支持）：

```bash
export OPENTUTOR_API_PORT=8008
export OPENTUTOR_WEB_PORT=3003
scripts/release.sh <tag>
```

但注意：**重启那一步脚本自己做不到** —— 宝塔的项目是 root 的 systemd/pm2，`dsh` 无权重启。
`deploy/selfhost/services.env` 留空时会走「手动重启」模式（停下来等你点面板）。

**仍然欠着的部署债：**

- [ ] `next build` 产物的切换需要重启面板项目才生效，切换与重启之间会短暂 500
- [ ] 没有 HTTPS 时 production 模式的 CSRF cookie（`secure=True`）会让所有写操作 403
- [ ] 前端仍是「构建期绑定后端端口」，改端口必须重建（解耦方案见 `docs/ops/DEPLOY.md` §8）


**下次推服务器时的顺序**（GitHub 通就直接 `git switch -C main origin/main`，不通就用 §7.5 的 bundle）：

1. 拉代码 → `git log --oneline -3` 对上 `10922af`
2. 依赖没变（`requirements-core.txt` / `package.json` 未动）→ 不用重装
3. 重启后端（**必须**，新增了 `services/sprint.py` 和路由字段）
4. 重启前端（**必须**，新组件 + 新 i18n key）——记得 `--hostname 127.0.0.1`
5. 验证 `/api/today` 里有 `sprint` 字段和 `cards_implemented: true`
6. 别忘了 3001 重新确认仍是 `127.0.0.1:3001`

**仍然欠着的部署债：**

- [ ] 两个进程还是**会话级托管任务**，会话一断就死 → 需要 tmux / systemd（这是长期运行的唯一缺口）
- [ ] `next build` 因 `esbuild` 二进制缺失大概率失败（M10-4）→ 生产构建前要补
- [ ] 前端至今只在**本机**做过视觉验证，服务器上只有 HTTP 200

---

## 12. 规则匹配 vs LLM 混合策略边界清单（2026-12-10 盘点）

为避免今后重复踩「纯字面规则在中文真实学习场景下过死/误判」或「把本该确定性的安全与公式逻辑错交给 LLM」两类坑，将全仓库核心业务层的规则匹配点与已定策略固化于此：

### 12.1 已升级或规划升级为「规则快速路径 + LLM 语义层」

| 领域 | 代码位置 | 策略与状态 |
|---|---|---|
| 原题导入切分（文本 / docx / pdf） | `services/practice/importer.py` | **已落地（`v0.8.1`）**：纯文本/文档默认优先 LLM 原样切分，无 LLM 时降级加固规则；JSON/CSV 保持确定性解析 |
| 导入原题 ↔ 笔记覆盖核对 | `services/practice/note_coverage.py` | **已落地（`v0.8.2`）**：默认批量 LLM 语义核对（短索引防幻觉 + 一句依据），无 LLM 时降级词干 + 代码锚点共现 |
| 填空 / 简答题判分（非数值） | `services/diagnosis/text_grader.py`、`routers/quiz_submission.py` | **已落地（`v0.8.3`）**：精确相等/数值相等 0 延迟快速判对；未命中时调轻量 LLM 语义等价判别，Mock/异常优雅降级 |
| 上传文件自动分类 | `services/ingestion/classification.py` | **已修误判（`v0.8.3`）**：移除裸 `test` 误命中 `exam_schedule`；未命中高置信文件名正则时继续走内置 Step 3 LLM 分类 |
| 题目 / 闪卡动态章节归属与变动增量同步 | `services/content/chapter_assignment.py`、`services/spaced_repetition/flashcard_store.py`、`services/ingestion/dispatch.py`、`routers/upload.py` | **已落地（`v0.8.4`）**：导入/生成按知识点动态匹配最深知识叶子节点（未覆盖保持 `None`）；章节变动按唯一标题无损回挂，原有有效归属严格不动，仅对未归属与失效孤儿自动寻家 |
| 错题本重做判分与 FSRS 回写 | `services/practice/grading.py`、`routers/wrong_answers.py`、`routers/quiz_submission.py` | **已落地（`v0.9.0`）**：抽取统一判分器（支持多选、代码与填空/简答语义判分），错题重做写入 `PracticeResult` 并 best-effort 回写 `problem_srs` 与 `learning_progress` |
| 今日复习防雪崩调度、多课配额与退场阀 | `services/review/queue_builder.py`、`routers/today.py`、`services/practice/srs_actions.py` | **已落地（`v0.9.0`）**：拆分 `routers/today.py`（L2 热点 2），实现同知识点代表题折叠、多课加权轮转、每日时间预算（纯只读 D3）、Easy/Suspend/Resume 退场阀（含 FSRS-5 同日防护） |
| 聊天意图路由 | `services/agent/router.py` | **按需优化**：当前为全英文正则且无 LLM 兜底，中文消息一律落 `GENERAL`；需要 AI 聊天操控布局/计划时补双语规则 + fast-LLM 兜底 |
| 截止日期提取 / 偏好提示词 | `services/ingestion/deadline_extractor.py`、`services/preference/extractor.py` | **低优先**：已有内置 LLM 层，仅中文触发正则偏少，按需补充 |

### 12.2 暂不动或另行架构解决

| 领域 | 代码位置 | 决策说明 |
|---|---|---|
| 站内笔记搜索 | `services/search/scoring.py` | CJK 2/3-gram + RRF 规则检索；未来提语义检索应接轻量 embedding provider（P3），不直接用对话 LLM 扫全文 |
| LOOM 概念混淆检测 | `services/loom_confusion.py` | 线上 `ENABLE_EXPERIMENTAL_LOOM=false`，暂不启用 |

### 12.3 必须永久保留确定性规则（严禁改 LLM）

| 领域 | 代码位置 | 原因 |
|---|---|---|
| 客观题判分（单选 / 多选 / 判断 / 精确数值） | `services/practice/answers.py` | 100% 确定、0 延迟、0 误差 |
| JSON / CSV 解析与文件安全校验 | `services/practice/importer.py` | 10MB 流式截断、magic bytes、`.docx` zip-bomb、`.pdf` 页数上限必须严格确定 |
| 题干去重与元数据合法性校验 | `services/practice/annotation.py` | 防脏数据落库与重复题 |
| Obsidian Markdown 标题切树与题目回挂 | `services/ingestion/dispatch.py` | 同步必须幂等且毫秒级，改 LLM 会导致目录树漂移与进度断挂 |
| SSE 流式协议标记解析 | `services/agent/marker_parser.py` | `[TOOL_START:]`/`[ACTION:]` 内部协议帧 |
| FSRS 间隔公式与冲刺排序 | `services/spaced_repetition/fsrs.py`、`services/sprint.py` | 决策 D3 明确禁止破坏 FSRS 数学确定性 |
