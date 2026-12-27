import logging
import random
import threading
from typing import Dict, Optional

from src.personality.comment_loader import CommentLoader
from src.memory.memory import MemoryManager
from src.llm.proactive_policy import ProactivePolicy

logger = logging.getLogger(__name__)

_TRIGGER_DESCRIPTIONS = {
    "session_start": "the application session just started",
    "session_return": "the user just returned after being idle",
    "idle_long": "the user has been idle for {idle_minutes} minutes",
    "app_opened": "the user just opened {window}",
    "app_closed_after_long": (
        "the user had {window} open for {duration_minutes} minutes"
    ),
    "app_switching_frequent": (
        "the user is switching windows very frequently ({count} switches)"
    ),
    "first_app_of_day": "the user opened {window} for the first time today",
    "music_detected": "the user is listening to music in {window}",
    "coding_detected": "the user is coding in {window}",
    "late_night": "it is late at night ({hour}:00)",
    "system_resources": (
        "system usage is high (CPU {cpu}%, RAM {ram}%) with {window} open"
    ),
    "app_focus_prolonged": (
        "the user has been focused on {window} for {minutes} minutes"
    ),
    "random": "a random moment to check in with the user",
    "greeting": "the user greeted you",
    "farewell": "the user is saying goodbye",
}


class ProactiveEngine:
    def __init__(
        self,
        comment_loader: CommentLoader,
        policy: ProactivePolicy,
        memory_manager: MemoryManager,
        config: Dict,
        pack_manager=None,
        prompt_builder=None,
        provider=None,
        state_manager=None,
    ):
        self.comment_loader = comment_loader
        self.policy = policy
        self.memory_manager = memory_manager
        self.config = config
        self.pack_manager = pack_manager
        self.prompt_builder = prompt_builder
        self.provider = provider
        self.state_manager = state_manager
        self._on_comment_callback = None
        self._random_timer_thread: threading.Thread | None = None
        self._running = False
        self._stop_event = threading.Event()
        self._generation_lock = threading.Lock()
        self._generation_in_progress = False

    def set_delivery_callback(self, callback):
        self._on_comment_callback = callback

    def note_user_message(self) -> None:
        """Registra actividad del usuario para la regla de conversación reciente."""
        note = getattr(self.policy, "note_user_message", None)
        if callable(note):
            note()

    def _describe_trigger(self, trigger_type: str, context: Dict = None) -> str:
        """Traduce un disparador interno a una frase legible para el LLM."""
        template = _TRIGGER_DESCRIPTIONS.get(trigger_type)
        if template is None:
            return trigger_type.replace("_", " ")
        values = {
            str(key): str(value)
            for key, value in (context or {}).items()
            if value is not None
        }
        try:
            return template.format(**values)
        except (KeyError, IndexError, ValueError):
            return trigger_type.replace("_", " ")

    def handle_trigger(
        self, trigger_type: str, context: Dict = None
    ) -> Optional[str]:
        logger.debug("handle_trigger called: type=%s", trigger_type)
        decision = self.policy.evaluate(trigger_type)
        if not decision.allowed:
            logger.debug(
                "Trigger '%s' suppressed by policy (%s %s)",
                trigger_type,
                decision.rule,
                decision.detail,
            )
            return None

        if self._can_generate_with_memory():
            # Una sola generación en curso: los disparos concurrentes se
            # descartan en vez de caer al comentario fijo (evitaría duplicados).
            if self._generation_is_busy():
                logger.debug("Proactive generation already in flight; skipping")
                return None
            memories = self._recall_for_trigger(trigger_type, context)
            if memories:
                with self._generation_lock:
                    if self._generation_in_progress:
                        return None
                    self._generation_in_progress = True
                self.policy.record_comment()
                user_id = getattr(self.memory_manager, "user_id", None)
                threading.Thread(
                    target=self._generate_and_deliver,
                    args=(trigger_type, context or {}, memories, user_id),
                    daemon=True,
                ).start()
                return None

        phrase = self._pick_canned_phrase(trigger_type, context)
        if phrase is None:
            return None
        self._deliver(phrase, trigger_type, context, source="canned")
        return phrase

    def _can_generate_with_memory(self) -> bool:
        return self.prompt_builder is not None and self.provider is not None

    def _generation_is_busy(self) -> bool:
        with self._generation_lock:
            return self._generation_in_progress

    def _recall_for_trigger(
        self, trigger_type: str, context: Dict = None
    ) -> list:
        parts = [trigger_type]
        if context:
            parts.extend(str(v) for v in context.values() if v is not None)
        if len(parts) == 1:
            parts.append("goal project commitment")
        query = " ".join(parts).strip()
        if not query:
            return []
        try:
            return self.memory_manager.recall_episodic(
                query, n=2, purpose="proactive"
            ) or []
        except Exception:
            logger.debug("Episodic recall for proactive trigger failed", exc_info=True)
            return []

    def _generate_and_deliver(
        self,
        trigger_type: str,
        context: Dict,
        memories: list,
        user_id: str | None,
    ) -> None:
        try:
            emotional_state = None
            if self.state_manager is not None:
                emotional_state = self.state_manager.get_state()
            prompt = self.prompt_builder.build_proactive_prompt(
                self._describe_trigger(trigger_type, context),
                emotional_state=emotional_state,
                state_manager=self.state_manager,
                recalled_memories=memories,
            )
            text = self.provider.generate(prompt)
            phrase = (text or "").strip()
            if not phrase:
                raise ValueError("empty proactive response")

            if not self._delivery_is_still_valid(user_id):
                return
            self._deliver(
                phrase,
                trigger_type,
                context,
                source="llm",
                memory_ids=[
                    m.get("id") for m in memories if m.get("id")
                ],
                record_policy=False,
            )
        except Exception:
            logger.warning(
                "Memory-grounded proactive comment failed; using canned fallback",
                exc_info=True,
            )
            if not self._delivery_is_still_valid(user_id):
                return
            fallback = self._pick_canned_phrase(trigger_type, context)
            if fallback is not None:
                self._deliver(
                    fallback, trigger_type, context, source="canned",
                    record_policy=False,
                )
        finally:
            with self._generation_lock:
                self._generation_in_progress = False

    def _delivery_is_still_valid(self, user_id: str | None) -> bool:
        current = getattr(self.memory_manager, "user_id", None)
        if current != user_id:
            logger.info("Discarding proactive comment after profile switch")
            return False
        if not self.policy.is_enabled():
            logger.info("Discarding proactive comment: policy disabled meanwhile")
            return False
        return True

    def _pick_canned_phrase(
        self, trigger_type: str, context: Dict = None
    ) -> Optional[str]:
        replacements = {
            "name": self.config.get("personality", {}).get("name", "Tomo")
        }
        if context:
            replacements.update(context)

        phrase = None
        if self.pack_manager:
            logger.debug("Pack manager available, active=%s, packs=%s",
                         self.pack_manager._active_pack,
                         list(self.pack_manager._packs.keys()))
            pack_phrases = self.pack_manager.get_phrases(trigger_type)
            logger.debug("get_phrases(%s) returned: %s", trigger_type,
                         f"{len(pack_phrases)} phrases" if pack_phrases else "None")
            if pack_phrases:
                phrase = random.choice(pack_phrases)
                if phrase:
                    try:
                        phrase = phrase.format(**replacements)
                    except KeyError:
                        pass
        else:
            logger.debug("No pack manager available")

        if phrase is None:
            if not self.comment_loader.has_category(trigger_type):
                logger.debug("No phrases for trigger '%s'", trigger_type)
                return None
            phrase = self.comment_loader.get_random(trigger_type, replacements)
        return phrase

    def _deliver(
        self,
        phrase: str,
        trigger_type: str,
        context: Dict = None,
        source: str = "canned",
        memory_ids: list | None = None,
        record_policy: bool = True,
    ) -> None:
        if record_policy:
            self.policy.record_comment()
        payload = {
            "trigger": trigger_type,
            "comment": phrase,
            "context": context or {},
            "source": source,
        }
        if memory_ids:
            payload["memory_ids"] = memory_ids
        self.memory_manager.log_interaction("proactive_comment", payload)

        if self._on_comment_callback:
            self._on_comment_callback(phrase, trigger_type)

        logger.info("Proactive comment [%s/%s]: %s", trigger_type, source, phrase)

    def start_random_timer(self) -> None:
        self._running = True
        self._stop_event.clear()
        tracker = getattr(self.policy, "input_tracker", None)
        if tracker is not None:
            try:
                tracker.start()
            except Exception:
                logger.debug("Could not start input activity tracker", exc_info=True)
        self._random_timer_thread = threading.Thread(
            target=self._random_loop, daemon=True
        )
        self._random_timer_thread.start()
        logger.info("Random comment timer started")

    def stop_random_timer(self) -> None:
        self._running = False
        self._stop_event.set()
        if self._random_timer_thread:
            self._random_timer_thread.join(timeout=1)
        tracker = getattr(self.policy, "input_tracker", None)
        if tracker is not None:
            try:
                tracker.stop()
            except Exception:
                logger.debug("Could not stop input activity tracker", exc_info=True)
        logger.info("Random comment timer stopped")

    def _random_loop(self) -> None:
        while not self._stop_event.is_set():
            if not self._stop_event.is_set():
                self.handle_trigger("random")
            for _ in range(120):
                if self._stop_event.wait(1):
                    return

    def get_stats(self) -> Dict:
        return self.policy.get_stats()
