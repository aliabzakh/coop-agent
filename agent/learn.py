"""Remember what forms ended up holding, so the same thing is never worked out (or paid for) twice.

The extension reports each page's final field values before it leaves the page. Two things are
kept, both only in the local database:

  * per job: every value the rules did not produce themselves (Claude's picks, written answers,
    what you typed). When that job's form is opened again it is refilled from here, with no
    Claude call.
  * per hiring system: a short or multiple-choice value that turned up the same on two
    different jobs becomes a rule for that system ("learned from earlier forms"). One sighting
    is never enough, long text never qualifies, and demographic, consent and sensitive fields
    are left to your profile.
"""
import json
import re

from . import db

SENSITIVE = re.compile(r"password|passcode|\bssn\b|social (security|insurance)|\bsin\b|passport|driver|licen[sc]e (number|no)|bank|credit card|"
                       r"date of birth|birth ?date|\bdob\b|security (question|answer)", re.I)
# Left to the profile's own choices and the consent setting, never learned from a form.
PROFILE_ONLY = re.compile(r"gender|\bsex\b|race|ethnic|hispanic|latin[oax]|veteran|disabilit|transgender|sexual orientation|lgbt|pronoun|"
                          r"agree|consent|terms|privacy|acknowledge|certif|sms|newsletter|marketing|talent (community|network)|job alerts", re.I)
RULE_SOURCES = ("profile", "fixed answer", "your work history", "your education", "your saved answer", "Claude's saved answer",
                "answer for this job", "learned from earlier forms")
OPTION_TYPES = ("select", "radio", "listbox", "combobox", "prompt", "buttons")
NEEDED = 2          # different jobs that must agree before a value becomes a rule


def scope_of(job, host=""):
    """Learned values hold per hiring system; on company-built sites, per site."""
    ats = (job or {}).get("ats") or "other"
    if ats not in ("other", "manual"):
        return ats
    from .vault import host_of
    return host_of(host or (job or {}).get("url") or "") or "other"


def _by_rules(f):
    return bool(f.get("same")) and any((f.get("planned") or "").startswith(s) for s in RULE_SOURCES)


def record(job, host, fields):
    """One page's final values. Returns counts, for the log."""
    from .history import _kind
    kept = learned = 0
    scope = scope_of(job, host)
    for f in fields:
        label, value, kind = (f.get("label") or "").strip(), str(f.get("value") or "").strip(), f.get("type") or "text"
        if not label or not value or kind == "file" or SENSITIVE.search(label) or _by_rules(f):
            continue
        if _kind(f) or (kind == "checkbox" and "; " in value):
            continue                    # jobs and schools come from the profile; several ticks aren't one answer
        db.job_answer_put(job["id"], label, value[:4000])
        kept += 1
        if kind == "checkbox" or PROFILE_ONLY.search(label) or len(value) > 60 or "\n" in value or (kind not in OPTION_TYPES and kind != "text"):
            continue
        key = db.norm_key(label)
        with db.conn() as c:
            r = c.execute("SELECT value, jobs FROM learned WHERE scope=? AND key=?", (scope, key)).fetchone()
            jobs = json.loads(r["jobs"]) if r and db.norm_key(r["value"]) == db.norm_key(value) else []
            if job["id"] not in jobs:
                jobs.append(job["id"])
            c.execute("INSERT INTO learned(scope,key,label,value,jobs,updated) VALUES(?,?,?,?,?,?) "
                      "ON CONFLICT(scope,key) DO UPDATE SET value=excluded.value, jobs=excluded.jobs, label=excluded.label, updated=excluded.updated",
                      (scope, key, label[:300], value, json.dumps(jobs[-10:]), db.now()))
            learned += len(jobs) >= NEEDED
    return {"kept_for_job": kept, "rules": learned}


def get(job, label):
    """A value seen on enough earlier forms of this hiring system, or None."""
    with db.conn() as c:
        r = c.execute("SELECT value, jobs FROM learned WHERE scope=? AND key=?", (scope_of(job), db.norm_key(label))).fetchone()
    if not r or PROFILE_ONLY.search(label) or SENSITIVE.search(label):
        return None
    return r["value"] if len(json.loads(r["jobs"])) >= NEEDED else None


def forget(key):
    with db.conn() as c:
        c.execute("DELETE FROM learned WHERE key=?", (key,))
