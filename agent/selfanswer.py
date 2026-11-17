"""Claude answers the agent's own questions, so fewer of them reach you.

Two lists get worked through:
  1. the question bank: every question type seen on a form that has no saved answer yet;
  2. "Needs you": open questions on specific jobs.

For each question Claude decides one of:
  answer    true for any form (from the profile / résumé): saved to the bank, reused everywhere
  this_job  only true for this job ("Why us?", "If other, please specify"): saved for that job
  per_form  open-ended or depends on the form: Claude writes it on each form, nothing to save
  needs_you a fact only you know, or a step only you can take (sign in, CAPTCHA): stays with you,
            with a note saying what's needed

It never invents facts about you; the same hard rules as the form filler apply.
"""
import json
import re
import threading

import yaml

from . import answers, db, llm
from .config import MODEL_SMART, claude_settings, profile

BATCH = 20

RULES = (
    "You answer job-application questions for the candidate below, ahead of time, so the form filler "
    "can reuse the answers. HARD RULES:\n"
    "1. Use only facts in the PROFILE, RÉSUMÉ and SAVED ANSWERS. Never invent experience, numbers, "
    "dates, grades, skills, people, preferences or availability.\n"
    "{record}"
    "2. For every question pick one kind:\n"
    "   - \"answer\": the same answer is right on ANY company's form (contact details, education, "
    "work authorization, EEO, 'do you have certification X', 'how many internships', languages, "
    "start date). Give the value.\n"
    "   - \"this_job\": only for a question tied to ONE job (it names the company or role, or needs that "
    "job's details) and you can answer it from given facts plus the job text. Give the value.\n"
    "   - \"per_form\": open-ended writing that changes per company and no job is given, or the "
    "question depends on another answer on the same form (\"If you selected other, please specify\", "
    "\"If yes, describe\"). The filler writes these on each form. No value.\n"
    "   - \"needs_you\": a fact about the candidate that isn't given (current offers, prior "
    "interviews with this company, a GPA when none is given, citizenship dates, test scores), a "
    "choice only the candidate can make (salary number, which office), or a step only a person can "
    "do (sign in, create an account, solve a CAPTCHA, verify a phone). No value; in note, say in one "
    "short sentence what the candidate needs to give or do.\n"
    "3. With options, value must be copied exactly from the options. If no option is true for the "
    "candidate, use needs_you.\n"
    "4. Written answers: candidate's voice, plain and specific, under 120 words, no clichés.\n"
    "5. Where the true answer is 'not applicable' for a first-year student with no GPA yet and the "
    "field is free text, answer exactly that (e.g. 'N/A - first-year student, no university GPA yet').\n"
    "6. note: one short line on where the answer came from (e.g. 'profile: work authorization').\n"
    "7. evidence (for answer / this_job): copy a short exact phrase (3-12 words) from the PROFILE, "
    "RÉSUMÉ or SAVED ANSWERS that supports the value. If the value is No / None / 0 / N/A because the "
    "thing is missing from the record, write exactly: absent from record. If you can't do either, the "
    "answer is not supported: use needs_you. Never pick an option just because one must be picked.")

SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "key": {"type": "string"},
            "kind": {"type": "string", "enum": ["answer", "this_job", "per_form", "needs_you"]},
            "value": {"type": "string"},
            "note": {"type": "string"},
            "evidence": {"type": "string"},
        },
        "required": ["key", "kind", "value", "note", "evidence"], "additionalProperties": False}}},
    "required": ["answers"], "additionalProperties": False,
}


def _system():
    p = {k: v for k, v in profile().items() if k != "fixed_answers"}
    with db.conn() as c:
        saved = [(r["label"], r["answer"]) for r in c.execute(
            "SELECT label, answer FROM answer_bank WHERE COALESCE(source,'you')='you' ORDER BY key LIMIT 120")]
    # Stable part first (cached across calls); your saved answers, which change, in a block after it.
    return [RULES.replace("{record}", answers.record_rule(profile())) + f"\n\nPROFILE (YAML):\n{yaml.safe_dump(p, sort_keys=False, allow_unicode=True)}"
            + f"\n\nRÉSUMÉ:\n{answers.resume_text()[:6000]}",
            "SAVED ANSWERS (the candidate's own):\n" + "\n".join(f"- {l} -> {a}" for l, a in saved)]


def _ask(items, job=None):
    """items: [{key, question, type, options}] -> {key: {kind, value, note}}"""
    user = ""
    if job:
        user += (f"JOB: {job.get('title')} at {job.get('company')} ({', '.join(job.get('locations') or [])})\n"
                 f"JOB TEXT (start):\n{(job.get('jd') or '')[:3500]}\n\n")
    else:
        user += "No specific job: these come from the question bank and must hold for any company.\n\n"
    user += "QUESTIONS:\n" + json.dumps(items, ensure_ascii=False)
    out = json.loads(llm.complete(_system(), user, model=MODEL_SMART, max_tokens=4000, cache=True, schema=SCHEMA))
    return {a["key"]: a for a in out.get("answers", [])}


# Demographic questions are answered only from the profile's own EEO choices (the rules do that).
EEO = re.compile(r"gender|\bsex\b|race|ethnic|hispanic|latin[oax]|veteran|disabilit|transgender|sexual orientation|lgbt|pronoun", re.I)
NEGATIVE = re.compile(r"^(no\b|none|n/?a\b|0\b|never|not\b|i (have|do|am|was) not|i have never|i don.?t|i haven.?t|nothing|zero)", re.I)


def _record_text():
    p = {k: v for k, v in profile().items() if k != "fixed_answers"}
    with db.conn() as c:
        saved = " ".join(f"{r['label']} {r['answer']}" for r in c.execute(
            "SELECT label, answer FROM answer_bank WHERE COALESCE(source,'you')='you'"))
    return _flat(yaml.safe_dump(p, allow_unicode=True) + " " + answers.resume_text() + " " + saved)


def _flat(t):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9$%+#.' ]", " ", str(t).lower())).strip()


def supported(a, record):
    """The answer must point at real evidence, or be a plain No/None for something the record doesn't have."""
    ev, value = (a.get("evidence") or "").strip(), (a.get("value") or "").strip()
    if a.get("kind") not in ("answer", "this_job") or not value:
        return True
    if _flat(ev) == "absent from record":
        return bool(NEGATIVE.search(value)) or len(value) > 60    # a written "I haven't..." sentence is fine
    words = _flat(ev).split()
    if len(words) < 2:
        return False
    # allow small differences (punctuation, a word or two), but most of the phrase must be in the record
    chunks = [" ".join(words[i:i + 3]) for i in range(0, max(1, len(words) - 2))]
    return sum(c in record for c in chunks) >= max(1, len(chunks) * 0.6)


def _opts(options):
    """Long dropdowns (every state, every country) are cut down for Claude, but options that match
    something in the profile (Ontario, Canada, Waterloo...) always stay in."""
    opts = [o for o in (options or []) if o]
    if len(opts) <= 60:
        return opts or None
    p = profile()
    words = set()
    for part in (p.get("location", {}), p.get("education", {}), p.get("work_authorization", {})):
        for v in part.values():
            if isinstance(v, (str, int)):
                words |= {w.lower() for w in str(v).replace(",", " ").split() if len(w) > 3}
    hits = [o for o in opts if any(w in o.lower() for w in words)]
    return (opts[:40] + [o for o in hits if o not in opts[:40]])[:80]


def _clean(value, options):
    if not options:
        return (value or "").strip()
    return answers.choose(value, options)


def _per_form_ok(a):
    """"Claude writes it on each form" only holds while claude.written_answers is on. Otherwise the
    filler leaves open-ended questions to you, so they stay with you (closing them would send the
    job back to the queue only to stop on the same empty box)."""
    if a.get("kind") == "per_form" and not claude_settings()["written_answers"]:
        return {"kind": "needs_you", "note": "open-ended, so it's yours to answer (Ask in Claude opens your project with it)"}
    return a


# ---------------------------------------------------------------- 1. the question bank
def answer_catalog(redo=False, limit=None, log=print):
    """Answer question types that still need an answer. redo=True re-checks ones Claude already looked at."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT * FROM question_catalog WHERE key NOT IN (SELECT key FROM answer_bank) "
            "AND handled_by LIKE 'needs you%' " + ("" if redo else "AND claude_at IS NULL ")
            + "ORDER BY required DESC, seen DESC")]
    rows = rows[:limit] if limit else rows
    saved = forms = needs = 0
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i + BATCH]
        items = [{"key": f"q{n}", "question": r["label"], "type": r["field_type"],
                  "options": _opts(r.get("options"))} for n, r in enumerate(chunk)]
        try:
            res = _ask(items)
        except Exception as e:
            log(f"  Claude call failed: {e!r}")
            continue
        record = _record_text()
        for n, r in enumerate(chunk):
            a = res.get(f"q{n}") or {"kind": "needs_you", "value": "", "note": "no answer from Claude"}
            if EEO.search(r["label"]):
                a = {"kind": "needs_you", "note": "demographic question: only your profile's EEO choices answer these"}
            elif not supported(a, record):
                a = {"kind": "needs_you", "note": f"Claude's answer ({(a.get('value') or '')[:60]}) isn't backed by your profile or résumé"}
            a = _per_form_ok(a)
            value = _clean(a.get("value"), r.get("options")) if a["kind"] in ("answer", "this_job") else None
            with db.conn() as c:
                if a["kind"] == "answer" and value:
                    how, saved = "Claude (from your profile)", saved + 1
                elif a["kind"] in ("per_form", "this_job"):
                    how, value, forms = "Claude writes it on each form", None, forms + 1
                else:
                    how, value, needs = "needs you", None, needs + 1
                c.execute("UPDATE question_catalog SET claude_at=?, claude_note=?, handled_by=?, "
                          "sample_answer=COALESCE(?, sample_answer) WHERE key=?",
                          (db.now(), (a.get("note") or "")[:300], how, value and value[:300], r["key"]))
            if value:
                db.bank_put(r["label"], value, source="claude")
        log(f"  bank: {min(i + BATCH, len(rows))}/{len(rows)} checked")
    return {"checked": len(rows), "saved": saved, "per_form": forms, "needs_you": needs}


# ---------------------------------------------------------------- 2. open "Needs you" questions
def answer_open(redo=False, log=print):
    """Answer open questions on specific jobs. A job whose last question gets answered goes back in the queue."""
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(
            "SELECT * FROM questions WHERE status='open' " + ("" if redo else "AND claude_at IS NULL ")
            + "ORDER BY job_id, created")]
    by_job = {}
    for r in rows:
        by_job.setdefault(r["job_id"], []).append(r)
    done = kept = 0
    requeued = []
    for job_id, qs in by_job.items():
        job = db.get_job(job_id) or {}
        items = [{"key": f"q{q['id']}", "question": q["label"], "type": q.get("field_type") or "text",
                  "options": _opts(q.get("options"))} for q in qs]
        try:
            res = _ask(items, job)
        except Exception as e:
            log(f"  Claude call failed for {job.get('company')}: {e!r}")
            continue
        record = _record_text()
        for q in qs:
            a = res.get(f"q{q['id']}") or {"kind": "needs_you", "value": "", "note": "no answer from Claude"}
            if EEO.search(q["label"] or ""):
                a = {"kind": "needs_you", "note": "demographic question: only your profile's EEO choices answer these"}
            elif not supported(a, record):
                a = {"kind": "needs_you", "note": f"Claude's answer ({(a.get('value') or '')[:60]}) isn't backed by your profile or résumé"}
            a = _per_form_ok(a)
            value = _clean(a.get("value"), q.get("options")) if a["kind"] in ("answer", "this_job") else None
            with db.conn() as c:
                if value:
                    c.execute("UPDATE questions SET answer=?, status='answered', claude_at=?, claude_note=? WHERE id=?",
                              (value, db.now(), ("Claude: " + (a.get("note") or ""))[:300], q["id"]))
                elif a["kind"] == "per_form":
                    # the form will get it written in place; nothing for you to do
                    c.execute("UPDATE questions SET status='answered', claude_at=?, claude_note=? WHERE id=?",
                              (db.now(), "Claude writes it on the form", q["id"]))
                else:
                    c.execute("UPDATE questions SET claude_at=?, claude_note=? WHERE id=?",
                              (db.now(), (a.get("note") or "")[:300], q["id"]))
            if value and a["kind"] == "answer":
                db.bank_put(q["label"], value, source="claude")
            if value:
                db.job_answer_put(job_id, q["label"], value)
            if value or a["kind"] == "per_form":
                done += 1
            else:
                kept += 1
        with db.conn() as c:
            left = c.execute("SELECT COUNT(*) FROM questions WHERE job_id=? AND status='open'", (job_id,)).fetchone()[0]
        if not left and job.get("status") in ("needs_you", "failed"):
            db.set_job(job_id, status="queued", note="Claude answered its questions; retrying")
            requeued.append(job.get("company"))
    if rows:
        log(f"  needs you: {done} answered by Claude, {kept} still need you" + (f"; requeued {', '.join(requeued)}" if requeued else ""))
    return {"answered": done, "still_needs_you": kept, "requeued": requeued}


def run(redo=False, log=print):
    if not llm.available():
        log("no ANTHROPIC_API_KEY in data/.env, so Claude can't answer anything")
        return {}
    return {"open": answer_open(redo, log), "bank": answer_catalog(redo, log=log)}


# ---------------------------------------------------------------- background: answer new questions as they appear
_wake = threading.Event()
_lock = threading.Lock()


def kick():
    """New questions just landed; answer them soon (without slowing the form that found them)."""
    _wake.set()


def worker():
    while True:
        _wake.wait(timeout=15 * 60)
        _wake.clear()
        # Off unless targets.yaml -> claude.self_answer is true; "Let Claude answer" in the dashboard still works.
        if not llm.available() or not claude_settings()["self_answer"] or not _lock.acquire(blocking=False):
            continue
        try:
            run(log=lambda m: print("self-answer:", m.strip()))
        except Exception as e:
            print("self-answer:", repr(e))
        finally:
            _lock.release()
