"""Self-check on a generated job:  python test_nesting.py   (under a minute)
Run it after any change to opennesting/nesting.py, dxf.py or jobs.py."""
import io
import math
import os
import shutil
from dataclasses import replace
from itertools import combinations
from unittest.mock import patch

import httpx
import shapely
from pypdf import PdfReader
from shapely import affinity
from shapely.geometry import Point, Polygon

from desktop import newer
from opennesting import ai, dxf, jobs, nesting, pdf
from opennesting.nesting import FREE, Config, Nester, Part, inside, place, report, solve, workers


def sector(r0, r1, deg):
    """A piece of a ring: radii r0..r1 over deg degrees."""
    a = [math.radians(d) for d in range(0, deg + 1, 2)]
    return Polygon([(r1 * math.cos(t), r1 * math.sin(t)) for t in a] + [(r0 * math.cos(t), r0 * math.sin(t)) for t in reversed(a)])


def drawing(g):
    """The outline as a CAD system saves it: closed LWPOLYLINEs on layer 1, holes included."""
    rings = ["0\nLWPOLYLINE\n8\n1\n70\n1\n" + "".join(f"10\n{x:.4f}\n20\n{y:.4f}\n" for x, y in r.coords[:-1]) for r in [g.exterior, *g.interiors]]
    return "0\nSECTION\n2\nENTITIES\n" + "".join(rings) + "0\nENDSEC\n0\nEOF\n"


def lies(part, p):
    """The outline of a placed part, worked out here: what checks the engine must not lean on it."""
    g = affinity.scale(part.poly, -1, 1, origin=(0, 0)) if p.get("mirror") else part.poly
    return affinity.translate(affinity.rotate(g, p["angle"], origin=(0, 0)), p["x"], p["y"])


# name: (outline, quantity, of which centre pieces). Flat graphite-like parts: plates, blocks, rings, arcs, bars
JOB = {
    "plate": (shapely.box(0, 0, 300, 120), 14, 1),
    "block": (shapely.box(0, 0, 90, 70), 60, 1),
    "ring": (Point(0, 0).buffer(110, 64).difference(Point(0, 0).buffer(70, 64)), 10, 1),
    "arc": (sector(280, 320, 150), 12, 1),
    "bar": (shapely.box(0, 0, 560, 24), 16, 0),
    "pin": (Point(0, 0).buffer(12, 16), 80, 0),
    "wedge": (sector(40, 300, 40), 8, 0),
}
PLATES = 3  # plates this job is known to fit
TOTAL = sum(q for _, q, _ in JOB.values())

if __name__ == "__main__":  # the pool's processes import this file
    assert newer("v1.0.1", "1.0.0") and newer("v1.10.0", "1.9.3") and not newer("v1.0.0", "1.0.0") and not newer("v0.9", "1.0.0")

    # the job goes through the same door as an upload: DXF files in a user's group, quantities saved beside them
    jobs.USER.set("_test")
    shutil.rmtree(jobs.home(), ignore_errors=True)
    try:
        job = jobs.new_group("check")
        folder = jobs.job_path(job)
        for name, (g, _, _) in JOB.items():
            (folder / f"{name}.dxf").write_text(drawing(g), encoding="ascii")
        jobs.save(folder, {name: [q, c] for name, (_, q, c) in JOB.items()})
        parts, warnings = jobs.load_parts(folder)
        assert not warnings and [p.name for p in parts] == sorted(JOB), warnings
        assert all(abs(p.poly.area - JOB[p.name][0].area) < 1 and p.qty == JOB[p.name][1] for p in parts), "DXF writing / reading changed an outline"
        assert all(abs(p.poly.centroid.x) < 0.01 and abs(p.poly.centroid.y) < 0.01 for p in parts), "parts are loaded with their centroid at the origin"

        cfg = Config()
        with workers(parts, cfg, max(os.cpu_count() - 2, 1)) as pool:
            r = report(solve(parts, cfg, 12, pool), parts, cfg)
            # an operator's rules bind every strategy: order, rotation, zone, parts kept together, centre pieces
            ix = {p.name: i for i, p in enumerate(parts)}
            rules = {"first": [ix["pin"]], "last": [ix["block"]], "together": [[ix["ring"], ix["bar"]]], "turn": {ix["wedge"]: 360, ix["plate"]: 90},
                     "zone": {ix["plate"]: "A", ix["arc"]: "-centre", ix["ring"]: "right"}, "centre": {ix["block"]: 3}}
            ruled = report(solve(parts, cfg, 12, pool, rules), parts, cfg, rules)
            # firm rules that cost plates: pieces a plate at most, parts never on one plate, holes kept empty
            firm = {"most": {ix["plate"]: 4, ix["pin"]: 1}, "apart": [[ix["arc"], ix["wedge"]]], "holes": {ix["ring"]: False}}
            held = report(solve(parts, cfg, 12, pool, firm), parts, cfg, firm)

        assert not r["unplaced"] and r["placed"] == TOTAL, r["unplaced"]
        assert r["valid"], "exact geometry check: spacing or plate bounds violated"
        assert all(s["min_gap"] >= cfg.spacing for s in r["stats"]), "every placement is settled on exact outlines"
        assert min(s["min_gap"] for s in r["stats"]) < cfg.spacing + 0.1, "parts sink until their neighbours hold them at the spacing"
        assert len(r["plates"]) <= PLATES, f"regression: this job used to fit {PLATES} plates"
        centre = [p for plate in r["plates"] for p in plate if p["fai"]]
        assert len(centre) == 4 and all(math.hypot(p["x"], p["y"]) <= cfg.fai_radius for p in centre), "centre pieces must sit in the centre zone"
        assert sum(c["total"] for s in r["stats"] for c in s["counts"].values()) == TOTAL, "zone statistics must add up"

        assert ruled["valid"] and not ruled["unplaced"] and ruled["placed"] == TOTAL, "rules must not cost a part or the spacing"
        assert len(ruled["rules"]) == 9 and all(x["ok"] for x in ruled["rules"]), [x for x in ruled["rules"] if not x["ok"]]
        on = lambda name: [p for plate in ruled["plates"] for p in plate if p["part"] == ix[name]]
        assert all(inside("A", p["x"], p["y"], cfg) and not p["angle"] % 90 for p in on("plate")), "a part kept in sector A, square"
        assert all(math.hypot(p["x"], p["y"]) > cfg.fai_radius for p in on("arc")) and all(p["x"] >= 0 for p in on("ring")) and not any(p["angle"] for p in on("wedge"))
        assert sum(p["fai"] for p in on("block")) == 3 and all(k["order"][0] == ix["pin"] for k in ruled["picks"] if ix["pin"] in k["order"])
        assert held["valid"] and not held["unplaced"] and held["placed"] == TOTAL, "firm rules must not cost a part or the spacing"
        # 80 pins at one a plate would take more plates than there are: that limit is let go, the others hold
        assert [(x["kind"], x["ok"]) for x in held["rules"]] == [("most", True), ("most", False), ("apart", True), ("solid", True)], held["rules"]
        count = lambda k, name: held["stats"][k]["counts"].get(name, {"total": 0})["total"]
        assert all(count(k, "plate") <= 4 and not (count(k, "arc") and count(k, "wedge")) for k in range(len(held["plates"])))
        assert len(held["plates"]) >= 4 > len(r["plates"]), "14 plates at 4 a plate take 4 plates"
        # a zone that not one piece fits is let go and reported; the job is nested all the same
        tight = replace(cfg, fai_radius=40)  # a centre zone that the post's keep-out fills
        lone = [replace(parts[ix["plate"]], qty=2, fai=0)]
        gone = report(solve(lone, tight, 3, rules={"zone": {0: "centre"}}), lone, tight, {"zone": {0: "centre"}})
        assert gone["placed"] == 2 and [(x["ok"], x["why"]) for x in gone["rules"]] == [(False, "room")], gone["rules"]

        # a rectangular sheet: whole edges lie against its sides, and rows that fill it exactly do fit
        flat = Config(shape="rect", plate_w=2000, plate_h=1000, spacing=5, edge=10)
        loose = [replace(p, fai=0) for p in parts]
        sheets = report(solve(loose, flat, 2, rules={"zone": {ix["bar"]: "top", ix["pin"]: "rim"}}), loose, flat, {"zone": {ix["bar"]: "top", ix["pin"]: "rim"}})
        assert sheets["valid"] and sheets["placed"] == TOTAL and all(x["ok"] for x in sheets["rules"]), sheets["rules"]
        for s, placed in zip(sheets["stats"], sheets["plates"]):
            geoms = [place(loose[p["part"]], p) for p in placed]
            assert shapely.box(-990.25, -490.25, 990.25, 490.25).contains(shapely.union_all(geoms)) and s["min_gap"] >= 5
            assert abs(s["utilization"] - sum(g.area for g in geoms) / 2e4) < 0.01 and abs(s["free"] - (1000 - max(g.bounds[2] for g in geoms)) / 20) < 0.1
            assert all(set(c) == {"total", "fai", "mirror"} for c in s["counts"].values()), "a sheet has no centre zone and no sectors"
        tile = [Part("tile", shapely.box(-243.125, -242.5, 243.125, 242.5), 9)]  # 4 x 486.25 + 3 x 5 = 1960 of 1980; 2 x 485 + 5 = 975 of 980
        assert [s["count"] for s in report(solve(tile, flat, 2), tile, flat)["stats"]] == [8, 1]
        full = [Part("full", shapely.box(-990, -490, 990, 490), 1), Part("over", shapely.box(-990.5, -490, 990.5, 490), 1)]
        assert solve(full, flat, 2)["unplaced"] == {"over": 1}, "a part as large as the room fits, a larger one does not"
        words = lambda lang: PdfReader(io.BytesIO(pdf.build(loose, flat, [{**sheets, "name": "t", "source": ""}], 0, "t", "20260101_000000", lang))).pages[0].extract_text()
        assert "2000 × 1000" in words("en") and "Furnace" not in words("en") and "板數" in words("zh") and "爐" not in words("zh") and "板数" in words("cn") and "炉" not in words("cn")

        # what goes to the AI model: part number, size, quantity and a shape word per part, never an outline
        assert [ai.shape(p.poly) for p in parts] == ["arc", "bar", "rectangle", "disc", "rectangle", "ring", "sector"]
        assert set(ai.describe(parts)[0]) == {"id", "name", "shape", "qty", "length", "width", "area"}
        assert ai._counts("at most 12 of A-102 a plate, 3 at the centre") == [1, 2, 3, 4, 5, 6, 12], "a piece of a part number is not a count"
        assert ai._distances("A-102 at least 30 mm from the others, 1.5 inch around 001, 4公分 around B-7.5, C-1 离 2 英寸") == {"30": 30.0, "38.1": 38.1, "40": 40.0, "50.8": 50.8}, "every distance in mm"
        assert ai.rules(parts, cfg, " ") == ({}, {"model": "", "error": "", "more": False}), "no instruction, no call"
        said = {"mirror_0": "half", "mirror_1": "all", "mirror_2": "3", "mirror_3": "7", "gap_0": "38.1", "gap_1": "31"}  # neither 7 nor 31 was among the answers
        heard = httpx.Response(200, json={"answers": {q: {"choice": c, "probabilities": {c: 0.9}} for q, c in said.items()}}, request=httpx.Request("POST", ai.URL))
        with patch("httpx.post", return_value=heard) as post, patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-v1-0"}):
            assert ai.rules(parts, cfg, "Mirror 3 of the bars, 1.5 inch around the arc")[0] == {"mirror": {0: parts[0].qty // 2, 1: parts[1].qty, 2: 3}, "gap": {0: 38.1}}
            assert not any(k in str(post.call_args) for k in ("coords", "POLYGON")), "no outline is sent"
        fine = {"answers": {"q": {"choice": "yes", "probabilities": {"yes": 1}}}}
        for code, body, wrong in [(200, fine, ""), (200, {"error": {}}, "回覆格式"), (200, {"answers": {"q": {"choice": "blue", "probabilities": {}}}}, "回覆格式"),
                                  (401, {}, "無效"), (402, {}, "額度"), (503, {}, "503")]:
            with patch("httpx.post", return_value=httpx.Response(code, json=body, request=httpx.Request("POST", ai.URL))):
                says = ai.check("sk-or-v1-0")
                assert wrong in says and bool(wrong) == bool(says), (code, says)
        with patch("httpx.post", side_effect=httpx.ConnectError("no network")) as post:
            assert "連不上" in ai.check("sk-or-v1-0") and post.call_count == 1
            assert all("sk-or-" in ai.check(k) for k in ("", "sk-ant-1", "sk-or-v1-0 0", "sk-or-金鑰")) and post.call_count == 1, "what is no OpenRouter key is not sent"

        # a plate that is not full is packed to one side, so what is left free stays in one piece (no pool: strategies in turn)
        few = [replace(p, qty=2, fai=0) for p in parts if p.name in ("plate", "block", "ring")]
        last = solve(few, cfg, 3)["plates"]
        assert len(last) == 1 and max(place(few[p["part"]], p).bounds[2] for p in last[0]) < 0, "the last plate must be packed to the left"

        # a distance that leaves no room for the job is let go and reported; the job is nested all the same
        once_ = replace(cfg, max_plates=1)
        tiles = [Part("tile", shapely.box(-60, -40, 60, 40), 40)]
        far = report(solve(tiles, once_, 2, rules={"gap": {0: 200.0}}), tiles, once_, {"gap": {0: 200.0}})
        assert far["placed"] == 40 and far["valid"] and [(x["kind"], x["ok"], x["why"]) for x in far["rules"]] == [("gap", False, "room")], far["rules"]

        # a job that ends on a nearly empty plate has its last plates nested again under other seeds: every part still once
        sq = [Part("sq", shapely.box(-150, -150, 150, 150), 12)]
        few_ = {"centre": {0: 1}, "mirror": {0: 1}}  # a rule on a number of pieces names the plates of those pieces, not all of the part's
        two = report(solve(sq, cfg, 2, rules=few_), sq, cfg, few_)
        has = lambda test: [k + 1 for k, plate in enumerate(two["plates"]) if any(test(p) for p in plate)]
        assert len(two["plates"]) == 2 and [(x["ok"], x["plates"]) for x in two["rules"]] == [(True, has(lambda p: p["fai"])), (True, has(lambda p: p.get("mirror")))], two["rules"]
        assert len(two["rules"][1]["plates"]) == 1
        nearly, nesting.NEARLY = nesting.NEARLY, 0.5  # so that the short second plate of this small job counts as nearly empty
        again, once = report(solve(sq, cfg, 3), sq, cfg), solve(sq, cfg, 2)["tried"]  # two tries are fixed orders: never nested again
        nesting.NEARLY = nearly
        assert again["valid"] and again["placed"] == 12 and len(again["plates"]) == 2, "the retries must keep the job whole"
        assert again["tried"] > 3 * once, "the job was not nested again"

        # a part free to take any angle comes to rest along the rim: its long side ends up square to the plate's radius
        bar = [replace(next(p for p in parts if p.name == "bar"), qty=1, fai=0, rot_step=FREE)]
        left = {0: 1}
        p = Nester(bar, cfg).fill(left, {0: 0}, [0], "edge_in")[0]
        box = place(bar[0], p).minimum_rotated_rectangle.exterior.coords
        side = max(zip(box, box[1:]), key=lambda s: math.dist(*s))
        lean = abs(math.degrees(math.atan2(side[1][1] - side[0][1], side[1][0] - side[0][0]) - math.atan2(p["y"], p["x"]))) % 180
        assert not left[0] and abs(lean - 90) < 3, f"a free part on the rim should lie along it, not {lean:.1f} deg to the radius"

        # PDF report: summary + part table + one page per plate; the copyright line on every page
        sols = [{**r, "name": "t", "source": ""}]
        pages = lambda lang: [pg.extract_text() for pg in PdfReader(io.BytesIO(pdf.build(parts, cfg, sols, 0, "t", "20260101_000000", lang))).pages]
        doc, cn, en, ja = (pages(x) for x in ("zh", "cn", "en", "ja"))
        assert len(doc) >= 2 + len(r["plates"]) and all(pdf.COPY in pg for pg in doc)
        assert "利用率" in doc[0], "the Chinese text must come back as it was written"
        assert len(cn) == len(doc) and "排版报告" in cn[0]
        assert len(ja) == len(doc) and "利用率" in ja[0]
        assert len({frozenset(v) for v in pdf.TXT.values()}) == 1, "a language lacks a word of the report"
        assert len(en) == len(doc) and "Furnace Nesting Report" in en[0] and not any("一" <= ch <= "鿿" for pg in en for ch in pg)

        # an instruction in the report: as it was written, with what became of it; a short one takes no page of its own
        kept = [{**sols[0], "rules": [{"kind": "most", "parts": [parts[0].name], "ok": False, "why": "room", "plates": [1], "n": 2}], "extra": 1}]
        told = lambda said: [pg.extract_text() for pg in PdfReader(io.BytesIO(pdf.build(parts, cfg, kept, 0, "t", "20260101_000000", "en", said))).pages]
        text = "\n".join(told("At most 2 of these a plate"))
        assert "At most 2 of these a plate" in text and "No room" in text and "+1" in text and len(told("Short")) <= len(en)
        assert "".join(told("x" * 9000)).count("x" * 9) > 900, "a very long instruction goes on over the pages, none of it lost"

        # DXF export keeps every vertex and is terminated properly
        g = place(parts[0], r["plates"][0][0])
        text = dxf.dumps([("1", "poly", list(g.exterior.coords[:-1]))]).decode()
        assert text.count("VERTEX") == len(g.exterior.coords) - 1 and text.rstrip().endswith("EOF")

        # a group may have conditions of its own: they hold for that group alone and go with a copy of it
        import app  # here, not at the top: the pool's processes import this file and have no use for the server
        own = app._settings({"spacing": 20, "instruction": "pin first"}, job)
        assert own["spacing"] == 20 and app._settings()["spacing"] != 20 and app._settings(job=job) == own
        # a plate shape keeps a spacing and an edge distance of its own; conditions saved before there were sheets stay those
        # of a round plate, whatever the user's default is now
        app._settings({"shape": "rect", "plate_w": 1500, "spacing": 4, "edge": 8, "other": {"spacing": 14, "edge": 14}})
        user = app._settings()
        assert (user["shape"], user["plate_w"], user["spacing"], user["other"]) == ("rect", 1500, 4, {"spacing": 14, "edge": 14}) and app._settings(job=job) == own
        jobs.conditions(folder).write_text('{"plate_d": 1000, "spacing": 20, "instruction": "pin first"}', encoding="utf-8")
        assert (app._settings(job=job)["shape"], app._settings(job=job)["spacing"], app._settings(job=job)["other"]) == ("round", 20, app.SHEET)
        for bad in ({"shape": "star"}, {"plate_h": 10}, {"other": {"spacing": -1, "edge": 0}}):
            try:
                app._settings(bad)
                raise AssertionError(f"{bad} was accepted")
            except app.HTTPException:
                pass
        # the group on a sheet, through the server: centre pieces mean nothing there, and stay saved for a round plate
        app._settings({"shape": "rect", "algo": "quick", "plate_w": 2000, "plate_h": 1000, "instruction": ""}, job)
        run = app.api_nest(app.JobIn(job=job))
        assert run["cfg"]["shape"] == "rect" and run["solutions"][0]["valid"] and not any(p["fai"] for p in run["parts"]) and jobs.saved(folder)["ring"] == [10, 1]
        assert app.api_csv(run["run"], 0).body.decode("utf-8-sig").splitlines()[0] == "plate,part,total,mirrored"
        assert app.api_dxf(run["run"], 0, 0).body.count(b"Sheets") == 10, "the sheet and its edge distance, two outlines of four corners"
        own = app._settings({"shape": "round", "spacing": 20, "instruction": "pin first"}, job)

        # pieces to mirror and a part that keeps more distance than the others, through the server. The hook's long edge is drawn on
        # it once more as a detail: whichever way up a piece lies, in the DXF of a plate that line is on its outline again
        pair = jobs.new_group("pair")
        there = jobs.job_path(pair)
        hook = Polygon([(0, 0), (160, 0), (160, 40), (50, 40), (50, 120), (0, 120)])
        (there / "hook.dxf").write_text(drawing(hook).replace("0\nENDSEC", "0\nLINE\n8\n2\n10\n0\n20\n0\n11\n160\n21\n0\n0\nENDSEC"), encoding="ascii")
        (there / "tile.dxf").write_text(drawing(shapely.box(0, 0, 120, 80)), encoding="ascii")
        jobs.save(there, {"hook": [12, 1, 5, 0], "tile": [20, 0, 0, 40.5]})
        assert jobs.saved(there) == {"hook": [12, 1, 5, 0.0], "tile": [20, 0, 0, 40.5]} and jobs.counts({"x": [1, 2, 3], "y": [-1, 9999, 2.5, 999]}) == {"y": [0, 5000, 2, 200.0]}
        app._settings({"algo": "quick", "shape": "round", "spacing": 14, "instruction": ""}, pair)
        run = app.api_nest(app.JobIn(job=pair))
        sol, (two, _) = run["solutions"][0], jobs.load_parts(there)
        assert sol["valid"] and sol["placed"] == 32 and [p["mirror"] for p in run["parts"]] == [5, 0]
        for k, plate in enumerate(sol["plates"]):
            geoms = [lies(two[p["part"]], p) for p in plate]
            need = [max(two[p["part"]].gap, 14) for p in plate]
            assert all(a.distance(b) >= max(m, n) for (a, m), (b, n) in combinations(zip(geoms, need), 2)), "too close"
            (there / "out.txt").write_bytes(app.api_dxf(run["run"], 0, k).body)
            ents = dxf.read_entities(there / "out.txt")
            lines = shapely.points([(float(d["10"][0]), float(d["20"][0])) for t, layer, d in ents if t == "VERTEX" and layer == "2"])
            assert len(lines) == 2 * sum(p["part"] == 0 for p in plate) and shapely.distance(shapely.union_all([g.exterior for g in geoms]), lines).max(initial=0) < 0.01
            assert sum(layer == "Mirror" for _, layer, _ in ents) == sum(p.get("mirror", False) for p in plate)
        table = [line.split(",") for line in app.api_csv(run["run"], 0).body.decode("utf-8-sig").splitlines()]
        assert table[0][-1] == "mirrored" and sum(int(x[-1]) for x in table[1:]) == 5
        assert "Mirrored 5" in "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(app.api_pdf(run["run"], 0, "en").body)).pages)
        shutil.rmtree(there)

        # groups: a copy keeps drawings and quantities; a renamed part keeps its quantity; the library lists each drawing once
        copy = jobs.job_path(jobs.copy_group(folder))
        assert sorted(jobs.files(copy)) == sorted(JOB) and jobs.saved(copy) == jobs.saved(folder)
        assert app._settings(job=f"jobs/{copy.name}") == own and app.api_settings({"job": job, "reset": True})["spacing"] != 20
        jobs.rename_part(copy, "pin", "renamed")
        assert jobs.saved(copy)["renamed"] == [JOB["pin"][1], 0] and "pin" not in jobs.files(copy)
        names = [p.name for _, p in jobs.library()]
        assert len(set(names)) == len(names) == len(JOB) + 1
        # another user sees none of it
        jobs.USER.set("_other")
        assert job not in jobs.list_jobs()
        try:
            jobs.job_path(job)
            raise AssertionError("another user's group was reachable")
        except ValueError:
            pass
    finally:
        jobs.USER.set("_test")
        shutil.rmtree(jobs.home(), ignore_errors=True)
    print("ok:", len(r["plates"]), "plates,", [s["utilization"] for s in r["stats"]], "% | last plate", r["stats"][-1]["free"], "% free |", r["seconds"], "s")
