"""Tailor the résumé to a job by re-ordering and selecting what's already true in master.tex.

By default every application gets the master résumé as you wrote it. A tailored copy is only
built when you ask for one (the dashboard's "Tailor résumé" button, or `python -m agent tailor
JOB_ID`), or for every job when `resume.tailor: true` in targets.yaml.

The agent never writes new bullets or new skills. It can:
  * reorder the movable sections (Projects / Experience / Extracurricular),
  * reorder entries inside a section and bullets inside an entry,
  * drop at most one weak bullet per entry,
  * reorder items inside each Skills line.
Everything else in master.tex is copied verbatim, so the output is always something you wrote.
"""
import json
import pathlib
import re
import shutil
import subprocess

from . import llm
from .config import DATA, EXAMPLE_ONLY, MODEL_FAST, ROOT, personal, profile, resume_variant, targets

MASTER = personal(ROOT / "resume" / "master.tex")   # used only when the résumé you edit (resume.files) isn't there


def source_tex(variant=None):
    """The .tex you edit for this variant (targets.yaml -> resume.files, e.g. ~/Desktop/Resume/Resume_2030.tex),
    or resume/master.tex when that file can't be found."""
    variant = variant or resume_variant()
    files = {str(k): v for k, v in ((targets().get("resume") or {}).get("files") or {}).items()}
    if files.get(variant) and not EXAMPLE_ONLY:
        p = pathlib.Path(str(files[variant])).expanduser()
        try:
            if p.is_file():
                return p
        except OSError:          # no access to that folder: use the copy here
            pass
    return MASTER


def master_tex(variant=None):
    """The résumé's LaTeX for this variant. With only master.tex to go on, the 2031 copy changes just
    the education line's "Expected 20xx"."""
    variant = variant or resume_variant()
    p = source_tex(variant)
    tex = p.read_text()
    if p == MASTER and variant == "2031":
        tex = re.sub(r"\{Expected \d{4}\}", "{Expected 2031}", tex)
    return tex


def built_pdf(variant=None):
    """The PDF your editor built from that .tex (LaTeX Workshop puts it in build/ next to it), if it's
    there. Returns (path, current): current is False when the .tex was saved after the last build."""
    src = source_tex(variant)
    if src == MASTER:
        return None, False
    pdfs = [x for x in (src.parent / "build" / f"{src.stem}.pdf", src.with_suffix(".pdf")) if x.is_file()]
    if not pdfs:
        return None, False
    pdf = max(pdfs, key=lambda x: x.stat().st_mtime)
    return pdf, pdf.stat().st_mtime >= src.stat().st_mtime
FIXED_SECTIONS = {"Education", "Skills"}


# ---------------------------------------------------------------- parsing
def _first_brace_arg(s):
    s = re.sub(r"^\\(project|role)(\[[^\]]*\])?", "", s)
    depth, out = 0, []
    for ch in s:
        if ch == "{":
            depth += 1
            if depth == 1:
                continue
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        if depth >= 1:
            out.append(ch)
    return re.sub(r"\\textbf\{([^}]*)\}|--.*", r"\1", "".join(out)).strip()


def parse(tex):
    pre, body = tex.split("\\begin{document}", 1)
    body = body.rsplit("\\end{document}", 1)[0]
    parts = re.split(r"(?m)^(\\section\{[^}]*\})[ \t]*\n", body)
    doc = {"preamble": pre, "header": parts[0], "sections": []}
    for i in range(1, len(parts), 2):
        cmd, content = parts[i], parts[i + 1]
        name = re.match(r"\\section\{([^}]*)\}", cmd).group(1)
        sec = {"name": name, "cmd": cmd, "raw": content, "entries": [], "skills": None}
        starts = [m.start() for m in re.finditer(r"(?m)^\\(project|role)\b", content)]
        if name in FIXED_SECTIONS or not starts:
            if name == "Skills":
                sec["skills"] = _parse_skills(content)
        else:
            sec["intro"] = content[:starts[0]]
            for n, (a, b) in enumerate(zip(starts, starts[1:] + [len(content)])):
                chunk = re.sub(r"\s*(\\vspace\{5pt\}\s*)+$", "", content[a:b].rstrip())
                eid = f"{name[:4].lower()}{n + 1}"
                sec["entries"].append(_parse_entry(eid, chunk))
        doc["sections"].append(sec)
    return doc


def _parse_entry(eid, chunk):
    m = re.search(r"\\begin\{itemize\}(\[[^\]]*\])?\s*\n(.*?)\\end\{itemize\}", chunk, re.S)
    if not m:
        return {"id": eid, "name": _first_brace_arg(chunk), "head": chunk, "open": "", "bullets": [], "tail": ""}
    items = [x.rstrip() for x in re.split(r"(?m)^\s*\\item\s+", m.group(2)) if x.strip()]
    return {
        "id": eid, "name": _first_brace_arg(chunk),
        "head": chunk[:m.start()], "open": "\\begin{itemize}" + (m.group(1) or ""),
        "bullets": [{"id": f"{eid}.{k + 1}", "tex": t} for k, t in enumerate(items)],
        "tail": chunk[m.end():],
    }


def _parse_skills(content):
    m = re.search(r"(\\begin\{itemize\}(\[[^\]]*\])?)\s*\n(.*?)\\end\{itemize\}", content, re.S)
    lines = []
    for item in re.split(r"(?m)^\s*\\item\s+", m.group(3)):
        item = item.strip()
        if not item:
            continue
        lm = re.match(r"(\\textbf\{([^}]*?):?\}:?)\s*(.*)", item, re.S)
        lines.append({"label": lm.group(2).replace("\\&", "&").rstrip(":"), "lead": lm.group(1),
                      "items": [x.strip() for x in lm.group(3).split(",")]})
    return {"open": m.group(1), "before": content[:m.start()], "after": content[m.end():], "lines": lines}


def plain(tex):
    t = re.sub(r"\\(textbf|textit|href\{[^}]*\})\{([^}]*)\}", r"\2", tex)
    # spacing commands and escaped symbols as plain text ("$\\sim$1\\,hr" -> "~1 hr", "\\%" -> "%"): forms
    # like Workday refuse a backslash
    t = t.replace("\\,", " ").replace("\\ ", " ").replace("~", " ")
    t = re.sub(r"\$\\sim\$", "~", t)
    t = re.sub(r"\\([%&#$_])", r"\1", t)
    t = t.replace("---", "—").replace("--", "–")
    t = re.sub(r"\\[a-zA-Z]+(\[[^\]]*\])?|[{}$]", " ", t)
    return re.sub(r"\s+([).,;:])", r"\1", re.sub(r"\s+", " ", t)).strip()


# ---------------------------------------------------------------- rendering
def render(doc, choice=None):
    choice = choice or {}
    secs = {s["name"]: s for s in doc["sections"]}
    movable = [s["name"] for s in doc["sections"] if s["entries"]]
    order = [n for n in choice.get("section_order", []) if n in movable]
    order += [n for n in movable if n not in order]
    if "Projects" in order:  # projects always lead; the model only reorders what follows
        order.remove("Projects")
        order.insert(0, "Projects")
    out_names, it = [], iter(order)
    for s in doc["sections"]:
        out_names.append(next(it) if s["entries"] else s["name"])

    out = [doc["preamble"], "\\begin{document}", doc["header"]]
    for name in out_names:
        s = secs[name]
        out.append(s["cmd"] + "\n")
        if s["skills"]:
            sk = s["skills"]
            lines = []
            for ln in sk["lines"]:
                want = choice.get("skills", {}).get(ln["label"], [])
                items = [x for x in want if x in ln["items"]] + [x for x in ln["items"] if x not in want]
                lines.append(f"  \\item {ln['lead']} {', '.join(items)}")
            out.append(sk["before"] + sk["open"] + "\n" + "\n".join(lines) + "\n\\end{itemize}" + sk["after"])
        elif s["entries"]:
            ids = [e["id"] for e in s["entries"]]
            eorder = [i for i in choice.get("entry_order", {}).get(name, []) if i in ids]
            eorder += [i for i in ids if i not in eorder]
            by_id = {e["id"]: e for e in s["entries"]}
            chunks = []
            for eid in eorder:
                e = by_id[eid]
                if not e["bullets"]:
                    chunks.append(e["head"])
                    continue
                bmap = {b["id"]: b for b in e["bullets"]}
                want = [b for b in choice.get("bullets", {}).get(eid, []) if b in bmap]
                if not want:
                    want = list(bmap)
                elif len(bmap) - len(want) > 1:          # at most one bullet dropped
                    want += [b for b in bmap if b not in want][: len(bmap) - len(want) - 1]
                body = "\n".join(f"  \\item {bmap[b]['tex']}" for b in want)
                chunks.append(f"{e['head']}{e['open']}\n{body}\n\\end{{itemize}}{e['tail']}")
            out.append(s.get("intro", "") + "\n\n\\vspace{5pt}\n".join(chunks) + "\n\n")
        else:
            out.append(s["raw"])
    out.append("\\end{document}\n")
    return "".join(out)


# ---------------------------------------------------------------- choosing
def _words(text):
    return set(re.findall(r"[a-z][a-z0-9+#.]{1,}", text.lower()))


def heuristic_choice(doc, jd):
    """No-API fallback: keyword overlap ordering."""
    jw = _words(jd)
    score = lambda t: len(_words(plain(t)) & jw)
    choice = {"entry_order": {}, "skills": {}, "section_order": []}
    sec_scores = {}
    for s in doc["sections"]:
        if s["entries"]:
            ranked = sorted(s["entries"], key=lambda e: -score(e["head"] + " ".join(b["tex"] for b in e["bullets"])))
            choice["entry_order"][s["name"]] = [e["id"] for e in ranked]
            sec_scores[s["name"]] = max(score(e["head"] + " ".join(b["tex"] for b in e["bullets"])) for e in s["entries"])
        if s["skills"]:
            for ln in s["skills"]["lines"]:
                choice["skills"][ln["label"]] = sorted(ln["items"], key=lambda x: -(plain(x).lower() in jd.lower()))
    movable = [s["name"] for s in doc["sections"] if s["entries"]]
    choice["section_order"] = sorted(movable, key=lambda n: (n.startswith("Extra"), -sec_scores.get(n, 0)))
    choice["note"] = "keyword-overlap ordering (no API key)"
    return choice


def llm_choice(doc, job, jd):
    catalog = []
    for s in doc["sections"]:
        if s["entries"]:
            catalog.append(f"## Section: {s['name']}")
            for e in s["entries"]:
                catalog.append(f"[{e['id']}] {plain(e['head'])}")
                catalog += [f"   ({b['id']}) {plain(b['tex'])}" for b in e["bullets"]]
        if s["skills"]:
            catalog.append("## Skills")
            catalog += [f"{ln['label']}: {', '.join(plain(x) for x in ln['items'])}" for ln in s["skills"]["lines"]]
    system = (
        "You tailor a one-page student résumé to a job WITHOUT changing any wording. You may only reorder "
        "sections, entries and bullets, drop at most one weak bullet per entry, and reorder items within a "
        "skills line, so the most relevant evidence for THIS job is read first. Keep Extracurricular last "
        "unless it is clearly the most relevant. Use the exact ids and skill strings given.")
    user = (
        f"JOB: {job.get('title')} at {job.get('company')}\n\nJOB DESCRIPTION:\n{jd[:7000]}\n\nRÉSUMÉ ITEMS:\n"
        + "\n".join(catalog)
        + '\n\nReturn {"section_order": [section names], "entry_order": {section: [entry ids]}, '
          '"bullets": {entry id: [bullet ids in order]}, "skills": {skills label: [items in order]}, '
          '"note": "one short line on what you emphasised"}')
    choice = llm.complete_json(system, user, model=MODEL_FAST, max_tokens=1500)
    # map plain skill names back to their tex spelling
    for s in doc["sections"]:
        if s["skills"]:
            for ln in s["skills"]["lines"]:
                want = choice.get("skills", {}).get(ln["label"], [])
                lookup = {plain(x): x for x in ln["items"]}
                choice.setdefault("skills", {})[ln["label"]] = [lookup[w] for w in want if w in lookup]
    return choice


# ---------------------------------------------------------------- build
def compile_pdf(tex, outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "resume.tex").write_text(tex)
    if shutil.which("tectonic"):
        cmd = ["tectonic", "--keep-logs", "resume.tex"]
    else:
        cmd = ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", "resume.tex"]
    r = subprocess.run(cmd, cwd=outdir, capture_output=True, text=True, timeout=180)
    pdf = outdir / "resume.pdf"
    if r.returncode != 0 or not pdf.exists():
        raise RuntimeError("LaTeX failed:\n" + (r.stdout + r.stderr)[-2000:])
    return pdf


def page_count(pdf):
    from pypdf import PdfReader
    return len(PdfReader(str(pdf)).pages)


def upload_name():
    p = profile()["name"]
    return f"{p['first']}_{p['last']}_Resume.pdf"


VARIANTS = {"regular": "Your résumé as written (graduating 2030)", "2031": "Same résumé, graduating 2031"}


def variant_tex(variant="regular"):
    return master_tex(variant)


def master_pdf(variant=None):
    """The résumé to upload: the PDF your editor built (always the latest you saved and built), else one
    compiled here from the same .tex. A .tex saved after its last build is compiled here; if that fails,
    the last build is used."""
    variant = variant or resume_variant()
    built, current = built_pdf(variant)
    if built and current:
        return built
    src = source_tex(variant)
    out = DATA / "resumes" / ("_master" if variant == "regular" else f"_master_{variant}")
    pdf = out / "resume.pdf"
    made_from = (out / "source").read_text() if (out / "source").exists() else ""
    stale = not pdf.exists() or made_from != str(src) or pdf.stat().st_mtime < src.stat().st_mtime
    if stale:
        try:
            compile_pdf(master_tex(variant), out)
            (out / "source").write_text(str(src))
        except Exception:
            if built:
                return built
            raise
    return pdf


def tailoring_on():
    """targets.yaml -> resume.tailor: true tailors every job (costs one Claude call each)."""
    return bool((targets().get("resume") or {}).get("tailor", False))


def _requested(job_id):
    return DATA / "resumes" / job_id / "requested"


def is_tailored(job_id):
    """Does this job upload its own tailored copy instead of the master?"""
    out = DATA / "resumes" / job_id
    return (out / "resume.pdf").exists() and (tailoring_on() or _requested(job_id).exists())


def resume_for(job_id):
    """The PDF to upload for this job: a tailored copy you asked for, else the master résumé."""
    return DATA / "resumes" / job_id / "resume.pdf" if is_tailored(job_id) else master_pdf()


def use_master(job_id):
    """Go back to the master résumé for this job."""
    _requested(job_id).unlink(missing_ok=True)


def tailor(job, jd, force=False):
    """Return (pdf_path, note). The master résumé unless this job was tailored on request
    (force=True does that now) or tailoring is on for every job. Falls back to the master on
    any failure."""
    out = DATA / "resumes" / job["id"]
    if not (force or tailoring_on() or _requested(job["id"]).exists()):
        return master_pdf(), "master résumé"
    pdf = out / "resume.pdf"
    if pdf.exists() and pdf.stat().st_mtime >= source_tex().stat().st_mtime:
        if force:
            _requested(job["id"]).touch()
        return pdf, (out / "note.txt").read_text() if (out / "note.txt").exists() else ""
    doc = parse(master_tex())
    try:
        choice = llm_choice(doc, job, jd) if (llm.available() and jd) else heuristic_choice(doc, jd or job.get("title", ""))
        pdf = compile_pdf(render(doc, choice), out)
        if page_count(pdf) != 1:
            raise RuntimeError("tailored résumé ran past one page")
        note = choice.get("note", "")
        (out / "note.txt").write_text(note)
        (out / "choice.json").write_text(json.dumps(choice, indent=1))
        if force:
            _requested(job["id"]).touch()
        return pdf, note
    except Exception as e:
        return master_pdf(), f"used master résumé ({e.__class__.__name__}: {str(e)[:120]})"


# ---------------------------------------------------------------- cover letter (only when a form requires one)
def cover_letter(job, jd):
    """Built from your paragraph library; see agent/letters.py."""
    from . import letters
    return letters.pdf_for(job, jd)
