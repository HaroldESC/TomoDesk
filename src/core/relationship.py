"""Modelo de etapas de la relación entre el usuario y el personaje.

Módulo puro (sin Qt, SQLite ni reloj real) para poder reutilizarlo desde
``StateManager``, ``ProfileManager``, la interfaz y los tests.
"""

from __future__ import annotations

from typing import NamedTuple

#: Etapas ordenadas de menor a mayor cercanía: ``(nombre, umbral)``.
STAGES: tuple[tuple[str, float], ...] = (
    ("new", 0.0),
    ("warming", 0.2),
    ("close", 0.5),
    ("trusted", 0.8),
)


class StageInfo(NamedTuple):
    """Estado de etapa y progreso dentro de ella."""

    stage: str
    next_stage: str | None
    next_threshold: float | None
    progress: float


def clamp_closeness(value: float) -> float:
    """Acota la cercanía al rango ``[0, 1]``; valores inválidos -> 0.0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


def stage_for(closeness: float) -> str:
    """Devuelve el nombre de la etapa para un valor de cercanía."""
    value = clamp_closeness(closeness)
    current = STAGES[0][0]
    for name, threshold in STAGES:
        if value >= threshold:
            current = name
        else:
            break
    return current


def stage_info(closeness: float) -> StageInfo:
    """Etapa actual, siguiente etapa y progreso 0..1 dentro de la actual."""
    value = clamp_closeness(closeness)
    index = 0
    for i, (_, threshold) in enumerate(STAGES):
        if value >= threshold:
            index = i
        else:
            break

    name, threshold = STAGES[index]
    if index + 1 < len(STAGES):
        next_name, next_threshold = STAGES[index + 1]
        span = max(next_threshold - threshold, 1e-9)
        progress = (value - threshold) / span
        return StageInfo(name, next_name, next_threshold, max(0.0, min(1.0, progress)))

    # Etapa final: el progreso restante se mide hasta 1.0.
    span = max(1.0 - threshold, 1e-9)
    progress = (value - threshold) / span
    return StageInfo(name, None, None, max(0.0, min(1.0, progress)))
