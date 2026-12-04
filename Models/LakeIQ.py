"""Input readings, structured AI assessment and lake IQ display response."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class IQModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CurrentLakeConditions(IQModel):
    observed_at: datetime
    water_temperature_f: float | None = None
    wind_speed_mph: float | None = Field(default=None, ge=0)
    water_clarity: Literal["Clear", "Fair", "Stained", "Muddy"] | None = None
    moon_phase: str | None = Field(default=None, min_length=1, max_length=60)
    moon_illumination_percent: float | None = Field(default=None, ge=0, le=100)
    level_vs_normal_pool_ft: float | None = None
    barometric_pressure_hpa: float | None = Field(default=None, gt=0)
    tide_stage: Literal["rising", "falling", "high", "low", "slack"] | None = None

    @field_validator("observed_at")
    @classmethod
    def timezone_required(cls, value):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone offset")
        return value


FactorID = Literal["comparable_trips", "water_temperature", "wind_speed", "moon_phase",
                   "water_level", "water_clarity", "barometric_pressure", "big_fish_history", "tide_stage"]


class AIFactorAssessment(IQModel):
    factor_id: FactorID
    score: int = Field(ge=0, le=100, strict=True)
    explanation: str = Field(min_length=1, max_length=1200)


class LakeIQNarrative(IQModel):
    summary: str = Field(min_length=1, max_length=1800)
    factors: list[AIFactorAssessment] = Field(max_length=9)


class IQFactor(IQModel):
    factor_id: FactorID
    title: str
    status: Literal["learned", "known_not_learned", "unavailable", "stale"]
    current_value: float | str | None
    current_source: str | None
    observed_at: str | None
    historical_trip_count: int
    matching_trip_count: int
    average_fish_per_hour: float | None
    baseline_fish_per_hour: float | None
    base_weight_percent: float
    weight_percent: float
    score: int | None
    impact: str
    explanation: str


class IQCounts(IQModel):
    regular_trips_here: int
    owned_regular_trips_here: int
    crew_trips_recorded: int
    similar_water_trips: int | None
    comparable_trips: int


class SpeciesOccurrence(IQModel):
    fish_id: str | None
    name: str | None
    trips: int
    trip_percentage: float
    total_fish: float


class IQHistory(IQModel):
    trip_count: int
    total_fish: float
    minimum_fish: float | None
    maximum_fish: float | None
    typical_fish: float | None
    average_fish_per_hour: float | None
    trips_with_duration: int
    largest_recorded_fish_lb: float | None
    average_recorded_trip_maximum_lb: float | None
    trips_with_recorded_weights: int
    trophy_class_percentage: float | None
    species_history: list[SpeciesOccurrence]


class IQScore(IQModel):
    value: int = Field(ge=0, le=100)
    maximum: Literal[100]
    label: str
    confidence: Literal["low", "moderate", "high"]
    confidence_reason: str
    summary: str
    source: Literal["Weighted AI assessments", "Neutral fallback"]


class IQBreakdown(IQModel):
    helping_tonight: list[IQFactor]
    hurting_tonight: list[IQFactor]
    neutral_factors: list[IQFactor]
    known_but_not_learned_yet: list[IQFactor]
    unavailable: list[IQFactor]
    all_factors: list[IQFactor]
    your_history_here: IQHistory


class IQAdvanced(IQModel):
    calculation_version: Literal["lake_iq_v1"]
    score_method: str
    condition_source: str
    condition_coverage_percent: float
    missing_reading_count: int
    stale_reading_count: int
    excluded_factor_count: int
    weight_redistributed_percent: float
    evidence_source: str
    evidence_sources_percent: dict[str, float]
    tags: list[str]
    expected_conditions_used: dict[str, float | str]
    data_limitations: list[str]


class LakeIQData(IQModel):
    userid: str
    lake_id: str
    lake_name: str | None
    is_favorite: bool
    is_watch_list: bool
    title: Literal["Bowfish IQ Score"]
    score: IQScore
    counts: IQCounts
    comparison_range: IQHistory
    why_this_score: list[str]
    lake_iq_breakdown: IQBreakdown
    advanced_details: IQAdvanced
    generated_at: str
    model: str
    note: str


class LakeIQResponse(IQModel):
    status: Literal["success"]
    data: LakeIQData
