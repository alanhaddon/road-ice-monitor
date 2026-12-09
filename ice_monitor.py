#!/usr/bin/env python3
"""
Road Ice Monitor for the Raspberry Pi.

Every 5 minutes:
  1. photographs the La Crosse console with the webcam and reads temperature,
     humidity and pressure (console_reader.py)
  2. adds a row to data/readings.csv, with your road/precip notes (road_note.py)
  3. runs the ice model and lights one LED:
        GREEN  = safe
        YELLOW = medium chance the road turns slippery within 60 minutes
        RED    = high chance
     Slow green blink = warming up (needs about 3 hours of readings).
     All three blinking = the camera/OCR has failed several times in a row.

    python3 ice_monitor.py                 # run forever (the service does this)
    python3 ice_monitor.py --once          # one reading + forecast, then exit
    python3 ice_monitor.py --replay FILE --no-leds   # test with a saved log, no camera

Model choice: if you logged a road check within the last 24 hours it uses
ice_model.json (trained with road checks); otherwise ice_model_no_checks.json.
"""
import argparse, csv, os, sys, time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from features import build_index, features_at, parse_time   # noqa: E402
import predict_ice as P                                       # noqa: E402

DATA = os.path.join(HERE, "data")
LOG = os.path.join(DATA, "readings.csv")
NOTES = os.path.join(DATA, "notes.csv")
PRED = os.path.join(DATA, "forecasts.csv")
FIELDS = ["time", "air_temp_f", "humidity_pct", "dew_point_f", "pressure_inhg",
          "forecast_icon", "precip", "person_log"]
HISTORY_H = 13


# --------------------------------------------------------------- LEDs ---
class Lights:
    def __init__(self, pins, enabled=True):
        self.leds = {}
        if not enabled:
            return
        try:
            from gpiozero import LED
            self.leds = {name: LED(pin) for name, pin in pins.items()}
        except Exception as e:          # not on a Pi, or gpiozero missing
            print("(LEDs off:", e, ")")

    def show(self, color):
        """color: green / yellow / red / warmup / error"""
        for name, led in self.leds.items():
            if color == "warmup":
                led.blink(0.2, 2.8) if name == "green" else led.off()
            elif color == "error":
                led.blink(0.5, 0.5)
            else:
                led.on() if name == color else led.off()


# ------------------------------------------------------------ helpers ---
def icon_from(change_3h, air):
    """Same rule used to train the model (falling pressure -> storm icons)."""
    if change_3h <= -0.06:
        return "snow" if air <= 32 else "rain"
    if change_3h <= -0.02:
        return "cloudy"
    if change_3h < 0.02:
        return "partly_sunny"
    return "sunny"


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def append(path, fields, row):
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(row)


def notes_since(t0, t1):
    out = []
    for n in read_csv(NOTES):
        try:
            t = parse_time(n["time"])
        except (KeyError, ValueError):
            continue
        if t0 < t <= t1:
            out.append(n)
    return out


def recent_rows(rows, now, hours=HISTORY_H):
    keep = []
    for r in rows:
        try:
            if parse_time(r["time"]) >= now - timedelta(hours=hours):
                keep.append(r)
        except ValueError:
            pass
    return keep


def pressure_near(rows, t, tol_min=10):
    best = None
    for r in rows:
        try:
            dt = abs((parse_time(r["time"]) - t).total_seconds()) / 60
            p = float(r["pressure_inhg"])
        except (ValueError, KeyError):
            continue
        if dt <= tol_min and (best is None or dt < best[0]):
            best = (dt, p)
    return None if best is None else best[1]


# ----------------------------------------------------------- forecast ---
def forecast(rows, now, models, check_hours):
    """rows: recent readings (dicts). Returns (prob, color, model_name) or None."""
    has_precip_notes = any((r.get("precip") or "").strip() for r in rows) or \
        any(n["kind"] == "precip" for n in read_csv(NOTES))
    use = []
    for r in rows:
        r = dict(r)
        if not has_precip_notes:
            r.pop("precip", None)      # no notes at all: model falls back to humidity >= 95%
        use.append(r)
    idx = build_index(use)
    if not idx:
        return None
    latest = max(idx)
    x = features_at(idx, latest)
    if x is None:
        return None
    checked = any(n["kind"] == "road" for n in notes_since(now - timedelta(hours=check_hours), now)) \
        or any((r.get("person_log") or "").strip() for r in rows)
    name = "ice_model" if checked else "ice_model_no_checks"
    m = models[name]
    p = P.forecast(m, x)
    return p, P.level(m, p), name


def make_row(now, reading, rows, prev_icon):
    """Build a log row from a console reading plus notes since the last row."""
    row = {k: "" for k in FIELDS}
    row["time"] = now.strftime("%Y-%m-%d %H:%M")
    for k in ("air_temp_f", "humidity_pct", "dew_point_f", "pressure_inhg"):
        v = reading.get(k)
        row[k] = "" if v is None else (f"{v:.0f}" if k == "humidity_pct" else f"{v:.2f}" if k == "pressure_inhg" else f"{v:.1f}")
    # forecast icon: refreshed on the hour from the 3-hour pressure change
    icon = prev_icon
    p_now, p_3h = reading.get("pressure_inhg"), pressure_near(rows, now - timedelta(hours=3))
    if (now.minute < 5 or not icon) and p_now is not None and p_3h is not None and reading.get("air_temp_f") is not None:
        icon = icon_from(p_now - p_3h, reading["air_temp_f"])
    row["forecast_icon"] = icon or ""
    last_t = parse_time(rows[-1]["time"]) if rows else now - timedelta(minutes=5)
    for n in notes_since(last_t, now):
        if n["kind"] == "precip":
            row["precip"] = n["value"]
        elif n["kind"] == "road":
            row["person_log"] = n["value"]
    return row


# --------------------------------------------------------------- main ---
def main():
    ap = argparse.ArgumentParser(description="Road Ice Monitor")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--no-leds", action="store_true")
    ap.add_argument("--replay", metavar="CSV", help="test without a camera: step through a saved log")
    a = ap.parse_args()

    import json
    cfg = json.load(open(os.path.join(HERE, "config.json")))
    os.makedirs(DATA, exist_ok=True)
    models = {n: P.load_model(os.path.join(HERE, n + ".json")) for n in ("ice_model", "ice_model_no_checks")}
    lights = Lights(cfg["leds"], enabled=not a.no_leds)
    step = timedelta(minutes=cfg.get("interval_minutes", 5))

    if a.replay:                                     # ------- test mode
        src = read_csv(a.replay)
        rows, counts, out = [], {}, []
        for r in src:
            now = parse_time(r["time"])
            rows.append({k: r.get(k, "") for k in FIELDS})
            rows = recent_rows(rows, now)
            res = forecast(rows, now, models, cfg.get("road_check_valid_hours", 24))
            color = res[1] if res else "warmup"
            counts[color] = counts.get(color, 0) + 1
            out.append((r["time"], color, "" if not res else f"{res[0]:.3f}", r.get("slippery", "")))
        with open(os.path.join(DATA, "replay_forecasts.csv"), "w", newline="") as f:
            w = csv.writer(f); w.writerow(["time", "light", "prob", "slippery_truth"]); w.writerows(out)
        total = sum(counts.values())
        print(f"Replayed {total:,} readings: " + ", ".join(f"{k} {100 * v / total:.1f}%" for k, v in sorted(counts.items())))
        print("Details: data/replay_forecasts.csv")
        return

    from console_reader import read_console           # ------- live mode
    fails, last_reading, prev_icon = 0, None, ""
    lights.show("warmup")
    cfg_path = os.path.join(HERE, "config.json")
    cfg_mtime = os.path.getmtime(cfg_path)
    flag = os.path.join(DATA, "needs_calibration")
    while True:
        if os.path.getmtime(cfg_path) != cfg_mtime:   # new boxes from calibrate.py / git pull
            try:
                cfg = json.load(open(cfg_path)); cfg_mtime = os.path.getmtime(cfg_path)
                print("config.json changed: reloaded", flush=True)
            except Exception as e:
                print("config.json changed but can't be read yet:", e, flush=True)
        now = datetime.now().replace(second=0, microsecond=0)
        now -= timedelta(minutes=now.minute % 5)
        try:
            reading = read_console(cfg, last=last_reading)
        except Exception as e:
            print(now, "camera/OCR error:", e)
            reading = {}
        good = reading.get("air_temp_f") is not None and reading.get("humidity_pct") is not None
        fails = 0 if good else fails + 1
        if fails == 3:                                 # ask calibrate.py (timer) to fix the boxes
            with open(flag, "w") as f:
                f.write(f"{now:%Y-%m-%d %H:%M} reading failed 3 times: {reading.get('raw')}\n")
        if fails == 3:                                 # ask calibrate.py (timer) to fix the boxes
            open(flag, "w").write(f"{now:%Y-%m-%d %H:%M} reading failed 3 times: {reading.get('raw')}\n")
        rows = recent_rows(read_csv(LOG), now)
        if good:
            last_reading = reading
            row = make_row(now, reading, rows, prev_icon)
            prev_icon = row["forecast_icon"]
            append(LOG, FIELDS, row)
            rows.append(row)
        res = forecast(rows, now, models, cfg.get("road_check_valid_hours", 24))
        if fails >= 3:
            color = "error"
        else:
            color = res[1] if res else "warmup"
        lights.show(color)
        msg = f"{now:%Y-%m-%d %H:%M}  " + (f"{res[0]:.0%} chance slippery within 60 min -> {color.upper()} ({res[2]})"
                                           if res else f"{color} ({len(rows)} readings in last {HISTORY_H} h)")
        print(msg, flush=True)
        append(PRED, ["time", "light", "prob", "model", "air_temp_f", "humidity_pct", "pressure_inhg"],
               {"time": f"{now:%Y-%m-%d %H:%M}", "light": color, "prob": "" if not res else f"{res[0]:.3f}",
                "model": "" if not res else res[2], "air_temp_f": reading.get("air_temp_f", ""),
                "humidity_pct": reading.get("humidity_pct", ""), "pressure_inhg": reading.get("pressure_inhg", "")})
        if a.once:
            return
        nxt = now + step
        time.sleep(max(5, (nxt - datetime.now()).total_seconds()))


if __name__ == "__main__":
    main()
