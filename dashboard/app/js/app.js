// App shell: router, state, theme, data loading, posting answers (proposal §4.1, §4.5, §4.8).
import { h, icon, pill, button, toast } from "./components.js";
import { ago, parseISO, periodLabel } from "./format.js";
import * as home from "./pages/home.js";
import * as week from "./pages/week.js";
import * as modules from "./pages/modules.js";
import * as opportunities from "./pages/opportunities.js";
import * as study from "./pages/study.js";
import * as emailsPage from "./pages/emails.js";
import * as systems from "./pages/systems.js";

const PAGES = [
  { id: "home", label: "Home", page: home },
  { id: "week", label: "Week", page: week },
  { id: "modules", label: "Modules", page: modules },
  { id: "opportunities", label: "Opportunities", page: opportunities },
  { id: "study", label: "Study", page: study },
  { id: "emails", label: "Emails", page: emailsPage },
  // in the More menu (seven pages from 23 Dec 2026, proposal 2026-12-23-dashboard-emails-page)
  { id: "systems", label: "Systems", page: systems, more: true },
];

const THEME_KEY = "vaultdash2.theme";
const THEMES = ["system", "light", "dark"];
const PLACEHOLDER = "__VAULT_" + "TOKEN__";

const state = {
  data: null,
  token: null,
  canPost: false,
  readOnly: false,
  route: { page: "home", arg: null },
  busy: false,
};

// ---------- theme ----------

function currentTheme() {
  try {
    const t = localStorage.getItem(THEME_KEY);
    return THEMES.includes(t) ? t : "system";
  } catch (e) {
    return "system";
  }
}

function applyTheme(t) {
  if (t === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
}

function cycleTheme() {
  const next = THEMES[(THEMES.indexOf(currentTheme()) + 1) % THEMES.length];
  try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* private mode: not saved */ }
  // colours cross-fade only while switching, never on load (proposal 2026-12-12-dashboard-motion)
  const root = document.documentElement;
  root.classList.add("theme-changing");
  clearTimeout(cycleTheme.timer);
  cycleTheme.timer = setTimeout(() => root.classList.remove("theme-changing"), 400);
  applyTheme(next);
  renderHeader();
}

applyTheme(currentTheme());

// ---------- data ----------

async function loadData() {
  const embedded = document.getElementById("vault-data");  // the single-file export (Phase 3)
  if (embedded) return JSON.parse(embedded.textContent);
  const r = await fetch("data.json", { cache: "no-store" });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return await r.json();
}

async function refreshData() {
  state.data = await loadData();
  render();
}

// ---------- posting ----------

/** Sends one answer. Exactly one POST per call; resolves to the server's reply. With { watch: false } it does not
 *  wait for the rebuild and reload (the Study page re-reads its own data). */
async function post(obj, { watch = true } = {}) {
  if (!state.canPost) throw new Error("read-only copy");
  const r = await fetch("/api/inbox", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Vault-Token": state.token },
    body: JSON.stringify(obj),
  });
  let reply = {};
  try { reply = await r.json(); } catch (e) { /* empty */ }
  if (!r.ok || !reply.ok) throw new Error(reply.error || `HTTP ${r.status}`);
  if (watch) watchApply(reply.line);
  return reply;
}

/** Polls /api/health until the line is applied and the data rebuilt, then reloads. */
async function watchApply(line) {
  const before = state.data && state.data.generated_at;
  const started = Date.now();
  while (Date.now() - started < 120000) {
    await new Promise((res) => setTimeout(res, 1500));
    let health;
    try {
      health = await (await fetch("/api/health", { cache: "no-store" })).json();
    } catch (e) {
      continue;
    }
    const failure = (health.inbox.recent_failures || []).find((f) => f.line === line);
    if (failure) {
      toast(`Not applied: ${failure.detail}`, "alert", 9000);
      return;
    }
    if (health.inbox.pending === 0 && health.data_generated_at && health.data_generated_at !== before) {
      await refreshData();
      toast("Applied and refreshed.", "ok");
      return;
    }
  }
  toast("Still applying; the page will show it after the next rebuild.", "warn", 9000);
}

async function rebuild() {
  if (!state.canPost || state.busy) return;
  state.busy = true;
  renderHeader();
  try {
    const r = await fetch("/api/rebuild", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Vault-Token": state.token }, body: "{}",
    });
    const reply = await r.json().catch(() => ({}));
    if (r.status === 429) toast(`Rebuilt moments ago; try again in ${reply.retry_after || 30} s.`, "warn");
    else if (!r.ok) toast(`Rebuild failed: ${reply.error || r.status}`, "alert");
    else { await refreshData(); toast("Rebuilt.", "ok"); }
  } catch (e) {
    toast("The local server did not answer.", "alert");
  } finally {
    state.busy = false;
    renderHeader();
  }
}

// ---------- routing ----------

function parseRoute() {
  const m = (location.hash || "").match(/^#\/([a-z]+)(?:\/(.+))?$/);
  const id = m && PAGES.some((p) => p.id === m[1]) ? m[1] : "home";
  return { page: id, arg: m && m[2] ? decodeURIComponent(m[2]) : null };
}

function navigate(path) {
  location.hash = `#/${path}`;
}

// ---------- shell ----------

let els = {};

function buildShell() {
  const root = document.getElementById("app");
  root.textContent = "";
  const skip = h("a", { class: "skip-link", href: "#main-content" }, "Skip to content");
  skip.addEventListener("click", (e) => { e.preventDefault(); els.main.focus(); });
  const link = (p) => h("a", { href: `#/${p.id}`, "data-page": p.id }, icon(p.id), h("span", {}, p.label));
  const menu = h("div", { class: "nav-menu", id: "nav-menu", hidden: true },
    ...PAGES.filter((p) => p.more).map(link));
  const more = h("button", { type: "button", class: "nav-more", "aria-expanded": "false", "aria-controls": "nav-menu" },
    icon("more"), h("span", {}, "More"));
  const setMenu = (open) => { menu.hidden = !open; more.setAttribute("aria-expanded", String(open)); };
  more.addEventListener("click", (e) => { e.stopPropagation(); setMenu(menu.hidden); });
  menu.addEventListener("click", () => setMenu(false));
  document.addEventListener("click", (e) => { if (!menu.hidden && !menu.contains(e.target)) setMenu(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !menu.hidden) { setMenu(false); more.focus(); } });
  const nav = h("nav", { class: "nav", "aria-label": "Pages" },
    h("span", { class: "nav-indicator instant", "aria-hidden": "true" }),
    ...PAGES.filter((p) => !p.more).map(link),
    h("div", { class: "nav-more-wrap" }, more, menu));
  const header = h("header", { class: "topbar" });
  const view = h("div", { class: "view" });
  const main = h("main", { class: "main", id: "main-content", tabindex: "-1" },
    h("div", { class: "content" }, header, view));
  root.append(skip, nav, main);
  els = { nav, header, view, main };
}

function renderHeader() {
  const page = PAGES.find((p) => p.id === state.route.page);
  const d = state.data;
  const theme = currentTheme();
  const generated = d ? parseISO(d.generated_at) : null;
  const ageText = generated ? `updated ${ago(generated)}` : "no data";
  const age = state.canPost
    ? button([icon("refresh"), " ", state.busy ? "rebuilding…" : (generated ? [h("span", { class: "age-prefix" }, "updated "), ago(generated)] : ageText)],
        { variant: "quiet", class: `btn btn-quiet btn-icon age${state.busy ? " spinning" : ""}`, onClick: rebuild, title: "Rebuild now",
          "aria-label": `${ageText}. Rebuild now`, disabled: state.busy })
    : h("span", { class: "age" }, ageText);
  els.header.textContent = "";
  els.header.append(
    h("h1", {}, page ? page.label : ""),
    d ? pill(periodLabel(d.period), "accent") : null,
    age,
    button([icon("theme"), h("span", { class: "theme-label" }, ` Theme: ${theme}`)],
      { variant: "quiet", class: "btn btn-quiet btn-icon theme-switch", onClick: cycleTheme,
        "aria-label": `Theme: ${theme}. Change theme` }));
}

function renderNav(animate = false) {
  for (const a of els.nav.querySelectorAll("a")) {
    if (a.dataset.page === state.route.page) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  const inMore = PAGES.some((p) => p.more && p.id === state.route.page);
  els.nav.querySelector(".nav-more").classList.toggle("current", inMore);
  placeNavIndicator(animate);
}

/** The one highlight behind the current page's nav item; it slides there on a page change. */
function placeNavIndicator(animate) {
  const bar = els.nav.querySelector(".nav-indicator");
  // a page in the More menu puts the highlight on More itself
  const a = els.nav.querySelector('.nav > a[aria-current="page"]') || els.nav.querySelector(".nav-more.current");
  if (!bar || !a) return;
  bar.classList.toggle("instant", !animate);
  bar.style.width = `${a.offsetWidth}px`;
  bar.style.height = `${a.offsetHeight}px`;
  // measured against the nav (More sits in its own wrapper, so offsetLeft would be relative to that)
  const r = a.getBoundingClientRect();
  const n = els.nav.getBoundingClientRect();
  const x = r.left - n.left - els.nav.clientLeft;
  const y = r.top - n.top - els.nav.clientTop;
  bar.style.transform = `translate(${x}px, ${y}px)`;
}

/** Draws the current route. pageChange: the user moved to another page, so the nav slides and the page rises
 *  in; refreshes and button re-renders pass nothing and draw still. */
function render(pageChange = false) {
  state.route = parseRoute();
  renderNav(pageChange);
  renderHeader();
  const page = PAGES.find((p) => p.id === state.route.page).page;
  els.view.textContent = "";
  const ctx = { data: state.data, canPost: state.canPost, readOnly: state.readOnly, post, navigate,
                arg: state.route.arg, refresh: refreshData };
  els.view.classList.remove("page-enter");
  if (pageChange) {
    void els.view.offsetWidth;  // restart the animation
    els.view.classList.add("page-enter");
  }
  try {
    els.view.append(page.render(ctx));
  } catch (e) {
    console.error(e);
    els.view.append(h("p", { class: "empty" }, "This page could not be drawn from the current data."));
  }
  document.title = `${PAGES.find((p) => p.id === state.route.page).label} · Vault`;
}

async function start() {
  const meta = document.querySelector('meta[name="vault-token"]');
  state.token = meta ? meta.getAttribute("content") : null;
  // The single-file export is marked read-only: no control that posts is ever drawn there (proposal §4.1).
  state.readOnly = document.documentElement.hasAttribute("data-readonly");
  state.canPost = !state.readOnly && location.protocol.startsWith("http") && !!state.token && state.token !== PLACEHOLDER;
  buildShell();
  try {
    state.data = await loadData();
  } catch (e) {
    state.data = null;
  }
  window.addEventListener("hashchange", () => { render(true); els.main.focus({ preventScroll: true }); });
  window.addEventListener("resize", () => placeNavIndicator(false));
  render();
  requestAnimationFrame(() => placeNavIndicator(false));
  setInterval(renderHeader, 60000);
}

start();
