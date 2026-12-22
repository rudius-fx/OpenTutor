# 决策记录：题目集工坊（ProblemSet Workshop）与课程解耦三期架构（2026-12-22）

> 本文件记录 2026-12-22 `/grill-me` 深度架构访谈拍板的 **P1–P9 锁定决策**，作为下一轮三期演进（`v0.44.0` → `v0.45.0` → `v0.46.0`）的唯一事实基线。  
> 背景：解决「公共课程只读体验不如私有课程」「轻度刷题用户与长期学习用户路径混杂」「题库无法像创意工坊一样灵活共享与跨课组合」「手动组卷过于毛坯」四大核心痛点。

---

## 1. 锁定决策总表（P1–P9）

| 编号 | 决策主题 | 锁定结论 |
|---|---|---|
| **P1** | **核心独立抽象实体与 3 种组织预设** | 抽象出独立于课程的一等公民 **`ProblemSet`（题目集）**，所有题目必须归属于某个题目集（`practice_problems.problem_set_id NOT NULL`）。底层同一套模型通过 `organization_mode` 支持 3 种组织预设：<br>1. `flat`（自由题集）：无固定目录，按题型/知识点/标签自主刷题或作为组卷题池；<br>2. `workbook`（练习册）：自带树状/有序章节目录，支持按课程进度推进；<br>3. `past_papers`（真题试卷集）：单题集内涵盖多套历年真实试卷（每套自带大题结构、分值与限时），既可整卷真题模考，也可统一追踪整套真题集错题与 FSRS。<br>闪卡/讲义暂不同步拆分，后续按相同工坊模式扩展。 |
| **P2** | **挂载到课程的同步与编辑语义** | **默认动态挂载订阅（Mount） + 可选「克隆为私有副本（Fork）」逃生舱**。<br>- 课程通过 `course_problem_sets` 动态引用一个或多个公共/私有题目集，原作者勘误或追加新题/新真题卷时自动实时同步；<br>- 订阅者可在课程内对单题执行个人操作（隐藏/屏蔽、暂停复习、课程章节映射、个人笔记），绝不污染原作者题集；<br>- 需要深度改写原题干/答案时，支持一键 Fork 为个人私有副本脱离上游同步。 |
| **P3** | **「公共课程」的命运** | **彻底退役「公共课程只读模式」，课程回归 100% 个人私有工作区**；由「题目集工坊」全面承担共享与轻度刷题职责。<br>- 存量迁移时，线上既有公开课（`java`、`计网`、`数据库`、`Web`）的题库自动升格为 `guest_public` 公共题目集，同时保持挂载在管理员原私有课中，零数据丢失、零破坏管理员体验。 |
| **P4** | **章节与知识点对齐机制** | 题目集内部用 **`problem_set_sections`**（练习册章节 / 真题试卷）与纯文本 `knowledge_points` 组织，独立刷题开箱即用；挂载到课程后，通过课程专属映射表 **`course_problem_bindings(course_id, problem_id, content_node_id, is_hidden, ...)`** 按需将题目映射到用户自己的 `CourseContentTree`（支持章节级批量映射、按练习册目录一键初始化课程章节、AI 章节对齐），多用户互不污染。 |
| **P5** | **课程内新增/导入题目的归属** | **每门私有课程自动配一个「默认私有题目集（`is_course_default=True`）」**。<br>- 在课程内直接 AI 出题、手动建题或常规导入时默认归入该课程自有题集（零心智负担）；<br>- 导入中心/题库页同时支持「新建为独立题目集并自动挂载到本课」或「追加到指定已有可编辑题目集」；<br>- 默认题集本身即为标准 `ProblemSet`，随时可改名或一键发布到工坊共享。 |
| **P6** | **独立刷题与 FSRS / 今日队列联动** | 放开 `problem_srs.course_id`、`wrong_answers.course_id`、`quiz_rounds.course_id` 为可空，并补齐 `problem_set_id` 外键，使轻度用户与访客无需建课即可直接刷题、整卷模考、查错题。<br>- 在工坊独立刷题时**静默记录 FSRS 与错题**（按 `(user_id, problem_id)` 唯一存储），但**默认不塞进首页今日队列**；<br>- 仅当用户把该题目集「挂载到某门课程」或主动对该题目集开启「加入今日复习」开关时才纳入今日队列，历史进度无缝延续、零丢失。 |
| **P7** | **工坊发布权限与治理策略** | 沿用三档可见性：`private`（仅自己可见）/ `internal_public`（站内工坊，所有已登录用户可见可刷可挂载）/ `guest_public`（公网访客可刷）。<br>- **所有正式登录用户**均可直接将自己的题目集发布到 `internal_public` 站内工坊（熟人邀请制零审批摩擦）；<br>- **仅管理员**可将任意题目集设为 `guest_public`、精选置顶或下架撤回私有。 |
| **P8** | **双栏组卷工作台与整卷导入整合** | 彻底重构现有毛坯手动组卷为**左右双栏「组卷工作台」**：<br>- 左栏：多维选题池（按来源题目集、集内分组/课程章节、题型、知识点、难度、未答/错题状态筛选并勾选）；<br>- 右栏：实时试卷结构（大题增删改名、每题分值与总分实时统计、题序调整、限时设置、结合模板一键抽题补齐缺口）；<br>- 支持在课程内**跨所有已挂载题目集**拼卷、在工坊单题目集内组卷，且支持将拼好的试卷**一键另存/发布为 `past_papers` 真题集中的一套试卷**；整卷导入支持直接追加为指定真题集的新试卷。 |
| **P9** | **顶层导航与双模式首屏自适应** | 顶栏/侧边栏并列双主入口：**「我的课程」** 与 **「题库工坊（`/sets`）」**：<br>- **访客**：登录即直达「题库工坊」，只看 `guest_public` 题目集，本地存储进度，零课程干扰；<br>- **尚未建课的轻度登录用户**：首页突出「工坊热门题集（免建课立即开刷）」+「创建我的第一门课程」双引导；<br>- **已建课的长期用户**：首页保持「今日复习队列 + 我的课程」核心工作区，随时在课程内挂载/管理工坊题目集。 |

---

## 2. 核心数据模型蓝图

```text
User (owner)
 ├── Course (100% 私有工作区)
 │    ├── CourseContentTree (个人课程章节树)
 │    ├── CourseProblemSet (course_id, problem_set_id, sort_order, is_default)  ──► 动态挂载/订阅
 │    └── CourseProblemBinding (course_id, problem_id, content_node_id, is_hidden) ──► 课程专属章节映射与单题隐藏
 │
 └── ProblemSet (独立题目集：flat | workbook | past_papers；private | internal_public | guest_public；is_featured)
      ├── ProblemSetSection (集内分组：workbook 的章节树 / past_papers 的各套试卷元数据含分值、大题、限时)
      └── PracticeProblem (problem_set_id NOT NULL, section_id NULLABLE, knowledge_points, ...)

用户级学习状态（按 user_id + problem_id 独立存储，跨工坊与课程无缝延续）：
 ├── PracticeResult (user_id, problem_id, ...)
 ├── ProblemSRS (user_id, problem_id, course_id NULLABLE, problem_set_id NULLABLE)
 ├── WrongAnswer (user_id, problem_id, course_id NULLABLE, problem_set_id NULLABLE)
 ├── QuizRound (user_id, course_id NULLABLE, problem_set_id NULLABLE, section_id NULLABLE)
 └── UserProblemSetPreference (user_id, problem_set_id, include_in_today_queue, ...)
```

---

## 3. 三期递进发版路线图

| 期次 | 目标版本 | 核心交付 | 风险与兼容保障 |
|---|---|---|---|
| **第一期** | **`v0.44.0`（已实施）** | **数据底座 + 存量无损迁移 + 独立「题库工坊」刷题广场**<br>- 推进 SQLite schema 至 `sqlite_20261222_03`，新增 `problem_sets`、`problem_set_sections`、`course_problem_sets`、`course_problem_bindings`、`user_problem_set_preferences`；<br>- 存量课程题库与现有作者试卷自动迁入对应题目集并挂载回原课程（原公开课题库自动设为 `guest_public` 且默认精选）；<br>- 上线 `/sets` 与 `/sets/[id]`：支持 `flat`/`workbook`/`past_papers` 浏览、独立刷题、真题套卷模考、错题复盘、三档可见性发布与管理员精选/下架、手动开启「加入今日复习」；访客直达工坊。 | 全程保留课程现有题库/模考路由兼容（底表切换为经由 `course_problem_sets` 解析），部署前手工 `sqlite3 .backup` 备份生产库。 |
| **第二期** | **`v0.45.0`（已实施）** | **课程挂载 / Fork / 章节映射 + 公共课程退场**<br>- 推进 SQLite schema 至 `sqlite_20261222_04`，课程彻底回归 100% 私有工作区（公共课程只读模式与首页公开课区全部清理，访客白名单收口至工坊与认证接口）；<br>- 课程题库页新增「管理挂载题目集」抽屉（从工坊挂载/卸载、一键 Fork 为私有副本含 `replace_mount` 绑定迁移、单题课程内隐藏与按来源题集筛选）；<br>- 支持练习册章节批量映射与「一键按练习册目录初始化课程章节」；统一导入中心支持脱离课程独立导入为新建/已有题目集或课内新建独立题集并自动挂载；启用 P9 首页轻度用户双入口自适应。 | 依赖第一期稳定运行后收口，避免同时大拆路由与数据模型造成双倍回归面。 |
| **第三期** | **`v0.46.0`（已实施）** | **双栏可视化组卷工作台 + 真题集整卷导入深度整合**<br>- 重构手动组卷为左右双栏可视化组卷工作台（支持课程跨挂载题集模式与工坊 `past_papers` 单集模式、多维筛选勾选、实时大题/分值/排序/限时、模板大题级规则补齐缺口、一键另存/发布为 `past_papers` 真题集套卷含跨集深拷贝元数据清洗）；<br>- 整卷导入支持在真题集直接导入文本/文件并自动归组，也支持在课程整卷导入弹窗切换「存入课程试卷库」或「直接追加到真题集」；新增真题集套卷结构预览与 Markdown 导出（D23 考中防泄题与访客保护）。 | 零 DB Schema 变更（保持 `sqlite_20261222_04`）。 |
