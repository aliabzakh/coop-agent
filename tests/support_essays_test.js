// The Support panel's essays: "Ask Claude" gathers every essay box on the page into one message for your
// Claude project, and Claude's "=== 1 ===" reply goes back into those boxes.  Run: node tests/support_essays_test.js
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom");
const ROOT = require("path").resolve(__dirname, "..");

const dom = new JSDOM(`<!doctype html><title>Intern at Acme</title><body><form>
  <div class="field"><label for="why">Why do you want to work here? (150 words max)</label><textarea id="why"></textarea></div>
  <div class="field"><div class="label">Tell us about a project you're proud of</div><textarea id="proj"></textarea></div>
  <div class="field"><label for="st">Please list the state you reside in</label><textarea id="st"></textarea></div>
  <div class="field"><label for="cl">Cover letter</label><textarea id="cl"></textarea></div>
</form></body>`, { runScripts: "outside-only", pretendToBeVisual: true, url: "https://boards.greenhouse.io/acme/jobs/1" });
const w = dom.window; w.__caNoLayout = true;
w.chrome = { runtime: { sendMessage: (m, cb) => cb({ show: false }) }, storage: { onChanged: { addListener() {} }, local: { get: async () => ({}) } } };
w.eval(fs.readFileSync(ROOT + "/extension/support.js", "utf8"));
const S = w.__caSupportEssays, d = w.document;

assert.deepEqual(S.essayBoxes().map((x) => x.el.id), ["why", "proj"], "a state or a cover letter isn't an essay");
const msg = S.claudePrompt();
assert.ok(/these 2 written questions/.test(msg) && /1\. Why do you want to work here\? \(150 words max\)/.test(msg) && /=== 1 ===/.test(msg), msg);
const n = S.fillReply("=== 1 ===\nBecause of the robots.\n=== 2 ===\nSightline.\n");
assert.equal(n, 2);
assert.equal(d.getElementById("why").value, "Because of the robots.");
assert.equal(d.getElementById("proj").value, "Sightline.");
assert.equal(d.getElementById("st").value, "", "boxes it wasn't asked about stay empty");
console.log("ok: Support essays — one message for every essay box, the reply goes back into those boxes, short-fact boxes left alone");

// After "Fill easy fields": only the boxes it left for you (orange) go to Claude, without the page's text,
// and the reply goes back into them (a text box, a list, a set of choices).
{
  const dom3 = new JSDOM(`<!doctype html><title>Intern at Acme</title><body><p>A very long posting about Acme's robots.</p><form>
    <label for="why">Why do you want to work here?</label><textarea id="why" style="outline: 2px solid #e0a040"></textarea>
    <label for="proj">Tell us about a project</label><textarea id="proj"></textarea>
    <label for="src">How did you hear about us?</label><select id="src" style="outline: 2px solid #e0a040"><option>Select...</option><option>Job board</option><option>Friend</option></select>
    <fieldset><legend>Willing to relocate?</legend><input type="radio" name="r" id="ry" style="outline: 2px solid #e0a040"><label for="ry">Yes</label><input type="radio" name="r" id="rn"><label for="rn">No</label></fieldset>
    <label for="fn">First name</label><input id="fn" value="Alex" style="outline: 2px solid #e0a040">
  </form></body>`, { runScripts: "outside-only", pretendToBeVisual: true, url: "https://boards.greenhouse.io/acme/jobs/2" });
  const w3 = dom3.window; w3.__caNoLayout = true;
  w3.chrome = { runtime: { sendMessage: (m, cb) => cb({ show: false }) }, storage: { onChanged: { addListener() {} }, local: { get: async () => ({}) } } };
  w3.eval(fs.readFileSync(ROOT + "/extension/support.js", "utf8"));
  const S3 = w3.__caSupportEssays, d3 = w3.document;
  assert.deepEqual(S3.orangeBoxes().map((x) => x.label), ["Why do you want to work here?", "How did you hear about us?", "Willing to relocate?"], "answered boxes and plain ones are left out");
  const m3 = S3.claudePrompt();
  assert.ok(/3 questions left for me/.test(m3) && /options: Job board; Friend/.test(m3) && /options: Yes; No/.test(m3), m3);
  assert.ok(!/very long posting/.test(m3) && !/Tell us about a project/.test(m3), "no page text, no other boxes");
  assert.equal(S3.fillReply("=== 1 ===\nThe robots.\n=== 2 ===\nJob board\n=== 3 ===\nYes\n"), 3);
  assert.equal(d3.getElementById("why").value, "The robots.");
  assert.equal(d3.getElementById("src").selectedOptions[0].textContent, "Job board");
  assert.ok(d3.getElementById("ry").checked);
  // a form in another site's frame: the fill's own list stands in (questions only)
  const dom4 = new JSDOM(`<!doctype html><title>Careers</title><body><p>Posting text</p></body>`, { runScripts: "outside-only", url: "https://acme.com/careers/1" });
  const w4 = dom4.window; w4.__caNoLayout = true;
  w4.chrome = w3.chrome;
  w4.eval(fs.readFileSync(ROOT + "/extension/support.js", "utf8"));
  w4.__caSupportEssays.setFill({ ok: true, left: 1, todo: [{ label: "Are you 18?", type: "radio", options: ["Yes", "No"] }, { label: "Resume", type: "file" }] });
  const m4 = w4.__caSupportEssays.claudePrompt();
  assert.ok(/1 question left for me:\n\n1\. Are you 18\? \(options: Yes; No\)/.test(m4) && !/Posting text/.test(m4), m4);
  console.log("ok: Support after a fill — only the orange boxes go to Claude (no page text), the reply fills a text box, a list and a choice");
}

// You press Submit on a job you're doing yourself: what you typed goes to the agent (no password, no
// contact basics), and the thank-you page that replaces the form marks it applied.
(async () => {
  const dom2 = new JSDOM(`<!doctype html><body><form id="f">
    <label for="fn">First name</label><input id="fn" value="Alex">
    <label for="pw">Password</label><input id="pw" type="password" value="hunter2">
    <label for="why">Why us?</label><textarea id="why">Because robots.</textarea>
    <label for="src">How did you hear about us?</label><select id="src"><option>Choose</option><option selected>Job board</option></select>
    <fieldset><legend>Willing to travel?</legend><input type="radio" name="t" id="ty" checked><label for="ty">Yes</label><input type="radio" name="t" id="tn"><label for="tn">No</label></fieldset>
    <button type="submit" id="go">Submit application</button></form></body>`, { runScripts: "outside-only", url: "https://jobs.example.com/acme/1" });
  const w2 = dom2.window, sent = [];
  w2.__caNoLayout = true;
  w2.chrome = { runtime: { sendMessage: (m, cb) => { sent.push(m); cb(m.type === "support_hello" ? { show: true, variant: "regular" } : {}); } },
                storage: { onChanged: { addListener() {} }, local: { get: async () => ({}) } } };
  w2.eval(fs.readFileSync(ROOT + "/extension/support.js", "utf8"));
  await new Promise((r) => setTimeout(r, 20));
  const T = w2.__caSupportSubmit;
  const got = Object.fromEntries(T.typed().map((f) => [f.label, f.value]));
  assert.deepEqual(got, { "Why us?": "Because robots.", "How did you hear about us?": "Job board", "Willing to travel?": "Yes" }, JSON.stringify(got));
  w2.document.getElementById("f").dispatchEvent(new w2.Event("submit", { bubbles: true, cancelable: true }));
  const sub = sent.find((m) => m.type === "support_submitted");
  assert.ok(sub && sub.fields.length === 3 && !JSON.stringify(sub).includes("hunter2"), "what you typed is sent, never the password");
  assert.ok(!T.confirmedHere(), "the form is still there: not a confirmation");
  w2.document.body.innerHTML = "<h1>Thank you for applying!</h1><p>We've received your application.</p>";
  assert.ok(T.confirmedHere(), "the thank-you that replaces the form is");
  console.log("ok: Support submit — what you typed is kept (no password or contact basics), the thank-you page marks it applied");
  process.exit(0);
})();
