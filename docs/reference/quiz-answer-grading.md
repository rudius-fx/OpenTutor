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

## 语义等价判分（`fill_blank` / `short_answer`，本 fork 新增 2026-12）

非数值的填空题与简答题**不是纯字面比对**。判分顺序在 `services/practice/grading.py::grade_problem_answer`：

| # | 条件 | 判分方式 | 不可用/未命中时 |
|---|---|---|---|
| 1 | `question_type == "coding"` | `services/diagnosis/coding_grader.py`（LLM） | 503 `llm_unavailable`，**不落地任何记录** |
| 2 | `question_type == "select_all"` | 集合判分（顺序无关） | 确定性，无降级 |
| 3 | `problem_metadata.answer_type == "number"` | 十进制精确等值 | 确定性，无降级 |
| 4 | 其余填充/简答 | `answer.strip().lower() == reference.strip().lower()` | 未命中则进第 5 步 |
| 5 | 第 4 步未命中、非数值题、且作答非空 | `services/diagnosis/text_grader.py` LLM 语义等价 | LLM 不可用 → **回落到第 4 步结果** + 警告 `semantic_grading_unavailable` |

**语义层的契约**（`grade_text_answer_semantic`）：

- 只判「等价 / 不等价」，要求返回 `{"is_correct": bool, "feedback": str}`；不是布尔就按「不可用」处理，不猜
- **接受**：同义表述、合理缩写、参考答案括号或斜杠里的**任一**等价项（`假（或 0）` 接受 `0` 或 `假`）
- **拒绝**：错误数值、相反逻辑、缺关键点、易混符号（C 的 `'\0'` ≠ 字符 `'0'`）
- 超时 **10s**（`DEFAULT_TEXT_GRADING_TIMEOUT_SECONDS`）
- **没有真实 provider，或客户端是 `MockLLMClient`，直接抛 `LLMUnavailableError`** —— 绝不做假判
- 作答为空 → 不调 LLM，直接 `is_correct=False`

**与 coding 的关键差别**：coding 判分不可用 → **503，用户答案不落地**；语义文本判分不可用 → **不阻断答题**，按精确比对结果落库并记 `semantic_grading_unavailable` 警告。
这是 `v0.8.3` 的止血取舍：离线或无 key 时仍要能作答，代价是「语义层临时挂了」和「真的判错」在响应里长得一样，只能靠 warning 区分。

**反馈透传**：语义层的 `feedback` 经 `GradeOutcome.feedback` → `AnswerResponse.grading_feedback` 到前端（`v0.9.3` 修的 bug 是这里读错了字段名）。

**`free_response` 不适用**：它在进入判分前就被 422 拦掉（见上一节），语义层救不回来。
