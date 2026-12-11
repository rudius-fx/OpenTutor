# 规则匹配 vs LLM：边界清单

> 来源：从 `docs/handoff/HANDOFF.md` §12 抽出（2026-12-11 盘点），内容未改写，只把小节改成 1/2/3。
> 适用：全仓库。加新功能前先查这里 —— 别把确定性逻辑交给 LLM，也别用字面规则硬扛中文语义。

为避免今后重复踩「纯字面规则在中文真实学习场景下过死/误判」或「把本该确定性的安全与公式逻辑错交给 LLM」两类坑，将全仓库核心业务层的规则匹配点与已定策略固化于此：

## 1. 已升级或规划升级为「规则快速路径 + LLM 语义层」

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

## 2. 暂不动或另行架构解决

| 领域 | 代码位置 | 决策说明 |
|---|---|---|
| 站内笔记搜索 | `services/search/scoring.py` | CJK 2/3-gram + RRF 规则检索；未来提语义检索应接轻量 embedding provider（P3），不直接用对话 LLM 扫全文 |
| LOOM 概念混淆检测 | `services/loom_confusion.py` | 线上 `ENABLE_EXPERIMENTAL_LOOM=false`，暂不启用 |

## 3. 必须永久保留确定性规则（严禁改 LLM）

| 领域 | 代码位置 | 原因 |
|---|---|---|
| 客观题判分（单选 / 多选 / 判断 / 精确数值） | `services/practice/answers.py` | 100% 确定、0 延迟、0 误差 |
| JSON / CSV 解析与文件安全校验 | `services/practice/importer.py` | 10MB 流式截断、magic bytes、`.docx` zip-bomb、`.pdf` 页数上限必须严格确定 |
| 题干去重与元数据合法性校验 | `services/practice/annotation.py` | 防脏数据落库与重复题 |
| Obsidian Markdown 标题切树与题目回挂 | `services/ingestion/dispatch.py` | 同步必须幂等且毫秒级，改 LLM 会导致目录树漂移与进度断挂 |
| SSE 流式协议标记解析 | `services/agent/marker_parser.py` | `[TOOL_START:]`/`[ACTION:]` 内部协议帧 |
| FSRS 间隔公式与冲刺排序 | `services/spaced_repetition/fsrs.py`、`services/sprint.py` | 决策 D3 明确禁止破坏 FSRS 数学确定性 |
