# HANDOFF — 自用学习系统（OpenTutor fork）当前进度与交接

> **状态快照**：2026-12-04 20:05 (UTC+8)
> **分支**：`main` @ `dab833d`（已推送到 `origin`）
>
> **实时状态（20:05 只读复测）**：代码 `dab833d` 且工作区干净；后端 `:8000/api/health` = **200**；
> 前端 `:3001/` = **200**；`problem_srs` = **0 行**（新表已建、尚未被触发）；`learning_progress` = 1 行；
> `MemAvailable` ≈ **1.20 GiB**。
> ⚠️ 前端仍监听 `*:3001`（**全部网卡**），见 §7.4。
> **本文写给谁**：接手这个仓库的下一个人 / 下一个 AI。
> **阅读顺序**：本文 → `docs/PRD.md`（上游原意）→ `apps/api/services/progress/tracker.py`（第一刀改动所在）

---

## 0. 一句话现状

**上游能跑，通病已定位，最致命的一个（记忆状态串味）已经在代码层面修好并验证。**
现在缺的不是地基，是「让用户真正看到今日该复习什么」的那一层。

```
能跑通：上传/导入 → 出题 → 答题 → FSRS 排期 → 统计
已修好：题目级 FSRS（problem_srs），4 道题 = 4 条独立记忆状态
还没做：今日队列 API、首页改造、冲刺覆盖层、题型注册表、回填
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

`_apply_fsrs_review(db, user_id, course_id, problem_id, progress, is_correct)`：

1. **先**写题目级 `problem_srs`（`problem_id is None` 时跳过）
2. **再**跑上游原有的知识点级 `learning_progress`（**一字未改**）
3. 题目级那段包在 `try/except (SQLAlchemyError, ValueError, TypeError)` 里 —— **失败只记日志，不让答题主流程 500**

> 设计意图：这是一次「加表 + 加写」，**不是替换**。上游所有分析（mastery / BKT / gap）继续读 `learning_progress`，
> 所以这次改动的回归风险应当很低 —— 但**这一点还没被测试证明**，见 §5 的 T0。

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

---

## 5. 待办清单（按优先级，直接可开工）

### T0（先做，半天）—— 跑测试，证明没打断上游

```bash
cd apps/api && .venv/bin/python -m pytest -q
```

这次改动是「双写」，理论上无回归风险，但**回归风险 ≠ 0**。基线是什么样要先知道：

- 如果**改之前就红**：记下来，别试图全修
- 如果**改之后才红**：立刻回滚 `dab833d` 再想

### P1（1–2 天）—— `GET /api/today` + 首页今日队列（对应 A1 / M1 / D6）

**这是当前最高杠杆的一步。** 地基已经在了，但**没有任何地方读 `problem_srs`** ——表在空转。

```python
GET /api/today
→ {
    due:      [ {problem_id, course_id, title, next_review_at, overdue_days, ...} ],
    overdue:  [...],                     # next_review_at < now - 1d
    cards:    [...],                     # 来自 generated_assets JSON（§3.2 的第二条轨道）
    sprint_boosted: [...],               # P4 之后才有
    est_minutes: int,
    by_course:   [{course_id, name, due_count}]
  }
```

排序建议：`overdue_days DESC, next_review_at ASC, fsrs_stability ASC`（越容易忘的越靠前）。

**注意**：第一次实现可以**只做题目轨**，卡片轨留 `cards: []` 占位。不要为了「一屏完整」卡住。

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
- 目标形态：`question_types/<type>/{renderer, grader}`，前后端各一套注册。

### P4（2 天）—— 冲刺覆盖层 + 考后补偿（M2 / A2 / A3 / D3）

- `Course.exam_date` + `sprint_window_days`
- 只在**队列生成**时筛选排序，**不碰 `fsrs.py`**
- `POST /api/courses/{id}/post-exam-reset`：按低保持率强制重排一轮

### P5（2–3 天）—— practice-loop 回填（A6 / A7 / A8 / A9 / A10 / D5 / D8）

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
| M10-3 | ⏳ 待处理 | 三条轨道（表 / 表 / JSON）无法统一聚合 | 今日队列做多源聚合（§5 P1） |
| M10-4 | ⏳ 待处理 | `esbuild@0.28.2` / `unrs-resolver` 的 postinstall 被 npm 11 `allowScripts` 挡 | dev 可用（Turbopack）；**`next build` 前必须补** |
| M10-5 | 📝 记录 | 路由与直觉不符：`/courses` `/dashboard` `/review` 均 404 | 真实路由：`/`、`/course/[id]`、`/analytics`、`/new`、`/settings`、`/onboarding`、`/setup` |
| M10-6 | 📝 记录 | 宝塔环境的 npm cache 指向 root 拥有的目录 | `export npm_config_cache=<repo>/.npm-cache` |
| M10-7 | ⚠️ 安全 | `next dev` 默认绑 `0.0.0.0` | 必须加 `--hostname 127.0.0.1`，否则安全组一放通就裸奔公网 |
| M10-8 | 🔁 复现 | 沙箱里 `nohup &` 会被 `--die-with-parent` 杀 | 用托管后台任务 / tmux / systemd |
| M10-9 | 📝 记录 | 数据库不在仓库里，在 `~/.opentutor/data.db` | **备份必须单独覆盖这个路径** |
| M10-10 | 🔍 观察 | 无 LLM 时**首次**答题提交可能返回 503，重试即 200 | 大概率是 LLM 分类器冷启动 + 熔断器切换；**配好 key 后需复查是否消失** |
| M10-11 | ⚠️ 阻断 | `free_response` 被上游硬拒（`4530cb1`） | D4 的实现路径要重选（§3.3） |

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
- **前端本机尚未安装**（`apps/web/node_modules` 不存在）。要跑：`cd apps\web; npm ci`，然后 `npm run dev -- --hostname 127.0.0.1`（端口 3001）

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

### 7.4 一个仍然悬着的安全口子

实测监听状态：

```
LISTEN  127.0.0.1:8000     ← 后端，正确
LISTEN  *:3001             ← 前端，绑了全部网卡
```

`next dev` 默认就是 `*:3001`。目前靠**安全组没放通 3001** 兜着；一旦为了调试放通，dev server 直接暴露公网。

→ 正确做法：`npm run dev -- --hostname 127.0.0.1 --port 3001`，由 nginx 反代。
→ 生产环境用 `next start` 同理，不要用默认 host。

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
