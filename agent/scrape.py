"""Pull new internship postings into the local database."""
import hashlib
import json
import re
import time

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from . import db, sources as more
from .config import DATA, targets
from .score import ats_of, evaluate, needs_review
from .sources import INTERN, _category, _terms, _ts

SIMPLIFY = "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json"
SHORTLINKS = ("go.vansh.nyc",)  # list sites that hide the real posting behind a redirect


def simplify(client):
    data = client.get(SIMPLIFY, timeout=60).json()
    for x in data:
        if not x.get("active") or not x.get("is_visible", True):
            continue
        yield {
            "id": "s-" + x["id"], "company": x["company_name"], "title": x["title"], "url": x["url"],
            "locations": x.get("locations", []), "terms": x.get("terms", []),
            "category": x.get("category"), "posted": x.get("date_posted"),
            "sponsorship": x.get("sponsorship"), "source": "simplify",
        }


def _hid(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def watched(client, watch):
    for slug in watch.get("greenhouse", []) or []:
        r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"})
        for j in r.json().get("jobs", []):
            if INTERN.search(j["title"]) and _category(j["title"]):
                yield {"id": "gh-" + str(j["id"]), "company": slug, "title": j["title"], "url": j["absolute_url"],
                       "locations": j.get("location", {}).get("name", "").split(";"), "terms": _terms(j["title"]),
                       "category": _category(j["title"]), "posted": _ts(j.get("first_published") or j.get("updated_at")),
                       "source": "greenhouse", "jd": _strip(j.get("content", ""))}
    for slug in watch.get("lever", []) or []:
        for j in client.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}).json():
            if INTERN.search(j["text"]) and _category(j["text"]):
                yield {"id": "lv-" + j["id"], "company": slug, "title": j["text"], "url": j["hostedUrl"],
                       "locations": [j.get("categories", {}).get("location", "")], "terms": _terms(j["text"]),
                       "category": _category(j["text"]),
                       "posted": (j.get("createdAt") or 0) // 1000, "source": "lever",
                       "jd": j.get("descriptionPlain", "")}
    for slug in watch.get("ashby", []) or []:
        r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
        for j in r.json().get("jobs", []):
            if INTERN.search(j["title"]) and _category(j["title"]):
                yield {"id": "ab-" + _hid(slug, j["jobUrl"]), "company": slug, "title": j["title"],
                       "url": j["jobUrl"], "locations": [j.get("location", "")], "terms": _terms(j["title"]),
                       "category": _category(j["title"]), "posted": _ts(j.get("publishedAt")), "source": "ashby",
                       "jd": j.get("descriptionPlain", "")}


def _strip(html):
    import html as h
    return re.sub(r"<[^>]+>", " ", h.unescape(html or ""))


def clean_url(url):
    """Drop tracking parameters so the same posting from two lists looks the same."""
    # one Workable job has two addresses (apply.workable.com/<company>/j/ID and /j/ID): keep the short one
    url = re.sub(r"^https?://apply\.workable\.com/(?:[\w-]+/)?j/([0-9A-Za-z]+).*$", r"https://apply.workable.com/j/\1", (url or "").strip())
    # one SmartRecruiters job, two addresses: /<company>/<id> and /<company>/<id>-<title-slug>
    url = re.sub(r"^(https?://jobs\.smartrecruiters\.com/[\w-]+/\d+)-[\w-]+", r"\1", url)
    # one Dover job, two addresses: jobs.dover.com/<company>/<id> and app.dover.io/apply/job/<id>
    url = re.sub(r"^https?://jobs\.dover\.com/[\w-]+/([0-9a-f-]{36}).*$", r"https://app.dover.io/apply/job/\1", url)
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
         if not (k.lower().startswith("utm_") or k.lower() in ("ref", "src", "source", "referrer"))]
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/") or "/", urlencode(q), ""))


def posting_key(url):
    """One key for every address of one posting: the hiring system's own job id where it has one
    (Workday's requisition on myworkdayjobs.com or myworkdaysite.com, with or without /en-US/ and
    /apply/...; Greenhouse, Lever, Ashby, iCIMS, SmartRecruiters), else the address without its locale,
    apply step, query and case. "" for no address."""
    from urllib.parse import unquote
    u = unquote(unquote((url or "").strip())).lower()
    if not u.startswith("http"):
        return ""
    m = re.search(r"https?://([\w-]+)\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?[^/]+/job/(?:.*/)?[^/]*?_([a-z]*-?\d[\w-]*)(?:[/?#]|$)", u) \
        or re.search(r"https?://wd\d+\.myworkdaysite\.com/(?:[a-z]{2}-[a-z]{2}/)?recruiting/([\w-]+)/[^/]+/job/(?:.*/)?[^/]*?_([a-z]*-?\d[\w-]*)(?:[/?#]|$)", u)
    if m:
        return f"workday:{m.group(1)}:{m.group(2)}"
    for rx, kind in ((r"greenhouse\.io/(?:embed/job_app\?for=[\w-]+&token=|[\w-]+/jobs/)(\d+)", "greenhouse"), (r"[?&]gh_jid=(\d+)", "greenhouse"),
                     (r"jobs\.lever\.co/[\w.-]+/([0-9a-f-]{36})", "lever"), (r"jobs\.ashbyhq\.com/[^/]+/([0-9a-f-]{36})", "ashby"),
                     (r"://([\w-]+\.icims\.com)/jobs/(\d+)", "icims"), (r"smartrecruiters\.com/[^/]+/(\d+)", "smartrecruiters")):
        m = re.search(rx, u)
        if m:
            return f"{kind}:" + ":".join(m.groups())
    parts = urlsplit(u)
    path = re.sub(r"^/[a-z]{2}(?:[-_][a-z]{2})?(?=/)", "", parts.path)
    # the apply step of the same address (".../apply", ".../apply/applymanually"), never an id after it
    path = re.sub(r"/(apply|application)(/(applymanually|autofillwithresume|usemylastapplication|start|form))?/?$", "", path).rstrip("/")
    keep = sorted((k, v) for k, v in parse_qsl(parts.query) if re.search(r"id$|^(job|req|requisition|posting|position|opening|token|for)", k))
    return f"{parts.netloc.removeprefix('www.')}{path}" + (f"?{urlencode(keep)}" if keep else "")


def same_posting(a, b):
    """Are jobs a and b one posting? Same hiring-system job id, or the same address at the same company
    (a short link or a list page can stand for several jobs, so the address alone isn't enough)."""
    ka, kb = posting_key(a.get("url")), posting_key(b.get("url"))
    if not ka or ka != kb:
        return False
    if re.match(r"^(workday|greenhouse|lever|ashby|icims|smartrecruiters):", ka):
        return True
    ca, cb = (re.sub(r"[^a-z0-9]", "", (x.get("company") or "").lower()) for x in (a, b))
    host = lambda x: re.sub(r"^www\.", "", urlsplit(x.get("url") or "").netloc.lower())
    return bool(ca and cb and (ca in cb or cb in ca)) or host(a) == (a.get("company") or "").lower() or host(b) == (b.get("company") or "").lower()

def _same(company, title):
    """Company + title, ignoring punctuation and a trailing term, to spot one job listed by two sources."""
    title = re.sub(r"\b(summer|fall|winter|spring)\s*'?(20\d\d)\b|\b20\d\d\b", "", title or "", flags=re.I)
    norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
    return norm(company), norm(title)


def _resolve(client, url):
    try:
        return clean_url(str(client.head(url, follow_redirects=True, timeout=15).url))
    except httpx.HTTPError:
        return url


# An Eightfold careers page (jobs.nvidia.com/careers/job/123, jobs.autodesk.com/careers/job/...):
# its Apply button often goes to another hiring system (NVIDIA's goes to Workday). Eightfold says
# where in its own job API, so the job can be queued at that system and Blended can take it.
EIGHTFOLD = re.compile(r"^https?://([^/]+)/careers/job/(\d+)", re.I)


def eightfold_target(url, client=None):
    """The hiring-system job link behind an Eightfold page, or None."""
    m = EIGHTFOLD.match(url or "")
    if not m:
        return None
    host = m.group(1)
    domain = dict(parse_qsl(urlsplit(url).query)).get("domain") or ".".join(host.split(".")[-2:])
    try:
        get = (client or httpx).get
        data = get(f"https://{host}/api/apply/v2/jobs/{m.group(2)}", params={"domain": domain}, timeout=15,
                   headers={"User-Agent": "coop-agent/0.1 (personal use)"}).json()
    except Exception:
        return None
    to = (data or {}).get("apply_redirect_url") or ""
    if ats_of(to) == "other" or EIGHTFOLD.match(to):
        return None
    return clean_url(re.sub(r"/apply(/applyManually)?/?$", "", to.split("?")[0].split("#")[0]))


def listing_target(url, client=None):
    """A job-board listing (dreamworkhq.com) links to the original posting: that link, when it's on a
    known hiring system (its own Apply button is a sign-up wall). Else None."""
    if not re.match(r"https?://(www\.)?dreamworkhq\.com/job/", url or ""):
        return None
    try:
        html = (client or httpx).get(url, timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 coop-agent/0.1 (personal use)"}).text
    except Exception:
        return None
    for href in re.findall(r'href="(https?://[^"]+)"', html):
        if "dreamworkhq.com" not in href and ats_of(href) != "other":
            return clean_url(re.sub(r"/apply(/applyManually)?/?$", "", href.replace("&amp;", "&")))
    return None


# A Greenhouse job shown on the company's own careers site (stripe.com/jobs/search?gh_jid=123): the same
# form is served by Greenhouse itself at job-boards.greenhouse.io/embed/job_app?for=<board>&token=<id>.
# The board's name isn't in the address, so a few guesses (the domain, the company name) are checked
# against Greenhouse's job API; a job whose board isn't found stays "other" (Support page).
GH_JID = re.compile(r"[?&]gh_jid=(\d+)", re.I)


def _gh_boards(url, company=""):
    """Likely Greenhouse board names for a careers site: stripe.com -> stripe, careers.withwaymo.com ->
    withwaymo, waymo; and the company's name ("Jump Trading" -> jumptrading, jump-trading)."""
    host = (urlsplit(url).hostname or "").lower()
    labels = [x for x in host.split(".")[:-1] if x not in ("www", "careers", "jobs", "job", "apply", "co", "com")]
    out = []
    if labels:
        out += [labels[-1], re.sub(r"^(with|join|weare|workat|workwith)", "", labels[-1])]
    name = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|group|technologies|technology)\b\.?", "", (company or "").lower())
    out += [re.sub(r"[^a-z0-9]", "", name), re.sub(r"[^a-z0-9]+", "-", name).strip("-")]
    return list(dict.fromkeys(b for b in out if b))[:5]


def greenhouse_target(url, company="", client=None):
    """Greenhouse's own form for a job on a company careers site with ?gh_jid=, or None."""
    m = GH_JID.search(url or "")
    if not m or ats_of(url) == "greenhouse":
        return None
    get = (client or httpx).get
    for board in _gh_boards(url, company):
        try:
            r = get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{m.group(1)}", timeout=15)
        except Exception:
            continue
        if r.status_code == 200:
            return f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={m.group(1)}"
    return None


def resolve_greenhouse(log=print, client=None):
    """Point queued jobs on company careers sites (?gh_jid=) at Greenhouse's own form, so Blended can
    take them; the ones whose board can't be found are left on the Support page. Returns how many moved."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT id, url, company, ats FROM jobs WHERE status IN ('queued','new') "
                                             "AND url LIKE '%gh_jid=%' AND url NOT LIKE '%greenhouse.io%'")]
    moved = 0
    for j in rows:
        to = greenhouse_target(j["url"], j["company"], client)
        if to:
            db.set_job(j["id"], url=to, ats="greenhouse")
            moved += 1
        elif j["ats"] != "other":
            db.set_job(j["id"], ats="other")
    if rows:
        log(f"  Greenhouse on company sites: {moved} of {len(rows)} moved to Greenhouse's own form; the rest are on the Support page")
    return moved


def resolve_eightfold(log=print, client=None):
    """Point queued Eightfold jobs and job-board listings at the hiring system their Apply goes to.
    Returns how many moved."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT id, url FROM jobs WHERE status IN ('queued','new') AND ats IN ('other','eightfold') "
                                             "AND (url LIKE '%/careers/job/%' OR url LIKE '%dreamworkhq.com/job/%')")]
    moved = 0
    for j in rows:
        to = eightfold_target(j["url"], client) or listing_target(j["url"], client)
        if to:
            db.set_job(j["id"], url=to, ats=ats_of(to))
            moved += 1
    if moved:
        log(f"  Eightfold: {moved} job(s) moved to the hiring system their Apply goes to")
    return moved


# ---------------------------------------------------------------- the company's own board for a job-board posting
# LinkedIn, Indeed and Glassdoor link to themselves; Blended can only apply on the company's own hiring
# system. Most tech companies post on Greenhouse, Lever or Ashby under a board named after them, so the
# same title is looked for there. Which board a company has (or that it has none) is remembered in
# data/board_lookup.json for two weeks, so each company is looked up once.
BOARD_SOURCES = ("linkedin", "indeed", "glassdoor")
BOARD_FILE = DATA / "board_lookup.json"


def _board_slugs(company):
    full = (company or "").lower().replace("&", " and ")
    short = re.sub(r"\b(inc|llc|ltd|corp|corporation|company|co|group|technologies|technology|canada|usa|us)\b\.?", "", full)
    words = re.findall(r"[a-z0-9]+", short)
    out = []
    for name in (full, short):
        out += [re.sub(r"[^a-z0-9]", "", name), re.sub(r"[^a-z0-9]+", "-", name).strip("-")]
    if words and len(words[0]) >= 4:
        out.append(words[0])
    return [x for x in dict.fromkeys(out) if x][:5]


def _board_jobs(ats, slug, client):
    """[(title, url)] on one company board, or None when there's no such board."""
    try:
        if ats == "greenhouse":
            r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", timeout=15)
            # Greenhouse's own form (the job's absolute_url is often the company's careers site, ?gh_jid=)
            return [(j["title"], f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={j['id']}")
                    for j in r.json().get("jobs", [])] if r.status_code == 200 else None
        if ats == "lever":
            r = client.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}, timeout=15)
            data = r.json() if r.status_code == 200 else None
            return [(j["text"], j["hostedUrl"]) for j in data] if isinstance(data, list) else None
        if ats == "ashby":
            r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=15)
            return [(j["title"], j["jobUrl"]) for j in r.json().get("jobs", [])] if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
    return None


def board_target(company, title, client, mem):
    """The same job on the company's Greenhouse / Lever / Ashby board, or None. mem: one run's cache."""
    from .score import _cname
    key = _cname(company).replace(" ", "")            # "Stripe, Inc." and "Stripe" are one company
    want = _same("", title)[1]
    if not key or not want:
        return None
    if "_file" not in mem:
        try:
            mem["_file"] = json.loads(BOARD_FILE.read_text())
        except (OSError, ValueError):
            mem["_file"] = {}
    known = mem["_file"].get(key)
    if known is None or (not known["board"] and time.time() - known["at"] > 14 * 86400):
        found = ""
        for slug in _board_slugs(company):
            for ats in ("greenhouse", "lever", "ashby"):
                jobs = _board_jobs(ats, slug, client)
                if jobs:
                    found = f"{ats}:{slug}"
                    mem[found] = jobs
                    break
            if found:
                break
        known = mem["_file"][key] = {"board": found, "at": time.time()}
        mem["_dirty"] = True
    if not known["board"]:
        return None
    if known["board"] not in mem:
        mem[known["board"]] = _board_jobs(*known["board"].split(":", 1), client) or []
    jobs = [(_same("", t)[1], u) for t, u in mem[known["board"]]]
    exact = [u for t, u in jobs if t == want]
    if exact:
        return exact[0]
    # job boards trim or reword titles a little: one title inside the other, when only one job fits
    near = [u for t, u in jobs if len(t) > 8 and (want in t or t in want)]
    return near[0] if len(near) == 1 else None


def _save_lookups(mem):
    if mem.get("_dirty"):
        try:
            BOARD_FILE.write_text(json.dumps(mem["_file"]))
        except OSError:
            pass


def ingest(sources, t, client, log=print):
    """Add new postings from (name, jobs) pairs: dedupe against everything seen, score, and store.
    Returns (added, queued, ids of new jobs that passed the filters)."""
    added = queued = 0
    INSERT = ("INSERT OR IGNORE INTO jobs(id,company,title,url,ats,locations,terms,category,posted,source,"
              "score,reasons,jd,status,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    pending, new_ids, lookups = [], [], {}

    def flush():   # short write transactions only: never hold the DB lock across network fetches
        if pending:
            with db.conn() as w:
                w.executemany(INSERT, pending)
            pending.clear()

    with db.conn() as c:
        rows = list(c.execute("SELECT url, company, title FROM jobs"))
    seen_urls = {clean_url(r[0]) for r in rows}
    seen_jobs = {_same(r[1], r[2]) for r in rows}
    for name, src in sources:
        n_added = n_kept = n_board = 0
        try:
            for job in src:
                if not job.get("url") or not job.get("title"):
                    continue
                job["url"] = clean_url(job["url"])
                if job["url"] in seen_urls or _same(job["company"], job["title"]) in seen_jobs:
                    continue
                keep, score, reasons = evaluate(job, t)
                if keep and urlsplit(job["url"]).netloc in SHORTLINKS:
                    job["url"] = _resolve(client, job["url"])
                    if job["url"] in seen_urls:
                        continue
                if keep and job["source"] in BOARD_SOURCES and ats_of(job["url"]) == "other":
                    to = board_target(job["company"], job["title"], client, lookups)
                    if to:
                        job["url"] = clean_url(to)
                        n_board += 1
                        if job["url"] in seen_urls:
                            continue
                seen_urls.add(job["url"])
                seen_jobs.add(_same(job["company"], job["title"]))
                if keep and needs_review(job, t):
                    status = "new"
                    reasons.append("approve first: outside your work-authorized countries")
                else:
                    status = ("queued" if t.get("auto_queue", True) else "new") if keep else "filtered"
                if keep:
                    new_ids.append(job["id"])
                pending.append(
                    (job["id"], job["company"], job["title"], job["url"], ats_of(job["url"]),
                     json.dumps(job["locations"]), json.dumps(job["terms"]), job["category"],
                     job["posted"] or db.now(), job["source"], score, ", ".join(reasons),
                     job.get("jd"), status, db.now(), db.now()))
                added += 1
                queued += keep
                n_added += 1
                n_kept += keep
                if len(pending) >= 50:
                    flush()
        except Exception as e:  # one bad source shouldn't stop the others
            log(f"  {name}: failed ({e!r:.200})")
        flush()
        log(f"  {name}: {n_added} new, {n_kept} passed your filters"
            + (f", {n_board} found on the company's own board" if n_board else ""))
    _save_lookups(lookups)
    return added, queued, new_ids


def _check_new(new_ids, log=print):
    """Read each new posting's own page now, so ones you can't apply to (Master's / PhD only, 8–16 month
    terms, upper years, another graduation year, another term, no US sponsorship, closed) never reach the
    queue, the dashboard or the Support page. Returns how many were ruled out."""
    if not new_ids:
        return 0
    from .chrome_run import check_pages
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            f"SELECT * FROM jobs WHERE status IN ('queued','new') AND id IN ({','.join('?' * len(new_ids))})", new_ids)]
    out = check_pages(rows, log=lambda *_: None)
    log(f"  job pages: {len(rows)} read, {len(out)} not open to you")
    return len(out)


def _client():
    return httpx.Client(follow_redirects=True, timeout=30, headers={"User-Agent": "coop-agent/0.1 (personal use)"})


def run(log=print):
    t = targets()
    on = t.get("sources") or {}
    with _client() as client:
        sources = [("Simplify", simplify(client))] if on.get("simplify", True) else []
        sources += more.enabled(client, t)
        watch = t.get("watch_companies") or {}
        if any(watch.get(k) for k in ("greenhouse", "lever", "ashby")):
            sources.append(("company boards", watched(client, watch)))
        sources += more.boards(client, watch)
        added, queued, new_ids = ingest(sources, t, client, log)
        resolve_eightfold(log, client)
        resolve_greenhouse(log, client)
    queued -= _check_new(new_ids, log)
    log(f"scrape: {added} new postings, {queued} passed your filters")
    return added, queued


def import_browser_board(board, region, postings, log=lambda *_: None):
    """Postings the extension read from an Indeed or Glassdoor search page in your Chrome."""
    t = targets()
    # internships only: a search with few results is padded with other jobs ("you might also like")
    wanted = lambda title: INTERN.search(title or "") or re.search(r"\bstudent\b|summer 20\d\d", title or "", re.I)
    jobs = [more.browser_board_job(board, p, region) for p in postings if wanted(p.get("title"))]
    with _client() as client:
        added, queued, new_ids = ingest([(board, iter(jobs))], t, client, log)
    queued -= _check_new(new_ids, log)
    return {"seen": len(postings), "added": added, "queued": queued}
