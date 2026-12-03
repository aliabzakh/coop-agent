"""Helpers for the 3 am Claude in Chrome run, which fills the top jobs in your own Chrome and
leaves them open for you to submit. It works from the same queue as the extension:

  python -m agent top N [--other]    reserve the N best queued jobs (status "claimed") and print them
                                     (--other: only hiring systems Blended doesn't do; for /apply)
  python -m agent brief JOB_ID       everything needed to fill that job's form, as JSON
  python -m agent job JOB_ID         just the job: work authorization for it and its description
  python -m agent release ID...      reserved jobs you didn't get to go back in the queue
  python -m agent record JOB_ID STATUS "note" [--ask "question"]...
                                     STATUS: ready | needs_you | skipped | applied
"""
import json
import re
import shutil
import sys

from . import db
from .config import DATA, profile, targets
from .score import evaluate

CLAIM_HOURS = 6     # a claim the run never recorded goes back to the queue after this


def top(n=15, scope="all", note="Claude in Chrome run"):
    """scope "other": only jobs on hiring systems Blended doesn't apply on (the extension does those
    by itself, with no Claude usage)."""
    t = targets()
    from .score import rerank
    rerank(max_age=0, t=t)
    with db.conn() as c:
        c.execute("UPDATE jobs SET status='queued' WHERE status='claimed' AND updated < ?", (db.now() - CLAIM_HOURS * 3600,))
        recent = dict(c.execute(
            "SELECT j.company, COUNT(*) FROM applications a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.status IN ('applied','ready') AND a.finished>=? GROUP BY j.company", (db.now() - 30 * 86400,)).fetchall())
        rows = [db.row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY COALESCE(priority,0) DESC, score DESC, posted DESC, id DESC LIMIT 400")]
    picked, per_company = [], {}
    if scope == "other":
        from .config import blended_ats
        rows = [j for j in rows if j.get("ats") not in blended_ats()]
    for job in rows:
        keep, _, why = (True, 0, []) if job.get("source") == "manual" else evaluate(job, t)
        if keep and job.get("source") != "manual":
            blocker = precheck(job)         # the posting's own page: 8-month only, PhD only, 3rd year and up...
            keep, why = (False, [f"job page: {blocker}"]) if blocker else (keep, why)
        if not keep:
            db.set_job(job["id"], status="filtered", reasons=", ".join(why))
            continue
        co = job["company"]
        if recent.get(co, 0) + per_company.get(co, 0) >= t["caps"]["per_company_per_30_days"]:
            continue
        per_company[co] = per_company.get(co, 0) + 1
        db.set_job(job["id"], status="claimed", note=note)
        picked.append({k: job[k] for k in ("id", "company", "title", "url", "ats", "locations", "score")})
        if len(picked) >= n:
            break
    return picked


def _greenhouse(url):
    """(board, job id) of a Greenhouse posting, also one on a company's own careers site with ?gh_jid=
    (its board is usually named after the domain: epicgames.com -> epicgames). Else None."""
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=([\w-]+)&token=(\d+)|([\w-]+)/jobs/(\d+))", url or "")
    if m:
        return m.group(1) or m.group(3), m.group(2) or m.group(4)
    jid = re.search(r"[?&]gh_jid=(\d+)", url or "")
    host = re.match(r"https?://([^/:?#]+)", url or "")
    if jid and host and host.group(1).count("."):
        return host.group(1).split(".")[-2], jid.group(1)
    return None


def precheck(job, client=None):
    """Read the posting's own page and run the job-page check (term length, Master's / PhD only,
    year of study, language, US citizenship) before anyone opens it in Chrome. Returns a reason to
    skip, or None. The page text is kept as the job's description when it had none."""
    import httpx
    from .scrape import EIGHTFOLD, _strip
    from .score import countries, page_blockers
    from urllib.parse import parse_qsl, urlsplit
    # the address itself often carries the full title ("...-Summer-2027-8-Months-Masters-QVS"), even when
    # the page can't be read
    from urllib.parse import unquote
    slug = re.sub(r"[-_/+]+", " ", unquote(urlsplit(job["url"]).path))
    if re.search(r"\b(6|8|12|16)\s*months?\b", slug, re.I) and not re.search(r"\b4\s*months?\b", slug, re.I):
        return "6+ month work term only (yours is 4 months)"
    if re.search(r"\b(masters?|ph\s?d|doctoral|mba)\b", slug, re.I) and not re.search(r"bachelor|undergrad", slug, re.I):
        return "Master's / PhD students only"
    get = lambda u, **k: (client or httpx).get(u, timeout=20, follow_redirects=True,
                                               headers={"User-Agent": "Mozilla/5.0 (Macintosh) coop-agent/0.1 (personal use)"}, **k)
    try:
        # pages built by scripts have nothing in their HTML: read the hiring system's own job API instead
        dover = re.search(r"app\.dover\.io/apply/(?:job/)?(?:[^/]+/)?([0-9a-f-]{36})", job["url"])
        eightfold = EIGHTFOLD.match(job["url"])
        bamboo = re.search(r"https?://([\w-]+)\.bamboohr\.com/careers/(\d+)", job["url"])
        gh_board, gh_id = _greenhouse(job["url"]) or (None, None)
        wd = re.match(r"https?://(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+?)(?:/apply.*)?$", job["url"].split("?")[0])
        smart = re.search(r"jobs\.smartrecruiters\.com/([^/]+)/(\d+)", job["url"])
        gh_data = None
        if gh_board:
            r = (client or httpx).get(f"https://boards-api.greenhouse.io/v1/boards/{gh_board}/jobs/{gh_id}", params={"content": "true"}, timeout=20)
            if r.status_code == 200:
                gh_data = r.json()
            elif r.status_code == 404 and "greenhouse.io" in job["url"]:
                return "the posting is closed"
        if gh_data:
            import html as _h
            html = f"<h1>{gh_data.get('title') or ''}</h1>{_h.unescape(gh_data.get('content') or '')}"
        elif wd:                              # Workday's own job JSON (some employers refuse it: then it can't tell)
            r = (client or httpx).get(f"https://{wd.group(1)}/wday/cxs/{wd.group(2)}/{wd.group(3)}/job/{wd.group(4)}", timeout=20,
                                  headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0 (Macintosh) coop-agent/0.1 (personal use)"})
            if r.status_code in (404, 410):
                return "the posting is closed"
            if r.status_code >= 400:
                return None
            i = r.json().get("jobPostingInfo") or {}
            if not i.get("title"):
                return "the posting is closed"
            html = f"<h1>{i['title']}</h1>{i.get('jobDescription') or ''}"
        elif smart:
            d = get(f"https://api.smartrecruiters.com/v1/companies/{smart.group(1)}/postings/{smart.group(2)}").json()
            if not d.get("name") or d.get("active") is False:
                return "the posting is closed"
            html = f"<h1>{d['name']}</h1>" + "".join(f"<div>{x.get('text') or ''}</div>" for x in ((d.get("jobAd") or {}).get("sections") or {}).values())
        elif bamboo:
            d = get(f"https://{bamboo.group(1)}.bamboohr.com/careers/{bamboo.group(2)}/detail").json()
            o = (d.get("result") or d).get("jobOpening") or {} if isinstance(d, dict) else {}
            if not o.get("jobOpeningName"):
                return "the posting is closed"
            html = f"<h1>{o.get('jobOpeningName') or ''}</h1>{o.get('description') or ''}"
        elif dover:
            d = get(f"https://app.dover.io/api/v1/inbound/application-portal-job/{dover.group(1)}").json()
            if d.get("active") is False:
                return "the posting is closed"
            html = f"<h1>{d.get('title') or ''}</h1>{d.get('user_provided_description') or ''}"
        elif eightfold:
            host = eightfold.group(1)
            domain = dict(parse_qsl(urlsplit(job["url"]).query)).get("domain") or ".".join(host.split(".")[-2:])
            d = get(f"https://{host}/api/apply/v2/jobs/{eightfold.group(2)}", params={"domain": domain}).json()
            html = f"<h1>{d.get('name') or ''}</h1>{d.get('job_description') or ''}"
        else:
            r = get(job["url"])
            if r.status_code in (404, 410) or re.search(r"[?&]error=true", str(getattr(r, "url", "") or "")):
                return "the posting is closed"      # Greenhouse sends a closed job to its board with ?error=true
            html = r.text if r.status_code < 400 else ""
    except Exception:
        return None
    # Many pages keep the posting in a script (UltiPro's OpportunityDetail({...}), JSON-LD JobPosting): read
    # its description / title strings out before the scripts are dropped
    found = []
    for blob in re.findall(r"(?is)<script\b[^>]*>(.*?)</script>", html):
        for key, val in re.findall(r'"(Description|description|jobDescription|Title|title)"\s*:\s*"((?:\\.|[^"\\]){40,})"', blob):
            try:
                found.append(json.loads(f'"{val}"'))
            except ValueError:
                pass
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html) + "".join(f"<div>{x}</div>" for x in found[:6])
    text = re.sub(r"[ \t]+", " ", re.sub(r"\s*\n\s*", "\n", _strip(html))).strip()
    if len(text) < 200:
        return None                     # a page built by scripts: nothing to judge by
    head0 = " ".join(_strip(m) for m in re.findall(r"(?is)<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>", html)[:3])
    if re.search(r"\b(master'?s|m\.?s\.?c?|ph\.?\s?d|doctoral|mba)\b", head0, re.I) and not re.search(r"bachelor|undergrad", head0, re.I):
        return "Master's / PhD students only"
    # the posting's own title names another season ("Data and AI Winter Student", "Fall 2027 Co-op")
    head = " ".join(_strip(m) for m in re.findall(r"(?is)<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>", html)[:3])
    from .config import targets
    wanted = {y for x in targets().get("terms", []) for y in re.findall(r"\b20\d\d\b", str(x))}
    years = set(re.findall(r"\b(?:summer|spring|fall|winter|autumn|may)\W{0,3}(20\d\d)\b", head, re.I)) \
        | set(re.findall(r"\b(20\d\d)\W{0,3}(?:co-?op|intern)", head, re.I))        # "Software Development 2026 Co-Op"
    if wanted and years and not years & wanted:             # "Software Development Co-op – Summer 2026"
        return f"the posting is for {', '.join(sorted(years))} (yours is {', '.join(sorted(wanted))})"
    if re.search(r"\b(winter|fall|autumn)\b", head, re.I) and not re.search(r"\b(summer|spring|may)\b", head, re.I):
        return "the posting is for a " + re.search(r"\b(winter|fall|autumn)\b", head, re.I).group(1).lower() + " term (yours is May–Aug 2027)"
    if not job.get("jd"):
        db.set_job(job["id"], jd=text[:20000])
    return page_blockers(text, countries(job.get("locations") or []))


def precheck_queue(n=40, log=print, every_ats=False):
    """precheck the top n queued jobs on hiring systems Blended doesn't take (every_ats: all of them);
    skipped ones are filtered. Jobs you added yourself are never skipped."""
    from .config import blended_ats
    left_out = () if every_ats else tuple(blended_ats())
    marks = ",".join("?" * len(left_out)) or "''"
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status='queued' AND COALESCE(source,'')<>'manual' AND ats NOT IN ({marks}) "
            "ORDER BY COALESCE(priority,0) DESC, score DESC, posted DESC LIMIT ?", (*left_out, n))]
    out = []
    for job in rows:
        why = precheck(job)
        if why:
            db.set_job(job["id"], status="filtered", reasons=f"job page: {why}")
            out.append({"id": job["id"], "company": job["company"], "title": job["title"], "why": why})
            log(f"  {job['company']} — {job['title']}: {why}")
    return out


def brief(job_id):
    from . import tailor
    from .navigator import _work_auth
    job = db.get_job(job_id)
    if not job:
        raise SystemExit(f"unknown job {job_id}")
    pdf, note = tailor.tailor(job, job.get("jd") or job["title"])
    named = DATA / "resumes" / job_id / tailor.upload_name()     # upload under your name, not "resume.pdf"
    named.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pdf, named)
    p = profile()
    with db.conn() as c:
        saved = {r["label"]: r["answer"] for r in c.execute("SELECT label, answer FROM answer_bank ORDER BY updated DESC")}
    return {
        "job": {k: job[k] for k in ("id", "company", "title", "url", "ats", "locations")},
        "resume_pdf": str(named),
        "resume_note": note,
        "work_authorization_for_this_job": _work_auth(job),
        "profile": {k: v for k, v in p.items() if k != "fixed_answers"},
        "preset_answers": p.get("fixed_answers") or {},
        "saved_answers": saved,
        "job_description": (job.get("jd") or "")[:4000],
    }


def chat_brief(job_id):
    """brief() trimmed for a chat in your Claude project, which already holds your profile, résumé and
    saved answers: only what's about this job. No résumé tailoring (the extension uploads your résumé)."""
    from .navigator import _work_auth
    job = db.get_job(job_id)
    if not job:
        raise KeyError(job_id)
    return {"job": {k: job[k] for k in ("id", "company", "title", "url", "ats", "locations")},
            "work_authorization_for_this_job": _work_auth(job),
            "job_description": re.sub(r"\s+", " ", job.get("jd") or "").strip()[:2500]}


def release(ids):
    """Reserved jobs you didn't get to go back in the queue."""
    back = []
    for i in ids:
        j = db.get_job(i)
        if j and j["status"] == "claimed":
            db.set_job(i, status="queued")
            back.append(i)
    return back


def record(job_id, status, note="", asks=()):
    if status not in ("ready", "needs_you", "skipped", "applied"):
        raise SystemExit("status must be ready | needs_you | skipped | applied")
    if not db.get_job(job_id):
        raise SystemExit(f"unknown job {job_id}")
    with db.conn() as c:
        c.execute("INSERT INTO applications(job_id,started,finished,mode,status,plan,resume,screenshot,notes,trace) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (job_id, db.now(), db.now(), "yourself" if status == "applied" else "claude-chrome", status, "[]", str(DATA / "resumes" / job_id / "resume.pdf"), "", note[:2000], "[]"))
        for q in asks:
            if q and not c.execute("SELECT 1 FROM questions WHERE job_id=? AND label=? AND status='open'", (job_id, q)).fetchone():
                c.execute("INSERT INTO questions(job_id,label,field_type,options,status,created) VALUES(?,?,'text','[]','open',?)",
                          (job_id, q[:300], db.now()))
    db.set_job(job_id, status=status, note=f"[Claude in Chrome] {note}"[:500])
    return {"ok": True, "job_id": job_id, "status": status, "questions_added": len(asks)}


def main(cmd, argv):
    if cmd == "top":
        n = int(next((a for a in argv if a.isdigit()), 15))
        note = "Claude Code /apply" if "--other" in argv or "--apply" in argv else "Claude in Chrome run"
        print(json.dumps(top(n, scope="other" if "--other" in argv else "all", note=note), indent=1, ensure_ascii=False))
    elif cmd == "job":
        print(json.dumps(chat_brief(argv[0]), indent=1, ensure_ascii=False, default=str))
    elif cmd == "release":
        print(json.dumps({"released": release(argv)}))
    elif cmd == "precheck":
        n = int(next((a for a in argv if a.isdigit()), 40))
        print(json.dumps(precheck_queue(n, log=lambda *_: None, every_ats="--all" in argv), indent=1, ensure_ascii=False))
    elif cmd == "brief":
        print(json.dumps(brief(argv[0]), indent=1, ensure_ascii=False, default=str))
    elif cmd == "record":
        if len(argv) < 2:
            raise SystemExit(__doc__)
        job_id, status, rest = argv[0], argv[1], argv[2:]
        asks, notes, i = [], [], 0
        while i < len(rest):
            if rest[i] == "--ask" and i + 1 < len(rest):
                asks.append(rest[i + 1]); i += 2
            else:
                notes.append(rest[i]); i += 1
        print(json.dumps(record(job_id, status, " ".join(notes), asks)))
