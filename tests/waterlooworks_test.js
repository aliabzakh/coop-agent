// The WaterlooWorks reader against a copy of the real postings page (structure captured from the
// live site): the "My Program" toggle, the results table with its Term column, two result
// pages, and the posting overlay with "Application Delivery".   Run: node tests/waterlooworks_test.js
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom");
const ROOT = require("path").resolve(__dirname, "..");

const POSTINGS = [
  ["2027 - Winter", "496140", "Technical Consulting Intern", "Capco", "Toronto", "Junior, Intermediate, Senior", "Nov 13, 2026 11:59 PM", "website", "https://capco.example/jobs/1"],
  ["2027 - Spring", "495603", "AI Development Student", "J.D. Irving Limited", "Saint John", "Intermediate, Senior", "Nov 22, 2026 11:59 PM", "website", "https://jdi.example/apply?job=42&src=uw"],
  ["2027 - Fall", "495000", "Software Developer (Summer 2027 start)", "Acme", "Waterloo", "Junior", "Nov 20, 2026 11:59 PM", "email", "jobs@acme.example"],
  ["2027 - Spring", "495498", "Developer, RBC Amplify 2027", "RBC Financial Group", "Toronto", "Junior, Intermediate, Senior", "Nov 15, 2026 11:59 PM", "website", "https://rbc.example/amplify"],
  ["2027 - Spring", "494001", "Embedded Co-op", "Known Co", "Ottawa", "Junior", "Dec 1, 2026 11:59 PM", "website", "https://known.example/1"],
];
function page(signedIn = true, cards = false) {
  const dom = new JSDOM(`<!doctype html><body>${signedIn ? `<button id="tg">My Program <i>toggle_off</i></button><div id="results"></div>` : `<input type="password">`}</body>`,
    { runScripts: "outside-only", pretendToBeVisual: true, url: "https://waterlooworks.uwaterloo.ca/myAccount/co-op/direct/jobs.htm" });
  const w = dom.window, d = w.document;
  const real = w.setTimeout.bind(w);
  w.setTimeout = (fn, ms, ...a) => real(fn, Math.min(ms || 0, 2), ...a);
  const sent = [], opened = [];
  w.chrome = { runtime: { sendMessage: (m) => sent.push(m), onMessage: { addListener: (fn) => (w.__listener = fn) } } };
  let pageNo = 1;
  const draw = () => {
    const slice = POSTINGS.slice((pageNo - 1) * 3, pageNo * 3);
    d.getElementById("results").innerHTML = `<table><thead><tr><th>Select All\nTerm</th><th>ID\nkeyboard_arrow_down</th><th>Job Title\nswap_vert</th><th>Organization\nswap_vert</th><th>Division\nswap_vert</th><th>Openings\nswap_vert</th><th>City\nswap_vert</th><th>Level\nswap_vert</th><th>App Deadline\nswap_vert</th></tr></thead><tbody>${
      slice.map((p) => `<tr><th><input type="checkbox"><button>print</button><span class="overflow--ellipsis">${p[0]}</span></th><td>${p[1]}</td><td><a href="javascript:void(0)" data-id="${p[1]}">${p[2]}</a></td><td>${p[3]}</td><td>Divisional Office</td><td>1</td><td>${p[4]}</td><td>${p[5]}</td><td>${p[6]}</td></tr>`).join("")
    }</tbody></table><div class="pagination"><a class="pagination__link ${pageNo === 1 ? "disabled" : ""}" aria-label="Go to first page">fast_rewind</a><a class="pagination__link ${pageNo * 3 >= POSTINGS.length ? "disabled" : ""}" aria-label="Go to next page">keyboard_arrow_right</a></div>`;
  };
  if (signedIn) {
    let cardMode = cards;
    const show = () => (cardMode ? (d.getElementById("results").innerHTML = `<ul class="doc-viewer__card-list"><li><div class="doc-viewer__card">AI Development Student</div></li></ul><button aria-label="Table Mode">table_view</button>`) : draw());
    d.getElementById("tg").addEventListener("click", () => { d.getElementById("tg").innerHTML = "My Program <i>toggle_on</i>"; pageNo = 1; show(); });
    d.addEventListener("click", (ev) => { if (ev.target.closest && ev.target.closest("button[aria-label='Table Mode']")) { cardMode = false; draw(); } });
    d.addEventListener("click", (ev) => {
      const a = ev.target.closest && ev.target.closest("a");
      if (!a) return;
      if (a.getAttribute("aria-label") === "Go to next page" && !/disabled/.test(a.className)) { pageNo++; return draw(); }
      if (a.getAttribute("aria-label") === "Go to first page") { pageNo = 1; return draw(); }
      const p = POSTINGS.find((x) => x[1] === a.dataset.id);
      if (!p) return;
      opened.push(p[1]);
      const kv = (k, v) => `<div class="tag__key-value-list"><span class="label">${k}:</span><p>${v}</p></div>`;
      d.body.insertAdjacentHTML("beforeend", `<div class="modal is--visible"><div class="modal__inner"><h2>${p[1]} ${p[2]}</h2>
        ${kv("Work Term", p[0])}${kv("Job Type", "Co-op Main")}${kv("Job Title", p[2])}<div class="tag__key-value-list"><span class="label">Level:</span><p></p><ul><li>Junior</li><li>Intermediate</li></ul></div>
        ${kv("Job - City", p[4])}${kv("Job - Province/State", "Ontario")}${kv("Job - Country", "Canada")}${kv("Work Term Duration", "4 month work term")}
        ${kv("Job Summary", "Build things.\n\nWith a team.")}${kv("Required Skills", "Python")}
        <div><span class="label">Application Deadline</span><p>${p[6]}</p></div>${kv("Application Delivery", "Apply direct by " + p[7])}${kv(p[7] === "email" ? "If By Email, Send To" : "If By Website, Go To", p[8])}
        <button>print</button><button>close</button></div></div>`);
      d.querySelector(".modal.is--visible button:last-child").addEventListener("click", () => d.querySelector(".modal.is--visible").remove());
    });
  }
  w.eval(fs.readFileSync(ROOT + "/extension/waterlooworks.js", "utf8"));
  return { w, d, sent, opened };
}

(async () => {
  const p = page();
  const r = JSON.parse(JSON.stringify(await p.w.__wwCollect({ terms: ["2027 - Spring"], title: "(summer|spring)\\s*(2027)", known: ["494001"] })));
  assert.equal(r.seen, 5);                                                   // both result pages were read
  assert.deepEqual(r.postings.map((x) => x.id), ["495603", "495000", "495498", "494001"]);   // the Spring term, plus a title that says Summer 2027
  assert.deepEqual(p.opened, ["495603", "495000", "495498"]);               // not the Winter one, and not the one already imported
  const jdi = r.postings[0];
  assert.deepEqual([jdi.term, jdi.organization, jdi.city, jdi.level, jdi.deadline], ["2027 - Spring", "J.D. Irving Limited", "Saint John", "Intermediate, Senior", "Nov 22, 2026 11:59 PM"]);
  assert.equal(jdi.fields["Application Delivery"], "Apply direct by website");
  assert.equal(jdi.fields["If By Website, Go To"], "https://jdi.example/apply?job=42&src=uw");
  assert.equal(jdi.fields["Level"], "Junior\nIntermediate");                 // a value that is a list, not a paragraph
  assert.match(jdi.fields["Job Summary"], /Build things\.\nWith a team\./);
  assert.equal(r.postings[1].fields["If By Email, Send To"], "jobs@acme.example");
  assert.ok(!r.postings[3].fields && !p.d.querySelector(".modal.is--visible"));
  // WaterlooWorks left in Card Mode (no ID or Term): the reader switches to the table first
  const c = page(true, true);
  const rc = await c.w.__wwCollect({ terms: ["2027 - Spring"], known: ["494001"] });
  assert.equal(rc.seen, 5);
  assert.deepEqual(rc.postings.map((x) => x.id), ["495603", "495498", "494001"]);
  // not signed in: says so instead of guessing
  assert.deepEqual(await page(false).w.__wwCollect({ terms: ["2027 - Spring"] }), { error: "signin" });
  // asked by the worker: answers at once, then sends the result as its own message
  const q = page();
  let reply = null;
  q.w.__listener({ type: "ww_collect", opts: { terms: ["2027 - Spring"] } }, {}, (x) => (reply = x));
  assert.deepEqual(reply, { started: true });
  for (let i = 0; i < 400 && !q.sent.some((m) => m.type === "ww_result"); i++) await new Promise((res) => setTimeout(res, 10));
  assert.equal(q.sent.find((m) => m.type === "ww_result").result.postings.length, 3);
  assert.ok(q.sent.some((m) => m.type === "ww_progress" && /RBC/.test(m.text)));
  console.log("ok: WaterlooWorks reader — My Program on, both pages, wanted term only, application link or email, known postings skipped");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
