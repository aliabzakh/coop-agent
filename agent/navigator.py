"""Claude as the extension's eyes: given a compact description of the page (every field and
button, with values and errors) and a screenshot, decide the next few steps.

The extension does the fast, rule-based fill first. The navigator handles what rules can't:
finding the form, multi-page flows, unusual widgets, and fixing what the page flags as wrong.
It never presses the final submit button; that's your click (or, in Blended mode on Greenhouse,
Lever and Ashby, the extension's). Each look also writes an issue record for the nightly fixer."""
import json

import yaml

from . import answers, db, llm
from .answers import job_country
from .config import MODEL_SMART, NAV_EFFORT, claude_settings, profile

RULES = """You operate a job-application form in a browser for the candidate described below.
Each turn you get the page as a list of elements (id, kind, label, current value, options,
errors) plus usually a screenshot, and you return the next few actions.

Goal: get the application to the point where the only thing left is the final submit button.

Hard rules:
1. Use only facts from the PROFILE, RÉSUMÉ, PRESET ANSWERS and SAVED ANSWERS. Never invent
   experience, dates, grades, numbers, people, addresses or preferences. If a required field asks
   for a fact about the candidate that isn't given, don't fill it: add it to "asks".
2. Never click the final submit / send application button. "Next", "Continue", "Save and
   continue", "Review" are fine. When every required field is done and only the final submit is
   left, return status "ready_to_submit".
3. Never touch CAPTCHAs or "I'm not a robot" boxes. Never create an account, type a password or
   sign in: the extension does that itself on hiring sites before you see the page, so a
   sign-in page that reaches you is one it could not handle. Return status "needs_you" with
   "asks" empty: signing in or making an account is never a question for the candidate.
   A CAPTCHA checkbox on the form itself (PAGE says "CAPTCHA box on this form") is not a reason
   to stop: fill everything else and return "ready_to_submit"; the candidate ticks it and submits.
   Not every bot check needs the candidate: an invisible reCAPTCHA/hCaptcha ("Protected by
   hCaptcha" badge, no checkbox or puzzle showing) is no obstacle, so carry on and press Next. A
   "Just a moment / Checking your browser" page clears by itself: use wait. A ticked checkbox is done.
   Cookie banners: click "Reject all" / "Necessary only" (or close it with X); never "Accept all".
4. Don't click "Apply with LinkedIn/Indeed/Google", social logins, other job postings, or links
   that leave the application.
5. Values already filled by the rule engine are correct. Leave them unless the page shows an
   error on that field or the screenshot shows they didn't take.
6. Work-authorization questions: use the WORK AUTHORIZATION FOR THIS JOB block exactly.
   Email fields take contact.email; only a field that asks for a school / university / student
   email takes contact.school_email.
7. {open_ended}
8. Optional fields that don't matter (e.g. "How did you hear" when no option fits, marketing
   opt-ins) can be left alone. Never opt in to marketing emails or job alerts.
9. Choose option values copied exactly from the element's options.
10. If EARLIER TURNS show "handed_back", the candidate stepped in (signed in, solved a check,
   answered or corrected fields) and handed the form back: carry on from the page as it is now,
   and keep every value they entered unless the page shows an error on it.

Actions (each has op, id, value; use "" when not needed):
- click: press a button/link/radio/checkbox/option by id.
- type: replace a text field's value. For typeahead boxes (city, school) type then, on the next
  turn, click the suggestion that appears.
- select: pick an option (native select, custom dropdown or radio group) by its exact text.
  Elements of kind "dropdown" and "search-select" (Workday) take select too: give the text you
  want and the extension opens the list, searches and picks it. Their current pick is "value".
  An option whose label ends in " ›" is a category: clicking it opens its own list.
- check / uncheck: a single checkbox.
- upload_resume / upload_cover: attach the PDF to a file input id.
- scroll: value "down" or "up" to reveal more of a long page.
- wait: let the page settle (value = seconds, max 5).
Return at most 8 actions per turn, in order. After clicks that change the page, stop and wait
for the next turn rather than guessing what comes next.

Status:
- "continue": you returned actions and want to see the page again.
- "ready_to_submit": everything required is filled; only the final submit is left.
- "submitted": the page shows the application was received.
- "needs_you": something only the candidate can do (sign in, CAPTCHA, a fact not given).
- "not_an_application": the page isn't an application (expired posting, error page, list of jobs).
"progress" is one short line the candidate sees live, e.g. "Filling education on page 2".

You are only called when the rule-based filler could not finish this page, and you get very few
looks per job (often one). So "issue" matters most: a record for the developer who maintains the
filler, who will read it overnight and change the rules so this never needs a look again. Say
exactly what the rules left undone or got wrong on this page: which elements (by label), what kind
of widget each is (native select, custom dropdown, typeahead, radio cards, file drop zone, date
picker...), what the page expects there, why a label/regex rule probably missed it, and the rule
change that would fix it. Be concrete; don't describe parts of the page that are fine."""

SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["continue", "ready_to_submit", "submitted", "needs_you", "not_an_application"]},
        "progress": {"type": "string"},
        "reason": {"type": "string"},
        "actions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["click", "type", "select", "check", "uncheck", "upload_resume", "upload_cover", "scroll", "wait"]},
                "id": {"type": "string"},
                "value": {"type": "string"},
            },
            "required": ["op", "id", "value"], "additionalProperties": False}},
        "asks": {"type": "array", "items": {"type": "string"}},
        "issue": {"type": "object", "properties": {
            "summary": {"type": "string"},      # one line: what the rules couldn't do here
            "fields": {"type": "array", "items": {"type": "string"}},   # labels of the elements involved
            "widget": {"type": "string"},       # what kind of control it is
            "cause": {"type": "string"},        # why the rules probably missed it
            "rule_fix": {"type": "string"},     # the change to the filler/rules that would handle it
        }, "required": ["summary", "fields", "widget", "cause", "rule_fix"], "additionalProperties": False},
    },
    "required": ["status", "progress", "reason", "actions", "asks", "issue"],
    "additionalProperties": False,
}


def _system():
    p = profile()
    fixed = p.get("fixed_answers") or {}
    with db.conn() as c:     # sorted by question, not by date, so the text only changes where an answer did
        saved = [(r["label"], r["answer"]) for r in c.execute("SELECT label, answer FROM answer_bank ORDER BY key LIMIT 150")]
    rest = {k: v for k, v in p.items() if k != "fixed_answers"}
    open_ended = ("Open-ended questions (\"Why this company?\") may be written in the candidate's voice, 50-120\n"
                  "   words, built only from given facts and the job description. No clichés." if claude_settings()["written_answers"] else
                  "Open-ended questions (\"Why this company?\") are the candidate's to answer: leave them empty,\n"
                  "   don't add them to \"asks\", and don't count them in \"issue\".")
    stable = (RULES.replace("{open_ended}", open_ended)
              + f"\n\nPROFILE (YAML):\n{yaml.safe_dump(rest, sort_keys=False, allow_unicode=True)}"
              + "\nPRESET ANSWERS (question pattern -> answer):\n" + "\n".join(f"- {k} -> {v}" for k, v in fixed.items())
              + f"\n\nRÉSUMÉ:\n{answers.resume_text()[:6000]}")
    # Saved answers grow all the time, so they go in their own block after the cached part.
    return [stable, "SAVED ANSWERS (question -> the candidate's own answer):\n" + "\n".join(f"- {l} -> {a}" for l, a in saved)]


def _work_auth(job):
    wa = profile()["work_authorization"]
    where = job_country(job, "")
    a = wa.get(where, wa["other"])
    extra = wa["united_states"].get("explanation", "") if where == "united_states" else ""
    return (f"Job country group: {where}. Legally authorized to work there: {'Yes' if a['authorized'] else 'No'}. "
            f"Needs sponsorship now or in future: {'Yes' if a['needs_sponsorship'] else 'No'}."
            + (f" If a text box asks for details: {extra}" if extra else ""))


def next_steps(job, page, history, screenshot_b64=""):
    """page: {url, title, elements, errors, text}. history: earlier turns for this job."""
    hist = "\n".join(f"turn {i + 1}: {h.get('status')} - {h.get('progress')} - "
                     f"{json.dumps(h.get('actions', []), ensure_ascii=False)[:400]}"
                     + (f" | failed: {h['failed']}" if h.get("failed") else "")
                     for i, h in enumerate(history[-8:])) or "(first look at this job)"
    text = (f"JOB: {job.get('title')} at {job.get('company')} ({', '.join(job.get('locations') or [])})\n"
            f"WORK AUTHORIZATION FOR THIS JOB: {_work_auth(job)}\n\n"
            f"EARLIER TURNS:\n{hist}\n\n"
            f"PAGE: {page.get('title', '')} — {page.get('url', '')}\n"
            f"ERRORS SHOWN: {json.dumps(page.get('errors') or [], ensure_ascii=False)}\n"
            + ("CAPTCHA box on this form: yes (leave it for the candidate)\n" if page.get("captcha_box") else "")
            + f"ELEMENTS:\n{json.dumps(page.get('elements') or [], ensure_ascii=False)[:30000]}\n\n"
            f"VISIBLE TEXT (start):\n{(page.get('text') or '')[:4000]}\n\n"
            f"JOB DESCRIPTION (start):\n{(job.get('jd') or '')[:2500]}")
    content = []
    if screenshot_b64:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": screenshot_b64}})
    content.append({"type": "text", "text": text})
    out = json.loads(llm.complete(_system(), content, model=MODEL_SMART, max_tokens=3000,
                                  cache=True, effort=NAV_EFFORT, schema=SCHEMA))
    out["actions"] = out.get("actions", [])[:8]
    return out
