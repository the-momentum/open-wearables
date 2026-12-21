from collections.abc import Iterable
from datetime import datetime

from app.constants.sleep import ASLEEP_STAGES, SleepStageType
from app.schemas.model_crud.activities.sleep import SleepStage

# An awakening longer than this counts as significant in the sleep summaries
SIGNIFICANT_WAKE_THRESHOLD_MINS = 5.0


def measured_stages(stages: Iterable[SleepStage]) -> tuple[bool, bool]:
    """Whether a hypnogram measures the light/deep/rem phases, and whether it measures awake time.

    One of only ``sleeping`` or ``in_bed`` segments carries no phases, so their minutes are unknown.
    Awake time is measured once the hypnogram has phases or any ``awake`` segment.
    """
    kinds = {s.stage for s in stages}
    has_phases = not kinds.isdisjoint({SleepStageType.LIGHT, SleepStageType.DEEP, SleepStageType.REM})
    return has_phases, has_phases or SleepStageType.AWAKE in kinds


def awakenings(stages: list[SleepStage]) -> list[float] | None:
    """Minutes of each awakening between falling asleep and the final wake-up; None without a sleep stage."""
    # Clipped before the sleep period is found, so a block covered by an earlier one can't bound it
    clipped: list[SleepStage] = []
    for stage in sorted(stages, key=lambda stage: stage.start_time):
        if stage.stage not in ASLEEP_STAGES and stage.stage != SleepStageType.AWAKE:
            continue
        start = max(stage.start_time, clipped[-1].end_time) if clipped else stage.start_time
        if start < stage.end_time:
            clipped.append(stage.model_copy(update={"start_time": start}))
    asleep = [i for i, stage in enumerate(clipped) if stage.stage in ASLEEP_STAGES]
    if not asleep:
        return None
    minutes: list[float] = []
    awake_until: datetime | None = None
    for stage in clipped[asleep[0] : asleep[-1] + 1]:
        if stage.stage != SleepStageType.AWAKE:
            awake_until = None
            continue
        duration = (stage.end_time - stage.start_time).total_seconds() / 60
        if stage.start_time == awake_until:
            minutes[-1] += duration
        else:
            minutes.append(duration)
        awake_until = stage.end_time
    return minutes


def significant_awakenings(awakening_durations: list[float]) -> int:
    """How many awakenings last longer than the significant-wake threshold."""
    return sum(1 for minutes in awakening_durations if minutes > SIGNIFICANT_WAKE_THRESHOLD_MINS)
