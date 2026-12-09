// Service worker: picks the next job, opens it in the agent's own window, relays
// messages between the page and the local server, and moves jobs that wait for you
// into a second window ("Ready to submit" / "Stuck" tab groups) while it moves on.
// Two windows, so the agent never switches tabs under you while you review a form:
//   - the working window: a pinned status page + the job it's on now. Opens behind yours.
//   - the waiting window: forms ready for you. Only comes forward when you ask.
// State lives in storage so a worker restart picks up where it left off.

const DEFAULTS = { server: "http://127.0.0.1:8765", token: "", mode: "blended", away: 0, wwLast: 0 };   // away: minutes you must be idle before a job starts (0 = any time)
// Two modes. blended: the queue (Greenhouse, Lever, Ashby submitted by the extension; Workday filled
// for you to submit). support: no queue; a button on any job page fills the easy fields from your
// profile, with the dashboard's Support page as a reference sheet. The old review/auto are blended.
// "no_workday" is Blended that never takes a Workday job: it runs exactly like Blended otherwise.
// "workday_submit" is Blended that also presses Workday's final Submit once the rules filled every page.
const modeOf = (m) => (m === "support" ? "support" : "blended");
const cfg = async () => { const c = await chrome.storage.local.get(DEFAULTS); return { ...c, mode: modeOf(c.mode), noWorkday: c.mode === "no_workday", workdaySubmit: c.mode === "workday_submit" }; };
const EMPTY = { running: false, current: null, nextAt: 0, windowId: null, reviewWindowId: null, jobsWindowId: null, last: "", activity: "", parked: {}, ww: null, wwSignin: null, boards: null };
// Kept in local storage (not session) so reloading or updating the extension doesn't forget which
// tabs it owns; a browser restart clears it in onStartup, since the tabs are gone then.
const getState = async () => ({ ...EMPTY, ...(await chrome.storage.local.get({ st: EMPTY })).st });
const setState = async (patch) => { const st = { ...(await getState()), ...patch }; await chrome.storage.local.set({ st }); return st; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const GROUPS = { ready: { title: "Ready to submit", color: "green" }, needs_you: { title: "Stuck", color: "orange" } };

// Retries when the local server is briefly unreachable (restarting, busy), which used to drop a
// job half-filled with "agent error: Failed to fetch".
async function api(path, { method = "GET", body, tries = 4 } = {}) {
  const c = await cfg();
  for (let i = 1; ; i++) {
    let r;
    try {
      r = await fetch(c.server + path, {
        method, headers: { "X-Agent-Token": c.token, "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (e) {
      if (i >= tries) throw new Error(`local server unreachable (${e.message})`);
      await sleep(2000 * i * i);
      continue;
    }
    if (r.status >= 500 && r.status !== 502 && i < tries) { await sleep(2000 * i); continue; }
    if (!r.ok) throw new Error(`${path} → ${r.status}`);
    return path.startsWith("/api/file") ? r : r.json();
  }
}

// What a "needs you" note is waiting on, so the tab can watch for you clearing it.
const wallOf = (note) => /captcha|robot|human|bot[- ]?(check|protection)|security check/i.test(note || "") ? "captcha"
  : /sign[ -]?in|log[ -]?in|create (an |a |your )?account|account needed|password|one-time code|verify with a code/i.test(note || "") ? "signin" : "";

function applyUrl(job) {
  let u = job.url;
  if (/jobs\.lever\.co\/[^/]+\/[0-9a-f-]{36}\/?(\?|$)/i.test(u)) u = u.replace(/\/?(\?|$)/, "/apply$1");
  if (/jobs\.ashbyhq\.com\/[^/]+\/[0-9a-f-]{36}\/?(\?|$)/i.test(u)) u = u.replace(/\/?(\?|$)/, "/application$1");
  // iCIMS: the posting page (/jobs/1234/title/job) -> where applying starts (/jobs/1234/login)
  if (/\.icims\.com\/jobs\/\d+\/[^/?]+\/job\/?(\?|$)/i.test(u)) u = u.replace(/(\/jobs\/\d+)\/[^/?]+\/job\/?/i, "$1/login");
  // Workday: straight to the form ("Apply" -> "Apply Manually"), skipping the résumé-autofill route
  if (/\.(myworkdayjobs|myworkdaysite)\.com\/.+\/job\/[^?]+$/i.test(u.split("?")[0]) && !/\/apply(\/|$)/i.test(u.split("?")[0])) u = u.replace(/\/?(\?|$)/, "/apply/applyManually$1");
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
      text: st.activity, running: st.running, mode: c.mode, phase: st.current?.phase || "", next_at: st.current ? 0 : st.nextAt,
      job: st.current ? { id: st.current.job.id, company: st.current.job.company, title: st.current.job.title } : {},
      ext_id: chrome.runtime.id,
      parked: Object.values(st.parked).map((p) => ({ job_id: p.job.id, kind: p.kind, note: p.note || "", url: p.url || "", since: p.since || 0 })),
    }),
  }).catch(() => {});
}

function badge(st) {
  const waiting = Object.keys(st.parked || {}).length;
  chrome.action.setBadgeText({ text: !st.running ? "" : waiting ? String(waiting) : st.current ? "…" : "on" });
  chrome.action.setBadgeBackgroundColor({ color: waiting ? "#2f9e5b" : "#2b5fd9" });
}

// How many times Claude may look at this job's pages, in total (targets.yaml -> claude.looks).
// The server keeps the real count across retries and hand-backs; this only saves a round trip.
const looksFor = (job, s) => Math.max(0, +((s.looks || {})[job.ats] ?? 0));

// ------------------------------------------------------------------ loop
async function tick() {
  let st = await getState();
  if (!st.running) return;
  if ((await cfg()).mode === "support") return activity("Support mode: the queue is off. Switch to Blended to run it");
  if (st.current) {
    const age = Date.now() - st.current.started;
    if (age > 20 * 60e3) await finish("needs_you", `timed out in phase "${st.current.phase}"`, [], "");
    else activity();   // keep the dashboard's "now" line fresh
    return;
  }
  const s = await api("/api/status", { tries: 1 }).catch(() => null);
  if (!s) { await setState({ nextAt: Date.now() + 45e3 }); return activity("Local server not reachable — is `python -m agent serve` running?"); }
  // The extension's files changed on disk (a fix was made): reload between jobs so the fix is used.
  // The version it was loaded with is noted the first time it hears from the server after a (re)load.
  const { extLoaded } = await chrome.storage.local.get({ extLoaded: "" });
  if (s.ext_version && !extLoaded) await chrome.storage.local.set({ extLoaded: s.ext_version });
  else if (s.ext_version && extLoaded !== s.ext_version && !Object.values(st.parked).some((p) => p.reopen || p.resumeRequested)) {
    await chrome.storage.local.set({ extLoaded: "" });
    activity("Reloading to pick up a fix");
    return chrome.runtime.reload();
  }
  const handedBack = Object.entries(st.parked).filter(([, p]) => p.resumeRequested).sort((a, b) => a[1].resumeRequested - b[1].resumeRequested)[0];
  if (handedBack) return resumeParked(+handedBack[0], s);
  const hold = await holdOff(s);        // not while you're at the keyboard, or outside your hours, if you asked for that
  if (hold) return activity(hold);
  // Stuck tabs are always kept, but they count through the server's waiting_you (which leaves out jobs
  // waiting only for essays), as before; open tabs count on their own only with keep_tabs.
  const open = Object.values(st.parked).filter((p) => s.keep_tabs || p.kind === "ready").length;
  // waiting_you: Ready jobs and Stuck ones that need you at the page (one waiting only for its essays doesn't count)
  const waiting = s.keep_tabs ? open : Math.max(open, s.waiting_you ?? ((s.jobs?.ready || 0) + (s.jobs?.needs_you || 0)));
  if (waiting >= (s.park_limit || 10)) return activity(`Paused: ${waiting} jobs are waiting for you (see the dashboard)`);
  if (Date.now() < st.nextAt) return activity(/^(Queue|Paused|Local server|Server error)/.test(st.activity) ? "" : "Pausing between jobs (keeps the pace human)");
  let res;
  try { res = await api("/api/next" + ((await cfg()).noWorkday ? "?skip=workday" : "")); } catch (e) { await setState({ nextAt: Date.now() + 45e3 }); return activity("Server error: " + e.message); }
  if (!res.job) { await setState({ last: res.reason, nextAt: Date.now() + 45e3 }); return activity(`Queue: ${res.reason}. Checking again in 45 s`); }
  await openJob(res.job, s);
}

// When may a new job start? Your choice in the popup ("only while I'm away") and the hours in
// targets.yaml -> schedule.hours. A job already under way always finishes.
async function holdOff(s) {
  const hrs = (s.schedule || {}).hours || [];
  if (hrs.length === 2) {
    const h = new Date().getHours(), [a, b] = hrs;
    if (!(a <= b ? h >= a && h < b : h >= a || h < b)) return `Waiting for your hours (${a}:00 to ${b}:00, set in targets.yaml)`;
  }
  const mins = +(await cfg()).away || 0;
  if (mins > 0 && chrome.idle) {
    const state = await chrome.idle.queryState(Math.max(15, mins * 60)).catch(() => "idle");
    if (state === "active") return `Waiting until you've been away for ${mins} min (change "When" in the popup)`;
  }
  return "";
}

// ------------------------------------------------------------------ WaterlooWorks: Employer-Student Direct postings
// Opens the postings page in the agent's own window, reads the postings for your program and work
// term, and hands them to the local agent. Read-only: nothing is applied to, saved or changed on
// WaterlooWorks. Runs by itself every sources.waterlooworks hours (see scheduled()), whether or not the
// queue is running. When WaterlooWorks has signed you out, it goes through UW's single sign-on, which
// lets you straight back in while your UW sign-in (adfs.uwaterloo.ca) is still valid. It never types
// your UW password: when UW asks for it (and Duo), you're notified, and a click opens the sign-in in
// your own window; once you're through, the postings are read by themselves.
const WW_SSO = "https://waterlooworks.uwaterloo.ca/waterloo.htm?action=login";
const WW_HOST = /^https:\/\/waterlooworks\.uwaterloo\.ca(\/|$)/i;
const WW_OUT = /^https:\/\/waterlooworks\.uwaterloo\.ca\/?(notLoggedIn\.htm|home\.htm|login\/?|index\.htm)?(\?|#|$)/i;
async function importWaterlooWorks(manual = false) {
  const st = await getState();
  if (st.ww && Date.now() - st.ww.started < 8 * 60e3 && await chrome.tabs.get(st.ww.tabId).catch(() => null)) return { ok: true, already: true };
  const info = await api("/api/waterlooworks/known", { tries: 2 }).catch(() => null);
  if (!info) return { ok: false, error: "local server not reachable" };
  const windowId = await workWindow();
  const tab = await chrome.tabs.create({ windowId, url: info.page, active: false });
  await setState({ ww: { tabId: tab.id, started: Date.now(), sent: false, sso: 0, toPage: false, manual, page: info.page,
    opts: { terms: info.terms, title: info.title, known: info.known } } });
  await chrome.storage.local.set({ wwLast: Date.now() });
  activity("WaterlooWorks: opening the Employer-Student Direct postings");
  return { ok: true };
}

// One step of getting the WaterlooWorks tab to the postings page (called each time it finishes loading).
async function wwStep(tabId) {
  const st = await getState();
  const ww = st.ww;
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  const url = tab?.url || "";
  if (!ww || !tab) return;
  if (url.startsWith(ww.page)) {                                 // the postings page: read it
    await setState({ ww: { ...ww, sent: true } });
    await sleep(2500);
    await chrome.scripting.executeScript({ target: { tabId }, files: ["waterlooworks.js"] }).catch(() => {});
    const ok = await chrome.tabs.sendMessage(tabId, { type: "ww_collect", opts: ww.opts }).catch(() => null);
    if (!ok) await finishWaterlooWorks({ error: "signin" });
    return;
  }
  if (WW_OUT.test(url)) {                                        // signed out of WaterlooWorks
    if (ww.sso) return finishWaterlooWorks({ error: "signin" });
    await setState({ ww: { ...ww, sso: Date.now() } });
    activity("WaterlooWorks: signing in through UW's single sign-on");
    return chrome.tabs.update(tabId, { url: WW_SSO });
  }
  if (WW_HOST.test(url)) {                                       // signed in, somewhere else on WaterlooWorks
    if (/waterloo\.htm/i.test(url)) return;                      // on its way to UW's sign-on
    if (ww.toPage) return finishWaterlooWorks({ error: "the postings page didn't open (" + url.split("?")[0] + ")" });
    await setState({ ww: { ...ww, toPage: true } });
    return chrome.tabs.update(tabId, { url: ww.page });
  }
  // UW's sign-in pages (adfs.uwaterloo.ca, Duo): with a valid UW sign-in they hand straight back to
  // WaterlooWorks; if the tab is still here after a while, UW wants your password.
  await sleep(10000);
  const now = await chrome.tabs.get(tabId).catch(() => null);
  const cur = await getState();
  if (now && cur.ww?.tabId === tabId && !cur.ww.sent && !WW_HOST.test(now.url || "")) await finishWaterlooWorks({ error: "signin" });
}

async function finishWaterlooWorks(result) {
  const st = await getState();
  const tabId = st.ww?.tabId, manual = !!st.ww?.manual;
  await setState({ ww: null });
  if (tabId) chrome.tabs.remove(tabId).catch(() => {});
  if (result?.error === "signin") {
    if (manual) {
      await openWWSignin();
      return activity("WaterlooWorks: sign in to UW in the tab that just opened (password + Duo); the postings are read by themselves after");
    }
    const { wwNotified } = await chrome.storage.local.get({ wwNotified: 0 });
    if (Date.now() - wwNotified > 20 * 3600e3) {               // once a day at most, not every run
      chrome.notifications.create("ww-signin", { type: "basic", iconUrl: "icon.png", priority: 1,
        title: "WaterlooWorks: UW wants you to sign in", message: "Your UW sign-in expired. Click to sign in (password + Duo); the postings are read by themselves after." });
      await chrome.storage.local.set({ wwNotified: Date.now() });
    }
    return activity("WaterlooWorks: UW wants you to sign in (click the notification, or press WaterlooWorks in the popup)");
  }
  if (!result || result.error) {
    const why = result?.error || "no answer from the page";
    notify("WaterlooWorks: couldn't read the postings", why);
    return activity("WaterlooWorks: " + why);
  }
  const r = await api("/api/waterlooworks/import", { method: "POST", body: { postings: result.postings || [] } }).catch((e) => ({ error: e.message }));
  if (r.error) return activity("WaterlooWorks: couldn't save the postings (" + r.error + ")");
  const line = `WaterlooWorks: ${r.seen} postings for your term, ${r.added} new (${r.queued} queued, ${r.email} to apply by email, ${r.filtered} filtered out)`;
  if (r.added) notify("WaterlooWorks postings added", line.replace("WaterlooWorks: ", ""));
  activity(line);
}

// UW's sign-in, in your own window. When the tab gets back to WaterlooWorks, the postings are read.
async function openWWSignin() {
  const st = await getState();
  const win = await liveWindow(st.jobsWindowId);
  let tab;
  if (win) { tab = await chrome.tabs.create({ windowId: win, url: WW_SSO, active: true }); await chrome.windows.update(win, { focused: true }); }
  else { const w = await chrome.windows.create({ url: WW_SSO, focused: true, width: 1100, height: 850, state: "normal" }); tab = w.tabs[0]; }
  await setState({ wwSignin: { tabId: tab.id, started: Date.now() } });
  await chrome.storage.local.set({ wwNotified: 0 });
}
chrome.notifications.onClicked.addListener((id) => { if (id === "ww-signin") { chrome.notifications.clear(id); openWWSignin(); } });

// WaterlooWorks signs you out after a while without a page load. A light request every 15 minutes
// (with your Chrome's own WaterlooWorks session) keeps it signed in for the next read.
async function wwKeepAlive() {
  try {
    const ctl = new AbortController();
    await fetch("https://waterlooworks.uwaterloo.ca/myAccount/dashboard.htm", { credentials: "include", signal: ctl.signal });
    ctl.abort();
  } catch (_) { /* offline, or aborted after the headers */ }
}

// ------------------------------------------------------------------ Indeed and Glassdoor search pages
// Both block scripts, so the extension reads their search results in your Chrome (no account), at a
// person's pace, in a background tab of the agent's window. A "Just a moment" check that clears by
// itself is waited for; one that wants a click is never touched: that site is left for this run and
// you're told. Indeed's "apply on company site" links are followed to the employer's own page, so
// Blended can apply there; everything is then looked up on the company's own board by the agent.
async function importBoards({ auto = false } = {}) {
  const st = await getState();
  if (st.boards && Date.now() - st.boards.started < 40 * 60e3) return { ok: true, already: true };
  const info = await api("/api/boards/searches", { tries: 2 }).catch(() => null);
  if (!info) return { ok: false, error: "local server not reachable" };
  if (!info.searches.length) return { ok: false, error: "Indeed and Glassdoor are off (targets.yaml -> sources)" };
  const { boardsLast } = await chrome.storage.local.get({ boardsLast: 0 });
  if (auto && Date.now() - boardsLast < info.hours * 3600e3) return { ok: true, notDue: true };
  await setState({ boards: { started: Date.now() } });
  await chrome.storage.local.set({ boardsLast: Date.now() });
  readBoards(info.searches).catch((e) => activity("Indeed / Glassdoor: " + e.message)).finally(() => setState({ boards: null }));
  return { ok: true };
}

async function readBoards(searches) {
  const windowId = await workWindow();
  const tab = await chrome.tabs.create({ windowId, url: "about:blank", active: false });
  const blocked = new Set(), totals = { seen: 0, added: 0, queued: 0 };
  try {
    for (const s of searches) {
      if (blocked.has(s.board) || !(await chrome.tabs.get(tab.id).catch(() => null))) continue;
      const name = s.board === "indeed" ? "Indeed" : "Glassdoor";
      const what = s.board === "indeed" ? new URL(s.url).searchParams.get("q") : s.url.split("/Job/")[1].split("-jobs-")[0].replace(/-/g, " ");
      const postings = [];
      for (let page = 0; page < (s.pages || 1); page++) {
        activity(`${name}: reading "${what}"${page ? `, page ${page + 1}` : ""}`);
        const got = await readBoardPage(tab.id, page ? `${s.url}&start=${page * 10}` : s.url, s.board);
        if (got.challenge) {
          blocked.add(s.board);
          notify(`${name} asked for a check`, `Open ${new URL(s.url).hostname} once in Chrome and finish its check; the next read goes through.`);
          break;
        }
        postings.push(...got.rows);
        if (s.board !== "indeed" || got.rows.length < 10) break;
        await sleep(3000 + Math.random() * 4000);
      }
      if (s.board === "indeed") await indeedTargets(postings, new URL(s.url).origin);
      if (postings.length) {
        const r = await api("/api/boards/import", { method: "POST", body: { board: s.board, region: s.region, postings } }).catch((e) => ({ error: e.message }));
        if (!r.error) { totals.seen += r.seen; totals.added += r.added; totals.queued += r.queued; }
      }
      await sleep(4000 + Math.random() * 5000);
    }
  } finally {
    chrome.tabs.remove(tab.id).catch(() => {});
  }
  const line = `Indeed / Glassdoor: ${totals.seen} postings read, ${totals.added} new, ${totals.queued} passed your filters`
    + (blocked.size ? ` (${[...blocked].join(" and ")} asked for a check)` : "");
  if (totals.queued) notify("New postings from Indeed / Glassdoor", line.replace("Indeed / Glassdoor: ", ""));
  activity(line);
}

async function waitLoaded(tabId, ms) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(500)) {
    const t = await chrome.tabs.get(tabId).catch(() => null);
    if (!t) return false;
    if (t.status === "complete" && t.url && t.url !== "about:blank") return true;
  }
  return false;
}

async function readBoardPage(tabId, url, board) {
  await chrome.tabs.update(tabId, { url });
  await sleep(1000);
  await waitLoaded(tabId, 30000);
  await sleep(2500);
  for (let i = 0; i < 7; i++) {
    const [res] = await chrome.scripting.executeScript({ target: { tabId }, world: "MAIN", func: board === "indeed" ? readIndeedPage : readGlassdoorPage }).catch(() => [{}]);
    const r = res?.result || {};
    if (r.rows?.length || (!r.challenge && i >= 1)) return { rows: r.rows || [] };
    await sleep(4000);                       // a check that clears by itself, or a slow page
  }
  return { rows: [], challenge: true };
}

// Run inside the page (world MAIN), so they must not use anything from this file.
function readIndeedPage() {
  const challenge = /just a moment|security check|attention required|verify|blocked/i.test(document.title)
    || !!document.querySelector("#challenge-form, iframe[src*='challenges.cloudflare'], [name='cf-turnstile-response']");
  const res = window.mosaic?.providerData?.["mosaic-provider-jobcards"]?.metaData?.mosaicProviderJobCardsModel?.results;
  if (!Array.isArray(res)) return { rows: [], challenge };
  return { rows: res.filter((j) => j.jobkey && !j.expired).map((j) => ({
    key: j.jobkey, title: j.displayTitle || j.title, company: j.company, location: j.formattedLocation, remote: !!j.remoteLocation,
    posted: j.pubDate || j.createDate, link: j.link || "", indeedApply: !!j.indeedApplyEnabled,
    snippet: (j.snippet || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").slice(0, 1500) })) };
}
function readGlassdoorPage() {
  const challenge = /just a moment|security|attention required|verify/i.test(document.title)
    || !!document.querySelector("#challenge-form, iframe[src*='challenges.cloudflare'], [name='cf-turnstile-response']");
  const txt = (el) => (el?.innerText || el?.textContent || "").trim();
  const rows = [...document.querySelectorAll("li[data-test='jobListing']")].map((li) => {
    const a = li.querySelector("a[data-test='job-title'], a[data-test='job-link']");
    const emp = li.querySelector("[class*='EmployerProfile_compactEmployerName'], [class*='employerName' i], [class*='EmployerName']");
    return { id: li.dataset.jobid || "", title: txt(li.querySelector("[data-test='job-title']")), company: txt(emp).split("\n")[0],
      location: txt(li.querySelector("[data-test='emp-location']")), age: txt(li.querySelector("[data-test='job-age']")),
      url: a ? location.origin + a.pathname : "", easyApply: /easy apply/i.test(li.innerText || "") };
  }).filter((r) => r.title && r.url);
  return { rows, challenge: challenge && !rows.length };
}

// Indeed's "apply on company site" link is a redirect: follow it (headers only) to the employer's page.
async function indeedTargets(postings, origin) {
  for (const p of postings) {
    if (p.indeedApply || !p.link || !/intern|co-?op|student|stagiaire|trainee|summer 20/i.test(p.title || "")) continue;
    const ctl = new AbortController();
    try {
      const r = await fetch(origin + p.link, { credentials: "include", signal: ctl.signal });
      const host = new URL(r.url).hostname;
      if (!/(^|\.)indeed\.com$/i.test(host)) p.url = r.url.split("#")[0];
    } catch (_) { /* stays on Indeed */ }
    ctl.abort();
    await sleep(400 + Math.random() * 600);
  }
}

// ------------------------------------------------------------------ the schedule for both (every 15 minutes, queue on or off)
async function scheduled() {
  const s = await api("/api/status", { tries: 1 }).catch(() => null);
  if (!s) return;
  if (s.ww_hours > 0) {
    wwKeepAlive();
    const { wwLast } = await chrome.storage.local.get({ wwLast: 0 });
    if (Date.now() - wwLast > s.ww_hours * 3600e3) await importWaterlooWorks().catch(() => {});
  }
  importBoards({ auto: true }).catch(() => {});
}
chrome.alarms.get("sources").then((a) => a || chrome.alarms.create("sources", { periodInMinutes: 15, delayInMinutes: 1 }));

async function liveWindow(id) {
  if (!id) return null;
  try { await chrome.windows.get(id); return id; } catch (_) { return null; }   // you closed it
}

// Job postings you open from the dashboard's tables: the first opens a window of their own,
// later ones open as new tabs in it (a fresh window again once you close it).
// One at a time: two quick clicks would otherwise each make a window before the first was saved.
let jobsWindowLock = Promise.resolve();
function openInJobsWindow(url) {
  const run = jobsWindowLock.then(() => openInJobsWindowNow(url));
  jobsWindowLock = run.catch(() => {});
  return run;
}
async function openInJobsWindowNow(url) {
  if (!/^https?:\/\//i.test(url || "")) return false;
  const st = await getState();
  const win = await liveWindow(st.jobsWindowId);
  if (win) {
    await chrome.tabs.create({ windowId: win, url, active: true });
    await chrome.windows.update(win, { focused: true });
  } else {
    const w = await chrome.windows.create({ url, focused: true, width: 1280, height: 900, state: "normal" });
    await setState({ jobsWindowId: w.id });
  }
  return true;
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
  // A job whose tab was kept (Stuck: you saved its essays, or pressed Retry) carries on in that tab,
  // keeping what's filled, instead of starting over on a fresh page.
  for (const [tabId, p] of Object.entries(st.parked)) {
    if (p.job.id !== job.id || p.reopen) continue;
    if (await chrome.tabs.get(+tabId).catch(() => null)) return resumeParked(+tabId, s);
  }
  for (const [tabId, p] of Object.entries(st.parked)) {   // otherwise drop its old tab
    if (p.job.id === job.id) { delete st.parked[tabId]; chrome.tabs.remove(+tabId).catch(() => {}); }
  }
  await setState({ parked: st.parked });
  const url = applyUrl(job);
  job = { ...job, applyUrl: url };            // where to come back to after a sign-in or a confirmation link
  const windowId = await workWindow();
  const tabId = (await chrome.tabs.create({ windowId, url, active: true })).id;   // active in its own window only
  const looks = looksFor(job, s);
  const ctx = { turns: 0, budget: looks, totalBudget: looks, history: [], asks: 0, plan: [],
    autoSubmit: c.mode === "blended" && ((s.auto_submit_ats || []).includes(job.ats) || (c.workdaySubmit && job.ats === "workday")) };
  if (!(await getState()).running) {        // Stop was pressed while this job was being picked
    chrome.tabs.remove(tabId).catch(() => {});
    api(`/api/jobs/${encodeURIComponent(job.id)}/status`, { method: "POST", body: { status: "queued" }, tries: 1 }).catch(() => {});
    return;
  }
  await setState({ windowId, current: { job, tabId, started: Date.now(), phase: "loading", ctx }, last: `${job.company}: ${job.title}` });
  activity(`Opening ${job.company} — ${job.title}`);
}

chrome.tabs.onUpdated.addListener(async (tabId, info) => {
  if (info.status !== "complete") return;
  const st = await getState();
  const cur = st.current;
  if (cur && cur.tabId === tabId) {
    if (!st.running) return;              // you pressed Stop: a page that loads now isn't filled
    if (cur.phase === "loading") { await sleep(2500); await startInPage(cur); }
    else if (cur.phase === "running") { await sleep(2000); await resumeInPage(cur); }     // a "Next" click loaded a new page
    else if (cur.phase === "submitted") { await sleep(1500); await inject(tabId); sendBest(tabId, { type: "after_submit", job: cur.job }); }
    return;
  }
  if (st.ww && st.ww.tabId === tabId && !st.ww.sent) return wwStep(tabId);
  if (st.wwSignin && st.wwSignin.tabId === tabId) {      // you're signing in to UW: read the postings once you're through
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (tab?.url && WW_HOST.test(tab.url) && !WW_OUT.test(tab.url) && !/waterloo\.htm/i.test(tab.url)) {
      await setState({ wwSignin: null });
      activity("WaterlooWorks: you're signed in. Reading the postings in the agent's window");
      importWaterlooWorks().catch(() => {});
    }
    return;
  }
  const p = st.parked[tabId];
  if (p) {   // you pressed Submit (or signed in) on a waiting tab: watch for the confirmation
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (tab?.url && tab.url !== p.url) { p.url = tab.url; await setState({ parked: st.parked }); activity(); }   // saved for after a restart
    if (p.reopen && !p.resumeRequested) { await sleep(2500); return runReopened(tabId); }     // opened from the dashboard: fill it again
    await sleep(1500); await inject(tabId);
    sendBest(tabId, { type: "after_submit", job: p.job, waitMs: 10 * 60e3 });
    if (p.kind === "needs_you" && !p.resumeRequested) sendBest(tabId, { type: "parked_banner", note: p.note, wall: p.wall });
  }
});

chrome.tabs.onRemoved.addListener(async (tabId, info) => {
  const st = await getState();
  if (st.current?.tabId === tabId) return finish("needs_you", "tab closed", [], "", true);
  const p = st.parked[tabId];
  if (p) {
    delete st.parked[tabId];
    await setState({ parked: st.parked });
    // You closed this one tab yourself: don't bring it back after a restart. (Closing the whole
    // window, or quitting Chrome, keeps the saved copy.)
    if (!info?.isWindowClosing) api("/api/tabs/closed", { method: "POST", body: { job_id: p.job.id }, tries: 1 }).catch(() => {});
    activity();
  }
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

// A job you opened from the dashboard: fill its form again in that tab, from the profile and the
// values saved for this job, by the rules only (no Claude).
async function runReopened(tabId) {
  const p = (await getState()).parked[tabId];
  if (!p) return;
  await inject(tabId);
  let f = await bestFrame(tabId);
  for (let i = 0; f.n < 2 && i < 2 && !(p.ctx && p.ctx.auto); i++) {
    await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: () => window.__caClickApply && window.__caClickApply() }).catch(() => {});
    await sleep(3500);
    await inject(tabId);
    f = await bestFrame(tabId);
  }
  chrome.tabs.sendMessage(tabId, { type: "run", job: p.job, mode: "review", ctx: { ...(p.ctx || {}), manual: true, reopen: true, budget: 0, totalBudget: 0, pageTurns: 0, turns: 0 } }, { frameId: f.id }).catch(() => {});
}

async function reopenJob(job, url) {
  if (await focusJob(job.id)) return true;          // its tab is still there
  const j = { ...job, applyUrl: applyUrl(job) };
  const tab = await chrome.tabs.create({ url: url || j.applyUrl, active: true });       // in your window and in front: you asked for it
  await chrome.windows.update(tab.windowId, { focused: true }).catch(() => {});
  const st = await getState();
  st.parked[tab.id] = { job: j, kind: "ready", note: "opened from the dashboard", wall: "", url: url || j.applyUrl, since: Date.now(), started: Date.now(), ctx: {}, reopen: true };
  await setState({ parked: st.parked });
  activity();
  return true;
}

async function resumeInPage(cur) {
  await inject(cur.tabId);
  const f = await bestFrame(cur.tabId);
  const c = await cfg();
  chrome.tabs.sendMessage(cur.tabId, { type: "run", job: cur.job, mode: c.mode, ctx: cur.ctx }, { frameId: f.id }).catch(() => {});
}

async function postResult(job, status, notes, plan, screenshot, ctx, started, url = "") {
  const c = await cfg();
  try {
    await api("/api/result", { method: "POST", body: { job_id: job.id, status, notes, plan, screenshot, mode: c.mode,
      trace: ctx?.history || [], started: Math.floor(started / 1000), url } });
  } catch (e) { console.warn(e); }
}

async function nextAtAfterPacing() {
  const s = await api("/api/status").catch(() => ({ pacing: [25, 45] }));
  const [lo, hi] = s.pacing || [25, 45];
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

// Stop means stop: the page script filling a form is halted on the spot (not just the queue), the
// job it was on goes back to the queue, and its tab stays as it is for you. Forms you reopened
// from the dashboard stop filling too.
async function halt(tabId) {
  await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, func: () => window.__caHalt && window.__caHalt() }).catch(() => {});
}
async function stopAll() {
  const st = await setState({ running: false, nextAt: 0 });
  chrome.power.releaseKeepAwake(); chrome.alarms.clear("tick");
  const cur = st.current;
  if (cur) {
    await setState({ current: null });
    await halt(cur.tabId);
    await api(`/api/jobs/${encodeURIComponent(cur.job.id)}/status`, { method: "POST", body: { status: "queued" }, tries: 1 }).catch(() => {});
  }
  for (const [id, p] of Object.entries(st.parked)) if (p.reopen) await halt(+id);
  await activity(cur ? `Stopped. ${cur.job.company} went back to the queue; its tab was left as it is` : "Stopped");
  return getState();
}

async function startAll() {
  if ((await cfg()).mode === "support") { await activity("Support mode doesn't run the queue. Switch Mode to Blended, then Start"); return getState(); }
  await setState({ running: true, nextAt: 0 });
  chrome.power.requestKeepAwake("system"); chrome.alarms.create("tick", { periodInMinutes: 0.5 });
  tick(); activity("Starting"); return getState();
}

// The rules-only fill (Support's button / the popup's "Fill this page") on the open tab at this
// address, then the résumé into its upload box. Asked by the dashboard, or by Claude in Chrome
// through it, in any Mode.
async function tabAt(url) {
  const strip = (u) => (u || "").split("#")[0].split("?")[0].replace(/\/+$/, "");
  const tabs = await chrome.tabs.query({});
  return tabs.find((t) => strip(t.url) === strip(url)) || tabs.find((t) => strip(t.url).startsWith(strip(url))) || null;
}
async function fillTabAt(url, jobId = "") {
  let tab = await tabAt(url);
  if (!tab && jobId) {
    const hit = Object.entries((await getState()).chatTabs || {}).find(([, x]) => x.job?.id === jobId);
    if (hit) tab = await chrome.tabs.get(+hit[0]).catch(() => null);
  }
  if (!tab) return { error: "no open tab at that address" };
  // the reserved job (its country, its answers), not a nameless page: from the call, or the account step
  jobId = jobId || (await getState()).chatTabs?.[tab.id]?.job?.id || "";
  const fill = await supportOnTab(tab, "support_fill", "", jobId);
  const upload = await supportOnTab(tab, "support_upload", "", jobId);
  return { ok: !fill?.error, fill, upload };
}

// The extension's own account step (sign in, or create the account with a password it generates
// and keeps in your Keychain, then the email code or link from Gmail) on the tab at this address, for
// a job Claude in Chrome reserved from your project. Claude never sees or types the password: the
// tab becomes one of the agent's own for "account" messages, as the queue's tabs are.
async function accountTabAt(url, job, tabId) {
  let tab = tabId ? await chrome.tabs.get(tabId).catch(() => null) : await tabAt(url);
  if (!tab && job?.id) {      // the site moved the page (to its /login?redirect=...): the tab this job's step ran on
    const hit = Object.entries((await getState()).chatTabs || {}).find(([, x]) => x.job?.id === job.id);
    if (hit) tab = await chrome.tabs.get(+hit[0]).catch(() => null);
  }
  if (!tab) return { error: "no open tab at that address" };
  if (!job?.id) return { error: "which job? pass the reserved job" };
  const st = await getState();
  const chat = { ...(st.chatTabs || {}) };
  const ctx = chat[tab.id]?.job?.id === job.id ? chat[tab.id].ctx || {} : {};
  chat[tab.id] = { job, ctx, at: Date.now() };
  for (const [id, x] of Object.entries(chat)) if (Date.now() - (x.at || 0) > 6 * 3600e3) delete chat[id];
  await setState({ chatTabs: chat });
  await inject(tab.id);
  const f = await bestFrame(tab.id);
  // The page keeps one step running per tab, so a second call while it's still going (waiting for the
  // confirmation email can take a minute or two) joins it instead of starting another. Each call
  // answers within 15 s, so Claude in Chrome's own call never times out waiting.
  const step = chrome.tabs.sendMessage(tab.id, { type: "account_step", job, ctx }, { frameId: f.id })
    .then((r) => r || { error: "no answer from the page" })
    .catch((e) => (/port closed|channel closed|receiving end|back\/forward|frame was removed/i.test(e.message)
      ? { moved: true, note: "the page moved on: call it again if it still asks to sign in" } : { error: e.message }));
  return (await Promise.race([step, sleep(15000).then(() => null)]))
    || { working: true, note: "still signing in or waiting for the confirmation email: wait about 10 s and call coop.account again" };
}

// "Make it" in the dashboard's Accounts to make: open a job on that site in your window and let the account
// step create the account (or sign in), up to 5 minutes. If the page is still the posting, press Apply on it
// yourself and the step takes over; anything only you can do (a CAPTCHA), do on that tab.
async function accountMake(url, jobId) {
  const b = await api(`/api/chrome/brief/${encodeURIComponent(jobId)}`).catch(() => null);
  const job = b?.job;
  if (!job) return { ok: false, error: "unknown job" };
  const host = new URL(url || job.url).hostname;
  const tab = await chrome.tabs.create({ url: applyUrl({ ...job, url: url || job.url }), active: true });
  (async () => {
    const until = Date.now() + 5 * 60e3;
    await sleep(5000);
    while (Date.now() < until) {
      const cur = await chrome.tabs.get(tab.id).catch(() => null);
      if (!cur) return;
      const r = await accountTabAt(cur.url, job, tab.id);
      if (r.needs_you) { notify("Account needs you", `${host}: ${r.needs_you}`); return; }
      const peek = await api("/api/account", { method: "POST", body: { host, action: "peek" }, tries: 1 }).catch(() => ({}));
      if (peek.state === "active" && r.done) { notify("Account ready", `${host}: signed in. /apply can take its jobs now.`); return; }
      await sleep(r.working ? 8000 : 4000);
    }
  })();
  return { ok: true };
}

// A change to the extension's files on disk (a fix, the nightly fixer) while the queue is off: the
// queue's tick never runs then, so the dashboard's call is the one that notices. v is the version
// the server reports now; extLoaded is the one this copy was loaded from.
async function outdated(v) {
  if (!v) return false;
  const { extLoaded } = await chrome.storage.local.get({ extLoaded: "" });
  if (!extLoaded) { await chrome.storage.local.set({ extLoaded: v }); return false; }
  if (extLoaded === v) return false;
  const st = await getState();
  if (st.current || Object.values(st.parked).some((p) => p.reopen || p.resumeRequested)) return false;   // not mid-job
  await chrome.storage.local.set({ extLoaded: "" });
  return true;
}

// ------------------------------------------------------------------ Support mode
// The on-page button only exists while Mode is Support: a content script registered for every page
// then, and unregistered when you switch back to Blended.
async function syncSupport() {
  if (!chrome.scripting.registerContentScripts) return;
  const on = (await cfg()).mode === "support";
  const have = await chrome.scripting.getRegisteredContentScripts({ ids: ["support"] }).catch(() => []);
  if (on && !have.length) {
    await chrome.scripting.registerContentScripts([{ id: "support", matches: ["http://*/*", "https://*/*"], excludeMatches: ["http://127.0.0.1/*", "http://localhost/*"],
      js: ["support.js"], runAt: "document_idle", allFrames: false }]).catch((e) => console.warn("support script", e));
    for (const tab of await chrome.tabs.query({ active: true })) {      // pages already open get it too
      if (/^https?:/.test(tab.url || "") && !/^http:\/\/(127\.0\.0\.1|localhost)/.test(tab.url)) chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["support.js"] }).catch(() => {});
    }
  }
  if (!on && have.length) await chrome.scripting.unregisterContentScripts({ ids: ["support"] }).catch(() => {});
}
chrome.storage.onChanged?.addListener((ch) => { if (ch.mode) syncSupport(); });

let SUPPORT = { at: 0 };
async function supportInfo() {        // your Claude project, the default résumé, the upload's file name
  if (Date.now() - SUPPORT.at < 60e3) return SUPPORT;
  const s = await api("/api/status", { tries: 1 }).catch(() => null);
  if (s?.support) SUPPORT = { ...s.support, at: Date.now() };
  return SUPPORT;
}

// Fill (or upload the résumé) on one of your own tabs: rules only, nothing queued, no Claude.
// A Support fill that pressed Next on a page that loads a new document: the fill goes on there.
const SUPPORT_ADVANCING = {};      // tabId -> {at, filled, failed, pages}: what the page had done when it pressed Next
async function supportOnTab(tab, type, variant = "", jobId = "") {
  const s = await supportInfo();
  const id = jobId || "m-" + Math.abs([...tab.url].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) | 0, 7)).toString(36);
  const job = { id, company: new URL(tab.url).hostname, title: tab.title, url: tab.url, ats: "manual" };
  const sum = { filled: 0, failed: 0, pages: 0 };
  for (let hop = 0; ; hop++) {
    await inject(tab.id);
    const f = await bestFrame(tab.id);
    delete SUPPORT_ADVANCING[tab.id];
    const r = await chrome.tabs.sendMessage(tab.id, { type, job, variant: variant || s.variant || "regular", name: s.upload_name }, { frameId: f.id }).catch((e) => ({ error: e.message }));
    if (type !== "support_fill") return r || { error: "no answer from the page" };
    const went = !r?.ok && SUPPORT_ADVANCING[tab.id];      // its answer went with the old page: what it said before Next
    for (const k of Object.keys(sum)) sum[k] += (went || r)?.[k] || 0;
    if (!went || hop >= 11) {
      if (!r?.ok || hop === 0) return r || { error: "no answer from the page" };
      const msg = `Filled ${sum.filled} field${sum.filled === 1 ? "" : "s"} over ${sum.pages} pages` + (sum.failed ? ` · ${sum.failed} didn't take (red)` : "")
        + (r.left ? ` · ${r.left} required left for you (orange)` : "");
      return { ...r, ...sum, msg };
    }
    // its Next loaded a new page (the fill's document went with it): wait for that one, then fill it too
    for (let i = 0; i < 40; i++) {
      await sleep(500);
      const t = await chrome.tabs.get(tab.id).catch(() => null);
      if (!t) return { error: "the tab was closed" };
      if (t.status === "complete" && i >= 2) break;
    }
    await sleep(1500);
  }
}

// Put a tab in the waiting window under its group ("Ready to submit" / "Stuck").
async function fileTab(tabId, kind) {
  const st = await getState();
  let reviewId = await liveWindow(st.reviewWindowId);
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) return;
  if (!reviewId) {
    const w = await chrome.windows.create({ tabId, focused: false, width: 1280, height: 900, state: "normal" });
    reviewId = w.id;
    await setState({ reviewWindowId: reviewId });
  } else if (tab.windowId !== reviewId) {
    // if you're looking at a tab in the waiting window, keep it in front
    const [yours] = await chrome.tabs.query({ windowId: reviewId, active: true });
    await chrome.tabs.move(tabId, { windowId: reviewId, index: -1 });
    if (yours) await chrome.tabs.update(yours.id, { active: true }).catch(() => {});
  }
  const g = GROUPS[kind] || GROUPS.needs_you;
  const [existing] = await chrome.tabGroups.query({ windowId: reviewId, title: g.title });
  const groupId = await chrome.tabs.group(existing ? { tabIds: [tabId], groupId: existing.id } : { tabIds: [tabId], createProperties: { windowId: reviewId } });
  await chrome.tabGroups.update(groupId, { title: g.title, color: g.color });
}

// Move the tab to the waiting window, file it under its group, and move on to the next job.
async function park(kind, note, plan, screenshot, wall = "") {
  const st = await getState();
  const cur = st.current;
  if (!cur) return;
  const tab = await chrome.tabs.get(cur.tabId).catch(() => null);
  const s = await api("/api/status").catch(() => ({}));
  await postResult(cur.job, kind, note, plan, screenshot, cur.ctx, cur.started, tab?.url || "");
  const [lo, hi] = s.pacing || [25, 45];
  const nextAt = Date.now() + (lo + Math.random() * (hi - lo)) * 1000;
  wall = kind === "ready" ? "" : wall || wallOf(note);
  // A job Blended couldn't finish keeps its tab, in the waiting window's "Stuck" group: closing it
  // lost what the form held (a reload refills only what the rules know). A Ready one is closed and
  // saved; "Open" in the dashboard brings it back, filled again (navigator.keep_tabs: true keeps those
  // too). A tab you are looking at is never closed.
  if (kind === "ready" && !s.keep_tabs && !cur.inPlace) {
    await setState({ current: null, nextAt });
    activity(`${kind === "ready" ? "Ready to submit" : "Needs you"}: ${cur.job.company} — ${note}`);
    if (kind !== "ready") notify(`Needs you: ${cur.job.company}`, note || cur.job.title);
    setTimeout(() => chrome.tabs.remove(cur.tabId).catch(() => {}), 800);
    return;
  }
  if (!cur.reopen) try { await fileTab(cur.tabId, kind); } catch (e) { console.warn("park", e); }
  const fresh = await getState();
  fresh.parked[cur.tabId] = { job: cur.job, kind, note, wall, url: tab?.url || "", since: Date.now(), started: cur.started, ctx: cur.ctx, reopen: !!cur.reopen };
  await setState({ parked: fresh.parked, current: null, nextAt });
  activity(`${kind === "ready" ? "Ready to submit" : "Needs you"}: ${cur.job.company} — ${note}`);
  if (kind !== "ready") {
    notify(`Needs you: ${cur.job.company}`, note || cur.job.title);
    sendBest(cur.tabId, { type: "parked_banner", note, wall });
  }
}

// You did what a "needs you" job was waiting for and handed it back: take the tab back into the
// working window and carry on from the page as it is now. If the agent is busy, it goes next.
async function resumeParked(tabId, status = null, { auto = false } = {}) {
  const st = await getState();
  const p = st.parked[tabId];
  if (!p) return { ok: false };
  if (auto) p.inPlace = true;      // you're on that tab: carry on there instead of moving it away
  if (st.current) {
    st.parked[tabId] = { ...p, resumeRequested: p.resumeRequested || Date.now() };
    await setState({ parked: st.parked });
    activity(`${st.current.job.company}: working · ${p.job.company} is next (you handed it back)`);
    return { ok: true, queued: true };
  }
  const s = status || (await api("/api/status").catch(() => ({})));
  delete st.parked[tabId];
  if (!p.inPlace && !p.reopen) {
    const windowId = await workWindow();
    await chrome.tabs.ungroup(tabId).catch(() => {});
    await chrome.tabs.move(tabId, { windowId, index: -1 }).catch(() => {});
    await chrome.tabs.update(tabId, { active: true }).catch(() => {});
  }
  const old = p.ctx || {};
  const back = p.restored
    ? { status: "handed_back", progress: "Put back after a browser restart",
        reason: `Chrome restarted, so this page was reloaded and may have lost what was filled. Earlier it stopped because: ${p.note}. Fill what's empty again and carry on.`, actions: [] }
    : { status: "handed_back", progress: "You handed the form back",
        reason: `The agent had stopped because: ${p.note}. You've done what was needed; carry on from the page as it is now and keep what's filled.`, actions: [] };
  const looks = looksFor(p.job, s);
  const ctx = { ...old, resumed: true, turns: 0, pageTurns: 0, budget: looks, totalBudget: looks, asks: 0, history: [...(old.history || []).slice(-6), back] };
  const cur = { job: p.job, tabId, started: Date.now(), phase: "running", ctx, inPlace: !!(p.inPlace || p.reopen), reopen: !!p.reopen };
  await setState({ parked: st.parked, current: cur });
  activity(`${p.job.company}: ${p.restored ? "filling it again after the restart" : "continuing after you"}`);
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (tab?.discarded) await chrome.tabs.reload(tabId).catch(() => {});      // a restored tab Chrome hasn't loaded yet
  else if (tab?.status === "complete") await resumeInPage(cur);
  // still loading: the "page loaded" handler starts it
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
    const here = st.parked[sender.tab?.id];          // a waiting tab (or one you reopened) that sent this
    const chat = (st.chatTabs || {})[sender.tab?.id]; // a tab your project's Claude in Chrome asked the account step on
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
      case "account": {
        // Sign-in details for the site this tab is on. Only for the agent's own job tabs, and the
        // host comes from the browser (the frame's real address), never from the page.
        const mine = fromCurrent || !!st.parked[sender.tab?.id] || !!chat;
        let host = "";
        try { host = new URL(sender.url || sender.tab.url).hostname; } catch (_) { /* no address */ }
        if (!mine || !host) return reply({ error: "not one of the agent's own tabs" });
        return reply(await api("/api/account", { method: "POST", body: { host, action: msg.action || "peek", state: msg.state || "", note: msg.note || "" }, tries: 2 })
          .catch((e) => ({ error: e.message })));
      }
      case "ww_import": return reply(await importWaterlooWorks(true));
      case "boards_import": return reply(await importBoards());
      case "ww_progress": if (st.ww && sender.tab?.id === st.ww.tabId) activity(msg.text); return reply({});
      case "ww_result": if (st.ww && sender.tab?.id === st.ww.tabId) await finishWaterlooWorks(msg.result); return reply({});
      case "notify": notify(msg.title, msg.message); return reply({});
      case "sleep": setTimeout(() => reply({}), Math.min(msg.ms || 0, 60e3)); return;   // timed here: not slowed when the page is hidden
      case "status":
        if (fromCurrent || !st.current) await activity(st.current ? `${st.current.job.company}: ${msg.text}` : msg.text);
        return reply({});
      case "ctx":
        if (fromCurrent) await setState({ current: { ...st.current, ctx: { ...st.current.ctx, ...msg.patch } } });
        else if (here && here.reopen) { here.ctx = { ...(here.ctx || {}), ...msg.patch }; await setState({ parked: st.parked }); }
        else if (chat) { chat.ctx = { ...(chat.ctx || {}), ...msg.patch }; await setState({ chatTabs: st.chatTabs }); }
        return reply({});
      case "turn":
        if (fromCurrent) {
          const ctx = st.current.ctx;
          await setState({ current: { ...st.current, ctx: { ...ctx, turns: ctx.turns + 1, history: [...ctx.history, msg.entry], asks: ctx.asks + (msg.asks || 0) } } });
        } else if (here && here.reopen) {
          const ctx = here.ctx || {};
          here.ctx = { ...ctx, turns: (ctx.turns || 0) + 1, history: [...(ctx.history || []), msg.entry].slice(-8) };
          await setState({ parked: st.parked });
        }
        return reply({});
      case "phase":
        if (!fromCurrent) return reply({});
        await setState({ current: { ...st.current, phase: msg.phase } });
        if (msg.phase === "needs_you") notify(`Needs you: ${st.current.job.company}`, msg.note || "A check only you can clear.");
        return reply({});
      case "park":
        if (fromCurrent) await park(msg.kind, msg.note, msg.plan, msg.screenshot, msg.wall);
        else if (here) {       // a tab you opened yourself stays where it is; it just says what it's waiting for
          here.kind = msg.kind; here.note = msg.note; here.wall = msg.kind === "ready" ? "" : msg.wall || wallOf(msg.note);
          await setState({ parked: st.parked });
          if (msg.kind !== "ready") sendBest(sender.tab.id, { type: "parked_banner", note: msg.note, wall: here.wall });
          activity();
        }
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
      case "start": return reply(await startAll());
      case "stop": return reply(await stopAll());
      case "state": return reply(await getState());
      case "focus_job": return reply({ ok: await focusJob(msg.job_id) });
      case "resume_parked": return reply(sender.tab ? await resumeParked(sender.tab.id, null, { auto: !!msg.auto }) : { ok: false });
      case "show_window": { const w = await agentWindow(); if (w) await chrome.windows.update(w, { focused: true }); return reply({ ok: !!w }); }
      case "add_active": {     // the job on the tab you're looking at goes to the front of the queue
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (!tab?.url || !/^https?:/.test(tab.url)) return reply({ error: "open a job posting first" });
        const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => (document.body?.innerText || "").slice(0, 20000) }).catch(() => [{}]);
        const r = await api("/api/jobs/add", { method: "POST", body: { url: tab.url, title: tab.title || "", text: res?.result || "" } }).catch((e) => ({ error: e.message }));
        if (!r.error) activity(r.blended ? `Added ${r.job.company}: it's next in the queue` : `Added ${r.job.company} (on the Support page: Blended doesn't apply on ${r.job.ats})`);
        return reply(r);
      }
      case "letter_active": {  // a cover letter for the posting on the tab you're looking at (not queued)
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (!tab?.url || !/^https?:/.test(tab.url)) return reply({ error: "open a job posting first" });
        const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => (document.body?.innerText || "").slice(0, 20000) }).catch(() => [{}]);
        // the page's own text goes along, so the letter works even when the server can't load the link
        const body = { url: tab.url, title: tab.title || "", text: res?.result || "" };
        return reply(await api("/api/letters/new", { method: "POST", body }).catch((e) => ({ error: e.message })));
      }
      case "fill_active": {     // the popup's "Fill this page": the same rules-only fill as Support's button
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (!tab?.url || !/^https?:/.test(tab.url)) return reply({ error: "open a job application first" });
        return reply(await supportOnTab(tab, "support_fill"));
      }
      // Support mode's on-page button
      case "support_hello": {
        const c = await cfg();
        const { supportHidden = [], supportVariant = "" } = await chrome.storage.local.get({ supportHidden: [], supportVariant: "" });
        const s = await supportInfo();
        let hostName = ""; try { hostName = new URL(sender.tab?.url || "").hostname; } catch (_) { /* no address */ }
        const agentTab = st.current?.tabId === sender.tab?.id || !!st.parked[sender.tab?.id] || sender.tab?.windowId === st.windowId;
        return reply({ show: c.mode === "support" && !agentTab && !supportHidden.includes(hostName), variant: supportVariant || s.variant || "regular" });
      }
      case "support_advancing": if (sender.tab) SUPPORT_ADVANCING[sender.tab.id] = { at: Date.now(), filled: msg.filled || 0, failed: msg.failed || 0, pages: msg.pages || 0 }; return reply({ ok: true });
      case "support_fill": case "support_upload": return reply(sender.tab ? await supportOnTab(sender.tab, msg.type, msg.variant) : { error: "no tab" });
      // You pressed Submit on a job you're doing yourself (fields: what you typed), or its confirmation showed
      case "support_submitted": return reply(await api("/api/support/submitted", { method: "POST",
        body: { url: msg.url || sender.tab?.url || "", title: sender.tab?.title || "", fields: msg.fields || [], confirmed: !!msg.confirmed } }).catch((e) => ({ error: e.message })));
      case "support_open": {
        const c = await cfg(), s = await supportInfo();
        const url = msg.what === "claude" ? s.claude_project || "https://claude.ai/new" : c.server + "/#support";
        const tab = await chrome.tabs.create({ url, active: true, ...(sender.tab ? { index: sender.tab.index + 1, windowId: sender.tab.windowId } : {}) });
        return reply({ ok: !!tab });
      }
    }
    reply({});
  })();
  return true;
});

// The dashboard (http://127.0.0.1:8765) can bring a waiting tab to the front.
chrome.runtime.onMessageExternal.addListener((msg, _sender, reply) => {
  (async () => {
    if (await outdated(msg.v)) {        // reload to pick up the change; the dashboard asks again
      reply({ reloading: true });
      return setTimeout(() => chrome.runtime.reload(), 300);
    }
    if (msg.type === "focus_job") return reply({ ok: await focusJob(msg.job_id) });
    if (msg.type === "resume_job") {
      const st = await getState();
      const entry = Object.entries(st.parked).find(([, p]) => p.job.id === msg.job_id);
      return reply(entry ? await resumeParked(+entry[0]) : { ok: false });
    }
    if (msg.type === "ww_import") return reply(await importWaterlooWorks(true));
    if (msg.type === "boards_import") return reply(await importBoards());
    if (msg.type === "start") return reply({ ok: true, running: !!(await startAll()).running });
    if (msg.type === "stop") return reply({ ok: true, running: !!(await stopAll()).running });
    if (msg.type === "fill_tab") return reply(await fillTabAt(msg.url || "", msg.job_id || ""));
    if (msg.type === "account_tab") return reply(await accountTabAt(msg.url || "", msg.job));
    if (msg.type === "account_make") return reply(await accountMake(msg.url || "", msg.job_id));
    if (msg.type === "open_job") return reply({ ok: await reopenJob(msg.job, msg.url || "") });
    if (msg.type === "open_link") return reply({ ok: await openInJobsWindow(msg.url).catch(() => false) });
    if (msg.type === "close_job") {     // you deleted the job in the dashboard: close its waiting tab too
      const st = await getState();
      const entry = Object.entries(st.parked).find(([, p]) => p.job.id === msg.job_id);
      if (entry) await chrome.tabs.remove(+entry[0]).catch(() => {});
      return reply({ ok: !!entry });
    }
    if (msg.type === "show_window") { const w = await agentWindow(); if (w) await chrome.windows.update(w, { focused: true }); return reply({ ok: !!w }); }
    if (msg.type === "ping") return reply({ ok: true, version: chrome.runtime.getManifest().version });
    reply({ unknown: msg.type });
  })();
  return true;
});

chrome.alarms.onAlarm.addListener((a) => { if (a.name === "tick") tick(); else if (a.name === "sources") scheduled(); });
// After the extension is reloaded or updated, every tab lost its script. Put fresh copies back:
// the job in progress carries on from its page (keeping what's filled), waiting tabs get their
// banner back and are watched for your Submit again.
chrome.runtime.onInstalled.addListener(async ({ reason }) => {
  syncSupport();
  // The version this copy was loaded from, so a later change on disk is noticed (by the queue's tick,
  // or by the dashboard's next call while the queue is off).
  const s = await api("/api/status", { tries: 1 }).catch(() => null);
  await chrome.storage.local.set({ extLoaded: s?.ext_version || "" });
  if (reason !== "update") return;      // "update" also covers reloading the unpacked extension
  const st = await getState();
  for (const id of Object.keys(st.parked)) {
    const tab = await chrome.tabs.get(+id).catch(() => null);
    if (!tab) { delete st.parked[id]; continue; }
    const p = st.parked[id];
    await inject(+id);
    sendBest(+id, { type: "after_submit", job: p.job, waitMs: 24 * 3600e3 });
    if (p.kind === "needs_you") sendBest(+id, { type: "parked_banner", note: p.note, wall: p.wall });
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

// After Chrome restarts, put the waiting tabs back. The server keeps the list (job, page it was on,
// why it was waiting). Tabs Chrome restored itself are adopted; missing ones are reopened at the page
// they were on. Their forms were reloaded, so each one is handed back to the agent to fill what's
// empty again (one at a time, while it's running) and then waits for you as before.
async function restoreTabs() {
  const saved = await api("/api/tabs", { tries: 6 }).catch(() => null);
  const rows = saved?.tabs || [];
  await setState({ parked: {}, current: null, windowId: null, reviewWindowId: null });
  if (!rows.length) return 0;
  const strip = (u) => (u || "").split("#")[0].replace(/\/+$/, "");
  const all = await chrome.tabs.query({});
  const used = new Set();
  const parked = {};
  for (const t of rows) {
    const job = { id: t.job_id, company: t.company, title: t.title, url: t.job_url, ats: t.ats, locations: t.locations || [] };
    const url = t.url || applyUrl(job);
    let tab = all.find((x) => !used.has(x.id) && [x.url, x.pendingUrl].some((u) => u && strip(u) === strip(url)));
    if (!tab) {
      const st = await getState();
      const win = await liveWindow(st.reviewWindowId);
      if (win) tab = await chrome.tabs.create({ windowId: win, url, active: false });
      else { const w = await chrome.windows.create({ url, focused: false, width: 1280, height: 900, state: "normal" }); tab = w.tabs[0]; await setState({ reviewWindowId: w.id }); }
    }
    used.add(tab.id);
    try { await fileTab(tab.id, t.kind); } catch (e) { console.warn("restore", e); }
    parked[tab.id] = { job, kind: t.kind, note: t.note, wall: t.kind === "ready" ? "" : wallOf(t.note), url, since: (t.since || 0) * 1000,
      started: Date.now(), ctx: {}, restored: true, resumeRequested: Date.now() + Object.keys(parked).length };
  }
  await setState({ parked });
  activity(`Put back ${rows.length} waiting tab(s) after the restart`);
  return rows.length;
}

chrome.runtime.onStartup.addListener(async () => {
  syncSupport();
  activity("");               // check in even when stopped, so the dashboard's buttons can reach the extension
  await sleep(4000);          // let Chrome finish restoring its own tabs first
  await restoreTabs().catch((e) => console.warn("restore", e));
  const st = await getState();
  if (st.running) { chrome.alarms.create("tick", { periodInMinutes: 0.5 }); chrome.power.requestKeepAwake("system"); }
});
