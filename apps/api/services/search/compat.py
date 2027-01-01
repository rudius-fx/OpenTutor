"""SQLite search helpers."""

import math

from sqlalchemy.ext.asyncio import AsyncSession


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two embedding vectors."""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


async def update_search_vector(
    db: AsyncSession,
    table: str,
    record_id: str,
    summary: str,
) -> None:
    """Keep call-site compatibility; SQLite mode does not maintain search vectors."""
    _ = (db, table, record_id, summary)
    return None
