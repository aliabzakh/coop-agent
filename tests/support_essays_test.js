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
