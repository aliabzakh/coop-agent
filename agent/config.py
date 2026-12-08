import os
import pathlib
import secrets

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
(DATA / "resumes").mkdir(exist_ok=True)
(DATA / "screenshots").mkdir(exist_ok=True)


# Your own profile.yaml, letter_blocks.yaml and resume/master.tex are gitignored; the repo ships
# *.example.* copies. A file of yours is used when it's there, the example when it isn't.
# COOP_AGENT_EXAMPLE=1 (the tests) always uses the examples, so results don't depend on your data.
EXAMPLE_ONLY = os.environ.get("COOP_AGENT_EXAMPLE") == "1"


def personal(path):
    """Your copy of a gitignored personal file, or its .example copy when yours isn't there."""
    path = pathlib.Path(path)
    ex = path.with_name(f"{path.stem}.example{path.suffix}")
    return ex if ex.exists() and (EXAMPLE_ONLY or not path.exists()) else path


def _load(name):
    return yaml.safe_load(personal(ROOT / "config" / name).read_text()) or {}


def profile():
    return _load("profile.yaml")


def targets():
    return _load("targets.yaml")


BLENDED_ATS = ["greenhouse", "lever", "ashby", "workday"]
LOOKS = {"greenhouse": 1, "lever": 1, "ashby": 1, "workday": 3}


def claude_settings():
    """targets.yaml -> claude: when Claude is called (see the comments there)."""
    c = targets().get("claude") or {}
    return {"looks": {**LOOKS, **{str(k).lower(): int(v) for k, v in (c.get("looks") or {}).items()}},
            "look_tries_fix": bool(c.get("look_tries_fix", True)),
            "written_answers": bool(c.get("written_answers", False)),
            "factual_answers": bool(c.get("factual_answers", True)),
            "self_answer": bool(c.get("self_answer", False))}


def blended_ats():
    return [str(a).lower() for a in (targets().get("blended_ats") or BLENDED_ATS)]


def looks_for(ats):
    """Claude looks allowed on one job, in total. Only Blended's hiring systems get any."""
    ats = (ats or "").lower()
    return claude_settings()["looks"].get(ats, 0) if ats in blended_ats() else 0


def resume_variant():
    v = str((targets().get("resume") or {}).get("variant", "regular")).strip().lower()
    return "2031" if v == "2031" else "regular"


BLOCK_NOTE = "# Companies you blocked from the dashboard (exact names, any case). Delete a line to unblock.\n"


def block_company(name, on=True):
    """Add (or remove) a company in targets.yaml -> blocked_companies, keeping your comments."""
    import json
    p = ROOT / "config" / "targets.yaml"
    text = p.read_text()
    line = f"  - {json.dumps(name.strip(), ensure_ascii=False)}\n"
    if on:
        if "\nblocked_companies:" not in text:
            text = text.rstrip("\n") + "\n\n" + BLOCK_NOTE + "blocked_companies:\n"
        elif name.strip().lower() in {str(x).strip().lower() for x in targets().get("blocked_companies") or []}:
            return
        text = text.replace("\nblocked_companies:\n", "\nblocked_companies:\n" + line, 1)
    else:
        lines = text.splitlines(keepends=True)
        text = "".join(l for l in lines if not (l.startswith("  - ") and l[4:].strip().strip('"').lower() == name.strip().lower()))
    p.write_text(text)


def _load_env():
    env = DATA / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_env()


def token():
    """Shared secret between the extension and the local server."""
    p = DATA / "token"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(24))
        p.chmod(0o600)
    return p.read_text().strip()


MODEL_SMART = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")      # screening answers, cover letters
MODEL_FAST = os.environ.get("AGENT_MODEL_FAST", "claude-haiku-5-5")  # résumé tailoring (about 20x cheaper)
# How hard the model thinks before answering: low | medium | high. Thinking is billed
# as output tokens, so "low" keeps costs down; raise it if answers look sloppy.
EFFORT = os.environ.get("AGENT_EFFORT", "low")
# The form navigator (Claude looking at the page and deciding the next clicks) needs more
# judgment than a single answer, so it thinks a little harder by default.
NAV_EFFORT = os.environ.get("AGENT_NAV_EFFORT", "medium")
