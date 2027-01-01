"""Nesting of irregular parts on a round furnace plate or a rectangular sheet: pixels propose, exact outlines decide, a search picks.

One plate. Every part is rasterised (grown by half the part spacing) at each allowed rotation. One image
correlation per rotation gives its overlap with everything on the plate at every position: no overlap
means the position is free, and the overlap of the positions next to it tells how much of the outline
would touch a neighbour or the rim. The engine greedily takes the free position the strategy's rule
likes best, preferring snug fits. The part is then let go there like a rigid body: on its exact outline
it sinks towards the rule's pull, sliding along whatever holds it (and, if it may take any angle, turning
about it) until its contacts leave it no way down. Gaps end at exactly the part spacing.

A job. The greedy pass is sensitive to the order of the parts, so each plate is filled under many
strategies (order, rule, which parts may turn) and the one that leaves the least behind is kept, measured
by its hulls so that bulky and curved parts go early; the plates before it are fixed, the rest goes on.
The last two plates are chosen together, for the most room left in one piece.
"""
import math
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace

import cv2
import numpy as np
import shapely
from shapely import STRtree
from shapely.affinity import affine_transform, rotate
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

MARGIN = -0.7  # px added to the grown masks. Below 0 the pixel test only proposes and _settle decides: 0.1 cost 2 plates on the past jobs
REACH = 2      # px around a part that count as touching
TILT = 15.0    # deg: parts go square to the plate first, copies that do not fit try the multiples of this (5 gained nothing)
SNUG = 4.0     # a fully enclosed part scores this many part sizes better than a loose one (1 left 14 % more over on the past plates)
TOL = 0.01     # mm a simplified outline may be off the real one
SLIDE = 60.0   # mm a part may sink from where the pixels put it
LOOK = 25.0    # mm of travel after which the outlines around a sinking part are looked up again
TRIES = 14     # strategies tried per plate (1 = the plain greedy pass). 32, a third of them changes to the best so far, took 2.5 times
               # as long for the same plates; 8 lost a plate on the tightest past job
AGAIN = 6      # seeds a job that ends on a nearly empty plate is nested again under
NEARLY = 0.03  # of the plate's square: with less than this left over, a plate is searched up to three times more
FREE = -1      # Part.rot_step of a part that may take any angle
RIM = 2 / 3    # of the way from the centre to the rim: a part whose centroid lies beyond it is "at the rim" in an operator's rule
SIDES = np.array([[1, 0], [0, 1], [-1, 0], [0, -1]])  # the way out over each side of a sheet: right, top, left, bottom
_BOX = (2 * REACH + 1, 2 * REACH + 1)
_FULL = (2 * REACH + 1) * REACH * (REACH + 1)  # box-summed overlap per px of outline of a part enclosed on all sides
MODES = ("left", "center_out", "edge_in")
SECTOR_START = 90.0  # plate divider lines sit at 90/210/330 deg (from the cgc-d1280 stock DXF)
ZONES = ("centre", "rim", "A", "B", "C", "left", "right", "top", "bottom")  # where a rule may keep a part; "-rim" is anywhere but
_NEAR = 0.01 * np.array([[1, 1], [1, -1], [-1, 1], [-1, -1]])  # mm: a pose this far inside its zone is still inside once rounded
ORIGIN = Point(0, 0)
# what a part sinks towards once it is let go, as a height over its outline points (mm): lower is better
PULL = {"left": lambda xy: xy[:, 0].mean(), "center_out": lambda xy: math.hypot(*xy.mean(0)), "edge_in": lambda xy: -math.hypot(*xy.mean(0))}


@dataclass
class Part:
    name: str
    poly: object  # shapely geometry, centroid at (0, 0)
    qty: int = 1
    fai: int = 0  # how many of qty are centre pieces (placed first, nearest the centre)
    # degrees; 0 = square, then tilted by TILT; 90 = square only; 360 = no rotation; FREE = any angle: tilts that
    # follow the plate's radius compete from the start, and the part turns as it settles on the rim or a slanted edge
    rot_step: float = 0
    detail: list = field(default_factory=list)  # extra polylines (attach layer) for DXF output
    mirror: int = 0   # how many of qty lie the other way up: flipped left to right, then turned
    gap: float = 0.0  # mm to every other part where that is more than Config.spacing; to the rim it is Config.edge all the same


@dataclass
class Config:
    shape: str = "round"      # "rect": a sheet of plate_w x plate_h, which has no post, no centre zone and no sectors
    plate_d: float = 1308.0   # plate diameter (stock cgc-d1280: R654)
    hole_d: float = 52.0      # centre post hole (R26)
    plate_w: float = 2440.0   # a sheet's length, along x (4 x 8 ft)
    plate_h: float = 1220.0
    spacing: float = 14.0     # min part-to-part distance (what the NX jobs used)
    edge: float = 14.0        # min distance to plate rim / centre hole
    fai_radius: float = 250.0 # "centre zone" radius
    use_holes: bool = True    # allow small parts inside holes of big parts
    res: float = 2.0          # raster resolution mm/px
    max_plates: int = 12

    @property
    def size(self):
        """Width and height of the plate's bounding box."""
        return (self.plate_w, self.plate_h) if self.shape == "rect" else (self.plate_d, self.plate_d)

    @property
    def post(self):
        """Diameter of the hole in the middle, 0 without one."""
        return 0.0 if self.shape == "rect" else self.hole_d


def _mask(geom, res):
    """Rasterise geom (mm) -> (float32 mask, i0, j0); mask[i, j] is the pixel at mm ((j0+j)*res, (i0+i)*res)."""
    minx, miny, maxx, maxy = geom.bounds
    j0, i0 = math.floor(minx / res) - 1, math.floor(miny / res) - 1
    w, h = math.ceil(maxx / res) - j0 + 2, math.ceil(maxy / res) - i0 + 2
    rings = []
    for p in getattr(geom, "geoms", [geom]):
        for ring in [p.exterior, *p.interiors]:
            xy = np.asarray(ring.coords) / res - (j0, i0)
            rings.append(np.round(xy * 16).astype(np.int32))
    m = np.zeros((h, w), np.uint8)
    cv2.fillPoly(m, rings, 1, shift=4)  # even-odd fill keeps holes open
    return m.astype(np.float32), i0, j0


def _turn(xy, ang):
    """Points (rows of x, y) turned by ang degrees about the origin."""
    c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    return xy @ np.array([[c, s], [-s, c]])


def _at(geom, x, y, ang, way=1):
    """geom (centroid at the origin), flipped left to right if way is -1, turned by ang degrees, then moved to (x, y)."""
    c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    return affine_transform(geom, [way * c, -s, way * s, c, x, y])


def inside(z, x, y, cfg):
    """Is (x, y) mm - numbers or arrays - in zone z? A part is where its centroid is, so its outline may cross the line.
    The sectors are the plate's own (as in zone()), top is +y as the page draws it, "-" in front turns a zone inside out."""
    r, name = np.hypot(x, y), z.lstrip("-")
    if name in ("centre", "rim"):
        w, h = cfg.size
        out = np.maximum(abs(x) / w, abs(y) / h) >= RIM / 2 if cfg.shape == "rect" else r >= RIM * w / 2  # a sheet's rim runs along its sides
        ok = r <= cfg.fai_radius if name == "centre" else out
    elif name in ("A", "B", "C"):
        ok = (r > cfg.fai_radius) & (((np.degrees(np.arctan2(y, x)) - SECTOR_START) % 360) // 120 == "ABC".index(name))
    else:
        ok = {"left": x <= 0, "right": x >= 0, "top": y >= 0, "bottom": y <= 0}[name]
    return ok ^ z.startswith("-")


def _period(poly):
    """Smallest rotation (deg) that maps the outline onto itself; 0 for a disc."""
    same = lambda a: rotate(poly, a, origin=(0, 0)).symmetric_difference(poly).area < 0.01 * poly.area
    if same(7) and same(23):
        return 0.0
    return next((360 / n for n in (12, 8, 6, 5, 4, 3, 2) if same(360 / n)), 360.0)


class Nester:
    """One plate at a time: fill() packs a plate from what is left. solve() drives it over a whole job."""

    def __init__(self, parts, cfg):
        # part i the other way up is part i + kinds: to the engine a part like any other
        self.parts, self.kinds, self.cfg = [*parts, *(replace(p, poly=_at(p.poly, 0, 0, 0, -1)) for p in parts)], len(parts), cfg
        res, half = cfg.res, np.array(cfg.size) / 2
        self.round = cfg.shape != "rect"
        # parts are grown by spacing/2, so limits move by spacing/2 as well
        lim = half - cfg.edge + cfg.spacing / 2
        # a sheet's straight sides hold whole edges: the grid goes on past them far enough for _score() to feel the contact
        nx, ny = self.n = [2 * math.ceil(v / res) + 3 for v in (half if self.round else np.maximum(lim, 0) + (REACH + 1) * res)]
        self.c = np.array([nx // 2, ny // 2])  # the plate's centre, px (x, y)
        yy, xx = np.ogrid[:ny + 1, :nx + 1]
        yy, xx = yy - self.c[1], xx - self.c[0]
        self.rad = np.hypot(yy, xx).astype(np.float32)    # px from the plate centre
        self.col = (xx + 1e-3 * yy).astype(np.float32)    # px from the left; the small term breaks ties
        self.phi = np.degrees(np.arctan2(yy, xx)).astype(np.float32)  # direction of every pixel seen from the centre
        if self.round:
            d, r_in = self.rad[:ny, :nx] * res, cfg.post / 2 + cfg.edge - cfg.spacing / 2 if cfg.post > 0 else -1
            # 0.75 px: a part pixel is tested at its centre but covers up to its corner
            self.base = ((d > lim[0] - 0.75 * res) | (d < r_in + 0.75 * res)).astype(np.float32)
        else:  # 0.3 px over: a part exactly as long as the sheet has room for is still proposed
            self.base = ((abs(xx[:, :nx]) * res > lim[0] + 0.3 * res) | (abs(yy[:ny]) * res > lim[1] + 0.3 * res)).astype(np.float32)
        self.fine = [p.poly.simplify(TOL) for p in self.parts]  # outlines for the exact check, light enough to measure often
        self.fxy = [shapely.get_coordinates(g) for g in self.fine]
        self.span = [float(np.hypot(*xy.T).max()) for xy in self.fxy]  # mm from a part's centroid to its farthest point
        # exact limits; the slack covers the simplified outlines and the rounding of a stored placement
        slack = 2 * TOL + 0.005
        self.gap, self.r_out, self.r_in = cfg.spacing + slack, cfg.plate_d / 2 - cfg.edge - slack, cfg.post / 2 + cfg.edge + slack
        # a sheet's limits, in the order of SIDES. Parts are often made to fill a sheet exactly; every gap in such a row
        # takes 0.03 mm more than the spacing, so the sides where a row ends (it starts at the left and the bottom) give 0.2
        self.lims = np.append(half - cfg.edge + 0.2, half - cfg.edge + 0.01)
        self._geo, self._rots, self._zone = {}, {}, {}

    def geo(self, pi, more=0.0):
        """(outline grown by half the spacing and `more`, its rings, rotation period, size in px) of part pi."""
        key = pi, self.holes[pi], more
        if key not in self._geo:
            p, cfg = self.parts[pi], self.cfg
            poly = p.poly if key[1] else unary_union([Polygon(g.exterior) for g in getattr(p.poly, "geoms", [p.poly])])
            grown = poly.buffer(max(cfg.spacing / 2 + more + MARGIN * cfg.res, 0))  # never thinner than the part
            rings = [np.asarray(r.coords) for g in getattr(grown, "geoms", [grown]) for r in [g.exterior, *g.interiors]]
            self._geo[key] = (grown, rings, _period(p.poly), math.sqrt(p.poly.convex_hull.area) / cfg.res)
        return self._geo[key]

    def rots(self, pi, tilt=False):
        """Rasterised rotations of part pi: [(angle, mask, i0, j0, contact weight)], symmetric duplicates dropped.
        Square to the plate by default; tilt=True gives the angles in between."""
        step = max(self.step[pi], 0) or TILT
        key = pi, tilt, step, self.holes[pi]
        if key not in self._rots:
            grown, _, per, size = self.geo(pi)
            angles = sorted({float(a % per) if per else 0.0 for a in np.arange(0, 360, min(max(step, 90), 360))})
            if tilt:
                angles = [float(a) for a in np.arange(0, per, step) if min(abs(a - b) for b in angles) > 1e-6] if step < 90 else []
            out = []
            for a in angles:
                m, i0, j0 = _mask(rotate(grown, a, origin=(0, 0)), self.cfg.res)
                out.append((a, m, i0, j0, SNUG * size / (_FULL * sum(m.shape))))
            self._rots[key] = out
        return self._rots[key]

    def allowed(self, pi):
        """Where the centroid of part pi may land under the operator's zone for it, as a mask over the grid; None: anywhere."""
        z = self.zones[pi]
        if z and z not in self._zone:
            yy, xx = np.ogrid[:self.n[1] + 1, :self.n[0] + 1]
            self._zone[z] = np.broadcast_to(inside(z, (xx - self.c[0]) * self.cfg.res, (yy - self.c[1]) * self.cfg.res, self.cfg), self.rad.shape)
        return self._zone.get(z)

    def _score(self, occ, rot, mode, free, S=None, win=None, ok=None):
        """Score of every top-left position of this rotation, lower is better; inf where it would collide or leave
        the zone `ok`. None if it fits nowhere. With S and win (pixel rows r0:r1, columns c0:c1 that just changed) only the positions
        that can feel the change are worked out again, in place."""
        ang, m, i0, j0, snug = rot
        h, w = m.shape
        H, W = self.n[1] - h + 1, self.n[0] - w + 1
        if H < 1 or W < 1:
            return None
        a0, a1, b0, b1 = (0, H, 0, W) if win is None else (max(win[0] - h + 1 - REACH, 0), min(win[1] + REACH, H),
                                                             max(win[2] - w + 1 - REACH, 0), min(win[3] + REACH, W))
        if a1 <= a0 or b1 <= b0:
            return S
        A0, A1, B0, B1 = max(a0 - REACH, 0), min(a1 + REACH, H), max(b0 - REACH, 0), min(b1 + REACH, W)
        F = cv2.matchTemplate(occ[A0:A1 + h - 1, B0:B1 + w - 1], m, cv2.TM_CCORR)  # px of overlap with the plate's content
        # the overlap of the positions within REACH px is how much of the outline touches a neighbour or the rim
        C = cv2.boxFilter(F, -1, _BOX, normalize=False, borderType=cv2.BORDER_REPLICATE)
        F, C, at = F[a0 - A0:a1 - A0, b0 - B0:b1 - B0], C[a0 - A0:a1 - A0, b0 - B0:b1 - B0], np.s_[a0 - i0:a1 - i0, b0 - j0:b1 - j0]
        g = (self.col if mode == "left" else self.rad)[at]  # where the centroid lands
        s = (-g if mode == "edge_in" else g) - snug * C
        s[F > 0.5] = np.inf
        if ok is not None:
            s[~ok[at]] = np.inf
        if free and ang % 90:
            # a part that may take any angle tilts where the tilt follows the plate: square to the radius through its centroid
            s[abs((self.phi[at] - ang + 45) % 90 - 45) > TILT / 2] = np.inf
        if S is None:
            return None if np.isinf(s).all() else s
        S[a0:a1, b0:b1] = s
        return S

    def _rim(self, xy):
        """How far outline points lie beyond the plate's limit (mm), the way back, and the point: a row per point, on a sheet
        per point and side."""
        if self.round:
            return np.hypot(xy[:, 0], xy[:, 1]) - self.r_out, -xy, xy
        return (xy @ SIDES.T - self.lims).T.ravel(), np.repeat(-SIDES, len(xy), 0), np.tile(xy, (4, 1))

    def _off(self, pi, x, y, ang, near, reach):
        """Step a pose off whatever is too close: its most violated limit first (rim, post, outline). near: the outlines
        around it, and how much farther than the spacing it has to stay from each.
        -> (x, y), or None if that takes more than `reach` mm."""
        cfg, fine, bxy, x0, y0, (others, more) = self.cfg, self.fine[pi], self.fxy[pi], x, y, near
        for _ in range(6):
            h = _at(fine, x, y, ang)
            xy = _turn(bxy, ang) + (x, y)
            over, back, _ = self._rim(xy)
            k = int(over.argmax())
            worst = (over[k], *back[k])  # (shortfall in mm, direction that relieves it); the rim first
            lims = [(shapely.shortest_line(ORIGIN, h), self.r_in)] if cfg.post > 0 else []
            if len(others):
                k = int((shapely.distance(h, others) - more).argmin())
                lims.append((shapely.shortest_line(others[k], h), self.gap + more[k]))
            for line, lim in lims:
                (px, py), (qx, qy) = line.coords
                if lim - math.hypot(qx - px, qy - py) > worst[0]:
                    worst = (lim - math.hypot(qx - px, qy - py), qx - px, qy - py)
            n = math.hypot(worst[1], worst[2])
            if worst[0] <= 0:
                return x, y
            if n < 1e-9:
                return None  # on top of a neighbour
            x, y = x + worst[1] / n * (worst[0] + 0.005), y + worst[2] / n * (worst[0] + 0.005)
            if math.hypot(x - x0, y - y0) > reach:
                return None
        return None

    def _settle(self, pi, x, y, ang, geoms, boxes, mode):
        """Exact pose for one found on the pixel grid: step off whatever is too close, then let the part go like a rigid
        body. It sinks towards the mode's pull; where a neighbour, the rim or the post holds it, it slides along that
        contact (a part that may take any angle also turns about it), until its contacts leave it no way down.
        -> (x, y, angle), or None when it cannot fit there."""
        cfg, fine, bxy, L, pull = self.cfg, self.fine[pi], self.fxy[pi], self.span[pi], PULL[mode]
        free = self.step[pi] == FREE and self.geo(pi)[2] > 0  # a disc has nothing to gain from turning

        def look(x, y):  # outlines that any turn and LOOK mm of sliding can reach, and the distance to each beyond the spacing
            q, bb = L + cfg.spacing + max(self.more) + LOOK, boxes[:len(geoms)]
            ks = np.flatnonzero((bb[:, 0] < x + q) & (bb[:, 2] > x - q) & (bb[:, 1] < y + q) & (bb[:, 3] > y - q))
            return np.array([geoms[k] for k in ks], dtype=object), np.maximum(bb[ks, 4], self.more[pi])

        z = self.zones[pi]  # a part kept in a zone stops at its border instead of sinking out of it
        keep = lambda x, y: not z or inside(z, x + _NEAR[:, 0], y + _NEAR[:, 1], cfg).all()
        near = look(x, y)
        at = self._off(pi, x, y, ang, near, 2 * cfg.res)  # pixels only come close
        if at is None or not keep(*at):
            return None
        (x, y), (x0, y0), (xq, yq) = at, at, at
        U = lambda x, y, a: pull(_turn(bxy, a) + (x, y))
        u, t, e = U(x, y, ang), 8.0, 1e-3
        for _ in range(60):
            g, xy = _at(fine, x, y, ang), _turn(bxy, ang) + (x, y)
            # contacts: outline points on a limit, each as (direction that opens it, point). Corners of both outlines
            # count, so that two edges lying flat against each other hold the part at both ends
            over, back, at = self._rim(xy)
            hold = [(back[k] / np.hypot(*back[k]), at[k]) for k in np.flatnonzero(over > -0.05)]
            turn = free and (bool(hold) or ang % 90 > 1e-6)  # on the rim, or tilted already: elsewhere a square part stays square
            if cfg.post > 0 and shapely.distance(g, ORIGIN) < self.r_in + 0.05:
                q = np.array(shapely.shortest_line(ORIGIN, g).coords[1])
                hold.append((q / np.hypot(*q), q))
            others, more = near
            if len(others):
                mine = shapely.points(xy)
                for k in np.flatnonzero(shapely.distance(g, others) - more < self.gap + 0.05):
                    o, lim = others[k], self.gap + more[k] + 0.05
                    theirs = shapely.points(shapely.get_coordinates(o))
                    for a, b in [(o, p) for p in mine[shapely.distance(mine, o) < lim]] + [(p, g) for p in theirs[shapely.distance(theirs, g) < lim]]:
                        (ax, ay), (bx, by) = shapely.shortest_line(a, b).coords
                        hold.append((np.array([bx - ax, by - ay]) / math.hypot(bx - ax, by - ay), np.array([bx, by])))
            # everything as 3-vectors (dx, dy, turn in mm at the part's far end)
            A = [np.array([n[0], n[1], (n[1] * (p[0] - x) - n[0] * (p[1] - y)) / L if turn else 0.0]) for n, p in hold]
            gu = np.array([(U(x + e, y, ang) - u) / e, (U(x, y + e, ang) - u) / e, (U(x, y, ang + math.degrees(e / L)) - u) / e if turn else 0.0])
            # the steepest way down that no contact opposes: free fall, sliding on one contact, or on two
            ways = [-gu] + [-gu + (gu @ a) * a / (a @ a) for a in A]
            ways += [-(gu @ c) * c / (c @ c) for i in range(len(A)) for j in range(i) for c in [np.cross(A[i], A[j])] if c @ c > 1e-12]
            d = max((w for w in ways if all(a @ w > -1e-7 for a in A)), key=lambda w: w @ w, default=None)
            if d is None or d @ d < 1e-6:
                break  # at rest
            d = d / math.sqrt(d @ d)
            while t > 0.02:
                nx, ny, na = x + t * d[0], y + t * d[1], ang + math.degrees(t * d[2] / L)
                # contacts curve under a straight step: put it back on them
                fix = self._off(pi, nx, ny, na, near, 0.3 * t + 0.02) if abs(nx - x0) + abs(ny - y0) <= SLIDE else None
                if fix is not None and keep(*fix) and U(*fix, na) < u - 1e-3 * t:
                    (x, y), ang, u, t = fix, na, U(*fix, na), min(2 * t, 8.0)
                    break
                t /= 2
            else:
                break
            if abs(x - xq) + abs(y - yq) > LOOK - 8:
                near, xq, yq = look(x, y), x, y
        return x, y, ang % 360

    def _stamp(self, pics, pi, x, y, ang):
        """Draw the grown part into every pixel picture where it really went. -> the pixel window (r0, r1, c0, c1) it touched in its own."""
        for more in sorted(pics, key=lambda m: m == self.more[pi]):  # its own comes last
            rings = [np.round(((_turn(r, ang) + (x, y)) / self.cfg.res + self.c) * 16).astype(np.int32) for r in self.geo(pi, max(more, self.more[pi]))[1]]
            cv2.fillPoly(pics[more], rings, 1.0, shift=4)  # even-odd fill keeps holes open
        lo, hi = np.min([r.min(0) for r in rings], 0) // 16, np.max([r.max(0) for r in rings], 0) // 16 + 2
        return max(int(lo[1]), 0), min(int(hi[1]), self.n[1]), max(int(lo[0]), 0), min(int(hi[0]), self.n[0])

    def _put(self, plate, pi, mode, is_fai, todo, rots):
        """Place up to `todo` copies of part pi on the plate in one of the rotations `rots`, best score first. -> number placed."""
        pics, placed, geoms, boxes = plate
        occ = pics[self.more[pi]]
        rots, res, n0, free, ok = rots if todo > 0 else [], self.cfg.res, todo, self.step[pi] == FREE and self.round, self.allowed(pi)
        S = {b: s for b, r in enumerate(rots) for s in [self._score(occ, r, mode, free, ok=ok)] if s is not None}
        low = {b: float(s.min()) for b, s in S.items()}  # best score per rotation
        while todo > 0:
            low = {b: v for b, v in low.items() if v < np.inf}
            if not low:
                break  # no room on this plate; the rest goes to the next one
            a = min(low, key=low.get)
            ang, _, i0, j0, _ = rots[a]
            i, j = np.unravel_index(int(S[a].argmin()), S[a].shape)
            # pixels only come close: the exact outlines decide, so no layout ever breaks the spacing
            pose = self._settle(pi, float(j - j0 - self.c[0]) * res, float(i - i0 - self.c[1]) * res, ang, geoms, boxes, mode)
            if pose is None:
                S[a][i, j] = np.inf
                low[a] = float(S[a].min())
                continue
            pose = tuple(round(v, 3) for v in pose)
            win = self._stamp(pics, pi, *pose)  # keep the pixel picture in step with where the part really went
            placed.append({"part": pi, "x": pose[0], "y": pose[1], "angle": pose[2], "fai": is_fai})
            boxes[len(geoms)] = *(g := _at(self.fine[pi], *pose)).bounds, self.more[pi]
            geoms.append(g)
            todo -= 1
            for b in low if todo else ():
                self._score(occ, rots[b], mode, free, S[b], win, ok)
                low[b] = float(S[b].min())
        return n0 - todo

    def fill(self, left, fai, order, mode="left", steps=None, zones=None, holes=None, gaps=None):
        """Fill one plate from the counts in left/fai (both updated). steps: {part index: rot_step} for this plate only.
        What an operator's rules say of a part, and so of its mirrored pieces too: zones: {part: zone} its centroid must
        stay in; holes: {part: may others go inside its holes}, instead of cfg.use_holes; gaps: {part: mm to the others},
        instead of Part.gap. -> placements."""
        said = lambda rule, i, usual: (rule or {}).get(i % self.kinds, usual)
        self.step = [(steps or {}).get(i, p.rot_step) for i, p in enumerate(self.parts)]
        self.zones = [said(zones, i, None) for i in range(len(self.parts))]
        self.holes = [said(holes, i, self.cfg.use_holes) for i in range(len(self.parts))]
        self.more = [max(said(gaps, i, p.gap) - self.cfg.spacing, 0.0) for i, p in enumerate(self.parts)]  # mm beyond the spacing
        # one pixel picture per distance in use: in each, what lies on the plate is grown by what a part of that distance
        # has to keep from it, so that the parts being placed are grown by half the spacing whatever their distance
        plate = ({more: self.base.copy() for more in {self.more[i] for i in order}}, [], [], np.zeros((sum(left.values()), 5)))
        for pi, md, is_fai in [(i, "center_out", True) for i in order if fai[i]] + [(i, mode, False) for i in order]:
            # square to the plate first; copies that do not fit may tilt. A part free to take any angle picks among all at once
            for rots in [self.rots(pi) + self.rots(pi, True)] if self.step[pi] == FREE and self.round else [self.rots(pi), self.rots(pi, True)]:
                k = self._put(plate, pi, md, is_fai, fai[pi] if is_fai else left[pi], rots)
                left[pi] -= k
                fai[pi] -= k * is_fai
        return plate[1]


_N = None  # the engine of a pool worker


def _init(parts, cfg):
    global _N
    cv2.setNumThreads(1)  # one core per process: OpenCV's own threads would only fight the other workers
    _N = Nester(parts, cfg)


def _task(a, eng=None):
    """Fill one plate under one strategy. a = (left, fai, order, mode, steps, tag, lim); lim is what the operator's
    rules ask of every plate: {"zone", "holes", "gap": as fill() takes them, "most": {part: pieces a plate at most},
    "apart": [parts that must not share a plate]}, a part's mirrored pieces being pieces of it.
    -> (what is left over, right edge of the plate if nothing is left, placements, left, fai, strategy)."""
    eng, left, fai, lim = eng or _N, dict(a[0]), dict(a[1]), a[6]
    cap = dict(lim["most"])
    for g in lim["apart"]:  # of parts that must not share a plate, this plate is for the first in the strategy's order
        cap.update({k: 0 for k in list(dict.fromkeys(i % eng.kinds for i in a[2] if i % eng.kinds in g))[1:]})
    wait = {}  # pieces kept for a later plate
    for i in a[2]:
        if (k := i % eng.kinds) in cap:
            wait[i] = max(left[i] - cap[k], 0), max(fai[i] - cap[k], 0)
            left[i], fai[i] = left[i] - wait[i][0], fai[i] - wait[i][1]
            cap[k] -= left[i]
    placed = eng.fill(left, fai, *a[2:5], lim["zone"], lim["holes"], lim["gap"])
    for i, (n, f) in wait.items():
        left[i], fai[i] = left[i] + n, fai[i] + f
    # what is left is measured by its convex hulls, not its area: an arc or a hollow part takes the room of its hull
    # wherever it goes, so the plate that takes those leaves an easier rest than one that is merely fuller. On the past
    # jobs this left 1.4 points more room on the last plate than counting area did
    over = sum(n * eng.parts[i].poly.convex_hull.area for i, n in left.items())
    edge = max((_at(eng.fine[p["part"]], p["x"], p["y"], p["angle"]).bounds[2] for p in placed), default=0.0)
    return over, 0.0 if over else edge, placed, left, fai, a[2:6]


def _ideas(parts, left, n, rng, best=None, first=()):
    """n strategies (order, mode, steps, tag) for the next plate: the plain orders first, then shuffles, or - once a
    best one is known - small changes to it, with the parts in `first` moved to the front."""
    ids = [i for i in left if left[i]]
    area = {i: parts[i].poly.area for i in ids}
    if best:
        out, (order, mode, steps, tag) = [], best
        while len(out) < n:  # neighbours of the best: a few parts change rank, sometimes the biggest may turn or not
            rank = {i: k + rng.normal(0, 1.5) for k, i in enumerate(order)}
            rank.update({i: -1.0 for i in first if rng.random() < 0.7})  # what stayed off the plate goes on first
            s = dict(steps)
            if rng.random() < 0.25:
                i = max(ids, key=area.get)
                s.pop(i) if i in s else s.update({i: FREE})
            out.append((sorted(ids, key=lambda i: rank.get(i, 0)), mode, s, "near"))
        return out
    box = {i: parts[i].poly.minimum_rotated_rectangle for i in ids}
    hull = {i: parts[i].poly.convex_hull.area for i in ids}
    big = sorted(ids, key=lambda i: -area[i])
    wide = {i: FREE for i in ids if box[i].length > 600}  # 150 mm a side: parts large enough for the rim's curve to matter
    out = [(big, "left", {}, "area"), (sorted(ids, key=lambda i: -hull[i]), "left", {}, "bulk"),
           (sorted(ids, key=lambda i: -box[i].area), "left", {}, "box"), (sorted(ids, key=lambda i: -box[i].length), "left", {}, "length"),
           (big, "left", {i: FREE for i in big[:1]}, "turn"), (big, "left", wide, "turn"),
           (big, "center_out", {}, "centre"), (big, "edge_in", {}, "rim")][:n]
    while len(out) < n:  # shuffles: sizes within a factor of two swap places readily
        key = {i: math.log((hull if rng.random() < 0.25 else area)[i]) + rng.normal(0, 0.7) for i in ids}
        out.append((sorted(ids, key=lambda i: -key[i]), "left", wide if rng.random() < 0.2 else {}, "shuffle"))
    return out


def _arrange(order, rules, lim, kinds):
    """A strategy's order under the operator's rules: the parts to place first go to the front, after them the parts
    kept to a zone (the zone is theirs: the others take what they leave of it) or to so many a plate (every plate has
    to take its share, or the last pieces need plates of their own), and those to place last go to the end; then parts
    to keep together move as one block to where the earliest of them stood. Mirrored pieces go where their part goes."""
    first, last = rules.get("first", ()), rules.get("last", ())
    rank = lambda k: 0 if k in first else 3 if k in last else 1 if lim["zone"].get(k, "-")[0] != "-" or k in lim["most"] else 2
    order = sorted(order, key=lambda i: rank(i % kinds))
    for g in rules.get("together", ()):
        g = [i for i in order if i % kinds in g]
        k = order.index(g[0]) if g else 0
        order = order[:k] + g + [i for i in order[k:] if i not in g]
    return order


def workers(parts, cfg, n):
    """A pool of n processes that each hold the engine for this job; pass it to solve()."""
    return ProcessPoolExecutor(n, initializer=_init, initargs=(parts, cfg))


def solve(parts, cfg, tries=TRIES, pool=None, rules=None, seed=0):
    """Nest a whole job plate by plate. Every plate is filled under `tries` strategies and the one that leaves the least
    kept (a plate that leaves only a little over is searched further, rather than open another plate for it); once
    everything fits on one more plate that plate is the last, and it is chosen with the plate before it for the smallest
    reach to the right (the last plate is topped up later, so what counts is the room it leaves in one piece). A job
    that still ends on a plate with only a few parts came that close to one plate fewer: it is nested again under
    other seeds.
    pool: from workers(); without one the strategies run one after another in this process.
    rules: what the operator asked for, by part index; every strategy keeps to them, so the search goes on as before
    inside them. {"first": [i], "last": [i]: placed before / after the others on every plate; "together": [[i, j]]:
    placed one after another; "turn": {i: rot_step}; "zone": {i: zone}: only there (see inside()), the rest waits for
    the next plate; "centre": {i: n}: centre pieces, instead of Part.fai; "most": {i: n}: n pieces a plate at most;
    "apart": [[i, j]]: never on the same plate; "holes": {i: bool}: others may go inside its holes or not, instead of
    cfg.use_holes; "mirror": {i: n}: mirrored pieces, instead of Part.mirror; "gap": {i: mm}: distance to every other
    part, instead of Part.gap}. Zones, "most" and "apart" are firm and cost plates. One that cannot be kept (not one
    piece fits the zone, more plates than max_plates) or that keeps the job from finishing is let go, and so is a
    distance: what was kept of these is in the result, and report() says what became of each rule.
    -> {"plates": [placements], "unplaced": {name: n}, "picks": [per plate: what won], "tried": n, "seconds": s, "firm": lim}"""
    t0, tried, salt, own, rules = time.time(), 0, 0, Nester(parts, cfg), rules or {}
    parts, kinds = own.parts, own.kinds  # from here on with every part a second time, the other way up
    run = pool.map if pool else lambda f, a: [f(x, own) for x in a]
    turn = {j: step for i, step in rules.get("turn", {}).items() for j in (i, i + kinds)}
    core, holes, flip = rules.get("centre", {}), rules.get("holes", {}), rules.get("mirror", {})
    lim = {"zone": {i: z for i, z in rules.get("zone", {}).items() if own.fill({i: 1}, {i: 0}, [i], "left", turn, {i: z}, holes)},
           "most": {i: n for i, n in rules.get("most", {}).items() if n * cfg.max_plates >= parts[i].qty},
           "apart": list(rules.get("apart", ())), "holes": holes, "gap": rules.get("gap", {})}
    firm = lambda: lim["zone"] or lim["most"] or lim["apart"]
    # one fill as _task takes it, the rules laid over the strategy
    task = lambda left, fai, order, mode, steps, tag: (left, fai, _arrange(order, rules, lim, kinds), mode, {**steps, **turn}, tag, lim)
    few = NEARLY * math.prod(cfg.size)
    area = lambda placed: sum(parts[p["part"]].poly.area for p in placed)

    def search(left, fai, k, n, res=()):
        """Results of n strategies for plate k from these counts, best first: least left over, then smallest reach.
        Given earlier results it carries on from them: every new strategy is then a change to the best so far."""
        nonlocal tried
        rng, res = np.random.default_rng((seed + salt, k) + ((len(res),) if res else ())), list(res)
        best = res[0] if res else None
        ideas = _ideas(parts, left, n, rng, best and best[5], [i for i in best[3] if best[3][i]] if best else ())
        tried += len(ideas)
        return sorted(res + list(run(_task, [task(left, fai, *s) for s in ideas])), key=lambda r: r[:2])

    def nest():
        """The whole job, plate after plate. -> (plates, what won each, counts left unplaced)."""
        left = {i: p.qty for i, p in enumerate(parts[:kinds])}
        fai = {i: min(core.get(i, p.fai), p.qty) for i, p in enumerate(parts[:kinds])}
        for i, p in enumerate(parts[:kinds]):
            if n := min(flip.get(i, p.mirror), p.qty):  # the centre pieces are the ones the right way up, as far as there are any
                left[i], left[i + kinds] = p.qty - n, n
                fai[i], fai[i + kinds] = min(fai[i], p.qty - n), max(fai[i] - p.qty + n, 0)
        plates, picks, before = [], [], None
        while any(left.values()) and len(plates) < cfg.max_plates:
            res = search(left, fai, len(plates), tries)
            for _ in range(3):  # nearly done: what is left over would fit a corner of this plate, so try harder before opening another
                if not 0 < res[0][0] < few:
                    break
                res = search(left, fai, len(plates), tries, res)
            if not res[0][2]:
                break  # nothing fits an empty plate
            if res[0][0] < few and before:
                # (nearly) everything fits: this is the last plate, or should be. The best plate before it is not always the
                # one that leaves the easiest or most compact rest (a few bulky parts reach further than many small ones), so
                # every way that plate was tried gets a plain last plate, and the best of those a search of its own (three of
                # them, as before, came to the same plates on the past jobs)
                big = lambda rest: sorted((i for i in rest if rest[i]), key=lambda i: -parts[i].poly.area)
                plain = list(run(_task, [task(alt[3], alt[4], big(alt[3]), "left", {}, "area") for alt in before]))
                alt = min(zip(plain, before), key=lambda t: t[0][:2])[1]
                end = search(alt[3], alt[4], len(plates), max(tries // 2, 1))
                if end[0][:2] < res[0][:2]:
                    res, plates[-1], picks[-1] = end, alt[2], alt[5]
            plates.append(res[0][2])
            picks.append(res[0][5])
            left, fai, before = res[0][3], res[0][4], res
        return plates, picks, left

    worth = lambda r: (sum(r[2].values()), len(r[0]), area(r[0][-1]) if r[0] else 0)  # parts unplaced, plates, load of the last
    best = nest()
    if (firm() or lim["gap"]) and any(best[2].values()):  # the rules took more plates than there are: the job comes first
        lim.update(zone={}, most={}, apart=[], gap={})
        best = nest()
    # search() draws from seed + salt; one or two tries are fixed orders. Under a firm rule the last plate is short
    # because the rule held parts back, not because the job nearly fitted a plate fewer: no seed mends that
    for salt in range(1000, 1000 * AGAIN + 1, 1000) if tries > 2 and not firm() else ():
        # a last plate with next to nothing on it is not worth a furnace run, and the job came that close to a plate fewer:
        # it is nested again under another seed. The plates before are as full as they get (the few parts go onto none of
        # them, and nesting only the last ones again never helped), but on the tightest past job four seeds in ten fit,
        # with 14 strategies a plate as with 32: so the strategies are few and the seeds many
        if len(best[0]) < 2 or area(best[0][-1]) >= few:
            break
        best = min(best, nest(), key=worth)
    plates, picks, left = best
    for p in (p for placed in plates for p in placed if p["part"] >= kinds):
        p.update(part=p["part"] - kinds, mirror=True)
    return {"plates": plates, "unplaced": {p.name: n for i, p in enumerate(parts[:kinds]) if (n := left[i] + left.get(i + kinds, 0))}, "tried": tried,
            "picks": [{"mode": p[1], "free": sorted({i % kinds for i in p[2]}), "by": p[3], "order": [i % kinds for i in p[0]]} for p in picks],
            "seconds": round(time.time() - t0, 2), "firm": lim}


def place(part, p):
    """Part polygon at a placement, in plate coordinates (plate centre = origin)."""
    return _at(part.poly, p["x"], p["y"], p["angle"], -1 if p.get("mirror") else 1)


def zone(p, cfg):
    """'centre' inside the centre-zone radius, else sector A/B/C between the plate's three divider lines; '' on a sheet."""
    if cfg.shape == "rect":
        return ""
    if math.hypot(p["x"], p["y"]) <= cfg.fai_radius:
        return "centre"
    return "ABC"[int(((math.degrees(math.atan2(p["y"], p["x"])) - SECTOR_START) % 360) // 120)]


def _free(cfg, x):
    """Share (%) of the plate right of x mm: the room a plate packed to the left still has in one piece."""
    t = max(-1.0, min(1.0, 2 * x / cfg.size[0]))
    if cfg.shape == "rect":
        return 50 * (1 - t)
    return 100 * (math.acos(t) - t * math.sqrt(1 - t * t)) / math.pi


def _kept(result, parts, cfg, rules, near):
    """One row per rule of the operator: what it asked of which parts, whether the layout keeps it (why: "room" when a
    firm rule or a distance was let go for lack of it) and the plates those parts are on; for a number of pieces (centre,
    mirror) the plates of those pieces. near: {part: mm to its nearest neighbour}."""
    at, orders, firm = {}, [p["order"] for p in result["picks"]], result.get("firm") or {"zone": {}, "most": {}, "apart": [], "gap": {}}
    zones = firm["zone"]
    for k, placed in enumerate(result["plates"]):
        for p in placed:
            at.setdefault(p["part"], []).append((k + 1, p))
    every = lambda ids, test: all(test(p) for i in ids for _, p in at.get(i, []))
    row = lambda kind, ids, ok, **more: {"kind": kind, "parts": [parts[i].name for i in ids], "ok": bool(ok),
                                         "plates": sorted({k for i in ids for k, _ in at.get(i, [])}), **more}
    lead = lambda o, ids: [i in ids for i in o]
    first, last = rules.get("first", []), rules.get("last", [])
    rows = [row("first", first, all(sorted(lead(o, first), reverse=True) == lead(o, first) for o in orders))] if first else []
    rows += [row("last", last, all(sorted(lead(o, last)) == lead(o, last) for o in orders))] if last else []
    for g in rules.get("together", []):  # one after another: between the first and the last of them in an order, nothing else
        runs = ["".join(".x"[i in g] for i in o).strip(".") for o in orders]
        rows.append(row("together", g, "." not in "".join(runs)))
    for z in sorted(set(rules.get("zone", {}).values())):
        ids = [i for i, v in rules["zone"].items() if v == z]
        gone = [i for i in ids if i not in zones]
        rows.append(row("zone", ids, not gone and every(ids, lambda p: inside(z, p["x"], p["y"], cfg)), zone=z, why="room" if gone else ""))
    for step in sorted(set(rules.get("turn", {}).values())):
        ids = [i for i, v in rules["turn"].items() if v == step]
        rows.append(row("turn", ids, every(ids, lambda p: min(p["angle"] % step, -p["angle"] % step) < 1e-6), step=step))
    for i, n in rules.get("centre", {}).items():
        on = [k for k, p in at.get(i, []) if p["fai"] and zone(p, cfg) == "centre"]
        rows.append(row("centre", [i], len(on) == min(n, parts[i].qty), n=n, plates=sorted(set(on))))
    for i, n in rules.get("mirror", {}).items():
        on = [k for k, p in at.get(i, []) if p.get("mirror")]
        rows.append(row("mirror", [i], len(on) == min(n, parts[i].qty), n=n, plates=sorted(set(on))))
    for mm in sorted(set(rules.get("gap", {}).values())):
        ids = [i for i, v in rules["gap"].items() if v == mm]
        gone = [i for i in ids if i not in firm["gap"]]
        rows.append(row("gap", ids, not gone and all(near.get(i, mm) >= mm - 0.05 for i in ids), mm=mm, why="room" if gone else ""))
    count = lambda i, k: sum(q == k for q, _ in at.get(i, []))  # pieces of part i on plate k
    for i, n in rules.get("most", {}).items():
        rows.append(row("most", [i], i in firm["most"] and all(count(i, k) <= n for k, _ in at.get(i, [])), n=n, why="" if i in firm["most"] else "room"))
    for g in rules.get("apart", []):
        alone = all(sum(count(i, k) > 0 for i in g) < 2 for k in range(1, len(result["plates"]) + 1))
        rows.append(row("apart", g, g in firm["apart"] and alone, why="" if g in firm["apart"] else "room"))
    for i, open in rules.get("holes", {}).items():  # closed holes are checked on the layout: nothing lies inside the part's outer line
        empty = True
        for placed in () if open else result["plates"]:
            geoms = np.array([place(parts[p["part"]], p) for p in placed], dtype=object)
            for k in [k for k, p in enumerate(placed) if p["part"] == i]:
                solid = unary_union([Polygon(g.exterior) for g in getattr(geoms[k], "geoms", [geoms[k]])])
                empty &= not shapely.intersects(solid, np.delete(geoms, k)).any()
        rows.append(row("holes" if open else "solid", [i], empty))
    return rows


def report(result, parts, cfg, rules=None):
    """Add per-plate stats, zone counts, an exact (non-raster) check of spacing and plate bounds, and what became of
    the operator's rules."""
    w, h = cfg.size
    plate_area = w * h  # of a round plate too: the NX definition (bounding square of the stock), so numbers compare with NX reports
    ring = box(cfg.edge - w / 2, cfg.edge - h / 2, w / 2 - cfg.edge, h / 2 - cfg.edge) if cfg.shape == "rect" else Point(0, 0).buffer(w / 2 - cfg.edge, 256)
    if cfg.post > 0:  # no post, no keep-out: the centre is plate like the rest
        ring = ring.difference(Point(0, 0).buffer(cfg.post / 2 + cfg.edge, 64))
    keys = ("total", *(() if cfg.shape == "rect" else ("centre", "A", "B", "C")), "fai", "mirror")
    said = result.get("firm", {}).get("gap", {})
    need = [max(said.get(i, p.gap), cfg.spacing) for i, p in enumerate(parts)]  # mm each part has to keep from the others
    stats, near = [], {}
    for placed in result["plates"]:
        geoms = [place(parts[p["part"]], p) for p in placed]
        tree, gap, clear = STRtree(geoms), math.inf, True
        for i, g in enumerate(geoms):
            for j in tree.query(g.buffer(2 * max(need))):
                if j > i:
                    a, b, d = placed[i]["part"], placed[j]["part"], g.distance(geoms[j])
                    gap, near[a], near[b] = min(gap, d), min(near.get(a, d), d), min(near.get(b, d), d)
                    clear &= d >= max(need[a], need[b]) - 0.05
        counts = {}
        for p in placed:
            p["zone"] = zone(p, cfg)
            row = counts.setdefault(parts[p["part"]].name, dict.fromkeys(keys, 0))
            row["total"] += 1
            if p["zone"]:
                row[p["zone"]] += 1
            row["fai"] += p["fai"]
            row["mirror"] += p.get("mirror", False)
        stats.append({
            "count": len(placed),
            "utilization": round(100 * sum(g.area for g in geoms) / plate_area, 2),
            "free": round(_free(cfg, max(g.bounds[2] for g in geoms)), 1),
            "min_gap": None if gap == math.inf else round(gap, 2),
            "clear": clear,  # every two parts are as far apart as they have to be
            "in_bounds": all(ring.buffer(0.5).contains(g) for g in geoms),
            "fai_outside": sum(1 for p in placed if p["fai"] and p["zone"] != "centre"),
            "counts": counts,
        })
    result["stats"] = stats
    result["placed"] = sum(s["count"] for s in stats)
    result["rules"] = _kept(result, parts, cfg, rules or {}, near)
    result["valid"] = all(s["in_bounds"] and s["clear"] for s in stats)
    return result


def rank_key(r):
    """Fewer leftovers, then fewer plates, then the most room left on the last plate (it is topped up later)."""
    last = r["stats"][-1] if r["stats"] else {"free": 100, "utilization": 0}
    return (sum(r["unplaced"].values()), len(r["plates"]), -last["free"], last["utilization"])
