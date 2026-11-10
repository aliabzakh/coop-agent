const $ = (id) => document.getElementById(id);
const msg = (m) => new Promise((r) => chrome.runtime.sendMessage(m, r));
const esc = (s) => String(s || "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" })[c]);

async function refresh() {
  const c = await chrome.storage.local.get({ token: "", mode: "review", server: "http://127.0.0.1:8765" });
  if (document.activeElement !== $("token")) $("token").value = c.token;
  $("mode").value = c.mode;
  const st = await msg({ type: "state" });
  // What it's doing right now, with a countdown while it paces itself between jobs
  let now = !st.running ? "Stopped" : st.activity || "Running";
  if (st.running && !st.current && st.nextAt > Date.now()) now += ` · next job in ${Math.ceil((st.nextAt - Date.now()) / 1000)}s`;
  $("now").textContent = now;
  const parked = Object.values(st.parked || {});
  const ready = parked.filter((p) => p.kind === "ready").length, needs = parked.length - ready;
  let line = parked.length ? `Waiting for you in the agent window: <b>${ready}</b> ready to submit, <b>${needs}</b> need you` : "Nothing waiting for you";
  try {
    const r = await fetch(c.server + "/api/status", { headers: { "X-Agent-Token": c.token } });
    if (r.ok) { const s = await r.json(); line += `<br>Today ${s.today}/${s.cap} · this week ${s.week} · queued ${s.jobs.queued || 0}`; }
    else line += "<br>Server says: wrong token";
  } catch { line += "<br>Local server not running"; }
  if (st.last) line += `<br><span style="opacity:.8">Last: ${esc(st.last)}</span>`;
  $("st").innerHTML = line;
}
$("token").onchange = () => chrome.storage.local.set({ token: $("token").value.trim() }).then(refresh);
$("mode").onchange = () => chrome.storage.local.set({ mode: $("mode").value });
$("start").onclick = async () => { await msg({ type: "start" }); refresh(); };
$("stop").onclick = async () => { await msg({ type: "stop" }); refresh(); };
$("add").onclick = async () => {
  $("add").disabled = true; $("add").textContent = "Adding…";
  const r = await msg({ type: "add_active" });
  $("add").disabled = false; $("add").textContent = "Add this job";
  $("now").textContent = r?.error ? "Couldn't add: " + r.error : r?.already_applied ? `Already applied to ${r.job.company}` : `Added ${r.job.company}: it's next in the queue`;
};
$("letter").onclick = async () => {
  $("letter").disabled = true; $("letter").textContent = "Drafting…";
  const r = await msg({ type: "letter_active" });
  $("letter").disabled = false; $("letter").textContent = "Cover letter";
  $("now").textContent = r?.error ? "Couldn't draft: " + r.error : `Cover letter for ${r.company} is ready in the dashboard (Cover letters tab)`;
};
$("fill").onclick = async () => { await msg({ type: "fill_active" }); window.close(); };
$("win").onclick = async () => { const r = await msg({ type: "show_window" }); if (!r?.ok) $("now").textContent = "Nothing waiting yet"; };
$("dash").onclick = async () => { const c = await chrome.storage.local.get({ server: "http://127.0.0.1:8765" }); chrome.tabs.create({ url: c.server }); };
refresh();
setInterval(refresh, 1000);
