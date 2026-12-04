"""Read-only logbook reporting, isolated from existing trip endpoints."""

from math import isfinite
import re
from uuid import UUID

from bson import ObjectId
from fastapi import HTTPException

from Models.TripDetails import UserTripFilters
from Services import coastalService, lakesService, tripDetailsService, userTripService

WATER_TYPES = {"inland": [1, 2, 3], "coastal": [4], "both": [1, 2, 3, 4]}


def _number(value):
    try:
        number = float(value)
        return max(0, number) if isfinite(number) else 0
    except (TypeError, ValueError):
        return 0


def _active(entries):
    return [entry for entry in entries or [] if entry.get("status") in (None, 1)]


def _shooters(trip):
    # Team is the trip's recorded roster; crew is the fallback, not an extra roster.
    team = _active(trip.get("team_details"))
    entries = team or _active(trip.get("crew_details"))
    count = 0
    for entry in entries:
        roles = (
            entry.get("role")
            if team
            else entry.get("user_role", entry.get("posuser_role"))
        )
        roles = roles if isinstance(roles, list) else [roles]
        if any(str(role).strip().lower() in ("2", "shooter") for role in roles):
            count += 1
    return count


def _is_location_id(value):
    if ObjectId.is_valid(value):
        return True
    try:
        UUID(value)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _location_key(location, water_type):
    if location["location_id"]:
        return ("id", location["location_id"])
    return ("name", water_type, (location["name"] or "").strip().casefold())


def _resolve_locations(trips):
    """Resolve lake_locations against lakes._id, not map pins, for this endpoint.

    Both BSON ObjectId and legacy string _id values are supported. lake_id in the
    lake APIs is the same lakes._id value, not a map_location reference.
    """
    references = list(
        dict.fromkeys(
            str(ref).strip()
            for trip in trips
            for ref in trip.get("lake_locations") or []
            if ref is not None and str(ref).strip()
        )
    )
    if not references:
        return [[] for _ in trips]
    object_ids = [
        value
        for ref in references
        if ObjectId.is_valid(ref)
        for value in (ObjectId(ref), str(ObjectId(ref)))
    ]
    names = [
        {"name": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}}
        for ref in references
        if not _is_location_id(ref)
    ]
    conditions = ([{"_id": {"$in": object_ids}}] if object_ids else []) + names
    by_id, by_name, coastal_by_id, coastal_by_name = {}, {}, {}, {}

    def index(record, target_ids, target_names):
        target_ids.setdefault(record["location_id"], []).append(record)
        if record["name"]:
            target_names.setdefault(record["name"].strip().casefold(), []).append(
                record
            )

    if conditions:
        for row in lakesService.lake_collection.find(
            {
                **lakesService._active_lake_filter(),
                "$or": conditions,
            },
            {"name": 1, "state": 1, "is_favorite": 1, "is_watch_list": 1},
        ):
            index(
                {
                    "location_id": str(row["_id"]),
                    "name": row.get("name"),
                    "state": row.get("state"),
                    "is_favorite": lakesService.favorite_value(row),
                    "is_watch_list": lakesService.watch_list_value(row),
                },
                by_id,
                by_name,
            )
    if any(trip.get("water_type") == 4 for trip in trips):
        coastal_conditions = [{"area.id": {"$in": references}}]
        if object_ids:
            coastal_conditions.append({"_id": {"$in": object_ids}})
        coastal_conditions.extend({"area.name": value["name"]} for value in names)
        for row in coastalService.coastal_collection.find(
            {
                **coastalService._active_filter(),
                "$or": coastal_conditions,
            },
            {"area": 1, "state": 1},
        ):
            coastal_by_id.setdefault(str(row["_id"]), []).append(
                {
                    "location_id": str(row["_id"]),
                    "name": row.get("state"),
                    "state": row.get("state"),
                }
            )
            for area in row.get("area") or []:
                if area.get("id"):
                    index(
                        {
                            "location_id": str(area["id"]),
                            "name": area.get("name"),
                            "state": row.get("state"),
                        },
                        coastal_by_id,
                        coastal_by_name,
                    )

    results = []
    for trip in trips:
        locations = {}
        for raw in trip.get("lake_locations") or []:
            if raw is None or not str(raw).strip():
                continue
            reference = str(raw).strip()
            normalized_id = (
                str(ObjectId(reference)) if ObjectId.is_valid(reference) else reference
            )
            matches = by_id.get(normalized_id, [])
            if trip.get("water_type") == 4:
                matches = matches or coastal_by_id.get(normalized_id, [])
            if not matches and not _is_location_id(reference):
                matches = by_name.get(reference.casefold(), [])
                if trip.get("water_type") == 4:
                    matches = matches or coastal_by_name.get(reference.casefold(), [])
            unique = {match["location_id"]: match for match in matches}
            location = (
                dict(next(iter(unique.values())))
                if len(unique) == 1
                else {
                    "location_id": (
                        normalized_id if _is_location_id(reference) else None
                    ),
                    "name": None if _is_location_id(reference) else reference,
                    "state": None,
                }
            )
            location.setdefault("is_favorite", False)
            location.setdefault("is_watch_list", False)
            locations[_location_key(location, trip.get("water_type"))] = location
        results.append(list(locations.values()))
    return results


def get_trip_details_by_user_id_and_category(userid, water_type):
    if water_type not in WATER_TYPES:
        raise HTTPException(
            status_code=422, detail="water_type must be inland, coastal, or both"
        )
    query = userTripService.build_user_trip_filter(userid, UserTripFilters())
    query["water_type"] = {"$in": WATER_TYPES[water_type]}
    trips = list(
        tripDetailsService.collection.aggregate(
            [
                {"$match": query},
                {"$set": {"_trip_date": userTripService._trip_date()}},
                {"$sort": {"_trip_date": -1, "created_at": -1, "_id": -1}},
                {"$project": tripDetailsService._trip_projection()},
            ]
        )
    )
    trip_locations = _resolve_locations(trips)
    cards, history = [], {}
    total_fish, biggest_fish = 0, 0
    counts = {"all": len(trips), "regular": 0, "scouting": 0}
    for trip, locations in zip(trips, trip_locations):
        fish_counts = {}
        largest = 0
        for fish in _active(trip.get("fish_shot_details")):
            key = (str(fish.get("fish_id") or ""), fish.get("name"))
            fish_counts[key] = fish_counts.get(key, 0) + _number(fish.get("count"))
            largest = max(largest, _number(fish.get("largest_fish")))
        fish = [
            {"fish_id": key[0] or None, "name": key[1], "count": count}
            for key, count in fish_counts.items()
        ]
        fish_total = sum(row["count"] for row in fish)
        shooters = _shooters(trip)
        if not locations:
            locations = [
                {"location_id": None, "name": trip.get("area_fished"), "state": None, "is_favorite": False, "is_watch_list": False}
            ]
        trip_id = str(trip["_id"])
        cards.append(
            {
                "trip_id": trip_id,
                "date": trip.get("date"),
                "trip_type": trip.get("trip_type"),
                "is_scouting": trip.get("trip_type") == 2,
                "water_type": trip.get("water_type"),
                "locations": locations,
                "area_fished": trip.get("area_fished"),
                "fish_counts": fish,
                "total_fish": fish_total,
                "shooter_count": shooters,
                "fish_per_shooter": round(fish_total / shooters, 1) if shooters else 0,
                "largest_fish_weight_lb": largest,
                "rating": None,
            }
        )
        total_fish += fish_total
        biggest_fish = max(biggest_fish, largest)
        if trip.get("trip_type") in (1, 2):
            counts["regular" if trip["trip_type"] == 1 else "scouting"] += 1
        for location in locations:
            # Fallback areas remain separate across water types.
            key = _location_key(location, trip.get("water_type"))
            if key not in history:
                history[key] = {
                    **location,
                    "last_trip_date": trip.get("date"),
                    "total_trips": 0,
                    "total_fish": 0,
                    "best_night": 0,
                    "trip_ids": [],
                }
            row = history[key]
            row["total_trips"] += 1
            row["total_fish"] += fish_total
            row["best_night"] = max(row["best_night"], fish_total)
            row["trip_ids"].append(trip_id)
    return {
        "status": "success",
        "data": {
            "userid": userid,
            "water_type": water_type,
            "water_types": WATER_TYPES[water_type],
            "summary": {
                "lifetime_trips": len(trips),
                "boat_fish_all_time": total_fish,
                "biggest_boat_fish_lb": biggest_fish,
            },
            "trip_counts": counts,
            "trips": cards,
            "trip_history": list(history.values()),
        },
    }
