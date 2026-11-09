// Service worker: picks the next job, opens it in the agent's own window, relays
// messages between the page and the local server, and moves jobs that wait for you
// into a second window ("Ready to submit" / "Needs you" tab groups) while it moves on.
// Two windows, so the agent never switches tabs under you while you review a form:
//   - the working window: a pinned status page + the job it's on now. Opens behind yours.
//   - the waiting window: forms ready for you. Only comes forward when you ask.
// State lives in storage so a worker restart picks up where it left off.

const DEFAULTS = { server: "http://127.0.0.1:8765", token: "", mode: "review" };
const cfg = () => chrome.storage.local.get(DEFAULTS);
const EMPTY = { running: false, current: null, nextAt: 0, windowId: null, reviewWindowId: null, last: "", activity: "", parked: {} };
// Kept in local storage (not session) so reloading or updating the extension doesn't forget which
// tabs it owns; a browser restart clears it in onStartup, since the tabs are gone then.
const getState = async () => ({ ...EMPTY, ...(await chrome.storage.local.get({ st: EMPTY })).st });
const setState = async (patch) => { const st = { ...(await getState()), ...patch }; await chrome.storage.local.set({ st }); return st; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const GROUPS = { ready: { title: "Ready to submit", color: "green" }, needs_you: { title: "Needs you", color: "orange" } };

async function api(path, { method = "GET", body } = {}) {
  const c = await cfg();
  const r = await fetch(c.server + path, {
    method, headers: { "X-Agent-Token": c.token, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw new Error(`${path} → ${r.status}`);
  return path.startsWith("/api/file") ? r : r.json();
}

function applyUrl(job) {
  let u = job.url;
  if (/jobs\.lever\.co\/[^/]+\/[0-9a-f-]{36}\/?(\?|$)/i.test(u)) u = u.replace(/\/?(\?|$)/, "/apply$1");
  if (/jobs\.ashbyhq\.com\/[^/]+\/[0-9a-f-]{36}\/?(\?|$)/i.test(u)) u = u.replace(/\/?(\?|$)/, "/application$1");
  return u;
}

// Only for things that need you; "ready to submit" shows as the badge count instead.
function notify(title, message) {
  chrome.notifications.create({ type: "basic", iconUrl: "icon.png", title, message, priority: 0, silent: true });
}

// ------------------------------------------------------------------ live activity: popup, page banner and dashboard
async function activity(text) {
  const st = await setState(text ? { activity: text } : {});
  badge(st);
  const c = await cfg();
  fetch(c.server + "/api/activity", {
    method: "POST", headers: { "X-Agent-Token": c.token, "Content-Type": "application/json" },
    body: JSON.stringify({
      text: st.activity, running: st.running, phase: st.current?.phase || "", next_at: st.current ? 0 : st.nextAt,
      job: st.current ? { id: st.current.job.id, company: st.current.job.company, title: st.current.job.title } : {},
      ext_id: chrome.runtime.id, parked: Object.values(st.parked).map((p) => ({ job_id: p.job.id, kind: p.kind })),
    }),
  }).catch(() => {});
}

function badge(st) {
  const waiting = Object.keys(st.parked || {}).length;
  chrome.action.setBadgeText({ text: !st.running ? "" : waiting ? String(waiting) : st.current ? "…" : "on" });
  chrome.action.setBadgeBackgroundColor({ color: waiting ? "#2f9e5b" : "#2b5fd9" });
}

// ------------------------------------------------------------------ loop
async function tick() {
  let st = await getState();
  if (!st.running) return;
  if (st.current) {
    const age = Date.now() - st.current.started;
    if (age > 20 * 60e3) await finish("needs_you", `timed out in phase "${st.current.phase}"`, [], "");
    else activity();   // keep the dashboard's "now" line fresh
    return;
  }
  const s = await api("/api/status").catch(() => null);
  if (!s) { await setState({ nextAt: Date.now() + 60e3 }); return activity("Local server not reachable — is `python -m agent serve` running?"); }
  const handedBack = Object.entries(st.parked).filter(([, p]) => p.resumeRequested).sort((a, b) => a[1].resumeRequested - b[1].resumeRequested)[0];
  if (handedBack) return resumeParked(+handedBack[0], s);
  const waiting = Object.keys(st.parked).length;
  if (waiting >= (s.park_limit || 10)) return activity(`Paused: ${waiting} jobs are waiting for you in the agent window`);
  if (Date.now() < st.nextAt) return activity(/^(Queue|Paused|Local server|Server error)/.test(st.activity) ? "" : "Pausing between jobs (keeps the pace human)");
  let res;
  try { res = await api("/api/next"); } catch (e) { await setState({ nextAt: Date.now() + 60e3 }); return activity("Server error: " + e.message); }
  if (!res.job) { await setState({ last: res.reason, nextAt: Date.now() + 10 * 60e3 }); return activity(`Queue: ${res.reason}. Checking again in 10 min`); }
  await openJob(res.job, s);
}

async function liveWindow(id) {
  if (!id) return null;
  try { await chrome.windows.get(id); return id; } catch (_) { return null; }   // you closed it
}

// The window the agent works in. Created behind your windows with a pinned status page,
// which also keeps the window open between jobs.
async function workWindow() {
  const st = await getState();
  const live = await liveWindow(st.windowId);
  if (live) return live;
  const w = await chrome.windows.create({ url: chrome.runtime.getURL("agent.html"), focused: false, width: 1280, height: 900, state: "normal" });
  await chrome.tabs.update(w.tabs[0].id, { pinned: true }).catch(() => {});
  await setState({ windowId: w.id });
  return w.id;
}

// The window you review in: the waiting window if there is one, else the working window.
async function agentWindow() {
  const st = await getState();
  return (await liveWindow(st.reviewWindowId)) || (await liveWindow(st.windowId));
}

async function openJob(job, s) {
  const c = await cfg();
  const st = await getState();
  for (const [tabId, p] of Object.entries(st.parked)) {   // retrying a job that was waiting: drop its old tab
    if (p.job.id === job.id) { delete st.parked[tabId]; chrome.tabs.remove(+tabId).catch(() => {}); }
  }
  await setState({ parked: st.parked });
  const url = applyUrl(job);
  const windowId = await workWindow();
  const tabId = (await chrome.tabs.create({ windowId, url, active: true })).id;   // active in its own window only
  const ctx = { turns: 0, budget: s.nav_turns || 14, history: [], asks: 0, plan: [],
    autoSubmit: c.mode === "auto" && (s.auto_submit_ats || []).includes(job.ats) };
  await setState({ windowId, current: { job, tabId, started: Date.now(), phase: "loading", ctx }, last: `${job.company}: ${job.title}` });
  activity(`Opening ${job.company} — ${job.title}`);
}

chrome.tabs.onUpdated.addListener(async (tabId, info) => {
  if (info.status !== "complete") return;
  const st = await getState();
  const cur = st.current;
  if (cur && cur.tabId === tabId) {
    if (cur.phase === "loading") { await sleep(2500); await startInPage(cur); }
    else if (cur.phase === "running") { await sleep(2000); await resumeInPage(cur); }     // a "Next" click loaded a new page
    else if (cur.phase === "submitted") { await sleep(1500); await inject(tabId); sendBest(tabId, { type: "after_submit", job: cur.job }); }
    return;
  }
  const p = st.parked[tabId];
  if (p) {   // you pressed Submit (or signed in) on a waiting tab: watch for the confirmation
    await sleep(1500); await inject(tabId);
    sendBest(tabId, { type: "after_submit", job: p.job, waitMs: 10 * 60e3 });
    if (p.kind === "needs_you" && !p.resumeRequested) sendBest(tabId, { type: "parked_banner", note: p.note });
  }
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const st = await getState();
  if (st.current?.tabId === tabId) return finish("needs_you", "tab closed", [], "", true);
  if (st.parked[tabId]) { delete st.parked[tabId]; await setState({ parked: st.parked }); activity(); }
});

async function inject(tabId) {
  await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, files: ["content.js"] }).catch(() => {});
}

async function bestFrame(tabId) {
  const res = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: () => (window.__caProbe ? window.__caProbe() : 0) }).catch(() => []);
  return res.reduce((best, r) => (r.result > best.n ? { id: r.frameId, n: r.result } : best), { id: 0, n: 0 });
}

async function sendBest(tabId, msg) {
  const f = await bestFrame(tabId);
  return chrome.tabs.sendMessage(tabId, msg, { frameId: f.id }).catch(() => {});
}

async function startInPage(cur) {
  activity(`${cur.job.company}: looking for the application form`);
  await inject(cur.tabId);
  let f = await bestFrame(cur.tabId);
  for (let i = 0; f.n < 2 && i < 2; i++) {          // posting page: click "Apply" to reveal the form
    await chrome.scripting.executeScript({ target: { tabId: cur.tabId, allFrames: true }, func: () => window.__caClickApply && window.__caClickApply() }).catch(() => {});
    await sleep(3500);
    await inject(cur.tabId);
    f = await bestFrame(cur.tabId);
  }
  // No form found by the rules: Claude looks at the page and finds the way in (or says why it can't).
  await setState({ current: { ...cur, phase: "running", frameId: f.id } });
  const c = await cfg();
  chrome.tabs.sendMessage(cur.tabId, { type: "run", job: cur.job, mode: c.mode, ctx: cur.ctx }, { frameId: f.id }).catch(() => {});
}

async function resumeInPage(cur) {
  await inject(cur.tabId);
  const f = await bestFrame(cur.tabId);
  const c = await cfg();
  chrome.tabs.sendMessage(cur.tabId, { type: "run", job: cur.job, mode: c.mode, ctx: cur.ctx }, { frameId: f.id }).catch(() => {});
}

async function postResult(job, status, notes, plan, screenshot, ctx, started) {
  const c = await cfg();
  try {
    await api("/api/result", { method: "POST", body: { job_id: job.id, status, notes, plan, screenshot, mode: c.mode,
      trace: ctx?.history || [], started: Math.floor(started / 1000) } });
  } catch (e) { console.warn(e); }
}

async function nextAtAfterPacing() {
  const s = await api("/api/status").catch(() => ({ pacing: [60, 150] }));
  const [lo, hi] = s.pacing || [60, 150];
  return Date.now() + (lo + Math.random() * (hi - lo)) * 1000;
}

async function finish(status, notes, plan, screenshot, tabGone = false) {
  const st = await getState();
  const cur = st.current;
  if (!cur) return;
  if (status === "needs_you" && !tabGone) return park("needs_you", notes, plan, screenshot);   // keep the tab for you
  await postResult(cur.job, status, notes, plan, screenshot, cur.ctx, cur.started);
  await setState({ current: null, nextAt: await nextAtAfterPacing(), last: `${status}: ${cur.job.company} — ${notes || ""}` });
  activity(`${status === "applied" ? "Applied" : status === "skipped" ? "Skipped" : status}: ${cur.job.company}${notes ? " — " + notes : ""}`);
  if (status === "needs_you") notify(`Needs you: ${cur.job.company}`, notes || cur.job.title);
  if (!tabGone) setTimeout(() => chrome.tabs.remove(cur.tabId).catch(() => {}), status === "applied" ? 4000 : 800);
}

// Move the tab to the waiting window, file it under its group, and move on to the next job.
async function park(kind, note, plan, screenshot) {
  const st = await getState();
  const cur = st.current;
  if (!cur) return;
  await postResult(cur.job, kind, note, plan, screenshot, cur.ctx, cur.started);
  try {
    let reviewId = await liveWindow(st.reviewWindowId);
    if (!reviewId) {
      const w = await chrome.windows.create({ tabId: cur.tabId, focused: false, width: 1280, height: 900, state: "normal" });
      reviewId = w.id;
      await setState({ reviewWindowId: reviewId });
    } else {
      // if you're looking at a tab in the waiting window, keep it in front
      const [yours] = await chrome.tabs.query({ windowId: reviewId, active: true });
      await chrome.tabs.move(cur.tabId, { windowId: reviewId, index: -1 });
      if (yours) await chrome.tabs.update(yours.id, { active: true }).catch(() => {});
    }
    const g = GROUPS[kind];
    const [existing] = await chrome.tabGroups.query({ windowId: reviewId, title: g.title });
    const groupId = await chrome.tabs.group(existing ? { tabIds: [cur.tabId], groupId: existing.id } : { tabIds: [cur.tabId], createProperties: { windowId: reviewId } });
    await chrome.tabGroups.update(groupId, { title: g.title, color: g.color });
  } catch (e) { console.warn("park", e); }
  st.parked[cur.tabId] = { job: cur.job, kind, note, since: Date.now(), started: cur.started, ctx: cur.ctx };
  await setState({ parked: st.parked, current: null, nextAt: await nextAtAfterPacing() });
  activity(`${kind === "ready" ? "Ready to submit" : "Needs you"}: ${cur.job.company} — ${note}`);
  if (kind !== "ready") {
    notify(`Needs you: ${cur.job.company}`, note || cur.job.title);
    sendBest(cur.tabId, { type: "parked_banner", note });
  }
}

// You did what a "needs you" job was waiting for and handed it back: take the tab back into the
// working window and carry on from the page as it is now. If the agent is busy, it goes next.
async function resumeParked(tabId, status = null) {
  const st = await getState();
  const p = st.parked[tabId];
  if (!p) return { ok: false };
  if (st.current) {
    st.parked[tabId] = { ...p, resumeRequested: p.resumeRequested || Date.now() };
    await setState({ parked: st.parked });
    activity(`${st.current.job.company}: working · ${p.job.company} is next (you handed it back)`);
    return { ok: true, queued: true };
  }
  const s = status || (await api("/api/status").catch(() => ({})));
  delete st.parked[tabId];
  const windowId = await workWindow();
  await chrome.tabs.ungroup(tabId).catch(() => {});
  await chrome.tabs.move(tabId, { windowId, index: -1 }).catch(() => {});
  await chrome.tabs.update(tabId, { active: true }).catch(() => {});
  const old = p.ctx || {};
  const ctx = { ...old, resumed: true, turns: 0, budget: s.nav_turns || 14, asks: 0,
    history: [...(old.history || []).slice(-6), { status: "handed_back", progress: "You handed the form back",
      reason: `The agent had stopped because: ${p.note}. You've done what was needed; carry on from the page as it is now and keep what's filled.`, actions: [] }] };
  const cur = { job: p.job, tabId, started: Date.now(), phase: "running", ctx };
  await setState({ parked: st.parked, current: cur });
  activity(`${p.job.company}: continuing after you`);
  await resumeInPage(cur);
  return { ok: true };
}

async function focusJob(jobId) {
  const st = await getState();
  const entry = Object.entries(st.parked).find(([, p]) => p.job.id === jobId);
  const tabId = entry ? +entry[0] : st.current?.job.id === jobId ? st.current.tabId : null;
  if (!tabId) return false;
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) return false;
  if (tab.groupId >= 0) await chrome.tabGroups.update(tab.groupId, { collapsed: false }).catch(() => {});
  await chrome.tabs.update(tabId, { active: true });
  await chrome.windows.update(tab.windowId, { focused: true });
  return true;
}

// ------------------------------------------------------------------ messages from pages / popup
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  (async () => {
    const st = await getState();
    const fromCurrent = st.current && sender.tab?.id === st.current.tabId;
    switch (msg.type) {
      case "api": return reply(await api(msg.path, { method: msg.method, body: msg.body }).catch((e) => ({ error: e.message })));
      case "file": {
        const r = await api(`/api/file/${encodeURIComponent(msg.job_id)}/${msg.kind}`).catch(() => null);
        if (!r) return reply({ error: "no file" });
        const buf = new Uint8Array(await r.arrayBuffer());
        let bin = ""; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
        return reply({ b64: btoa(bin) });
      }
      case "screenshot": {
        const tab = sender.tab;
        if (!tab?.active) return reply({ dataUrl: "" });    // only the visible tab of a window can be captured
        const shot = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 55 }).catch(() => "");
        return reply({ dataUrl: shot });
      }
      case "notify": notify(msg.title, msg.message); return reply({});
      case "sleep": setTimeout(() => reply({}), Math.min(msg.ms || 0, 60e3)); return;   // timed here: not slowed when the page is hidden
      case "status":
        if (fromCurrent || !st.current) await activity(st.current ? `${st.current.job.company}: ${msg.text}` : msg.text);
        return reply({});
      case "ctx":
        if (fromCurrent) await setState({ current: { ...st.current, ctx: { ...st.current.ctx, ...msg.patch } } });
        return reply({});
      case "turn":
        if (fromCurrent) {
          const ctx = st.current.ctx;
          await setState({ current: { ...st.current, ctx: { ...ctx, turns: ctx.turns + 1, history: [...ctx.history, msg.entry], asks: ctx.asks + (msg.asks || 0) } } });
        }
        return reply({});
      case "phase":
        if (!fromCurrent) return reply({});
        await setState({ current: { ...st.current, phase: msg.phase } });
        if (msg.phase === "needs_you") notify(`Needs you: ${st.current.job.company}`, msg.note || "A check only you can clear.");
        return reply({});
      case "park":
        if (fromCurrent) await park(msg.kind, msg.note, msg.plan, msg.screenshot);
        return reply({});
      case "done": {
        if (fromCurrent) { await finish(msg.status, msg.notes, msg.plan, msg.screenshot); return reply({}); }
        const p = st.parked[sender.tab?.id];
        if (p && (msg.status === "applied" || msg.status === "needs_you")) {   // a waiting tab you submitted
          if (msg.status === "needs_you" && /no confirmation/.test(msg.notes || "")) return reply({});   // still waiting for you
          await postResult(p.job, msg.status, msg.notes, msg.plan, msg.screenshot, null, p.started);
          if (msg.status === "applied") {
            delete st.parked[sender.tab.id];
            await setState({ parked: st.parked });
            setTimeout(() => chrome.tabs.remove(sender.tab.id).catch(() => {}), 4000);
            activity(`Applied: ${p.job.company} (you submitted)`);
          }
        }
        return reply({});
      }
      // popup
      case "start":
        await setState({ running: true, nextAt: 0 });
        chrome.power.requestKeepAwake("system"); chrome.alarms.create("tick", { periodInMinutes: 0.5 });
        tick(); activity("Starting"); return reply(await getState());
      case "stop": await setState({ running: false }); chrome.power.releaseKeepAwake(); chrome.alarms.clear("tick"); activity("Stopped"); return reply(await getState());
      case "state": return reply(await getState());
      case "focus_job": return reply({ ok: await focusJob(msg.job_id) });
      case "resume_parked": return reply(sender.tab ? await resumeParked(sender.tab.id) : { ok: false });
      case "show_window": { const w = await agentWindow(); if (w) await chrome.windows.update(w, { focused: true }); return reply({ ok: !!w }); }
      case "fill_active": {
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        await inject(tab.id);
        const id = "m-" + Math.abs([...tab.url].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) | 0, 7)).toString(36);
        await sendBest(tab.id, { type: "run", job: { id, company: new URL(tab.url).hostname, title: tab.title, url: tab.url, ats: "manual" },
          mode: "review", ctx: { manual: true, budget: 14 } });
        return reply({ ok: true });
      }
    }
    reply({});
  })();
  return true;
});

// The dashboard (http://127.0.0.1:8765) can bring a waiting tab to the front.
chrome.runtime.onMessageExternal.addListener((msg, _sender, reply) => {
  (async () => {
    if (msg.type === "focus_job") return reply({ ok: await focusJob(msg.job_id) });
    if (msg.type === "resume_job") {
      const st = await getState();
      const entry = Object.entries(st.parked).find(([, p]) => p.job.id === msg.job_id);
      return reply(entry ? await resumeParked(+entry[0]) : { ok: false });
    }
    if (msg.type === "show_window") { const w = await agentWindow(); if (w) await chrome.windows.update(w, { focused: true }); return reply({ ok: !!w }); }
    reply({});
  })();
  return true;
});

chrome.alarms.onAlarm.addListener((a) => a.name === "tick" && tick());
// After the extension is reloaded or updated, every tab lost its script. Put fresh copies back:
// the job in progress carries on from its page (keeping what's filled), waiting tabs get their
// banner back and are watched for your Submit again.
chrome.runtime.onInstalled.addListener(async ({ reason }) => {
  if (reason !== "update") return;      // "update" also covers reloading the unpacked extension
  const st = await getState();
  for (const id of Object.keys(st.parked)) {
    const tab = await chrome.tabs.get(+id).catch(() => null);
    if (!tab) { delete st.parked[id]; continue; }
    const p = st.parked[id];
    await inject(+id);
    sendBest(+id, { type: "after_submit", job: p.job, waitMs: 24 * 3600e3 });
    if (p.kind === "needs_you") sendBest(+id, { type: "parked_banner", note: p.note });
  }
  await setState({ parked: st.parked });
  if (st.current) {
    const tab = await chrome.tabs.get(st.current.tabId).catch(() => null);
    if (!tab) await setState({ current: null });
    else {
      const cur = { ...st.current, phase: "running", ctx: { ...st.current.ctx, resumed: true } };
      await setState({ current: cur });
      await resumeInPage(cur);
    }
  }
  if (st.running) { chrome.alarms.create("tick", { periodInMinutes: 0.5 }); chrome.power.requestKeepAwake("system"); }
  activity(st.running ? "Extension updated; picked up where it left off" : "");
});

chrome.runtime.onStartup.addListener(async () => {
  // Tabs don't survive a browser restart; forget the ones that were waiting.
  await setState({ parked: {}, current: null, windowId: null, reviewWindowId: null });
  const st = await getState();
  if (st.running) { chrome.alarms.create("tick", { periodInMinutes: 0.5 }); chrome.power.requestKeepAwake("system"); }
});
