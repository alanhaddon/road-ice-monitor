#!/usr/bin/env python3
"""
Add a note the model uses. Two kinds:

  Road check (what you see on the road; best at about 7 AM, 6 PM and 10 PM):
      python3 road_note.py road dry|wet|frost|ice|snow

  Precipitation (when something starts or stops falling, fog included):
      python3 road_note.py precip snow|rain|freezing_rain|freezing_drizzle|freezing_fog|none

Notes go in data/notes.csv and are picked up at the next 5-minute reading.
"""
import csv, os, sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
NOTES = os.path.join(HERE, "data", "notes.csv")
ROAD = ("dry", "wet", "frost", "ice", "snow")
PRECIP = ("none", "snow", "rain", "freezing_rain", "freezing_drizzle", "freezing_fog")


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("road", "precip"):
        sys.exit(__doc__)
    kind, value = sys.argv[1], sys.argv[2].lower()
    allowed = ROAD if kind == "road" else PRECIP
    if value not in allowed:
        sys.exit(f"{kind} must be one of: {', '.join(allowed)}")
    os.makedirs(os.path.dirname(NOTES), exist_ok=True)
    new = not os.path.exists(NOTES)
    with open(NOTES, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "kind", "value"])
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M"), kind, value])
    print(f"Noted {kind} = {value}")


if __name__ == "__main__":
    main()
