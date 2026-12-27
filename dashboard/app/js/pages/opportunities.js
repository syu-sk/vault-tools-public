// Opportunities (proposal §4.4): the week's shortlist first, then tabs for Opportunities, Watchlist and Quarantined,
// each row expandable to its full score breakdown from board.json. On the local page (ctx.canPost) each shortlist
// card and each Opportunities and Watchlist row has Apply, Later and No; No asks for one of the scout's reason
// codes in a small dialog. Each sends one `verdict` line (applied by scout_cli.py verdict). The single-file export
// stays read-only: no buttons are drawn there. Home's verdict requests use verdictActions from here too.
// Everything shown comes from job boards: untrusted text, set with textContent only; links only if http(s).
import { h, pill, button, tabs, table, expander, emptyState, section, safeHref, details, dialog, toast, sentTick } from "../components.js";
import { weekdayDate, parseISO, ago } from "../format.js";

const LISTS = [
  { id: "opportunities", dest: "opportunities", label: "Opportunities" },
  { id: "watchlist", dest: "watchlist", label: "Watchlist" },
  { id: "quarantined", dest: "needs_review", label: "Quarantined" },
];
let selected = "opportunities";
const VERDICT_LISTS = ["opportunities", "watchlist"];  // Quarantined rows get no buttons (§4.4 names the two lists)

// The scout's reason codes (scout/verdicts.py REASONS, apply_inbox.py REASON_CODES), with a label for each.
export const REASONS = [
  ["domain", "Wrong field"],
  ["role_type", "Wrong kind of role"],
  ["company", "The company"],
  ["location", "Location"],
  ["pay", "Pay"],
  ["timing", "Timing"],
  ["ineligible", "Not eligible"],
  ["low_quality", "Low-quality listing"],
  ["other", "Other"],
];
const POSTING_ID = /^[0-9a-f]{12,16}$/;

/** Apply, Later and No for one posting, or null on a read-only copy. Each click sends exactly one verdict line;
 *  No sends only after a reason is chosen in the dialog. */
export function verdictActions(ctx, postingId, title) {
  if (!ctx.canPost || !POSTING_ID.test(postingId || "")) return null;
  const host = h("span", { class: "actions verdict-actions" });
  const setDisabled = (v) => host.querySelectorAll("button").forEach((b) => { b.disabled = v; });
  const send = (verdict, reason = null) => {
    setDisabled(true);
    const obj = { type: "verdict", posting_id: postingId, verdict };
    if (reason) obj.reason = reason;
    ctx.post(obj).then(() => {
      toast(`Verdict sent: ${verdict}${reason ? ` (${reasonLabel(reason)})` : ""}.`, "info");
      // a tick for a moment, then the card or row folds away; the next refresh draws the list from the data
      host.append(sentTick("Sent", 1000));
      const item = host.closest(".shortlist-card, .opp-row, .row");
      if (item) setTimeout(() => item.classList.add("leaving"), 1000);
    }).catch((e) => {
      setDisabled(false);
      toast(`Not sent: ${e.message}`, "alert", 9000);
    });
  };
  const name = title || "this posting";
  host.append(
    button("Apply", { variant: "primary", "data-post": "verdict", "aria-label": `Apply: ${name}`, onClick: () => send("apply") }),
    button("Later", { variant: "quiet", "data-post": "verdict", "aria-label": `Later: ${name}`, onClick: () => send("later") }),
    button("No", { variant: "quiet", "data-verdict": "no", "aria-haspopup": "dialog", "aria-label": `No: ${name}`,
                   onClick: () => noDialog(name, (reason) => send("no", reason)) }));
  return host;
}

function reasonLabel(code) {
  const r = REASONS.find(([c]) => c === code);
  return r ? r[1].toLowerCase() : code;
}

function noDialog(title, onSend) {
  const select = h("select", { class: "input", id: "verdict-reason" },
    h("option", { value: "" }, "Choose a reason…"),
    ...REASONS.map(([code, label]) => h("option", { value: code }, label)));
  const sendNo = button("Send No", { variant: "danger", "data-post": "verdict", disabled: true });
  select.addEventListener("change", () => { sendNo.disabled = !select.value; });
  const d = dialog({
    title: `No: ${title}`,
    body: [h("label", { for: "verdict-reason" }, "Why not? A No needs one of the scout's reasons."), select],
    actions: [sendNo],
  });
  sendNo.addEventListener("click", () => {
    const reason = select.value;
    if (!REASONS.some(([code]) => code === reason)) return;
    d.closeSoftly();
    onSend(reason);
  });
  select.focus();
}

function byScore(a, b) {
  return (b.score || 0) - (a.score || 0) || String(b.last_seen || "").localeCompare(String(a.last_seen || ""));
}

function deadlineText(it) {
  const d = (it.facts || {}).deadline;
  return d && /^\d{4}-\d{2}-\d{2}$/.test(d) ? `Deadline ${weekdayDate(d)}` : "Deadline not stated";
}

function listingPill(it) {
  const st = (it.listing || {}).status;
  if (st === "listed") return pill("Listed", "ok");
  if (st === "unlisted" || st === "closed") return pill("No longer listed", "warn");
  return pill("Listing not checked");
}

function component(it, name) {
  return (it.components || []).find((c) => c.name === name) || null;
}

function eligibilityLine(it) {
  const c = component(it, "eligibility");
  const quote = (it.facts || {}).year_quote;
  return [c ? c.detail : "eligibility not assessed", quote ? `“${quote}”` : null].filter(Boolean).join(" · ");
}

function reasons(entry, it) {
  if (Array.isArray(entry.reasons) && entry.reasons.length) return entry.reasons.slice(0, 3);
  return (it.components || []).filter((c) => (c.points || 0) > 0)
    .sort((a, b) => b.points - a.points).slice(0, 3).map((c) => c.detail);
}

export function render(ctx) {
  const d = ctx.data;
  const o = d && d.schema === 2 ? d.opportunities : null;
  if (!o) return emptyState("No opportunity data yet. It appears after the next build (build.py --now).");
  const items = Array.isArray(o.items) ? o.items : [];
  const view = h("div", { class: "content" },
    ctx.canPost ? null
      : h("p", { class: "notice" }, "This copy is read-only. Give verdicts from http://127.0.0.1:8765 on the Mac."),
    shortlist(o, items, ctx));
  const listHost = h("div", { class: "list-host" });
  const counts = o.counts || {};
  const tabList = () => tabs(LISTS.map((l) => ({ id: l.id, label: `${l.label} (${counts[l.id] || 0})` })), selected, (id) => {
    selected = id;
    drawList();
  });
  function drawList() {
    listHost.textContent = "";
    const list = LISTS.find((l) => l.id === selected);
    const rows = items.filter((it) => it.dest === list.dest).sort(byScore);
    listHost.append(tabList(), rows.length
      ? h("div", { class: "rows" }, ...rows.map((it) => row(it, ctx, VERDICT_LISTS.includes(list.id))))
      : emptyState(`Nothing in ${list.label} right now. Postings the scout routes there appear here.`));
    const sel = listHost.querySelector('.tab[aria-selected="true"]');
    if (sel && document.activeElement && document.activeElement.classList.contains("tab")) sel.focus();
  }
  drawList();
  view.append(section("Lists", listHost));
  return view;
}

// ---------- shortlist ----------

function shortlist(o, items, ctx) {
  const byId = new Map(items.map((it) => [it.id, it]));
  const entries = (o.shortlist || []).map((s) => (typeof s === "string" ? { id: s } : s || {}))
    .map((s) => ({ s, it: byId.get(s.id) || s })).filter(({ it }) => it && it.role);
  if (!entries.length) {
    return section("Shortlist", emptyState("No shortlist yet. Browse the lists below."));
  }
  return section(`Shortlist (${entries.length})`, h("div", { class: "cards" }, ...entries.map(({ s, it }) => {
    const href = safeHref(it.link);
    return h("article", { class: "card shortlist-card" },
      h("span", { class: "eyebrow" }, [it.kind, it.company].filter(Boolean).join(" · ")),
      h("h3", {}, it.role),
      h("span", { class: "chips" }, pill(`Score ${it.score ?? "—"}`, "accent"), listingPill(it)),
      h("ul", { class: "reasons", role: "list" }, ...reasons(s, it).map((r) => h("li", {}, r))),
      h("p", { class: "notice" }, eligibilityLine(it)),
      h("p", { class: "notice" }, deadlineText(it)),
      href ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, "Open the posting") : null,
      verdictActions(ctx, it.id || s.id, it.role));
  })));
}

// ---------- one row of a list ----------

function row(it, ctx, withVerdicts) {
  const href = safeHref(it.link);
  const facts = it.facts || {};
  const seen = parseISO(it.first_seen);
  const summary = h("span", { class: "opp-summary" },
    pill(String(it.score ?? "—"), "accent"),
    h("span", { class: "text" }, it.role || "(no title)",
      h("span", { class: "sub" }, [it.company, it.kind, deadlineText(it), seen ? `first seen ${ago(seen)}` : null]
        .filter(Boolean).join(" · "))),
    listingPill(it));
  const comps = (it.components || []).map((c) => [c.name, String(c.points ?? 0), c.detail || ""]);
  const flags = Array.isArray(facts.red_flags) && facts.red_flags.length ? facts.red_flags.join(", ") : null;
  const ex = expander(summary,
    facts.summary ? h("p", {}, facts.summary) : null,
    details([["Eligibility", eligibilityLine(it)], ["Verdict", it.verdict], ["Red flags", flags],
             ["Location", facts.location], ["Pay", facts.pay_text], ["Start", facts.start_text]]),
    comps.length ? h("div", { class: "table-wrap" }, table(["Component", "Points", "Detail"], comps, `Score breakdown for ${it.role}`))
      : h("p", { class: "notice" }, "No score breakdown."),
    href ? h("a", { href, target: "_blank", rel: "noopener noreferrer" }, "Open the posting") : null);
  const actions = withVerdicts ? verdictActions(ctx, it.id, it.role) : null;
  return actions ? h("div", { class: "opp-row" }, ex, actions) : ex;
}
