"""A job = a folder of part DXFs. Past NX jobs also hold result sub-folders whose PDF gives the quantities."""
import contextvars
import json
import os
import re
import shutil
from pathlib import Path

from pypdf import PdfReader
from shapely.affinity import translate

from . import dxf
from .nesting import Part

ROOT = Path(__file__).parent.parent
DATA = Path(os.environ.get("NESTING_DATA") or ROOT)  # where groups are written: beside the program, or the desktop app's own folder
INBOX = "_inbox"  # loose DXF uploads waiting to be dragged into a group
USER = contextvars.ContextVar("user", default="")  # whose groups "jobs/…" means; "" is no browser user (scripts)


def home():
    """The current user's own groups, inbox and settings: jobs/web/<user>/ for a browser, jobs/ itself for scripts."""
    return DATA / "jobs" / "web" / USER.get() if USER.get() else DATA / "jobs"


def _dirs():
    """The only places jobs may live: the user's own groups and the shared template that the app shows as its example.
    sample/ (past NX jobs, only on the machines that have them) is for the scripts, which have no user."""
    return {"jobs": home(), **({"template": ROOT / "template"} if USER.get() else {"sample": ROOT / "sample"})}


def job_path(job):
    """Resolve 'template/xyz' or the user's own 'jobs/xyz' safely (job ids come from the browser)."""
    d, _, name = job.partition("/")
    base = _dirs().get(d)
    p = (base / name).resolve() if base else None
    if not p or p.parent != base.resolve() or not p.is_dir():
        raise ValueError(f"unknown job: {job}")
    return p


def list_jobs():
    """Group ids. Folders starting with "_" (the inbox of loose uploads, an example kept out of sight) are not groups."""
    return sorted(f"{d}/{p.name}" for d, base in _dirs().items() if base.is_dir() for p in base.iterdir()
                  if p.is_dir() and not p.name.startswith("_"))


def inbox():
    p = home() / INBOX
    p.mkdir(parents=True, exist_ok=True)
    return p


def clean_name(name):
    """A group name typed in the browser -> a safe folder name (CJK allowed)."""
    return re.sub(r"[^\w\-. ]", "_", name).strip(". _")


def new_group(name):
    base, n = clean_name(name) or "新群組", 1
    while (home() / (base if n == 1 else f"{base} {n}")).exists():
        n += 1
    p = home() / (base if n == 1 else f"{base} {n}")
    p.mkdir(parents=True)
    return f"jobs/{p.name}"


def rename(folder, name):
    name = clean_name(name)
    if not name:
        raise ValueError("need a name")
    dst = folder.with_name(name)
    if dst != folder:
        if dst.exists():
            raise ValueError("name already used")
        folder.rename(dst)
    return f"jobs/{name}"


def rename_part(folder, old, new):
    """Rename one drawing; its saved quantity follows. Same name rules as an upload."""
    new = re.sub(r"(?i)\.dxf$", "", re.sub(r"[^\w\-.]", "_", new)).strip(". _")
    have = files(folder)
    if not new or old not in have:
        raise ValueError("need a name")
    if new != old:
        dst = have[old].with_name(new + have[old].suffix)
        if dst.exists():
            raise ValueError("name already used")
        have[old].rename(dst)
        q = saved(folder)
        if old in q:
            q[new] = q.pop(old)
            (folder / "job.json").write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")


def copy_group(src):
    """A new editable group with the same drawings and quantities (past NX jobs included)."""
    job = new_group(f"{src.name} 複製")
    dst, ref, q = job_path(job), nx_reference(src), saved(src)
    transfer(src, list(files(src)), dst, False)
    if ref:  # quantities that only exist in the NX report
        save(dst, {n: [ref["qty"].get(n.lower(), 0), 0] for n in files(src) if n not in q})
    if conditions(src).exists():  # its instruction names these parts
        shutil.copy(conditions(src), conditions(dst))
    return job


def nx_reference(folder):
    """Quantities and plate stats from the newest NX result PDF in a past job, or None."""
    pdfs = sorted(folder.glob("*/*.pdf"), key=lambda p: p.stat().st_mtime)
    if not pdfs:
        return None
    qty, util = {}, []
    for page in PdfReader(pdfs[-1]).pages:
        text = page.extract_text()
        util += [float(u) for u in re.findall(r"Sheet Utilization\s+([\d.]+)", text)]
        # row quantities are already totals over all copies of a duplicated plate ("x 2")
        for name, n in re.findall(r"(\S+)_dxf\s+(\d+)\s+[\d.]+ mm", text):
            qty[name.lower()] = qty.get(name.lower(), 0) + int(n)
    # the report merges identical plates into one entry; the real plate count is in the DXF names "_3 x 2 Sheet..."
    # NX also exports the unused remnant sheet: it has nothing on the cut layer and is not a plate
    copies = [int(m[1]) for f in pdfs[-1].parent.glob("*.dxf") for m in [re.search(r"_\d+ x (\d+) Sheet", f.name)]
              if m and re.search(rb"\n\s*8\s*\n1\s*\n", f.read_bytes())]
    return {"file": pdfs[-1].name, "qty": qty, "utilization": util, "plates": sum(copies) or len(util)}


def library(cut_layer="1"):
    """-> [(job id, Part)]: every drawing in the user's own groups, once per name (the template's are not handed out)."""
    out = {}
    for job in (j for j in list_jobs() if j.startswith("jobs/")):
        for name, f in files(job_path(job)).items():
            if name not in out:
                try:
                    out[name] = job, Part(name, _outline(f, cut_layer, "2")[0], 0)
                except Exception:  # a bad drawing is reported when its group is opened
                    pass
    return [out[n] for n in sorted(out)]


_outlines = {}  # (path, mtime) -> parsed drawing; DXF parsing is the slow part of opening a group


def _outline(f, cut_layer, detail_layer):
    key = (str(f), f.stat().st_mtime, cut_layer, detail_layer)
    if key not in _outlines:
        poly, warn = dxf.outline(f, cut_layer)
        c = poly.centroid
        detail = [[(x - c.x, y - c.y) for x, y in pts] for e in dxf.read_entities(f) if e[1] == detail_layer
                  for pts in [dxf.flatten(e)] if len(pts) >= 2]
        _outlines[key] = (translate(poly, -c.x, -c.y), detail, warn)
    return _outlines[key]


def conditions(folder):
    """The file of a group's own nesting conditions and instruction (app._settings()); a group without one is nested
    under the user's."""
    return folder / "settings.json"


def saved(folder):
    """What the operator saved for this group: {part name: [qty, fai, mirror, gap]} (see Part), without the last two while
    they are 0."""
    f = folder / "job.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def counts(qty):
    """{part name: [qty, fai, mirror, gap]} from the browser or a file, kept to what a job can hold."""
    keep = lambda n, most: max(0, min(n, most))
    return {str(k): [*(int(keep(n, 5000)) for n in v[:3]), float(keep(v[3], 200))]
            for k, v in ((k, (*v, 0, 0)) for k, v in qty.items() if len(v) in (2, 4))}


def save(folder, qty):
    new = {k: v if any(v[2:]) else v[:2] for k, v in counts(qty).items()}
    (folder / "job.json").write_text(json.dumps({**saved(folder), **new}, ensure_ascii=False, indent=1), encoding="utf-8")


def files(folder):
    return {f.stem: f for f in sorted(folder.glob("*.dxf"))}


def transfer(src, names, dst, move):
    """Copy (or move) part drawings and their saved quantities from one group to another."""
    have, q = files(src), saved(src)
    for n in names:
        if n in have and src != dst:
            shutil.copy2(have[n], dst / have[n].name)
            if n in q:
                save(dst, {n: q[n]})
            if move:
                have[n].unlink()


def load_parts(folder, cut_layer="1", detail_layer="2"):
    """-> (list of Part with centroid at origin, list of warnings).
    qty: what the operator saved, else the NX report of a past job, else 1."""
    ref, q = nx_reference(folder), counts(saved(folder))
    parts, warnings = [], []
    for name, f in files(folder).items():
        try:
            poly, detail, warn = _outline(f, cut_layer, detail_layer)
        except Exception as e:  # one bad drawing must not block the whole job
            warnings.append(f"{f.name}: skipped ({e})")
            continue
        if warn:
            warnings.append(f"{f.name}: {warn}")
        qty, fai, mirror, gap = q.get(name) or [ref["qty"].get(name.lower(), 0) if ref else 1, 0, 0, 0.0]
        parts.append(Part(name, poly, qty, fai, detail=detail, mirror=mirror, gap=gap))
    return parts, warnings
