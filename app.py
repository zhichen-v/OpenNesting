"""Dashboard server:  python app.py  ->  http://127.0.0.1:8000   (--host 0.0.0.0: the office network too)"""
import csv
import io
import json
import math
import os
import re
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from opennesting import ai, dxf, jobs, pdf
from opennesting.nesting import SECTOR_START, TRIES, Config, place, rank_key, report, solve, workers

ROOT = Path(__file__).parent
app = FastAPI(title="Purification furnace nesting")
USER = None  # desktop.py names one: a single user, no cookie
DESKTOP = None  # desktop.py: {"version": ...}; the page then shows what only the desktop app has
COOKIE = re.compile(r"[\w-]{16,64}")  # the uid becomes a folder name
RUNS = {}  # (user, run id) -> (parts, cfg, solutions, job, what the browser got); in memory: exports and a reloaded page are served from it
KEEP, KEEP_ALL = 8, 200  # runs kept per user / in all
QUEUE, TURN, SEEN = [], threading.Condition(), {}  # tickets in order of arrival (the first one is nesting); when each last asked
QUEUE_MAX, GONE = 20, 90  # waiting requests each hold a server thread; a browser that stopped asking for this long has left

ALGOS = {"all": "all", "search": "algo_search", "jev": "ai_guided", "quick": "algo_quick"}


SETTINGS = ROOT / "settings.json"
SHEET = {"spacing": 5.0, "edge": 10.0}  # what a rectangular sheet starts from


class SaveIn(BaseModel):
    job: str
    qty: dict[str, list[float]]  # as jobs.saved() has them


class TransferIn(BaseModel):
    src: str
    names: list[str]
    dst: str
    move: bool = False


class JobIn(BaseModel):
    job: str
    name: str = ""
    ticket: str = ""  # nest: the browser's handle to ask for its place in the queue
    qty: dict[str, list[float]] = {}  # nest, the template only: what the page changed of it; kept in the page, never here
    settings: dict = {}
    part: str = ""  # rename: the drawing to rename instead of the group


def _path(geom):
    """SVG path data (even-odd) for a shapely geometry."""
    d = []
    for p in getattr(geom, "geoms", [geom]):
        for ring in [p.exterior, *p.interiors]:
            d.append("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in ring.coords[:-1]) + "Z")
    return "".join(d)


def _job(job):
    try:
        return jobs.job_path(job)
    except ValueError as e:
        raise HTTPException(404, str(e))


def _open(job):
    """The template's drawings are there to be seen and nested, not handed out: no copies of them, no DXF of their plates."""
    if job.startswith("template/"):
        raise HTTPException(403, "範例圖檔不提供複製與匯出")
    return job


def _own(job):
    """The template group is everyone's: nothing of it is changed, moved or deleted."""
    if not job.startswith("jobs/"):
        raise HTTPException(403, "歷史群組不可修改")
    return _job(job)


def _settings(update=None, job=None):
    """Nesting conditions of this user: Config fields + algo (which solutions run) + instruction (for ai_guided).
    settings.json holds the defaults everyone starts from; what a user saves stays in their own folder. A group (job)
    may have its own, a whole copy kept with its quantities and used whenever that group is nested: an instruction
    names the parts of one group. A plate shape keeps a spacing and an edge distance of its own: "other" has those of the
    shape not in use, and the page swaps the two. update: the values to save, for the group when one is given; the template's are only
    checked and handed back, the page keeps them for as long as it is open."""
    s, user = {**asdict(Config()), "algo": "all", "instruction": "", "other": SHEET}, jobs.home() / "settings.json"
    mine = jobs.conditions(_job(job)) if job else user
    for f in dict.fromkeys((SETTINGS, user, mine)):
        if f.exists():
            # a file from before there were sheets is about a round plate, whatever the user's default is by now
            s.update({"shape": "round", "other": SHEET, **{k: v for k, v in json.loads(f.read_text(encoding="utf-8")).items() if k in s}})
    if s["algo"] not in ALGOS:  # saved by an older version
        s["algo"] = "all"
    if update is not None:
        s.update({k: type(s[k])(v) for k, v in update.items() if k in s})
        s["other"] = {k: float(s["other"][k]) for k in SHEET}
        c = Config(**{k: s[k] for k in asdict(Config())})
        if not (c.shape in ("round", "rect") and 50 <= c.plate_d <= 5000 and 0 <= c.hole_d < c.plate_d
                and 50 <= c.plate_w <= 6000 and 50 <= c.plate_h <= 6000
                and all(0 <= x["spacing"] <= 200 and 0 <= x["edge"] <= 500 for x in (s, s["other"]))
                and 0.5 <= c.res <= 10 and 0 <= c.fai_radius <= c.plate_d
                and s["algo"] in ALGOS):
            raise HTTPException(400, "parameter out of range")
        if not (job or "").startswith("template/"):
            mine.parent.mkdir(parents=True, exist_ok=True)
            mine.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    return s


def _shown(job):
    """{language: {the instruction the template group comes with: the same in that language}}, for the page and the report
    to show. It is only shown: what Jev reads is the instruction itself."""
    f = jobs.conditions(_job(job))
    s = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    return {k.removeprefix("instruction_"): {s["instruction"]: v} for k, v in s.items() if k.startswith("instruction_")}


def _rows(parts):
    rows = []
    for p in parts:
        minx, miny, maxx, maxy = p.poly.bounds
        rows.append({"name": p.name, "qty": p.qty, "fai": p.fai, "mirror": p.mirror, "gap": p.gap, "w": round(maxx - minx, 1), "h": round(maxy - miny, 1),
                     "box": [minx, miny, maxx - minx, maxy - miny], "path": _path(p.poly.simplify(0.3)),
                     "detail": "".join("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) for pts in p.detail)})
    return rows


@app.middleware("http")
async def _user(request, call_next):
    """An anonymous cookie tells browsers apart: each has its own groups, uploads, conditions and results."""
    uid = USER or request.cookies.get("uid", "")
    new = not USER and not COOKIE.fullmatch(uid)
    if new:
        uid = secrets.token_urlsafe(16)
    jobs.USER.set(uid)
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache")  # asked for again each time: an updated app must not open on the page it had before
    if new:
        response.set_cookie("uid", uid, max_age=365 * 86400, httponly=True, samesite="lax")
    return response


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/tree")
def api_tree():
    box = jobs.inbox()
    # files: names only (no DXF parsing), so the sidebar can list a group before its thumbnails are ready
    return {"groups": [{"id": j, "name": j.split("/", 1)[1], "readonly": not j.startswith("jobs/"),
                        "files": list(jobs.files(jobs.job_path(j))),
                        "settings": _settings(job=j) if jobs.conditions(jobs.job_path(j)).exists() else None,
                        "shown": _shown(j)} for j in jobs.list_jobs()],
            "inbox": {"id": f"jobs/{box.name}", "files": list(jobs.files(box))},
            "settings": _settings(), "algos": ALGOS, "ai": bool(ai.api_key()), "desktop": DESKTOP}


@app.post("/api/group")
def api_group(body: JobIn):
    return {"job": jobs.new_group(body.name)}


@app.post("/api/rename")
def api_rename(body: JobIn):
    try:
        if body.part:
            jobs.rename_part(_own(body.job), body.part, body.name)
            return {"job": body.job}
        return {"job": jobs.rename(_own(body.job), body.name)}
    except ValueError as e:
        raise HTTPException(400, "名稱已存在" if "used" in str(e) else "名稱無效")


@app.post("/api/copy")
def api_copy(body: JobIn):
    return {"job": jobs.copy_group(_job(_open(body.job)))}


@app.post("/api/rmgroup")
def api_rmgroup(body: JobIn):
    folder = _own(body.job)
    if folder.name == jobs.INBOX:
        raise HTTPException(403, "不可刪除")
    shutil.rmtree(folder)
    return {"ok": True}


@app.get("/api/job")
def api_job(job: str):
    folder = _job(job)
    parts, warnings = jobs.load_parts(folder)
    ref = jobs.nx_reference(folder)
    return {"parts": _rows(parts), "warnings": warnings,
            "nx": ref and {"plates": ref["plates"], "utilization": ref["utilization"]}}


@app.get("/api/library")
def api_library():
    """The part library: each drawing once, with the group it would be copied from."""
    lib = jobs.library()
    return {"parts": [{**row, "job": job} for (job, _), row in zip(lib, _rows([p for _, p in lib]))]}


@app.post("/api/settings")
def api_settings(body: dict):
    """Save the user's conditions, or those of one group ("job"); "reset" takes a group back to the user's."""
    job = body.pop("job", None)
    if job and body.pop("reset", False):
        jobs.conditions(_own(job)).unlink(missing_ok=True)
        return _settings()
    return _settings(body, job)


@app.post("/api/save")
def api_save(body: SaveIn):
    folder = _own(body.job)
    have = jobs.files(folder)
    jobs.save(folder, {k: v for k, v in body.qty.items() if k in have})
    return {"ok": True}


@app.post("/api/transfer")
def api_transfer(body: TransferIn):
    src = _own(body.src) if body.move else _job(_open(body.src))
    jobs.transfer(src, body.names, _own(body.dst), body.move)
    return {"ok": True}


@app.post("/api/remove")
def api_remove(body: JobIn):
    f = jobs.files(_own(body.job)).get(body.name)
    if not f:
        raise HTTPException(404, "no such part")
    f.unlink()
    return {"ok": True}


@app.put("/api/upload")
async def api_upload(name: str, request: Request, job: str = ""):
    """Raw-body upload of one DXF. With a group name (folder upload) it lands in that group,
    without one it waits in the inbox. Names are sanitised: they come from the browser."""
    name = re.sub(r"[^\w\-.]", "_", Path(name).name)
    if not name.lower().endswith(".dxf"):
        raise HTTPException(400, "need a .dxf file")
    body = await request.body()
    if len(body) > 50_000_000:
        raise HTTPException(413, "file too large")
    folder = jobs.home() / jobs.clean_name(job) if jobs.clean_name(job) else jobs.inbox()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(body)
    return {"job": f"jobs/{folder.name}"}


def _solve(parts, cfg, key, pool, rules, more):
    """One solution: the plain pass, the search, or the search under the rules Jev read from the operator's instruction."""
    r = report(solve(parts, cfg, 1 if key == "quick" else TRIES, pool, rules), parts, cfg, rules)
    if key == "jev" and more:  # the instruction also asked for what no rule expresses
        r["rules"].append({"kind": "other", "parts": [], "ok": False, "plates": []})
    reason = {"quick": "由大到小、靠左，一次排完。", "search": f"每爐試 {TRIES} 種策略擇優；末兩爐聯合擇優。"}.get(key) or \
        f"同樣的搜尋，每種策略都遵守排版指示：{sum(x['ok'] for x in r['rules'])}/{len(r['rules'])} 條。"
    r.update(key=key, name=ALGOS[key], reason=reason, source="AI" if key == "jev" else "內建")
    return r


@contextmanager
def _turn(ticket):
    """One job nests at a time and gets every core: two side by side would each take twice as long."""
    with TURN:
        if ticket in QUEUE or len(QUEUE) >= QUEUE_MAX:
            raise HTTPException(503, "排隊已滿")
        QUEUE.append(ticket)
        SEEN[ticket] = time.time()
        TURN.wait_for(lambda: QUEUE[0] == ticket)
    try:
        if time.time() - SEEN[ticket] > GONE:
            raise HTTPException(408, "left the queue")
        yield
    finally:
        with TURN:
            QUEUE.remove(ticket)
            del SEEN[ticket]
            TURN.notify_all()


@app.get("/api/queue")
def api_queue(ticket: str):
    """How many jobs are ahead of this one. Asking also tells the server the browser is still there."""
    if ticket in SEEN:
        SEEN[ticket] = time.time()
    return {"ahead": QUEUE.index(ticket) if ticket in QUEUE else 0}


@app.post("/api/nest")
def api_nest(body: JobIn):
    with _turn(body.ticket or secrets.token_urlsafe(8)):
        return _nest(body)


def _nest(body):
    folder = _job(body.job)
    shared = body.job.startswith("template/")
    s = _settings(body.settings if shared else None, body.job)
    cfg = Config(**{k: s[k] for k in asdict(Config())})
    parts, warnings = jobs.load_parts(folder)
    changed = jobs.counts(body.qty) if shared else {}
    for p in parts:
        p.qty, p.fai, p.mirror, p.gap = changed.get(p.name, (p.qty, p.fai, p.mirror, p.gap))
        if cfg.shape == "rect":  # a sheet has no centre to put pieces at; the numbers stay saved for a round plate
            p.fai = 0
    if not any(p.qty for p in parts):
        raise HTTPException(400, "all quantities are 0")
    t0 = time.time()
    # Jev reads the instruction once, before anything is nested. Without rules ai_guided is algo_search: it is not run twice
    said = s["instruction"].strip() if s["algo"] in ("all", "jev") else ""
    rules, log = ai.rules(parts, cfg, said)
    want = [k for k in ("quick", "search", "jev") if s["algo"] in ("all", k) and (k != "jev" or rules)]
    note = log["error"] or ("排版指示沒有可用的限制" if said else "沒有排版指示") + "，ai_guided 等同 algo_search"
    note = log["model"] if rules else note if said or not want else ""  # no instruction and other solutions asked for: nothing to say
    # the strategies of a plate run side by side in processes; the solutions share them
    with workers(parts, cfg, max(os.cpu_count() - 2, 1)) as pool, ThreadPoolExecutor(3) as side:
        sols = list(side.map(lambda k: _solve(parts, cfg, k, None if k == "quick" else pool, rules if k == "jev" else None, log["more"]), want or ["search"]))
    for x in sols:  # what the rules cost: plates more than the same search without them
        x["extra"] = next((len(x["plates"]) - len(y["plates"]) for y in sols if x["key"] == "jev" and y["key"] == "search"), None)
    sols.sort(key=rank_key)
    run_id = time.strftime("%Y%m%d_%H%M%S")
    uid = jobs.USER.get()  # kept per user, so one user's runs do not push out another's
    ref = jobs.nx_reference(folder)
    out = {"run": run_id, "job": body.job, "solutions": sols, "parts": _rows(parts), "warnings": warnings, "ai": note, "instruction": said,
           "seconds": round(time.time() - t0, 1), "cfg": asdict(cfg), "nx": ref and {"plates": ref["plates"], "utilization": ref["utilization"]}}
    RUNS[uid, run_id] = (parts, cfg, sols, folder.name, out)
    for old in [k for k in RUNS if k[0] == uid][:-KEEP] + list(RUNS)[:-KEEP_ALL]:
        RUNS.pop(old, None)
    return out


def demo():
    """python app.py --demo: nest every template group and keep the result beside its drawings (result.json).
    The app then opens such a group already nested, for every user."""
    jobs.USER.set("_demo")  # no cookie, nothing saved: the quantities and conditions the group comes with
    for job in jobs.list_jobs():
        if job.startswith("template/"):
            out = _nest(JobIn(job=job))
            (jobs.job_path(job) / "result.json").write_text(json.dumps(jsonable_encoder(out)), encoding="utf-8")
            print(job, [(s["name"], len(s["plates"])) for s in out["solutions"]])


@lru_cache(1)
def _saved():
    """Results kept with the template groups, read once: {run id: (parts, cfg, solutions, job, what the browser gets)}.
    A folder that starts with "_" is kept but not shown, as in jobs.list_jobs(); renamed, it is shown with its result."""
    found = {}
    for f in (ROOT / "template").glob("[!_]*/result.json"):
        out = {**json.loads(f.read_text(encoding="utf-8")), "job": f"template/{f.parent.name}"}
        parts, _ = jobs.load_parts(f.parent)
        if [p.name for p in parts] == [r["name"] for r in out["parts"]]:  # else the drawings changed since: nest again with --demo
            for p, r in zip(parts, out["parts"]):
                p.qty, p.fai, p.mirror, p.gap = r["qty"], r["fai"], r.get("mirror", 0), r.get("gap", 0.0)
            found[out["run"]] = parts, Config(**out["cfg"]), out["solutions"], f.parent.name, out
    return found


@app.get("/api/runs")
def api_runs():
    """This user's results, oldest first, after the ones kept with the template: a page shows them as it opens. What the
    user made of the template is not among them: a page always opens on the template as it is."""
    return [v[4] for v in _saved().values()] + [v[4] for k, v in RUNS.items() if k[0] == jobs.USER.get() and not v[4]["job"].startswith("template/")]


def _get(run, sol):
    hit = RUNS.get((jobs.USER.get(), run)) or _saved().get(run)
    if not hit or not 0 <= sol < len(hit[2]):
        raise HTTPException(404, "run expired; nest again")
    return hit


def _send(data, name, mime):
    """A download made in memory: nothing is kept on the server."""
    return Response(data, media_type=mime, headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}"})


@app.get("/api/dxf")
def api_dxf(run: str, sol: int, plate: int):
    """One plate as DXF."""
    parts, cfg, sols, job, out = _get(run, sol)
    _open(out["job"])
    s = sols[sol]
    if not 0 <= plate < len(s["plates"]):
        raise HTTPException(404, "no such plate")
    if cfg.shape == "rect":
        ents = [("Sheets", "poly", [(-x, -y), (x, -y), (x, y), (-x, y)]) for d in (0, cfg.edge) for x, y in [(cfg.plate_w / 2 - d, cfg.plate_h / 2 - d)]]
    else:
        R, r = cfg.plate_d / 2, cfg.hole_d / 2
        ents = [("Sheets", "circle", (0, 0, R)), ("Sheets", "circle", (0, 0, R - cfg.edge))]
        if r:
            ents += [("Sheets", "circle", (0, 0, r)), ("Sheets", "circle", (0, 0, r + cfg.edge))]
        for k in range(3):
            a = math.radians(SECTOR_START + 120 * k)
            ents.append(("Sheets", "line", [((r + cfg.edge) * math.cos(a), (r + cfg.edge) * math.sin(a)),
                                            ((R - cfg.edge) * math.cos(a), (R - cfg.edge) * math.sin(a))]))
    for p in s["plates"][plate]:
        part = parts[p["part"]]
        g = place(part, p)
        for poly in getattr(g, "geoms", [g]):
            ents += [("1", "poly", list(ring.coords[:-1])) for ring in [poly.exterior, *poly.interiors]]
        a = math.radians(p["angle"])
        rot = np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]]) * ([[-1], [1]] if p.get("mirror") else 1)
        ents += [("2", "line", (np.asarray(pts) @ rot + (p["x"], p["y"])).tolist()) for pts in part.detail]
        ents.append(("Labels", "text", (p["x"], p["y"], 4, part.name)))
        if p["fai"]:
            ents.append(("Core", "text", (p["x"], p["y"] + 6, 8, "CORE")))
        if p.get("mirror"):
            ents.append(("Mirror", "text", (p["x"], p["y"] - 6, 4, "MIRROR")))
    return _send(dxf.dumps(ents), f"{job}_solution{sol + 1}_plate{plate + 1}.dxf", "application/dxf")


@app.get("/api/csv")
def api_csv(run: str, sol: int):
    _, cfg, sols, _, _ = _get(run, sol)
    cols = {"total": "total", **({} if cfg.shape == "rect" else {"centre": "centre", "A": "sector A", "B": "sector B", "C": "sector C", "fai": "core"}), "mirror": "mirrored"}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["plate", "part", *cols.values()])
    for k, st in enumerate(sols[sol]["stats"]):
        for name, c in st["counts"].items():
            w.writerow([k + 1, name, *(c.get(x, 0) for x in cols)])
    # BOM so Excel opens the UTF-8 file correctly
    return _send("﻿" + buf.getvalue(), f"{run}_solution{sol + 1}_stats.csv", "text/csv")


@app.get("/api/pdf")
def api_pdf(run: str, sol: int = 0, lang: str = "zh"):
    """Report of one solution (the best one unless told otherwise); ai_guided's says what it was asked."""
    parts, cfg, sols, job, out = _get(run, sol)
    said = out["instruction"] if sols[sol]["key"] == "jev" else ""
    said = _shown(out["job"]).get(lang, {}).get(said, said)
    return _send(pdf.build(parts, cfg, sols, sol, job, run, lang, said), f"{job}_{run}_{sols[sol]['name']}.pdf", "application/pdf")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

if __name__ == "__main__":
    import uvicorn
    import argparse
    import logging
    import socket
    import sys
    # on Windows every nesting worker is a fresh Python that runs the start script again, the whole server with it
    # (3.6 s for 14 workers): a start script without a path is not run again, and the workers need only the engine
    del sys.modules["__main__"].__file__
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")  # 0.0.0.0 opens it to the office network; there is no login
    ap.add_argument("--demo", action="store_true")  # nest the template groups, keep the results, and stop
    if ap.parse_args().demo:
        raise SystemExit(demo())
    host = ap.parse_args().host
    if host == "0.0.0.0":  # uvicorn's "running on" line then shows the address colleagues open
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))  # sends nothing: it only asks which interface faces the network
                ip = s.getsockname()[0]
            show = logging.Filter()
            show.filter = lambda r: setattr(r, "args", tuple(ip if a == host else a for a in r.args or ())) or True
            logging.getLogger("uvicorn.error").addFilter(show)
        except OSError:
            pass
    uvicorn.run(app, host=host, port=8000)
