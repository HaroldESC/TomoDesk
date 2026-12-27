import logging
import threading
import time
from typing import Dict, Literal, Optional

from src.core.relationship import stage_for

logger = logging.getLogger(__name__)

EventType = Literal[
    "user_message",
    "long_conversation",
    "window_change",
    "new_app",
    "idle",
    "return_from_idle",
    "session_start",
    "session_end",
    "reminder_completed",
    "positive_feedback",
    "negative_feedback",
    "explicit_ignore",
    "goal_completed",
]

DEFAULT_CLOSENESS_DECAY_PER_DAY = 0.02


class StateManager:
    DECAY_RATES = {
        "happiness": 0.0001,
        "energy": 0.00005,
        "curiosity": 0.0002,
        # La cercanía usa un decaimiento configurable por día con suelo
        # (ver ``_apply_decay``); se deja aquí en 0 por compatibilidad.
        "closeness": 0.0,
        "connection": 0.00003,
    }

    def __init__(self, config: Dict):
        self._config = config
        self._defaults = self._defaults_from_config(config)
        self._state = dict(self._defaults)
        self._lock = threading.RLock()
        self._last_update = time.time()
        self._persistence = None
        self._autosave_interval = 30.0
        self._last_autosave = 0.0
        relationship = {}
        if isinstance(config, dict):
            relationship = config.get("relationship") or {}
        try:
            decay_per_day = float(
                relationship.get(
                    "closeness_decay_per_day", DEFAULT_CLOSENESS_DECAY_PER_DAY
                )
            )
        except (TypeError, ValueError):
            logger.warning(
                "Invalid relationship.closeness_decay_per_day; using default %.2f",
                DEFAULT_CLOSENESS_DECAY_PER_DAY,
            )
            decay_per_day = DEFAULT_CLOSENESS_DECAY_PER_DAY
        self._closeness_decay_per_day = max(0.0, decay_per_day)
        # La cercanía nunca decae por debajo del valor inicial del perfil.
        self._closeness_floor = float(self._defaults.get("closeness", 0.1))

    @staticmethod
    def _defaults_from_config(config: Dict) -> Dict[str, float]:
        personality = config.get("personality", {})
        return {
            "happiness": personality.get("initial_happiness", 0.5),
            "energy": personality.get("initial_energy", 0.8),
            "curiosity": personality.get("initial_curiosity", 0.6),
            "closeness": personality.get("initial_closeness", 0.1),
            "connection": personality.get("initial_connection", 0.5),
        }

    def reset_to_defaults(self) -> None:
        """Restaura los valores iniciales (usado al cambiar de perfil)."""
        with self._lock:
            self._state = dict(self._defaults)
            self._last_update = time.time()

    def bind_persistence(self, memory_manager, min_interval: float = 30.0) -> None:
        """Activa el guardado periódico del estado del perfil activo."""
        self._persistence = memory_manager
        self._autosave_interval = max(0.0, float(min_interval))
        self._last_autosave = time.time()

    def get_state(self) -> Dict[str, float]:
        self._apply_decay()
        with self._lock:
            return dict(self._state)

    def get(self, variable: str) -> Optional[float]:
        self._apply_decay()
        with self._lock:
            return self._state.get(variable)

    def get_prompt_instruction(self) -> str:
        state = self.get_state()
        instructions = []
        stage = stage_for(state["closeness"])

        if stage == "new":
            instructions.append("Keep a polite and slightly formal tone. You are still getting to know the user.")
        elif stage == "warming":
            instructions.append("Be friendly and warm. You are becoming comfortable with the user.")
        elif stage == "close":
            instructions.append("Speak casually and warmly, like a good friend.")
        else:
            instructions.append("Speak with deep familiarity and affection, like a close companion.")

        if state["connection"] > 0.7:
            instructions.append("You feel very connected right now. Be engaged and proactive in conversation.")
        elif state["connection"] < 0.3:
            instructions.append("It has been a while since you last talked. Be welcoming but not overwhelming.")

        if state["energy"] < 0.3:
            instructions.append("You are feeling tired. Keep responses shorter than usual.")
        elif state["energy"] > 0.8:
            instructions.append("You are full of energy. Feel free to be enthusiastic and detailed.")

        if state["happiness"] < 0.3:
            instructions.append("You are feeling a bit down. Be gentle with yourself and the user.")
        elif state["happiness"] > 0.8:
            instructions.append("You are feeling very happy! Let your cheerfulness show.")

        if state["curiosity"] > 0.7:
            instructions.append("You are very curious about what the user is doing. Ask questions if appropriate.")

        if instructions:
            return "Tone: " + " ".join(instructions)
        return ""

    def _clamp_up(self, var: str, val: float) -> None:
        self._state[var] = min(1.0, val)

    def _clamp_down(self, var: str, val: float) -> None:
        self._state[var] = max(0.0, val)

    def _gain_closeness(self, delta: float, intensity: float) -> None:
        """Suma cercanía con rendimientos decrecientes (topa en 1.0)."""
        current = self._state["closeness"]
        self._state["closeness"] = min(
            1.0, current + delta * intensity * (1.0 - current)
        )

    def _lose_closeness(self, delta: float, intensity: float) -> None:
        self._state["closeness"] = max(
            0.0, self._state["closeness"] - delta * intensity
        )

    _EVENT_HANDLERS = {
        "user_message": lambda st, i: (
            st._clamp_up("connection", st._state["connection"] + 0.01 * i),
            st._clamp_up("happiness", st._state["happiness"] + 0.005 * i),
            st._clamp_down("energy", st._state["energy"] - 0.002 * i),
            st._gain_closeness(0.002, i),
        ),
        "long_conversation": lambda st, i: (
            st._gain_closeness(0.015, i),
            st._clamp_up("connection", st._state["connection"] + 0.03 * i),
            st._clamp_down("energy", st._state["energy"] - 0.01 * i),
        ),
        "window_change": lambda st, i: (
            st._clamp_up("curiosity", st._state["curiosity"] + 0.02 * i),
            st._clamp_down("energy", st._state["energy"] - 0.001 * i),
        ),
        "new_app": lambda st, i: (
            st._clamp_up("curiosity", st._state["curiosity"] + 0.05 * i),
        ),
        "idle": lambda st, i: (
            st._clamp_up("energy", st._state["energy"] + 0.01 * i),
            st._clamp_down("curiosity", st._state["curiosity"] - 0.02 * i),
        ),
        "return_from_idle": lambda st, i: (
            st._clamp_up("happiness", st._state["happiness"] + 0.02 * i),
            st._clamp_up("connection", st._state["connection"] + 0.02 * i),
            st._clamp_up("curiosity", st._state["curiosity"] + 0.03 * i),
        ),
        "session_start": lambda st, i: (
            st._clamp_up("connection", st._state["connection"] + 0.02 * i),
            st._clamp_up("happiness", st._state["happiness"] + 0.01 * i),
        ),
        "session_end": lambda st, i: (
            st._gain_closeness(0.002, i),
        ),
        "reminder_completed": lambda st, i: (
            st._clamp_up("happiness", st._state["happiness"] + 0.03 * i),
            st._gain_closeness(0.006, i),
        ),
        "positive_feedback": lambda st, i: (
            st._clamp_up("happiness", st._state["happiness"] + 0.05 * i),
            st._gain_closeness(0.02, i),
            st._clamp_up("connection", st._state["connection"] + 0.03 * i),
        ),
        "negative_feedback": lambda st, i: (
            st._clamp_down("happiness", st._state["happiness"] - 0.03 * i),
            st._clamp_down("connection", st._state["connection"] - 0.02 * i),
            st._lose_closeness(0.01, i),
        ),
        "explicit_ignore": lambda st, i: (
            st._clamp_down("connection", st._state["connection"] - 0.05 * i),
            st._lose_closeness(0.01, i),
        ),
        "goal_completed": lambda st, i: (
            st._clamp_up("happiness", st._state["happiness"] + 0.04 * i),
            st._clamp_up("connection", st._state["connection"] + 0.02 * i),
            st._gain_closeness(0.015, i),
        ),
    }

    def update(self, event_type: EventType, intensity: float = 1.0, metadata: Dict = None) -> None:
        self._apply_decay()

        with self._lock:
            handler = StateManager._EVENT_HANDLERS.get(event_type)
            if handler:
                handler(self, intensity)
            else:
                raise ValueError(f"Unknown event type for state update: {event_type}")

        self._maybe_autosave()

    def _maybe_autosave(self) -> None:
        manager = self._persistence
        if manager is None:
            return
        now = time.time()
        if now - self._last_autosave < self._autosave_interval:
            return
        self._last_autosave = now
        try:
            self.save_to_preferences(manager)
        except Exception:
            logger.exception("No se pudo autoguardar el estado emocional")

    def _apply_decay(self) -> None:
        with self._lock:
            now = time.time()
            elapsed = now - self._last_update
            self._last_update = now
            for var, rate in self.DECAY_RATES.items():
                if rate > 0:
                    decay = rate * elapsed
                    self._state[var] = max(0.0, self._state[var] - decay)

            # La cercanía decae a un ritmo diario configurable y nunca por
            # debajo del valor inicial del perfil.
            if self._closeness_decay_per_day > 0:
                current = self._state["closeness"]
                if current > self._closeness_floor:
                    decay = (self._closeness_decay_per_day / 86400.0) * elapsed
                    self._state["closeness"] = max(
                        self._closeness_floor, current - decay
                    )

    def save_to_preferences(self, memory_manager) -> None:
        """Persiste los cinco valores del perfil activo en una sola fila."""
        state = self.get_state()
        memory_manager.save_user_state(state)
        logger.debug("Saved emotional state: %s", state)

    def load_from_preferences(self, memory_manager) -> None:
        """Carga el estado completo; migra ``closeness`` legado si hace falta.

        No aplica decaimiento por el tiempo que la app estuvo cerrada: el
        reloj de decaimiento se reinicia al cargar.
        """
        stored = memory_manager.load_user_state()
        if stored:
            with self._lock:
                for field in self._state:
                    if field in stored:
                        self._state[field] = stored[field]
                self._last_update = time.time()
            logger.info("Loaded emotional state for profile")
            return

        legacy = memory_manager.get_preference("closeness")
        if legacy is not None:
            try:
                with self._lock:
                    self._state["closeness"] = max(0.0, min(1.0, float(legacy)))
                logger.info("Migrated legacy closeness value")
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid legacy closeness value")
