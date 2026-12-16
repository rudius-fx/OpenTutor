"""Deterministic identity matching for content-tree nodes across syncs.

Why this exists
---------------
A Markdown push replaces a whole source's nodes. Without a stable identity, the
only way to reattach problems/flashcards/progress is "same unique title", which
breaks the moment a heading is renamed, moved, duplicated, or when the note has
no headings at all (see docs/design/CONCEPT-SCHEDULING-DESIGN.md §8, decision P1=C).

This module answers one question, deterministically and without touching the
database or an LLM: **which new node is the same section as this old node?**

It is a pure function of (old tree, new tree). The caller decides what to do
with unmatched nodes that still carry references (its gate lives in the ingest
layer) — this module only reports them.

Signals, strongest first
------------------------
1. same parent + identical normalised title        -> 1.00
2. identical normalised title, parent changed      -> 0.90
3. identical content fingerprint (title renamed)   -> 0.85
4. same parent + title/content similarity >= 0.60  -> similarity
5. similarity >= 0.75 anywhere                     -> 0.70

Each new node can be claimed once. Ambiguous candidates are resolved by parent
equality, then by sibling order proximity, then by a stable key comparison, so
the same input always produces the same mapping.
"""

from __future__ import annotations

from collections.abc import Iterable
import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass, field

# Similarity thresholds. Exposed so tests and callers can reason about them.
SAME_PARENT_SIMILARITY = 0.60
ANY_PARENT_SIMILARITY = 0.75
# Matches at or above this confidence may be applied without review.
AUTO_APPLY_CONFIDENCE = 0.85

_MARKDOWN_DECORATION = re.compile(r"[#*_`>]+")
_LEADING_ENUMERATION = re.compile(
    r"^\s*(?:"
    r"\d+(?:[.、)]\d+)*[.、)]?"
    r"|[一二三四五六七八九十百]+[、.)]"
    r"|[（(][^)）]{1,4}[)）]"
    r")\s*"
)
_WHITESPACE = re.compile(r"\s+")
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


@dataclass(frozen=True)
class MatchNode:
    """One tree node as seen by the matcher."""

    key: str
    title: str
    content: str | None = None
    level: int = 0
    order: int = 0
    parent_key: str | None = None


@dataclass
class MatchOutcome:
    """Result of matching an old tree against a new one."""

    mapping: dict[str, str] = field(default_factory=dict)
    confidence: dict[str, float] = field(default_factory=dict)
    strategy: dict[str, str] = field(default_factory=dict)
    unmatched_old: list[str] = field(default_factory=list)
    unmatched_new: list[str] = field(default_factory=list)

    @property
    def matched_count(self) -> int:
        return len(self.mapping)

    def low_confidence(self, threshold: float = AUTO_APPLY_CONFIDENCE) -> dict[str, float]:
        return {old: score for old, score in self.confidence.items() if score < threshold}

    def needs_review(self, threshold: float = AUTO_APPLY_CONFIDENCE) -> bool:
        return bool(self.unmatched_old) or bool(self.low_confidence(threshold))


def normalise_title(value: str | None) -> str:
    """Fold a heading into a comparable form.

    Drops Markdown decoration, leading enumeration ("1.2 ", "一、", "（3）"),
    unicode width differences and case, then collapses whitespace.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = _MARKDOWN_DECORATION.sub(" ", text)
    text = _LEADING_ENUMERATION.sub("", text)
    text = text.replace("\u3000", " ")
    return _WHITESPACE.sub(" ", text).strip().lower()


def content_fingerprint(content: str | None) -> str:
    """Stable fingerprint of a node's body, ignoring formatting-only changes."""
    if not content:
        return ""
    text = unicodedata.normalize("NFKC", content)
    text = _WHITESPACE.sub(" ", text).strip().lower()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tokens(text: str) -> set[str]:
    normalised = normalise_title(text)
    if not normalised:
        return set()
    if _CJK.search(normalised):
        # CJK has no word boundaries worth trusting here: use character bigrams,
        # plus single characters for very short strings.
        compact = _WHITESPACE.sub("", normalised)
        if len(compact) <= 1:
            return {compact}
        return {compact[i : i + 2] for i in range(len(compact) - 1)}
    return {token for token in re.split(r"[^\w]+", normalised) if token}


def similarity(left: str | None, right: str | None) -> float:
    """Jaccard similarity over tokens; 0.0 when either side is empty."""
    a, b = _tokens(left or ""), _tokens(right or "")
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def _pair_score(
    old: MatchNode, new: MatchNode, expected_parent: str | None
) -> tuple[float, str] | None:
    """Best (confidence, strategy) for one old/new pair, or None.

    ``expected_parent`` is where the old node's parent was mapped to (None for a
    root), so "same parent" compares like with like across the two trees.
    """
    same_title = normalise_title(old.title) == normalise_title(new.title)
    same_parent = (new.parent_key or None) == (expected_parent or None)

    if same_title and normalise_title(old.title):
        return (1.0, "same-parent-title") if same_parent else (0.9, "title")

    old_sha = content_fingerprint(old.content)
    if old_sha and old_sha == content_fingerprint(new.content):
        return 0.85, "content-fingerprint"

    old_tokens = _tokens(old.content or "")
    new_tokens = _tokens(new.content or "")
    if old_tokens and old_tokens <= new_tokens and old_tokens != new_tokens:
        # The new node absorbed this section (merge): the old body is a subset.
        return 0.80, "content-contained"
    if new_tokens and new_tokens <= old_tokens and new_tokens != old_tokens:
        # This section was split: the new node is a subset of the old body.
        return 0.75, "content-subsumed"

    score = max(
        similarity(old.title, new.title),
        similarity(old.content, new.content) * 0.9,
    )
    if same_parent and score >= SAME_PARENT_SIMILARITY:
        return score, "same-parent-similarity"
    if score >= ANY_PARENT_SIMILARITY:
        return score * 0.8, "similarity"
    return None


def match_nodes(old: list[MatchNode], new: list[MatchNode]) -> MatchOutcome:
    """Map each old node onto at most one new node.

    Deterministic: candidates are ranked by confidence, then parent equality,
    then |order difference|, then key, so identical inputs give identical output.
    """
    outcome = MatchOutcome()
    claimed: set[str] = set()
    by_key = {node.key: node for node in new}

    # Resolve in document order, and resolve parents before children so that
    # "same parent" is meaningful for nested sections.
    def rank(node: MatchNode) -> tuple[int, int]:
        return (node.level, node.order)

    for old_node in sorted(old, key=rank):
        # Where this node's parent landed in the new tree (None for roots, and
        # also None when the parent itself could not be matched — then the child
        # can only match on its own merits, never as "same parent").
        expected_parent = (
            outcome.mapping.get(old_node.parent_key) if old_node.parent_key else None
        )
        candidates: list[tuple[float, int, int, str, str, str]] = []
        for new_node in new:
            if new_node.key in claimed:
                continue
            same_parent = (new_node.parent_key or None) == (expected_parent or None)
            scored = _pair_score(old_node, new_node, expected_parent)
            if scored is None:
                continue
            confidence, strategy = scored
            parent_rank = 0 if same_parent else 1
            candidates.append(
                (
                    -confidence,
                    parent_rank,
                    abs(old_node.order - new_node.order),
                    old_node.key,
                    new_node.key,
                    strategy,
                )
            )

        if not candidates:
            outcome.unmatched_old.append(old_node.key)
            continue

        candidates.sort()
        negative, _parent_rank, _order_gap, _old, new_key, strategy = candidates[0]
        outcome.mapping[old_node.key] = new_key
        outcome.confidence[old_node.key] = -negative
        outcome.strategy[old_node.key] = strategy
        claimed.add(new_key)

    outcome.unmatched_new = [node.key for node in by_key.values() if node.key not in claimed]
    return outcome


def new_identity_key() -> str:
    """生成不透明的稳定身份键（绝不从标题或路径推导）。"""
    return f"node_{uuid.uuid4().hex[:16]}"


def normalised_content_length(content: str | None) -> int:
    """返回规范化后的正文字符数，用于跨源匹配的最小正文门槛判断。"""
    if not content:
        return 0
    text = unicodedata.normalize("NFKC", content)
    return len(_WHITESPACE.sub(" ", text).strip())


def stamp_node_identities(nodes: Iterable) -> None:
    """为建树节点补齐非空 identity_key 与最新 content_sha。"""
    for node in nodes:
        if not getattr(node, "identity_key", None):
            node.identity_key = new_identity_key()
        node.content_sha = content_fingerprint(getattr(node, "content", None))
