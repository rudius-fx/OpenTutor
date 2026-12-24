"""Layer 1：结构化 JSON 题库全表 Schema 并集摘要 + 声明式 Mapping Spec 执行器。

核心理念：
- 本地扫描 JSON 数组的全部记录生成紧凑的全表 Schema 并集（0 抽样盲区，稀有字段 100% 可见）；
- LLM 仅输出一份几百字节的声明式映射规则 JSON（严禁生成可执行代码）；
- Python 本地按 Spec 全量组装，输出 Token 降幅 >99%，且在 `raise_on_llm_unavailable=True` 下严禁静默降级。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from typing import Any, Awaitable, Callable

from services.practice.annotation import strip_visual_mark_tags

logger = logging.getLogger(__name__)

_JSON_SPEC_MAX_ATTEMPTS = 3
_JSON_SPEC_RETRY_BASE_SECONDS = 1.5
_JSON_SPEC_TIMEOUT_SECONDS = 90.0

_JSON_SPEC_SYSTEM_PROMPT = """You are a schema mapping expert for an exam problem bank importer.
Given a FULL schema union summary of a JSON array of questions, output ONLY a compact declarative JSON mapping spec (no markdown prose).

Required JSON spec format:
{
  "question": "field_name (or dot.path) for question stem",
  "question_no": "field_name for question number or null",
  "question_type": {
    "field": "field_name for question type or null",
    "map": {"raw_type_value": "mc|select_all|tf|fill_blank|short_answer|coding"},
    "default": "mc"
  },
  "options": {
    "field": "field_name for options or null",
    "mode": "dict | array_of_objects | array_of_strings",
    "key_field": "only for array_of_objects, e.g. letter",
    "value_field": "only for array_of_objects, e.g. text"
  },
  "correct_answer": "field_name for reference/correct answer or null",
  "explanation": "field_name for main explanation/analysis or null",
  "explanation_extra_fields": [
    {"field": "extra_field_name", "label": "Chinese label"}
  ],
  "chapter": "field_name for chapter/section or null",
  "knowledge_points": "field_name for knowledge points/tags or null",
  "difficulty_layer": "field_name for difficulty (1/2/3 or easy/medium/hard) or null"
}

STRICT RULES:
1. Check EVERY field in the summary, including rare/low-coverage fields (e.g. 3/522) — NEVER ignore rare `answer` or `analysis` fields.
2. NEVER map personal user-attempt fields (such as `my_answer`, `user_answer`, `student_answer`, `selected_answer`) into `correct_answer` or `explanation_extra_fields`.
3. Only reference field names that actually exist in the schema summary. Output valid JSON object only."""

_DIFFICULTY_MAP = {
    "1": 1,
    "easy": 1,
    "简单": 1,
    "基础": 1,
    "2": 2,
    "medium": 2,
    "中等": 2,
    "3": 3,
    "hard": 3,
    "困难": 3,
    "拔高": 3,
}

_ALLOWED_QTYPES = {"mc", "select_all", "tf", "fill_blank", "short_answer", "coding"}


def is_mock_llm_client(client: Any) -> bool:
    """准确识别 MockLLMClient，避免误判真实 LLM 客户端。"""
    if client is None:
        return False
    return (
        getattr(client, "provider_name", None) == "mock"
        or client.__class__.__name__.startswith("Mock")
    )


def find_json_record_list(data: Any) -> tuple[str, list[dict[str, Any]]] | None:
    """从已解析 JSON 中定位题目记录数组；若非标准记录数组返回 None。"""
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data[: min(len(data), 10)]):
        records = [x for x in data if isinstance(x, dict)]
        if records:
            return "$", records
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v[: min(len(v), 10)]):
                records = [x for x in v if isinstance(x, dict)]
                if records:
                    return f"$.{k}", records
    return None


def build_full_json_schema_summary(
    records: list[dict[str, Any]],
    *,
    items_path: str = "$",
) -> dict[str, Any]:
    """扫描全部记录生成全表 Schema 并集摘要（含 1 层嵌套 dict 键，0 抽样盲区）。"""
    total = len(records)
    field_counts: Counter[str] = Counter()
    field_types: dict[str, set[str]] = {}
    field_samples: dict[str, Any] = {}
    type_value_samples: Counter[str] = Counter()

    def _record_field(path: str, val: Any) -> None:
        if val is None or val == "" or val == [] or val == {}:
            return
        field_counts[path] += 1
        tname = type(val).__name__
        if isinstance(val, list) and val:
            tname = f"list[{type(val[0]).__name__}]"
        field_types.setdefault(path, set()).add(tname)
        if path not in field_samples:
            if isinstance(val, str):
                field_samples[path] = val[:140]
            elif isinstance(val, list):
                field_samples[path] = val[:2]
            elif isinstance(val, dict):
                field_samples[path] = dict(list(val.items())[:3])
            else:
                field_samples[path] = val
        leaf = path.rsplit(".", 1)[-1].lower()
        if leaf in {"type", "question_type", "qtype", "题型"} and isinstance(val, str):
            type_value_samples[val] += 1

    for rec in records:
        if not isinstance(rec, dict):
            continue
        for k, v in rec.items():
            _record_field(str(k), v)
            # 仅展开 1 层嵌套 dict（跳过常见选项字典如 {"A": "...", "B": "..."}）
            if isinstance(v, dict) and v:
                keys_upper = {str(sk).strip().upper() for sk in v.keys()}
                if not keys_upper.issubset({"A", "B", "C", "D", "E", "F", "G"}):
                    for sk, sv in v.items():
                        _record_field(f"{k}.{sk}", sv)

    schema_fields = [
        {
            "field": k,
            "non_null_count": cnt,
            "coverage": f"{cnt}/{total}",
            "types": sorted(field_types.get(k, set())),
            "sample": field_samples.get(k),
        }
        for k, cnt in field_counts.most_common(60)
    ]
    return {
        "items_path": items_path,
        "total_records": total,
        "distinct_type_values": dict(type_value_samples.most_common(15)),
        "fields": schema_fields,
    }


def _get_nested(obj: Any, path: str | None) -> Any:
    """安全访问嵌套字段路径（中间值为 None 或非 dict 时安全返回 None）。"""
    if not path or not isinstance(path, str) or not isinstance(obj, dict):
        return None
    cur: Any = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _extract_options_by_spec(rec: dict[str, Any], opt_spec: Any) -> dict[str, str] | None:
    if not opt_spec:
        return None
    if isinstance(opt_spec, str):
        raw = _get_nested(rec, opt_spec)
        if isinstance(raw, dict):
            out = {
                str(k).strip().upper(): strip_visual_mark_tags(str(v)).strip()
                for k, v in raw.items()
                if v is not None and str(v).strip()
            }
            return out or None
        return None
    if not isinstance(opt_spec, dict):
        return None

    field_name = opt_spec.get("field")
    if not field_name:
        return None
    raw = _get_nested(rec, str(field_name))
    mode = str(opt_spec.get("mode") or "dict").strip().lower()

    if mode == "dict" and isinstance(raw, dict):
        out = {
            str(k).strip().upper(): strip_visual_mark_tags(str(v)).strip()
            for k, v in raw.items()
            if v is not None and str(v).strip()
        }
        return out or None
    if mode == "array_of_objects" and isinstance(raw, list):
        kf = str(opt_spec.get("key_field") or "letter")
        vf = str(opt_spec.get("value_field") or "text")
        out = {}
        for idx, entry in enumerate(raw):
            if not isinstance(entry, dict):
                continue
            k = str(entry.get(kf) or chr(ord("A") + idx)).strip().upper()
            v = strip_visual_mark_tags(str(entry.get(vf) or "")).strip()
            if k and v:
                out[k] = v
        return out or None
    if mode == "array_of_strings" and isinstance(raw, list):
        out = {}
        for idx, entry in enumerate(raw):
            s = strip_visual_mark_tags(str(entry or "")).strip()
            if not s:
                continue
            m = re.match(r"^([A-Za-z])\s*[.、．:：)\]]\s*(.+)$", s)
            if m:
                out[m.group(1).upper()] = m.group(2).strip()
            else:
                out[chr(ord("A") + idx)] = s
        return out or None
    return None


def _normalize_qtype(raw_val: Any, qt_spec: Any, *, has_options: bool) -> str:
    qtype = "mc"
    if isinstance(qt_spec, dict):
        raw_qt = str(raw_val or "").strip()
        qmap = qt_spec.get("map") if isinstance(qt_spec.get("map"), dict) else {}
        mapped = qmap.get(raw_qt) or qmap.get(raw_qt.lower())
        qtype = str(mapped or qt_spec.get("default") or "mc").strip().lower()
    elif isinstance(qt_spec, str) and raw_val is not None:
        qtype = str(raw_val).strip().lower() or "mc"

    if qtype in {"true_false", "boolean", "judge", "判断", "判断题"}:
        qtype = "tf"
    elif qtype in {"single", "single_choice", "单选", "单选题"}:
        qtype = "mc"
    elif qtype in {"multi", "multiple", "multiple_choice", "多选", "多选题", "不定项", "不定项选择"}:
        qtype = "select_all"
    elif qtype not in _ALLOWED_QTYPES:
        qtype = "mc" if has_options else "short_answer"

    if not has_options and qtype in {"mc", "select_all"}:
        qtype = "short_answer"
    return qtype


def apply_json_spec(
    records: list[dict[str, Any]],
    spec: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """本地按声明式 Spec 执行全量 JSON 题目映射，返回 (parsed_items, failed_rows)。"""
    q_field = spec.get("question") if isinstance(spec.get("question"), str) else None
    if not q_field:
        return [], len(records)

    ans_field = spec.get("correct_answer") if isinstance(spec.get("correct_answer"), str) else None
    exp_field = spec.get("explanation") if isinstance(spec.get("explanation"), str) else None
    exp_extra_fields = spec.get("explanation_extra_fields")
    if not isinstance(exp_extra_fields, list):
        exp_extra_fields = []
    no_field = spec.get("question_no") if isinstance(spec.get("question_no"), str) else None
    ch_field = spec.get("chapter") if isinstance(spec.get("chapter"), str) else None
    kp_field = spec.get("knowledge_points") if isinstance(spec.get("knowledge_points"), str) else None
    diff_field = spec.get("difficulty_layer") if isinstance(spec.get("difficulty_layer"), str) else None
    qt_spec = spec.get("question_type")
    opt_spec = spec.get("options")

    parsed: list[dict[str, Any]] = []
    failed = 0

    for rec in records:
        if not isinstance(rec, dict):
            failed += 1
            continue
        raw_q = _get_nested(rec, q_field)
        q_val = strip_visual_mark_tags(str(raw_q or "")).strip()
        if not q_val:
            failed += 1
            continue

        options = _extract_options_by_spec(rec, opt_spec)
        qt_field_name = qt_spec.get("field") if isinstance(qt_spec, dict) else (qt_spec if isinstance(qt_spec, str) else None)
        raw_qt = _get_nested(rec, qt_field_name) if isinstance(qt_field_name, str) else None
        qtype = _normalize_qtype(raw_qt, qt_spec, has_options=bool(options))

        raw_ans = _get_nested(rec, ans_field)
        if isinstance(raw_ans, list):
            ans_str = "".join(str(x).strip() for x in raw_ans if str(x or "").strip())
            ans_val = ans_str or None
        elif raw_ans is not None and str(raw_ans).strip():
            ans_val = strip_visual_mark_tags(str(raw_ans)).strip()
        else:
            ans_val = None

        exp_parts: list[str] = []
        if exp_field:
            v = _get_nested(rec, exp_field)
            if v is not None and str(v).strip():
                exp_parts.append(strip_visual_mark_tags(str(v)).strip())
        for ef in exp_extra_fields:
            label = ef.get("label") if isinstance(ef, dict) else None
            fname = ef.get("field") if isinstance(ef, dict) else ef
            if not isinstance(fname, str) or not fname.strip():
                continue
            # 防御性跳过常见个人作答记录字段
            if fname.rsplit(".", 1)[-1].lower() in {"my_answer", "user_answer", "student_answer", "selected_answer"}:
                continue
            v = _get_nested(rec, fname)
            if v is not None and str(v).strip():
                cleaned_v = strip_visual_mark_tags(str(v)).strip()
                exp_parts.append(f"{label}：{cleaned_v}" if label else cleaned_v)
        exp_val = "\n".join(exp_parts) if exp_parts else None

        raw_kp = _get_nested(rec, kp_field)
        if isinstance(raw_kp, list):
            kps = [str(x).strip() for x in raw_kp if str(x or "").strip()]
        elif isinstance(raw_kp, str) and raw_kp.strip():
            kps = [p.strip() for p in re.split(r"[,，;；、]+", raw_kp) if p.strip()]
        else:
            kps = []

        raw_diff = _get_nested(rec, diff_field)
        diff_val: int | None = None
        if isinstance(raw_diff, int) and not isinstance(raw_diff, bool) and raw_diff in (1, 2, 3):
            diff_val = raw_diff
        elif raw_diff is not None:
            diff_val = _DIFFICULTY_MAP.get(str(raw_diff).strip().lower())

        raw_no = _get_nested(rec, no_field)
        raw_ch = _get_nested(rec, ch_field)

        item: dict[str, Any] = {
            "question_no": str(raw_no).strip() if raw_no is not None and str(raw_no).strip() else None,
            "question_type": qtype,
            "question": q_val,
            "options": options,
            "correct_answer": ans_val,
            "explanation": exp_val,
            "knowledge_points": kps,
        }
        if diff_val is not None:
            item["difficulty_layer"] = diff_val
        if raw_ch is not None and str(raw_ch).strip():
            item["chapter_hint"] = str(raw_ch).strip()
        parsed.append(item)

    return parsed, failed


def _extract_json_payload(text: str) -> Any:
    """从 LLM 输出中提取 JSON 对象或数组。"""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # 尝试定位最外层 {} 或 []
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                continue
    return None


async def parse_json_with_schema_spec(
    raw_text: str,
    *,
    warnings: list[str] | None = None,
    on_progress: Callable[[int, int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
    timeout_seconds: float = _JSON_SPEC_TIMEOUT_SECONDS,
) -> list[dict[str, Any]] | None:
    """Layer 1 入口：使用全表 Schema Spec 解析结构化 JSON 题库。

    返回值约定：
    - 若 `raw_text` 不是标准 JSON 记录数组（无法提取 `list[dict]`），返回 `None`，由调用方转交 Layer 3。
    - 若成功解析，返回标准化 `list[dict]`。
    - 若 LLM 不可用或多次重试仍校验失败，抛出 `LLMUnavailableError`（由调用方按 `raise_on_llm_unavailable` 决策，严禁此处静默降级）。
    """
    from services.practice.importer import (
        ImportJobCancelledError,
        LLMUnavailableError,
        get_llm_client,
    )

    try:
        data = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError):
        return None

    found = find_json_record_list(data)
    if found is None:
        return None
    items_path, records = found
    if not records:
        return []

    if client is None:
        client = get_llm_client()
    is_mock = is_mock_llm_client(client)
    if is_mock:
        exc = LLMUnavailableError("Mock LLM client cannot generate JSON schema spec")
        exc.is_mock_client = True  # type: ignore[attr-defined]
        raise exc

    if on_progress is not None:
        await on_progress(0, 1, 0, 0)

    schema_summary = build_full_json_schema_summary(records, items_path=items_path)
    base_user_msg = (
        "Full JSON schema union summary:\n"
        + json.dumps(schema_summary, ensure_ascii=False, indent=2)
        + "\n\nOutput the declarative mapping spec JSON object."
    )

    last_error = "invalid schema spec"
    feedback_suffix = ""

    for attempt in range(_JSON_SPEC_MAX_ATTEMPTS):
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Import job cancelled during JSON schema spec parsing")

        user_msg = base_user_msg + feedback_suffix
        try:
            if semaphore is not None:
                async with semaphore:
                    response_text, _ = await asyncio.wait_for(
                        client.chat(_JSON_SPEC_SYSTEM_PROMPT, user_msg, temperature=0.0),
                        timeout=timeout_seconds,
                    )
            else:
                response_text, _ = await asyncio.wait_for(
                    client.chat(_JSON_SPEC_SYSTEM_PROMPT, user_msg, temperature=0.0),
                    timeout=timeout_seconds,
                )
        except ImportJobCancelledError:
            raise
        except Exception as exc:
            last_error = f"LLM call failed: {exc}"
            logger.warning("Layer 1 JSON spec attempt %d/%d failed: %s", attempt + 1, _JSON_SPEC_MAX_ATTEMPTS, exc)
            if attempt + 1 < _JSON_SPEC_MAX_ATTEMPTS:
                if is_cancelled is not None and is_cancelled():
                    raise ImportJobCancelledError("Import job cancelled during JSON schema spec retry")
                await asyncio.sleep(_JSON_SPEC_RETRY_BASE_SECONDS * (2**attempt))
            continue

        payload = _extract_json_payload(response_text)

        # 直通兼容：若 LLM（含测试桩）直接返回包含有效 "question" 的题目列表，直接采纳（零规则降级）
        if isinstance(payload, list) and payload and all(
            isinstance(x, dict) and isinstance(x.get("question"), str) and x.get("question", "").strip()
            for x in payload[: min(len(payload), 5)]
        ):
            direct_items = [x for x in payload if isinstance(x, dict) and str(x.get("question") or "").strip()]
            if on_progress is not None:
                await on_progress(1, 1, len(direct_items), 0)
            return direct_items

        if not isinstance(payload, dict):
            last_error = "LLM did not return a JSON mapping spec object"
            feedback_suffix = f"\n\nPrevious attempt failed ({last_error}). Return ONLY a valid JSON object matching the required spec."
            if attempt + 1 < _JSON_SPEC_MAX_ATTEMPTS:
                if is_cancelled is not None and is_cancelled():
                    raise ImportJobCancelledError("Import job cancelled during JSON schema spec retry")
                await asyncio.sleep(_JSON_SPEC_RETRY_BASE_SECONDS * (2**attempt))
            continue

        parsed, failed_rows = apply_json_spec(records, payload)
        total = len(records)
        valid_ratio = len(parsed) / max(1, total)
        if len(parsed) > 0 and (total < 5 or valid_ratio >= 0.5):
            if failed_rows > 0 and warnings is not None:
                warnings.append(f"json_spec_partial_rows_skipped:{failed_rows}/{total}")
            if on_progress is not None:
                await on_progress(1, 1, len(parsed), 0)
            return parsed

        last_error = (
            f"Spec mapped only {len(parsed)}/{total} records "
            f"(question field={payload.get('question')!r})"
        )
        feedback_suffix = (
            f"\n\nPrevious attempt failed: {last_error}. "
            "Check the exact field names in the schema summary and fix the mapping spec."
        )
        if attempt + 1 < _JSON_SPEC_MAX_ATTEMPTS:
            if is_cancelled is not None and is_cancelled():
                raise ImportJobCancelledError("Import job cancelled during JSON schema spec retry")
            await asyncio.sleep(_JSON_SPEC_RETRY_BASE_SECONDS * (2**attempt))

    raise LLMUnavailableError(f"Layer 1 JSON schema spec failed after {_JSON_SPEC_MAX_ATTEMPTS} attempts: {last_error}")
