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


def _messages(svc, query, since):
    res = svc.users().messages().list(userId="me", q=query, maxResults=10).execute()
    for m in res.get("messages", []):
        msg = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        if int(msg["internalDate"]) // 1000 < since - 30:
            continue
        headers = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
        yield headers.get("from", ""), headers.get("subject", ""), _text(msg["payload"]), int(msg["internalDate"]) // 1000


def extract_code(subject, body):
    for text in (subject, body):
        for rx in CODE_PATTERNS:
            for m in rx.finditer(text):
                c = m.group(1)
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


def confirmed(company, since):
    svc = _service()
    if not svc:
        return False
    q = f'newer_than:2d ("thank you for applying" OR "application received" OR "received your application" OR "thanks for applying") "{company}"'
    return any(True for _ in _messages(svc, q, since))
