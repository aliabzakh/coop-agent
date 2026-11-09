"""Build the question catalog without applying: read the application forms of queued jobs
through the public Greenhouse and Lever endpoints, and record how the agent would answer
each question (rule, fixed answer, saved answer, or "needs you").

    python -m agent harvest            # top 150 queued Greenhouse/Lever jobs
    python -m agent harvest 400
    python -m agent harvest --file x.txt JOB_ID   # import a form read by hand ("type|required|label|opt / opt")
"""
import html
import json
import re
import sys
import time

import httpx

from . import answers, db, llm

GH = re.compile(r"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)", re.I)
LEVER = re.compile(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})", re.I)
GH_TYPES = {"input_text": "text", "textarea": "textarea", "input_file": "file", "multi_value_single_select": "select",
            "multi_value_multi_select": "checkbox", "input_hidden": None}


def greenhouse(client, slug, num):
    d = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{num}?questions=true").json()
    out = []
    for q in (d.get("questions") or []) + (d.get("location_questions") or []):
        f = (q.get("fields") or [{}])[0]
        t = GH_TYPES.get(f.get("type"), "text")
        if t:
            out.append({"label": q["label"], "type": t, "required": q.get("required", False),
                        "options": [v["label"] for v in f.get("values", [])]})
    for block in d.get("compliance") or []:
        for q in block.get("questions", []):
            f = q["fields"][0]
            out.append({"label": q["label"], "type": "select", "required": q.get("required", False),
                        "options": [v["label"] for v in f.get("values", [])]})
    dq = d.get("demographic_questions")
    for q in (dq.get("questions", []) if isinstance(dq, dict) else []):
        out.append({"label": q["label"], "type": "checkbox" if "multi" in q.get("type", "") else "select",
                    "required": q.get("required", False), "options": [a["label"] for a in q.get("answer_options", [])]})
    return out


def lever(client, site, uid):
    page = client.get(f"https://jobs.lever.co/{site}/{uid}/apply").text
    out = [{"label": "Resume/CV", "type": "file", "required": True},
           {"label": "Full name", "type": "text", "required": True},
           {"label": "Email", "type": "email", "required": True},
           {"label": "Phone", "type": "text", "required": True}]
    # standard optional fields shown on the page
    for name, label in (("location", "Current location"), ("org", "Current company"), ("urls[LinkedIn]", "LinkedIn URL"),
                        ("urls[GitHub]", "GitHub URL"), ("urls[Portfolio]", "Portfolio URL"), ("urls[Other]", "Other website")):
        if f'name="{name}"' in page:
            out.append({"label": label, "type": "text", "required": False})
    # custom question cards carry their full definition as JSON
    for raw in re.findall(r'name="cards\[[^\]]+\]\[baseTemplate\]"\s+value="([^"]+)"', page):
        try:
            card = json.loads(html.unescape(raw))
        except ValueError:
            continue
        for f in card.get("fields", []):
            t = {"multiple-choice": "radio", "multiple-select": "checkbox", "dropdown": "select", "textarea": "textarea",
                 "file-upload": "file"}.get(f.get("type"), "text")
            out.append({"label": f.get("text", ""), "type": t, "required": f.get("required", False),
                        "options": [o.get("text", "") for o in f.get("options") or []]})
    for name, label in (("eeo[gender]", "Gender"), ("eeo[race]", "Race"), ("eeo[veteran]", "Veteran status"),
                        ("eeo[disability]", "Disability status")):
        m = re.search(rf'<select[^>]*name="{re.escape(name)}"[^>]*>(.*?)</select>', page, re.S)
        if m:
            opts = [html.unescape(re.sub(r"<[^>]+>", "", o)).strip() for o in re.findall(r"<option[^>]*>(.*?)</option>", m.group(1), re.S)]
            out.append({"label": label, "type": "select", "required": False, "options": [o for o in opts if o]})
    return out


def from_text(path):
    """Read a form captured by hand: one 'type|required|label|opt / opt' line per field."""
    out = []
    for line in open(path, encoding="utf-8"):
        parts = line.rstrip("\n").split("|")
        if len(parts) < 3 or parts[0] == "LOGIN WALL":
            continue
        opts = [o.strip() for o in parts[3].split(" / ")] if len(parts) > 3 and parts[3].strip() else []
        out.append({"label": parts[2], "type": parts[0], "required": parts[1] == "1", "options": opts})
    return out


def record(job, fields):
    """Run the agent's own rules over a form (no model, no applying) and log each question."""
    fields = [dict(f, key=f"h{i}") for i, f in enumerate(fields) if (f.get("label") or "").strip() or f.get("type") == "file"]
    avail = llm.available
    llm.available = lambda: False          # rules only: shows exactly what still needs you or the model
    try:
        steps = {s["key"]: s for s in answers.build_plan([dict(f) for f in fields], job)}
    finally:
        llm.available = avail
    gaps = 0
    for f in fields:
        s = steps.get(f["key"])
        if s is None:
            how, val = "skipped (optional)", None
        elif s["action"] == "ask":
            how, val, gaps = "needs you / model", None, gaps + 1
        else:
            how, val = s.get("source", ""), str(s.get("value"))[:300]
        db.catalog_record(f["label"], f["type"], f.get("options"), f.get("required"), job.get("company"), how, val)
    return len(fields), gaps


def run(limit=150, log=print):
    with db.conn() as c:
        jobs = [db.row(r) for r in c.execute(
            "SELECT * FROM jobs WHERE status IN ('queued','new','needs_you') AND ats IN ('greenhouse','lever') "
            "ORDER BY score DESC, posted DESC LIMIT ?", (limit,))]
    done = forms = questions = gaps = 0
    with httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": "coop-agent/0.1 (personal use)"}) as client:
        for job in jobs:
            try:
                m, l = GH.search(job["url"]), LEVER.search(job["url"])
                fields = greenhouse(client, *m.groups()) if m else lever(client, *l.groups()) if l else None
            except Exception as e:
                log(f"  {job['company']}: {e!r:.80}")
                fields = None
            done += 1
            if fields:
                n, g = record(job, fields)
                forms, questions, gaps = forms + 1, questions + n, gaps + g
            time.sleep(0.3)
    log(f"harvest: read {forms} of {done} forms, {questions} questions, {gaps} required ones the rules can't answer")
    return forms, questions, gaps



def reclassify():
    """Re-run the current rules over every catalogued question (after editing rules or profile.yaml)."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute("SELECT * FROM question_catalog")]
    avail = llm.available
    llm.available = lambda: False
    try:
        with db.conn() as c:
            for r in rows:
                f = {"key": "k", "label": r["label"], "type": r["field_type"], "options": r["options"] or [], "required": True}
                steps = answers.build_plan([f], {"company": "", "locations": ["New York, NY"]})
                s = steps[0] if steps else None
                how = "needs you / model" if not s or s["action"] == "ask" else s.get("source", "")
                val = None if not s or s["action"] == "ask" else str(s.get("value"))[:300]
                c.execute("UPDATE question_catalog SET handled_by=?, sample_answer=? WHERE key=?", (how, val, r["key"]))
    finally:
        llm.available = avail
    return len(rows)
