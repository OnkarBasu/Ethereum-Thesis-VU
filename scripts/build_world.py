"""
build_world.py
==============
One-off: turns Natural Earth country outlines into the compact SVG geometry
the dashboard's world map draws (docs/data/world.json).

Run it only when the geometry itself should change -- the output is committed
and the daily pipeline never touches it. The map is a choropleth of AGGREGATE
country shares; no node is ever placed on it.

Source (public domain):
    https://github.com/nvkelso/natural-earth-vector
    geojson/ne_50m_admin_0_countries.geojson

Projection: Equal Earth (Savric, Jenny & Patterson 2018) -- equal-area, so a
country's shaded area is not inflated by latitude the way Mercator would.

Usage:
    python build_world.py path/to/ne_50m_admin_0_countries.geojson
"""

import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT_PATH = os.path.join(ROOT, "docs", "data", "world.json")

WIDTH = 960.0
# Equal Earth constants
A1, A2, A3, A4 = 1.340264, -0.081106, 0.000893, 0.003796
M = math.sqrt(3) / 2.0
# Polygons smaller than this (projected px^2) are dropped unless they are the
# country's largest part -- keeps tiny islands from bloating the file while
# still drawing small states such as Singapore.
MIN_AREA = 1.5
# Douglas-Peucker tolerance in px. At 960 px wide, detail finer than this is
# invisible, and dropping it is what keeps the file small.
SIMPLIFY_PX = 0.7


def equal_earth(lon, lat):
    lam, phi = math.radians(lon), math.radians(lat)
    theta = math.asin(M * math.sin(phi))
    t2 = theta * theta
    t6 = t2 * t2 * t2
    x = lam * math.cos(theta) / (M * (A1 + 3 * A2 * t2 + t6 * (7 * A3 + 9 * A4 * t2)))
    y = theta * (A1 + A2 * t2 + t6 * (A3 + A4 * t2))
    return x, y


# Full extent of the projection, used to scale into WIDTH px.
X_MAX, _ = equal_earth(180, 0)
_, Y_MAX = equal_earth(0, 90)
SCALE = WIDTH / (2 * X_MAX)
HEIGHT = 2 * Y_MAX * SCALE
# Antarctica is not drawn; crop the bottom of the frame to match.
LAT_MIN = -58
_, Y_CROP = equal_earth(0, LAT_MIN)
VIEW_H = (Y_MAX - Y_CROP) * SCALE


def to_px(lon, lat):
    x, y = equal_earth(lon, lat)
    return (x + X_MAX) * SCALE, (Y_MAX - y) * SCALE


def ring_area(pts):
    s = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def simplify(pts, eps):
    """Iterative Douglas-Peucker on an open polyline."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        (x1, y1), (x2, y2) = pts[a], pts[b]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy) or 1e-12
        best, idx = 0.0, None
        for i in range(a + 1, b):
            x0, y0 = pts[i]
            dist = abs(dy * x0 - dx * y0 + x2 * y1 - y2 * x1) / norm
            if dist > best:
                best, idx = dist, i
        if idx is not None and best > eps:
            keep[idx] = True
            stack.append((a, idx))
            stack.append((idx, b))
    return [p for p, k in zip(pts, keep) if k]


def ring_path(ring):
    raw = [to_px(lon, max(lat, LAT_MIN)) for lon, lat in ring]
    if len(raw) > 1 and raw[0] == raw[-1]:
        raw.pop()
    if len(raw) < 3:
        return None, 0.0
    area = ring_area(raw)
    # Split the closed ring at its farthest point so DP has two real ends.
    far = max(range(len(raw)), key=lambda i: (raw[i][0] - raw[0][0]) ** 2
                                             + (raw[i][1] - raw[0][1]) ** 2)
    half1 = simplify(raw[:far + 1], SIMPLIFY_PX)
    half2 = simplify(raw[far:] + raw[:1], SIMPLIFY_PX)
    pts = []
    for x, y in half1 + half2[1:-1]:
        p = (round(x), round(y))
        if not pts or p != pts[-1]:
            pts.append(p)
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        # A tiny state collapses to a dot: keep a 2 px square so it can
        # still be shaded and hovered.
        cx = sum(x for x, _ in raw) / len(raw)
        cy = sum(y for _, y in raw) / len(raw)
        x, y = round(cx - 1), round(cy - 1)
        return f"M{x},{y}h2v2h-2Z", area
    # Relative commands after the first point: shorter than absolute ones.
    d = f"M{pts[0][0]},{pts[0][1]}"
    px, py = pts[0]
    for x, y in pts[1:]:
        d += f"l{x - px},{y - py}"
        px, py = x, y
    return d + "Z", area


def country_code(props):
    # ISO_A2 is "-99" for a few states (France, Norway); ISO_A2_EH fixes them.
    for key in ("ISO_A2_EH", "ISO_A2", "WB_A2"):
        v = props.get(key)
        if v and v != "-99" and len(v) == 2:
            return v.upper()
    return None


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    with open(sys.argv[1], encoding="utf-8") as fh:
        gj = json.load(fh)

    out = []
    for feat in gj["features"]:
        props = feat["properties"]
        code = country_code(props)
        if not code or code == "AQ":
            continue
        geom = feat["geometry"]
        polys = (geom["coordinates"] if geom["type"] == "MultiPolygon"
                 else [geom["coordinates"]])
        parts = []
        for poly in polys:
            for ring in poly:            # outer ring + holes
                d, area = ring_path(ring)
                if d:
                    parts.append((area, d))
        if not parts:
            continue
        biggest = max(a for a, _ in parts)
        d = "".join(p for a, p in parts if a >= MIN_AREA or a == biggest)
        out.append({"id": code, "name": props.get("NAME", code), "d": d})

    out.sort(key=lambda c: c["id"])
    payload = {"width": WIDTH, "height": round(VIEW_H, 1),
               "source": "Natural Earth 1:50m admin-0 countries (public domain)",
               "projection": "Equal Earth", "countries": out}
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"))
    print(f"{len(out)} countries -> {OUT_PATH} "
          f"({os.path.getsize(OUT_PATH) / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
