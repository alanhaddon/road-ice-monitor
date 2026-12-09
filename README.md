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

Each LED wires straight to the Pi's GPIO header with female-to-female jumpers. No breadboard is needed. Shut the Pi down and unplug it first.

| LED | + leg (long) to | − leg (short) to |
| --- | --- | --- |
| Green | Pin 11 (GPIO17) | Pin 9 (GND) |
| Yellow | Pin 13 (GPIO27) | Pin 14 (GND) |
| Red | Pin 15 (GPIO22) | Pin 20 (GND) |

Pin 1 is the corner pin nearest the SD card slot (odd pins on the inner row). A bare LED needs a 220–330 Ω resistor in line on one leg; LED modules with a built-in resistor plug in directly. To use other pins, change `leds` in `config.json`.

## 2. Set up the webcam and console

- Plug the onn webcam into a USB port. It shows up as `/dev/video0` (check with `ls /dev/video*`).
- Mount the webcam **fixed**, square to the console, 15–30 cm away, so the LCD fills most of the picture. Tape or clamp both down. If either one moves, the digit boxes stop matching.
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

`config.json` already holds boxes calibrated on 2026-12-06 with the onn webcam at 1920x1080: one box per digit (`digit_boxes`) for temperature (minus sign + 2 digits), humidity (2 digits) and pressure (4 digits, read as 2959 → 29.59). If the webcam and console sit exactly as they did then, first just test:

```bash
python3 console_reader.py --test
```

It prints the three numbers and saves `data/boxes.jpg` (boxes drawn in red) and `data/debug_<name>.png`. If all three match the console, you're done. Run it a few more times to be sure.

**If a number is wrong or FAILED** (the camera moved, or the Pi's picture is framed differently):

First try the automatic fix. It slides and zooms the boxes until the numbers read sensibly, then fine-tunes each number on its own (takes a minute or two on the Pi):

```bash
python3 console_reader.py --align           # shows the zoom/shift and what it reads
python3 console_reader.py --align --no-photo --save   # if those match the console, save it
```

It handles a camera that shifted sideways or up and down, or moved closer or farther (zoom 0.8x to 1.25x). Only save if all three numbers it prints match the console. Then run `--test` and check `data/boxes.jpg`. If it still reads wrong, redo the boxes by hand:

1. `python3 console_reader.py --snapshot` and open `data/snapshot.jpg` (double-click it in the file manager; GIMP shows the cursor's x,y at the bottom).
2. For each digit position, note a box `[x, y, width, height]` around that one digit, tight to its segments. List them left to right in `digit_boxes`. For temperature, the first box is the small minus bar to the left of the digits.
3. Run `python3 console_reader.py --test` again and look at `data/boxes.jpg`.
4. If a digit reads `?`, nudge its box so the whole digit is inside (italic digits lean right at the top). `"level"` (0.3–0.7, default 0.5) sets how dark a segment must be to count as on.

Readings outside sensible ranges, or that jump too much in 5 minutes, are thrown out automatically, so a misread never reaches the model.

**Other options:** delete `digit_boxes` from a reading to use `ssocr` (or the built-in whole-number reader) on its `crop` box instead.

**Testing on a Windows PC first:** `pip install opencv-python`, set the camera `"index"` (the onn webcam was 1 on Alan's laptop), and run the same commands with `python` instead of `python3`.

### Automatic calibration (Pi ↔ GitHub ↔ Claude)

If the camera gets bumped, the Pi can send Claude what it sees and pull the fix by itself:

1. `ice_monitor.py` marks `data/needs_calibration` after 3 failed readings in a row.
2. Every 10 minutes the `ice-calibrate` timer runs `calibrate.py check`. It pulls any new commits on `main`, re-reads the console, and tries `--align`. If all three numbers then read fine, it saves the new boxes. The monitor picks up the new `config.json` without a restart.
3. If they still read wrong, it uploads the photo, boxes, readings and align result to the `calibration` branch (`calibration/latest/`) and comments on the "Calibration inbox" pull request. That wakes Claude, who works out new boxes and pushes `config.json` to `main`. Step 2 pulls it within 10 minutes. It uploads at most 3 times a day.

You can also send one by hand, which is better because you can say what the console shows:

```bash
python3 calibrate.py upload --note "31 68 29.85"
python3 calibrate.py status          # what the loop has done
```

One-time setup:

1. Make a GitHub token: github.com → Settings → Developer settings → Fine-grained tokens → Generate. Repository access: only `road-ice-monitor`. Permissions: **Contents**, **Pull requests** and **Issues**, each **Read and write**.
2. On the Pi:
   ```bash
   mkdir -p ~/.config/road-ice-monitor
   nano ~/.config/road-ice-monitor/token      # paste the token, save
   chmod 600 ~/.config/road-ice-monitor/token
   bash install.sh                            # installs the timer
   sudo systemctl enable --now ice-calibrate.timer
   ```

The repository is public, so uploaded photos of the console can be seen by anyone.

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
