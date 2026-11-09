// Runs inside the application page. Two passes:
//  1. Rules: reads the form, asks the local agent for a fill plan, fills it like a person
//     would (one field at a time, real input events) and uploads the résumé.
//  2. Claude: looks at the page (fields, buttons, errors, screenshot) and does what the rules
//     couldn't — finding the form, "Next" pages, odd widgets, fixing errors — until only the
//     final Submit is left. Then it submits (Auto mode, easy ATSs) or leaves the tab waiting
//     for you in the agent's window.
// It never touches CAPTCHAs, never signs in, and never presses the final Submit on Claude's say-so.
// A banner at the top right of the page says what it's doing.
(() => {
  if (window.__caLoaded && window.__caAlive?.()) return;   // a working copy is already here
  window.__caLoaded = true;

  // When the extension is reloaded or updated, a script already running in a tab loses its
  // connection ("Extension context invalidated"). This copy then stops quietly; the reloaded
  // extension injects a fresh copy into the tabs it was tracking and carries on there.
  const GEN = Date.now() + "-" + Math.random().toString(36).slice(2);
  document.documentElement.dataset.caGen = GEN;          // the newest copy on this page owns the banner
  let orphaned = false;
  const alive = () => !orphaned && !!chrome.runtime?.id;
  window.__caAlive = alive;
  function orphan() {
    if (orphaned) return;
    orphaned = true;
    if (document.documentElement.dataset.caGen !== GEN) return;   // a newer copy has taken over
    const b = document.getElementById("__ca_status");
    if (b) b.textContent = "Co-op Agent was updated and lost track of this tab. Finish it yourself (then \"I applied\" in the dashboard), or Retry it there.";
  }

  // Chrome slows timers on pages whose window is hidden behind yours (down to once a minute),
  // which showed up as random pauses. While the page is hidden, waits are timed by the
  // extension's background worker instead, which Chrome doesn't slow down.
  const pageSleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const sleep = (ms) => (document.hidden && !window.__caNoLayout && alive()
    ? new Promise((r) => { try { chrome.runtime.sendMessage({ type: "sleep", ms }, () => r()); } catch (_) { orphan(); pageSleep(ms).then(r); } })
    : pageSleep(ms));
  const jitter = (a, b) => sleep(a + Math.random() * (b - a));
  const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9+#' ]+/g, " ").replace(/\s+/g, " ").trim();
  const send = (msg) => new Promise((res) => {
    if (!alive()) { orphan(); return res({ error: "extension reloaded" }); }
    try { chrome.runtime.sendMessage(msg, (r) => res(r || {})); }
    catch (_) { orphan(); res({ error: "extension reloaded" }); }
  });
  const text = (el) => (el?.innerText || el?.textContent || "").replace(/\s+/g, " ").trim();
  const pageText = () => (document.body?.innerText ?? document.body?.textContent ?? "");
  const visible = (el) => !!el && (window.__caNoLayout || el.getClientRects().length > 0) && getComputedStyle(el).visibility !== "hidden";

  const CONFIRM = /thank(s| you) for (applying|your application|your interest|submitting)|application (has been |was )?(successfully )?(submitted|received)|we('ve| have) received your application|successfully submitted|application complete/i;
  const SKIP_INPUT = /^(hidden|submit|button|reset|image|search|password)$/i;

  // ------------------------------------------------------------------ labels
  function cleanLabel(s) {
    return String(s || "").replace(/\s*[*✱]\s*/g, " ").replace(/\(required\)|\(optional\)/gi, "").replace(/\s+/g, " ").trim().slice(0, 300);
  }
  function containerOf(el) {
    return el.closest(".application-question, [class*='question' i], [data-qa*='question'], fieldset, .field, .form-group, .form-field")
      || el.closest("[class*='field' i], li") || el.parentElement;
  }
  function labelFor(el) {
    const by = el.getAttribute("aria-labelledby");
    if (by) { const t = by.split(/\s+/).map((id) => text(document.getElementById(id))).join(" "); if (t) return t; }
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l && text(l)) return text(l); }
    const wrap = el.closest("label"); if (wrap && text(wrap) && el.type !== "radio") return text(wrap);
    const c = containerOf(el);
    if (c) {
      const l = [...c.querySelectorAll("legend, label, [class*='label' i], [class*='title' i], h3, h4")].find((x) => !x.querySelector("input, select, textarea") && text(x));
      if (l) return text(l);
    }
    return el.getAttribute("aria-label") || el.placeholder || el.name || "";
  }
  function isRequired(el, label) {
    return el.required || el.getAttribute("aria-required") === "true" || /[*✱]/.test(label) ||
      !!containerOf(el)?.querySelector("[class*='required' i], abbr[title*='required' i]");
  }
  function optionLabel(input) {
    if (input.id) { const l = document.querySelector(`label[for="${CSS.escape(input.id)}"]`); if (l) return text(l); }
    return text(input.closest("label")) || input.value;
  }

  // ------------------------------------------------------------------ read the form
  let REG = {};
  function isCombo(el) {
    return el.getAttribute("role") === "combobox" || /select__input|react-select/i.test(el.className + " " + el.id);
  }
  async function comboOptions(el) {
    await openCombo(el);
    await sleep(350);
    const opts = listOptions(el).map(text).filter(Boolean).slice(0, 80);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    el.blur();
    return opts;
  }
  function listOptions(el) {
    const lb = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
    const root = (lb && document.getElementById(lb)) || document;
    return [...root.querySelectorAll("[role='option'], .select__option, [id*='-option-']")].filter(visible);
  }
  async function openCombo(el) {
    el.focus();
    const ctl = el.closest(".select__control, [class*='control' i]") || el;
    ctl.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", code: "ArrowDown", keyCode: 40, bubbles: true }));
  }

  async function collect({ withOptions = true } = {}) {
    REG = {};
    const fields = [];
    let i = 0;
    const groups = {};
    for (const el of document.querySelectorAll("input, textarea, select")) {
      if (SKIP_INPUT.test(el.type || "")) continue;
      if (el.closest("[data-ca-ignore], nav, header, footer")) continue;
      if (el.type !== "file" && !visible(el) && !(el.type === "radio" || el.type === "checkbox")) continue;
      const label = labelFor(el);
      if (el.type === "radio" || (el.type === "checkbox" && el.name && document.querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`).length > 1)) {
        const gk = el.type + ":" + (el.name || label);
        if (!groups[gk]) {
          const c = containerOf(el.closest("fieldset") || el);
          const q = el.closest("fieldset")?.querySelector("legend") || [...(c?.querySelectorAll("legend, label, [class*='label' i], [class*='title' i]") || [])].find((x) => !x.querySelector("input"));
          groups[gk] = { key: "ca" + i++, type: el.type, label: cleanLabel(text(q) || label), required: isRequired(el, text(q) || label), options: [], els: [] };
          fields.push(groups[gk]);
        }
        groups[gk].options.push(cleanLabel(optionLabel(el)));
        groups[gk].els.push(el);
        continue;
      }
      const f = { key: "ca" + i++, label: cleanLabel(label), required: isRequired(el, label), els: [el] };
      if (el.tagName === "SELECT") { f.type = "select"; f.options = [...el.options].map((o) => text(o)).filter(Boolean); }
      else if (el.tagName === "TEXTAREA") f.type = "textarea";
      else if (isCombo(el)) { f.type = "combobox"; f.options = withOptions ? await comboOptions(el) : []; }
      else if (el.type === "checkbox") f.type = "checkbox";
      else f.type = ["email", "tel", "url", "number", "date", "file"].includes(el.type) ? el.type : "text";
      if (f.type === "file" && !f.label) f.label = text(containerOf(el)).slice(0, 80);
      fields.push(f);
    }
    // yes/no button pairs (Ashby)
    for (const c of document.querySelectorAll("[class*='question' i], [class*='field' i], fieldset")) {
      const btns = [...c.querySelectorAll(":scope button, :scope [role='button']")].filter((b) => /^(yes|no)$/i.test(text(b)));
      if (btns.length === 2 && !c.querySelector("input:not([type=hidden]), textarea, select") && !btns[0].dataset.caKey) {
        const l = c.querySelector("label, [class*='title' i], [class*='label' i], legend");
        btns.forEach((b) => (b.dataset.caKey = "ca" + i));
        fields.push({ key: "ca" + i++, type: "buttons", label: cleanLabel(text(l)), required: /[*✱]/.test(text(l)), options: btns.map(text), els: btns });
      }
    }
    for (const f of fields) REG[f.key] = f;
    return fields.filter((f) => f.label || f.type === "file").map(({ els, ...rest }) => rest);
  }

  window.__caProbe = () => {
    const n = [...document.querySelectorAll("input, textarea, select")].filter((e) => !SKIP_INPUT.test(e.type || "") && (visible(e) || e.type === "file")).length;
    return document.querySelector("input[type=file]") ? n + 5 : n;   // the frame with a résumé upload wins
  };
  window.__caClickApply = () => {
    const b = [...document.querySelectorAll("a, button")].find((x) => visible(x) && /^\s*(apply|apply now|apply for this (job|position|role)|i'?m interested)\s*$/i.test(text(x)));
    if (b) b.click();
    return !!b;
  };

  // ------------------------------------------------------------------ fill primitives
  function setNative(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    el.focus();
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
  }
  function best(options, want, get = (x) => x) {
    const w = norm(want);
    if (!w) return null;
    const scored = options.map((o) => {
      const t = norm(get(o));
      const s = t === w ? 100 : t.startsWith(w) || w.startsWith(t) && t.length > 1 ? 80 : t.includes(w) || (t.length > 3 && w.includes(t)) ? 60
        : w.split(" ").filter((x) => x && t.split(" ").includes(x)).length * 10;
      return [s, o];
    }).sort((a, b) => b[0] - a[0]);
    return scored[0] && scored[0][0] >= 20 ? scored[0][1] : null;
  }
  function mark(f, color) { const el = f.els[0]?.closest(".select__control") || f.els[0]; if (el?.style) el.style.outline = `2px solid ${color}`; }

  async function selectCombo(el, value) {
    await openCombo(el);
    await sleep(250);
    let opts = listOptions(el);
    let pick = best(opts, value, text);
    if (!pick) {
      setNative(el, value);
      await sleep(700);
      opts = listOptions(el);
      pick = best(opts, value, text) || (opts.length === 1 ? opts[0] : null);
    }
    if (!pick) { el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); return false; }
    pick.scrollIntoView?.({ block: "nearest" });
    pick.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    pick.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }));
    pick.click();
    await sleep(200);
    return true;
  }

  async function upload(el, job, kind, name) {
    const r = await send({ type: "file", job_id: job.id, kind });
    if (!r.b64) return false;
    const bytes = Uint8Array.from(atob(r.b64), (c) => c.charCodeAt(0));
    const file = new File([bytes], kind === "cover" ? name.replace("Resume", "Cover_Letter") : name, { type: "application/pdf" });
    const dt = new DataTransfer();
    dt.items.add(file);
    el.files = dt.files;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    await sleep(1500);   // let the site parse it (some ATSs re-fill fields from the résumé)
    return true;
  }

  async function apply(step, job, uploadName) {
    const f = REG[step.key];
    if (!f) return false;
    const el = f.els[0];
    f.els[0]?.scrollIntoView?.({ block: "center" });
    switch (step.action) {
      case "fill":
        if (f.type === "combobox") return selectCombo(el, step.value);
        setNative(el, step.value);
        return true;
      case "select":
        if (f.type === "select") {
          const o = best([...el.options], step.value, text);
          if (!o) return false;
          setNative(el, o.value);
          return true;
        }
        if (f.type === "radio" || f.type === "checkbox") {
          const want = Array.isArray(step.value) ? step.value : [step.value];
          let ok = false;
          for (const w of want) { const r = best(f.els, w, optionLabel); if (r && !r.checked) { r.click(); ok = true; } else if (r) ok = true; }
          return ok;
        }
        if (f.type === "buttons") { const b = best(f.els, step.value, text); b?.click(); return !!b; }
        if (f.type === "combobox") return selectCombo(el, step.value);
        return false;
      case "check":
        if (el.checked !== !!step.value) el.click();
        return true;
      case "upload":
        return upload(el, job, step.value === "__COVER__" ? "cover" : "resume", uploadName);
    }
    return false;
  }

  // ------------------------------------------------------------------ captcha / submit / after
  function visibleChallenge() {
    const frames = [...document.querySelectorAll("iframe")].filter((f) => /recaptcha\/api2\/(bframe|anchor)|hcaptcha|challenges\.cloudflare|captcha/i.test(f.src || "") && f.getBoundingClientRect().height > 60);
    return frames.length > 0 || !!document.querySelector(".h-captcha:not([data-size=invisible]) iframe, .cf-turnstile iframe");
  }
  const SUBMIT_TEXT = /^(submit( application)?|send application|apply|submit your application|finish|complete application)$/i;
  const NEXT_TEXT = /^(next|continue|save (and|&) continue|next step|proceed|review( application)?)\b/i;
  function submitButton() {
    const cands = [...document.querySelectorAll("button, input[type=submit], [role=button]")].filter(visible).filter((b) => !b.closest("[data-ca-ignore]"));
    return cands.find((b) => SUBMIT_TEXT.test(text(b) || b.value || "") && !/linkedin|indeed|seek/i.test(text(b)))
      || cands.find((b) => b.type === "submit" && !/search|linkedin|next|continue/i.test(text(b) || b.value || ""));
  }
  function nextButton() {
    return [...document.querySelectorAll("button, input[type=submit], [role=button], a")].filter(visible)
      .find((b) => NEXT_TEXT.test((text(b) || b.value || "").trim()) && !b.closest("[data-ca-ignore], nav, footer"));
  }
  function errorsOnPage() {
    return [...document.querySelectorAll("[aria-invalid='true'], [role='alert'], .error, [class*='error' i]")]
      .filter((e) => visible(e) && !e.closest("[data-ca-ignore]")).map(text).filter((t) => t && t.length < 200).slice(0, 8);
  }
  function codeInputs() {
    const boxes = [...document.querySelectorAll("input[id^='security-input'], input[maxlength='1']")].filter(visible);
    if (boxes.length >= 6) return boxes;
    const one = [...document.querySelectorAll("input")].filter(visible).find((i) => /code|verif|security/i.test(labelFor(i) + " " + i.name + " " + i.id) && !i.value);
    return one ? [one] : [];
  }
  const confirmed = () => CONFIRM.test(pageText()) || /confirmation|thank/i.test(location.pathname);

  // ------------------------------------------------------------------ live status (a small banner on the page + the popup/dashboard)
  function overlay(msg) {
    if (window.__caNoLayout) return;
    let b = document.getElementById("__ca_status");
    if (!b) {
      b = document.createElement("div");
      b.id = "__ca_status";
      b.setAttribute("data-ca-ignore", "");
      b.style.cssText = "position:fixed;top:10px;right:10px;z-index:2147483647;max-width:340px;padding:8px 12px;border-radius:9px;" +
        "background:#1d2433;color:#fff;font:12px/1.4 -apple-system,system-ui,sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.25);pointer-events:none;opacity:.94";
      (document.body || document.documentElement).appendChild(b);
    }
    document.documentElement.dataset.caGen = GEN;
    b.textContent = "Co-op Agent · " + msg;
  }
  // On a tab waiting for you: what's needed, and a button to hand the form back to the agent.
  function parkedBanner(note) {
    if (window.__caNoLayout) return;
    overlay("");
    const b = document.getElementById("__ca_status");
    b.style.pointerEvents = "auto";
    b.style.background = "#5a3a06";
    b.textContent = "";
    const t = document.createElement("div");
    t.textContent = "Co-op Agent needs you: " + (note || "see the form");
    const hint = document.createElement("div");
    hint.style.cssText = "opacity:.8;margin-top:4px";
    hint.textContent = "Do that, then hand it back and the agent carries on from this page (it won't change what you filled).";
    const btn = document.createElement("button");
    btn.textContent = "Continue ▸";
    btn.style.cssText = "margin-top:8px;padding:5px 12px;border:0;border-radius:7px;background:#fff;color:#1d2433;font:600 12px -apple-system,system-ui,sans-serif;cursor:pointer";
    btn.onclick = async () => {
      btn.disabled = true; btn.textContent = "Handing back…";
      const r = await send({ type: "resume_parked" });
      b.style.pointerEvents = "none"; b.style.background = "#1d2433";
      b.textContent = "Co-op Agent · " + (r.queued ? "Handed back. It continues after the job it's on now." : "Continuing in the agent's window…");
    };
    b.append(t, hint, btn);
  }
  let lastStatus = "";
  function status(msg) {
    if (msg === lastStatus) return;
    lastStatus = msg;
    overlay(msg);
    send({ type: "status", text: msg });
  }

  // ------------------------------------------------------------------ what Claude sees: every field and button, with ids
  let NAV = {};
  function snapshot() {
    NAV = {};
    let n = 0;
    const out = [];
    const add = (el, d) => { const id = "e" + n++; NAV[id] = el; out.push({ id, ...d }); };
    const seen = new Set();
    const sel = "input, textarea, select, button, a[href], [role=button], [role=combobox], [role=option], [role=radio], [role=checkbox], [role=tab], [role=link], [contenteditable=true]";
    for (const el of document.querySelectorAll(sel)) {
      if (out.length >= 260) break;
      if (seen.has(el) || el.closest("[data-ca-ignore], [aria-hidden=true]")) continue;
      seen.add(el);
      const tag = el.tagName, type = (el.type || "").toLowerCase(), role = el.getAttribute("role") || "";
      if (type === "hidden" || type === "password") { if (type === "password" && visible(el)) add(el, { kind: "password", label: cleanLabel(labelFor(el)) }); continue; }
      if (type !== "file" && !visible(el) && !((type === "radio" || type === "checkbox") && visible(el.closest("label") || el.parentElement))) continue;
      const err = el.getAttribute("aria-invalid") === "true" ? (text(containerOf(el)?.querySelector("[class*='error' i], [role=alert]")) || "invalid") : undefined;
      if (tag === "SELECT") {
        add(el, { kind: "select", label: cleanLabel(labelFor(el)), value: text(el.options[el.selectedIndex]) || "", required: isRequired(el, labelFor(el)) || undefined,
          options: [...el.options].map(text).filter(Boolean).slice(0, 60), error: err });
      } else if (tag === "TEXTAREA" || el.isContentEditable || (tag === "INPUT" && !["radio", "checkbox", "file", "submit", "button", "image", "reset"].includes(type))) {
        const combo = isCombo(el);
        add(el, { kind: combo ? "combobox" : tag === "TEXTAREA" ? "textarea" : "text" + (type && type !== "text" ? ":" + type : ""),
          label: cleanLabel(labelFor(el)), value: (el.value ?? text(el)).slice(0, 300), required: isRequired(el, labelFor(el)) || undefined,
          placeholder: el.placeholder || undefined, error: err });
      } else if (type === "radio" || type === "checkbox" || role === "radio" || role === "checkbox") {
        const group = type === "radio" || role === "radio" ? text(el.closest("fieldset")?.querySelector("legend")) || cleanLabel(labelFor(el.closest("fieldset") || el)) : undefined;
        add(el, { kind: type || role, label: cleanLabel(optionLabel(el) || text(el)), group: group || undefined,
          checked: !!(el.checked || el.getAttribute("aria-checked") === "true"), required: isRequired(el, labelFor(el)) || undefined, error: err });
      } else if (type === "file") {
        add(el, { kind: "file", label: cleanLabel(labelFor(el) || text(containerOf(el)).slice(0, 80)), value: el.files?.[0]?.name || "", required: isRequired(el, labelFor(el)) || undefined });
      } else {
        const t = (text(el) || el.value || el.getAttribute("aria-label") || el.title || "").slice(0, 80);
        if (!t) continue;
        if (tag === "A" && (el.closest("nav, header, footer") || out.filter((x) => x.kind === "link").length > 50)) continue;
        add(el, { kind: role === "option" ? "option" : tag === "A" ? "link" : "button", label: t,
          selected: el.getAttribute("aria-selected") === "true" || undefined, disabled: el.disabled || el.getAttribute("aria-disabled") === "true" || undefined });
      }
    }
    return {
      url: location.href, title: document.title, elements: out, errors: errorsOnPage(),
      text: pageText().replace(/\n{2,}/g, "\n").slice(0, 4000),
    };
  }

  // ------------------------------------------------------------------ doing what Claude asked
  // "Submit"/"Apply" on a page that's already a form (not the "Apply" link on a job posting)
  function isFinalSubmit(el) {
    const t = (text(el) || el.value || "").trim();
    if (NEXT_TEXT.test(t) || !SUBMIT_TEXT.test(t)) return false;
    const fields = [...document.querySelectorAll("input:not([type=hidden]), textarea, select")].filter((e) => visible(e) || e.type === "file");
    return fields.length >= 3;
  }
  function realClick(el) {
    el.scrollIntoView?.({ block: "center" });
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup"]) el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    el.click();
  }
  async function pickFromOpenList(value) {
    const opts = [...document.querySelectorAll("[role=option], .select__option, [id*='-option-'], li[class*='option' i]")].filter(visible);
    const o = best(opts, value, text);
    if (o) { realClick(o); return true; }
    return false;
  }
  async function doAction(a, job, uploadName) {
    const el = NAV[a.id];
    if (!el && !["scroll", "wait"].includes(a.op)) return false;
    switch (a.op) {
      case "click":
        if (isFinalSubmit(el)) return false;   // the final submit is never Claude's click
        realClick(el); await sleep(600); return true;
      case "type":
        el.scrollIntoView?.({ block: "center" });
        if (el.isContentEditable) { el.focus(); el.textContent = a.value; el.dispatchEvent(new Event("input", { bubbles: true })); return true; }
        setNative(el, a.value);
        el.dispatchEvent(new KeyboardEvent("keyup", { key: a.value.slice(-1) || "a", bubbles: true }));
        await sleep(500);
        return true;
      case "select": {
        if (el.tagName === "SELECT") { const o = best([...el.options], a.value, text); if (!o) return false; setNative(el, o.value); return true; }
        if (isCombo(el)) return selectCombo(el, a.value);
        if (el.type === "radio" || el.getAttribute("role") === "radio") { realClick(el); return true; }
        realClick(el); await sleep(500);                       // a custom dropdown: open it, then pick
        return pickFromOpenList(a.value);
      }
      case "check": case "uncheck": {
        const on = !!(el.checked || el.getAttribute("aria-checked") === "true");
        if (on !== (a.op === "check")) realClick(el);
        return true;
      }
      case "upload_resume": return upload(el, job, "resume", uploadName);
      case "upload_cover": return upload(el, job, "cover", uploadName);
      case "scroll": window.scrollBy(0, (a.value === "up" ? -0.8 : 0.8) * innerHeight); await sleep(400); return true;
      case "wait": await sleep(Math.min(5, Math.max(0.5, parseFloat(a.value) || 1)) * 1000); return true;
    }
    return false;
  }

  // ------------------------------------------------------------------ finishing
  let preShot = "";   // the form exactly as it was sent
  async function screenshot() { return (await send({ type: "screenshot" })).dataUrl || ""; }
  async function done(status, notes, plan = []) {
    await send({ type: "done", status, notes, plan, screenshot: preShot || (await screenshot()) });
  }
  // Leave the tab waiting for you (grouped in the agent's window); the agent moves on.
  async function park(kind, note, plan) {
    status(kind === "ready" ? "Ready — check it and press Submit" : "Needs you: " + note);
    await send({ type: "park", kind, note, plan, screenshot: await screenshot() });
  }

  async function afterSubmit(job, plan, since, waitForHumanMs = 45e3) {
    const end = Date.now() + waitForHumanMs;
    let codeTries = 0, warned = false;
    while (Date.now() < end && !orphaned) {
      await pageSleep(1000);
      if (confirmed()) { status("Submitted — confirmation shown"); return done("applied", "confirmation shown", plan); }
      const boxes = codeInputs();
      if (boxes.length && codeTries < 8) {
        codeTries++;
        status("Waiting for the email verification code");
        const r = await send({ type: "api", path: "/api/code", method: "POST", body: { job_id: job.id, since, timeout: 20 } });
        if (r.code) {
          if (boxes.length > 1) for (let k = 0; k < boxes.length; k++) setNative(boxes[k], r.code[k] || "");
          else setNative(boxes[0], r.code);
          await jitter(600, 1200);
          submitButton()?.click();
        }
        continue;
      }
      if (visibleChallenge() && !warned) {
        warned = true;
        await send({ type: "phase", phase: "needs_you", note: "A CAPTCHA appeared. Solve it and submit; the agent will log it." });
        return afterSubmit(job, plan, since, 10 * 60e3);
      }
    }
    if (orphaned) return;
    const errs = errorsOnPage();
    return done("needs_you", errs.length ? "form errors: " + errs.join(" | ") : "no confirmation seen", plan);
  }

  // ------------------------------------------------------------------ main
  // ctx comes from the background worker and survives page loads: {turns, budget, history, autoSubmit, asks, plan}
  const hasValue = (e) => e.tagName === "SELECT"
    ? e.selectedIndex > 0 && !/^(select|choose|please select|--)/i.test(text(e.options[e.selectedIndex]))
    : !!(e.checked || (e.value && e.value.trim()) || e.files?.length);
  // onlyEmpty: leave fields that already hold something (yours, after you handed a form back).
  async function fillByRules(job, ctx, onlyEmpty = false) {
    status("Reading the form");
    const fields = await collect();
    if (!fields.length) return { plan: [], asks: 0 };
    status(`Working out answers for ${fields.length} fields`);
    const t0 = Date.now();
    const page_text = pageText().slice(0, 20000);
    const res = await send({ type: "api", path: "/api/plan", method: "POST", body: { job_id: job.id, url: location.href, page_text, fields } });
    if (res.error) throw new Error("agent error: " + res.error);
    if (res.skip) return { skip: res.skip };
    if (Date.now() - t0 > 4000) status(`Answers ready (${Math.round((Date.now() - t0) / 1000)}s)`);
    const steps = res.plan.filter((s) => s.action !== "ask" && REG[s.key]);
    let i = 0;
    for (const step of res.plan) {
      const f = REG[step.key];
      if (!f) continue;
      if (step.action === "ask") { mark(f, "#e0a040"); continue; }
      if (onlyEmpty && f.els.some(hasValue)) continue;
      status(`Filling ${++i}/${steps.length}: ${(f.label || "").slice(0, 50)}`);
      const ok = await apply(step, job, res.upload_name).catch(() => false);
      mark(f, ok ? "#4fc27f" : "#ef6b5b");
      step.filled = ok;
      await jitter(120, 350);
    }
    return { plan: res.plan, asks: res.asks || 0, uploadName: res.upload_name };
  }

  async function run(job, mode, ctx = {}) {
    ctx = { turns: 0, budget: 14, history: [], asks: 0, plan: [], ...ctx };
    const since = Math.floor(Date.now() / 1000) - 5;
    let uploadName = ctx.uploadName || "Resume.pdf";
    try {
      const r = await fillByRules(job, ctx, !!ctx.resumed);
      if (r.skip) return done("skipped", r.skip);
      ctx.plan = [...ctx.plan, ...r.plan];
      ctx.asks += r.asks;
      if (r.uploadName) uploadName = r.uploadName;
      send({ type: "ctx", patch: { plan: ctx.plan, asks: ctx.asks, uploadName } });
    } catch (e) {
      return done("failed", String(e.message || e));
    }

    // Claude looks at the page and does what the rules couldn't, until only Submit is left.
    const sig = async () => (await collect({ withOptions: false })).map((f) => f.label).join("|");
    let lastSig = await sig();
    let verdict = null;
    while (!verdict) {
      if (orphaned) return;
      if (confirmed()) return done("applied", "confirmation shown", ctx.plan);
      const now = await sig();
      if (now && now !== lastSig) {            // a new step appeared without a page load: rules first, again
        try {
          const r = await fillByRules(job, ctx, !!ctx.resumed);
          ctx.plan = [...ctx.plan, ...(r.plan || [])];
          ctx.asks += r.asks || 0;
          send({ type: "ctx", patch: { plan: ctx.plan, asks: ctx.asks } });
        } catch (_) { /* Claude will see what's left */ }
        lastSig = await sig();
      }
      if (visibleChallenge()) { verdict = { status: "needs_you", reason: "a CAPTCHA is on the form" }; break; }
      // Claude always gets at least one look before a job counts as ready, even when the rules filled
      // everything: it catches typeaheads that weren't confirmed, fields the rules missed, page errors.
      if (ctx.turns >= ctx.budget) { verdict = { status: "needs_you", reason: `stopped after ${ctx.turns} looks without finishing` }; break; }

      status(`Claude is looking at the page (look ${ctx.turns + 1})`);
      const page = snapshot();
      const shot = await screenshot();
      const t0 = Date.now();
      const r = await send({ type: "api", path: "/api/navigate", method: "POST", body: { job_id: job.id, page, history: ctx.history, screenshot: shot } });
      ctx.turns++;
      if (r.error) { verdict = { status: "needs_you", reason: "agent error: " + r.error }; break; }
      const entry = { url: location.href, status: r.status, progress: r.progress, reason: r.reason, actions: r.actions || [], asks: r.asks || [],
        failed: [], seconds: Math.round((Date.now() - t0) / 100) / 10, errors: page.errors };
      if (r.progress) status(r.progress);
      for (const a of r.actions || []) {
        const el = NAV[a.id];
        status(`${r.progress || "Working"} · ${a.op}${el ? " " + (page.elements.find((x) => x.id === a.id)?.label || "").slice(0, 40) : ""}`);
        const ok = await doAction(a, job, uploadName).catch(() => false);
        if (!ok) entry.failed.push(`${a.op} ${a.id}`);
        await jitter(150, 400);
      }
      ctx.history = [...ctx.history, entry];
      ctx.asks += (r.asks || []).length;
      await send({ type: "turn", entry, asks: (r.asks || []).length });   // saved in the worker, so a page load doesn't lose it
      if (r.status === "continue") { await sleep(1200); continue; }      // a click that loads a new page ends this script; the worker resumes on the next page
      verdict = r;
    }

    if (verdict.status === "submitted") return afterSubmit(job, ctx.plan, since, 15e3);
    if (verdict.status === "not_an_application") return done("skipped", "not an application page: " + (verdict.reason || ""), ctx.plan);
    if (verdict.status === "needs_you") return park("needs_you", verdict.reason || "needs you", ctx.plan);
    // ready_to_submit
    if (ctx.asks > 0) return park("needs_you", `${ctx.asks} question(s) waiting in the dashboard; the rest is filled`, ctx.plan);
    if (mode === "auto" && ctx.autoSubmit && !ctx.manual) {
      const btn = submitButton();
      if (!btn) return park("ready", "filled; couldn't find the Submit button", ctx.plan);
      preShot = await screenshot();
      status("Submitting");
      await send({ type: "phase", phase: "submitted" });
      await jitter(800, 1600);
      btn.click();
      return afterSubmit(job, ctx.plan, since);
    }
    if (ctx.manual) { status("Ready — check it and press Submit"); return afterSubmit(job, ctx.plan, since, 30 * 60e3); }
    await park("ready", verdict.reason || "filled and checked", ctx.plan);
    return afterSubmit(job, ctx.plan, since, 24 * 3600e3);   // you press Submit whenever you get to it; the confirmation is logged
  }

  chrome.runtime.onMessage.addListener((msg, _s, reply) => {
    if (msg.type === "run") { run(msg.job, msg.mode, msg.ctx || {}); reply({ started: true }); }
    if (msg.type === "after_submit") { afterSubmit(msg.job, [], Math.floor(Date.now() / 1000) - 120, msg.waitMs || 45e3); reply({}); }
    if (msg.type === "status") { overlay(msg.text); reply({}); }
    if (msg.type === "parked_banner") { parkedBanner(msg.note); reply({}); }
  });

  // test hook
  window.__caTest = { collect, apply: (s, j, n) => apply(s, j, n), best, REG: () => REG, snapshot, doAction, NAV: () => NAV, fillByRules };
})();
