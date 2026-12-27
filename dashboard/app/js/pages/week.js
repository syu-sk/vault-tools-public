// Week (proposal §4.4, §4.8): seven day columns on desktop, a vertical list on narrow screens. Each day
// has its pressure pill, committed and free hours, and a timeline from the working-window start to its end:
// required entries solid, optional ones outlined, cancelled ones struck through with the word "Cancelled".
// Below: the runway table. In the reading and exam periods, every remaining exam with days left and the
// free hours before it comes first. Last: the month calendar (calendar.js, proposal 2026-12-12-dashboard-calendar).
import { h, pill, countdownCard, pressurePill, timelineRow, table, emptyState, section } from "../components.js";
import { calendarSection } from "../calendar.js";
import { parseISO, countdown, weekdayDate, shortDate, clock, timeRange, hours, vaultToday, withModule, stripModule } from "../format.js";

const SLOT_MINUTES = 15;

function minutes(hhmm) {
  const [h_, m] = (hhmm || "0:0").split(":").map(Number);
  return h_ * 60 + m;
}

export function render(ctx) {
  const d = ctx.data;
  if (!d || d.schema !== 2 || !d.week) {
    return emptyState("No week data yet. It appears after the next build (build.py --now).");
  }
  const w = d.week;
  const now = new Date();
  return h("div", { class: "content" },
    h("p", { class: "dayline" }, h("strong", {}, w.label), ` · ${weekdayDate(w.starts)} – ${weekdayDate(w.ends)}`),
    w.exams_left ? examsLeft(w, now) : null,
    section("This week", days(w, now)),
    section("Runway", runway(w, now)),
    calendarSection(d));
}

// ---------- exams left (reading and exam periods) ----------

function examsLeft(w, now) {
  const cards = w.exams_left.map((r) => {
    const when = parseISO(r.when);
    const date = r.when.slice(0, 10);
    return countdownCard({
      eyebrow: r.module || "Exam", title: stripModule(r.module, r.title),
      count: r.time_known ? countdown(when, now) : null,
      noCount: r.time_known ? "Not known yet" : `${Math.max(0, Math.ceil(r.days_left))} days`,
      meta: [[weekdayDate(date), r.time_known ? clock(date, r.when.slice(11, 16)) : "time not known"].join(" · "),
             `${hours(r.free_hours_before)} free before`],
      chips: r.unknowns && r.unknowns.length ? [pill(`Not known yet: ${r.unknowns.join(", ")}`, "warn")] : [],
    });
  });
  return section(`Exams left (${cards.length})`, cards.length
    ? h("div", { class: "cards" }, ...cards)
    : emptyState("No exams left on the agenda."));
}

// ---------- the seven days ----------

function days(w, now) {
  const today = vaultToday(now);
  const [winStart, winEnd] = (w.window || ["08:00", "22:00"]).map(minutes);
  const slots = Math.max(1, Math.ceil((winEnd - winStart) / SLOT_MINUTES));
  const grid = h("div", { class: "weekgrid" });
  for (const day of w.days) grid.append(dayCard(day, day.date === today, winStart, winEnd, slots));
  return grid;
}

function blockLabel(b) {
  return withModule(b.module, b.title);
}

function dayCard(day, isToday, winStart, winEnd, slots) {
  const head = h("div", { class: "day-head" },
    h("h3", {}, weekdayDate(day.date)),
    h("span", { class: "day-pills" }, isToday ? pill("Today", "accent") : null, pressurePill(day.pressure, day.exam_day)));
  const stats = h("p", { class: "day-stats" }, `${hours(day.committed_hours)} committed · ${hours(day.free_hours)} free`);
  return h("article", { class: `day${isToday ? " today" : ""}`, "aria-label": weekdayDate(day.date) },
    head, stats,
    dayGrid(day, winStart, winEnd, slots),
    dayList(day),
    dueList(day),
    allDayList(day));
}

/** Desktop: blocks placed on a grid of 15-minute rows covering the working window. */
function dayGrid(day, winStart, winEnd, slots) {
  const lanes = [];
  const placed = [];
  for (const b of day.blocks) {
    const s = Math.max(minutes(b.start), winStart);
    const e = Math.min(minutes(b.end), winEnd);
    if (e <= s) continue;
    let lane = lanes.findIndex((end) => end <= s);
    if (lane < 0) { lane = lanes.length; lanes.push(e); } else lanes[lane] = e;
    placed.push({ b, s, e, lane });
  }
  const g = h("div", { class: "daygrid", "aria-hidden": "true" });
  g.style.setProperty("--slots", String(slots));
  g.style.setProperty("--lanes", String(Math.max(1, lanes.length)));
  const row = (m) => Math.round((m - winStart) / SLOT_MINUTES) + 1;
  for (const [a, b] of day.free_blocks) {
    const s = minutes(a), e = minutes(b);
    const el = h("div", { class: "free" }, e - s >= 60 ? `Free ${hours((e - s) / 60)}` : "");
    el.style.gridRow = `${row(s)} / ${Math.max(row(e), row(s) + 1)}`;
    g.append(el);
  }
  for (const { b, s, e, lane } of placed) {
    const cls = ["block", b.required ? "required" : "optional", b.status !== "active" ? "inactive" : "",
                 b.status === "cancelled" ? "cancelled" : "", b.kind === "exam" ? "exam" : ""].filter(Boolean).join(" ");
    const el = h("div", { class: cls, title: `${b.start}–${b.end} ${blockLabel(b)}${b.status !== "active" ? ` (${b.status})` : ""}` },
      h("span", { class: "block-time" }, b.start),
      h("span", { class: "block-title" }, blockLabel(b)),
      b.status === "cancelled" ? h("span", { class: "block-note" }, "Cancelled") : null);
    el.style.gridRow = `${row(s)} / ${Math.max(row(e), row(s) + 1)}`;
    el.style.gridColumn = String(lane + 1);
    g.append(el);
  }
  return h("div", { class: "daygrid-wrap" },
    h("span", { class: "axis" }, clock(day.date, toHHMM(winStart))), g, h("span", { class: "axis" }, clock(day.date, toHHMM(winEnd))));
}

function toHHMM(m) {
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
}

/** Narrow screens: the same blocks as timeline rows, and the free blocks in one line. */
function dayList(day) {
  const rows = day.blocks.map((b) => {
    const pills = [];
    if (b.kind === "exam") pills.push(pill("Exam", "alert"));
    if (!b.required && b.status === "active") pills.push(pill("Optional"));
    if (b.status === "cancelled") pills.push(pill("Cancelled"));
    else if (b.status !== "active") pills.push(pill(b.status));
    return timelineRow({ time: clock(day.date, b.start), title: blockLabel(b),
      sub: [b.end_given ? `until ${clock(day.date, b.end)}` : null, b.venue, b.status !== "active" ? b.reason : null],
      pills, cancelled: b.status === "cancelled" });
  });
  const free = day.free_blocks.map(([a, b]) => timeRange(day.date, a, b)).join(", ");
  return h("div", { class: "daylist" },
    rows.length ? h("ul", { class: "timeline", role: "list" }, ...rows) : h("p", { class: "notice" }, "No timed entries."),
    h("p", { class: "notice" }, free ? `Free: ${free}` : "No free time in the working window."));
}

function dueList(day) {
  if (!day.deadlines.length) return null;
  return h("ul", { class: "day-due", role: "list", "aria-label": "Due" },
    ...day.deadlines.map((x) => h("li", {}, pill("Due", "warn"), " ",
      x.time ? `${clock(day.date, x.time)} ` : "", withModule(x.module, x.title))));
}

function allDayList(day) {
  if (!day.all_day.length) return null;
  return h("ul", { class: "day-due", role: "list", "aria-label": "All day" },
    ...day.all_day.map((x) => h("li", { class: x.status === "cancelled" ? "cancelled" : null },
      x.status === "cancelled" ? pill("Cancelled") : (x.required ? null : pill("Optional")), " ",
      h("span", { class: "title" }, withModule(x.module, x.title)))));
}

// ---------- runway ----------

const KIND_WORDS = { exam: "Exam", deadline: "Deadline", assessment: "Assessment", assignment: "Canvas" };

function runway(w, now) {
  if (!w.runway.length) {
    return emptyState("Nothing ahead. Exams, Canvas assignments and required deadlines from the ledger appear here with the free hours before each.");
  }
  const rows = w.runway.map((r) => {
    const date = r.when.slice(0, 10);
    const when = r.time_known ? `${shortDate(date)}, ${clock(date, r.when.slice(11, 16))}` : shortDate(date);
    return [
      h("span", { class: "cell-what" }, pill(KIND_WORDS[r.kind] || r.kind, r.kind === "exam" ? "alert" : "neutral"), " ",
        stripModule(r.module, r.title)),
      r.module || "—",
      when,
      r.days_left < 1 ? "under 1" : r.days_left.toFixed(1),
      hours(r.free_hours_before),
    ];
  });
  return h("div", { class: "table-wrap" },
    table(["What", "Module", "When", "Days left", "Free hours before"], rows, "Runway: what is due, and the free hours before it"));
}
