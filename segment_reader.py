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
        t = float(np.argmax(between))
    else:
        t = g.min() + (g.max() - g.min()) * threshold / 100.0
    ink = g <= t                                # dark segments on a light LCD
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


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 6:
        sys.exit("usage: segment_reader.py IMAGE X Y W H [threshold]")
    th = float(sys.argv[6]) if len(sys.argv) > 6 else None
    print(read_digits(sys.argv[1], [int(v) for v in sys.argv[2:6]], th))
