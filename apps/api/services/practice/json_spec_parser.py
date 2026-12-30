"""Layer 1：结构化题库（JSON 数组 & Markdown 表格）全表 Schema 并集摘要 + 声明式 Mapping Spec 执行器。

核心理念：
- 本地扫描全部记录生成紧凑的全表 Schema 并集（0 抽样盲区，稀有字段 100% 可见）；
- LLM 仅输出一份几百字节的声明式映射规则 JSON（严禁生成可执行代码）；
- Python 本地按 Spec 全量组装，输出 Token 降幅 >99%，支持显式拒绝非题库表（`is_question_bank_table: false`），
  遇到 401/402/403 致命错误立即快速失败，且在 `raise_on_llm_unavailable=True` 下严禁静默降级。
"""

from __future__ import annotations

import asyncio
from collections import Counter
import json
import logging
import re
from typing import Any, Awaitable, Callable

from services.llm.errors import is_fatal_llm_error
from services.practice.annotation import strip_visual_mark_tags

logger = logging.getLogger(__name__)

_JSON_SPEC_MAX_ATTEMPTS = 3
_JSON_SPEC_RETRY_BASE_SECONDS = 1.5
_JSON_SPEC_TIMEOUT_SECONDS = 90.0

_JSON_SPEC_SYSTEM_PROMPT = """You are a schema mapping expert for an exam problem bank importer.
Given a FULL schema union summary of a structured record array (JSON array or Markdown table rows), output ONLY a compact declarative JSON mapping spec (no markdown prose).

If the schema and sample values clearly represent a NON-question table (e.g. a student/routing/truth/summary/score table rather than actual exam questions), return ONLY:
{"is_question_bank_table": false}

Otherwise, return the exact mapping spec JSON object:
{
  "is_question_bank_table": true,
  "question": "field_name (or dot.path) for question stem",
  "question_extra_fields": [
    {"field": "extra_stem_field_name", "label": "Chinese label (e.g. 题目要求, 运行要求)"}
  ],
  "question_no": "field_name for question number or null",
  "question_type": {
    "field": "field_name for question type or null",
    "map": {"raw_type_value": "mc|select_all|tf|fill_blank|short_answer|coding"},
    "default": "mc"
  },
  "options": {
    "field": "field_name for options or null",
    "mode": "dict | array_of_objects | array_of_strings | delimited_string",
    "key_field": "only for array_of_objects, e.g. letter",
    "value_field": "only for array_of_objects, e.g. text"
  },
  "correct_answer": "field_name for reference/correct answer or null",
  "explanation": "field_name for main explanation/analysis or null",
  "explanation_extra_fields": [
    {"field": "extra_field_name", "label": "Chinese label (e.g. 评分要点)"}
  ],
  "chapter": "field_name for chapter/section or null",
  "knowledge_points": "field_name for knowledge points/tags or null",
  "difficulty_layer": "field_name for difficulty (1/2/3 or easy/medium/hard/基础/理解/应用) or null"
}

STRICT RULES:
1. Check EVERY field in the summary, including rare/low-coverage fields (e.g. 3/522) — NEVER ignore rare `answer`, `analysis`, `题目要求`, `运行要求`, or `评分要点` fields.
2. NEVER map personal user-attempt fields (such as `my_answer`, `user_answer`, `student_answer`, `selected_answer`) into `correct_answer`, `question_extra_fields`, or `explanation_extra_fields`.
3. NEVER map answer/explanation fields into `question_extra_fields`.
4. If the `options` field stores all choices in one string (e.g. `"A. xxx；B. yyy；C. zzz；D. www"`), set `"mode": "delimited_string"`.
5. If `_section_heading` only contains question-type headings (e.g. `"一、判断题"`, `"二、单选题"`), set `"chapter": null`.
6. Only reference field names that actually exist in the schema summary. Output valid JSON object only."""

_DIFFICULTY_MAP = {
    "1": 1,
    "easy": 1,
    "简单": 1,
    "基础": 1,
    "易": 1,
    "识记": 1,
    "2": 2,
    "medium": 2,
    "中等": 2,
    "中": 2,
    "理解": 2,
    "3": 3,
    "hard": 3,
    "困难": 3,
    "拔高": 3,
    "较难": 3,
    "难": 3,
    "应用": 3,
    "综合": 3,
}

_ALLOWED_QTYPES = {"mc", "select_all", "tf", "fill_blank", "short_answer", "coding"}

_BUILTIN_QTYPE_ALIASES: dict[str, str] = {
    "mc": "mc",
    "single": "mc",
    "single_choice": "mc",
    "choice": "mc",
    "单选": "mc",
    "单选题": "mc",
    "单项选择": "mc",
    "单项选择题": "mc",
    "select_all": "select_all",
    "multi": "select_all",
    "multiple": "select_all",
    "multiple_choice": "select_all",
    "多选": "select_all",
    "多选题": "select_all",
    "多项选择": "select_all",
    "多项选择题": "select_all",
    "不定项": "select_all",
    "不定项选择": "select_all",
    "不定项选择题": "select_all",
    "tf": "tf",
    "true_false": "tf",
    "boolean": "tf",
    "judge": "tf",
    "判断": "tf",
    "判断题": "tf",
    "是非题": "tf",
    "fill_blank": "fill_blank",
    "fill": "fill_blank",
    "blank": "fill_blank",
    "cloze": "fill_blank",
    "填空": "fill_blank",
    "填空题": "fill_blank",
    "short_answer": "short_answer",
    "essay": "short_answer",
    "open": "short_answer",
    "calculation": "short_answer",
    "简答": "short_answer",
    "简答题": "short_answer",
    "问答": "short_answer",
    "问答题": "short_answer",
    "解答": "short_answer",
    "解答题": "short_answer",
    "计算": "short_answer",
    "计算题": "short_answer",
    "分析": "short_answer",
    "分析题": "short_answer",
    "论述": "short_answer",
    "论述题": "short_answer",
    "综合题": "short_answer",
    "应用题": "short_answer",
    "coding": "coding",
    "code": "coding",
    "programming": "coding",
    "编程": "coding",
    "编程题": "coding",
    "代码": "coding",
    "代码题": "coding",
    "程序": "coding",
    "程序设计题": "coding",
}

_PLACEHOLDER_VALUES = frozenset(
    {"", "-", "--", "—", "——", "无", "无。", "暂无", "n/a", "na", "none", "null"}
)
_PERSONAL_ANSWER_FIELDS = frozenset(
    {"my_answer", "user_answer", "student_answer", "selected_answer"}
)

_BR_RE = re.compile(r"<\s*br\s*/?\s*>", flags=re.IGNORECASE)
_OPT_LEADING_LABEL_RE = re.compile(r"^([A-Ha-h])\s*[.、．:：)\]]\s*(.+)$", flags=re.DOTALL)
# 策略 2 标签锚点：ASCII `.`/`:` 后必须为空白或非 ASCII 字符，拒绝误切 `B.name` / `B.1` / `C:\path`
_OPT_ANCHOR_SCAN_RE = re.compile(
    r"(?:^|[;；\n\r\t|]\s*|[ \u3000]+)([A-H])(?:[、．：)\]]\s*|[.:](?:\s+|(?=[^\x00-\x7f])))"
)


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
        if path == "_row_order":
            return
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
        if leaf in {"type", "question_type", "qtype", "题型", "类型", "题目类型"} and isinstance(val, str):
            type_value_samples[val] += 1

    for rec in records:
        if not isinstance(rec, dict):
            continue
        for k, v in rec.items():
            _record_field(str(k), v)
            # 仅展开 1 层嵌套 dict（跳过常见选项字典如 {"A": "...", "B": "..."}）
            if isinstance(v, dict) and v:
                keys_upper = {str(sk).strip().upper() for sk in v.keys()}
                if not keys_upper.issubset({"A", "B", "C", "D", "E", "F", "G", "H"}):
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


def _parse_delimited_options_string(raw: str) -> dict[str, str] | None:
    """稳健拆分单字符串格式的选项列（支持 `<br>`、`；`、`;`、换行、空白分隔与 `A-H`）。

    策略 1（显式统一分隔符优先）：依次尝试按 `\\n`、`；`、`;` 切分，若切出 >= 2 段且全部以严格递增
    字母（`A, B, C, ...`）开头，直接采纳，杜绝选项正文内出现 `B.` 导致提前截断。
    策略 2（标签锚点单调扫描兜底）：扫描严格边界的选项锚点（ASCII `.`/`:` 后要求空白或非 ASCII，
    避免误切 `B.name` / `B.1` / `C:\\path`），从 `A` 开始按字母严格单调递增切分。
    """
    text = _BR_RE.sub("\n", strip_visual_mark_tags(raw or "")).strip()
    if not text:
        return None

    # 若本身是 JSON 字符串（如 '{"A":"..."}' 或 '["A. ..."]'），先尝试结构化解析
    if (text.startswith("{") and text.endswith("}")) or (text.startswith("[") and text.endswith("]")):
        try:
            loaded = json.loads(text)
            if isinstance(loaded, dict):
                out = {
                    str(k).strip().upper(): strip_visual_mark_tags(str(v)).strip()
                    for k, v in loaded.items()
                    if v is not None and str(v).strip()
                }
                if len(out) >= 2:
                    return out
            elif isinstance(loaded, list):
                out = {}
                for idx, entry in enumerate(loaded):
                    s = strip_visual_mark_tags(str(entry or "")).strip()
                    if not s:
                        continue
                    m = _OPT_LEADING_LABEL_RE.match(s)
                    if m:
                        out[m.group(1).upper()] = m.group(2).strip()
                    else:
                        out[chr(ord("A") + idx)] = s
                if len(out) >= 2:
                    return out
        except json.JSONDecodeError:
            pass

    # 策略 1：显式统一分隔符优先
    for sep_pattern in (r"\n+", r"[；;]+"):
        parts = [p.strip() for p in re.split(sep_pattern, text) if p.strip()]
        if len(parts) < 2:
            continue
        parsed_s1: dict[str, str] = {}
        expected_ord = ord("A")
        all_match = True
        for part in parts:
            m = _OPT_LEADING_LABEL_RE.match(part)
            if not m:
                all_match = False
                break
            letter = m.group(1).upper()
            val = m.group(2).strip().rstrip(";；").strip()
            if ord(letter) != expected_ord or not val:
                all_match = False
                break
            parsed_s1[letter] = val
            expected_ord += 1
        if all_match and len(parsed_s1) >= 2:
            return parsed_s1

    # 策略 2：标签锚点按字母严格单调递增扫描（防 `B.name` / `C:\path` 误切）
    anchors: list[tuple[str, int, int]] = []
    expected_ord = ord("A")
    for m in _OPT_ANCHOR_SCAN_RE.finditer(text):
        letter = m.group(1).upper()
        if ord(letter) == expected_ord:
            anchors.append((letter, m.start(), m.end()))
            expected_ord += 1
    if len(anchors) < 2:
        return None

    out_s2: dict[str, str] = {}
    for idx, (letter, _start, content_start) in enumerate(anchors):
        content_end = anchors[idx + 1][1] if idx + 1 < len(anchors) else len(text)
        val = text[content_start:content_end].strip().rstrip(";；").strip()
        if val:
            out_s2[letter] = val
    return out_s2 if len(out_s2) >= 2 else None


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
        if isinstance(raw, str):
            return _parse_delimited_options_string(raw)
        if isinstance(raw, list):
            out = {}
            for idx, entry in enumerate(raw):
                s = strip_visual_mark_tags(str(entry or "")).strip()
                if not s:
                    continue
                m = _OPT_LEADING_LABEL_RE.match(s)
                if m:
                    out[m.group(1).upper()] = m.group(2).strip()
                else:
                    out[chr(ord("A") + idx)] = s
            return out or None
        return None
    if not isinstance(opt_spec, dict):
        return None

    field_name = opt_spec.get("field")
    if not field_name:
        return None
    raw = _get_nested(rec, str(field_name))
    if raw is None or raw == "":
        return None

    # 无论 LLM 将 mode 填为什么，只要字段值本身是字符串即容错走字符串选项解析
    if isinstance(raw, str):
        return _parse_delimited_options_string(raw)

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
            m = _OPT_LEADING_LABEL_RE.match(s)
            if m:
                out[m.group(1).upper()] = m.group(2).strip()
            else:
                out[chr(ord("A") + idx)] = s
        return out or None
    return None


def _normalize_qtype(raw_val: Any, qt_spec: Any, *, has_options: bool) -> str:
    """按严格优先级归一化题型，并区分显式声明与缺省回退：

    1. 若 `raw_val` 非空：优先查 `qt_spec["map"]`；未命中再查内置中英文别名表及 `_ALLOWED_QTYPES`；
    2. 均未命中时才回退 `qt_spec["default"]`（此时 `is_explicit=False`）；
    3. 当无选项且题型为 `mc`/`select_all` 时：
       - 仅对 `is_explicit=False` 回退为 `short_answer`（兼容无题型列简答 JSON）；
       - 对显式声明的 `mc`/`select_all` 保留原题型，交由下游严格校验拦截，杜绝静默篡改入库。
    """
    raw_qt = str(raw_val or "").strip()
    raw_qt_low = raw_qt.lower()
    is_explicit = False
    qtype: str | None = None

    if raw_qt:
        if isinstance(qt_spec, dict):
            qmap = qt_spec.get("map") if isinstance(qt_spec.get("map"), dict) else {}
            mapped = qmap.get(raw_qt) or qmap.get(raw_qt_low)
            if mapped is not None and str(mapped).strip():
                cand = str(mapped).strip().lower()
                qtype = _BUILTIN_QTYPE_ALIASES.get(cand, cand)
                is_explicit = True
        if qtype is None:
            builtin = _BUILTIN_QTYPE_ALIASES.get(raw_qt) or _BUILTIN_QTYPE_ALIASES.get(raw_qt_low)
            if builtin is not None:
                qtype = builtin
                is_explicit = True
            elif raw_qt_low in _ALLOWED_QTYPES:
                qtype = raw_qt_low
                is_explicit = True

    if qtype is None:
        default_qt = (
            str(qt_spec.get("default") or "").strip().lower()
            if isinstance(qt_spec, dict)
            else ""
        )
        default_mapped = _BUILTIN_QTYPE_ALIASES.get(default_qt, default_qt)
        if default_mapped in _ALLOWED_QTYPES:
            qtype = default_mapped
        else:
            qtype = "mc" if has_options else "short_answer"
        is_explicit = False

    if qtype not in _ALLOWED_QTYPES:
        qtype = "mc" if has_options else "short_answer"
        is_explicit = False

    if not has_options and qtype in {"mc", "select_all"} and not is_explicit:
        qtype = "short_answer"
    return qtype


def _is_placeholder_text(val: str) -> bool:
    return val.strip().lower() in _PLACEHOLDER_VALUES


def apply_json_spec(
    records: list[dict[str, Any]],
    spec: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    """本地按声明式 Spec 执行全量结构化题目映射，返回 (parsed_items, failed_rows)。"""
    from services.import_center.chapter_alignment import is_question_type_group_heading

    q_field = spec.get("question") if isinstance(spec.get("question"), str) else None
    if not q_field:
        return [], len(records)

    q_extra_fields = spec.get("question_extra_fields")
    if not isinstance(q_extra_fields, list):
        q_extra_fields = []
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

    forbidden_q_extras = {
        f for f in (ans_field, exp_field) if isinstance(f, str) and f.strip()
    }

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

        # 拼接题干补充字段（如 题目要求 / 运行要求），跳过占位符并防答泄
        q_extra_parts: list[str] = []
        for qef in q_extra_fields:
            label = qef.get("label") if isinstance(qef, dict) else None
            fname = qef.get("field") if isinstance(qef, dict) else qef
            if not isinstance(fname, str) or not fname.strip():
                continue
            if fname in forbidden_q_extras or fname.rsplit(".", 1)[-1].lower() in _PERSONAL_ANSWER_FIELDS:
                continue
            v = _get_nested(rec, fname)
            if v is not None:
                cleaned_v = strip_visual_mark_tags(str(v)).strip()
                if cleaned_v and not _is_placeholder_text(cleaned_v):
                    q_extra_parts.append(f"**{label}**：{cleaned_v}" if label else cleaned_v)
        if q_extra_parts:
            q_val = q_val + "\n\n" + "\n".join(q_extra_parts)

        options = _extract_options_by_spec(rec, opt_spec)
        qt_field_name = (
            qt_spec.get("field")
            if isinstance(qt_spec, dict)
            else (qt_spec if isinstance(qt_spec, str) else None)
        )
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
            if v is not None:
                cleaned_v = strip_visual_mark_tags(str(v)).strip()
                if cleaned_v and not _is_placeholder_text(cleaned_v):
                    exp_parts.append(cleaned_v)
        for ef in exp_extra_fields:
            label = ef.get("label") if isinstance(ef, dict) else None
            fname = ef.get("field") if isinstance(ef, dict) else ef
            if not isinstance(fname, str) or not fname.strip():
                continue
            if fname.rsplit(".", 1)[-1].lower() in _PERSONAL_ANSWER_FIELDS:
                continue
            v = _get_nested(rec, fname)
            if v is not None:
                cleaned_v = strip_visual_mark_tags(str(v)).strip()
                if cleaned_v and not _is_placeholder_text(cleaned_v):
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
        chapter_hint_val: str | None = None
        if raw_ch is not None and str(raw_ch).strip():
            cand_ch = str(raw_ch).strip()
            # 确定性过滤题型标题，杜绝污染 chapter_hint 与 chapter_hint_stats
            if not _is_placeholder_text(cand_ch) and not is_question_type_group_heading(cand_ch):
                chapter_hint_val = cand_ch

        item: dict[str, Any] = {
            "question_no": str(raw_no).strip() if raw_no is not None and str(raw_no).strip() else None,
            "question_type": qtype,
            "question": q_val,
            "options": options,
            "correct_answer": ans_val,
            "explanation": exp_val,
            "knowledge_points": kps,
        }
        if "_row_order" in rec:
            item["_row_order"] = rec["_row_order"]
        if diff_val is not None:
            item["difficulty_layer"] = diff_val
        if chapter_hint_val:
            item["chapter_hint"] = chapter_hint_val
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
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                continue
    return None


async def parse_records_with_schema_spec(
    records: list[dict[str, Any]],
    *,
    items_path: str = "$",
    source_kind: str = "json",
    warnings: list[str] | None = None,
    on_progress: Callable[[int, int, int, int], Awaitable[None]] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raise_on_llm_unavailable: bool = False,
    semaphore: asyncio.Semaphore | None = None,
    client: Any | None = None,
    timeout_seconds: float = _JSON_SPEC_TIMEOUT_SECONDS,
) -> list[dict[str, Any]] | None:
    """Layer 1 通用入口：使用全表 Schema Spec 解析任意结构化记录数组（JSON 或 Markdown 表格）。

    返回值约定：
    - 若 `records` 为空，返回 `[]`；
    - 若 LLM 显式返回 `{"is_question_bank_table": false}`，立即返回 `None`（由调用方回退至 Layer 3）；
    - 若 LLM 不可用、遇到 401/402/403 致命错误或重试耗尽，抛出 `LLMUnavailableError`（严禁静默降级）。
    """
    from services.practice.importer import (
        ImportJobCancelledError,
        LLMUnavailableError,
        get_llm_client,
    )

    if not records:
        return []

    if client is None:
        try:
            client = get_llm_client()
        except Exception as exc:
            fatal, fatal_msg = is_fatal_llm_error(exc)
            raise LLMUnavailableError(fatal_msg if fatal else f"LLM client unavailable: {exc}") from exc

    is_mock = is_mock_llm_client(client)
    if is_mock:
        exc = LLMUnavailableError("Mock LLM client cannot generate JSON schema spec")
        exc.is_mock_client = True  # type: ignore[attr-defined]
        raise exc

    if on_progress is not None:
        await on_progress(0, 1, 0, 0)

    schema_summary = build_full_json_schema_summary(records, items_path=items_path)
    source_desc = (
        "Markdown table rows (GFM pipe table)"
        if source_kind == "markdown_table"
        else "JSON array"
    )
    base_user_msg = (
        f"Source format: {source_desc}\n"
        "Full schema union summary:\n"
        + json.dumps(schema_summary, ensure_ascii=False, indent=2)
        + "\n\nOutput the declarative mapping spec JSON object."
    )

    last_error = "invalid schema spec"
    feedback_suffix = ""

    for attempt in range(_JSON_SPEC_MAX_ATTEMPTS):
        if is_cancelled is not None and is_cancelled():
            raise ImportJobCancelledError("Import job cancelled during schema spec parsing")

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
            fatal, fatal_msg = is_fatal_llm_error(exc, client)
            if fatal:
                logger.warning("Layer 1 schema spec aborted immediately on fatal LLM error: %s", fatal_msg)
                raise LLMUnavailableError(fatal_msg) from exc
            last_error = f"LLM call failed: {exc}"
            logger.warning("Layer 1 schema spec attempt %d/%d failed: %s", attempt + 1, _JSON_SPEC_MAX_ATTEMPTS, exc)
            if attempt + 1 < _JSON_SPEC_MAX_ATTEMPTS:
                if is_cancelled is not None and is_cancelled():
                    raise ImportJobCancelledError("Import job cancelled during schema spec retry")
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
            feedback_suffix = (
                f"\n\nPrevious attempt failed ({last_error}). "
                "Return ONLY a valid JSON object matching the required spec."
            )
            if attempt + 1 < _JSON_SPEC_MAX_ATTEMPTS:
                if is_cancelled is not None and is_cancelled():
                    raise ImportJobCancelledError("Import job cancelled during schema spec retry")
                await asyncio.sleep(_JSON_SPEC_RETRY_BASE_SECONDS * (2**attempt))
            continue

        # 显式拒绝非题库表（立即中止重试返回 None，由调用方安全回退 Layer 3）
        if payload.get("is_question_bank_table") is False:
            logger.info("Layer 1 schema spec rejected non-question-bank table (%s)", items_path)
            return None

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
                raise ImportJobCancelledError("Import job cancelled during schema spec retry")
            await asyncio.sleep(_JSON_SPEC_RETRY_BASE_SECONDS * (2**attempt))

    raise LLMUnavailableError(f"Layer 1 schema spec failed after {_JSON_SPEC_MAX_ATTEMPTS} attempts: {last_error}")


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
    """Layer 1 JSON 入口：解析标准 JSON 题目记录数组，非标准数组返回 None 转交 Layer 3。"""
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

    return await parse_records_with_schema_spec(
        records,
        items_path=items_path,
        source_kind="json",
        warnings=warnings,
        on_progress=on_progress,
        is_cancelled=is_cancelled,
        raise_on_llm_unavailable=raise_on_llm_unavailable,
        semaphore=semaphore,
        client=client,
        timeout_seconds=timeout_seconds,
    )
