"""Unit tests for the awakening helpers in app.utils.sleep_stages."""

from datetime import datetime, timedelta, timezone

import pytest

from app.constants.sleep import SleepStageType
from app.schemas.model_crud.activities.sleep import SleepStage
from app.utils.sleep_stages import awakenings, significant_awakenings


class TestAwakenings:
    """awakenings returns the minutes of each awakening between falling asleep and the final wake-up."""

    @staticmethod
    def _stages(*blocks: tuple[str, int]) -> list[SleepStage]:
        """Back-to-back stages from (stage, minutes) pairs."""
        stages = []
        current = datetime(2026, 1, 1, 23, tzinfo=timezone.utc)
        for stage, minutes in blocks:
            end = current + timedelta(minutes=minutes)
            stages.append(SleepStage(stage=SleepStageType(stage), start_time=current, end_time=end))
            current = end
        return stages

    def test_no_stages(self) -> None:
        assert awakenings([]) is None

    def test_none_without_a_sleep_stage(self) -> None:
        assert awakenings(self._stages(("in_bed", 10), ("awake", 30))) is None

    def test_awake_before_falling_asleep_and_after_the_final_wake_up_is_not_an_awakening(self) -> None:
        stages = self._stages(("awake", 15), ("light", 60), ("awake", 10), ("deep", 60), ("awake", 20))
        assert awakenings(stages) == [10.0]

    def test_touching_awake_blocks_are_one_awakening(self) -> None:
        stages = self._stages(("light", 60), ("awake", 8), ("awake", 7), ("awake", 14), ("deep", 60))
        assert awakenings(stages) == [29.0]

    def test_awake_blocks_stay_apart_across_a_gap(self) -> None:
        light, first, _gap, second, deep = self._stages(
            ("light", 60), ("awake", 4), ("light", 2), ("awake", 4), ("deep", 60)
        )
        assert awakenings([light, first, second, deep]) == [4.0, 4.0]

    def test_in_bed_and_unknown_do_not_open_or_close_the_sleep_period(self) -> None:
        stages = self._stages(
            ("in_bed", 10), ("awake", 20), ("light", 60), ("awake", 10), ("deep", 60), ("unknown", 10), ("awake", 5)
        )
        assert awakenings(stages) == [10.0]

    def test_orders_stages_by_time(self) -> None:
        fell_asleep, light, awakening, deep, woke_up = self._stages(
            ("awake", 15), ("light", 60), ("awake", 10), ("deep", 60), ("awake", 20)
        )
        assert awakenings([light, fell_asleep, woke_up, deep, awakening]) == [10.0]

    def test_overlapping_awake_blocks_are_one_awakening(self) -> None:
        # Two merged sessions can leave them like this; together they cover 00:00-00:12
        light, first_awake = self._stages(("light", 60), ("awake", 10))
        _, second_awake, deep = self._stages(("light", 65), ("awake", 7), ("deep", 60))
        assert awakenings([light, first_awake, second_awake, deep]) == [12.0]

    @pytest.mark.parametrize("stage", ["in_bed", "unknown"])
    def test_in_bed_and_unknown_blocks_do_not_clip_the_stages_inside_them(self, stage: str) -> None:
        night = self._stages(("light", 60), ("awake", 10), ("deep", 60))
        (whole_night,) = self._stages((stage, 130))
        assert awakenings([whole_night, *night]) == [10.0]

    def test_a_sleep_stage_inside_an_earlier_awake_block_does_not_extend_the_sleep_period(self) -> None:
        light, awake = self._stages(("light", 60), ("awake", 10))
        _, inside = self._stages(("light", 62), ("deep", 1))
        assert awakenings([light, awake, inside]) == []


class TestSignificantAwakenings:
    def test_counts_awakenings_longer_than_the_threshold(self) -> None:
        assert significant_awakenings([3.0, 5.0, 5.5, 29.0]) == 2
