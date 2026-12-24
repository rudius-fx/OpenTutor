"""LLM usage recording, pricing estimation, and aggregation.

Inspired by OpenFang's metering engine with 60+ model pricing table.
Records every LLM call and provides aggregation queries for dashboards.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.usage_event import UsageEvent
from models.user import User

logger = logging.getLogger(__name__)


# ── Model Pricing Table ──
# (input_cost_per_million, output_cost_per_million) in USD
# Order matters: more specific patterns checked first (e.g. "gpt-4o-mini" before "gpt-4o")

MODEL_PRICING: list[tuple[str, float, float]] = [
    # OpenAI
    ("gpt-4.1-mini", 0.40, 1.60),
    ("gpt-4.1-nano", 0.10, 0.40),
    ("gpt-4.1", 2.00, 8.00),
    ("gpt-4o-mini", 0.15, 0.60),
    ("gpt-4o", 2.50, 10.00),
    ("o3-mini", 1.10, 4.40),
    ("o3", 10.00, 40.00),
    ("o4-mini", 1.10, 4.40),

    # Anthropic
    ("claude-opus-4", 15.00, 75.00),
    ("claude-sonnet-4", 3.00, 15.00),
    ("claude-haiku-4", 0.80, 4.00),
    ("claude-3.5-sonnet", 3.00, 15.00),
    ("claude-3.5-haiku", 0.80, 4.00),

    # Google
    ("gemini-2.5-pro", 1.25, 10.00),
    ("gemini-2.5-flash", 0.15, 0.60),
    ("gemini-2.0-flash", 0.10, 0.40),
    ("gemini-1.5-pro", 1.25, 5.00),
    ("gemini-1.5-flash", 0.075, 0.30),

    # DeepSeek
    ("deepseek-chat", 0.14, 0.28),
    ("deepseek-reasoner", 0.55, 2.19),

    # Groq (hosted open-source, priced by Groq)
    ("llama-3.3-70b", 0.59, 0.79),
    ("llama-3.1-8b", 0.05, 0.08),
    ("mixtral-8x7b", 0.24, 0.24),
    ("gemma2-9b", 0.20, 0.20),

    # Open-source / local (effectively free)
    ("qwen", 0.0, 0.0),
    ("llama", 0.0, 0.0),
    ("mistral", 0.0, 0.0),
    ("phi", 0.0, 0.0),
]

# Fallback pricing for unknown models
DEFAULT_PRICING = (1.0, 3.0)  # $1/M input, $3/M output


def estimate_cost(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    """Estimate USD cost for a single LLM call (input_tokens 为含缓存的总输入量).

    Uses pattern matching against the pricing table and applies provider cache discounts.
    """
    model_lower = (model_name or "").lower()
    input_rate, output_rate = DEFAULT_PRICING

    for pattern, in_rate, out_rate in MODEL_PRICING:
        if pattern in model_lower:
            input_rate, output_rate = in_rate, out_rate
            break

    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    eff_cached = min(max(0, int(cached_tokens or 0)), in_tok)
    eff_creation = min(max(0, int(cache_creation_tokens or 0)), in_tok - eff_cached)
    uncached = in_tok - eff_cached - eff_creation

    # 缓存读/写倍率：Claude 与 DeepSeek 缓存读按 0.1x，OpenAI/其他按 0.5x；Claude 缓存写按 1.25x
    if "claude" in model_lower:
        cache_read_mult = 0.1
        cache_write_mult = 1.25
    elif "deepseek" in model_lower:
        cache_read_mult = 0.1
        cache_write_mult = 1.0
    else:
        cache_read_mult = 0.5
        cache_write_mult = 1.0

    effective_input_tokens = (
        uncached + eff_cached * cache_read_mult + eff_creation * cache_write_mult
    )
    cost = (effective_input_tokens * input_rate + out_tok * output_rate) / 1_000_000
    return round(cost, 6)


# Local model providers that should not be tracked for usage/cost
_LOCAL_PROVIDERS = {"lmstudio", "lm_studio", "lm-studio", "ollama", "local", "vllm", "textgenwebui", "mock"}
_CLOUD_PROVIDERS = {
    "groq", "openai", "anthropic", "deepseek", "openrouter",
    "gemini", "together", "fireworks", "azure", "bedrock", "custom",
}
_LOCAL_MODEL_PATTERNS = ("qwen", "llama", "mistral", "phi", "gemma", "yi-", "codestral")


def _is_local_model(
    model_provider: str,
    model_name: str,
    *,
    credential_source: str | None = None,
) -> bool:
    """Check if a model is local (free) and should skip usage recording."""
    provider_lower = (model_provider or "").lower()
    if provider_lower in _LOCAL_PROVIDERS:
        return True
    # 个人 BYOK 仅允许公网云端端点，严禁被本地模型名启发式误跳过
    if credential_source == "personal":
        return False
    # Known cloud providers always incur cost, even for open-weight models
    if provider_lower in _CLOUD_PROVIDERS:
        return False
    # Unknown provider: fall back to model name heuristic
    name_lower = (model_name or "").lower()
    return any(p in name_lower for p in _LOCAL_MODEL_PATTERNS)


def _extract_credential_source(metadata: dict | None) -> str:
    """从 UsageEvent.metadata_json 解析凭据归属（历史无字段事件默认归入 shared）。"""
    if isinstance(metadata, dict) and metadata.get("credential_source") == "personal":
        return "personal"
    return "shared"


async def record_usage(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_id: uuid.UUID | None = None,
    agent_name: str | None = None,
    scene: str | None = None,
    model_provider: str = "unknown",
    model_name: str = "unknown",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
    tool_calls: int = 0,
    metadata: dict | None = None,
) -> UsageEvent | None:
    """Record a single LLM usage event. Skips local models (ollama, lmstudio, vllm, mock)."""
    cred_source = (metadata or {}).get("credential_source") if isinstance(metadata, dict) else None
    if _is_local_model(model_provider, model_name, credential_source=cred_source):
        logger.debug("Skipping usage recording for local model: %s/%s", model_provider, model_name)
        return None

    eff_cached = max(0, int(cached_tokens or 0))
    eff_creation = max(0, int(cache_creation_tokens or 0))
    cost = estimate_cost(
        model_name,
        input_tokens,
        output_tokens,
        cached_tokens=eff_cached,
        cache_creation_tokens=eff_creation,
    )

    meta_out: dict | None = dict(metadata) if isinstance(metadata, dict) else None
    if eff_cached > 0 or eff_creation > 0:
        if meta_out is None:
            meta_out = {}
        if eff_cached > 0:
            meta_out["cached_tokens"] = eff_cached
        if eff_creation > 0:
            meta_out["cache_creation_tokens"] = eff_creation

    event = UsageEvent(
        user_id=user_id,
        course_id=course_id,
        agent_name=agent_name,
        scene=scene,
        model_provider=model_provider,
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_usd=cost,
        tool_calls=tool_calls,
        metadata_json=meta_out,
    )
    db.add(event)
    await db.commit()
    return event


# ── Aggregation Queries ──


def _period_start(period: str) -> datetime:
    """Get the start of the given time period."""
    now = datetime.now(timezone.utc)
    if period == "day":
        return now - timedelta(days=1)
    elif period == "week":
        return now - timedelta(weeks=1)
    elif period == "month":
        return now - timedelta(days=30)
    return now - timedelta(days=1)


async def get_usage_summary(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: str = "day",
    course_id: uuid.UUID | None = None,
) -> dict:
    """Get aggregate usage summary for a time period (with shared vs personal split)."""
    start = _period_start(period)

    q = (
        select(
            UsageEvent.input_tokens,
            UsageEvent.output_tokens,
            UsageEvent.estimated_cost_usd,
            UsageEvent.tool_calls,
            UsageEvent.metadata_json,
        )
        .where(UsageEvent.user_id == user_id, UsageEvent.created_at >= start)
    )
    if course_id:
        q = q.where(UsageEvent.course_id == course_id)

    rows = (await db.execute(q)).all()

    total_calls = len(rows)
    total_input = 0
    total_output = 0
    total_cost = 0.0
    total_tool_calls = 0
    shared_calls = 0
    personal_calls = 0
    shared_cost = 0.0
    personal_cost = 0.0

    for in_tok, out_tok, cost_usd, tool_cnt, meta in rows:
        in_val = int(in_tok or 0)
        out_val = int(out_tok or 0)
        cost_val = float(cost_usd or 0.0)
        total_input += in_val
        total_output += out_val
        total_cost += cost_val
        total_tool_calls += int(tool_cnt or 0)
        if _extract_credential_source(meta) == "personal":
            personal_calls += 1
            personal_cost += cost_val
        else:
            shared_calls += 1
            shared_cost += cost_val

    return {
        "period": period,
        "total_calls": total_calls,
        "total_input_tokens": total_input,
        "total_output_tokens": total_output,
        "total_cost_usd": round(total_cost, 4),
        "total_tool_calls": total_tool_calls,
        "shared_calls": shared_calls,
        "personal_calls": personal_calls,
        "shared_cost_usd": round(shared_cost, 4),
        "personal_cost_usd": round(personal_cost, 4),
    }


async def get_admin_usage_by_users(
    db: AsyncSession,
    *,
    days: int = 30,
    credential_source: Literal["all", "personal", "shared"] = "all",
) -> dict:
    """管理员全站分人用量聚合查询（支持按时间窗与凭据来源过滤）。"""
    start = datetime.now(timezone.utc) - timedelta(days=days)

    rows = (
        await db.execute(
            select(
                UsageEvent.user_id,
                UsageEvent.input_tokens,
                UsageEvent.output_tokens,
                UsageEvent.estimated_cost_usd,
                UsageEvent.metadata_json,
                UsageEvent.created_at,
                User.name,
                User.email,
                User.role,
                User.allow_shared_ai,
            )
            .join(User, User.id == UsageEvent.user_id)
            .where(UsageEvent.created_at >= start)
        )
    ).all()

    by_user: dict[str, dict] = {}
    site_total_cost = 0.0
    site_shared_cost = 0.0
    site_personal_cost = 0.0
    site_total_calls = 0
    site_shared_calls = 0
    site_personal_calls = 0
    site_total_tokens = 0

    for uid, in_tok, out_tok, cost_usd, meta, created_at, uname, uemail, urole, u_shared in rows:
        src = _extract_credential_source(meta)
        if credential_source != "all" and src != credential_source:
            continue

        in_val = int(in_tok or 0)
        out_val = int(out_tok or 0)
        cost_val = float(cost_usd or 0.0)
        tok_val = in_val + out_val

        site_total_calls += 1
        site_total_tokens += tok_val
        site_total_cost += cost_val
        if src == "personal":
            site_personal_calls += 1
            site_personal_cost += cost_val
        else:
            site_shared_calls += 1
            site_shared_cost += cost_val

        uid_str = str(uid)
        bucket = by_user.get(uid_str)
        if bucket is None:
            bucket = {
                "user_id": uid_str,
                "name": uname or "",
                "email": uemail,
                "role": urole or "user",
                "allow_shared_ai": bool(u_shared),
                "calls": 0,
                "shared_calls": 0,
                "personal_calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "shared_cost_usd": 0.0,
                "personal_cost_usd": 0.0,
                "_last_active_dt": None,
            }
            by_user[uid_str] = bucket

        bucket["calls"] += 1
        bucket["input_tokens"] += in_val
        bucket["output_tokens"] += out_val
        bucket["total_tokens"] += tok_val
        bucket["cost_usd"] += cost_val
        if src == "personal":
            bucket["personal_calls"] += 1
            bucket["personal_cost_usd"] += cost_val
        else:
            bucket["shared_calls"] += 1
            bucket["shared_cost_usd"] += cost_val
        if created_at is not None and (
            bucket["_last_active_dt"] is None or created_at > bucket["_last_active_dt"]
        ):
            bucket["_last_active_dt"] = created_at

    user_items = []
    for item in sorted(by_user.values(), key=lambda x: (-x["cost_usd"], -x["calls"], x["name"])):
        last_dt = item.pop("_last_active_dt")
        item["cost_usd"] = round(item["cost_usd"], 4)
        item["shared_cost_usd"] = round(item["shared_cost_usd"], 4)
        item["personal_cost_usd"] = round(item["personal_cost_usd"], 4)
        item["last_active_at"] = last_dt.isoformat() if last_dt is not None else None
        user_items.append(item)

    return {
        "days": days,
        "credential_source": credential_source,
        "summary": {
            "total_calls": site_total_calls,
            "shared_calls": site_shared_calls,
            "personal_calls": site_personal_calls,
            "total_tokens": site_total_tokens,
            "total_cost_usd": round(site_total_cost, 4),
            "shared_cost_usd": round(site_shared_cost, 4),
            "personal_cost_usd": round(site_personal_cost, 4),
            "active_users": len(user_items),
        },
        "users": user_items,
    }


async def get_usage_by_agent(
    db: AsyncSession,
    user_id: uuid.UUID,
    days: int = 30,
) -> list[dict]:
    """Get usage breakdown by agent for the last N days."""
    start = datetime.now(timezone.utc) - timedelta(days=days)

    result = await db.execute(
        select(
            UsageEvent.agent_name,
            func.count(UsageEvent.id).label("calls"),
            func.coalesce(func.sum(UsageEvent.input_tokens), 0).label("input_tokens"),
            func.coalesce(func.sum(UsageEvent.output_tokens), 0).label("output_tokens"),
            func.coalesce(func.sum(UsageEvent.estimated_cost_usd), 0).label("cost_usd"),
        )
        .where(UsageEvent.user_id == user_id, UsageEvent.created_at >= start)
        .group_by(UsageEvent.agent_name)
        .order_by(func.sum(UsageEvent.estimated_cost_usd).desc())
    )

    return [
        {
            "agent_name": row.agent_name or "unknown",
            "calls": row.calls,
            "input_tokens": row.input_tokens,
            "output_tokens": row.output_tokens,
            "cost_usd": round(float(row.cost_usd), 4),
        }
        for row in result.all()
    ]


async def get_usage_by_course(
    db: AsyncSession,
    user_id: uuid.UUID,
    days: int = 30,
) -> list[dict]:
    """Get usage breakdown by course for the last N days."""
    start = datetime.now(timezone.utc) - timedelta(days=days)

    result = await db.execute(
        select(
            UsageEvent.course_id,
            func.count(UsageEvent.id).label("calls"),
            func.coalesce(func.sum(UsageEvent.estimated_cost_usd), 0).label("cost_usd"),
            func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0).label("total_tokens"),
        )
        .where(UsageEvent.user_id == user_id, UsageEvent.created_at >= start)
        .group_by(UsageEvent.course_id)
        .order_by(func.sum(UsageEvent.estimated_cost_usd).desc())
    )

    return [
        {
            "course_id": str(row.course_id) if row.course_id else None,
            "calls": row.calls,
            "cost_usd": round(float(row.cost_usd), 4),
            "total_tokens": row.total_tokens,
        }
        for row in result.all()
    ]


async def get_daily_usage(
    db: AsyncSession,
    user_id: uuid.UUID,
    days: int = 30,
) -> list[dict]:
    """Get daily usage time series for charts."""
    start = datetime.now(timezone.utc) - timedelta(days=days)

    # Use func.date() for SQLite compatibility (cast+Date fails with timezone-aware datetimes)
    day_col = func.date(UsageEvent.created_at).label("day")

    result = await db.execute(
        select(
            day_col,
            func.count(UsageEvent.id).label("calls"),
            func.coalesce(func.sum(UsageEvent.estimated_cost_usd), 0).label("cost_usd"),
            func.coalesce(func.sum(UsageEvent.input_tokens + UsageEvent.output_tokens), 0).label("total_tokens"),
        )
        .where(UsageEvent.user_id == user_id, UsageEvent.created_at >= start)
        .group_by(day_col)
        .order_by(day_col)
    )

    return [
        {
            "date": row.day.isoformat() if hasattr(row.day, "isoformat") else str(row.day),
            "calls": row.calls,
            "cost_usd": round(float(row.cost_usd), 4),
            "total_tokens": row.total_tokens,
        }
        for row in result.all()
    ]
