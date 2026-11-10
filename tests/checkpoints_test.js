// Bot checks, sign-in walls and length limits.  Run: node tests/checkpoints_test.js  (needs: npm i jsdom)
const fs = require("fs"), assert = require("assert"), { JSDOM } = require("jsdom");
const ROOT = require("path").resolve(__dirname, "..");

function page(html) {
  const dom = new JSDOM(`<!doctype html><body>${html}</body>`, { runScripts: "outside-only", pretendToBeVisual: true });
  const w = dom.window;
  w.__caNoLayout = true;
  w.CSS = { escape: (s) => s.replace(/([^\w-])/g, "\\$1") };
  w.chrome = { runtime: { id: "x", sendMessage: (m, cb) => cb({}), onMessage: { addListener() {} } } };
  w.eval(fs.readFileSync(ROOT + "/extension/content.js", "utf8"));
  return Object.assign(w.__caTest, { w });
}
const HC = "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html";
const RC = "https://www.google.com/recaptcha/api2";

// iCIMS: invisible hCaptcha, only a "Protected by hCaptcha" badge. Not a wall (was: every iCIMS job stuck).
assert.equal(page(`<form><input name=email></form><iframe src="${HC}#frame=checkbox-invisible"></iframe><p>Protected by hCaptcha</p>`).visibleChallenge(), false);
assert.equal(page(`<iframe src="${RC}/anchor?k=1&size=invisible"></iframe>`).visibleChallenge(), false);
// a real checkbox still waits for you...
assert.equal(page(`<iframe src="${RC}/anchor?k=1&size=normal"></iframe><textarea name="g-recaptcha-response"></textarea>`).visibleChallenge(), true);
// ...until it's ticked (was: handing Rivian back re-parked it at once, forever)
const solved = page(`<iframe src="${RC}/anchor?k=1&size=normal"></iframe><textarea name="g-recaptcha-response">${"t".repeat(80)}</textarea>`);
assert.equal(solved.captchaSolved(), true);
assert.equal(solved.visibleChallenge(), false);
// a picture puzzle that popped up always needs a person
assert.equal(page(`<iframe src="${HC}#frame=challenge"></iframe><textarea name="h-captcha-response">${"t".repeat(80)}</textarea>`).visibleChallenge(), true);

// a robot checkbox by Submit on a filled form: keep going (the tab waits as Ready for you to tick it)
assert.equal(page(`<form><input name=a><input name=b><input name=c></form><iframe src="${RC}/anchor?k=1&size=normal"></iframe>`).captchaBoxOnForm(), true);
// ...but not a picture puzzle, and not a bot-check page with no form
assert.equal(page(`<form><input name=a><input name=b><input name=c></form><iframe src="${RC}/bframe?k=1"></iframe>`).captchaBoxOnForm(), false);
assert.equal(page(`<iframe src="${RC}/anchor?k=1&size=normal"></iframe><p>Please verify</p>`).captchaBoxOnForm(), false);

// cookie banners: the privacy-friendly button, whatever it's called
const src = fs.readFileSync(ROOT + "/extension/content.js", "utf8");
const rx = eval(src.match(/const COOKIE_REJECT = (\/.*\/i);/)[1]);
for (const label of ["Reject All", "Reject all Non-essential Cookies", "Necessary cookies only", "Decline optional cookies", "Reject all cookies"]) assert.ok(rx.test(label), label);
for (const label of ["Accept All Cookies", "Accept all", "Manage Preferences"]) assert.ok(!rx.test(label), label);

// sign-in walls
assert.equal(page(`<input type=email><input type=password><button>Sign In</button>`).signinWall(), true);
assert.equal(page(`<p>Apply with</p><button>Continue with email</button><button>Continue with phone</button>`).signinWall(), true);
assert.equal(page(`<input name=a><input name=b><input name=c><textarea></textarea><button>Next</button>`).signinWall(), false);

// "Must be 40 characters or fewer": cut at a word, never past the limit
const t = page(`<input id=r maxlength=40>`);
const v = t.fit({ maxLength: 40 }, "N/A - I found this role on a job board, not through a referral");
assert.ok(v.length <= 40 && !v.endsWith(" "), v);
assert.equal(t.fit({ maxLength: -1 }, "short"), "short");

// honeypots: never filled, never shown to Claude (Workday's "for robots only" box)
(async () => {
  const hp = page(`<label for=w>Enter website. This input is for robots only, do not enter if you're human.</label><input id=w data-automation-id=beecatcher>
    <label for=f>First name</label><input id=f><input name=hp_field><label for=e>Email</label><input id=e type=email>`);
  assert.deepEqual((await hp.collect()).map((f) => f.label), ["First name", "Email"]);
  assert.ok(!hp.snapshot().elements.some((e) => /robots/i.test(e.label)));
})();

// SmartRecruiters: a suggestion box and the Next button live inside a web component. The box is
// typed into without a blur (which closes its list), and Next is found (Claude spent 14 looks unable to press it).
(async () => {
  const sr = page(`<div id=host></div>`);
  const root = sr.w.document.getElementById("host").attachShadow({ mode: "open" });
  root.innerHTML = `<label for=pc>Postal code / zip code</label><input id=pc role=combobox aria-controls=sug><div id=sug></div><button>Next</button>`;
  const pc = root.getElementById("pc"), sug = root.getElementById("sug");
  pc.addEventListener("input", () => setTimeout(() => { sug.innerHTML = `<div role=option>N2L 3G3, Waterloo, ON, CAN</div>`; sug.firstChild.addEventListener("click", () => (pc.dataset.picked = sug.firstChild.textContent)); }, 30));
  pc.addEventListener("blur", () => (sug.innerHTML = ""));
  const f = (await sr.collect())[0];
  assert.equal(f.type, "combobox");
  assert.equal(await sr.apply({ key: f.key, action: "select", value: "N2L 3G3" }, { id: "t" }, "x.pdf"), true);
  assert.equal(pc.dataset.picked, "N2L 3G3, Waterloo, ON, CAN");
  assert.equal(sr.nextButton().textContent, "Next");
})();

// fields inside web components (SmartRecruiters) are found, with their labels
(async () => {
  const sr = page(`<div id=host></div>`);
  sr.w.document.getElementById("host").attachShadow({ mode: "open" }).innerHTML =
    `<label for=fn>First name</label><input id=fn><label for=em>Email</label><input id=em type=email>`;
  const labels = (await sr.collect()).map((f) => f.label);
  assert.deepEqual(labels, ["First name", "Email"]);
  console.log("ok: bot checks, sign-in walls, length limits, web-component forms");
})();
