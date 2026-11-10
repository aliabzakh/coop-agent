"""What went wrong recently, in one JSON report, for the nightly fixer (and for you).

`python -m agent failures [HOURS]` prints it. It covers every attempt in the window that
didn't end cleanly, plus jobs Claude had to rescue (those show where the rules fall short)."""
import json
import time
from collections import Counter

from . import db
from .config import DATA


def _turns(trace):
    return [{"page": t.get("url", "")[:160], "status": t.get("status"), "progress": t.get("progress"),
             "reason": (t.get("reason") or "")[:300], "actions": [f"{a.get('op')} {a.get('id')} {str(a.get('value', ''))[:60]}".strip() for a in t.get("actions") or []],
             "failed": t.get("failed") or [], "page_errors": t.get("errors") or [], "seconds": t.get("seconds")}
            for t in trace or [] if isinstance(t, dict)]


def report(hours=24):
    since = db.now() - int(hours * 3600)
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT a.*, j.company, j.title, j.url, j.ats FROM applications a JOIN jobs j ON j.id=a.job_id "
            "WHERE a.finished>=? ORDER BY a.finished DESC", (since,))]
        issues = [db.row(r) for r in c.execute(
            "SELECT * FROM issues WHERE created>=? ORDER BY created DESC", (since,))]
        open_q = [db.row(r) for r in c.execute(
            "SELECT q.label, q.field_type, q.created, j.company FROM questions q JOIN jobs j ON j.id=q.job_id "
            "WHERE q.status='open' AND q.created>=? ORDER BY q.created DESC", (since,))]
    attempts = []
    for r in rows:
        trace = r.get("trace") if isinstance(r.get("trace"), list) else []
        plan = r.get("plan") if isinstance(r.get("plan"), list) else []
        unfilled = [{"label": s.get("label"), "action": s.get("action"), "value": str(s.get("value"))[:80]}
                    for s in plan if isinstance(s, dict) and s.get("filled") is False]
        if r["status"] == "applied" and not trace and not unfilled:
            continue          # clean, rules-only success: nothing to learn
        attempts.append({
            "job_id": r["job_id"], "company": r["company"], "title": r["title"], "url": r["url"], "ats": r["ats"],
            "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["finished"])), "mode": r["mode"],
            "status": r["status"], "notes": r["notes"],
            "screenshot": str(DATA / "screenshots" / r["screenshot"]) if r.get("screenshot") else None,
            "rule_fills_that_failed": unfilled,
            "asked_you": [s.get("label") for s in plan if isinstance(s, dict) and s.get("action") == "ask"],
            "claude_turns": _turns(trace),
        })
    return {
        "window_hours": hours,
        "summary": {
            "attempts": len(rows),
            "by_status": dict(Counter(r["status"] for r in rows)),
            "needing_attention_by_ats": dict(Counter(a["ats"] for a in attempts if a["status"] != "applied")),
            "claude_looks_total": sum(len(a["claude_turns"]) for a in attempts),
            "issues_recorded": len(issues),
            "issues_by_ats": dict(Counter(i["ats"] for i in issues)),
            "top_notes": Counter((a["notes"] or "")[:80] for a in attempts if a["notes"]).most_common(10),
        },
        "attempts": attempts,
        # What the rules couldn't do, page by page: Claude's record (source "claude") or the page as it
        # was when no look was left (source "rules"). Kept even when you finished the form yourself.
        "issues": [{"job_id": i["job_id"], "company": i["company"], "ats": i["ats"], "page": i["url"], "title": i["page_title"],
                    "source": i["source"], "summary": i["summary"], "detail": json.loads(i["detail"] or "{}"),
                    "screenshot": str(DATA / "screenshots" / i["screenshot"]) if i.get("screenshot") else None,
                    "when": time.strftime("%Y-%m-%d %H:%M", time.localtime(i["created"]))} for i in issues],
        "open_questions": open_q,
    }


def main(argv):
    hours = float(argv[0]) if argv else 24
    print(json.dumps(report(hours), indent=1, ensure_ascii=False, default=str))
