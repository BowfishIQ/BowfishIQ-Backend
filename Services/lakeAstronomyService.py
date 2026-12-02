"""Local PyEphem solar/lunar calculations for the lake's local civil date."""

from datetime import datetime, time, timedelta, timezone
from math import degrees
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException


def calculate(latitude, longitude, now, timezone_name):
    # Lazy import keeps dependency installation isolated from existing endpoints.
    try:
        import ephem
    except ImportError:
        raise HTTPException(503, "Environmental astronomy requires ephem; install the updated requirements.txt") from None
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        raise HTTPException(503, "Astronomical local times require timezone data; install the updated requirements.txt") from None
    local_date = now.astimezone(zone).date()
    midnight = datetime.combine(local_date, time.min, zone).astimezone(timezone.utc)
    end = datetime.combine(local_date + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    observer = ephem.Observer()
    observer.lat, observer.lon = str(latitude), str(longitude)
    observer.elevation, observer.pressure = 0, 0
    observer.date = now.astimezone(timezone.utc).replace(tzinfo=None)
    moon, sun = ephem.Moon(observer), ephem.Sun(observer)
    phase_angle = (degrees(ephem.Ecliptic(moon).lon) - degrees(ephem.Ecliptic(sun).lon)) % 360
    names = ("New Moon", "Waxing Crescent", "First Quarter", "Waxing Gibbous", "Full Moon",
             "Waning Gibbous", "Last Quarter", "Waning Crescent")

    def event(body, rising, horizon, use_center=True):
        observer.horizon = horizon
        observer.date = midnight.replace(tzinfo=None)
        try:
            value = (observer.next_rising if rising else observer.next_setting)(body, use_center=use_center)
            utc = value.datetime().replace(tzinfo=timezone.utc)
            if not midnight <= utc < end:
                return {"value": None, "display": "Not Available", "reason": "No event on this local calendar date"}
            local = utc.astimezone(zone)
            return {"value": local.isoformat(), "display": local.strftime("%I:%M %p").lstrip("0"), "reason": None}
        except (ephem.AlwaysUpError, ephem.NeverUpError):
            return {"value": None, "display": "Not Available", "reason": "Body does not cross this horizon on this date"}

    # Topocentric center altitudes: standard -0.8333° solar apparent horizon,
    # -6° civil twilight and -0.5667° lunar apparent center horizon.
    result = {
        "moon_phase": names[int((phase_angle + 22.5) // 45) % 8],
        "illumination_percent": round(float(moon.phase), 2),
        "moonrise": event(ephem.Moon(), True, "-0:34", use_center=False),
        "moonset": event(ephem.Moon(), False, "-0:34", use_center=False),
        "sunrise": event(ephem.Sun(), True, "-0:50"),
        "sunset": event(ephem.Sun(), False, "-0:50"),
        "civil_dawn": event(ephem.Sun(), True, "-6"),
        "civil_dusk": event(ephem.Sun(), False, "-6"),
        "date": local_date.isoformat(), "timezone": timezone_name,
        "calculated_at": now.isoformat(), "source": "Local PyEphem 4.2.1 calculations",
        "note": "Standard sea-level horizons; local terrain and actual atmospheric refraction may shift observed event times.",
    }
    return result
