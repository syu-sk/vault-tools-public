// Study (proposal 2026-11-16-study-engine-v3 §4.5; dashboard-v2 Phase 4 moved there). Reads
// Study/_export/study_v3.json through the local server (GET /api/study); never in data.json or the export.
// Routes: #/study (home), #/study/<MODULE> (blueprint view), #/study/<MODULE>/session[/<archetype>] (practice).
// Each answered question is posted at once as one `attempt` line; the server's applier computes the mark with
// study_cli.py. The page checks auto-marked answers only to show "Correct" / "Not correct"; it never sends a mark.
// Text is set with textContent; maths is typeset by the vendored MathJax (same origin).
import { h, section, emptyState, button, pill, card, table, toast } from "../components.js";
import { shortDate, vaultToday, addDays } from "../format.js";

const AUTO = ["mcq", "numeric", "matrix"];
const RECENT_DAYS = 3;
const PER_ARCHETYPE = 2;
const MATHJAX_URL = "vendor/mathjax/tex-svg-full.js";

let cache = { data: null, error: null, loading: null };
let session = null;  // { key, module, questions, i, results: [{q, earned, available}], before, shownAt, archetype }

// ---------- data ----------

export async function loadStudy(force = false) {
  if (cache.data && !force) return cache.data;
  if (cache.loading && !force) return cache.loading;
  cache.loading = (async () => {
    const r = await fetch("/api/study", { cache: "no-store" });
    if (r.status === 404) { cache.data = { modules: [] }; cache.error = "none"; return cache.data; }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    cache.data = await r.json();
    cache.error = cache.data.missing ? "none" : null;
    return cache.data;
  })();
  try {
    return await cache.loading;
  } finally {
    cache.loading = null;
  }
}

function moduleOf(data, code) {
  return (data.modules || []).find((m) => m.module === code) || null;
}

function archetypeMap(m) {
  const out = {};
  for (const a of m.blueprint.archetypes) out[a.id] = a;
  return out;
}

export function readinessLine(r) {
  const prov = r.confidence === "low" ? " (provisional blueprint)" : "";
  const n = r.attempts;
  return `${r.readiness_pct}%${prov}, from ${n} attempt${n === 1 ? "" : "s"} covering ${r.coverage.tried} of ${r.coverage.total} question types`;
}

// ---------- selection (same rule as study_cli.py pick, selection.py) ----------

export function pickQuestions(m, n = 5, archetype = null, today = vaultToday()) {
  const cutoff = addDays(today, -(RECENT_DAYS - 1));  // answered on or after this date: skipped
  const byArch = {};
  for (const q of m.questions) {
    if (q.last_attempt && q.last_attempt >= cutoff) continue;
    (byArch[q.archetype] = byArch[q.archetype] || []).push(q);
  }
  for (const qs of Object.values(byArch)) {
    qs.sort((a, b) => {
      const ta = a.last_attempt ? 1 : 0, tb = b.last_attempt ? 1 : 0;
      if (ta !== tb) return ta - tb;
      if ((a.last_attempt || "") !== (b.last_attempt || "")) return (a.last_attempt || "") < (b.last_attempt || "") ? -1 : 1;
      return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
    });
  }
  const examined = m.blueprint.archetypes.filter((a) => a.examined);
  if (archetype) {
    return examined.some((a) => a.id === archetype) ? (byArch[archetype] || []).slice(0, n) : [];
  }
  const stats = {};
  for (const a of m.readiness.archetypes) stats[a.id] = a;
  const scored = examined.map((a) => {
    const s = stats[a.id] || { mastery: 0.5, sd: 0.2887 };
    return { id: a.id, score: a.share * (1 - s.mastery) * (1 + 2 * s.sd) };
  }).sort((x, y) => (y.score - x.score) || (x.id < y.id ? -1 : 1));
  const out = [];
  for (const { id } of scored) {
    for (const q of (byArch[id] || []).slice(0, PER_ARCHETYPE)) {
      if (out.length >= n) return out;
      out.push(q);
    }
  }
  return out;
}

// ---------- answer checking for display only (the applier marks) ----------

function toFrac(v) {
  const s = String(v).trim().replace("−", "-");
  let m = s.match(/^([+-]?\d+)\s*\/\s*([+-]?\d+)$/);
  if (m) {
    const d = BigInt(m[2]);
    return d === 0n ? null : [BigInt(m[1]), d];
  }
  m = s.match(/^([+-]?)(\d*)(?:\.(\d*))?$/);
  if (!m || (!m[2] && !m[3])) return null;
  const dec = m[3] || "";
  const num = BigInt((m[2] || "0") + dec) * (m[1] === "-" ? -1n : 1n);
  return [num, 10n ** BigInt(dec.length)];
}

function fracEq(a, b) {
  const x = toFrac(a), y = toFrac(b);
  return !!x && !!y && x[0] * y[1] === y[0] * x[1];
}

export function displayCheck(q, response) {
  if (q.type === "mcq") return String(response || "").toUpperCase() === String(q.answer).toUpperCase();
  if (q.type === "numeric") {
    const f = toFrac(response);
    const val = f ? Number(f[0]) / Number(f[1]) : NaN;
    const a = Number(q.answer), tol = q.tolerance == null ? 1e-3 : Number(q.tolerance);
    if (!Number.isFinite(val)) return false;
    return a === 0 ? Math.abs(val) <= tol : Math.abs(val - a) <= tol * Math.abs(a);
  }
  if (q.type === "matrix") {
    if (!Array.isArray(response) || response.length !== q.answer.length) return false;
    return q.answer.every((row, i) => Array.isArray(response[i]) && response[i].length === row.length
      && row.every((x, j) => fracEq(x, response[i][j])));
  }
  return null;
}

// ---------- maths ----------

let mathjax = null;

function loadMathJax() {
  if (mathjax) return mathjax;
  mathjax = new Promise((resolve) => {
    window.MathJax = {
      tex: { inlineMath: [["$", "$"], ["\\(", "\\)"]], displayMath: [["$$", "$$"], ["\\[", "\\]"]] },
      svg: { fontCache: "global" },
      startup: { typeset: false },
    };
    const s = document.createElement("script");
    s.src = MATHJAX_URL;
    s.async = true;
    s.onload = () => (window.MathJax.startup ? window.MathJax.startup.promise : Promise.resolve())
      .then(() => resolve(true), () => resolve(false));
    s.onerror = () => resolve(false);
    document.head.append(s);
  });
  return mathjax;
}

function typeset(el) {
  loadMathJax().then((ok) => {
    if (ok && window.MathJax.typesetPromise && el.isConnected) {
      window.MathJax.typesetPromise([el]).catch(() => { /* the TeX stays readable as text */ });
    }
  });
  return el;
}

/** Minimal Markdown: paragraphs, fenced code, **bold**, `code`. TeX is left for MathJax. Never parses HTML. */
function md(text, cls = "prose") {
  const box = h("div", { class: cls });
  const parts = String(text || "").split(/```[a-zA-Z]*\n?/);
  parts.forEach((part, i) => {
    if (i % 2 === 1) { box.append(h("pre", {}, h("code", {}, part.replace(/\n$/, "")))); return; }
    for (const para of part.split(/\n\s*\n/)) {
      if (!para.trim()) continue;
      const p = h("p");
      for (const [j, seg] of para.split(/(\*\*[^*]+\*\*|`[^`]+`)/).entries()) {
        if (j % 2 === 1 && seg.startsWith("**")) p.append(h("strong", {}, seg.slice(2, -2)));
        else if (j % 2 === 1) p.append(h("code", {}, seg.slice(1, -1)));
        else p.append(document.createTextNode(seg));
      }
      box.append(p);
    }
  });
  return box;
}

function bar(fraction, label) {
  const fill = h("span", { class: "bar-fill" });
  fill.style.width = `${Math.round(Math.max(0, Math.min(1, fraction)) * 100)}%`;
  return h("span", { class: "bar", role: "img", "aria-label": label }, fill);
}

// ---------- pages ----------

export function render(ctx) {
  if (ctx.readOnly) {
    return h("div", { class: "content" },
      emptyState("Study practice runs on the Mac only (http://127.0.0.1:8765). Study data is never published."));
  }
  const host = h("div", { class: "content study" },
    h("div", { class: "skeletons", "aria-busy": "true" },
      h("span", { class: "visually-hidden" }, "Loading study data…"),
      h("div", { class: "skeleton line", "aria-hidden": "true" }),
      h("div", { class: "skeleton", "aria-hidden": "true" }),
      h("div", { class: "skeleton", "aria-hidden": "true" })));
  // Re-read on every visit: answers logged since the last visit change readiness and last_attempt.
  loadStudy(true).then((data) => draw(host, data, ctx)).catch((e) => {
    host.textContent = "";
    host.append(emptyState(`Study data could not be read (${e.message}). Is the local server running?`));
  });
  return host;
}

function draw(host, data, ctx) {
  host.textContent = "";
  const parts = (ctx.arg || "").split("/").filter(Boolean);
  if (!parts.length) { host.append(...studyHome(data, ctx)); return; }
  const m = moduleOf(data, parts[0]);
  if (!m) { host.append(backLink(), emptyState(`No blueprint for ${parts[0]}.`)); return; }
  if (parts[1] === "session") { host.append(sessionView(m, parts[2] || null, ctx)); return; }
  host.append(...blueprintView(m, ctx));
}

function backLink(to = "#/study", label = "All modules") {
  return h("a", { class: "back", href: to }, label);
}

function studyHome(data, ctx) {
  const mods = (data.modules || []).filter((m) => m.active);
  if (!mods.length) {
    return [emptyState(cache.error === "none"
      ? "No study export yet. Run study_cli.py export once a module has a blueprint."
      : "No active study modules.")];
  }
  const cards = mods.map((m) => {
    const r = m.readiness;
    const top = r.archetypes.slice(0, 3);
    return card({ className: "study-card" },
      h("span", { class: "eyebrow" }, m.module),
      h("span", { class: "count" }, `${r.readiness_pct}%`),
      h("span", { class: "meta" }, readinessLine(r)),
      h("span", { class: "meta" }, r.last_attempt ? `Last practised ${shortDate(r.last_attempt)}` : "Not practised yet"),
      h("ul", { class: "facts" }, ...top.map((a) => h("li", {}, a.name,
        h("span", { class: "sub" }, `${a.at_stake.toFixed(1)} marks at stake · ${a.attempts ? `${Math.round(a.mastery * 100)}% mastery` : "not yet tried"}`)))),
      h("span", { class: "chips" },
        button("Practise 5", { variant: "primary", onClick: () => { session = null; ctx.navigate(`study/${m.module}/session`); } }),
        button("Question types", { variant: "quiet", onClick: () => ctx.navigate(`study/${m.module}`) })));
  });
  return [section("Modules", h("div", { class: "cards" }, ...cards))];
}

function blueprintView(m, ctx) {
  const arch = archetypeMap(m);
  const live = {};
  for (const q of m.questions) live[q.archetype] = (live[q.archetype] || 0) + 1;
  const rows = m.readiness.archetypes.map((a) => {
    const tried = a.attempts > 0;
    const mastery = tried ? `${Math.round(a.mastery * 100)}%` : "not yet tried";
    const go = button("Practise", {
      variant: "quiet", disabled: !live[a.id],
      title: live[a.id] ? null : "No questions for this type yet",
      onClick: () => { session = null; ctx.navigate(`study/${m.module}/session/${a.id}`); },
    });
    return [h("span", {}, a.name, h("span", { class: "sub" }, `${a.basis} · ${(arch[a.id] || {}).type || ""} · ${live[a.id] || 0} questions`)),
            `${a.share}%`, h("span", { class: "mastery" }, bar(tried ? a.mastery : 0, `Mastery ${mastery}`), mastery),
            a.at_stake.toFixed(1), String(a.attempts), go];
  });
  return [
    backLink(),
    section(`${m.module} question types`,
      h("p", { class: "notice" }, `${readinessLine(m.readiness)}. Sorted by marks at stake.`),
      h("div", { class: "table-wrap" },
        table(["Question type", "Share", "Mastery", "At stake", "Attempts", ""], rows, `${m.module} blueprint`))),
  ];
}

// ---------- session ----------

function sessionView(m, archetype, ctx) {
  const key = `${m.module}/${archetype || ""}`;
  if (!session || session.key !== key) {
    session = { key, module: m.module, questions: pickQuestions(m, 5, archetype), i: 0, results: [],
                before: m.readiness.readiness_pct, shownAt: Date.now(), archetype };
  }
  const box = h("div", { class: "session" });
  const back = backLink(`#/study/${m.module}`, `${m.module} question types`);
  if (!session.questions.length) {
    box.append(back, emptyState("Nothing to practise right now: every question here was answered in the last three days."));
    return box;
  }
  if (session.i >= session.questions.length) return summaryView(m, ctx, box, back);
  const q = session.questions[session.i];
  const arch = archetypeMap(m)[q.archetype];
  box.append(back,
    h("p", { class: "notice" }, `Question ${session.i + 1} of ${session.questions.length}`),
    section(`${arch ? arch.name : q.archetype} (${q.marks} mark${q.marks === 1 ? "" : "s"})`,
      typeset(md(q.prompt, "prose study-prompt")),
      answerArea(m, q, ctx, box)));
  return box;
}

function seconds() {
  return Math.max(0, Math.min(7200, Math.round((Date.now() - session.shownAt) / 1000)));
}

async function send(ctx, line) {
  try {
    await ctx.post(line, { watch: false });
    return true;
  } catch (e) {
    toast(`Not saved: ${e.message}`, "alert", 9000);
    return false;
  }
}

function answerArea(m, q, ctx, box) {
  const area = h("div", { class: "answer" });
  if (AUTO.includes(q.type)) {
    let read;
    if (q.type === "mcq") {
      const group = `opt-${q.id}`;
      const opts = Object.entries(q.options || {}).map(([k, v]) =>
        h("label", { class: "mcq-option" }, h("input", { type: "radio", name: group, value: k }),
          h("strong", {}, `${k}.`), typeset(md(v, "prose inline"))));
      area.append(h("fieldset", { class: "mcq" }, h("legend", { class: "visually-hidden" }, "Options"), ...opts));
      read = () => { const c = area.querySelector(`input[name="${group}"]:checked`); return c ? c.value : null; };
    } else if (q.type === "numeric") {
      const inp = h("input", { class: "input", type: "text", inputmode: "decimal", "aria-label": "Your answer",
                               placeholder: "A number or a fraction such as -3/2" });
      area.append(inp);
      read = () => (inp.value.trim() ? inp.value.trim() : null);
    } else {
      const rows = q.answer.length, cols = q.answer[0].length;
      const grid = h("div", { class: "matrix-grid", role: "group", "aria-label": `${rows} by ${cols} matrix` });
      grid.style.setProperty("--cols", String(cols));
      const cells = [];
      for (let i = 0; i < rows; i++) {
        cells.push([]);
        for (let j = 0; j < cols; j++) {
          const c = h("input", { class: "input cell", type: "text", "aria-label": `Row ${i + 1}, column ${j + 1}` });
          cells[i].push(c);
          grid.append(c);
        }
      }
      area.append(h("p", { class: "notice" }, "Entries can be whole numbers, fractions such as -3/2, or decimals."), grid);
      read = () => (cells.every((r) => r.every((c) => c.value.trim())) ? cells.map((r) => r.map((c) => c.value.trim())) : null);
    }
    const submit = button("Check", { variant: "primary" });
    submit.addEventListener("click", async () => {
      const resp = read();
      if (resp === null) { toast("Answer every part first.", "warn"); return; }
      submit.disabled = true;
      const right = displayCheck(q, resp);
      const posted = await send(ctx, { type: "attempt", question: q.id, response: resp, seconds: seconds() });
      if (!posted) { submit.disabled = false; return; }
      session.results.push({ q, earned: right ? q.marks : 0, available: q.marks });
      for (const el of area.querySelectorAll("input")) el.disabled = true;
      area.append(feedback(q, right), nextButton(m, ctx, box));
    });
    area.append(h("div", { class: "chips" }, submit));
    return area;
  }
  // self-marked: a text area kept only in the page, then the solution and the rubric
  const ta = h("textarea", { class: "input answer-text", rows: "6", "aria-label": "Your working (kept only in this page)" });
  const show = button("Show solution", { variant: "primary" });
  area.append(h("p", { class: "notice" }, "Work it out, then compare with the solution and tick what you got."), ta,
    h("div", { class: "chips" }, show));
  show.addEventListener("click", () => {
    show.disabled = true;
    const boxes = q.rubric.map((r) => h("label", { class: "check rubric-item" },
      h("input", { type: "checkbox", "aria-label": `${r.criterion} (${r.marks} mark${Number(r.marks) === 1 ? "" : "s"})` }),
      h("span", {}, `(${r.marks})`), typeset(md(r.criterion, "prose inline"))));
    const done = button("Save marks", { variant: "primary" });
    const rubric = h("fieldset", { class: "rubric" }, h("legend", {}, "Mark scheme: tick what you met"), ...boxes);
    area.append(solutionBlock(q), rubric, h("div", { class: "chips" }, done));
    done.addEventListener("click", async () => {
      done.disabled = true;
      const ticked = boxes.map((b, i) => (b.querySelector("input").checked ? i : -1)).filter((i) => i >= 0);
      const posted = await send(ctx, { type: "attempt", question: q.id, ticked, seconds: seconds() });
      if (!posted) { done.disabled = false; return; }
      const earned = ticked.reduce((s, i) => s + Number(q.rubric[i].marks), 0);
      session.results.push({ q, earned, available: q.marks });
      for (const b of boxes) b.querySelector("input").disabled = true;
      area.append(h("p", { class: "result" }, pill(`${earned} of ${q.marks}`, earned === q.marks ? "ok" : "info")),
        nextButton(m, ctx, box));
    });
  });
  return area;
}

function solutionBlock(q) {
  const ans = q.type === "matrix" ? q.answer.map((r) => r.join(", ")).join("; ") : String(q.answer);
  return h("div", { class: "solution" },
    h("h3", {}, "Solution"),
    typeset(md(`**Answer:** ${ans}`)),
    typeset(md(q.solution)));
}

function feedback(q, right) {
  return h("div", { class: "feedback" },
    h("p", { class: "result" }, right ? pill("Correct", "ok") : pill("Not correct", "alert")),
    solutionBlock(q));
}

function nextButton(m, ctx, box) {
  const last = session.i + 1 >= session.questions.length;
  const b = button(last ? "Finish" : "Next", { variant: "primary" });
  b.addEventListener("click", () => {
    session.i += 1;
    session.shownAt = Date.now();
    const fresh = sessionView(m, session.archetype, ctx);
    if (box.parentNode) box.parentNode.replaceChild(fresh, box);
    window.scrollTo({ top: 0 });
  });
  return h("div", { class: "chips" }, b);
}

async function waitApplied() {
  const start = Date.now();
  while (Date.now() - start < 10000) {
    try {
      const hl = await (await fetch("/api/health", { cache: "no-store" })).json();
      if (hl.inbox && hl.inbox.pending === 0) return true;
    } catch (e) { /* try again */ }
    await new Promise((r) => setTimeout(r, 1000));
  }
  return false;
}

function summaryView(m, ctx, box, back) {
  const got = session.results.reduce((s, r) => s + r.earned, 0);
  const of = session.results.reduce((s, r) => s + r.available, 0);
  const moved = h("p", { class: "notice" }, "Updating readiness…");
  const again = button("Practise 5 more", { variant: "primary" });
  box.append(back,
    section("Session done",
      h("p", { class: "count" }, `${got} / ${of}`),
      h("p", {}, `${session.results.length} question${session.results.length === 1 ? "" : "s"} answered.`),
      moved, h("div", { class: "chips" }, again)));
  const before = session.before;
  let latest = m;
  again.addEventListener("click", () => {
    session = null;
    const fresh = sessionView(latest, null, ctx);
    if (box.parentNode) box.parentNode.replaceChild(fresh, box);
  });
  waitApplied().then(() => loadStudy(true)).then((data) => {
    const now = moduleOf(data, m.module);
    if (now) latest = now;
    moved.textContent = now
      ? `Readiness ${before}% → ${now.readiness.readiness_pct}% (${readinessLine(now.readiness)}).`
      : "Readiness will update after the next export.";
  }).catch(() => { moved.textContent = "Readiness could not be re-read; it updates with the next export."; });
  return box;
}
