import time

import pytest

from src.core.state import StateManager


@pytest.fixture
def state_manager():
    config = {
        "personality": {
            "initial_happiness": 0.5,
            "initial_energy": 0.8,
            "initial_curiosity": 0.6,
            "initial_closeness": 0.1,
            "initial_connection": 0.5,
        }
    }
    return StateManager(config)


def test_initial_state(state_manager):
    state = state_manager.get_state()
    assert state["happiness"] == pytest.approx(0.5, abs=0.01)
    assert state["energy"] == pytest.approx(0.8, abs=0.01)
    assert state["closeness"] == 0.1


def test_user_message_update(state_manager):
    state_manager.update("user_message")
    state = state_manager.get_state()
    assert state["connection"] > 0.5
    assert state["happiness"] > 0.5


def test_long_conversation_update(state_manager):
    state_manager.update("long_conversation", intensity=1.0)
    state = state_manager.get_state()
    assert state["closeness"] > 0.1


def test_positive_feedback(state_manager):
    state_manager.update("positive_feedback")
    state = state_manager.get_state()
    assert state["happiness"] > 0.5
    assert state["closeness"] > 0.1


def test_negative_feedback(state_manager):
    initial_closeness = state_manager.get_state()["closeness"]
    state_manager.update("negative_feedback")
    state = state_manager.get_state()
    assert state["happiness"] < 0.5
    assert state["closeness"] < initial_closeness
    assert state["closeness"] >= 0.0


def test_explicit_ignore_reduces_closeness_at_any_level(state_manager):
    state_manager._state["closeness"] = 0.1
    state_manager.update("explicit_ignore", intensity=1.0)
    assert state_manager.get_state()["closeness"] == pytest.approx(0.09)

    state_manager._state["closeness"] = 0.8
    state_manager.update("explicit_ignore", intensity=1.0)
    assert state_manager.get_state()["closeness"] == pytest.approx(0.79)


def test_closeness_gains_diminish_as_closeness_grows(state_manager):
    state_manager._state["closeness"] = 0.2
    state_manager.update("positive_feedback")
    low_gain = state_manager.get_state()["closeness"] - 0.2

    state_manager._state["closeness"] = 0.8
    state_manager.update("positive_feedback")
    high_gain = state_manager.get_state()["closeness"] - 0.8

    assert low_gain > 0
    assert high_gain > 0
    assert low_gain > high_gain


def test_closeness_never_exceeds_one(state_manager):
    state_manager._state["closeness"] = 0.999
    for _ in range(20):
        state_manager.update("positive_feedback")
    assert state_manager.get_state()["closeness"] <= 1.0
    assert state_manager.get_state()["closeness"] > 0.999


def test_goal_completed_improves_closeness_and_happiness(state_manager):
    before = state_manager.get_state()
    state_manager.update("goal_completed")
    after = state_manager.get_state()
    assert after["closeness"] > before["closeness"]
    assert after["happiness"] > before["happiness"]
    assert after["connection"] > before["connection"]


def test_clamping(state_manager):
    for _ in range(15):
        state_manager.update("positive_feedback")
    state = state_manager.get_state()
    assert state["happiness"] <= 1.0
    assert state["happiness"] >= 0.99

    state_manager._state["energy"] = 0.0
    state_manager.update("user_message", intensity=10.0)
    state = state_manager.get_state()
    assert state["energy"] >= 0.0


def test_decay(state_manager):
    initial_state = state_manager.get_state()
    state_manager._last_update = time.time() - 3600
    state = state_manager.get_state()
    assert state["energy"] < initial_state["energy"]
    # La cercanía ya está en su suelo (initial_closeness) y no baja de ahí.
    assert state["closeness"] == initial_state["closeness"]


def test_closeness_decays_per_day_while_app_open(state_manager):
    state_manager._state["closeness"] = 0.5
    state_manager._last_update = time.time() - 86400
    state = state_manager.get_state()
    assert state["closeness"] == pytest.approx(0.48, abs=0.001)


def test_closeness_decay_respects_initial_floor(state_manager):
    state_manager._state["closeness"] = 0.3
    state_manager._last_update = time.time() - 86400 * 30
    state = state_manager.get_state()
    assert state["closeness"] == pytest.approx(0.1)


def test_closeness_decay_can_be_disabled():
    config = {
        "personality": {"initial_closeness": 0.1},
        "relationship": {"closeness_decay_per_day": 0},
    }
    manager = StateManager(config)
    manager._state["closeness"] = 0.5
    manager._last_update = time.time() - 86400 * 10
    assert manager.get_state()["closeness"] == pytest.approx(0.5)


def test_invalid_closeness_decay_uses_default():
    config = {
        "personality": {"initial_closeness": 0.1},
        "relationship": {"closeness_decay_per_day": "abc"},
    }
    manager = StateManager(config)
    assert manager._closeness_decay_per_day == pytest.approx(0.02)


def test_prompt_instruction(state_manager):
    instruction = state_manager.get_prompt_instruction()
    assert "Tone:" in instruction
    assert len(instruction) > 10


def test_prompt_instruction_changes_with_closeness(state_manager):
    state_manager._state["closeness"] = 0.05
    low_instruction = state_manager.get_prompt_instruction()
    assert "formal" in low_instruction.lower()

    state_manager._state["closeness"] = 0.9
    high_instruction = state_manager.get_prompt_instruction()
    assert "familiar" in high_instruction.lower() or "affection" in high_instruction.lower()


def test_save_and_load_preferences(state_manager, memory_manager):
    state_manager._state["closeness"] = 0.42
    state_manager.save_to_preferences(memory_manager)

    config = {"personality": {"initial_closeness": 0.1}}
    new_manager = StateManager(config)
    assert new_manager.get_state()["closeness"] == 0.1
    new_manager.load_from_preferences(memory_manager)
    assert new_manager.get_state()["closeness"] == pytest.approx(0.42, abs=1e-5)


def test_load_restores_all_fields_without_offline_decay(state_manager, memory_manager):
    expected = {
        "happiness": 0.21,
        "energy": 0.32,
        "curiosity": 0.43,
        "closeness": 0.54,
        "connection": 0.65,
    }
    state_manager._state.update(expected)
    state_manager.save_to_preferences(memory_manager)

    restored = StateManager({"personality": {}})
    # Simula que el proceso llevaba un día abierto/cerrado antes de cargar.
    restored._last_update = time.time() - 86400
    restored.load_from_preferences(memory_manager)
    loaded = restored.get_state()
    for field, value in expected.items():
        assert loaded[field] == pytest.approx(value, abs=0.001)


def test_bind_persistence_autosaves_updates(state_manager, memory_manager):
    state_manager.bind_persistence(memory_manager, min_interval=0)
    state_manager.update("positive_feedback")
    stored = memory_manager.load_user_state()
    assert stored is not None
    assert stored["happiness"] == pytest.approx(
        state_manager.get_state()["happiness"], abs=0.001
    )
    assert stored["connection"] == pytest.approx(
        state_manager.get_state()["connection"], abs=0.001
    )


def test_autosave_respects_min_interval(state_manager, memory_manager):
    state_manager.bind_persistence(memory_manager, min_interval=9999)
    state_manager.update("positive_feedback")
    assert memory_manager.load_user_state() is None
