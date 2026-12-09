"""Allowlisted lake-page response; community data contains aggregate metrics only."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class PageModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class CommunityIntelligence(PageModel):
    trips_week: int = Field(ge=0)
    trips_month: int = Field(ge=0)
    anglers_month: int = Field(ge=0)
    activity_label: Literal["No recent activity", "Moderate", "Active", "Hot — fish moving"]
    clarity_trend: Literal["clearing", "muddying", "stable"]
    level_trend: Literal["rising", "falling", "stable"]
    confidence: Literal["none", "low", "medium", "high"]
    data_points: int = Field(ge=0)


class YourStats(PageModel):
    trips: int
    fish: float
    best_night: float
    last_trip: str | None
    last_trip_display: str | None
    favorite_species: str | None


class SpeciesCount(PageModel):
    name: str | None
    count: float


class TripHistoryEntry(PageModel):
    trip_id: str
    date: str | None
    date_display: str | None
    trip_type: str | None
    total_fish: float
    species_breakdown: list[SpeciesCount]
    rating: float | None
    photos: list[str]


class ConditionValue(PageModel):
    value: float | str | None
    unit: str | None
    source: str | None
    observed_at: str | None
    status: str
    reason: str | None


class LevelConditions(PageModel):
    current_elevation: ConditionValue
    vs_normal_pool: ConditionValue
    normal_pool: ConditionValue


class WindWeather(PageModel):
    wind_speed: ConditionValue
    wind_direction: str | None
    air_temperature: ConditionValue
    cloud_cover: ConditionValue
    rain_chance: ConditionValue


class MoonConditions(PageModel):
    phase: str | None
    illumination_percent: float | None
    calculated_at: str | None


class LakePageConditions(PageModel):
    availability: Literal["complete", "partial", "unavailable"]
    updated_at: str | None
    timezone: str | None
    water_level: LevelConditions
    water_temperature: ConditionValue
    water_clarity: ConditionValue
    wind_and_weather: WindWeather
    moon_phase: MoonConditions
    error: str | None


class LakePageData(PageModel):
    lake_id: str
    lake_name: str | None
    is_favorite: bool
    is_watch_list: bool
    community_intelligence: CommunityIntelligence
    your_stats_here: YourStats
    conditions: LakePageConditions
    trip_history: list[TripHistoryEntry]
    photos: list[str]


class LakePageResponse(PageModel):
    status: Literal["success"]
    data: LakePageData
