"""Read-only Gmail access: pull verification codes and application confirmations.

Scope is gmail.readonly. The token lives in data/gmail_token.json on your Mac only.
"""
import base64
import re
import time

from .config import DATA

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDS = DATA / "gmail_credentials.json"
TOKEN = DATA / "gmail_token.json"

CODE_PATTERNS = [
    re.compile(r"(?:code|passcode|pin)\s*(?:is|:)?\s*[:\-]?\s*\b([A-Za-z0-9]{6,10})\b", re.I),
    re.compile(r"\b([A-Za-z0-9]{8})\b\s*(?:is your|was requested)", re.I),
    re.compile(r"^\s*([A-Z0-9]{6,10})\s*$", re.M),
    # fallback: a lone token mixing letters and digits (e.g. Greenhouse's 8-char codes) or exactly 6 digits
    re.compile(r"(?<![\w/=.-])((?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{6,10}|\d{6})(?![\w/=-])"),
]
STOP = {"verification", "security", "application", "password", "requested", "please"}


def authorize():
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not CREDS.exists():
        raise SystemExit(f"Put your OAuth client file at {CREDS} first (README step 4).")
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS), SCOPES)
    creds = flow.run_local_server(port=0)
    TOKEN.write_text(creds.to_json())
    TOKEN.chmod(0o600)
    print("Gmail connected (read-only).")


def _service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    if not TOKEN.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _text(payload):
    out = []
    if payload.get("body", {}).get("data"):
        raw = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "ignore")
        out.append(re.sub(r"<[^>]+>", " ", raw) if "html" in payload.get("mimeType", "") else raw)
    for part in payload.get("parts", []) or []:
        out.append(_text(part))
    return "\n".join(out)


def _raw(payload):
    """Like _text, but with the HTML left in, so links can be read out of it."""
    out = []
    if payload.get("body", {}).get("data"):
        out.append(base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "ignore"))
    for part in payload.get("parts", []) or []:
        out.append(_raw(part))
    return "\n".join(out)


def _messages(svc, query, since, raw=False):
    res = svc.users().messages().list(userId="me", q=query, maxResults=10).execute()
    for m in res.get("messages", []):
        msg = None
        for attempt in range(3):          # Gmail answers 500 "backendError" now and then: one email mustn't end the poll
            try:
                msg = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
                break
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        if not msg:
            continue
        if int(msg["internalDate"]) // 1000 < since - 30:
            continue
        headers = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
        body = _raw(msg["payload"]) if raw else _text(msg["payload"])
        yield headers.get("from", ""), headers.get("subject", ""), body, int(msg["internalDate"]) // 1000


def extract_code(subject, body):
    # The strongest pattern wins wherever it is: "Your code: 109479" in the body beats a bare number in
    # the subject, which is often the job's number ("Honeywell ... 127878"). A number labelled as a job,
    # requisition or ID is never the code.
    for rx in CODE_PATTERNS:
        for text in (subject or "", body or ""):
            for m in rx.finditer(text):
                c = m.group(1)
                if re.search(r"(job|req\w*|requisition|posting|position|id|ref\w*|#)\W{0,3}$", text[max(0, m.start(1) - 20):m.start(1)], re.I):
                    continue
                if c.lower() not in STOP and (any(ch.isdigit() for ch in c) or c.isupper()):
                    return c
    return None


def wait_for_code(since, company="", timeout=150):
    svc = _service()
    if not svc:
        return None
    q = 'newer_than:1d (code OR verification OR "security code" OR passcode)'
    end = time.time() + timeout
    while time.time() < end:
        found = []
        for frm, subj, body, ts in _messages(svc, q, since):
            code = extract_code(subj, body)
            if code:
                rank = (company.lower() in (frm + subj + body).lower() if company else 0, ts)
                found.append((rank, code))
        if found:
            return max(found)[1]
        time.sleep(6)
    return None


# ---------------------------------------------------------------- "verify your email" links
VERIFY = re.compile(r"verif|activat|confirm|validat|registration|complete.{0,12}(sign|account)", re.I)


def verify_link(raw, site_host):
    """The account-confirmation link in an email, or None. Only links that go back to the same
    hiring site the account was made on are ever considered: a link to anywhere else is ignored,
    whatever the email says."""
    import html as _html
    from .vault import host_of, same_site
    best, best_score = None, 0
    seen = set()
    cands = [(m.group(1), re.sub(r"<[^>]+>", " ", m.group(2))) for m in re.finditer(r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', raw, re.S | re.I)]
    cands += [(u, "") for u in re.findall(r"https?://[^\s\"'<>)\]]+", raw)]
    for url, anchor in cands:
        url = _html.unescape(url).strip().rstrip(".,")
        if url in seen or not url.lower().startswith("https://") or not same_site(site_host, host_of(url)):
            continue
        seen.add(url)
        path = url.split("//", 1)[1].split("/", 1)[-1] if "/" in url.split("//", 1)[1] else ""
        score = (3 if VERIFY.search(path) else 0) + (3 if VERIFY.search(anchor) else 0) + (1 if len(path) > 40 else 0)
        if score > best_score:
            best, best_score = url, score
    return best if best_score >= 3 else None


def wait_for_link(since, site_host, timeout=25):
    """Poll Gmail for the confirmation email of an account just made on site_host."""
    svc = _service()
    if not svc:
        return None
    days = max(1, int((time.time() - since) // 86400) + 1)     # an account made days ago and never confirmed
    words = '(verify OR verification OR activate OR confirm OR "your account" OR welcome OR registration)'
    # The site's own name first (Workday's emails name the employer: "cmu", "jabil"), so a busy inbox
    # doesn't push the email out of the results; then any such email.
    name = re.sub(r"[^a-z0-9-]", "", site_host.split(".")[0].lower())
    queries = ([f"newer_than:{days}d {name} {words}"] if len(name) >= 3 else []) + [f"newer_than:{days}d {words}"]
    end = time.time() + timeout
    while time.time() < end:
        found = []
        for q in queries:
            for frm, subj, raw, ts in _messages(svc, q, since, raw=True):
                link = verify_link(raw, site_host)
                if link:
                    found.append((ts, link))
            if found:
                break
        if found:
            return max(found)[1]
        time.sleep(6)
    return None


def confirmed(company, since):
    svc = _service()
    if not svc:
        return False
    q = f'newer_than:2d ("thank you for applying" OR "application received" OR "received your application" OR "thanks for applying") "{company}"'
    return any(True for _ in _messages(svc, q, since))
