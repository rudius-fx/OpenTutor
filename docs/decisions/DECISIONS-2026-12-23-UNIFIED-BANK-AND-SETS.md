# 架构决策记录：统一题库内核、全链路模考保护与题目集协同演进（R1–R10）

- **日期**：2026-12-23
- **涉及版本**：`v0.47.0`（第一期）与 `v0.48.0`（第二期）
- **关联记录**：`DECISIONS-2026-12-22-PROBLEM-SETS.md`

## 核心决策摘要（R1–R10）

1. **R1（底层概念哲学）**：题目集（ProblemSet）= 独立实体书 / 创意工坊 Mod（每道题物理归属唯一源题集，支持独立刷题/模考/发布/Fork）；课程题库（Course Question Bank）= 当前课程已挂载全部题目集的聚合工作台 + 课程专属章节映射与个人屏蔽。
2. **R2（唯一内核 + 双薄外壳）**：抽离 `<ProblemBankCore />` 唯一核心管理控件，通过轻量 `ProblemBankAdapter` 分别挂载于 `/sets/[id]` 与 `/course/[id]/bank`；废弃 `ProblemEditorModal`，统一至 `z-50` 详情编辑抽屉并协调 `ChatFab` 遮挡，消除 `limit: 100/200` 截断黑洞。
3. **R3（解除 `organization_mode` 权限硬锁）**：`organization_mode`（`flat | workbook | past_papers`）仅作为工坊分类标签与默认首屏 Tab；任意题目集可同时管理章节、多套固定套卷与题池；区分固定套卷（归属题目集）与动态组卷（归属课程里程碑）。
4. **R4（集内章节与套卷关系及级联清理）**：章节 = 物理归属（1 题最多归 1 章），套卷 = 集内引用（1 题可被多卷引用）。删题自动级联清理集内所有 `paper_config` 死 UUID 并重算总分；删套卷默认保留题目，提供二选一归档“严格独有题”（不归属任何 `chapter` 或其他 `paper` 且不被集内其他套卷引用）。
5. **R5（全链路模考保护 🔒 引擎）**：通过 `sqlite_20261222_05` 新增独立表 `user_paper_preferences` 存储个人覆盖（纯 `CreateTable`），取代旧 D14 按单题 `source_priority` 盲拦。遵循「已作答题永不倒锁 → 个人覆盖时间戳优先 → 有效交卷（作答数 > 0）自动解锁 → 套卷默认设置（真题/模拟默认开、练习卷默认关）」状态机，覆盖全部 7 条日常/复习出题链路并支持访客本地覆盖透传。
6. **R6（所见即所刷 + 四态首屏减压）**：移除 `/sets/[id]` 独立刷题 Tab；实现 0 题 3 卡引导、真题集默认落套卷卡、普通集顶部一键开刷条与所见即所刷；容器扩至 `max-w-7xl` 支撑左侧章节栏，移动端批量 Dock 收敛为 ActionSheet。
7. **R7（统一异步多文件多卷导入，`v0.48.0`）**：上传配置前置选定入库形态与分卷题答配对，按分卷隔离 `qa_matcher`，跨卷复用引用，下线旧同步重复导入弹窗。
8. **R8（跨集复制 / 私有集安全原子移动 + 刷题随手收藏）**：全场景跨集复制（按题干+选项防重）与刷题「🔖 收入专题题集」；移动仅限本人私有源题集，原子校验宽限期活跃考试、结构化 409 套卷解绑二次确认、全用户 `WrongAnswer`/`ProblemSRS` 级联、诊断子题迁移及课程自动挂载与章节保留。
9. **R9（Fork 血缘基座 + 轻量勘误 Pull Upstream）**：`v0.47.0` 立即在 `fork_problem_set` 写入 `upstream_sync`（`section_map` / 墓碑）与每题 `cloned_from_problem_id` / `cloned_content_hash`（`compute_fork_content_hash`），支持抽屉原地一键 Fork 并定位同题；`v0.48.0` 落地 Pull Upstream 拉取新内容及未改题安全勘误同步。
10. **R10（课程原地考挂载套卷与默认题集治理）**：`v0.47.0` 新增 `POST /api/exams/{course_id}/mounted-papers/{problem_set_id}/{section_id}/start`，同步修复工坊导出与历史误过滤 `course_id IS NULL` 的跨端泄题漏洞及删课误清挂载套卷历史问题；SQL 隐藏 0 题默认空壳、删课归档空壳/转正非空默认集、修复课程 AI 补解越权风险。

## v0.48.0 发布补记（第二期交付）

- **R7**：统一导入中心支持多文件 / 多试卷 / 内联文本，分卷隔离答案匹配，下线 `PaperImportModal` 与 `QuizImportDialog`。
- **R9**：Fork 题目集支持 Pull Upstream，可拉取新章节、新题目并安全同步勘误。
- **统一题库 UI**：`/course/[id]/bank` 与 `/sets/[id]` 共用 `<ProblemBankCore />`，课程题库页净删约 1000 行重复界面代码。
- **章节能力**：
  - 题目集导入时与已有章节对齐，不再重复建章。
  - 清洗题量后缀（如 `（13题）`）并合并跨文件同义章节。
  - 新增 `POST /api/problem-sets/{set_id}/reconcile-chapters`，根据题目 AI 生成章节并批量归章。
  - 上级章节的题数汇总自身及全部子章节，与点击筛选的口径一致。
- **界面文案**：「历年套卷」改为「试卷」。
- **数据库**：无 schema 变更，迁移版本仍为 `sqlite_20261222_05`。
