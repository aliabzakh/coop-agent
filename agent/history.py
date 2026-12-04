"""Work history and education for forms that make you type them in again (Workday's
"My Experience", iCIMS and Oracle profiles).

Everything comes from profile.yaml -> experience / education, which mirror the résumé. The form
filler tells us where each field sits (its section heading and its id), and this module works
out which entry and which part of it the field wants: "Work Experience 2 -> end date -> month".
"""
import calendar
import re

from .config import profile

WORK = re.compile(r"work.?(experience|history)|professional experience|employment (history|experience)|job history|^experience\b|previous (job|employer)s?\b", re.I)
EDU = re.compile(r"\beducation|academic (background|history)|school(ing)? (information|history)", re.I)
# The first field of an entry: seeing it again means the next entry has started.
MONTHS = [calendar.month_name[i] for i in range(1, 13)]


def _ym(s):
    """'2025-07', 'September 2026' or '2030' -> (year, month or None)."""
    s = str(s or "").strip()
    m = re.match(r"(\d{4})-(\d{1,2})", s)
    if m:
        return int(m[1]), int(m[2])
    m = re.match(r"([A-Za-z]{3,})\.? (\d{4})", s)
    if m:
        for i, name in enumerate(MONTHS, 1):
            if name.lower().startswith(m[1].lower()[:3]):
                return int(m[2]), i
    m = re.match(r"(\d{4})$", s)
    return (int(m[1]), None) if m else None


def _resume_bullets(company):
    """The résumé's own bullets for that employer, as plain text."""
    try:
        from .tailor import MASTER, parse, plain
        for sec in parse(MASTER.read_text())["sections"]:
            for e in sec["entries"]:
                if company.lower() in plain(e["head"]).lower():
                    return "\n".join(plain(b["tex"]) for b in e["bullets"])
    except Exception:
        pass
    return ""


def experience(p=None):
    out = []
    for e in (p or profile()).get("experience") or []:
        out.append({"company": e.get("company", ""), "title": e.get("title", ""), "location": e.get("location", ""),
                    "start": _ym(e.get("start")), "end": _ym(e.get("end")), "current": bool(e.get("current")) or not e.get("end"),
                    "start_day": e.get("start_day"), "end_day": e.get("end_day"),
                    "description": (e.get("description") or _resume_bullets(e.get("company", ""))).strip()})
    return out


def education(p=None):
    e = (p or profile())["education"]
    grad = _ym(f"{e.get('graduation_month', '')} {e.get('graduation_year', '')}") or _ym(e.get("graduation_year"))
    return [{"school": e["school"], "degree": e["degree"], "degree_level": e.get("degree_level", ""), "major": e["major"],
             "gpa": e.get("gpa") or "", "start": _ym(e.get("start")), "end": grad, "current": bool(e.get("currently_enrolled"))}]


def counts(p=None):
    """How many entries each repeating section should have (the filler presses "Add" that often)."""
    return {"work": len(experience(p)), "edu": len(education(p))}


# ---------------------------------------------------------------- which entry is this field in?
# Greenhouse's newer boards head these blocks with a plain <p> ("Education", "Employment"), but name
# every field after its block: school--0, start-year--0 (education); company-name-0, start-date-year-0 (employment).
GH_EDU = re.compile(r"^(school|degree|discipline|start-month|start-year|end-month|end-year)--\d+$")
GH_WORK = re.compile(r"^(company-name|title|start-date-month|start-date-year|end-date-month|end-date-year|current-role)-\d+$")


def _kind(f):
    hint, sec = f.get("hint") or "", f.get("section") or ""
    if GH_WORK.match(hint):
        return "work"
    if GH_EDU.match(hint):
        return "edu"
    if re.search(r"work.?(experience|history)|employment|jobhistory", hint, re.I) or WORK.search(sec):
        return "work"
    if re.search(r"\beducation|education_?history|school", hint, re.I) or EDU.search(sec):
        return "edu"
    return None


def assign_entries(fields):
    """Tag each field that sits in a work/education block with (kind, n). Blocks repeat, and a
    block starts over when one of its labels shows up again."""
    out, n, seen = {}, {"work": 0, "edu": 0}, {"work": set(), "edu": set()}
    for f in fields:
        kind = _kind(f)
        if not kind:
            continue
        label = re.sub(r"[^a-z]+", " ", (f.get("label") or "").lower()).strip()
        if not n[kind] or label in seen[kind]:
            n[kind] += 1
            seen[kind] = set()
        seen[kind].add(label)
        out[f["key"]] = (kind, n[kind])
    return out


def realign(fields, entries, p=None):
    """A saved form opened again lists its blocks in its own order (Workday sorts them by date), and
    the filler leaves filled boxes alone. So a block that already names a company or school keeps
    that entry, and the empty blocks take the entries not on the page yet, in order."""
    out = dict(entries)
    for kind, rows, key, rx in (("work", experience(p), "company", r"compan|employer|organi[sz]ation"),
                                ("edu", education(p), "school", r"school|universit|college|institution")):
        blocks = sorted({n for k, n in entries.values() if k == kind})
        if not blocks:
            continue
        taken = {}
        for f in fields:
            e = entries.get(f.get("key"))
            v = (f.get("value") or "").strip().lower() if isinstance(f.get("value"), str) else ""
            if not e or e[0] != kind or not v or e[1] in taken or not re.search(rx, f.get("label") or "", re.I):
                continue
            for i, r in enumerate(rows):
                name = (r.get(key) or "").strip().lower()
                if name and (name == v or name in v or v in name) and i + 1 not in taken.values():
                    taken[e[1]] = i + 1
                    break
        free = [i + 1 for i in range(len(rows)) if i + 1 not in taken.values()]
        spare = len(rows) + 1
        where = {}
        for b in blocks:
            if b in taken:
                where[b] = taken[b]
            elif free:
                where[b] = free.pop(0)
            else:
                where[b], spare = spare, spare + 1     # more blocks than entries: nothing for it
        for k, (kd, n) in entries.items():
            if kd == kind:
                out[k] = (kd, where[n])
    return out


# ---------------------------------------------------------------- what part does it want?
def _date_part(f):
    """('start'|'end', 'month'|'year'|'day'|None) for a date field, else None."""
    text = f"{f.get('hint') or ''} {f.get('label') or ''}"
    if re.search(r"start|from\b|begin|first.?year|date attended from", text, re.I):
        which = "start"
    elif re.search(r"end|\bto\b|until|last.?year|graduat|complet|expected", text, re.I):
        which = "end"
    else:
        return None
    label = (f.get("label") or "").lower()
    tail = (f.get("hint") or "").lower().rsplit("--", 1)[-1]
    for part in ("month", "day", "year"):
        if re.search(rf"\b{part}\b", label) or f"section{part}" in tail or tail.endswith(part):
            return which, part
    if re.search(r"year(attended)?$|year\b", tail) and "date" not in tail:
        return which, "year"
    return which, None


def _date(ym, part, f, day=None, end=False):
    if not ym:
        return None
    y, m = ym
    opts = f.get("options") or []
    if part == "year":
        return str(y)
    if m is None:
        return str(y) if part is None else None
    last = calendar.monthrange(y, m)[1]
    d = int(day or (last if end else 1))
    if part == "month":
        if opts:
            return next((o for o in opts if o.strip().lower() in (MONTHS[m - 1].lower(), MONTHS[m - 1][:3].lower(), str(m), f"{m:02d}")), MONTHS[m - 1])
        return f"{m:02d}"
    if part == "day":
        return f"{d:02d}"
    if f.get("type") == "date":
        return f"{y}-{m:02d}-{d:02d}"
    ph = (f.get("placeholder") or "").upper().replace(" ", "")
    if "DD" in ph and ph.startswith("YYYY"):
        return f"{y}-{m:02d}-{d:02d}"
    if "DD" in ph:
        return f"{m:02d}/{d:02d}/{y}"
    if ph == "YYYY":
        return str(y)
    if opts:
        return next((o for o in opts if str(y) in o and MONTHS[m - 1][:3].lower() in o.lower()), None)
    return f"{m:02d}/{y}"


def value(f, entry, p=None):
    """The value for a field inside a work/education block, or None when this module has nothing
    for it. Returns (value, alternatives) so search boxes can try another spelling."""
    kind, n = entry
    rows = experience(p) if kind == "work" else education(p)
    if n > len(rows):
        return None, []
    e = rows[n - 1]
    text = f"{(f.get('hint') or '').rsplit('--', 1)[-1]} {f.get('label') or ''}".lower()
    dp = _date_part(f)
    if kind == "work":
        if re.search(r"current(ly)?.{0,20}(work|employ|position|job)|present|still (work|employ)", text):
            return ("Yes" if e["current"] else "No"), []
        if dp:
            which, part = dp
            if which == "end" and e["current"]:
                return None, []
            return _date(e[which], part, f, e.get(f"{which}_day"), end=which == "end"), []
        if re.search(r"job.?title|position|\btitle\b|\brole\b(?!.*descri)", text):
            return e["title"], []
        if re.search(r"compan|employer|organi[sz]ation", text):
            return e["company"], []
        if re.search(r"location|city", text):
            return e["location"] or None, []
        if re.search(r"descri|responsib|dut(y|ies)|summary|accomplish|details", text):
            return e["description"] or None, []
        return None, []
    if dp:
        which, part = dp
        return _date(e[which], part, f, end=which == "end"), []
    if re.search(r"school|universit|college|institution", text):
        return e["school"], [e["school"].replace("University of ", "") + " University"]
    if re.search(r"field.?of.?study|major|discipline|area of study|program|concentration", text):
        return e["major"], []
    if re.search(r"degree", text):
        opts = f.get("options") or []
        if opts:
            for guess in (e["degree"], e["degree_level"], "bachelor", "undergraduate"):
                hit = next((o for o in opts if guess and guess.lower() in o.lower()), None)
                if hit:
                    return hit, []
            return None, []
        return e["degree"], [e["degree_level"], "Bachelor's Degree", "Bachelors"]
    if re.search(r"gpa|grade.?(point|average)|overall result", text):
        return e["gpa"] or None, []
    return None, []
