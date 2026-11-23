"""Jobs you add yourself: paste a link in the dashboard, or press "Add this page" in the popup.

They go to the front of the queue, skip the score filters (you picked them), and aren't held back
by the per-company cap. The page's own job data (JSON-LD), its title and its text fill in the
company, title, location and description where they can.
"""
import hashlib
import html
import json
import re
from urllib.parse import urlsplit

import httpx

from . import db
from .score import ats_of
from .scrape import clean_url

_SLUG_HOSTS = ("greenhouse", "lever.co", "ashbyhq", "smartrecruiters", "workable", "recruitee")
_GENERIC = {"www", "careers", "career", "jobs", "job", "apply", "boards", "job-boards", "talent", "recruiting", "hire", "en", "us"}


def company_from_url(url):
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    path = [x for x in u.path.split("/") if x]
    if any(h in host for h in _SLUG_HOSTS) and path and path[0] not in ("embed", "jobs", "j"):
        slug = path[0]
    elif "myworkdayjobs" in host or ".icims.com" in host:
        slug = host.split(".")[0].replace("careers-", "")
    else:
        labels = [x for x in host.split(".") if x not in _GENERIC]
        slug = labels[-2] if len(labels) >= 2 else (labels[0] if labels else host)
    return re.sub(r"[-_]+", " ", slug).strip().title() or "Unknown"


def _jsonld(page):
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for d in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                return d
    return {}


def _ld_locations(d):
    locs = d.get("jobLocation") or []
    out = []
    for loc in locs if isinstance(locs, list) else [locs]:
        a = (loc or {}).get("address") or {}
        if isinstance(a, dict):
            country = a.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            out.append(", ".join(x for x in (a.get("addressLocality"), a.get("addressRegion"), country) if x))
    if (d.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        out.append("Remote")
    return [x for x in out if x]


_PLACE = re.compile(r"\b([A-Z][a-zA-Z.]+(?: [A-Z][a-zA-Z.]+)?, (?:ON|BC|QC|AB|MB|NS|NB|SK|NL|PE|Ontario|British Columbia|Quebec|Alberta|Canada"
                    r"|AL|AZ|CA|CO|CT|DC|FL|GA|IL|IN|MA|MD|MI|MN|MO|NC|NJ|NY|OH|OR|PA|TX|UT|VA|WA|WI|USA|United States))\b")


def _text(page):
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page))).strip()


def _fetch(url):
    try:
        with httpx.Client(follow_redirects=True, timeout=12, headers={"User-Agent": "Mozilla/5.0 (Macintosh) coop-agent/0.1 (personal use)"}) as c:
            r = c.get(url)
            return r.text if r.status_code < 400 else ""
    except httpx.HTTPError:
        return ""


def add_job(url, title="", company="", text="", locations=None, front=True, queue=True):
    """Add (or bring back) one job. Returns the job row. queue=False only records it (status
    'letter', for a cover letter) without putting it in the queue."""
    url = (url or "").strip()
    if not re.match(r"https?://", url):
        raise ValueError("that doesn't look like a link (it should start with http)")
    url = clean_url(url)
    base = re.sub(r"/(apply|application)$", "", url)       # the posting and its form page are one job
    variants = [base, base + "/", base + "/apply", base + "/application"]
    with db.conn() as c:
        same = c.execute(f"SELECT id FROM jobs WHERE url IN ({','.join('?' * len(variants))}) ORDER BY status='removed'", variants).fetchone()
    page = "" if (title and company and text) else _fetch(url)
    ld = _jsonld(page) if page else {}
    org = ld.get("hiringOrganization") or {}
    title = title or ld.get("title") or html.unescape(next(iter(re.findall(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)), "")).strip()
    title = re.sub(r"\s+", " ", title)[:200] or "Job you added"
    company = company or (org.get("name") if isinstance(org, dict) else "") or company_from_url(url)
    body = text or _text(html.unescape(ld.get("description") or "")) or _text(page)
    locs = [x for x in (locations or []) if x] or _ld_locations(ld) or list(dict.fromkeys(_PLACE.findall(body[:8000])))[:4]
    fields = dict(status="queued", priority=1 if front else 0, note="added by you", source="manual")
    if same:
        job = db.get_job(same["id"])
        extra = {"jd": body[:20000]} if body and not job.get("jd") else {}
        if job["status"] == "applied" or not queue:
            if extra:
                db.set_job(job["id"], **extra)
            return db.get_job(job["id"])     # already applied, or just a letter: leave its status
        db.set_job(job["id"], **fields, **extra)
        return db.get_job(job["id"])
    if ats_of(url) != "greenhouse" and "gh_jid=" in url:    # a company careers site: Greenhouse's own form, when its board is found
        from .scrape import greenhouse_target
        url = greenhouse_target(url, company) or url
    jid = "u-" + hashlib.sha1(url.encode()).hexdigest()[:16]
    with db.conn() as c:
        c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,posted,source,score,reasons,jd,status,note,priority,created,updated) "
                  "VALUES(?,?,?,?,?,?,'[]','',?,'manual',0,'',?,?,?,?,?,?)",
                  (jid, company[:120], title, url, ats_of(url), json.dumps(locs), db.now(), body[:20000],
                   "queued" if queue else "letter", "added by you" if queue else "cover letter only",
                   1 if front and queue else 0, db.now(), db.now()))
    return db.get_job(jid)


def add_text_job(company, title, text, locations=None):
    """A posting with no public link (WaterlooWorks, an email): kept only for its cover letter."""
    company, title = (company or "").strip(), (title or "").strip()
    if not company or not (title or text):
        raise ValueError("give the company and the job title or description")
    jid = "l-" + hashlib.sha1(f"{company.lower()}|{title.lower()}".encode()).hexdigest()[:16]
    with db.conn() as c:
        c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,posted,source,score,reasons,jd,status,note,priority,created,updated) "
                  "VALUES(?,?,?,'','other',?,'[]','',?,'manual',0,'',?,'letter','cover letter only',0,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET jd=COALESCE(NULLIF(excluded.jd,''), jobs.jd), updated=excluded.updated",
                  (jid, company[:120], title[:200] or "Internship", json.dumps([x for x in locations or [] if x]), db.now(), (text or "")[:20000], db.now(), db.now()))
    return db.get_job(jid)
