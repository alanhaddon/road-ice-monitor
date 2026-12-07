"""
Shared feature code for the Road Ice Detector.
Used by BOTH train_model.py (laptop/cloud) and predict_ice.py (Pi), so the
model always sees inputs computed exactly the same way. Standard library only.

Inputs come from two places:
  * the La Crosse console, every 5 minutes: air_temp_f, humidity_pct, dew_point_f
  * your notes (optional columns in the same log):
      person_log  what you saw on the road at a check: dry, wet, frost, ice, snow
      precip      what is falling when you notice it changes: none, snow, rain,
                  freezing_rain, freezing_drizzle, freezing_fog (leave blank otherwise; the last value carries forward)
    If there is no precip column at all, humidity of 95% or more is used as a
    stand-in for "precipitation falling".
  * also from the console (optional but recommended):
      pressure_inhg  barometric pressure
      forecast_icon  sunny, partly_sunny, cloudy, rain, snow
    If missing, neutral values are used (29.92 inHg, no change, icon unknown),
    and the model loses its best early-storm signal.
"""
import math
from collections import deque
from datetime import datetime, timedelta

FEATURES = [
    # console
    "air_temp_f", "humidity_pct", "dew_point_f", "dew_spread_f",
    "air_change_1h", "air_change_3h", "dew_change_1h", "humidity_change_1h",
    "air_min_3h", "air_max_3h", "hour_sin", "hour_cos",
    # road memory
    "last_check_slippery", "last_check_state", "hours_since_check",
    "hours_since_precip", "refreeze_setup", "share_above_32_12h",
    # console pressure and forecast
    "pressure_inhg", "pressure_change_3h", "pressure_change_6h", "forecast_icon",
]
TIME_FMT = "%Y-%m-%d %H:%M"
ROAD_CODE = {"dry": 0, "wet": 1, "frost": 2, "snow": 3, "ice": 4}
SLIPPERY = ("frost", "snow", "ice")
CAP_CHECK_H, CAP_PRECIP_H = 48.0, 72.0
ICON_CODE = {"sunny": 0, "partly_sunny": 1, "cloudy": 2, "rain": 3, "snow": 4}
NEUTRAL_PRESSURE = 29.92


def parse_time(s):
    return datetime.strptime(s.strip()[:16], TIME_FMT)


def build_index(rows):
    """rows: dicts from the log. Returns {datetime: dict} with console readings
    plus carried-forward road memory, keyed to the minute, in time order."""
    parsed = []
    has_precip_col = False
    for r in rows:
        try:
            t = r["time"] if isinstance(r["time"], datetime) else parse_time(r["time"])
            air, rh, dew = float(r["air_temp_f"]), float(r["humidity_pct"]), float(r["dew_point_f"])
        except (ValueError, KeyError, TypeError):
            continue  # skip bad or missing readings (e.g. a failed webcam read)
        if "precip" in r:
            has_precip_col = True
        try:
            pres = float(r.get("pressure_inhg") or "nan")
        except ValueError:
            pres = float("nan")
        parsed.append((t, air, rh, dew, (r.get("person_log") or "").strip().lower(),
                       (r.get("precip") or "").strip().lower(), pres,
                       (r.get("forecast_icon") or "").strip().lower()))
    parsed.sort(key=lambda x: x[0])

    idx = {}
    last_t = None
    check_slip, check_code, since_check = 0.0, 0.0, CAP_CHECK_H
    precip_now, since_precip = "none", CAP_PRECIP_H
    window = deque()          # (time, air) over the last 12 hours
    pres_last, icon_last = NEUTRAL_PRESSURE, -1.0
    for t, air, rh, dew, plog, prc, pres, icon in parsed:
        if pres == pres:          # not NaN
            pres_last = pres
        if icon in ICON_CODE:
            icon_last = float(ICON_CODE[icon])
        gap_h = 0.0 if last_t is None else (t - last_t).total_seconds() / 3600
        last_t = t
        since_check = min(CAP_CHECK_H, since_check + gap_h)
        since_precip = min(CAP_PRECIP_H, since_precip + gap_h)
        if plog in ROAD_CODE:
            check_slip, check_code, since_check = float(plog in SLIPPERY), float(ROAD_CODE[plog]), 0.0
        if has_precip_col:
            if prc:
                precip_now = prc
            falling = precip_now != "none"
        else:
            falling = rh >= 95
        if falling:
            since_precip = 0.0
        window.append((t, air))
        while window and window[0][0] <= t - timedelta(hours=12):
            window.popleft()
        max12 = max(a for _, a in window)
        share_above = sum(1 for _, a in window if a > 32) / len(window)
        idx[t] = {
            "air": air, "rh": rh, "dew": dew, "pres": pres_last, "icon": icon_last,
            "mem": [check_slip, check_code, since_check, since_precip,
                    1.0 if (max12 > 32 and air <= 32) else 0.0, share_above],
        }
    return idx


def _near(idx, t, tol_min=10):
    """Reading at time t, or the closest one within +/- tol_min minutes."""
    if t in idx:
        return idx[t]
    for k in range(5, tol_min + 1, 5):
        for c in (t - timedelta(minutes=k), t + timedelta(minutes=k)):
            if c in idx:
                return idx[c]
    return None


def features_at(idx, t):
    """Feature list for time t, or None if there isn't enough history (needs ~3 hours)."""
    now = idx.get(t)
    h1 = _near(idx, t - timedelta(hours=1))
    h3 = _near(idx, t - timedelta(hours=3))
    h6 = _near(idx, t - timedelta(hours=6)) or h3
    if now is None or h1 is None or h3 is None:
        return None
    air, rh, dew = now["air"], now["rh"], now["dew"]
    window = [idx[k]["air"] for k in (t - timedelta(minutes=5 * i) for i in range(37)) if k in idx]
    if len(window) < 24:  # need most of the last 3 hours
        return None
    hour = t.hour + t.minute / 60.0
    return [
        air, rh, dew, air - dew,
        air - h1["air"], air - h3["air"], dew - h1["dew"], rh - h1["rh"],
        min(window), max(window),
        math.sin(2 * math.pi * hour / 24), math.cos(2 * math.pi * hour / 24),
    ] + now["mem"] + [
        now["pres"], now["pres"] - h3["pres"], now["pres"] - h6["pres"], now["icon"],
    ]
