import pytest

from src.core.relationship import (
    STAGES,
    clamp_closeness,
    stage_for,
    stage_info,
)


@pytest.mark.parametrize(
    "closeness,expected",
    [
        (-5.0, "new"),
        (0.0, "new"),
        (0.199, "new"),
        (0.2, "warming"),
        (0.499, "warming"),
        (0.5, "close"),
        (0.799, "close"),
        (0.8, "trusted"),
        (1.0, "trusted"),
        (9.0, "trusted"),
        ("not-a-number", "new"),
    ],
)
def test_stage_for_boundaries(closeness, expected):
    assert stage_for(closeness) == expected


def test_stages_are_ordered():
    thresholds = [threshold for _, threshold in STAGES]
    assert thresholds == sorted(thresholds)
    assert [name for name, _ in STAGES] == ["new", "warming", "close", "trusted"]


def test_clamp_closeness():
    assert clamp_closeness(-0.2) == 0.0
    assert clamp_closeness(1.4) == 1.0
    assert clamp_closeness(0.35) == 0.35
    assert clamp_closeness(None) == 0.0


def test_stage_info_reports_next_threshold_and_progress():
    info = stage_info(0.35)
    assert info.stage == "warming"
    assert info.next_stage == "close"
    assert info.next_threshold == 0.5
    assert info.progress == pytest.approx(0.5)

    start = stage_info(0.2)
    assert start.progress == pytest.approx(0.0)

    near_end = stage_info(0.49)
    assert near_end.progress == pytest.approx(0.966666, rel=1e-4)


def test_final_stage_has_no_next():
    info = stage_info(0.9)
    assert info.stage == "trusted"
    assert info.next_stage is None
    assert info.next_threshold is None
    assert info.progress == pytest.approx(0.5)


def test_stage_info_clamps_out_of_range_values():
    low = stage_info(-1.0)
    assert low.stage == "new"
    assert low.progress == pytest.approx(0.0)
    high = stage_info(2.0)
    assert high.stage == "trusted"
    assert high.progress == pytest.approx(1.0)
