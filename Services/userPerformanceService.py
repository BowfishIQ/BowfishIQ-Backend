"""Additional stats calculated from saved logs; no AI, provider calls or writes."""

from collections import Counter, defaultdict
from datetime import date
import re
from uuid import UUID

from bson import ObjectId

from Services import userStatsService as stats


RAMP_CODES = {"1": "Bucksaw Resort and Marina", "2": "Bucksaw", "3": "Sterett Creek"}
RAMP_GENERIC_WORDS = {"marina", "boat", "ramp", "launch", "park", "access", "landing", "dock"}
MONTH_LABELS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def season_trends(trips):
    """Twelve calendar-month buckets from the already user/scope-filtered logs.

    Only dated completed non-scouting trips count. Lifetime combines the same
    calendar month across all years; means divide combined fish by combined trips.
    No new queries are needed and multi-water trips still count only once.
    """
    fish, counts = [0] * 12, [0] * 12
    for trip in trips:
        if (not stats.active(trip) or not completed(trip)
                or str(trip.get("trip_type")).strip().lower() in ("2", "scouting")):
            continue
        day = stats.trip_date(trip.get("date") or trip.get("start_time") or trip.get("started_at"))
        if day is None:
            continue
        index = day.month - 1
        counts[index] += 1
        fish[index] += sum(stats.number(row.get("count")) for row in trip.get("catches") or []
                           if stats.active(row))

    def series(values):
        return [{"month": index + 1, "label": label, "value": values[index]}
                for index, label in enumerate(MONTH_LABELS)]

    return {"fish_by_month": series(fish), "trips_by_month": series(counts),
            "avg_fish_per_trip_by_month": series([stats.ratio(total, count) for total, count in zip(fish, counts)])}


def completed(trip):
    status = str(trip.get("completion_status") or trip.get("status") or "").strip().lower()
    if trip.get("is_completed") is False or status in ("planned", "in_progress", "ongoing"):
        return False
    return bool(trip.get("is_completed") is True or status in ("completed", "complete", "finished")
                or stats.timestamp(trip.get("completed_at")) or stats.duration(trip) > 0)


def water_refs(trip):
    primary = trip.get("water_body_id") or trip.get("lake_id") or trip.get("water_id")
    refs = [primary] if primary else trip.get("lake_locations") or []
    return list(dict.fromkeys(str(ObjectId(str(ref).strip())) if ObjectId.is_valid(str(ref).strip())
                              else str(ref).strip() for ref in refs if ref and str(ref).strip()))


def opaque_id(value):
    if ObjectId.is_valid(value):
        return True
    try:
        UUID(value)
        return True
    except (ValueError, TypeError):
        return False


def water_lookup(trips, database):
    refs = list(dict.fromkeys(ref for trip in trips for ref in water_refs(trip)))
    if not refs:
        return {}
    ids = [value for ref in refs for value in stats.identities(ref)]
    names = {str(row["_id"]): row.get("name") for row in
             database["lakes"].find({"_id": {"$in": ids}}, {"name": 1})}
    if any(str(trip.get("water_type")) == "4" for trip in trips):
        for row in database["coastal"].find(
            {"$or": [{"_id": {"$in": ids}}, {"area.id": {"$in": refs}}]}, {"state": 1, "area": 1}
        ):
            names.setdefault(str(row["_id"]), row.get("state"))
            for area in row.get("area") or []:
                if area.get("id"):
                    names.setdefault(str(area["id"]), area.get("name"))
    return names


def water_group(trip, names):
    refs = water_refs(trip)
    if refs:
        # Keep multi-water logs together: catches cannot be allocated per lake.
        key = tuple(sorted(ref.lower() if ObjectId.is_valid(ref) else ref for ref in refs))
        name = (names.get(refs[0]) or trip.get("water_name")
                or (refs[0] if not opaque_id(refs[0]) else None))
        if name and len(refs) > 1:
            name = f"{name} +{len(refs) - 1}"
        return key, name
    name = trip.get("water_name")
    return (("name", str(name).strip().casefold()), name) if name else (None, None)


def ramp_raw(trip):
    return trip.get("boat_ramp_name") or trip.get("lunch_ramp") or trip.get("boat_ramp_id")


def ramp_lookup(trips, database):
    refs = list(dict.fromkeys(str(ramp_raw(trip)).strip() for trip in trips if ramp_raw(trip)))
    ids = [value for ref in refs if ObjectId.is_valid(ref) for value in stats.identities(ref)]
    return {str(row["_id"]): row.get("name") for row in
            database["boat_ramp"].find({"_id": {"$in": ids}}, {"name": 1})} if ids else {}


def ramp_name(trip, names):
    value = str(ramp_raw(trip) or "").strip()
    if ObjectId.is_valid(value):
        value = names.get(value) or ""
    else:
        value = RAMP_CODES.get(value, value)
        if value.isdigit():
            value = ""  # Unknown legacy code, not a display name.
    display = " ".join(value.split())
    tokens = re.findall(r"[^\W_]+", display.casefold(), flags=re.UNICODE)
    normalized = " ".join(token for token in tokens if token not in RAMP_GENERIC_WORDS)
    return normalized, display


def shooter_count(trip):
    if trip.get("shooters_count") is not None:
        return max(stats.number(trip["shooters_count"]), 1)
    return max(sum(row["shooter"] for row in stats.participants(trip.get("participants") or [])), 1)


def update_group(groups, key, name, total, shooters):
    row = groups.setdefault(key, {"names": Counter(), "trips": 0, "total_fish": 0,
                                  "best_night": 0, "shooter_rates": 0})
    if name:
        row["names"][name] += 1
    row["trips"] += 1
    row["total_fish"] += total
    row["best_night"] = max(row["best_night"], total)
    row["shooter_rates"] += total / shooters


def format_group(group):
    names = group["names"]
    name = min(names, key=lambda value: (-names[value], value.casefold(), value)) if names else None
    return {"name": name, "trips": group["trips"], "total_fish": group["total_fish"],
            "avg_per_trip": stats.ratio(group["total_fish"], group["trips"]),
            "avg_fish_per_shooter": stats.ratio(group["shooter_rates"], group["trips"])}


def calculate(trips, database):
    trips = [trip for trip in trips if stats.active(trip) and completed(trip)]
    if not trips:
        return {"lake_performance": [], "ramp_performance": [], "boat_records": []}
    # Stable selection for tied records; independent of database cursor ordering.
    trips = sorted(trips, key=lambda trip: (
        str(trip.get("date") or trip.get("start_time") or ""), str(trip.get("_id") or "")))
    waters, ramp_names = water_lookup(trips, database), ramp_lookup(trips, database)
    lakes, ramps, months = {}, {}, Counter()
    records = {name: {"name": name, "value": None, "detail": None} for name in (
        "Biggest Fish", "Most Fish in One Night", "Most Carp in One Night", "Most Gar in One Night",
        "Most Buffalo in One Night", "Longest Trip", "Most Trips in One Month")}
    longest = None

    def record(name, value, detail):
        row = records[name]
        if row["value"] is None or value > row["value"]:
            row.update(value=value, detail=detail)

    for trip in trips:
        fish = [row for row in trip.get("catches") or [] if stats.active(row)]
        total = sum(stats.number(row.get("count")) for row in fish)
        key, water = water_group(trip, waters)
        day = stats.trip_date(trip.get("date") or trip.get("start_time") or trip.get("started_at"))
        detail = " · ".join(value for value in (water, day.isoformat() if day else None) if value) or None
        if str(trip.get("trip_type")).strip().lower() not in ("2", "scouting"):
            shooters = shooter_count(trip)
            if key is not None:
                update_group(lakes, key, water, total, shooters)
            ramp_key, ramp_display = ramp_name(trip, ramp_names)
            if ramp_key:
                update_group(ramps, ramp_key, ramp_display, total, shooters)
        record("Most Fish in One Night", total, detail)
        families = defaultdict(float)
        for row in fish:
            species = str(row.get("species_name") or row.get("species") or row.get("name") or "Other")
            family = stats.category(row, species).casefold()
            families[family] += stats.number(row.get("count"))
            weight = stats.number(row.get("largest_lb", row.get("largest_fish")))
            if weight > 0:
                record("Biggest Fish", weight, " · ".join(value for value in (species, water) if value))
        weight = stats.number(trip.get("largest_fish_lb"))
        if weight > 0:
            record("Biggest Fish", weight, " · ".join(
                value for value in (trip.get("largest_fish_species"), water) if value) or None)
        for family in ("carp", "gar", "buffalo"):
            record(f"Most {family.title()} in One Night", families[family], detail if families[family] else None)
        hours = stats.duration(trip)
        if hours > 0 and (longest is None or hours > longest):
            longest = hours
            records["Longest Trip"].update(value=f"{round(hours, 1)} hrs", detail=detail)
        if day:
            months[(day.year, day.month)] += 1
    if months:
        month = min(months, key=lambda key: (-months[key], key))
        records["Most Trips in One Month"].update(
            value=months[month], detail=date(*month, 1).strftime("%B %Y"))
    lake_rows = [{**format_group(group), "best_night": group["best_night"], "iq_score": 50}
                 for group in lakes.values()]
    ramp_rows = [format_group(group) for group in ramps.values()]
    lake_rows.sort(key=lambda row: (-row["iq_score"], -row["total_fish"], row["name"] or ""))
    ramp_rows.sort(key=lambda row: (-row["avg_fish_per_shooter"], -row["total_fish"], row["name"] or ""))
    return {"lake_performance": lake_rows, "ramp_performance": ramp_rows,
            "boat_records": list(records.values())}
