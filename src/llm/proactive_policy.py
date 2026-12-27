"""Política de comentarios proactivos con reglas nombradas y trazables."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Callable, Deque, Dict

logger = logging.getLogger(__name__)

DEFAULT_IDLE_MINUTES = 10
DEFAULT_QUIET_MINUTES = 2
DEFAULT_PROLONGED_CONTEXT_MINUTES = 30
_MAX_RECENT_DECISIONS = 20


@dataclass(frozen=True)
class ProactiveDecision:
    """Resultado explícito de evaluar la política para un disparador."""

    allowed: bool
    rule: str
    detail: str
    trigger: str
    timestamp: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ProactivePolicy:
    def __init__(self, config: Dict, clock: Callable[[], float] | None = None):
        self.config = config
        self._clock = clock or time.time
        self._last_comment_time: float = 0.0
        self._comment_timestamps: list = []
        self._lock = threading.RLock()
        self._focus_mode = False
        self._dnd_mode = False
        self._input_tracker = None
        self._last_user_message_time: float = 0.0
        self._recent_decisions: Deque[ProactiveDecision] = deque(
            maxlen=_MAX_RECENT_DECISIONS
        )

    @property
    def comments_enabled(self) -> bool:
        return self.config.get("modes", {}).get("proactive_comments", False)

    @property
    def cooldown_seconds(self) -> int:
        return self.config.get("modes", {}).get("proactive_cooldown_seconds", 1800)

    @property
    def max_per_hour(self) -> int:
        return self.config.get("modes", {}).get("max_comments_per_hour", 2)

    @property
    def random_probability(self) -> float:
        return self.config.get("modes", {}).get("comment_probability", 0.1)

    @property
    def idle_minutes(self) -> float:
        return self._read_minutes("proactive_idle_minutes", DEFAULT_IDLE_MINUTES)

    @property
    def quiet_minutes(self) -> float:
        return self._read_minutes("proactive_quiet_minutes", DEFAULT_QUIET_MINUTES)

    @property
    def prolonged_context_minutes(self) -> float:
        return self._read_minutes(
            "proactive_prolonged_context_minutes",
            DEFAULT_PROLONGED_CONTEXT_MINUTES,
        )

    def _read_minutes(self, key: str, default: float) -> float:
        modes = self.config.get("modes", {}) if isinstance(self.config, dict) else {}
        try:
            return max(0.0, float(modes.get(key, default)))
        except (TypeError, ValueError):
            return float(default)

    @property
    def input_tracker(self):
        """Rastreador de actividad de entrada adjunto, si existe."""
        return self._input_tracker

    def set_input_tracker(self, tracker) -> None:
        self._input_tracker = tracker

    def note_user_message(self) -> None:
        """Registra el último mensaje del usuario para la regla de silencio."""
        with self._lock:
            self._last_user_message_time = self._clock()

    def set_focus_mode(self, enabled: bool) -> None:
        self._focus_mode = enabled
        logger.info("Focus mode: %s", "ON" if enabled else "OFF")

    def set_dnd_mode(self, enabled: bool) -> None:
        self._dnd_mode = enabled
        logger.info("Do Not Disturb mode: %s", "ON" if enabled else "OFF")

    def is_enabled(self) -> bool:
        return self.comments_enabled and not self._focus_mode and not self._dnd_mode

    def evaluate(self, trigger_type: str) -> ProactiveDecision:
        """Evalúa las reglas en orden y devuelve la decisión con su motivo.

        Orden: focus/dnd (también para ``session_start``), saludo de inicio,
        desactivado, escribiendo, conversación reciente, enfriamiento, límite
        por hora, probabilidad aleatoria y, por último, permitido.
        """
        with self._lock:
            now = self._clock()
            allowed = False
            rule = "allowed"
            detail = ""

            if self._focus_mode:
                rule = "focus_mode"
            elif self._dnd_mode:
                rule = "dnd_mode"
            elif trigger_type == "session_start":
                allowed = True
                rule = "startup_greeting"
            elif not self.comments_enabled:
                rule = "disabled"
            elif self._is_user_typing():
                rule = "typing"
            else:
                quiet_seconds = self.quiet_minutes * 60.0
                since_user = now - self._last_user_message_time
                elapsed = now - self._last_comment_time
                if (
                    quiet_seconds > 0
                    and self._last_user_message_time > 0
                    and since_user < quiet_seconds
                ):
                    rule = "recent_conversation"
                    detail = f"{quiet_seconds - since_user:.0f}s"
                elif (
                    self._last_comment_time > 0
                    and elapsed < self.cooldown_seconds
                ):
                    rule = "cooldown"
                    detail = f"{self.cooldown_seconds - elapsed:.0f}s"
                else:
                    self._clean_old_timestamps(now)
                    if len(self._comment_timestamps) >= self.max_per_hour:
                        rule = "hourly_limit"
                        detail = f"{len(self._comment_timestamps)}/{self.max_per_hour}"
                    elif trigger_type == "random" and (
                        random.random() >= self.random_probability
                    ):
                        rule = "random_probability"
                        detail = f"{self.random_probability:.0%}"
                    else:
                        allowed = True
                        rule = "allowed"

            decision = ProactiveDecision(
                allowed=allowed,
                rule=rule,
                detail=detail,
                trigger=trigger_type,
                timestamp=now,
            )
            self._recent_decisions.append(decision)
            logger.debug(
                "Proactive decision: trigger=%s allowed=%s rule=%s detail=%s",
                trigger_type,
                allowed,
                rule,
                detail,
            )
            return decision

    def _is_user_typing(self) -> bool:
        tracker = self._input_tracker
        if tracker is None:
            return False
        try:
            return bool(tracker.is_typing())
        except Exception:
            logger.debug("Input activity tracker failed", exc_info=True)
            return False

    def can_comment(self, trigger_type: str) -> bool:
        return self.evaluate(trigger_type).allowed

    def record_comment(self) -> None:
        with self._lock:
            now = self._clock()
            self._last_comment_time = now
            self._comment_timestamps.append(now)

    def _clean_old_timestamps(self, now: float | None = None) -> None:
        reference = self._clock() if now is None else now
        cutoff = reference - 3600
        self._comment_timestamps = [t for t in self._comment_timestamps if t > cutoff]

    def get_stats(self) -> Dict:
        with self._lock:
            now = self._clock()
            self._clean_old_timestamps(now)
            last_decision = (
                self._recent_decisions[-1].to_dict()
                if self._recent_decisions
                else None
            )
            return {
                "enabled": self.comments_enabled,
                "focus_mode": self._focus_mode,
                "dnd_mode": self._dnd_mode,
                "comments_this_hour": len(self._comment_timestamps),
                "seconds_since_last": (
                    now - self._last_comment_time
                    if self._last_comment_time > 0
                    else None
                ),
                "cooldown_remaining": (
                    max(
                        0,
                        self.cooldown_seconds - (now - self._last_comment_time),
                    )
                    if self._last_comment_time > 0
                    else 0
                ),
                "last_decision": last_decision,
            }
