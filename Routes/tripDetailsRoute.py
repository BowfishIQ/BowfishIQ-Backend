from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, Path, Query, UploadFile

from Models.TripDetails import TripDetailsModel, TripDetailsUpdateModel, UserTripFilters
from Models.TripAnalysis import TripAnalysisResponse
from Models.LakeIQ import CurrentLakeConditions, LakeIQResponse
from Models.LakePage import LakePageResponse
from Services import tripDetailsService
from Services import userTripService
from Services import tripLogbookService
from Services import tripDetailViewService
from Services import tripAnalysisService
from Services import tripCoastalConditionsService
from Services import lakeIQService
from Services import lakeWeatherService
from Services import lakeEnvironmentService
from Services import lakePageService
from Services.common import save_multiple_files

router = APIRouter(tags=["TRIP DETAILS MANAGEMENT"])


@router.get("/lake-wise-trips/details", response_model=LakePageResponse, tags=["TRIP DETAILS PAGE"])
def get_lake_page_details(
    lake_id: str = Query(..., min_length=1),
    user_id: str = Query(..., min_length=1),
):
    """One lake page: anonymous community metrics plus your stats/history/photos.

    Accepts lake_id and user_id as ObjectIds in query parameters. No token required.
    Community metrics contain only the eight aggregate fields requested, never
    user IDs, trip IDs, photos, dates or GPS. Counts include active non-deleted
    trips linked by lake_locations or water_id (BSON/string ObjectId).
    Last 7/30 days mean UTC calendar days including today. Trends compare valid
    ordinal clarity/level averages in days 1-7 against days 8-30; if either group
    has no valid readings the required trend label defaults to stable.
    Detailed history, all photos and all-time stats include only trips the supplied
    user owns or joined as active crew. Dates are newest first, undated trips last; future trips
    are excluded. Star ratings remain null because no rating is stored in logs.
    Conditions come from the existing environmental engine; failures return
    unavailable conditions alongside the trip data. No data is written or sent to AI.
    """
    return lakePageService.get_lake_page(lake_id, user_id)


@router.get("/lake-wise-trips/environmental-data", tags=["TRIP DETAILS PAGE"])
def get_lake_environmental_data(lake_id: str = Query(..., min_length=1)):
    """Refresh all Environmental Data cards using only lakes._id.

    Uses lake latitude/longitude, optional saved gauge_data mapping, and the lake's
    local date. Returns weather, wind, datum-aware water level, reservoir metrics,
    measured water conditions and locally calculated sun/moon data. No AI or writes.
    Provider failures produce partial results with null values and reasons. The
    supplied USACE reporting URL returns 404; its documented CDA is used instead.
    A gauge height is never silently treated as reservoir elevation above sea level.
    Install updated requirements.txt for ephem and timezone data.
    """
    return lakeEnvironmentService.get_environment(lake_id)


@router.get("/lake-wise-trips/live-weather", tags=["TRIP DETAILS PAGE"])
def get_lake_live_weather(lake_id: str = Query(..., min_length=1)):
    """Now, 48 hourly entries and a 7-day forecast using only lakes._id.

    Uses the lake's saved coordinates with Open-Meteo timezone=auto. Returns
    Fahrenheit, mph, inches, hPa, weather descriptions, icon keys and compass
    directions for the three Live Weather tabs. Missing values stay null.
    Requires saved latitude/longitude; no geocoding, AI call or database write.
    """
    return lakeWeatherService.get_live_weather(lake_id)


@router.post("/lake-wise-trips/aigenerate", response_model=LakeIQResponse, tags=["TRIP DETAILS PAGE"])
def generate_lake_wise_trip_iq(
    userid: str = Query(..., min_length=1, pattern=r"\S"),
    lake_id: str = Query(..., min_length=1),
    conditions: Optional[CurrentLakeConditions] = Body(default=None),
):
    """Fresh AI lake score, confidence, explanations, factors and evidence.

    lake_id is lakes._id. Only the user's owned/active-crew regular trips on this
    lake count as performance history; scouting trips are excluded. An optional
    body supplies current conditions with a timezone-aware observed_at. This API
    does not fetch live conditions. Missing/stale readings are excluded, not zero.
    Without usable outcome evidence the score is an explicitly neutral 50.
    Each call generates a new report with the existing OpenAI key; nothing is saved.
    """
    return lakeIQService.generate_lake_iq(userid, lake_id, conditions)


@router.post("/trip-details/coastal-conditions", tags=["TRIP PAGE"])
def capture_trip_coastal_conditions(
    trip_id: str = Query(..., min_length=1),
    action: Literal["recapture_start", "capture_end"] = Query(...),
):
    """Capture current coastal conditions in the selected START or END slot.

    Uses saved map coordinates, then resolves coastal area names, UUIDs or record IDs.
    If a saved coastal region has no coordinates, uses a clearly marked NOAA regional
    reference station in that state; these are regional conditions, not boat coordinates.
    Each action replaces only its selected snapshot in a separate collection.
    Capture times are current UTC times, not historical trip date/time backfills.
    Values are station observations within 50 km of the resolved coordinate/reference
    station, not measurements at the boat. The response identifies the coordinate basis.
    Next high/low tides are predictions in feet relative to MLLW. Stale/flagged
    observations and unsupported wave heights remain null, with reasons.
    """
    return tripCoastalConditionsService.capture_conditions(trip_id, action)


@router.get("/trip-details/coastal-conditions", tags=["TRIP PAGE"])
def get_trip_coastal_conditions(trip_id: str = Query(..., min_length=1)):
    """Read saved START/END snapshots without refreshing them or calling providers."""
    return tripCoastalConditionsService.get_conditions(trip_id)


@router.post("/trip-details/ai-analysis", response_model=TripAnalysisResponse, tags=["TRIP PAGE"])
def generate_trip_analysis(trip_id: str = Query(..., min_length=1)):
    """Generate/regenerate AI Trip Analysis for one trip using only trip_id.

    Each call generates a fresh analysis using the configured OpenAI key. It does
    not update the saved trip. Numeric metrics and anonymous comparisons are
    calculated by the server, with earlier logs as baselines. Missing data stays
    unavailable. The trip IQ score is an AI assessment, not a measured index.
    """
    return tripAnalysisService.get_trip_analysis(trip_id)


@router.get("/get-trip-details-by-trip-id", tags=["TRIP PAGE"])
def get_trip_details_by_trip_id(trip_id: str = Query(..., min_length=1)):
    """Display details for one saved trip, with model codes converted to text.

    Excludes AI Trip Analysis and Coastal conditions. Missing ratings, automatic
    weather/moon data, species families and individual fish attribution are not
    inferred. Seen fish = shot fish + fish seen but not shot. Overnight times
    assume the end is on the following day; shooter rates use full trip duration.
    """
    return tripDetailViewService.get_trip_details_by_trip_id(trip_id)


@router.get("/get-trip-details-by-user-id-and-category", tags=["TRIP PAGE"])
def get_trip_details_by_user_id_and_category(
    userid: str = Query(..., min_length=1),
    water_type: Literal["inland", "coastal", "both"] = Query(...),
):
    """Logbook totals, all trips, and location history; excludes boat planning.

    Inland includes water types 1/2/3, coastal includes 4, and both includes 1/2/3/4.
    Includes owned trips and trips joined as active crew. Ratings are null because
    trip logs do not currently store a star rating. All totals use the selected category.
    """
    return tripLogbookService.get_trip_details_by_user_id_and_category(
        userid, water_type
    )


@router.get("/users/{user_id}/trip-details")
def get_user_trip_details(
    user_id: str = Path(..., min_length=1),
    filters: UserTripFilters = Depends(),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=10, ge=1, le=100),
    sort_order: str = Query(default="desc", pattern="^(asc|desc)$"),
):
    """Paginated owned/crew trips, sorted by trip date. Omit dates for all days."""
    return userTripService.get_user_trip_details(
        user_id, filters, page, limit, sort_order
    )


@router.get("/users/{user_id}/trip-details/summary")
def get_user_trip_summary(
    user_id: str = Path(..., min_length=1),
    filters: UserTripFilters = Depends(),
):
    """Counts over every matching trip, independent of list pagination."""
    return userTripService.get_user_trip_summary(user_id, filters)


@router.post("/trip-details/")
async def create_trip_details(
    trip_details: TripDetailsModel = Body(...),
    images: Optional[list[UploadFile]] = None,
):
    if images:
        uploaded = await save_multiple_files(images, "uploads/trip_details")
        trip_details.images = (trip_details.images or []) + uploaded
    return tripDetailsService.create_trip_details(trip_details)


@router.get("/trip-details/{page}")
def get_trip_details(
    page: int,
    limit: int = 10,
    status: Optional[int] = None,
    search_query: Optional[str] = None,
    user_id: Optional[str] = None,
):
    return tripDetailsService.get_trip_details(
        page, limit, status, search_query, user_id
    )


@router.get("/trip-detail/{trip_details_id}")
def get_trip_details_by_id(trip_details_id: str):
    return tripDetailsService.get_trip_details_by_id(trip_details_id)


@router.put("/trip-detail/{trip_details_id}")
async def update_trip_details(
    trip_details_id: str,
    trip_details: TripDetailsUpdateModel = Body(...),
    images: Optional[list[UploadFile]] = None,
):
    if images:
        # Verify the trip before writing files. The service also checks the write result.
        existing = tripDetailsService.get_trip_details_by_id(trip_details_id)
        if existing["status"] != "success":
            return existing
        uploaded = await save_multiple_files(images, "uploads/trip_details")
        retained = (
            trip_details.images
            if "images" in trip_details.model_fields_set
            else existing["data"].get("images")
        )
        trip_details.images = (retained or []) + uploaded
    return tripDetailsService.update_trip_details(trip_details_id, trip_details)


@router.delete("/trip-detail/{trip_details_id}")
def delete_trip_details(trip_details_id: str, deleted_by: Optional[str] = None):
    return tripDetailsService.delete_trip_details(trip_details_id, deleted_by)
