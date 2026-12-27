import logging
from typing import Dict, List

from src.config.runtime_flags import debug_prompts_enabled
from src.llm.provider_specs import build_provider_info

logger = logging.getLogger(__name__)


class PromptBuilder:
    def __init__(
        self,
        config: Dict,
        context_builder,
        memory_manager,
        i18n=None,
        provider_runtime=None,
        profile_manager=None,
    ):
        self._config = config
        self._context_builder = context_builder
        self._memory_manager = memory_manager
        self._i18n = i18n
        self._provider_runtime = provider_runtime
        self._profile_manager = profile_manager

    def build_messages(
        self,
        user_input: str,
        emotional_state: Dict = None,
        include_memories: bool = True,
        state_manager=None,
    ) -> List[Dict[str, str]]:
        messages = []

        context = self._context_builder.build_context()
        system_content = (self._build_system_prompt(emotional_state, state_manager)
                          + "\n\n" + context + self._profile_block()
                          + self._goals_block())

        if include_memories:
            memory_config = self._config.get("memory", {})
            if memory_config.get("long_term_enabled", True):
                episodic = self._memory_manager.query_episodic(user_input, n=3)
                relevant_episodic = [
                    m for m in episodic if self._within_distance(m)
                ]
                if relevant_episodic:
                    relevant_text = "\n".join([
                        f"- [{m.get('metadata', {}).get('timestamp', 'Unknown')}] {m.get('document', '')}"
                        for m in relevant_episodic
                    ])
                    system_content += f"\n\n[Important Memories]\n{relevant_text}"

                long_term = self._memory_manager.query_memories(user_input, n=3)
                relevant_lt = [m for m in long_term if self._within_distance(m)]
                if relevant_lt:
                    lt_text = "\n".join([
                        f"- {m.get('document', '')}" for m in relevant_lt
                    ])
                    system_content += f"\n\n[Things I Know About You]\n{lt_text}"

            if (
                memory_config.get("medium_term_enabled", True)
                and memory_config.get("include_notes", True)
            ):
                relevant_notes = self._memory_manager.search_notes_semantic(
                    user_input, n=2
                )
                if relevant_notes:
                    notes_text = "\n".join(
                        [
                            f"- Note: {n.get('metadata', {}).get('title', 'Untitled')}"
                            for n in relevant_notes
                        ]
                    )
                    system_content += f"\n\n[Relevant Notes]\n{notes_text}"

        messages.append({"role": "system", "content": system_content})

        history = self._memory_manager.get_recent_messages(n=10)
        messages.extend(history)

        messages.append({"role": "user", "content": user_input})

        self._log_prompt(messages, "chat")
        return messages

    def build_proactive_prompt(
        self,
        trigger_description: str,
        emotional_state: Dict = None,
        state_manager=None,
        recalled_memories: List[Dict] = None,
    ) -> List[Dict[str, str]]:
        messages = []

        context = self._context_builder.build_context()
        system_content = (self._build_system_prompt(emotional_state, state_manager)
                          + "\n\n" + context + self._profile_block()
                          + self._goals_block())

        memories = recalled_memories or []
        if memories:
            lines = [
                f"- [{m.get('metadata', {}).get('timestamp', 'Unknown')}] "
                f"{m.get('document', '')}"
                for m in memories
                if m.get("document")
            ]
            if lines:
                system_content += (
                    "\n\n[Recalled Memories]\n"
                    + "\n".join(lines)
                    + "\nUse a recalled memory only when it is genuinely relevant "
                      "to the current situation. Do not force a mention, do not "
                      "reveal private details unnecessarily, and never invent "
                      "a memory that is not listed."
                )

        messages.append({"role": "system", "content": system_content})

        history = self._memory_manager.get_recent_messages(n=10)
        messages.extend(history)

        messages.append(
            {
                "role": "user",
                "content": f"[You noticed: {trigger_description}. Make a brief, natural comment about this.]",
            }
        )

        self._log_prompt(messages, "proactive")
        return messages

    @staticmethod
    def _within_distance(memory: Dict, threshold: float = 1.5) -> bool:
        distance = memory.get("distance", 0)
        return distance is None or distance < threshold

    def _profile_block(self) -> str:
        if self._profile_manager is None:
            return ""
        try:
            profile = self._profile_manager.get_profile(
                self._profile_manager.get_active_user_id()
            )
        except Exception:
            return ""
        if not profile:
            return ""
        name = (profile.get("preferred_name") or profile.get("display_name") or "").strip()
        if not name:
            return ""
        lines = [
            "",
            "[User profile]",
            f"Call the user: {name}",
            f"Conversation language: {profile.get('language') or 'es'}",
            f"Preferred response style: {profile.get('response_style') or 'balanced'}",
        ]
        preferences = profile.get("preferences")
        if isinstance(preferences, dict):
            preference_lines = []
            for key, label in (
                ("about", "About the user"),
                ("interests", "Interests"),
                ("communication", "How to treat the user"),
            ):
                value = str(preferences.get(key) or "").strip()
                if value:
                    preference_lines.append(f"{label}: {value}")
            if preference_lines:
                lines.append("")
                lines.append("[User preferences]")
                lines.extend(preference_lines)
        return "\n".join(lines)

    def _goals_block(self) -> str:
        """Bloque con los objetivos activos del perfil (máx. 5)."""
        lister = getattr(self._memory_manager, "list_goals", None)
        if not callable(lister):
            return ""
        try:
            goals = lister(status="active", limit=5) or []
        except Exception:
            logger.debug("No se pudieron cargar los objetivos activos", exc_info=True)
            return ""
        lines = []
        for goal in goals:
            if not isinstance(goal, dict):
                continue
            summary = str(goal.get("summary") or "").strip()
            if summary:
                lines.append(f"- {summary[:300]}")
        if not lines:
            return ""
        return (
            "\n\n[Active Goals]\n"
            + "\n".join(lines)
            + "\nReference these goals naturally when relevant. Do not invent "
              "progress, completions, or goals that are not listed."
        )

    def _provider_info(self):
        if self._provider_runtime is not None:
            try:
                return self._provider_runtime.describe()
            except Exception:
                logger.debug("No se pudo describir el proveedor activo", exc_info=True)
        return build_provider_info(self._config)

    def _log_prompt(self, messages: List[Dict[str, str]], label: str) -> None:
        if not debug_prompts_enabled(self._config):
            return

        info = self._provider_info()
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
        temperature = (
            "provider-default"
            if info.temperature is None
            else f"{info.temperature:g}"
        )
        context_length = (
            "provider-managed"
            if info.context_length is None
            else str(info.context_length)
        )
        block = [
            f"=== PROMPT ({label}) ===",
            f"provider: {info.kind}",
            f"model: {info.model or '-'}",
            f"temperature: {temperature}",
            f"context_length: {context_length}",
            f"prompt_messages: {len(messages)}",
            f"prompt_chars: {prompt_chars} (~{prompt_chars // 4} tokens est.)",
        ]
        if info.endpoint:
            block.append(f"endpoint: {info.endpoint}")
        for message in messages:
            block.append(f"--- {message.get('role', '?')} ---")
            block.append(str(message.get("content", "")))
        block.append("=== END PROMPT ===")
        logger.info("\n" + "\n".join(block))

    def _build_system_prompt(self, emotional_state: Dict = None, state_manager=None) -> str:
        if self._i18n:
            personality = self._config["personality"]
            name = personality.get("name", "Tomo")
            traits = personality.get("traits", "friendly, curious, helpful")

            happiness = 0.5
            energy = 0.5
            closeness = 0.5
            connection = 0.5

            if emotional_state is not None:
                happiness = emotional_state.get('happiness', 0.5)
                energy = emotional_state.get('energy', 0.5)
                closeness = emotional_state.get('closeness', 0.5)
                connection = emotional_state.get('connection', 0.5)

            prompt = self._i18n.t(
                "prompts.system",
                name=name,
                traits=traits,
                happiness=happiness,
                energy=energy,
                closeness=closeness,
                connection=connection,
                language=self._i18n.get_current_language(),
            )

            if state_manager is not None:
                instruction = state_manager.get_prompt_instruction()
                if instruction:
                    prompt += f"\n{instruction}"

            return prompt
        else:
            return self._context_builder.build_system_message(emotional_state, state_manager)
