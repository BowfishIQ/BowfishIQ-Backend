"""Read-only user reporting; no changes to existing trip storage or services."""

from collections import defaultdict
from datetime import date, datetime, timezone
from math import isfinite
import re

from bson import ObjectId
from fastapi import HTTPException

from db import db


def number(value):
    try:
        value = float(value)
        return max(0, value) if isfinite(value) else 0
    except (ValueError, TypeError):
        return 0


def identities(value):
    values = [str(value)]
    if ObjectId.is_valid(str(value)):
        values.append(ObjectId(str(value)))
    return values


def active(row):
    return (not row.get("deleted_at") and row.get("status") not in
            (0, 2, "inactive", "blocked", "cancelled", "canceled", "draft"))


def trip_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        for fmt in ("%Y-%m-%d", "%d-%m-%Y"):
            try:
                return datetime.strptime(value[:10], fmt).date()
            except ValueError:
                pass
    return None


def timestamp(value):
    if isinstance(value, datetime):
        result = value
    else:
        try:
            result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def duration(row):
    start = row.get("start_time", row.get("started_at"))
    end = row.get("end_time", row.get("ended_at"))
    first, last = timestamp(start), timestamp(end)
    if first and last:
        return max(0, (last - first).total_seconds() / 3600)
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p"):
        try:
            first = datetime.strptime(str(start).strip(), fmt)
            last = datetime.strptime(str(end).strip(), fmt)
            seconds = (last - first).total_seconds()
            return (seconds + (86400 if seconds < 0 else 0)) / 3600
        except ValueError:
            pass
    return 0


def role(row, name, code):
    if row.get("is_" + name) is True:
        return True
    roles = row.get("role", row.get("user_role", row.get("posuser_role"))) or []
    roles = roles if isinstance(roles, list) else [roles]
    return any(str(value).strip().lower() in (name, str(code)) for value in roles)


def participants(rows):
    """One roster per trip, merged by verified user ID or exact roster name.

    Legacy team names only link to IDs when exactly one crew member has that name.
    Duplicate user entries never inflate participation or attributed catches.
    """
    names = defaultdict(set)
    for row in rows:
        if not active(row):
            continue
        name = str(row.get("name") or row.get("user_name") or "").strip().casefold()
        if name and row.get("user_id"):
            names[name].add(str(row["user_id"]))
    result = {}
    for index, row in enumerate(rows):
        if not active(row):
            continue
        name = str(row.get("name") or row.get("user_name") or "").strip()
        user_id = str(row.get("user_id") or "")
        if not user_id and len(names[name.casefold()]) == 1:
            user_id = next(iter(names[name.casefold()]))
        key = ("id", user_id) if user_id else (("name", name.casefold()) if name else ("unknown", index))
        entry = result.setdefault(key, {"user_id": user_id, "name": name, "count": 0,
                                         "attributed": False, "shooter": False, "captain": False,
                                         "hours": None})
        count = row.get("contribution_count", row.get("shot_count"))
        entry["count"] = max(entry["count"], number(count))
        entry["attributed"] |= count is not None and bool(user_id or name)
        entry["shooter"] |= role(row, "shooter", 2)
        entry["captain"] |= role(row, "captain", 1)
        if row.get("shooter_hours") is not None:
            entry["hours"] = max(entry["hours"] or 0, number(row["shooter_hours"]))
        elif row.get("start_time") and row.get("end_time"):
            entry["hours"] = max(entry["hours"] or 0, duration(row))
    return list(result.values())


def category(row, name):
    explicit = row.get("category_name") or row.get("category") or row.get("family")
    if isinstance(explicit, str) and explicit.strip():
        key = explicit.strip().casefold()
        if key in ("sucker", "suckers", "carpsucker", "carpsuckers", "suckers / carpsuckers"):
            return "Suckers / Carpsuckers"
        if key in ("drum", "freshwater drum", "drum/sheepshead"):
            return "Freshwater Drum"
        return explicit.strip()
    if re.search(r"\b(?:redhorse|carpsuckers?|suckers?)\b", name, re.I):
        return "Suckers / Carpsuckers"
    if re.search(r"\b(?:drum|sheepshead)\b", name, re.I):
        return "Freshwater Drum"
    for family in ("Carp", "Gar", "Buffalo", "Catfish", "Sucker", "Drum", "Bowfin",
                   "Tilapia", "Paddlefish", "Snakehead"):
        if re.search(r"\b" + family + r"\b", name, re.I):
            return family
    return "Other"


def ratio(numerator, denominator, percent=False):
    return round(numerator / denominator * (100 if percent else 1), 1) if denominator else 0


def calculate(trips, user_id):
    boat_fish = regular = total_hours = 0
    biggest = best = 0
    biggest_label = best_label = None
    groups = {}
    species_totals = defaultdict(float)
    own_fish = shooter_trips = shooter_hours = attributed_boat = attributed_own = named_fish = 0
    captain_trips = captain_fish = captain_success = captain_scouting = 0
    crew_trips = crew_size = crew_fish = 0
    trips_on_board = scouting_trips = 0
    has_participant_ids = False
    shared_trips = defaultdict(int)
    total_shooters = shooter_boat_fish = trips_with_shooters = 0
    best_per_shooter = best_per_shooter_label = None
    lake_visits, lake_names = defaultdict(int), {}
    for trip in trips:
        fish = [row for row in trip.get("catches", []) if active(row)]
        total = sum(number(row.get("count")) for row in fish)
        hours = duration(trip)
        water = trip.get("water_name")
        day = trip_date(trip.get("date") or trip.get("start_time") or trip.get("started_at"))
        scouting = str(trip.get("trip_type")).lower() in ("2", "scouting")
        scouting_trips += int(scouting)
        is_regular = str(trip.get("trip_type")).lower() in ("1", "regular")
        completion = trip.get("completion_status", trip.get("status"))
        explicit_completed = (trip.get("is_completed") is True or trip.get("completed_at") or
                              completion in ("completed", "complete", "finished"))
        has_end = duration(trip) > 0
        # Legacy status=1 means active, not completed; require a valid time interval.
        completed = bool(explicit_completed or (completion not in ("planned", "in_progress", "ongoing")
                                               and trip.get("is_completed") is not False and has_end))
        regular += int(is_regular and completed)
        boat_fish += total
        total_hours += hours
        if total > best:
            best = total
            best_label = " · ".join(value for value in (water, day.isoformat() if day else None) if value) or None
        for row in fish:
            name = str(row.get("species_name") or row.get("species") or row.get("name") or "Other")
            weight = number(row.get("largest_lb", row.get("largest_fish")))
            count = number(row.get("count"))
            species_totals[name] += count
            group = groups.setdefault(category(row, name), {})
            child = group.setdefault(name, {"species_name": name, "count": 0, "biggest_lb": 0})
            child["count"] += count
            child["biggest_lb"] = max(child["biggest_lb"], weight)
            if weight > biggest:
                biggest = weight
                biggest_label = " · ".join(value for value in (name, water) if value)
        weight = number(trip.get("largest_fish_lb"))
        if weight > biggest:
            biggest = weight
            biggest_label = " · ".join(value for value in (trip.get("largest_fish_species"), water) if value) or None
        roster = participants(trip.get("participants", []))
        has_participant_ids |= any(row["user_id"] for row in roster)
        me = next((row for row in roster if row["user_id"] == str(user_id)), None)
        named = sum(row["count"] for row in roster if row["attributed"] and row["shooter"])
        # Inconsistent historical attribution must not produce percentages over 100.
        named_fish += min(total, named)
        if me:
            trips_on_board += 1
            own_fish += me["count"]
            if me["attributed"]:
                attributed_boat += total
                attributed_own += min(total, me["count"])
            if me["shooter"]:
                shooter_trips += 1
                shooter_hours += me["hours"] if me["hours"] is not None else hours
            if me["captain"]:
                captain_scouting += int(scouting)
                if not scouting:
                    captain_trips += 1
                    captain_fish += total
                    captain_success += int(total > 0)
        if len(roster) >= 2:
            crew_trips += 1
            crew_size += len(roster)
            crew_fish += total
            for person in roster:
                if person["user_id"] == str(user_id):
                    continue
                identity = (("id", person["user_id"]) if person["user_id"] else
                            (("name", person["name"].casefold()) if person["name"] else None))
                if identity:
                    shared_trips[identity] += 1
            shooters = sum(person["shooter"] for person in roster)
            if shooters:
                total_shooters += shooters
                trips_with_shooters += 1
                shooter_boat_fish += total
                per_shooter = total / shooters
                if best_per_shooter is None or per_shooter > best_per_shooter:
                    best_per_shooter = per_shooter
                    best_per_shooter_label = " · ".join(
                        value for value in (water, day.isoformat() if day else None) if value) or None
            if water:
                locations = trip.get("lake_locations") or [trip.get("water_id") or trip.get("lake_id")]
                lake_key = str(next((ref for ref in locations if ref), water))
                lake_visits[lake_key] += 1
                lake_names[lake_key] = water
    breakdown = []
    for name, children in sorted(groups.items()):
        rows = sorted(children.values(), key=lambda item: (-item["count"], item["species_name"]))
        count = sum(row["count"] for row in rows)
        for row in rows:
            row["percentage"] = ratio(row["count"], count, True)
        breakdown.append({"category_name": name, "total_count": count,
                          "percentage": ratio(count, boat_fish, True),
                          "biggest_lb": max(row["biggest_lb"] for row in rows), "children": rows})
    breakdown.sort(key=lambda row: (-row["total_count"], row["category_name"]))
    top = sorted(species_totals, key=lambda name: (-species_totals[name], name))
    most_targeted = top[0] if top and species_totals[top[0]] > 0 else None
    favorite = sorted(lake_visits, key=lambda key: (-lake_visits[key], lake_names[key], key))
    return {
        "boat_stats": {"boat_fish": boat_fish, "boat_trips": regular,
                       "avg_fish_per_trip": ratio(boat_fish, regular), "biggest_fish_lb": biggest,
                       "biggest_fish_label": biggest_label, "best_night": best,
                       "best_night_label": best_label, "total_hours": round(total_hours, 1),
                       "top_species": most_targeted, "most_targeted": most_targeted},
        "species_breakdown": breakdown,
        "your_stats": {"your_fish": own_fish, "trips_as_shooter": shooter_trips,
                       "contribution_pct": ratio(attributed_own, attributed_boat, True),
                       "fish_per_hour": ratio(own_fish, shooter_hours),
                       "attribution_coverage_pct": ratio(named_fish, boat_fish, True),
                       "trips_on_board": trips_on_board if has_participant_ids else None,
                       "trips_on_board_note": None if has_participant_ids else "No participant data",
                       "scouting_trips": scouting_trips},
        "captain_stats": {"captain_trips": captain_trips, "captain_fish": captain_fish,
                          "avg_fish_per_captain_trip": ratio(captain_fish, captain_trips),
                          "captain_success_rate": ratio(captain_success, captain_trips, True),
                          "captain_scouting_trips": captain_scouting},
        "crew_stats": {"trips_with_crew": crew_trips, "avg_crew_size": ratio(crew_size, crew_trips),
                       "crew_fish": crew_fish, "crew_contribution_pct": ratio(crew_fish, boat_fish, True),
                       "shared_history_depth": ratio(sum(shared_trips.values()), len(shared_trips)) if shared_trips else None,
                       "avg_fish_per_shooter": ratio(shooter_boat_fish, total_shooters),
                       "best_fish_per_shooter": round(best_per_shooter, 1) if best_per_shooter is not None else 0,
                       "best_fish_per_shooter_label": best_per_shooter_label,
                       "total_shooters": total_shooters,
                       "avg_shooters_per_trip": ratio(total_shooters, trips_with_shooters),
                       "favorite_lake": lake_names[favorite[0]] if favorite else None},
    }


def load_trips(user_id, scope, now):
    ids = identities(user_id)
    membership = list(db["trip_participants"].find({"user_id": {"$in": ids}}))
    member_ids = [value for row in membership if active(row) and row.get("trip_id")
                  for value in identities(row["trip_id"])]
    query = {"$or": [{"user_id": {"$in": ids}}, {"_id": {"$in": member_ids}}]}
    normalized = list(db["trips"].find(query))
    legacy = list(db["trip_details"].find({"$or": [
        {"user_id": {"$in": ids}},
        {"crew_details": {"$elemMatch": {"user_id": {"$in": ids}, "status": {"$in": [1, None]}}}},
    ]}))
    unique = {str(row["_id"]): {**row, "legacy": True} for row in legacy}
    unique.update({str(row["_id"]): {**row, "legacy": False} for row in normalized})
    trips = []
    for row in unique.values():
        day = trip_date(row.get("date") or row.get("start_time") or row.get("started_at"))
        if not active(row) or (day and day > now.date()):
            continue
        if scope == "year" and (not day or day.year != now.year):
            continue
        trips.append(row)
    refs = [value for row in trips if not row["legacy"] for value in identities(row["_id"])]
    catches, roster = defaultdict(list), defaultdict(list)
    if refs:
        for row in db["species_catches"].find({"trip_id": {"$in": refs}}):
            catches[str(row.get("trip_id"))].append(row)
        for row in db["trip_participants"].find({"trip_id": {"$in": refs}}):
            roster[str(row.get("trip_id"))].append(row)
    water_ids = [value for row in trips for ref in
                 (row.get("lake_locations") or [row.get("water_id") or row.get("lake_id")])
                 if ref for value in identities(ref)]
    waters = {str(row["_id"]): row.get("name") for row in
              db["lakes"].find({"_id": {"$in": water_ids}}, {"name": 1})} if water_ids else {}
    for row in trips:
        key = str(row["_id"])
        row["catches"] = (row.get("fish_shot_details") or []) if row["legacy"] else catches[key]
        row["participants"] = ((row.get("crew_details") or []) + (row.get("team_details") or [])
                               if row["legacy"] else roster[key])
        locations = row.get("lake_locations") or [row.get("water_id") or row.get("lake_id")]
        row["water_name"] = row.get("water_name") or next(
            (waters[str(ref)] for ref in locations if waters.get(str(ref))), None)
        if not row["water_name"]:
            row["water_name"] = next((str(ref) for ref in locations if ref and not ObjectId.is_valid(str(ref))), None)
    return trips


def get_user_stats(user_id, scope="lifetime"):
    if not isinstance(user_id, str) or not ObjectId.is_valid(user_id.strip()):
        raise HTTPException(status_code=422, detail="Invalid user_id: expected a MongoDB ObjectId")
    user_id = str(ObjectId(user_id.strip()))
    from Services import userPerformanceService

    trips = load_trips(user_id, scope, datetime.now(timezone.utc))
    data = calculate(trips, user_id)
    data.update(userPerformanceService.calculate(trips, db))
    data["season_trends"] = userPerformanceService.season_trends(trips)
    return {"status": "success", "data": data}
