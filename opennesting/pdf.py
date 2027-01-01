"""PDF report of one nesting solution: summary, part table, one page per plate."""
import colorsys
import io
import math
import os
import re
from bisect import bisect
from functools import lru_cache
from pathlib import Path

import numpy as np
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).parent.parent
COPY = "Copyright (c) 2026 zhichen-v"
W, H, M = 595, 842, 48  # A4 in points, page margin
CW = W - 2 * M
TXT = {
    "zh": dict(title="純化爐排版報告", doc="{} 排版報告", plates="爐數", parts="件數", left="未排入", avg="平均利用率 %", free="末爐空位 %", gap="最小間距 mm",
               cond="料盤 Ø{:g}   中心孔 Ø{:g}   間距 {:g}   邊距 {:g}   中心區 R{:g}   mm", util="各爐利用率 %", sols="方案", algo="算法",
               utilcol="各爐利用率", gapcol="最小間距", sec="秒", over="總覽", pcs="件", items="工件", part="料號", wh="寬 × 高 mm", area="面積 cm²",
               perim="周長 mm", qty="數量", unp="未排", total="合計", plate="{} / {} 爐", utilp="利用率 %", right="右側空位 %", dist="分佈", centre="中心區", fai="中心",
               mirror="鏡像", away="安全距離 {:g}", said="排版指示", rule="限制", on="爐", no="未採用", room="放不下",
               rules={"first": "優先", "last": "最後", "together": "擺一起", "turn360": "不轉", "turn90": "只正交", "centre": "中心 {} 件", "mirror": "鏡像 {} 件", "gap": "距離至少 {:g} mm", "most": "每爐最多 {} 件",
                      "apart": "不同爐", "holes": "孔內排列", "solid": "孔內不排", "other": "其餘指示", "not": "不在{}"},
               zones={"centre": "中心區", "rim": "盤緣", "A": "A 區", "B": "B 區", "C": "C 區", "left": "左半", "right": "右半", "top": "上半", "bottom": "下半"}),
    "cn": dict(title="纯化炉排版报告", doc="{} 排版报告", plates="炉数", parts="件数", left="未排入", avg="平均利用率 %", free="末炉空位 %", gap="最小间距 mm",
               cond="料盘 Ø{:g}   中心孔 Ø{:g}   间距 {:g}   边距 {:g}   中心区 R{:g}   mm", util="各炉利用率 %", sols="方案", algo="算法",
               utilcol="各炉利用率", gapcol="最小间距", sec="秒", over="总览", pcs="件", items="工件", part="料号", wh="宽 × 高 mm", area="面积 cm²",
               perim="周长 mm", qty="数量", unp="未排", total="合计", plate="{} / {} 炉", utilp="利用率 %", right="右侧空位 %", dist="分布", centre="中心区", fai="中心",
               mirror="镜像", away="安全距离 {:g}", said="排版指示", rule="限制", on="炉", no="未采用", room="放不下",
               rules={"first": "优先", "last": "最后", "together": "摆一起", "turn360": "不转", "turn90": "只正交", "centre": "中心 {} 件", "mirror": "镜像 {} 件", "gap": "距离至少 {:g} mm", "most": "每炉最多 {} 件",
                      "apart": "不同炉", "holes": "孔内排列", "solid": "孔内不排", "other": "其余指示", "not": "不在{}"},
               zones={"centre": "中心区", "rim": "盘缘", "A": "A 区", "B": "B 区", "C": "C 区", "left": "左半", "right": "右半", "top": "上半", "bottom": "下半"}),
    "en": dict(title="Furnace Nesting Report", doc="{} nesting report", plates="Plates", parts="Parts", left="Unplaced", avg="Avg utilization %",
               free="Last free %", gap="Min gap mm", cond="Plate Ø{:g}   Hole Ø{:g}   Spacing {:g}   Edge {:g}   Centre R{:g}   mm",
               util="Utilization per plate %", sols="Solutions", algo="Algorithm", utilcol="Utilization", gapcol="Min gap", sec="s", over="Overview",
               pcs="pcs", items="Parts", part="Part", wh="W × H mm", area="Area cm²", perim="Perim. mm", qty="Qty", unp="Left", total="Total",
               plate="Plate {} / {}", utilp="Utilization %", right="Free on right %", dist="Distribution", centre="Centre", fai="Core",
               mirror="Mirrored", away="Clearance {:g}", said="Instruction", rule="Rule", on="Plates", no="Not kept", room="No room",
               rules={"first": "First", "last": "Last", "together": "Together", "turn360": "No rotation", "turn90": "Square only", "centre": "Core {}", "mirror": "Mirrored {}", "gap": "At least {:g} mm apart", "most": "At most {} a plate",
                      "apart": "Separate plates", "holes": "Holes used", "solid": "Holes kept empty", "other": "The rest", "not": "Not {}"},
               zones={"centre": "Centre", "rim": "Rim", "A": "Sector A", "B": "Sector B", "C": "Sector C", "left": "Left half", "right": "Right half", "top": "Top half", "bottom": "Bottom half"}),
    "ja": dict(title="純化炉ネスティングレポート", doc="{} ネスティングレポート", plates="プレート数", parts="部品数", left="未配置", avg="平均利用率 %", free="最終空き %", gap="最小間隔 mm",
               cond="プレート Ø{:g}   中心穴 Ø{:g}   間隔 {:g}   縁 {:g}   中心ゾーン R{:g}   mm", util="プレート別利用率 %", sols="配置案", algo="アルゴリズム",
               utilcol="プレート別利用率", gapcol="最小間隔", sec="秒", over="全体図", pcs="個", items="部品", part="品番", wh="幅 × 高さ mm", area="面積 cm²",
               perim="周長 mm", qty="数量", unp="未配置", total="合計", plate="プレート {} / {}", utilp="利用率 %", right="右側の空き %", dist="分布", centre="中心ゾーン", fai="中心",
               mirror="鏡像", away="安全距離 {:g}", said="配置指示", rule="ルール", on="プレート", no="不採用", room="入らない",
               rules={"first": "最初", "last": "最後", "together": "まとめる", "turn360": "回転なし", "turn90": "直交のみ", "centre": "中心 {} 個", "mirror": "鏡像 {} 個", "gap": "{:g} mm 以上離す", "most": "1 枚に {} 個まで",
                      "apart": "別プレート", "holes": "穴の中に配置", "solid": "穴の中は空ける", "other": "その他の指示", "not": "{}以外"},
               zones={"centre": "中心ゾーン", "rim": "縁", "A": "A ゾーン", "B": "B ゾーン", "C": "C ゾーン", "left": "左半分", "right": "右半分", "top": "上半分", "bottom": "下半分"}),
}

SHEET = {  # what a report on rectangular sheets says instead; in Chinese a plate is then 板, not 爐 (a furnace load)
    "zh": dict(title="排版報告", cond="板材 {:g} × {:g}   間距 {:g}   邊距 {:g}   mm"),
    "cn": dict(title="排版报告", cond="板材 {:g} × {:g}   间距 {:g}   边距 {:g}   mm"),
    "en": dict(title="Nesting Report", cond="Sheet {:g} × {:g}   Spacing {:g}   Edge {:g}   mm"),
    "ja": dict(title="ネスティングレポート", cond="板 {:g} × {:g}   間隔 {:g}   縁 {:g}   mm"),
}


def _words(lang, sheet):
    """The report's words."""
    lang = lang if lang in TXT else "zh"
    board = lambda v: {k: board(x) for k, x in v.items()} if isinstance(v, dict) else re.sub("[爐炉]", "板", v).replace("盤緣", "板緣").replace("盘缘", "板缘")
    return {**board(TXT[lang]), **SHEET[lang]} if sheet else TXT[lang]


def _hex(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))


# the dashboard's palette (static/index.html)
P = {k: _hex(v) for k, v in {50: "#F3F1EC", 100: "#EDEBE6", 200: "#D9D7D2", 300: "#BFBDB9", 400: "#A3A19D", 700: "#54524E", 800: "#3C3A36"}.items()}
TEXT, DIM, ACCENT, PLATE = _hex("#181818"), _hex("#6A6A6A"), _hex("#C8502D"), _hex("#FBFAF7")
ZONES = [("centre", ACCENT), ("A", _hex("#2a78d6")), ("B", _hex("#1baf7a")), ("C", _hex("#6250d6"))]


def color(i):
    """Same colour per part as the dashboard: hsl(i * 137.5, 55 %, 68 %)."""
    return colorsys.hls_to_rgb((i * 137.5 % 360) / 360, .68, .55)


def _latin():
    """Geist (DESIGN.md) for every string it can spell; static/fonts holds its Latin subset at two weights."""
    return [ROOT / "static" / "fonts" / f"Geist-{w}.ttf" for w in (400, 600)]


@lru_cache
def _fonts(family):
    """(regular, semibold) font files of "TC", "SC" or "JP": 思源黑體 (Noto Sans) when Windows has it, else the one every Windows has
    (微軟正黑體, 微软雅黑, 游ゴシック), else Geist."""
    d = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    vf = d / f"NotoSans{family}-VF.ttf"
    if vf.exists():
        out = []
        for w in (400, 600):
            f = Path(os.environ.get("NESTING_DATA") or ROOT) / "output" / ".fonts" / f"NotoSans{family}-{w}.ttf"
            if not f.exists():  # the system file is a variable font that renders Thin as is; cutting a weight takes ~7 s, once
                from fontTools.ttLib import TTFont as Font
                from fontTools.varLib import instancer
                f.parent.mkdir(parents=True, exist_ok=True)
                instancer.instantiateVariableFont(Font(vf), {"wght": w}).save(f)
            out.append(f)
        return tuple(out)
    own = [d / f for f in {"TC": ("msjh.ttc", "msjhbd.ttc"), "SC": ("msyh.ttc", "msyhbd.ttc"), "JP": ("YuGothR.ttc", "YuGothB.ttc")}[family]]
    if all(f.exists() for f in own):
        return tuple(own)
    return tuple(_latin())


@lru_cache
def _face(name, file):
    """One face, registered with ReportLab once. A report embeds only the glyphs it uses, and only of the faces it uses."""
    f = TTFont(name, str(file))
    f.face.name = name.encode()  # both weights of a family carry the same name in their files, and ReportLab embeds one file per name
    pdfmetrics.registerFont(f)
    return f


def _faces(lang):
    """A report's faces, regular and semibold by turns, in the order they are tried: a Japanese or a simplified Chinese one has its own
    face before the traditional Chinese, which spells what that one lacks."""
    own = {"ja": "JP", "cn": "SC"}.get(lang)
    files = {"geist": _latin(), **({own: _fonts(own)} if own else {}), "cjk": _fonts("TC")}
    return [_face(name + bold, f) for name, two in files.items() for bold, f in zip(("", "bold"), two)]


def _rings(poly, tol):
    g = poly.simplify(tol)
    return [np.asarray(r.coords) for p in getattr(g, "geoms", [g]) for r in (p.exterior, *p.interiors)]


class _Shape:
    """What one page holds, kept until the report is written: the footer needs the page count.
    Coordinates are points from the top left corner; a page writes its drawings first, then its text on top."""

    def __init__(self):
        self.paths, self.texts, self.cur = [], [], []

    def draw_line(self, p, q):
        self.cur.append(("poly", [p, q]))

    def draw_polyline(self, pts):
        self.cur.append(("poly", pts))

    def draw_circle(self, c, r):
        self.cur.append(("circle", c, r))

    def draw_rect(self, x, y, w, h, radius):
        self.cur.append(("rect", x, y, w, h, radius))

    def finish(self, fill=None, color=None, width=1, dashes=()):
        """Everything drawn since the last finish becomes one path with this fill (even-odd) and stroke."""
        self.paths.append((self.cur, fill, color, width, dashes))
        self.cur = []

    def write(self, c):
        for segs, fill, color, width, dashes in self.paths:
            p = c.beginPath()
            for kind, *a in segs:
                if kind == "poly":
                    p.moveTo(a[0][0][0], H - a[0][0][1])
                    for x, y in a[0][1:]:
                        p.lineTo(x, H - y)
                elif kind == "circle":
                    p.circle(a[0][0], H - a[0][1], a[1])
                else:
                    x, y, w, h, radius = a
                    p.roundRect(x, H - y - h, w, h, radius)
            if fill is not None:
                c.setFillColorRGB(*fill)
            if color is not None:
                c.setStrokeColorRGB(*color)
                c.setLineWidth(width)
                c.setDash(list(dashes))
            c.drawPath(p, stroke=int(color is not None), fill=int(fill is not None), fillMode=0)
        for x, y, s, font, size, color, mode, rot in self.texts:
            c.saveState()
            c.translate(x, H - y)
            c.rotate(rot)
            t = c.beginText(0, 0)
            t.setFont(font, size)
            t.setFillColorRGB(*color)
            t.setTextRenderMode(mode)
            t.textOut(s)
            c.drawText(t)
            c.restoreState()


class _Pdf:
    def __init__(self, job, title, lang):
        self.job, self.title, self.font, self.pages = job, title, _faces(lang), []
        self.page()

    def page(self, title=None):
        self.sh, self.y = _Shape(), M
        self.pages.append(self.sh)
        if title:
            self.text(M, self.y + 18, title, 20, bold=True)
            self.y += 40

    def need(self, h):
        if self.y + h > H - M:
            self.page()
            return True

    def text(self, x, y, s, size=9, c=TEXT, bold=False, align=0, mode=0, latin=False, rot=0):
        """y = baseline; align 0 left, 1 centre, 2 right; rot = degrees anticlockwise. latin: built-in Helvetica,
        which every reader has: the copyright mark stays searchable whatever happens to the embedded fonts."""
        s = str(s)
        name = "Helvetica" if latin else self.face(s, bold)
        self.sh.texts.append((x - pdfmetrics.stringWidth(s, name, size) * align / 2, y, s, name, size, c, mode, rot))

    def face(self, s, bold):
        """Name of the font for s: the first face that has every character, else the one with the most Chinese."""
        faces = self.font[bold::2]
        return next((f for f in faces if all(ord(ch) in f.face.charToGlyph for ch in s)), faces[-1]).fontName

    def width(self, s, size, bold=False):
        return pdfmetrics.stringWidth(str(s), self.face(str(s), bold), size)

    def fit(self, s, w, size=9, bold=False):
        while len(s) > 1 and self.width(s, size, bold) > w:
            s = s[:-2] + "…"
        return s

    def wrap(self, s, w, size=9):
        """s as lines no wider than w: a word stays whole unless it is wider than a line, Chinese breaks at any character."""
        out = []
        for line in s.splitlines():
            cur = ""
            for tok in re.findall(r"[!-~]+\s*|.[，。、；：！？）」]*", line):
                if cur and self.width((cur + tok).rstrip(), size) > w:
                    out.append(cur.rstrip())
                    cur = ""
                while self.width(tok.rstrip(), size) > w:
                    k = max(1, bisect(range(1, len(tok) + 1), w, key=lambda k: self.width(tok[:k], size)))
                    out.append(tok[:k])
                    tok = tok[k:]
                cur += tok
            out.append(cur.rstrip())
        return out

    def bar(self, x, y, w, h, fill):
        if w > 0 and h > 0:
            self.sh.draw_rect(x, y, w, h, min(.5 * min(w, h), 1.5))
            self.sh.finish(fill=fill)

    def h2(self, s):
        self.text(M, self.y + 12, s, 13, bold=True)
        self.y += 28

    def tiles(self, items):
        w = CW / len(items)
        for i, (v, label, *c) in enumerate(items):
            self.text(M + i * w, self.y + 20, v, 20, c[0] if c else TEXT, True)
            self.text(M + i * w, self.y + 34, label, 8, DIM)
        self.y += 56

    def part(self, rings, x, y, angle, k, cx, cy, fill, way=1):
        """A part outline placed at (x, y) mm on a drawing centred at (cx, cy) pt, k pt per mm. way -1: the other way up."""
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        for r in rings:
            X, Y = cx + (r[:, 0] * way * c - r[:, 1] * s + x) * k, cy - (r[:, 0] * way * s + r[:, 1] * c + y) * k
            self.sh.draw_polyline(list(zip(X.tolist(), Y.tolist())))
        self.sh.finish(fill=fill, color=P[700], width=.3)

    def thumb(self, part, rings, fill, x, y, w, h):
        """The part scaled into the box (x, y, w, h)."""
        a, b, c, d = part.poly.bounds
        k = min(w / (c - a), h / (d - b))
        self.part(rings, -(a + c) / 2, -(b + d) / 2, 0, k, x + w / 2, y + h / 2, fill)

    def frame(self, cx, cy, k, cfg):
        """The empty round plate."""
        R, r, sh = cfg.plate_d / 2, cfg.hole_d / 2, self.sh
        sh.draw_circle((cx, cy), R * k)
        sh.finish(fill=PLATE, color=P[300], width=.6)
        for rad, dash in ((cfg.fai_radius, (1, 3)), (R - cfg.edge, (3, 1.5)), (r + cfg.edge if r else 0, (3, 1.5))):
            if 0 < rad < R:
                sh.draw_circle((cx, cy), rad * k)
                sh.finish(color=P[300], width=.4, dashes=dash)
        for d in (90, 210, 330):
            c, s = math.cos(math.radians(d)), math.sin(math.radians(d))
            sh.draw_line((cx + r * c * k, cy - r * s * k), (cx + R * c * k, cy - R * s * k))
        sh.finish(color=P[200], width=.6)
        if r:
            sh.draw_circle((cx, cy), r * k)
            sh.finish(fill=P[50], color=P[300], width=.6)

    def sheet(self, cx, cy, k, cfg):
        """The empty rectangular sheet."""
        for d, look in ((0, dict(fill=PLATE, width=.6)), (cfg.edge, dict(width=.4, dashes=(3, 1.5)))):
            x, y = (cfg.plate_w / 2 - d) * k, (cfg.plate_h / 2 - d) * k
            if min(x, y) > 0 and (d or "fill" in look):
                self.sh.draw_polyline([(cx - x, cy - y), (cx + x, cy - y), (cx + x, cy + y), (cx - x, cy + y), (cx - x, cy - y)])
                self.sh.finish(color=P[300], **look)

    def plate(self, cx, cy, k, cfg, placed, parts, rings, big):
        """One plate about (cx, cy), k pt per mm."""
        sh, sheet = self.sh, cfg.shape == "rect"
        (self.sheet if sheet else self.frame)(cx, cy, k, cfg)
        for p in placed:
            self.part(rings[p["part"]], p["x"], p["y"], p["angle"], k, cx, cy, color(p["part"]), -1 if p.get("mirror") else 1)
        for p in placed:
            c, s, way = math.cos(math.radians(p["angle"])), math.sin(math.radians(p["angle"])), -1 if p.get("mirror") else 1
            a, b, e, f = parts[p["part"]].poly.bounds
            a, e = sorted((a * way, e * way))
            if p["fai"]:  # dashed frame round the part's own box, turned with the part
                box = [(a - 2, b - 2), (e + 2, b - 2), (e + 2, f + 2), (a - 2, f + 2), (a - 2, b - 2)]
                sh.draw_polyline([(cx + (x * c - y * s + p["x"]) * k, cy - (x * s + y * c + p["y"]) * k) for x, y in box])
                sh.finish(color=ACCENT, width=.8, dashes=(2, 1.2))
            if big and min(e - a, f - b) * k >= 8:  # the part's number, for prints without colour, and M on one to be turned over
                q = parts[p["part"]].poly.representative_point()
                x, y = q.x * way, q.y
                self.text(cx + (x * c - y * s + p["x"]) * k, cy - (x * s + y * c + p["y"]) * k + 2, f"{p['part'] + 1}{'M' if way < 0 else ''}", 5.5, align=1)
        if big and not sheet:
            R = cfg.plate_d / 2
            for t, d in (("A", 150), ("B", 270), ("C", 30)):
                self.text(cx + (R * k + 10) * math.cos(math.radians(d)), cy - (R * k + 10) * math.sin(math.radians(d)) + 3, t, 9, P[400], align=1)

    def table(self, cols, rows, foot=None, h=18):
        """cols: (header, width, align[, header colour]). A cell is text, (text, colour, bold) or a function(x, y, w, h) that draws itself."""
        def line(cells, c=TEXT, bold=False):
            x = M
            for v, (_, w, a, *hc) in zip(cells, cols):
                if callable(v):
                    v(x, self.y, w, h)
                elif v not in ("", None):
                    v, vc, vb = v if isinstance(v, tuple) else (v, hc[0] if hc and c == DIM else c, bold)
                    self.text(x + (0, (w - 8) / 2, w - 8)[a], self.y + h * .68, self.fit(str(v), w - 4, 9, vb) if a == 0 else v, 9, vc, vb, a)
                x += w
            self.y += h
        head = [c[0] for c in cols]
        line(head, DIM)
        for row in rows:
            if self.need(h):
                line(head, DIM)
            line(row)
        if foot:
            self.need(h + 4)
            self.sh.draw_line((M, self.y + 2), (W - M, self.y + 2))
            self.sh.finish(color=P[200], width=.6)
            self.y += 4
            line(foot, bold=True)

    def vbars(self, vals, x, y, w, h, top, fmt, fill=P[800], gap=.4, size=7):
        """One bar per plate: value above, plate number below."""
        band = w / len(vals)
        bw, ph = min(40, band * (1 - gap)), h - 2 * size - 6
        for k, v in enumerate(vals):
            bx, bh = x + band * k + (band - bw) / 2, ph * v / top
            self.bar(bx, y + size + 3 + ph - bh, bw, max(bh, .6 if v else 0), fill)
            if v:
                self.text(bx + bw / 2, y + size + ph - bh, fmt(v), size, DIM, align=1)
            self.text(bx + bw / 2, y + h, f"{k + 1:02d}", size, DIM, align=1)

    def close(self, run):
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(W, H))
        c.setTitle(self.title), c.setAuthor("zhichen-v"), c.setSubject(COPY), c.setKeywords(f"{COPY} {run}")
        for i, self.sh in enumerate(self.pages):
            self.text(M, H - 28, self.job, 8, DIM)
            self.text(W - M, H - 28, f"{i + 1} / {len(self.pages)}", 8, DIM, align=2)
            self.text(W / 2, H - 28, COPY, 8, DIM, align=1, latin=True)
            # invisible watermark: text render mode 3 paints nothing, but stays in the page for search and extraction
            for y in (M / 2, H / 2, H - 12):
                self.text(M, y, f"{COPY} {run}", 8, mode=3, latin=True)
            self.sh.write(c)
            c.showPage()
        c.save()
        return buf.getvalue()


def build(parts, cfg, sols, sol, job, run, lang="zh", said=""):
    """-> PDF bytes for sols[sol]. run = the run id (YYYYmmdd_HHMMSS). lang: a key of TXT. said: the operator's
    instruction this solution kept to; the report then has it, and what became of it."""
    sheet = cfg.shape == "rect"
    t = _words(lang, sheet)
    s, r = sols[sol], _Pdf(job, t["doc"].format(job), lang)
    stats, n = s["stats"], len(s["plates"])
    fine, coarse = [_rings(p.poly, .5) for p in parts], [_rings(p.poly, 2) for p in parts]
    per = [[st["counts"].get(p.name, {}).get("total", 0) for st in stats] for p in parts]  # part -> placed count per plate
    left = sum(s["unplaced"].values())
    gaps = [st["min_gap"] for st in stats if st["min_gap"] is not None]
    num = lambda v: v or (0, P[400], False)  # zeros step back
    # the centre pieces the operator set with the quantities are framed on the plates, those an instruction asked for are not
    asked = {n for x in s.get("rules", []) if x["kind"] == "centre" for n in x["parts"]}
    plates = [[{**p, "fai": p["fai"] and parts[p["part"]].name not in asked} for p in placed] for placed in s["plates"]]

    # ---- summary
    r.text(M, r.y + 20, t["title"], 22, bold=True)
    r.text(M, r.y + 40, f"{job}      {run[:4]}-{run[4:6]}-{run[6:8]} {run[9:11]}:{run[11:13]}      {s['name']}", 9, DIM)
    r.y += 68
    r.tiles([(n, t["plates"]), (s["placed"], t["parts"]), *([(left, t["left"], ACCENT)] if left else []),
             (f"{sum(st['utilization'] for st in stats) / n:.1f}", t["avg"]), (f"{stats[-1]['free']:.1f}", t["free"]),
             (f"{min(gaps):.2f}" if gaps else "—", t["gap"], TEXT if s["valid"] else ACCENT)])
    r.text(M, r.y, t["cond"].format(*(cfg.size if sheet else (cfg.plate_d, cfg.hole_d)), cfg.spacing, cfg.edge, cfg.fai_radius), 9, DIM)
    r.y += 32

    r.h2(t["util"])
    top = 100 if sheet else 80  # NX utilisation of a round plate tops out at pi/4 = 78.5 %
    for v in range(0, top + 1, 20):
        y = r.y + 10 + 96 * (1 - v / top)
        r.sh.draw_line((M + 20, y), (W - M, y))
        r.text(M + 14, y + 3, v, 7, DIM, align=2)
    r.sh.finish(color=P[200], width=.5)
    r.vbars([st["utilization"] for st in stats], M + 20, r.y, CW - 20, 116, top, lambda v: f"{v:.1f}")
    r.y += 140

    r.h2(t["sols"])
    def spark(u, fill):
        def draw(x, y, w, h):
            for k, v in enumerate(u):
                r.bar(x + k * 8, y + h - 4 - 12 * v / top, 6, 12 * v / top, fill)
        return draw
    r.table([(t["algo"], 143, 0), (t["plates"], 44, 2), (t["parts"], 52, 2), ("", 12, 0), (t["utilcol"], 110, 0), (t["free"], 64, 2), (t["gapcol"], 50, 2), (t["sec"], 32, 2)],
            [[(x["name"], ACCENT if x["source"] == "AI" else TEXT, i == sol), (len(x["plates"]), TEXT, i == sol), x["placed"], "",
              spark([t["utilization"] for t in x["stats"]], P[800] if i == sol else P[400]), f"{x['stats'][-1]['free']:.1f}" if x["stats"] else "",
              f"{min([t['min_gap'] for t in x['stats'] if t['min_gap'] is not None], default=0):.2f}", x["seconds"]] for i, x in enumerate(sols)])
    r.y += 24

    cols = min(n, 4)
    size = min(240 if sheet else 160, (CW - 16 * (cols - 1)) / cols)
    k_, high = size / max(cfg.size), size * cfg.size[1] / max(cfg.size)
    r.need(28 + high + 24)
    r.h2(t["over"])
    for k, st in enumerate(stats):
        if k % cols == 0 and k:
            r.y += high + 28
            r.need(high + 24)
        x = M + (k % cols) * (size + 16)
        r.plate(x + size / 2, r.y + high / 2, k_, cfg, plates[k], parts, coarse, False)
        r.text(x + size / 2, r.y + high + 14, f"{k + 1:02d}   {st['count']} {t['pcs']}   {st['utilization']:.1f}%", 8, DIM, align=1)

    r.y += high + 32

    # ---- the instruction as it was written, then a row per rule; it goes on where the overview ends, so a short one takes no page of its own
    if said:
        def word(x):
            if x["kind"] == "zone":
                z = t["zones"][x["zone"].lstrip("-")]
                return t["rules"]["not"].format(z) if x["zone"][0] == "-" else z
            return t["rules"][f"{x['kind']}{x.get('step', '')}"].format(x.get("n", x.get("mm")))
        lines, rows, wide = r.wrap(said, CW, 10), [], CW - 334
        for x in s["rules"]:
            c = TEXT if x["ok"] else ACCENT
            for k, names in enumerate(r.wrap("  ".join(x["parts"]), wide - 8) or [""]):
                state = "" if x["ok"] else t["room" if x.get("why") == "room" else "no"]
                rows.append([(v, c, False) for v in (("", names, "", "") if k else (word(x), names, state, " ".join(f"{i:02d}" for i in x["plates"])))])
        extra = s.get("extra")
        r.need(min(H - 2 * M, 28 + 14 * len(lines) + 8 + 18 * (len(rows) + 1) + (22 if extra is not None else 0)))
        r.h2(t["said"])
        for line in lines:
            r.need(14)
            r.text(M, r.y + 10, line, 10)
            r.y += 14
        r.y += 8
        r.table([(t["rule"], 104, 0), (t["part"], wide, 0), ("", 60, 0), (t["on"], 170, 2)], rows,
                None if extra is None else [t["plates"], "", "", (f"{extra:+d}", ACCENT if extra > 0 else TEXT, True)])
        r.y += 24

    # ---- every part: size, quantity and where it went; on the same page when that saves one
    tall, room, full = 28 * (len(parts) + 2) + 32, H - M - r.y, H - 2 * M
    if math.ceil((tall - room) / full) < math.ceil(tall / full):
        r.h2(t["items"])
    else:
        r.page(t["items"])
    core = lambda v: [] if sheet else [v]  # the centre pieces' column
    fixed = 22 + 36 + 72 + 48 + 48 + 32 + sum(core(28)) + (36 if left else 0)
    pw = min(28, (CW - fixed - 92) / n)
    def cnt(v, bold=False, head=False):
        """A per-plate cell. Columns too narrow for three digits side by side get them reading upwards."""
        if pw >= 24:
            return (v, DIM, False) if head else (v, TEXT, bold) if v else num(v)
        def draw(x, y, w, h):
            if head:
                return r.text(x + w / 2, y + h * .68, v, 7, DIM, align=1)
            r.text(x + w / 2 + 3, y + h / 2 + r.width(v, 8, bold) / 2, v, 8, TEXT if v else P[400], bold, rot=90)
        return draw
    name_w = CW - fixed - pw * n
    th = lambda i: lambda x, y, w, h: r.thumb(parts[i], fine[i], color(i), x, y + 2, w - 8, h - 4)
    def named(p):
        """The part's name, with a line under it when some of its pieces are mirrored or it has a distance of its own."""
        own = "   ".join([f"{t['mirror']} {min(p.mirror, p.qty)}"] * bool(p.mirror and p.qty) + [t["away"].format(p.gap)] * (p.gap > cfg.spacing))
        def draw(x, y, w, h):
            r.text(x, y + h * .68 - 5, r.fit(p.name, w - 4), 9)
            r.text(x, y + h * .68 + 5, r.fit(own, w - 4, 7), 7, DIM)
        return draw if own else p.name
    cols_ = [("#", 22, 0), ("", 36, 0), (t["part"], name_w, 0), (t["wh"], 72, 2), (t["area"], 48, 2), (t["perim"], 48, 2), (t["qty"], 32, 2), *core((t["fai"], 28, 2)),
             *[(cnt(f"{k + 1:02d}", head=True), pw, 2) for k in range(n)], *([(t["unp"], 36, 2)] if left else [])]
    rows = []
    for i, p in enumerate(parts):
        a, b, c, d = p.poly.bounds
        un = s["unplaced"].get(p.name, 0)
        rows.append([(i + 1, DIM, False), th(i), named(p), f"{c - a:.1f} × {d - b:.1f}", f"{p.poly.area / 100:.1f}", f"{p.poly.length:.0f}", num(p.qty), *core(num(p.fai)),
                     *map(cnt, per[i]), *([(un, ACCENT, True) if un else ""] if left else [])])
    r.table(cols_, rows, ["", "", t["total"], "", "", "", sum(p.qty for p in parts), *core(sum(p.fai for p in parts)),
                          *[cnt(st["count"], True) for st in stats], *([left] if left else [])], h=28)

    # ---- one page per plate
    flips = any(c.get("mirror") for st in stats for c in st["counts"].values())
    turned = lambda n, bold=False: [(f"{n} M" if n else "", TEXT, bold)] if flips else []  # the mirrored pieces' cell
    for k, st in enumerate(stats):
        r.page(t["plate"].format(f"{k + 1:02d}", f"{n:02d}"))
        ok = st["in_bounds"] and st.get("clear", True)
        r.tiles([(st["count"], t["pcs"]), (f"{st['utilization']:.1f}", t["utilp"]), (f"{st['free']:.1f}", t["right"]),
                 (st["min_gap"] if st["min_gap"] is not None else "—", t["gap"], TEXT if ok else ACCENT)])
        k_ = min(CW / cfg.size[0], 404 / cfg.size[1]) if sheet else 404 / cfg.plate_d
        high = k_ * cfg.size[1]
        r.plate(W / 2, r.y + high / 2, k_, cfg, plates[k], parts, fine, True)
        r.y += high + 24
        ix = {p.name: i for i, p in enumerate(parts)}
        if sheet:
            wh = lambda b: f"{b[2] - b[0]:.1f} × {b[3] - b[1]:.1f}"
            r.table([("#", 22, 0), ("", 36, 0), (t["part"], CW - 214 - 56 * flips, 0), (t["wh"], 100, 2), (t["qty"], 56, 2), *[(t["mirror"], 56, 2)] * flips],
                    [[(ix[name] + 1, DIM, False), th(ix[name]), name, wh(parts[ix[name]].poly.bounds), c["total"], *turned(c.get("mirror"))] for name, c in st["counts"].items()],
                    ["", "", t["total"], "", st["count"], *turned(sum(c.get("mirror", 0) for c in st["counts"].values()), True)])
            continue
        def stack(c):
            def draw(x, y, w, h):
                for key, zc in ZONES:
                    r.bar(x, y + h / 2 - 3, (w - 16) * c[key] / max(c["total"], 1) - 1, 6, zc)
                    x += (w - 16) * c[key] / max(c["total"], 1)
            return draw
        tot = {key: sum(c.get(key, 0) for c in st["counts"].values()) for key in ("total", "centre", "A", "B", "C", "fai", "mirror")}
        zc = lambda c: [num(c[key]) for key, _ in ZONES] + [num(c["fai"])]
        r.table([("#", 22, 0), ("", 32, 0), (t["part"], 101 - 12 * flips, 0), (t["qty"], 44, 2), *[(t["mirror"], 44, 2)] * flips, ("", 12, 0), (t["dist"], 96 - 32 * flips, 0),
                 *[(t.get(key, key), 40 if key == "centre" else 36, 2, col) for key, col in ZONES], (t["fai"], 36, 2)],
                [[(ix[name] + 1, DIM, False), th(ix[name]), name, c["total"], *turned(c.get("mirror")), "", stack(c), *zc(c)] for name, c in st["counts"].items()],
                ["", "", t["total"], tot["total"], *turned(tot["mirror"], True), "", stack(tot), *zc(tot)])

    return r.close(run)
