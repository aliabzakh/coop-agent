"""Cover letters built from your own paragraph library.

Claude writes only the opening paragraph (why this company and role, from a quick web lookup of the
company) and picks which library paragraphs follow, copied word for word from
config/letter_blocks.yaml. So every letter reuses text you approved, and each one costs one short
call. Company research is saved per company, so a second job at the same company doesn't search
again, and the profile + résumé + library sit in a cached prompt prefix.

Drafts live in data/letters/<job_id>.json; the PDF the extension uploads is
data/resumes/<job_id>/cover/resume.pdf, followed by your portfolio's pages (cover_letter.portfolio in
targets.yaml) in cover/with_portfolio.pdf when the two fit under cover_letter.portfolio_max_mb.
"""
import json
import re
import time

import yaml

from . import llm
from .config import DATA, MODEL_SMART, ROOT, profile, targets
from .score import countries

BLOCKS = ROOT / "config" / "letter_blocks.yaml"
LETTERS = DATA / "letters"
COMPANIES = LETTERS / "_companies"
HEADER = BLOCKS.read_text().split("\nblocks:", 1)[0] if BLOCKS.exists() else ""


def settings():
    c = targets().get("cover_letter") or {}
    return {"words": int(c.get("words", 250)), "research": bool(c.get("research", True)),
            "require_approval": bool(c.get("require_approval", False)), "optional": bool(c.get("optional", False))}


# ---------------------------------------------------------------- library
def load_blocks():
    if not BLOCKS.exists():
        return []
    return (yaml.safe_load(BLOCKS.read_text()) or {}).get("blocks") or []


def save_blocks(blocks):
    body = yaml.safe_dump({"blocks": blocks}, sort_keys=False, allow_unicode=True, width=100)
    BLOCKS.write_text((HEADER.rstrip() + "\n\n" if HEADER else "") + body)


def upsert_block(key, title, text, kind="body", tags=None):
    key = re.sub(r"[^a-z0-9_]+", "_", (key or title or "block").lower()).strip("_")[:40] or "block"
    blocks = load_blocks()
    for b in blocks:
        if b["key"] == key:
            b.update(title=title or b.get("title", key), text=text.strip(), kind=kind or b.get("kind", "body"),
                     tags=tags if tags is not None else b.get("tags", []))
            break
    else:
        blocks.append({"key": key, "title": title or key, "kind": kind or "body", "tags": tags or [], "text": text.strip()})
    save_blocks(blocks)
    return key


def delete_block(key):
    save_blocks([b for b in load_blocks() if b["key"] != key])


# ---------------------------------------------------------------- storage
def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:60] or "company"


def get(job_id):
    p = LETTERS / f"{job_id}.json"
    return json.loads(p.read_text()) if p.exists() else None


def put(letter):
    LETTERS.mkdir(parents=True, exist_ok=True)
    letter["updated"] = int(time.time())
    letter["words"] = words(letter["text"])
    (LETTERS / f"{letter['job_id']}.json").write_text(json.dumps(letter, indent=1, ensure_ascii=False))
    return letter


def delete(job_id):
    """Forget the cover letter for one job (its draft and PDF)."""
    import shutil
    (LETTERS / f"{job_id}.json").unlink(missing_ok=True)
    shutil.rmtree(DATA / "resumes" / job_id / "cover", ignore_errors=True)


def all_letters():
    if not LETTERS.exists():
        return []
    out = [json.loads(p.read_text()) for p in LETTERS.glob("*.json")]
    return sorted(out, key=lambda x: -x.get("updated", 0))


def company_notes(company):
    p = COMPANIES / f"{_slug(company)}.json"
    return json.loads(p.read_text()) if p.exists() else None


def words(text):
    return len(re.findall(r"\b[\w'’-]+\b", text or ""))


# ---------------------------------------------------------------- drafting
RULES = """You draft a cover letter for a university co-op student, in his voice. The letter is assembled from:
1. an OPENING paragraph that you write (2-3 sentences, at most {opening_words} words): which role he's
   applying for and one or two specific, true things about the company/team that connect to his work;
2. BODY paragraphs chosen from his LIBRARY by key (they are pasted word for word; you don't rewrite them);
3. one CLOSING paragraph chosen from the library (kind: closing) by key.

Hard rules: use only facts from the PROFILE, RÉSUMÉ and LIBRARY about him; never invent experience,
numbers, enthusiasm for things he hasn't done, or contact with the company. Company facts must come
from the job page or your web search (or COMPANY NOTES when given) and be stated plainly. No clichés
("I am excited to apply", "passionate", "fast-paced"), no flattery.

If you have a web search tool and no COMPANY NOTES are given, run one search about what this company or
team builds (product, technology, recent engineering work) before writing the opening, and base the
opening on what you find; don't mention office locations. The opening must not repeat details that the
chosen body paragraphs already say.

Pick body paragraphs that best match the job; keep the whole letter within {words} words
(opening + body + closing). Prefer 1-3 body paragraphs. Choose the closing that matches where the job is
(Canada / United States / elsewhere).

Reply with one JSON object only:
{{"company_notes": ["short factual note about the company/team, with where it came from", ...],
  "opening": "...", "body": ["library_key", ...], "closing": "library_key"}}"""


def _context(blocks):
    from .answers import resume_text
    p = profile()
    lib = [{"key": b["key"], "kind": b.get("kind", "body"), "title": b.get("title", ""), "text": b["text"]} for b in blocks]
    return (f"PROFILE:\n{p.get('about_me', '')}\n\nRÉSUMÉ:\n{resume_text()[:6000]}\n\n"
            f"LIBRARY (JSON):\n{json.dumps(lib, ensure_ascii=False, indent=0)}")


def _where(job):
    cs = countries(job.get("locations") or [])
    return "canada" if "Canada" in cs else "united states" if "United States" in cs else "other"


def _fallback(job, jd, blocks, budget):
    """No API key: keyword-match library paragraphs and use a plain, fact-only opening."""
    hay = f"{job.get('title', '')} {jd or ''}".lower()
    body = sorted((b for b in blocks if b.get("kind", "body") == "body"),
                  key=lambda b: -sum(t.lower() in hay for t in b.get("tags", [])))
    where = _where(job)
    closing = next((b["key"] for b in blocks if b.get("kind") == "closing" and where in [t.lower() for t in b.get("tags", [])]),
                   next((b["key"] for b in blocks if b.get("kind") == "closing"), None))
    opening = f"I'm applying for the {job.get('title', 'internship')} position at {job.get('company', 'your company')}."
    return {"company_notes": [], "opening": opening, "body": [b["key"] for b in body[:2]], "closing": closing}


def assemble(opening, body_keys, closing_key, blocks, budget):
    by = {b["key"]: b for b in blocks}
    body = [k for k in body_keys if k in by and by[k].get("kind", "body") == "body"]
    closing = by.get(closing_key) or next((b for b in blocks if b.get("kind") == "closing"), None)

    def text(keys):
        return "\n\n".join([opening.strip()] + [by[k]["text"].strip() for k in keys] + ([closing["text"].strip()] if closing else []))

    while len(body) > 1 and words(text(body)) > budget:   # over budget: drop the last-ranked paragraph
        body.pop()
    return text(body), body, closing["key"] if closing else None


def draft(job, jd="", budget=None, research=None, fresh=False):
    """Draft (or redraft) the cover letter for a job and render its PDF. Returns the letter dict."""
    cfg = settings()
    budget = budget or cfg["words"]
    research = cfg["research"] if research is None else research
    blocks = load_blocks()
    if not blocks:
        raise RuntimeError("config/letter_blocks.yaml has no paragraphs")
    jd = jd or job.get("jd") or ""
    notes = None if fresh else company_notes(job.get("company"))
    used_search = False
    if llm.available():
        system = RULES.format(words=budget, opening_words=max(40, budget // 4)) + "\n\n" + _context(blocks)
        user = (f"JOB: {job.get('title')} at {job.get('company')} ({', '.join(job.get('locations') or [])}); "
                f"location group: {_where(job)}\nWORD BUDGET: {budget}\n"
                + (f"COMPANY NOTES (already researched; don't search again):\n- " + "\n- ".join(notes["notes"]) + "\n" if notes else "")
                + f"JOB PAGE (excerpt):\n{jd[:5000]}")
        tools = [llm.WEB_SEARCH] if research and not notes and job.get("company") else None
        used_search = bool(tools)
        plan = llm.complete_json(system, user, model=MODEL_SMART, max_tokens=1500, tools=tools, cache=True)
        used_search = bool(tools) and llm.LAST.get("searched")
    else:
        plan = _fallback(job, jd, blocks, budget)
    text, body, closing = assemble(plan.get("opening", ""), plan.get("body") or [], plan.get("closing"), blocks, budget)
    new_notes = [n for n in plan.get("company_notes") or [] if isinstance(n, str) and n.strip()]
    if new_notes and not notes and used_search and job.get("company"):   # only keep notes backed by a real search
        COMPANIES.mkdir(parents=True, exist_ok=True)
        (COMPANIES / f"{_slug(job['company'])}.json").write_text(json.dumps(
            {"company": job["company"], "notes": new_notes[:8], "updated": int(time.time())}, indent=1, ensure_ascii=False))
    old = get(job["id"]) or {}
    letter = put({"job_id": job["id"], "company": job.get("company"), "title": job.get("title"), "url": job.get("url"),
                  "opening": plan.get("opening", "").strip(), "body": body, "closing": closing, "text": text,
                  "budget": budget, "status": "draft", "researched": used_search,
                  "reused_notes": bool(notes), "created": old.get("created") or int(time.time())})
    render(letter)
    return letter


def save_text(job_id, text, status=None):
    """Your edits from the dashboard: replace the text (and optionally approve), re-render the PDF."""
    letter = get(job_id)
    if not letter:
        raise KeyError(job_id)
    letter["text"] = re.sub(r"\n{3,}", "\n\n", text.strip())
    letter["edited"] = True
    if status in ("draft", "approved"):
        letter["status"] = status
    put(letter)
    render(letter)
    return letter


# ---------------------------------------------------------------- PDF
def _esc(s):
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
           "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(rep.get(ch, ch) for ch in s)


def render(letter):
    from .tailor import compile_pdf
    p = profile()
    name = f"{p['name']['first']} {p['name']['last']}"
    c = p["contact"]
    paras = "\n\n".join(_esc(x.strip()) for x in letter["text"].split("\n\n") if x.strip())
    tex = (r"\documentclass[11pt,letterpaper]{article}\usepackage[margin=1in]{geometry}\usepackage[T1]{fontenc}"
           r"\usepackage[utf8]{inputenc}\usepackage{lmodern}\usepackage{microtype}\setlength{\parskip}{9pt}"
           r"\setlength{\parindent}{0pt}\pagenumbering{gobble}\begin{document}"
           + f"\\textbf{{\\large {_esc(name)}}}\\\\ {_esc(c.get('school_email') or c['email'])} \\textbar{{}} {_esc(c['phone'])} \\textbar{{}} {_esc(c['github'])}\n\n"
           + f"{time.strftime('%B %-d, %Y')}\n\nDear {_esc(letter.get('company') or '')} Hiring Team,\n\n{paras}\n\n"
           + f"Sincerely,\\\\ {_esc(name)}\n\\end{{document}}\n")
    return compile_pdf(tex, DATA / "resumes" / letter["job_id"] / "cover")


def _portfolio_cfg():
    c = targets().get("cover_letter") or {}
    return c.get("portfolio"), float(c.get("portfolio_max_mb", 5))


def portfolio_pdf():
    """The portfolio to send after each cover letter (cover_letter.portfolio in targets.yaml, e.g.
    ~/Desktop/Resume/portfolio/portfolio.tex), linked like the résumé: the PDF your editor built from that
    .tex (build/portfolio.pdf or portfolio.pdf next to it, whichever is newer), else one compiled here when
    the .tex was saved after the last build; if that fails, the last build. None when it isn't set up."""
    import pathlib
    import shutil
    import subprocess
    src, _ = _portfolio_cfg()
    if not src:
        return None
    src = pathlib.Path(str(src)).expanduser()
    if src.suffix.lower() == ".pdf":
        return src if src.is_file() else None
    try:
        if not src.is_file():
            return None
    except OSError:
        return None
    built = [x for x in (src.parent / "build" / f"{src.stem}.pdf", src.with_suffix(".pdf")) if x.is_file()]
    built = max(built, key=lambda x: x.stat().st_mtime) if built else None
    if built and built.stat().st_mtime >= src.stat().st_mtime:
        return built
    out = DATA / "portfolio"
    pdf = out / f"{src.stem}.pdf"
    if pdf.exists() and pdf.stat().st_mtime >= src.stat().st_mtime:
        return pdf
    try:                      # compiled from its own folder so images/ resolve; the PDF lands in data/portfolio
        out.mkdir(parents=True, exist_ok=True)
        cmd = (["tectonic", "-o", str(out), src.name] if shutil.which("tectonic") else
               ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", f"-outdir={out}", src.name])
        subprocess.run(cmd, cwd=src.parent, capture_output=True, timeout=300)
    except Exception as e:
        print("portfolio:", repr(e))
    return pdf if pdf.exists() and pdf.stat().st_mtime >= src.stat().st_mtime else built


def upload_pdf(letter_pdf):
    """What a cover letter upload sends: the letter, then the portfolio's pages, in one PDF
    (cover/with_portfolio.pdf, rebuilt when either changes). The letter alone when there's no portfolio,
    the two together come to more than cover_letter.portfolio_max_mb, or merging fails."""
    import pathlib
    letter_pdf = pathlib.Path(letter_pdf)
    folio = portfolio_pdf()
    _, max_mb = _portfolio_cfg()
    if not folio or not letter_pdf.exists():
        return letter_pdf
    limit = max_mb * 1024 * 1024
    if letter_pdf.stat().st_size + folio.stat().st_size > limit:
        return letter_pdf
    out = letter_pdf.parent / "with_portfolio.pdf"
    if out.exists() and out.stat().st_mtime >= max(letter_pdf.stat().st_mtime, folio.stat().st_mtime):
        return out if out.stat().st_size <= limit else letter_pdf
    try:
        from pypdf import PdfWriter
        w = PdfWriter()
        w.append(str(letter_pdf))
        w.append(str(folio))
        tmp = out.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            w.write(f)
        tmp.replace(out)
    except Exception as e:
        print("portfolio merge:", repr(e))
        return letter_pdf
    return out if out.stat().st_size <= limit else letter_pdf


def pdf_for(job, jd=""):
    """What the form upload uses: the saved letter's PDF, drafting one first if there isn't one."""
    letter = get(job["id"]) or draft(job, jd)
    if settings()["require_approval"] and letter.get("status") != "approved":
        raise RuntimeError("cover letter waiting for your approval in the dashboard")
    pdf = DATA / "resumes" / job["id"] / "cover" / "resume.pdf"
    return pdf if pdf.exists() else render(letter)
