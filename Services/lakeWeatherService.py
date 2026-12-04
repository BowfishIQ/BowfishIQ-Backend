"""Read-only live weather display data from Open-Meteo for lakes._id."""

from datetime import datetime, timezone
from math import isfinite

from bson import ObjectId
from fastapi import HTTPException
import requests
from pymongo.errors import PyMongoError

from Services import lakesService


FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CURRENT_FIELDS = (
    "temperature_2m", "relative_humidity_2m", "apparent_temperature", "is_day",
    "precipitation", "rain", "weather_code", "cloud_cover", "surface_pressure",
    "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m",
)
HOURLY_FIELDS = (
    "temperature_2m", "relative_humidity_2m", "precipitation_probability", "precipitation",
    "weather_code", "surface_pressure", "wind_speed_10m", "wind_gusts_10m", "wind_direction_10m", "is_day",
)
DAILY_FIELDS = (
    "weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max",
    "precipitation_sum", "wind_speed_10m_max", "wind_gusts_10m_max", "wind_direction_10m_dominant",
)
WMO = {
    0: ("Clear sky", "clear"), 1: ("Mainly clear", "mainly-clear"),
    2: ("Partly cloudy", "partly-cloudy"), 3: ("Overcast", "cloudy"),
    45: ("Fog", "fog"), 48: ("Depositing rime fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Moderate drizzle", "drizzle"), 55: ("Dense drizzle", "drizzle"),
    56: ("Light freezing drizzle", "freezing-drizzle"), 57: ("Dense freezing drizzle", "freezing-drizzle"),
    61: ("Slight rain", "rain"), 63: ("Moderate rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Light freezing rain", "freezing-rain"), 67: ("Heavy freezing rain", "freezing-rain"),
    71: ("Slight snow", "snow"), 73: ("Moderate snow", "snow"), 75: ("Heavy snow", "snow"),
    77: ("Snow grains", "snow"), 80: ("Slight rain showers", "rain-showers"),
    81: ("Moderate rain showers", "rain-showers"), 82: ("Violent rain showers", "rain-showers"),
    85: ("Slight snow showers", "snow-showers"), 86: ("Heavy snow showers", "snow-showers"),
    95: ("Thunderstorm", "thunderstorm"), 96: ("Thunderstorm with slight hail", "thunderstorm-hail"),
    99: ("Thunderstorm with heavy hail", "thunderstorm-hail"),
}


def _number(value):
    try:
        result = float(value)
        return result if isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _direction(degrees):
    number = _number(degrees)
    if number is None:
        return None
    directions = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                  "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
    return directions[int((number % 360 + 11.25) // 22.5) % 16]


def _condition(code, is_day=None):
    numeric = _number(code)
    key = int(numeric) if numeric is not None and numeric.is_integer() else None
    description, icon = WMO.get(key, ("Unknown", "unknown"))
    if icon in ("clear", "mainly-clear", "partly-cloudy") and is_day in (0, 1):
        icon += "-day" if is_day == 1 else "-night"
    return {"weather_code": key, "description": description, "icon": icon}


def _array_value(section, key, index):
    values = section.get(key)
    return values[index] if isinstance(values, list) and index < len(values) else None


def _fetch(latitude, longitude):
    params = {
        "latitude": latitude, "longitude": longitude, "current": ",".join(CURRENT_FIELDS),
        "hourly": ",".join(HOURLY_FIELDS), "daily": ",".join(DAILY_FIELDS),
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
        "forecast_days": 7, "forecast_hours": 48, "timezone": "auto",
    }
    try:
        response = requests.get(FORECAST_URL, params=params, timeout=(5, 20), allow_redirects=False)
        if response.status_code == 429:
            raise HTTPException(503, "Weather provider rate limit reached; try again later")
        response.raise_for_status()
        if response.status_code != 200:
            raise HTTPException(502, "Weather provider returned an unexpected response")
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            raise HTTPException(502, "Weather provider returned an invalid forecast")
        return data
    except requests.Timeout:
        raise HTTPException(504, "Live weather request timed out") from None
    except requests.RequestException:
        raise HTTPException(502, "Unable to retrieve live weather") from None
    except ValueError:
        raise HTTPException(502, "Weather provider returned invalid JSON") from None


def _format(lake_id, lake, data):
    current, hourly, daily = (data.get(key) for key in ("current", "hourly", "daily"))
    if (not all(isinstance(section, dict) for section in (current, hourly, daily))
            or not isinstance(current.get("time"), str)
            or not isinstance(hourly.get("time"), list) or not hourly["time"]
            or not isinstance(daily.get("time"), list) or not daily["time"]
            or not isinstance(data.get("timezone"), str)):
        raise HTTPException(502, "Weather provider returned incomplete forecast sections")
    try:
        # Open-Meteo returns local ISO strings with timezone=auto. Keep them local
        # and return the provider's IANA timezone, rather than applying a fixed
        # UTC offset to future days that may cross a daylight-saving transition.
        local_now = datetime.fromisoformat(current["time"])
        now = {
            "time": current["time"], "interval_seconds": current.get("interval"),
            **_condition(current.get("weather_code"), current.get("is_day")),
            "is_day": bool(current["is_day"]) if current.get("is_day") in (0, 1) else None,
            "temperature_f": _number(current.get("temperature_2m")),
            "feels_like_f": _number(current.get("apparent_temperature")),
            "humidity_percent": _number(current.get("relative_humidity_2m")),
            "precipitation_in": _number(current.get("precipitation")), "rain_in": _number(current.get("rain")),
            "cloud_cover_percent": _number(current.get("cloud_cover")),
            "surface_pressure_hpa": _number(current.get("surface_pressure")),
            "wind_speed_mph": _number(current.get("wind_speed_10m")),
            "wind_direction_degrees": _number(current.get("wind_direction_10m")),
            "wind_direction": _direction(current.get("wind_direction_10m")),
            "wind_gusts_mph": _number(current.get("wind_gusts_10m")),
        }
        hours = []
        for index, time in enumerate(hourly["time"][:48]):
            parsed = datetime.fromisoformat(time)
            get = lambda key: _array_value(hourly, key, index)
            hours.append({
                "time": time, "time_label": parsed.strftime("%I %p").lstrip("0"),
                **_condition(get("weather_code"), get("is_day")),
                "is_day": bool(get("is_day")) if get("is_day") in (0, 1) else None,
                "temperature_f": _number(get("temperature_2m")),
                "humidity_percent": _number(get("relative_humidity_2m")),
                "precipitation_probability_percent": _number(get("precipitation_probability")),
                "precipitation_in": _number(get("precipitation")),
                "surface_pressure_hpa": _number(get("surface_pressure")),
                "wind_speed_mph": _number(get("wind_speed_10m")),
                "wind_gusts_mph": _number(get("wind_gusts_10m")),
                "wind_direction_degrees": _number(get("wind_direction_10m")),
                "wind_direction": _direction(get("wind_direction_10m")),
            })
        days = []
        for index, date in enumerate(daily["time"][:7]):
            parsed = datetime.fromisoformat(date)
            get = lambda key: _array_value(daily, key, index)
            days.append({
                "date": date, "day_label": "Today" if parsed.date() == local_now.date() else parsed.strftime("%a"),
                **_condition(get("weather_code")),
                "temperature_max_f": _number(get("temperature_2m_max")),
                "temperature_min_f": _number(get("temperature_2m_min")),
                "precipitation_probability_percent": _number(get("precipitation_probability_max")),
                "precipitation_sum_in": _number(get("precipitation_sum")),
                "wind_speed_max_mph": _number(get("wind_speed_10m_max")),
                "wind_gusts_max_mph": _number(get("wind_gusts_10m_max")),
                "wind_direction_degrees": _number(get("wind_direction_10m_dominant")),
                "wind_direction": _direction(get("wind_direction_10m_dominant")),
            })
    except (TypeError, ValueError):
        raise HTTPException(502, "Weather provider returned invalid forecast times") from None
    return {"status": "success", "data": {
        "title": "Live Weather", "lake_id": lake_id, "lake_name": lake.get("name"),
        "is_favorite": lakesService.favorite_value(lake),
        "is_watch_list": lakesService.watch_list_value(lake),
        "location": {"latitude": float(lake["latitude"]), "longitude": float(lake["longitude"])},
        "forecast_grid_location": {"latitude": _number(data.get("latitude")), "longitude": _number(data.get("longitude"))},
        "timezone": data["timezone"], "timezone_abbreviation": data.get("timezone_abbreviation"),
        "utc_offset_seconds": data.get("utc_offset_seconds"),
        "units": {"temperature": "°F", "wind_speed": "mph", "precipitation": "inch",
                  "pressure": "hPa", "humidity": "%", "cloud_cover": "%", "precipitation_probability": "%"},
        "now": now, "hourly": hours, "seven_day": days,
        "hourly_count": len(hours), "daily_count": len(days),
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "source": {"name": "Open-Meteo", "url": FORECAST_URL, "attribution": "Weather data by Open-Meteo.com"},
        "note": "Current weather and forecasts are model-based estimates for the forecast grid, not measurements at the boat. Times use the lake's forecast timezone. No weather data is saved.",
    }}


def get_live_weather(lake_id):
    if not ObjectId.is_valid(lake_id):
        raise HTTPException(422, "lake_id must be a lakes._id ObjectId")
    lake_id = str(ObjectId(lake_id))
    try:
        lake = lakesService.lake_collection.find_one({
            "_id": {"$in": [ObjectId(lake_id), lake_id]}, **lakesService._active_lake_filter(),
        }, {"name": 1, "latitude": 1, "longitude": 1, "is_favorite": 1, "is_watch_list": 1})
    except PyMongoError:
        raise HTTPException(503, "Unable to load lake coordinates") from None
    if not lake:
        raise HTTPException(404, "Lake not found")
    lat, lon = _number(lake.get("latitude")), _number(lake.get("longitude"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "Save valid latitude and longitude on this lake before requesting live weather")
    return _format(lake_id, lake, _fetch(lat, lon))
