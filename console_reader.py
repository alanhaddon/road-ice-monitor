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
    return v


def dew_point_f(t_f, rh):
    t = (t_f - 32) / 1.8
    g = math.log(max(rh, 1) / 100) + 17.625 * t / (243.04 + t)
    return 243.04 * g / (17.625 - g) * 1.8 + 32


def read_console(cfg, last=None, debug=False):
    """Photo + OCR. Returns dict with air_temp_f, humidity_pct, dew_point_f,
    pressure_inhg (any can be None if it failed a sanity check) and raw text."""
    take_photo(cfg)
    vals, raw = {}, {}
    for name, r in cfg["readings"].items():
        raw[name] = ocr(cfg, name, debug=debug)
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


def align(cfg, image=None, reach=240, save=False):
    """Find the camera shift: slide every digit box by the same (dx, dy) and
    keep the shift where the most readings come out as sensible numbers.
    Fixes a camera that moved a little (not one that moved closer or farther)."""
    import numpy as np
    from PIL import Image, ImageOps
    from segment_reader import _cell
    g = np.asarray(ImageOps.grayscale(Image.open(image or SNAP)), dtype=float)
    H, W = g.shape
    units = cfg.get("pressure_units", "inHg")

    def score(dx, dy):
        total, texts = 0, {}
        for name, r in cfg["readings"].items():
            text = ""
            for x, y, w, h in r.get("digit_boxes", []):
                x, y = x + dx, y + dy
                if x < 0 or y < 0 or x + w > W or y + h > H:
                    return -999, {}
                text += _cell(g[y:y + h, x:x + w], r.get("level", 0.5))
            texts[name] = text
            total += sum(c.isdigit() for c in text) - 3 * text.count("?")
            v = None if "?" in text else to_number(text, name, units)
            if v is not None and r["min"] <= v <= r["max"]:
                total += 10
        return total, texts

    best = (-1e9, 0, 0, {})
    for dy in range(-reach, reach + 1, 10):         # coarse search
        for dx in range(-reach, reach + 1, 10):
            sc, t = score(dx, dy)
            if sc > best[0]:
                best = (sc, dx, dy, t)
    _, bx, by, _ = best
    for dy in range(by - 10, by + 11, 2):             # fine search around the best
        for dx in range(bx - 10, bx + 11, 2):
            sc, t = score(dx, dy)
            if sc > best[0]:
                best = (sc, dx, dy, t)
    sc, dx, dy, texts = best
    print(f"Best shift: right {dx} px, down {dy} px (score {sc})")
    for name, text in texts.items():
        print(f"  {name:14s} reads {text!r}")
    if save:
        path = os.path.join(HERE, "config.json")
        shutil.copy(path, path + ".bak")
        for r in cfg["readings"].values():
            r["digit_boxes"] = [[x + dx, y + dy, w, h] for x, y, w, h in r.get("digit_boxes", [])]
            x, y, w, h = r["crop"]
            r["crop"] = [x + dx, y + dy, w, h]
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        print("Saved shifted boxes to config.json (old one kept as config.json.bak)")
    else:
        print("Check the readings against the console. If they match, run again with --align --save.")
    return dx, dy


def main():
    ap = argparse.ArgumentParser(description="Read the La Crosse console with the webcam.")
    ap.add_argument("--snapshot", action="store_true", help="just save data/snapshot.jpg for calibration")
    ap.add_argument("--test", action="store_true", help="read once and print, with debug images")
    ap.add_argument("--align", action="store_true", help="camera moved a little: find the shift that lines the boxes up")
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
            from PIL import Image, ImageDraw
            im = Image.open(SNAP).convert("RGB"); d = ImageDraw.Draw(im)
            print("Photo size:", f"{im.width}x{im.height}", "(config expects", cfg["camera"]["resolution"] + ")")
            for name, rd in cfg["readings"].items():
                for x, y, w, h in rd.get("digit_boxes") or [rd["crop"]]:
                    d.rectangle([x, y, x + w, y + h], outline=(255, 0, 0), width=3)
                x, y = (rd.get("digit_boxes") or [rd["crop"]])[0][:2]
                d.text((x + 4, max(0, y - 14)), name, fill=(255, 0, 0))
            im.save(os.path.join(DATA, "boxes.jpg"))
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
