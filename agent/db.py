import json
import sqlite3
import time

from .config import DATA

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, company TEXT, title TEXT, url TEXT, ats TEXT,
  locations TEXT, terms TEXT, category TEXT, posted INTEGER, source TEXT,
  score REAL DEFAULT 0, reasons TEXT, jd TEXT,
  status TEXT DEFAULT 'new',   -- new|queued|filtered|in_progress|ready|needs_you|applied|failed|skipped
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
"""


_migrated = False


def conn():
    global _migrated
    c = sqlite3.connect(DATA / "agent.db", timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    if not _migrated:
        # trace: what the navigator saw and did on each turn (read by the nightly fixer)
        cols = {r[1] for r in c.execute("PRAGMA table_info(applications)")}
        if "trace" not in cols:
            c.execute("ALTER TABLE applications ADD COLUMN trace TEXT")
        _migrated = True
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


def norm_key(label):
    import re
    s = re.sub(r"[^a-z0-9 ]+", " ", (label or "").lower())
    return re.sub(r"\s+", " ", s).strip()[:200]


def bank_get(label):
    with conn() as c:
        r = c.execute("SELECT answer FROM answer_bank WHERE key=?", (norm_key(label),)).fetchone()
        return r["answer"] if r else None


def bank_put(label, answer):
    with conn() as c:
        c.execute(
            "INSERT INTO answer_bank(key,label,answer,updated) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET answer=excluded.answer, updated=excluded.updated",
            (norm_key(label), label, answer, now()),
        )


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
