// Support mode: a small button at the top right of job pages you open yourself. It fills the easy
// fields from your profile (rules only, no Claude), puts the résumé you pick into the upload box,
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

  // What a Claude chat needs about this job; the project already holds your profile and résumé.
  function claudePrompt() {
    const picked = String(window.getSelection() || "").trim().slice(0, 1500);
    const posting = (document.body?.innerText || "").replace(/\n{3,}/g, "\n\n").trim().slice(0, 7000);
    return [
      `I'm applying to this job: ${document.title} (${location.href})`,
      picked ? `Question on the application form:\n"${picked}"` : "Help me with the open-ended questions on this application (I'll paste them next).",
      "Answer in my voice using only facts from this project's instructions and files. Respect any word or character limit, and give the answer ready to paste, with no preamble.",
      `Text of the page, as copied:\n${posting}`,
    ].join("\n\n");
  }

  function build() {
    host = document.createElement("div");
    host.id = "__ca_support";
    host.setAttribute("data-ca-ignore", "");
    host.style.cssText = "position:fixed;top:10px;right:10px;z-index:2147483647";
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>
      :host{all:initial}*{box-sizing:border-box;font:12.5px/1.4 -apple-system,system-ui,sans-serif}
      .pill{display:flex;align-items:center;gap:6px;padding:7px 12px;border-radius:99px;border:0;background:#1d2433;color:#fff;cursor:pointer;box-shadow:0 4px 16px rgba(0,0,0,.25);font-weight:600}
      .pill i{width:7px;height:7px;border-radius:50%;background:#7fd1a0;display:inline-block}
      .panel{margin-top:8px;width:270px;padding:12px;border-radius:12px;background:#1d2433;color:#fff;box-shadow:0 6px 24px rgba(0,0,0,.3)}
      .panel[hidden]{display:none}
      button.b{display:block;width:100%;margin-top:6px;padding:7px 10px;border-radius:8px;border:1px solid #3a4560;background:#26304a;color:#fff;cursor:pointer;text-align:left}
      button.b:hover{background:#2f3a58}button.b.p{background:#2f5fd0;border-color:#2f5fd0;font-weight:600}
      button.b:disabled{opacity:.6;cursor:wait}
      .seg{display:flex;gap:4px;margin-top:4px}.seg button{flex:1;padding:5px;border-radius:7px;border:1px solid #3a4560;background:none;color:#cdd3e0;cursor:pointer}
      .seg button.on{background:#fff;color:#1d2433;border-color:#fff;font-weight:600}
      .lab{color:#9aa3b8;font-size:11px;margin-top:10px}
      .st{margin-top:10px;color:#cdd3e0;font-size:12px;min-height:16px}
      .x{display:block;margin-top:8px;background:none;border:0;color:#9aa3b8;cursor:pointer;font-size:11px;padding:0;text-decoration:underline}
    </style>
    <button class="pill" id="pill"><i></i>Co-op Support</button>
    <div class="panel" id="panel" hidden>
      <div class="lab" style="margin-top:0">Graduation year (résumé and form answers)</div>
      <div class="seg"><button data-v="regular">2030</button><button data-v="2031">2031</button></div>
      <button class="b p" id="fill" title="Your profile, work history and saved answers only. No Claude; it never presses Next or Submit.">Fill easy fields</button>
      <button class="b" id="upload">Upload résumé here</button>
      <button class="b" id="claude" title="Select a question on the page first: it goes along with the job's details">Ask Claude in my project ↗</button>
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
      say(r.ok ? r.msg : "Couldn't fill: " + (r.error || "no answer from the page"));
    });
    $("upload").onclick = () => busy($("upload"), "Uploading…", async () => {
      const r = await send({ type: "support_upload", variant: info.variant });
      say(r.ok ? `Uploaded your résumé (${info.variant === "2031" ? "2031" : "2030"})` : "Couldn't upload: " + (r.error || "no answer from the page"));
    });
    $("claude").onclick = async () => {
      const ok = await copy(claudePrompt());
      await send({ type: "support_open", what: "claude" });
      say(ok ? "Opened your Claude project. This job's details are on the clipboard: start a chat and paste (⌘V)." : "Opened your Claude project (copying failed: select the job text and copy it yourself).");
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
    for (let i = 0; i < 10 && !looksLikeJob(); i++) await new Promise((r) => setTimeout(r, 2000));   // pages that build their form late
    if (looksLikeJob() && !host) build();
  }
  // Switching the popup's Mode away from Support takes the button off open pages.
  chrome.storage.onChanged.addListener((ch) => {
    if (ch.mode && ch.mode.newValue !== "support" && host) { host.remove(); host = null; }
  });
  start();
})();
