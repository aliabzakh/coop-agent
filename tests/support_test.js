// Support mode's on-page button, and Stop.  Run: node tests/support_test.js
//  - "Fill easy fields" is one pass of the rules: the plan is asked for as a Support fill, Claude is
//    never called, and Next / Submit are never pressed.
//  - "Upload résumé here" sends the variant you picked (2031) into the résumé slot.
//  - Stop halts a fill between two fields.
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom");
const ROOT = require("path").resolve(__dirname, "..");

function page() {
  const dom = new JSDOM(`<!doctype html><body><form>
   <div class="field"><label for="fn">First name</label><input id="fn" required></div>
   <div class="field"><label for="ln">Last name</label><input id="ln" required></div>
   <div class="field"><label for="em">Email</label><input id="em" type="email" required></div>
   <div class="field"><label for="why">Why do you want to work here?</label><textarea id="why" required></textarea></div>
   <div class="field"><label for="cv">Resume/CV</label><input id="cv" type="file"></div>
   <button type="button" id="next">Next</button><button type="submit" id="sub">Submit application</button>
  </form></body>`, { runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window; w.__caNoLayout = true; w.CSS = { escape: (s) => s.replace(/([^\w-])/g, "\\$1") };
  // jsdom has no DataTransfer, and its file inputs only take a real FileList
  w.DataTransfer = class { constructor() { this.list = []; this.items = { add: (f) => this.list.push(f) }; } get files() { return this.list; } };
  Object.defineProperty(w.HTMLInputElement.prototype, "files", { get() { return this._files || []; }, set(v) { this._files = v; }, configurable: true });
  const log = { paths: [], bodies: [], files: [], clicks: [] };
  let listener = null;
  const VAL = { "First name": "Alex", "Last name": "Example", Email: "me@example.com" };
  w.chrome = { runtime: { id: "x", onMessage: { addListener: (fn) => (listener = fn) }, sendMessage: (m, cb) => {
    if (m.type === "api") { log.paths.push(m.path); if (m.body) log.bodies.push(m.body); }
    if (m.type === "file") { log.files.push(m.kind); return cb({ b64: "JVBERg==" }); }
    if (m.type === "park") log.parked = m;
    if (m.type === "api" && m.path === "/api/plan") {
      return cb({ job_id: "known-job", upload_name: "R.pdf", asks: 0, plan: m.body.fields.map((f) => VAL[f.label]
        ? { key: f.key, label: f.label, action: "fill", value: VAL[f.label], source: "profile" }
        : { key: f.key, label: f.label, action: "ask", source: "needs you" }) });
    }
    cb({});
  } } };
  w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
  for (const id of ["next", "sub"]) w.document.getElementById(id).addEventListener("click", () => log.clicks.push(id));
  const ask = (msg) => new Promise((res) => { if (listener(msg, {}, res) !== true) res(undefined); });
  return { w, d: w.document, log, ask };
}

(async () => {
  let { d, log, ask } = page();
  const r = await ask({ type: "support_fill", job: { id: "m-1", url: "https://x" }, variant: "2031" });
  assert.ok(r.ok, JSON.stringify(r));
  assert.equal(d.getElementById("fn").value, "Alex");
  assert.equal(d.getElementById("em").value, "me@example.com");
  assert.equal(d.getElementById("why").value, "", "an open question is left for you");
  assert.equal(r.filled, 3);
  // what's still open, for Claude in Chrome (the résumé slot is the upload's, so it isn't listed)
  assert.deepEqual(r.todo.map((x) => x.label), ["Why do you want to work here?"], JSON.stringify(r.todo));
  const body = log.bodies.find((b) => b.fields);
  assert.ok(body.support === true && body.variant === "2031", "the plan is asked for as a Support fill");
  assert.ok(!log.paths.includes("/api/navigate"), "Claude is never called");
  assert.deepEqual(log.clicks, [], "never presses Next or Submit");

  const up = await ask({ type: "support_upload", job: { id: "m-1" }, variant: "2031", name: "R.pdf" });
  assert.ok(up.ok, JSON.stringify(up));
  assert.deepEqual(log.files, ["resume_2031"], "the 2031 résumé goes in the résumé slot");

  // Blended: when only your questions are left ("Why do you want to work here?"), no Claude look is spent
  ({ d, log, ask } = page());
  d.defaultView.__caTest.run({ id: "j9", company: "Acme", title: "Intern" }, "blended", { budget: 1, totalBudget: 1 });
  for (let i = 0; i < 2000 && !log.parked; i++) await new Promise((r) => setTimeout(r, 5));
  assert.ok(log.parked && log.parked.kind === "needs_you" && /question\(s\) waiting/.test(log.parked.note), JSON.stringify(log.parked && log.parked.note));
  assert.ok(!log.paths.includes("/api/navigate"), "no look for questions that are yours");
  assert.deepEqual(log.clicks, []);

  // Stop: the fill stops between two fields
  ({ d, log, ask } = page());
  const w = d.defaultView;
  const realSend = w.chrome.runtime.sendMessage;
  w.chrome.runtime.sendMessage = (m, cb) => realSend(m, (res) => { if (m.path === "/api/plan") setTimeout(() => w.__caHalt(), 0); cb(res); });
  await ask({ type: "support_fill", job: { id: "m-2" }, variant: "regular" });
  const filled = ["fn", "ln", "em"].filter((id) => d.getElementById(id).value).length;
  assert.ok(filled < 3, `stopped part-way (filled ${filled} of 3)`);
  assert.match(d.getElementById("__ca_status")?.textContent || "Stopped", /Stopped|Filled|Co-op/);
  console.log("ok: support — fills the easy fields by rules only (no Claude, no Next/Submit), uploads the 2031 résumé, Stop halts mid-fill; no Claude look when only your questions are left");
  await pagesTest();
  await accountTests();
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });

// Claude in Chrome from your project: the extension's account step on a tab, through the dashboard.
async function accountTests() {
  let { ask, log } = page();
  const none = await ask({ type: "account_step", job: { id: "j1", company: "Acme" }, ctx: {} });
  assert.ok(none.done && /no sign-in/.test(none.note), JSON.stringify(none));
  // a create-account page on a site the agent may not make accounts on: it's yours, and nothing is typed
  const dom = new JSDOM(`<!doctype html><body><h2>Create an account</h2><form><label for="e">Email</label><input id="e" type="email">
    <label for="p1">Password</label><input id="p1" type="password"><label for="p2">Confirm password</label><input id="p2" type="password">
    <button type="submit">Create account</button></form></body>`, { runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window; w.__caNoLayout = true; w.CSS = { escape: (s) => s };
  let listener = null; const sent = [];
  w.chrome = { runtime: { id: "x", onMessage: { addListener: (fn) => (listener = fn) }, sendMessage: (m, cb) => {
    sent.push(m.type);
    if (m.type === "account") return cb({ allowed: false, reason: "not a known hiring system" });
    cb({});
  } } };
  w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
  const r = await new Promise((res) => listener({ type: "account_step", job: { id: "j2", company: "Acme" }, ctx: {} }, {}, res));
  assert.ok(r.needs_you && /not a known hiring system/.test(r.needs_you), JSON.stringify(r));
  assert.equal(w.document.getElementById("p1").value, "", "no password typed");
  assert.ok(sent.includes("account"));
  // two calls at once (the dashboard asks again while the first is still waiting): one step runs, both get its answer
  const peeks = sent.filter((t) => t === "account").length;
  const [r1, r2] = await Promise.all([1, 2].map(() => new Promise((res) => listener({ type: "account_step", job: { id: "j2", company: "Acme" }, ctx: {} }, {}, res))));
  assert.deepEqual(r1, r2);
  assert.equal(sent.filter((t) => t === "account").length - peeks, 1, "one account step, not two");
  console.log("ok: support — the account step runs for your project's Claude in Chrome (a page without one says so; a site it may not use is left to you; two calls at once run one step)");
}

// A multi-page form: a page the rules fill completely goes on by itself (Next, never Submit); the fill
// stops on the first page that leaves something for you.
async function pagesTest() {
  const dom = new JSDOM(`<!doctype html><body><form id="f">
   <div class="field"><label for="fn">First name</label><input id="fn" required></div>
   <div class="field"><label for="ln">Last name</label><input id="ln" required></div>
   <button type="button" id="next">Next</button></form></body>`, { runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window; w.__caNoLayout = true; w.CSS = { escape: (s) => s.replace(/([^\w-])/g, "\\$1") };
  const d = w.document, sent = [], clicks = [];
  const VAL = { "First name": "Alex", "Last name": "Example", Email: "me@example.com", Phone: "555" };
  let listener = null;
  w.chrome = { runtime: { id: "x", onMessage: { addListener: (fn) => (listener = fn) }, sendMessage: (m, cb) => {
    sent.push(m.type);
    if (m.type === "api" && m.path === "/api/plan") return cb({ job_id: "k", upload_name: "R.pdf", asks: 0, plan: m.body.fields.map((f) => VAL[f.label]
      ? { key: f.key, label: f.label, action: "fill", value: VAL[f.label], source: "profile" } : { key: f.key, label: f.label, action: "ask", source: "needs you" }) });
    cb({});
  } } };
  // page 2 is all yours to fill too; page 3 has a question for you and ends in Submit
  const pages = [`<div class="field"><label for="em">Email</label><input id="em" required></div><div class="field"><label for="ph">Phone</label><input id="ph" required></div><button type="button" id="next">Continue</button>`,
    `<div class="field"><label for="why">Why us?</label><textarea id="why" required></textarea></div><button type="submit" id="sub">Submit application</button>`];
  d.addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; clicks.push(b.id); if (b.id === "next") d.getElementById("f").innerHTML = pages.shift(); }, true);
  w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
  const r = await new Promise((res) => listener({ type: "support_fill", job: { id: "m-3", url: "https://x" }, variant: "regular" }, {}, res));
  assert.ok(r.ok, JSON.stringify(r));
  assert.equal(r.pages, 3, JSON.stringify(r));
  assert.equal(r.filled, 4);
  assert.equal(r.left, 1, "the question on the last page is yours");
  assert.deepEqual(clicks, ["next", "next"], "Next twice, never Submit");
  assert.ok(sent.filter((t) => t === "support_advancing").length === 2, "the worker hears of each Next (pages that load a new document)");
  assert.match(r.msg, /over 3 pages/);
  console.log("ok: support — a page filled completely goes on to the next by itself; stops at the page that needs you, never Submit");
}
