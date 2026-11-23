// Reads WaterlooWorks "Employer-Student Direct" postings while you are signed in, the way you
// would: turn on "My Program", go through the result pages, and open each posting for the wanted
// work term to see how to apply (the employer's own link or email address).
// It only reads. It never applies, saves, shortlists or changes anything on WaterlooWorks.
// Injected by the extension's worker into its own WaterlooWorks tab; results go to the local agent.
(() => {
  if (window.__wwLoaded) return;
  window.__wwLoaded = true;

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const pause = (a, b) => sleep(a + Math.random() * (b - a));
  const text = (el) => (el?.innerText || el?.textContent || "").replace(/\s+/g, " ").trim();
  const until = async (fn, ms = 15000, step = 300) => {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(step)) { const v = fn(); if (v) return v; }
    return null;
  };
  const say = (t) => { try { chrome.runtime.sendMessage({ type: "ww_progress", text: t }); } catch (_) { /* run by hand: no worker */ } };

  const TERM = /(\d{4})\s*-\s*(Winter|Spring|Fall)/;
  const COLS = { Term: "term", ID: "id", "Job Title": "title", Organization: "organization", Division: "division", Openings: "openings", City: "city", Level: "level", "App Deadline": "deadline" };
  const table = () => document.querySelector("table");
  const rows = () => [...document.querySelectorAll("table tbody tr")];
  const toggle = () => [...document.querySelectorAll("button")].find((b) => /^My Program\b/i.test(text(b)));
  // Columns by their headings, so a table you rearranged still reads correctly.
  function columns() {
    const map = {};
    [...(table()?.tHead?.rows[0]?.cells || [])].forEach((th, i) => {
      const name = Object.keys(COLS).find((k) => (th.innerText || th.textContent || "").split("\n").map((x) => x.trim()).includes(k));
      if (name) map[COLS[name]] = i;
    });
    return map;
  }
  function readRow(tr, col) {
    const cell = (k) => (col[k] == null ? "" : text(tr.cells[col[k]]));
    return { id: cell("id"), term: (TERM.exec(cell("term")) || [""])[0], title: cell("title"), organization: cell("organization"), division: cell("division"),
      openings: cell("openings"), city: cell("city"), level: cell("level"), deadline: cell("deadline") };
  }

  // Open one posting and read its "Label: value" list (work term, location, description, and
  // "Application Delivery" / "If By Website, Go To").
  async function details(tr, id) {
    const link = tr.querySelector("a");
    if (!link) return null;
    link.click();
    const modal = await until(() => {
      const m = document.querySelector(".modal.is--visible");
      return m && m.querySelectorAll("span.label").length > 5 && (m.innerText || m.textContent || "").includes(id) ? m : null;
    }, 12000);
    if (!modal) return null;
    const fields = {};
    for (const label of modal.querySelectorAll("span.label")) {
      const key = text(label).replace(/:$/, "");
      const parts = [];
      for (let s = label.nextElementSibling; s; s = s.nextElementSibling) {
        const items = s.matches("li") ? [s] : [...s.querySelectorAll("li")];          // a list value (Level: Junior / Intermediate)
        parts.push(items.length ? items.map(text).join("\n") : (s.innerText || s.textContent || "").trim());
      }
      const value = parts.filter(Boolean).join("\n").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim();
      if (key && value && !(key in fields)) fields[key] = value.slice(0, 6000);
    }
    [...modal.querySelectorAll("button")].find((b) => text(b) === "close")?.click();
    await until(() => !document.querySelector(".modal.is--visible"), 6000, 150);
    return fields;
  }

  // opts: { terms: ["2027 - Spring"], known: [posting ids already imported], title: "regex for titles wanted whatever the term", max }
  async function collect(opts = {}) {
    const terms = opts.terms || [], known = new Set((opts.known || []).map(String)), max = opts.max || 80;
    const byTitle = opts.title ? new RegExp(opts.title, "i") : null;
    if (!/waterlooworks\.uwaterloo\.ca$/i.test(location.hostname) || document.querySelector("input[type=password]")) return { error: "signin" };
    const tg = await until(toggle, 15000);
    if (!tg) return { error: "signin" };                    // the jobs page didn't come up: not signed in (or the page changed)
    if (/toggle_off/.test(text(tg))) tg.click();
    // WaterlooWorks remembers Card Mode (cards with no ID or Term): switch the results back to the table
    const tableMode = () => [...document.querySelectorAll("button")].find((b) => /^table mode$/i.test(b.getAttribute("aria-label") || ""));
    if (!table() && (await until(() => table() || tableMode(), 15000)) && !table()) { tableMode()?.click(); await until(table, 8000); }
    if (!(await until(() => rows().length, 15000))) {       // filter already on from last time, but no search was run: flip it
      toggle()?.click(); await sleep(1200); toggle()?.click();
      if (!(await until(() => rows().length, 15000))) return { postings: [], seen: 0, note: "no postings listed for your program" };
    }
    await sleep(800);
    const first = document.querySelector(".pagination a[aria-label='Go to first page']");
    if (first && !/disabled/.test(first.className)) { const was = text(rows()[0]); first.click(); await until(() => text(rows()[0]) !== was, 8000); }

    const out = [];
    let seen = 0, opened = 0;
    for (let page = 1; page <= 20; page++) {
      const col = columns();
      if (col.id == null || col.term == null) return { error: "the postings table doesn't have the ID and Term columns showing" };
      const n = rows().length;
      for (let i = 0; i < n; i++) {
        const tr = rows()[i];                               // looked up again each time: the table redraws after a posting closes
        if (!tr) break;
        const p = readRow(tr, col);
        seen++;
        if (!p.id || !(terms.includes(p.term) || (byTitle && byTitle.test(p.title)))) continue;
        if (!known.has(p.id) && opened < max) {
          say(`WaterlooWorks: reading ${p.organization} — ${p.title}`);
          p.fields = await details(tr, p.id);
          opened++;
          await pause(700, 1500);                           // a person's pace
        }
        out.push(p);
      }
      const next = document.querySelector(".pagination a[aria-label='Go to next page']");
      if (!next || /disabled/.test(next.className)) break;
      const was = text(rows()[0]);
      next.click();
      if (!(await until(() => rows().length && text(rows()[0]) !== was, 15000))) break;
      await sleep(600);
    }
    return { postings: out, seen, opened };
  }

  window.__wwCollect = collect;
  try {
    chrome.runtime.onMessage.addListener((msg, _s, reply) => {
      if (msg.type !== "ww_collect") return;
      reply({ started: true });                             // the answer is sent as its own message: reading takes a minute or two
      collect(msg.opts).catch((e) => ({ error: String(e.message || e) })).then((result) => chrome.runtime.sendMessage({ type: "ww_result", result }));
    });
  } catch (_) { /* run by hand in the page */ }
})();
