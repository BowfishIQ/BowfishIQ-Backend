"""Combined lake page. Community activity is aggregated; details use the supplied user ID."""

from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from Models.LakePage import CommunityIntelligence, LakePageConditions, LakePageData
from Models.TripDetails import UserTripFilters
from Services import lakeEnvironmentService, lakesService, tripDetailsService, tripDetailViewService, userTripService


def _now():
    return datetime.now(timezone.utc)


def _lake_match(lake_id):
    refs = [lake_id, ObjectId(lake_id)]
    return {**tripDetailsService._active_trip_filter(), "status": {"$in": [1, None]},
            "$or": [{"lake_locations": {"$in": refs}}, {"water_id": {"$in": refs}}]}


def _code(field, valid):
    return {"$let": {"vars": {"number": {"$convert": {
        "input": f"${field}", "to": "double", "onError": None, "onNull": None,
    }}}, "in": {"$cond": [{"$in": ["$$number", valid]}, "$$number", None]}}}


def _owner_id():
    # Count BSON and string versions of the same ObjectId only once. Invalid,
    # absent and blank references never create a phantom anonymous angler.
    return {"$let": {"vars": {"text": {"$trim": {"input": {"$convert": {
        "input": "$user_id", "to": "string", "onError": "", "onNull": "",
    }}}}}, "in": {"$ifNull": [
        {"$convert": {"input": {"$convert": {"input": "$$text", "to": "objectId", "onError": None, "onNull": None}},
                      "to": "string", "onError": None, "onNull": None}}, "$$text",
    ]}}}


def _community_pipeline(lake_id, now):
    today = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    month_start, week_start, end = today-timedelta(days=29), today-timedelta(days=6), today+timedelta(days=1)
    recent = {"$gte": ["$_trip_date", week_start]}
    older = {"$lt": ["$_trip_date", week_start]}
    return [
        {"$match": _lake_match(lake_id)},
        {"$set": {"_trip_date": userTripService._trip_date()}},
        {"$match": {"_trip_date": {"$gte": month_start, "$lt": end}}},
        {"$set": {"_owner_id": _owner_id(), "_clarity": _code("water_clarity", [1, 2, 3, 4]),
                   "_level": _code("water_level", [1, 2, 3])}},
        {"$group": {
            "_id": None, "trips_month": {"$sum": 1},
            "trips_week": {"$sum": {"$cond": [recent, 1, 0]}},
            "_owners": {"$addToSet": "$_owner_id"},
            "_clarity_recent": {"$avg": {"$cond": [recent, "$_clarity", None]}},
            "_clarity_older": {"$avg": {"$cond": [older, "$_clarity", None]}},
            "_level_recent": {"$avg": {"$cond": [recent, "$_level", None]}},
            "_level_older": {"$avg": {"$cond": [older, "$_level", None]}},
        }},
        # No owner identifiers leave the database aggregation result.
        {"$project": {"_id": 0, "trips_month": 1, "trips_week": 1,
            "anglers_month": {"$size": {"$setDifference": ["$_owners", [None, ""]]}},
            "_clarity_recent": 1, "_clarity_older": 1, "_level_recent": 1, "_level_older": 1}},
    ]


def _trend(recent, older, up, down):
    if recent is None or older is None or recent == older:
        return "stable"
    return up if recent > older else down


def _community_report(row):
    weekly, monthly = row.get("trips_week", 0), row.get("trips_month", 0)
    return CommunityIntelligence(
        trips_week=weekly, trips_month=monthly, anglers_month=row.get("anglers_month", 0),
        activity_label="No recent activity" if weekly == 0 else "Moderate" if weekly < 3 else "Active" if weekly < 5 else "Hot — fish moving",
        clarity_trend=_trend(row.get("_clarity_recent"), row.get("_clarity_older"), "muddying", "clearing"),
        level_trend=_trend(row.get("_level_recent"), row.get("_level_older"), "rising", "falling"),
        confidence="none" if monthly == 0 else "low" if monthly < 3 else "medium" if monthly < 5 else "high",
        data_points=monthly,
    ).model_dump()


def _personal_pipeline(lake_id, viewer_id, now):
    # AND preserves both the lake/water alias condition and the owner/crew scope.
    user_filter = userTripService.build_user_trip_filter(viewer_id, UserTripFilters())
    end = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)+timedelta(days=1)
    return [
        {"$match": {"$and": [_lake_match(lake_id), user_filter]}},
        {"$set": {"_trip_date": userTripService._trip_date()}},
        {"$match": {"$or": [{"_trip_date": None}, {"_trip_date": {"$lt": end}}]}},
        {"$sort": {"_trip_date": -1, "created_at": -1, "_id": -1}},
        {"$project": {"_id": {"$toString": "$_id"}, "date": 1, "trip_type": 1,
                      "fish_shot_details": 1, "images": 1}},
    ]


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        return userTripService._parse_date(value, "date")
    except HTTPException:
        return None


def _personal_report(trips):
    history, photos, totals, species_totals = [], [], [], {}
    last_trip = None
    for trip in trips:
        species = tripDetailViewService._species(trip)
        total = sum(row["count"] for row in species)
        totals.append(total)
        for row in species:
            if row["name"] and row["count"] > 0:
                species_totals[row["name"]] = species_totals.get(row["name"], 0)+row["count"]
        parsed = _date(trip.get("date"))
        if parsed is not None and (last_trip is None or parsed > last_trip):
            last_trip = parsed
        trip_photos = list(dict.fromkeys(url for url in trip.get("images") or [] if isinstance(url, str) and url.strip()))
        photos.extend(trip_photos)
        history.append({
            "trip_id": str(trip["_id"]), "date": parsed.date().isoformat() if parsed else None,
            "date_display": f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}" if parsed else None,
            "trip_type": tripDetailViewService._label("trip_type", trip.get("trip_type")),
            "total_fish": total, "species_breakdown": [{"name": row["name"], "count": row["count"]} for row in species],
            "rating": None, "photos": trip_photos,
        })
    favorite = sorted(species_totals, key=lambda name: (-species_totals[name], name.casefold(), name))[0] if species_totals else None
    stats = {"trips": len(trips), "fish": sum(totals), "best_night": max(totals, default=0),
             "last_trip": last_trip.date().isoformat() if last_trip else None,
             "last_trip_display": f"{last_trip.strftime('%b')} {last_trip.day}, {last_trip.year}" if last_trip else None,
             "favorite_species": favorite}
    return stats, history, list(dict.fromkeys(photos))


def _conditions(lake_id):
    error = None
    try:
        environment = lakeEnvironmentService.get_environment(lake_id)["data"]
    except HTTPException as exc:
        # Missing gauge coordinates/provider failures must not hide trip history.
        environment, error = {}, str(exc.detail)
    except PyMongoError:
        environment, error = {}, "Conditions are temporarily unavailable"
    level = environment.get("water_level", {})
    water = environment.get("water_conditions", {})
    weather = environment.get("weather", {})
    moon = environment.get("astronomical", {})

    def reading(value):
        value = value or {}
        # Explicitly drop station coordinates, arbitrary provider metadata and IDs.
        return {"value": value.get("value"), "unit": value.get("unit"), "source": value.get("source"),
                "observed_at": value.get("observed_at"), "status": value.get("status", "unavailable"),
                "reason": value.get("reason") or ((error or "Not available") if value.get("value") is None else None)}

    return LakePageConditions(
        availability=environment.get("availability", "unavailable"), updated_at=environment.get("updated_at"),
        timezone=environment.get("timezone"), error=error,
        water_level={key: reading(level.get(key)) for key in ("current_elevation", "vs_normal_pool", "normal_pool")},
        water_temperature=reading(water.get("water_temperature")), water_clarity=reading(water.get("clarity")),
        wind_and_weather={"wind_speed": reading(weather.get("wind")), "wind_direction": (weather.get("wind") or {}).get("direction"),
                          "air_temperature": reading(weather.get("air_temperature")), "cloud_cover": reading(weather.get("cloud_cover")),
                          "rain_chance": reading(weather.get("rain_chance"))},
        moon_phase={"phase": moon.get("moon_phase"), "illumination_percent": moon.get("illumination_percent"),
                    "calculated_at": moon.get("calculated_at")},
    ).model_dump()


def get_lake_page(lake_id, user_id):
    if not ObjectId.is_valid(lake_id):
        raise HTTPException(422, "lake_id must be a lakes._id ObjectId")
    lake_id = str(ObjectId(lake_id))
    if not ObjectId.is_valid(user_id):
        raise HTTPException(422, "user_id must be a user's ObjectId")
    user_id = str(ObjectId(user_id))
    now = _now()
    try:
        lake = lakesService.lake_collection.find_one({
            "_id": {"$in": [ObjectId(lake_id), lake_id]}, **lakesService._active_lake_filter(),
        }, {"name": 1, "is_favorite": 1, "is_watch_list": 1})
        if not lake:
            raise HTTPException(404, "Lake not found")
        community = next(iter(tripDetailsService.collection.aggregate(_community_pipeline(lake_id, now))), {})
        personal = list(tripDetailsService.collection.aggregate(_personal_pipeline(lake_id, user_id, now)))
    except PyMongoError:
        raise HTTPException(503, "Unable to load lake page data") from None
    stats, history, photos = _personal_report(personal)
    data = LakePageData(
        lake_id=lake_id, lake_name=lake.get("name"), is_favorite=lakesService.favorite_value(lake),
        is_watch_list=lakesService.watch_list_value(lake), community_intelligence=_community_report(community),
        your_stats_here=stats, conditions=_conditions(lake_id), trip_history=history, photos=photos,
    )
    return {"status": "success", "data": data.model_dump()}
