from unittest.mock import MagicMock

import pytest

from src.core.conversation import ConversationEngine


@pytest.fixture
def mock_provider():
    p = MagicMock()
    p.generate.return_value = "Mock response"
    return p


@pytest.fixture
def mock_prompt_builder():
    pb = MagicMock()
    pb.build_messages.return_value = [
        {"role": "system", "content": "system msg"},
        {"role": "user", "content": "Hello"},
    ]
    return pb


@pytest.fixture
def mock_memory_manager():
    mm = MagicMock()
    return mm


def test_chat_stores_messages(mock_provider, mock_prompt_builder, mock_memory_manager):
    engine = ConversationEngine(
        mock_provider, mock_prompt_builder, mock_memory_manager, {}
    )
    result = engine.chat("Hello")

    assert result == "Mock response"
    mock_memory_manager.add_message.assert_any_call("user", "Hello")
    mock_memory_manager.add_message.assert_any_call("assistant", "Mock response")


def test_chat_stream_accumulates(mock_provider, mock_prompt_builder, mock_memory_manager):
    mock_provider.generate_stream.return_value = iter(["Hel", "lo", " world"])

    engine = ConversationEngine(
        mock_provider, mock_prompt_builder, mock_memory_manager, {}
    )
    tokens = list(engine.chat_stream("Hi"))

    assert "".join(tokens) == "Hello world"
    mock_memory_manager.add_message.assert_any_call("user", "Hi")
    mock_memory_manager.add_message.assert_any_call("assistant", "Hello world")


def _seed_messages(memory_manager, count=13):
    for i in range(count):
        role = "user" if i % 2 == 0 else "assistant"
        memory_manager.add_message(role, f"Message {i}")


def test_chat_registers_suggestion_and_does_not_repeat(
    mock_provider, mock_prompt_builder, memory_manager
):
    _seed_messages(memory_manager)
    engine = ConversationEngine(
        mock_provider, mock_prompt_builder, memory_manager, {}
    )

    first = engine.chat("First")
    assert "/remember" in first

    logs = memory_manager.list_episodic_log()
    suggestion_logs = [l for l in logs if l["source"] == "suggestion"]
    assert len(suggestion_logs) == 1
    assert suggestion_logs[0]["importance_score"] == 0.0
    assert suggestion_logs[0]["chroma_id"] is None
    assert memory_manager._chroma.collections.get("episodic_memory", []) == []

    second = engine.chat("Second")
    assert "/remember" not in second
    assert len(memory_manager.list_episodic_log()) == 1


def test_chat_stream_registers_suggestion_and_does_not_repeat(
    mock_provider, mock_prompt_builder, memory_manager
):
    mock_provider.generate_stream.side_effect = [
        iter(["Mock", " response"]),
        iter(["Second", " response"]),
    ]
    _seed_messages(memory_manager)
    engine = ConversationEngine(
        mock_provider, mock_prompt_builder, memory_manager, {}
    )

    first = "".join(engine.chat_stream("First"))
    assert "/remember" in first

    logs = memory_manager.list_episodic_log()
    suggestion_logs = [l for l in logs if l["source"] == "suggestion"]
    assert len(suggestion_logs) == 1
    assert suggestion_logs[0]["chroma_id"] is None
    assert memory_manager._chroma.collections.get("episodic_memory", []) == []

    second = "".join(engine.chat_stream("Second"))
    assert "/remember" not in second


def test_chat_discards_turn_when_profile_changes_mid_response(
    mock_prompt_builder, mock_memory_manager
):
    mock_memory_manager.user_id = "perfil-a"
    provider = MagicMock()

    def generate(messages):
        # Simula el cambio de perfil ocurrido mientras el LLM respondía.
        mock_memory_manager.user_id = "perfil-b"
        return "respuesta tardía"

    provider.generate.side_effect = generate
    engine = ConversationEngine(
        provider, mock_prompt_builder, mock_memory_manager, {}
    )
    result = engine.chat("Hola")
    assert result == "respuesta tardía"
    mock_memory_manager.add_message.assert_not_called()


def test_chat_stream_does_not_store_assistant_after_profile_change(
    mock_prompt_builder, mock_memory_manager
):
    mock_memory_manager.user_id = "perfil-a"
    provider = MagicMock()

    def stream(messages):
        mock_memory_manager.user_id = "perfil-b"
        yield "Hola"
        yield " mundo"

    provider.generate_stream.side_effect = stream
    engine = ConversationEngine(
        provider, mock_prompt_builder, mock_memory_manager, {}
    )
    assert "".join(engine.chat_stream("Hi")) == "Hola mundo"
    mock_memory_manager.add_message.assert_any_call("user", "Hi")
    assert not any(
        c.args == ("assistant", "Hola mundo")
        for c in mock_memory_manager.add_message.call_args_list
    )


def test_summarize_session_respects_auto_session_summary_setting(mock_memory_manager):
    summarizer = MagicMock()
    engine = ConversationEngine(
        MagicMock(), MagicMock(), mock_memory_manager,
        {"memory": {"auto_session_summary": False}},
        episodic_summarizer=summarizer,
    )
    assert engine.summarize_session() == []
    summarizer.summarize_on_session_end.assert_not_called()

    mock_memory_manager.user_id = "u1"
    engine_enabled = ConversationEngine(
        MagicMock(), MagicMock(), mock_memory_manager,
        {"memory": {"auto_session_summary": True}},
        episodic_summarizer=summarizer,
    )
    engine_enabled.summarize_session()
    summarizer.summarize_on_session_end.assert_called_once_with(user_id="u1")
