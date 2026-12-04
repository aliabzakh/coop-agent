"""Accounts on hiring sites: one generated password per site, kept in the macOS Keychain.

Most of the queue sits behind "create an account to apply" (every Workday employer has its own).
The extension asks this module for the credentials of the site it is on, types them itself, and
they go nowhere else:

  * passwords live only in your login Keychain (service "coop-agent", account = the site's host;
    look them up in Keychain Access). The database only remembers that an account exists.
  * they are never put in a prompt, a screenshot note, the plan, the trace or a log.
  * they are only handed out for the exact host the agent's own tab is on.
  * no account is ever made on a sign-in provider (Google, Microsoft, Apple, LinkedIn...), and by
    default only on known hiring systems (targets.yaml -> accounts).
"""
import re
import secrets
import shutil
import string
import subprocess

from . import db
from .config import profile, targets

SERVICE = "coop-agent"

# Hiring systems where "create an account" is just a step of applying.
KNOWN = ("myworkdayjobs.com", "myworkdaysite.com", "icims.com", "oraclecloud.com", "eightfold.ai", "smartrecruiters.com",
         "taleo.net", "successfactors.com", "successfactors.eu", "sapsf.com", "jobvite.com", "paylocity.com", "ultipro.com",
         "ukg.com", "dayforcehcm.com", "adp.com", "bamboohr.com", "avature.net", "brassring.com", "applytojob.com",
         "rippling.com", "yello.co", "tal.net", "csod.com", "applicantpro.com", "workable.com", "breezy.hr",
         "teamtailor.com", "pinpointhq.com", "phenompeople.com", "hirebridge.com", "silkroad.com", "jobs2web.com")
# Sign-in providers: an account here is your identity elsewhere, so the agent never makes or uses one.
NEVER = ("google.com", "gmail.com", "live.com", "microsoftonline.com", "microsoft.com", "apple.com", "icloud.com",
         "linkedin.com", "facebook.com", "github.com", "okta.com", "auth0.com", "amazon.com", "x.com", "twitter.com",
         "indeed.com", "glassdoor.com", "handshake.com", "joinhandshake.com")


def host_of(url_or_host):
    h = (url_or_host or "").strip().lower()
    h = re.sub(r"^[a-z]+://", "", h).split("/")[0].split("@")[-1].split(":")[0]
    return h.strip(".")


def _under(host, suffixes):
    return any(host == s or host.endswith("." + s) for s in suffixes)


def allowed(host):
    """(ok, reason). May the agent sign in / create an account on this host?"""
    cfg = targets().get("accounts") or {}
    if not cfg.get("create", True):
        return False, "accounts are switched off (targets.yaml -> accounts.create)"
    if not host or _under(host, NEVER):
        return False, "this is a sign-in provider (Google, Microsoft, LinkedIn...): that account is yours to use"
    if _under(host, KNOWN) or cfg.get("other_sites", False):
        return True, ""
    return False, "not a known hiring system (set accounts.other_sites: true in targets.yaml to allow it)"


def same_site(a, b):
    """Do two hosts belong to the same hiring site? (the form's host and a link in its email)"""
    a, b = host_of(a), host_of(b)
    if not a or not b:
        return False
    if a == b or a.endswith("." + b) or b.endswith("." + a):
        return True
    fam = next((s for s in KNOWN if _under(a, (s,))), None)
    tenant = a.split(".")[0]
    # the same hiring system, and the same employer on it (nvidia.wd5.myworkdayjobs.com ~ nvidia.wd5.myworkday.com)
    return bool(fam and (_under(b, (fam,)) or (fam.startswith("myworkday") and "myworkday" in b)) and b.split(".")[0] == tenant)


# ---------------------------------------------------------------- password
def new_password(length=18):
    """Meets the usual rules: upper, lower, digit, special, no character three times in a row."""
    specials = "!@#%*"
    while True:
        chars = ([secrets.choice(string.ascii_uppercase) for _ in range(3)] + [secrets.choice(string.ascii_lowercase) for _ in range(3)]
                 + [secrets.choice(string.digits) for _ in range(3)] + [secrets.choice(specials) for _ in range(2)]
                 + [secrets.choice(string.ascii_letters + string.digits) for _ in range(length - 11)])
        secrets.SystemRandom().shuffle(chars)
        pw = "".join(chars)
        if pw[0].isalpha() and not re.search(r"(.)\1\1", pw):
            return pw


# ---------------------------------------------------------------- keychain (never via the command line's arguments)
def _security(script):
    """Run commands through `security -i`, which reads them from stdin, so a password is never
    visible in the process list."""
    if not shutil.which("security"):
        raise RuntimeError("the macOS `security` tool isn't available, so passwords can't be stored safely")
    return subprocess.run(["security", "-i"], input=script, capture_output=True, text=True, timeout=20)


def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def keychain_get(host):
    r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", host, "-w"], capture_output=True, text=True, timeout=20)
    return r.stdout.rstrip("\n") if r.returncode == 0 and r.stdout.strip() else None


def keychain_set(host, password):
    r = _security(f"add-generic-password -U -s {_q(SERVICE)} -a {_q(host)} -l {_q('Co-op Agent: ' + host)} -w {_q(password)}\n")
    if keychain_get(host) != password:
        raise RuntimeError("couldn't save the password in the Keychain: " + (r.stderr or r.stdout).strip()[:200])


def keychain_delete(host):
    subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", host], capture_output=True, text=True, timeout=20)


# ---------------------------------------------------------------- accounts
def _row(host):
    with db.conn() as c:
        r = c.execute("SELECT * FROM accounts WHERE host=?", (host,)).fetchone()
        return dict(r) if r else None


def credentials(url_or_host):
    """Email + password for this site, making a new password the first time. Returns
    {"email", "password", "new", "state"} or {"blocked": reason}."""
    host = host_of(url_or_host)
    ok, why = allowed(host)
    if not ok:
        return {"blocked": why}
    row = _row(host)
    if row and row["state"] == "exists":
        return {"blocked": f"an account for {row['email']} already exists there with a password the agent doesn't know: sign in once, or reset it"}
    pw = keychain_get(host) if row else None
    if row and pw:
        return {"email": row["email"], "password": pw, "new": row["state"] == "new", "state": row["state"]}
    email = profile()["contact"]["email"]
    pw = new_password()
    keychain_set(host, pw)                     # saved before it's ever typed, so it can't be lost
    with db.conn() as c:
        c.execute("INSERT INTO accounts(host,email,state,note,created,updated) VALUES(?,?,'new','',?,?) "
                  "ON CONFLICT(host) DO UPDATE SET email=excluded.email, state='new', note='', updated=excluded.updated",
                  (host, email, db.now(), db.now()))
    return {"email": email, "password": pw, "new": True, "state": "new"}


def mark(url_or_host, state, note=""):
    """new -> active (signed in), exists (the site already has this email, with another password), failed."""
    host = host_of(url_or_host)
    if state not in ("new", "active", "exists", "failed", "queued", "skipped"):
        raise ValueError(state)
    with db.conn() as c:
        if not c.execute("SELECT 1 FROM accounts WHERE host=?", (host,)).fetchone():
            c.execute("INSERT INTO accounts(host,email,state,note,created,updated) VALUES(?,?,?,?,?,?)",
                      (host, profile()["contact"]["email"], state, note[:300], db.now(), db.now()))
        else:
            c.execute("UPDATE accounts SET state=?, note=?, updated=? WHERE host=?", (state, note[:300], db.now(), host))


def forget(url_or_host):
    host = host_of(url_or_host)
    keychain_delete(host)
    with db.conn() as c:
        c.execute("DELETE FROM accounts WHERE host=?", (host,))


def listing():
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT host,email,state,note,created,updated FROM accounts ORDER BY updated DESC")]


# ---------------------------------------------------------------- which jobs need an account first (for /apply)
# Hiring systems where applying needs an account with a password (Oracle and SmartRecruiters only email
# a code, Greenhouse / Lever / Ashby need nothing).
PASSWORD_SITES = ("myworkdayjobs.com", "myworkdaysite.com", "icims.com", "eightfold.ai", "taleo.net", "successfactors.com",
                  "successfactors.eu", "sapsf.com", "ultipro.com", "ukg.com", "ukg.net", "dayforcehcm.com", "brassring.com",
                  "avature.net", "csod.com", "tal.net")
# Where the extension's account step has been checked end to end (create, Gmail confirmation, sign in):
# /apply lets it make the account during the run. Elsewhere the account is made first, from the account queue.
AGENT_MAKES = ("myworkdayjobs.com", "myworkdaysite.com")


def account_need(url):
    """(need, host) for applying at this address:
      none   - no account needed
      active - the agent has a working account there
      agent  - one is needed and the extension makes it itself during /apply (Workday)
      queue  - one is needed and has to be made first (the account queue): a site where making it isn't
               checked yet, or one where it went wrong (the email already has an account with another
               password, or creating / signing in failed)"""
    host = host_of(url)
    if not _under(host, PASSWORD_SITES):
        return "none", host
    row = _row(host)
    state = (row or {}).get("state")
    if state in ("active", "ready"):
        return "active", host
    if state in ("exists", "failed", "skipped"):
        return "queue", host
    if _under(host, AGENT_MAKES) and allowed(host)[0]:
        return ("agent" if state in (None, "new") else "queue"), host
    return "queue", host


def queue_add(url, note=""):
    """Put a site in the account queue (it stays until the account works or you skip it)."""
    host = host_of(url)
    with db.conn() as c:
        r = c.execute("SELECT state FROM accounts WHERE host=?", (host,)).fetchone()
        if not r:
            c.execute("INSERT INTO accounts(host,email,state,note,created,updated) VALUES(?,?,?,?,?,?)",
                      (host, profile()["contact"]["email"], "queued", note[:300], db.now(), db.now()))
        elif note:
            c.execute("UPDATE accounts SET note=?, updated=? WHERE host=?", (note[:300], db.now(), host))


def copy_password(url_or_host):
    """Put this site's password on the macOS clipboard (making one if there isn't one yet), for you to
    create the account or reset its password with. It's never printed or sent anywhere."""
    host = host_of(url_or_host)
    pw = keychain_get(host)
    if not pw:
        pw = new_password()
        keychain_set(host, pw)
        with db.conn() as c:
            c.execute("INSERT INTO accounts(host,email,state,note,created,updated) VALUES(?,?,'queued','',?,?) "
                      "ON CONFLICT(host) DO UPDATE SET updated=excluded.updated", (host, profile()["contact"]["email"], db.now(), db.now()))
    r = subprocess.run(["pbcopy"], input=pw, text=True, timeout=10)
    return r.returncode == 0
