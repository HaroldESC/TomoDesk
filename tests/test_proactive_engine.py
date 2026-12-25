import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from src.personality.comment_loader import CommentLoader
from src.memory.memory import MemoryManager
from src.llm.proactive_engine import ProactiveEngine
from src.llm.proactive_policy import ProactivePolicy


def make_config() -> dict:
    return {
        "modes": {
            "proactive_comments": True,
            "proactive_cooldown_seconds": 0,
            "max_comments_per_hour": 100,
            "comment_probability": 1.0,
        },
        "personality": {"name": "Tomo"},
    }


def make_comment_loader(persist_dir) -> CommentLoader:
    data = {
        "greeting": ["Hello {name}!", "Hi there!"],
        "farewell": ["Goodbye {name}!"],
        "session_start": ["Session started!"],
        "idle_long": ["You were idle for {idle_minutes} minutes."],
        "app_opened": ["You opened {window}."],
        "random": ["Random comment!"],
    }
    path = Path(persist_dir) / "comments_test.yaml"
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f)
    return CommentLoader(str(path))


def test_handle_trigger_returns_phrase(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    result = engine.handle_trigger("farewell")
    assert result is not None
    assert "Tomo" in result


def test_handle_trigger_suppressed(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    policy.set_dnd_mode(True)
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    result = engine.handle_trigger("greeting")
    assert result is None


def test_handle_trigger_no_category(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    result = engine.handle_trigger("nonexistent")
    assert result is None


def test_handle_trigger_with_context(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    result = engine.handle_trigger("app_opened", {"window": "Chrome"})
    assert result is not None
    assert "Chrome" in result


def test_handle_trigger_with_idle_context(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    result = engine.handle_trigger("idle_long", {"idle_minutes": "15"})
    assert result is not None
    assert "15" in result


def test_delivery_callback(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())

    received = []

    def callback(comment, trigger_type):
        received.append((comment, trigger_type))

    engine.set_delivery_callback(callback)
    engine.handle_trigger("farewell")
    assert len(received) == 1
    assert received[0][1] == "farewell"


def test_get_stats(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    stats = engine.get_stats()
    assert stats["enabled"] is True


def test_stop_random_timer_returns_quickly_while_sleeping(tmp_path, memory_manager):
    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(loader, policy, memory_manager, make_config())
    engine.start_random_timer()

    time.sleep(0.05)

    start = time.monotonic()
    engine.stop_random_timer()
    elapsed = time.monotonic() - start

    assert elapsed < 0.5

# ── Comentarios proactivos con recuerdos (v1.11) ──────────────────────

class _BlockingProvider:
    def __init__(self, response="Comentario generado", error=None):
        self.response = response
        self.error = error
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def generate(self, messages):
        self.calls += 1
        self.started.set()
        if not self.release.wait(timeout=5):
            raise RuntimeError("timeout esperando release")
        if self.error:
            raise self.error
        return self.response


def test_memory_grounded_proactive_uses_llm_when_memory_exists(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = [
        {
            "id": "episodic_1",
            "document": "El usuario prepara una charla para el viernes",
            "metadata": {"kind": "goal", "timestamp": "2026-06-01T10:00:00"},
        }
    ]
    prompt_builder = MagicMock()
    prompt_builder.build_proactive_prompt.return_value = [
        {"role": "system", "content": "sys"}
    ]
    provider = _BlockingProvider("¿Cómo va esa charla del viernes?")
    provider.release.set()
    state = MagicMock()
    state.get_state.return_value = {"happiness": 0.5}

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider, state_manager=state,
    )
    received = []
    done = threading.Event()

    def callback(phrase, trigger_type):
        received.append((phrase, trigger_type))
        done.set()

    engine.set_delivery_callback(callback)
    result = engine.handle_trigger("app_opened", {"window": "PowerPoint"})
    assert result is None
    assert done.wait(timeout=2)
    assert received == [("¿Cómo va esa charla del viernes?", "app_opened")]

    memory.recall_episodic.assert_called_once()
    assert memory.recall_episodic.call_args.kwargs["purpose"] == "proactive"
    prompt_builder.build_proactive_prompt.assert_called_once()
    recalled = prompt_builder.build_proactive_prompt.call_args.kwargs["recalled_memories"]
    assert recalled[0]["id"] == "episodic_1"

    log_calls = [
        c for c in memory.log_interaction.call_args_list
        if c.args and c.args[0] == "proactive_comment"
    ]
    payload = log_calls[-1].args[1]
    assert payload["source"] == "llm"
    assert payload["memory_ids"] == ["episodic_1"]
    assert policy.get_stats()["comments_this_hour"] == 1


def test_proactive_falls_back_to_canned_when_llm_fails(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = [
        {"id": "episodic_1", "document": "Recuerdo relevante", "metadata": {}}
    ]
    prompt_builder = MagicMock()
    prompt_builder.build_proactive_prompt.return_value = []
    provider = _BlockingProvider(error=RuntimeError("LLM caído"))
    provider.release.set()

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider,
    )
    received = []
    done = threading.Event()

    def callback(phrase, trigger_type):
        received.append(phrase)
        done.set()

    engine.set_delivery_callback(callback)
    engine.handle_trigger("farewell")
    assert done.wait(timeout=2)
    assert received and "Tomo" in received[0]
    assert policy.get_stats()["comments_this_hour"] == 1
    payload = memory.log_interaction.call_args.args[1]
    assert payload["source"] == "canned"
    assert "memory_ids" not in payload


def test_proactive_skips_llm_without_relevant_memory(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = []
    prompt_builder = MagicMock()
    provider = MagicMock()
    provider.generate.return_value = "no debería usarse"

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider,
    )
    result = engine.handle_trigger("farewell")
    assert result is not None and "Tomo" in result
    provider.generate.assert_not_called()
    assert memory.log_interaction.call_args.args[1]["source"] == "canned"


def test_proactive_discards_llm_result_after_profile_switch(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = [
        {"id": "episodic_1", "document": "Recuerdo", "metadata": {}}
    ]
    prompt_builder = MagicMock()
    prompt_builder.build_proactive_prompt.return_value = []
    provider = _BlockingProvider("Comentario tardío")

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider,
    )
    received = []
    engine.set_delivery_callback(lambda phrase, trigger: received.append(phrase))

    assert engine.handle_trigger("farewell") is None
    assert provider.started.wait(timeout=2)
    memory.user_id = "otro-perfil"
    provider.release.set()

    deadline = time.time() + 2
    while engine._generation_is_busy() and time.time() < deadline:
        time.sleep(0.01)
    assert not engine._generation_is_busy()
    assert received == []
    memory.log_interaction.assert_not_called()


def test_proactive_discards_llm_result_if_policy_disabled_meanwhile(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = [
        {"id": "episodic_1", "document": "Recuerdo", "metadata": {}}
    ]
    prompt_builder = MagicMock()
    prompt_builder.build_proactive_prompt.return_value = []
    provider = _BlockingProvider("Comentario tardío")

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider,
    )
    received = []
    engine.set_delivery_callback(lambda phrase, trigger: received.append(phrase))

    engine.handle_trigger("farewell")
    assert provider.started.wait(timeout=2)
    policy.set_dnd_mode(True)
    provider.release.set()

    deadline = time.time() + 2
    while engine._generation_is_busy() and time.time() < deadline:
        time.sleep(0.01)
    assert received == []
    memory.log_interaction.assert_not_called()


def test_proactive_single_flight_ignores_concurrent_trigger(tmp_path):
    memory = MagicMock()
    memory.user_id = "default"
    memory.recall_episodic.return_value = [
        {"id": "episodic_1", "document": "Recuerdo", "metadata": {}}
    ]
    prompt_builder = MagicMock()
    prompt_builder.build_proactive_prompt.return_value = []
    provider = _BlockingProvider("Primero")

    loader = make_comment_loader(tmp_path)
    policy = ProactivePolicy(make_config())
    engine = ProactiveEngine(
        loader, policy, memory, make_config(),
        prompt_builder=prompt_builder, provider=provider,
    )
    received = []
    engine.set_delivery_callback(lambda phrase, trigger: received.append(phrase))

    engine.handle_trigger("farewell")
    assert provider.started.wait(timeout=2)
    assert engine.handle_trigger("farewell") is None
    assert provider.calls == 1
    provider.release.set()

    deadline = time.time() + 2
    while engine._generation_is_busy() and time.time() < deadline:
        time.sleep(0.01)
    assert received == ["Primero"]
