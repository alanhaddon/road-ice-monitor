#!/usr/bin/env python3
"""
Read the La Crosse 308-1417 console with the USB webcam.

Takes a photo with fswebcam, then reads each number with ssocr (seven-segment
OCR) inside a box you set in config.json:
    air_temp_f    outdoor temperature (set the console to °F)
    humidity_pct  outdoor humidity
    pressure      barometric pressure (inHg or hPa, set pressure_units)
Dew point is calculated from temperature and humidity, so it never has to be read.

Setup / calibration:
    python3 console_reader.py --snapshot        # saves data/snapshot.jpg
      open it, find the pixel box (x, y, width, height) around each number,
      and put those in config.json under readings -> crop
    python3 console_reader.py --test            # reads once, prints values,
                                                # saves data/debug_<name>.png for each box
Pi: sudo apt install fswebcam ssocr.  Windows/other: pip install opencv-python
(photos) and the built-in reader in segment_reader.py is used automatically.
"""
import argparse, json, math, os, re, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
SNAP = os.path.join(DATA, "snapshot.jpg")


def load_config():
    with open(os.path.join(HERE, "config.json")) as f:
        return json.load(f)


def take_photo(cfg, path=SNAP):
    """fswebcam on the Pi; OpenCV (pip install opencv-python) anywhere else."""
    cam = cfg["camera"]
    os.makedirs(DATA, exist_ok=True)
    if cam.get("method", "auto") == "opencv" or not shutil.which("fswebcam"):
        import cv2
        backends = [cv2.CAP_DSHOW, cv2.CAP_MSMF] if os.name == "nt" else [cv2.CAP_ANY]
        w, h = (int(v) for v in cam["resolution"].split("x"))
        ok, frame = False, None
        for backend in backends:          # Windows: DirectShow sometimes can't open it; Media Foundation can
            cap = cv2.VideoCapture(int(cam.get("index", 0)), backend)
            if not cap.isOpened():
                continue
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, w); cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
            for _ in range(int(cam.get("skip_frames", 20)) + 1):   # let exposure settle
                ok, frame = cap.read()
            cap.release()
            if ok:
                break
        if not ok:
            raise RuntimeError("webcam returned no picture (check camera.index in config.json)")
        if cam.get("rotate_degrees") in (90, 180, 270):
            frame = cv2.rotate(frame, {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                                       270: cv2.ROTATE_90_COUNTERCLOCKWISE}[cam["rotate_degrees"]])
        cv2.imwrite(path, frame)
        return path
    cmd = ["fswebcam", "-q", "-d", cam["device"], "-r", cam["resolution"],
           "-S", str(cam.get("skip_frames", 20)), "--no-banner"]
    if cam.get("rotate_degrees"):
        cmd += ["--rotate", str(cam["rotate_degrees"])]
    subprocess.run(cmd + [path], check=True, timeout=60)
    return path


def ocr(cfg, name, image=None, debug=False):
    """Read the digits in one box. Returns the text it read, or '' on failure."""
    image = image or SNAP
    r = cfg["readings"][name]
    s = cfg["ssocr"]
    x, y, w, h = r["crop"]
    if r.get("digit_boxes") or cfg.get("ocr", "auto") == "builtin" or not shutil.which("ssocr"):
        from segment_reader import read_digits, read_cells
        dbg = os.path.join(DATA, "debug_" + name + ".png") if debug else None
        try:
            if r.get("digit_boxes"):          # one box per digit: best for a fixed camera
                return read_cells(image, r["digit_boxes"], r.get("level", 0.5), dbg)
            return read_digits(image, r["crop"], r.get("threshold"), r.get("invert", False), dbg, r.get("slant"))
        except Exception:
            return ""
    cmd = ["ssocr", "-d", str(r.get("digits", "-1")), "-t", str(s.get("threshold", 50))] + s.get("extra", [])
    if debug:
        cmd += [f"--debug-image={os.path.join(DATA, 'debug_' + name + '.png')}"]
    cmd += ["crop", str(x), str(y), str(w), str(h)] + s.get("commands", []) + [image]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip()


def to_number(text, name, units):
    """'23.4' -> 23.4. Accepts a missing decimal point for pressure (3012 -> 30.12)."""
    t = re.sub(r"[^0-9.\-]", "", text or "")
    if not t or t in ("-", "."):
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    if name == "pressure":
        if units == "hPa":
            v = v / 33.8639
        elif v > 100:                 # decimal point not seen: 3012 -> 30.12
            v = v / 100
        elif "." not in t:            # "31" = only part of the number was read
            return None
    return v


def dew_point_f(t_f, rh):
    t = (t_f - 32) / 1.8
    g = math.log(max(rh, 1) / 100) + 17.625 * t / (243.04 + t)
    return 243.04 * g / (17.625 - g) * 1.8 + 32


def read_console(cfg, last=None, debug=False, photo=True, image=None):
    """Photo + OCR. Returns dict with air_temp_f, humidity_pct, dew_point_f,
    pressure_inhg (any can be None if it failed a sanity check) and raw text.
    photo=False reads the existing data/snapshot.jpg instead of taking a new one."""
    image = image or SNAP
    if photo:
        take_photo(cfg, image)
    vals, raw = {}, {}
    for name, r in cfg["readings"].items():
        raw[name] = ocr(cfg, name, image=image, debug=debug)
        v = to_number(raw[name], name, cfg.get("pressure_units", "inHg"))
        ok = v is not None and r["min"] <= v <= r["max"]
        prev = (last or {}).get("pressure_inhg" if name == "pressure" else name)
        if ok and prev is not None and abs(v - prev) > r.get("max_jump", 1e9):
            ok = False            # misread: changed too much in 5 minutes
        vals[name] = v if ok else None
    air, rh = vals.get("air_temp_f"), vals.get("humidity_pct")
    return {
        "air_temp_f": air,
        "humidity_pct": rh,
        "dew_point_f": dew_point_f(air, rh) if air is not None and rh is not None else None,
        "pressure_inhg": vals.get("pressure"),
        "raw": raw,
    }


def draw_boxes(cfg, image=None, out=None):
    """Draw every digit box in red on the photo -> data/boxes.jpg. Returns the photo size."""
    from PIL import Image, ImageDraw
    im = Image.open(image or SNAP).convert("RGB"); d = ImageDraw.Draw(im)
    for name, rd in cfg["readings"].items():
        for x, y, w, h in rd.get("digit_boxes") or [rd["crop"]]:
            d.rectangle([x, y, x + w, y + h], outline=(255, 0, 0), width=3)
        x, y = (rd.get("digit_boxes") or [rd["crop"]])[0][:2]
        d.text((x + 4, max(0, y - 14)), name, fill=(255, 0, 0))
    im.save(out or os.path.join(DATA, "boxes.jpg"))
    return f"{im.width}x{im.height}"


def _scale_boxes(boxes, sx, sy, dx, dy, cx, cy):
    """Stretch boxes about (cx, cy) by sx/sy, then shift by dx/dy."""
    return [[cx + sx * (x - cx) + dx, cy + sy * (y - cy) + dy, sx * w, sy * h]
            for x, y, w, h in boxes]


def _center(boxes):
    xs = [x + w / 2 for x, y, w, h in boxes]
    ys = [y + h / 2 for x, y, w, h in boxes]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def align(cfg, image=None, reach=240, save=False):
    """Find where the digits are now when the camera has moved: sideways, up/down,
    or closer/farther (zoom 0.80-1.25x).
    Step 1 slides and zooms all boxes together on a quarter-size photo, scored on
    the big temperature and humidity digits only, and keeps the middle of the
    fits where those read as sensible numbers.
    Step 2 fine-tunes each reading on its own (its own shift and zoom, then a small
    stretch), because a tilted camera doesn't move every number the same way and
    the small pressure digits need a closer look."""
    import numpy as np
    from PIL import Image, ImageOps
    from segment_reader import _cell
    im = ImageOps.grayscale(Image.open(image or SNAP))
    full = np.asarray(im, dtype=float)
    quarter = np.asarray(im.resize((im.width // 4, im.height // 4)), dtype=float)
    units = cfg.get("pressure_units", "inHg")
    readings = {n: r for n, r in cfg["readings"].items() if r.get("digit_boxes")}
    allb = [b for r in readings.values() for b in r["digit_boxes"]]
    cx, cy = _center(allb)

    def read(g, f, name, boxes):
        """Score one reading's boxes on image g (f = how much g was shrunk)."""
        H, W = g.shape
        r = readings[name]
        text = ""
        for x, y, w, h in boxes:
            x0, y0, x1, y1 = int(round(x / f)), int(round(y / f)), int(round((x + w) / f)), int(round((y + h) / f))
            if x0 < 0 or y0 < 0 or x1 > W or y1 > H or x1 - x0 < 3 or y1 - y0 < 6:
                return -999, ""
            text += _cell(g[y0:y1, x0:x1], r.get("level", 0.5))
        sc = sum(c.isdigit() for c in text) - 3 * text.count("?")
        v = None if "?" in text else to_number(text, name, units)
        if v is not None and r["min"] <= v <= r["max"]:
            sc += 10
        return sc, text

    def search(name, base, scales, shifts, f, g):
        """All (score, boxes) for one reading over zoom x shift; returns best score and its fits."""
        bx, by = _center(base)
        top, fits = -1e9, []
        for s in scales:
            for dy in shifts:
                for dx in shifts:
                    b = _scale_boxes(base, s, s, dx, dy, bx, by)
                    sc, _ = read(g, f, name, b)
                    if sc > top:
                        top, fits = sc, [(s, dx, dy, b)]
                    elif sc == top:
                        fits.append((s, dx, dy, b))
        return top, fits

    def middle(fits):
        n = len(fits)
        return [[sum(f[3][i][j] for f in fits) / n for j in range(4)] for i in range(len(fits[0][3]))]

    # Step 1: one zoom + shift for everything, judged on the big digits.
    print("Step 1: searching zoom and shift (about a minute on the Pi)...")
    big = [n for n in readings if n != "pressure"] or list(readings)
    scales = [round(0.80 + 0.05 * i, 2) for i in range(10)]
    top, fits = -1e9, []
    for s in scales:
        for dy in range(-reach, reach + 1, 16):
            for dx in range(-reach, reach + 1, 16):
                sc = 0
                for name in big:
                    rs, _ = read(quarter, 4, name, _scale_boxes(readings[name]["digit_boxes"], s, s, dx, dy, cx, cy))
                    sc += rs
                if sc > top:
                    top, fits = sc, [(s, dx, dy)]
                elif sc == top:
                    fits.append((s, dx, dy))
    # Step 1b: the big digits read fine over a range of zooms, so pin the zoom
    # down with the small pressure digits (far from the others), searching only
    # zooms and shifts that keep the big digits reading.
    small = [n for n in readings if n not in big]
    if small and fits:
        print(f"  big digits read at zoom {min(f[0] for f in fits):.2f}-{max(f[0] for f in fits):.2f}; checking pressure...")
        top2, fits2 = -1e9, []
        lo, hi = min(f[0] for f in fits) - 0.05, max(f[0] for f in fits) + 0.05
        s = lo
        while s <= hi + 1e-9:
            near = [f for f in fits if abs(f[0] - s) <= 0.051]
            if near:
                xs = range(int(min(f[1] for f in near)) - 18, int(max(f[1] for f in near)) + 19, 6)
                ys = range(int(min(f[2] for f in near)) - 18, int(max(f[2] for f in near)) + 19, 6)
                for dy in ys:
                    for dx in xs:
                        sc = 0
                        for name in small:
                            rs, _ = read(full, 1, name, _scale_boxes(readings[name]["digit_boxes"], s, s, dx, dy, cx, cy))
                            sc += rs
                        if sc < top2:
                            continue
                        for name in big:
                            rs, _ = read(quarter, 4, name, _scale_boxes(readings[name]["digit_boxes"], s, s, dx, dy, cx, cy))
                            sc += rs
                        if sc > top2:
                            top2, fits2 = sc, [(s, dx, dy)]
                        elif sc == top2:
                            fits2.append((s, dx, dy))
            s += 0.02
        fits = fits2 or fits
    s = sum(f[0] for f in fits) / len(fits)
    dx = sum(f[1] for f in fits) / len(fits)
    dy = sum(f[2] for f in fits) / len(fits)
    print(f"  overall: zoom {s:.2f}x, right {dx:.0f} px, down {dy:.0f} px")

    # Step 2: each reading on its own, then keep the middle of all equally good
    # fits so the boxes sit centred on the digits, not at the edge of working.
    print("Step 2: fine-tuning each reading...")
    new = {}
    for name, r in readings.items():
        base = _scale_boxes(r["digit_boxes"], s, s, dx, dy, cx, cy)
        wide = 24                                       # step 1 is already close
        top, fits = search(name, base, [0.91, 0.94, 0.97, 1.0, 1.03, 1.06, 1.09],
                           range(-wide, wide + 1, 4), 1, full)
        coarse = middle(fits)
        rs, _ = read(full, 1, name, coarse)
        if rs < top:                                   # fits split in two groups: take one real fit
            coarse = fits[len(fits) // 2][3]
        rx, ry = _center(coarse)
        top, fits = -1e9, []
        for sx in (0.96, 0.98, 1.0, 1.02, 1.04):        # small stretch, each way separately
            for sy in (0.96, 0.98, 1.0, 1.02, 1.04):
                for ddy in range(-6, 7, 2):
                    for ddx in range(-6, 7, 2):
                        b = _scale_boxes(coarse, sx, sy, ddx, ddy, rx, ry)
                        rs, _ = read(full, 1, name, b)
                        if rs > top:
                            top, fits = rs, [(0, 0, 0, b)]
                        elif rs == top:
                            fits.append((0, 0, 0, b))
        mid = [[round(v) for v in b] for b in middle(fits)]
        rs, text = read(full, 1, name, mid)
        if rs < top:
            mid = [[round(v) for v in b] for b in fits[len(fits) // 2][3]]
            rs, text = read(full, 1, name, mid)
        new[name] = mid
        print(f"  {name:14s} reads {text!r}   boxes {mid}")

    if save:
        path = os.path.join(HERE, "config.json")
        shutil.copy(path, path + ".bak")
        for name, r in cfg["readings"].items():
            if name in new:
                r["digit_boxes"] = new[name]
                xs = [b[0] for b in new[name]]; ys = [b[1] for b in new[name]]
                xe = [b[0] + b[2] for b in new[name]]; ye = [b[1] + b[3] for b in new[name]]
                r["crop"] = [min(xs) - 8, min(ys) - 8, max(xe) - min(xs) + 16, max(ye) - min(ys) + 16]
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        print("Saved new boxes to config.json (old one kept as config.json.bak)")
    else:
        print("Check the readings against the console. If they match, run again with --align --no-photo --save.")
    return new


def main():
    ap = argparse.ArgumentParser(description="Read the La Crosse console with the webcam.")
    ap.add_argument("--snapshot", action="store_true", help="just save data/snapshot.jpg for calibration")
    ap.add_argument("--test", action="store_true", help="read once and print, with debug images")
    ap.add_argument("--align", action="store_true", help="camera moved: find the shift and zoom that line the boxes up")
    ap.add_argument("--save", action="store_true", help="with --align: write the shifted boxes to config.json")
    ap.add_argument("--no-photo", action="store_true", help="with --align: use the existing data/snapshot.jpg")
    a = ap.parse_args()
    cfg = load_config()
    if a.snapshot:
        print("Saved", take_photo(cfg))
        return
    if a.align:
        if not a.no_photo:
            take_photo(cfg)
        align(cfg, save=a.save)
        return
    r = read_console(cfg, debug=a.test)
    if a.test:
        try:                                   # draw the boxes on the photo to check placement
            size = draw_boxes(cfg)
            print("Photo size:", size, "(config expects", cfg["camera"]["resolution"] + ")")
            print("Boxes drawn on", os.path.join(DATA, "boxes.jpg"))
        except Exception as e:
            print("(could not draw boxes:", e, ")")
    for k in ("air_temp_f", "humidity_pct", "dew_point_f", "pressure_inhg"):
        v = r[k]
        print(f"{k:14s} {'FAILED' if v is None else round(v, 2)}")
    print("raw OCR text:", r["raw"])
    if a.test:
        print("Debug images in", DATA, "(debug_<name>.png). If boxes.jpg shows the red boxes off the digits, redo digit_boxes in config.json.")


if __name__ == "__main__":
    sys.exit(main())
