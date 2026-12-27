// Month calendar under the Week page (proposal 2026-12-12-dashboard-calendar). Reads data.json's agenda
// (14 days back, 60 ahead). Each day shows type-coloured dots and, on wide screens, its first titles;
// a day opens a popup with its entries. Display only: it sends nothing to the server, so the export draws it the same.
// Entry titles partly come from email: text nodes only.
import { h, pill, button, icon, agendaRow, dialog, section, emptyState } from "./components.js";
import { vaultToday, addDays, weekdayDate, withModule, stripModule } from "./format.js";

// The type always decides the colour (the user, 12 Dec 2026); a manual entry keeps it and gets a ring.
const CATEGORY_OF = {
  class: "class", exam: "exam", deadline: "deadline", assessment: "deadline", event: "event",
  holiday: "holiday", admin: "admin", expected: "admin",
};
const ORDER = ["exam", "deadline", "event", "holiday", "admin", "class"];
const WORDS = { exam: "Exam", deadline: "Deadline", event: "Event", holiday: "Holiday", admin: "Other", class: "Class" };
const PLURAL = { exam: "exams", deadline: "deadlines", event: "events", holiday: "holidays", admin: "other items",
                 class: "classes" };
const HIDDEN_STATUS = ["cancelled", "done", "skipped", "superseded"];
const MAX_DOTS = 4;
const MAX_TITLES = 2;
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function category(e) {
  return CATEGORY_OF[e && e.kind] || "admin";
}

function isManual(e) {
  return e && e.source_type === "manual";
}

function shown(e) {
  return !HIDDEN_STATUS.includes(e.status);
}

function rank(e) {
  return ORDER.indexOf(category(e));
}

// ---------- dates (YYYY-MM-DD strings; the vault's calendar) ----------

function parts(key) {
  const [y, m, d] = key.split("-").map(Number);
  return { y, m, d };
}

function monthKey(key) {
  return key.slice(0, 7);
}

function shiftMonth(mk, n) {
  const { y, m } = parts(`${mk}-01`);
  const t = new Date(Date.UTC(y, m - 1 + n, 1));
  return t.toISOString().slice(0, 7);
}

function weekdayIndex(key) {  // Monday = 0
  const { y, m, d } = parts(key);
  return (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
}

function monthTitle(mk) {
  const { y, m } = parts(`${mk}-01`);
  return new Date(Date.UTC(y, m - 1, 15)).toLocaleDateString(undefined, { month: "long", year: "numeric", timeZone: "UTC" });
}

// ---------- state kept while the page is open ----------

let shownMonth = null;

// ---------- section ----------

export function calendarSection(d) {
  const agenda = (d && d.agenda) || [];
  if (!agenda.length) return section("Calendar", emptyState("No agenda yet. The calendar appears after the next build."));
  const byDate = new Map(agenda.map((day) => [day.date, day.entries || []]));
  const first = agenda[0].date;
  const last = agenda[agenda.length - 1].date;
  const today = vaultToday();
  const minMonth = monthKey(first);
  const maxMonth = monthKey(last);
  if (!shownMonth || shownMonth < minMonth || shownMonth > maxMonth) {
    shownMonth = today >= first && today <= last ? monthKey(today) : minMonth;
  }
  const host = h("div", { class: "calendar" });
  const ctx = { byDate, first, last, today, minMonth, maxMonth };
  draw(host, ctx);
  return section("Calendar", host, legend());
}

function draw(host, c, animate = false) {
  const refocus = host.contains(document.activeElement) ? (document.activeElement.getAttribute("aria-label") || document.activeElement.textContent) : null;
  host.textContent = "";
  const prev = button(icon("back"), { variant: "quiet", class: "btn btn-quiet btn-icon", "aria-label": "Previous month",
    disabled: shownMonth <= c.minMonth, onClick: () => { shownMonth = shiftMonth(shownMonth, -1); draw(host, c, true); } });
  const next = button(icon("next"), { variant: "quiet", class: "btn btn-quiet btn-icon", "aria-label": "Next month",
    disabled: shownMonth >= c.maxMonth, onClick: () => { shownMonth = shiftMonth(shownMonth, 1); draw(host, c, true); } });
  const todayBtn = button("Today", { variant: "quiet",
    onClick: () => { shownMonth = c.today >= c.first && c.today <= c.last ? monthKey(c.today) : c.minMonth; draw(host, c, true); } });
  host.append(h("div", { class: "cal-head" },
    h("p", { class: "cal-month", "aria-live": "polite" }, monthTitle(shownMonth)),
    h("span", { class: "cal-nav" }, prev, todayBtn, next)));

  const grid = h("div", { class: `cal-grid${animate ? " fade-in" : ""}`, role: "grid", "aria-label": monthTitle(shownMonth) },
    ...WEEKDAYS.map((w) => h("span", { class: "cal-weekday", role: "columnheader" }, w)));
  const start = addDays(`${shownMonth}-01`, -weekdayIndex(`${shownMonth}-01`));
  const nextMonth = shiftMonth(shownMonth, 1);
  let key = start;
  do {
    for (let i = 0; i < 7; i += 1) {
      grid.append(dayCell(key, c));
      key = addDays(key, 1);
    }
  } while (key < `${nextMonth}-01`);
  host.append(grid);
  if (refocus) {  // keep keyboard focus on the month button that was pressed
    const again = [...host.querySelectorAll(".cal-nav button")].find((b) => b.getAttribute("aria-label") === refocus || b.textContent === refocus);
    if (again && !again.disabled) again.focus();
  }
}

function dayCell(key, c) {
  const inMonth = monthKey(key) === shownMonth;
  const num = h("span", { class: "cal-num" }, String(parts(key).d));
  if (!c.byDate.has(key)) {
    return h("div", { class: `cal-day muted nodata${inMonth ? "" : " outside"}`, title: "No data for this day", role: "gridcell" }, num);
  }
  const entries = c.byDate.get(key).filter(shown).slice().sort((a, b) => rank(a) - rank(b));
  const dots = entries.slice(0, MAX_DOTS).map((e) => h("span", {
    class: `cal-dot${isManual(e) ? " manual" : ""}`, "data-cat": category(e) }));
  const extra = entries.length > MAX_DOTS ? h("span", { class: "cal-extra" }, `+${entries.length - MAX_DOTS}`) : null;
  const titled = entries.filter((e) => category(e) !== "class");
  const titles = titled.slice(0, MAX_TITLES).map((e) => h("span", { class: "cal-title", "data-cat": category(e) },
    withModule(e.module, stripModule(e.module, e.title))));
  const more = titled.length > MAX_TITLES ? h("span", { class: "cal-more" }, `+${titled.length - MAX_TITLES} more`) : null;
  const cls = ["cal-day", inMonth ? "" : "outside", key === c.today ? "today" : ""].filter(Boolean).join(" ");
  const cell = h("button", { type: "button", class: cls, role: "gridcell", "aria-label": ariaLabel(key, entries),
    "data-date": key },
    num, h("span", { class: "cal-dots", "aria-hidden": "true" }, ...dots, extra),
    h("span", { class: "cal-titles", "aria-hidden": "true" }, ...titles, more));
  cell.addEventListener("click", () => openDay(key, c, cell));
  return cell;
}

function ariaLabel(key, entries) {
  if (!entries.length) return `${weekdayDate(key)}: nothing`;
  const counts = {};
  for (const e of entries) counts[category(e)] = (counts[category(e)] || 0) + 1;
  const words = ORDER.filter((k) => counts[k]).map((k) => `${counts[k]} ${counts[k] === 1 ? WORDS[k].toLowerCase() : PLURAL[k]}`);
  return `${weekdayDate(key)}: ${words.join(", ")}`;
}

// ---------- popup ----------

function sortByTime(a, b) {
  if (!a.start && b.start) return -1;
  if (a.start && !b.start) return 1;
  return (a.start || "").localeCompare(b.start || "") || rank(a) - rank(b);
}

function dayBody(key, c) {
  const entries = (c.byDate.get(key) || []).slice().sort(sortByTime);
  if (!entries.length) return [h("p", { class: "empty" }, "Nothing on this day.")];
  return [h("ul", { class: "timeline cal-popup", role: "list" }, ...entries.map((e) => {
    const row = agendaRow(e, key);
    const tags = h("span", { class: "cal-tags" },
      h("span", { class: "cal-tag" }, h("span", { class: `cal-dot${isManual(e) ? " manual" : ""}`, "data-cat": category(e), "aria-hidden": "true" }),
        " ", WORDS[category(e)]),
      isManual(e) ? pill("Added by you") : null);
    row.append(tags);
    return row;
  }))];
}

function openDay(key, c, returnTo) {
  let current = key;
  const body = h("div", { class: "cal-day-body" }, ...dayBody(current, c));
  const prev = button("Previous day", { variant: "quiet", onClick: () => go(-1) });
  const next = button("Next day", { variant: "quiet", onClick: () => go(1) });
  const d = dialog({ title: weekdayDate(current), body: [body], actions: [prev, next] });
  const title = d.querySelector("#dialog-title");
  function sync() {
    prev.disabled = current <= c.first;
    next.disabled = current >= c.last;
  }
  function go(n) {
    const to = addDays(current, n);
    if (to < c.first || to > c.last) return;
    current = to;
    title.textContent = weekdayDate(current);
    body.textContent = "";
    body.append(...dayBody(current, c));
    body.classList.remove("fade-in");
    void body.offsetWidth;  // restart the fade
    body.classList.add("fade-in");
    sync();
  }
  sync();
  d.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") { ev.preventDefault(); go(-1); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); go(1); }
  });
  d.addEventListener("close", () => { if (returnTo && returnTo.isConnected) returnTo.focus(); });
}

// ---------- legend ----------

function legend() {
  return h("p", { class: "cal-legend" },
    ...ORDER.map((k) => h("span", { class: "cal-tag" }, h("span", { class: "cal-dot", "data-cat": k, "aria-hidden": "true" }), " ", WORDS[k])),
    h("span", { class: "cal-tag" }, h("span", { class: "cal-dot manual", "data-cat": "event", "aria-hidden": "true" }), " Added by you"),
    h("span", { class: "cal-note" }, "Faint dots are classes."));
}
