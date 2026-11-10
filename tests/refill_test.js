// The rules never flip a form back and forth: a second pass (a new question appeared, or a page
// reloaded) leaves filled fields alone and never uploads the résumé twice.  Run: node tests/refill_test.js
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom");
const ROOT = require("path").resolve(__dirname, "..");
const dom = new JSDOM(`<!doctype html><body><form>
 <div class="field"><label for="fn">First name</label><input id="fn"></div>
 <div class="field"><label for="cv">Resume</label><input id="cv" type="file"></div>
 <div class="field"><label id="sl" for="sch">School</label><input id="sch" role="combobox" class="select__input" aria-controls="lb" aria-labelledby="sl">
   <div class="select__single-value"></div><div id="lb" role="listbox"><div role="option">University of Waterloo</div><div role="option">Other</div></div></div>
</form></body>`, { runScripts: "outside-only", pretendToBeVisual: true });
const w = dom.window; w.__caNoLayout = true; w.CSS = { escape: (s) => s.replace(/([^\w-])/g, "\\$1") };
let uploads = 0, typed = 0;
const VAL = { "First name": "Ali", Resume: "__RESUME__", School: "University of Waterloo", "Are you a returning applicant?": "No" };
w.chrome = { runtime: { id: "x", onMessage: { addListener() {} }, sendMessage: (m, cb) => {
  if (m.type === "file") { uploads++; return cb({ b64: "JVBERg==" }); }
  if (m.type === "api" && m.path === "/api/plan") return cb({ plan: m.body.fields.filter((f) => VAL[f.label]).map((f) => ({ key: f.key, label: f.label,
    action: VAL[f.label] === "__RESUME__" ? "upload" : f.type === "text" ? "fill" : "select", value: VAL[f.label] })), asks: 0, upload_name: "R.pdf" });
  cb({});
} } };
w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
const d = w.document;
// the site shows what you picked in a separate element and clears the search box (react-select)
d.querySelectorAll("[role=option]").forEach((o) => o.addEventListener("click", () => { d.querySelector(".select__single-value").textContent = o.textContent; d.getElementById("sch").value = ""; }));
d.getElementById("sch").addEventListener("input", () => typed++);
// the site's file widget keeps the file in its own list and empties the input
d.getElementById("cv").addEventListener("change", (e) => { const n = e.target.files[0]?.name; e.target.closest(".field").insertAdjacentHTML("beforeend", `<span class="file-name">${n}</span>`); });
(async () => {
  const ctx = {};
  await w.__caTest.fillByRules({ id: "t" }, ctx);
  d.getElementById("fn").value = "Ali (edited by you)";
  d.querySelector("form").insertAdjacentHTML("beforeend", `<div class="field"><label for="ra">Are you a returning applicant?</label><select id="ra"><option></option><option>Yes</option><option>No</option></select></div>`);
  const typedBefore = typed;
  await w.__caTest.fillByRules({ id: "t" }, ctx);     // the new question appeared: rules run again
  assert.equal(uploads, 1, "résumé uploaded once");
  assert.equal(typed - typedBefore, 0, "school box not retyped");
  assert.equal(d.getElementById("fn").value, "Ali (edited by you)", "your edit kept");
  assert.equal(d.querySelector(".select__single-value").textContent, "University of Waterloo");
  assert.equal(d.getElementById("ra").value, "No", "the new question still gets filled");
  console.log("ok: second pass keeps filled fields, uploads once, fills only the new question");
})();
