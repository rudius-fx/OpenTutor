"""设备配对码与长期设备令牌核心逻辑。

所有配对码与设备令牌在数据库仅保存 SHA-256 哈希；
所有过期时间比较统一在 Python 侧用 UTC aware datetime 执行，避开 SQLite 文本比较坑。
"""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from models.device_token import DevicePairingCode, DeviceToken

DEVICE_TOKEN_PREFIX = "ot_dev_"
PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32 字符，去 0/O/1/I/L
PAIRING_CODE_LENGTH = 8
PAIRING_CODE_TTL_SECONDS = 300
LAST_USED_THROTTLE_SECONDS = 60

# 防暴力猜测：同一 IP 在 5 分钟内最多允许 10 次失败兑换
_EXCHANGE_WINDOW_SECONDS = 300
_EXCHANGE_MAX_FAILURES = 10
_EXCHANGE_MAX_TRACKED_IPS = 2048
_failed_exchange_buckets: OrderedDict[str, deque[float]] = OrderedDict()


def as_aware_utc(dt: datetime | None) -> datetime | None:
    """SQLite 读出的 DateTime 可能丢失 tzinfo，统一按 UTC 补回。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_pairing_code(raw: str) -> str:
    """去空白与连字符并转大写，方便用户输入 XXXX-XXXX 或 XXXXXXXX。"""
    return "".join(ch for ch in raw.strip().upper() if ch not in ("-", " ", "\t", "\n"))


def format_pairing_code(normalized: str) -> str:
    return f"{normalized[:4]}-{normalized[4:]}"


def generate_pairing_code() -> tuple[str, str]:
    """返回 (展示用 XXXX-XXXX, SHA-256 哈希)。"""
    raw = "".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(PAIRING_CODE_LENGTH))
    return format_pairing_code(raw), hash_secret(raw)


def generate_device_token() -> tuple[str, str, str]:
    """返回 (明文令牌, 展示前缀, SHA-256 哈希)。"""
    raw = f"{DEVICE_TOKEN_PREFIX}{secrets.token_urlsafe(36)}"
    prefix = f"{raw[:14]}..."
    return raw, prefix, hash_secret(raw)


def is_exchange_rate_limited(client_ip: str, *, now_ts: float | None = None) -> bool:
    """检查该 IP 在滑窗内的失败兑换次数是否已超限。"""
    now_ts = time.monotonic() if now_ts is None else now_ts
    bucket = _failed_exchange_buckets.get(client_ip)
    if not bucket:
        return False
    cutoff = now_ts - _EXCHANGE_WINDOW_SECONDS
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    if not bucket:
        _failed_exchange_buckets.pop(client_ip, None)
        return False
    return len(bucket) >= _EXCHANGE_MAX_FAILURES


def record_exchange_failure(client_ip: str, *, now_ts: float | None = None) -> None:
    now_ts = time.monotonic() if now_ts is None else now_ts
    bucket = _failed_exchange_buckets.get(client_ip)
    if bucket is None:
        if len(_failed_exchange_buckets) >= _EXCHANGE_MAX_TRACKED_IPS:
            _failed_exchange_buckets.popitem(last=False)
        bucket = deque()
        _failed_exchange_buckets[client_ip] = bucket
    else:
        _failed_exchange_buckets.move_to_end(client_ip)
    cutoff = now_ts - _EXCHANGE_WINDOW_SECONDS
    while bucket and bucket[0] <= cutoff:
        bucket.popleft()
    bucket.append(now_ts)


def reset_exchange_rate_limits() -> None:
    """供测试重置内存限流桶。"""
    _failed_exchange_buckets.clear()


async def create_pairing_code(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
) -> tuple[str, DevicePairingCode]:
    """创建 5 分钟一次性配对码，并顺手清理该用户已过期未消费的旧码。"""
    now = now or datetime.now(timezone.utc)

    # 先查出该用户未消费旧码并在 Python 侧判过期，规避 SQLite datetime 文本比较坑
    pending_rows = (
        await db.execute(
            select(DevicePairingCode.id, DevicePairingCode.expires_at).where(
                DevicePairingCode.user_id == user_id,
                DevicePairingCode.consumed_at.is_(None),
            )
        )
    ).all()
    expired_ids = [
        r.id for r in pending_rows if (as_aware_utc(r.expires_at) or now) <= now
    ]
    if expired_ids:
        await db.execute(
            delete(DevicePairingCode).where(DevicePairingCode.id.in_(expired_ids))
        )

    display_code, code_hash = generate_pairing_code()
    record = DevicePairingCode(
        user_id=user_id,
        code_hash=code_hash,
        expires_at=now + timedelta(seconds=PAIRING_CODE_TTL_SECONDS),
        created_at=now,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return display_code, record


async def exchange_pairing_code(
    db: AsyncSession,
    *,
    raw_code: str,
    device_name: str,
    now: datetime | None = None,
) -> tuple[str, DeviceToken] | None:
    """校验并原子消费一次性配对码，成功后签发长期设备令牌；失败返回 None。"""
    now = now or datetime.now(timezone.utc)
    normalized = normalize_pairing_code(raw_code)
    if len(normalized) != PAIRING_CODE_LENGTH:
        return None

    code_hash = hash_secret(normalized)
    pairing = (
        await db.execute(
            select(DevicePairingCode).where(DevicePairingCode.code_hash == code_hash)
        )
    ).scalar_one_or_none()
    if pairing is None or pairing.consumed_at is not None:
        return None

    expires_at = as_aware_utc(pairing.expires_at)
    if expires_at is None or expires_at <= now:
        return None

    # 纯空值条件更新：并发双换时仅 1 个请求能拿到 rowcount == 1
    claim_res = await db.execute(
        update(DevicePairingCode)
        .where(
            DevicePairingCode.id == pairing.id,
            DevicePairingCode.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )
    if claim_res.rowcount != 1:
        return None

    clean_name = device_name.strip()[:100] or "Device"
    raw_token, prefix, token_hash = generate_device_token()
    token_row = DeviceToken(
        id=uuid.uuid4(),
        user_id=pairing.user_id,
        name=clean_name,
        token_prefix=prefix,
        token_hash=token_hash,
        scopes=["*"],
        created_at=now,
    )
    db.add(token_row)
    await db.commit()
    return raw_token, token_row
