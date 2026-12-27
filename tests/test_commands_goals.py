from unittest.mock import MagicMock

from src.system.commands import format_proactive_status, handle_command


def test_goal_add_list_and_done(memory_manager, mock_i18n):
    msg, cont = handle_command(
        "/goal add Aprender guitarra", memory_manager, {}, i18n=mock_i18n
    )
    assert cont is True
    assert "commands.goal_added" in msg

    goals = memory_manager.list_goals(status="active")
    assert len(goals) == 1
    goal_id = goals[0]["id"]

    msg, _ = handle_command("/goal list", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_list_header" in msg
    assert "commands.goal_list_item" in msg

    state = MagicMock()
    msg, _ = handle_command(
        f"/goal done {goal_id}",
        memory_manager,
        {},
        state_manager=state,
        i18n=mock_i18n,
    )
    assert "commands.goal_completed" in msg
    state.update.assert_called_once_with("goal_completed")
    assert memory_manager.list_goals(status="active") == []
    assert memory_manager.list_goals(status="completed")[0]["id"] == goal_id


def test_goal_done_without_state_manager_does_not_fail(memory_manager, mock_i18n):
    memory_manager.add_goal("Meta")
    goal_id = memory_manager.list_goals()[0]["id"]
    msg, cont = handle_command(
        f"/goal done {goal_id}", memory_manager, {}, i18n=mock_i18n
    )
    assert cont is True
    assert "commands.goal_completed" in msg
    assert memory_manager.get_goal(goal_id)["status"] == "completed"


def test_goal_drop_and_not_found(memory_manager, mock_i18n):
    memory_manager.add_goal("Meta")
    goal_id = memory_manager.list_goals()[0]["id"]
    msg, _ = handle_command("/goal drop 99999", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_not_found" in msg

    msg, _ = handle_command(
        f"/goal drop {goal_id}", memory_manager, {}, i18n=mock_i18n
    )
    assert "commands.goal_dropped" in msg
    assert memory_manager.get_goal(goal_id)["status"] == "abandoned"


def test_goal_empty_lists_and_usage(memory_manager, mock_i18n):
    msg, _ = handle_command("/goal list", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_empty" in msg

    msg, _ = handle_command("/goal add", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_usage" in msg

    msg, _ = handle_command("/goal done abc", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_usage" in msg

    msg, _ = handle_command("/goal nonsense", memory_manager, {}, i18n=mock_i18n)
    assert "commands.goal_usage" in msg


def test_mood_command_shows_stage_progress(mock_i18n):
    state = MagicMock()
    state.get_state.return_value = {
        "happiness": 0.5,
        "energy": 0.5,
        "curiosity": 0.5,
        "closeness": 0.35,
        "connection": 0.5,
    }
    msg, cont = handle_command(
        "/mood", None, {}, state_manager=state, i18n=mock_i18n
    )
    assert cont is True
    assert "commands.mood_stage" in msg
    stage_calls = [
        call
        for call in mock_i18n.t.call_args_list
        if call.args and call.args[0] == "commands.mood_stage"
    ]
    assert stage_calls
    assert stage_calls[-1].kwargs["progress"] == 50
    assert stage_calls[-1].kwargs["next_stage"] == "dialogs.profiles.stage_close"


def test_proactive_status_shows_last_decision(mock_i18n):
    stats = {
        "enabled": True,
        "focus_mode": False,
        "dnd_mode": False,
        "comments_this_hour": 0,
        "cooldown_remaining": 0,
        "last_decision": {
            "allowed": False,
            "rule": "typing",
            "detail": "",
            "trigger": "random",
            "timestamp": 1000.0,
        },
    }
    msg = format_proactive_status(stats, mock_i18n)
    assert "commands.proactive_last_decision" in msg
    labels = [
        call.args[0]
        for call in mock_i18n.t.call_args_list
        if call.args and call.args[0].startswith("commands.proactive_rule_")
    ]
    assert labels == ["commands.proactive_rule_typing"]


def test_proactive_status_shows_detail_suffix(mock_i18n):
    stats = {
        "enabled": True,
        "focus_mode": False,
        "dnd_mode": False,
        "comments_this_hour": 1,
        "cooldown_remaining": 30,
        "last_decision": {
            "allowed": False,
            "rule": "cooldown",
            "detail": "30s",
            "trigger": "app_opened",
            "timestamp": 1000.0,
        },
    }
    format_proactive_status(stats, mock_i18n)
    decision_call = next(
        call
        for call in mock_i18n.t.call_args_list
        if call.args and call.args[0] == "commands.proactive_last_decision"
    )
    assert decision_call.kwargs["trigger"] == "app_opened"
    assert "30s" in decision_call.kwargs["detail"]
