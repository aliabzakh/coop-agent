"""Model calls, via the Claude API."""
import json
import os
import re

from .config import EFFORT, MODEL_SMART

# Current Claude models think before answering, and that thinking counts against
# max_tokens. This is extra room on top of the answer itself. It's only a ceiling:
# you pay for the tokens actually used.
THINKING_ROOM = 6000


def available():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


LAST = {"searched": False, "usage": None}   # details of the most recent call

# Claude's own web search, run on Anthropic's side (used by the dashboard's "Suggest" button).
WEB_SEARCH = {"type": "web_search_20260209", "name": "web_search", "max_uses": 3}


def system_blocks(system, cache=False):
    """The system prompt as content blocks. A list of strings becomes one block each, so the part
    that never changes (rules, profile, résumé) goes first and stays cached when a later part
    (your saved answers, which grow all the time) changes. Each block is its own cache breakpoint."""
    parts = [system] if isinstance(system, str) else [x for x in system if x]
    mark = {"cache_control": {"type": "ephemeral", "ttl": "1h"}} if cache else {}
    return [{"type": "text", "text": t, **mark} for t in parts[:4]]


def complete(system, user, model=MODEL_SMART, max_tokens=2000, tools=None, cache=False, effort=None, schema=None):
    """One Claude call. `cache=True` marks the system prompt (profile + résumé) for prompt
    caching, so repeat calls within the hour pay ~10% for that part. `system` is text or a list
    of texts, stable parts first (see system_blocks). `user` is text or a list of content
    blocks (e.g. a screenshot plus text). `schema` forces a JSON reply."""
    import anthropic
    client = anthropic.Anthropic()
    sys_block = system_blocks(system, cache)
    messages = [{"role": "user", "content": user}]
    output_config = {"effort": effort or EFFORT}
    if schema:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    kwargs = dict(model=model, max_tokens=max_tokens + THINKING_ROOM, system=sys_block,
                  output_config=output_config, messages=messages)
    if tools:
        kwargs["tools"] = tools
    for _ in range(3):                      # server tools can pause a long turn; resume it
        if model.startswith("claude-sonnet"):
            # If a request is ever declined by a safety check, retry it on Anthropic's recommended model.
            msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        else:
            msg = client.messages.create(**kwargs)
        if msg.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": msg.content})
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    # Whether a web search really ran during this call (across any resumed turns).
    LAST["searched"] = any(getattr(b, "type", "") == "web_search_tool_result"
                           for m in [*(x["content"] for x in messages if x["role"] == "assistant"), msg.content] for b in m)
    LAST["usage"] = getattr(msg, "usage", None)
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    if not text.strip():
        raise RuntimeError(f"Claude returned no answer (stop_reason={msg.stop_reason})")
    return text


def complete_json(system, user, model=MODEL_SMART, max_tokens=2000, **kw):
    note = "Reply with a single JSON object and nothing else."
    system = system + "\n" + note if isinstance(system, str) else [system[0] + "\n" + note, *system[1:]]
    text = complete(system, user, model, max_tokens, **kw)
    # the first JSON object in the reply; anything after it (a second object, a note) is ignored
    start = text.find("{")
    if start < 0:
        raise ValueError(f"no JSON in model reply: {text[:200]}")
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0]
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text[start:], re.S)
        if not m:
            raise ValueError(f"no JSON in model reply: {text[:200]}")
        return json.loads(m.group(0))
