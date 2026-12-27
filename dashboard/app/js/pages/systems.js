// Systems (proposal §4.4, amended 7 Dec 2026): health rows, data ages, the scout's source table, recent failures,
// inbox lines that failed to apply, "Could not read" emails, the brief runner (Sync/Brief/.state.json) and the
// temperature log (Sync/Brief/thermal.csv). On the Mac's local copy the local server's own health is read live.
import { h, pill, table, emptyState, section, statusPill, details } from "../components.js";
import { parseISO, ago, weekdayDate } from "../format.js";

function when(iso, now) {
  const d = parseISO(iso);
  return d ? `${ago(d, now)}` : "never";
}

function stamp(iso) {
  const d = parseISO(iso);
  if (!d) return "—";
  return d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

export function render(ctx) {
  const d = ctx.data;
  const hl = d && d.schema === 2 ? d.health : null;
  if (!hl) return emptyState("No health data yet. It appears after the next build (build.py --now).");
  const now = new Date();
  return h("div", { class: "content" },
    healthRows(hl, ctx, now),
    section("Data ages", dataAges(hl, now)),
    briefRunner(hl, now),
    temperature(hl),
    section("Scout sources", scoutSources(hl, now)),
    section(`Recent failures (${(hl.recent_failures || []).length})`, failures(hl, now)),
    section(`Inbox lines that failed to apply (${(hl.inbox || {}).failed || 0})`, inboxFailures(hl, now)),
    section("Could not read", unreadable(d)),
    expiries(hl),
    warnings(d));
}

// ---------- health rows ----------

function healthRows(hl, ctx, now) {
  const rows = (hl.rows || []).map((r) => h("div", { class: "row" }, statusPill(r.status),
    h("span", { class: "text" }, r.label, h("span", { class: "sub" }, r.detail || ""))));
  const server = h("div", { class: "row" }, pill("…"),
    h("span", { class: "text" }, "Local server", h("span", { class: "sub" }, ctx.canPost ? "checking…" : "not checked in this copy")));
  if (ctx.canPost) liveServer(server, now);
  else server.replaceChildren(pill("Not checked"), server.lastChild);
  return section("Health", h("p", { class: "notice" }, "Overall: ", statusPill(hl.overall)),
    h("div", { class: "rows" }, ...rows, server));
}

async function liveServer(row, now) {
  const text = row.querySelector(".sub");
  try {
    const r = await fetch("/api/health", { cache: "no-store" });
    const j = await r.json();
    const inbox = j.inbox || {};
    row.replaceChild(statusPill(inbox.failed ? "warn" : "ok"), row.firstChild);
    text.textContent = `running since ${stamp(j.started)}; inbox ${inbox.lines || 0} lines, ${inbox.applied || 0} applied, `
      + `${inbox.failed || 0} failed, ${inbox.pending || 0} waiting`;
  } catch (e) {
    row.replaceChild(statusPill("alert"), row.firstChild);
    text.textContent = "did not answer";
  }
}

// ---------- data ages ----------

function dataAges(hl, now) {
  const rows = (hl.data_ages || []).map((a) => [a.label, stamp(a.at), a.at ? when(a.at, now) : "never"]);
  return rows.length ? h("div", { class: "table-wrap" }, table(["What", "Last", "Age"], rows, "How old each input is"))
    : emptyState("No data ages recorded.");
}

// ---------- brief runner and temperature ----------

function briefRunner(hl, now) {
  const b = hl.brief || {};
  return section("Brief runner", h("div", { class: "card" },
    h("p", {}, statusPill(b.status), " ", b.last_result ? `Last result: ${b.last_result}` : "No run recorded yet"),
    details([
      ["Last check", b.last_check ? `${stamp(b.last_check)} (${when(b.last_check, now)})` : "never"],
      ["Last brief", b.last_brief ? stamp(b.last_brief) : "never"],
      ["Why it ran", b.last_reason],
      ["Failures today", String(b.failures_today ?? 0)],
      ["Attempts today", String(b.attempts_today ?? 0)],
      ["Health flag", b.health_flag],
    ])));
}

function reading(r) {
  if (!r) return null;
  const t = r.temp_c === null || r.temp_c === undefined ? "no reading" : `${Number(r.temp_c).toFixed(1)} °C`;
  return `${t} · lid ${r.lid || "?"} · ${r.power || "?"} · ${stamp(r.time)}`;
}

function temperature(hl) {
  const t = hl.thermal || {};
  if (!t.latest) return section("Temperature", emptyState("No temperature readings yet. The brief runner logs one on each check."));
  return section("Temperature", h("div", { class: "card" }, details([
    ["Latest", reading(t.latest)],
    ["Highest, last 7 days", reading(t.max_7d) || "no readings"],
    ["Readings, last 7 days", `${t.readings_7d} (${t.lid_closed_7d} with the lid closed)`],
  ])));
}

// ---------- scout sources ----------

function scoutSources(hl, now) {
  const sources = ((hl.scout || {}).sources) || [];
  if (!sources.length) return emptyState("No scout sources recorded.");
  const rows = sources.map((s) => [s.id, statusPill(s.status),
    String(s.consecutive_failures || 0), s.last_success ? when(s.last_success, now) : "never", s.last_error || s.note || "—"]);
  return h("div", { class: "table-wrap" }, table(["Source", "Status", "Failures in a row", "Last success", "Last error"], rows, "Scout sources"));
}

// ---------- failures ----------

function failures(hl, now) {
  const list = hl.recent_failures || [];
  if (!list.length) return emptyState("No failures in the last 7 days. Errors from the scout, the build and the brief runner, and watchdog alerts, appear here.");
  return h("div", { class: "rows" }, ...list.map((f) => h("div", { class: "row" }, pill(f.source, "alert"),
    h("span", { class: "text" }, f.text, h("span", { class: "sub" }, f.ts ? `${stamp(f.ts)} (${when(f.ts, now)})` : "")))));
}

function inboxFailures(hl, now) {
  const list = (hl.inbox || {}).failures || [];
  if (!list.length) return emptyState("No inbox line has failed. An answer the vault tools could not apply appears here.");
  return h("div", { class: "rows" }, ...list.map((f) => h("div", { class: "row" }, pill(`line ${f.line}`, "warn"),
    h("span", { class: "text" }, `${f.type || "unknown"}: ${f.detail}`, h("span", { class: "sub" }, f.at ? stamp(f.at) : "")))));
}

function unreadable(d) {
  const list = (d.needs_you || []).filter((n) => n.type === "unread_email");
  if (!list.length) return emptyState("Every email in the inbox could be read.");
  return h("div", { class: "rows" }, ...list.map((n) => h("div", { class: "row" }, pill("Could not read", "warn"),
    h("span", { class: "text" }, n.header || "(no subject)",
      h("span", { class: "sub" }, [n.from_name, n.received ? `received ${weekdayDate(n.received.slice(0, 10))}` : null].filter(Boolean).join(", "))))));
}

function expiries(hl) {
  const list = hl.expiries || [];
  if (!list.length) return null;
  return section("Expiries", h("div", { class: "rows" }, ...list.map((x) => h("div", { class: "row" },
    pill(x.days_left < 0 ? "Expired" : `${x.days_left} days`, x.days_left < 14 ? "alert" : "warn"),
    h("span", { class: "text" }, x.what, h("span", { class: "sub" }, weekdayDate(x.date)))))));
}

function warnings(d) {
  const list = d.warnings || [];
  return section(`Build warnings (${list.length})`, list.length
    ? h("ul", { class: "rows", role: "list" }, ...list.map((w) => h("li", { class: "row" }, w)))
    : emptyState("The last build had no warnings."));
}
