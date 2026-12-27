import pytest

from src.core.input_activity import InputActivityTracker


class _FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _IdleFeed:
    def __init__(self, values) -> None:
        self._values = list(values)

    def __call__(self) -> int:
        if not self._values:
            return 0
        return self._values.pop(0)


def make_tracker(values, clock, **kwargs):
    return InputActivityTracker(
        _IdleFeed(values),
        clock=clock,
        typing_window=2.5,
        typing_min_resets=3,
        typing_grace=2.0,
        **kwargs,
    )


def test_unavailable_tracker_never_blocks():
    tracker = InputActivityTracker(None, available=False)
    assert tracker.available is False
    assert tracker.poll_once() is False
    assert tracker.is_typing() is False
    assert tracker.seconds_since_input() is None


def test_first_sample_only_primes():
    clock = _FakeClock()
    tracker = make_tracker([1000], clock)
    assert tracker.poll_once() is False
    assert tracker.seconds_since_input() == pytest.approx(1.0)
    assert tracker.is_typing() is False


def test_single_reset_is_detected_but_not_typing():
    clock = _FakeClock()
    tracker = make_tracker([1000, 40], clock)
    tracker.poll_once()
    assert tracker.poll_once() is True
    assert tracker.is_typing() is False
    assert tracker.seconds_since_input() == pytest.approx(0.04)


def test_rapid_resets_mark_typing_with_grace():
    clock = _FakeClock()
    tracker = make_tracker([1000, 50, 600, 40, 700, 30], clock)
    assert tracker.poll_once() is False  # primera muestra: solo ceba
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 1
    clock.advance(0.5)
    assert tracker.poll_once() is False  # 600ms sin entrada
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 2
    assert tracker.is_typing() is False  # todavía no son 3
    clock.advance(0.5)
    assert tracker.poll_once() is False
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 3 dentro de la ventana
    assert tracker.is_typing() is True

    clock.advance(1.5)
    assert tracker.is_typing() is True
    clock.advance(0.6)
    assert tracker.is_typing() is False


def test_resets_outside_window_do_not_accumulate():
    clock = _FakeClock()
    tracker = make_tracker([1000, 50, 900, 40, 900, 30], clock)
    assert tracker.poll_once() is False
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 1 (t=0.5)
    clock.advance(3.0)
    assert tracker.poll_once() is False  # idle subió sin entrada
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 2 (t=4.0), reset 1 expirado
    clock.advance(3.0)
    assert tracker.poll_once() is False
    clock.advance(0.5)
    assert tracker.poll_once() is True  # reset 3 (t=7.5), solo queda este
    assert tracker.is_typing() is False


def test_provider_errors_are_swallowed():
    def broken():
        raise RuntimeError("no idle")

    tracker = InputActivityTracker(broken, clock=_FakeClock())
    assert tracker.poll_once() is False
    assert tracker.is_typing() is False


def test_clock_moves_backwards_does_not_break():
    clock = _FakeClock()
    tracker = make_tracker([1000, 40], clock)
    tracker.poll_once()
    assert tracker.poll_once() is True
    assert tracker.is_typing() is False
