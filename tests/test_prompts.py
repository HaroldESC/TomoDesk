import logging
from unittest.mock import MagicMock

import pytest

from src.llm.prompts import PromptBuilder


@pytest.fixture
def config():
    return {
        "personality": {
            "name": "Tomo",
            "traits": "friendly, curious, helpful",
        }
    }


@pytest.fixture
def mock_context_builder():
    cb = MagicMock()
    cb.build_system_message.return_value = "[System]\nYou are Tomo..."
    cb.build_context.return_value = "[Context]\nTime: 14:30\nActive window: Code"
    return cb


@pytest.fixture
def mock_memory_manager():
    mm = MagicMock()
    mm.get_recent_messages.return_value = []
    mm.query_episodic.return_value = []
    mm.query_memories.return_value = []
    return mm


def test_build_messages_basic(config, mock_context_builder, mock_memory_manager):
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("Hello", emotional_state={"happiness": 0.5})

    assert messages[0]["role"] == "system"
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"] == "Hello"


def test_build_messages_with_memories(config, mock_context_builder, mock_memory_manager):
    mock_memory_manager.query_episodic.return_value = [
        {"document": "User likes Python", "distance": 0.5}
    ]
    mock_memory_manager.query_memories.return_value = [
        {"document": "User prefers dark mode", "distance": 0.3}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query")

    assert "[Important Memories]" in messages[0]["content"]
    assert "User likes Python" in messages[0]["content"]
    assert "[Things I Know About You]" in messages[0]["content"]
    assert "User prefers dark mode" in messages[0]["content"]


def test_build_messages_without_memories(config, mock_context_builder, mock_memory_manager):
    mock_memory_manager.query_episodic.return_value = [
        {"document": "User likes Python"}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query", include_memories=False)

    assert "[Important Memories]" not in messages[0]["content"]


def test_build_messages_include_notes_false_skips_notes(
    config, mock_context_builder, mock_memory_manager
):
    config["memory"] = {"include_notes": False}
    mock_memory_manager.search_notes_semantic.return_value = [
        {"metadata": {"title": "Python notes"}}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query")

    mock_memory_manager.search_notes_semantic.assert_not_called()
    assert "[Relevant Notes]" not in messages[0]["content"]


def test_build_messages_medium_term_disabled_skips_notes(
    config, mock_context_builder, mock_memory_manager
):
    config["memory"] = {"medium_term_enabled": False}
    mock_memory_manager.search_notes_semantic.return_value = [
        {"metadata": {"title": "Python notes"}}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query")

    mock_memory_manager.search_notes_semantic.assert_not_called()
    assert "[Relevant Notes]" not in messages[0]["content"]


def test_build_messages_long_term_disabled_skips_memories(
    config, mock_context_builder, mock_memory_manager
):
    config["memory"] = {"long_term_enabled": False}
    mock_memory_manager.query_episodic.return_value = [
        {"document": "User likes Python", "distance": 0.5}
    ]
    mock_memory_manager.query_memories.return_value = [
        {"document": "User prefers dark mode", "distance": 0.3}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query")

    mock_memory_manager.query_episodic.assert_not_called()
    mock_memory_manager.query_memories.assert_not_called()
    assert "[Important Memories]" not in messages[0]["content"]
    assert "[Things I Know About You]" not in messages[0]["content"]


def test_build_messages_defaults_memory_flags_true(
    config, mock_context_builder, mock_memory_manager
):
    mock_memory_manager.search_notes_semantic.return_value = [
        {"metadata": {"title": "Python notes"}}
    ]

    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_messages("test query")

    mock_memory_manager.search_notes_semantic.assert_called_once()
    assert "[Relevant Notes]" in messages[0]["content"]


def test_build_proactive_prompt(config, mock_context_builder, mock_memory_manager):
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_proactive_prompt("User opened Spotify")

    assert messages[-1]["role"] == "user"
    assert "You noticed: User opened Spotify" in messages[-1]["content"]


def test_build_messages_debug_prompt_dumped_when_enabled(
    config, mock_context_builder, mock_memory_manager, caplog
):
    config["logs"] = {"debug_prompts": True}
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)

    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_messages("Hello", emotional_state={"happiness": 0.5})

    assert "=== PROMPT (chat) ===" in caplog.text
    assert "--- system ---" in caplog.text
    assert "You are Tomo" in caplog.text
    assert "--- user ---" in caplog.text
    assert "Hello" in caplog.text


def test_build_proactive_prompt_debug_dumped_when_enabled(
    config, mock_context_builder, mock_memory_manager, caplog
):
    config["logs"] = {"debug_prompts": True}
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)

    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_proactive_prompt("User opened Spotify")

    assert "=== PROMPT (proactive) ===" in caplog.text
    assert "User opened Spotify" in caplog.text
    assert "=== END PROMPT ===" in caplog.text


def test_build_messages_debug_prompt_off_by_default(
    config, mock_context_builder, mock_memory_manager, caplog
):
    config["logs"] = {"debug_prompts": False}
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)

    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_messages("Hello")

    assert "PROMPT" not in caplog.text


def test_debug_prompt_includes_provider_temperature_and_context(
    config, mock_context_builder, mock_memory_manager, caplog
):
    config["logs"] = {"debug_prompts": True}
    config["llm"] = {
        "provider": "llama_cpp",
        "temperature": 0.8,
        "llama_cpp": {
            "model_path": "data/models/Llama-3.2-1B-Instruct-Q4_K_M.gguf",
            "n_ctx": 4096,
        },
    }
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)

    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_messages("Hello")

    text = caplog.text
    assert "provider: llama_cpp" in text
    assert "model: Llama-3.2-1B-Instruct-Q4_K_M.gguf" in text
    assert "temperature: 0.8" in text
    assert "context_length: 4096" in text
    assert "prompt_messages:" in text
    assert "prompt_chars:" in text


def test_debug_prompt_reports_provider_default_temperature_and_managed_context(
    config, mock_context_builder, mock_memory_manager, caplog
):
    config["logs"] = {"debug_prompts": True}
    config["llm"] = {
        "provider": "openai_compatible",
        "model": "gpt-x",
        "endpoint": "https://user:pass@api.example.com/v1?token=secret",
        "temperature": None,
    }
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)

    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_messages("Hello")

    text = caplog.text
    assert "temperature: provider-default" in text
    assert "context_length: provider-managed" in text
    assert "endpoint: https://api.example.com/v1" in text
    assert "pass" not in text
    assert "secret" not in text


def test_debug_prompt_uses_runtime_info(config, mock_context_builder, mock_memory_manager, caplog):
    from src.llm.provider_specs import ProviderInfo

    config["logs"] = {"debug_prompts": True}
    runtime = MagicMock()
    runtime.describe.return_value = ProviderInfo(
        kind="ollama",
        model="qwen2.5:7b",
        endpoint="http://localhost:11434",
        temperature=None,
        context_length=8192,
    )
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager, provider_runtime=runtime
    )
    with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
        builder.build_messages("Hello")
    assert "provider: ollama" in caplog.text
    assert "model: qwen2.5:7b" in caplog.text
    assert "context_length: 8192" in caplog.text


def test_runtime_debug_override_does_not_modify_config(
    config, mock_context_builder, mock_memory_manager, caplog
):
    from src.config.runtime_flags import (
        clear_debug_prompts_override,
        set_debug_prompts_override,
    )

    config["logs"] = {"debug_prompts": False}
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    set_debug_prompts_override(True)
    try:
        with caplog.at_level(logging.INFO, logger="src.llm.prompts"):
            builder.build_messages("Hello")
        assert "PROMPT (chat)" in caplog.text
        assert config["logs"]["debug_prompts"] is False
    finally:
        clear_debug_prompts_override()


def test_build_messages_includes_profile_block(config, mock_context_builder, mock_memory_manager):
    profile_manager = MagicMock()
    profile_manager.get_active_user_id.return_value = "u1"
    profile_manager.get_profile.return_value = {
        "id": "u1",
        "display_name": "Ana",
        "preferred_name": "Anita",
        "language": "en",
        "response_style": "concise",
    }
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager,
        profile_manager=profile_manager,
    )
    messages = builder.build_messages("Hello")
    system = messages[0]["content"]
    assert "[User profile]" in system
    assert "Call the user: Anita" in system
    assert "Conversation language: en" in system
    assert "Preferred response style: concise" in system


def test_build_messages_includes_profile_preferences(
    config, mock_context_builder, mock_memory_manager
):
    profile_manager = MagicMock()
    profile_manager.get_active_user_id.return_value = "u1"
    profile_manager.get_profile.return_value = {
        "id": "u1",
        "display_name": "Ana",
        "preferred_name": "Anita",
        "language": "en",
        "response_style": "concise",
        "preferences": {
            "about": "Works as a teacher",
            "interests": "",
            "communication": "Keep it warm",
        },
    }
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager,
        profile_manager=profile_manager,
    )
    system = builder.build_messages("Hello")[0]["content"]
    assert "[User preferences]" in system
    assert "About the user: Works as a teacher" in system
    assert "Interests:" not in system
    assert "How to treat the user: Keep it warm" in system


def test_build_proactive_prompt_includes_profile_preferences(
    config, mock_context_builder, mock_memory_manager
):
    profile_manager = MagicMock()
    profile_manager.get_active_user_id.return_value = "u1"
    profile_manager.get_profile.return_value = {
        "id": "u1",
        "display_name": "Ana",
        "preferred_name": "Anita",
        "language": "en",
        "response_style": "balanced",
        "preferences": {
            "about": "",
            "interests": "Chess",
            "communication": "",
        },
    }
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager,
        profile_manager=profile_manager,
    )
    system = builder.build_proactive_prompt("app_opened")[0]["content"]
    assert "[User preferences]" in system
    assert "Interests: Chess" in system
    assert "About the user:" not in system
    assert "How to treat the user:" not in system


def test_profile_preferences_section_omitted_when_empty(
    config, mock_context_builder, mock_memory_manager
):
    profile_manager = MagicMock()
    profile_manager.get_active_user_id.return_value = "u1"
    profile_manager.get_profile.return_value = {
        "id": "u1",
        "display_name": "Ana",
        "preferred_name": "Anita",
        "language": "en",
        "response_style": "concise",
        "preferences": {
            "about": "",
            "interests": "   ",
            "communication": "",
        },
    }
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager,
        profile_manager=profile_manager,
    )
    assert "[User preferences]" not in builder.build_messages("Hello")[0]["content"]
    assert "[User preferences]" not in (
        builder.build_proactive_prompt("app_opened")[0]["content"]
    )


def test_build_messages_profile_errors_are_ignored(config, mock_context_builder, mock_memory_manager):
    profile_manager = MagicMock()
    profile_manager.get_profile.side_effect = RuntimeError("boom")
    builder = PromptBuilder(
        config, mock_context_builder, mock_memory_manager,
        profile_manager=profile_manager,
    )
    assert "[User profile]" not in builder.build_messages("Hello")[0]["content"]


def test_build_proactive_prompt_includes_recalled_memories(config, mock_context_builder, mock_memory_manager):
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_proactive_prompt(
        "app_opened",
        recalled_memories=[
            {
                "document": "User está preparando una charla",
                "metadata": {"timestamp": "2026-06-01T10:00:00"},
            }
        ],
    )
    system = messages[0]["content"]
    assert "[Recalled Memories]" in system
    assert "User está preparando una charla" in system
    assert "never invent" in system
    assert "Make a brief, natural comment" in messages[-1]["content"]


def test_build_proactive_prompt_without_memories_has_no_section(config, mock_context_builder, mock_memory_manager):
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    messages = builder.build_proactive_prompt("app_opened")
    assert "[Recalled Memories]" not in messages[0]["content"]


def test_build_messages_respects_memory_policy_toggles(config, mock_context_builder, mock_memory_manager):
    mock_memory_manager.query_episodic.return_value = [
        {"document": "Recuerdo", "distance": 0.1, "metadata": {}}
    ]
    mock_memory_manager.query_memories.return_value = [
        {"document": "Dato largo", "distance": 0.1, "metadata": {}}
    ]
    mock_memory_manager.search_notes_semantic.return_value = [
        {"document": "Nota", "metadata": {"title": "Nota relevante"}}
    ]

    config["memory"] = {"long_term_enabled": False, "medium_term_enabled": False}
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    system = builder.build_messages("Hola")[0]["content"]
    assert "[Important Memories]" not in system
    assert "[Things I Know About You]" not in system
    assert "[Relevant Notes]" not in system
    mock_memory_manager.query_episodic.assert_not_called()
    mock_memory_manager.query_memories.assert_not_called()
    mock_memory_manager.search_notes_semantic.assert_not_called()


def test_build_messages_includes_active_goals(
    config, mock_context_builder, mock_memory_manager
):
    mock_memory_manager.list_goals.return_value = [
        {"id": 1, "summary": "Aprender guitarra", "status": "active"},
        {"id": 2, "summary": "Terminar el proyecto", "status": "active"},
    ]
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    system = builder.build_messages("Hello")[0]["content"]
    assert "[Active Goals]" in system
    assert "- Aprender guitarra" in system
    assert "- Terminar el proyecto" in system
    mock_memory_manager.list_goals.assert_called_once_with(status="active", limit=5)


def test_build_proactive_prompt_includes_active_goals(
    config, mock_context_builder, mock_memory_manager
):
    mock_memory_manager.list_goals.return_value = [
        {"id": 1, "summary": "Correr una maratón", "status": "active"}
    ]
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    system = builder.build_proactive_prompt("app_opened")[0]["content"]
    assert "[Active Goals]" in system
    assert "- Correr una maratón" in system


def test_active_goals_section_caps_and_skips_empty(
    config, mock_context_builder, mock_memory_manager
):
    mock_memory_manager.list_goals.return_value = [
        {"id": 1, "summary": "   "},
        "not-a-dict",
        {"id": 2, "summary": "Meta válida"},
    ]
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    system = builder.build_messages("Hello")[0]["content"]
    assert "[Active Goals]" in system
    assert system.count("\n- ") == 1
    assert "- Meta válida" in system
    assert "not-a-dict" not in system


def test_active_goals_section_omitted_when_empty_or_error(
    config, mock_context_builder, mock_memory_manager
):
    mock_memory_manager.list_goals.return_value = []
    builder = PromptBuilder(config, mock_context_builder, mock_memory_manager)
    assert "[Active Goals]" not in builder.build_messages("Hello")[0]["content"]

    mock_memory_manager.list_goals.side_effect = RuntimeError("db down")
    assert "[Active Goals]" not in builder.build_messages("Hello")[0]["content"]
