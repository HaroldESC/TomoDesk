"""Ranking puro de recuerdos episódicos.

La consulta vectorial solo aporta candidatos; aquí se combinan similitud,
importancia y recencia. Se mantiene separado de Chroma y de SQLite para poder
probar el orden sin base de datos ni reloj real.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List


DEFAULT_MIN_SIMILARITY = 0.25
DEFAULT_HALF_LIFE_DAYS = 30.0
SEMANTIC_WEIGHT = 0.60
IMPORTANCE_WEIGHT = 0.25
RECENCY_WEIGHT = 0.15
GOAL_BOOST = 0.08


def _parse_timestamp(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _similarity(distance: Any) -> float | None:
    """Convierte distancia (menor es mejor) a similitud [0, 1].

    Un elemento sin distancia viene de fuentes degradadas o mocks que ya
    devolvieron solo candidatos relevantes; se le asigna similitud neutra.
    """
    if distance is None:
        return 1.0
    try:
        dist = float(distance)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(dist) or dist < 0:
        return None
    return max(0.0, 1.0 - dist / 2.0)


def _recency(timestamp: Any, now: datetime) -> float:
    parsed = _parse_timestamp(timestamp)
    if parsed is None:
        return 0.5
    age_days = max(0.0, (now - parsed).total_seconds() / 86400.0)
    return math.exp(-age_days / DEFAULT_HALF_LIFE_DAYS)


def _normalise(text: str) -> str:
    return " ".join((text or "").casefold().split())


def rank_episodic(
    items: Iterable[Dict[str, Any]],
    *,
    limit: int = 3,
    now: datetime | None = None,
    purpose: str = "chat",
    min_similarity: float = DEFAULT_MIN_SIMILARITY,
) -> List[Dict[str, Any]]:
    """Devuelve los ``limit`` recuerdos mejor puntuados y sin duplicados."""
    if limit <= 0:
        return []
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    scored: List[Dict[str, Any]] = []
    seen: set[str] = set()

    for item in items:
        if not isinstance(item, dict):
            continue
        document = str(item.get("document") or "").strip()
        if not document:
            continue

        similarity = _similarity(item.get("distance"))
        if similarity is None or similarity < min_similarity:
            continue

        metadata = item.get("metadata") or {}
        try:
            importance = float(metadata.get("importance_score", 0.5))
        except (TypeError, ValueError):
            importance = 0.5
        importance = min(1.0, max(0.0, importance))

        is_goal = metadata.get("kind") == "goal"
        goal_status = metadata.get("status", "active")
        if purpose == "proactive" and is_goal and goal_status != "active":
            # Las metas completadas o abandonadas no deben motivar comentarios
            # proactivos; siguen disponibles como recuerdo en el chat.
            continue

        recency = _recency(metadata.get("timestamp"), now)
        score = (
            SEMANTIC_WEIGHT * similarity
            + IMPORTANCE_WEIGHT * importance
            + RECENCY_WEIGHT * recency
        )
        if purpose == "proactive" and is_goal:
            score += GOAL_BOOST

        enriched = dict(item)
        enriched["recall_score"] = round(score, 6)
        scored.append(enriched)

    scored.sort(
        key=lambda m: (
            -float(m.get("recall_score", 0.0)),
            str(m.get("id") or ""),
        )
    )

    result: List[Dict[str, Any]] = []
    for item in scored:
        key = _normalise(str(item.get("document") or ""))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result
