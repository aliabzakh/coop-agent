// Runs inside the application page.
//  - Rules fill the form: reads it, asks the local agent for a fill plan, fills it like a person
//    would (one field at a time, real input events), uploads the résumé, makes or signs in to the
//    site's account on known hiring systems, and presses Next on pages it filled completely.
//  - Blended: when the rules can't finish a page, Claude gets the few looks the worker grants for
//    this job (claude.looks); each look is recorded for the nightly fixer. When only Submit is
//    left it submits (Greenhouse, Lever, Ashby) or leaves the form waiting for you (Workday).
//  - Support: the on-page button runs one pass of the rules (supportFill), no Claude, no Next/Submit.
// It never touches CAPTCHAs, never uses a sign-in provider, and never presses the final Submit on Claude's say-so.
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
  // Stop in the popup: this copy stops where it is (between two fields) and does nothing more.
  window.__caHalt = () => {
    if (orphaned) return;
    orphaned = true;
    const b = document.getElementById("__ca_status");
    if (b) { b.style.background = "#1d2433"; b.style.pointerEvents = "none"; b.textContent = "Co-op Agent · Stopped. Nothing more is filled on this page."; }
  };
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
  // Some application forms (SmartRecruiters, newer Workday pages) are built from web components whose
  // fields live inside shadow roots, where document.querySelectorAll can't see them.
  function deepAll(sel, root = document) {
    const out = [...root.querySelectorAll(sel)];
    const walk = (r) => { for (const el of r.querySelectorAll("*")) if (el.shadowRoot) { out.push(...el.shadowRoot.querySelectorAll(sel)); walk(el.shadowRoot); } };
    walk(root);
    return out;
  }
  const rootOf = (el) => (el.getRootNode && el.getRootNode().querySelector ? el.getRootNode() : document);
  // A long answer in a box with a character limit ("Must be 40 characters or fewer"): cut it at a word.
  function fit(el, v) {
    v = String(v ?? "");
    const max = el.maxLength > 0 ? el.maxLength : 0;
    if (!max || v.length <= max) return v;
    const cut = v.slice(0, max);
    return (cut.lastIndexOf(" ") > max * 0.6 ? cut.slice(0, cut.lastIndexOf(" ")) : cut).replace(/[\s,;:-]+$/, "");
  }

  const CONFIRM = /thank(s| you) for (applying|your application|your interest|submitting)|application (has been |was )?(successfully )?(submitted|received)|we('ve| have) received your application|successfully submitted|application complete/i;
  const SKIP_INPUT = /^(hidden|submit|button|reset|image|search|password)$/i;

  // ------------------------------------------------------------------ labels
  function cleanLabel(s) {
    return String(s || "").replace(/[\u200b-\u200f\u2060-\u2064\ufeff\u00ad]/g, "")      // zero-width characters (Epic Games' labels are full of them)
      .replace(/\s*[*✱]\s*/g, " ").replace(/\(required\)|\(optional\)/gi, "").replace(/\s+/g, " ").trim().replace(/\s*:$/, "").slice(0, 300);
  }
  function containerOf(el) {
    return el.closest(".application-question, [class*='question' i], [data-qa*='question'], [data-automation-id^='formField'], fieldset, .field, .form-group, .form-field")
      || el.closest("[class*='field' i], li") || el.parentElement;
  }
  function labelFor(el) {
    const by = el.getAttribute("aria-labelledby");
    const root = rootOf(el);
    if (by) { const t = by.split(/\s+/).map((id) => text(root.getElementById?.(id) || document.getElementById(id))).join(" "); if (t) return t; }
    if (el.id) { const l = root.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l && text(l)) return text(l); }
    const wrap = el.closest("label"); if (wrap && text(wrap) && el.type !== "radio") return text(wrap);
    // a label right before the box's own wrapper (Ashby's Education History: "School", "Start Date"),
    // before the label of the whole question further up
    for (let a = el, n = 0; a && n < 3; a = a.parentElement, n++) {
      const prev = a.previousElementSibling;
      if (prev && prev.tagName === "LABEL" && text(prev) && !prev.querySelector("input, select, textarea")) return text(prev);
      if (prev) break;
    }
    const c = containerOf(el);
    if (c) {
      const l = [...c.querySelectorAll("legend, label, [class*='label' i], [class*='title' i], h3, h4")].find((x) => !x.querySelector("input, select, textarea") && text(x));
      if (l) return text(l);
    }
    return el.getAttribute("aria-label") || el.placeholder || el.name || "";
  }
  // Honeypots: fields hidden from people that only bots fill in, and a filled one gets the
  // application binned (Workday's "This input is for robots only, do not enter if you're human").
  const TRAP = /for robots only|robots? only|do not (enter|fill|type)|leave (this )?(field )?(blank|empty)|if you('| a)re (a )?human|honey ?pot|beecatcher|\bhp[_-]?(field|check)\b/i;
  function isTrap(el) {
    const words = [el.name, el.id, el.className, el.getAttribute("data-automation-id"), el.getAttribute("aria-label"), el.placeholder].join(" ");
    if (TRAP.test(words) || TRAP.test(labelFor(el))) return true;
    if (window.__caNoLayout || ["file", "radio", "checkbox"].includes(el.type)) return false;   // styled tick boxes are often 0x0 by design
    const r = el.getBoundingClientRect();    // parked off-screen or shrunk to nothing, but still "visible"
    return r.right < 0 || r.bottom + scrollY < 0 || r.left > 20000 || (r.width <= 2 && r.height <= 2);
  }
  // A box people never see or type in that a site keeps only for its own checks: Greenhouse puts an
  // invisible "requiredInput" (aria-hidden, tabindex -1, opacity 0) under every dropdown, and it used
  // to be read as a second copy of the question and filled with the answer as text.
  function isGhost(el) {
    if (el.tagName !== "INPUT" || ["radio", "checkbox", "file"].includes(el.type)) return false;
    if (/requiredInput/i.test(el.className || "")) return true;
    if (el.tabIndex >= 0 || isCombo(el)) return false;
    return el.getAttribute("aria-hidden") === "true" || (!window.__caNoLayout && parseFloat(getComputedStyle(el).opacity) === 0);
  }
  // A Yes / No pair of buttons (Ashby) answering one question; Ashby keeps a hidden tick box beside them.
  const YESNO = /^(yes|no)$/i;
  const btnOn = (b) => b.getAttribute("aria-pressed") === "true" || b.getAttribute("aria-checked") === "true" || b.getAttribute("aria-selected") === "true"
    || /(^|[\s_-])(selected|active|checked|pressed)([\s_-]|$)/i.test(b.className || "");
  function yesNoPair(box) {
    const btns = [...box.querySelectorAll(":scope > button, :scope > [role='button']")].filter((b) => YESNO.test(text(b)));
    return btns.length === 2 && !box.querySelector("input:not([type=hidden]):not([type=checkbox]), textarea, select") ? btns : null;
  }
  function isRequired(el, label) {
    return el.required || el.getAttribute("aria-required") === "true" || /[*✱]/.test(label) ||
      !!containerOf(el)?.querySelector("[class*='required' i], abbr[title*='required' i]");
  }
  function optionLabel(input) {
    if (input.id) { const l = rootOf(input).querySelector(`label[for="${CSS.escape(input.id)}"]`); if (l) return text(l); }
    return text(input.closest("label")) || input.value;
  }

  // ------------------------------------------------------------------ read the form
  let REG = {};
  function isCombo(el) {
    return el.getAttribute("role") === "combobox" || /select__input|react-select/i.test(el.className + " " + el.id);
  }
  // What a dropdown-style box currently shows as chosen. Sites like react-select (Greenhouse) and
  // Workday keep the pick in a separate element and leave the search box itself empty.
  function comboValue(el) {
    if (el.value && el.value.trim()) return el.value.trim();
    // The nearest "container" is react-select's own wrapper around the search box (select__input-container),
    // which never holds the pick: look in the control first, then wider.
    const SHOWN = ".select__single-value, [class*='singleValue' i], [class*='single-value' i], [class*='multiValue' i], [class*='multi-value' i], [data-automation-id='selectedItem'], [data-automation-id='promptOption']";
    for (const c of [el.closest(".select__control, [data-automation-id*='multiselect' i]"), el.closest("[class*='control' i]"),
      el.closest("[class*='container' i]:not([class*='input-container' i])"), containerOf(el)]) {
      // a wrapper around several dropdowns (Greenhouse's phone "+1" next to "Location (City)") says nothing about this one
      if (!c || [...c.querySelectorAll("[role=combobox], .select__input")].filter((x) => x !== el).length) continue;
      const t = text(c.querySelector(SHOWN));
      if (t) return t;
    }
    return "";
  }
  async function comboOptions(el) {
    await openCombo(el);
    await sleep(350);
    const opts = listOptions(el).map(text).filter(Boolean).slice(0, 80);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    el.blur();
    return opts;
  }
  // This dropdown's own options: its list (aria-controls), else what opened inside its own box, else
  // any open list on the page except the phone country-code picker's ("Afghanistan +93", ...).
  function listOptions(el) {
    const lb = el.getAttribute("aria-controls") || el.getAttribute("aria-owns");
    const sel = "[role='option'], .select__option, [id*='-option-']";
    const mine = (root) => deepAll(sel, root).filter((o) => visible(o) && !inPills(o) && !o.closest(".iti, .iti__country-list, [class*='country-list' i]"));
    if (lb && document.getElementById(lb)) return mine(document.getElementById(lb));
    const box = el.closest(".select-shell, .select__container, [class*='select-container' i]") || el.closest("[class*='container' i]:not([class*='input-container' i])");
    const near = box ? mine(box) : [];
    return near.length ? near : mine(document);
  }
  // Older react-selects open on a mousedown; Greenhouse's newer boards only on a full press (pointer
  // events and the click), checked live: a lone synthetic mousedown or ArrowDown leaves them shut.
  async function openCombo(el) {
    el.focus();
    const ctl = el.closest(".select__control, [class*='control' i]") || el;
    ctl.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, button: 0, view: window }));
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", code: "ArrowDown", keyCode: 40, bubbles: true }));
    await sleep(150);
    if (el.getAttribute("aria-expanded") === "false") {
      for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"])
        ctl.dispatchEvent(new (t.startsWith("pointer") && window.PointerEvent ? PointerEvent : MouseEvent)(t, { bubbles: true, cancelable: true, button: 0, view: window, pointerType: "mouse", isPrimary: true }));
      await sleep(150);
    }
  }

  // ------------------------------------------------------------------ Workday-style widgets
  //  (a) a button that opens a list:   <button aria-haspopup="listbox">Select One</button>
  //  (b) a search box that offers matches and keeps what you picked as pills (a "prompt")
  // Checked against a live Workday form: a list row only reacts to a click on its inner
  // promptOption element (a click on the row itself does nothing), long lists only render the
  // rows in view, and a search only runs on a real Enter keypress.
  const LISTBOX_BTN = "button[aria-haspopup='listbox']";
  const PROMPT_SEL = "input[data-uxi-widget-type='selectinput'], [data-automation-id='multiSelectContainer'] input:not([type=hidden])";
  const BLANK_PICK = /^(select( one)?|choose( one)?|please select|-+|none selected)?$/i;
  const isPrompt = (el) => !!el.matches?.(PROMPT_SEL);
  const inPills = (el) => !!el.closest?.("[data-automation-id='selectedItemList']");
  function listboxPopup(btn) {
    const id = btn.getAttribute("aria-controls") || btn.getAttribute("aria-owns");
    return (id && document.getElementById(id))
      || [...document.querySelectorAll("[role=listbox]")].filter((l) => visible(l) && !inPills(l) && !/selectedItemList|activeListContainer/.test(l.getAttribute("data-automation-id") || "")).pop() || null;
  }
  async function openListbox(btn) {
    if (btn.getAttribute("aria-expanded") !== "true") { btn.click(); await sleep(450); }
    return listboxPopup(btn);
  }
  async function closeListbox(btn) {
    if (btn.getAttribute("aria-expanded") !== "true") return;
    const pop = listboxPopup(btn);
    (pop || btn).dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true }));
    await sleep(250);
    if (btn.getAttribute("aria-expanded") === "true") { btn.click(); await sleep(200); }
  }
  async function listboxOptions(btn) {
    const pop = await openListbox(btn);
    const opts = pop ? [...pop.querySelectorAll("[role=option]")].map(text).filter((t) => t && !BLANK_PICK.test(t)).slice(0, 150) : [];
    await closeListbox(btn);
    return opts;
  }
  async function pickListbox(btn, value) {
    const pop = await openListbox(btn);
    const o = pop && best([...pop.querySelectorAll("[role=option]")].filter((x) => !BLANK_PICK.test(text(x))), value, text);
    if (!o) { await closeListbox(btn); return false; }
    o.scrollIntoView?.({ block: "nearest" });
    o.click();
    await sleep(400);
    return !BLANK_PICK.test(text(btn));
  }

  const promptBox = (el) => el.closest("[data-automation-id='multiSelectContainer']") || containerOf(el) || el.parentElement;
  const promptPills = (el) => [...new Set([...promptBox(el).querySelectorAll("[data-automation-id='selectedItem'], [data-automation-id='selectedItemList'] [role=option]")].map(text).filter(Boolean))];
  const promptList = () => [...document.querySelectorAll("[data-automation-id='activeListContainer']")].filter(visible).pop() || null;
  const promptRows = () => { const l = promptList(); return l ? [...l.querySelectorAll("[role=option]")] : []; };
  // Tick boxes that share a name are one question's options ("Python", "Java", ...), unless each
  // carries the same label: Workday names every "I currently work here" box alike, one per job.
  const tickGroup = (el) => {
    const same = [...rootOf(el).querySelectorAll(`input[type=checkbox][name="${CSS.escape(el.name)}"]`)];
    return same.length > 1 && new Set(same.map((b) => cleanLabel(optionLabel(b)).toLowerCase())).size > 1;
  };
  const isLeaf = (o) => !!o.querySelector("input[type=radio], input[type=checkbox]") || !o.querySelector("svg");   // categories carry a chevron
  function pressEnter(el) {
    for (const t of ["keydown", "keypress", "keyup"]) el.dispatchEvent(new KeyboardEvent(t, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true }));
  }
  function typeQuiet(el, v) {       // set the text without the blur setNative sends (a blur closes the list)
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(el, v);
    el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: v ? "insertText" : "deleteContentBackward", data: v || null }));
  }
  async function openPrompt(el) { el.focus(); el.click(); await sleep(700); return promptList(); }
  async function closePrompt(el) {
    if (el.value) typeQuiet(el, "");
    el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true }));
    el.blur();
    document.body.click();
    await sleep(350);
  }
  // Walk a list that only renders the rows in view. `visit` sees each batch and returns a row to stop at.
  async function walkRows(visit) {
    const l = promptList();
    if (!l) return null;
    if (l.scrollTop) { l.scrollTop = 0; l.dispatchEvent(new Event("scroll", { bubbles: true })); await sleep(250); }
    const stepPx = Math.max(100, (l.clientHeight || 260) - 40);
    for (let y = 0, n = 0; n < 60; y += stepPx, n++) {
      if (y) { l.scrollTop = y; l.dispatchEvent(new Event("scroll", { bubbles: true })); await sleep(300); }
      const hit = visit(promptRows());
      if (hit) return hit;
      if (y + (l.clientHeight || 0) >= (l.scrollHeight || 0)) break;
    }
    return null;
  }
  async function clickRow(o) { (o.querySelector("[data-automation-id='promptOption']") || o).click(); await sleep(1000); }
  // Pick one of `wants` (best first) in a search box: by searching, then by browsing its categories.
  async function pickPrompt(el, wants) {
    wants = wants.map((w) => String(w ?? "").trim()).filter((w, i, all) => w && all.findIndex((x) => norm(x) === norm(w)) === i);
    const before = promptPills(el).length;
    const got = () => promptPills(el).length > before;
    // "Job board" against "Job Board: Facebook", "Job Board: Indeed", ...: not the first of the family,
    // its "Other" (or nothing, so the next answer is tried)
    const match = (rows, want) => {
      const exact = rows.find((o) => norm(text(o)) === norm(want));
      if (exact) return exact;
      const fam = rows.filter((o) => norm(text(o)).startsWith(norm(want)));
      if (fam.length > 1) return fam.find((o) => /\b(other|general|online|internet)\b/i.test(text(o).replace(new RegExp("^" + want.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i"), ""))) || null;
      return best(rows, want, text);
    };
    for (const want of wants.slice(0, 3)) {      // 1. search: the site looks it up across every category
      await openPrompt(el);
      const shown = promptRows().map(text).join("|");
      typeQuiet(el, want);
      await sleep(300);
      pressEnter(el);
      await sleep(1800);
      if (got()) return true;                    // a single match is taken straight away
      const rows = promptRows();
      if (rows.length && rows.map(text).join("|") !== shown) {
        const hit = match(rows.filter(isLeaf), want);
        if (hit) { await clickRow(hit); if (got()) return true; }
      }
      await closePrompt(el);
    }
    await openPrompt(el);                         // 2. browse: the top level, then the categories that fit best
    const top = [];
    await walkRows((rows) => { for (const o of rows) { const t = text(o); if (t && !top.some((x) => x.t === t)) top.push({ t, leaf: isLeaf(o) }); } return null; });
    const clickByText = async (t) => { const o = await walkRows((rows) => rows.find((r) => text(r) === t)); if (o) await clickRow(o); return !!o; };
    for (const want of wants) {
      const m = best(top.filter((x) => x.leaf), want, (x) => x.t);
      if (m && (await clickByText(m.t)) && got()) return true;
    }
    const cats = [];
    for (const want of wants) { const m = best(top.filter((x) => !x.leaf && !cats.includes(x.t)), want, (x) => x.t); if (m) cats.push(m.t); }
    for (const cat of cats.slice(0, 3)) {
      await closePrompt(el);
      await openPrompt(el);                       // reopening goes back to the top level
      if (!(await clickByText(cat))) continue;
      for (const want of wants) {
        const hit = await walkRows((rows) => match(rows.filter(isLeaf), want));
        if (hit) { await clickRow(hit); if (got()) return true; }
      }
    }
    await closePrompt(el);
    return false;
  }

  // The heading a field sits under ("Work Experience 2", "Education"), so the rules know which
  // job or school a "Location" or "From" box belongs to.
  function sectionOf(el) {
    for (let a = el.parentElement, n = 0; a && n < 10; a = a.parentElement, n++) {
      const heads = [...a.querySelectorAll(":scope > h2, :scope > h3, :scope > h4, :scope > h5, :scope > [role=heading], :scope > div > h3, :scope > div > h4, :scope > header h3, :scope > header h4")]
        .filter((h) => !h.contains(el) && (h.compareDocumentPosition(el) & 4) && text(h));     // 4 = the field comes after the heading
      if (heads.length) return text(heads[heads.length - 1]).slice(0, 80);
      const aid = a.getAttribute?.("data-automation-id") || "";
      if (/Section$|^workExperience|^education/i.test(aid)) return aid;
    }
    return "";
  }
  // The field's own stable name (Workday: "workExperience-4--jobTitle"); random ids are left out.
  const hintOf = (el) => [el.id || el.name ? "" : el.parentElement?.closest("[id]")?.id, el.id, el.name, el.getAttribute("data-automation-id")]
    .filter((x) => x && !/^[a-z0-9]{4,6}$|^input-\d+$|^[0-9a-f-]{20,}$|^(root|app|__next|main)$/i.test(x)).join(" ").slice(0, 160);

  async function collect({ withOptions = true } = {}) {
    REG = {};
    const fields = [];
    let i = 0;
    const groups = {};
    for (const el of deepAll("input, textarea, select, " + LISTBOX_BTN)) {
      const isBtn = el.tagName === "BUTTON";
      if (!isBtn && SKIP_INPUT.test(el.type || "")) continue;
      if (el.closest("[data-ca-ignore], nav, header, footer")) continue;
      if (isWdDate(el)) { if (!wdDateShown(el)) continue; }
      else if (el.type !== "file" && !visible(el) && !(el.type === "radio" || el.type === "checkbox")) continue;
      else if (isTrap(el) || isGhost(el)) continue;
      if (el.type === "checkbox" && el.parentElement && yesNoPair(el.parentElement)) continue;    // read as its Yes / No buttons below
      if (el.type === "file" && /autofill|auto-fill/i.test(el.closest("[class*='autofill' i]") ? "autofill" : labelFor(el))) continue;   // Ashby's "Autofill from resume" re-renders the form and wipes what was typed
      let label = labelFor(el);
      if (isBtn && (!cleanLabel(label) || /utilityMenu|languageSelector/i.test((el.getAttribute("data-automation-id") || "") + el.id))) continue;
      // "From" + month / year / day boxes: say which part this one is
      const part = (/dateSection(Month|Day|Year)/i.exec((el.getAttribute("data-automation-id") || "") + " " + el.id) || /^(month|day|year)$/i.exec((el.getAttribute("aria-label") || "").trim())
        || (el.tagName === "SELECT" && /^(month|day|year)\b/i.exec(text(el.options[0]))) || [])[1];
      if (part && !new RegExp(part, "i").test(label)) label = `${label} ${part[0].toUpperCase()}${part.slice(1).toLowerCase()}`.trim();
      const where = { hint: hintOf(el) || undefined, section: sectionOf(el) || undefined };
      if (el.type === "radio" || (el.type === "checkbox" && el.name && tickGroup(el))) {
        const gk = el.type + ":" + (el.name || label);
        if (!groups[gk]) {
          const c = containerOf(el.closest("fieldset") || el);
          // the question, not the first option's own label ("Yes"): skip labels that belong to a tick box or radio
          const isOptionLabel = (x) => { const t = x.htmlFor && rootOf(el).getElementById?.(x.htmlFor); return !!t && ["radio", "checkbox"].includes(t.type); };
          const q = el.closest("fieldset")?.querySelector("legend") || [...(c?.querySelectorAll("legend, label, [class*='label' i], [class*='title' i]") || [])].find((x) => !x.querySelector("input") && !isOptionLabel(x) && !x.closest("label")?.querySelector("input"));
          groups[gk] = { key: "ca" + i++, type: el.type, label: cleanLabel(text(q) || label), required: isRequired(el, text(q) || label), options: [], els: [], ...where };
          fields.push(groups[gk]);
        }
        groups[gk].options.push(cleanLabel(optionLabel(el)));
        groups[gk].els.push(el);
        continue;
      }
      const f = { key: "ca" + i++, label: cleanLabel(label), required: isRequired(el, label), els: [el], ...where, placeholder: el.placeholder || undefined };
      if (isBtn) { f.type = "listbox"; f.required = f.required || /required/i.test(el.getAttribute("aria-label") || ""); f.options = withOptions && BLANK_PICK.test(text(el)) ? await listboxOptions(el) : []; }
      else if (el.tagName === "SELECT") { f.type = "select"; f.options = [...el.options].map((o) => text(o)).filter(Boolean); }
      else if (el.tagName === "TEXTAREA") f.type = "textarea";
      else if (isPrompt(el)) f.type = "prompt";
      else if (isCombo(el)) { f.type = "combobox"; f.options = withOptions && !comboValue(el) ? await comboOptions(el) : []; }
      else if (el.type === "checkbox") f.type = "checkbox";
      else f.type = ["email", "tel", "url", "number", "date", "file"].includes(el.type) ? el.type : "text";
      if (f.type === "file" && !f.label) f.label = text(containerOf(el)).slice(0, 80);
      // An upload whose only label is its button ("Attach"): the question is the text just before its group
      if (f.type === "file" && /^(attach|upload|browse|choose file|select file)?$/i.test(f.label)) {
        for (let a = el.parentElement, n = 0; a && n < 6; a = a.parentElement, n++) {
          const t = text(a.previousElementSibling);
          if (t && t.length < 300 && !/^(attach|upload|dropbox|google drive|enter manually)/i.test(t)) { f.label = cleanLabel(t); break; }
        }
      }
      // Greenhouse's newer boards label both upload slots "Attach"; their ids say which is which
      if (f.type === "file" && !/resume|cv|cover/i.test(f.label)) {
        const which = /cover/i.test(f.hint || "") ? "Cover Letter" : /resume|\bcv\b/i.test(f.hint || "") ? "Resume/CV" : "";
        if (which) f.label = `${which}: ${f.label}`.slice(0, 120);
      }
      if (f.type === "file" && !/resume|cv|cover/i.test(f.label) && /resume|\bcv\b|cover letter/i.test(f.section || "")) f.label = `${f.section}: ${f.label}`.slice(0, 120);
      fields.push(f);
    }
    // yes/no button pairs (Ashby): the buttons' own box, labelled by the question above it
    const pairs = new Set([...document.querySelectorAll("button, [role='button']")].filter((b) => YESNO.test(text(b)) && visible(b)).map((b) => b.parentElement));
    for (const box of pairs) {
      const btns = box && yesNoPair(box);
      if (!btns) continue;
      const c = box.closest("[class*='fieldEntry' i], [class*='question' i], [class*='field' i], fieldset") || box.parentElement;
      const l = [...c.querySelectorAll("label, legend, [class*='title' i], [class*='label' i], [class*='heading' i]")].find((x) => !box.contains(x) && text(x));
      const label = text(l);
      fields.push({ key: "ca" + i++, type: "buttons", label: cleanLabel(label), required: /[*✱]/.test(label) || /required/i.test(l?.className || "") || !!box.querySelector("[required]"),
        options: btns.map(text), els: btns, section: sectionOf(box) || undefined });
    }
    // Repeating blocks (Workday's four jobs) can share a heading, so "Job Title" shows up four times
    // under "Work Experience": number the repeats, or the fourth would count the first one's tries.
    const seenIds = {};
    for (const f of fields) { const k = fieldBase(f); f.nth = seenIds[k] = (seenIds[k] ?? -1) + 1; REG[f.key] = f; }
    // text boxes say what they hold: a saved Workday form lists its jobs in its own order
    return fields.filter((f) => f.label || f.type === "file")
      .map(({ els, ...rest }) => rest.type === "text" && els[0]?.value ? { ...rest, value: String(els[0].value).slice(0, 200) } : rest);
  }

  window.__caProbe = () => {
    const n = deepAll("input, textarea, select").filter((e) => !SKIP_INPUT.test(e.type || "") && (visible(e) || e.type === "file")).length;
    return deepAll("input[type=file]").length ? n + 5 : n;   // the frame with a résumé upload wins
  };
  window.__caClickApply = () => {
    // Ashby (and boards embedding it) split a posting into "Overview" and "Application" tabs
    const tab = deepAll("[role=tab], a, button").find((x) => visible(x) && /^\s*application\s*$/i.test(text(x)) && x.getAttribute("aria-selected") !== "true");
    if (tab) { tab.click(); return true; }
    const b = deepAll("a, button, [role=button]").find((x) => visible(x) && /^\s*(apply|apply now|apply (for|to) (this )?(job|position|role)( online)?|apply online|start (your )?application|i'?m interested)\s*$/i.test(text(x)));
    if (b) b.click();
    return !!b;
  };

  // ------------------------------------------------------------------ fill primitives
  // Workday's split date boxes (From MM / YYYY): what you see is a "-display" <div> showing "MM" or
  // "YYYY"; the real <input> sits under it, unseen until clicked, so it fails every visibility test
  // though it's where a person types. Its box being on screen is what counts.
  const isWdDate = (el) => el?.tagName === "INPUT" && /dateSection(Month|Day|Year)-input/.test(el.getAttribute("data-automation-id") || "");
  const wdDateShown = (el) => visible(el.closest("[data-automation-id='dateInputWrapper']") || el.parentElement);
  // Typed one digit at a time, the way Workday's box expects: click its display to wake the input,
  // then key, input and keyup per digit (a key the site handles itself isn't typed twice).
  async function typeWdDate(el, value) {
    const shown = el.parentElement?.querySelector("[data-automation-id$='-display']");
    realClick(shown && visible(shown) ? shown : el);
    el.focus();
    await sleep(150);
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    if (el.value) { set.call(el, ""); el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "deleteContentBackward" })); }
    for (const ch of String(value)) {
      const k = { key: ch, code: /\d/.test(ch) ? "Digit" + ch : undefined, keyCode: ch.charCodeAt(0), which: ch.charCodeAt(0), bubbles: true, cancelable: true };
      const before = el.value;
      const go = el.dispatchEvent(new KeyboardEvent("keydown", k));
      el.dispatchEvent(new KeyboardEvent("keypress", k));
      if (go && el.value === before) { set.call(el, before + ch); el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: ch })); }
      el.dispatchEvent(new KeyboardEvent("keyup", k));
      await sleep(40);
    }
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
    await sleep(200);
    return !!el.value.trim() || (!!shown && /\d/.test(text(shown)));
  }
  function setNative(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : el.tagName === "SELECT" ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    el.focus();
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.dispatchEvent(new FocusEvent("blur", { bubbles: true }));
    // React 17+ hears blur as "focusout": Workday keeps a typed value only once it sees that
    el.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
  }
  // Word overlap only counts the words that say something ("University of Waterloo" is not
  // "Academy of Art University"), and must cover most of them; a year must match exactly.
  const FILLER = new Set(["of", "the", "and", "a", "an", "in", "at", "for", "to", "on", "or", "university", "college", "school", "institute", "inc", "i", "am", "my"]);
  function best(options, want, get = (x) => x) {
    const w = norm(want);
    if (!w) return null;
    const years = w.match(/\b(19|20)\d\d\b/g) || [];
    const key = w.split(" ").filter((x) => x && !FILLER.has(x));
    const scored = options.map((o) => {
      const t = norm(get(o));
      if (years.some((y) => !t.includes(y)) && /\b(19|20)\d\d\b/.test(t)) return [0, o];
      const tw = t.split(" ");
      const hit = key.filter((x) => tw.includes(x)).length;
      const s = t === w ? 100 : t.startsWith(w) || w.startsWith(t) && t.length > 1 ? 80 : t.includes(w) || (t.length > 3 && w.includes(t)) ? 60
        : key.length && hit / key.length >= 0.6 ? 20 + hit * 10 : 0;
      return [s, o];
    }).sort((a, b) => b[0] - a[0]);
    return scored[0] && scored[0][0] >= 20 ? scored[0][1] : null;
  }
  function mark(f, color) { const el = f.els[0]?.closest(".select__control") || f.els[0]; if (el?.style) el.style.outline = `2px solid ${color}`; }

  // An answer the list spells another way: "08" is "August"; "Yes" to "I confirm" / "Acknowledged".
  const MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];
  function sameMeaning(opts, value) {
    const v = String(value ?? "").trim();
    if (/^\d{1,2}$/.test(v) && +v >= 1 && +v <= 12) return opts.find((o) => norm(text(o)).startsWith(MONTHS[+v - 1].slice(0, 3))) || null;
    if (/^yes$/i.test(v)) return opts.length <= 3 ? opts.find((o) => /^(yes|i (confirm|agree|accept|acknowledge|understand|certify|have read)|confirm|agree|accept|acknowledged?|understood)/i.test(text(o)) && !/\bnot\b|n't/i.test(text(o))) || null : null;
    return null;
  }
  const DECLINE_OPT = /decline|not (wish|want) to|prefer not|don.?t wish|choose not|rather not|not to (answer|disclose|self)|not (declared|disclosed|specified)|undeclared/i;
  async function selectCombo(el, value) {
    await openCombo(el);
    await sleep(250);
    const pickIn = (opts) => (/^decline$/i.test(String(value)) ? opts.find((o) => DECLINE_OPT.test(text(o))) : null) || best(opts, value, text) || sameMeaning(opts, value);
    let pick = pickIn(listOptions(el));
    if (!pick && /^decline$/i.test(String(value))) { el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); return false; }
    if (!pick) {      // a typeahead: type like a person would (no blur, which closes the list) and wait for the suggestions
      el.focus();
      if (el.tagName === "INPUT") typeQuiet(el, String(value)); else setNative(el, value);
      el.dispatchEvent(new KeyboardEvent("keyup", { key: String(value).slice(-1) || "a", bubbles: true }));
      for (let i = 0; i < 8 && !pick; i++) {
        await sleep(400);
        const opts = listOptions(el);
        // a lone result counts only if it shares a word that says something ("Waterloo, ON, Canada" for
        // "Waterloo, Ontario, Canada"; never "University of Washington" for "University of Waterloo")
        const lone = opts.length === 1 && norm(String(value)).split(" ").some((w) => w.length > 2 && !FILLER.has(w) && norm(text(opts[0])).split(" ").includes(w));
        pick = pickIn(opts) || (lone ? opts[0] : null);
      }
    }
    if (!pick) { el.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); return false; }
    pick.scrollIntoView?.({ block: "nearest" });
    realClick(pick);
    await sleep(300);
    return true;
  }

  // A text box that offers places as you type and only keeps one picked from its list (Lever's
  // "Current location" empties itself otherwise; Google Places boxes on company sites).
  const SUGGEST_LIST = ".dropdown-results, [class*='autocomplete' i] ul, [class*='suggestion' i], .pac-container";
  const suggests = (el) => el.tagName === "INPUT" && (el.getAttribute("aria-autocomplete") === "list" || /location-input/.test(el.className)
    || (!!containerOf(el)?.querySelector(SUGGEST_LIST) && /location|city|address|where/i.test(labelFor(el) + " " + el.name)));
  const suggestions = (el) => [...(containerOf(el)?.querySelectorAll(".dropdown-results > *, [role=option], [class*='suggestion' i] li, [class*='autocomplete' i] li") || []),
    ...document.querySelectorAll(".pac-container .pac-item")].filter((o) => visible(o) && text(o));
  async function typeahead(el, value) {
    const parts = String(value).split(/\s*,\s*/).filter(Boolean);
    const tries = [...new Set([String(value), parts.slice(0, 2).join(", "), parts[0]].filter(Boolean))];
    for (const q of tries) {
      el.focus();
      typeQuiet(el, q);
      el.dispatchEvent(new KeyboardEvent("keydown", { key: q.slice(-1), bubbles: true }));
      el.dispatchEvent(new KeyboardEvent("keyup", { key: q.slice(-1), bubbles: true }));
      for (let i = 0; i < 10; i++) {
        await sleep(400);
        const opts = suggestions(el);
        const pick = best(opts, value, text) || best(opts, q, text) || (opts.length && norm(text(opts[0])).startsWith(norm(parts[0])) ? opts[0] : null);
        if (pick) { realClick(pick); await sleep(500); return !!el.value.trim(); }
      }
    }
    setNative(el, value);          // no list came up: leave the text, as a person would
    return !!el.value.trim();
  }

  // A dropdown answer, then the plan's other spellings ("Other" when your school isn't in a US-only list)
  async function comboWithAlts(el, step) {
    for (const v of [step.value, ...(step.alts || [])]) {
      if (v == null || v === "") continue;
      if (await selectCombo(el, v)) return true;
      typeQuiet(el, "");
    }
    return false;
  }

  async function upload(el, job, kind, name) {
    if (kind === "resume" && job.variant) kind = "resume_" + job.variant;     // Support: the résumé you picked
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
        if (f.type === "prompt") return pickPrompt(el, [step.value, ...(step.alts || [])]);
        if (f.type === "listbox") return pickListbox(el, step.value);
        if (f.type === "combobox") return comboWithAlts(el, step);
        if (suggests(el)) return typeahead(el, fit(el, step.value));
        if (isWdDate(el)) return typeWdDate(el, step.value);
        setNative(el, fit(el, step.value));
        return true;
      case "select":
        if (f.type === "listbox") return pickListbox(el, step.value);
        if (f.type === "prompt") return pickPrompt(el, [step.value, ...(step.alts || [])]);
        if (f.type === "select") {
          const o = best([...el.options], step.value, text) || sameMeaning([...el.options].filter((x) => x.value), step.value);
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
        if (f.type === "buttons") { const b = best(f.els, step.value, text); if (b && !btnOn(b)) { realClick(b); await sleep(250); } return !!b; }
        if (f.type === "combobox") return comboWithAlts(el, step);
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
  // CAPTCHAs and bot checks. Only a challenge a person has to answer counts:
  //  - invisible reCAPTCHA / hCaptcha (just a "Protected by" badge, as on every iCIMS form) never does;
  //  - a checkbox that's already been ticked (its response token is filled in) is done;
  //  - a challenge frame parked off-screen or hidden until needed isn't showing.
  // The agent never clicks or answers a challenge itself; when one is really showing, the tab waits
  // for you and carries on by itself once you've solved it.
  const CAPTCHA_SRC = /recaptcha\/(api2|enterprise)\/(anchor|bframe)|hcaptcha\.com|challenges\.cloudflare\.com|captcha/i;
  function shownOnPage(el) {
    if (window.__caNoLayout) return true;
    for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity) < 0.1) return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 40 && r.height > 40 && r.top + scrollY > -50 && r.left + scrollX > -50;
  }
  function captchaSolved() {
    return [...document.querySelectorAll("textarea[name='g-recaptcha-response'], textarea[name='h-captcha-response'], input[name='cf-turnstile-response'], textarea[id^='g-recaptcha-response']")]
      .some((t) => (t.value || "").length > 20);
  }
  function visibleChallenge() {
    const frames = [...document.querySelectorAll("iframe")].filter((f) => CAPTCHA_SRC.test(f.src || "")
      && !/size=invisible|frame=checkbox-invisible/i.test(f.src) && shownOnPage(f));
    // a picture puzzle that popped up (reCAPTCHA bframe, hCaptcha challenge) always needs a person
    if (frames.some((f) => /bframe|frame=challenge/i.test(f.src))) return true;
    return frames.length > 0 && !captchaSolved();
  }
  // An "I'm not a robot" box sitting on a real form (usually right by Submit), with no picture
  // puzzle open. That doesn't stop the filling: everything else is filled and the tab waits as
  // "Ready" for you to tick it and press Submit.
  function captchaBoxOnForm() {
    if (!visibleChallenge() || onInterstitial()) return false;
    if ([...document.querySelectorAll("iframe")].some((f) => CAPTCHA_SRC.test(f.src || "") && /bframe|frame=challenge/i.test(f.src) && shownOnPage(f))) return false;
    return deepAll("input:not([type=hidden]), textarea, select").filter(visible).length >= 3;
  }
  // Turnstile and some reCAPTCHA checkboxes tick themselves after a few seconds in a normal browser.
  async function challengeBlocking(waitMs = 12000) {
    const end = Date.now() + waitMs;
    while (visibleChallenge()) {
      if (Date.now() > end) return true;
      status("Waiting for the site's bot check to clear on its own");
      await sleep(1500);
    }
    return false;
  }
  // "Just a moment…" / "Checking your browser" pages (Cloudflare, Akamai, Imperva) pass by themselves
  // in a real browser; wait for them instead of giving up on the job.
  const INTERSTITIAL_TITLE = /^(just a moment|attention required|please wait|one moment|checking your browser|verifying|security check|access check)/i;
  const INTERSTITIAL_TEXT = /checking (if the site connection is secure|your browser)|verif(y|ying) you are (a )?human|needs to review the security of your connection|please (wait|stand by) while we (verify|check)|enable javascript and cookies to continue/i;
  const onInterstitial = () => INTERSTITIAL_TITLE.test(document.title || "") ||
    (INTERSTITIAL_TEXT.test(pageText().slice(0, 3000)) && deepAll("input:not([type=hidden]), textarea, select").length < 3);
  async function passInterstitial(waitMs = 45000) {
    const end = Date.now() + waitMs;
    while (onInterstitial()) {
      if (Date.now() > end) return false;
      status("Waiting for the site's security check to finish");
      await sleep(2000);
    }
    return true;
  }
  // Cookie banners: always the privacy-friendly choice (reject / necessary only), never "Accept all".
  const COOKIE_REJECT = /^(reject( all)?( non-?essential| optional)?( cookies)?|decline( all)?( optional| non-?essential)?( cookies)?|deny( all)?|refuse( all)?|disagree|only (necessary|essential|required)( cookies)?|(use |allow |accept )?(only )?(strictly )?(necessary|essential|required) (cookies )?only|continue without accepting|necessary cookies only)$/i;
  function dismissCookies() {
    if (window.__caNoLayout) return false;
    for (const b of deepAll("button, [role=button], a")) {
      if (!visible(b) || !COOKIE_REJECT.test(text(b))) continue;
      const box = b.closest("[id*=cookie i], [class*=cookie i], [id*=consent i], [class*=consent i], [id*=onetrust i], [aria-label*=cookie i], [aria-label*=consent i], [role=dialog], [role=alertdialog]");
      if (box && /cookie|consent|privacy|tracking/i.test(text(box).slice(0, 2000))) { realClick(b); return true; }
    }
    return false;
  }
  // Is the page asking you to sign in / make an account / verify with a code before it lets you apply?
  const SIGNIN_BTN = /^(sign ?in|log ?in|create (an |your )?account|sign ?up|register|continue with (email|phone|google|apple|linkedin)|send (me )?(a )?(code|link))$/i;
  function signinWall() {
    if (deepAll("input[type=password]").some(visible)) return true;
    const fields = deepAll("input:not([type=hidden]):not([type=password]):not([type=email]), textarea, select").filter(visible).length;
    return fields < 3 && deepAll("button, a, [role=button], input[type=submit]").some((b) => visible(b) && SIGNIN_BTN.test((text(b) || b.value || "").trim()));
  }
  const SUBMIT_TEXT = /^(submit( application)?|send application|apply|submit your application|finish|complete application)$/i;
  const NEXT_TEXT = /^(next|continue|save (and|&) continue|next step|proceed|review( application)?)\b/i;
  // The form's own Submit: a button that says "submit" beats a bare "Apply" (Greenhouse's "Apply" at
  // the top only scrolls down to the form), and one inside the form that holds the fields beats one outside.
  function submitButton() {
    const cands = deepAll("button, input[type=submit], [role=button]").filter(visible).filter((b) => !b.closest("[data-ca-ignore]"));
    const inForm = (b) => { const f = b.closest("form"); return !!f && deepAll("input:not([type=hidden]), textarea, select", f).length >= 2; };
    const rank = (b) => (/submit|send/i.test(text(b) || b.value || "") ? 2 : 0) + (inForm(b) ? 1 : 0);
    const named = cands.filter((b) => SUBMIT_TEXT.test(text(b) || b.value || "") && !/linkedin|indeed|seek/i.test(text(b)));
    return named.sort((x, y) => rank(y) - rank(x))[0]
      || cands.find((b) => b.type === "submit" && !/search|linkedin|next|continue/i.test(text(b) || b.value || ""));
  }
  function nextButton() {
    return deepAll("button, input[type=submit], [role=button], a").filter(visible)
      .find((b) => NEXT_TEXT.test((text(b) || b.value || "").trim()) && !b.closest("[data-ca-ignore], nav, footer"));
  }
  function errorsOnPage() {
    return deepAll("[aria-invalid='true'], [role='alert'], .error, [class*='error' i], [data-automation-id='inputAlert'], [data-automation-id='errorHeading'], [data-automation-id='errorMessage']")
      .filter((e) => visible(e) && !e.closest("[data-ca-ignore]")).map(text)
      .filter((t) => t && t.length < 200 && !/^(?!.*(\b(fail|error|invalid|unable|not|too (large|big))|n't)).*\b(success(fully)?|uploaded|saved)\b/i.test(t))   // Workday's "resume.pdf successfully uploaded" is news, not an error
      .slice(0, 8);
  }
  function codeInputs() {
    const boxes = [...document.querySelectorAll("input[id^='security-input'], input[maxlength='1']")].filter(visible);
    if (boxes.length >= 6) return boxes;
    const one = [...document.querySelectorAll("input")].filter(visible).find((i) => /code|verif|security/i.test(labelFor(i) + " " + i.name + " " + i.id) && !i.value);
    return one ? [one] : [];
  }
  // A box for a code the site just emailed, in the middle of applying (not "Postal code").
  function codeBoxes() {
    const split = [...document.querySelectorAll("input[id^='security-input'], input[maxlength='1']")].filter(visible);
    if (split.length >= 4) return split;
    const one = deepAll("input").filter((i) => visible(i) && !i.value && !["hidden", "password", "checkbox", "radio", "file"].includes(i.type))
      .find((i) => /(verification|security|one[- ]?time|confirmation|access|auth\w*|email(ed)?) ?(pass)?code|passcode|\botp\b|enter (the|your) code|code (we|from|sent)/i.test(labelFor(i) + " " + i.name + " " + i.id + " " + (i.placeholder || ""))
        && !/postal|zip|country|area|promo|referr|phone|dial|coupon/i.test(labelFor(i) + " " + i.name));
    return one && deepAll("input:not([type=hidden]), textarea, select").filter(visible).length <= 4 ? [one] : [];
  }
  // "Thank you for your interest in X" is also how many job descriptions end: the words only count
  // once the form is gone (a real confirmation replaces it).
  // A posting taken down: "Job not found" (Ashby), Greenhouse's redirect to the board with ?error=true,
  // "no longer accepting applications". Nothing to fill, and nothing for you to do either.
  const CLOSED = /job (was )?not found|page you('re| are) looking for (doesn.?t|does not) exist|(job|position|posting|role|requisition|page) (you('re| are) looking for )?(is |has been |was )?(no longer (available|open|active|accepting)|closed|filled|expired|removed|not found)|no longer (accepting|taking) applications|(this|the) (job|position|posting|role) (has )?(closed|expired)|not accepting applications/i;
  const postingClosed = () => deepAll("input:not([type=hidden]), textarea, select").filter((e) => visible(e) && !isTrap(e) && !isGhost(e) && e.type !== "search").length < 2
    && (CLOSED.test(pageText().slice(0, 4000)) || (/[?&]error=true\b/.test(location.search) && /greenhouse/.test(location.hostname)));
  const confirmed = () => /confirmation|thank/i.test(location.pathname)
    || (CONFIRM.test(pageText()) && deepAll("input:not([type=hidden]), textarea, select").filter((e) => visible(e) && !isTrap(e) && !isGhost(e)).length < 3);

  // ------------------------------------------------------------------ live status (a small banner on the page + the popup/dashboard)
  function overlay(msg) {
    if (window.__caNoLayout) return;
    let b = document.getElementById("__ca_status");
    if (!b) {
      b = document.createElement("div");
      b.id = "__ca_status";
      b.setAttribute("data-ca-ignore", "");
      b.style.cssText = `position:fixed;top:${document.getElementById("__ca_support") ? 60 : 10}px;right:10px;z-index:2147483647;` + "max-width:340px;padding:8px 12px;border-radius:9px;" +
        "background:#1d2433;color:#fff;font:12px/1.4 -apple-system,system-ui,sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.25);pointer-events:none;opacity:.94";
      (document.body || document.documentElement).appendChild(b);
    }
    document.documentElement.dataset.caGen = GEN;
    b.textContent = "Co-op Agent · " + msg;
  }
  // On a tab waiting for you: what's needed, and a button to hand the form back to the agent.
  // After a sign-in or CAPTCHA you clear on a waiting tab, the agent notices and carries on by itself.
  let watching = "";
  async function watchWall(wall) {
    if (!wall || watching) return;
    watching = wall;
    const startUrl = location.href;
    let clear = 0;
    while (alive() && watching) {
      await sleep(2500);
      let ok = false;
      if (wall === "captcha") ok = !onInterstitial() && !visibleChallenge();
      else if (wall === "signin") ok = !signinWall() && (location.href !== startUrl || deepAll("input:not([type=hidden]), textarea, select").filter(visible).length >= 3);
      clear = ok ? clear + 1 : 0;
      if (clear >= 2) {
        watching = "";
        status(wall === "captcha" ? "Check cleared — carrying on" : "Signed in — carrying on");
        await send({ type: "resume_parked", auto: true });
        return;
      }
    }
  }
  function parkedBanner(note, wall) {
    watchWall(wall);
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
    hint.textContent = wall === "captcha" ? "Solve it on this tab and the agent carries on by itself (or press Continue)."
      : wall === "signin" ? "Sign in on this tab and the agent carries on by itself once the form shows (or press Continue)."
      : "Do that, then hand it back and the agent carries on from this page (it won't change what you filled).";
    const btn = document.createElement("button");
    btn.textContent = "Continue ▸";
    btn.style.cssText = "margin-top:8px;padding:5px 12px;border:0;border-radius:7px;background:#fff;color:#1d2433;font:600 12px -apple-system,system-ui,sans-serif;cursor:pointer";
    btn.onclick = async () => {
      watching = "";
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
  // ignoreHidden=false: some sites mark the whole page aria-hidden while a banner or dialog is up,
  // which used to hide every element from Claude ("the element list is empty").
  function snapshot(ignoreHidden = true) {
    NAV = {};
    let n = 0;
    const out = [];
    const add = (el, d) => { const id = "e" + n++; NAV[id] = el; out.push({ id, ...d }); };
    const seen = new Set();
    const sel = "input, textarea, select, button, a[href], [role=button], [role=combobox], [role=option], [role=radio], [role=checkbox], [role=tab], [role=link], [contenteditable=true]";
    for (const el of deepAll(sel)) {
      if (out.length >= 260) break;
      if (seen.has(el) || el.closest("[data-ca-ignore]")) continue;
      if (isWdDate(el)) {                        // a split date box: Claude sees it as the box it is ("From Month")
        seen.add(el);
        if (!wdDateShown(el)) continue;
        const part = /dateSection(Month|Day|Year)/.exec(el.getAttribute("data-automation-id"))[1];
        add(el, { kind: "text", label: `${cleanLabel(labelFor(el))} ${part}`.trim(), value: el.value || "", required: isRequired(el, labelFor(el)) || undefined,
          placeholder: part === "Year" ? "YYYY" : part === "Month" ? "MM" : "DD" });
        continue;
      }
      if (ignoreHidden && el.closest("[aria-hidden=true]")) continue;
      seen.add(el);
      const tag = el.tagName, type = (el.type || "").toLowerCase(), role = el.getAttribute("role") || "";
      if (inPills(el)) continue;                 // what a search box already holds is its value, not an option
      if (tag === "BUTTON" && el.matches(LISTBOX_BTN) && cleanLabel(labelFor(el)) && visible(el)) {
        add(el, { kind: "dropdown", label: cleanLabel(labelFor(el)), value: BLANK_PICK.test(text(el)) ? "" : text(el),
          required: /required/i.test(el.getAttribute("aria-label") || "") || isRequired(el, labelFor(el)) || undefined });
        continue;
      }
      if (tag === "INPUT" && isPrompt(el) && visible(el)) {
        add(el, { kind: "search-select", label: cleanLabel(labelFor(el)), value: promptPills(el).join("; "), required: isRequired(el, labelFor(el)) || undefined });
        continue;
      }
      if (type === "hidden" || type === "password") { if (type === "password" && visible(el)) add(el, { kind: "password", label: cleanLabel(labelFor(el)) }); continue; }
      if (type !== "file" && !visible(el) && !((type === "radio" || type === "checkbox") && visible(el.closest("label") || el.parentElement))) continue;
      if (["INPUT", "TEXTAREA"].includes(tag) && !["radio", "checkbox"].includes(type) && (isTrap(el) || isGhost(el))) continue;   // Claude never sees a honeypot
      const err = el.getAttribute("aria-invalid") === "true" ? (text(containerOf(el)?.querySelector("[class*='error' i], [role=alert]")) || "invalid") : undefined;
      if (tag === "SELECT") {
        add(el, { kind: "select", label: cleanLabel(labelFor(el)), value: text(el.options[el.selectedIndex]) || "", required: isRequired(el, labelFor(el)) || undefined,
          options: [...el.options].map(text).filter(Boolean).slice(0, 60), error: err });
      } else if (tag === "TEXTAREA" || el.isContentEditable || (tag === "INPUT" && !["radio", "checkbox", "file", "submit", "button", "image", "reset"].includes(type))) {
        const combo = isCombo(el);
        add(el, { kind: combo ? "combobox" : tag === "TEXTAREA" ? "textarea" : "text" + (type && type !== "text" ? ":" + type : ""),
          label: cleanLabel(labelFor(el)), value: ((combo ? comboValue(el) : el.value) ?? text(el)).slice(0, 300), required: isRequired(el, labelFor(el)) || undefined,
          placeholder: el.placeholder || undefined, maxlength: el.maxLength > 0 ? el.maxLength : undefined, error: err });
      } else if (type === "radio" || type === "checkbox" || role === "radio" || role === "checkbox") {
        const group = type === "radio" || role === "radio" ? text(el.closest("fieldset")?.querySelector("legend")) || cleanLabel(labelFor(el.closest("fieldset") || el)) : undefined;
        add(el, { kind: type || role, label: cleanLabel(optionLabel(el) || text(el)), group: group || undefined,
          checked: !!(el.checked || el.getAttribute("aria-checked") === "true"), required: isRequired(el, labelFor(el)) || undefined, error: err });
      } else if (type === "file") {
        add(el, { kind: "file", label: cleanLabel(labelFor(el) || text(containerOf(el)).slice(0, 80)), value: el.files?.[0]?.name || shownFile(el), required: isRequired(el, labelFor(el)) || undefined });
      } else {
        const t = (text(el) || el.value || el.getAttribute("aria-label") || el.title || "").slice(0, 80);
        if (!t) continue;
        if (tag === "A" && (el.closest("nav, header, footer") || out.filter((x) => x.kind === "link").length > 50)) continue;
        add(el, { kind: role === "option" ? "option" : tag === "A" ? "link" : "button", label: role === "option" && !isLeaf(el) ? t + " ›" : t,
          selected: el.getAttribute("aria-selected") === "true" || undefined, disabled: el.disabled || el.getAttribute("aria-disabled") === "true" || undefined });
      }
    }
    if (!out.length && ignoreHidden) return snapshot(false);
    return {
      url: location.href, title: document.title, elements: out, errors: errorsOnPage(), captcha_box: captchaBoxOnForm() || undefined,
      text: pageText().replace(/\n{2,}/g, "\n").slice(0, 4000),
    };
  }

  // ------------------------------------------------------------------ doing what Claude asked
  // "Submit"/"Apply" on a page that's already a form (not the "Apply" link on a job posting)
  function isFinalSubmit(el) {
    const t = (text(el) || el.value || "").trim();
    if (NEXT_TEXT.test(t) || !SUBMIT_TEXT.test(t)) return false;
    const fields = deepAll("input:not([type=hidden]), textarea, select").filter((e) => visible(e) || e.type === "file");
    return fields.length >= 3;
  }
  function realClick(el) {
    el.scrollIntoView?.({ block: "center" });
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup"]) el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window }));
    el.click();
  }
  async function pickFromOpenList(value) {
    const opts = deepAll("[role=option], .select__option, [id*='-option-'], li[class*='option' i]").filter((o) => visible(o) && !inPills(o));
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
        if (el.getAttribute("role") === "option" && el.querySelector("[data-automation-id='promptOption']")) { await clickRow(el); return true; }
        realClick(el); await sleep(600); return true;
      case "type":
        if (el.tagName === "INPUT" && isPrompt(el)) { await openPrompt(el); typeQuiet(el, a.value); await sleep(300); pressEnter(el); await sleep(1500); return true; }
        if (String(el.isContentEditable ? text(el) : el.value ?? "").trim() === String(a.value ?? "").trim()) return true;   // already says that
        el.scrollIntoView?.({ block: "center" });
        if (el.isContentEditable) { el.focus(); el.textContent = a.value; el.dispatchEvent(new Event("input", { bubbles: true })); return true; }
        if (isWdDate(el)) return typeWdDate(el, a.value);
        setNative(el, fit(el, a.value));
        el.dispatchEvent(new KeyboardEvent("keyup", { key: a.value.slice(-1) || "a", bubbles: true }));
        await sleep(500);
        return true;
      case "select": {
        if (el.matches?.(LISTBOX_BTN)) return pickListbox(el, a.value);
        if (el.tagName === "INPUT" && isPrompt(el)) return pickPrompt(el, [a.value]);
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
      case "upload_resume": return hasFile(el) || upload(el, job, "resume", uploadName);
      case "upload_cover": return hasFile(el) || upload(el, job, "cover", uploadName);
      case "scroll": window.scrollBy(0, (a.value === "up" ? -0.8 : 0.8) * innerHeight); await sleep(400); return true;
      case "wait": await sleep(Math.min(5, Math.max(0.5, parseFloat(a.value) || 1)) * 1000); return true;
    }
    return false;
  }

  // ------------------------------------------------------------------ accounts: sign in, or make one (rules only, never Claude)
  // Most hiring sites want an account before the form. The agent keeps one per site: your
  // application email and a password generated on first use, stored in the macOS Keychain. The
  // password comes from the local server straight into the page's password box; it is never put
  // in the plan, the trace, a status line or anything Claude sees. Sign-in providers (Google,
  // Apple, LinkedIn...) are never used, and the server refuses hosts that aren't hiring systems.
  const ACCOUNT_NOTE = "Account needed";     // the Stuck card's whole note when a site wants an account
  const pwFields = () => deepAll("input[type=password]").filter((e) => visible(e) && !isTrap(e));
  const acctScope = (el) => el.closest("form, [role=dialog], [data-automation-id='signInContent']") || el.closest("main") || document.body;
  const btnText = (b) => (text(b) || b.value || b.getAttribute("aria-label") || "").trim();
  const clickables = (root) => deepAll("button, a, [role=button], input[type=submit]", root).filter(visible);
  const SOCIAL = /google|apple|linkedin|facebook|microsoft|github|\bsso\b|seek|indeed/i;
  const TO_SIGNIN = /^(sign ?in|log ?in|already (have|registered|a member).*|returning (user|candidate|applicant).*|have an account\??.*)$/i;
  const TO_CREATE = /^(create (an |a |your |my )?(new )?account|sign ?up|register( now)?|new (user|candidate|applicant).*|don.?t have an account\??.*|create (a |your )?(candidate )?profile)$/i;
  const EMAIL_FIRST = /^((sign ?in|log ?in|continue|sign ?up|register|apply) with (your )?e-?mail( address)?|use (my |an )?e-?mail( address)?( instead)?)$/i;
  const ACCT_EXISTS = /already (exists|registered|in use|been (used|registered|taken)|have an account)|account (already )?exists|e-?mail.{0,40}(taken|in use|already)/i;
  const ACCT_BAD = /invalid|incorrect|wrong (e-?mail|user|password)|not (valid|recogni[sz]ed|found)|doesn.?t match|do(es)? not match|could ?n.?t (sign|log)|unable to (sign|log)|locked|too many/i;
  const ACCT_VERIFY = /verif(y|ication)|activate your|activation (e-?mail|link)|confirm your (e-?mail|account)|check your (e-?mail|inbox)|sent (you )?(an? )?(e-?mail|link|message)/i;
  function accountPage() {
    const pw = pwFields();
    if (pw.length >= 2) return "create";
    if (pw.length === 1) {
      const head = text(acctScope(pw[0]).querySelector("h1, h2, h3, [role=heading]"));
      if (/new-password/i.test(pw[0].getAttribute("autocomplete") || "") || (/create (an |your |my |a )?(new )?account|sign ?up|register/i.test(head) && !/sign ?in|log ?in/i.test(head))) return "create";
      return "signin";
    }
    if (clickables(document).some((b) => EMAIL_FIRST.test(btnText(b))) && deepAll("input:not([type=hidden]), textarea, select").filter(visible).length < 3) return "chooser";
    return null;
  }
  const acctMessages = () => [...new Set(deepAll("[role=alert], [aria-live], [data-automation-id='errorMessage'], [data-automation-id='inputAlert'], [class*='error' i], [class*='alert' i]")
    .filter((e) => visible(e) && !e.closest("[data-ca-ignore]")).map(text).filter((t) => t && t.length < 300))].join(" | ").slice(0, 600);
  const formFields = () => deepAll("input:not([type=hidden]):not([type=password]), textarea, select, " + LISTBOX_BTN).filter(visible).length;
  const acct = (action, extra = {}) => send({ type: "account", action, ...extra });

  async function accountStep(job, ctx) {
    let kind = accountPage();
    // a page still drawing itself (Workday's spinner after Apply) has neither a form nor a sign-in yet
    for (let i = 0; !kind && i < 10 && formFields() < 3; i++) { await sleep(800); kind = accountPage(); }
    if (!kind) {
      // Past the wall: the sign-in worked, so a later visit (the site timed out) starts its count afresh
      if (ctx.acct && ctx.acct.signins) { ctx.acct.signins = 0; ctx.acct.switches = 0; await send({ type: "ctx", patch: { acct: ctx.acct } }); }
      return null;
    }
    const a = ctx.acct = ctx.acct || { creates: 0, signins: 0, switches: 0 };
    const save = () => send({ type: "ctx", patch: { acct: ctx.acct } });
    const wall = (why) => ({ needs_you: why, wall: "signin", account: true });
    const info = await acct("peek");
    if (a.hadPw === undefined) { a.hadPw = !!info.state; }       // a password from an earlier visit: the account may already exist
    if (info.error || !info.allowed) return wall(`this site wants you to sign in or create an account (${info.reason || info.error})`);
    if (kind === "chooser") {
      if (a.switches++ > 7) return wall("couldn't get past the sign-in choices");
      realClick(clickables(document).find((b) => EMAIL_FIRST.test(btnText(b))));
      await save(); await sleep(1800);
      return "moved";
    }
    const scope = acctScope(pwFields()[0]);
    // A "choose a password" box inside the application form itself (the account is made when you
    // submit): fill it and press nothing, so the form is never sent by this step.
    const others = deepAll("input:not([type=hidden]):not([type=password]):not([type=checkbox]):not([type=radio]), textarea, select, " + LISTBOX_BTN, scope)
      .filter((e) => visible(e) && !isTrap(e)).length;
    if (others > 3) {
      if (a.inline) return null;
      const c = await acct("get");
      if (c.error || c.blocked || !c.password) return wall(`an account is needed here (${c.blocked || c.error || "no password"})`);
      for (const box of pwFields()) setNative(box, c.password);
      a.inline = true;
      await save();
      return null;
    }
    // An account the agent already has here -> sign in. Otherwise make one.
    const want = info.state === "active" || a.created || a.exists ? "signin" : "create";
    if (kind !== want) {
      const rx = want === "signin" ? TO_SIGNIN : TO_CREATE;
      const near = scope.closest("[data-automation-id='signInContent'], [role=dialog]") || scope.parentElement || scope;   // the link beside the form before the page header's
      const link = [...clickables(scope), ...clickables(near), ...clickables(document)].find((b) => rx.test(btnText(b)) && !SOCIAL.test(btnText(b)));
      const trySaved = !link && kind === "signin" && info.state === "new";     // made earlier (iCIMS makes it with the profile form): just sign in
      if (!trySaved) {
        if (!link || a.switches++ > 7) return wall(want === "create" ? "sign-in page with no way to create an account" : "couldn't find the sign-in form");
        status(want === "signin" ? "Going to the sign-in form" : "Going to Create Account");
        realClick(link);
        await save(); await sleep(1800);
        return "moved";
      }
    }
    if (kind === "create" && a.creates >= 1 && a.hadPw && !a.exists) {
      // An earlier visit made the account (its confirmation was never seen): sign in with that password.
      a.exists = true;
      await save();
      return "moved";
    }
    // An attempt the page cut short (it moved before saying anything) gets one more go
    if (kind === "create" && a.creates === 1 && !a.last && !a.created && !a.retried) { a.retried = true; a.creates = 0; }
    if (kind === "create" ? a.creates >= 1 : a.signins >= 2) return wall(kind === "create" ? "couldn't create the account: " + (a.last || "the site didn't accept it") : "couldn't sign in with the saved password");
    const creds = await acct("get");
    if (creds.error || creds.blocked || !creds.password) return wall(`an account is needed here (${creds.blocked || creds.error || "no password"})`);
    status(kind === "create" ? "Creating your account on this site" : "Signing in");
    const emailBox = deepAll("input", scope).filter((e) => visible(e) && !isTrap(e) && e.type !== "password" && !["checkbox", "radio", "hidden", "file"].includes(e.type)
      && (e.type === "email" || /e-?mail|user ?name|login/i.test([labelFor(e), e.name, e.id, e.getAttribute("autocomplete"), e.getAttribute("data-automation-id")].join(" "))))[0];
    if (emailBox && emailBox.value.trim().toLowerCase() !== creds.email.toLowerCase()) { setNative(emailBox, creds.email); await jitter(150, 300); }
    for (const box of pwFields()) { setNative(box, creds.password); await jitter(150, 300); }
    if (kind === "create") {
      for (const c of deepAll("input[type=checkbox]", scope)) {      // "I agree to the terms": yes. Marketing: never.
        const l = `${labelFor(c)} ${optionLabel(c)}`;
        if (c.checked || isTrap(c)) continue;
        if (/agree|accept|consent|terms|privacy|have read|acknowledge/i.test(l) && !/market|newsletter|sms|text message|job alert|promot|talent (community|network)/i.test(l)) c.click();
      }
    }
    const SUBMIT_ACCT = kind === "create" ? /^(create( my| an| your)? account|sign ?up|register|continue|next|submit|create profile)$/i : /^(sign ?in|log ?in|continue|next|submit)$/i;
    const btn = scope.querySelector("[data-automation-id='click_filter']") || clickables(scope).find((b) => SUBMIT_ACCT.test(btnText(b)) && !SOCIAL.test(btnText(b)))
      || scope.querySelector("button[type=submit], input[type=submit]");
    if (!btn) return wall("couldn't find the button to " + (kind === "create" ? "create the account" : "sign in"));
    if (kind === "create") a.creates++; else a.signins++;
    a.switches = 0;                 // each real attempt gets its own way round the sign-in / create screens
    await save();
    const since = Math.floor(Date.now() / 1000) - 15;
    const verifyBefore = ACCT_VERIFY.test(pageText().slice(0, 3000));   // a page that already talked about verifying says nothing new
    await jitter(400, 900);
    realClick(btn);
    for (let i = 0; i < 16; i++) {                                    // what did the site say?
      await sleep(900);
      const gone = !pwFields().length;
      const msg = acctMessages();
      if (kind === "create" && ACCT_EXISTS.test(msg)) { a.exists = true; a.last = "the email already has an account"; await save(); return "moved"; }   // try signing in next
      // Workday goes back to its sign-in form with "verify your account from the email we sent": the
      // password box is still there, so the notice counts wherever it shows.
      // On a sign-in form, "verify your account first" is about an account made earlier: its email is older.
      if (ACCT_VERIFY.test(msg) || (i >= 1 && !verifyBefore && ACCT_VERIFY.test(pageText().slice(0, 3000)))
        || (gone && formFields() < 3 && ACCT_VERIFY.test(pageText().slice(0, 3000)))) return verifyAccount(job, ctx, kind === "signin" ? since - 3 * 86400 : since);
      // Some Workday sites go straight back to a plain sign-in form after Create Account, saying
      // nothing (Trane): the account was made and a "verify your candidate account" email is on its way.
      if (kind === "create" && i >= 2 && !ACCT_BAD.test(msg) && accountPage() === "signin" && pwFields().length === 1) {
        a.created = true;
        await acct("mark", { state: "active", note: "created by the agent" });
        await save();
        return verifyAccount(job, ctx, since);
      }
      if (kind === "signin" && !gone && i >= 1 && /verif|activat|confirm (your )?(e-?mail|account)/i.test(msg) && !a.reverified) {
        a.reverified = true;          // made earlier, never confirmed: the link is still in Gmail
        return verifyAccount(job, ctx, since - 3 * 86400);
      }
      if (!gone && i >= 2 && ACCT_BAD.test(msg)) {
        a.last = msg.slice(0, 120);
        if (kind === "signin") {
          await acct("mark", { state: a.exists ? "exists" : "failed", note: a.last });
          return wall(a.exists ? "your email already has an account on this site with a password the agent doesn't know. Sign in (or reset the password), then Continue"
            : "couldn't sign in with the saved password: " + a.last);
        }
        await save();
        return "moved";       // the create form is still up with an error; the attempt cap stops a loop
      }
      if (gone) {
        a.created = true;
        await acct("mark", { state: "active", note: kind === "create" ? "created by the agent" : "" });
        await save();
        status(kind === "create" ? "Account created" : "Signed in");
        return "moved";
      }
    }
    a.last = (acctMessages() || errorsOnPage().join(" | ") || "nothing changed after pressing " + btnText(btn)).slice(0, 160);
    await save();
    return "moved";
  }
  // The site emailed a link or a code to confirm the address. Links are only followed when they
  // go back to this same site (the server checks that); anything else waits for you.
  async function verifyAccount(job, ctx, since) {
    ctx.acct.created = true;
    await acct("mark", { state: "active", note: "created by the agent; email confirmation pending" });
    await send({ type: "ctx", patch: { acct: ctx.acct } });
    for (let i = 0; i < 6 && alive(); i++) {
      status("Waiting for the confirmation email");
      const boxes = codeBoxes();
      if (boxes.length) {
        const r = await send({ type: "api", path: "/api/code", method: "POST", body: { job_id: job.id, since, timeout: 20 } });
        if (r.code) { await enterCode(boxes, r.code); return "moved"; }
        continue;
      }
      const r = await send({ type: "api", path: "/api/verify_link", method: "POST", body: { host: location.hostname, since, timeout: 20 } });
      // Nothing in Gmail (or only an expired link): ask the site to send it again, once (Workday's
      // "Resend Account Verification"), and look for that email from now on.
      const resend = !r.link && !ctx.acct.resent && clickables(document).find((b) => /^resend (account )?(verification|activation|confirmation)( e-?mail| link)?$|^resend( the)? (e-?mail|link)$/i.test(btnText(b)));
      if (resend) {
        ctx.acct.resent = true;
        await send({ type: "ctx", patch: { acct: ctx.acct } });
        status("Asking the site to send the confirmation email again");
        realClick(resend);
        since = Math.floor(Date.now() / 1000) - 15;
        await sleep(2500);
        continue;
      }
      if (r.link && /^https:\/\//i.test(r.link)) {
        ctx.acct.verified = true;
        await send({ type: "ctx", patch: { acct: ctx.acct } });
        status("Opening the confirmation link");
        location.href = r.link;                 // the page reloads; the worker carries on from there
        await pageSleep(15000);
        return "moved";
      }
      if (!pwFields().length && formFields() >= 3) return "moved";       // the site let us in anyway
      if (i >= 2 && accountPage() === "signin" && !ACCT_VERIFY.test(acctMessages())) return "moved";   // no email: sign in; a "verify first" there looks again
    }
    return { needs_you: "confirm your email: the site sent a link to your Gmail. Open it, then press Continue", wall: "signin" };
  }
  async function enterCode(boxes, code) {
    if (boxes.length > 1) for (let k = 0; k < boxes.length; k++) setNative(boxes[k], code[k] || "");
    else setNative(boxes[0], code);
    await jitter(500, 1000);
    const go = clickables(document).find((b) => /^(verify|continue|next|confirm|validate|submit( code)?)\b/i.test(btnText(b)) && !isFinalSubmit(b));
    if (go) realClick(go);
    await sleep(2500);
  }
  // A code the site emails in the middle of applying (Oracle, iCIMS "verify it's you").
  async function codeStep(job, ctx, since) {
    const boxes = codeBoxes();
    if (!boxes.length) return false;
    ctx.codeTries = (ctx.codeTries || 0) + 1;
    if (ctx.codeTries > 6) return false;
    status("Waiting for the emailed verification code");
    const r = await send({ type: "api", path: "/api/code", method: "POST", body: { job_id: job.id, since, timeout: 20 } });
    if (r.code) await enterCode(boxes, r.code);
    return true;
  }
  // After a confirmation link the site lands on its own home page: go back to the application once.
  async function backToApplication(job, ctx) {
    const a = ctx.acct;
    if (!a || !a.verified || a.returned || !job.applyUrl || accountPage()) return false;
    if (formFields() >= 2 || nextButton() || /\/apply\b/i.test(location.pathname)) return false;
    a.returned = true;
    await send({ type: "ctx", patch: { acct: a } });
    status("Going back to the application");
    location.href = job.applyUrl;
    await pageSleep(15000);
    return true;
  }

  // ------------------------------------------------------------------ finishing
  let preShot = "";   // the form exactly as it was sent
  async function screenshot() { return (await send({ type: "screenshot" })).dataUrl || ""; }
  async function done(status, notes, plan = []) {
    await send({ type: "done", status, notes, plan, screenshot: preShot || (await screenshot()) });
  }
  // Leave the tab waiting for you (grouped in the agent's window); the agent moves on.
  async function park(kind, note, plan, wall = "") {
    status(kind === "ready" ? "Ready — check it and press Submit" : "Needs you: " + note);
    await send({ type: "park", kind, note, plan, wall, screenshot: await screenshot() });
  }

  async function afterSubmit(job, plan, since, waitForHumanMs = 45e3, warned = false) {
    const end = Date.now() + waitForHumanMs;
    let codeTries = 0;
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
      if (visibleChallenge() && !captchaSolved() && !warned) {
        warned = true;
        await send({ type: "phase", phase: "needs_you", note: "A CAPTCHA appeared. Solve it and submit; the agent will log it." });
        return afterSubmit(job, plan, since, 10 * 60e3, true);      // warned once: not again every second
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
    : e.type === "radio" || e.type === "checkbox" ? !!e.checked       // their value="" attribute says nothing about being ticked
    : !!((e.value && e.value.trim()) || e.files?.length || (isCombo(e) && comboValue(e)));
  // A file slot that already shows a file the site kept (most ATSs move it into their own list
  // and empty the input), so it's never uploaded twice.
  const hasFile = (el) => !!el.files?.length || /[\w)-]\.(pdf|docx?)\b/i.test(text(containerOf(el))) || uploadedNear(el);
  // Workday lists what's uploaded beside its drop zone, outside the box's own container
  const uploadedNear = (el) => {
    for (let a = el.parentElement, n = 0; a && n < 6; a = a.parentElement, n++)
      if (a.querySelector('[data-automation-id="delete-file"], [data-automation-id="file-upload-successful"]')) return true;
    return false;
  };
  // Workday and others empty the <input type=file> once the upload lands and show the file's name beside it instead.
  const shownFile = (el) => (text(containerOf(el)).match(/[^\s*:]*[\w)-]\.(pdf|docx?)\b/i)?.[0] || "").trim();
  const fieldFilled = (f) => f.type === "listbox" ? !BLANK_PICK.test(text(f.els[0]).trim())
    : f.type === "buttons" ? f.els.some(btnOn)
    : f.type === "prompt" ? promptPills(f.els[0]).length > 0
    : f.type === "file" ? hasFile(f.els[0])
    : f.els.some(hasValue);
  const fieldBase = (f) => `${f.type}|${norm(f.section || "")}|${norm(f.label)}`;
  const fieldId = (f) => `${fieldBase(f)}|${f.nth || 0}`;
  // What a field holds right now, as a person would read it.
  function valueOf(f) {
    const el = f.els[0];
    switch (f.type) {
      case "listbox": return BLANK_PICK.test(text(el).trim()) ? "" : text(el);
      case "prompt": return promptPills(el).join("; ");
      case "select": return hasValue(el) ? text(el.options[el.selectedIndex]) : "";
      case "radio": { const r = f.els.find((e) => e.checked); return r ? cleanLabel(optionLabel(r)) : ""; }
      case "checkbox": return f.options ? f.els.filter((e) => e.checked).map((e) => cleanLabel(optionLabel(e))).join("; ") : el.checked ? "Yes" : "";
      case "combobox": return comboValue(el);
      case "buttons": { const b = f.els.find(btnOn); return b ? text(b) : ""; }
      case "file": return "";
      default: return (el.value || "").trim();
    }
  }
  // Tell the local agent what this page ended up holding, before leaving it. It keeps what the
  // rules didn't produce themselves (Claude's picks, what you typed) so this job can be refilled
  // later without Claude, and learns picks that repeat across jobs. Passwords are never read.
  async function remember(job, ctx) {
    try {
      await collect({ withOptions: false });
      const planned = {};
      for (const st of ctx.plan || []) if (st.label) planned[norm(st.label)] = st;
      const out = [];
      for (const f of Object.values(REG)) {
        const v = valueOf(f);
        if (!v || !f.label || f.type === "file") continue;
        const st = planned[norm(f.label)];
        const byPlan = st && st.action !== "ask" && st.filled !== false;
        const same = byPlan && (typeof st.value === "boolean" ? st.value === (v === "Yes") : norm(String(st.value)) === norm(v));
        out.push({ label: f.label, type: f.type, value: v.slice(0, 4000), section: f.section, hint: f.hint, planned: byPlan ? st.source || "" : null, same: !!same });
      }
      if (out.length) await send({ type: "api", path: "/api/learn", method: "POST", body: { job_id: job.id, host: location.hostname, fields: out } });
    } catch (_) { /* never worth stopping a job for */ }
  }
  const MAX_TRIES = 2;
  // A value the site put there that isn't your answer, so the rules replace it: a Country dropdown preset
  // to the site's own country (a US employer's Workday says "United States of America"), set once to yours
  // so the address under it fits; or an email Ashby's "autofill from resume" lifted from the résumé (your
  // school address) where the form wants the one the rules chose.
  function sitePreset(f, step, tried) {
    const now = norm(valueOf(f)), mine = norm(String(step.value ?? ""));
    if (!now || !mine || now.includes(mine)) return false;
    if ((f.type === "listbox" || f.type === "select") && /^country(\s*\/\s*region)?$/i.test(f.label)) return !tried;
    return step.action === "fill" && /@/.test(valueOf(f)) && /^[^@\s]+@[^@\s]+$/.test(String(step.value)) && tried < MAX_TRIES;
  }
  // The rules only ever fill what's empty: a value already there (yours, the site's, or an earlier
  // pass's) is left alone, so a form never flips between values. Each field is tried at most
  // twice per job (once, plus once more if the page wiped it), and each file slot gets one upload.
  async function fillByRules(job, ctx) {
    ctx.tried = ctx.tried || {};
    status("Reading the form");
    const fields = await collect();
    if (!fields.length) return { plan: [], asks: 0 };
    status(`Working out answers for ${fields.length} fields`);
    const t0 = Date.now();
    const page_text = pageText().slice(0, 20000);
    const res = await send({ type: "api", path: "/api/plan", method: "POST",
      body: { job_id: job.id, url: location.href, page_text, fields, support: !!ctx.support, variant: job.variant || "" } });
    if (res.error) throw new Error("agent error: " + res.error);
    if (res.job_id) job.id = res.job_id;        // Support: a job already known at this address (its answers, its cover letter)
    if (res.skip) return { skip: res.skip };
    if (Date.now() - t0 > 4000) status(`Answers ready (${Math.round((Date.now() - t0) / 1000)}s)`);
    const steps = res.plan.filter((s) => s.action !== "ask" && REG[s.key]);
    let i = 0;
    for (const step of res.plan) {
      if (orphaned) break;                     // stopped, or the extension was reloaded
      const f = REG[step.key];
      if (!f) continue;
      if (step.action === "ask") { mark(f, "#e0a040"); continue; }
      const id = fieldId(f);
      if (step.action === "upload" ? hasFile(f.els[0]) || ctx.tried[id] : (fieldFilled(f) && !sitePreset(f, step, ctx.tried[id] || 0)) || (ctx.tried[id] || 0) >= MAX_TRIES) {
        step.filled = step.filled ?? null;      // left as it was
        continue;
      }
      ctx.tried[id] = (ctx.tried[id] || 0) + 1;
      status(`Filling ${++i}/${steps.length}: ${(f.label || "").slice(0, 50)}`);
      const ok = await apply(step, job, res.upload_name).catch(() => false);
      mark(f, ok ? "#4fc27f" : "#ef6b5b");
      step.filled = ok;
      await jitter(120, 350);
    }
    return { plan: res.plan, asks: res.asks || 0, uploadName: res.upload_name, tried: ctx.tried };
  }

  // A one-page form the rules filled completely needs no look from Claude: every required field
  // holds a value, nothing failed, no errors, and Submit is the only way on (no "Next").
  // A pick that didn't take only matters on a required field that's still empty: an optional
  // "Gender" with no decline option is simply left blank.
  const failedRequired = (plan) => (plan || []).some((st) => st.filled === false && (!REG[st.key] || (REG[st.key].required && !fieldFilled(REG[st.key]))));
  async function readyByRules(plan, ctx = {}) {
    const n = (await collect({ withOptions: false })).length;
    const sub = submitButton();
    // A review page has no fields: it counts only after the rules walked the earlier pages, and only with a real "Submit".
    if (!n && !(ctx.auto > 0 && sub && SUBMIT_TEXT.test(btnText(sub)))) return false;
    if (!sub || nextButton() || errorsOnPage().length || signinWall() || (visibleChallenge() && !captchaBoxOnForm())) return false;
    if (failedRequired(plan)) return false;
    return Object.values(REG).every((f) => !f.required || fieldFilled(f));
  }
  // A page of a multi-page form (Workday's six steps) that the rules filled completely: every
  // required field is set, nothing failed, no errors, and the way on is "Next" / "Save and
  // Continue", never the final Submit.
  async function canAdvance(plan) {
    if (!(await collect({ withOptions: false })).length) return false;
    const next = nextButton();
    if (!next || isFinalSubmit(next) || SUBMIT_TEXT.test(btnText(next)) || errorsOnPage().length || accountPage() || (visibleChallenge() && !captchaBoxOnForm())) return false;
    if (failedRequired(plan)) return false;
    return Object.values(REG).every((f) => !f.required || fieldFilled(f));
  }
  const stepNow = () => text(document.querySelector("[data-automation-id='progressBarActiveStep'], [aria-current='step']"));
  async function advance(ctx) {
    const btn = nextButton();
    if (!btn || orphaned) return false;
    const before = { url: location.href, labels: (await collect({ withOptions: false })).map((f) => f.label).join("|"), step: stepNow() };
    ctx.auto = (ctx.auto || 0) + 1;
    status("Page filled — going to the next step");
    await jitter(500, 1100);
    realClick(btn);
    for (let i = 0; i < 14 && !orphaned; i++) {
      await sleep(800);
      if (errorsOnPage().length) return false;               // the page objected: Claude takes a look
      const labels = (await collect({ withOptions: false })).map((f) => f.label).join("|");
      if (location.href !== before.url || labels !== before.labels || stepNow() !== before.step) { await sleep(900); return true; }
    }
    return false;
  }
  // Forms that list your jobs and schools start with none: press "Add" once per entry in the profile.
  async function ensureEntries(ctx) {
    const heads = deepAll("h2, h3, h4, legend, [role=heading]").filter(visible);
    const kinds = [["work", /^(work|professional) experience$|^employment( history)?$|^work history$/i, /job.?title|position/i],
      ["edu", /^education( history)?$/i, /school|universit|institution/i]];
    let want = null;
    for (const [kind, rx, firstField] of kinds) {
      const h = heads.find((x) => rx.test(cleanLabel(text(x))));
      if (!h) continue;
      const addIn = (root) => [...root.querySelectorAll("button, [role=button]")].filter(visible).find((b) => /^add( another| more)?( work experience| education| experience| job| school)?$/i.test(text(b).trim()));
      let sec = h.closest("[data-automation-id$='Section'], section, fieldset, [role=group]") || h.parentElement;
      for (let k = 0; k < 3 && sec && !addIn(sec) && sec.parentElement; k++) sec = sec.parentElement;
      if (!sec || !addIn(sec)) continue;
      const have = () => deepAll("input, textarea, " + LISTBOX_BTN, sec).filter((e) => visible(e) && firstField.test(labelFor(e) + " " + e.id)).length;
      want = want || await send({ type: "api", path: "/api/prep" });
      if (!want || want.error) return;
      ctx.entries = ctx.entries || {};
      for (let n = have(); n < (want[kind] || 0) && (ctx.entries[kind] || 0) < 6 && !orphaned;) {
        const b = addIn(sec);
        if (!b) break;
        status(kind === "work" ? "Adding a job to the form" : "Adding a school to the form");
        b.click();
        ctx.entries[kind] = (ctx.entries[kind] || 0) + 1;
        await sleep(1100);
        const now = have();
        if (now <= n) break;
        n = now;
      }
    }
  }
  // What the page holds right now (fields, values, errors), to notice a look that changed nothing.
  function pageState(page) {
    const s = page.url + "|" + JSON.stringify(page.errors) + "|" + page.elements.map((e) => `${e.kind}:${e.label}=${e.value ?? ""}${e.checked ? "+" : ""}${e.selected ? "*" : ""}`).join("|");
    let h = 7;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return h.toString(36);
  }

  async function run(job, mode, ctx = {}) {
    ctx = { turns: 0, budget: 0, totalBudget: 0, history: [], asks: 0, plan: [], ...ctx };   // Claude looks only when the worker grants them
    const since = Math.floor(Date.now() / 1000) - 5;
    let uploadName = ctx.uploadName || "Resume.pdf";
    if (!(await passInterstitial())) return park("needs_you", "the site's security check didn't clear on its own", ctx.plan, "captcha");
    if (dismissCookies()) await sleep(800);
    const labelsNow = async () => (await collect({ withOptions: false })).map((f) => f.label);
    let lastLabels = null, lastPlan = [], verdict = null, first = true, noAdvance = false;
    while (!verdict) {
      if (orphaned) return;
      if (confirmed()) return done("applied", "confirmation shown", ctx.plan);
      if (first && postingClosed()) return done("skipped", "posting closed: " + (pageText().match(CLOSED)?.[0] || "the site took it down"), ctx.plan);
      // Signing in, making an account and emailed codes are done by rule, never by Claude.
      const step = await accountStep(job, ctx).catch((e) => ({ needs_you: "the account step failed: " + String(e.message || e).slice(0, 120), wall: "signin", account: true }));
      if (step && step.needs_you) { verdict = { status: "needs_you", reason: step.needs_you, wall: step.wall, account: step.account }; break; }
      if (step === "moved") { await sleep(1500); lastLabels = null; continue; }
      if (await backToApplication(job, ctx)) return;
      if (await codeStep(job, ctx, since)) { await sleep(1000); continue; }
      const labels = await labelsNow();
      if (first || labels.join("|") !== (lastLabels || []).join("|")) {      // a new page or step: the rules go first
        // Claude's looks are counted per page. A full page load restarts this script, so the
        // previous page's labels come from ctx: the same page reloading keeps its count.
        const prevLabels = lastLabels || ctx.pageLabels;
        const samePage = !!prevLabels && labels.filter((l) => prevLabels.includes(l)).length >= labels.length * 0.3;
        if (!lastLabels || !samePage) noAdvance = false;
        if (!samePage) ctx.pageTurns = 0;
        ctx.pageLabels = labels;
        await send({ type: "ctx", patch: { pageTurns: ctx.pageTurns, pageLabels: labels } });
        try {
          await ensureEntries(ctx);
          let r = await fillByRules(job, ctx);
          if (r.skip) return done("skipped", r.skip);
          // Some forms re-render after a file lands or a pick is made and drop what was typed before
          // (Ashby, Greenhouse): fill what the page cleared once more (each field is tried twice at most).
          if ((r.plan || []).some((st) => st.filled === true)) {
            await sleep(1500);
            await collect({ withOptions: false });
            const wiped = r.plan.filter((st) => st.filled === true && st.action !== "upload" && REG[st.key] && !fieldFilled(REG[st.key]));
            if (wiped.length && !orphaned) {
              status(`The page cleared ${wiped.length} answer${wiped.length === 1 ? "" : "s"}: filling again`);
              const again = await fillByRules(job, ctx);
              if (!again.skip && again.plan) r = { ...again, asks: r.asks };
            }
          }
          lastPlan = r.plan || [];
          ctx.plan = [...ctx.plan, ...lastPlan];
          ctx.asks += r.asks || 0;
          if (r.uploadName) uploadName = r.uploadName;
          send({ type: "ctx", patch: { plan: ctx.plan, asks: ctx.asks, uploadName, tried: ctx.tried || {}, entries: ctx.entries || {} } });
        } catch (e) {
          if (first) return done("failed", String(e.message || e));          // later passes: Claude sees what's left
        }
        first = false;
        if (orphaned) return;
        lastLabels = await labelsNow();
      }
      if (!captchaBoxOnForm() && await challengeBlocking()) { verdict = { status: "needs_you", reason: "a CAPTCHA is on the form", wall: "captcha" }; break; }
      if (dismissCookies()) await sleep(800);
      // Before any look, or once the looks are used up (a look's fix may have finished the page):
      if (!ctx.pageTurns || (ctx.turns || 0) >= (ctx.totalBudget || 0)) {
        // A page of a longer form that the rules filled completely: press Next without asking Claude.
        if (!noAdvance && (ctx.auto || 0) < 12 && await canAdvance(lastPlan)) {
          const hadPassword = pwFields().length > 0;
          await remember(job, ctx);
          const moved = await advance(ctx);
          if (moved && hadPassword && ctx.acct && ctx.acct.inline && !ctx.acct.created) {     // the profile page with your new password went through
            ctx.acct.created = true;
            await acct("mark", { state: "active", note: "created with the profile form" });
          }
          send({ type: "ctx", patch: { auto: ctx.auto, acct: ctx.acct } });
          if (moved) continue;
          noAdvance = true;
        } else if (await readyByRules(lastPlan, ctx)) {                      // the last page, also complete: no look needed
          verdict = { status: "ready_to_submit", reason: "filled from your profile and saved answers; only Submit is left" };
          break;
        }
      }
      // Only questions waiting for you are left (the plan marked them "ask"): no look, since Claude
      // doesn't write your answers; the form waits for you with the rest filled.
      const openReq = Object.entries(REG).filter(([, f]) => f.required && !fieldFilled(f));
      const askedKeys = new Set((lastPlan || []).filter((st) => st.action === "ask").map((st) => st.key));
      if (openReq.length && openReq.every(([k]) => askedKeys.has(k)) && !errorsOnPage().length) {
        verdict = { status: "needs_you", reason: `${openReq.length} question(s) waiting for you in the dashboard; the rest is filled`, asks: [] };
        break;
      }
      // Claude gets a fixed number of looks per job (targets.yaml -> claude.looks: 1 on Greenhouse,
      // Lever and Ashby, 3 on Workday, none for forms you reopen). Out of looks, the page is still put
      // on record for the nightly fixer, as it is now and with no Claude call, then waits for you.
      if ((ctx.turns || 0) >= (ctx.totalBudget || 0) || (ctx.pageTurns || 0) >= (ctx.budget || 0)) {
        await send({ type: "api", path: "/api/navigate", method: "POST", body: { job_id: job.id, page: snapshot(), history: ctx.history, screenshot: await screenshot(), record_only: true } });
        const n = ctx.totalBudget || 0;
        verdict = { status: "needs_you", reason: ctx.reopen ? "filled what the rules could; the rest is yours (recorded for the nightly fixer)"
          : `the rules couldn't finish this page${n ? ` and Claude's ${n === 1 ? "look is" : n + " looks are"} used` : ""}; recorded for the nightly fixer` };
        break;
      }

      if (ctx.pageTurns) await remember(job, ctx);        // what Claude's last turn left on this page
      status(`Claude is looking at the page (look ${(ctx.turns || 0) + 1} of ${ctx.totalBudget} for this job)`);
      let page = snapshot();
      for (let k = 0; k < 2 && !page.elements.length; k++) { await sleep(2500); page = snapshot(); }   // still rendering
      // Claude's last steps changed nothing on the page: looking again would only repeat them.
      const state = pageState(page);
      const prev = ctx.history[ctx.history.length - 1];
      if (prev && prev.state === state && !["handed_back"].includes(prev.status)) {
        const waited = (prev.actions || []).every((a) => ["wait", "scroll"].includes(a.op));
        ctx.still = (ctx.still || 0) + 1;
        if (!waited || ctx.still >= 2) {
          verdict = { status: "needs_you", reason: `stuck: the page didn't change after Claude's last step (${(prev.progress || "").slice(0, 80)})` };
          break;
        }
      } else ctx.still = 0;
      const shot = await screenshot();
      const t0 = Date.now();
      const r = await send({ type: "api", path: "/api/navigate", method: "POST", body: { job_id: job.id, page, history: ctx.history, screenshot: shot } });
      ctx.turns++;
      ctx.pageTurns = (ctx.pageTurns || 0) + 1;
      await send({ type: "ctx", patch: { pageTurns: ctx.pageTurns } });         // before any click that loads a new page
      if (r.error) { verdict = { status: "needs_you", reason: "agent error: " + r.error }; break; }
      const entry = { url: location.href, state, status: r.status, progress: r.progress, reason: r.reason, actions: r.actions || [], asks: r.asks || [],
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

    await remember(job, ctx);
    if (verdict.status === "submitted") return afterSubmit(job, ctx.plan, since, 15e3);
    if (verdict.status === "not_an_application") return done("skipped", "not an application page: " + (verdict.reason || ""), ctx.plan);
    if (verdict.status === "needs_you") {
      // A site that wants you to sign in or make an account goes to Stuck as just that: no long note.
      const account = verdict.account || (!verdict.wall && !(verdict.asks || []).length && (signinWall() || accountPage()));
      if (account) return park("needs_you", verdict.account && verdict.reason ? `${ACCOUNT_NOTE}: ${verdict.reason}` : ACCOUNT_NOTE, ctx.plan, "signin");
      return park("needs_you", verdict.reason || "needs you", ctx.plan, verdict.wall || (signinWall() || accountPage() ? "signin" : ""));
    }
    // ready_to_submit
    if (ctx.asks > 0) return park("needs_you", `${ctx.asks} question(s) waiting in the dashboard; the rest is filled`, ctx.plan);
    if (visibleChallenge() && !captchaSolved() && !ctx.manual) {     // only the robot check and Submit are left: yours
      await park("ready", "Filled. Tick the \"I'm not a robot\" box, then press Submit", ctx.plan);
      return afterSubmit(job, ctx.plan, since, 24 * 3600e3);
    }
    if (mode === "blended" && ctx.autoSubmit && !ctx.manual && !orphaned) {
      const btn = submitButton();
      if (!btn) return park("ready", "filled; couldn't find the Submit button", ctx.plan);
      preShot = await screenshot();
      status("Submitting");
      await send({ type: "phase", phase: "submitted" });
      await jitter(800, 1600);
      btn.click();
      return afterSubmit(job, ctx.plan, since);
    }
    if (ctx.manual) { status("Ready — check it and press Submit"); return afterSubmit(job, ctx.plan, since, ctx.reopen ? 24 * 3600e3 : 30 * 60e3); }
    await park("ready", verdict.reason || "filled and checked", ctx.plan);
    return afterSubmit(job, ctx.plan, since, 24 * 3600e3);   // you press Submit whenever you get to it; the confirmation is logged
  }

  // ------------------------------------------------------------------ Support mode (the on-page button)
  // The rules over this page: your profile, work history and saved answers only. No Claude, nothing
  // queued, never Submit. A page they fill completely (every required field set, nothing red, no
  // errors, and the way on is Next / Continue) goes on to the next one by itself, so a multi-page form
  // takes one press; it stops on the first page that leaves something for you, or that ends in Submit.
  // Orange fields are yours; red ones didn't take.
  const SUPPORT_PAGES = 12;
  async function supportFill(job, variant) {
    job = { ...job, variant };
    const ctx = { support: true, plan: [], tried: {} };
    let filled = 0, failed = 0, pages = 0;
    try {
      for (;;) {
        if (dismissCookies()) await sleep(700);
        await ensureEntries(ctx);
        const r = await fillByRules(job, ctx);
        const plan = r.plan || [];
        filled += plan.filter((x) => x.filled === true).length;
        failed += plan.filter((x) => x.filled === false).length;
        pages++;
        if (orphaned || pages >= SUPPORT_PAGES || !(await canAdvance(plan))) break;
        // the page may load a new document: the worker then fills that one (supportOnTab)
        await send({ type: "support_advancing", filled, failed, pages });
        if (!(await advance(ctx))) break;
        ctx.tried = {};
      }
      const open = Object.values(REG).filter((f) => f.required && !fieldFilled(f));
      const left = open.length;
      const msg = `Filled ${filled} field${filled === 1 ? "" : "s"}` + (pages > 1 ? ` over ${pages} pages` : " from your profile") + (failed ? ` · ${failed} didn't take (red)` : "")
        + (left ? ` · ${left} required left for you (orange)` : "");
      overlay(msg);
      // What's still open, so Claude in Chrome fills only these instead of reading the whole page.
      // (The résumé slot is left out: the upload that follows this fill takes it.)
      const todo = open.filter((f) => !(f.type === "file" && /resume|résumé|\bcv\b/i.test(f.label)))
        .map((f) => ({ label: f.label.slice(0, 200), type: f.type, ...(f.options?.length ? { options: f.options.slice(0, 15) } : {}) }));
      return { ok: true, filled, failed, left, pages, msg, todo };
    } catch (e) {
      overlay("Couldn't fill this page: " + String(e.message || e).slice(0, 120));
      return { ok: false, error: String(e.message || e), filled, failed, pages };
    }
  }
  // Put the résumé you picked into this page's résumé slot (or its only file slot).
  async function supportUpload(job, variant, name) {
    await collect({ withOptions: false });
    const files = Object.values(REG).filter((f) => f.type === "file");
    const slot = files.find((f) => /resume|résumé|\bcv\b/i.test(f.label)) || (files.length === 1 ? files[0] : null);
    if (!slot) return { ok: false, error: files.length ? "more than one upload box here: drag the file from the Support page instead" : "no upload box found on this page" };
    if (hasFile(slot.els[0])) return { ok: true, already: true };      // a second fill doesn't add another copy
    const ok = await upload(slot.els[0], { ...job, variant }, "resume", name || "Resume.pdf");
    mark(slot, ok ? "#4fc27f" : "#ef6b5b");
    return ok ? { ok: true } : { ok: false, error: "the agent couldn't send the file (is `python -m agent serve` running?)" };
  }

  chrome.runtime.onMessage.addListener((msg, _s, reply) => {
    if (msg.type === "support_fill") { supportFill(msg.job, msg.variant).then(reply); return true; }
    if (msg.type === "support_upload") { supportUpload(msg.job, msg.variant, msg.name).then(reply); return true; }
    if (msg.type === "account_step") {        // your project's Claude in Chrome, through the dashboard
      // one step at a time on a page: a call that comes while one is running waits for that one
      if (!window.__caAcctRun) {
        const ctx = { ...(msg.ctx || {}), plan: [], tried: {} };
        window.__caAcctRun = accountStep(msg.job, ctx).then((r) =>
          r === null ? { done: true, note: accountPage() ? "a password box inside the form was filled; carry on with the form" : "no sign-in or account page here" }
            : r === "moved" ? { moved: true, note: "the page moved on: call it again if it still asks to sign in" }
              : { needs_you: r.needs_you || "needs you", wall: r.wall || "signin" })
          .catch((e) => ({ error: String(e?.message || e).slice(0, 200) }))
          .finally(() => { window.__caAcctRun = null; });
      }
      window.__caAcctRun.then(reply);
      return true;
    }
    if (msg.type === "run") {
      // one run per page: a page that finishes loading right after a hand-back would otherwise start twice
      if (Date.now() - (window.__caRunAt || 0) < 5000) return reply({ started: false });
      window.__caRunAt = Date.now();
      // A crash in the filler used to leave the job "running" until the worker's 20-minute timeout.
      run(msg.job, msg.mode, msg.ctx || {}).catch((e) => { if (!orphaned) park("needs_you", "the filler hit an error: " + String(e?.message || e).slice(0, 160), []); });
      reply({ started: true });
    }
    if (msg.type === "after_submit") { afterSubmit(msg.job, [], Math.floor(Date.now() / 1000) - 120, msg.waitMs || 45e3); reply({}); }
    if (msg.type === "status") { overlay(msg.text); reply({}); }
    if (msg.type === "parked_banner") { parkedBanner(msg.note, msg.wall); reply({}); }
  });

  // test hook
  window.__caTest = { postingClosed: () => postingClosed(), confirmed: () => confirmed(), valueOf, sitePreset, remember, accountPage, accountStep, codeBoxes, pickPrompt, pickListbox, promptPills, canAdvance, advance, ensureEntries, fieldFilled, sectionOf, run, captchaBoxOnForm, submitButton, nextButton, errorsOnPage, readyByRules, pageState, isTrap, visibleChallenge, captchaSolved, signinWall, onInterstitial, fit, deepAll, collect, apply: (s, j, n) => apply(s, j, n), best, REG: () => REG, snapshot, doAction, NAV: () => NAV, fillByRules };
})();
