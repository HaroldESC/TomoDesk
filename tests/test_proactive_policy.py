import time

import pytest

from src.llm.proactive_policy import ProactivePolicy


def make_config(
    enabled=True, cooldown=3600, max_per_hour=5, probability=1.0
) -> dict:
    return {
        "modes": {
            "proactive_comments": enabled,
            "proactive_cooldown_seconds": cooldown,
            "max_comments_per_hour": max_per_hour,
            "comment_probability": probability,
        }
    }


def test_enabled_by_default():
    policy = ProactivePolicy(make_config())
    assert policy.can_comment("generic")


def test_disabled():
    policy = ProactivePolicy(make_config(enabled=False))
    assert not policy.can_comment("generic")


def test_cooldown():
    policy = ProactivePolicy(make_config(cooldown=3600))
    assert policy.can_comment("generic")
    policy.record_comment()
    assert not policy.can_comment("generic")


def test_cooldown_expires():
    policy = ProactivePolicy(make_config(cooldown=0))
    assert policy.can_comment("generic")


def test_focus_mode():
    policy = ProactivePolicy(make_config())
    policy.set_focus_mode(True)
    assert not policy.can_comment("generic")
    policy.set_focus_mode(False)
    assert policy.can_comment("generic")


def test_dnd_mode():
    policy = ProactivePolicy(make_config())
    policy.set_dnd_mode(True)
    assert not policy.can_comment("generic")
    policy.set_dnd_mode(False)
    assert policy.can_comment("generic")


def test_max_per_hour():
    policy = ProactivePolicy(make_config(max_per_hour=2, cooldown=0))
    assert policy.can_comment("generic")
    policy.record_comment()
    assert policy.can_comment("generic")
    policy.record_comment()
    assert not policy.can_comment("generic")


def test_random_probability():
    policy = ProactivePolicy(make_config(probability=0.0))
    assert not policy.can_comment("random")


def test_get_stats():
    policy = ProactivePolicy(make_config())
    stats = policy.get_stats()
    assert stats["enabled"] is True
    assert stats["focus_mode"] is False
    assert stats["dnd_mode"] is False
    assert stats["comments_this_hour"] == 0


def test_get_stats_after_comment():
    policy = ProactivePolicy(make_config(cooldown=0))
    policy.record_comment()
    stats = policy.get_stats()
    assert stats["comments_this_hour"] == 1


def test_clean_old_timestamps():
    policy = ProactivePolicy(make_config(max_per_hour=10, cooldown=0))
    old = time.time() - 7200
    policy._comment_timestamps = [old]
    policy._clean_old_timestamps()
    assert len(policy._comment_timestamps) == 0


class _Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _TypingTracker:
    def __init__(self, typing: bool = False) -> None:
        self.typing = typing

    def is_typing(self) -> bool:
        return self.typing


def test_focus_mode_blocks_session_start():
    policy = ProactivePolicy(make_config(enabled=False))
    policy.set_focus_mode(True)
    decision = policy.evaluate("session_start")
    assert decision.allowed is False
    assert decision.rule == "focus_mode"
    assert decision.trigger == "session_start"
    assert decision.timestamp > 0


def test_dnd_mode_blocks_session_start():
    policy = ProactivePolicy(make_config(enabled=False))
    policy.set_dnd_mode(True)
    decision = policy.evaluate("session_start")
    assert decision.allowed is False
    assert decision.rule == "dnd_mode"


def test_session_start_greets_even_when_comments_disabled():
    policy = ProactivePolicy(make_config(enabled=False))
    decision = policy.evaluate("session_start")
    assert decision.allowed is True
    assert decision.rule == "startup_greeting"


def test_disabled_rule_comes_before_typing():
    policy = ProactivePolicy(make_config(enabled=False))
    policy.set_input_tracker(_TypingTracker(True))
    decision = policy.evaluate("generic")
    assert decision.allowed is False
    assert decision.rule == "disabled"


def test_typing_rule_blocks_and_recovers():
    policy = ProactivePolicy(make_config(), clock=_Clock())
    tracker = _TypingTracker(True)
    policy.set_input_tracker(tracker)
    decision = policy.evaluate("generic")
    assert decision.allowed is False
    assert decision.rule == "typing"
    tracker.typing = False
    assert policy.evaluate("generic").allowed is True


def test_tracker_errors_do_not_block():
    class BrokenTracker:
        def is_typing(self):
            raise RuntimeError("boom")

    policy = ProactivePolicy(make_config(), clock=_Clock())
    policy.set_input_tracker(BrokenTracker())
    assert policy.evaluate("generic").allowed is True


def test_recent_conversation_rule_and_expiry():
    clock = _Clock()
    policy = ProactivePolicy(make_config(), clock=clock)
    policy.note_user_message()
    decision = policy.evaluate("app_opened")
    assert decision.allowed is False
    assert decision.rule == "recent_conversation"
    assert decision.detail
    clock.now += 119
    assert policy.evaluate("app_opened").allowed is False
    clock.now += 2
    assert policy.evaluate("app_opened").allowed is True


def test_quiet_minutes_zero_disables_recent_rule():
    config = make_config()
    config["modes"]["proactive_quiet_minutes"] = 0
    clock = _Clock()
    policy = ProactivePolicy(config, clock=clock)
    policy.note_user_message()
    assert policy.evaluate("generic").allowed is True


def test_cooldown_and_hourly_limit_rules_are_named():
    config = make_config(cooldown=120, max_per_hour=1)
    clock = _Clock()
    policy = ProactivePolicy(config, clock=clock)
    assert policy.evaluate("generic").rule == "allowed"
    policy.record_comment()
    cooldown = policy.evaluate("generic")
    assert cooldown.rule == "cooldown"
    assert cooldown.detail
    clock.now += 121
    hourly = policy.evaluate("generic")
    assert hourly.rule == "hourly_limit"
    assert hourly.detail == "1/1"
    clock.now += 3600
    assert policy.evaluate("generic").rule == "allowed"


def test_random_rule_is_named_in_decision():
    policy = ProactivePolicy(make_config(probability=0.0), clock=_Clock())
    decision = policy.evaluate("random")
    assert decision.allowed is False
    assert decision.rule == "random_probability"


def test_last_decision_in_stats_and_history_bounded():
    policy = ProactivePolicy(make_config(), clock=_Clock())
    for _ in range(25):
        policy.can_comment("generic")
    stats = policy.get_stats()
    assert stats["last_decision"]["rule"] == "allowed"
    assert stats["last_decision"]["allowed"] is True
    assert stats["last_decision"]["trigger"] == "generic"
    assert len(policy._recent_decisions) == 20
