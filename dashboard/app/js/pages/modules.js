// Modules (proposal §4.4, §4.8): a grid of module cards; a card opens that module's cockpit
// (#/modules/<code>): exam sheet, assessment components, upcoming and past items, notes and recent changes.
import { h, icon, pill, countdownCard, agendaRow, timeline, table, emptyState, section } from "../components.js";
import {
  instant, parseISO, countdown, weekdayDate, shortDate, timeRange, ago, vaultToday, addDays, unknownList,
  obsidianLink, stripModule,
} from "../format.js";

const EXAMS_SHEET = "Schedule/Exams.md";
const MODULES_FILE = "Schedule/Modules.md";
const UPCOMING_DAYS = 60;
const UPCOMING_LIMIT = 12;

function moduleOf(code) {
  return (code || "").split("/")[0];
}

export function render(ctx) {
  const d = ctx.data;
  if (!d || d.schema !== 2 || !Array.isArray(d.modules)) {
    return emptyState("No module data yet. It appears after the next build (build.py --now).");
  }
  const now = new Date();
  if (ctx.arg) {
    const m = d.modules.find((x) => x.code === ctx.arg);
    return m ? cockpit(m, d, now) : h("div", { class: "content" }, backLink(),
      emptyState(`No module called ${ctx.arg} this semester.`));
  }
  return grid(d, now);
}

// ---------- the grid ----------

function examCount(exam, now) {
  if (!exam) return null;
  return exam.start ? countdown(instant(exam.date, exam.start), now) : countdown(instant(exam.date, null), now);
}

function grid(d, now) {
  const cards = d.modules.map((m) => {
    const exam = m.next_exam;
    const meta = [];
    if (exam) meta.push(`${stripModule(m.code, exam.title)} · ${weekdayDate(exam.date)}`);
    meta.push(m.next_due ? `Next due: ${stripModule(m.code, m.next_due.title)}, ${weekdayDate(m.next_due.date)}` : "No deadline ahead");
    meta.push(`${m.notes.count} ${m.notes.count === 1 ? "note" : "notes"}`);
    if (m.components.length) {
      meta.push(`${m.components.length} components${m.weights_known ? "" : ", weights not known"}`);
    }
    const chips = [];
    if (m.overdue_count) chips.push(pill(`${m.overdue_count} overdue`, "alert"));
    if (exam && exam.unknowns.length) chips.push(pill(`Not known yet: ${unknownList(exam.unknowns)}`, "warn"));
    return countdownCard({
      eyebrow: m.code, title: m.name, count: examCount(exam, now), noCount: "No exam ahead",
      meta, chips, href: `#/modules/${encodeURIComponent(m.code)}`, label: `${m.code} ${m.name}. Open the module`,
    });
  });
  return h("div", { class: "content" },
    cards.length ? h("div", { class: "cards module-cards" }, ...cards)
      : emptyState("No modules. The semester's academic Canvas courses and the sections of Schedule/Modules.md appear here."));
}

// ---------- the cockpit ----------

function backLink() {
  return h("a", { class: "back", href: "#/modules" }, icon("back"), "All modules");
}

function cockpit(m, d, now) {
  const exam = m.next_exam;
  const count = examCount(exam, now);
  const head = h("div", { class: "cockpit-head" },
    backLink(),
    h("p", { class: "eyebrow" }, m.code),
    h("h2", { class: "cockpit-title" }, m.name),
    h("p", { class: "dayline" }, exam
      ? [h("strong", {}, count || "Date not known"), ` to ${stripModule(m.code, exam.title)} · ${weekdayDate(exam.date)}`]
      : "No exam ahead on the agenda."));
  const left = h("div", { class: "cockpit-col" }, examSheet(m), components(m), upcoming(m, d, now), past(m, d, now));
  const right = h("div", { class: "cockpit-col" }, notes(m), changes(m, d, now));
  return h("div", { class: "content" }, head, h("div", { class: "cockpit" }, left, right));
}

function examSheet(m) {
  const exam = m.next_exam;
  const sheet = m.exam_sheet;
  if (!exam) {
    return section("Exam sheet", emptyState(`No upcoming exam for ${m.code}. The next exam's sheet appears here once the ledger has it.`));
  }
  const facts = (sheet && sheet.facts) || [];
  const unknowns = (sheet && sheet.unknowns) || exam.unknowns || [];
  return section("Exam sheet", h("div", { class: "card" },
    h("h3", {}, stripModule(m.code, exam.title)),
    h("p", { class: "notice" }, [weekdayDate(exam.date), timeRange(exam.date, exam.start, exam.end) || "time not known",
                                 exam.venue || "venue not known"].join(" · ")),
    unknowns.length ? h("span", { class: "chips" }, pill(`Not known yet: ${unknownList(unknowns)}`, "warn")) : null,
    facts.length
      ? h("ul", { class: "facts", role: "list" }, ...facts.map((f) => h("li", {}, f.text,
          h("span", { class: "sub" }, [f.source, f.added ? shortDate(f.added) : null].filter(Boolean).join(", ")),
          f.unconfirmed ? pill("Unconfirmed", "warn") : null)))
      : h("p", { class: "notice" }, "No facts recorded for this exam yet."),
    h("a", { href: obsidianLink(EXAMS_SHEET) }, "Open Exams.md in Obsidian")));
}

const STATUS_WORDS = { past: ["Past", "neutral"], upcoming: ["Upcoming", "info"] };

function components(m) {
  if (!m.components.length) {
    return section("Assessment components", emptyState(`No components recorded for ${m.code}.`),
      h("a", { href: obsidianLink(MODULES_FILE) }, "Add them in Schedule/Modules.md"));
  }
  const rows = m.components.map((c) => {
    const [word, tone] = STATUS_WORDS[c.status] || ["Not dated", "neutral"];
    return [
      h("span", {}, c.name, c.notes ? h("span", { class: "sub" }, c.notes) : null),
      c.weight === null || c.weight === undefined ? "—" : `${c.weight}%`,
      c.date ? shortDate(c.date) : "—",
      pill(word, tone),
    ];
  });
  return section("Assessment components",
    h("div", { class: "table-wrap" }, table(["Component", "Weight", "Date", "Status"], rows, `${m.code} assessment components`)),
    h("a", { href: obsidianLink(MODULES_FILE) }, "Edit in Schedule/Modules.md"));
}

function moduleEntries(m, d, from, to) {
  const out = [];
  for (const day of d.agenda || []) {
    if (day.date < from || day.date > to) continue;
    for (const e of day.entries) {
      if (moduleOf(e.module) !== m.code || e.kind === "class") continue;
      out.push({ date: day.date, e });
    }
  }
  return out;
}

function upcoming(m, d, now) {
  const today = vaultToday(now);
  const list = moduleEntries(m, d, today, addDays(today, UPCOMING_DAYS));
  const rows = list.slice(0, UPCOMING_LIMIT).map(({ date, e }) => agendaRow(e, date, { dated: true }));
  const more = list.length > UPCOMING_LIMIT ? h("p", { class: "notice" }, `and ${list.length - UPCOMING_LIMIT} more`) : null;
  return section("Upcoming", timeline(rows, `Nothing for ${m.code} in the next ${UPCOMING_DAYS} days. Exams, deadlines and events from the agenda appear here (classes are on the Week page).`), more);
}

function past(m, d, now) {
  const today = vaultToday(now);
  const list = moduleEntries(m, d, "0000-00-00", addDays(today, -1)).reverse();
  const rows = list.map(({ date, e }) => agendaRow(e, date, { dated: true }));
  return section("Past 14 days", timeline(rows, `Nothing for ${m.code} in the last 14 days.`));
}

function notes(m) {
  const items = m.notes.items || [];
  const rows = items.map((n) => h("li", { class: "row" },
    h("a", { class: "text", href: obsidianLink(n.path) },
      n.track ? `${n.track[0].toUpperCase()}${n.track.slice(1)} · ` : "", n.title),
    h("span", { class: "sub" }, `Modified ${shortDate(n.modified)}`)));
  return section(`Notes (${items.length})`, rows.length
    ? h("ul", { class: "rows", role: "list" }, ...rows)
    : emptyState(`No notes for ${m.code} yet. Chapter, lecture and tutorial notes appear here.`));
}

function changes(m, d, now) {
  const ids = new Set();
  for (const day of d.agenda || []) {
    for (const e of day.entries) if (moduleOf(e.module) === m.code && e.id) ids.add(e.id);
  }
  const list = (d.changes || []).filter((c) => (c.item_id && ids.has(c.item_id)) || (c.summary || "").startsWith(m.code));
  const rows = list.slice(0, 10).map((c) => h("div", { class: "row" },
    c.held ? pill("Held", "info") : null,
    h("span", { class: "text" }, c.summary || "",
      h("span", { class: "sub" }, [c.source, ago(parseISO(c.ts), now)].filter(Boolean).join(" · ")))));
  return section("Recent changes", rows.length ? h("div", { class: "rows" }, ...rows)
    : emptyState(`No changes to ${m.code} in the last 14 days.`));
}
