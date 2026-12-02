"""USGS OGC and USACE CDA adapters. No fabricated gauges, pool levels or zeros.

Optional existing gauge_data can be a USGS site number, or a JSON string:
{"usgs": "USGS-06922440", "usace": {"office": "NWK", "location": "...",
"series": {"elevation": "...", "inflow": "...", "outflow": "..."}}}.
Explicit series bindings take priority when multiple provider variants exist.
"""

from datetime import datetime, timedelta, timezone
import json
from math import asin, cos, radians, sin, sqrt
import re
from urllib.parse import quote, urlparse

import requests

from Services.lakeWeatherService import _number


USGS = "https://api.waterdata.usgs.gov/ogcapi/v0/collections"
REPORTING = "https://water.usace.army.mil/cda/reporting"
CDA = "https://cwms-data.usace.army.mil/cwms-data"


class Unavailable(Exception):
    pass


def get_json(url, params=None, cda=False):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc not in (
        "api.waterdata.usgs.gov", "water.usace.army.mil", "cwms-data.usace.army.mil",
    ):
        raise Unavailable("Untrusted data URL")
    try:
        response = requests.get(url, params=params, headers={"Accept": "application/json;version=2" if cda else "application/json"}, timeout=(5, 15))
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, (dict, list)):
            raise Unavailable("Invalid provider payload")
        return data
    except (requests.RequestException, ValueError):
        raise Unavailable("Provider request failed or has no data") from None


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).split("[", 1)[0].replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def measure(value=None, unit=None, source=None, observed_at=None, reason=None, **extra):
    return {"value": value, "unit": unit, "source": source, "observed_at": observed_at,
            "status": "unavailable" if value is None else "available", "reason": (reason or "No usable provider value") if value is None else None, **extra}


def distance(lat, lon, other_lat, other_lon):
    a = sin(radians(other_lat-lat)/2)**2 + cos(radians(lat))*cos(radians(other_lat))*sin(radians(other_lon-lon)/2)**2
    return 12742 * asin(min(1, sqrt(a)))


def bindings(lake):
    raw = lake.get("gauge_data") or ""
    if isinstance(raw, str) and raw.lstrip().startswith("{"):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    match = re.fullmatch(r"(?:USGS-)?(\d{8,15})", str(raw).strip())
    if match:
        return {"usgs": "USGS-" + match[1]}
    return {}


def _tokens(name):
    return {token for token in re.findall(r"[a-z0-9]+", str(name).lower())
            if token not in ("lake", "reservoir", "res", "dam", "and", "the", "s")}


def _pages(url, params, maximum_pages=3):
    result = []
    for _ in range(maximum_pages):
        data = get_json(url, params)
        if not isinstance(data, dict):
            raise Unavailable("USGS returned an invalid feature collection")
        result.extend(data.get("features", []))
        next_url = next((link.get("href") for link in data.get("links", []) if link.get("rel") == "next"), None)
        if not next_url:
            return result
        if urlparse(next_url).netloc != "api.waterdata.usgs.gov":
            raise Unavailable("Untrusted USGS continuation URL")
        url, params = next_url, None
    # An incomplete series could produce an incorrect daily/weekly change.
    raise Unavailable("Provider pagination limit reached; incomplete series excluded")


def _usgs_site(lake):
    configured = bindings(lake).get("usgs")
    if isinstance(configured, str) and re.fullmatch(r"(?:USGS-)?\d{8,15}", configured):
        site_id = configured if configured.startswith("USGS-") else "USGS-" + configured
        record = get_json(f"{USGS}/monitoring-locations/items/{site_id}", {"f": "json"})
        return record if record.get("id") == site_id or record.get("properties", {}).get("id") == site_id else None
    lat, lon = lake["latitude"], lake["longitude"]
    delta_lon = min(180, 0.23/max(0.1, cos(radians(lat))))
    records = _pages(f"{USGS}/monitoring-locations/items", {
        "bbox": f"{max(-180,lon-delta_lon)},{max(-90,lat-.23)},{min(180,lon+delta_lon)},{min(90,lat+.23)}",
        "agency_code": "USGS", "site_type_code": "LK", "limit": 1000, "f": "json",
    })
    tokens = _tokens(lake.get("name"))
    candidates = []
    for row in records:
        props = row.get("properties", {})
        coords = row.get("geometry", {}).get("coordinates", [])
        if len(coords) < 2 or not tokens or not tokens.issubset(_tokens(props.get("monitoring_location_name"))):
            continue
        km = distance(lat, lon, float(coords[1]), float(coords[0]))
        if km <= 25:
            candidates.append((km, row))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _convert(value, unit, target):
    number = _number(value)
    if number is None:
        return None
    normalized = str(unit).strip().lower()
    if target == "°F":
        if normalized in ("deg c", "degc", "c", "°c"):
            return number * 9/5 + 32
        return number if normalized in ("deg f", "degf", "f", "°f") else None
    if target == "ft":
        return number if normalized in ("ft", "foot", "feet") else number * 3.280839895 if normalized in ("m", "meter", "metre") else None
    if target == "cfs":
        return number if normalized in ("ft^3/s", "ft3/s", "cfs") else number * 35.31466672 if normalized in ("m^3/s", "m3/s", "cms") else None
    if target == "ac-ft":
        return number if normalized in ("ac-ft", "acre-ft", "acre-feet") else number / 1233.48184 if normalized in ("m3", "m^3") else None
    if target == "inch":
        return number if normalized in ("in", "inch", "inches") else number / 25.4 if normalized == "mm" else None
    return None


def _series_points(features, unit):
    result = []
    for row in features:
        props = row.get("properties", row)
        at = timestamp(props.get("time"))
        value = _convert(props.get("value"), props.get("unit_of_measure"), unit)
        if at and value is not None and props.get("qualifier") not in ("Ice", "Eqp", "Dis"):
            result.append((at, value))
    return sorted(result)


def observation(points, unit, now, source, **extra):
    eligible = [(at, value) for at, value in points if at <= now]
    if not eligible:
        return measure(unit=unit, source=source, reason="No compatible observations", **extra)
    at, value = eligible[-1]
    age = (now - at).total_seconds()/3600
    result = measure(value, unit, source, at.isoformat(), age_hours=round(age, 2), **extra)
    if age > 6:
        result.update(status="stale", reason="Latest observation is older than 6 hours")
    return result


def change(points, days, unit, now, source):
    eligible = [(at, value) for at, value in points if at <= now]
    if not eligible:
        return measure(unit=unit, source=source, reason="Historical series unavailable")
    at, value = eligible[-1]
    target = at - timedelta(days=days)
    old = min(eligible, key=lambda point: abs((point[0]-target).total_seconds()))
    if abs((old[0]-target).total_seconds()) > 3*3600 or old[0] == at:
        return measure(unit=unit, source=source, reason="No observation within 3 hours of the comparison time")
    result = measure(value-old[1], unit, source, at.isoformat(), compared_at=old[0].isoformat())
    if (now-at).total_seconds() > 6*3600:
        result.update(status="stale", reason="Most recent comparison observation is older than 6 hours")
    return result


def usgs(lake, now):
    site = _usgs_site(lake)
    if not site:
        raise Unavailable("No explicitly configured or name-matched USGS lake gauge within 25 km")
    site_id = site.get("properties", {}).get("id") or site["id"]
    latest = _pages(f"{USGS}/latest-continuous/items", {"monitoring_location_id": site_id, "limit": 1000, "f": "json"})
    codes = {"temperature": ("00010", "°F"), "flow": ("00060", "cfs"),
             "elevation_navd88": ("62615", "ft"), "elevation_ngvd29": ("62614", "ft"), "gauge_height": ("00065", "ft")}
    result = {"station_id": site_id, "station_name": site.get("properties", {}).get("monitoring_location_name"), "series": {}}
    for key, (code, unit) in codes.items():
        candidates = [row for row in latest if row.get("properties", {}).get("parameter_code") == code]
        if not candidates:
            continue
        # A gauge can have multiple sensors. Do not combine unlike sensor series.
        chosen = max(candidates, key=lambda row: str(row["properties"].get("time", "")))
        series_id = chosen["properties"]["time_series_id"]
        try:
            data = _pages(f"{USGS}/continuous/items", {"time_series_id": series_id,
                "datetime": f'{(now-timedelta(days=8)).isoformat()}/{now.isoformat()}', "sortby": "time", "limit": 10000, "f": "json"})
        except Unavailable:
            data = [chosen]
        points = _series_points(data, unit)
        source = f"USGS {site_id}; time series {series_id}"
        datum = "NAVD88" if key.endswith("navd88") else "NGVD29" if key.endswith("ngvd29") else "Gauge zero (not sea-level elevation)" if key == "gauge_height" else None
        current = observation(points, unit, now, source, datum=datum)
        current["approval_status"] = chosen["properties"].get("approval_status")
        result["series"][key] = {"current": current,
                                    "daily_change": change(points, 1, unit, now, source),
                                    "weekly_change": change(points, 7, unit, now, source), "points": points}
    return result


def _cda_location(lake):
    configured = bindings(lake).get("usace")
    if isinstance(configured, dict) and configured.get("office") and configured.get("location"):
        return {"name": configured["location"], "office": configured["office"], "configured": configured}
    name = " ".join(sorted(_tokens(lake.get("name"))))
    if not name:
        return None
    records = get_json(f"{CDA}/catalog/LOCATIONS", {"search-text": name, "page-size": 50, "include-aliases": "true"})
    if not isinstance(records, dict):
        raise Unavailable("Invalid USACE location catalog")
    candidates = []
    for row in records.get("entries", [])[:5]:
        office, location = row.get("office"), row.get("name")
        if not office or not location or row.get("active") is False:
            continue
        try:
            details = get_json(f"{CDA}/locations/{quote(location, safe='')}", {"office": office})
        except Unavailable:
            continue
        lat, lon = _number(details.get("latitude")), _number(details.get("longitude"))
        names = " ".join(str(details.get(key) or "") for key in ("name", "long-name", "public-name", "description"))
        if lat is None or lon is None or not _tokens(lake.get("name")).issubset(_tokens(names)):
            continue
        km = distance(lake["latitude"], lake["longitude"], lat, lon)
        if km <= 25:
            candidates.append((km, {"name": location, "office": office, "configured": {}}))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def usace(lake, now):
    # The requested reporting URL currently returns 404. Use its provider's
    # documented public CDA instead; never interpret a reporting error as zero.
    location = _cda_location(lake)
    if not location:
        raise Unavailable("No configured or exact-name-and-distance-matched USACE project")
    name, office = location["name"], location["office"]
    configured = location["configured"]
    catalog = get_json(f"{CDA}/catalog/TIMESERIES", {"office": office,
                       "like": f"^{re.escape(name)}\\.", "page-size": 1000, "exclude-empty": "true"})
    if not isinstance(catalog, dict):
        raise Unavailable("Invalid USACE time-series catalog")
    series = {}
    specifications = {"elevation": (("elev",), "ft"), "inflow": (("flow-in", "flow-inflow"), "cfs"),
                      "outflow": (("flow-out", "flow-outflow"), "cfs"),
                      "conservation_storage": (("stor-conservation", "stor-conserv"), "ac-ft"),
                      "flood_storage": (("stor-flood",), "ac-ft"), "precipitation": (("precip",), "inch")}
    for key, (parameters, unit) in specifications.items():
        ids = [row.get("name", "") for row in catalog.get("entries", []) if
               len(row.get("name", "").split(".")) >= 6 and row["name"].split(".")[1].lower() in parameters
               and row["name"].split(".")[2].lower() in ("inst", "total")
               and not any(word in row["name"].lower() for word in ("forecast", "fcst", "rulecurve"))]
        series_id = (configured.get("series") or {}).get(key)
        if not series_id:
            # Multiple variants cannot be safely chosen lexicographically.
            series_id = ids[0] if len(ids) == 1 else None
        if not series_id:
            continue
        try:
            data = get_json(f"{CDA}/timeseries", {"office": office, "name": series_id, "unit": unit,
                "begin": (now-timedelta(days=8)).isoformat(), "end": now.isoformat(), "page-size": 20000, "format": "json"}, cda=True)
            points = sorted((datetime.fromtimestamp(row[0]/1000, timezone.utc), value)
                            for row in data.get("values", []) if len(row) >= 2
                            and (value := _convert(row[1], data.get("units"), unit)) is not None)
            source = f"USACE {office}/{series_id}"
            series[key] = {"current": observation(points, unit, now, source, datum="USACE native project datum" if key == "elevation" else None),
                           "daily_change": change(points, 1, unit, now, source), "weekly_change": change(points, 7, unit, now, source)}
        except (Unavailable, TypeError, ValueError):
            continue
    levels = {}
    try:
        data = get_json(f"{CDA}/levels", {"office": office, "name": name + ".Elev.*", "unit": "ft", "format": "json", "page-size": 1000})
        rows = data if isinstance(data, list) else data.get("location-levels", data.get("levels", []))
        for key, suffixes in {"normal_pool": ("top of conservation", "normal pool"), "flood_pool": ("top of flood", "flood pool")}.items():
            candidates = [row for row in rows if
                (not timestamp(row.get("level-date")) or timestamp(row["level-date"]) <= now)
                and (not timestamp(row.get("expiration-date")) or timestamp(row["expiration-date"]) > now)
                and any(str(row.get("location-level-id", "")).lower().endswith(suffix) for suffix in suffixes)]
            if len(candidates) == 1:
                row = candidates[0]
                value = _convert(row.get("constant-value"), row.get("level-units-id"), "ft")
                if value is not None:
                    levels[key] = measure(value, "ft", f"USACE {office}/{row['location-level-id']}", row.get("level-date"), datum="USACE native project datum")
    except (Unavailable, TypeError, ValueError):
        pass
    return {"location": name, "office": office, "series": series, "levels": levels,
            "data_reason": None if series or levels else "Project matched, but no compatible unambiguous measured series or constant pool levels were returned",
            "requested_url": REPORTING, "api_url": CDA,
            "note": "The requested reporting URL returned 404 during implementation; using documented CDA. Ambiguous series and seasonal pool levels are not guessed."}
