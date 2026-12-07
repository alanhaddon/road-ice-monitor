# Road Ice Monitor: Raspberry Pi package

Every 5 minutes the Pi photographs the **La Crosse 308-1417** console with the **onn USB webcam**, reads outdoor temperature, humidity and pressure from the LCD, runs the ice model, and lights one LED:

| LED | Meaning |
|---|---|
| **Green** | Safe: low chance the road turns slippery in the next 60 minutes |
| **Yellow** | Medium chance (catches 99% of slippery times in testing) |
| **Red** | High chance (catches 96%; 80% of red warnings were right) |
| Slow green blink | Warming up: needs about 3 hours of readings first |
| All three blinking | Camera or number reading failed 3 times in a row |

The model was trained on 10 real Mosinee winters with a simulated road surface. Everything runs on the Pi with no internet.

## What's in the folder

| File | What it does |
|---|---|
| `ice_monitor.py` | The main program: photo, reading, forecast, LEDs, every 5 minutes |
| `console_reader.py` | Webcam photo + seven-segment OCR (`ssocr`) of the console digits |
| `segment_reader.py` | Built-in seven-segment reader, used when ssocr isn't available |
| `road_note.py` | Add road checks and precipitation notes |
| `ice_model.json` | Model used when you've logged a road check in the last 24 hours |
| `ice_model_no_checks.json` | Model used when you haven't |
| `features.py`, `predict_ice.py` | Model inputs and tree code (same code used in training) |
| `config.json` | Camera, crop boxes for each number, LED pins |
| `install.sh`, `ice-monitor.service` | Installer and auto-start service |
| `sample_jan2026.csv` | One month of real Mosinee weather for a self-test |
| `data/` | Your readings, notes and forecasts are saved here |

## 1. Wire the LEDs

Each LED: GPIO pin → 220–330 Ω resistor → LED long leg (+). LED short leg (−) → GND.

```
Pi pin 11 (GPIO17) ──[220Ω]──►|── GND   GREEN
Pi pin 13 (GPIO27) ──[220Ω]──►|── GND   YELLOW
Pi pin 15 (GPIO22) ──[220Ω]──►|── GND   RED
Pi pin 14 (GND)    ── breadboard ground rail
```

Using the Freenove T-cobbler, the pins are labelled GPIO17, GPIO27 and GPIO22. To use other pins, change `leds` in `config.json`.

## 2. Set up the webcam and console

- Plug the onn webcam into a USB port. It shows up as `/dev/video0` (check with `ls /dev/video*`).
- Mount the webcam **fixed**, square to the console, 15–30 cm away, so the LCD fills most of the picture. Tape or clamp both down. If either one moves, the crop boxes stop matching.
- Make sure there's steady light on the LCD with no glare. At night, put a small lamp or LED nearby that stays on. The console backlight usually times out.
- Set the console to **°F** and **inHg** (or set `"pressure_units": "hPa"` in config.json). Set the console's relative pressure to match the local altimeter setting (Stevens Point or Mosinee airport) so it matches the training data.

## 3. Install

On the Pi, download it from GitHub, then run:

```bash
git clone https://github.com/alanhaddon/road-ice-monitor.git
cd road-ice-monitor
bash install.sh
python3 ice_monitor.py --replay sample_jan2026.csv --no-leds
```

The self-test should print about: `green 42.4%, red 40.2%, warmup 0.8%, yellow 16.6%`.

## 4. Calibrate the number reading

```bash
python3 console_reader.py --snapshot
```

Open `data/snapshot.jpg` on the Pi (double-click it in the file manager). For each number, find the box around **just the digits**: x and y of the top-left corner, then width and height in pixels. Any image viewer that shows the cursor position works, as does GIMP. Put the boxes in `config.json`:

```json
"air_temp_f":   {"crop": [x, y, width, height], ...},
"humidity_pct": {"crop": [x, y, width, height], ...},
"pressure":     {"crop": [x, y, width, height], ...}
```

Then test:

```bash
python3 console_reader.py --test
```

It also saves `data/boxes.jpg` with your boxes drawn in red, so you can check where they sit. Compare the printed values with the console. If one is wrong, look at `data/debug_<name>.png`:
- Digits broken into pieces: lower `"threshold"` (try 40), or add `"dilation"` to `"commands"`.
- Segments merging together: raise the threshold (try 60), or add `"erosion"`.
- Extra marks around the digits: tighten the crop box.
- If the console shows dark digits on a light background, the defaults are right. For light digits on a dark background, add `"invert"` to `"commands"`.

Repeat until all three numbers read correctly a few times in a row. Readings outside sensible ranges, or that jump too much in 5 minutes, are thrown out automatically.

**No ssocr?** If ssocr isn't installed, or you set `"ocr": "builtin"` in config.json, a built-in reader (`segment_reader.py`) is used instead. In that reader, set `"threshold"` (0–100) or `"invert": true` per reading, and `"slant"` (for example 0.18) if the auto-straightening of italic LCD digits picks wrong.

**Testing on a Windows PC first:** `pip install opencv-python`, then run the same `console_reader.py --snapshot` / `--test` commands with `python` instead of `python3`. Photos come from OpenCV (camera `"index"`: 0, 1, ... in config.json) and digits from the built-in reader. Crop boxes found on the PC only carry over if the camera and console stay in the same position.

## 5. Run it

```bash
python3 ice_monitor.py --once              # one reading + forecast to try it
sudo systemctl enable --now ice-monitor    # run all the time, and start on boot
journalctl -u ice-monitor -f               # watch what it's doing
```

## 6. Add notes. This matters for accuracy.

```bash
python3 road_note.py road dry          # what you see on the road: dry, wet, frost, ice, snow
python3 road_note.py precip snow       # when something starts: snow, rain, freezing_rain,
                                       #   freezing_drizzle, freezing_fog
python3 road_note.py precip none       # when it stops
```

- **Road checks at about 7 AM, 6 PM and 10 PM.** If you've logged one in the last 24 hours, the Pi uses the more accurate model (test F1 0.87 vs 0.75).
- **Precipitation notes.** These tell the model how long since it last snowed or rained. If you never add any, it guesses from humidity (95% or higher counts as precipitation).

## Files it writes (in `data/`)

- `readings.csv`: every 5-minute console reading, with your notes. This is your real dataset for the project.
- `forecasts.csv`: every forecast: time, LED colour, probability, and which model was used.
- `notes.csv`: your road checks and precipitation notes.

When you check the road, compare what you see with the LED. That comparison is the real answer to "Can AI detect dangerous road conditions before a person can see them?"

## Updating

```bash
cd road-ice-monitor
git pull
sudo systemctl restart ice-monitor
```
Your `config.json` crop boxes are kept unless the update changes that file. `git stash` before `git pull` if it complains.
