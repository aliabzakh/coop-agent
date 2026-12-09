const $ = (id) => document.getElementById(id);
const msg = (m) => new Promise((r) => chrome.runtime.sendMessage(m, r));
const esc = (s) => String(s || "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);

async function refresh() {
  const c = await chrome.storage.local.get({ token: "", mode: "blended", away: 0, server: "http://127.0.0.1:8765" });
  if (document.activeElement !== $("token")) $("token").value = c.token;
  const mode = ["support", "no_workday", "workday_submit"].includes(c.mode) ? c.mode : "blended";      // the old Review / Auto are Blended now
  $("mode").value = mode;
  $("modeHint").textContent = mode === "support"
    ? "The queue is off. Open any job: the Co-op Support button at the top right fills the easy fields; the dashboard's Support page has everything else."
    : mode === "workday_submit"
    ? "Runs the queue and submits every job itself, Workday included: once the rules have filled every Workday page, it presses Submit on the review page. Anything the rules couldn't finish still waits for you."
    : mode === "no_workday"
    ? "Runs the queue on Greenhouse, Lever and Ashby only, and submits each itself. Workday jobs are never opened: no accounts, nothing left for you to press. Switch back to Blended to fill them."
    : "Runs the queue: submits Greenhouse, Lever and Ashby itself; fills Workday up to Submit for you. Claude only writes cover letters and records what the rules couldn't do.";
  $("start").disabled = mode === "support";
  if (document.activeElement !== $("away")) $("away").value = String(c.away || 0);
  const st = await msg({ type: "state" });
  // What it's doing right now, with a countdown while it paces itself between jobs
  let now = !st.running ? "Stopped" : st.activity || "Running";
  if (st.running && !st.current && st.nextAt > Date.now()) now += ` · next job in ${Math.ceil((st.nextAt - Date.now()) / 1000)}s`;
  $("now").textContent = now;
  const parked = Object.values(st.parked || {});
  const ready = parked.filter((p) => p.kind === "ready").length, needs = parked.length - ready;
  let line = parked.length ? `Open tabs: <b>${ready}</b> ready to submit, <b>${needs}</b> need you` : "";
  try {
    const r = await fetch(c.server + "/api/status", { headers: { "X-Agent-Token": c.token } });
    if (r.ok) { const s = await r.json(); const w = (s.jobs.ready || 0) + (s.jobs.needs_you || 0);
      line += `${line ? "<br>" : ""}${w ? `<b>${s.jobs.ready || 0}</b> ready for you, <b>${s.jobs.needs_you || 0}</b> need you (Dashboard)` : "Nothing waiting for you"}<br>Today: agent ${s.today}/${s.cap}, you ${s.you_today || 0} · this week ${s.week} · queued ${s.jobs.queued || 0}`; }
    else line += "<br>Server says: wrong token";
  } catch { line += "<br>Local server not running"; }
  if (st.last) line += `<br><span style="opacity:.8">Last: ${esc(st.last)}</span>`;
  $("st").innerHTML = line;
}
$("token").onchange = () => chrome.storage.local.set({ token: $("token").value.trim() }).then(refresh);
$("mode").onchange = () => chrome.storage.local.set({ mode: $("mode").value });
$("away").onchange = () => chrome.storage.local.set({ away: +$("away").value });
$("start").onclick = async () => { await msg({ type: "start" }); refresh(); };
$("stop").onclick = async () => { await msg({ type: "stop" }); refresh(); };
$("add").onclick = async () => {
  $("add").disabled = true; $("add").textContent = "Adding…";
  const r = await msg({ type: "add_active" });
  $("add").disabled = false; $("add").textContent = "Add this job";
  $("now").textContent = r?.error ? "Couldn't add: " + r.error : r?.already_applied ? `Already applied to ${r.job.company}` : r.blended ? `Added ${r.job.company}: it's next in the queue` : `Added ${r.job.company}. Blended doesn't apply on ${r.job.ats}: it's on the dashboard's Support page`;
};
$("ww").onclick = async () => {
  const r = await msg({ type: "ww_import" });
  $("now").textContent = r?.ok ? (r.already ? "Already reading WaterlooWorks…" : "Reading WaterlooWorks in the agent's window (a minute or two)") : "WaterlooWorks: " + (r?.error || "couldn't start");
};
$("boards").onclick = async () => {
  const r = await msg({ type: "boards_import" });
  $("now").textContent = r?.ok ? (r.already ? "Already reading Indeed and Glassdoor…" : "Reading Indeed and Glassdoor in the agent's window (a few minutes)") : "Indeed / Glassdoor: " + (r?.error || "couldn't start");
};
$("letter").onclick = async () => {
  $("letter").disabled = true; $("letter").textContent = "Drafting…";
  const r = await msg({ type: "letter_active" });
  $("letter").disabled = false; $("letter").textContent = "Cover letter";
  $("now").textContent = r?.error ? "Couldn't draft: " + r.error : `Cover letter for ${r.company} is ready in the dashboard (Cover letters tab)`;
};
$("fill").onclick = async () => {
  $("fill").disabled = true; $("fill").textContent = "Filling…";
  const r = await msg({ type: "fill_active" });
  $("fill").disabled = false; $("fill").textContent = "Fill this page";
  $("now").textContent = r?.ok ? r.msg : "Couldn't fill: " + (r?.error || "no answer from the page");
};
$("win").onclick = async () => { const r = await msg({ type: "show_window" }); if (!r?.ok) $("now").textContent = "No agent window open. Filled forms wait in the Dashboard."; };
$("dash").onclick = async () => { const c = await chrome.storage.local.get({ server: "http://127.0.0.1:8765" }); chrome.tabs.create({ url: c.server }); };
refresh();
setInterval(refresh, 1000);
