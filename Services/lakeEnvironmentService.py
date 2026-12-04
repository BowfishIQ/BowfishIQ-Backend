"""Lake Environmental Data cards: independent providers, no writes or AI."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from Services import environmentWaterService as water
from Services import lakeAstronomyService, lakesService, lakeWeatherService


def _empty(unit, source, reason="No usable provider data for this lake"):
    return water.measure(unit=unit, source=source, reason=reason)


def _weather(lake, now):
    raw = lakeWeatherService._fetch(lake["latitude"], lake["longitude"])
    formatted = lakeWeatherService._format(str(lake["_id"]), lake, raw)["data"]
    current = formatted["now"]
    local_time = datetime.fromisoformat(current["time"])
    at = current["time"]

    def metric(value, unit):
        return water.measure(value, unit, "Open-Meteo model estimate", at, timezone=formatted["timezone"], kind="model estimate")

    hour = next((row for row in formatted["hourly"] if row["time"][:13] == current["time"][:13]), {})
    today = next((row for row in formatted["seven_day"] if row["date"] == local_time.date().isoformat()), {})
    future = [row for row in formatted["hourly"] if row["time"] >= at][:6]
    codes = [current.get("weather_code")] + [row["weather_code"] for row in future]
    storm = ("Thunderstorms indicated" if any(code in (95, 96, 99) for code in codes)
             else "No thunderstorm code indicated" if any(code is not None for code in codes) else None)
    speed = current["wind_speed_mph"]
    projected = next((row["wind_speed_mph"] for row in reversed(future) if row["wind_speed_mph"] is not None), None)
    trend = None if speed is None or projected is None else "increasing" if projected-speed > 2 else "decreasing" if projected-speed < -2 else "steady"
    return {
        "timezone": formatted["timezone"],
        "weather": {
            "air_temperature": metric(current["temperature_f"], "°F"),
            "wind": {**metric(speed, "mph"), "direction": current["wind_direction"], "direction_degrees": current["wind_direction_degrees"]},
            "humidity": metric(current["humidity_percent"], "%"),
            "pressure": metric(current["surface_pressure_hpa"], "hPa"),
            "cloud_cover": metric(current["cloud_cover_percent"], "%"),
            "rain_chance": metric(hour.get("precipitation_probability_percent"), "%"),
            "storm_risk": {**metric(storm, None), "basis": "Current/next-six-hour WMO weather codes; not an official severe-weather alert"},
        },
        "wind": {
            "speed": {**metric(speed, "mph"), "direction": current["wind_direction"]},
            "gusts": metric(current["wind_gusts_mph"], "mph"),
            "daily_max": metric(today.get("wind_speed_max_mph"), "mph"),
            "weekly_change": _empty("mph", "Open-Meteo", "Historical wind is not included in this forecast request"),
            "trend": water.measure(trend, None, "Open-Meteo derived forecast", at,
                                   basis="Forecast wind approximately 6 hours ahead versus current model estimate; ±2 mph steady band"),
        },
    }


def get_environment(lake_id):
    if not ObjectId.is_valid(lake_id):
        raise HTTPException(422, "lake_id must be a lakes._id ObjectId")
    lake_id = str(ObjectId(lake_id))
    try:
        lake = lakesService.lake_collection.find_one({
            "_id": {"$in": [ObjectId(lake_id), lake_id]}, **lakesService._active_lake_filter(),
        }, {"name": 1, "latitude": 1, "longitude": 1, "gauge_data": 1, "water_data": 1, "is_favorite": 1, "is_watch_list": 1})
        if not lake:
            raise HTTPException(404, "Lake not found")
        # water_data is an explicit linked lake record; inherit only its gauge
        # mapping when the selected lake has no mapping, never a guessed station.
        if not lake.get("gauge_data") and ObjectId.is_valid(lake.get("water_data") or ""):
            linked = lakesService.lake_collection.find_one({
                "_id": {"$in": [ObjectId(lake["water_data"]), lake["water_data"]]},
                **lakesService._active_lake_filter(),
            }, {"gauge_data": 1})
            if linked:
                lake["gauge_data"] = linked.get("gauge_data")
    except PyMongoError:
        raise HTTPException(503, "Unable to load lake environmental metadata") from None
    lat, lon = lakeWeatherService._number(lake.get("latitude")), lakeWeatherService._number(lake.get("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Save valid latitude and longitude on this lake before requesting environmental data")
    lake = {**lake, "latitude": lat, "longitude": lon}
    now = datetime.now(timezone.utc)
    tasks = {"weather": lambda: _weather(lake, now), "usgs": lambda: water.usgs(lake, now), "usace": lambda: water.usace(lake, now)}
    results, errors = {}, {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {key: pool.submit(fn) for key, fn in tasks.items()}
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except (water.Unavailable, HTTPException, ValueError, TypeError, KeyError) as exc:
                errors[key] = exc.detail if isinstance(exc, HTTPException) else str(exc) if isinstance(exc, water.Unavailable) else "Invalid provider response"
                results[key] = {}
    timezone_name = results["weather"].get("timezone", "UTC")
    try:
        local_now = now.astimezone(ZoneInfo(timezone_name))
    except ZoneInfoNotFoundError:
        raise HTTPException(503, "Timezone data is required; install the updated requirements.txt") from None
    astronomy = lakeAstronomyService.calculate(lat, lon, now, timezone_name)
    if timezone_name == "UTC" and not results["weather"]:
        astronomy["note"] += " Provider timezone unavailable: events use the UTC calendar date."
    usgs, usace = results["usgs"].get("series", {}), results["usace"].get("series", {})
    if results["usace"].get("data_reason"):
        errors["usace"] = results["usace"]["data_reason"]
    levels = results["usace"].get("levels", {})
    elevation = next((entry for entry in (usace.get("elevation"), usgs.get("elevation_navd88"), usgs.get("elevation_ngvd29"))
                      if entry and entry.get("current", {}).get("value") is not None), {})

    def current(series, key, unit, source):
        return series.get(key, {}).get("current") or _empty(unit, source, errors.get(source.lower()))

    normal = levels.get("normal_pool") or _empty("ft", "USACE", "No unambiguous constant normal-pool level returned")
    elev = elevation.get("current") or _empty("ft", "USGS/USACE", "No datum-defined reservoir elevation; gauge height is separate")
    versus = _empty("ft", "USACE", "Elevation and normal pool must both be available in the same vertical datum")
    if elev["value"] is not None and normal["value"] is not None and elev.get("datum") == normal.get("datum"):
        versus = water.measure(elev["value"]-normal["value"], "ft", elev["source"], elev["observed_at"], datum=elev.get("datum"))
        if elev["status"] == "stale":
            versus.update(status="stale", reason="Reservoir elevation observation is stale")
    water_level = {
        "current_elevation": elev, "vs_normal_pool": versus,
        "daily_change": elevation.get("daily_change") or _empty("ft", "USGS/USACE", "Comparable historical elevations unavailable"),
        "weekly_change": elevation.get("weekly_change") or _empty("ft", "USGS/USACE", "Comparable historical elevations unavailable"),
        "reservoir_elevation": elev, "normal_pool": normal,
        "flood_pool": levels.get("flood_pool") or _empty("ft", "USACE", "No unambiguous constant flood-pool level returned"),
        "gauge_height": current(usgs, "gauge_height", "ft", "USGS"),
    }
    reservoir = {key: current(usace, key, unit, "USACE") for key, unit in (
        ("inflow", "cfs"), ("outflow", "cfs"), ("conservation_storage", "ac-ft"), ("flood_storage", "ac-ft"), ("precipitation", "inch"))}
    temperature = usgs.get("temperature", {})
    today_points = [(at, value) for at, value in temperature.get("points", []) if at <= now and at.astimezone(ZoneInfo(timezone_name)).date() == local_now.date()]
    daily_values = [value for _, value in today_points]
    weekly_delta = temperature.get("weekly_change", {}).get("value")
    water_conditions = {
        "water_temperature": temperature.get("current") or _empty("°F", "USGS", "No measured water temperature; air temperature is never substituted"),
        "weekly_change": temperature.get("weekly_change") or _empty("°F", "USGS", "Historical water temperatures unavailable"),
        "daily_high": water.measure(max(daily_values) if daily_values else None, "°F", "USGS observed daily maximum", now.isoformat(),
                                    sample_count=len(daily_values), basis="Available observations for the lake's local date so far"),
        "daily_low": water.measure(min(daily_values) if daily_values else None, "°F", "USGS observed daily minimum", now.isoformat(),
                                   sample_count=len(daily_values), basis="Available observations for the lake's local date so far"),
        "flow": current(usgs, "flow", "cfs", "USGS"),
        "clarity": _empty(None, "USGS", "No categorical clarity measurement; turbidity is not converted to Clear/Fair/Stained/Muddy"),
        "trend": None if weekly_delta is None else "increasing" if weekly_delta > 0 else "decreasing" if weekly_delta < 0 else "steady",
    }
    weather = results["weather"].get("weather") or {key: _empty(unit, "Open-Meteo", errors.get("weather")) for key, unit in (
        ("air_temperature", "°F"), ("wind", "mph"), ("humidity", "%"), ("pressure", "hPa"), ("cloud_cover", "%"), ("rain_chance", "%"), ("storm_risk", None))}
    wind = results["weather"].get("wind") or {key: _empty(unit, "Open-Meteo", errors.get("weather")) for key, unit in (
        ("speed", "mph"), ("gusts", "mph"), ("daily_max", "mph"), ("weekly_change", "mph"), ("trend", None))}
    unavailable = sum(isinstance(metric, dict) and metric.get("status") in ("unavailable", "stale")
                      for section in (weather, wind, water_level, reservoir, water_conditions) for metric in section.values())
    return {"status": "success", "data": {
        "title": "Environmental Data", "lake_id": lake_id, "lake_name": lake.get("name"),
        "is_favorite": lakesService.favorite_value(lake),
        "is_watch_list": lakesService.watch_list_value(lake),
        "location": {"latitude": lat, "longitude": lon}, "timezone": timezone_name,
        "updated_at": now.isoformat(), "updated_at_local": local_now.isoformat(),
        "weather": weather, "wind": wind, "water_level": water_level,
        "reservoir": reservoir, "water_conditions": water_conditions, "astronomical": astronomy,
        "availability": "partial" if unavailable else "complete", "unavailable_or_stale_count": unavailable,
        "provider_errors": errors,
        "sources": {"weather": lakeWeatherService.FORECAST_URL, "usgs": water.USGS,
                    "usgs_station": results["usgs"].get("station_id"), "usace_requested": water.REPORTING,
                    "usace_api": water.CDA, "usace_project": results["usace"].get("location"),
                    "usace_office": results["usace"].get("office"),
                    "usace_note": "Requested reporting URL returns 404; documented CDA is used as the USACE fallback.",
                    "astronomy": "Calculated locally with PyEphem"},
        "note": "Weather is modeled; water readings may be provisional. Missing values are null, never assumed zero. No database records are changed.",
    }}
