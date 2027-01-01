"""AI decision layer on TypeSafe Jev (a typed decisions model, ~1 s per call).
Jev never places parts, and it does not advise on packing either: measured, its strategies gained nothing over the
engine's own search. It reads the operator's instruction. Once per job, before nesting, it is shown the parts by
their part numbers, with their sizes and a word for their shape, and answers typed questions about each: placed first
or last, how it may turn, kept to which zone, kept together with or apart from which others, how many in the centre,
how many a plate at most, its holes open to other parts or not, how many mirrored, how far from the others. The answers become rules that every strategy of
nesting.solve() keeps to. An unsure answer is no rule, and neither is a failed call: the job is then nested as the
search alone would nest it. Drawings never leave this machine: the model reads names and numbers, not outlines."""
import math
import os
import re
import ssl
from pathlib import Path

import httpx

from .nesting import RIM, _period

MODEL = os.environ.get("NEST_AI_MODEL", "~typesafe/jev-latest")
URL = "https://openrouter.ai/api/alpha/decisions"  # Jev is not a chat model; chat/completions rejects it
SURE = 0.6  # an answer below this probability is no rule: an unclear instruction is left to the search

# Every question is answered on its own, seeing the state but neither its key nor the other answers: each one names its
# part. {question: (what is asked, {answer: what it means})}; "none" is always there to be chosen, and "#" stands for
# one answer per number of pieces (see _counts()), of the distance per number of mm (see _distances())
ASK = {
    "order": ("When does the operator's instruction want {part} placed?", {
        "first": "It asks for this part to be placed first, before the others, to have priority, to be urgent, or to be "
                 "kept on one plate as far as possible.",
        "last": "It asks for this part to be placed last, left to the end, or used to fill the gaps the others leave.",
        "none": "It says nothing about when this part is placed, or does not mention this part."}),
    "turn": ("How does the operator's instruction let {part} be rotated?", {
        "fixed": "It forbids rotating this part: it stays as drawn.",
        "square": "It wants this part laid straight, horizontal or vertical, never tilted.",
        "none": "It says nothing about rotating this part, or does not mention this part."}),
    "zone": ("Where on the plate does the operator's instruction want {part}?", {
        "centre": "Every piece of this part only in the centre zone, the middle of the plate. Not this when it asks for a number of pieces at the centre.", "rim": "Only at the rim, the outer edge of the plate.",
        "A": "Only in sector A.", "B": "Only in sector B.", "C": "Only in sector C.",
        "left": "Only on the left half.", "right": "Only on the right half.",
        "top": "Only on the top (upper) half.", "bottom": "Only on the bottom (lower) half.",
        "not_centre": "Anywhere but the centre zone: it must stay out of the middle.",
        "not_rim": "Anywhere but the rim: it must stay away from the outer edge.",
        "none": "It names no place on the plate for this part, or does not mention this part. The holes of a part are not a place on the plate."}),
    "group": ("Does the operator's instruction ask for {part} to be placed together with other parts?", {
        "g1": "Yes: it is one of the first set of parts the instruction asks to keep together, next to each other or on the same plate.",
        "g2": "Yes: it is one of a second, separate set of parts the instruction wants together.",
        "g3": "Yes: it is one of a third, separate set of parts the instruction wants together.",
        "none": "No: it is not asked to be with any other part, or is not mentioned. Parts sent to the same zone or given the same rule are not thereby together."}),
    "core": ("How many pieces of {part} does the operator's instruction want at the centre of the plate?", {
        "#": "Exactly {n} of this part at the centre.",
        "none": "It gives no number of centre pieces for this part (every piece in the centre zone is not a number, and a number of pieces to mirror is not one at the centre), or does not mention this part."}),
    "most": ("Does the operator's instruction set a maximum number of pieces of {part} per plate?", {
        "#": "Yes: it says at most {n} of this part per plate, no more than {n} on any one plate.",
        "none": "No: it gives no maximum per plate for this part. A number of pieces to put at the centre or to mirror is not a maximum per plate. Or the part is not mentioned."}),
    "apart": ("Does the operator's instruction say that {part} must not be on the same plate as certain other parts?", {
        "s1": "Yes: it names this part among parts that must go on different plates from each other, never on one plate. The first such set.",
        "s2": "Yes: it names this part in a second set of parts that must go on different plates from each other.",
        "none": "No: it may share a plate with any other part, or is not mentioned. Parts the instruction wants placed together are the opposite of this."}),
    "holes": ("What does the operator's instruction say about placing other parts inside the holes of {part}?", {
        "open": "It wants other parts nested inside this part's holes, its inner opening put to use.",
        "shut": "It wants this part's holes left empty: nothing placed inside this part.",
        "none": "It says nothing about the holes of this part, or does not mention this part."}),
    "mirror": ("How many pieces of {part} does the operator's instruction want mirrored, that is flipped over or turned face down?", {
        "#": "Exactly {n} of this part mirrored.",
        "all": "All of this part mirrored: it asks for this part to be mirrored or flipped and gives no number.",
        "half": "Half of this part mirrored, the other half as drawn.",
        "none": "It says nothing about mirroring or flipping this part, or does not mention this part."}),
    "gap": ("What distance does the operator's instruction want kept between {part} and the parts around it?", {
        "#": "At least {n} mm of clearance around this part.",
        "none": "It gives no distance or clearance for this part, or does not mention this part."}),
}
MORE = {"type": "choice", "instructions": "Does the operator's instruction ask for anything other than: which parts are placed first or last, how parts "
        "may be rotated, which zone of the plate parts go in, which parts are kept together or on different plates, how many pieces "
        "go at the centre or on one plate at most, whether other parts go inside a part's holes, how many pieces are mirrored, "
        "what distance is kept around a part?",
        "criteria": {"no": "Everything it asks is one of those.",
                     "yes": "It also asks for something else, such as a change of the plate or the quantities, "
                            "a number of plates, or a way of laying parts out that none of those describes."}}
TURN = {"fixed": 360, "square": 90}  # answer -> Part.rot_step
UNITS = {"mm": 1, "公釐": 1, "公厘": 1, "毫米": 1, "ミリ": 1, "cm": 10, "公分": 10, "厘米": 10, "センチ": 10, "inch": 25.4, "吋": 25.4, "英吋": 25.4, "英寸": 25.4, "インチ": 25.4}  # in mm
SHAPES = {"ring": "round with a round hole", "disc": "round, no hole", "bar": "a long straight strip, more than 4 times as long as wide",
          "rectangle": "a rectangular plate or block, not a long strip", "arc": "a curved strip, part of a ring",
          "cross": "a plus sign", "sector": "a wedge or fan, a slice of a disc", "other": "none of these"}


def api_key():
    key = os.environ.get("OPENROUTER_API_KEY")
    env = Path(__file__).parent.parent / ".env"
    if not key and env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")  # tolerate "KEY = value"
            if name.strip() == "OPENROUTER_API_KEY":
                key = value.strip().strip("\"'")
    return key


def shape(poly):
    """A word for an outline, so that "the rings" or "the long bars" of an instruction find their numbers."""
    box = poly.minimum_rotated_rectangle.exterior.coords
    a, b = sorted((math.dist(box[0], box[1]), math.dist(box[1], box[2])), reverse=True)
    fill, solid, turn = poly.area / max(a * b, 1), poly.area / poly.convex_hull.area, _period(poly)
    if any(g.interiors for g in getattr(poly, "geoms", [poly])) and a < 1.1 * b and solid < 0.9:
        return "ring"
    if turn == 0:
        return "disc"
    if fill > 0.97:
        return "bar" if a > 4 * b else "rectangle"
    if solid < 0.8:
        return "cross" if turn == 90 else "arc"
    return "sector" if fill < 0.85 else "other"


def describe(parts):
    """What the model sees of the parts: part number, size, quantity and a shape word. No outline: drawings stay on this machine."""
    rows = []
    for i, p in enumerate(parts):
        if p.qty:
            box = p.poly.minimum_rotated_rectangle.exterior.coords
            a, b = sorted((math.dist(box[0], box[1]), math.dist(box[1], box[2])), reverse=True)
            rows.append({"id": i, "name": p.name, "shape": shape(p.poly), "qty": p.qty, "length": round(a), "width": round(b), "area": round(p.poly.area)})
    return rows


def _counts(text):
    """The numbers of pieces Jev may answer with: it chooses, it does not read numbers out, so the choices are 1 to 6
    and every number written in the instruction that is not a piece of a part number."""
    return sorted(set(range(1, 7)) | {int(n) for n in re.findall(r"(?<![A-Za-z0-9_.\-])\d{1,3}(?![A-Za-z0-9_.\-])", text)} - {0})


def _distances(text):
    """The distances Jev may answer with, {the answer: mm}: every number written in the instruction, in mm unless it names another
    unit, that is not (a piece of) a part number."""
    found = re.findall(rf"(?<![A-Za-z0-9_.\-])(?!0\d)(\d{{1,3}}(?:\.\d+)?)(?:\s*({'|'.join(UNITS)})|(?![A-Za-z0-9_\-]|\.\d))", text, re.I)
    return {f"{mm:g}": mm for mm in (round(float(n) * UNITS.get(unit.lower(), 1), 2) for n, unit in found) if 0 < mm <= 200}


def _jev(key, state, questions, timeout=60):
    """One request, and what it answers. It is trusted through the OS store (not certifi): company proxies re-sign TLS with a root that only Windows knows."""
    r = httpx.post(URL, timeout=timeout, verify=ssl.create_default_context(), headers={"Authorization": f"Bearer {key}"},
                   json={"model": MODEL, "state": state, "questions": questions})
    r.raise_for_status()
    return r.json()


def check(key):
    """What keeps Jev from being used with this key, in a few words (the page translates them); "" when nothing does.
    It asks one tiny question for real: that alone shows the key, its credit, the way there and the form of the reply at once."""
    if not re.fullmatch(r"sk-or-[\w-]+", key, re.A):  # another service's key, or a password, is not sent to OpenRouter
        return "應以 sk-or- 開頭"
    ask = {"type": "choice", "instructions": "Is the state the name of a colour?", "criteria": {"yes": "It is.", "no": "It is not."}}
    try:
        a = _jev(key, "red", {"q": ask}, 20)["answers"]["q"]
        return "" if a["choice"] in ask["criteria"] and isinstance(a["probabilities"], dict) else "Jev 回覆格式不對"
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        return {401: "API key 無效", 402: "額度不足", 403: "key 沒有權限", 429: "請求太頻繁"}.get(code, f"Jev 沒有回應 {code}")
    except httpx.HTTPError:
        return "連不上 OpenRouter"
    except (KeyError, TypeError, ValueError):
        return "Jev 回覆格式不對"


def rules(parts, cfg, instruction):
    """-> (rules, log). rules: the operator's instruction as nesting.solve() takes it, read by Jev in one request; empty
    when there is no instruction, nothing in it Jev is sure of, no key or a failed call - this never raises.
    log: {"model", "error", "more": the instruction also asks for what no rule can express}."""
    log, rows = {"model": "", "error": "", "more": False}, describe(parts)
    if not instruction.strip() or not rows:
        return {}, log
    key = api_key()
    if not key:
        return {}, {**log, "error": "no OPENROUTER_API_KEY; AI skipped"}
    sheet = cfg.shape == "rect"
    state = {"operator_instruction": instruction,
             "note": "The instruction names parts by their part number (\"name\"; a piece of a number stands for every part that "
                     "has it) or describes them by shape or size. length, width in mm. " + ("A plate is one rectangular sheet." if sheet else "A plate is one furnace load."),
             "parts": rows, "shapes": {k: v for k, v in SHAPES.items() if any(r["shape"] == k for r in rows)},
             "plate": {"length_mm": cfg.plate_w, "width_mm": cfg.plate_h, "rim": "the outer third, along the four sides"} if sheet else
                      {"diameter_mm": cfg.plate_d, "centre_zone": f"within {cfg.fai_radius:.0f} mm of the centre",
                       "rim": f"beyond {RIM * cfg.plate_d / 2:.0f} mm from the centre", "sectors": "outside the centre zone: A upper left, B bottom, C upper right"}}
    questions, nums, far = {"more": MORE}, _counts(instruction), _distances(instruction)
    for r in rows:
        part = f"part \"{r['name']}\" (a {r['shape']}, {r['length']} x {r['width']} mm, {r['qty']} pieces)"
        for name, (ask, c) in ASK.items():
            c = {**({str(n): c["#"].format(n=n) for n in (far if name == "gap" else nums)} if "#" in c else {}), **{k: v for k, v in c.items() if k != "#"}}
            questions[f"{name}_{r['id']}"] = {"type": "choice", "instructions": ask.format(part=part), "criteria": c}
    try:
        body = _jev(key, state, questions)
        ans = body["answers"]
        log["model"] = str(body.get("model", MODEL))
    except Exception as e:
        return {}, {**log, "error": f"AI call failed: {type(e).__name__}: {str(e)[:200]}"}

    def pick(q, sets=""):
        """The answer to question q if Jev is sure of it. Model output is untrusted: anything odd reads as "none".
        Answers that begin with the letter `sets` count as one when asked how sure: every answer is given alone, so which
        of two sets a part is in can be a toss-up when that it is in one is certain."""
        a = ans.get(q) if isinstance(ans, dict) else None
        c, pr = (a.get("choice"), a.get("probabilities")) if isinstance(a, dict) else (None, None)
        if not isinstance(c, str):
            return "none"
        p = [v for k, v in (pr if isinstance(pr, dict) else {}).items() if k == c or (sets and c[:1] == k[:1] == sets)] or [1.0]
        return c if all(isinstance(v, (int, float)) for v in p) and sum(p) >= SURE else "none"

    out, groups = {"first": [], "last": [], "turn": {}, "zone": {}, "centre": {}, "most": {}, "holes": {}, "mirror": {}, "gap": {}}, {}
    for i, qty in ((r["id"], r["qty"]) for r in rows):
        if (c := pick(f"order_{i}")) in ("first", "last"):
            out[c].append(i)
        if (c := pick(f"turn_{i}")) in TURN:
            out["turn"][i] = TURN[c]
        for q in ("group", "apart"):
            if (c := pick(f"{q}_{i}", q[0].replace("a", "s"))) in ("g1", "g2", "g3", "s1", "s2"):
                groups.setdefault(c, []).append(i)
        for q, k in (("core", "centre"), ("most", "most")):
            if (c := pick(f"{q}_{i}")).isdecimal() and int(c) in nums:
                out[k][i] = int(c)
        if (c := pick(f"holes_{i}")) in ("open", "shut"):
            out["holes"][i] = c == "open"
        if (c := pick(f"mirror_{i}")) in (some := {"all": qty, "half": qty // 2, **{str(n): n for n in nums}}):
            out["mirror"][i] = some[c]
        if (c := pick(f"gap_{i}")) in far:
            out["gap"][i] = far[c]
        # "3 of them at the centre" also reads as "in the centre zone", which would keep every piece there: the count wins
        if (c := pick(f"zone_{i}")) in ASK["zone"][1] and c != "none" and not (c == "centre" and i in out["centre"]):
            out["zone"][i] = c.replace("not_", "-")
    for kind, rule in (("g", "together"), ("s", "apart")):
        sets = [g for k, g in groups.items() if k[0] == kind]
        lone = [i for g in sets if len(g) == 1 for i in g]  # two parts of one set that each called theirs another
        out[rule] = [g for g in sets if len(g) > 1] + [lone] * (len(lone) > 1)
    # together and on different plates cannot both be meant: the one that costs plates gives way
    out["apart"] = [g for g in out["apart"] if not any(len(set(g) & set(t)) > 1 for t in out["together"])]
    log["more"] = pick("more") == "yes"
    if sheet:  # it has no centre and no sectors. Jev is asked about them all the same: without those answers to choose, "not in the centre" came back as "at the rim"
        lost = [i for i, z in out["zone"].items() if z.lstrip("-") in ("centre", "A", "B", "C")]
        log["more"] |= bool(lost or out["centre"])
        out["centre"], out["zone"] = {}, {i: z for i, z in out["zone"].items() if i not in lost}
    return {k: v for k, v in out.items() if v}, log
