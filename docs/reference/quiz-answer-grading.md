# Quiz answer grading

> 本 fork 在上游契约之后追加了「语义等价判分」一节（中文），其余为上游原文。

The submit API continues to accept `user_answer` as a string. Existing text answers retain case-insensitive, outer-whitespace-insensitive exact matching. Numeric-looking text is not automatically treated as a number: identifiers, versions and significant leading-zero strings keep their existing semantics.

Non-coding questions must have a non-blank reference answer before a submission can be graded. A missing, empty or whitespace-only reference returns HTTP 422 (`validation_error`), with no correctness result, practice/wrong-answer record, progress/mastery update, analytics event or background diagnosis. The ownership check runs first. Existing clients treat this as a submission failure rather than recording an incorrect attempt. Coding questions retain their separate grader, which may work without a reference answer. This check does not establish that a non-blank reference is a sufficient rubric for subjective answers.

For a `short_answer` or `fill_blank` question whose author explicitly wants numerical equality, set `problem_metadata.answer_type` to `"number"` in the generated/imported question payload. The shared annotation pipeline preserves and validates this opt-in. Other question types cannot opt into this mode. Omitting the field, or specifying `"text"`, retains text matching.

```json
{
  "question_type": "fill_blank",
  "question": "Calculate one plus one.",
  "correct_answer": "2",
  "explanation": "One plus one equals two.",
  "problem_metadata": {"answer_type": "number"}
}
```

Numeric mode compares finite decimal values exactly, including scientific notation: `2`, `2.0`, `+02.000` and `2e0` are equal. Comparison uses decimal arithmetic, not binary floats or a tolerance. Numeric zero survives annotation. Each scalar is limited to 200 characters after stripping surrounding whitespace. Non-finite values, expressions/fractions, unit-bearing values, separators such as commas/underscores, and malformed numbers are rejected. An invalid reference is rejected during payload validation and never produces a correct result in submission grading.

This does not classify existing questions or backfill metadata. The numeric mode itself adds no model calls; semantic grading is a separate path (next section).

Coding submissions require a JSON boolean `is_correct` verdict from their grader. Provider setup/call failures and unparseable, missing, or non-boolean verdicts return HTTP 503 (`llm_unavailable`), with no correctness result or learning-record side effects. The client can retry the same answer; a later successful verdict creates one attempt. Strings such as `"false"` and numbers such as `0` are not coerced to booleans. A valid `false` verdict and an empty code submission still count as incorrect. The ownership check remains before grading. This does not alter historical attempts or the configured LLM provider, and adds no extra model calls.

Free-response (extended written/essay) questions are not automatically graded until a rubric-based grading contract is implemented. Even with a non-blank reference, submissions return HTTP 422 (`validation_error`), without a correctness verdict or any attempt, wrong-answer, progress/mastery, analytics or background-diagnosis updates. Exact reference copies and paraphrases are both ungraded; `answer_type` metadata cannot opt these questions into text or numeric grading. Ownership is checked first. This prevents literal string comparison from inventing correctness, but does not add semantic grading, manual review, model calls or historical record cleanup. Short-answer and fill-blank matching remain unchanged and do not provide general semantic evaluation.

---

## 本 fork 判分演进（P2 / P3 / P5 / 访客模式，2026-12-19 更新）

自 `v0.22.0`（P3）起，`services/practice/grading.py::grade_problem_answer` 收口为薄委托层，全部题型规格与判分路由统一注册在 `apps/api/services/practice/question_types/`（`registry.py` + `graders.py`）。`POST /api/quiz/submit` 的完整判分顺序如下：

| # | 条件 | 判分方式 | 不可用/未命中时 |
|---|---|---|---|
| 1 | `question_type == "coding"` 且请求携带 `execution_evidence`（P5 `v0.26.0`） | `services/practice/problem_codes.py::grade_with_execution_evidence`（本地测试通过率 `passed / total`，`judge_mode="local_execution"`，**零 LLM**） | 确定性；`passed > total` 返回 422；`problem_version`/`content_hash` 漂移附带 `problem_version_drifted` 警告 |
| 2 | `question_type == "coding"`（无 `execution_evidence`） | `services/diagnosis/coding_grader.py`（LLM） | 503 `llm_unavailable`，**不落地任何记录** |
| 3 | `question_type == "select_all"` | 集合判分（顺序无关） | 确定性，无降级 |
| 4 | `question_type == "calculation"`（P2 `v0.23.0`） | 先走十进制精确数值/字面快路径；未命中且 `allow_llm=True` 时走 `services/diagnosis/structured_grader.py`（`temperature=0.0`，逐条 Rubric 打勾 + `hit_ratio >= 0.8` 收敛，`judge_mode="rubric_llm"`） | LLM 不可用 → 回落为 `is_correct=False` + 警告 `structured_grading_unavailable`（不阻断提交） |
| 5 | `problem_metadata.answer_type == "number"`（填空/简答） | 十进制精确等值 | 确定性，无降级 |
| 6 | 其余 `fill_blank` / `short_answer` | `answer.strip().lower() == reference.strip().lower()` | 未命中且 `allow_llm=True` 时进第 7 步 |
| 7 | 第 6 步未命中、非数值题、且作答非空 | `services/diagnosis/text_grader.py`（`temperature=0.0`，结构化 Rubric / 语义等价判分，输出 `result_score` / `quality_score` / `judge_points` / `judge_mode`） | LLM 不可用 → **回落到第 6 步结果** + 警告 `semantic_grading_unavailable` |

**访客模式判分契约（`v0.20.0` / `v0.21.1`）**：
- 访客全程零 LLM 消耗：凡 `requires_llm_grading=True` 或 `supports_auto_grading=False` 的题型（如 `coding`、`calculation`、`free_response`），`POST /api/quiz/submit` 直接返回 HTTP 422 `validation_error`；
- `fill_blank` / `short_answer` 传 `allow_llm=False`，仅执行确定性比对。

**`free_response` 定位**：在题型注册表中标记为 `supports_auto_grading=False`（`judge_mode="manual"`），`/submit` 仍 422 拦截，前端在练习视图中提供「查看参考答案与解析」支持自测。

**4 维评分落库（P2 `v0.23.0`）**：每次判分将 `result_score`、`quality_score`、`judge_points`、`judge_mode` 写入 `PracticeResult`（SQLite revision `sqlite_20261219_01`），并通过 `AnswerResponse` 透传前端 `QuizResult` 展示得分徽章与逐条 ✓/✗ 判分要点。

---

## v0.38.9 解答题「完整性」判分（2026-12-21）

对 `short_answer`（含 `calculation` 别名）且 **有解析（`explanation`）** 的题：

- 不再因为学生作答与 `correct_answer` 字面相等就给 `deterministic` 满分——那等于把解答题当填空题判；
- 把 `explanation` 作为 `reference_explanation`（Reference solution）传给 `grade_structured_answer`，rubric 采分点必须覆盖：公式/方法 → 关键中间步骤 → 最终数值 + 单位；
- 有 Reference solution 时 **所有采分点都命中才算对**（`hit_count == len(points)`）：只报最终答案（哪怕数值正确）会命中 0 个公式/步骤点 → `is_correct=False`；`result_score` 仍按命中率显示部分分；
- 无解析的题保持原行为（exact 快路径 / 0.8 阈值）；无 LLM（`allow_llm=False`）时仍回落 `manual`。

依据：2026-12-21 计网 19 道计算题（+1 道 short_answer）的判分要求「公式、步骤都要有」。
