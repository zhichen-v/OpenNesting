"""Minimal DXF reader/writer: just what part outlines need (LINE/ARC/CIRCLE/SPLINE/LWPOLYLINE/ELLIPSE)."""
import math

import numpy as np
from shapely import set_precision
from shapely.geometry import LineString, MultiPoint, Polygon
from shapely.ops import polygonize, unary_union

TOL = 0.05  # mm chord tolerance when flattening curves


def read_entities(path):
    """-> list of (type, layer, {code: [values]}) from the ENTITIES section."""
    # latin-1 never fails; we only read numbers and layer names
    lines = open(path, encoding="latin-1").read().splitlines()
    pairs = [(lines[i].strip(), lines[i + 1].strip()) for i in range(0, len(lines) - 1, 2)]
    out, cur, inside = [], None, False
    for k, (code, val) in enumerate(pairs):
        if code == "0":
            if val == "SECTION":
                inside = pairs[k + 1][1] == "ENTITIES"
            cur = None
            if inside and val not in ("SECTION", "ENDSEC"):
                cur = (val, {})
                out.append(cur)
        elif cur:
            cur[1].setdefault(code, []).append(val)
    return [(t, d.get("8", ["0"])[0], d) for t, d in out]


def _f(d, code, i=0, default=0.0):
    v = d.get(code)
    return float(v[i]) if v and len(v) > i else default


def _arc(cx, cy, r, a0, a1):
    """Points on a CCW arc, angles in radians."""
    if a1 <= a0:
        a1 += 2 * math.pi
    step = 2 * math.acos(max(-1.0, 1 - TOL / max(r, TOL)))
    n = max(2, math.ceil((a1 - a0) / step))
    return [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in np.linspace(a0, a1, n + 1)]


def _spline(d):
    deg = int(_f(d, "71", default=3))
    knots = np.array([float(v) for v in d.get("40", [])])
    ctrl = np.array([[float(x), float(y)] for x, y in zip(d.get("10", []), d.get("20", []))])
    if len(ctrl) < 2 or len(knots) != len(ctrl) + deg + 1:
        # no usable control net: fall back to fit points
        return [(float(x), float(y)) for x, y in zip(d.get("11", []), d.get("21", []))]
    w = np.array([float(v) for v in d.get("41", [])]) if len(d.get("41", [])) == len(ctrl) else np.ones(len(ctrl))
    hom = np.column_stack([ctrl * w[:, None], w])
    pts = []
    for u in np.linspace(knots[deg], knots[-deg - 1], max(8, len(ctrl) * 8)):
        k = min(max(int(np.searchsorted(knots, u, side="right")) - 1, deg), len(ctrl) - 1)
        p = hom[k - deg:k + 1].copy()
        for r in range(1, deg + 1):  # de Boor
            for j in range(deg, r - 1, -1):
                i = k - deg + j
                den = knots[i + deg - r + 1] - knots[i]
                a = (u - knots[i]) / den if den else 0.0
                p[j] = (1 - a) * p[j - 1] + a * p[j]
        pts.append((p[deg][0] / p[deg][2], p[deg][1] / p[deg][2]))
    return pts


def flatten(ent):
    """One entity -> list of (x, y) points (a polyline), or [] if unsupported."""
    t, _, d = ent
    if t == "LINE":
        return [(_f(d, "10"), _f(d, "20")), (_f(d, "11"), _f(d, "21"))]
    if t == "CIRCLE":
        return _arc(_f(d, "10"), _f(d, "20"), _f(d, "40"), 0, 2 * math.pi)
    if t == "ARC":
        return _arc(_f(d, "10"), _f(d, "20"), _f(d, "40"), math.radians(_f(d, "50")), math.radians(_f(d, "51")))
    if t == "SPLINE":
        return _spline(d)
    if t == "ELLIPSE":
        cx, cy, mx, my, ratio = _f(d, "10"), _f(d, "20"), _f(d, "11"), _f(d, "21"), _f(d, "40", default=1)
        a0, a1 = _f(d, "41"), _f(d, "42", default=2 * math.pi)
        if a1 <= a0:
            a1 += 2 * math.pi
        return [(cx + mx * math.cos(a) - my * ratio * math.sin(a), cy + my * math.cos(a) + mx * ratio * math.sin(a))
                for a in np.linspace(a0, a1, 65)]
    if t == "LWPOLYLINE":
        # shortcut: bulges (arc segments) are drawn as straight chords; upgrade if a stock/part DXF needs them
        pts = [(float(x), float(y)) for x, y in zip(d.get("10", []), d.get("20", []))]
        if pts and int(_f(d, "70")) & 1:
            pts.append(pts[0])
        return pts
    return []


def outline(path, layer="1"):
    """Projection outline of a part DXF as a shapely (Multi)Polygon with holes, plus a warning or None.

    `layer` is the cut layer (NX "Cut Layer"); layer=None uses every layer.
    """
    lines = [LineString(p) for e in read_entities(path) if layer is None or e[1] == layer
             for p in [flatten(e)] if len(p) >= 2]
    if not lines:
        raise ValueError(f"no geometry on layer {layer!r}")
    # snap to a 0.01 mm grid so endpoints that nearly touch do touch
    faces = list(polygonize(unary_union([set_precision(l, 0.01) for l in lines])))
    faces = [f for f in faces if f.area > 0.01]
    if not faces:
        # drawing has small gaps: fatten the linework until it encloses an area, then shrink back
        raw = unary_union(lines)
        for gap in (0.2, 0.5, 1.0):
            blob = raw.buffer(gap)
            filled = unary_union([Polygon(p.exterior) for p in getattr(blob, "geoms", [blob])])
            if filled.area > 1.5 * blob.area:
                return filled.buffer(-gap), f"outline had gaps (<{2 * gap} mm), closed automatically; holes ignored"
        hull = MultiPoint([c for l in lines for c in l.coords]).convex_hull
        return hull, "outline is not closed; using convex hull"
    filled = [Polygon(f.exterior) for f in faces]
    # even-odd: a face nested inside an odd number of other loops is a hole
    solid = [f for i, f in enumerate(faces)
             if sum(g.contains(f.representative_point()) for j, g in enumerate(filled) if j != i and g.area > f.area) % 2 == 0]
    return unary_union(solid).buffer(0), None


def dumps(entities):
    """entities: list of (layer, kind, data); kind 'poly' -> [(x, y)...] closed, 'line' -> same but open, 'circle' -> (cx, cy, r),
    'text' -> (x, y, height, string). Returns the bytes of a plain R12 DXF, readable by NX/AutoCAD."""
    out = ["0", "SECTION", "2", "ENTITIES"]
    for layer, kind, data in entities:
        if kind == "circle":
            out += ["0", "CIRCLE", "8", layer, "10", f"{data[0]:.4f}", "20", f"{data[1]:.4f}", "40", f"{data[2]:.4f}"]
        elif kind == "text":
            out += ["0", "TEXT", "8", layer, "10", f"{data[0]:.4f}", "20", f"{data[1]:.4f}", "40", f"{data[2]:.2f}", "1", data[3]]
        else:
            out += ["0", "POLYLINE", "8", layer, "66", "1", "70", "1" if kind == "poly" else "0"]
            for x, y in data:
                out += ["0", "VERTEX", "8", layer, "10", f"{x:.4f}", "20", f"{y:.4f}"]
            out += ["0", "SEQEND"]
    out += ["0", "ENDSEC", "0", "EOF"]
    return ("\n".join(out) + "\n").encode("ascii", "replace")
