"""Local server the Chrome extension talks to. Binds to 127.0.0.1 only."""
import base64
import contextlib
import json
import os
import pathlib
import random
import re
import threading
import time

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from . import answers, db, gmail_codes, outcomes, scrape, selfanswer, tailor
from .config import DATA, ROOT, blended_ats, claude_settings, looks_for, resume_variant, targets, token
from .score import countries, evaluate, page_blockers, rerank

@contextlib.asynccontextmanager
async def _lifespan(_app):
    _start()                     # defined at the bottom: the background threads
    yield


app = FastAPI(title="co-op agent", lifespan=_lifespan)


@app.middleware("http")
async def _in_flight(request, call_next):
    """Counts running requests, so a restart for new code waits for them (agent/reloader.py)."""
    from . import reloader
    reloader.enter()
    try:
        return await call_next(request)
    finally:
        reloader.leave()
# A navigator "ask" that is really "sign in / make an account here": not filed as a question.
ACCOUNT_ASK = re.compile(r"\b(sign ?(in|up)|log ?in|password|(create|make|register|open|set up)\b.{0,30}\baccount|account\b.{0,20}\b(needed|required))", re.I)
TOKEN = token()


def auth(x_agent_token: str = Header(default="")):
    if x_agent_token != TOKEN:
        raise HTTPException(401, "bad token: pair the extension with the token printed by `serve`")


# ---------------------------------------------------------------- queue
def _day_start():
    return int(time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)))


# Only the extension's own queue runs count as the agent applying (Blended; "auto" was its name before
# Blended). Anything else that ends up applied is you: Support, "I applied", and forms Claude in Chrome
# filled for you to submit.
AGENT_MODES = ("blended", "auto")
_AGENT_IN = "COALESCE(mode,'') IN ('blended','auto')"


def _counts():
    """Applied today by the agent (what the daily cap counts), this week in all, and jobs by status."""
    with db.conn() as c:
        today = c.execute(f"SELECT COUNT(*) FROM applications WHERE status='applied' AND {_AGENT_IN} AND finished>=?", (_day_start(),)).fetchone()[0]
        by_status = dict(c.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
        week = c.execute("SELECT COUNT(*) FROM applications WHERE status='applied' AND finished>=?", (db.now() - 7 * 86400,)).fetchone()[0]
    return today, week, by_status


def _you_today():
    """Applications you did yourself today: everything applied that the agent's queue didn't submit
    (Support, "I applied", forms Claude in Chrome filled and you submitted)."""
    with db.conn() as c:
        return c.execute(f"SELECT COUNT(*) FROM applications WHERE status='applied' AND NOT {_AGENT_IN} AND finished>=?", (_day_start(),)).fetchone()[0]


# ---------------------------------------------------------------- what's waiting for you
ASKED_NOTE = re.compile(r"^\d+ question\(s\) waiting|^needs essay", re.I)


def _open_by_job():
    """Open questions per job, split into essays (writing: the job sits in Stuck as "needs essay") and
    tick boxes (choices and short facts: "Questions for you")."""
    db.close_stale_questions()
    out = {}
    with db.conn() as c:
        for r in c.execute("SELECT q.*, j.company, j.title, j.url FROM questions q JOIN jobs j ON j.id=q.job_id "
                           "WHERE q.status='open' ORDER BY q.created DESC, q.id DESC"):
            q = db.row(r)
            q["essay"] = answers.is_essay(q.get("label"), q.get("field_type") or "text")
            out.setdefault(q["job_id"], {"essays": [], "ticks": []})["essays" if q["essay"] else "ticks"].append(q)
    return out


def essay_note(essays, ticks, note=""):
    """The Stuck card's note for a job that waits only on questions: "needs essay (2); 1 question for you"."""
    if not essays or (note and not ASKED_NOTE.search(note)):
        return note
    return f"needs essay ({len(essays)})" + (f"; {len(ticks)} question{'s' if len(ticks) != 1 else ''} for you" if ticks else "")


def _waiting_you(by_status):
    """Jobs that hold the queue (navigator.park_limit): ready ones, and Stuck ones that need you at the
    page. A job waiting only for its essays doesn't: the essays are written apart, and its tab waits in
    the "Stuck" tab group until they're saved."""
    open_q = _open_by_job()
    with db.conn() as c:
        essay_only = sum(1 for r in c.execute("SELECT id, note FROM jobs WHERE status='needs_you'")
                         if (o := open_q.get(r["id"])) and o["essays"] and not o["ticks"] and ASKED_NOTE.search(r["note"] or ""))
    return (by_status.get("ready") or 0) + (by_status.get("needs_you") or 0) - essay_only


@app.get("/api/status", dependencies=[Depends(auth)])
def status():
    t = targets()
    today, week, by_status = _counts()
    nav = t.get("navigator") or {}
    return {"today": today, "you_today": _you_today(), "week": week, "cap": t["caps"]["per_day"], "jobs": by_status,
            "pacing": t.get("pacing_seconds", [25, 45]), "auto_submit_ats": t.get("auto_submit_ats", []),
            "looks": {a: looks_for(a) for a in blended_ats()}, "blended_ats": blended_ats(), "park_limit": nav.get("park_limit", 10),
            "waiting_you": _waiting_you(by_status),
            "keep_tabs": bool(nav.get("keep_tabs", False)), "schedule": t.get("schedule") or {},
            "support": {"claude_project": (t.get("support") or {}).get("claude_project", ""), "variant": resume_variant(),
                        "upload_name": tailor.upload_name()},
            "waterlooworks": str((t.get("sources") or {}).get("waterlooworks", "manual")).lower(),
            "ww_hours": _ww_hours(t),
            "ext_version": _ext_version()}


def _ww_hours(t):
    """How often the extension reads WaterlooWorks by itself: sources.waterlooworks is a number of hours,
    "daily" (20 h), or manual / off (never)."""
    v = str((t.get("sources") or {}).get("waterlooworks", "manual")).lower()
    if v == "daily":
        return 20.0
    try:
        return max(1.0, float(v))
    except ValueError:
        return 0.0


def _ext_version():
    """Changes whenever a file of the extension changes (a fix from the nightly fixer, an update):
    the extension reloads itself between jobs when it sees a new one."""
    ext = ROOT / "extension"
    import hashlib       # not hash(): that changes every time the server starts
    sig = "|".join(f"{f.name}:{f.stat().st_mtime_ns}:{f.stat().st_size}" for f in sorted(ext.iterdir()) if f.is_file())
    return hashlib.sha1(sig.encode()).hexdigest()[:12]


def _recent_by_company(c):
    """Applications sent per company in the last 30 days (the per-company cap)."""
    return dict(c.execute(
        "SELECT j.company, COUNT(*) FROM applications a JOIN jobs j ON j.id=a.job_id "
        "WHERE a.status='applied' AND a.finished>=? GROUP BY j.company", (db.now() - 30 * 86400,)).fetchall())


def _mark_blended(queue, t, recent):
    """What Blended does with each row of the queue table, in the order it picks: "next" on the job it
    takes next, and why it passes over the others (they stay in the table for you)."""
    ats, cap, nxt = blended_ats(), t["caps"]["per_company_per_30_days"], None
    for x in queue:
        mine = x.get("source") == "manual"
        x["skip"] = ("needs your approval (Approve)" if x.get("status") == "new"
                     else "not on Greenhouse, Lever, Ashby or Workday: apply from the Support page" if x.get("ats") not in ats
                     else f"{cap} applications to {x['company']} in the last 30 days" if not mine and recent.get(x.get("company"), 0) >= cap
                     else "")
        if not x["skip"] and nxt is None:
            nxt = x["id"]
    for x in queue:
        x["next"] = x["id"] == nxt
    return queue


@app.get("/api/next", dependencies=[Depends(auth)])
def next_job(skip: str = ""):
    """The next job for the agent. skip: hiring systems to leave out ("workday" in the popup's
    "Blended, no Workday" mode)."""
    t = targets()
    rerank(max_age=0, t=t)           # every pick is made on current scores
    today, _, _ = _counts()
    if today >= t["caps"]["per_day"]:
        return {"job": None, "reason": f"daily cap of {t['caps']['per_day']} reached"}
    with db.conn() as c:
        # anything left in_progress for 30+ minutes goes back to the queue
        c.execute("UPDATE jobs SET status='queued' WHERE status='in_progress' AND updated < ?", (db.now() - 1800,))
        recent = _recent_by_company(c)
        # Blended only takes jobs on the hiring systems it can finish (Greenhouse, Lever, Ashby, Workday);
        # the rest are listed on the dashboard's Support page. Same order as the tables: yours first, then
        # current score (which already weighs how new a posting is).
        left_out = {x.strip().lower() for x in skip.split(",") if x.strip()}
        ats = [a for a in blended_ats() if a not in left_out]
        rows = c.execute(f"SELECT * FROM jobs WHERE status='queued' AND ats IN ({','.join('?' * len(ats))}) "
                         "ORDER BY COALESCE(priority,0) DESC, score DESC, posted DESC, id DESC LIMIT 200",
                         tuple(ats)).fetchall()
    from .score import ats_of
    for r in rows:
        job = db.row(r)
        if ats_of(job.get("url")) != job.get("ats"):      # a company careers site saved under a hiring system's name: not Blended's
            db.set_job(job["id"], ats=ats_of(job.get("url")))
            continue
        mine = job.get("source") == "manual"     # you added it: no filters, no per-company cap
        keep, _, why = (True, 0, []) if mine else evaluate(job, t)  # filters may have changed since this job was scraped
        if not keep:
            db.set_job(job["id"], status="filtered", reasons=", ".join(why))
            continue
        if not mine and recent.get(job["company"], 0) >= t["caps"]["per_company_per_30_days"]:
            continue
        db.set_job(job["id"], status="in_progress")
        return {"job": {k: job[k] for k in ("id", "company", "title", "url", "ats", "locations")}}
    names = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "workday": "Workday"}
    return {"job": None, "reason": "no queued " + ", ".join(names.get(a, a) for a in ats) + " jobs"}


# ---------------------------------------------------------------- planning
class PlanIn(BaseModel):
    job_id: str
    url: str = ""
    page_text: str = ""
    fields: list[dict]
    support: bool = False     # Support mode's on-page button: profile and saved answers only, no Claude
    variant: str = ""         # "regular" | "2031" (graduation year on the form and the résumé)


def _job_at(url):
    """A job already known at this address (queued, or one you drafted a cover letter for)."""
    u = (url or "").split("#")[0].split("?")[0].rstrip("/")
    if not u:
        return None
    for tail in ("/apply/applyManually", "/apply/autofillWithResume", "/apply/useMyLastApplication", "/apply", "/application"):
        if u.endswith(tail):
            u = u[: -len(tail)]
    u = re.sub(r"(myworkday(?:jobs|site)\.com)/[a-z]{2}-[A-Z]{2}/", r"\1/", u)   # Workday's /en-CA/ language prefix
    with db.conn() as c:
        r = c.execute("SELECT * FROM jobs WHERE url=? OR url=? OR resume_url LIKE ? ORDER BY updated DESC LIMIT 1", (u, u + "/", u + "%")).fetchone()
    return db.row(r)


def _support_plan(body):
    """Support fill: nothing is queued, filtered or asked, and the only Claude call is the cover letter.
    A job already known at this address uses its saved answers and its cover letter. A cover letter box
    (an optional one too, with cover_letter.optional) gets the letter you drafted, or one drafted now."""
    from urllib.parse import urlparse
    from . import letters, manual
    from .score import ats_of
    known = db.get_job(body.job_id) or _job_at(body.url)
    job = known or {
        "id": body.job_id, "company": urlparse(body.url).hostname or "", "title": "", "url": body.url, "ats": ats_of(body.url), "locations": []}
    steps = answers.build_plan(body.fields, job, body.page_text, variant=body.variant or None, use_llm=False,
                               optional_cover=letters.settings()["optional"])
    required = {f["key"] for f in body.fields if f.get("required")}
    for st in list(steps):
        if not (st["action"] == "upload" and st["value"] == "__COVER__"):
            continue
        if (DATA / "resumes" / job["id"] / "cover" / "resume.pdf").exists():
            continue
        try:
            if not known:          # a page that isn't a job yet: record it (not queued) so the letter has a home
                job = known = manual.add_job(body.url, text=body.page_text, queue=False)
            letters.pdf_for(job, job.get("jd") or body.page_text)
        except Exception as e:
            if st["key"] in required:
                st.update(action="ask", source=f"cover letter: couldn't draft one ({str(e)[:120]}); draft it on the Support page")
            else:                  # an optional box: leave it empty
                steps.remove(st)
    _catalog(body.fields, steps, job)
    return {"plan": steps, "asks": 0, "upload_name": tailor.upload_name(), "job_id": job["id"]}


def _catalog(fields, steps, job):
    """Grow the question catalog from every real form: how each question was answered."""
    by_step = {s["key"]: s for s in steps}
    for f in fields:
        s = by_step.get(f["key"])
        how = "skipped (optional)" if not s else ("needs you" if s["action"] == "ask" else s.get("source", ""))
        val = None if not s or s["action"] == "ask" else str(s.get("value"))[:300]
        try:
            db.catalog_record(f.get("label") or "", f.get("type"), f.get("options"), f.get("required"), job.get("company"), how, val)
        except Exception as e:
            print("catalog:", repr(e))


@app.post("/api/plan", dependencies=[Depends(auth)])
def plan(body: PlanIn):
    if body.support:
        return _support_plan(body)
    job = db.get_job(body.job_id)
    if not job and body.url:   # "Fill this page" on a job that isn't in the queue
        from urllib.parse import urlparse
        from .score import ats_of
        with db.conn() as c:
            c.execute("INSERT OR IGNORE INTO jobs(id,company,title,url,ats,locations,terms,status,posted,source,created,updated) "
                      "VALUES(?,?,?,?,?,'[]','[]','in_progress',?,'manual',?,?)",
                      (body.job_id, urlparse(body.url).hostname or "manual", body.job_id, body.url, ats_of(body.url),
                       db.now(), db.now(), db.now()))
        job = db.get_job(body.job_id)
    if not job:
        raise HTTPException(404, "unknown job")
    blocker = page_blockers(body.page_text, countries(job.get("locations")))
    if blocker:
        db.set_job(job["id"], status="filtered", note=blocker)
        return {"skip": blocker}
    if body.page_text and not job.get("jd"):
        db.set_job(job["id"], jd=body.page_text[:20000])
        job["jd"] = body.page_text[:20000]

    pdf, note = tailor.tailor(job, job.get("jd") or body.page_text)
    from . import letters
    steps = answers.build_plan(body.fields, job, body.page_text, variant=body.variant or None,
                               optional_cover=letters.settings()["optional"])

    required = {f["key"] for f in body.fields if f.get("required")}
    for s in list(steps):
        if s["action"] == "upload" and s["value"] == "__COVER__":
            try:
                tailor.cover_letter(job, job.get("jd") or body.page_text)
            except Exception as e:
                if s["key"] in required:
                    s.update(action="ask", source=f"cover letter needed ({e.__class__.__name__})")
                else:            # an optional box: leave it empty rather than hold the job up
                    steps.remove(s)

    fields = {f["key"]: f for f in body.fields}
    _catalog(body.fields, steps, job)
    asks = [s for s in steps if s["action"] == "ask"]
    with db.conn() as c:
        for s in asks:
            f = fields.get(s["key"], {})
            if not c.execute("SELECT 1 FROM questions WHERE job_id=? AND label=? AND status='open'", (job["id"], f.get("label"))).fetchone():
                c.execute("INSERT INTO questions(job_id,label,field_type,options,status,created) VALUES(?,?,?,?, 'open', ?)",
                          (job["id"], f.get("label"), f.get("type"), json.dumps(f.get("options") or []), db.now()))
    if asks or any("needs you" in str(s.get("source", "")) for s in steps):
        selfanswer.kick()            # only when claude.self_answer is on: Claude tries these before they bother you
    return {"plan": steps, "resume_note": note, "asks": len(asks), "upload_name": tailor.upload_name(), "job_id": job["id"]}


@app.get("/api/file/{job_id}/{kind}", dependencies=[Depends(auth)])
def file(job_id: str, kind: str):
    if kind.startswith("resume_") and kind[7:] in tailor.VARIANTS:      # a variant you picked for one form
        path = tailor.master_pdf(kind[7:])
    else:
        from . import letters        # the letter, then your portfolio at the best size this hiring system takes
        path = tailor.resume_for(job_id) if kind == "resume" else letters.upload_pdf(
            DATA / "resumes" / job_id / "cover" / "resume.pdf", (db.get_job(job_id) or {}).get("ats"))
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/pdf")


class CodeIn(BaseModel):
    job_id: str
    since: int
    timeout: int = 20      # the page polls repeatedly so the extension worker never idles out


@app.post("/api/code", dependencies=[Depends(auth)])
def code(body: CodeIn):
    job = db.get_job(body.job_id) or {}
    return {"code": gmail_codes.wait_for_code(body.since, job.get("company", ""), timeout=min(body.timeout, 25))}


# ---------------------------------------------------------------- WaterlooWorks (read by the extension from your signed-in page)
@app.get("/api/waterlooworks/known", dependencies=[Depends(auth)])
def ww_known():
    from . import waterlooworks as ww
    return {"terms": ww.ww_terms(), "title": ww.title_pattern(), "known": ww.known(), "page": ww.PAGE}


class WWIn(BaseModel):
    postings: list[dict]


@app.post("/api/waterlooworks/import", dependencies=[Depends(auth)])
def ww_import(body: WWIn):
    from . import waterlooworks as ww
    return ww.import_postings(body.postings)


# ---------------------------------------------------------------- Indeed and Glassdoor (read by the extension in your Chrome)
@app.get("/api/boards/searches", dependencies=[Depends(auth)])
def board_searches():
    from . import sources
    t = targets()
    return {"searches": sources.browser_searches(t), "hours": float(sources.board_conf(t)["every_hours"])}


class BoardIn(BaseModel):
    board: str
    region: str = ""
    postings: list[dict]


@app.post("/api/boards/import", dependencies=[Depends(auth)])
def board_import(body: BoardIn):
    from . import scrape
    if body.board not in ("indeed", "glassdoor"):
        raise HTTPException(400, "unknown board")
    return scrape.import_browser_board(body.board, body.region, body.postings)


class LearnIn(BaseModel):
    job_id: str
    host: str = ""
    fields: list[dict]


@app.post("/api/learn", dependencies=[Depends(auth)])
def learn_values(body: LearnIn):
    """What a page's fields ended up holding: kept for this job, and learned across jobs."""
    from . import learn
    job = db.get_job(body.job_id)
    if not job:
        return {"kept_for_job": 0, "rules": 0}
    return learn.record(job, body.host, body.fields)


@app.get("/api/prep", dependencies=[Depends(auth)])
def prep():
    """How many jobs and schools the profile lists (the filler presses "Add" that many times)."""
    from . import history
    return history.counts()


class LinkIn(BaseModel):
    host: str
    since: int
    timeout: int = 20


@app.post("/api/verify_link", dependencies=[Depends(auth)])
def verify_link(body: LinkIn):
    """The "confirm your email" link for an account just made on this host (same site only)."""
    return {"link": gmail_codes.wait_for_link(body.since, body.host, timeout=min(body.timeout, 25))}


class ResultIn(BaseModel):
    job_id: str
    status: str            # applied | ready | needs_you | failed | skipped
    mode: str = ""
    notes: str = ""
    screenshot: str = ""   # data URL
    plan: list = []
    trace: list = []       # navigator turns
    started: int = 0
    url: str = ""          # the page the form was on (to reopen it there)


def _drop_copies(job_id):
    """You applied to this job: its other copies (the same posting from another list, or under another
    address) leave the queue, so it isn't offered again. Hidden everywhere, and never scraped back."""
    from .scrape import same_posting
    job = db.get_job(job_id)
    if not job or not job.get("url"):
        return []
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT id, company, title, url FROM jobs WHERE status IN ('queued','new','claimed') AND id<>?", (job_id,))]
        gone = [r["id"] for r in rows if same_posting(job, r)]
        for jid in gone:
            c.execute("UPDATE jobs SET status='removed', priority=0, note=?, updated=? WHERE id=?",
                      (f"same posting as {job['company']} · {job['title']}, which you applied to"[:500], db.now(), jid))
    return gone


@app.post("/api/result", dependencies=[Depends(auth)])
def result(body: ResultIn):
    shot = ""
    if body.screenshot.startswith("data:image"):
        p = DATA / "screenshots" / f"{body.job_id}-{db.now()}.jpg"
        p.write_bytes(base64.b64decode(body.screenshot.split(",", 1)[1]))
        shot = p.name
    with db.conn() as c:
        c.execute("INSERT INTO applications(job_id,started,finished,mode,status,plan,resume,screenshot,notes,trace) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (body.job_id, body.started or db.now(), db.now(), body.mode, body.status, json.dumps(body.plan),
                   str(tailor.resume_for(body.job_id)), shot, body.notes[:2000], json.dumps(body.trace)[:200000]))
    note = body.notes[:500]
    if body.status == "needs_you":
        o = _open_by_job().get(body.job_id) or {"essays": [], "ticks": []}
        note = essay_note(o["essays"], o["ticks"], note)
    db.set_job(body.job_id, status=body.status, note=note, priority=0,
               **({"resume_url": body.url[:1000]} if body.url.startswith("http") else {}))
    if body.status == "applied":
        _drop_copies(body.job_id)
    return {"ok": True}


# ---------------------------------------------------------------- accounts on hiring sites (passwords stay in the Keychain)
class AccountIn(BaseModel):
    host: str
    action: str = "get"    # peek (is there one? may I?) | get (email + password, made on first use) | mark
    state: str = ""        # for mark: active | exists | failed
    note: str = ""


@app.post("/api/account", dependencies=[Depends(auth)])
def account(body: AccountIn):
    """Only the extension's background worker calls this, and only for the host of the agent's
    own tab. The password in the reply is typed into that page and kept nowhere else."""
    from . import vault
    host = vault.host_of(body.host)
    if body.action == "mark":
        vault.mark(host, body.state, body.note)
        return {"ok": True}
    ok, why = vault.allowed(host)
    if body.action == "peek":
        row = vault._row(host)
        return {"allowed": ok, "reason": why, "state": row["state"] if row else None, "email": (row or {}).get("email")}
    try:
        return vault.credentials(host)
    except RuntimeError as e:
        return {"blocked": str(e)}


@app.get("/api/accounts", dependencies=[Depends(auth)])
def accounts():
    from . import vault
    return {"accounts": vault.listing()}


@app.get("/api/account_queue", dependencies=[Depends(auth)])
def account_queue():
    """Sites waiting on an account before /apply can take their jobs (the dashboard's Accounts to make)."""
    from . import chrome_run
    return {"sites": chrome_run.account_queue()}


@app.post("/api/accounts/{host}/copy", dependencies=[Depends(auth)])
def account_copy(host: str):
    """Put the site's password on the Mac's clipboard (made now if there's none). It isn't sent back."""
    from . import vault
    try:
        return {"copied": vault.copy_password(host)}
    except RuntimeError as e:
        return {"copied": False, "error": str(e)}


@app.post("/api/accounts/{host}/{what}", dependencies=[Depends(auth)])
def account_set(host: str, what: str):
    """done: you made the account (or reset its password) with the copied password; skip: stop listing it."""
    from . import vault
    states = {"done": ("active", "made by you"), "skip": ("skipped", "skipped by you"), "retry": ("queued", "")}
    if what not in states:
        raise HTTPException(404, "done | skip | retry")
    vault.mark(host, *states[what])
    return {"ok": True}


@app.delete("/api/accounts/{host}", dependencies=[Depends(auth)])
def account_forget(host: str):
    """Forget an account: its Keychain password and its row. The account on the site stays."""
    from . import vault
    vault.forget(host)
    return {"ok": True}


# ---------------------------------------------------------------- navigator (Claude looks at the page)
class NavIn(BaseModel):
    job_id: str
    page: dict
    history: list = []
    screenshot: str = ""   # data URL, optional
    record_only: bool = False   # no look left: just put the page on record for the nightly fixer


def _rules_issue(page):
    """What a page still lacks, read from the page itself (no Claude): required fields left empty,
    picks that didn't take, and the errors it shows."""
    els = page.get("elements") or []
    empty = [f"{e.get('kind')}: {e.get('label')}" for e in els
             if e.get("required") and e.get("kind") not in ("button", "link", "option")
             and not e.get("value") and not e.get("checked")][:25]
    errs = [str(x)[:200] for x in page.get("errors") or []][:10]
    parts = ([f"{len(empty)} required field(s) still empty"] if empty else []) + ([f"{len(errs)} error(s) shown"] if errs else [])
    return (", ".join(parts) or "the rules stopped here without an obvious empty field or error"), {"empty_required": empty, "errors": errs}


def record_issue(job, page, source, summary, detail, screenshot=""):
    """One row in `issues` (read by `python -m agent failures` and the nightly fixer)."""
    url, title = str(page.get("url") or "")[:1000], str(page.get("title") or "")[:300]
    with db.conn() as c:     # the same page recorded the same way within the hour: once is enough
        if c.execute("SELECT 1 FROM issues WHERE job_id=? AND url=? AND source=? AND summary=? AND created>?",
                     (job["id"], url, source, summary[:1000], db.now() - 3600)).fetchone():
            return
    shot = ""
    if screenshot.startswith("data:image"):
        p = DATA / "screenshots" / f"issue-{job['id']}-{db.now()}.jpg"
        p.write_bytes(base64.b64decode(screenshot.split(",", 1)[1]))
        shot = p.name
    elements = [{k: e.get(k) for k in ("kind", "label", "value", "required", "checked", "options", "error") if e.get(k) not in (None, "", [])}
                for e in (page.get("elements") or [])[:200]]
    with db.conn() as c:
        c.execute("INSERT INTO issues(job_id,company,ats,url,page_title,source,summary,detail,screenshot,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (job["id"], job.get("company"), job.get("ats"), url, title, source, summary[:1000],
                   json.dumps({**detail, "elements": elements}, ensure_ascii=False)[:100000], shot, db.now()))


@app.post("/api/navigate", dependencies=[Depends(auth)])
def navigate(body: NavIn):
    """Claude's look at a page the rules couldn't finish. Its first job is to put the problem on
    record for the nightly fixer; with claude.look_tries_fix it also tries a fix in the same call.
    Each job gets claude.looks looks in total; after that (or with record_only) the page is
    recorded as it is, with no Claude call."""
    from . import llm, navigator
    job = db.get_job(body.job_id)
    if not job:
        raise HTTPException(404, "unknown job")
    allowed, used = looks_for(job.get("ats")), int(job.get("looks") or 0)
    if body.record_only or used >= allowed or not llm.available():
        summary, detail = _rules_issue(body.page)
        record_issue(job, body.page, "rules", summary, detail, body.screenshot)
        why = ("no Claude API key" if not llm.available() and not body.record_only and used < allowed
               else f"Claude's {allowed} look{'s' if allowed != 1 else ''} for this job {'are' if allowed != 1 else 'is'} used" if allowed
               else "Claude doesn't look at this hiring system's pages")
        return {"status": "needs_you", "progress": "", "reason": f"the rules couldn't finish this page ({summary}); {why}. Recorded for the nightly fixer.",
                "actions": [], "asks": [], "recorded": True}
    db.set_job(job["id"], looks=used + 1)
    shot = body.screenshot.split(",", 1)[1] if body.screenshot.startswith("data:image") else ""
    t0 = time.time()
    try:
        out = navigator.next_steps(job, body.page, body.history, shot)
    except Exception as e:
        summary, detail = _rules_issue(body.page)
        record_issue(job, body.page, "rules", summary, {**detail, "navigator_error": repr(e)[:300]}, body.screenshot)
        return {"status": "needs_you", "progress": "", "reason": f"navigator error: {e!r}"[:300], "actions": [], "asks": []}
    out["seconds"] = round(time.time() - t0, 1)
    issue = out.pop("issue", None) or {}
    record_issue(job, body.page, "claude", (issue.get("summary") or out.get("reason") or "")[:1000],
                 {"issue": issue, "look": used + 1, "of": allowed, "status": out.get("status"), "reason": out.get("reason"),
                  "actions": out.get("actions") or [], "asks": out.get("asks") or []}, body.screenshot)
    if not claude_settings()["look_tries_fix"]:
        out.update(actions=[], status="needs_you" if out.get("status") == "continue" else out.get("status"),
                   reason=f"recorded for the nightly fixer: {issue.get('summary') or out.get('reason') or ''}"[:500])
    # Signing in or making an account isn't a question for you: the job goes to Stuck instead.
    out["asks"] = [a for a in out.get("asks") or [] if not ACCOUNT_ASK.search(str(a))]
    with db.conn() as c:   # facts only you know go to "Needs you", same as unanswered form questions
        for label in out.get("asks") or []:
            if label and not c.execute("SELECT 1 FROM questions WHERE job_id=? AND label=? AND status='open'", (job["id"], label)).fetchone():
                c.execute("INSERT INTO questions(job_id,label,field_type,options,status,created) VALUES(?,?,'text','[]','open',?)",
                          (job["id"], label[:300], db.now()))
    if out.get("asks"):
        selfanswer.kick()
    return out


@app.get("/api/issues", dependencies=[Depends(auth)])
def issues(hours: float = 72):
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT id,job_id,company,ats,url,page_title,source,summary,screenshot,created,fixed FROM issues "
                                              "WHERE created>=? ORDER BY created DESC LIMIT 300", (db.now() - int(hours * 3600),))]
    return {"issues": rows}


# ---------------------------------------------------------------- live activity (what the extension is doing right now)
EXT_ID_FILE = DATA / "ext_id"      # the extension's id, kept across restarts so the dashboard can reach it
ACTIVITY = {"text": "", "at": 0, "ext_id": EXT_ID_FILE.read_text().strip() if EXT_ID_FILE.exists() else ""}


class ActivityIn(BaseModel):
    text: str = ""
    job: dict = {}
    phase: str = ""
    next_at: int = 0       # ms epoch of the next job when waiting
    running: bool = False
    ext_id: str = ""
    parked: list = []      # [{job_id, kind, note, url, since}] tabs waiting for you
    mode: str = ""         # blended | support


@app.post("/api/activity", dependencies=[Depends(auth)])
def activity_in(body: ActivityIn):
    if body.ext_id and body.ext_id != ACTIVITY.get("ext_id"):
        EXT_ID_FILE.write_text(body.ext_id)
    ACTIVITY.update({k: v for k, v in body.model_dump().items() if v or k != "ext_id"}, at=db.now())
    _save_tabs(body.parked)
    return {"ok": True}


def _save_tabs(parked):
    """Keep the list of waiting tabs on disk too, so they can be put back after Chrome restarts."""
    if not parked or not all(isinstance(p, dict) and p.get("job_id") for p in parked):
        return
    with db.conn() as c:
        for p in parked:
            c.execute("INSERT INTO tabs(job_id,kind,note,url,since,updated,open) VALUES(?,?,?,?,?,?,1) "
                      "ON CONFLICT(job_id) DO UPDATE SET kind=excluded.kind, note=excluded.note, "
                      "url=COALESCE(NULLIF(excluded.url,''), tabs.url), updated=excluded.updated, open=1",
                      (p["job_id"], p.get("kind", ""), (p.get("note") or "")[:500], p.get("url") or "",
                       int((p.get("since") or 0) / 1000) or db.now(), db.now()))


class TabClosedIn(BaseModel):
    job_id: str


@app.post("/api/tabs/closed", dependencies=[Depends(auth)])
def tab_closed(body: TabClosedIn):
    """You closed a waiting tab yourself (or it was submitted): don't bring it back after a restart."""
    with db.conn() as c:
        c.execute("UPDATE tabs SET open=0, updated=? WHERE job_id=?", (db.now(), body.job_id))
    return {"ok": True}


@app.get("/api/tabs", dependencies=[Depends(auth)])
def tabs_open():
    """Waiting tabs to put back after a restart, for jobs that are still waiting for you."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT t.*, j.company, j.title, j.url job_url, j.ats, j.locations, j.status FROM tabs t JOIN jobs j ON j.id=t.job_id "
            "WHERE t.open=1 AND j.status IN ('ready','needs_you') ORDER BY t.since")]
    return {"tabs": rows}


@app.get("/api/activity", dependencies=[Depends(auth)])
def activity_out():
    return {**ACTIVITY, "stale": db.now() - ACTIVITY.get("at", 0) > 90, "ext_version": _ext_version(),
            "scrape": {"next_at": int(SCRAPE_CLOCK["next_at"] * 1000), "running": SCRAPE_CLOCK["running"]}}


# ---------------------------------------------------------------- dashboard
QUEUE_COLS = "id,company,title,url,ats,score,reasons,locations,posted,status,source,priority,deadline,level,note,category"
# The sources name the same kinds of job differently; the tables' Type filter uses one name for each.
TYPE_NAMES = {"software engineering": "Software", "data & ai": "AI/ML/Data", "it & infrastructure": "IT & Infrastructure"}


def job_type(category):
    c = (category or "").strip()
    return TYPE_NAMES.get(c.lower(), c) or "Other"


def _ranked(rows):
    """The one order every job table uses: jobs you added first, then score, then newest."""
    return sorted(rows, key=lambda x: (x.get("priority") or 0, x.get("score") or 0, x.get("posted") or 0, x["id"]), reverse=True)


def _queue(c, where, args, limit):
    """Queued jobs (best first) with what the job tables show."""
    rows = [db.row(r) for r in c.execute(
        f"SELECT {QUEUE_COLS} FROM jobs WHERE status IN ('queued','new') {where} "
        "ORDER BY COALESCE(priority,0) DESC, score DESC, COALESCE(posted,0) DESC, id DESC LIMIT ?", (*args, limit))]
    for x in rows:
        x["tailored"] = tailor.is_tailored(x["id"])
        x["type"] = job_type(x.pop("category", None))
    return _ranked(rows)


@app.get("/api/dashboard", dependencies=[Depends(auth)])
def dashboard_data():
    rerank()                         # at most once a minute: the tables show current scores
    with db.conn() as c:
        needs = [db.row(r) for r in c.execute("SELECT * FROM jobs WHERE status='needs_you' ORDER BY updated DESC LIMIT 100")]
        ready = [db.row(r) for r in c.execute("SELECT id,company,title,url,ats,locations,note,updated,resume_url FROM jobs WHERE status='ready' ORDER BY updated DESC LIMIT 100")]
        ats = blended_ats()       # what Blended will apply to; the rest are on the Support tab
        # the whole queue (queue_size keeps it to the best 1500), so the table's filters and sorting see every job
        queue = _queue(c, f"AND ats IN ({','.join('?' * len(ats))})", tuple(ats), 2000)
        apps = [db.row(r) for r in c.execute(
            "SELECT a.*, j.company, j.title, j.url FROM applications a JOIN jobs j ON j.id=a.job_id ORDER BY a.finished DESC LIMIT 100")]
        # every WaterlooWorks posting shows, even below the top 100: there are few, and they have deadlines
        have = {x["id"] for x in queue}
        queue = _ranked(queue + [x for x in _queue(c, "AND source='waterlooworks'", (), 1000) if x["id"] not in have])
        queue = _mark_blended(queue, targets(), _recent_by_company(c))
    open_q = _open_by_job()
    # "Questions for you": tick boxes only, one card for the same question on several forms
    q, seen = [], {}
    for o in open_q.values():
        for t in o["ticks"]:
            k = db.norm_key(t["label"])
            if k in seen:
                seen[k]["also"].append(t["id"])
                seen[k]["companies"] = sorted({*seen[k]["companies"], t["company"]})
            else:
                seen[k] = {**t, "also": [], "companies": [t["company"]]}
                q.append(seen[k])
    q.sort(key=lambda t: -(t.get("created") or 0))
    for x in needs:                 # Stuck: a job waiting for its essays says so, and lists them
        o = open_q.get(x["id"]) or {"essays": [], "ticks": []}
        x["essays"] = [{"id": e["id"], "label": e["label"]} for e in reversed(o["essays"])]
        x["note"] = essay_note(o["essays"], o["ticks"], x.get("note") or "")
    today, week, by_status = _counts()
    return {"today": today, "you_today": _you_today(), "week": week, "cap": targets()["caps"]["per_day"], "jobs": by_status, "questions": q, "needs": needs, "ready": ready, "queue": queue,
            "apps": apps, "activity": activity_out(), "blended_ats": blended_ats()}


class AnswerIn(BaseModel):
    id: int
    answer: str
    remember: bool = True


@app.post("/api/answer", dependencies=[Depends(auth)])
def answer(body: AnswerIn):
    with db.conn() as c:
        q = c.execute("SELECT * FROM questions WHERE id=?", (body.id,)).fetchone()
        if not q:
            raise HTTPException(404)
        same = [q]
        if body.remember and not answers.is_essay(q["label"], q["field_type"] or "text"):
            # the same tick box on other forms waiting for you: one answer does them all (it's saved for every form anyway)
            same += [r for r in c.execute("SELECT * FROM questions WHERE status='open' AND id<>?", (body.id,))
                     if db.norm_key(r["label"]) == db.norm_key(q["label"])]
        for r in same:
            c.execute("UPDATE questions SET answer=?, status='answered' WHERE id=?", (body.answer, r["id"]))
    if body.remember and not answers.is_essay(q["label"], q["field_type"] or "text"):
        db.bank_put(q["label"], body.answer)   # saved answers are reused on every later form (not essays: they're per job)
    requeued = []
    for job_id in dict.fromkeys(r["job_id"] for r in same):
        db.job_answer_put(job_id, q["label"], body.answer)
        if _requeue_if_done(job_id):
            requeued.append(job_id)
    return {"ok": True, "requeued": q["job_id"] in requeued, "also": len(same) - 1}


def _requeue_if_done(job_id, note="answers added, retrying"):
    """A Stuck job whose last open question is answered goes back in the queue, ranked by its score
    like every other job (only jobs you added go first)."""
    with db.conn() as c:
        left = c.execute("SELECT COUNT(*) FROM questions WHERE job_id=? AND status='open'", (job_id,)).fetchone()[0]
        st = (c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone() or {"status": ""})["status"]
    if left or st not in ("needs_you", "failed"):
        return False
    db.set_job(job_id, status="queued", note=note, priority=0)
    return True


class JobStatusIn(BaseModel):
    status: str


@app.post("/api/jobs/{job_id}/status", dependencies=[Depends(auth)])
def job_status(job_id: str, body: JobStatusIn):
    if body.status not in ("queued", "skipped", "applied", "new"):
        raise HTTPException(400)
    db.set_job(job_id, status=body.status)
    if body.status in ("applied", "skipped"):   # History reads the application row, not the job
        with db.conn() as c:
            last = c.execute("SELECT id, status, mode FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
            if body.status == "applied" and last and last["status"] == "applied":
                pass                                  # already counted; keep its date
            elif body.status == "applied" and not (last and last["status"] == "ready"):
                # You applied yourself (Support, or finishing a job the agent got stuck on): its own
                # dated row, counted apart from the agent's applications and its daily cap.
                c.execute("INSERT INTO applications(job_id,started,finished,mode,status) VALUES(?,?,?,'yourself','applied')",
                          (job_id, db.now(), db.now()))
            elif last:                                # it was filled for you and you pressed Submit, or skipped
                # Filled outside the agent's queue (Claude in Chrome, ...): you applied, today.
                mode = "yourself" if body.status == "applied" and last["mode"] not in AGENT_MODES else last["mode"]
                c.execute("UPDATE applications SET status=?, finished=?, mode=? WHERE id=?", (body.status, db.now(), mode, last["id"]))
    copies = _drop_copies(job_id) if body.status == "applied" else []
    return {"ok": True, "copies_removed": len(copies)}


class OutcomeIn(BaseModel):
    outcome: str = ""       # "" clears it (no reply yet)
    ids: list[str] = []     # several at once (History's ticked rows)


@app.post("/api/jobs/{job_id}/outcome", dependencies=[Depends(auth)])
def job_outcome(job_id: str, body: OutcomeIn):
    """What happened after you applied (History's Outcome column; drawn on the Funnel tab)."""
    try:
        for jid in body.ids or [job_id]:
            outcomes.set_outcome(jid, body.outcome)
    except ValueError:
        raise HTTPException(400, "unknown outcome")
    return {"ok": True}


@app.post("/api/mail/rejections", dependencies=[Depends(auth)])
def mail_rejections():
    """Read Gmail (read-only) for rejection emails and mark the jobs they're about."""
    try:
        return outcomes.scan()
    except Exception as e:
        raise HTTPException(500, f"Gmail: {e}")


@app.get("/api/mail/unmatched", dependencies=[Depends(auth)])
def mail_unmatched():
    return {"rows": outcomes.unmatched()}


class AddJobIn(BaseModel):
    url: str
    title: str = ""
    company: str = ""
    text: str = ""            # the page's text, when the extension sends it ("Add this page")
    locations: list = []
    front: bool = True        # apply to it before everything else in the queue


@app.post("/api/jobs/add", dependencies=[Depends(auth)])
def job_add(body: AddJobIn):
    """A job you came across yourself. It goes to the front of the queue."""
    from . import manual
    try:
        job = manual.add_job(body.url, body.title, body.company, body.text, body.locations, body.front)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"job": {k: job.get(k) for k in ("id", "company", "title", "url", "ats", "locations", "status")},
            "already_applied": job["status"] == "applied",
            "blended": (job.get("ats") or "") in blended_ats()}      # false: Blended won't take it; it's on the Support page


class IdsIn(BaseModel):
    ids: list[str]
    status: str = ""


@app.post("/api/jobs/delete", dependencies=[Depends(auth)])
def jobs_delete(body: IdsIn):
    """Delete jobs for good: gone from the queue, History and Needs you, and never scraped back."""
    return {"deleted": db.remove_jobs(body.ids)}


@app.post("/api/jobs/bulk_status", dependencies=[Depends(auth)])
def jobs_bulk_status(body: IdsIn):
    for jid in body.ids:
        job_status(jid, JobStatusIn(status=body.status))
    return {"ok": True, "n": len(body.ids)}


class BlockIn(BaseModel):
    company: str
    unblock: bool = False


@app.post("/api/companies/block", dependencies=[Depends(auth)])
def company_block(body: BlockIn):
    """Never show or apply to this company again (saved in targets.yaml -> blocked_companies)."""
    from .config import block_company
    name = body.company.strip()
    if not name:
        raise HTTPException(400)
    block_company(name, on=not body.unblock)
    with db.conn() as c:
        if body.unblock:
            n = c.execute("UPDATE jobs SET status='queued', reasons='', updated=? WHERE lower(company)=lower(?) AND status='filtered' "
                          "AND reasons='company blocked by you'", (db.now(), name)).rowcount
        else:
            n = c.execute("UPDATE jobs SET status='filtered', reasons='company blocked by you', priority=0, updated=? "
                          "WHERE lower(company)=lower(?) AND status IN ('queued','new')", (db.now(), name)).rowcount
    return {"ok": True, "jobs": n}


class TailorIn(BaseModel):
    tailored: bool = True        # false = back to the master résumé


@app.post("/api/jobs/{job_id}/tailor", dependencies=[Depends(auth)])
def job_tailor(job_id: str, body: TailorIn):
    """Build a tailored résumé for one job (on request only; the master is the default)."""
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, "unknown job")
    if not body.tailored:
        tailor.use_master(job_id)
        return {"tailored": False, "note": "master résumé"}
    pdf, note = tailor.tailor(job, job.get("jd") or job["title"], force=True)
    return {"tailored": tailor.is_tailored(job_id), "note": note}


# ---------------------------------------------------------------- Claude help on a single question
class AskIn(BaseModel):
    question_id: int = 0          # an open "Needs you" question, or
    label: str = ""               # any question text (from the question bank)
    options: list = []
    job_id: str = ""
    research: bool = True         # let Claude look the company up on the web


def _question(body):
    if body.question_id:
        with db.conn() as c:
            q = db.row(c.execute("SELECT * FROM questions WHERE id=?", (body.question_id,)).fetchone())
        if not q:
            raise HTTPException(404)
        return q["label"], q.get("options") or [], db.get_job(q["job_id"]) or {}
    if not body.label.strip():
        raise HTTPException(400, "no question")
    return body.label, body.options, (db.get_job(body.job_id) if body.job_id else None) or {}


def _context():
    import yaml
    from .config import profile
    p = {k: v for k, v in profile().items() if k not in ("fixed_answers", "eeo", "consent")}
    return f"CANDIDATE PROFILE (YAML):\n{yaml.safe_dump(p, sort_keys=False)}\nRÉSUMÉ:\n{answers.resume_text()[:6000]}"


SUGGEST_RULES = (
    "You help a university co-op student answer one job-application question. Answer in his voice, "
    "1-3 plain sentences (under 70 words), specific, no clichés. Use only facts in the profile and résumé "
    "about him; never invent experience, numbers, grades or preferences. Use web search only to learn about "
    "the company or team (what it builds, recent work), and only state company facts you found. If the "
    "question has options, reply with exactly one option copied verbatim. If it asks for a personal fact "
    "the profile doesn't give, reply exactly: NEEDS YOU: <what to ask him>.")


@app.post("/api/suggest", dependencies=[Depends(auth)])
def suggest(body: AskIn):
    from . import llm
    if not llm.available():
        raise HTTPException(400, "add ANTHROPIC_API_KEY to data/.env to use Suggest")
    label, options, job = _question(body)
    user = (f"JOB: {job.get('title', '(any internship)')} at {job.get('company', '(not specified)')}\n"
            f"JOB PAGE (excerpt):\n{(job.get('jd') or '')[:3000]}\n\nQUESTION: {label}\n"
            + (f"OPTIONS: {json.dumps(options, ensure_ascii=False)}\n" if options else ""))
    tools = [llm.WEB_SEARCH] if body.research and job.get("company") else None
    try:
        text = llm.complete(SUGGEST_RULES + "\n\n" + _context(), user, max_tokens=600, tools=tools, cache=True)
    except Exception as e:
        raise HTTPException(502, f"Claude call failed: {e}")
    return {"answer": text.strip()}


@app.post("/api/selfanswer", dependencies=[Depends(auth)])
def selfanswer_now(redo: bool = False):
    """Claude works through the question bank and the open "Needs you" questions right now."""
    from . import llm
    if not llm.available():
        raise HTTPException(400, "add ANTHROPIC_API_KEY to data/.env so Claude can answer")
    if not selfanswer._lock.acquire(blocking=False):
        raise HTTPException(409, "Claude is already working through the questions")
    try:
        return selfanswer.run(redo=redo, log=lambda m: print("self-answer:", m.strip()))
    finally:
        selfanswer._lock.release()


def _project():
    """Where "Ask in Claude" opens: your Claude project (support.claude_project), else a new chat."""
    return (targets().get("support") or {}).get("claude_project", "")


def _handoff(prompt):
    """What an "Ask in Claude" button copies and opens. Your project already holds your profile and
    résumé; a plain new chat doesn't, so they go in the same message."""
    project = _project()
    if project:
        return {"project": project, "text": prompt}
    return {"project": "https://claude.ai/new", "text": f"{prompt}\n\n---\n{_context()}"}


@app.post("/api/claude_prompt", dependencies=[Depends(auth)])
def claude_prompt(body: AskIn):
    """"Ask in Claude" on one question: the question (with its options) and the job, as one message
    to paste into a chat."""
    from . import support
    label, options, job = _question(body)
    q = label + (f" (options: {'; '.join(map(str, options[:12]))})" if options else "")
    return _handoff(support.prompt_for(job or {}, q))


# ---------------------------------------------------------------- Support mode (reference sheet; no Claude calls)
@app.get("/api/support", dependencies=[Depends(auth)])
def support_sheet(variant: str = ""):
    from . import letters, support
    variant = variant if variant in tailor.VARIANTS else resume_variant()
    support.project_context()     # keeps data/claude_project/ (your Claude project: instructions, profile, résumé) current
    lets = [{"job_id": l["job_id"], "company": l.get("company"), "title": l.get("title"), "status": l.get("status"), "updated": l.get("updated"),
             "has_pdf": (DATA / "resumes" / l["job_id"] / "cover" / "resume.pdf").exists()} for l in letters.all_letters()[:12]]
    return {"variant": variant, "default_variant": resume_variant(), "basics": support.basics(variant), "entries": support.entries(variant),
            "variants": [{"key": k, "label": v, "file": tailor.upload_name()} for k, v in tailor.VARIANTS.items()],
            "claude_project": (targets().get("support") or {}).get("claude_project", ""), "letters": lets}


@app.get("/api/support/jobs", dependencies=[Depends(auth)])
def support_jobs(scope: str = "other"):
    """Jobs for you to apply to yourself: on hiring systems Blended doesn't do ("other"), or all of them."""
    rerank()
    ats = blended_ats()
    where = f"AND ats NOT IN ({','.join('?' * len(ats))})" if scope != "all" else ""
    with db.conn() as c:
        rows = _queue(c, where, tuple(ats) if where else (), 2000)
        total = c.execute(f"SELECT COUNT(*) FROM jobs WHERE status IN ('queued','new') {where}", tuple(ats) if where else ()).fetchone()[0]
    return {"jobs": rows, "total": total, "blended_ats": ats}


# ---------------------------------------------------------------- essays (written in your Claude project, not by the API)
@app.get("/api/essays", dependencies=[Depends(auth)])
def essays_waiting():
    """Stuck jobs waiting for written answers, with the chat message for your Claude project."""
    from . import support
    open_q = _open_by_job()
    out = []
    with db.conn() as c:
        jobs = [db.row(r) for r in c.execute("SELECT id,company,title,url,ats,jd,note,updated FROM jobs WHERE status='needs_you' ORDER BY updated DESC")]
    for j in jobs:
        es = list(reversed((open_q.get(j["id"]) or {}).get("essays") or []))
        if es:
            out.append({**{k: j[k] for k in ("id", "company", "title", "url", "ats", "updated")},
                        "essays": [{"id": e["id"], "label": e["label"]} for e in es],
                        "prompt": support.essays_prompt(j, [e["label"] for e in es])})
    return {"jobs": out, "project": (targets().get("support") or {}).get("claude_project", "")}


class EssaysIn(BaseModel):
    job_id: str
    answers: dict = {}        # question id -> your answer
    reply: str = ""           # or Claude's whole reply, "=== 1 ===" sections in the order the questions were given
    share: bool = True        # the same question on this company's other jobs gets the same answer


@app.post("/api/essays", dependencies=[Depends(auth)])
def essays_save(body: EssaysIn):
    """Save a job's written answers: kept for that job only (never in the bank for every form). A job
    with nothing left open goes back in the queue, ahead of the rest."""
    from . import support
    job = db.get_job(body.job_id)
    if not job:
        raise HTTPException(404)
    es = list(reversed((_open_by_job().get(body.job_id) or {}).get("essays") or []))
    given = {int(k): str(v).strip() for k, v in (body.answers or {}).items() if str(v).strip()}
    if body.reply.strip():
        for e, a in zip(es, support.split_reply(body.reply, len(es))):
            if a and e["id"] not in given:
                given[e["id"]] = a
    by_id = {e["id"]: e for e in es}
    put = []                      # (job, question label, answer)
    with db.conn() as c:
        for qid, text in given.items():
            e = by_id.get(qid)
            if not e:
                continue
            same = [e]
            if body.share:       # Addepar asks the same thing on all five of its jobs
                same += [db.row(r) for r in c.execute(
                    "SELECT q.* FROM questions q JOIN jobs j ON j.id=q.job_id WHERE q.status='open' AND q.id<>? AND lower(j.company)=lower(?)",
                    (qid, job["company"])) if db.norm_key(r["label"]) == db.norm_key(e["label"])]
            for r in same:
                c.execute("UPDATE questions SET answer=?, status='answered' WHERE id=?", (text, r["id"]))
                put.append((r["job_id"], r["label"], text))
    for job_id, label, text in put:
        db.job_answer_put(job_id, label, text)
    requeued = [j for j in dict.fromkeys(j for j, _, _ in put) if _requeue_if_done(j, note="essays added, retrying")]
    saved = len(put)
    return {"saved": saved, "requeued": requeued, "missing": len([e for e in es if e["id"] not in given])}


class SupportSubmitIn(BaseModel):
    url: str
    title: str = ""
    fields: list = []         # what you typed, at the moment you pressed Submit
    confirmed: bool = False   # the confirmation page showed


def _find_job_for_url(url):
    """The job this address belongs to: the queue's job with that link (or the posting it came from),
    or the same posting under another address. None if there's none."""
    bare = url.split("#")[0].split("?")[0].rstrip("/")
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status<>'removed' AND length(COALESCE(url,''))>12 AND (url=? OR url=? OR ? LIKE rtrim(url,'/') || '/%') "
            "ORDER BY (source='manual'), updated DESC LIMIT 5",
            (url, bare, bare))]
    if rows:
        return rows[0]
    # the same posting under another address (Workday's /en-US/ and /apply/applyManually, a hiring
    # system's job id on a company's own page...): a job still open first, then the newest
    from .scrape import posting_key
    key = posting_key(url)
    if key:
        with db.conn() as c:
            same = [db.row(r) for r in c.execute("SELECT * FROM jobs WHERE status<>'removed' AND length(COALESCE(url,''))>12 ORDER BY updated DESC")
                    if posting_key(r["url"]) == key]
        hosted = re.match(r"^(workday|greenhouse|lever|ashby|icims|smartrecruiters):", key)
        if same and (hosted or len({re.sub(r"[^a-z0-9]", "", (x["company"] or "").lower()) for x in same}) == 1):
            same.sort(key=lambda x: x["status"] in ("applied", "skipped", "filtered"))
            return same[0]
    return None


def _job_for_url(url, title=""):
    """The job a page you're applying on belongs to (see _find_job_for_url), else a new one."""
    from urllib.parse import urlparse
    from .score import ats_of
    found = _find_job_for_url(url)
    if found:
        return found
    bare = url.split("#")[0].split("?")[0].rstrip("/")
    jid = "m-" + __import__("hashlib").sha1(bare.encode()).hexdigest()[:12]
    with db.conn() as c:
        c.execute("INSERT OR IGNORE INTO jobs(id,company,title,url,ats,locations,terms,status,posted,source,created,updated) "
                  "VALUES(?,?,?,?,?,'[]','[]','in_progress',?,'manual',?,?)",
                  (jid, urlparse(url).hostname or "manual", title[:200] or jid, url, ats_of(url), db.now(), db.now(), db.now()))
    return db.get_job(jid)


@app.post("/api/support/submitted", dependencies=[Depends(auth)])
def support_submitted(body: SupportSubmitIn):
    """Support mode: you pressed Submit on a job you're doing yourself. What you typed is kept for that
    job (as Blended keeps a form's values); when the confirmation shows, it's "applied yourself"."""
    from . import learn
    if not body.url.startswith("http"):
        raise HTTPException(400, "no page address")
    job = _job_for_url(body.url, body.title)
    kept = learn.record(job, body.url.split("/")[2], body.fields).get("kept_for_job", 0) if body.fields else 0
    if body.confirmed and job["status"] != "applied":
        job_status(job["id"], JobStatusIn(status="applied"))
    return {"job_id": job["id"], "company": job.get("company"), "kept": kept, "applied": body.confirmed}


@app.get("/api/support/prompt", dependencies=[Depends(auth)])
def support_prompt(job_id: str, question: str = ""):
    """"Ask in Claude" on a job: every question its form is still waiting on (numbered, for one reply
    to paste back), or the job alone when nothing is open."""
    from . import support
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404)
    if question:
        return {**_handoff(support.prompt_for(job, question)), "questions": [question]}
    open_q = _open_by_job().get(job_id) or {}
    qs = []
    for q in list(reversed(open_q.get("essays") or [])) + list(reversed(open_q.get("ticks") or [])):
        opts = [o for o in (q.get("options") or []) if o and not re.match(r"(select|choose)\b", str(o), re.I)]
        qs.append(q["label"] + (f" (options: {'; '.join(map(str, opts[:12]))})" if opts else ""))
    text = support.essays_prompt(job, qs) if qs else support.prompt_for(job)
    return {**_handoff(text), "questions": qs}


# ---------------------------------------------------------------- your Claude project's "do my top N jobs" (Claude in Chrome)
# Called from the dashboard tab through window.coop (dashboard.html), so the chat spends its usage
# only on what the extension's rules can't fill.
class ChromeTopIn(BaseModel):
    n: int = 10
    scope: str = "other"      # "other": hiring systems Blended doesn't do; "all": the whole queue


@app.post("/api/chrome/top", dependencies=[Depends(auth)])
def chrome_top(body: ChromeTopIn):
    from . import chrome_run
    return {"jobs": chrome_run.top(max(1, min(body.n, 25)), scope=body.scope, note="Claude in Chrome (project chat)")}


@app.get("/api/chrome/brief/{job_id}", dependencies=[Depends(auth)])
def chrome_brief(job_id: str):
    from . import chrome_run
    try:
        return chrome_run.chat_brief(job_id)
    except KeyError:
        raise HTTPException(404)


class ChromeRecordIn(BaseModel):
    job_id: str
    status: str               # applied | ready | needs_you | skipped
    note: str = ""
    asks: list[str] = []      # questions only you can answer (they show under "Needs you")


@app.post("/api/chrome/record", dependencies=[Depends(auth)])
def chrome_record(body: ChromeRecordIn):
    from . import chrome_run
    if body.status not in ("applied", "ready", "needs_you", "skipped"):
        raise HTTPException(400, "status must be applied | ready | needs_you | skipped")
    if not db.get_job(body.job_id):
        raise HTTPException(404)
    return chrome_run.record(body.job_id, body.status, body.note, [q for q in body.asks if q.strip()])


@app.post("/api/chrome/release", dependencies=[Depends(auth)])
def chrome_release(body: IdsIn):
    from . import chrome_run
    return {"back_in_queue": chrome_run.release(body.ids)}


@app.get("/resume/{variant}.pdf")
def resume_file(variant: str, t: str = "", dl: int = 0):
    """Your résumé, as written or with 2031 (Support page: open, download or drag it)."""
    if t != TOKEN or variant not in tailor.VARIANTS:
        raise HTTPException(401)
    path = tailor.master_pdf(variant)
    name = tailor.upload_name()
    return FileResponse(path, media_type="application/pdf", filename=name if dl else None,
                        headers=None if dl else {"Content-Disposition": f'inline; filename="{name}"'})


# ---------------------------------------------------------------- history + question bank
class HistoryAddIn(BaseModel):
    url: str = ""             # a link to the posting, or
    company: str = ""         # company + title (WaterlooWorks, an email, a careers fair)
    title: str = ""
    locations: list[str] = []
    date: str = ""            # YYYY-MM-DD you applied; empty = today


@app.post("/api/history/add", dependencies=[Depends(auth)])
def history_add(body: HistoryAddIn):
    """A job you applied to yourself, outside the agent: into History as applied by you, on that date
    (today counts toward "You applied today"). A job already in the queue (any address of the same
    posting) is that job, and its copies leave the queue."""
    from . import manual
    import datetime
    when = db.now()
    if body.date.strip():
        try:
            d = datetime.date.fromisoformat(body.date.strip())
        except ValueError:
            raise HTTPException(400, "the date should look like 2026-12-02")
        if d > datetime.date.today():
            raise HTTPException(400, "that date hasn't happened yet")
        if d < datetime.date.today():
            when = int(time.mktime(d.timetuple())) + 12 * 3600
    url = body.url.strip()
    try:
        job = (_find_job_for_url(url) if url.startswith("http") else None) or (
            manual.add_job(url, body.title, body.company, "", body.locations, front=False, queue=False) if url
            else manual.add_text_job(body.company, body.title, "", body.locations))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if job["status"] == "applied":
        return {"job_id": job["id"], "company": job["company"], "title": job["title"], "already": True, "copies_removed": 0}
    r = job_status(job["id"], JobStatusIn(status="applied"))
    with db.conn() as c:
        last = c.execute("SELECT id FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job["id"],)).fetchone()
        if last:
            c.execute("UPDATE applications SET finished=?, started=MIN(COALESCE(started,?),?) WHERE id=?", (when, when, when, last["id"]))
    db.set_job(job["id"], note="added to History by you")
    return {"job_id": job["id"], "company": job["company"], "title": job["title"], "already": False, "copies_removed": r.get("copies_removed", 0)}


@app.get("/api/history", dependencies=[Depends(auth)])
def history():
    """Every job you applied to (or tried to), newest first, with its latest attempt."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT j.id job_id, j.company, j.title, j.url, j.ats, j.locations, j.category, j.status job_status, "
            "a.id app_id, a.finished, a.mode, a.status, a.notes, a.screenshot, a.confirmed, a.plan, "
            "j.outcome, j.outcome_at, j.outcome_by, j.outcome_note, "
            "(SELECT COUNT(*) FROM applications x WHERE x.job_id=j.id) attempts "
            "FROM jobs j LEFT JOIN applications a ON a.id=(SELECT MAX(id) FROM applications y WHERE y.job_id=j.id) "
            "WHERE (a.id IS NOT NULL OR j.status='applied') AND j.status<>'removed' ORDER BY COALESCE(a.finished, j.updated) DESC")]
    for r in rows:
        r["type"] = job_type(r.pop("category", None))
        r["has_resume"] = True        # the master résumé at least
        r["has_cover"] = (DATA / "resumes" / r["job_id"] / "cover" / "resume.pdf").exists()
        r["answers"] = [{"q": s.get("label", ""), "a": s.get("value"), "how": s.get("source", "")}
                        for s in (r.pop("plan") or []) if isinstance(s, dict) and s.get("action") != "ask"]
    return {"rows": rows}


@app.get("/api/catalog", dependencies=[Depends(auth)])
def catalog():
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT * FROM question_catalog ORDER BY seen DESC, required DESC LIMIT 600")]
        bank = {r["key"]: r["answer"] for r in c.execute("SELECT key, answer FROM answer_bank")}
        src = {r["key"]: r["source"] or "you" for r in c.execute("SELECT key, source FROM answer_bank")}
        forms = c.execute("SELECT COUNT(DISTINCT companies) FROM question_catalog").fetchone()[0]
    written = claude_settings()["written_answers"]
    for r in rows:
        r["companies"] = json.loads(r["companies"] or "[]")
        r["saved"] = bank.get(r["key"])
        r["saved_by"] = src.get(r["key"])
        if not written and (r.get("handled_by") or "").startswith(("Claude writes it", "model")):
            r["handled_by"] = "needs you (open-ended: Claude doesn't write these while filling)"
    return {"rows": rows, "forms_hint": forms}


class BankIn(BaseModel):
    label: str
    answer: str


@app.post("/api/bank", dependencies=[Depends(auth)])
def bank(body: BankIn):
    """Save an answer for a question type; every later form with that question reuses it."""
    if not body.label.strip() or not body.answer.strip():
        raise HTTPException(400)
    db.bank_put(body.label, body.answer.strip(), source="you")
    with db.conn() as c:
        c.execute("UPDATE question_catalog SET handled_by='your saved answer', sample_answer=? WHERE key=?",
                  (body.answer.strip()[:300], db.norm_key(body.label)))
    return {"ok": True}


# ---------------------------------------------------------------- deleting questions
@app.delete("/api/questions/{qid}", dependencies=[Depends(auth)])
def question_delete(qid: int):
    """Drop one question from "Needs you". The job keeps its status; Retry it if you want."""
    with db.conn() as c:
        n = c.execute("DELETE FROM questions WHERE id=?", (qid,)).rowcount
    if not n:
        raise HTTPException(404)
    return {"ok": True}


class ClearIn(BaseModel):
    older_than_days: float = 0     # 0 = every open question


@app.post("/api/questions/clear", dependencies=[Depends(auth)])
def questions_clear(body: ClearIn):
    with db.conn() as c:
        n = c.execute("DELETE FROM questions WHERE status='open' AND created<=?",
                      (db.now() - int(body.older_than_days * 86400),)).rowcount
    return {"ok": True, "deleted": n}


class CatalogDeleteIn(BaseModel):
    key: str
    forget_answer: bool = True     # also drop your saved answer for it


@app.post("/api/catalog/delete", dependencies=[Depends(auth)])
def catalog_delete(body: CatalogDeleteIn):
    """Remove a question type from the bank. It reappears if a later form asks it again."""
    with db.conn() as c:
        n = c.execute("DELETE FROM question_catalog WHERE key=?", (body.key,)).rowcount
        if body.forget_answer:
            n += c.execute("DELETE FROM answer_bank WHERE key=?", (body.key,)).rowcount
            n += c.execute("DELETE FROM learned WHERE key=?", (body.key,)).rowcount
    return {"ok": True, "deleted": n}


@app.post("/api/bank/forget", dependencies=[Depends(auth)])
def bank_forget(body: CatalogDeleteIn):
    """Forget your saved answer but keep the question in the bank."""
    with db.conn() as c:
        c.execute("DELETE FROM answer_bank WHERE key=?", (body.key,))
        c.execute("DELETE FROM learned WHERE key=?", (body.key,))
        c.execute("UPDATE question_catalog SET handled_by='needs you', sample_answer=NULL, claude_at=NULL WHERE key=? "
                  "AND handled_by IN ('your saved answer', 'Claude (from your profile)', 'learned from earlier forms')", (body.key,))
    return {"ok": True}


# ---------------------------------------------------------------- cover letters
@app.get("/api/letters", dependencies=[Depends(auth)])
def letters_list():
    from . import letters
    return {"letters": letters.all_letters(), "blocks": letters.load_blocks(), "settings": letters.settings()}


class DraftIn(BaseModel):
    job_id: str
    words: int = 0
    research: bool = True
    fresh: bool = False       # ignore saved company notes and research again


@app.post("/api/letters/draft", dependencies=[Depends(auth)])
def letters_draft(body: DraftIn):
    from . import letters
    job = db.get_job(body.job_id)
    if not job:
        raise HTTPException(404, "unknown job")
    try:
        return letters.draft(job, job.get("jd") or "", budget=body.words or None, research=body.research, fresh=body.fresh)
    except Exception as e:
        raise HTTPException(502, f"couldn't draft: {e}")


class LetterNewIn(BaseModel):
    url: str = ""             # a link to the posting, or
    company: str = ""         # company + title + pasted description (WaterlooWorks, email)
    title: str = ""
    text: str = ""
    locations: list = []
    words: int = 0
    research: bool = True


@app.post("/api/letters/new", dependencies=[Depends(auth)])
def letters_new(body: LetterNewIn):
    """A cover letter for any posting: a link, or one you paste. It isn't added to the queue."""
    from . import letters, manual
    try:
        job = (manual.add_job(body.url, body.title, body.company, body.text, body.locations, front=False, queue=False) if body.url.strip()
               else manual.add_text_job(body.company, body.title, body.text, body.locations))
        return letters.draft(job, job.get("jd") or "", budget=body.words or None, research=body.research)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"couldn't draft: {e}")


class LetterIn(BaseModel):
    job_id: str
    text: str
    status: str = ""


@app.post("/api/letters/save", dependencies=[Depends(auth)])
def letters_save(body: LetterIn):
    from . import letters
    try:
        return letters.save_text(body.job_id, body.text, body.status or None)
    except KeyError:
        raise HTTPException(404)
    except Exception as e:
        raise HTTPException(502, f"couldn't render the PDF: {e}")


class BlockIn(BaseModel):
    key: str = ""
    title: str = ""
    text: str
    kind: str = "body"
    tags: list = []


@app.post("/api/blocks", dependencies=[Depends(auth)])
def blocks_save(body: BlockIn):
    from . import letters
    if not body.text.strip():
        raise HTTPException(400)
    return {"key": letters.upsert_block(body.key, body.title, body.text, body.kind, body.tags)}


@app.delete("/api/letters/{job_id}", dependencies=[Depends(auth)])
def letters_delete(job_id: str):
    from . import letters
    if "/" in job_id or ".." in job_id:
        raise HTTPException(400)
    letters.delete(job_id)
    return {"ok": True}


@app.delete("/api/blocks/{key}", dependencies=[Depends(auth)])
def blocks_delete(key: str):
    from . import letters
    letters.delete_block(key)
    return {"ok": True}


@app.get("/files/{job_id}/{kind}")
def job_file(job_id: str, kind: str, t: str = "", dl: int = 0):
    """Résumé / cover letter PDF sent with an application (opened from the History tab)."""
    if t != TOKEN or "/" in job_id or ".." in job_id or kind not in ("resume", "cover"):
        raise HTTPException(401)
    name = None
    if kind == "cover":
        from . import letters        # what the forms get: the letter, then your portfolio when it fits
        job = db.get_job(job_id) or {}
        path = letters.upload_pdf(DATA / "resumes" / job_id / "cover" / "resume.pdf", job.get("ats"))
        name = f"{re.sub(r'[^A-Za-z0-9]+', '_', job.get('company') or 'Company').strip('_')}_Cover_Letter.pdf"
    else:                     # the résumé that was sent with the latest attempt, else what would be sent now
        with db.conn() as c:
            r = c.execute("SELECT resume FROM applications WHERE job_id=? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
        path = pathlib.Path(r["resume"]) if r and r["resume"] and pathlib.Path(r["resume"]).exists() else tailor.resume_for(job_id)
    if not path.exists():
        raise HTTPException(404)
    if name:                  # cover letters save as Company_Cover_Letter.pdf; dl=1 downloads instead of opening
        return FileResponse(path, media_type="application/pdf", filename=name if dl else None,
                            headers=None if dl else {"Content-Disposition": f'inline; filename="{name}"'})
    return FileResponse(path, media_type="application/pdf")


@app.post("/api/scrape", dependencies=[Depends(auth)])
def scrape_now():
    SCRAPE_CLOCK["running"] = True
    try:
        added, queued = scrape.run()
    finally:
        SCRAPE_CLOCK["running"] = False
    _schedule_next()             # you just scraped: the background one waits a full interval from now
    return {"added": added, "queued": queued}


@app.get("/shots/{name}")
def shot(name: str, t: str = ""):
    if t != TOKEN or "/" in name or ".." in name:
        raise HTTPException(401)
    return FileResponse(DATA / "screenshots" / name)


@app.get("/", response_class=HTMLResponse)
def dashboard():
    return (ROOT / "agent" / "dashboard.html").read_text().replace("__TOKEN__", TOKEN)


# ---------------------------------------------------------------- background loop
SCRAPE_EVERY = 2 * 3600          # seconds between background scrapes (plus up to 15 min, so it isn't on the hour)
SCRAPE_CLOCK = {"next_at": 0.0, "running": False}   # epoch seconds; the dashboard counts down to next_at


def _schedule_next():
    SCRAPE_CLOCK["next_at"] = time.time() + SCRAPE_EVERY + random.randint(0, 900)


def scrape_clock_text(now=None):
    """The countdown as the dashboard shows it: "Next scrape in 1:42:08", "Scraping…", or "" before the first."""
    if SCRAPE_CLOCK["running"]:
        return "Scraping…"
    left = int(SCRAPE_CLOCK["next_at"] - (now or time.time()))
    if left <= 0:
        return ""
    h, m, s = left // 3600, left % 3600 // 60, left % 60
    return f"Next scrape in {h}:{m:02}:{s:02}" if h else f"Next scrape in {m}:{s:02}"


def _background():
    while True:
        try:
            SCRAPE_CLOCK["running"] = True
            try:
                scrape.run()
            except Exception as e:     # a failed scrape must not leave the queue ranked on old scores
                print("scrape:", repr(e))
            finally:
                SCRAPE_CLOCK["running"] = False
            rerank(max_age=0)
            with db.conn() as c:
                rows = c.execute("SELECT a.id, a.finished, j.company FROM applications a JOIN jobs j ON j.id=a.job_id "
                                 "WHERE a.status='applied' AND a.confirmed=0 AND a.finished>=?", (db.now() - 2 * 86400,)).fetchall()
            for r in rows:
                if gmail_codes.confirmed(r["company"], r["finished"]):
                    with db.conn() as c:
                        c.execute("UPDATE applications SET confirmed=1 WHERE id=?", (r["id"],))
            try:
                outcomes.scan()          # rejection emails -> Funnel / History outcomes
            except Exception as e:
                print("rejections:", repr(e))
        except Exception as e:
            print("background:", repr(e))
        if SCRAPE_CLOCK["next_at"] <= time.time():
            _schedule_next()
        # wait for the wall clock, not a 2 h sleep: "Scrape now" can push next_at later, and a Mac that
        # slept through the deadline scrapes right after it wakes (time.sleep doesn't count sleep time)
        while time.time() < SCRAPE_CLOCK["next_at"]:
            time.sleep(min(30, max(1, SCRAPE_CLOCK["next_at"] - time.time())))


def _start():
    threading.Thread(target=lambda: rerank(max_age=0), daemon=True).start()     # current scores from the start
    threading.Thread(target=_background, daemon=True).start()
    threading.Thread(target=selfanswer.worker, daemon=True).start()
    from . import portfolio
    threading.Thread(target=portfolio.watch, daemon=True).start()   # every portfolio size follows portfolio.tex
    if os.environ.get("COOP_AGENT_SERVING"):    # `python -m agent serve`: restart in place when agent/*.py changes
        from . import reloader
        threading.Thread(target=reloader.watch, daemon=True).start()
        from . import statusline
        threading.Thread(target=statusline.run, args=(scrape_clock_text,), daemon=True).start()   # no-op off a terminal
    selfanswer.kick()            # catch up on anything that piled up while the server was off
