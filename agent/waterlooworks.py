"""WaterlooWorks "Employer-Student Direct" postings.

These are co-op jobs where you apply to the employer yourself (their site, or by email), which is
exactly what the agent does. The extension reads them from your signed-in WaterlooWorks page
(extension/waterlooworks.js); this module turns them into queue entries:

  * "Apply direct by website" -> queued like any other job, at the employer's own link;
  * "Apply direct by email"   -> listed for you (the agent can't send email): the address, the
                                 deadline, and a Cover letter button;
  * the application deadline is kept: closer deadlines rank higher, passed ones drop out.

WaterlooWorks calls May-August "Spring", so both "Spring 2027" and "Summer 2027" in targets.yaml
mean its "2027 - Spring" term.
"""
import json
import re
import time
from datetime import datetime

from . import db
from .config import targets
from .score import ats_of, evaluate
from .sources import _category

PAGE = "https://waterlooworks.uwaterloo.ca/myAccount/co-op/direct/jobs.htm"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL = re.compile(r"https?://[^\s<>\"')\]]+")


def ww_terms(t=None):
    """targets.yaml terms ("Summer 2027") -> WaterlooWorks' names ("2027 - Spring")."""
    out = []
    for term in (t or targets()).get("terms", []):
        m = re.match(r"(Winter|Spring|Summer|Fall)\s+(\d{4})", term, re.I)
        if m:
            season = "Spring" if m[1].lower() in ("spring", "summer") else m[1].title()
            name = f"{m[2]} - {season}"
            if name not in out:
                out.append(name)
    return out


def our_term(ww):
    m = re.match(r"(\d{4})\s*-\s*(Winter|Spring|Fall)", ww or "")
    return f"{m[2]} {m[1]}" if m else "N/A"


def title_pattern(t=None):
    """Titles wanted whatever term they're filed under ("Summer 2027 Intern")."""
    years = sorted({m for term in (t or targets()).get("terms", []) for m in re.findall(r"\d{4}", term)})
    return rf"(summer|spring)\s*({'|'.join(years)})" if years else ""


def known():
    """Posting ids already imported with their description and how to apply (the extension
    skips re-opening those)."""
    with db.conn() as c:
        return [r["id"][3:] for r in c.execute(
            "SELECT id FROM jobs WHERE id LIKE 'ww-%' AND ats<>'waterlooworks' AND (jd LIKE '%Job Summary%' OR jd LIKE '%Job Responsibilities%' OR jd LIKE '%Required Skills%')")]


def _deadline(s):
    for fmt in ("%b %d, %Y %I:%M %p", "%B %d, %Y %I:%M %p", "%b %d, %Y", "%B %d, %Y"):
        try:
            return int(datetime.strptime(re.sub(r"\s+", " ", s or "").strip(), fmt).timestamp())
        except ValueError:
            pass
    return None


def _apply(fields):
    """('website', url) | ('email', address) | ('other', what it says)."""
    how = fields.get("Application Delivery", "")
    by_label = lambda rx: next((v for k, v in fields.items() if re.search(rx, k, re.I)), "")
    url = next(iter(URL.findall(by_label(r"website|go to|url|link"))), "")
    email = next(iter(EMAIL.findall(by_label(r"e-?mail|send to"))), "")
    if re.search(r"website", how, re.I) and url:
        return "website", url.rstrip(".,")
    if re.search(r"e-?mail", how, re.I) and email:
        return "email", email
    if url:
        return "website", url.rstrip(".,")
    if email:
        return "email", email
    return "other", how


def to_job(p, t=None):
    """One posting from the page -> a jobs row (dict), or None when it can't be used."""
    f = p.get("fields") or {}
    pid = str(p.get("id") or "").strip()
    if not pid or not p.get("title"):
        return None
    kind, target = _apply(f) if f else ("unknown", "")
    place = ", ".join(x for x in (f.get("Job - City") or p.get("city"), f.get("Job - Province/State"), f.get("Job - Country")) if x)
    # A bare city from the results table ("Saint John") can't be placed in a country, and would be
    # filtered as "somewhere else": the location only counts once the posting's own page gave it.
    locations = [place] if place and ("," in place or not p.get("city")) else []
    if re.search(r"remote|virtual", f.get("Employment Location Arrangement", ""), re.I) and not re.search(r"hybrid|in-person", f.get("Employment Location Arrangement", ""), re.I):
        locations.append("Remote")
    level = f.get("Level") or p.get("level") or ""
    parts = [f"{k}: {f[k]}" for k in ("Work Term Duration", "Employment Location Arrangement", "Level", "Compensation and Benefits") if f.get(k)]
    parts += [f"{k}\n{f[k]}" for k in ("Job Summary", "Job Responsibilities", "Required Skills", "Special Job Requirements",
                                       "Special Work Term Start/End Date Considerations", "Additional Application Information") if f.get(k)]
    deadline = _deadline(p.get("deadline") or f.get("Application Deadline") or "")
    due = time.strftime("%b %-d", time.localtime(deadline)) if deadline else ""
    note = {"website": f"WaterlooWorks {pid}: apply on the employer's site" + (f" by {due}" if due else ""),
            "email": f"WaterlooWorks {pid}: apply by email to {target}" + (f" by {due}" if due else ""),
            "other": f"WaterlooWorks {pid}: {target or 'see the posting for how to apply'}",
            "unknown": f"WaterlooWorks {pid}"}[kind]
    return {
        "id": f"ww-{pid}", "company": p.get("organization") or f.get("Organization") or "", "title": p["title"],
        "url": target if kind == "website" else f"{PAGE}#{pid}", "ats": ats_of(target) if kind == "website" else ("email" if kind == "email" else "waterlooworks"),
        "locations": locations, "terms": [our_term(p.get("term") or f.get("Work Term", ""))], "category": _category(p["title"]),
        "posted": int(time.time()), "source": "waterlooworks", "jd": "\n\n".join(parts)[:20000], "deadline": deadline,
        "level": re.sub(r"\s*\n\s*", ", ", level).strip(), "note": note, "duration": f.get("Work Term Duration", ""), "apply": kind,
    }


def _judge(job, t):
    """(status, score, reasons). A posting for a longer work term than yours is dropped here,
    since that's said in its own field rather than its title."""
    d = job.get("duration") or ""
    if re.search(r"\b(8|12|16)[\s-]*month", d, re.I) and not re.search(r"\b4\b|prefer", d, re.I):     # "8 month ... preferred" is still open to you
        return "filtered", 0, [f"work term: {d}"]
    keep, score, why = evaluate(job, t)
    if not keep:
        return "filtered", 0, why
    if job["apply"] != "website":
        return "new", score, why                 # yours to send (email) or to look at
    return ("queued" if t.get("auto_queue", True) else "new"), score, why


def import_postings(postings):
    """Add or refresh postings. Returns counts for the popup and dashboard."""
    t = targets()
    out = {"seen": len(postings), "added": 0, "updated": 0, "queued": 0, "email": 0, "filtered": 0, "duplicates": 0}
    for p in postings:
        job = to_job(p, t)
        if not job:
            continue
        old = db.get_job(job["id"])
        if old:                                  # seen before: keep its status, refresh what may have changed
            patch = {k: job[k] for k in ("deadline", "level") if job.get(k)}
            if job["jd"] and len(job["jd"]) > len(old.get("jd") or ""):
                patch["jd"] = job["jd"]
            if p.get("fields") and old.get("ats") == "waterlooworks" and job["apply"] in ("website", "email"):   # first seen without details
                status, score, why = _judge(job, t)
                patch.update(url=job["url"], ats=job["ats"], note=job["note"], locations=json.dumps(job["locations"]), score=score, reasons=", ".join(why),
                             **({"status": status} if old["status"] in ("new", "queued", "filtered") else {}))
            if patch:
                db.set_job(job["id"], **patch)
                out["updated"] += 1
            continue
        if job["apply"] == "website":            # the same link already came from another list: tag that one instead
            from .scrape import clean_url, eightfold_target
            job["url"] = clean_url(job["url"])
            to = eightfold_target(job["url"])          # NVIDIA's Eightfold page applies on Workday
            if to:
                job.update(url=to, ats=ats_of(to))
            base = re.sub(r"/(apply|application)$", "", job["url"])
            same = [base, base + "/", base + "/apply", base + "/application"]
            with db.conn() as c:
                dup = c.execute(f"SELECT id FROM jobs WHERE status<>'removed' AND url IN ({','.join('?' * len(same))}) LIMIT 1", same).fetchone()
            if dup:
                db.set_job(dup["id"], deadline=job["deadline"], level=job["level"], note=job["note"] + " (also on WaterlooWorks)")
                out["duplicates"] += 1
                continue
        status, score, why = _judge(job, t)
        with db.conn() as c:
            c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,posted,source,score,reasons,jd,status,note,deadline,level,created,updated) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job["id"], job["company"][:120], job["title"][:200], job["url"], job["ats"], json.dumps(job["locations"]), json.dumps(job["terms"]),
                       job["category"], job["posted"], "waterlooworks", score, ", ".join(why), job["jd"], status, job["note"], job["deadline"], job["level"],
                       db.now(), db.now()))
        out["added"] += 1
        if status == "filtered":
            out["filtered"] += 1
        elif job["apply"] == "email":
            out["email"] += 1
        elif status == "queued":
            out["queued"] += 1
    return out
