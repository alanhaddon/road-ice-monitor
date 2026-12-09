"""
Built-in seven-segment reader (numpy + Pillow), used when ssocr isn't
available (for example on Windows) or when config.json sets "ocr": "builtin".

    read_digits(image_path, crop, threshold=None, invert=False, debug_path=None) -> "23.4"

How it works: crop the box, turn it black/white, split it into characters
by looking for empty columns, then check which of the 7 segments of each
character are dark. Narrow marks are "1", tiny low marks are ".", short flat
marks in the middle are "-".
"""
import numpy as np
from PIL import Image, ImageOps

#          a  b  c  d  e  f  g      (a top, b top-right, c bottom-right, d bottom,
SEGMENTS = {                         #  e bottom-left, f top-left, g middle)
    (1, 1, 1, 1, 1, 1, 0): "0", (0, 1, 1, 0, 0, 0, 0): "1", (1, 1, 0, 1, 1, 0, 1): "2",
    (1, 1, 1, 1, 0, 0, 1): "3", (0, 1, 1, 0, 0, 1, 1): "4", (1, 0, 1, 1, 0, 1, 1): "5",
    (1, 0, 1, 1, 1, 1, 1): "6", (1, 1, 1, 0, 0, 0, 0): "7", (1, 1, 1, 1, 1, 1, 1): "8",
    (1, 1, 1, 1, 0, 1, 1): "9", (1, 1, 1, 0, 0, 1, 0): "7", (0, 0, 1, 1, 1, 1, 1): "6",
    (1, 1, 1, 0, 0, 1, 1): "9",
}


def _binary(img, threshold, invert):
    g = np.asarray(ImageOps.grayscale(img), dtype=float)
    if threshold is None:                       # Otsu's method
        hist, _ = np.histogram(g, bins=256, range=(0, 256))
        p = hist / max(1, hist.sum())
        w = np.cumsum(p); mu = np.cumsum(p * np.arange(256)); mt = mu[-1]
        between = (mt * w - mu) ** 2 / np.maximum(w * (1 - w), 1e-9)
        t = float(np.argmax(between)) + 1        # bin t is the last "dark" level, so ink = g <= t
    else:
        t = g.min() + (g.max() - g.min()) * threshold / 100.0
    ink = g < t                                 # dark segments on a light LCD
    return ~ink if invert else ink


def _runs(mask_1d, min_gap=1):
    """Start/end index pairs of True runs, merging gaps shorter than min_gap."""
    runs, start, gap = [], None, 0
    for i, v in enumerate(mask_1d):
        if v:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap >= min_gap:
                runs.append((start, i - gap)); start, gap = None, 0
    if start is not None:
        runs.append((start, len(mask_1d) - 1 - gap))
    return runs


def _on(region):
    return region.size > 0 and region.mean() > 0.35


def _char(b, H):
    """b: binary array of one character (rows = full crop height)."""
    rows = np.where(b.any(axis=1))[0]
    if rows.size == 0:
        return ""
    top, bot = rows[0], rows[-1]
    h, w = bot - top + 1, b.shape[1]
    if h < 0.25 * H:
        return "." if top > 0.6 * H else "-"
    if w < 0.35 * h:
        return "1"
    c = b[top:bot + 1]
    t = max(1, h // 8); s = max(1, w // 4)
    mid = h // 2
    seg = (
        _on(c[0:t, s:w - s]),                     # a
        _on(c[t:mid - t // 2, w - s:w]),          # b
        _on(c[mid + t // 2:h - t, w - s:w]),      # c
        _on(c[h - t:h, s:w - s]),                 # d
        _on(c[mid + t // 2:h - t, 0:s]),          # e
        _on(c[t:mid - t // 2, 0:s]),              # f
        _on(c[mid - t // 2:mid + t // 2 + 1, s:w - s]),  # g
    )
    return SEGMENTS.get(tuple(int(x) for x in seg), "?")


def _shear(b, k):
    """Shift each row sideways by k * (distance from the middle row)."""
    h, w = b.shape
    pad = int(abs(k) * h / 2) + 1
    out = np.zeros((h, w + 2 * pad), dtype=bool)
    for r in range(h):
        d = int(round(k * (r - h / 2)))
        out[r, pad + d:pad + d + w] = b[r]
    return out


def _deskew(b, slant=None):
    """LCD digits are often italic. Undo the slant: use `slant` if given,
    otherwise pick the shear that gives the sharpest column profile."""
    if slant is not None:
        return _shear(b, slant)
    best, best_score = b, -1
    for k in np.linspace(-0.35, 0.35, 29):
        c = _shear(b, k)
        col = c.sum(axis=0).astype(float)
        score = float((col ** 2).sum())        # sharpest column profile = upright
        if score > best_score:
            best, best_score = c, score
    return best


def read_digits(image_path, crop, threshold=None, invert=False, debug_path=None, slant=None):
    x, y, w, h = crop
    img = Image.open(image_path).crop((x, y, x + w, y + h))
    b = _deskew(_binary(img, threshold, invert), slant)
    w = b.shape[1]
    # drop specks: rows/columns with almost no ink are background
    cols = b.sum(axis=0) > max(1, 0.02 * h)
    text = ""
    for c0, c1 in _runs(cols, min_gap=2):
        text += _char(b[:, c0:c1 + 1], h)
    if debug_path:
        Image.fromarray((~b * 255).astype("uint8")).save(debug_path)
    return text


# --------------------------------------------------- fixed digit cells ---
# For a camera that never moves: give one box per digit position
# ("digit_boxes" in config.json). Each segment is sampled at its fixed place
# in the box and called "on" if it is clearly darker than that box's own
# background. This copes with uneven light and glare much better than
# splitting the number into characters by empty columns.
_WIN = {            # x0, x1, y0, y1 as fractions of the digit box
    "a": (0.30, 0.70, 0.00, 0.10),
    "b": (0.82, 1.00, 0.15, 0.40),
    "c": (0.82, 1.00, 0.60, 0.85),
    "d": (0.30, 0.70, 0.90, 1.00),
    "e": (0.00, 0.18, 0.60, 0.85),
    "f": (0.00, 0.18, 0.15, 0.40),
    "g": (0.30, 0.70, 0.40, 0.60),
}


BLANK = 0.4   # lit segments must be this much darker than the background (fraction of it);
              # unlit "ghost" segments are fainter. 0.5 missed pressure digits in daylight glare.


def _cell(g, level):
    """g: grayscale array of one digit box. Returns the digit, '' if blank, '?' if unknown."""
    H, W = g.shape
    bg = np.percentile(g, 80)              # background level (robust to big dark digits like 8)
    ink = np.percentile(g, 3)
    # Blank position: nothing clearly dark. Unlit LCD segments still show as a
    # faint "ghost" (a few tens of levels darker); a lit segment is near black,
    # so require the darkest pixels to be well under the background (BLANK).
    if bg - ink < max(12, BLANK * bg):
        return ""
    seg = []
    for k in "abcdefg":
        x0, x1, y0, y1 = _WIN[k]
        win = g[int(y0 * H):max(int(y1 * H), int(y0 * H) + 1), int(x0 * W):max(int(x1 * W), int(x0 * W) + 1)]
        # Background measured near this segment, not over the whole box, so a
        # lamp on one side (bright left, dark right) doesn't make the dark side
        # look "on". The box-wide background is the upper limit.
        near = g[max(0, int((y0 - 0.2) * H)):int((y1 + 0.2) * H) + 1,
                 max(0, int((x0 - 0.2) * W)):int((x1 + 0.2) * W) + 1]
        bk = min(bg, np.percentile(near, 80))
        cut = bk - (bk - ink) * level
        seg.append(int(np.percentile(win, 30) < cut))   # 30th pct: tolerant of a box a few px off
    seg = tuple(seg)
    if seg == (0, 0, 0, 0, 0, 0, 1):
        return "-"
    if seg in ((0, 1, 1, 0, 0, 0, 0), (0, 0, 0, 0, 1, 1, 0)):
        return "1"
    if not any(seg):
        return ""
    return SEGMENTS.get(seg, "?")


def read_cells(image_path, boxes, level=0.5, debug_path=None):
    """boxes: list of [x, y, w, h], one per digit position (left to right).
    level: 0-1, how far from background toward ink a segment must be (0.5 = halfway)."""
    im = ImageOps.grayscale(Image.open(image_path))
    text, tiles = "", []
    for x, y, w, h in boxes:
        g = np.asarray(im.crop((x, y, x + w, y + h)), dtype=float)
        text += _cell(g, level)
        tiles.append(g)
    if debug_path and tiles:
        H = max(t.shape[0] for t in tiles)
        canvas = np.full((H, sum(t.shape[1] + 6 for t in tiles)), 255, dtype="uint8")
        x = 0
        for t in tiles:
            canvas[:t.shape[0], x:x + t.shape[1]] = t.astype("uint8"); x += t.shape[1] + 6
        Image.fromarray(canvas).save(debug_path)
    return text


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 6:
        sys.exit("usage: segment_reader.py IMAGE X Y W H [threshold]")
    th = float(sys.argv[6]) if len(sys.argv) > 6 else None
    print(read_digits(sys.argv[1], [int(v) for v in sys.argv[2:6]], th))
