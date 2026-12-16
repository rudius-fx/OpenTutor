"""Unit tests for the Markdown sync failure gate (M1a).

The gate decides whether an incoming tree is safe to apply, before anything is
written. These tests pin the verdict logic and the report shape; the DB-backed
inventory is covered by tests/test_markdown_push.py.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

from services.ingestion.identity_match import MatchOutcome
from services.ingestion.sync_gate import (
    GateVerdict,
    NodeReferences,
    evaluate,
    match_node_from_row,
)


def _outcome(**kwargs) -> MatchOutcome:
    outcome = MatchOutcome()
    for key, value in kwargs.items():
        setattr(outcome, key, value)
    return outcome


def test_unmatched_without_references_is_allowed():
    outcome = _outcome(unmatched_old=["old-1"], unmatched_new=["new-1"])
    verdict = evaluate(outcome, references={}, old_titles={"old-1": "导数"})

    assert verdict.blocked is False
    assert verdict.blockers == []
    assert verdict.retire_candidates() == ["old-1"]


def test_unmatched_with_references_blocks():
    outcome = _outcome(unmatched_old=["old-1"])
    references = {"old-1": NodeReferences(problems=3, progress=1)}

    verdict = evaluate(outcome, references=references, old_titles={"old-1": "导数"})

    assert verdict.blocked is True
    assert len(verdict.blockers) == 1
    blocker = verdict.blockers[0]
    assert blocker["reason"] == "unmatched-with-references"
    assert blocker["old_node_id"] == "old-1"
    assert blocker["title"] == "导数"
    assert blocker["references"] == {
        "problems": 3,
        "knowledge": 0,
        "progress": 1,
        "cards": 0,
    }


def test_low_confidence_with_references_blocks():
    outcome = _outcome(
        mapping={"old-1": "new-1"},
        confidence={"old-1": 0.75},
        strategy={"old-1": "content-subsumed"},
    )
    references = {"old-1": NodeReferences(cards=2)}

    verdict = evaluate(outcome, references=references, old_titles={"old-1": "导数"})

    assert verdict.blocked is True
    blocker = verdict.blockers[0]
    assert blocker["reason"] == "low-confidence-with-references"
    assert blocker["confidence"] == 0.75
    assert blocker["strategy"] == "content-subsumed"


def test_low_confidence_without_references_is_allowed():
    outcome = _outcome(
        mapping={"old-1": "new-1"},
        confidence={"old-1": 0.75},
        strategy={"old-1": "content-subsumed"},
    )

    verdict = evaluate(outcome, references={}, old_titles={"old-1": "导数"})

    assert verdict.blocked is False
    # Still surfaced for humans, just not blocking.
    assert verdict.outcome.needs_review() is True


def test_high_confidence_is_never_a_blocker():
    outcome = _outcome(
        mapping={"old-1": "new-1"},
        confidence={"old-1": 0.9},
        strategy={"old-1": "title"},
    )
    references = {"old-1": NodeReferences(problems=5)}

    verdict = evaluate(outcome, references=references, old_titles={"old-1": "导数"})

    assert verdict.blocked is False
    assert verdict.min_confidence == 0.9


def test_negative_reference_counts_do_not_count_as_references():
    """A dict of zeros must not block: NodeReferences.total drives the decision."""

    empty = NodeReferences(problems=0, knowledge=0, progress=0, cards=0)
    outcome = _outcome(unmatched_old=["old-1"])

    verdict = evaluate(outcome, references={"old-1": empty}, old_titles={"old-1": "导数"})

    assert verdict.blocked is False


def test_report_shape_is_stable():
    outcome = _outcome(
        mapping={"old-1": "new-1"},
        confidence={"old-1": 0.9},
        strategy={"old-1": "title"},
        unmatched_old=["old-2", "old-3"],
        unmatched_new=["new-2"],
    )
    references = {"old-2": NodeReferences(problems=1)}

    verdict: GateVerdict = evaluate(
        outcome,
        references=references,
        old_titles={"old-1": "导数", "old-2": "微分", "old-3": "积分"},
        source_file="数学/01.md",
    )
    report = verdict.report()

    assert report["source_file"] == "数学/01.md"
    assert report["old_count"] == 3
    assert report["new_count"] == 2
    assert report["matched_count"] == 1
    assert report["blocked"] is True
    assert report["needs_review"] is True
    assert report["min_confidence"] == 0.9
    assert report["mapping"] == [
        {
            "old": "old-1",
            "new": "new-1",
            "confidence": 0.9,
            "strategy": "title",
            "title": "导数",
        }
    ]
    # old-2 is blocked (it still has a problem), so it is NOT a retire candidate;
    # only the unreferenced old-3 would disappear on apply.
    assert report["retire_candidates"] == ["old-3"]


def test_match_node_from_row_maps_parent_and_shape():
    parent_id = uuid.uuid4()
    node_id = uuid.uuid4()
    row = SimpleNamespace(
        id=node_id,
        parent_id=parent_id,
        title="第 1 节",
        content="正文",
        level=2,
        order_index=7,
    )

    match_node = match_node_from_row(row)

    assert match_node.key == str(node_id)
    assert match_node.parent_key == str(parent_id)
    assert match_node.title == "第 1 节"
    assert match_node.level == 2
    assert match_node.order == 7
    assert match_node.content == "正文"


def test_match_node_from_row_treats_root_parent_as_none():
    row = SimpleNamespace(
        id=uuid.uuid4(),
        parent_id=None,
        title="根",
        content=None,
        level=0,
        order_index=0,
    )

    assert match_node_from_row(row).parent_key is None
