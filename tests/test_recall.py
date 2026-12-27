"""Pruebas del ranking puro de recuerdos episódicos."""

from datetime import datetime, timedelta, timezone

from src.memory.recall import rank_episodic

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _item(
    doc_id,
    document,
    *,
    distance=0.0,
    importance=0.5,
    age_days=0.0,
    kind="event",
    status=None,
):
    timestamp = (NOW - timedelta(days=age_days)).isoformat()
    metadata = {
        "importance_score": importance,
        "timestamp": timestamp,
        "kind": kind,
    }
    if status is not None:
        metadata["status"] = status
    return {
        "id": doc_id,
        "document": document,
        "distance": distance,
        "metadata": metadata,
    }


def test_ranking_combines_similarity_importance_and_recency():
    items = [
        _item("semantic", "Alpha", distance=0.2, importance=0.5, age_days=90),
        _item("important", "Beta", distance=0.8, importance=1.0, age_days=90),
        _item("recent", "Gamma", distance=0.8, importance=0.2, age_days=0),
    ]
    ranked = rank_episodic(items, limit=3, now=NOW)

    # Alta similitud semántica pesa más que importancia o recencia aisladas.
    assert [item["id"] for item in ranked] == ["semantic", "important", "recent"]
    assert ranked[0]["recall_score"] > ranked[1]["recall_score"]


def test_dedupes_repeated_documents():
    items = [
        _item("dup-low", "User likes tea", distance=0.6, importance=0.2),
        _item("dup-high", "User likes tea", distance=0.0, importance=0.9),
    ]
    ranked = rank_episodic(items, limit=3, now=NOW)
    assert [item["id"] for item in ranked] == ["dup-high"]


def test_filters_below_min_similarity():
    items = [
        _item("far", "Lejano", distance=1.9),
        _item("near", "Cercano", distance=0.2),
    ]
    ranked = rank_episodic(items, limit=3, now=NOW)
    assert [item["id"] for item in ranked] == ["near"]


def test_stable_tie_break_by_id():
    items = [
        _item("b", "Empate B", distance=0.2, importance=0.5, age_days=1),
        _item("a", "Empate A", distance=0.2, importance=0.5, age_days=1),
    ]
    ranked = rank_episodic(items, limit=3, now=NOW)
    assert [item["id"] for item in ranked] == ["a", "b"]


def test_proactive_boosts_goal_memories():
    items = [
        _item("event", "Terminar el proyecto", distance=0.2, importance=0.5, kind="event"),
        _item("goal", "Terminar el proyecto pronto", distance=0.2, importance=0.5, kind="goal"),
    ]
    chat = rank_episodic(items, limit=2, now=NOW, purpose="chat")
    proactive = rank_episodic(items, limit=2, now=NOW, purpose="proactive")
    assert [item["id"] for item in chat] == ["event", "goal"]
    assert [item["id"] for item in proactive] == ["goal", "event"]


def test_closed_goals_are_skipped_for_proactive_recall():
    items = [
        _item("done", "Meta terminada: correr", distance=0.1, kind="goal", status="completed"),
        _item("dropped", "Meta abandonada: pintar", distance=0.1, kind="goal", status="abandoned"),
        _item("active", "Meta activa: estudiar", distance=0.3, kind="goal", status="active"),
        _item("event", "Evento", distance=0.3, kind="event"),
    ]
    proactive = rank_episodic(items, limit=5, now=NOW, purpose="proactive")
    assert [item["id"] for item in proactive] == ["active", "event"]

    chat = rank_episodic(items, limit=5, now=NOW, purpose="chat")
    assert {item["id"] for item in chat} == {"done", "dropped", "active", "event"}


def test_limit_zero_returns_empty():
    assert rank_episodic([_item("a", "Algo")], limit=0, now=NOW) == []
