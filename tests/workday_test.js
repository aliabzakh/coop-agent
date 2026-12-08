// The filler against a copy of a real Workday form's structure (captured from a live site):
// dropdown buttons, search boxes with nested categories and pills, a honeypot, "Add" sections
// for jobs and schools, split date boxes, six steps with Next, and the Create Account dialog.
// Nothing here calls Claude: the whole form is done by rules.   Run: node tests/workday_test.js
process.env.COOP_AGENT_EXAMPLE = "1";   // the example profile, never your own
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom"), { execFileSync } = require("child_process");
const ROOT = require("path").resolve(__dirname, "..");
const PY = fs.existsSync(ROOT + "/.venv/bin/python") ? ROOT + "/.venv/bin/python" : "python3";
const TMP = require("os").tmpdir() + "/ca_wd_fields.json";

function plan(fields) {           // the real rules, without Claude or your saved answers
  fs.writeFileSync(TMP, JSON.stringify(fields));
  return JSON.parse(execFileSync(PY, ["-c", `
import json, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from agent import db, llm
llm.available = lambda: False
db.bank_get = lambda label: None
db.job_answer_get = lambda job_id, label: None
from agent import learn
learn.get = lambda job, label: None
from agent.answers import build_plan
print(json.dumps(build_plan(json.load(open(${JSON.stringify(TMP)})), {"id": "t", "title": "AI Intern", "company": "Acme", "locations": ["Chicago, IL"]})))`]).toString());
}

function page(html) {
  const dom = new JSDOM(`<!doctype html><body>${html}</body>`, { runScripts: "outside-only", pretendToBeVisual: true, url: "https://acme.wd5.myworkdayjobs.com/en-US/careers/job/Chicago-IL/AI-Intern_JR1/apply/applyManually" });
  const w = dom.window, d = w.document;
  w.__caNoLayout = true;
  w.CSS = { escape: (s) => s.replace(/([^\w-])/g, "\\$1") };
  const realTimeout = w.setTimeout.bind(w);
  w.setTimeout = (fn, ms, ...a) => realTimeout(fn, Math.min(ms || 0, 3), ...a);      // the waits are real on a site; here they'd only slow the test
  const log = { messages: [], navigate: 0, accounts: [], parked: null, uploads: 0 };
  w.chrome = { runtime: { id: "x", onMessage: { addListener() {} }, sendMessage: (m, cb) => {
    log.messages.push(m);
    if (m.type === "api" && m.path === "/api/plan") return cb({ plan: plan(m.body.fields), asks: 0, upload_name: "Alex_Example_Resume.pdf" });
    if (m.type === "api" && m.path === "/api/prep") return cb({ work: 4, edu: 1 });
    if (m.type === "api" && m.path === "/api/navigate") { log.navigate++; return cb({ status: "needs_you", progress: "", reason: "test: Claude was asked", actions: [], asks: [] }); }
    if (m.type === "file") { log.uploads++; return cb({ b64: "JVBERg==" }); }
    if (m.type === "account") { log.accounts.push(m); return cb(w.__account ? w.__account(m) : { error: "no account mock" }); }
    if (m.type === "park") { log.parked = m; }
    cb({});
  } } };
  w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
  return { w, d, t: w.__caTest, log };
}

// ---------------------------------------------------------------- the fake site's widgets
function wire(w) {
  const d = w.document;
  const el = (html) => { const x = d.createElement("div"); x.innerHTML = html; return x.firstElementChild; };
  d.addEventListener("click", (ev) => {                       // dropdown buttons
    const b = ev.target.closest && ev.target.closest("button[aria-haspopup=listbox]");
    if (!b) return;
    if (b.getAttribute("aria-expanded") === "true") { d.getElementById(b.getAttribute("aria-controls"))?.remove(); b.removeAttribute("aria-expanded"); return; }
    const ul = el(`<ul role="listbox" id="pop-${b.id}"></ul>`);
    for (const t of ["Select One", ...b.dataset.opts.split("|")]) {
      const li = el(`<li role="option"><div>${t}</div></li>`);
      li.addEventListener("click", () => { b.textContent = t; ul.remove(); b.removeAttribute("aria-expanded"); });
      ul.append(li);
    }
    ul.addEventListener("keydown", (e) => { if (e.key === "Escape") { ul.remove(); b.removeAttribute("aria-expanded"); } });
    d.body.append(ul); b.setAttribute("aria-expanded", "true"); b.setAttribute("aria-controls", ul.id);
  });
  w.__prompt = (input, tree) => {                             // a search box: tree = {category: [leaves]} or [leaves]
    const box = input.closest("[data-automation-id=multiSelectContainer]");
    const flat = Array.isArray(tree) ? tree : Object.values(tree).flat();
    const close = () => d.querySelector("[data-automation-id=activeListContainer]")?.remove();
    const pill = (t) => { box.querySelector("[data-automation-id=selectedItemList]").append(el(`<li data-automation-id="menuItem" role="presentation"><div data-automation-id="selectedItem" role="option">${t}</div></li>`)); close(); };
    const render = (rows) => {
      close();
      const list = el(`<div data-automation-id="activeListContainer" role="listbox"></div>`);
      for (const [t, leaf] of rows) {
        const row = el(`<div role="option" data-automation-id="menuItem"><div data-automation-id="promptLeafNode"><div data-automation-id="promptOption">${t}</div>${leaf ? '<input type="radio">' : "<svg></svg>"}</div></div>`);
        row.querySelector("[data-automation-id=promptOption]").addEventListener("click", (e) => { e.stopPropagation(); leaf ? pill(t) : render(tree[t].map((x) => [x, true])); });
        list.append(row);                                     // a click on the row itself does nothing, as on the real site
      }
      d.body.append(list);
    };
    const top = () => render(Array.isArray(tree) ? tree.slice(0, 8).map((x) => [x, true]) : Object.keys(tree).map((x) => [x, false]));
    input.addEventListener("click", top);
    input.addEventListener("keypress", (e) => {
      if (e.key !== "Enter" || !input.value) return;
      const hits = flat.filter((x) => x.toLowerCase().includes(input.value.toLowerCase()));
      if (hits.length === 1) { pill(hits[0]); input.value = ""; } else if (hits.length) render(hits.map((x) => [x, true]));
    });
    input.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  };
}
const field = (id, label, inner, req = true) => `<div data-automation-id="formField-${id}"><label for="${id}"><span>${label}${req ? "<abbr>*</abbr>" : ""}</span></label>${inner}</div>`;
const textIn = (id, label, req = true) => field(id, label, `<input id="${id}" type="text"${req ? ' aria-required="true"' : ""}>`, req);
const listbox = (id, label, opts, val = "Select One") => field(id, label, `<button id="${id}" type="button" aria-haspopup="listbox" aria-label="${label} ${val} Required" data-opts="${opts}">${val}</button><input type="text" style="visibility:hidden">`);
const prompt = (id, label, pills = "") => field(id, label, `<div data-automation-id="multiSelectContainer"><div data-automation-id="multiselectInputContainer"><input id="${id}" data-uxi-widget-type="selectinput" placeholder="Search" aria-required="true">
  <ul data-automation-id="selectedItemList" role="listbox">${pills ? `<li data-automation-id="menuItem" role="presentation"><div data-automation-id="selectedItem" role="option">${pills}</div></li>` : ""}</ul></div></div>`);
const footer = (label = "Next") => `<div data-automation-id="pageFooter"><button data-automation-id="pageFooterNextButton" type="submit">${label}</button></div>`;
const step = (n, name) => `<ol data-automation-id="progressBar"><li data-automation-id="progressBarActiveStep">current step ${n} of 3 ${name}</li></ol>`;

const PAGE1 = step(1, "My Information") + `<div data-automation-id="applyFlowMyInfoPage">
  ${prompt("source--source", "How Did You Hear About Us?")}
  <div data-automation-id="formField-candidateIsPreviousWorker"><fieldset><legend><label id="radio-label1"><span>Have you previously worked for any Acme Company?<abbr>*</abbr></span></label></legend>
    <div id="previousWorker--candidateIsPreviousWorker" aria-required="true" aria-labelledby="radio-label1"><input id="hpuvn" type="radio" name="candidateIsPreviousWorker" value="true"><label for="hpuvn">Yes</label>
    <input id="hpuvo" type="radio" name="candidateIsPreviousWorker" value="false"><label for="hpuvo">No</label></div></fieldset></div>
  ${listbox("country--country", "Country", "Canada|United States of America", "Canada")}
  <h4>Legal Name</h4>${textIn("name--legalName--firstName", "First Name")}${textIn("name--legalName--lastName", "Last Name")}
  <div data-automation-id="formField-preferredCheck"><label for="name--preferredCheck">I have a preferred name</label><input id="name--preferredCheck" type="checkbox"></div>
  <h4>Address</h4>${textIn("address--addressLine1", "Address Line 1")}${textIn("address--addressLine2", "Address Line 2", false)}${textIn("address--city", "City")}
  ${listbox("address--countryRegion", "Province or Territory", "Alberta|British Columbia|Ontario|Quebec")}${textIn("address--postalCode", "Postal Code")}
  <h4>Email Address</h4>${textIn("emailAddress--emailAddress", "Email")}
  <h4>Phone</h4>${listbox("phoneNumber--phoneType", "Phone Device Type", "Landline|Personal Mobile|Work Mobile")}
  ${prompt("phoneNumber--countryPhoneCode", "Country Phone Code", "Canada (+1)")}${textIn("phoneNumber--phoneNumber", "Phone Number")}${textIn("phoneNumber--extension", "Phone Extension", false)}
  <label for="bee">Enter website. This input is for robots only, do not enter if you're human.</label><input id="bee" data-automation-id="beecatcher">
</div>` + footer();

// Like Workday: "MM" / "YYYY" is a display <div>; the input under it is hidden until clicked.
const seg = (id, part, shown) => `<div data-automation-id="dateSection${part}"><input id="${id}-dateSection${part}-input" data-automation-id="dateSection${part}-input" aria-label="${part}" aria-required="true" aria-hidden="true" tabindex="-1"><div data-automation-id="dateSection${part}-display" aria-hidden="true">${shown}</div></div>`;
const dates = (id, label) => `<div data-automation-id="formField-${id}"><fieldset><legend><label>${label}<abbr>*</abbr></label></legend><div data-automation-id="dateInputWrapper">
  ${seg(id, "Month", "MM")}${seg(id, "Year", "YYYY")}</div></fieldset></div>`;
const job = (n) => `<div role="group" aria-labelledby="we-${n}"><div><div><h4 id="we-${n}">Work Experience ${n}</h4></div></div>${textIn(`workExperience-${n}--jobTitle`, "Job Title")}${textIn(`workExperience-${n}--companyName`, "Company")}
  ${textIn(`workExperience-${n}--location`, "Location", false)}<div data-automation-id="formField-currentlyWorkHere"><label for="workExperience-${n}--currentlyWorkHere">I currently work here</label><input id="workExperience-${n}--currentlyWorkHere" type="checkbox"></div>
  ${dates(`workExperience-${n}--startDate`, "From")}${dates(`workExperience-${n}--endDate`, "To")}
  ${field(`workExperience-${n}--roleDescription`, "Role Description", `<textarea id="workExperience-${n}--roleDescription"></textarea>`, false)}</div>`;
const school = (n) => `<div data-automation-id="education-${n}"><h4>Education ${n}</h4>${prompt(`education-${n}--schoolName`, "School or University")}
  ${listbox(`education-${n}--degree`, "Degree", "Associate's Degree|Bachelor's Degree|Master's Degree")}${prompt(`education-${n}--fieldOfStudy`, "Field of Study")}
  <div data-automation-id="formField-lastYearAttended"><label>To (Actual or Expected)</label><div data-automation-id="dateInputWrapper">${seg(`education-${n}--lastYearAttended`, "Year", "YYYY")}</div></div></div>`;
const PAGE2 = step(2, "My Experience") + `<div data-automation-id="applyFlowMyExpPage">
  <div data-automation-id="workExperienceSection"><h3>Work Experience</h3><div id="jobs"></div><button data-automation-id="add-button" id="addJob" type="button">Add</button></div>
  <div data-automation-id="educationSection"><h3>Education</h3><div id="schools"></div><button data-automation-id="add-button" id="addSchool" type="button">Add</button></div>
  <div data-automation-id="resumeSection"><h3>Resume/CV</h3><div data-automation-id="formField-resume"><input type="file" id="cv" data-automation-id="file-upload-input-ref"><span>Select files</span></div></div>
</div>` + footer();
const PAGE3 = step(3, "Review") + `<div data-automation-id="applyFlowReviewPage"><h2>Review</h2><p>Alex Example</p></div>` + footer("Submit");

(async () => {
  // ---- 1. the whole application, by rules alone
  const { w, d, t, log } = page(`<div id="app">${PAGE1}</div>`);
  wire(w);
  const app = d.getElementById("app");
  const seen = {};
  const val = (id) => d.getElementById(id).value;
  const pills = (id) => t.promptPills(d.getElementById(id));
  const setup = () => {
    const src = d.getElementById("source--source");
    if (src) { w.__prompt(src, { "Career Websites": ["Acme Careers"], "Job Boards": ["Indeed", "LinkedIn", "Handshake"], "Other": ["Other"] }); w.__prompt(d.getElementById("phoneNumber--countryPhoneCode"), ["Canada (+1)", "United States of America (+1)"]); }
    const jobs = d.getElementById("jobs");
    if (jobs) {
      d.getElementById("addJob").onclick = () => { jobs.insertAdjacentHTML("beforeend", job(jobs.children.length + 1)); d.getElementById("addJob").textContent = "Add Another"; };
      // like Workday: ticking "I currently work here" removes the job's "To" date
      jobs.addEventListener("change", (ev) => { const m = /^workExperience-(\d+)--currentlyWorkHere$/.exec(ev.target.id || "");
        if (m && ev.target.checked) d.querySelector(`[data-automation-id="formField-workExperience-${m[1]}--endDate"]`)?.remove(); });
      d.getElementById("addSchool").onclick = () => { const s = d.getElementById("schools"); s.insertAdjacentHTML("beforeend", school(s.children.length + 1));
        w.__prompt(d.getElementById("education-1--schoolName"), ["University of Waterloo", "University of Toronto", "Wilfrid Laurier University"]);
        w.__prompt(d.getElementById("education-1--fieldOfStudy"), ["Computer Software Engineering", "Software Engineering", "Computer Science"]); };
      const cv = d.getElementById("cv");
      Object.defineProperty(cv, "files", { configurable: true, writable: true, value: [] });         // jsdom can't attach files
      cv.addEventListener("change", () => cv.parentElement.insertAdjacentHTML("beforeend", `<span>${cv.files[0]?.name || "Alex_Example_Resume.pdf"}</span>`));
    }
  };
  w.DataTransfer = class { constructor() { const f = []; this.items = { add: (x) => f.push(x) }; this.files = f; } };
  d.addEventListener("click", (ev) => {                       // Next: the site checks the page, then shows the next one
    const b = ev.target.closest && ev.target.closest("[data-automation-id=pageFooterNextButton]");
    if (!b || b.textContent === "Submit") { if (b) seen.submitted = true; return; }
    if (d.getElementById("source--source")) {
      seen.page1 = { first: val("name--legalName--firstName"), last: val("name--legalName--lastName"), street: val("address--addressLine1"), city: val("address--city"),
        region: d.getElementById("address--countryRegion").textContent, postal: val("address--postalCode"), email: val("emailAddress--emailAddress"),
        phoneType: d.getElementById("phoneNumber--phoneType").textContent, phone: val("phoneNumber--phoneNumber"), ext: val("phoneNumber--extension"), bee: val("bee"),
        worked: d.getElementById("hpuvo").checked, source: pills("source--source"), code: pills("phoneNumber--countryPhoneCode"), country: d.getElementById("country--country").textContent };
      if (!seen.page1.source.length || !seen.page1.first) { app.insertAdjacentHTML("afterbegin", `<p data-automation-id="inputAlert">Error: The field How Did You Hear About Us? is required and must have a value.</p>`); return; }
      app.innerHTML = PAGE2; setup();
    } else if (d.getElementById("jobs")) {
      seen.page2 = { jobs: d.getElementById("jobs").children.length, schools: d.getElementById("schools").children.length,
        title1: val("workExperience-1--jobTitle"), co2: val("workExperience-2--companyName"), loc1: val("workExperience-1--location"),
        from1: val("workExperience-1--startDate-dateSectionMonth-input") + "/" + val("workExperience-1--startDate-dateSectionYear-input"),
        to3: val("workExperience-3--endDate-dateSectionMonth-input") + "/" + val("workExperience-3--endDate-dateSectionYear-input"),
        title4: val("workExperience-4--jobTitle"), co4: val("workExperience-4--companyName"),
        to4: val("workExperience-4--endDate-dateSectionMonth-input") + "/" + val("workExperience-4--endDate-dateSectionYear-input"),
        from2: val("workExperience-2--startDate-dateSectionMonth-input") + "/" + val("workExperience-2--startDate-dateSectionYear-input"),
        desc1: val("workExperience-1--roleDescription"), school: pills("education-1--schoolName"), degree: d.getElementById("education-1--degree").textContent,
        major: pills("education-1--fieldOfStudy"), gradYear: val("education-1--lastYearAttended-dateSectionYear-input"), cv: /Resume\.pdf/.test(d.getElementById("cv").parentElement.textContent) };
      app.innerHTML = PAGE3;
    }
  });
  setup();
  t.run({ id: "t", company: "Acme", title: "AI Intern" }, "review", {});
  for (let i = 0; i < 4000 && !log.parked; i++) await new Promise((r) => setTimeout(r, 5));
  assert.ok(log.parked, "the run should end with the tab waiting for you");
  for (const k of Object.keys(seen)) seen[k] = JSON.parse(JSON.stringify(seen[k]));      // values made inside the page: compare as plain data
  assert.deepEqual(seen.page1, { first: "Alex", last: "Example", street: seen.page1.street, city: "Waterloo", region: "Ontario", postal: seen.page1.postal, email: seen.page1.email,
    phoneType: "Personal Mobile", phone: "825-555-0142", ext: "", bee: "", worked: true, source: ["Other"], code: ["Canada (+1)"], country: "Canada" });
  assert.ok(seen.page1.street && seen.page1.postal && /@gmail\.com$/.test(seen.page1.email));
  assert.deepEqual({ ...seen.page2, desc1: /pipeline/.test(seen.page2.desc1) }, { jobs: 4, schools: 1, title1: "Intern - Data and Reporting", co2: "Voltaic Racing",
    loc1: "Halifax, NS", from1: "07/2025", to3: "02/2026", title4: "Grader and Classroom Assistant", co4: "Mathnasium Riverside", to4: "08/2026", from2: "09/2026", desc1: true, school: ["University of Waterloo"], degree: "Bachelor's Degree", major: ["Software Engineering"], gradYear: "2030", cv: true });
  assert.equal(log.parked.kind, "ready");
  assert.equal(log.navigate, 0, "no Claude look was needed");
  assert.equal(log.uploads, 1);
  // what each page held was reported before leaving it: Claude's or your values are marked as not the rules' own
  const told = log.messages.filter((m) => m.type === "api" && m.path === "/api/learn").flatMap((m) => m.body.fields);
  const src = told.find((f) => f.label === "How Did You Hear About Us?");
  assert.ok(src && src.value === "Other" && src.same === false, "the pick that differs from the rule's first choice is reported");
  assert.ok(told.find((f) => f.label === "First Name").same === true && !told.some((f) => /password/i.test(f.label)));
  assert.ok(!seen.submitted, "Submit is never pressed");
  console.log("ok: Workday form filled across 3 steps by rules alone (0 Claude looks), left at Submit");

  // "Blended + Workday submit": on the review page after the rules walked the steps, Submit is pressed
  const rv = page(`<div id="app">${PAGE3}</div>`);
  let pressedSubmit = false;
  rv.d.addEventListener("click", (ev) => { const b = ev.target.closest && ev.target.closest("[data-automation-id=pageFooterNextButton]");
    if (b && b.textContent === "Submit") { pressedSubmit = true; rv.d.body.innerHTML = "<h2>Application Submitted</h2><p>Your application has been submitted.</p>"; } });
  rv.t.run({ id: "t", company: "Acme", title: "AI Intern" }, "blended", { autoSubmit: true, auto: 3 });
  let doneMsg = null;
  for (let i = 0; i < 4000 && !doneMsg; i++) { await new Promise((r) => setTimeout(r, 5)); doneMsg = rv.log.messages.find((m) => m.type === "done"); }
  assert.ok(pressedSubmit && doneMsg && doneMsg.status === "applied", "Workday's Submit pressed and the confirmation logged: " + JSON.stringify(doneMsg));
  console.log("ok: Workday submit mode presses Submit on the review page and logs the confirmation");

  // a Country dropdown preset to the employer's country is set to yours (once); your own pick is then left alone
  const us = page(`<div id="app">${listbox("country--country", "Country", "Canada|United States of America", "United States of America")}${textIn("address--city", "City")}</div>`);
  wire(us.w);
  const cctx = {};
  await us.t.fillByRules({ id: "t" }, cctx);
  assert.equal(us.d.getElementById("country--country").textContent, "Canada");
  us.d.getElementById("country--country").textContent = "United States of America";      // you changed it back yourself
  await us.t.fillByRules({ id: "t" }, cctx);
  assert.equal(us.d.getElementById("country--country").textContent, "United States of America");

  // ---- 2. accounts
  const DIALOG = (create) => `<div data-automation-id="popUpDialog" role="dialog"><div data-automation-id="signInContent"><h3 id="authViewTitle">${create ? "Create Account" : "Sign In"}</h3>
    <form data-automation-id="signInFormo">${field("input-8", "Email Address", `<input data-automation-id="email" id="input-8" type="text" autocomplete="email">`)}
    ${field("input-9", "Password", `<input data-automation-id="password" id="input-9" type="password" autocomplete="${create ? "new-password" : "current-password"}">`)}
    ${create ? field("input-10", "Verify New Password", `<input data-automation-id="verifyPassword" id="input-10" type="password" autocomplete="new-password">`) : ""}
    ${create ? `<input type="checkbox" id="agree" data-automation-id="createAccountCheckbox"><label for="agree">Yes, I have read and consent to the terms and conditions.</label><label for="bee">Enter website. This input is for robots only, do not enter if you're human.</label><input id="bee" data-automation-id="beecatcher">` : ""}
    <div data-automation-id="noCaptchaWrapper"><div data-automation-id="click_filter" role="button" aria-label="${create ? "Create Account" : "Submit"}" tabindex="0"></div>
    <button data-automation-id="${create ? "createAccountSubmitButton" : "signInSubmitButton"}" type="submit" aria-hidden="true">${create ? "Create Account" : "Sign In"}</button></div></form>
    <button data-automation-id="${create ? "signInLink" : "createAccountLink"}">${create ? "Sign In" : "Create Account"}</button></div></div>`;
  const SECRET = "Zx9!testOnlyPw#42q";
  const acct = async (html, state, onSubmit) => {
    const p = page(html);
    p.w.__account = (m) => m.action === "peek" ? { allowed: true, state } : m.action === "get" ? { email: "me@gmail.com", password: SECRET, new: !state } : { ok: true };
    const got = {};
    p.d.querySelector("[data-automation-id=click_filter]")?.addEventListener("click", () => {
      Object.assign(got, { email: p.d.querySelector("[data-automation-id=email]").value, pw: [...p.d.querySelectorAll("input[type=password]")].map((x) => x.value), agree: p.d.getElementById("agree")?.checked, bee: p.d.getElementById("bee")?.value });
      onSubmit(p.d);
    });
    const ctx = {};
    const r = await p.t.accountStep({ id: "t" }, ctx);
    return { r, got, ctx, p };
  };
  const made = await acct(DIALOG(true), null, (d) => d.querySelector("[data-automation-id=popUpDialog]").remove());
  assert.equal(made.r, "moved");
  assert.deepEqual(JSON.parse(JSON.stringify(made.got)), { email: "me@gmail.com", pw: [SECRET, SECRET], agree: true, bee: "" });
  assert.ok(made.p.log.accounts.some((m) => m.action === "mark" && m.state === "active") && made.ctx.acct.created);
  const everything = JSON.stringify(made.p.log.messages) + JSON.stringify(made.ctx) + JSON.stringify(made.p.t.snapshot());
  assert.ok(!everything.includes(SECRET), "the password must not appear in any message, saved state or anything Claude sees");
  // a known account: the Create form is switched to Sign In first, then signed in
  const sw = await acct(DIALOG(true), "active", () => {});
  assert.equal(sw.r, "moved"); assert.deepEqual(sw.got, {});                    // it pressed "Sign In" (the link), typed nothing
  const si = await acct(DIALOG(false), "active", (d) => d.querySelector("[data-automation-id=popUpDialog]").remove());
  assert.deepEqual([si.r, si.got.email, [...si.got.pw]], ["moved", "me@gmail.com", [SECRET]]);
  // "this email already has an account": try the saved password next, never loop on Create
  const dup = await acct(DIALOG(true), null, (d) => d.querySelector("form").insertAdjacentHTML("beforeend", `<div role="alert">An account with this email already exists.</div>`));
  assert.ok(dup.r === "moved" && dup.ctx.acct.exists && dup.ctx.acct.creates === 1);
  // a wrong saved password stops at once (no lockouts) and says so
  const bad = await acct(DIALOG(false), "active", (d) => d.querySelector("form").insertAdjacentHTML("beforeend", `<div role="alert">Invalid email or password.</div>`));
  assert.ok(/couldn't sign in/.test(bad.r.needs_you));
  // a site the server won't allow (a sign-in provider, or accounts switched off): yours
  const no = page(DIALOG(false));
  no.w.__account = () => ({ allowed: false, reason: "this is a sign-in provider" });
  assert.ok(/sign-in provider/.test((await no.t.accountStep({ id: "t" }, {})).needs_you));
  // Workday's chooser: "Sign in with email", never the Google / Apple / LinkedIn buttons
  const ch = page(`<div role="dialog"><h2>Sign In</h2><button data-automation-id="GoogleSignInButton">Sign in with Google</button><button data-automation-id="SignInWithEmailButton">Sign in with email</button></div>`);
  ch.w.__account = () => ({ allowed: true, state: null });
  let clicked = "";
  ch.d.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => (clicked = b.textContent)));
  assert.equal(await ch.t.accountStep({ id: "t" }, {}), "moved"); assert.equal(clicked, "Sign in with email");
  // a password box inside the application form itself: filled, but nothing is pressed (that would send the form)
  const inl = page(`<form><input name=first><input name=last><input name=city><input name=phone><input name=school><input type=email name=email>
    <input type=password id=p1><input type=password id=p2><button type=submit id=go>Submit Application</button></form>`);
  inl.w.__account = (m) => m.action === "peek" ? { allowed: true, state: null } : { email: "me@gmail.com", password: SECRET };
  let pressed = false;
  inl.d.getElementById("go").addEventListener("click", () => (pressed = true));
  assert.equal(await inl.t.accountStep({ id: "t" }, {}), null);
  assert.ok(inl.d.getElementById("p1").value === SECRET && inl.d.getElementById("p2").value === SECRET && !pressed);
  // Workday's full-page Create Account (Micron): no dialog, header buttons around it. A create that
  // changes nothing, with a password from an earlier visit, tries signing in once; the reason is kept.
  const FULL = (create) => `<header><button data-automation-id="utilityMenuButton" aria-haspopup="listbox">English</button><button data-automation-id="utilityButtonSignIn">Sign In</button></header>
    <main><div data-automation-id="applyFlowPage"><button data-automation-id="backToJobPosting" type="button">Back to Job Posting</button>${DIALOG(create).replace('<div data-automation-id="popUpDialog" role="dialog">', "<div>")}</div></main>`;
  const silent = page(FULL(true));
  silent.w.__account = (m) => m.action === "peek" ? { allowed: true, state: "new" } : m.action === "get" ? { email: "me@gmail.com", password: SECRET } : { ok: true };
  let switched = 0;
  silent.d.querySelector("[data-automation-id=signInLink]").addEventListener("click", () => switched++);
  const sctx = {};
  assert.equal(await silent.t.accountStep({ id: "t" }, sctx), "moved");                  // pressed Create Account: nothing happened
  assert.ok(sctx.acct.creates === 1 && /nothing changed/.test(sctx.acct.last));
  assert.equal(await silent.t.accountStep({ id: "t" }, sctx), "moved");                  // the account may exist already: sign in next
  assert.ok(sctx.acct.exists && !switched);
  assert.equal(await silent.t.accountStep({ id: "t" }, sctx), "moved");
  assert.equal(switched, 1, "goes to the Sign In form instead of creating again");
  const fresh = page(FULL(true));
  fresh.w.__account = (m) => m.action === "peek" ? { allowed: true, state: m.n ? "new" : null } : m.action === "get" ? { email: "me@gmail.com", password: SECRET } : { ok: true };
  let peeks = 0; const peek0 = fresh.w.__account; fresh.w.__account = (m) => peek0({ ...m, n: m.action === "peek" ? peeks++ : 0 });
  fresh.d.querySelector("[data-automation-id=click_filter]").addEventListener("click", () => fresh.d.querySelector("form").insertAdjacentHTML("beforeend", `<div data-automation-id="errorMessage">Password must contain a special character.</div>`));
  const fctx = {};
  await fresh.t.accountStep({ id: "t" }, fctx);
  const stuck = await fresh.t.accountStep({ id: "t" }, fctx);
  assert.ok(/couldn't create the account: .*special character/.test(stuck.needs_you), "a new account that fails says what the site said: " + JSON.stringify(stuck));
  // Workday's page for a posting that was taken down: closed, no Claude look
  assert.ok(page(`<header><button>Sign In</button></header><main><h2>The page you are looking for doesn't exist.</h2><button>Search for Jobs</button></main>`).t.postingClosed());

  // an emailed code box is recognised; "Postal Code" is not
  assert.equal(page(`<label for=c>Enter the verification code we emailed you</label><input id=c>`).t.codeBoxes().length, 1);
  assert.equal(page(`<label for=p>Postal Code</label><input id=p><label for=q>Country Phone Code</label><input id=q>`).t.codeBoxes().length, 0);
  console.log("ok: accounts — create, sign in, already-exists, wrong password, blocked sites, chooser, full-page form, silent create -> sign in, removed posting; password never leaves the page");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
