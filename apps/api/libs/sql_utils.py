"""通用 SQL 批处理辅助工具（防 SQLite IN 参数超限）。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from typing import TypeVar

T = TypeVar("T")

SQLITE_IN_CHUNK_SIZE = 500


def chunked_values(
    values: Iterable[T],
    chunk_size: int = SQLITE_IN_CHUNK_SIZE,
) -> Iterator[list[T]]:
    """将任意序列去重/分批切分为不超过 chunk_size 的列表，安全用于 SQL IN (...) 子句。"""
    if isinstance(values, Sequence):
        total = len(values)
        for start in range(0, total, chunk_size):
            yield list(values[start : start + chunk_size])
        return
    buf: list[T] = []
    for item in values:
        buf.append(item)
        if len(buf) >= chunk_size:
            yield buf
            buf = []
    if buf:
        yield buf
