// Support mode: a small button at the top right of job pages you open yourself. It fills the easy
// fields from your profile (rules only; Claude only drafts a cover letter for a cover letter box), puts the résumé you pick into the upload box,
// copies this job's details for a chat in your Claude project, and opens the dashboard's Support
// page (your reference sheet). Registered on every page only while the popup's Mode is Support.
(() => {
  if (window.top !== window || window.__caSupport) return;
  window.__caSupport = true;
  const send = (msg) => new Promise((res) => { try { chrome.runtime.sendMessage(msg, (r) => res(r || {})); } catch (_) { res({ error: "extension reloaded" }); } });
  const ATS = /greenhouse|lever\.co|ashbyhq|myworkdayjobs|workday|icims|smartrecruiters|taleo|successfactors|oraclecloud|eightfold|jobvite|workable|bamboohr|recruitee|rippling|paylocity/i;
  let host = null, info = null;

  // Only on pages that look like a job or an application: a form, an embedded hiring system, or a job-ish address.
  function looksLikeJob() {
    const inputs = [...document.querySelectorAll("input:not([type=hidden]):not([type=search]), textarea, select")].filter((e) => e.getClientRects().length);
    return inputs.length >= 2 || [...document.querySelectorAll("iframe")].some((f) => ATS.test(f.src || ""))
      || ATS.test(location.hostname) || /apply|application|careers?|jobs?|posting|position/i.test(location.pathname);
  }

  async function copy(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* fall back below */ }
    const t = document.createElement("textarea");
    t.value = text; t.style.cssText = "position:fixed;top:-1000px"; document.body.appendChild(t); t.select();
    const ok = document.execCommand("copy"); t.remove(); return ok;
  }

  // The page's essay boxes: visible text areas asking for writing (not an address, a name or a cover letter).
  const SHORT = /\b(state|province|city|country|address|e-?mail|phone|zip|postal|gpa|referr\w*|accommodation|rank|name|title|employer|date|year|month|salary|compensation|pronoun|link|url|cover letter|resume|résumé)\b/i;
  function fieldLabel(el) {
    const by = (el.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean).map((id) => document.getElementById(id)?.textContent || "").join(" ").trim();
    const own = by || (el.labels && el.labels[0] ? el.labels[0].textContent : "") || el.getAttribute("aria-label") || "";
    if (own.trim()) return own.trim();
    for (let p = el.parentElement, i = 0; p && i < 4; p = p.parentElement, i++) {
      const t = (p.querySelector("label, legend, h3, h4, [class*=label], [class*=question]")?.textContent || "").trim();
      if (t) return t;
    }
    return el.placeholder || "";
  }
  function essayBoxes() {
    return [...document.querySelectorAll("textarea")]
      .filter((t) => (window.__caNoLayout || t.getClientRects().length) && !t.disabled && !t.readOnly)
      .map((el) => ({ el, label: fieldLabel(el).replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").slice(0, 600) }))
      .filter((x) => x.label && !SHORT.test(x.label));
  }
  let asked = [];          // the boxes the last "Ask Claude" message was about, in its order
  let lastFill = null;     // what the last "Fill easy fields" left for you (its orange boxes)

  // The boxes "Fill easy fields" left for you: it outlines them orange (#e0a040). Ones you've since
  // answered, and file boxes, are left out. A form inside another site's frame can't be read from here:
  // the fill's own list of what it left (todo) stands in, without the boxes themselves.
  const ORANGE = /rgb\(224, 160, 64\)|#e0a040/i;
  const answered = (el) => el.type === "radio" || el.type === "checkbox"
    ? [...(el.closest("fieldset, [role=radiogroup], [role=group]") || el.form || document).querySelectorAll(`input[name="${CSS.escape(el.name || "")}"]`)].some((x) => x.checked)
    : el.tagName === "SELECT" ? !!el.value && !/^(select|choose)\b/i.test(el.selectedOptions[0]?.textContent || "") : !!String(el.value || "").trim();
  function orangeBoxes() {
    const out = [];
    for (const box of document.querySelectorAll("[style*=outline]")) {
      if (!ORANGE.test(box.style.outline || "") || box.closest("#__ca_support")) continue;
      const el = box.matches("input, textarea, select") ? box : box.querySelector("input, textarea, select");
      if (!el || el.type === "file" || el.type === "hidden" || answered(el)) continue;
      const group = (el.type === "radio" || el.type === "checkbox") ? el.closest("fieldset, [role=radiogroup], [role=group]") : null;
      const label = String((group && (group.querySelector("legend, [class*=label], [class*=question]")?.textContent || group.getAttribute("aria-label"))) || fieldLabel(el))
        .replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim().slice(0, 600);
      const options = el.tagName === "SELECT" ? [...el.options].map((o) => o.textContent.trim()).filter((t) => t && !/^(select|choose)\b/i.test(t))
        : group ? [...group.querySelectorAll(`input[name="${CSS.escape(el.name || "")}"]`)].map((x) => (x.labels?.[0]?.textContent || x.value || "").trim()).filter(Boolean) : [];
      if (label) out.push({ el, label, options: options.slice(0, 15) });
    }
    return out;
  }
  function leftForYou() {
    const boxes = orangeBoxes();
    if (boxes.length) return boxes;
    return (lastFill?.todo || []).filter((f) => f.type !== "file").map((f) => ({ el: null, label: f.label, options: f.options || [] }));
  }

  // What a Claude chat needs; the project already holds your profile and résumé. Text you selected:
  // that question. After "Fill easy fields": only the boxes it left for you (orange), without the
  // page's text, so the chat isn't spent on it. Otherwise every essay box on the page, with the page.
  function claudePrompt() {
    const picked = String(window.getSelection() || "").trim().slice(0, 1500);
    const left = picked ? [] : leftForYou();
    const intro = `I'm applying to this job: ${document.title} (${location.href})`;
    const rules = "Answer in my voice using only facts from this project's instructions and files (my experience is only what's on my résumé; never invent anything). Respect any word or character limit, and give the answer ready to paste, with no preamble.";
    const markers = "Reply with every answer under its own marker line and nothing else, like this:\n=== 1 ===\n<answer to question 1>\n=== 2 ===\n<answer to question 2>";
    if (left.length) {
      asked = left.filter((x) => x.el);
      const qs = left.map((x, i) => `${i + 1}. ${x.label}${x.options.length ? ` (options: ${x.options.join("; ")})` : ""}`).join("\n\n");
      return [intro,
        `The form has ${left.length} question${left.length > 1 ? "s" : ""} left for me:\n\n${qs}`,
        rules + (left.some((x) => x.options.length) ? " Where a question lists options, give exactly one of them, copied as written." : "")
          + " Without a limit, 60-120 words for a written answer.",
        left.length > 1 ? markers : "",
        "The posting is at the link above; look it up only if a question needs it.",
      ].filter(Boolean).join("\n\n");
    }
    const posting = (document.body?.innerText || document.body?.textContent || "").replace(/\n{3,}/g, "\n\n").trim().slice(0, 7000);
    asked = picked ? [] : essayBoxes();
    const qs = asked.map((x, i) => `${i + 1}. ${x.label}`).join("\n\n");
    return [
      intro,
      picked ? `Question on the application form:\n"${picked}"`
        : asked.length ? `The application asks these ${asked.length} written question${asked.length > 1 ? "s" : ""}:\n\n${qs}`
        : "Help me with the open-ended questions on this application (I'll paste them next).",
      rules,
      asked.length > 1 ? markers : "",
      `Text of the page, as copied:\n${posting}`,
    ].filter(Boolean).join("\n\n");
  }

  // Claude's reply -> the boxes it answers (outlined orange: check them before you submit). Text boxes
  // get the answer; a list or a set of choices gets the option that matches it.
  const norm = (t) => String(t || "").replace(/\s+/g, " ").trim().toLowerCase();
  function put(el, a) {
    if (el.type === "radio" || el.type === "checkbox") {
      const group = el.closest("fieldset, [role=radiogroup], [role=group]") || el.form || document;
      const hit = [...group.querySelectorAll(`input[name="${CSS.escape(el.name || "")}"]`)].find((x) => norm(x.labels?.[0]?.textContent || x.value) === norm(a));
      if (!hit) return false;
      hit.click();
      return true;
    }
    if (el.tagName === "SELECT") {
      const o = [...el.options].find((x) => norm(x.textContent) === norm(a));
      if (!o) return false;
      el.value = o.value;
    } else {
      const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, "value").set.call(el, a);   // the native setter, so React-style forms see the change
      el.dispatchEvent(new window.Event("input", { bubbles: true }));
    }
    el.dispatchEvent(new window.Event("change", { bubbles: true }));
    return true;
  }
  function fillReply(text, boxes = asked.length ? asked : essayBoxes()) {
    const parts = String(text || "").split(/^\s*={2,}\s*(\d+)\s*={2,}\s*$/m), answers = {};
    if (parts.length < 3) { if (boxes.length === 1 && text.trim()) answers[1] = text.trim(); }
    else for (let i = 1; i < parts.length - 1; i += 2) answers[+parts[i]] = parts[i + 1].trim();
    let n = 0;
    boxes.forEach((x, i) => {
      const a = answers[i + 1];
      if (!a || !put(x.el, a)) return;
      x.el.style.outline = "2px solid #f0a020";
      n++;
    });
    return n;
  }
  window.__caSupportEssays = { essayBoxes, orangeBoxes, claudePrompt, fillReply, setFill: (r) => (lastFill = r) };      // for tests

  // ------------------------------------------------------------------ you press Submit
  // What you typed is kept for this job (written answers, picks), the way Blended remembers a form,
  // and when the confirmation shows (on this page, or the next one in this tab) the job is marked
  // "applied yourself" in History. Passwords and contact basics are never sent.
  const SKIP = /password|passcode|\bssn\b|social (security|insurance)|passport|credit card|date of birth|\bdob\b|^(legal |preferred )?(first|last|full|middle) ?name|^name$|e-?mail|phone|^(street|address|city|zip|postal)/i;
  const CONFIRM = /thank(s| you) for (applying|your application|submitting)|application (has been |was )?(successfully )?(submitted|received)|we('ve| have) received your application|successfully submitted|application complete/i;
  function typed() {
    const out = [], seen = new Set();
    for (const el of document.querySelectorAll("textarea, select, input")) {
      const t = (el.type || "").toLowerCase();
      if (["hidden", "password", "file", "submit", "button", "search", "email", "tel"].includes(t) || el.closest("#__ca_support")) continue;
      if ((t === "radio" || t === "checkbox") && !el.checked) continue;
      let label = fieldLabel(el), value = el.tagName === "SELECT" ? (el.selectedOptions[0]?.textContent || "") : el.value;
      if (t === "radio" || t === "checkbox") {     // the question is the group's legend; the value is the option's own label
        const group = el.closest("fieldset, [role=radiogroup], [role=group]");
        value = (el.labels && el.labels[0] ? el.labels[0].textContent : "") || value;
        label = (group?.querySelector("legend, [class*=label], [class*=question]")?.textContent || label);
      }
      label = String(label || "").replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim().slice(0, 300);
      value = String(value || "").trim();
      if (!label || !value || /^(select|choose)\b/i.test(value) || SKIP.test(label) || seen.has(label + "|" + value)) continue;
      seen.add(label + "|" + value);
      out.push({ label, type: el.tagName === "TEXTAREA" ? "textarea" : el.tagName === "SELECT" ? "select" : t || "text", value: value.slice(0, 4000) });
    }
    return out;
  }
  const formGone = () => [...document.querySelectorAll("input:not([type=hidden]), textarea, select")]
    .filter((e) => (window.__caNoLayout || e.getClientRects().length) && !e.closest("#__ca_support")).length < 3;
  const confirmedHere = () => CONFIRM.test((document.body?.innerText || document.body?.textContent || "").slice(0, 6000)) && formGone();
  let submittedAt = 0;
  function onSubmit() {
    if (!info?.show || Date.now() - submittedAt < 5000) return;
    submittedAt = Date.now();
    try { sessionStorage.setItem("__caSubmitted", JSON.stringify({ url: location.href, t: Date.now() })); } catch (_) { /* storage off */ }
    send({ type: "support_submitted", url: location.href, fields: typed() });
    let n = 0;                           // a form that shows its thank-you on the same page
    const poll = setInterval(() => {
      if (confirmedHere()) { clearInterval(poll); confirmed(location.href); }
      else if (++n > 30) clearInterval(poll);
    }, 2000);
  }
  function confirmed(url) {
    try { sessionStorage.removeItem("__caSubmitted"); } catch (_) { /* storage off */ }
    send({ type: "support_submitted", url, confirmed: true });
    if (host) host.shadowRoot.getElementById("st").textContent = "Submitted: marked \"applied yourself\" in History.";
  }
  document.addEventListener("submit", onSubmit, true);
  document.addEventListener("click", (e) => {
    const b = e.target?.closest?.("button, input[type=submit], [role=button]");
    if (b && !b.closest("#__ca_support") && /^\s*(submit|send)( (my |your )?application)?\s*$|^\s*apply( now)?\s*$/i.test(b.textContent || b.value || "")) onSubmit();
  }, true);
  window.__caSupportSubmit = { typed, confirmedHere, onSubmit };       // for tests

  function build() {
    host = document.createElement("div");
    // Satoshi for the panel: a font declared inside its shadow root isn't used, so the page gets the @font-face
    if (!document.getElementById("__ca_font")) {
      const l = Object.assign(document.createElement("link"), { id: "__ca_font", rel: "stylesheet", href: "https://api.fontshare.com/v2/css?f[]=satoshi@400,500,700&display=swap" });
      (document.head || document.documentElement).appendChild(l);
    }
    host.id = "__ca_support";
    host.setAttribute("data-ca-ignore", "");
    host.style.cssText = "position:fixed;top:10px;right:10px;z-index:2147483647";
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>
      :host{all:initial}*{box-sizing:border-box;font:12.5px/1.45 "Satoshi",ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
      .pill{display:flex;align-items:center;gap:7px;padding:7px 12px;border-radius:8px;border:1px solid #27272a;background:#09090b;color:#fafafa;cursor:pointer;box-shadow:0 1px 2px rgba(0,0,0,.2),0 8px 24px rgba(0,0,0,.25);font-weight:500;transition:transform 100ms cubic-bezier(.2,.8,.2,1)}.pill:active{transform:scale(.97)}
      .pill i{width:7px;height:7px;border-radius:50%;background:#4ade80;display:inline-block}
      .panel{margin-top:8px;width:290px;padding:12px;border-radius:10px;border:1px solid #27272a;background:#09090b;color:#fafafa;box-shadow:0 1px 2px rgba(0,0,0,.3),0 12px 40px rgba(0,0,0,.35);transform-origin:top right;animation:in 160ms cubic-bezier(.2,.8,.2,1)}@keyframes in{from{opacity:0;transform:scale(.97)}}@media (prefers-reduced-motion:reduce){.panel{animation:none}}
      .panel[hidden]{display:none}
      button.b{display:block;width:100%;margin-top:6px;padding:7px 10px;border-radius:6px;border:1px solid #3f3f46;background:#18181b;color:#fafafa;cursor:pointer;text-align:left;transition:background-color 150ms,border-color 150ms}
      button.b:hover{background:#27272a;border-color:#71717a}button.b.p{background:#fafafa;border-color:#fafafa;color:#09090b;font-weight:500}button.b.p:hover{opacity:.88}
      button.b:disabled{opacity:.6;cursor:wait}
      .seg{display:flex;gap:2px;margin-top:4px;padding:2px;border-radius:6px;background:#18181b;border:1px solid #27272a}.seg button{flex:1;padding:4px;border-radius:4px;border:0;background:none;color:#a1a1aa;cursor:pointer}
      .seg button.on{background:#3f3f46;color:#fafafa}
      .lab{color:#a1a1aa;font-size:11px;margin-top:10px}
      textarea{width:100%;margin-top:6px;border-radius:6px;border:1px solid #3f3f46;background:#18181b;color:#fafafa;padding:6px}
      .st{margin-top:10px;color:#d4d4d8;font-size:11.5px;min-height:16px}
      .x{display:block;margin-top:8px;background:none;border:0;color:#a1a1aa;cursor:pointer;font-size:11px;padding:0;text-decoration:underline}
    </style>
    <button class="pill" id="pill"><i></i>Co-op Support</button>
    <div class="panel" id="panel" hidden>
      <div class="lab" style="margin-top:0">Graduation year (résumé and form answers)</div>
      <div class="seg"><button data-v="regular">2030</button><button data-v="2031">2031</button></div>
      <button class="b p" id="fill" title="Your profile, work history and saved answers, and a cover letter where the form has a box for one (the only Claude call). It never presses Next or Submit.">Fill easy fields</button>
      <button class="b" id="upload">Upload résumé here</button>
      <button class="b" id="claude" title="Copies the questions for one chat in your Claude project: the text you selected; after Fill easy fields, only the boxes it left for you (orange); otherwise every essay question with the page">Ask Claude in my project ↗</button>
      <div id="replyBox" hidden><textarea id="reply" rows="4" placeholder="Paste Claude's reply here"></textarea>
        <button class="b" id="fillReply">Put the answers in the page</button></div>
      <button class="b" id="sheet">Reference sheet ↗</button>
      <div class="st" id="st"></div>
      <button class="x" id="hide" title="Don't show this button on this site again">hide on this site</button>
    </div>`;
    const $ = (id) => root.getElementById(id);
    const say = (t) => { $("st").textContent = t; };
    const drawSeg = () => root.querySelectorAll(".seg button").forEach((b) => b.classList.toggle("on", b.dataset.v === info.variant));
    drawSeg();
    $("pill").onclick = () => { $("panel").hidden = !$("panel").hidden; };
    root.querySelectorAll(".seg button").forEach((b) => (b.onclick = () => {
      info.variant = b.dataset.v; drawSeg(); chrome.storage.local.set({ supportVariant: info.variant });
    }));
    const busy = async (btn, label, fn) => {
      const old = btn.textContent; btn.disabled = true; btn.textContent = label;
      try { await fn(); } finally { btn.disabled = false; btn.textContent = old; }
    };
    $("fill").onclick = () => busy($("fill"), "Filling…", async () => {
      const r = await send({ type: "support_fill", variant: info.variant });
      if (r.ok) lastFill = r;
      say(r.ok ? r.msg + (r.left ? " · Ask Claude now sends only those" : "") : "Couldn't fill: " + (r.error || "no answer from the page"));
    });
    $("upload").onclick = () => busy($("upload"), "Uploading…", async () => {
      const r = await send({ type: "support_upload", variant: info.variant });
      say(r.ok ? `Uploaded your résumé (${info.variant === "2031" ? "2031" : "2030"})` : "Couldn't upload: " + (r.error || "no answer from the page"));
    });
    $("claude").onclick = async () => {
      const ok = await copy(claudePrompt());
      await send({ type: "support_open", what: "claude" });
      $("replyBox").hidden = !asked.length;
      const orange = lastFill || orangeBoxes().length;
      say(!ok ? "Opened your Claude project (copying failed: select the job text and copy it yourself)."
        : asked.length ? `Opened your Claude project. The ${asked.length} ${orange ? "question" : "essay question"}${asked.length > 1 ? "s" : ""} ${orange ? "left for you (orange)" : "on this page"} and the job are on the clipboard: start a chat, paste (⌘V), then paste Claude's reply below.`
        : orange && leftForYou().length ? "Opened your Claude project. The questions left for you are on the clipboard (this form is in a frame, so put Claude's answers in yourself)."
        : "Opened your Claude project. This job's details are on the clipboard: start a chat and paste (⌘V).");
    };
    $("fillReply").onclick = () => {
      const n = fillReply($("reply").value);
      say(n ? `Put ${n} answer${n > 1 ? "s" : ""} in the page (outlined orange). Read them over before you submit.` : "No answers found: paste Claude's whole reply, with its === 1 === lines.");
    };
    $("sheet").onclick = () => send({ type: "support_open", what: "sheet" });
    $("hide").onclick = async () => {
      const { supportHidden = [] } = await chrome.storage.local.get({ supportHidden: [] });
      await chrome.storage.local.set({ supportHidden: [...new Set([...supportHidden, location.hostname])] });
      host.remove(); host = null;
    };
    (document.body || document.documentElement).appendChild(host);
  }

  async function start() {
    info = await send({ type: "support_hello" });
    if (!info.show) return;
    try {             // the page after a Submit you pressed (same tab): is it the confirmation?
      const was = JSON.parse(sessionStorage.getItem("__caSubmitted") || "null");
      if (was && Date.now() - was.t < 10 * 60e3) setTimeout(() => confirmedHere() && confirmed(was.url), 2500);
    } catch (_) { /* storage off */ }
    for (let i = 0; i < 10 && !looksLikeJob(); i++) await new Promise((r) => setTimeout(r, 2000));   // pages that build their form late
    if (looksLikeJob() && !host) build();
  }
  // Switching the popup's Mode away from Support takes the button off open pages.
  chrome.storage.onChanged.addListener((ch) => {
    if (ch.mode && ch.mode.newValue !== "support" && host) { host.remove(); host = null; }
  });
  start();
})();
