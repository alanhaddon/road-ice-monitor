#!/usr/bin/env python3
"""
Ice forecast on the Raspberry Pi. Plain Python 3, no installs needed.

It reads your readings log (a CSV with columns: time, air_temp_f,
humidity_pct, dew_point_f, one row every 5 minutes, plus two optional note
columns: person_log = what you saw at a road check (dry, wet, frost, ice, snow)
and precip = what started or stopped falling (none, snow, rain, freezing_rain)),
computes the same
inputs used in training (features.py), runs the trained model
(ice_model.json), and prints the chance the road will be slippery
within the next 60 minutes.

    python3 predict_ice.py --log readings.csv            # forecast for the latest reading
    python3 predict_ice.py --log readings.csv --leds     # also light green/yellow/red LEDs
    python3 predict_ice.py --check ../synthetic/synthetic_3_winters.csv
                                                          # confirm the model loaded correctly

Run it every 5 minutes (for example from cron, right after the logger
adds a new row). Needs about 3 hours of readings before the first forecast.

LED pins (BCM numbering, change below if you wire differently):
green = GPIO17, yellow = GPIO27, red = GPIO22, each through a 220-330 ohm resistor.
"""
import argparse, csv, json, os, sys
from features import FEATURES, build_index, features_at, parse_time

HERE = os.path.dirname(os.path.abspath(__file__))
LED_PINS = {"green": 17, "yellow": 27, "red": 22}


def load_model(path=os.path.join(HERE, "ice_model.json")):
    with open(path) as f:
        m = json.load(f)
    if m["features"] != FEATURES:
        sys.exit("ice_model.json was trained with different features than features.py")
    return m


def tree_prob(tree, x):
    node = 0
    left, right = tree["left"], tree["right"]
    while left[node] != -1:
        node = left[node] if x[tree["feature"][node]] <= tree["threshold"][node] else right[node]
    return tree["prob"][node]


def forecast(model, x):
    trees = model["trees"]
    return sum(tree_prob(t, x) for t in trees) / len(trees)


def level(model, p):
    th = model["thresholds"]
    return "red" if p >= th["red"] else "yellow" if p >= th["yellow"] else "green"


def show_leds(color):
    try:
        from gpiozero import LED   # preinstalled on Raspberry Pi OS
    except ImportError:
        print("(gpiozero not available, skipping LEDs)")
        return
    leds = {name: LED(pin) for name, pin in LED_PINS.items()}
    for name, led in leds.items():
        led.on() if name == color else led.off()
    input("LED on. Press Enter to exit...") if sys.stdin.isatty() else None


def main():
    ap = argparse.ArgumentParser(description="Forecast road ice from console readings.")
    ap.add_argument("--log", help="readings CSV (time, air_temp_f, humidity_pct, dew_point_f)")
    ap.add_argument("--leds", action="store_true", help="light the warning LEDs")
    ap.add_argument("--check", metavar="DATA_CSV", help="compare against reference_predictions.csv")
    args = ap.parse_args()
    model = load_model()

    if args.check:
        idx = build_index(csv.DictReader(open(args.check)))
        worst = 0.0
        refs = list(csv.DictReader(open(os.path.join(HERE, "reference_predictions.csv"))))
        for r in refs:
            p = forecast(model, features_at(idx, parse_time(r["time"])))
            worst = max(worst, abs(p - float(r["prob"])))
        print(f"Checked {len(refs)} reference forecasts, largest difference {worst:.6f}")
        print("OK, the model loaded correctly." if worst < 1e-3 else "MISMATCH, re-copy ice_model.json")
        return

    if not args.log:
        ap.error("give --log readings.csv (or --check)")
    rows = list(csv.DictReader(open(args.log)))
    idx = build_index(rows)
    if not idx:
        sys.exit("No usable readings in the log yet.")
    latest = max(idx)
    x = features_at(idx, latest)
    if x is None:
        print(f"{latest:%Y-%m-%d %H:%M}  not enough history yet (needs about 3 hours of readings)")
        return
    p = forecast(model, x)
    color = level(model, p)
    print(f"{latest:%Y-%m-%d %H:%M}  chance slippery within 60 min: {p:.0%}  -> {color.upper()}")
    if args.leds:
        show_leds(color)


if __name__ == "__main__":
    main()
