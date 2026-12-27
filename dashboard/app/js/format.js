// Formatting: dates and times in the viewer's local time at load (proposal §4.5).
// The vault's dates and HH:MM times are Singapore time; they are turned into instants here.

const SGT_OFFSET = "+08:00";

export function instant(date, time, endOfDay = false) {
  if (!date) return null;
  const t = time || (endOfDay ? "23:59" : "00:00");
  const d = new Date(`${date}T${t}:00${SGT_OFFSET}`);
  return isNaN(d.getTime()) ? null : d;
}

export function parseISO(s) {
  if (!s) return null;
  const d = new Date(s);
  return isNaN(d.getTime()) ? null : d;
}

export function localDateKey(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function addDays(key, n) {
  const d = new Date(`${key}T12:00:00${SGT_OFFSET}`);
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

/** Today's date in Singapore (the vault's calendar), as YYYY-MM-DD. */
export function vaultToday(now = new Date()) {
  const sg = new Date(now.getTime() + 8 * 3600 * 1000);
  return sg.toISOString().slice(0, 10);
}

export function weekdayDate(date) {
  const d = instant(date, "12:00");
  if (!d) return date || "";
  return d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

/** "24 Nov" */
export function shortDate(date) {
  const d = instant(date, "12:00");
  if (!d) return date || "";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

export function longDate(now = new Date()) {
  return now.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
}

export function clock(date, time) {
  const d = instant(date, time);
  if (!d || !time) return "";
  return d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

export function timeRange(date, start, end) {
  if (!start) return "";
  const a = clock(date, start);
  return end ? `${a} – ${clock(date, end)}` : a;
}

/** "7 days", "1 day", "5 h", "40 min", "now", "passed" — the countdown on a Next up card. */
export function countdown(target, now = new Date()) {
  if (!target) return null;
  const ms = target.getTime() - now.getTime();
  if (ms < 0) return "now";
  const h = ms / 3600000;
  if (h >= 48) return `${Math.floor(h / 24)} days`;
  if (h >= 24) return "1 day";
  if (h >= 1) return `${Math.floor(h)} h`;
  return `${Math.max(1, Math.floor(ms / 60000))} min`;
}

export function ago(d, now = new Date()) {
  if (!d) return "never";
  const min = Math.round((now.getTime() - d.getTime()) / 60000);
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  const h = Math.round(min / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}

export function hours(h) {
  if (h === null || h === undefined) return "";
  return `${Number(h).toFixed(h >= 10 ? 0 : 1)} h`;
}

export const PERIOD_LABELS = {
  teaching: "Teaching", recess: "Recess week", reading: "Reading week", exam: "Exams", vacation: "Vacation",
};

export function periodLabel(p) {
  if (!p || !p.name) return "No period";
  return PERIOD_LABELS[p.name] || p.name;
}

const UNKNOWN_WORDS = { date: "date", start: "time", end: "end time", venue: "venue" };

export function unknownList(unknowns) {
  return (unknowns || []).map((u) => UNKNOWN_WORDS[u] || u).join(", ");
}

export function withModule(module, title) {
  title = title || "";
  if (module && !title.startsWith(module)) return `${module} ${title}`;
  return title;
}

/** The title without a leading module code ("CS1001A Practical Exam" -> "Practical Exam"). Only a whole
 *  word is taken off: "GENE1001/GEN1001 group report" keeps its full name. */
export function stripModule(module, title) {
  title = title || "";
  if (module && title.startsWith(`${module} `)) return title.slice(module.length).trim();
  return title;
}

export function obsidianLink(path) {
  return `obsidian://open?vault=vault&file=${encodeURIComponent(path)}`;
}
