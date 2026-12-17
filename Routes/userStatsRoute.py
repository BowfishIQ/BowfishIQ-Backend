from typing import Literal

from fastapi import APIRouter, Query

from Models.UserStats import UserStatsResponse
from Services import userStatsService

router = APIRouter(tags=["USER STATS"])


@router.get("/users/me/stats", response_model=UserStatsResponse)
def get_my_stats(
    user_id: str = Query(..., min_length=1, description="User's MongoDB ObjectId"),
    scope: Literal["year", "lifetime"] = Query(default="lifetime"),
):
    """Internal database statistics for the supplied user_id. No token required.

    year means the current UTC calendar year; lifetime includes undated logs.
    Owner and active participant trips count once, excluding deleted, inactive,
    draft, cancelled and future-dated trips. Boat fish includes scouting catches;
    boat_trips counts only regular completed trips. Legacy completion requires
    valid start/end times unless explicit completion is recorded. Shooter hours
    use recorded participant times/hours, otherwise the full trip duration.
    Personal attribution requires a user ID or a unique exact legacy crew-name
    match. No inferred catches, external API requests, AI generation or writes.

    Child species percentages use their category total. Captain performance
    excludes scouting trips, which are counted separately. Crew shooter metrics
    use trips with at least two participants and a recorded shooter roster;
    total_shooters counts shooter participations, not unique people. Fish/shooter
    is the boat total divided by shooter count, never personal attribution.
    Shared history depth averages shared trip counts per other identified crew
    member (user ID, or exact name fallback). Favorite lake is the most visited
    water on crew trips in this scope; ties use name then ID. No participant IDs
    means trips_on_board is null with a note, rather than an inferred attendance.
    """
    return userStatsService.get_user_stats(user_id, scope)
