// Components, each defined once (proposal §4.5): card, countdown card, timeline row, pill, table, tabs,
// button, toast, empty state, dialog. Pages are built only from these.
// Text is always set with textContent: data from email and job boards is untrusted and never parsed as HTML.
import { clock, timeRange, unknownList, withModule, shortDate } from "./format.js";

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, String(v));
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ICONS = {
  home: ["M3 11l9-7 9 7", "M5 10v10h14V10", "M10 20v-6h4v6"],
  week: ["M4 6h16v14H4z", "M4 10h16", "M9 3v4", "M15 3v4"],
  modules: ["M4 4h7v7H4z", "M13 4h7v7h-7z", "M4 13h7v7H4z", "M13 13h7v7h-7z"],
  opportunities: ["M4 8h16v12H4z", "M9 8V5h6v3", "M4 13h16"],
  study: ["M3 7l9-4 9 4-9 4z", "M7 9v5c0 2 10 2 10 0V9", "M21 7v6"],
  systems: ["M12 3v3", "M12 18v3", "M3 12h3", "M18 12h3", "M12 8a4 4 0 1 0 0 8a4 4 0 1 0 0-8"],
  theme: ["M12 3a9 9 0 1 0 0 18z", "M12 3a9 9 0 0 1 0 18"],
  refresh: ["M20 11a8 8 0 1 0-2.3 5.7", "M20 5v6h-6"],
  back: ["M15 6l-6 6 6 6"],
  next: ["M9 6l6 6-6 6"],
  emails: ["M3 6h18v12H3z", "M3 7l9 6 9-6"],
  more: ["M5 12h.01", "M12 12h.01", "M19 12h.01"],
};

export function icon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  for (const d of ICONS[name] || []) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

/** A labelled status pill. tone: ok | warn | alert | info | accent | neutral. Never colour alone. */
export function pill(text, tone = "neutral", title = null) {
  return h("span", { class: `pill${tone === "neutral" ? "" : ` pill-${tone}`}`, title }, text);
}

export function button(label, { variant = "quiet", onClick = null, ...attrs } = {}) {
  return h("button", { type: "button", class: `btn btn-${variant}`, onclick: onClick, ...attrs }, label);
}

export function card({ href = null, onClick = null, label = null, className = "" } = {}, ...children) {
  const cls = `card ${className}`.trim();
  if (href) return h("a", { class: cls, href, "aria-label": label, target: href.startsWith("http") ? "_blank" : null,
                            rel: href.startsWith("http") ? "noopener noreferrer" : null }, ...children);
  if (onClick) return h("button", { type: "button", class: cls, onclick: onClick, "aria-label": label }, ...children);
  return h("div", { class: cls }, ...children);
}

/** eyebrow (module or kind), title, count (big countdown) or null for "not known yet", meta lines, chips. */
export function countdownCard({ eyebrow, title, count, meta = [], chips = [], href = null, onClick = null, label = null,
                                noCount = "Not known yet" }) {
  return card({ href, onClick, label, className: "countdown" },
    h("span", { class: "eyebrow" }, eyebrow || ""),
    h("span", { class: "title" }, title || ""),
    count ? h("span", { class: "count" }, count) : h("span", { class: "count unknown" }, noCount),
    ...meta.filter(Boolean).map((m) => h("span", { class: "meta" }, m)),
    chips.length ? h("span", { class: "chips" }, ...chips) : null);
}

export function timelineRow({ time, title, sub = [], pills = [], cancelled = false }) {
  return h("li", { class: `timeline-row${cancelled ? " cancelled" : ""}` },
    h("span", { class: "time" }, time || "—"),
    h("span", { class: "what" },
      h("span", { class: "line" }, h("span", { class: "title" }, title), ...pills),
      ...sub.filter(Boolean).map((s) => h("span", { class: "sub" }, s))));
}

const DEADLINE_KINDS = ["deadline", "assessment"];

/** One agenda entry as a timeline row, with its status in words. dated: the date goes in the time
 *  column and the clock time into the line below (the module cockpit's lists). */
export function agendaRow(e, date, { dated = false } = {}) {
  const isDeadline = DEADLINE_KINDS.includes(e.kind);
  const clockText = e.start ? (isDeadline && !e.end ? clock(date, e.start) : timeRange(date, e.start, e.end)) : "";
  const pills = [];
  if (e.kind === "exam") pills.push(pill("Exam", "alert"));
  else if (isDeadline) pills.push(pill("Due", "warn"));
  else if (e.kind === "expected") pills.push(pill("Expected", "info"));
  else if (e.kind === "holiday") pills.push(pill("Holiday", "info"));
  if (e.obligation === "optional" && e.status === "active") pills.push(pill("Optional"));
  if (e.status === "cancelled") pills.push(pill("Cancelled"));
  else if (e.status === "moved") pills.push(pill("Moved", "info"));
  else if (e.status === "done") pills.push(pill("Done", "ok"));
  else if (e.status === "skipped") pills.push(pill("Skipped"));
  else if (e.status === "superseded") pills.push(pill("Superseded"));
  if (e.submitted === true) pills.push(pill("Submitted", "ok"));
  if (e.status === "active" && e.unknowns && e.unknowns.length) pills.push(pill(`Not known yet: ${unknownList(e.unknowns)}`, "warn"));
  const sub = dated ? [[clockText, e.venue].filter(Boolean).join(" · ")] : [e.venue];
  if (e.status !== "active" && e.reason) sub.push(e.reason);
  return timelineRow({ time: dated ? shortDate(date) : (clockText || "—"), title: withModule(e.module, e.title),
                       sub, pills, cancelled: e.status === "cancelled" });
}

const PRESSURE = { low: ["Low", "ok"], medium: ["Medium", "warn"], high: ["High", "alert"] };

/** The planner's pressure label as a pill (a word, never colour alone). */
export function pressurePill(pressure, examDay = false) {
  const [word, tone] = PRESSURE[pressure] || ["Unknown", "neutral"];
  return pill(examDay ? `${word} · exam` : word, tone, "Pressure: committed hours plus deadlines due within 48 h");
}

export function timeline(rows, emptyText) {
  if (!rows.length) return emptyState(emptyText);
  return h("ul", { class: "timeline", role: "list" }, ...rows);
}

export function table(columns, rows, caption = null) {
  return h("table", { class: "table" },
    caption ? h("caption", { class: "visually-hidden" }, caption) : null,
    h("thead", {}, h("tr", {}, ...columns.map((c) => h("th", { scope: "col" }, c)))),
    h("tbody", {}, ...rows.map((r) => h("tr", {}, ...r.map((cell) => h("td", {}, cell))))));
}

/** items: [{id, label}]; returns the tab list. Arrow keys move between tabs. */
export function tabs(items, selected, onSelect) {
  const list = h("div", { class: "tabs", role: "tablist" });
  for (const it of items) {
    const t = h("button", { type: "button", class: "tab", role: "tab", "aria-selected": String(it.id === selected),
                            tabindex: it.id === selected ? "0" : "-1", onclick: () => onSelect(it.id) }, it.label);
    list.append(t);
  }
  slideIndicator(list, items.map((it) => it.id).join("|"), ".tab[aria-selected=\"true\"]", "tab-indicator");
  list.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const all = [...list.querySelectorAll(".tab")];
    const i = all.indexOf(document.activeElement);
    const next = all[(i + (e.key === "ArrowRight" ? 1 : all.length - 1)) % all.length];
    next.focus();
    next.click();
  });
  return list;
}

// The tab row is redrawn on every selection, so the last position of each row (keyed by its tab ids) is kept
// here: the new indicator starts where the old one was and slides to the selected tab.
const lastIndicator = new Map();

/** Adds one indicator to host that sits under the element matching selector, starting from the last place this
 *  key's indicator was. Used by tab rows; the nav has its own (app.js). */
export function slideIndicator(host, key, selector, cls) {
  const bar = h("span", { class: `${cls} instant`, "aria-hidden": "true" });
  host.append(bar);
  host.classList.add("has-indicator");
  const place = (animate) => {
    const target = host.querySelector(selector);
    if (!target || !host.isConnected) return;
    bar.classList.toggle("instant", !animate);
    bar.style.width = `${target.offsetWidth}px`;
    bar.style.transform = `translateX(${target.offsetLeft}px)`;
    lastIndicator.set(key, { width: target.offsetWidth, left: target.offsetLeft });
  };
  requestAnimationFrame(() => {
    const last = lastIndicator.get(key);
    if (last) {
      bar.style.width = `${last.width}px`;
      bar.style.transform = `translateX(${last.left}px)`;
      void bar.offsetWidth;  // apply the old place before moving
      place(true);
    } else {
      place(false);
    }
  });
  return bar;
}

/** Removes el after a short exit animation (class "closing"); a timeout makes sure it goes even if no
 *  animationend arrives (reduced motion, a hidden tab). */
export function removeSoftly(el, after = null) {
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    if (after) after(); else el.remove();
  };
  el.classList.add("closing");
  el.addEventListener("animationend", finish, { once: true });
  setTimeout(finish, 250);
}

/** A short "✓ word" beside a control after a successful send; fades out after ms. */
export function sentTick(word, ms = 2000) {
  const t = h("span", { class: "sent-tick", role: "status" }, "✓ ", word);
  setTimeout(() => removeSoftly(t), ms);
  return t;
}

/** An expandable row (native <details>): the summary is always shown, the body on demand; keyboard-operable. */
export function expander(summary, ...body) {
  return h("details", { class: "expander" }, h("summary", {}, ...[summary].flat()), h("div", { class: "expander-body" }, ...body));
}

const STATUS_WORDS = { ok: ["OK", "ok"], stale: ["Stale", "warn"], alert: ["Alert", "alert"], warn: ["Check", "warn"],
                       unknown: ["Unknown", "neutral"] };

/** A health status as a pill with a word (never colour alone). */
export function statusPill(status) {
  const [word, tone] = STATUS_WORDS[status] || [status || "Unknown", "neutral"];
  return pill(word, tone);
}

/** An http(s) link from untrusted data, or null (never javascript:, data: or a file path). */
export function safeHref(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url.trim()) ? url.trim() : null;
}

export function emptyState(text) {
  return h("p", { class: "empty" }, text);
}

let toastHost = null;
export function toast(message, tone = "info", ms = 5000) {
  if (!toastHost) {
    toastHost = h("div", { class: "toasts", role: "status", "aria-live": "polite" });
    document.body.append(toastHost);
  }
  const words = { ok: "Done", alert: "Problem", warn: "Note", info: "Info" };
  const el = h("div", { class: "toast" }, pill(words[tone] || "Info", tone), h("span", {}, message));
  toastHost.append(el);
  setTimeout(() => removeSoftly(el), ms);
  return el;
}

/** A modal dialog: title, body nodes, extra action buttons; a Close button is always there. */
export function dialog({ title, body = [], actions = [] }) {
  const close = button("Close", { variant: "quiet" });
  const d = h("dialog", { class: "dialog", "aria-labelledby": "dialog-title" },
    h("div", { class: "body" }, h("h3", { id: "dialog-title" }, title), ...body,
      h("div", { class: "actions" }, ...actions, close)));
  // Close, Esc and the pages' own closes all go through closeSoftly: a short fade, then the real close.
  d.closeSoftly = () => {
    if (!d.open || d.classList.contains("closing")) return;
    removeSoftly(d, () => d.close());
  };
  close.addEventListener("click", () => d.closeSoftly());
  d.addEventListener("cancel", (e) => { e.preventDefault(); d.closeSoftly(); });
  d.addEventListener("close", () => d.remove());
  document.body.append(d);
  d.showModal();
  close.focus();
  return d;
}

export function details(pairs) {
  return h("dl", { class: "kv" }, ...pairs.filter(([, v]) => v !== null && v !== undefined && v !== "")
    .flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
}

export function section(title, ...children) {
  const id = `s-${title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`;
  return h("section", { class: "section", "aria-labelledby": id },
    h("div", { class: "section-head" }, h("h2", { id }, title)), ...children);
}
