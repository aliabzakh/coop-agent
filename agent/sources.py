"""Extra places postings come from: community GitHub lists, public job APIs, and more
company job boards. Each source yields jobs in the same shape as scrape.simplify().
Turn sources on and off in config/targets.yaml -> sources.
"""
import datetime as dt
import hashlib
import html
import os
import re
import time
import xml.etree.ElementTree as ET

RAW = "https://raw.githubusercontent.com/"
INTERN = re.compile(r"\b(intern|interns|internship|internships|co-?op|placement|year in industry|praktikum|"
                    r"praktikant\w*|werkstudent\w*|working student|stagiaire|stagiair\w*|est[áa]gio|estagi[áa]ri\w*|"
                    r"pasant[íi]a\w*|pasante\w*|practicante\w*|becari[oa]\w*|trainee)\b", re.I)


# ---------------------------------------------------------------- helpers
def _hid(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def _text(s):
    """Plain text from a markdown/HTML table cell."""
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s or "")           # images
    s = re.sub(r"\[([^\]]*)\]\(<?[^)>]*>?\)", r"\1", s)          # [text](url) -> text
    s = re.sub(r"<br\s*/?>|</br>", "; ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s).replace("**", "")).strip(" ;")


BADGES = re.compile(r"shields\.io|imgur\.com|\.(png|svg|gif|jpe?g|webp)(\?|$)", re.I)


def _url(cell):
    """The posting link in a table cell (not the "Apply" button image)."""
    found = re.findall(r'href="([^"]+)"', cell) + re.findall(r"\]\(<?(https?://[^)>\s]+)>?\)", cell) \
        + re.findall(r"(https?://[^\s)<>\"\]]+)", cell)
    return next((html.unescape(u) for u in found if not BADGES.search(u)), None)


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def _ts(v):
    """Epoch seconds from the many date styles these sources use, or None."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v / 1000 if v > 1e11 else v)
    s = str(v).strip()
    now = time.time()
    if re.fullmatch(r"\d{9,13}", s):
        return _ts(int(s))
    m = re.search(r"(\d+)\+?\s*(d|day|days|h|hr|hours?|w|wk|weeks?|mo|months?)\b", s, re.I)
    if m and not re.search(r"\d{4}", s):
        n, unit = int(m.group(1)), m.group(2).lower()
        mult = 3600 if unit.startswith("h") else 7 * 86400 if unit.startswith("w") else \
            30 * 86400 if unit.startswith("mo") else 86400
        return int(now - n * mult)
    if re.search(r"today|just now", s, re.I):
        return int(now)
    if re.search(r"yesterday", s, re.I):
        return int(now - 86400)
    try:
        return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(" UTC", "+00:00")).timestamp())
    except ValueError:
        pass
    m = re.search(r"([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}),? (\d{4})", s)
    if m and m.group(1) in MONTHS:
        return int(dt.datetime(int(m.group(3)), MONTHS.index(m.group(1)) + 1, int(m.group(2))).timestamp())
    return None


def _terms(title, season=None):
    """['Summer 2027'] from the title or a season field; ['N/A'] when unknown (then the age rule applies)."""
    m = re.search(r"\b(summer|fall|autumn|winter|spring)\s*[-/']?\s*(20\d\d)\b", title or "", re.I)
    if m:
        return [f"{'Fall' if m.group(1).lower() == 'autumn' else m.group(1).title()} {m.group(2)}"]
    m = re.fullmatch(r"(summer|fall|winter|spring)(?:\s*(20\d\d))?", (season or "").strip(), re.I)
    if m:
        return [f"{m.group(1).title()} {m.group(2) or '2027'}"]
    return ["N/A"]


def _category(title):
    t = title or ""
    if re.search(r"machine learning|\bml\b|\bai\b|data|dados|datos|vision|perception|deep learning|nlp|llm|"
                 r"robot|research", t, re.I):
        return "AI/ML/Data"
    if re.search(r"quant|trading", t, re.I):
        return "Quant"
    if re.search(r"hardware|embedded|firmware|fpga|asic|silicon|electrical|\bdft\b|verification", t, re.I):
        return "Hardware"
    if re.search(r"software|developer|engineer|backend|frontend|full[- ]?stack|devops|\bsre\b|platform|"
                 r"entwickl|informatik|ingenieur|programm|desenvolv|engenhar|ingenier|desarroll|tecnolog|sistemas|"
                 r"algorithm|back-?end|front-?end|cloud|security|cyber|\bit\b", t, re.I):
        return "Software"
    return None


EU_CC = set("gb uk ie de nl fr ch es it pt be at se dk no fi pl cz ro hu gr ee lv lt lu sk si hr bg is".split())
CC_NAMES = {"ca": "Canada", "us": "United States", "pr": "United States", "sg": "Singapore", "hk": "Hong Kong",
            "ae": "United Arab Emirates", "sa": "Saudi Arabia", "qa": "Qatar", "bh": "Bahrain", "kw": "Kuwait",
            "om": "Oman", "mx": "Mexico", "br": "Brazil", "ar": "Argentina", "cl": "Chile", "co": "Colombia",
            "pe": "Peru", "uy": "Uruguay", "cr": "Costa Rica", "ec": "Ecuador", "gt": "Guatemala", "pa": "Panama",
            "do": "Dominican Republic", "cn": "China", "tw": "Taiwan", "jp": "Japan", "kr": "Korea", "in": "India",
            "my": "Malaysia", "ph": "Philippines", "vn": "Vietnam", "th": "Thailand", "id": "Indonesia",
            "mo": "Macau", "lk": "Sri Lanka"}


def _region(cc):
    """A word the location filter understands, from a 2-letter country code."""
    cc = (cc or "").lower()
    return CC_NAMES.get(cc) or ("Europe" if cc in EU_CC else (cc.upper() or None))


def _in_europe(locations):
    """For Europe-only sources: tag places the location filter doesn't know (e.g. small towns) as Europe."""
    from .score import countries
    locations = [x for x in locations if x]
    return locations if countries(locations) - {"Other"} else locations + ["Europe"]


def _job(prefix, company, title, url, locations, posted, source, terms=None, category=None, jd=None):
    # A posting with no location at all is treated as "somewhere else" and filtered out.
    locations = [x for x in locations if x] or ["(location not listed)"]
    return {"id": f"{prefix}-{_hid(url)}", "company": (company or "").strip(), "title": (title or "").strip(),
            "url": url, "locations": locations, "terms": terms or _terms(title),
            "category": category or _category(title), "posted": _ts(posted), "sponsorship": None,
            "source": source, "jd": jd}


# ---------------------------------------------------------------- GitHub lists
def simplify_style(client, path, source, prefix):
    """Lists that use Simplify's listings.json format (e.g. vanshb03)."""
    for x in client.get(RAW + path, timeout=60).json():
        if not x.get("active") or not x.get("is_visible", True):
            continue
        yield _job(prefix, x["company_name"], x["title"], x["url"], x.get("locations", []), x.get("date_posted"),
                   source, terms=x.get("terms") or _terms(x["title"], x.get("season")), category=x.get("category"))


def markdown_tables(client, path, source, prefix, interns_only=False):
    """Every table in a README-style file. Skips rows marked closed or with no link."""
    text = client.get(RAW + path, timeout=60).text
    lines = text.splitlines()
    for i, line in enumerate(lines[:-1]):
        if not (line.lstrip().startswith("|") and re.match(r"\s*\|?\s*:?-{3,}", lines[i + 1])):
            continue
        head = [_text(c).lower() for c in line.strip().strip("|").split("|")]

        def col(pat):
            return next((k for k, h in enumerate(head) if re.search(pat, h)), None)

        ci, ti, li = col(r"company"), col(r"role|position|title"), col(r"location")
        ai, di = col(r"apply|posting|listing|link"), col(r"date|posted|age")
        if None in (ci, ti, ai):
            continue
        company = ""
        for row in lines[i + 2:]:
            if not row.lstrip().startswith("|"):
                break
            cells = row.strip().strip("|").split("|")
            if len(cells) <= max(ci, ti, ai):
                continue
            name = _text(cells[ci])
            company = company if name in ("↳", "") else name
            title, apply_cell = _text(cells[ti]), cells[ai]
            url = _url(apply_cell)
            if not url or "🔒" in row or re.search(r"closed", _text(apply_cell), re.I):
                continue
            if interns_only and not INTERN.search(title):
                continue
            locs = re.sub(r"\s*\+\d+$", "", _text(cells[li])) if li is not None else ""
            posted = _text(cells[di]) if di is not None and di < len(cells) else None
            yield _job(prefix, company, title, url, [x.strip() for x in locs.split(";")], posted, source)


def canada_bobwillrule(client):
    """Bobwillrule/Canadian-Internship-List. Only the rows it pulls straight from company career
    sites (NVIDIA, Intel, Microsoft, Google, ...); its copies of other GitHub lists are read directly."""
    data = client.get(RAW + "Bobwillrule/Canadian-Internship-List/main/docs/data/jobs.json", timeout=60).json()
    for x in data.get("jobs", []):
        if x.get("hidden") or str(x.get("sourceType", "")).startswith("github-"):
            continue
        locs = [x.get("locationText")] + [_region(c) for c in x.get("countryCodes") or [x.get("countryCode")]]
        yield _job("bw", x.get("company"), x.get("title"), x.get("applyUrl"), locs, x.get("postedAt"),
                   "bobwillrule", jd=x.get("descriptionText"))


def europe_bigtech(client):
    """Emjumaev/FAANG-2027-Internships-Tracker-Europe: big-tech career sites, every 6 hours."""
    data = client.get(RAW + "Emjumaev/FAANG-2027-Internships-Tracker-Europe/main/data/jobs.json", timeout=60).json()
    for x in (data.get("jobs") or {}).values():
        if x.get("active", True):
            yield _job("eu-bt", x.get("company"), x.get("title"), x.get("url"),
                       _in_europe(x.get("locations") or []), x.get("posted") or x.get("first_seen"),
                       "europe-bigtech")


REGION_WORD = {"UK & Ireland": "Europe", "Europe": "Europe", "Asia-Pacific": "Asia-Pacific", "India": "India",
               "Latin America": "Latin America", "Canada": "Canada", "United States": "United States"}


def global_daily(client):
    """jordan-belfort-ai/New-Grad-and-Internships-2027: rebuilt daily from 15,000+ career pages. Covers
    the US, Canada, UK, Europe, India, Asia-Pacific and Latin America (a superset of their Europe list)."""
    data = client.get(RAW + "jordan-belfort-ai/New-Grad-and-Internships-2027/main/jobs.json", timeout=60).json()
    from .score import countries
    for region, rows in (data.get("intern") or {}).items():
        for x in rows:
            if INTERN.search(x.get("title", "")):
                locs = [l for l in (x.get("allLocations") or [x.get("location")])[:5] if l]
                if region in REGION_WORD and not countries(locs) - {"Other", "Remote"}:
                    locs.append(REGION_WORD[region])  # place the filter doesn't know: use the list's region
                yield _job("gd", x.get("company"), x.get("title"), x.get("url"), locs, x.get("publishedAt"),
                           "global-daily")


# Some listings carry the employer's hiring-system ID instead of its name
# (e.g. Nokia's Oracle tenant shows up as "Fa Evmr Saasfaprod1").
SYSTEM_ID = re.compile(r"saas|prod\d|^(fa|hcm)\s", re.I)


def dreamwork_company(x):
    name, domain = x.get("company") or "", x.get("companyDomain") or ""
    if domain and (not name or SYSTEM_ID.search(name)):
        labels = [l for l in domain.lower().split(".") if l not in ("www", "careers", "jobs")]
        return labels[0].capitalize() if labels else name
    return name


def dreamwork_international(client):
    """dreamworkhq/Tech-Internships-2027 international list: Singapore, Asia, Europe, LatAm, Gulf.
    Links go to dreamworkhq's page for the job, which links on to the employer."""
    data = client.get(RAW + "dreamworkhq/Tech-Internships-2027/main/data/international-listings.json", timeout=60).json()
    for x in data.get("listings", []):
        locs = [x.get("location"), _region(x.get("locationCountryCode"))]
        if x.get("globalRemote"):
            locs.append("Remote")
        yield _job("dw", dreamwork_company(x), x.get("title"), x.get("url"), locs,
                   x.get("postedAt") or x.get("firstIndexedAt"), "dreamwork-intl")


def singapore_tracker(client):
    """sabersmash1412/singapore-internship-tracker: Singapore employers' own career sites."""
    data = client.get(RAW + "sabersmash1412/singapore-internship-tracker/main/data/jobs.json", timeout=60).json()
    for x in data.get("jobs", []):
        if x.get("is_open", True) and x.get("url"):
            terms = _terms(x.get("title"))
            if terms == ["N/A"] and x.get("period"):
                terms = _terms(x["period"])
            yield _job("sgt", x.get("company"), x.get("title"), x["url"], [x.get("location"), "Singapore"],
                       x.get("posted_at") or x.get("first_seen_at"), "singapore-tracker", terms=terms,
                       category=x.get("category"))


def mycareersfuture(client, pages=3):
    """MyCareersFuture: the Singapore government's job portal. Tech internships only."""
    for page in range(pages):
        r = client.get("https://api.mycareersfuture.gov.sg/v2/jobs",
                       params={"search": "intern", "limit": 100, "page": page, "sortBy": "new_posting_date"}).json()
        for x in r.get("results", []):
            title = x.get("title", "")
            kinds = " ".join(e.get("employmentType", "") for e in x.get("employmentTypes") or []).lower()
            cats = " ".join(c.get("category", "") for c in x.get("categories") or [])
            tech = re.search(r"information technology|engineering|sciences|research", cats, re.I) or _category(title)
            if (INTERN.search(title) or "intern" in kinds) and tech:
                meta = x.get("metadata") or {}
                yield _job("mcf", (x.get("postedCompany") or {}).get("name", "").title(), title,
                           meta.get("jobDetailsUrl"), ["Singapore"], meta.get("newPostingDate"), "mycareersfuture",
                           jd=_text(x.get("description", ""))[:8000])
        if len(r.get("results", [])) < 100:
            break


def applyguy(client):
    data = client.get(RAW + "ApplyGuy/2027-Internships/main/data/internships.json", timeout=60).json()
    for x in data.get("jobs", []):
        url = x.get("listingUrl") or x.get("url")
        yield _job("ag", x.get("company"), x.get("title"), url, [x.get("location")], x.get("posted"), "applyguy",
                   terms=_terms(x.get("title"), x.get("season")), category=x.get("category"))


# ---------------------------------------------------------------- job board APIs
def arbeitnow(client, pages=5):
    """arbeitnow.com: free public API, mostly Germany and the rest of Europe."""
    url = "https://www.arbeitnow.com/api/job-board-api"
    for _ in range(pages):
        r = client.get(url).json()
        for x in r.get("data", []):
            is_intern = INTERN.search(x.get("title", "")) or "internship" in " ".join(x.get("job_types") or []).lower()
            if is_intern and _category(x.get("title")):  # general job board: tech-looking titles only
                locs = _in_europe([x.get("location")] + (["Remote (Europe)"] if x.get("remote") else []))
                yield _job("an", x.get("company_name"), x.get("title"), x.get("url"), locs, x.get("created_at"),
                           "arbeitnow", jd=_text(x.get("description", ""))[:8000])
        url = (r.get("links") or {}).get("next")
        if not url:
            break


def hn_hiring(client):
    """Intern posts in this month's Hacker News "Ask HN: Who is hiring?" thread."""
    hits = client.get("https://hn.algolia.com/api/v1/search_by_date",
                      params={"tags": "story,author_whoishiring", "query": "who is hiring", "hitsPerPage": 5}).json()
    story = next((h for h in hits.get("hits", []) if h["title"].lower().startswith("ask hn: who is hiring")), None)
    if not story:
        return
    thread = client.get(f"https://hn.algolia.com/api/v1/items/{story['objectID']}", timeout=60).json()
    for c in thread.get("children", []):
        raw = c.get("text") or ""
        body = _text(raw)
        if not body or not INTERN.search(body):
            continue
        first = _text(re.split(r"<p>", raw, maxsplit=1)[0])[:300]
        parts = [p.strip() for p in first.split("|")]
        role = next((p for p in parts[1:] if INTERN.search(p)), "Internship (see HN post)")
        yield _job("hn", parts[0][:80], role, f"https://news.ycombinator.com/item?id={c['id']}", [" | ".join(parts[1:])],
                   c.get("created_at_i"), "hn-hiring", jd=body[:8000])


ADZUNA_COUNTRY = {"gb": "United Kingdom", "de": "Germany", "nl": "Netherlands", "fr": "France", "ie": "Ireland",
                  "ch": "Switzerland", "at": "Austria", "be": "Belgium", "es": "Spain", "it": "Italy", "pl": "Poland",
                  "ca": "Canada", "us": "United States", "sg": "Singapore", "in": "India", "br": "Brazil",
                  "mx": "Mexico"}


def adzuna(client, country_codes):
    """Adzuna: large aggregator with a free API key (developer.adzuna.com)."""
    app_id, key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and key):
        return
    for cc in country_codes:
        r = client.get(f"https://api.adzuna.com/v1/api/jobs/{cc}/search/1",
                       params={"app_id": app_id, "app_key": key, "results_per_page": 50, "max_days_old": 21,
                               "what_or": "intern internship coop co-op placement werkstudent praktikum estagio pasantia practicante",
                               "content-type": "application/json"})
        r.raise_for_status()
        for x in r.json().get("results", []):
            title = _text(x.get("title", ""))
            if INTERN.search(title) and _category(title):  # general job board: tech-looking titles only
                loc = x.get("location") or {}
                locs = [loc.get("display_name"), ADZUNA_COUNTRY.get(cc, cc)]
                yield _job("az", (x.get("company") or {}).get("display_name"), title, x.get("redirect_url"), locs,
                           x.get("created"), f"adzuna-{cc}", jd=_text(x.get("description", "")))


# ---------------------------------------------------------------- more company job boards
def workday(client, entries, max_pages=10):
    """Workday career sites, e.g. "nvidia.wd5/NVIDIAExternalCareerSite" (from the career site URL)."""
    for entry in entries:
        host_part, site = entry.split("/", 1)
        host = f"{host_part}.myworkdayjobs.com"
        tenant = host_part.split(".")[0]
        for page in range(max_pages):
            r = client.post(f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                            json={"appliedFacets": {}, "limit": 20, "offset": page * 20, "searchText": "intern"})
            jobs = r.json().get("jobPostings") or []
            for j in jobs:
                if not INTERN.search(j.get("title", "")):
                    continue
                loc = j.get("locationsText", "")
                if re.match(r"\d+ Locations", loc):  # use the primary location from the path instead
                    loc = j.get("externalPath", "").split("/")[2].replace("-", " ")
                yield _job("wd", tenant, j["title"], f"https://{host}/en-US/{site}{j['externalPath']}", [loc],
                           j.get("postedOn"), "workday")
            if len(jobs) < 20:
                break


def smartrecruiters(client, ids, max_pages=10):
    for cid in ids:
        for page in range(max_pages):
            r = client.get(f"https://api.smartrecruiters.com/v1/companies/{cid}/postings",
                           params={"limit": 100, "offset": page * 100}).json()
            for j in r.get("content", []):
                if INTERN.search(j.get("name", "")) or (j.get("experienceLevel") or {}).get("id") == "internship":
                    loc = j.get("location") or {}
                    yield _job("sr", (j.get("company") or {}).get("name", cid), j["name"],
                               f"https://jobs.smartrecruiters.com/{cid}/{j['id']}",
                               [loc.get("fullLocation"), _region(loc.get("country"))], j.get("releasedDate"),
                               "smartrecruiters")
            if (page + 1) * 100 >= r.get("totalFound", 0):
                break


def workable(client, slugs):
    for slug in slugs:
        r = client.get(f"https://apply.workable.com/api/v1/widget/accounts/{slug}").json()
        for j in r.get("jobs", []):
            if INTERN.search(j.get("title", "")) or "intern" in (j.get("employment_type") or "").lower():
                locs = [", ".join(x for x in (l.get("city"), l.get("country")) if x) for l in j.get("locations") or []]
                locs += [_region(l.get("countryCode")) for l in j.get("locations") or []]
                yield _job("wk", r.get("name", slug), j["title"], j["url"], locs or [j.get("country")],
                           j.get("published_on"), "workable")


def recruitee(client, slugs):
    """Recruitee boards (common in the Netherlands and the rest of Europe)."""
    for slug in slugs:
        for j in client.get(f"https://{slug}.recruitee.com/api/offers/").json().get("offers", []):
            if INTERN.search(j.get("title", "")) or "intern" in (j.get("employment_type_code") or ""):
                yield _job("rc", j.get("company_name") or slug, j["title"], j["careers_url"],
                           [j.get("location"), j.get("country")], j.get("published_at"), "recruitee")


def personio(client, slugs):
    """Personio boards (common in Germany and Austria)."""
    for slug in slugs:
        root = ET.fromstring(client.get(f"https://{slug}.jobs.personio.de/xml").content)
        for p in root.iter("position"):
            name = p.findtext("name") or ""
            kind = f"{p.findtext('employmentType') or ''} {p.findtext('seniority') or ''}".lower()
            if INTERN.search(name) or re.search(r"intern|trainee|working_student|student", kind):
                offices = [o.text for o in p.iter("office")]
                yield _job("ps", p.findtext("subcompany") or slug, name,
                           f"https://{slug}.jobs.personio.de/job/{p.findtext('id')}", _in_europe(offices),
                           p.findtext("createdAt"), "personio")


# ---------------------------------------------------------------- registry
def enabled(client, t):
    """(name, generator) for every source switched on in targets.yaml, best-quality lists first
    (when two sources list the same posting, the first one wins)."""
    on = t.get("sources") or {}
    out = []

    def add(key, name, gen_fn):
        if on.get(key, False):
            out.append((name, gen_fn()))

    add("vansh", "vanshb03 list", lambda: simplify_style(client, "vanshb03/Summer2027-Internships/dev/.github/scripts/listings.json", "vanshb03", "vb"))
    add("canada_negarprh", "Canadian Tech Internships (negarprh)", lambda: markdown_tables(client, "negarprh/Canadian-Tech-Internships-2027/main/README.md", "negarprh", "np"))
    add("speedyapply", "speedyapply (US)", lambda: markdown_tables(client, "speedyapply/2027-SWE-College-Jobs/main/README.md", "speedyapply", "sa"))
    add("speedyapply", "speedyapply (international)", lambda: markdown_tables(client, "speedyapply/2027-SWE-College-Jobs/main/INTERN_INTL.md", "speedyapply-intl", "si"))
    add("speedyapply_ai", "speedyapply AI/ML (US)", lambda: markdown_tables(client, "speedyapply/2027-AI-College-Jobs/main/README.md", "speedyapply-ai", "sai", interns_only=True))
    add("speedyapply_ai", "speedyapply AI/ML (international)", lambda: markdown_tables(client, "speedyapply/2027-AI-College-Jobs/main/INTERN_INTL.md", "speedyapply-ai-intl", "saii", interns_only=True))
    add("canada_bobwillrule", "Canadian Internship List (Bobwillrule)", lambda: canada_bobwillrule(client))
    add("europe_bigtech", "Europe big-tech tracker (Emjumaev)", lambda: europe_bigtech(client))
    add("global_daily", "New Grad & Internships (jordan-belfort-ai)", lambda: global_daily(client))
    add("dreamwork_intl", "dreamworkhq international", lambda: dreamwork_international(client))
    add("singapore_tracker", "Singapore internship tracker", lambda: singapore_tracker(client))
    add("mycareersfuture", "MyCareersFuture (Singapore)", lambda: mycareersfuture(client))
    add("europe_simonesiega", "European Tech Opportunities (simonesiega)", lambda: markdown_tables(client, "simonesiega/european-tech-opportunities-2027/main/README.md", "simonesiega", "ss", interns_only=True))
    add("applyguy", "ApplyGuy list", lambda: applyguy(client))
    add("arbeitnow", "Arbeitnow", lambda: arbeitnow(client))
    add("hn_hiring", "HN Who is hiring", lambda: hn_hiring(client))
    if on.get("adzuna"):
        out.append(("Adzuna", adzuna(client, on["adzuna"])))
    return out


def boards(client, watch):
    """The extra job-board types under targets.yaml -> watch_companies."""
    out = []
    for key, fn in (("workday", workday), ("smartrecruiters", smartrecruiters), ("workable", workable),
                    ("recruitee", recruitee), ("personio", personio)):
        if watch.get(key):
            out.append((f"{key} boards", fn(client, watch[key])))
    return out
