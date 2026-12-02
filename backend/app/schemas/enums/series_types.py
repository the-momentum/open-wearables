"""Unified series type definitions for time-series data.

This module contains:
- SeriesType enum with all supported metric types (internal use)
- Stable integer IDs for database persistence
- Unit definitions for each series type
- Helper functions for ID/enum conversions and category validation

IMPORTANT: Never change existing IDs - only add new ones. IDs are persisted in the database.
"""

from enum import Enum

# TEMPORARY until 1.0: retired name -> current name. Delete with SeriesType._missing_ below.
RETIRED_SERIES_TYPE_NAMES: dict[str, str] = {
    "energy": "active_energy",
    "walking_heart_rate_average": "walking_heart_rate",
    # A workout's average MET is that workout's physical_effort average, kept per workout as a session value.
    "average_met": "physical_effort",
}


class SeriesType(str, Enum):
    """All supported time-series metric types."""

    # =========================================================================
    # BIOMETRICS - Heart & Cardiovascular (IDs 1-19)
    # =========================================================================
    heart_rate = "heart_rate"
    resting_heart_rate = "resting_heart_rate"
    heart_rate_variability_sdnn = "heart_rate_variability_sdnn"
    heart_rate_recovery_one_minute = "heart_rate_recovery_one_minute"
    walking_heart_rate = "walking_heart_rate"
    heart_rate_variability_rmssd = "heart_rate_variability_rmssd"

    # =========================================================================
    # BIOMETRICS - Blood & Respiratory (IDs 20-39)
    # =========================================================================
    oxygen_saturation = "oxygen_saturation"
    blood_glucose = "blood_glucose"
    blood_pressure_systolic = "blood_pressure_systolic"
    blood_pressure_diastolic = "blood_pressure_diastolic"
    respiratory_rate = "respiratory_rate"
    sleeping_breathing_disturbances = "sleeping_breathing_disturbances"

    breathing_disturbance_index = "breathing_disturbance_index"

    # Blood & Respiratory - Extended
    blood_alcohol_content = "blood_alcohol_content"
    peripheral_perfusion_index = "peripheral_perfusion_index"
    forced_vital_capacity = "forced_vital_capacity"
    forced_expiratory_volume_1 = "forced_expiratory_volume_1"
    peak_expiratory_flow_rate = "peak_expiratory_flow_rate"

    # =========================================================================
    # BIOMETRICS - Body Composition (IDs 40-59)
    # =========================================================================
    height = "height"
    weight = "weight"
    body_fat_percentage = "body_fat_percentage"
    body_mass_index = "body_mass_index"
    lean_body_mass = "lean_body_mass"
    body_temperature = "body_temperature"
    skin_temperature = "skin_temperature"
    skin_temperature_deviation = "skin_temperature_deviation"
    skin_temperature_trend_deviation = "skin_temperature_trend_deviation"

    # Body Composition - Extended
    waist_circumference = "waist_circumference"
    hip_circumference = "hip_circumference"
    body_fat_mass = "body_fat_mass"
    skeletal_muscle_mass = "skeletal_muscle_mass"
    bone_mass = "bone_mass"
    body_water_mass = "body_water_mass"
    body_water_percentage = "body_water_percentage"

    # =========================================================================
    # BIOMETRICS - Fitness Metrics (IDs 60-79)
    # =========================================================================
    vo2_max = "vo2_max"
    six_minute_walk_test_distance = "six_minute_walk_test_distance"
    cardiovascular_age = "cardiovascular_age"

    # =========================================================================
    # ACTIVITY - Basic (IDs 80-99)
    # =========================================================================
    steps = "steps"
    active_energy = "active_energy"
    basal_energy = "basal_energy"
    stand_time = "stand_time"
    exercise_time = "exercise_time"
    physical_effort = "physical_effort"
    flights_climbed = "flights_climbed"
    active_time = "active_time"  # Provider-reported daily active time (non-sedentary)
    total_energy = "total_energy"  # Provider-reported total energy (active + basal), no split available

    # =========================================================================
    # ACTIVITY - Distance (IDs 100-119)
    # =========================================================================
    distance_walking_running = "distance_walking_running"
    distance_cycling = "distance_cycling"
    distance_swimming = "distance_swimming"
    distance_downhill_snow_sports = "distance_downhill_snow_sports"
    distance_other = "distance_other"

    # =========================================================================
    # ACTIVITY - Walking Metrics (IDs 120-139)
    # =========================================================================
    walking_step_length = "walking_step_length"
    walking_speed = "walking_speed"
    walking_double_support_percentage = "walking_double_support_percentage"
    walking_asymmetry_percentage = "walking_asymmetry_percentage"
    walking_steadiness = "walking_steadiness"
    stair_descent_speed = "stair_descent_speed"
    stair_ascent_speed = "stair_ascent_speed"

    # =========================================================================
    # ACTIVITY - Running Metrics (IDs 140-159)
    # =========================================================================
    running_power = "running_power"
    running_speed = "running_speed"
    running_vertical_oscillation = "running_vertical_oscillation"
    running_ground_contact_time = "running_ground_contact_time"
    running_stride_length = "running_stride_length"
    running_vertical_ratio = "running_vertical_ratio"
    running_stance_time_balance = "running_stance_time_balance"

    # =========================================================================
    # ACTIVITY - Swimming Metrics (IDs 160-179)
    # =========================================================================
    swimming_stroke_count = "swimming_stroke_count"
    underwater_depth = "underwater_depth"

    # =========================================================================
    # ACTIVITY - Generic (IDs 180-199)
    # =========================================================================
    cadence = "cadence"
    power = "power"
    speed = "speed"
    distance = "distance"
    elevation_gain = "elevation_gain"

    # Generic Activity Metrics
    workout_effort_score = "workout_effort_score"
    estimated_workout_effort_score = "estimated_workout_effort_score"

    # =========================================================================
    # ENVIRONMENTAL (IDs 200-219)
    # =========================================================================
    environmental_audio_exposure = "environmental_audio_exposure"
    headphone_audio_exposure = "headphone_audio_exposure"
    environmental_sound_reduction = "environmental_sound_reduction"
    time_in_daylight = "time_in_daylight"
    water_temperature = "water_temperature"
    uv_exposure = "uv_exposure"
    inhaler_usage = "inhaler_usage"
    weather_temperature = "weather_temperature"
    weather_humidity = "weather_humidity"
    elevation = "elevation"
    latitude = "latitude"
    longitude = "longitude"
    air_temperature = "air_temperature"

    # =========================================================================
    # GARMIN-SPECIFIC METRICS (IDs 220-239)
    # =========================================================================
    garmin_stress_level = "garmin_stress_level"  # Garmin stress score (1-100)
    garmin_skin_temperature = "garmin_skin_temperature"  # Skin temp deviation from baseline
    garmin_fitness_age = "garmin_fitness_age"  # Garmin fitness age estimate
    garmin_body_battery = "garmin_body_battery"  # Garmin body battery (0-100)

    # =========================================================================
    # WITHINGS-SPECIFIC METRICS (IDs 240-249)
    # =========================================================================
    withings_pulse_wave_velocity = "withings_pulse_wave_velocity"
    withings_metabolic_age = "withings_metabolic_age"

    # =========================================================================
    # NUTRITION - Dietary intake (IDs 260-301)
    # =========================================================================
    dietary_energy_consumed = "dietary_energy_consumed"
    dietary_carbohydrates = "dietary_carbohydrates"
    dietary_fiber = "dietary_fiber"
    dietary_sugar = "dietary_sugar"
    dietary_fat_total = "dietary_fat_total"
    dietary_fat_saturated = "dietary_fat_saturated"
    dietary_fat_monounsaturated = "dietary_fat_monounsaturated"
    dietary_fat_polyunsaturated = "dietary_fat_polyunsaturated"
    dietary_cholesterol = "dietary_cholesterol"
    dietary_protein = "dietary_protein"
    dietary_sodium = "dietary_sodium"
    dietary_potassium = "dietary_potassium"
    dietary_calcium = "dietary_calcium"
    dietary_iron = "dietary_iron"
    dietary_magnesium = "dietary_magnesium"
    dietary_phosphorus = "dietary_phosphorus"
    dietary_zinc = "dietary_zinc"
    dietary_copper = "dietary_copper"
    dietary_manganese = "dietary_manganese"
    dietary_selenium = "dietary_selenium"
    dietary_chromium = "dietary_chromium"
    dietary_molybdenum = "dietary_molybdenum"
    dietary_iodine = "dietary_iodine"
    dietary_chloride = "dietary_chloride"
    dietary_vitamin_a = "dietary_vitamin_a"
    dietary_vitamin_b6 = "dietary_vitamin_b6"
    dietary_vitamin_b12 = "dietary_vitamin_b12"
    dietary_vitamin_c = "dietary_vitamin_c"
    dietary_vitamin_d = "dietary_vitamin_d"
    dietary_vitamin_e = "dietary_vitamin_e"
    dietary_vitamin_k = "dietary_vitamin_k"
    dietary_thiamin = "dietary_thiamin"
    dietary_riboflavin = "dietary_riboflavin"
    dietary_niacin = "dietary_niacin"
    dietary_folate = "dietary_folate"
    dietary_pantothenic_acid = "dietary_pantothenic_acid"
    dietary_biotin = "dietary_biotin"
    dietary_caffeine = "dietary_caffeine"
    dietary_fat_trans = "dietary_fat_trans"
    dietary_energy_from_fat = "dietary_energy_from_fat"
    dietary_fat_unsaturated = "dietary_fat_unsaturated"
    dietary_folic_acid = "dietary_folic_acid"

    # =========================================================================
    # OTHER (IDs 500-)
    # =========================================================================

    electrodermal_activity = "electrodermal_activity"
    push_count = "push_count"
    atrial_fibrillation_burden = "atrial_fibrillation_burden"
    insulin_delivery = "insulin_delivery"
    number_of_times_fallen = "number_of_times_fallen"
    number_of_alcoholic_beverages = "number_of_alcoholic_beverages"
    nike_fuel = "nike_fuel"
    hydration = "hydration"

    # TEMPORARY until 1.0: lookup only, so `.value` stays current and responses carry the new name.
    @classmethod
    def _missing_(cls, value: object) -> "SeriesType | None":
        renamed = RETIRED_SERIES_TYPE_NAMES.get(value) if isinstance(value, str) else None
        return cls(renamed) if renamed else None


# =============================================================================
# DATABASE ID DEFINITIONS
# =============================================================================
# Stable integer identifiers for each series type. These IDs are persisted in the database.
# IMPORTANT: Never change existing IDs - only add new ones at the end of each category.

SERIES_TYPE_DEFINITIONS: list[tuple[int, SeriesType, str]] = [
    # -------------------------------------------------------------------------
    # BIOMETRICS - Heart & Cardiovascular (IDs 1-19)
    # -------------------------------------------------------------------------
    (1, SeriesType.heart_rate, "bpm"),
    (2, SeriesType.resting_heart_rate, "bpm"),
    (3, SeriesType.heart_rate_variability_sdnn, "ms"),
    (4, SeriesType.heart_rate_recovery_one_minute, "bpm"),
    (5, SeriesType.walking_heart_rate, "bpm"),
    (7, SeriesType.heart_rate_variability_rmssd, "ms"),
    # -------------------------------------------------------------------------
    # BIOMETRICS - Blood & Respiratory (IDs 20-39)
    # -------------------------------------------------------------------------
    (20, SeriesType.oxygen_saturation, "percent"),
    (21, SeriesType.blood_glucose, "mg_dl"),
    (22, SeriesType.blood_pressure_systolic, "mmHg"),
    (23, SeriesType.blood_pressure_diastolic, "mmHg"),
    (24, SeriesType.respiratory_rate, "brpm"),
    (25, SeriesType.sleeping_breathing_disturbances, "count"),
    (26, SeriesType.blood_alcohol_content, "mg_dl"),
    (27, SeriesType.peripheral_perfusion_index, "score"),
    (28, SeriesType.forced_vital_capacity, "liters"),
    (29, SeriesType.forced_expiratory_volume_1, "liters"),
    (30, SeriesType.peak_expiratory_flow_rate, "L/min"),
    (31, SeriesType.breathing_disturbance_index, "score"),
    # -------------------------------------------------------------------------
    # BIOMETRICS - Body Composition (IDs 40-59)
    # -------------------------------------------------------------------------
    (40, SeriesType.height, "cm"),
    (41, SeriesType.weight, "kg"),
    (42, SeriesType.body_fat_percentage, "percent"),
    (43, SeriesType.body_mass_index, "kg_m2"),
    (44, SeriesType.lean_body_mass, "kg"),
    (45, SeriesType.body_temperature, "celsius"),
    (46, SeriesType.skin_temperature, "celsius"),
    (47, SeriesType.waist_circumference, "cm"),
    (55, SeriesType.hip_circumference, "cm"),
    (48, SeriesType.body_fat_mass, "kg"),
    (49, SeriesType.skeletal_muscle_mass, "kg"),
    (50, SeriesType.skin_temperature_deviation, "celsius"),
    (51, SeriesType.skin_temperature_trend_deviation, "celsius"),
    (52, SeriesType.bone_mass, "kg"),
    (53, SeriesType.body_water_mass, "kg"),
    (47, SeriesType.waist_circumference, "cm"),
    (48, SeriesType.body_fat_mass, "kg"),
    (49, SeriesType.skeletal_muscle_mass, "kg"),
    (50, SeriesType.skin_temperature_deviation, "celsius"),
    (51, SeriesType.skin_temperature_trend_deviation, "celsius"),
    (52, SeriesType.bone_mass, "kg"),
    (53, SeriesType.body_water_mass, "kg"),
    (54, SeriesType.body_water_percentage, "percent"),
    (55, SeriesType.hip_circumference, "cm"),
    # -------------------------------------------------------------------------
    # BIOMETRICS - Fitness Metrics (IDs 60-79)
    # -------------------------------------------------------------------------
    (60, SeriesType.vo2_max, "ml_kg_min"),
    (61, SeriesType.six_minute_walk_test_distance, "meters"),
    (62, SeriesType.cardiovascular_age, "years"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Basic (IDs 80-99)
    # -------------------------------------------------------------------------
    (80, SeriesType.steps, "count"),
    (81, SeriesType.active_energy, "kcal"),
    (82, SeriesType.basal_energy, "kcal"),
    (83, SeriesType.stand_time, "minutes"),
    (84, SeriesType.exercise_time, "minutes"),
    (85, SeriesType.physical_effort, "met"),
    (86, SeriesType.flights_climbed, "count"),
    # 87 was average_met, merged into physical_effort; never reuse it.
    (88, SeriesType.active_time, "minutes"),
    (89, SeriesType.total_energy, "kcal"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Distance (IDs 100-119)
    # -------------------------------------------------------------------------
    (100, SeriesType.distance_walking_running, "meters"),
    (101, SeriesType.distance_cycling, "meters"),
    (102, SeriesType.distance_swimming, "meters"),
    (103, SeriesType.distance_downhill_snow_sports, "meters"),
    (104, SeriesType.distance_other, "meters"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Walking Metrics (IDs 120-139)
    # -------------------------------------------------------------------------
    (120, SeriesType.walking_step_length, "cm"),
    (121, SeriesType.walking_speed, "m_per_s"),
    (122, SeriesType.walking_double_support_percentage, "percent"),
    (123, SeriesType.walking_asymmetry_percentage, "percent"),
    (124, SeriesType.walking_steadiness, "percent"),
    (125, SeriesType.stair_descent_speed, "m_per_s"),
    (126, SeriesType.stair_ascent_speed, "m_per_s"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Running Metrics (IDs 140-159)
    # -------------------------------------------------------------------------
    (140, SeriesType.running_power, "watts"),
    (141, SeriesType.running_speed, "m_per_s"),
    (142, SeriesType.running_vertical_oscillation, "cm"),
    (143, SeriesType.running_ground_contact_time, "ms"),
    (144, SeriesType.running_stride_length, "cm"),
    (145, SeriesType.running_vertical_ratio, "percent"),
    (146, SeriesType.running_stance_time_balance, "percent"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Swimming Metrics (IDs 160-179)
    # -------------------------------------------------------------------------
    (160, SeriesType.swimming_stroke_count, "count"),
    (161, SeriesType.underwater_depth, "meters"),
    # -------------------------------------------------------------------------
    # ACTIVITY - Generic (IDs 180-199)
    # -------------------------------------------------------------------------
    (180, SeriesType.cadence, "rpm"),
    (181, SeriesType.power, "watts"),
    (182, SeriesType.speed, "m_per_s"),
    (183, SeriesType.workout_effort_score, "score"),
    (184, SeriesType.estimated_workout_effort_score, "score"),
    (185, SeriesType.distance, "meters"),
    (186, SeriesType.elevation_gain, "meters"),
    # -------------------------------------------------------------------------
    # ENVIRONMENTAL (IDs 200-219)
    # -------------------------------------------------------------------------
    (200, SeriesType.environmental_audio_exposure, "dB"),
    (201, SeriesType.headphone_audio_exposure, "dB"),
    (202, SeriesType.environmental_sound_reduction, "dB"),
    (203, SeriesType.time_in_daylight, "minutes"),
    (204, SeriesType.water_temperature, "celsius"),
    (205, SeriesType.uv_exposure, "count"),
    (206, SeriesType.inhaler_usage, "count"),
    (207, SeriesType.weather_temperature, "celsius"),
    (208, SeriesType.weather_humidity, "percent"),
    (209, SeriesType.elevation, "meters"),
    (210, SeriesType.latitude, "degrees"),
    (211, SeriesType.longitude, "degrees"),
    (212, SeriesType.air_temperature, "celsius"),
    # -------------------------------------------------------------------------
    # GARMIN-SPECIFIC METRICS (IDs 220-239)
    # -------------------------------------------------------------------------
    (220, SeriesType.garmin_stress_level, "score"),
    (221, SeriesType.garmin_skin_temperature, "celsius"),  # kept for backwards compatibility
    (222, SeriesType.garmin_fitness_age, "years"),
    (223, SeriesType.garmin_body_battery, "percent"),
    # -------------------------------------------------------------------------
    # WITHINGS-SPECIFIC METRICS (IDs 240-249)
    # -------------------------------------------------------------------------
    (240, SeriesType.withings_pulse_wave_velocity, "m_per_s"),
    (241, SeriesType.withings_metabolic_age, "years"),
    # -------------------------------------------------------------------------
    # NUTRITION - Dietary intake (IDs 260-301)
    # -------------------------------------------------------------------------
    (260, SeriesType.dietary_energy_consumed, "kcal"),
    (261, SeriesType.dietary_carbohydrates, "g"),
    (262, SeriesType.dietary_fiber, "g"),
    (263, SeriesType.dietary_sugar, "g"),
    (264, SeriesType.dietary_fat_total, "g"),
    (265, SeriesType.dietary_fat_saturated, "g"),
    (266, SeriesType.dietary_fat_monounsaturated, "g"),
    (267, SeriesType.dietary_fat_polyunsaturated, "g"),
    (268, SeriesType.dietary_cholesterol, "mg"),
    (269, SeriesType.dietary_protein, "g"),
    (270, SeriesType.dietary_sodium, "mg"),
    (271, SeriesType.dietary_potassium, "mg"),
    (272, SeriesType.dietary_calcium, "mg"),
    (273, SeriesType.dietary_iron, "mg"),
    (274, SeriesType.dietary_magnesium, "mg"),
    (275, SeriesType.dietary_phosphorus, "mg"),
    (276, SeriesType.dietary_zinc, "mg"),
    (277, SeriesType.dietary_copper, "mg"),
    (278, SeriesType.dietary_manganese, "mg"),
    (279, SeriesType.dietary_selenium, "mcg"),
    (280, SeriesType.dietary_chromium, "mcg"),
    (281, SeriesType.dietary_molybdenum, "mcg"),
    (282, SeriesType.dietary_iodine, "mcg"),
    (283, SeriesType.dietary_chloride, "mg"),
    (284, SeriesType.dietary_vitamin_a, "mcg"),
    (285, SeriesType.dietary_vitamin_b6, "mg"),
    (286, SeriesType.dietary_vitamin_b12, "mcg"),
    (287, SeriesType.dietary_vitamin_c, "mg"),
    (288, SeriesType.dietary_vitamin_d, "mcg"),
    (289, SeriesType.dietary_vitamin_e, "mg"),
    (290, SeriesType.dietary_vitamin_k, "mcg"),
    (291, SeriesType.dietary_thiamin, "mg"),
    (292, SeriesType.dietary_riboflavin, "mg"),
    (293, SeriesType.dietary_niacin, "mg"),
    (294, SeriesType.dietary_folate, "mcg"),
    (295, SeriesType.dietary_pantothenic_acid, "mg"),
    (296, SeriesType.dietary_biotin, "mcg"),
    (297, SeriesType.dietary_caffeine, "mg"),
    (298, SeriesType.dietary_fat_trans, "g"),
    (299, SeriesType.dietary_energy_from_fat, "kcal"),
    (300, SeriesType.dietary_fat_unsaturated, "g"),
    (301, SeriesType.dietary_folic_acid, "mcg"),
    # -------------------------------------------------------------------------
    # OTHER (IDs 500-)
    # -------------------------------------------------------------------------
    (500, SeriesType.electrodermal_activity, "count"),
    (501, SeriesType.push_count, "count"),
    (502, SeriesType.atrial_fibrillation_burden, "count"),
    (503, SeriesType.insulin_delivery, "count"),
    (504, SeriesType.number_of_times_fallen, "count"),
    (505, SeriesType.number_of_alcoholic_beverages, "count"),
    (506, SeriesType.nike_fuel, "count"),
    (507, SeriesType.hydration, "mL"),
]


# =============================================================================
# LOOKUP DICTIONARIES
# =============================================================================

SERIES_TYPE_ID_BY_ENUM: dict[SeriesType, int] = {enum: type_id for type_id, enum, _ in SERIES_TYPE_DEFINITIONS}
SERIES_TYPE_ENUM_BY_ID: dict[int, SeriesType] = {type_id: enum for type_id, enum, _ in SERIES_TYPE_DEFINITIONS}
SERIES_TYPE_UNIT_BY_ENUM: dict[SeriesType, str] = {enum: unit for _, enum, unit in SERIES_TYPE_DEFINITIONS}
# A retired id reads as the series it merged into: the startup merge moves its rows once, but a pod on the
# previous release keeps writing the old id until the rollout ends, and a read must not fail on those rows.
RETIRED_SERIES_TYPE_IDS: dict[int, SeriesType] = {87: SeriesType.physical_effort}

# Optional human-readable descriptions surfaced in the coverage matrix (tooltips).
# Only series types that need a meaningful clarification have an entry here;
SERIES_TYPE_DESCRIPTION_BY_ENUM: dict[SeriesType, str] = {
    SeriesType.garmin_body_battery: "Intraday body battery readings (0-100), one sample per measurement",
    SeriesType.distance: "Distance of a whole workout, whatever its type; per-sport distance samples have own types",
    SeriesType.elevation_gain: "Total ascent of a whole workout; elevation holds the altitude itself",
}


# =============================================================================
# HELPER FUNCTIONS
# =============================================================================


def get_series_type_id(series_type: SeriesType) -> int:
    """Get the database ID for a series type enum."""
    return SERIES_TYPE_ID_BY_ENUM[series_type]


def get_series_type_from_id(series_type_id: int) -> SeriesType:
    """Get the series type enum from a database ID; a retired id gives the series it merged into."""
    return SERIES_TYPE_ENUM_BY_ID.get(series_type_id) or RETIRED_SERIES_TYPE_IDS[series_type_id]


def get_series_type_unit(series_type: SeriesType) -> str:
    """Get the unit string for a series type."""
    return SERIES_TYPE_UNIT_BY_ENUM[series_type]


# =============================================================================
# CATEGORY DEFINITIONS
# =============================================================================

_CATEGORY_RANGES: list[tuple[range, str]] = [
    (range(1, 20), "Heart & Cardiovascular"),
    (range(20, 40), "Blood & Respiratory"),
    (range(40, 60), "Body Composition"),
    (range(60, 80), "Fitness Metrics"),
    (range(80, 100), "Activity - Basic"),
    (range(100, 120), "Activity - Distance"),
    (range(120, 140), "Activity - Walking"),
    (range(140, 160), "Activity - Running"),
    (range(160, 180), "Activity - Swimming"),
    (range(180, 200), "Activity - Generic"),
    (range(200, 220), "Environmental"),
    (range(220, 250), "Provider-Specific"),  # 220-239 Garmin, 240-249 Withings
    (range(260, 302), "Nutrition"),
    (range(500, 600), "Other"),
]

SERIES_TYPE_CATEGORY_BY_ENUM: dict[SeriesType, str] = {}
for _type_id, _enum, _ in SERIES_TYPE_DEFINITIONS:
    for _range, _cat in _CATEGORY_RANGES:
        if _type_id in _range:
            SERIES_TYPE_CATEGORY_BY_ENUM[_enum] = _cat
            break


# =============================================================================
# AGGREGATION METHOD DEFINITIONS
# =============================================================================
