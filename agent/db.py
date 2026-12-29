import contextlib
import json
import sqlite3
import time

from .config import DATA

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, company TEXT, title TEXT, url TEXT, ats TEXT,
  locations TEXT, terms TEXT, category TEXT, posted INTEGER, source TEXT,
  score REAL DEFAULT 0, reasons TEXT, jd TEXT,
  status TEXT DEFAULT 'new',   -- new|queued|filtered|in_progress|ready|needs_you|applied|failed|skipped|removed
  note TEXT, created INTEGER, updated INTEGER
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, started INTEGER, finished INTEGER,
  mode TEXT, status TEXT, plan TEXT, resume TEXT, screenshot TEXT, notes TEXT, confirmed INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, label TEXT, field_type TEXT,
  options TEXT, answer TEXT, status TEXT DEFAULT 'open', created INTEGER
);
-- Every question seen on a form, grouped by normalised label: what kind of question it is,
-- how often it shows up, and how the agent answers it (rule / fixed / saved / model / ask).
CREATE TABLE IF NOT EXISTS question_catalog (
  key TEXT PRIMARY KEY, label TEXT, field_type TEXT, options TEXT, seen INTEGER DEFAULT 0,
  required INTEGER DEFAULT 0, companies TEXT, handled_by TEXT, sample_answer TEXT,
  first_seen INTEGER, last_seen INTEGER
);
CREATE TABLE IF NOT EXISTS answer_bank (
  key TEXT PRIMARY KEY, label TEXT, answer TEXT, updated INTEGER
);
-- Answers that only hold for one job ("Why us?", "If other, please specify"), written by Claude
-- or by you for that job's form. Checked before the answer bank.
CREATE TABLE IF NOT EXISTS job_answers (
  job_id TEXT, key TEXT, label TEXT, answer TEXT, updated INTEGER, PRIMARY KEY (job_id, key)
);
-- Sites the agent has an account on. Passwords are NOT here: they live in the macOS Keychain
-- (service "coop-agent", account = host). state: new | active | exists | failed
CREATE TABLE IF NOT EXISTS accounts (
  host TEXT PRIMARY KEY, email TEXT, state TEXT, note TEXT, created INTEGER, updated INTEGER
);
-- A value seen on forms of one hiring system (scope = "workday", or a host for company-built
-- sites). It becomes a rule once two different jobs agreed on it. See agent/learn.py.
CREATE TABLE IF NOT EXISTS learned (
  scope TEXT, key TEXT, label TEXT, value TEXT, jobs TEXT, updated INTEGER, PRIMARY KEY (scope, key)
);
-- What the rules couldn't do on a page, for the nightly fixer: written by Claude's look (source
-- 'claude') or, when no look was left, from the page as it was (source 'rules'). Kept whatever
-- happens to the job afterwards, including when you finish the form yourself.
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, company TEXT, ats TEXT, url TEXT, page_title TEXT,
  source TEXT, summary TEXT, detail TEXT, screenshot TEXT, created INTEGER, fixed INTEGER DEFAULT 0
);
-- Tabs waiting for you (Ready to submit / Needs you), so they can be put back after Chrome restarts.
-- Emails already read for rejections (agent/outcomes.py), so each is read once.
CREATE TABLE IF NOT EXISTS mail_seen (
  id TEXT PRIMARY KEY, at INTEGER, job_id TEXT, subject TEXT
);
CREATE TABLE IF NOT EXISTS tabs (
  job_id TEXT PRIMARY KEY, kind TEXT, note TEXT, url TEXT, since INTEGER, updated INTEGER, open INTEGER DEFAULT 1
);
"""

# Columns added after the first release: (table, column, type)
_COLUMNS = [
    ("applications", "trace", "TEXT"),             # what the navigator saw and did (read by the nightly fixer)
    ("answer_bank", "source", "TEXT DEFAULT 'you'"),  # you | claude
    ("question_catalog", "claude_at", "INTEGER"),  # when Claude last tried to answer it
    ("question_catalog", "claude_note", "TEXT"),   # Claude's verdict, e.g. why it needs you
    ("questions", "claude_at", "INTEGER"),
    ("questions", "claude_note", "TEXT"),
    ("jobs", "priority", "INTEGER DEFAULT 0"),      # 1 = you added it: goes before everything else
    ("jobs", "deadline", "INTEGER"),                # application deadline (WaterlooWorks postings have one)
    ("jobs", "level", "TEXT"),                      # WaterlooWorks: Junior / Intermediate / Senior
    ("jobs", "resume_url", "TEXT"),                 # the page the form was on when its tab was closed ("Open" goes back there)
    ("jobs", "looks", "INTEGER DEFAULT 0"),         # Claude looks used on this job so far (capped by claude.looks)
    ("mail_seen", "kind", "TEXT"),                  # rejection | other (a rejection with no job_id matched no job in History)
    ("mail_seen", "sender", "TEXT"),
    ("jobs", "outcome", "TEXT"),                    # after applying: rejected / ghosted / interviewed / offer ... (agent/outcomes.py)
    ("jobs", "outcome_at", "INTEGER"),
    ("jobs", "outcome_by", "TEXT"),                 # you | email
    ("jobs", "outcome_note", "TEXT"),               # the email's subject, when it came from Gmail
]


_migrated = set()      # database files already brought up to date in this process


@contextlib.contextmanager
def conn():
    """`with db.conn() as c:` commits (rolls back on an error) and then closes the connection. sqlite3's own
    `with` never closes: during a scrape those piled up until every request failed with "Too many open files"."""
    c = _open()
    try:
        with c:
            yield c
    finally:
        c.close()


def _open():
    path = DATA / "agent.db"
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")   # readers and the background loop no longer block writes
    c.executescript(SCHEMA)
    if path not in _migrated:
        for table, col, kind in _COLUMNS:
            if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")
        for needle, name in (("oraclecloud", "oracle"), ("eightfold", "eightfold"), ("taleo", "taleo"), ("successfactors", "successfactors"),
                             ("paylocity", "paylocity"), ("jobvite", "jobvite"), ("rippling", "rippling")):
            c.execute("UPDATE jobs SET ats=? WHERE ats='other' AND url LIKE ?", (name, f"%{needle}%"))   # hiring systems named after the first release
        # Jobs you marked "I applied" before those clicks were recorded: dated by when you clicked
        c.execute("INSERT INTO applications(job_id,started,finished,mode,status) SELECT id, updated, updated, 'yourself', 'applied' FROM jobs j "
                  "WHERE status='applied' AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id=j.id)")
        _migrated.add(path)
    return c


def now():
    return int(time.time())


def row(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("locations", "terms", "options", "plan", "trace"):
        if k in d and isinstance(d[k], str) and d[k][:1] in "[{":
            d[k] = json.loads(d[k])
    return d


def get_job(job_id):
    with conn() as c:
        return row(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def set_job(job_id, **fields):
    fields["updated"] = now()
    keys = ", ".join(f"{k}=?" for k in fields)
    with conn() as c:
        c.execute(f"UPDATE jobs SET {keys} WHERE id=?", (*fields.values(), job_id))


def remove_jobs(ids):
    """Delete jobs and everything kept about them (attempts, questions, answers for that job,
    waiting tabs, screenshots, tailored résumé, cover letter). The job row stays as a 'removed'
    marker so the scraper never brings it back; it's hidden everywhere."""
    import shutil
    ids = [i for i in ids if i and "/" not in i and ".." not in i]
    with conn() as c:
        for jid in ids:
            for r in c.execute("SELECT screenshot FROM applications WHERE job_id=?", (jid,)).fetchall():
                if r["screenshot"]:
                    (DATA / "screenshots" / r["screenshot"]).unlink(missing_ok=True)
            for table in ("applications", "questions", "job_answers", "tabs"):
                c.execute(f"DELETE FROM {table} WHERE job_id=?", (jid,))
            c.execute("UPDATE jobs SET status='removed', priority=0, jd=NULL, note='deleted by you', updated=? WHERE id=?", (now(), jid))
    for jid in ids:
        shutil.rmtree(DATA / "resumes" / jid, ignore_errors=True)
        (DATA / "letters" / f"{jid}.json").unlink(missing_ok=True)
    return len(ids)


def norm_key(label):
    import re
    s = re.sub(r"[^a-z0-9 ]+", " ", (label or "").lower())
    return re.sub(r"\s+", " ", s).strip()[:200]


def bank_get(label):
    with conn() as c:
        r = c.execute("SELECT answer FROM answer_bank WHERE key=?", (norm_key(label),)).fetchone()
        return r["answer"] if r else None


def bank_source(label):
    with conn() as c:
        r = c.execute("SELECT source FROM answer_bank WHERE key=?", (norm_key(label),)).fetchone()
        return (r["source"] or "you") if r else None


def bank_put(label, answer, source="you"):
    with conn() as c:
        c.execute(
            "INSERT INTO answer_bank(key,label,answer,updated,source) VALUES(?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET answer=excluded.answer, updated=excluded.updated, source=excluded.source",
            (norm_key(label), label, answer, now(), source),
        )


def job_answer_get(job_id, label):
    if not job_id:
        return None
    with conn() as c:
        r = c.execute("SELECT answer FROM job_answers WHERE job_id=? AND key=?", (job_id, norm_key(label))).fetchone()
        return r["answer"] if r else None


def job_answer_put(job_id, label, answer):
    with conn() as c:
        c.execute("INSERT INTO job_answers(job_id,key,label,answer,updated) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(job_id,key) DO UPDATE SET answer=excluded.answer, updated=excluded.updated",
                  (job_id, norm_key(label), label, answer, now()))


def catalog_record(label, field_type, options, required, company, handled_by, answer):
    """Count one sighting of a form question in the catalog."""
    import json as _j
    key = norm_key(label)
    if not key:
        return
    with conn() as c:
        r = c.execute("SELECT companies, seen FROM question_catalog WHERE key=?", (key,)).fetchone()
        if r:
            cos = _j.loads(r["companies"] or "[]")
            if company and company not in cos:
                cos = (cos + [company])[-25:]
            c.execute("UPDATE question_catalog SET seen=seen+1, required=MAX(required,?), companies=?, handled_by=?, "
                      "sample_answer=COALESCE(?, sample_answer), last_seen=?, options=CASE WHEN ?<>'[]' THEN ? ELSE options END WHERE key=?",
                      (int(bool(required)), _j.dumps(cos), handled_by, answer, now(), _j.dumps(options or []), _j.dumps((options or [])[:300]), key))
        else:
            c.execute("INSERT INTO question_catalog(key,label,field_type,options,seen,required,companies,handled_by,sample_answer,first_seen,last_seen) "
                      "VALUES(?,?,?,?,1,?,?,?,?,?,?)",
                      (key, label[:300], field_type, _j.dumps((options or [])[:300]), int(bool(required)), _j.dumps([company] if company else []),
                       handled_by, answer, now(), now()))


def close_stale_questions():
    """Open questions on jobs that have moved on (applied, skipped, filtered, back in the queue) are closed:
    a job that's tried again asks them again if they're still unanswered."""
    with conn() as c:
        return c.execute("UPDATE questions SET status='closed' WHERE status='open' AND job_id IN "
                         "(SELECT id FROM jobs WHERE status NOT IN ('needs_you','in_progress','ready','failed'))").rowcount
