// Home (proposal §4.4, §4.8): header line, Next up, Needs you, Today and Tomorrow, What changed, quick add,
// latest brief (proposal 2026-12-12-dashboard-home-brief-and-fixes).
import { h, pill, button, countdownCard, agendaRow, timeline, emptyState, toast, dialog, details, section, expander, table, sentTick, safeHref } from "../components.js";
import {
  instant, parseISO, countdown, weekdayDate, longDate, timeRange, clock, ago, hours,
  vaultToday, addDays, unknownList, withModule, obsidianLink, stripModule,
} from "../format.js";
import { verdictActions } from "./opportunities.js";
import { loadStudy, readinessLine } from "./study.js";

const NOW_LIMIT = 4;
const CHANGES_HOURS = 48;
const DEADLINE_KINDS = ["deadline", "assessment"];
const EXAMS_SHEET = "Schedule/Exams.md";
const EVENTS_PAGE = "Schedule/Upcoming Events.md";
const CHANGES_PAGE = "Schedule/Changes.md";

export function render(ctx) {
  const d = ctx.data;
  if (!d || d.schema !== 2) {
    return emptyState("No dashboard data yet. It appears after the next build (build.py --now).");
  }
  const now = new Date();
  return h("div", { class: "content" },
    dayLine(d, now),
    nextUp(d, now),
    needsYou(d, ctx),
    timelines(d, now),
    whatChanged(d, now, ctx),
    studyReadiness(ctx),
    quickAdd(ctx),
    latestBrief(d));
}

// ---------- study readiness (study-engine-v3 §4.5; local page only, never in the export) ----------

function studyReadiness(ctx) {
  if (ctx.readOnly) return null;
  const host = h("p", { class: "notice study-readiness" });
  loadStudy().then((data) => {
    const mods = (data.modules || []).filter((m) => m.active);
    if (!mods.length) return;
    host.append(h("strong", {}, "Study readiness: "),
      mods.map((m) => `${m.module} ${readinessLine(m.readiness)}`).join("; "), " ",
      h("a", { href: "#/study" }, "Practise"));
  }).catch(() => { /* the server is not running: no line */ });
  return host;
}

// ---------- header line ----------

function upcomingExams(d, now) {
  const out = [];
  for (const day of d.agenda || []) {
    for (const e of day.entries) {
      if (e.kind !== "exam" || e.status !== "active") continue;
      const end = instant(day.date, e.end || e.start, !e.start);
      if (end && end >= now) out.push({ date: day.date, e });
    }
  }
  return out;
}

function dayLine(d, now) {
  const p = d.period || {};
  const parts = [h("strong", {}, longDate(now))];
  if (p.name === "teaching" && p.week !== null && p.week !== undefined) parts.push(` · Week ${p.week}`);
  if (p.name === "reading" || p.name === "exam") {
    const n = upcomingExams(d, now).length;
    parts.push(` · Exams: ${n} left`);
  }
  return h("p", { class: "dayline" }, ...parts);
}

// ---------- Next up ----------

function nextUp(d, now) {
  const cards = (d.now || []).slice(0, NOW_LIMIT).map((c) => nowCard(c, d, now));
  const empty = d.period && d.period.name === "vacation"
    ? "Nothing coming up. Opportunities with a deadline and the next semester's start appear here."
    : "No exams or required deadlines in the next 14 days. Exams first, then required deadlines, appear here.";
  return section("Next up", cards.length ? h("div", { class: "cards" }, ...cards) : emptyState(empty));
}

function nowCard(c, d, now) {
  const examPeriod = d.period && d.period.name === "exam";
  if (c.kind === "opportunity") {
    return countdownCard({
      eyebrow: c.company ? `Opportunity · ${c.company}` : "Opportunity",
      title: c.title, count: countdown(instant(c.date, null, true), now),
      meta: [`Deadline ${weekdayDate(c.date)}`],
      href: safeHref(c.link), label: `${c.title}, ${c.company || ""}, deadline ${weekdayDate(c.date)}`,
    });
  }
  if (c.kind === "semester_start") {
    return countdownCard({
      eyebrow: "Calendar", title: c.title,
      count: c.date ? countdown(instant(c.date, null), now) : null,
      meta: [c.date ? weekdayDate(c.date) : "Not on the academic calendar yet"],
      chips: c.date ? [] : [pill("Not known yet: date", "warn")],
    });
  }
  const isDeadline = DEADLINE_KINDS.includes(c.kind);
  const when = instant(c.date, c.start, isDeadline);
  const time = c.start ? (isDeadline ? `due ${clock(c.date, c.start)}` : timeRange(c.date, c.start, c.end)) : "";
  const chips = [];
  if (c.kind === "exam") chips.push(pill("Exam", "alert"));
  else chips.push(pill("Due", "warn"));
  if (c.unknowns && c.unknowns.length) chips.push(pill(`Not known yet: ${unknownList(c.unknowns)}`, "warn"));
  const meta = [[weekdayDate(c.date), time].filter(Boolean).join(" · "), c.venue];
  if (examPeriod && c.free_hours_before !== null && c.free_hours_before !== undefined) {
    meta.push(`${hours(c.free_hours_before)} free before`);
  }
  const title = stripModule(c.module, c.title);
  return countdownCard({
    eyebrow: c.module || c.kind, title, count: when && c.date ? countdown(when, now) : null, meta, chips,
    onClick: () => itemDialog(c), label: `${withModule(c.module, c.title)}, ${weekdayDate(c.date)}. Details`,
  });
}

function itemDialog(c) {
  const exam = c.kind === "exam";
  dialog({
    title: withModule(c.module, c.title),
    body: [details([
      ["What", c.kind],
      ["Date", weekdayDate(c.date)],
      ["Time", timeRange(c.date, c.start, c.end) || "not stated"],
      ["Venue", c.venue || "not stated"],
      ["Not known yet", c.unknowns && c.unknowns.length ? unknownList(c.unknowns) : null],
      ["Known facts", c.facts_count ? String(c.facts_count) : null],
      ["Free hours before", c.free_hours_before !== null && c.free_hours_before !== undefined ? hours(c.free_hours_before) : null],
      ["Source", c.source],
    ])],
    actions: [h("a", { class: "btn btn-primary", href: obsidianLink(exam ? EXAMS_SHEET : EVENTS_PAGE) },
      exam ? "Open the exam sheet" : "Open in Obsidian")],
  });
}

// ---------- Needs you ----------

function needsYou(d, ctx) {
  const items = (d.needs_you || []).filter((n) => n.type !== "unknown");
  const rows = items.map((n) => needRow(n, ctx)).filter(Boolean);
  const body = rows.length
    ? h("div", { class: "rows" }, ...rows)
    : emptyState("Nothing needs you. Held questions, unconfirmed deadlines, emails that could not be read and shortlist verdicts appear here.");
  const extra = !ctx.canPost && rows.length
    ? h("p", { class: "notice" }, "This copy is read-only. Answer from http://127.0.0.1:8765 on the Mac.") : null;
  return section(`Needs you (${rows.length})`, extra, body);
}

function sendFrom(row, obj, ctx, okText) {
  const controls = row.querySelectorAll("button, input");
  controls.forEach((c) => { c.disabled = true; });
  ctx.post(obj).then(() => {
    toast(okText, "info");
  }).catch((e) => {
    controls.forEach((c) => { c.disabled = false; });
    toast(`Not sent: ${e.message}`, "alert", 9000);
  });
}

function needRow(n, ctx) {
  if (n.type === "question") {
    const row = h("div", { class: "row" });
    const text = h("span", { class: "text" }, n.text, n.asked ? h("span", { class: "sub" }, `Asked ${ago(parseISO(n.asked))}`) : null);
    row.append(text);
    if (ctx.canPost) {
      const always = n.can_always ? h("input", { type: "checkbox", id: `always-${n.question_id}` }) : null;
      const yes = button("Yes", { variant: "primary", "data-post": "answer",
        onClick: () => sendFrom(row, { type: "answer", question_id: n.question_id, value: "yes", always: !!(always && always.checked) }, ctx, "Answer sent: yes.") });
      const no = button("No", { variant: "quiet", "data-post": "answer",
        onClick: () => sendFrom(row, { type: "answer", question_id: n.question_id, value: "no", always: false }, ctx, "Answer sent: no.") });
      row.append(h("span", { class: "actions" }, yes, no,
        always ? h("label", { class: "check", for: `always-${n.question_id}` }, always, "always") : null));
    }
    return row;
  }
  if (n.type === "confirm_done") {
    const row = h("div", { class: "row" });
    row.append(h("span", { class: "text" }, `${withModule(n.module, n.title)}: done?`,
      h("span", { class: "sub" }, `Was due ${weekdayDate(n.date)}`)));
    if (ctx.canPost) {
      row.append(h("span", { class: "actions" },
        button("Done", { variant: "primary", "data-post": "done",
          onClick: () => sendFrom(row, { type: "done", item_id: n.item_id }, ctx, "Marked done.") }),
        button("Skip", { variant: "quiet", "data-post": "skip",
          onClick: () => sendFrom(row, { type: "skip", item_id: n.item_id }, ctx, "Marked skipped.") })));
    }
    return row;
  }
  if (n.type === "unread_email") {
    const from = [n.from_name, n.received ? `received ${weekdayDate((n.received || "").slice(0, 10))}` : null].filter(Boolean).join(", ");
    return h("div", { class: "row" }, pill("Could not read", "warn"),
      h("span", { class: "text" }, n.header || "(no subject)", from ? h("span", { class: "sub" }, from) : null));
  }
  if (n.type === "verdict") {
    return h("div", { class: "row" }, pill("Verdict wanted", "info"),
      h("span", { class: "text" }, [n.title, n.company].filter(Boolean).join(" — ")),
      h("a", { href: "#/opportunities" }, "Open Opportunities"),
      verdictActions(ctx, n.posting_id, n.title));
  }
  return null;
}

// ---------- Today and Tomorrow ----------

function dayTimeline(title, day, emptyText) {
  const rows = day ? day.entries.map((e) => agendaRow(e, day.date)) : [];
  return section(title, timeline(rows, emptyText));
}

function timelines(d, now) {
  const byDate = new Map((d.agenda || []).map((day) => [day.date, day]));
  const today = vaultToday(now);
  if (d.period && d.period.name === "exam") {
    const examDays = [...new Set(upcomingExams(d, now).map((x) => x.date))].sort().slice(0, 2);
    if (examDays.length) {
      return h("div", { class: "timelines" }, ...examDays.map((date) =>
        dayTimeline(date === today ? "Today (exam day)" : `Exam day · ${weekdayDate(date)}`, byDate.get(date), "")));
    }
  }
  const tomorrow = addDays(today, 1);
  return h("div", { class: "timelines" },
    dayTimeline("Today", byDate.get(today), "Nothing on the agenda today. Classes, events, deadlines and expected items appear here in time order."),
    dayTimeline("Tomorrow", byDate.get(tomorrow), "Nothing on the agenda tomorrow."));
}

// ---------- What changed ----------

function whatChanged(d, now, ctx) {
  const cutoff = now.getTime() - CHANGES_HOURS * 3600000;
  const recent = (d.changes || []).filter((c) => {
    const t = parseISO(c.ts);
    return t && t.getTime() >= cutoff;
  });
  const shown = recent.slice(0, 10);
  const rows = shown.map((c) => h("div", { class: "row" },
    c.held ? pill("Held", "info") : null,
    h("span", { class: "text" }, c.summary || "", h("span", { class: "sub" }, [c.source, ago(parseISO(c.ts), now)].filter(Boolean).join(" · ")))));
  const fullList = ctx && !ctx.readOnly
    ? h("a", { href: obsidianLink(CHANGES_PAGE) }, CHANGES_PAGE)
    : CHANGES_PAGE;
  const more = h("p", { class: "notice" },
    recent.length > shown.length ? `${recent.length - shown.length} more in the last 48 hours. ` : "",
    "Full list: ", fullList);
  return section("What changed (48 h)", rows.length
    ? h("div", { class: "rows" }, ...rows)
    : emptyState("No changes in the last 48 hours. Changes to the ledger, each with its source, appear here."), more);
}

// ---------- latest brief (proposal 2026-12-12-dashboard-home-brief-and-fixes) ----------
// The brief quotes emails: drawn as text nodes only (h() and strings), and no link is made clickable.

function latestBrief(d) {
  const b = d.latest_brief;
  if (!b || !b.text) return null;
  return section("Latest brief", expander([`Daily brief, ${b.timestamp}`], ...briefSections(b.text)));
}

// Each section of the brief folds on its own (the user, 23 Dec 2026). Study and Java start closed, the rest open.
// Works on any order and any heading names, so older briefs (Next up, New emails lower down) draw the same way.
const BRIEF_CLOSED = ["study", "java"];

function briefSections(text) {
  const out = [];
  let current = null;
  for (const block of briefBlocks(text)) {
    if (block.classList && block.classList.contains("brief-head")) {
      const name = block.firstChild ? String(block.firstChild.textContent).trim() : "";
      const summary = h("summary", {}, block);
      current = h("details", { class: "brief-section", open: !BRIEF_CLOSED.includes(name.toLowerCase()) }, summary,
        h("div", { class: "brief-body" }));
      out.push(current);
    } else if (current) {
      current.lastChild.append(block);
    } else {
      out.push(block);  // the italic first line, before any heading
    }
  }
  return out;
}

function inline(text) {
  const out = [];
  const re = /\*\*([^*]+)\*\*|\*([^*\s][^*]*)\*/g;
  let last = 0;
  let m;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(m[1] !== undefined ? h("strong", {}, m[1]) : h("em", {}, m[2]));
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function cells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

function briefBlocks(text) {
  const blocks = [];
  const lines = text.split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const t = line.trim();
    if (!t) { i += 1; continue; }
    const head = t.match(/^\*\*([^*]+)\*\*(.*)$/) || t.match(/^#{1,6}\s+(.+?)()$/);
    if (head) {
      blocks.push(h("h3", { class: "brief-head" }, head[1].trim(),
        head[2].trim() ? h("span", { class: "sub" }, " ", head[2].trim()) : null));
      i += 1;
    } else if (t.startsWith("|")) {
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        const r = lines[i].trim();
        if (!/^[|\-:\s]+$/.test(r)) rows.push(cells(r).map(inline));
        i += 1;
      }
      if (rows.length) blocks.push(table(rows[0], rows.slice(1)));
    } else if (t.startsWith("- ")) {
      const items = [];
      while (i < lines.length && lines[i].trim().startsWith("- ")) {
        items.push(h("li", {}, ...inline(lines[i].trim().slice(2))));
        i += 1;
      }
      blocks.push(h("ul", {}, ...items));
    } else {
      blocks.push(h("p", {}, ...inline(t)));
      i += 1;
    }
  }
  return blocks;
}

// ---------- quick add ----------

function quickAdd(ctx) {
  if (!ctx.canPost) return null;
  const input = h("input", { class: "input", type: "text", maxlength: "300", id: "quick-add",
    placeholder: "Add something… e.g. “MA1001 consult Fri 3pm”", autocomplete: "off" });
  const add = button("Add", { variant: "primary", "data-post": "note" });
  const send = () => {
    const text = input.value.trim();
    if (!text) { input.focus(); return; }
    add.disabled = true;
    input.disabled = true;
    ctx.post({ type: "note", text }).then(() => {
      input.value = "";
      toast("Added to Inbox.md for the secretary.", "ok");
      add.after(sentTick("Added"));
    }).catch((e) => toast(`Not added: ${e.message}`, "alert", 9000))
      .finally(() => { add.disabled = false; input.disabled = false; });
  };
  add.addEventListener("click", send);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); send(); } });
  return section("Add",
    h("label", { class: "visually-hidden", for: "quick-add" }, "Add something for the secretary"),
    h("div", { class: "quickadd" }, input, add));
}
