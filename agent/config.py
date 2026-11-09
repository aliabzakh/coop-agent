import os
import pathlib
import secrets

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)
(DATA / "resumes").mkdir(exist_ok=True)
(DATA / "screenshots").mkdir(exist_ok=True)


def _load(name):
    return yaml.safe_load((ROOT / "config" / name).read_text()) or {}


def profile():
    return _load("profile.yaml")


def targets():
    return _load("targets.yaml")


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
