// Emails (proposal 2026-12-23-dashboard-emails-page): the email summaries of the last 14 days, kept by the build
// in Sync/Dashboard/email_log.jsonl because each pull prunes what the brief has used. Range 14, 7, 2 or 1 days;
// newest first or highest tier first; tier 4 (recurring and promotional) behind a switch. Display only.
// Email text is untrusted: text nodes only, **bold** drawn as strong, no link made clickable.
import { h, pill, button, tabs, expander, details, emptyState, section } from "../components.js";
import { parseISO, ago } from "../format.js";

const RANGES = [{ id: "14", label: "14 days" }, { id: "7", label: "7 days" }, { id: "2", label: "2 days" },
                { id: "1", label: "1 day" }];
const SORTS = [{ id: "newest", label: "Newest first" }, { id: "tier", label: "Highest tier first" }];
const TIER_TONE = { 1: "alert", 2: "warn", 3: "info", 4: "neutral" };

// kept while the page is open (the user chose 2 days as the default, 23 Dec 2026)
const view = { range: "2", sort: "newest", showTier4: false };

function stamp(iso) {
  const d = parseISO(iso);
  if (!d) return iso || "";
  return d.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

function inline(text) {
  const out = [];
  const re = /\*\*([^*]+)\*\*/g;
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(h("strong", {}, m[1]));
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function received(e) {
  return parseISO(e.received) || parseISO(e.batch);
}

export function render(ctx) {
  const block = ctx.data && ctx.data.emails;
  if (!block) return emptyState("No email data yet. It appears after the next build (build.py --now).");
  const host = h("div", { class: "content emails" });
  draw(host, block);
  return host;
}

function draw(host, block) {
  host.textContent = "";
  const now = new Date();
  const pulled = parseISO(block.last_pull);
  host.append(h("p", { class: "dayline" }, pulled
    ? ["Last pull: ", h("strong", {}, stamp(block.last_pull)), ` (${ago(pulled, now)})`]
    : "No pull recorded."));

  const since = now.getTime() - Number(view.range) * 24 * 3600 * 1000;
  const inRange = (block.entries || []).filter((e) => { const t = received(e); return !t || t.getTime() >= since; });
  const tier4 = inRange.filter((e) => e.tier === 4);
  const shown = inRange.filter((e) => view.showTier4 || e.tier !== 4);
  shown.sort((a, b) => {
    const ta = received(a) ? received(a).getTime() : 0;
    const tb = received(b) ? received(b).getTime() : 0;
    if (view.sort === "tier") return (a.tier || 5) - (b.tier || 5) || tb - ta;
    return tb - ta;
  });

  const redraw = () => draw(host, block);
  const toggle = button(view.showTier4 ? "Hide tier 4" : `Show tier 4 (${tier4.length})`, {
    variant: "quiet", "aria-pressed": String(view.showTier4), class: "btn btn-quiet tier4-switch",
    title: "Recurring and promotional emails", onClick: () => { view.showTier4 = !view.showTier4; redraw(); } });
  host.append(h("div", { class: "email-controls" },
    tabs(RANGES, view.range, (id) => { view.range = id; redraw(); }),
    tabs(SORTS, view.sort, (id) => { view.sort = id; redraw(); }),
    toggle));

  const title = `Emails, last ${view.range === "1" ? "day" : `${view.range} days`} (${shown.length})`;
  if (!shown.length) {
    const started = parseISO(block.log_started);
    const note = started && started.getTime() > now.getTime() - 14 * 24 * 3600 * 1000
      ? ` The log started on ${started.toLocaleDateString(undefined, { day: "numeric", month: "short" })}.` : "";
    host.append(section(title, emptyState(`No emails in the last ${view.range === "1" ? "day" : `${view.range} days`}.${note}`)));
    return;
  }
  host.append(section(title, h("div", { class: "email-list" }, ...shown.map(entry))));
}

function entry(e) {
  const tone = TIER_TONE[e.tier] || "neutral";
  const summary = h("span", { class: "email-summary" },
    pill(e.tier ? `Tier ${e.tier}` : "Tier ?", tone),
    h("span", { class: "email-title" }, ...inline(e.header || "(no header)")),
    h("span", { class: "email-when" }, stamp(e.received)));
  const readable = e.readable && e.readable !== "full"
    ? pill(e.readable === "partial" ? "Partly readable" : `Readable: ${e.readable}`, "warn") : null;
  return expander([summary],
    details([["From", e.from], ["Kind", e.kind], ["Module", e.module], ["When", e.when], ["Where", e.where],
             ["Action", e.action ? inline(e.action) : null], ["Readable", readable]]),
    e.synopsis ? h("p", { class: "email-synopsis" }, ...inline(e.synopsis)) : null);
}
