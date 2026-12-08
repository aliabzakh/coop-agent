"""Support mode: a reference sheet for applying yourself (the dashboard's Support page), and the
text for your Claude project. Nothing here calls Claude.

- basics(): every fact a form asks for, from profile.yaml, ready to copy.
- entries(): each résumé entry (education, projects, jobs) with its dates and bullets as plain text,
  for forms that make you type your history in again.
- project_context(): your Claude project's instructions, with profile.yaml and the résumé PDF beside
  them as its files (data/claude_project/).
"""
import re

from .config import DATA, ROOT, personal, profile
from .tailor import VARIANTS


def _tex_text(s):
    """LaTeX from master.tex -> the plain text you'd paste into a form."""
    s = re.sub(r"\\href\{[^}]*\}\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", r"\1", s)
    s = re.sub(r"\\fa[A-Za-z]+(\\enspace)?", "", s)
    s = re.sub(r"\\([$&%#_])", lambda m: f"\x00{ord(m.group(1))}\x00", s)     # escaped symbols, kept aside from $math$
    s = s.replace("~", " ")                                                    # LaTeX's non-breaking space
    s = re.sub(r"\$\\sim\$", "~", s)
    s = re.sub(r"\$([^$]*)\$", lambda m: re.sub(r"\\times", "×", m.group(1)).replace("{", "").replace("}", ""), s)
    s = s.replace("---", "—").replace("--", "–").replace("\\,", " ").replace("\\\\", " ")
    s = re.sub(r"\x00(\d+)\x00", lambda m: chr(int(m.group(1))), s)
    s = re.sub(r"\\(textbf|textit|emph|underline)\{([^{}]*)\}", r"\2", s)
    s = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", "", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def _args(text, n, start=0):
    """The next n {braced} arguments after `start` (nested braces allowed); returns (args, end)."""
    out, i = [], start
    while len(out) < n and i < len(text):
        if text[i] == "{":
            depth, j = 1, i + 1
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            out.append(text[i + 1:j - 1])
            i = j
        elif text[i] in " \t\n":
            i += 1
        else:
            break
    return out, i


def entries(variant="regular"):
    """[{section, name, where, title, dates, tech, link, bullets}] in résumé order."""
    from .tailor import variant_tex
    tex = variant_tex(variant)
    body = tex.split("\\begin{document}", 1)[-1].rsplit("\\end{document}", 1)[0]
    out = []
    for sec in re.split(r"(?m)^\\section\{", body)[1:]:
        name, rest = sec.split("}", 1)
        for m in re.finditer(r"\\(role|project)(\[[^\]]*\])?", rest):
            kind = m.group(1)
            n = 4 if kind == "role" else 3          # \role{org}{where}{title}{dates}, \project[link]{name}{repo}{tech}
            args, end = _args(rest, n, m.end())
            if len(args) < n:
                continue
            nxt = re.search(r"\\(role|project)\b|\\section\{", rest[end:])
            chunk = rest[end:end + nxt.start()] if nxt else rest[end:]
            bullets = [_tex_text(b) for b in re.split(r"\\item\b", chunk.split("\\end{itemize}")[0])[1:]]
            if kind == "role":
                e = {"name": _tex_text(args[0]), "where": _tex_text(args[1]), "title": _tex_text(args[2]), "dates": _tex_text(args[3])}
            else:
                e = {"name": _tex_text(args[0]), "where": "", "title": "", "dates": "", "tech": _tex_text(args[2]),
                     "link": (m.group(2) or "").strip("[]") or args[1]}
            out.append({"section": name.strip(), **e, "bullets": [b for b in bullets if b]})
    if not out:
        return out
    # Exact start / end months for jobs, from profile.yaml -> experience (forms ask for them).
    p = profile()
    months = {x["company"].lower(): x for x in p.get("experience") or []}
    # Jobs in profile.yaml -> experience follow its order (the order forms get), wherever the
    # résumé puts them: e.g. Voltaic Racing second, though the résumé lists it as extracurricular.
    order = list(months)
    work = sorted((e for e in out if e["name"].lower() in months), key=lambda e: order.index(e["name"].lower()))
    if work:
        at = next(i for i, e in enumerate(out) if e["name"].lower() in months)
        rest = [e for e in out if e["name"].lower() not in months]
        out = rest[:at] + work + rest[at:]
    ed = p["education"]
    for e in out:
        x = months.get(e["name"].lower())
        if x:
            e["start"], e["end"] = str(x.get("start", "")), str(x.get("end", "") or "present")
        elif e["name"].lower() == ed["school"].lower():
            e["start"], e["end"] = ed.get("start", ""), f"{ed['graduation_month']} {2031 if variant == '2031' else ed['graduation_year']}"
    return out


def basics(variant="regular"):
    """[(group, [(label, value)])] for the Support page. Every value is from profile.yaml."""
    p = profile()
    c, loc, ed, wt, wa, pref = p["contact"], p["location"], p["education"], p.get("work_terms") or {}, p["work_authorization"], p.get("preferences") or {}
    year = 2031 if variant == "2031" else ed["graduation_year"]
    yn = lambda b: "Yes" if b else "No"
    groups = [
        ("Name", [("First name", p["name"]["first"]), ("Last name", p["name"]["last"]), ("Preferred name", p["name"].get("preferred")),
                  ("Full name", f"{p['name']['first']} {p['name']['last']}"), ("Pronouns", p.get("pronouns"))]),
        ("Contact", [("Email (applications)", c["email"]), ("School email", c.get("school_email")), ("Phone", c["phone"]),
                     ("Phone (digits only)", re.sub(r"\D", "", c["phone"])[-10:]), ("LinkedIn", c.get("linkedin")), ("GitHub", c.get("github")),
                     ("Website", c.get("website") or c.get("github"))]),
        ("Address", [("Street address", loc.get("street_address")), ("City", loc["city"]), ("Province", loc["province"]),
                     ("Province code", loc.get("province_code")), ("Postal code", loc.get("postal_code")), ("Country", loc["country"]),
                     ("County / region", loc.get("county")),
                     ("Full address", ", ".join(x for x in [loc.get("street_address"), loc["city"], f"{loc.get('province_code') or loc['province']} {loc.get('postal_code') or ''}".strip(), loc["country"]] if x))]),
        ("Education", [("School", ed["school"]), ("Degree", ed["degree"]), ("Degree level", ed.get("degree_level")), ("Major", ed.get("major")),
                       ("Start", ed.get("start")), ("Expected graduation", f"{ed['graduation_month']} {year}"), ("Graduation year", str(year)),
                       ("Current term", ed.get("current_term")), ("GPA", ed.get("gpa") or "(none yet)")]),
        ("Work term", [("Next term", wt.get("next_term")), ("Start date", wt.get("start_date")), ("End date", wt.get("end_date")),
                       ("Duration", wt.get("duration")), ("Later terms", ", ".join(wt.get("future_terms") or []))]),
        ("Work authorization", [("Citizenship", wa.get("citizenship")),
                                ("Canada: authorized to work?", yn(wa["canada"]["authorized"])), ("Canada: need sponsorship?", yn(wa["canada"]["needs_sponsorship"])),
                                ("US: authorized to work?", yn(wa["united_states"]["authorized"])), ("US: need sponsorship?", yn(wa["united_states"]["needs_sponsorship"])),
                                ("US: explanation", re.sub(r"\s+", " ", wa["united_states"].get("explanation") or "").strip())]),
        ("Other", [("Over 18?", yn(p.get("over_18"))), ("Willing to relocate?", yn(pref.get("willing_to_relocate"))),
                   ("Salary expectation", pref.get("salary_expectation")), ("How did you hear?", pref.get("how_did_you_hear")),
                   ("Languages", ", ".join(p.get("spoken_languages") or []))]),
    ]
    return [(g, [(k, str(v)) for k, v in rows if v not in (None, "")]) for g, rows in groups]



# Your Claude project: these instructions, plus profile.yaml and the résumé PDF as project files.
# Applying itself runs from Claude Code in the repo (/apply), so this is only about answering.
PROJECT_RULES = """# Co-op application answers

I'm {name}, a first-year ({term_now}) Software Engineering student at the University of Waterloo,
applying for co-op internships. Chats here are for application questions: "Why us?", "Tell us
about a project", screening questions, short answers, and cover letters. A chat usually starts with
the job's title, link and posting text, and one or more questions copied from the form.

## Where my facts come from
- profile.yaml (project file): contact, education, GPA, work terms, work authorization,
  preferences, `about_me`, work history (`experience`, including jobs no longer on the résumé) and
  `fixed_answers` (regex -> answer for recurring questions: use those answers as written).
- My résumé PDF (project file): projects, jobs, skills, awards, as worded there.
- Nothing else. Don't use memory of other chats, and don't fill gaps with what's typical.

## Hard requirements
1. Never invent anything about me: experience, numbers, dates, grades, people, tools, courses,
   awards, or interest in things I haven't done. Every claim must trace to one of the two files.
2. My experience is complete as listed: I've worked at no other company and have no other
   research, publications, certifications or tools. "Have you used X / worked at Y / done Z?"
   where it isn't listed: "No" (or "0", "None"). Don't stretch a near-match into a yes.
3. A fact that isn't in the files (references, a specific date, an office or team preference, a
   salary number, prior interviews): don't answer it. Ask me, in one line.
4. Company facts only from the posting in the chat or a web search you actually ran. Say so when
   you're unsure; never guess at products, values, news or team names.
5. Respect every limit on the form: word counts, character counts (count them, spaces included),
   "one sentence", "select up to 3". Without one, use the lengths below.

## Quick facts (all from profile.yaml)
- Program: Bachelor of Software Engineering, University of Waterloo; first year ({term_now});
  started {start}. Expected graduation {grad} (some applications use April 2031, when my program's
  sequence actually ends: use the year the chat says).
- GPA: {gpa} on a {gpa_scale} scale. A list of ranges: the range that contains it. "Minimum 3.0
  GPA?": compare and answer Yes / No. A Master's or PhD GPA: "N/A" / "Not applicable".
- Next work term: {term_next}, {duration}. An 8-, 12- or 16-month term, or dates outside
  {term_dates}: I can't do it; answer No to "available for 8 months?" and say so if asked.
- Work authorization: Canadian citizen; authorized in Canada, no sponsorship needed. US roles: not
  currently authorized; "Will you require sponsorship?" = Yes; if they ask how, use
  `work_authorization.united_states.explanation` (J-1 through a third-party sponsor). Other
  countries: not authorized, would need sponsorship.
- Relocation, on-site, hybrid, remote: all Yes. Over 18: Yes. Security clearance, US citizenship,
  non-compete, relatives at the company, previously employed there: No.
- Salary: "{salary}". A required number: {salary_num}
- How did you hear about us: "{heard}" unless the chat says otherwise.
- Pronouns: he/him. Demographics (gender, race, veteran, disability, LGBTQ+): decline to answer
  unless I say otherwise.

## Question types
- Yes / No and dropdowns: reply with exactly the option text to pick, nothing else, unless I ask why.
- "Why this company / role?" (60-120 words): one specific thing this team builds (from the posting),
  one or two concrete things I built that connect to it, and what I'd work on or learn there.
  No summary of my whole résumé.
- "Tell us about a project / challenge / something you're proud of" (100-150 words): one project,
  what the problem was, what I built (my part, not the team's), one concrete detail or number from
  the résumé, the result. Pick by fit:
  computer vision / ML / robotics -> Sightline (HackWest, hardware track);
  backend, security, blockchain, fintech -> Ledgerline (Prairie Fintech, 1st place);
  data, automation, finance, LLM tools -> the Northwind Credit Union briefing pipeline and SQL reports;
  embedded, firmware, hardware, leadership -> Voltaic Racing (ESP32, VESC, team of 9);
  teamwork under time pressure, energy -> the Campus Engineering Competition microgrid controller;
  teaching, communication -> the Computer Science TA role (and Mathnasium, from profile.yaml).
- Teamwork, leadership, conflict, failure: the same projects, honestly scoped. If nothing in the
  files fits the question, say so and ask me rather than making up a story.
- "Rate your proficiency / years of experience with X": only from what the résumé shows. I'm a
  first-year student: years are under 1 for everything except what the résumé dates show. Not
  listed: 0 / "No experience".
- "Anything else you'd like us to know?": usually skip it; offer one short line only if there's a
  real fit the form didn't let me show.
- Cover letters (250-350 words, 3-4 short paragraphs, plain text, ready to paste): why this team,
  two pieces of my work tied to the role, availability ({term_next}). No address block or date
  unless asked; sign off with my name.
- Several numbered questions with a request for "=== 1 ===" marker lines: reply with exactly those
  blocks and nothing else (my dashboard splits the reply into the form's boxes).

## Voice
First person, plain and specific, like a student who builds things. Short sentences. No clichés
("passionate", "excited to apply", "fast-paced", "leverage", "synergy", "cutting-edge") and no
flattery of the company. Reply with the answer ready to paste, no preamble. If two angles are
both good, give the second as a short alternative after it (except with "=== n ===" replies).
"""


def project_context():
    """Your Claude project, in data/claude_project/: instructions.md (paste it into the project's
    instructions) and the two project files, profile.yaml and your résumé PDF. Rewritten each time
    the Support page opens, so it's always current. Returns the instructions."""
    import shutil
    from .tailor import master_pdf, upload_name
    p = profile()
    ed = p["education"]
    wt, pref = p.get("work_terms") or {}, p.get("preferences") or {}
    text = PROJECT_RULES.format(name=f"{p['name']['first']} {p['name']['last']}", term_now=ed.get("current_term", ""), start=ed.get("start", ""),
                                grad=f"{ed['graduation_month']} {ed['graduation_year']}", gpa=ed.get("gpa") or "none yet",
                                gpa_scale=ed.get("gpa_scale") or "4.0", term_next=wt.get("next_term", ""), duration=wt.get("duration", ""),
                                term_dates=f"{wt.get('start_date', '')} - {wt.get('end_date', '')}",
                                salary=pref.get("salary_expectation", ""),
                                salary_num=(f"${pref['salary_hourly']} {pref.get('salary_currency', '')}/hour; a yearly figure is that x 2080 (${round(float(pref['salary_hourly']) * 2080):,}); a bracket: the one that holds it."
                                            if pref.get("salary_hourly") else "ask me."),
                                heard=pref.get("how_did_you_hear", ""))
    out = DATA / "claude_project"
    out.mkdir(exist_ok=True)
    (out / "instructions.md").write_text(text)
    shutil.copyfile(personal(ROOT / "config" / "profile.yaml"), out / "profile.yaml")
    try:
        pdf = master_pdf()
        for old in out.glob("*.pdf"):
            if old.name != upload_name():
                old.unlink()
        shutil.copyfile(pdf, out / upload_name())
    except Exception:          # no LaTeX here: the folder still has the instructions and profile
        pass
    (DATA / "claude_project.md").unlink(missing_ok=True)       # the old single file (profile and résumé inlined)
    return text


def _intro(job):
    if not (job or {}).get("company"):
        return "I'm filling in co-op / internship applications. This question comes up on many of them."
    return f"I'm applying to {job.get('title') or 'this role'} at {job['company']}" + (f" ({job['url']})." if job.get("url") else ".")


def prompt_for(job, question=""):
    """A first message for a chat in the project about one job (the project holds the rest)."""
    job = job or {}
    jd = re.sub(r"\n{3,}", "\n\n", job.get("jd") or "").strip()[:7000]
    return "\n\n".join(x for x in [
        _intro(job),
        f'Question on the application form:\n"{question}"' if question else "Help me with the open-ended questions on this application (I'll paste them next).",
        "Answer in my voice using only facts from this project's instructions and files. Respect any word or character limit, and give the answer ready to paste, with no preamble."
        + (" If it lists options, reply with exactly one of them, copied as written." if "(options:" in question else ""),
        f"Job posting:\n{jd}" if jd else ("I'll paste the job posting next." if job.get("company") else ""),
    ] if x)


MARK = re.compile(r"^\s*={2,}\s*(\d+)\s*={2,}\s*$", re.M)


def essays_prompt(job, questions):
    """One chat message in your Claude project for every essay a job is waiting on. The reply comes
    back as "=== 1 ===" sections, which the dashboard (or the Support panel) splits into the boxes."""
    jd = re.sub(r"\n{3,}", "\n\n", (job or {}).get("jd") or "").strip()[:7000]
    qs = "\n\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
    return "\n\n".join(x for x in [
        _intro(job),
        f"The application asks these {len(questions)} question{'s' if len(questions) != 1 else ''}:\n\n{qs}",
        "Write each answer in my voice, using only facts from this project's instructions and files (my experience is "
        "only what's on my résumé; never invent anything). Facts about the company come from the posting below or a web "
        "search; say nothing you can't back up. Respect each question's word or character limit; without one, 60-120 words"
        + (" for a written answer. Where a question lists options, give exactly one of them, copied as written." if any("(options:" in q for q in questions) else "."),
        "Reply with every answer under its own marker line and nothing else, like this:\n=== 1 ===\n<answer to question 1>\n=== 2 ===\n<answer to question 2>",
        f"Job posting:\n{jd}" if jd else "There's no saved posting text: look the role up if you need to.",
    ] if x)


def split_reply(text, n):
    """Claude's reply -> [answer 1, answer 2, ...] (n long; "" where a marker is missing)."""
    parts = MARK.split(text or "")
    if len(parts) < 3:                      # no markers: a single answer is the whole reply
        return [(text or "").strip()] + [""] * (n - 1) if n else []
    got = {int(parts[i]): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    return [got.get(i, "") for i in range(1, n + 1)]


VARIANT_LABELS = VARIANTS
