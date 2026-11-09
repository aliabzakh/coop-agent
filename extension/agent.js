// The pinned status tab in the agent's working window.
const $ = (id) => document.getElementById(id);
async function draw() {
  const { st } = await chrome.storage.session.get({ st: {} });
  let now = !st.running ? "Stopped. Press Start in the extension popup." : st.activity || "Running";
  if (st.running && !st.current && st.nextAt > Date.now()) now += ` · next job in ${Math.ceil((st.nextAt - Date.now()) / 1000)}s`;
  $("now").textContent = now;
  $("dot").className = "dot" + (st.running ? " on" : "");
  const n = Object.keys(st.parked || {}).length;
  $("wait").textContent = n ? `${n} form${n > 1 ? "s" : ""} waiting for you in the other window.` : "";
  document.title = (st.running ? "● " : "") + "Co-op Agent";
}
draw();
setInterval(draw, 1000);
