"""What happened after you applied: rejected, ghosted, interviews, offers.

Each applied job can carry an outcome (jobs.outcome). You set it in History; rejections are also
read from Gmail (read-only) and matched to the job by company and, when the company has several,
by title. The Funnel tab draws them.
"""
import re
import time

from . import db

# outcome -> label. "" (none) means no reply yet.
OUTCOMES = {
    "rejected": "Rejected",
    "ghosted": "Ghosted",
    "online_assessment": "Online Assessment",
    "interview_offered": "Interview offered",
    "declined_interview": "I declined to interview",
    "interviewed": "Interviewed",
    "rejected_after_interview": "Rejected after interview",
    "ghosted_after_interview": "Ghosted after interview",
    "offer": "Offer",
    "offer_declined": "I declined the offer",
    "accepted": "Accepted",
}

# A rejection email moves a job only forward from these outcomes; anything else you set stays.
_ON_REJECTION = {"": "rejected", "ghosted": "rejected", "online_assessment": "rejected", "interview_offered": "rejected",
                 "interviewed": "rejected_after_interview", "ghosted_after_interview": "rejected_after_interview"}


def set_outcome(job_id, outcome, by="you", note=""):
    if outcome and outcome not in OUTCOMES:
        raise ValueError(outcome)
    db.set_job(job_id, outcome=outcome or None, outcome_at=db.now() if outcome else None,
               outcome_by=by if outcome else None, outcome_note=note or None)


# ---------------------------------------------------------------- reading rejections from Gmail
REJECT = re.compile(
    r"not (?:to |be )?(?:mov(?:e|ing) forward|progress(?:ing)?)\b"
    r"|(?:mov(?:e|ing)|go(?:ing)?) forward with (?:some |several |a few )?(?:other|another|candidates|applicants)"
    r"|(?:considering|selected|chosen|identified) (?:some |several )?other (?:candidates|applicants)|other applicants whose"
    r"|(?:decided|chosen|elected) to (?:pursue|proceed with|move ahead with|go with) (?:other|another)"
    r"|pursu(?:e|ing) other candidates|other candidates whose"
    r"|(?:have|has) not been selected|were not selected|not been successful|was unsuccessful|been unsuccessful"
    r"|regret to inform|no longer (?:under|being) consider|unable to offer you|not (?:able|in a position) to offer you"
    r"|position has (?:now )?been filled|role has (?:now )?been filled|(?:position|role) is no longer available"
    r"|not (?:be )?(?:extending|offering) (?:you )?an? (?:offer|interview)|won['’]?t be (?:moving|proceeding|advancing|progressing)"
    r"|not (?:be )?advanc(?:e|ing) (?:you|your)|not be considered further|(?:did|has) not work(?:ed)? out"
    r"|unfortunately[^.]{0,160}?(?:\bnot\b|n['’]t\b|\bunable\b|other candidates|another candidate)"
    r"|will not be proceeding|decided not to proceed|not a (?:fit|match) (?:for this role )?at this time",
    re.I)
# Words that make a rejection-sounding email something else (a code, a newsletter, a job alert).
NOT_REJECT = re.compile(r"verification code|security code|verify your (?:email|account)|job alert|jobs? (?:you may|for you|matching)|unsubscribe from job alerts|newsletter"
                        r"|incomplete application|complete your application|finish your application", re.I)
QUERY = ('-in:sent -in:chats (unfortunately OR "not be advancing" OR "not work out" OR "won\'t be proceeding" OR "not to move forward" OR "not be moving forward" OR "not moving forward" OR "move forward with other" '
         'OR "moving forward with other" OR "other candidates" OR "not been selected" OR "not selected" OR "regret to inform" '
         'OR "been filled" OR "unsuccessful" OR "no longer under consideration" OR "unable to offer" OR "not to proceed" '
         'OR "not be proceeding" OR "pursue other" OR "proceed with other" OR "decided to move forward" OR "decision to move forward" '
         'OR "other applicants" OR "considering other")')
_SUFFIX = re.compile(r"[,.]?\s+(inc|llc|ltd|limited|corp(oration)?|co|company|technologies|technology|labs?|group|holdings|plc|gmbh|ulc|lp)\.?$", re.I)
_STOPWORDS = {"intern", "internship", "co", "op", "coop", "summer", "fall", "winter", "spring", "2026", "2027", "student",
              "the", "and", "of", "for", "a", "to", "in", "term", "month", "months", "4", "8", "12", "16"}


def company_names(company):
    """Spellings of a company an email may use: 'Acme Robotics, Inc.' -> ['acme robotics', 'acme']."""
    base = re.sub(r"\(.*?\)", "", company or "").strip()
    while True:
        nxt = _SUFFIX.sub("", base).strip()
        if nxt == base:
            break
        base = nxt
    out = [base.lower()]
    first = base.split()[0].lower() if base.split() else ""
    if len(base.split()) > 1 and len(first) >= 5:      # "Tesla Motors" -> "tesla" (matched in the sender or subject only)
        out.append(first)
    return [n for n in out if n]


def _has(name, text):
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text))


def _words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in _STOPWORDS and len(w) > 1}


def match_job(sender, subject, body, jobs):
    """The applied job a rejection email is about, or None. jobs: dicts with id, company, title, applied."""
    head = f"{sender} {subject}".lower()
    text = f"{head} {body}".lower()
    hits = []
    for j in jobs:
        names = company_names(j["company"])
        if any(_has(n, head) for n in names if len(n) >= 3):
            hits.append((2, j))       # the sender or the subject names the company
        elif (len(names[0]) >= 6 or " " in names[0]) and _has(names[0], text):
            hits.append((1, j))       # only the body does: the full name, and not a short everyday word
    if not hits:
        return None
    best = max(h[0] for h in hits)
    cands = [j for s, j in hits if s == best]
    if len(cands) > 1:     # several jobs at that company: the one whose title the email names best
        # on a tie, a job the email can still move (not already rejected), then the oldest application
        scored = sorted(((len(_words(j["title"]) & _words(text)) / max(1, len(_words(j["title"]))), j) for j in cands),
                        key=lambda x: (-x[0], x[1].get("outcome", "") not in _ON_REJECTION, x[1]["applied"] or 0))
        cands = [scored[0][1]]
    return cands[0]


def _applied_jobs(c):
    return [dict(r) for r in c.execute(
        "SELECT j.id, j.company, j.title, COALESCE(j.outcome,'') outcome, "
        "(SELECT MIN(finished) FROM applications a WHERE a.job_id=j.id AND a.status='applied') applied "
        "FROM jobs j WHERE j.status='applied'")]


def scan(days=None, limit=600, redo=False):
    """Read rejection emails since your first application and mark the jobs they're about.
    Each email is read once (mail_seen). Returns what it found."""
    from . import gmail_codes
    svc = gmail_codes._service()
    if not svc:
        return {"ok": False, "error": "Gmail isn't connected: run `python -m agent gmail-auth`."}
    with db.conn() as c:
        jobs = _applied_jobs(c)
        seen = set() if redo else {r[0] for r in c.execute("SELECT id FROM mail_seen")}
    if not jobs:
        return {"ok": True, "checked": 0, "marked": []}
    first = min((j["applied"] for j in jobs if j["applied"]), default=db.now() - 90 * 86400)
    days = days or max(1, min(365, int((time.time() - first) // 86400) + 2))
    ids, token = [], None
    while len(ids) < limit:
        res = svc.users().messages().list(userId="me", q=f"newer_than:{days}d {QUERY}", maxResults=100, pageToken=token).execute()
        ids += [m["id"] for m in res.get("messages", [])]
        token = res.get("nextPageToken")
        if not token:
            break
    marked, checked = [], 0
    for mid in ids:
        if mid in seen:
            continue
        checked += 1
        msg = svc.users().messages().get(userId="me", id=mid, format="full").execute()
        h = {x["name"].lower(): x["value"] for x in msg["payload"].get("headers", [])}
        sender, subject, at = h.get("from", ""), h.get("subject", ""), int(msg["internalDate"]) // 1000
        body = re.sub(r"\s+", " ", gmail_codes._text(msg["payload"]))[:20000]
        job = None
        is_rej = bool(REJECT.search(f"{subject} {body}") and not NOT_REJECT.search(f"{subject} {body[:3000]}"))
        if is_rej:
            # only jobs you'd applied to by then
            job = match_job(sender, subject, body, [j for j in jobs if (j["applied"] or 0) <= at + 86400])
        with db.conn() as c:
            c.execute("INSERT OR REPLACE INTO mail_seen(id, at, job_id, subject, kind, sender) VALUES(?,?,?,?,?,?)",
                      (mid, at, job["id"] if job else None, subject[:300], "rejection" if is_rej else "other", sender[:200]))
        if job and job["outcome"] in _ON_REJECTION:     # already marked (by you or an earlier email): left as it is
            new = _ON_REJECTION[job["outcome"]]
            set_outcome(job["id"], new, by="email", note=subject[:300])
            job["outcome"] = new
            marked.append({"job_id": job["id"], "company": job["company"], "title": job["title"], "outcome": new, "subject": subject})
    return {"ok": True, "checked": checked, "marked": marked, "unmatched": unmatched()}


def unmatched(limit=50):
    """Rejection emails that matched no job in History (you applied outside the agent, or the
    email doesn't name the company the way the job does)."""
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT id, at, sender, subject FROM mail_seen WHERE kind='rejection' AND job_id IS NULL "
                                           "ORDER BY at DESC LIMIT ?", (limit,))]
