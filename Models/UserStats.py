from typing import Literal

from pydantic import BaseModel, Field


class BoatStats(BaseModel):
    boat_fish: float
    boat_trips: int
    avg_fish_per_trip: float
    biggest_fish_lb: float
    biggest_fish_label: str | None
    best_night: float
    best_night_label: str | None
    total_hours: float
    top_species: str | None
    most_targeted: str | None


class SpeciesStats(BaseModel):
    species_name: str
    count: float
    biggest_lb: float
    percentage: float


class SpeciesCategoryStats(BaseModel):
    category_name: str
    total_count: float
    percentage: float
    biggest_lb: float
    children: list[SpeciesStats]


class YourStats(BaseModel):
    your_fish: float
    trips_as_shooter: int
    contribution_pct: float
    fish_per_hour: float
    attribution_coverage_pct: float
    trips_on_board: int | None
    trips_on_board_note: str | None
    scouting_trips: int


class CaptainStats(BaseModel):
    captain_trips: int
    captain_fish: float
    avg_fish_per_captain_trip: float
    captain_success_rate: float
    captain_scouting_trips: int


class CrewStats(BaseModel):
    trips_with_crew: int
    avg_crew_size: float
    crew_fish: float
    crew_contribution_pct: float
    shared_history_depth: float | None
    avg_fish_per_shooter: float
    best_fish_per_shooter: float
    best_fish_per_shooter_label: str | None
    total_shooters: int
    avg_shooters_per_trip: float
    favorite_lake: str | None


class LakePerformance(BaseModel):
    name: str | None
    trips: int
    total_fish: float
    avg_per_trip: float
    best_night: float
    avg_fish_per_shooter: float
    iq_score: int = Field(ge=0, le=100)


class RampPerformance(BaseModel):
    name: str | None
    trips: int
    total_fish: float
    avg_per_trip: float
    avg_fish_per_shooter: float


class BoatRecord(BaseModel):
    name: str
    value: float | str | None
    detail: str | None


class MonthlyTrendValue(BaseModel):
    month: int = Field(ge=1, le=12)
    label: str
    value: float


class SeasonTrends(BaseModel):
    fish_by_month: list[MonthlyTrendValue]
    trips_by_month: list[MonthlyTrendValue]
    avg_fish_per_trip_by_month: list[MonthlyTrendValue]


class UserStatsData(BaseModel):
    boat_stats: BoatStats
    species_breakdown: list[SpeciesCategoryStats]
    your_stats: YourStats
    captain_stats: CaptainStats
    crew_stats: CrewStats
    lake_performance: list[LakePerformance]
    ramp_performance: list[RampPerformance]
    boat_records: list[BoatRecord]
    season_trends: SeasonTrends


class UserStatsResponse(BaseModel):
    status: Literal["success"]
    data: UserStatsData
