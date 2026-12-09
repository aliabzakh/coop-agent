// The extension's background worker with a fake browser: filled forms no longer pile up as tabs,
// "Open" brings one back in your window, and passwords only go to the agent's own tab.
// Run: node tests/worker_test.js
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const ROOT = require("path").resolve(__dirname, "..");

function worker(status = {}) {
  const store = {}, calls = [], tabs = { 1: { id: 1, windowId: 9, url: "https://acme.wd5.myworkdayjobs.com/c/job/x/apply/applyManually", status: "complete" } };
  const listeners = {};
  const on = (name) => ({ addListener: (fn) => (listeners[name] = fn) });
  let nextId = 50;
  const chrome = {
    storage: { local: { get: async (d) => ({ ...d, ...Object.fromEntries(Object.keys(d).filter((k) => k in store).map((k) => [k, store[k]])) }), set: async (o) => Object.assign(store, JSON.parse(JSON.stringify(o))) } },
    tabs: { get: async (id) => { if (!tabs[id]) throw new Error("no tab"); return tabs[id]; }, remove: async (id) => { calls.push(["remove", id]); delete tabs[id]; },
      create: async (o) => { const t = { id: nextId++, windowId: o.windowId || 7, status: "loading", ...o }; tabs[t.id] = t; calls.push(["create", o]); return t; },
      update: async (id, o = {}) => { calls.push(["update", id, o]); if (tabs[id] && o.url) Object.assign(tabs[id], { url: o.url, status: "complete" }); return tabs[id] || {}; }, move: async () => ({}), query: async () => [], group: async () => 1, ungroup: async () => {}, sendMessage: async (id, m) => { calls.push(["send", id, m.type]); return { started: true }; },
      onUpdated: on("updated"), onRemoved: on("removed") },
    windows: { get: async (id) => ({ id }), create: async () => ({ id: 9, tabs: [{ id: 99 }] }), update: async (id, o) => { calls.push(["focus", id, o]); } },
    tabGroups: { query: async () => [], update: async () => {} },
    runtime: { id: "ext", getURL: (p) => p, onMessage: on("message"), onMessageExternal: on("external"), onInstalled: on("installed"), onStartup: on("startup") },
    alarms: { create() {}, clear() {}, get: async () => ({ name: "sources" }), onAlarm: on("alarm") },
    notifications: { create: (a, b) => calls.push(["notify", (b || a).title]), clear() {}, onClicked: on("notification_click") },
    action: { setBadgeText() {}, setBadgeBackgroundColor() {} }, power: { requestKeepAwake() {}, releaseKeepAwake() {} },
    scripting: { executeScript: async (o) => { calls.push(["exec", o.target.tabId, o.func ? String(o.func) : o.files]); return [{ frameId: 0, result: 5 }]; } }, idle: { queryState: async () => "active" },
  };
  const posts = [];
  const fetch = async (url, o = {}) => {
    const path = url.replace("http://127.0.0.1:8765", "");
    if (o.method === "POST") posts.push([path, JSON.parse(o.body || "{}")]);
    const body = path === "/api/waterlooworks/known" ? { terms: ["2027 - Spring"], title: "", known: [], page: "https://waterlooworks.uwaterloo.ca/myAccount/co-op/direct/jobs.htm" }
      : path === "/api/waterlooworks/import" ? { seen: 1, added: 1, queued: 1, email: 0, filtered: 0 }
      : path === "/api/boards/searches" ? { hours: 12, searches: [{ board: "indeed", url: "https://ca.indeed.com/jobs?q=software+intern&l=Canada", region: "Canada", pages: 3 },
          { board: "glassdoor", url: "https://www.glassdoor.ca/Job/canada-software-intern-jobs-SRCH_IL.0,6_IN3_KO7,22.htm", region: "Canada", pages: 1 }] }
      : path === "/api/boards/import" ? { seen: JSON.parse(o.body).postings.length, added: 2, queued: 1 }
      : path === "/api/status" ? { pacing: [0, 0], park_limit: 20, jobs: {}, ...status } : path === "/api/account" ? { email: "me@gmail.com", password: "pw-for-" + JSON.parse(o.body).host } : { ok: true };
    return { ok: true, status: 200, json: async () => body };
  };
  const ctx = vm.createContext({ chrome, fetch, console, URL, AbortController, setTimeout: (fn) => setTimeout(fn, 0), clearTimeout });
  vm.runInContext(fs.readFileSync(ROOT + "/extension/background.js", "utf8"), ctx);
  const run = (code) => vm.runInContext(code, ctx);
  const message = (msg, sender) => new Promise((res) => listeners.message(msg, sender, res));
  return { run, calls, posts, tabs, store, message, listeners };
}
const JOB = { id: "j1", company: "Acme", title: "AI Intern", url: "https://acme.wd5.myworkdayjobs.com/c/job/x", ats: "workday" };
const settle = () => new Promise((r) => setTimeout(r, 30));

(async () => {
  // a filled form: saved, and its tab closed
  let w = worker();
  await w.run(`setState({ running: true, current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: { history: [] } } })`);
  await w.run(`park("ready", "filled and checked", [], "")`);
  await settle();
  const result = w.posts.find(([p]) => p === "/api/result")[1];
  assert.deepEqual([result.status, result.url], ["ready", "https://acme.wd5.myworkdayjobs.com/c/job/x/apply/applyManually"]);
  assert.ok(w.calls.some((c) => c[0] === "remove" && c[1] === 1), "the tab is closed");
  assert.deepEqual(Object.keys(w.store.st.parked), []);
  assert.equal(w.store.st.current, null);

  // navigator.keep_tabs: true keeps the old waiting window
  w = worker({ keep_tabs: true });
  await w.run(`setState({ running: true, current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: { history: [] } } })`);
  await w.run(`park("ready", "filled and checked", [], "")`);
  await settle();
  assert.ok(!w.calls.some((c) => c[0] === "remove") && w.store.st.parked[1].kind === "ready");

  // a job Blended couldn't finish keeps its tab, filed in the "Stuck" group, even without keep_tabs
  w = worker();
  const grouped = [];
  w.run("chrome").tabGroups.update = async (id, o) => { grouped.push(o.title); };
  await w.run(`setState({ running: true, current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: { history: [] } } })`);
  await w.run(`park("needs_you", "2 question(s) waiting", [], "")`);
  await settle();
  assert.ok(!w.calls.some((c) => c[0] === "remove"), "the Stuck tab is kept");
  assert.equal(w.store.st.parked[1].kind, "needs_you");
  assert.deepEqual(grouped, ["Stuck"]);
  // ...and when the job comes back (essays saved, or Retry) it carries on in that tab, not a fresh one
  await w.run(`openJob(${JSON.stringify(JOB)}, { looks: {} })`);
  assert.ok(!w.calls.some((c) => c[0] === "create"), "no fresh tab");
  assert.equal(w.store.st.current.tabId, 1);
  assert.ok(w.calls.some((c) => c[0] === "send" && c[1] === 1 && c[2] === "run"), "the agent carries on in the kept tab");
  assert.deepEqual(Object.keys(w.store.st.parked), []);

  // "Open" in the dashboard: a tab in your window, in front, that the agent fills again
  w = worker();
  assert.equal(await w.run(`reopenJob(${JSON.stringify(JOB)}, "https://acme.wd5.myworkdayjobs.com/c/job/x/apply/applyManually")`), true);
  const made = w.calls.find((c) => c[0] === "create")[1];
  assert.ok(made.active && /applyManually$/.test(made.url) && !made.windowId);
  const id = +Object.keys(w.store.st.parked)[0];
  assert.ok(w.store.st.parked[id].reopen);
  await w.run(`runReopened(${id})`);
  assert.ok(w.calls.some((c) => c[0] === "send" && c[1] === id && c[2] === "run"));
  // a job the agent resumes in a tab you opened is never closed under you
  await w.run(`setState({ current: { job: ${JSON.stringify(JOB)}, tabId: ${id}, started: 1, phase: "running", ctx: { history: [] }, inPlace: true, reopen: true }, parked: {} })`);
  await w.run(`park("ready", "filled", [], "")`);
  await settle();
  assert.ok(!w.calls.some((c) => c[0] === "remove") && w.store.st.parked[id]);

  // passwords: only for the agent's own tab, and only for the host the browser reports
  w = worker();
  await w.run(`setState({ current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: {} } })`);
  const mine = await w.message({ type: "account", action: "get", host: "evil.example.com" }, { tab: { id: 1 }, url: "https://acme.wd5.myworkdayjobs.com/login" });
  assert.equal(mine.password, "pw-for-acme.wd5.myworkdayjobs.com", "the page can't name another host");
  const other = await w.message({ type: "account", action: "get" }, { tab: { id: 77 }, url: "https://acme.wd5.myworkdayjobs.com/login" });
  assert.ok(other.error && !other.password, "a tab the agent doesn't own gets nothing");

  // "only while I'm away": nothing starts while you're at the keyboard, or outside your hours
  w = worker();
  w.store.away = 5;
  assert.match(await w.run(`holdOff({})`), /away for 5 min/);
  w.store.away = 0;
  assert.equal(await w.run(`holdOff({})`), "");
  const h = new Date().getHours();
  assert.match(await w.run(`holdOff({ schedule: { hours: [${(h + 2) % 24}, ${(h + 3) % 24}] } })`), /Waiting for your hours/);
  assert.equal(await w.run(`holdOff({ schedule: { hours: [${h}, ${(h + 1) % 24}] } })`), "");
  assert.equal(await w.run(`holdOff({ schedule: { hours: [${(h + 23) % 24}, ${(h + 1) % 24}] } })`), "");     // a range that wraps past midnight still works

  // WaterlooWorks: its own tab in the agent's window, read once it has loaded, results sent to the local agent, tab closed
  w = worker();
  assert.deepEqual(await w.run(`importWaterlooWorks()`), { ok: true });
  const wwTab = w.store.st.ww.tabId;
  assert.ok(w.calls.some((c) => c[0] === "create" && c[1].active === false && /waterlooworks/.test(c[1].url)));
  await w.listeners.updated(wwTab, { status: "complete" });
  assert.ok(w.calls.some((c) => c[0] === "send" && c[1] === wwTab && c[2] === "ww_collect"));
  await w.message({ type: "ww_result", result: { postings: [{ id: "1", title: "x" }] } }, { tab: { id: wwTab } });
  assert.ok(w.posts.some(([p, b]) => p === "/api/waterlooworks/import" && b.postings.length === 1));
  assert.ok(w.calls.some((c) => c[0] === "remove" && c[1] === wwTab) && w.store.st.ww === null);

  // Stop halts the form being filled (not just the queue), puts its job back, and a page that loads afterwards isn't filled
  w = worker();
  await w.run(`setState({ running: true, current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: { history: [] } } })`);
  await w.message({ type: "stop" }, {});
  assert.ok(w.calls.some((c) => c[0] === "exec" && c[1] === 1 && /__caHalt/.test(c[2])), "the page script is told to stop");
  assert.ok(w.posts.some(([p, b]) => p === "/api/jobs/j1/status" && b.status === "queued"), "the job goes back to the queue");
  assert.equal(w.store.st.current, null);
  assert.ok(!w.calls.some((c) => c[0] === "remove"), "its tab is left for you");
  const sent = w.calls.length;
  await w.run(`setState({ current: { job: ${JSON.stringify(JOB)}, tabId: 1, started: 1, phase: "running", ctx: { history: [] } } })`);
  await w.listeners.updated(1, { status: "complete" });
  assert.ok(!w.calls.slice(sent).some((c) => c[0] === "send" && c[2] === "run"), "no fill starts on a page load while stopped");

  // Blended: Claude's looks per job come from the server (1 on Greenhouse, 3 on Workday); only Greenhouse/Lever/Ashby submit
  w = worker({ looks: { greenhouse: 1, workday: 3 }, auto_submit_ats: ["greenhouse", "lever", "ashby"] });
  await w.run(`setState({ running: true })`);
  w.store.mode = "auto";                                 // an old setting reads as Blended
  await w.run(`openJob(${JSON.stringify(JOB)}, { looks: { greenhouse: 1, workday: 3 }, auto_submit_ats: ["greenhouse"] })`);
  let ctx = w.store.st.current.ctx;
  assert.deepEqual([ctx.budget, ctx.totalBudget, ctx.autoSubmit], [3, 3, false]);
  w = worker();
  await w.run(`setState({ running: true })`);
  await w.run(`openJob(${JSON.stringify({ ...JOB, ats: "greenhouse" })}, { looks: { greenhouse: 1, workday: 3 }, auto_submit_ats: ["greenhouse"] })`);
  ctx = w.store.st.current.ctx;
  assert.deepEqual([ctx.totalBudget, ctx.autoSubmit], [1, true]);

  // Blended + Workday submit: Workday jobs are submitted too
  w = worker();
  w.store.mode = "workday_submit";
  await w.run(`setState({ running: true })`);
  await w.run(`openJob(${JSON.stringify(JOB)}, { looks: { greenhouse: 1, workday: 3 }, auto_submit_ats: ["greenhouse"] })`);
  ctx = w.store.st.current.ctx;
  assert.deepEqual([ctx.totalBudget, ctx.autoSubmit], [3, true]);

  // Support mode: the queue doesn't run
  w = worker();
  w.store.mode = "support";
  await w.run(`setState({ running: true })`);
  await w.run(`tick()`);
  assert.ok(!w.calls.some((c) => c[0] === "create") && /Support mode/.test(w.store.st.activity));

  // links open where applying starts
  assert.equal(w.run(`applyUrl({ url: "https://x.icims.com/jobs/82077/data-developer/job" })`), "https://x.icims.com/jobs/82077/login");
  assert.equal(w.run(`applyUrl(${JSON.stringify(JOB)})`), JOB.url + "/apply/applyManually");
  // the dashboard (or Claude in Chrome through it) starts and stops the queue, and runs the rules-only fill on an open tab
  w = worker();
  const ext = (m) => new Promise((res) => w.listeners.external(m, {}, res));
  assert.deepEqual(await ext({ type: "start" }), { ok: true, running: true });
  assert.deepEqual(await ext({ type: "stop" }), { ok: true, running: false });
  w.run(`chrome.tabs.query = async () => [{ id: 1, url: "https://jobs.example.com/apply/42?src=x" }]; chrome.webNavigation = { getAllFrames: async () => [{ frameId: 0, url: "https://jobs.example.com/apply/42" }] }`);
  const filled = await ext({ type: "fill_tab", url: "https://jobs.example.com/apply/42" });
  assert.ok(filled.ok && w.calls.some((c) => c[0] === "send" && c[1] === 1 && c[2] === "support_fill") && w.calls.some((c) => c[0] === "send" && c[1] === 1 && c[2] === "support_upload"), JSON.stringify(filled));
  assert.deepEqual(await ext({ type: "fill_tab", url: "https://elsewhere.example.com/x" }), { error: "no open tab at that address" });

  // the dashboard's call notices the extension's files changed while the queue is off: it reloads first
  let reloaded = 0;
  w.run(`chrome.runtime.getManifest = () => ({ version: "0.6.0" })`);
  w.run(`chrome.runtime.reload = () => { globalThis.__reloads = (globalThis.__reloads || 0) + 1; }`);
  w.store.extLoaded = "old";
  assert.deepEqual(await ext({ type: "ping", v: "new" }), { reloading: true });
  await settle(); reloaded = w.run(`globalThis.__reloads || 0`);
  assert.equal(reloaded, 1, "an old copy reloads itself");
  w.store.extLoaded = "new";
  assert.deepEqual(await ext({ type: "ping", v: "new" }), { ok: true, version: "0.6.0" });
  assert.deepEqual(await ext({ type: "nope", v: "new" }), { unknown: "nope" }, "a step it doesn't know says so instead of answering nothing");
  // the account step answers within its time limit, and a page that moves on is "moved", not an error
  const JOBC = { id: "c1", company: "Acme", title: "Intern" };
  w.run(`chrome.tabs.sendMessage = () => new Promise(() => {})`);
  const slow = await ext({ type: "account_tab", url: "https://jobs.example.com/apply/42", job: JOBC, v: "new" });
  assert.ok(slow.working && /call coop.account again/.test(slow.note), JSON.stringify(slow));
  w.run(`chrome.tabs.sendMessage = async () => { throw new Error("The message port closed before a response was received.") }`);
  assert.ok((await ext({ type: "account_tab", url: "https://jobs.example.com/apply/42", job: JOBC, v: "new" })).moved);
  assert.ok(w.store.st.chatTabs[1].job.id === "c1", "the tab is one of the agent's own for its account messages");
  // WaterlooWorks signed you out: UW's single sign-on lets you back in, then the postings page is read
  const WWP = "https://waterlooworks.uwaterloo.ca/myAccount/co-op/direct/jobs.htm", SSO = "https://waterlooworks.uwaterloo.ca/waterloo.htm?action=login";
  w = worker({ ww_hours: 6 });
  await w.run(`scheduled()`);
  await settle();
  assert.ok(w.calls.some((c) => c[0] === "create" && c[1].url === WWP), "due: the scheduled run opens WaterlooWorks with the queue off");
  const wid = +Object.keys(w.tabs).find((k) => w.tabs[k].url === WWP);
  w.tabs[wid].url = "https://waterlooworks.uwaterloo.ca/notLoggedIn.htm";
  await w.listeners.updated(wid, { status: "complete" });
  assert.ok(w.calls.some((c) => c[0] === "update" && c[1] === wid && c[2].url === SSO), "signed out: goes through UW's sign-on");
  w.tabs[wid].url = "https://waterlooworks.uwaterloo.ca/myAccount/dashboard.htm";
  await w.listeners.updated(wid, { status: "complete" });
  assert.equal(w.tabs[wid].url, WWP, "back in: on to the postings page");
  await w.listeners.updated(wid, { status: "complete" });
  await settle();
  assert.ok(w.calls.some((c) => c[0] === "send" && c[1] === wid && c[2] === "ww_collect"), "the postings are read");
  await w.run(`scheduled()`);
  await settle();
  assert.equal(w.calls.filter((c) => c[0] === "create" && c[1].url === WWP).length, 1, "not due again for 6 hours");

  // UW wants your password: you're told once (never typed), and signing in yourself starts the read
  w = worker({ ww_hours: 6 });
  await w.run(`importWaterlooWorks()`);
  const wid2 = +Object.keys(w.tabs).find((k) => w.tabs[k].url === WWP);
  w.tabs[wid2].url = "https://waterlooworks.uwaterloo.ca/notLoggedIn.htm";
  await w.listeners.updated(wid2, { status: "complete" });
  w.tabs[wid2].url = "https://adfs.uwaterloo.ca/adfs/ls/";
  await w.listeners.updated(wid2, { status: "complete" });
  await settle();
  assert.ok(w.calls.some((c) => c[0] === "notify" && /sign in/i.test(c[1])), "told to sign in");
  assert.ok(!w.tabs[wid2] && !w.store.st.ww, "its tab is closed");
  assert.ok(!w.calls.some((c) => c[0] === "exec" && c[1] === wid2), "nothing is run on UW's sign-in page");
  await w.listeners.notification_click("ww-signin");
  await settle();
  const signin = w.store.st.wwSignin.tabId;
  w.tabs[signin] = { id: signin, url: "https://adfs.uwaterloo.ca/adfs/ls/", status: "complete" };
  await w.listeners.updated(signin, { status: "complete" });
  assert.ok(w.store.st.wwSignin, "still signing in");
  w.tabs[signin].url = "https://waterlooworks.uwaterloo.ca/myAccount/dashboard.htm";
  await w.listeners.updated(signin, { status: "complete" });
  await settle();
  assert.ok(!w.store.st.wwSignin && w.calls.filter((c) => c[0] === "create" && c[1].url === WWP).length === 2, "signed in: the read starts by itself");

  // Indeed and Glassdoor: results read in a background tab; a check that wants a click is left alone
  w = worker();
  w.run(`chrome.scripting.executeScript = async (o) => [{ result: o.func.name === "readIndeedPage"
    ? { rows: [{ key: "a", title: "Software Intern", company: "Acme", link: "/rc/clk?jk=a" }, { key: "b", title: "Data Intern", company: "Beta", indeedApply: true }] }
    : { rows: [], challenge: true } }]`);
  assert.deepEqual(await w.run(`importBoards()`), { ok: true });
  for (let i = 0; i < 50 && w.store.st.boards; i++) await settle();
  const imp = w.posts.filter(([p]) => p === "/api/boards/import");
  assert.deepEqual(imp.map(([, b]) => [b.board, b.region, b.postings.length]), [["indeed", "Canada", 2]], JSON.stringify(imp));
  assert.ok(w.calls.some((c) => c[0] === "notify" && /Glassdoor asked for a check/.test(c[1])), "told about Glassdoor's check");
  assert.ok(!w.calls.some((c) => c[0] === "exec" && /click/.test(String(c[2]))), "nothing is clicked");
  assert.deepEqual(await w.run(`importBoards({ auto: true })`), { ok: true, notDue: true }, "not again until job_boards.every_hours");

  console.log("ok: worker — WaterlooWorks on its own schedule, through UW's sign-on, asking you only when UW wants your password; Indeed and Glassdoor read in your Chrome, a check left to you");
  console.log("ok: worker — filled tabs are closed and saved, Open refills in your window, passwords only to the agent's own tab, Stop stops the page, Blended look budgets, Workday submit mode, Support runs no queue; an out-of-date copy reloads on the dashboard's call; the account step never hangs");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
