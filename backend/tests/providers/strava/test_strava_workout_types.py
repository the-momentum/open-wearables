from app.constants.workout_types.strava import get_unified_workout_type
from app.schemas.enums import WorkoutType


def test_hybrid_racing_maps_to_cardio_training() -> None:
    assert get_unified_workout_type("HybridRacing") == WorkoutType.CARDIO_TRAINING
