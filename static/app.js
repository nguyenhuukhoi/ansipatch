/* AnsiPatch SPA - vanilla JS, no build step, no CDN (works offline behind a proxy). */
"use strict";

// The version has one source, app/__init__.py: the "/" route writes it into this meta tag.
const VERSION = ((el) => (el && !el.content.startsWith("__") ? el.content : ""))(
  document.querySelector('meta[name="ansipatch-version"]'));
const state = { user: null };
let currentPage = null;

/* ============================================================== theme */
// Dark is the default; "system" follows prefers-color-scheme (style.css). Stored per browser.
const THEMES = ["dark", "light", "system"];
const THEME_LABELS = { dark: "Dark", light: "Light", system: "System" };
const THEME_ICONS = { dark: "moon", light: "sun", system: "monitor" };
const THEME_KEY = "ansipatch-theme";
const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* storage blocked: session only */ } },
};
const currentTheme = () => (THEMES.includes(store.get(THEME_KEY)) ? store.get(THEME_KEY) : "dark");
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || "#0e1319";
}
applyTheme(currentTheme());
if (window.matchMedia) {
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => applyTheme(currentTheme()));
}

/* ============================================================== DOM helpers */
const $ = (sel, root = document) => root.querySelector(sel);

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// Null-safe replaceChildren (the native one renders null as the text "null").
function fill(el, ...children) {
  el.replaceChildren();
  return append(el, children);
}

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (typeof v !== "string" && k in el) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  return append(el, children);
}

const SVGNS = "http://www.w3.org/2000/svg";
// SVG elements: attributes only - colours come from classes in style.css (CSP: no style attribute).
function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || k === "style") continue;
    el.setAttribute(k, v);
  }
  return append(el, children);
}

const ICONS = {
  dashboard: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>',
  hosts: '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01M7 16.5h.01"/>',
  jobs: '<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
  schedules: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/>',
  scan: '<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/>',
  patch: '<path d="M12 2l8 4v6c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10V6z"/><path d="M9 12l2 2 4-4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
  download: '<path d="M12 4v12M7 11l5 5 5-5M4 20h16"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  play: '<path d="M7 4l13 8-13 8z"/>',
  edit: '<path d="M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>',
  redo: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5"/>',
  power: '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/>',
  packages: '<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>',
  undo: '<path d="M3 7v6h6"/><path d="M3 13a9 9 0 1 0 3-7.7L3 8"/>',
  prev: '<path d="M15 6l-6 6 6 6"/>',
  next: '<path d="M9 6l6 6-6 6"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  monitor: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M8 20h8M12 16v4"/>',
};
// Icons are built with createElementNS from the constant shapes above (no innerHTML: CSP-clean).
const ICON_PART = /<(\w+)([^>]*)\/>/g;
const ICON_ATTR = /([\w-]+)="([^"]*)"/g;
function icon(name) {
  const svg = s("svg", { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": "2",
    "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true", focusable: "false" });
  for (const [, tag, attrs] of ICONS[name].matchAll(ICON_PART)) {
    svg.append(s(tag, Object.fromEntries([...attrs.matchAll(ICON_ATTR)].map(([, k, v]) => [k, v]))));
  }
  return svg;
}

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

/* ============================================================== formatting */
const pad2 = (n) => String(n).padStart(2, "0");
function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function fmtClock(iso) {
  const d = new Date(iso);
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}
function relTime(iso) {
  if (!iso) return "never";
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  const a = Math.abs(diff);
  let t;
  if (a < 45) return "just now";
  if (a < 3600) t = `${Math.round(a / 60)}m`;
  else if (a < 86400) t = `${Math.round(a / 3600)}h`;
  else t = `${Math.round(a / 86400)}d`;
  return diff < 0 ? `in ${t}` : `${t} ago`;
}
const timeEl = (iso) => h("span", { title: fmtTime(iso), class: "nowrap" }, relTime(iso));
function duration(start, end) {
  if (!start) return "-";
  const sec = Math.max(0, Math.round(((end ? new Date(end) : new Date()) - new Date(start)) / 1000));
  if (sec < 60) return `${sec}s`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}m ${sec % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}
const isActive = (job) => job && (job.status === "queued" || job.status === "running");

const STATUS_COLORS = {
  queued: "", pending: "", running: "blue running", success: "green", ok: "green", changed: "yellow",
  partial: "orange", failed: "red", canceled: "", canceling: "orange",
};
const statusBadge = (st) => h("span", { class: `badge status ${STATUS_COLORS[st] ?? ""}` }, st);
const KIND_COLORS = { scan: "cyan", patch: "purple", rollback: "orange", reboot: "blue", "etc-diff": "cyan", "etc-restore": "orange" };
const KIND_LABELS = { scan: "Scan", patch: "Patch", rollback: "Rollback", reboot: "Reboot", "etc-diff": "Compare /etc", "etc-restore": "Restore /etc" };
const kindBadge = (kind) => h("span", { class: `badge kind ${KIND_COLORS[kind] || ""}` }, kind);
const hasDryRun = (job) => (job.kind === "patch" || job.kind === "rollback") && job.params && job.params.dry_run;
const MODE_LABELS = { security: "Security updates only", all: "All updates", packages: "Specific packages" };
const REBOOT_LABELS = { never: "Never reboot", "if-required": "Reboot if required", always: "Always reboot" };
function fmtBytes(n) {
  if (n === null || n === undefined) return "-";
  const one = (x) => x.toFixed(1).replace(/\.0$/, "");
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${one(n / 1024)} KB`;
  if (n < 1073741824) return `${one(n / 1048576)} MB`;
  return `${one(n / 1073741824)} GB`;
}

// dnf names carry the arch ("rsync.x86_64"), apt multi-arch ones ":i386". Every table and list shows
// the base name with a small arch chip (2.7, UM-9); job params keep the exact name.
const RPM_ARCHES = new Set(["x86_64", "noarch", "i686", "i386", "aarch64", "ppc64le", "s390x", "armv7hl", "src"]);
function splitPkg(name) {
  const n = String(name ?? "");
  const colon = n.indexOf(":");
  if (colon > 0) return [n.slice(0, colon), n.slice(colon + 1)];
  const dot = n.lastIndexOf(".");
  if (dot > 0 && RPM_ARCHES.has(n.slice(dot + 1))) return [n.slice(0, dot), n.slice(dot + 1)];
  return [n, ""];
}
const pkgName = (name) => {
  const [base, arch] = splitPkg(name);
  return arch ? h("span", { class: "pkg-name", title: String(name), translate: "no" }, base, h("span", { class: "arch" }, arch)) : base;
};
const pkgNames = (names) => names.map((n) => splitPkg(n).filter(Boolean).join(" ")).join(", ");

// The host that runs AnsiPatch itself (GET /api/hosts -> is_server, review UM-5): a red badge wherever
// hosts are picked or confirmed; ticking it takes a separate confirmation.
const serverBadge = () => h("span", { class: "badge red ms-sm", title: "This host runs AnsiPatch itself" }, "this server");
const SERVER_RISK = "A reboot of it, or a patch that restarts its Python/SQLite/ssh libraries, stops AnsiPatch in the middle of the job: the job is marked failed after the restart and its result is lost.";
function serverCallout(list) {
  const own = list.filter((x) => x && x.is_server);
  if (!own.length) return null;
  return h("div", { class: "callout err" }, h("strong", null, `${own.map((x) => x.name || x.host_name).join(", ")} runs AnsiPatch itself. `), SERVER_RISK);
}
function confirmServerHost(x) {
  return confirmDialog(`Include ${x.name || x.host_name}?`, h("div", null,
    h("p", { class: "mt0" }, h("strong", null, x.name || x.host_name), " is the server running AnsiPatch. ", SERVER_RISK),
    h("p", { class: "muted mb0" }, "Tick it only on purpose, ideally in a job of its own and when no other job runs.")),
  "Include it", true);
}

function hostBadges(host) {
  return h("span", { class: "badges" },
    host.is_server ? serverBadge() : null,
    host.reboot_required ? h("span", { class: "badge orange", title: "A reboot is required" }, "reboot") : null,
    host.unreachable ? h("span", { class: "badge red", title: host.last_error || "" }, "unreachable") : null,
    host.stale ? h("span", { class: "badge yellow", title: "Not scanned recently" }, host.last_scan_at ? "stale" : "never scanned") : null,
    host.up_to_date && !host.reboot_required && !host.stale ? h("span", { class: "badge green" }, "up to date") : null);
}
function sshDot(host) {
  if (host.last_contact_ok === true) return h("span", { class: "dot green", title: `SSH ok ${fmtTime(host.last_contact_at)}` });
  if (host.last_contact_ok === false) return h("span", { class: "dot red", title: host.last_error || "SSH failed" });
  return h("span", { class: "dot", title: "never contacted" });
}
const countEl = (n, sec) => h("span", { class: `count ${n ? (sec ? "sec" : "") : "zero"}` }, n);
function targetsSummary(p, skipGroups = []) {
  if (!p) return "-";
  if (p.all_hosts) return "all hosts";
  const parts = [];
  const groups = (p.groups || []).filter((g) => !skipGroups.includes(g));
  if (groups.length) parts.push(`${groups.length === 1 ? "group" : "groups"} ${groups.join(", ")}`);
  if (p.hosts && p.hosts.length) parts.push(plural(p.hosts.length, "host"));
  return parts.join(" + ") || "-";
}

/* ============================================================== API */
// detail: the raw "detail" of the error body (a string, a 422 list, or an object such as the
// {error, preview} of a rollback whose plan changed - 2.7 F-22)
class ApiError extends Error {
  constructor(status, message, fields = [], detail = null) {
    super(message); this.status = status; this.fields = fields; this.detail = detail;
  }
}
// Validation errors (422) name the field: say it in words the form uses and mark the input (Um-11).
const FIELD_LABELS = {
  name: "Name", address: "Address", ssh_user: "SSH user", ssh_port: "SSH port", notes: "Notes", groups: "Groups",
  description: "Description", new_password: "New password", current_password: "Current password", cron: "Cron",
  once_at: "Run at", run_at: "Run at", serial: "Serial", packages: "Packages", files: "Files", content: "Inventory",
  group: "Group", hosts: "Hosts", q: "Search", mode: "Mode", reboot: "Reboot policy",
};
const FIELD_EMPTY = {
  name: "Enter a name.", address: "Enter an IP address or DNS name.", cron: "Enter a cron expression.",
  content: "Paste an inventory or pick a file.", new_password: "Enter the new password.", current_password: "Enter the current password.",
};
function friendlyError(field, e) {
  const label = FIELD_LABELS[field] || field || "Value";
  const ctx = e.ctx || {};
  const msg = String(e.msg || "").replace(/^Value error, /, "");
  if (field === "ssh_port" && /int|than|parsing|missing/.test(e.type || "")) return "SSH port must be a number from 1 to 65535.";
  switch (e.type) {
    case "missing": return FIELD_EMPTY[field] || `${label} is required.`;
    case "string_too_short":
      return ctx.min_length > 1 ? `${label}: at least ${ctx.min_length} characters.` : (FIELD_EMPTY[field] || `${label} is required.`);
    case "string_too_long": return `${label}: at most ${ctx.max_length} characters.`;
    case "too_short": return `${label}: at least ${ctx.min_length} item(s).`;
    case "too_long": return `${label}: at most ${ctx.max_length} item(s).`;
    case "int_parsing": case "int_type": case "int_from_float": return `${label} must be a whole number.`;
    case "greater_than_equal": return `${label} must be at least ${ctx.ge}.`;
    case "greater_than": return `${label} must be more than ${ctx.gt}.`;
    case "less_than_equal": return `${label} must be at most ${ctx.le}.`;
    case "less_than": return `${label} must be less than ${ctx.lt}.`;
    case "string_pattern_mismatch": return `${label} contains characters that are not allowed.`;
    default: return field ? `${label}: ${msg}` : msg;
  }
}
function errorInfo(data) {
  if (!data) return { message: "", fields: [] };
  if (typeof data === "string") return { message: data, fields: [] };
  const d = data.detail;
  if (Array.isArray(d)) {
    const fields = [];
    const message = d.map((e) => {
      const loc = (e.loc || []).filter((x) => x !== "body" && x !== "query" && typeof x === "string");
      const field = loc[loc.length - 1] || "";
      if (field) fields.push(field);
      return friendlyError(field, e);
    }).join(" ");
    return { message, fields };
  }
  if (typeof d === "string") return { message: d, fields: [] };
  // an object detail ({error, preview} of POST /rollback, 2.7 F-22): its text, never "[object Object]"
  if (d && typeof d === "object") {
    const text = [d.error, d.message, d.msg].find((x) => typeof x === "string" && x);
    return { message: text || "", fields: [] };
  }
  return { message: typeof data.error === "string" ? data.error : "", fields: [] };
}
const errorText = (data) => errorInfo(data).message;
// Shows the error under a form and marks the refused inputs ({field name: input}); the mark goes
// away with the next edit (global listener below).
function formError(errEl, e, inputs = {}) {
  errEl.textContent = e.message || String(e);
  let first = null;
  for (const f of e.fields || []) {
    const inp = inputs[f];
    if (!inp) continue;
    inp.setAttribute("aria-invalid", "true");
    first = first || inp;
  }
  if (first) first.focus();
}
function invalid(errEl, input, message) {
  errEl.textContent = message;
  input.setAttribute("aria-invalid", "true");
  input.focus();
}
["input", "change"].forEach((type) => document.addEventListener(type, (e) => {
  if (e.target && e.target.getAttribute && e.target.getAttribute("aria-invalid")) e.target.removeAttribute("aria-invalid");
}, true));

// withHeaders: resolve to {data, headers} (GET /api/jobs: X-Total-Count).
async function api(method, path, body, { withHeaders = false } = {}) {
  const opts = { method, credentials: "same-origin", headers: { "X-Requested-With": "ansipatch" } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new ApiError(0, "cannot reach the AnsiPatch server");
  }
  const text = await res.text();
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch { data = text; } }
  if (!res.ok) {
    const info = errorInfo(data);
    const msg = info.message || res.statusText || `HTTP ${res.status}`;
    // "expired" only when someone was signed in; a first visit just gets the login form
    if (res.status === 401 && path !== "/api/login") showLogin(state.user ? SESSION_EXPIRED : "");
    else if (res.status === 403 && msg === "password change required") showPasswordChange();
    throw new ApiError(res.status, msg, info.fields, data && typeof data === "object" ? data.detail : null);
  }
  return withHeaders ? { data, headers: res.headers } : data;
}
const SESSION_EXPIRED = "Your session has expired. Please sign in again.";

/* ============================================================== UI primitives */
function toast(msg, type = "info", ms = 5000) {
  const el = h("div", { class: `toast ${type}`, role: type === "error" ? "alert" : "status" }, msg);
  $("#toasts").append(el);
  setTimeout(() => el.remove(), ms);
}
const toastError = (e) => toast(e.message || String(e), "error", 8000);

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])';
let modalSeq = 0;
// A dialog: focus moves into it, Tab stays inside, Escape / backdrop / x close it and focus
// returns to whatever opened it. Only the top-most dialog reacts to keys.
function openModal({ title, body, foot, wide, onClose }) {
  const root = $("#modal-root");
  const opener = document.activeElement;
  const titleId = `modal-title-${++modalSeq}`;
  let overlay;
  const close = () => {
    if (!overlay.isConnected) return;
    overlay.remove();
    document.removeEventListener("keydown", onKey);
    if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus({ preventScroll: true });
    if (onClose) onClose();
  };
  const titleEl = h("h2", { id: titleId }, title);
  const dialog = h("div", { class: `modal ${wide ? "wide" : ""}`, role: "dialog", "aria-modal": "true", "aria-labelledby": titleId, tabindex: "-1" },
    h("div", { class: "modal-head" }, titleEl,
      h("button", { class: "btn ghost small icon-only", type: "button", onclick: close, title: "Close (Esc)", "aria-label": "Close" }, icon("close"))),
    h("div", { class: "modal-body" }, body),
    foot ? h("div", { class: "modal-foot" }, foot) : null);
  const onKey = (e) => {
    if (root.lastElementChild !== overlay) return;
    if (e.key === "Escape") { close(); return; }
    if (e.key !== "Tab") return;
    const items = [...dialog.querySelectorAll(FOCUSABLE)].filter((x) => x.offsetParent !== null);
    if (!items.length) { e.preventDefault(); dialog.focus(); return; }
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === dialog)) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  overlay = h("div", { class: "overlay", onmousedown: (e) => { if (e.target === overlay) close(); } }, dialog);
  root.append(overlay);
  document.addEventListener("keydown", onKey);
  dialog.focus({ preventScroll: true }); // callers may move focus to their first field afterwards
  return { close, overlay, titleEl };
}

function confirmDialog(title, message, okLabel = "Confirm", danger = false, cancelLabel = "Cancel") {
  return new Promise((resolve) => {
    let result = false;
    const m = openModal({
      title, body: message, onClose: () => resolve(result),
      foot: [
        h("button", { class: "btn", onclick: () => m.close() }, cancelLabel),
        h("button", { class: `btn ${danger ? "danger" : "primary"}`, onclick: () => { result = true; m.close(); } }, okLabel),
      ],
    });
  });
}

async function busy(btn, fn) {
  btn.disabled = true;
  try { return await fn(); } finally { btn.disabled = false; }
}

const field = (label, input, hint) =>
  h("label", { class: "field" }, h("span", null, label), input, hint ? h("span", { class: "hint" }, hint) : null);
// Same look for composite widgets (several checkboxes/buttons): a <label> would toggle its first checkbox.
const fieldBox = (label, content, hint) =>
  h("div", { class: "field" }, h("span", null, label), content, hint ? h("span", { class: "hint" }, hint) : null);
const select = (options, value) =>
  h("select", null, options.map(([v, l]) => h("option", { value: v, selected: v === value }, l)));
const checkbox = (checked) => h("input", { type: "checkbox", checked: !!checked });
const checkLabel = (box, text) => h("label", { class: "check-label" }, box, text);
// Icon-only buttons get their tooltip as accessible name.
const btn = (label, onclick, { cls = "", ic = null, title = null } = {}) =>
  h("button", { class: `btn ${cls}${label ? "" : " icon-only"}`, type: "button", onclick, title, "aria-label": label ? null : title },
    ic ? icon(ic) : null, label);
// Actions that read as text (select all, clear, sign out): buttons, not href="#" links.
const linkBtn = (label, onclick, cls = "") => h("button", { class: `btn linkish ${cls}`, type: "button", onclick }, label);
// Error line under a form: announced to screen readers when its text changes.
const errText = (text = "") => h("div", { class: "err-text", "aria-live": "polite" }, text);

function panel(title, body, { actions = null, flush = false, cls = "" } = {}) {
  return h("section", { class: `panel ${cls}` },
    title ? h("div", { class: "panel-head" }, typeof title === "string" ? h("h2", null, title) : title,
      actions ? h("div", { class: "actions" }, actions) : null) : null,
    flush ? body : h("div", { class: "panel-body" }, body));
}
const pageHead = (title, actions = []) =>
  h("div", { class: "page-head" }, h("div", { class: "title" }, title), h("div", { class: "actions" }, actions));
const errorBox = (e) => h("div", { class: "callout err" }, e.message || String(e));
// First meaningful line of an Ansible error (UNREACHABLE / task failure) for tables and callouts:
// drops ansible-core's "[ERROR]:" / "Task failed:" wording and its "Origin: <file excerpt>
// <<< caused by >>>" block. Callers put the full text in the title tooltip; the console always
// shows it whole.
function errorHead(text) {
  let excerpt = false;  // inside "Origin: ..." up to "<<< caused by >>>"
  for (const raw of String(text || "").split("\n")) {
    if (raw.trim() === "<<< caused by >>>") { excerpt = false; continue; }
    if (excerpt) continue;
    const [before, origin] = raw.split(/Origin:/, 2);
    if (origin !== undefined) excerpt = true;
    const line = before.replace(/\[ERROR\]:\s*|\bTask failed[:.]?\s*/g, "").trim();
    if (line) return line;
  }
  return "";
}
const errorTitle = (text) => (errorHead(text) === String(text || "").trim() ? null : String(text).trim());
const emptyRow = (cols, text) => h("tr", null, h("td", { colspan: cols, class: "empty" }, text));
const brand = () => h("div", { class: "brand", translate: "no" }, h("div", { class: "brand-logo" }, icon("patch")),
  h("div", { class: "brand-text" }, h("span", { class: "brand-name" }, "AnsiPatch"), h("small", null, "agentless patch management")));

/* ============================================================== auth screens */
function stopPage() {
  if (currentPage) currentPage.kill();
  currentPage = null;
  $("#modal-root").replaceChildren();
}

function showLogin(message) {
  stopPage();
  state.user = null;
  const err = errText(message || "");
  const user = h("input", { type: "text", name: "username", value: "admin", autocomplete: "username", spellcheck: "false", autocapitalize: "off" });
  const pass = h("input", { type: "password", name: "password", autocomplete: "current-password" });
  const submit = h("button", { class: "btn primary", type: "submit" }, "Sign in");
  const form = h("form", {
    onsubmit: async (e) => {
      e.preventDefault();
      err.textContent = "";
      await busy(submit, async () => {
        try {
          state.user = await api("POST", "/api/login", { username: user.value, password: pass.value });
          if (state.user.must_change) showPasswordChange(); else start();
        } catch (ex) { err.textContent = ex.message; pass.select(); }
      });
    },
  }, field("Username", user), field("Password", pass), err, submit);
  $("#app").replaceChildren(h("div", { class: "login-wrap" },
    h("div", { class: "login" }, brand(), h("div", { class: "panel" }, h("div", { class: "panel-body" }, form)))));
  pass.focus();
}

function passwordForm(onDone) {
  const cur = h("input", { type: "password", name: "current-password", autocomplete: "current-password" });
  const nw = h("input", { type: "password", name: "new-password", autocomplete: "new-password", minlength: "8" });
  const again = h("input", { type: "password", name: "new-password-repeat", autocomplete: "new-password" });
  const err = errText();
  const submit = h("button", { class: "btn primary", type: "submit" }, "Change password");
  const form = h("form", {
    novalidate: true,
    onsubmit: async (e) => {
      e.preventDefault();
      err.textContent = "";
      if (!cur.value) { invalid(err, cur, FIELD_EMPTY.current_password); return; }
      if (nw.value.length < 8) { invalid(err, nw, "New password: at least 8 characters."); return; }
      if (nw.value !== again.value) { invalid(err, again, "The new passwords do not match."); return; }
      await busy(submit, async () => {
        try {
          await api("POST", "/api/password", { current_password: cur.value, new_password: nw.value });
          toast("Password changed.", "success");
          form.reset();
          onDone();
        } catch (ex) {
          formError(err, ex, { current_password: cur, new_password: nw });
          if (/current password/i.test(ex.message)) { cur.setAttribute("aria-invalid", "true"); cur.select(); }
        }
      });
    },
  }, field("Current password", cur), field("New password", nw, "At least 8 characters, not the user name."),
  field("Repeat new password", again), err, submit);
  return form;
}

function showPasswordChange() {
  stopPage();
  const form = passwordForm(() => { if (state.user) state.user.must_change = false; start(); });
  $("#app").replaceChildren(h("div", { class: "login-wrap" }, h("div", { class: "login" }, brand(),
    h("div", { class: "panel" }, h("div", { class: "panel-body" },
      h("div", { class: "callout warn" }, "First sign-in: replace the generated admin password before continuing."),
      form,
      h("p", { class: "muted sign-out" }, linkBtn("Sign out", logout)))))));
  $("input", form).focus();
}

async function logout() {
  try { await api("POST", "/api/logout"); } catch { /* ignore */ }
  showLogin();
}

/* ============================================================== shell + router */
const NAV = [
  ["dashboard", "Dashboard", "#/dashboard"], ["hosts", "Hosts", "#/hosts"], ["packages", "Packages", "#/packages"],
  ["jobs", "Jobs", "#/jobs"],
  ["schedules", "Schedules", "#/schedules"], ["settings", "Settings", "#/settings"],
];

// "Theme: Dark" opens a small menu (Dark / Light / System) - the label says what is on, a click no
// longer jumps to a theme the label did not name (2.7, Um-1).
function themeButton() {
  const b = h("button", { class: "btn ghost small theme-btn", type: "button", "aria-haspopup": "true", "aria-expanded": "false" });
  const items = THEMES.map((t) => h("button", { type: "button", class: "theme-item", "aria-pressed": "false", onclick: () => pick(t) },
    icon(THEME_ICONS[t]), THEME_LABELS[t]));
  const menu = h("div", { class: "theme-menu hidden", role: "group", "aria-label": "Theme" }, items);
  const wrap = h("div", { class: "theme-wrap" }, b, menu);
  const sync = () => {
    const t = currentTheme();
    fill(b, icon(THEME_ICONS[t]), h("span", { class: "theme-label" }, `Theme: ${THEME_LABELS[t]}`));
    b.title = `Theme: ${THEME_LABELS[t]} - choose Dark, Light or System`;
    b.setAttribute("aria-label", b.title);
    items.forEach((x, i) => x.setAttribute("aria-pressed", String(THEMES[i] === t)));
  };
  const open = (on) => {
    menu.classList.toggle("hidden", !on);
    b.setAttribute("aria-expanded", String(on));
    if (on) items[THEMES.indexOf(currentTheme())].focus();
  };
  function pick(t) {
    store.set(THEME_KEY, t);
    applyTheme(t);
    sync();
    open(false);
    b.focus();
  }
  b.addEventListener("click", () => open(menu.classList.contains("hidden")));
  wrap.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !menu.classList.contains("hidden")) { e.stopPropagation(); open(false); b.focus(); }
  });
  wrap.addEventListener("focusout", (e) => { if (!wrap.contains(e.relatedTarget)) open(false); });
  sync();
  return wrap;
}

function renderShell() {
  const nav = h("nav", { class: "nav", "aria-label": "Main" }, NAV.map(([ic, label, href]) =>
    h("a", { href, "data-nav": href, title: label }, icon(ic), h("span", { class: "nav-label" }, label))));
  const foot = h("div", { class: "sidebar-foot" },
    h("div", { class: "user" }, h("span", { class: "user-name", title: `Signed in as ${state.user.username}` }, h("span", { class: "dot green" }), state.user.username),
      h("button", { class: "btn ghost small icon-only", type: "button", title: "Sign out", "aria-label": "Sign out", onclick: logout }, icon("logout"))),
    h("div", { class: "foot-row" }, themeButton(),
      h("span", { class: "version", translate: "no" }, VERSION ? `AnsiPatch ${VERSION}` : "AnsiPatch")));
  const main = h("main", { class: "main", id: "main", tabindex: "-1" });
  const skip = h("a", { class: "skip-link", href: "#main", onclick: (e) => { e.preventDefault(); main.focus(); } }, "Skip to content");
  $("#app").replaceChildren(skip, h("div", { class: "shell" },
    h("aside", { class: "sidebar" }, brand(), nav, foot), main));
}

function makePageCtx(query) {
  const ctx = { dead: false, fns: [], query };
  ctx.onCleanup = (fn) => { if (ctx.dead) fn(); else ctx.fns.push(fn); };
  ctx.every = (ms, fn) => {
    const t = setInterval(() => { if (!document.hidden && !$("#modal-root").children.length) fn(); }, ms);
    ctx.onCleanup(() => clearInterval(t));
  };
  ctx.kill = () => { ctx.dead = true; ctx.fns.splice(0).forEach((f) => { try { f(); } catch { /* ignore */ } }); };
  return ctx;
}

const ROUTES = [
  [/^#\/dashboard$/, pageDashboard], [/^#\/hosts$/, pageHosts], [/^#\/hosts\/(\d+)$/, pageHost],
  [/^#\/packages$/, pagePackages], [/^#\/packages\/(.+)$/, pagePackage],
  [/^#\/jobs$/, pageJobs], [/^#\/jobs\/(\d+)$/, pageJob], [/^#\/schedules$/, pageSchedules],
  [/^#\/settings$/, pageSettings],
];

let currentHash = "";
async function route() {
  if (!state.user || !$("#main")) return;
  // Um-26: a page with unsaved edits (ctx.guard) asks before it is left
  if (currentPage && currentPage.guard && currentPage.guard() && location.hash !== currentHash) {
    const target = location.hash;
    history.replaceState(null, "", currentHash);  // stay here until the answer
    const leave = await confirmDialog("Leave without saving?", "The settings have unsaved changes. Leave the page and lose them?",
      "Leave", true, "Stay");
    if (!leave || !currentPage) return;
    currentPage.guard = null;
    location.hash = target;  // -> hashchange -> route()
    return;
  }
  stopPage();
  currentHash = location.hash;
  const [path, qs] = (location.hash || "#/dashboard").split("?");
  const found = ROUTES.map(([re, fn]) => [path.match(re), fn]).find(([m]) => m);
  if (!found) { location.hash = "#/dashboard"; return; }
  const [m, fn] = found;
  document.querySelectorAll(".nav a").forEach((a) => {
    const on = path.startsWith(a.dataset.nav);
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const ctx = makePageCtx(new URLSearchParams(qs || ""));
  currentPage = ctx;
  const el = h("div", { class: "page" }, h("div", { class: "loading", role: "status" }, h("span", { class: "spinner", "aria-hidden": "true" }), "Loading…"));
  $("#main").replaceChildren(el);
  try {
    await fn(ctx, el, ...m.slice(1));
  } catch (e) {
    if (!ctx.dead && !(e instanceof ApiError && e.status === 401)) el.replaceChildren(errorBox(e));
  }
}
window.addEventListener("hashchange", route);

// N-2: a sign-out elsewhere (or the end of the 12 h session) shows the sign-in form within a minute
// on every page, also on a finished job whose page no longer polls. api() turns the 401 into the
// form; the session lifetime is fixed (no sliding expiry), so this check never extends it.
const SESSION_CHECK_MS = 60000;
let sessionTimer = null;
function watchSession() {
  if (sessionTimer) return;
  sessionTimer = setInterval(() => {
    if (!state.user || document.hidden) return;
    api("GET", "/api/me").catch(() => { /* 401: sign-in form (api); network error: next round */ });
  }, SESSION_CHECK_MS);
}

function start() {
  renderShell();
  watchSession();
  if (!location.hash) history.replaceState(null, "", "#/dashboard"); // no hashchange -> single route()
  route();
}

async function boot() {
  try {
    state.user = await api("GET", "/api/me");
  } catch (e) {
    if (e.status === 401) showLogin(); // not signed in yet: no "session expired" message
    else $("#app").replaceChildren(h("div", { class: "main" }, errorBox(e)));
    return;
  }
  if (state.user.must_change) showPasswordChange(); else start();
}

/* ============================================================== shared job actions */
async function createJob(kind, params, name = null) {
  const body = { kind, params };
  if (name && name.trim()) body.name = name.trim();
  const r = await api("POST", "/api/jobs", body);
  toast(h("span", null, `${KIND_LABELS[kind] || kind} job `, h("a", { href: `#/jobs/${r.id}` }, `#${r.id}`), " queued."), "success");
  return r.id;
}

/* Preview of the server-side auto-name (app/jobnames.py) - only used as a placeholder. */
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
function kindLabel(kind, p, sourceId = null) {
  const extras = [];
  let base;
  if (kind === "patch") {
    if (p.mode === "all") base = "Full patch";
    else if (p.mode === "packages") {
      base = "Patch";
      const n = (p.packages || []).length;
      extras.push(n > 0 && n <= 2 ? p.packages.join(", ") : `${n} pkgs`);
    } else base = "Security patch";
  } else if (kind === "rollback") base = sourceId ? `Rollback of #${sourceId}` : "Rollback";
  else base = KIND_LABELS[kind] || kind;
  if ((kind === "patch" || kind === "rollback") && p.dry_run) extras.push("dry run");
  return base + (extras.length ? ` (${extras.join(", ")})` : "");
}
function targetsLabel(p, hosts) {
  if (p.all_hosts) return "all hosts";
  const groups = p.groups || [];
  if (groups.length) {
    const label = groups.slice(0, 2).join(", ") + (groups.length > 2 ? ` +${plural(groups.length - 2, "group")}` : "");
    const extra = hosts.filter((x) => (p.hosts || []).includes(x.id) && !(x.groups || []).some((g) => groups.includes(g)));
    return label + (extra.length ? ` +${plural(extra.length, "host")}` : "");
  }
  return hosts.length === 1 ? hosts[0].name : plural(hosts.length, "host");
}
const autoJobName = (kind, p, hosts, sourceId = null) => `${kindLabel(kind, p, sourceId)} · ${targetsLabel(p, hosts)}`;
const jobTitle = (j) => j.name || `Job #${j.id}`;
async function quickScan(params) {
  const what = params.all_hosts ? "all hosts" : `${(params.hosts || []).length} host(s)`;
  const ok = await confirmDialog("Run scan?", h("div", null,
    h("p", { class: "m0" }, `Scan ${what} now? This refreshes the package index on each host (apt-get update / dnf check-update) and updates the pending-update lists. Nothing is installed.`)), "Scan");
  if (!ok) return;
  return createJob("scan", params).catch(toastError);
}

const FORCE_REBOOT_WARNING = "Force reboot also reboots hosts that do not need it.";
// The reboot warning agrees with the number of hosts (Um-1); its sentence about the AnsiPatch server is
// left out where the red "this server" callout already says it (Um-5).
const REBOOT_SERVER_SENTENCE = "Rebooting the server that runs AnsiPatch itself interrupts the job (it is marked failed after the restart).";
function rebootWarning({ one = false, serverShown = false, force = false } = {}) {
  return [one ? "Services on this host are down during the reboot." : "Services on these hosts are down during the reboot.",
    serverShown ? null : REBOOT_SERVER_SENTENCE,
    force ? (one ? "Force reboot reboots the host even if it does not need it." : FORCE_REBOOT_WARNING) : null].filter(Boolean).join(" ");
}
const REBOOT_WARNING = rebootWarning();

// "<li>name [this server] [reboot required]</li>" rows of confirm dialogs.
const hostListItems = (list) => list.map((x) => h("li", null, x.name,
  x.is_server ? serverBadge() : null,
  x.reboot_required ? h("span", { class: "badge orange ms" }, "reboot required") : null));

// 2.8: a reboot job reboots only the hosts that need it (checked on each host when the job runs);
// Force reboot reboots every host of the job.
const FORCE_REBOOT_LABEL = "Force reboot – reboot every host of the job, even if it does not need one";  // New job / schedule form
const forceRebootLabel = (one) => (one ? "Force reboot – reboot the host, even if it does not need one"
  : "Force reboot – reboot each of these hosts, even if it does not need one");
const REBOOT_NOT_REQUIRED_TITLE = "Reboot… (not required – skipped unless forced)";
const forceText = (force) => (force ? "yes - every host" : "no - only hosts that need a reboot");
let rebootGroupSeq = 0;

// Hosts of a reboot grouped by the last scan - a preview only: the job checks each host again and skips
// the ones that do not need a reboot (the scan may be stale either way). Shared by the reboot dialog and
// the Run now confirmation of a reboot schedule (Um-6). setForced(on) renames the groups Force moves.
function rebootGroups(list) {
  const need = list.filter((x) => x.reboot_required);
  const notNeeded = list.filter((x) => !x.reboot_required && x.last_scan_at);
  const unknown = list.filter((x) => !x.reboot_required && !x.last_scan_at);
  // a list with a heading (screen readers: "Skipped unless forced, list, 2 items")
  const group = (hosts) => {
    const id = `reboot-group-${++rebootGroupSeq}`;
    const heading = h("h3", { id, class: "reboot-group-title" });
    return { heading, el: hosts.length ? h("div", { class: "reboot-group" }, heading,
      h("ul", { class: "host-list", "aria-labelledby": id, translate: "no" }, hostListItems(hosts))) : null };
  };
  const gNeed = group(need), gNot = group(notNeeded), gUnknown = group(unknown);
  gNeed.heading.textContent = "Will reboot (reboot required)";
  const setForced = (forced) => {
    gNot.heading.textContent = forced ? "Will reboot (forced)" : "Skipped unless forced";
    gUnknown.heading.textContent = forced ? "Will reboot (forced, never scanned)" : "Unknown (never scanned) – checked on the host";
  };
  setForced(false);
  return { need, els: [gNeed.el, gNot.el, gUnknown.el], setForced };
}

// The one reboot confirmation (2.8) behind every entry point: dashboard, Hosts page (row + bulk), host
// page, the New job form and the job page's "Reboot with Force…". Hosts ({id, name, reboot_required,
// last_scan_at, is_server}) are grouped by the last scan (rebootGroups). options.force / options.serial
// given (New job form): shown, not edited here; options.forceOn: the Force box starts ticked (the user
// can untick it). Resolves {force, serial}, or null when canceled.
function rebootConfirm(list, { title = "Reboot hosts", force = null, serial = null, forceOn = false } = {}) {
  const fixed = force !== null && force !== undefined;
  const groups = rebootGroups(list);
  const need = groups.need;
  const one = list.length === 1;
  const forceBox = checkbox(fixed ? !!force : forceOn);
  const serialInput = h("input", { type: "number", min: "1", max: "100", value: String(serial || 1) });
  const intro = h("p", { class: "mt0" });
  const server = serverCallout(list);
  const warn = h("div", { class: "callout warn mb0" });
  const okBtn = h("button", { class: "btn danger", type: "button" });
  const isForced = () => (fixed ? !!force : forceBox.checked);
  function sync() {
    const forced = isForced();
    // Um-2: no "selected" - the dashboard tile picks the hosts itself
    const scan = need.length
      ? (one ? "According to the last scan this host needs a reboot."
        : need.length === list.length ? `According to the last scan, these ${list.length} hosts all need a reboot.`
          : `According to the last scan, ${need.length} of these ${list.length} hosts ${need.length === 1 ? "needs" : "need"} a reboot.`)
      : (one ? "According to the last scan this host does not need a reboot." : "According to the last scan none of these hosts needs a reboot.");
    const then = forced ? `Force reboot is on: ${one ? "the host is" : "every host is"} rebooted, even if it does not need it.`
      : need.length ? (one ? "The host is checked again when the job runs and skipped if it no longer needs one."
        : "Each host is checked again when the job runs; hosts that do not need a reboot are skipped.")
        : one ? "The job re-checks the host and skips it if it still does not need one."
          : "The job re-checks each host; hosts that still do not need one are skipped.";
    intro.textContent = `${scan} ${then}`;
    groups.setForced(forced);
    warn.textContent = rebootWarning({ one, serverShown: !!server, force: forced });
    okBtn.textContent = forced ? `Reboot ${plural(list.length, "host")}` : need.length ? `Reboot ${plural(need.length, "host")}` : "Reboot if required";
  }
  forceBox.addEventListener("change", sync);
  sync();
  const options = fixed
    ? h("ul", { class: "reboot-options" }, h("li", null, `Force reboot: ${forceText(force)}`),
      h("li", null, `Serial: ${serial || 1} host(s) at a time`))
    : h("div", null,
      h("div", { class: "field" }, checkLabel(forceBox, forceRebootLabel(one))),
      list.length > 1 ? h("div", { class: "field-row" }, field("Serial", serialInput, "Hosts rebooted at the same time.")) : null);
  return new Promise((resolve) => {
    let result = null;
    const m = openModal({
      title, onClose: () => resolve(result),
      body: h("div", null, intro, ...groups.els, options, server, warn),
      foot: [h("button", { class: "btn", type: "button", onclick: () => m.close() }, "Cancel"), okBtn],
    });
    okBtn.addEventListener("click", () => {
      result = fixed ? { force: !!force, serial: serial || 1 }
        : { force: forceBox.checked, serial: Math.max(1, Math.min(100, parseInt(serialInput.value || "1", 10) || 1)) };
      m.close();
    });
  });
}

// Confirm, then queue a reboot job for the given hosts ({id, name, reboot_required, last_scan_at, is_server}).
// forceOn: the dialog's Force box starts ticked (job page "Reboot with Force…").
async function rebootHosts(list, title = "Reboot hosts", { forceOn = false } = {}) {
  if (!list.length) { toast("No host to reboot.", "info"); return; }
  const choice = await rebootConfirm(list, { title, forceOn });
  if (!choice) return;
  try {
    const id = await createJob("reboot", { hosts: list.map((x) => x.id), serial: choice.serial, force: choice.force });
    location.hash = `#/jobs/${id}`;
  } catch (e) { toastError(e); }
}

async function rebootRequiredHosts() {
  try {
    const hosts = (await api("GET", "/api/hosts")).filter((x) => x.reboot_required);
    await rebootHosts(hosts, "Reboot every host that needs it");
  } catch (e) { toastError(e); }
}

// kinds: job types offered by the form. fixedTarget (2.7, UM-6): the hosts given in params are shown
// as fixed chips ("Target: lab-ansible  change…"); the full picker stays folded until "change…".
// onKind(kind) / onTargets(params, hosts): the caller follows the form (title, per-kind callouts).
async function jobForm({ kind = "scan", params = {}, allowKindChange = true, withName = true, kinds = ["scan", "patch", "reboot"],
  rebootNote = null, fixedTarget = false, onKind = null, onTargets = null } = {}) {
  const hosts = await api("GET", "/api/hosts");
  const groups = [...new Set(hosts.flatMap((x) => x.groups))].sort();
  const FORM_KINDS = kinds;
  if (!FORM_KINDS.includes(kind)) kind = FORM_KINDS[0];
  let curKind = kind;
  const nameInput = h("input", { type: "text", maxlength: "100", autocomplete: "off" });

  const kindButtons = FORM_KINDS.map((k) => h("button", { type: "button", "aria-pressed": "false", onclick: () => setKind(k) }, KIND_LABELS[k]));
  const allBox = checkbox(params.all_hosts);
  const groupBoxes = groups.map((g) => [g, checkbox((params.groups || []).includes(g))]);
  const hostBoxes = hosts.map((x) => [x, checkbox((params.hosts || []).includes(x.id))]);
  const hostSearch = h("input", { type: "search", class: "search-hosts", placeholder: "Filter hosts…", "aria-label": "Filter hosts", autocomplete: "off", spellcheck: "false" });
  const selectedInfo = h("span", { class: "muted" });
  const hostRows = hostBoxes.map(([x, box]) => h("label", { class: "check-label", "data-name": x.name.toLowerCase(), translate: "no" },
    box, x.name, x.is_server ? serverBadge() : null, h("span", { class: "muted" }, x.groups.join(", "))));
  // Um-6: say so when the filter hides every host
  const noMatch = h("div", { class: "muted pick-empty hidden", role: "status" });
  hostSearch.addEventListener("input", () => {
    const q = hostSearch.value.trim().toLowerCase();
    let shown = 0;
    hostRows.forEach((r) => { const on = r.dataset.name.includes(q); r.classList.toggle("hidden", !on); if (on) shown += 1; });
    noMatch.textContent = `No host matches “${hostSearch.value.trim()}”.`;
    noMatch.classList.toggle("hidden", shown > 0 || !hosts.length);
  });
  const detail = h("div", null,
    groups.length ? fieldBox("Groups", h("div", { class: "chips-pick" }, groupBoxes.map(([g, b]) => checkLabel(b, g)))) : null,
    fieldBox("Hosts", h("div", null, hostSearch, h("div", { class: "pick-list" },
      hostRows.length ? hostRows : h("span", { class: "muted" }, "No hosts yet."), noMatch))));
  // UM-5: the AnsiPatch server reached through "All hosts" or a group is called out; ticked by hand it is asked for
  const serverNote = h("div", { class: "hidden" });

  const mode = select(Object.entries(MODE_LABELS), params.mode || "security");
  const pkgs = h("textarea", { rows: 3, placeholder: "openssl\nlibssl3\nnginx", spellcheck: "false" }, (params.packages || []).join("\n"));
  const pkgField = field("Packages", pkgs, "One per line (or comma separated). Only already-installed packages are upgraded.");
  const reboot = select(Object.entries(REBOOT_LABELS), params.reboot || "never");
  const serial = h("input", { type: "number", min: "1", max: "100", value: String(params.serial || 1) });
  const autoremove = checkbox(params.autoremove);
  const dryRun = checkbox(params.dry_run ?? true);
  const patchBox = h("div", null,
    h("div", { class: "field-row" }, field("Mode", mode), field("Reboot policy", reboot),
      field("Serial", serial, "Hosts patched at the same time.")),
    pkgField,
    h("div", { class: "actions patch-checks" },
      checkLabel(dryRun, "Dry run - only list what would be upgraded"),
      checkLabel(autoremove, "Autoremove unused packages")));
  const syncMode = () => pkgField.classList.toggle("hidden", mode.value !== "packages");
  mode.addEventListener("change", syncMode);
  syncMode();
  const rebootSerial = h("input", { type: "number", min: "1", max: "100", value: String(params.serial || 1) });
  const rebootForce = checkbox(params.force);
  // one callout per kind (Um-25): the caller's note (schedules) and the general warning in one
  const rebootWarn = h("div", { class: "callout warn" });
  const syncRebootWarn = () => {
    rebootWarn.textContent = [rebootNote, REBOOT_WARNING, rebootForce.checked ? FORCE_REBOOT_WARNING : null].filter(Boolean).join(" ");
  };
  rebootForce.addEventListener("change", syncRebootWarn);
  syncRebootWarn();
  const rebootBox = h("div", null,
    h("div", { class: "field-row" }, field("Serial", rebootSerial, "Hosts rebooted at the same time.")),
    h("div", { class: "field" }, checkLabel(rebootForce, FORCE_REBOOT_LABEL),
      h("span", { class: "hint" }, "Off: each host is checked when the job runs; hosts that do not need a reboot are skipped.")),
    rebootWarn);

  function read() {
    const p = {
      hosts: hostBoxes.filter(([, b]) => b.checked).map(([x]) => x.id),
      groups: groupBoxes.filter(([, b]) => b.checked).map(([g]) => g),
      all_hosts: allBox.checked,
    };
    if (curKind === "patch") {
      Object.assign(p, {
        mode: mode.value, reboot: reboot.value, autoremove: autoremove.checked, dry_run: dryRun.checked,
        serial: Math.max(1, parseInt(serial.value || "1", 10) || 1),
        packages: mode.value === "packages" ? pkgs.value.split(/[\s,]+/).filter(Boolean) : [],
      });
    } else if (curKind === "reboot") {
      p.serial = Math.max(1, parseInt(rebootSerial.value || "1", 10) || 1);
      p.force = rebootForce.checked;
    }
    return { kind: curKind, params: p, name: withName ? nameInput.value.trim() : "" };
  }
  function targetHosts(p) {
    if (p.all_hosts) return hosts;
    return hosts.filter((x) => p.hosts.includes(x.id) || x.groups.some((g) => p.groups.includes(g)));
  }
  const targetCount = (p) => targetHosts(p).length;
  function refreshCount() {
    const p = read().params;
    const list = targetHosts(p);
    selectedInfo.textContent = `${plural(list.length, "host")} selected`;
    const own = curKind === "scan" ? [] : list.filter((x) => x.is_server);
    fill(serverNote, serverCallout(own));
    serverNote.classList.toggle("hidden", !own.length);
    if (onTargets) onTargets(p, list);
  }
  function refreshName() {
    const { params: p } = read();
    nameInput.placeholder = `Optional - auto: ${autoJobName(curKind, p, targetHosts(p))}`;
  }
  function setKind(k) {
    curKind = k;
    kindButtons.forEach((b, i) => { b.classList.toggle("on", FORM_KINDS[i] === k); b.setAttribute("aria-pressed", String(FORM_KINDS[i] === k)); });
    patchBox.classList.toggle("hidden", k !== "patch");
    rebootBox.classList.toggle("hidden", k !== "reboot");
    refreshName();
    refreshCount();
    if (onKind) onKind(k);
  }
  const syncAll = () => { detail.classList.toggle("hidden", allBox.checked); refreshCount(); };
  allBox.addEventListener("change", syncAll);
  groupBoxes.forEach(([, b]) => b.addEventListener("change", refreshCount));
  hostBoxes.forEach(([x, b]) => b.addEventListener("change", async () => {
    if (x.is_server && b.checked) {  // a separate "yes, this one too" for the AnsiPatch server (UM-5)
      b.checked = false;
      b.checked = await confirmServerHost(x);
      refreshName();
    }
    refreshCount();
  }));

  const targetsField = h("div", { class: "field" }, h("span", null, "Targets"),
    h("div", { class: "actions" }, checkLabel(allBox, "All hosts"), selectedInfo));
  const picker = h("div", null, targetsField, detail);
  const fixed = fixedTarget && !params.all_hosts && !(params.groups || []).length
    ? hostBoxes.filter(([, b]) => b.checked).map(([x]) => x) : [];
  let fixedRow = null;
  if (fixed.length) {
    picker.classList.add("hidden");
    const shown = fixed.slice(0, 8);
    fixedRow = h("div", { class: "field" }, h("span", null, fixed.length === 1 ? "Target" : `Targets (${fixed.length})`),
      h("div", { class: "target-fixed", translate: "no" },
        shown.map((x) => h("span", { class: "chip target-chip" }, x.name, x.is_server ? serverBadge() : null)),
        fixed.length > shown.length ? h("span", { class: "chip", title: fixed.slice(8).map((x) => x.name).join(", ") }, `+${fixed.length - 8} more`) : null,
        linkBtn("change…", () => {
          fixedRow.remove();
          picker.classList.remove("hidden");
          hostSearch.focus();
        })));
  }

  const el = h("div", null,
    allowKindChange ? fieldBox("Job type", h("div", { class: "seg" }, kindButtons)) : null,
    fixedRow, picker, serverNote, patchBox, rebootBox,
    withName ? field("Name", nameInput, "Shown in the job list. Leave empty for the automatic name.") : null);
  setKind(kind);
  syncAll();
  if (withName) {
    el.addEventListener("input", (e) => { if (e.target !== nameInput) refreshName(); });
    el.addEventListener("change", refreshName);
    refreshName();
  }
  return { el, read, targetCount, targetHosts };
}

// title: a fixed title; without one it follows the kind and the targets ("Patch lab-ansible",
// "Reboot 3 hosts"; UM-6). allowKindChange=false for jobs whose options only make sense for their kind.
async function openJobModal({ kind = "scan", params = {}, title = null, fixedTarget = false, allowKindChange = true } = {}) {
  let m = null;
  let form = null;
  const retitle = () => {
    if (!m || !form || title) return;
    const { kind: k, params: p } = form.read();
    const list = form.targetHosts(p);
    m.titleEl.textContent = list.length ? `${KIND_LABELS[k]} ${targetsLabel(p, list)}` : "New job";
  };
  try {
    form = await jobForm({ kind, params, fixedTarget, allowKindChange, onKind: retitle, onTargets: retitle });
  } catch (e) { toastError(e); return; }
  const err = errText();
  const submit = h("button", { class: "btn primary", type: "button" }, icon("play"), "Start job");
  m = openModal({ title: title || "New job", body: [form.el, err], wide: true,
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), submit] });
  retitle();
  submit.addEventListener("click", async () => {
    err.textContent = "";
    const { kind: k, params: p, name } = form.read();
    const targets = form.targetHosts(p);
    const n = targets.length;
    if (!n) { err.textContent = "Select at least one host or group."; return; }
    if (k === "patch" && p.mode === "packages" && !p.packages.length) { err.textContent = "Enter at least one package."; return; }
    if (k === "reboot") {
      const ok = await rebootConfirm(targets, { title: "Reboot hosts?", force: p.force, serial: p.serial });
      if (!ok) return;
    }
    if (k === "patch" && !p.dry_run) {
      const ok = await confirmDialog("Patch for real?", h("div", null,
        h("p", { class: "mt0" }, `Packages will be upgraded on ${plural(n, "host")}:`),
        h("ul", { class: "host-list" }, hostListItems(targets.slice(0, 24)), n > 24 ? h("li", null, `… and ${n - 24} more`) : null),
        h("ul", null, h("li", null, `Mode: ${MODE_LABELS[p.mode]}${p.packages.length ? ` (${pkgNames(p.packages)})` : ""}`),
          h("li", null, `Reboot: ${REBOOT_LABELS[p.reboot]}`), h("li", null, `Serial: ${p.serial} host(s) at a time`),
          p.autoremove ? h("li", null, "Autoremove unused packages") : null),
        serverCallout(targets)),
      "Start patching", true);
      if (!ok) return;
    }
    await busy(submit, async () => {
      try {
        const id = await createJob(k, p, name);
        m.close();
        location.hash = `#/jobs/${id}`;
      } catch (e) { err.textContent = e.message; }
    });
  });
}

/* ============================================================== charts (hand-drawn SVG) */
// Horizontal stacked bars, one per host: security (red) then other updates (neutral).
function updatesChart(rows) {
  if (!rows.length) return h("div", { class: "empty" }, "No pending updates - every scanned host is current.");
  const rowH = 24, labelW = 124, w = 440, top = 4, barW = w - labelW - 92;
  const max = Math.max(...rows.map((r) => r.total));
  const plotH = rows.length * rowH;
  const total = rows.reduce((a, r) => a + r.total, 0), sec = rows.reduce((a, r) => a + r.security, 0);
  const svg = s("svg", { viewBox: `0 0 ${w} ${plotH + top + 22}`, role: "img",
    "aria-label": `Pending updates by host: ${total} in total, ${sec} security, on ${rows.length} host(s)` });
  svg.append(s("line", { x1: labelW, x2: labelW, y1: 0, y2: plotH + top, class: "axis base" }),
    s("text", { x: labelW, y: plotH + top + 14, "text-anchor": "start" }, "0"),
    s("text", { x: labelW + barW, y: plotH + top + 14, "text-anchor": "end" }, String(max)),
    s("text", { x: labelW + barW / 2, y: plotH + top + 14, "text-anchor": "middle", class: "axis-title" }, "pending updates"));
  rows.forEach((r, i) => {
    const y = i * rowH + top;
    const secW = (barW * r.security) / max, othW = (barW * (r.total - r.security)) / max;
    const name = r.name.length > 18 ? `${r.name.slice(0, 17)}…` : r.name;
    svg.append(s("a", { href: `#/hosts/${r.id}`, "aria-label": `${r.name}: ${r.total} updates, ${r.security} security` },
      s("title", null, `${r.name}: ${r.total} updates, ${r.security} security`),
      s("rect", { x: 0, y: y - 4, width: w, height: rowH, class: "hit" }),
      s("text", { x: labelW - 8, y: y + 12.5, "text-anchor": "end", class: "bar-label" }, name),
      s("rect", { x: labelW, y, width: Math.max(secW, 0), height: 16, rx: 2, class: "bar sec" }),
      s("rect", { x: labelW + secW, y, width: Math.max(othW, 0), height: 16, rx: 2, class: "bar other" }),
      s("text", { x: labelW + secW + othW + 6, y: y + 12.5, class: "value-label" }, `${r.total}${r.security ? ` (${r.security} sec)` : ""}`)));
  });
  return h("div", { class: "chart" }, svg,
    h("div", { class: "legend" }, h("span", null, h("i", { class: "sw sec" }), "security"),
      h("span", null, h("i", { class: "sw other" }), "other")));
}

// Stacked columns per day (success / partial / failed / canceled), y axis = jobs per day.
function historyChart(days) {
  const series = ["success", "partial", "failed", "canceled"];
  const w = 540, ht = 176, left = 34, bottom = 22, top = 10;
  const plotH = ht - bottom - top, colW = (w - left) / days.length;
  const total = (d) => series.reduce((a, k) => a + d[k], 0);
  const max = Math.max(1, ...days.map(total));
  const sum = (k) => days.reduce((a, d) => a + d[k], 0);
  const svg = s("svg", { viewBox: `0 0 ${w} ${ht}`, role: "img",
    "aria-label": `Jobs per day over ${days.length} days: ${series.map((k) => `${sum(k)} ${k}`).join(", ")}` });
  (max >= 4 ? [0, 0.5, 1] : [0, 1]).forEach((f) => { // no duplicate tick labels for tiny counts
    const y = top + plotH * (1 - f);
    svg.append(s("line", { x1: left, x2: w, y1: y, y2: y, class: f ? "axis" : "axis base" }),
      s("text", { x: left - 6, y: y + 4, "text-anchor": "end" }, String(Math.round(max * f))));
  });
  svg.append(s("text", { x: left + 4, y: top - 2, class: "axis-title" }, "jobs per day"));
  days.forEach((d, i) => {
    let y = top + plotH;
    const x = left + i * colW + colW * 0.18, bw = colW * 0.64;
    const g = s("g", null, s("title", null, `${d.date}: ${series.map((k) => `${d[k]} ${k}`).join(", ")}`),
      s("rect", { x: left + i * colW, y: top, width: colW, height: plotH, class: "hit" }));
    for (const k of series) {
      if (!d[k]) continue;
      const bh = (plotH * d[k]) / max;
      y -= bh;
      g.append(s("rect", { x, y, width: bw, height: bh, rx: 1.5, class: `bar ${k}` }));
    }
    svg.append(g);
    if (i % 2 === days.length % 2 || i === days.length - 1) {
      svg.append(s("text", { x: x + bw / 2, y: ht - 6, "text-anchor": "middle" }, d.date.slice(5)));
    }
  });
  return h("div", { class: "chart" }, svg, h("div", { class: "legend" },
    series.map((k) => h("span", null, h("i", { class: `sw ${k}` }), k))));
}

/* ============================================================== dashboard */
function tile(label, value, sub, color = "", href = null, alert = false, action = null) {
  if (action) { // a tile with a button cannot be one big link
    return h("div", { class: `tile ${color} ${alert ? "alert" : ""}` },
      h("div", { class: "label" }, label),
      h("div", { class: "value" }, href ? h("a", { href, class: "tile-link" }, value) : value),
      h("div", { class: "sub tile-row" }, h("span", null, sub), action));
  }
  return h(href ? "a" : "div", { class: `tile ${color} ${alert ? "alert" : ""}`, href },
    h("div", { class: "label" }, label), h("div", { class: "value" }, value), h("div", { class: "sub" }, sub));
}

// "waiting for n1 (job #12), n2 (job #13)": a queued job held back because its host is busy (2.7)
const waitingText = (list) => "waiting for " + list.map((w) => `${w.host} (job #${w.job_id})`).join(", ");
// "2 rebooted, 1 skipped" / "none rebooted, 3 skipped" of a finished reboot job (2.8 summary; none on older jobs).
function rebootCounts(j) {
  const sum = j.kind === "reboot" && j.summary ? j.summary : null;
  if (!sum || !Array.isArray(sum.rebooted)) return null;
  const skipped = Array.isArray(sum.skipped) ? sum.skipped.length : 0;
  return `${sum.rebooted.length || "none"} rebooted${skipped ? `, ${skipped} skipped` : ""}`;
}

function jobsTable(jobs, { compact = false, onCancel = null, empty = "No jobs yet." } = {}) {
  const head = ["Job", "Type", "Status", "Hosts", compact ? null : "Trigger", "Created", "Duration", onCancel ? "" : null].filter((x) => x !== null);
  const rows = jobs.map((j) => h("tr", { class: "clickable", onclick: () => { location.hash = `#/jobs/${j.id}`; } },
    h("td", { class: "job-cell" }, h("a", { href: `#/jobs/${j.id}` }, `#${j.id}`),
      j.name ? h("span", { class: `job-name ${compact ? "compact" : ""}`, title: j.name }, j.name) : null),
    h("td", { class: "nowrap" }, kindBadge(j.kind), hasDryRun(j) ? h("span", { class: "badge ms-sm" }, "dry run") : null,
      j.kind === "rollback" && j.source_job_id ? h("span", { class: "cell-sub ms-sm" }, `of #${j.source_job_id}`) : null),
    h("td", null, statusBadge(j.status),
      j.waiting && (j.waiting_for || []).length ? h("span", { class: "cell-sub ms-sm", title: waitingText(j.waiting_for) },
        compact ? "waiting for host" : waitingText(j.waiting_for)) : null),
    h("td", null, j.host_count, j.failed_count ? h("span", { class: "count sec" }, ` (${j.failed_count} failed)`) : null,
      rebootCounts(j) ? h("div", { class: "cell-sub nowrap" }, rebootCounts(j)) : null),
    compact ? null : h("td", { class: "cell-sub" }, j.trigger.replace(/^schedule:/, "schedule: ")),
    h("td", null, timeEl(j.created_at)),
    h("td", { class: "nowrap" }, j.started_at ? duration(j.started_at, j.finished_at) : "-"),
    onCancel ? h("td", { class: "right" }, isActive(j) ? btn("Cancel", (e) => { e.stopPropagation(); onCancel(j); }, { cls: "small danger", ic: "stop" }) : null) : null));
  return h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, head.map((x) => h("th", null, x)))),
    h("tbody", null, rows.length ? rows : emptyRow(head.length, empty))));
}

// Dashboard "Hosts needing attention": every row says why it is there (Um-5) - the state badges, or
// "security" / "updates" when pending updates are the only reason.
function attentionBadges(x) {
  const el = hostBadges(x);
  if (el.childNodes.length === (x.is_server ? 1 : 0)) {
    if (x.updates_security) el.append(h("span", { class: "badge red", title: `${x.updates_security} security update(s) pending` }, "security"));
    else if (x.updates_total) el.append(h("span", { class: "badge", title: `${x.updates_total} update(s) pending` }, "updates"));
  }
  return el;
}

async function pageDashboard(ctx, el) {
  async function load() {
    const d = await api("GET", "/api/dashboard");
    if (ctx.dead) return;
    const t = d.tiles;
    const pct = t.hosts ? Math.round((100 * t.up_to_date) / t.hosts) : 0;
    const prob = d.last_problem_job;
    const tiles = h("div", { class: "tiles" },
      tile("Hosts", t.hosts, "managed over SSH", "", "#/hosts"),
      tile("Up to date", t.up_to_date, `${pct}% of hosts`, "green", "#/hosts?filter=uptodate"),
      tile("Security updates", t.security_updates, `${t.with_security} host(s) affected`, "red", "#/hosts?filter=security", t.security_updates > 0),
      tile("Pending updates", t.pending_updates, "all packages", "", "#/hosts?filter=updates"),
      tile("Reboot required", t.reboot_required, "host(s)", "orange", "#/hosts?filter=reboot", t.reboot_required > 0,
        t.reboot_required > 0 ? btn("Reboot…", (e) => { e.preventDefault(); rebootRequiredHosts(); },
          { cls: "small warn", ic: "power", title: "Reboot every host flagged 'reboot required' (asks first)" }) : null),
      tile("Stale", t.stale, `not scanned for ${d.stale_days}+ days`, "yellow", "#/hosts?filter=stale", t.stale > 0),
      tile("Unreachable", t.unreachable, "last SSH contact failed", "red", "#/hosts?filter=unreachable", t.unreachable > 0),
      tile("Jobs running", t.jobs_running, `${t.jobs_queued} queued`, "purple", "#/jobs?status=running"),
      prob ? tile("Last problem job", `#${prob.id}`, `${prob.kind} ${prob.status}, ${relTime(prob.created_at)}`, "red", `#/jobs/${prob.id}`)
        : tile("Last problem job", "-", "no failed or partial job", "gray"));

    const attention = h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Host", "OS", "Security", "Total", "Status", "Last scan", ""].map((x) => h("th", null, x)))),
      h("tbody", null, d.attention.length ? d.attention.map((x) => h("tr", null,
        h("td", { class: "host-cell" }, h("a", { href: `#/hosts/${x.id}` }, x.name)),
        h("td", { class: "cell-sub" }, x.os || "-"),
        h("td", null, countEl(x.updates_security, true)),
        h("td", null, countEl(x.updates_total)),
        h("td", null, attentionBadges(x)),
        h("td", null, timeEl(x.last_scan_at)),
        h("td", { class: "right nowrap" },
          btn("", () => quickScan({ hosts: [x.id] }), { cls: "small ghost", ic: "scan", title: "Scan now" }),
          x.reboot_required ? btn("", () => rebootHosts([x], `Reboot ${x.name}`), { cls: "small ghost attn", ic: "power", title: "Reboot (required)" }) : null,
          btn("Patch", () => openJobModal({ kind: "patch", params: { hosts: [x.id] }, fixedTarget: true }), { cls: "small", ic: "patch" }))))
        : emptyRow(7, "Nothing needs attention."))));
    // UM-2: at most 10 rows (unreachable, security, reboot required, stale) - say when the list is cut
    const attnTotal = d.attention_total ?? d.attention.length;
    const attnCut = attnTotal > d.attention.length;

    el.replaceChildren(
      pageHead(h("h1", null, "Dashboard"), [
        btn("Scan all hosts", () => quickScan({ all_hosts: true }), { ic: "scan" }),
        btn("New job", () => openJobModal(), { cls: "primary", ic: "plus" })]),
      tiles,
      h("div", { class: "grid grid-3-2 mb" },
        panel(attnCut ? `Hosts needing attention (${d.attention.length} of ${attnTotal})` : "Hosts needing attention", attention,
          { flush: true, actions: attnCut ? h("a", { href: "#/hosts", title: "All hosts, with filters" }, "show all") : null }),
        panel("Pending updates by host", updatesChart(d.updates_by_host))),
      h("div", { class: "grid grid-2" },
        panel("Job history (14 days)", historyChart(d.job_history)),
        panel("Recent jobs", jobsTable(d.recent_jobs, { compact: true }), { flush: true, actions: h("a", { href: "#/jobs" }, "All jobs") })));
  }
  await load();
  ctx.every(15000, () => load().catch(() => {}));
}

/* ============================================================== hosts */
async function openHostModal(host, onSaved) {
  let known;
  try { known = await groupNames(); } catch (e) { toastError(e); return; }
  const groupPick = groupPicker(known, host ? host.groups : []);
  const name = h("input", { type: "text", value: host ? host.name : "", placeholder: "lab-netbox", autocomplete: "off", spellcheck: "false" });
  const address = h("input", { type: "text", value: host ? host.address : "", placeholder: "192.0.2.91", autocomplete: "off", spellcheck: "false", inputmode: "url" });
  const user = h("input", { type: "text", value: host ? host.ssh_user : "", placeholder: "default from Settings", autocomplete: "off", spellcheck: "false" });
  const port = h("input", { type: "number", min: "1", max: "65535", value: String(host ? host.ssh_port : 22) });
  const notes = h("textarea", { rows: 2 }, host ? host.notes : "");
  const err = errText();
  const save = h("button", { class: "btn primary" }, host ? "Save" : "Add host");
  const m = openModal({
    title: host ? `Edit ${host.name}` : "Add host",
    body: [h("div", { class: "field-row" }, field("Name", name), field("Address", address, "IP or DNS name")),
      h("div", { class: "field-row" }, field("SSH user", user, "Non-root users need passwordless sudo."), field("SSH port", port)),
      fieldBox("Groups", groupPick.el, "Existing groups only - create one here or via Hosts > Groups."), field("Notes", notes), err],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), save],
  });
  save.addEventListener("click", () => busy(save, async () => {
    err.textContent = "";
    // checked here first: an empty port used to become 22 silently (Um-11)
    if (!name.value.trim()) { invalid(err, name, FIELD_EMPTY.name); return; }
    if (!address.value.trim()) { invalid(err, address, FIELD_EMPTY.address); return; }
    const portText = port.value.trim();
    if (!/^\d+$/.test(portText) || Number(portText) < 1 || Number(portText) > 65535) {
      invalid(err, port, "SSH port must be a number from 1 to 65535.");
      return;
    }
    const body = {
      name: name.value.trim(), address: address.value.trim(), ssh_user: user.value.trim() || null,
      ssh_port: Number(portText), groups: groupPick.selected(),
      notes: notes.value,
    };
    try {
      await api(host ? "PUT" : "POST", host ? `/api/hosts/${host.id}` : "/api/hosts", body);
      toast(`Host ${body.name} saved.`, "success");
      m.close();
      onSaved();
    } catch (e) { formError(err, e, { name, address, ssh_user: user, ssh_port: port, notes }); }
  }));
  name.focus();
}

function openImportModal(onDone) {
  const content = h("textarea", { rows: 12, spellcheck: "false", placeholder: "[lab]\nlab-netbox ansible_host=192.0.2.91 ansible_user=ubuntu\nlab-prometheus ansible_host=192.0.2.92\n\n[lab:vars]\nansible_user=ubuntu" });
  const file = h("input", { type: "file", accept: ".ini,.txt,.cfg,text/plain" });
  file.addEventListener("change", () => {
    const f = file.files[0];
    if (!f) return;
    const reader = new FileReader();
    reader.onload = () => { content.value = reader.result; };
    reader.readAsText(f);
  });
  const group = h("input", { type: "text", placeholder: "optional", autocomplete: "off", spellcheck: "false" });
  const update = checkbox(false);
  const result = h("div", { "aria-live": "polite" });
  const go = h("button", { class: "btn primary" }, icon("upload"), "Import");
  const m = openModal({
    title: "Import Ansible INI inventory", wide: true,
    body: [field("Inventory file", file), field("...or paste it", content,
      "Understands [group], [group:vars], ansible_host / ansible_user / ansible_port, host:port and web[01:03] ranges. A host line is: name [key=value ...] - lines with other words are not imported."),
    h("div", { class: "field-row" }, field("Add every host to group", group, "Created if it does not exist (so are the [section] groups)."),
      fieldBox(" ", checkLabel(update, "Update hosts that already exist"),
        "Overwrites address, SSH user and SSH port of existing hosts with the inventory's values - or with the defaults (host name, Settings > default SSH user, 22) where the inventory sets none. Groups are merged (none removed), notes are kept.")),
    result],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Close"), go],
  });
  go.addEventListener("click", () => busy(go, async () => {
    try {
      const r = await api("POST", "/api/hosts/import", { content: content.value, update_existing: update.checked, group: group.value.trim() || null });
      result.replaceChildren(h("div", { class: `callout ${r.errors.length ? "warn" : ""}` },
        h("div", null, `Created ${r.created.length}, updated ${r.updated.length}, skipped ${r.skipped.length} (already exist).`
          + (r.groups_created && r.groups_created.length ? ` New groups: ${r.groups_created.join(", ")}.` : "")),
        r.errors.length ? h("ul", null, r.errors.map((e) => h("li", null, e))) : null));
      onDone();
    } catch (e) { result.replaceChildren(errorBox(e)); }
  }));
}

/* ---------------------------------------------------------------- host groups (registry) */
const groupNames = async () => (await api("GET", "/api/groups")).map((g) => g.name);

// Checkbox chips of existing groups + an explicit "Create group" shortcut (POST /api/groups).
function groupPicker(groups, selected = [], { allowCreate = true, label = (g) => g } = {}) {
  const wrap = h("div", { class: "chips-pick" });
  const boxes = new Map();  // keyed by the lower-case name: group names are case-insensitive (2.6)
  const empty = h("span", { class: "muted" }, allowCreate ? "No group yet - create one below." : "None.");
  const wanted = new Set(selected.map((g) => String(g).toLowerCase()));
  function addChip(name, checked) {
    empty.remove();
    name = String(name).toLowerCase();
    if (boxes.has(name)) { if (checked) boxes.get(name).checked = true; return; }
    const box = checkbox(checked);
    boxes.set(name, box);
    wrap.append(checkLabel(box, label(name)));
  }
  if (!groups.length) wrap.append(empty);
  groups.forEach((g) => addChip(g, wanted.has(String(g).toLowerCase())));
  const newName = h("input", { type: "text", maxlength: "63", placeholder: "new-group-name", class: "group-new", "aria-label": "New group name", autocomplete: "off", spellcheck: "false" });
  async function create() {
    const name = newName.value.trim();
    if (!name) { newName.focus(); return; }
    try {
      const g = await api("POST", "/api/groups", { name });
      addChip(g.name, true);
      newName.value = "";
      toast(`Group ${g.name} created.`, "success");
    } catch (e) { toastError(e); }
  }
  newName.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); create(); } });
  const el = h("div", null, wrap, allowCreate
    ? h("div", { class: "group-create" }, newName, btn("Create group", create, { cls: "small", ic: "plus" })) : null);
  return { el, selected: () => [...boxes].filter(([, b]) => b.checked).map(([n]) => n) };
}

// Add/remove existing groups on several hosts at once (POST /api/hosts/bulk-groups, all or nothing).
async function openBulkGroupsModal(selectedHosts, onDone) {
  let known;
  try { known = await groupNames(); } catch (e) { toastError(e); return; }
  const present = [...new Set(selectedHosts.flatMap((x) => x.groups))].sort();
  const addPick = groupPicker(known.filter((g) => !selectedHosts.every((x) => x.groups.includes(g))));
  const removePick = groupPicker(present, [], {
    allowCreate: false, label: (g) => `${g} (${selectedHosts.filter((x) => x.groups.includes(g)).length}/${selectedHosts.length})`,
  });
  const err = errText();
  const save = h("button", { class: "btn primary", type: "button" }, "Apply");
  const m = openModal({
    title: `Groups of ${selectedHosts.length} host(s)`,
    body: [
      h("p", { class: "muted mt0" }, selectedHosts.map((x) => x.name).join(", ")),
      fieldBox("Add to groups", addPick.el, "Existing groups only (groups every selected host already has are not listed)."),
      fieldBox("Remove from groups", removePick.el, "Groups present on the selection (hosts carrying it / selected)."),
      err],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), save],
  });
  save.addEventListener("click", () => busy(save, async () => {
    err.textContent = "";
    const add = addPick.selected();
    const remove = removePick.selected();
    if (!add.length && !remove.length) { err.textContent = "Tick groups to add or to remove."; return; }
    try {
      const r = await api("POST", "/api/hosts/bulk-groups", { hosts: selectedHosts.map((x) => x.id), add, remove });
      toast(`Groups updated on ${r.changed} of ${r.hosts} host(s).`, "success");
      m.close();
      onDone();
    } catch (e) { err.textContent = e.message; }
  }));
}

function openGroupEditModal(group, onSaved) {
  const name = h("input", { type: "text", maxlength: "63", value: group.name, autocomplete: "off", spellcheck: "false" });
  const desc = h("input", { type: "text", maxlength: "500", value: group.description || "", autocomplete: "off" });
  const err = errText();
  const save = h("button", { class: "btn primary", type: "button" }, "Save");
  const m = openModal({
    title: `Edit group ${group.name}`,
    body: [field("Name", name, "Renaming updates its hosts and schedules; job history keeps the old name."),
      field("Description", desc), err],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), save],
  });
  save.addEventListener("click", () => busy(save, async () => {
    err.textContent = "";
    if (!name.value.trim()) { invalid(err, name, "Enter a group name."); return; }
    try {
      await api("PUT", `/api/groups/${group.id}`, { name: name.value.trim(), description: desc.value });
      toast("Group saved.", "success");
      m.close();
      onSaved();
    } catch (e) { formError(err, e, { name, description: desc }); }
  }));
  name.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save.click(); } });
  name.focus();
}

// Hosts > Groups: list with host counts and targeting schedules, create, edit, delete.
async function openGroupsModal(onChange) {
  let changed = false;
  const tbody = h("tbody");
  const newName = h("input", { type: "text", maxlength: "63", placeholder: "new-group-name", "aria-label": "New group name", autocomplete: "off", spellcheck: "false" });
  const newDesc = h("input", { type: "text", maxlength: "500", placeholder: "Description (optional)", "aria-label": "Description", autocomplete: "off" });
  const err = errText();
  let list = [];
  const pager = makePager(() => render(), { sizes: [25, 50, 100], size: 25 });
  async function load() {
    list = await api("GET", "/api/groups");
    render();
  }
  function render() {
    const page = pager.slice(list);
    tbody.replaceChildren(...(page.length ? page.map((g) => h("tr", null,
      h("td", null, h("strong", null, g.name)),
      h("td", { class: "cell-sub" }, g.description || ""),
      h("td", null, countEl(g.host_count)),
      h("td", { class: "cell-sub" }, g.schedules.length ? g.schedules.map((s) => s.name).join(", ") : "-"),
      h("td", { class: "right nowrap" },
        btn("", () => openGroupEditModal(g, () => { changed = true; load().catch(toastError); }), { cls: "small ghost", ic: "edit", title: "Rename / describe" }),
        btn("", () => removeGroup(g), { cls: "small ghost", ic: "trash", title: "Delete group" })))) : [emptyRow(5, "No groups yet.")]));
  }
  async function removeGroup(g) {
    const msg = h("div", null,
      h("p", { class: "mt0" }, `Delete group “${g.name}”? It is removed from ${g.host_count} host(s); the hosts themselves stay.`),
      g.schedules.length ? h("div", { class: "callout warn mb0" },
        `${g.schedules.length} schedule(s) target this group: ${g.schedules.map((s) => s.name).join(", ")}. `
        + "They will no longer match these hosts and are flagged on the Schedules page.") : null);
    if (!(await confirmDialog("Delete group", msg, "Delete group", true))) return;
    try {
      const r = await api("DELETE", `/api/groups/${g.id}`);
      toast(`Group ${r.name} deleted (removed from ${r.hosts} host(s)).`, "success");
      changed = true;
      await load();
    } catch (e) { toastError(e); }
  }
  const createBtn = h("button", { class: "btn primary", type: "button" }, icon("plus"), "Create");
  createBtn.addEventListener("click", () => busy(createBtn, async () => {
    err.textContent = "";
    if (!newName.value.trim()) { invalid(err, newName, "Enter a group name."); return; }  // Um-10
    try {
      const g = await api("POST", "/api/groups", { name: newName.value.trim(), description: newDesc.value });
      newName.value = newDesc.value = "";
      changed = true;
      toast(`Group ${g.name} created.`, "success");
      await load();
      newName.focus();
    } catch (e) { formError(err, e, { name: newName, description: newDesc }); }
  }));
  // Enter creates, as in the host form's group picker (Um-10)
  [newName, newDesc].forEach((x) => x.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); createBtn.click(); }
  }));
  try { await load(); } catch (e) { toastError(e); return; }
  const m = openModal({
    title: "Host groups", wide: true,
    onClose: () => { if (changed) onChange(); },
    body: [
      h("p", { class: "muted mt0" }, "Hosts can only be put in groups listed here. INI import creates the groups of its [sections]."),
      h("div", { class: "group-create top" }, newName, newDesc, createBtn, h("span", { class: "spacer" }),
        pager.pageSize), err,
      h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, ["Group", "Description", "Hosts", "Schedules", ""].map((x) => h("th", null, x)))), tbody)),
      pager.bar],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Close")],
  });
  newName.focus();
}

async function deleteHost(host, after) {
  if (!(await confirmDialog("Delete host", `Delete ${host.name} and its pending-update data? Job history is kept.`, "Delete", true))) return;
  try {
    await api("DELETE", `/api/hosts/${host.id}`);
    toast(`Host ${host.name} deleted.`, "success");
    after();
  } catch (e) { toastError(e); }
}

const HOST_FILTERS = [
  ["all", "All hosts"], ["updates", "With pending updates"], ["security", "With security updates"],
  ["reboot", "Reboot required"], ["stale", "Stale / never scanned"], ["unreachable", "Unreachable"], ["uptodate", "Up to date"],
];
const HOST_FILTER_FN = {
  all: () => true, updates: (x) => x.updates_total > 0, security: (x) => x.updates_security > 0,
  reboot: (x) => x.reboot_required, stale: (x) => x.stale, unreachable: (x) => x.unreachable, uptodate: (x) => x.up_to_date,
};

async function pageHosts(ctx, el) {
  let hosts = [];
  const selected = new Set();
  const search = h("input", { type: "search", placeholder: "Search name, address, OS…", "aria-label": "Search hosts", autocomplete: "off", spellcheck: "false" });
  const filter = select(HOST_FILTERS, HOST_FILTER_FN[ctx.query.get("filter")] ? ctx.query.get("filter") : "all");
  filter.setAttribute("aria-label", "Filter hosts by state");
  const groupSel = h("select", { "aria-label": "Filter hosts by group" });
  const allBox = checkbox(false);
  allBox.setAttribute("aria-label", "Select every host on this page");
  const tbody = h("tbody");
  const selInfo = h("span", { class: "muted", "aria-live": "polite" });
  const scanSel = btn("Scan", () => quickScan({ hosts: [...selected] }), { cls: "small", ic: "scan", title: "Scan the selected hosts" });
  const patchSel = btn("Patch…", () => openJobModal({ kind: "patch", params: { hosts: [...selected] }, fixedTarget: true }), { cls: "small", ic: "patch", title: "Patch the selected hosts" });
  const rebootSel = btn("Reboot…", () => rebootHosts(hosts.filter((x) => selected.has(x.id))), { cls: "small", ic: "power", title: "Reboot the selected hosts" });
  const groupBtn = btn("Groups…", () => openBulkGroupsModal(hosts.filter((x) => selected.has(x.id)), load),
    { cls: "small", ic: "edit", title: "Add or remove groups on the selected hosts" });
  // Client-side paging of the filtered list; the selection (a Set of ids) survives page flips.
  const pager = makePager(() => renderRows());
  let pageRows = [];
  const selectAllLink = linkBtn("", () => {
    visible().forEach((x) => selected.add(x.id));
    renderRows();
  }, "hidden");
  const clearLink = linkBtn("clear", () => { selected.clear(); renderRows(); }, "hidden");
  const selBar = h("div", { class: "sel-bar hidden" }, selInfo, selectAllLink, clearLink, h("span", { class: "spacer" }),
    scanSel, patchSel, rebootSel, groupBtn);

  const visible = () => {
    const q = search.value.trim().toLowerCase();
    return hosts.filter((x) => HOST_FILTER_FN[filter.value](x)
      && (!groupSel.value || x.groups.includes(groupSel.value))
      && (!q || [x.name, x.address, x.os, x.kernel, x.notes, ...x.groups].some((v) => (v || "").toLowerCase().includes(q))));
  };
  function syncSelection() {
    for (const id of [...selected]) if (!hosts.some((x) => x.id === id)) selected.delete(id);
    const vis = visible();
    const shownIds = new Set(vis.map((x) => x.id));
    const hiddenSel = [...selected].filter((id) => !shownIds.has(id)).length;
    // Um-8: bulk actions act on every selected host - say when the filter hides some of them
    selInfo.textContent = selected.size ? `${selected.size} selected${hiddenSel ? ` (${hiddenSel} hidden by the filter)` : ""}` : "";
    selInfo.classList.toggle("warn-text", hiddenSel > 0);
    selBar.classList.toggle("hidden", !selected.size);
    clearLink.classList.toggle("hidden", !selected.size);
    scanSel.disabled = patchSel.disabled = rebootSel.disabled = groupBtn.disabled = !selected.size;
    // the header checkbox reflects (and acts on) the page on screen; the link extends it to every match
    allBox.checked = pageRows.length > 0 && pageRows.every((x) => selected.has(x.id));
    selectAllLink.textContent = `select all ${vis.length} matching`;
    selectAllLink.classList.toggle("hidden", !(allBox.checked && vis.some((x) => !selected.has(x.id))));
  }
  function renderRows() {
    pageRows = pager.slice(visible());
    const rows = pageRows.map((x) => {
      const box = checkbox(selected.has(x.id));
      box.setAttribute("aria-label", `Select ${x.name}`);
      box.addEventListener("change", () => { if (box.checked) selected.add(x.id); else selected.delete(x.id); syncSelection(); });
      const conn = `${x.ssh_user}@${x.address}${x.ssh_port !== 22 ? `:${x.ssh_port}` : ""}`;
      return h("tr", null,
        h("td", { class: "check" }, box),
        h("td", { class: "host-cell" }, h("a", { href: `#/hosts/${x.id}` }, h("strong", null, x.name)),
          h("div", { class: "cell-sub mono conn-sub" }, conn), x.notes ? h("div", { class: "cell-sub" }, x.notes) : null),
        h("td", { class: "mono nowrap col-conn" }, conn),
        h("td", null, h("span", { class: "badges" }, x.groups.map((g) => h("span", { class: "chip" }, g)))),
        h("td", { class: "os-cell" }, x.os || h("span", { class: "faint" }, "unknown"), h("div", { class: "cell-sub mono" }, x.kernel || "")),
        h("td", null, countEl(x.updates_total)),
        h("td", null, countEl(x.updates_security, true)),
        h("td", null, hostBadges(x)),
        h("td", { class: "nowrap" }, sshDot(x), x.last_contact_at ? relTime(x.last_contact_at) : "-"),
        h("td", null, timeEl(x.last_scan_at)),
        h("td", { class: "right nowrap" },
          btn("", () => quickScan({ hosts: [x.id] }), { cls: "small ghost", ic: "scan", title: "Scan now" }),
          btn("", () => openJobModal({ kind: "patch", params: { hosts: [x.id] }, fixedTarget: true }), { cls: "small ghost", ic: "patch", title: "Patch" }),
          btn("", () => rebootHosts([x], `Reboot ${x.name}`), { cls: `small ghost ${x.reboot_required ? "attn" : ""}`, ic: "power", title: x.reboot_required ? "Reboot (required)" : REBOOT_NOT_REQUIRED_TITLE }),
          btn("", () => openHostModal(x, load), { cls: "small ghost", ic: "edit", title: "Edit" }),
          btn("", () => deleteHost(x, load), { cls: "small ghost", ic: "trash", title: "Delete" })));
    });
    tbody.replaceChildren(...(rows.length ? rows : [emptyRow(11, hosts.length ? "No host matches the filter." : "No hosts yet - add one or import an Ansible INI inventory.")]));
    syncSelection();
  }
  async function load() {
    hosts = await api("GET", "/api/hosts");
    if (ctx.dead) return;
    const groups = [...new Set(hosts.flatMap((x) => x.groups))].sort();
    const keep = groupSel.value;
    groupSel.replaceChildren(h("option", { value: "" }, "All groups"), ...groups.map((g) => h("option", { value: g, selected: g === keep }, g)));
    renderRows();
  }
  allBox.addEventListener("change", () => {
    pageRows.forEach((x) => (allBox.checked ? selected.add(x.id) : selected.delete(x.id)));
    renderRows();
  });
  [search, filter, groupSel].forEach((x) => x.addEventListener(x === search ? "input" : "change", () => {
    pager.reset();
    renderRows();
  }));

  await load();
  // Um-9: the bulk actions get their own row, shown while hosts are selected (no lone wrapped button)
  const toolbar = h("div", { class: "toolbar" }, search, filter, groupSel, pager.pageSize, selBar);
  el.replaceChildren(
    pageHead(h("h1", null, "Hosts"), [
      btn("Scan all", () => quickScan({ all_hosts: true }), { ic: "scan" }),
      btn("Groups", () => openGroupsModal(load), { ic: "edit", title: "Create, rename and delete host groups" }),
      btn("Import INI", () => openImportModal(load), { ic: "upload" }),
      btn("Add host", () => openHostModal(null, load), { cls: "primary", ic: "plus" })]),
    stickyToolbar(toolbar, panel(null, [
      toolbar,
      h("div", { class: "table-wrap" }, h("table", { class: "hosts-table" },
        h("thead", null, h("tr", null, h("th", { class: "check" }, allBox),
          ["Host", "Connection", "Groups", "OS / kernel", "Updates", "Security", "Status", "SSH", "Last scan", ""]
            .map((x) => h("th", x === "Connection" ? { class: "col-conn" } : null, x)))),
        tbody)),
      pager.bar], { flush: true }), ctx));
  ctx.every(20000, () => load().catch(() => {}));
}

async function pageHost(ctx, el, id) {
  const selected = new Set();
  const search = h("input", { type: "search", placeholder: "Filter packages…", "aria-label": "Filter pending updates", autocomplete: "off", spellcheck: "false" });
  const secOnly = checkbox(false);
  const tbody = h("tbody");
  const patchPkgs = btn("Patch selected packages", () => openJobModal({
    kind: "patch", params: { hosts: [Number(id)], mode: "packages", packages: [...selected] },
    title: `Patch ${plural(selected.size, "package")}${host ? ` on ${host.name}` : ""}`, fixedTarget: true, allowKindChange: false,
  }), { cls: "small", ic: "patch" });
  let host = null, updates = [];
  const pendingPager = makePager(() => renderUpdates()); // client-side; selection survives page flips
  const jobHistory = hostJobHistory(Number(id));

  function renderUpdates() {
    const q = search.value.trim().toLowerCase();
    const filtered = updates.filter((u) => (!secOnly.checked || u.is_security) && (!q || u.name.toLowerCase().includes(q)));
    const rows = pendingPager.slice(filtered).map((u) => {
      const box = checkbox(selected.has(u.name));
      box.setAttribute("aria-label", `Select ${u.name}`);
      box.addEventListener("change", () => { if (box.checked) selected.add(u.name); else selected.delete(u.name); syncSel(); });
      return h("tr", null, h("td", { class: "check" }, box),
        h("td", { class: "mono" }, pkgName(u.name)),
        h("td", { class: "mono cell-sub" }, u.current_version || "(new)"),
        h("td", { class: "mono" }, u.new_version || "-"),
        h("td", { class: "cell-sub" }, u.repo || "-"),
        h("td", null, u.is_security ? h("span", { class: "badge red" }, "security") : h("span", { class: "badge" }, "regular")));
    });
    tbody.replaceChildren(...(rows.length ? rows : [emptyRow(6, host.last_scan_at
      ? (updates.length ? "No pending update matches the filter." : "No pending updates.") : "Never scanned – run a scan.")]));
    syncSel();
  }
  function syncSel() {
    for (const n of [...selected]) if (!updates.some((u) => u.name === n)) selected.delete(n);
    patchPkgs.disabled = !selected.size;
    patchPkgs.lastChild.textContent = selected.size ? `Patch ${selected.size} selected` : "Patch selected packages";
  }
  [search, secOnly].forEach((x) => x.addEventListener(x === search ? "input" : "change", () => {
    pendingPager.reset();
    renderUpdates();
  }));

  // Tabs survive the 20 s refresh: their content elements are built once.
  let tab = ctx.query.get("tab") === "installed" ? "installed" : "pending";
  const installed = installedTab(id, ctx, () => host);
  const pendingToolbar = h("div", { class: "toolbar" }, search, checkLabel(secOnly, "Security only"), pendingPager.pageSize,
    h("span", { class: "spacer" }), patchPkgs);
  const pendingBox = stickyToolbar(pendingToolbar, h("div", null,
    pendingToolbar,
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", { class: "check" }), ["Package", "Installed", "Available", "Repository", "Type"].map((x) => h("th", null, x)))),
      tbody)),
    pendingPager.bar), ctx);
  const tabPending = h("button", { type: "button", "aria-pressed": "false", onclick: () => setTab("pending") });
  const tabInstalled = h("button", { type: "button", "aria-pressed": "false", onclick: () => setTab("installed") }, "Installed");
  function setTab(t) {
    tab = t;
    tabPending.classList.toggle("on", t === "pending");
    tabInstalled.classList.toggle("on", t === "installed");
    tabPending.setAttribute("aria-pressed", String(t === "pending"));
    tabInstalled.setAttribute("aria-pressed", String(t === "installed"));
    pendingBox.classList.toggle("hidden", t !== "pending");
    installed.el.classList.toggle("hidden", t !== "installed");
    if (t === "installed") installed.show();
    const hash = `#/hosts/${id}${t === "installed" ? "?tab=installed" : ""}`;  // Back / reload keep the tab
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }

  async function load() {
    [host, updates] = await Promise.all([api("GET", `/api/hosts/${id}`), api("GET", `/api/hosts/${id}/updates`)]);
    if (ctx.dead) return;
    const sec = updates.filter((u) => u.is_security).length;
    const info = h("div", { class: "kv" },
      ...[["Connection", h("span", { class: "mono" }, `${host.ssh_user}@${host.address}:${host.ssh_port}`)],
        ["Groups", host.groups.length ? h("span", { class: "badges" }, host.groups.map((g) => h("span", { class: "chip" }, g))) : "-"],
        ["Operating system", host.os || "unknown"], ["Kernel", h("span", { class: "mono" }, host.kernel || "-")],
        ["Package manager", host.pkg_mgr || "-"],
        ["Last scan", host.last_scan_at ? `${fmtTime(host.last_scan_at)} (${relTime(host.last_scan_at)})` : "never"],
        ["SSH", h("span", null, sshDot(host), host.last_contact_ok === true ? "reachable" : host.last_contact_ok === false ? "failed" : "unknown",
          host.last_contact_at ? h("span", { class: "muted" }, ` - ${relTime(host.last_contact_at)}`) : null)],
        ["Last seen OK", host.last_seen_ok ? fmtTime(host.last_seen_ok) : "never"],
        ["Package inventory", host.last_pkg_sync_at ? `${fmtTime(host.last_pkg_sync_at)} (${relTime(host.last_pkg_sync_at)})` : "none yet - scan the host"],
        ["Notes", host.notes || "-"]].map(([k, v]) => h("div", null, h("span", null, k), h("span", null, v))));
    const scanned = !!host.last_scan_at;
    tabPending.textContent = scanned ? `Pending updates (${updates.length})` : "Pending updates";
    const scanNow = () => btn("Scan now", () => quickScan({ hosts: [host.id] }), { cls: "small", ic: "scan" });
    // UM-7: never scanned = no data, not "0 updates / no reboot"
    const tiles = scanned
      ? [tile("Pending updates", updates.length, `scanned ${relTime(host.last_scan_at)}`),
        tile("Security updates", sec, "from security pockets / advisories", "red", null, sec > 0),
        tile("Reboot", host.reboot_required ? "required" : "no", host.reboot_required ? "pending kernel/library update" : "not needed", "orange", null, host.reboot_required)]
      : ["Pending updates", "Security updates", "Reboot"].map((label) => tile(label, "–", "unknown – never scanned", "unknown"));
    fill(el,
      pageHead([h("h1", null, host.name), hostBadges(host)], [
        btn("Scan now", () => quickScan({ hosts: [host.id] }), { ic: "scan" }),
        btn("Patch…", () => openJobModal({ kind: "patch", params: { hosts: [host.id] }, fixedTarget: true }), { cls: "primary", ic: "patch" }),
        btn("Reboot…", () => rebootHosts([host], `Reboot ${host.name}`), { cls: host.reboot_required ? "warn" : "", ic: "power",
          title: host.reboot_required ? "Reboot (required)" : REBOOT_NOT_REQUIRED_TITLE }),
        btn("Edit", () => openHostModal(host, load), { ic: "edit" }),
        btn("Delete", () => deleteHost(host, () => { location.hash = "#/hosts"; }), { cls: "danger", ic: "trash" })]),
      host.last_contact_ok === false && host.last_error
        ? h("div", { class: "callout err", title: errorTitle(host.last_error) }, `Last contact failed: ${errorHead(host.last_error)}`,
          scanned ? null : h("span", { class: "muted" }, " – no data yet."), scanNow())
        : (scanned ? null : h("div", { class: "callout" }, "Never scanned – AnsiPatch has no package data for this host yet.", scanNow())),
      h("div", { class: "tiles" }, tiles),
      panel("Host details", info, { cls: "mb" }),
      hostFsPanel(host, load),
      panel(h("div", { class: "seg" }, tabPending, tabInstalled), [pendingBox, installed.el], { flush: true, cls: "mb" }),
      jobHistory.el);
    renderUpdates();
    setTab(tab);
    jobHistory.load().catch(() => {}); // keeps its page across the 20 s refresh
  }
  await load();
  ctx.every(20000, () => load().catch(() => {}));
}

// Host page > job history: every job that touched the host, paged on the server (/api/jobs?host_id=).
function hostJobHistory(hostId) {
  const body = h("div", null, jobsTable([]));
  const pager = makePager(() => load().catch(toastError), { sizes: [10, 50, 100], size: 10 });
  async function load() {
    const qs = new URLSearchParams({ host_id: String(hostId), limit: String(pager.limit), offset: String(pager.offset) });
    const { data: jobs, headers } = await api("GET", `/api/jobs?${qs}`, undefined, { withHeaders: true });
    body.replaceChildren(jobsTable(jobs, { empty: "No job has touched this host yet." }));
    pager.update(jobs.length, totalHeader(headers));
  }
  const el = panel("Job history", [body, pager.bar], { flush: true, actions: pager.pageSize });
  return { el, load };
}

/* ============================================================== sticky list toolbars */
// The toolbar of a list (search, filters, page size) sticks to the top of the viewport and the
// table headers of the same list stick right below it. The toolbar wraps on narrow screens, so
// its height is measured (ResizeObserver) into --list-toolbar-h on the container, read by th.
function stickyToolbar(toolbar, container, ctx = null) {
  toolbar.classList.add("sticky");
  container.classList.add("sticky-list");
  const sync = () => container.style.setProperty("--list-toolbar-h", `${toolbar.offsetHeight}px`);
  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(sync);
    ro.observe(toolbar);
    if (ctx) ctx.onCleanup(() => ro.disconnect());
  } else {
    sync();
  }
  return container;
}

/* ============================================================== wide tables (2.7 F-1) */
// A table wider than its panel scrolls sideways inside .table-wrap (.x-scroll) instead of pushing
// the whole page sideways. Only such wrappers get overflow: one that fits keeps overflow visible,
// so its th headers stay sticky below the list toolbar while the window scrolls (style.css).
// One ResizeObserver watches every wrapper and its table; a MutationObserver hands it the
// wrappers that pages and dialogs add, and takes back the removed ones.
function fitTables() {
  if (typeof ResizeObserver !== "function" || typeof MutationObserver !== "function") return;
  const tableOf = (wrap) => wrap.querySelector(":scope > table");
  const fit = (wrap) => {
    const table = tableOf(wrap);
    if (table) wrap.classList.toggle("x-scroll", table.offsetWidth > wrap.clientWidth + 1);
  };
  const ro = new ResizeObserver((entries) => {
    new Set(entries.map((e) => e.target.closest(".table-wrap")).filter(Boolean)).forEach(fit);
  });
  const each = (node, fn) => {
    if (node.nodeType !== 1) return;
    if (node.matches(".table-wrap")) fn(node);
    node.querySelectorAll(".table-wrap").forEach(fn);
  };
  const watch = (wrap) => {
    ro.observe(wrap);
    const table = tableOf(wrap);
    if (table) ro.observe(table);
  };
  const unwatch = (wrap) => {
    ro.unobserve(wrap);
    const table = tableOf(wrap);
    if (table) ro.unobserve(table);
  };
  new MutationObserver((records) => records.forEach((r) => {
    r.removedNodes.forEach((n) => each(n, unwatch));
    r.addedNodes.forEach((n) => each(n, watch));
  })).observe(document.body, { childList: true, subtree: true });
  document.querySelectorAll(".table-wrap").forEach(watch);
}

/* ============================================================== pagination */
// Classic pager shared by list pages: a "N / page" select for the toolbar plus a
// "‹ Back  x–y of total  Next ›" bar. `reload` re-runs the page's load() with pager.offset/limit.
// update(count, total): total = null when the API returns a bare list (jobs) - "next" is then
// enabled while the page comes back full.
// slice(rows): client-side lists (already fetched, filtered array) - keeps the current page across
// refreshes, steps back when the list shrank under it, returns the rows of the page and updates the bar.
function makePager(reload, { sizes = [50, 100, 200], size = sizes[0] } = {}) {
  const pageSize = select(sizes.map((n) => [String(n), `${n} / page`]), String(size));
  pageSize.classList.add("page-size"); // also used outside toolbars (panel heads): never full width
  pageSize.setAttribute("aria-label", "Rows per page");
  let offset = 0;
  const prevBtn = btn("", () => { offset = Math.max(0, offset - Number(pageSize.value)); reload(); },
    { cls: "small ghost", ic: "prev", title: "Previous page" });
  const nextBtn = btn("", () => { offset += Number(pageSize.value); reload(); },
    { cls: "small ghost", ic: "next", title: "Next page" });
  const infoEl = h("span", { class: "muted", "aria-live": "polite" });
  const bar = h("nav", { class: "toolbar pager hidden", "aria-label": "Pagination" }, prevBtn, infoEl, nextBtn);
  pageSize.addEventListener("change", () => { offset = 0; reload(); });
  return {
    pageSize, bar,
    get offset() { return offset; },
    get limit() { return Number(pageSize.value); },
    reset() { offset = 0; },
    // page size and offset from the URL (Jobs: ?limit=&offset=), ignored when not valid
    restore(off, lim) {
      if (sizes.includes(Number(lim))) pageSize.value = String(Number(lim));
      const o = Number(off);
      if (Number.isInteger(o) && o > 0) offset = o - (o % Number(pageSize.value));
    },
    update(count, total = null) {
      infoEl.textContent = count ? (total !== null ? `${offset + 1}–${offset + count} of ${total}`
        : `${offset + 1}–${offset + count}`) : "";
      prevBtn.disabled = offset === 0;
      nextBtn.disabled = total !== null ? offset + count >= total : count < Number(pageSize.value);
      const lastPage = total !== null ? total <= Number(pageSize.value) : count < Number(pageSize.value);
      bar.classList.toggle("hidden", offset === 0 && lastPage);
    },
    slice(rows) {
      const limit = Number(pageSize.value);
      if (offset >= rows.length) offset = rows.length ? Math.floor((rows.length - 1) / limit) * limit : 0;
      const page = rows.slice(offset, offset + limit);
      this.update(page.length, rows.length);
      return page;
    },
  };
}

/* ============================================================== packages (v2.2) */
const pkgHref = (name) => `#/packages/${encodeURIComponent(name)}`;
const searchable = (q) => q.split(":")[0].trim().length >= 2;
// Long version strings may wrap after "-" / "." (via <wbr>, so copy-paste stays intact).
const breakable = (text) => String(text).split(/(?<=[-.~])/).flatMap((part, i) => (i ? [document.createElement("wbr"), part] : [part]));

// "3.0.13-0ubuntu3.16 x2" chips, newest first, the rest folded into "+N more".
function versionChips(versions, max = 3) {
  if (!versions || !versions.length) return h("span", { class: "faint" }, "-");
  return h("span", { class: "badges" },
    versions.slice(0, max).map((v) => h("span", { class: "chip mono", title: `${v.hosts} host(s)` }, `${v.version} ×${v.hosts}`)),
    versions.length > max ? h("span", { class: "chip", title: versions.slice(max).map((v) => `${v.version} ×${v.hosts}`).join("\n") }, `+${versions.length - max} more`) : null);
}

// Hosts without a package inventory: never scanned, or last scanned before 2.2 (B-8 / Um-14).
function noDataCallout(hosts, label = "are not counted (unknown, not \"not installed\")") {
  if (!hosts || !hosts.length) return null;
  const never = hosts.filter((x) => !x.last_scan_at);
  const old = hosts.filter((x) => x.last_scan_at);
  const names = (list) => h("strong", { translate: "no" }, list.map((x) => x.name).join(", "));
  return h("div", { class: "callout warn" },
    never.length ? [`${plural(never.length, "host")} never scanned: `, names(never), ". "] : null,
    old.length ? [`${plural(old.length, "host")} last scanned before AnsiPatch 2.2 (no package inventory): `, names(old), ". "] : null,
    `They ${label}.`,
    btn("Scan them", () => quickScan({ hosts: hosts.map((x) => x.id) }), { cls: "small", ic: "scan" }));
}

// Newest pending version per OS release (B-3): "3.0.13-0ubuntu3.16" [Ubuntu 24.04 ×3], "+1 other release".
function pendingVersionChips(groups, max = 2) {
  if (!groups || !groups.length) return h("span", { class: "faint" }, "-");
  const label = (g) => `${g.release}: ${g.newest} (${plural(g.hosts, "host")})`;
  return h("span", { class: "badges" },
    groups.slice(0, max).map((g) => h("span", { class: "chip mono", title: label(g) }, g.newest,
      groups.length > 1 ? h("span", { class: "rel" }, g.release) : null)),
    groups.length > max ? h("span", { class: "chip", title: groups.slice(max).map(label).join("\n") },
      `+${plural(groups.length - max, "other release")}`) : null);
}
let lastPackagesHash = "#/packages";  // "back to search" on a package page returns to this (Um-15)

async function pagePackages(ctx, el) {
  const search = h("input", { type: "search", class: "big-search", maxlength: "100", autocomplete: "off",
    placeholder: "Package name: openssl, libssl*, ?url…", value: ctx.query.get("q") || "", "aria-label": "Search packages", spellcheck: "false" });
  // Without a search the page opens on the short, interesting list: packages with a pending update.
  const scope = select([["all", "Installed or pending"], ["installed", "Installed"], ["pending", "Pending update"],
    ["security", "Pending security update"]],
    ctx.query.get("scope") || (ctx.query.get("q") ? "all" : "pending"));
  scope.setAttribute("aria-label", "Package scope");
  // UM-1: typing searches every installed or pending package unless the user picked a scope
  let scopePicked = !!ctx.query.get("scope");
  const info = h("div", { "aria-live": "polite" });
  const body = h("div");
  const pager = makePager(() => load().catch(toastError));
  async function load() {
    const q = search.value.trim();
    lastPackagesHash = `#/packages${q ? `?${new URLSearchParams({ q, scope: scope.value })}` : ""}`;
    history.replaceState(null, "", lastPackagesHash);
    pager.bar.classList.add("hidden");
    if (q && !searchable(q)) {
      info.replaceChildren();
      body.replaceChildren(h("div", { class: "empty" }, "Type at least 2 characters. Substring match; * and ? work as globs (libssl* = starts with libssl)."));
      return;
    }
    let r;
    const params = new URLSearchParams({ scope: scope.value, limit: String(pager.limit), offset: String(pager.offset) });
    if (q) params.set("q", q);
    try {
      r = await api("GET", `/api/packages?${params}`);
    } catch (e) {
      if (!ctx.dead) { info.replaceChildren(); body.replaceChildren(errorBox(e)); }  // B-4: no stale result line
      return;
    }
    if (ctx.dead || search.value.trim() !== q) return; // a newer search is on its way
    const scopeLabel = { all: "installed or pending", installed: "installed", pending: "with a pending update", security: "with a pending security update" }[r.scope];
    const noData = (r.hosts_no_data || []).length;
    const across = noData ? `across ${plural(r.hosts_total - noData, "host")} with an inventory (${noData} without data)`
      : `across ${plural(r.hosts_total, "host")}`;
    fill(info, h("p", { class: "muted m0 mb" },
      q ? `${plural(r.total, "package")} ${scopeLabel} ${r.total === 1 ? "matches" : "match"} “${r.query}” ${across}.`
        : `${plural(r.total, "package")} ${scopeLabel} ${across}. Type to narrow down.`,
      q && r.scope !== "all" ? [" ", linkBtn("Search all installed packages", () => {
        scope.value = "all";
        scopePicked = true;
        restart();
      })] : null),
      noDataCallout(r.hosts_no_data));
    const rows = r.items.map((p) => h("tr", { class: "clickable", onclick: () => { location.hash = pkgHref(p.name); } },
      h("td", { class: "mono" }, h("a", { href: pkgHref(p.name) }, p.name)),
      h("td", null, p.installed_hosts ? `${p.installed_hosts} host(s)` : h("span", { class: "faint" }, "none")),
      h("td", null, versionChips(p.versions)),
      h("td", null, p.pending_hosts ? `${p.pending_hosts} host(s)` : h("span", { class: "faint" }, "-"),
        p.security_hosts ? h("span", { class: "badge red ms" }, `${p.security_hosts} security`) : null),
      h("td", null, pendingVersionChips(p.pending_versions))));
    body.replaceChildren(h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Package", "Installed on", "Installed versions", "Pending update on", "Pending versions"].map((x) => h("th", null, x)))),
      h("tbody", null, rows.length ? rows : emptyRow(5, "No package matches.")))));
    pager.update(r.items.length, r.total);
  }
  const restart = () => { pager.reset(); load().catch(toastError); };
  search.addEventListener("input", () => {
    if (!scopePicked) scope.value = search.value.trim() ? "all" : "pending";
  });
  search.addEventListener("input", debounce(restart, 300));
  scope.addEventListener("change", () => { scopePicked = true; restart(); });
  const toolbar = h("div", { class: "toolbar" }, search, scope, pager.pageSize);
  el.replaceChildren(
    pageHead(h("h1", null, "Packages")),
    stickyToolbar(toolbar, panel(null, [toolbar, h("div", { class: "panel-body" }, info, body), pager.bar], { flush: true }), ctx));
  search.focus();
  await load();
}

// Package version history (2.6): patch/rollback jobs that changed it + the version each checkpoint recorded.
const HISTORY_KIND = { patch: "patch", rollback: "rollback", checkpoint: "checkpoint" };
// Um-13: every (dry-run) patch records a checkpoint row; consecutive checkpoint rows of one host and
// package with the same version fold into the newest one ("+3 earlier checkpoints").
function foldCheckpoints(events) {
  const out = [];
  const last = new Map();
  for (const e of events) {
    const key = `${e.host_id ?? e.host_name}|${e.package}`;
    const prev = last.get(key);
    if (e.kind === "checkpoint" && prev && prev.kind === "checkpoint" && prev.version === e.version) {
      prev.folded.push(e.job_id);
      continue;
    }
    const row = { ...e, folded: [] };
    out.push(row);
    last.set(key, row);
  }
  return out;
}
function historyChange(e) {
  if (e.kind === "checkpoint") {
    return h("span", { class: "muted" }, "recorded at ", h("span", { class: "mono" }, e.version),
      e.folded && e.folded.length ? h("span", { class: "chip ms", title: `Same version in the checkpoints of patch jobs ${e.folded.map((j) => `#${j}`).join(", ")}` },
        `+${plural(e.folded.length, "earlier checkpoint")}`) : null);
  }
  if (!e.from) return [h("span", { class: "muted" }, "installed "), h("span", { class: "mono" }, e.to)];
  if (!e.to) return [h("span", { class: "mono" }, e.from), h("span", { class: "muted" }, " removed")];
  return h("span", { class: "mono" }, `${e.from} → ${e.to}`);
}
function historyTable(events, { withHost = true } = {}) {
  const head = ["When", ...(withHost ? ["Host"] : []), "Job", "Package", "Change"];
  const rows = foldCheckpoints(events).map((e) => h("tr", { class: e.kind === "checkpoint" ? "muted-row" : "" },
    h("td", { class: "nowrap" }, timeEl(e.at)),
    withHost ? h("td", null, e.host_id ? h("a", { href: `#/hosts/${e.host_id}` }, e.host_name) : e.host_name) : null,
    // a checkpoint row names the patch job that took it (the id is a job id, Um-13)
    h("td", { class: "nowrap" }, e.kind === "checkpoint"
      ? [h("span", { class: "badge" }, "checkpoint"), " of ", h("a", { href: `#/jobs/${e.job_id}`, title: e.job_name || "" }, `patch #${e.job_id}`)]
      : [kindBadge(HISTORY_KIND[e.kind] || e.kind), " ", h("a", { href: `#/jobs/${e.job_id}`, title: e.job_name || "" }, `#${e.job_id}`)],
      e.host_status === "failed" ? h("span", { class: "badge red ms", title: "The job failed on this host after this change" }, "failed") : null),
    h("td", { class: "mono cell-sub" }, pkgName(e.package)),
    h("td", null, historyChange(e))));
  return h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, head.map((x) => h("th", null, x)))),
    h("tbody", null, rows.length ? rows : emptyRow(head.length, "No recorded change: no patch or rollback job changed this package, and no checkpoint lists it."))));
}
async function openPackageHistoryModal(hostId, name) {
  let r;
  try { r = await api("GET", `/api/hosts/${hostId}/packages/${encodeURIComponent(name)}/history`); } catch (e) { toastError(e); return; }
  const now = r.current.length ? r.current.map((i) => `${i.version}${i.arch ? ` ${i.arch}` : ""}`).join(", ") : "not installed";
  const pending = r.pending.map((x) => x.new_version).filter(Boolean);
  const m = openModal({
    title: `${r.name} on ${r.host.name}`, wide: true,
    body: [h("div", { class: "kv mb" },
      h("div", null, h("span", null, "Installed now"), h("span", { class: "mono" }, now)),
      h("div", null, h("span", null, "Pending update"), h("span", { class: "mono" }, pending.length ? pending.join(", ") : "-")),
      h("div", null, h("span", null, "Inventory synced"), h("span", null, r.last_pkg_sync_at ? timeEl(r.last_pkg_sync_at) : "never"))),
      historyTable(r.events, { withHost: false })],
    foot: [h("a", { class: "btn", href: pkgHref(r.name), onclick: () => m.close() }, "All hosts"),
      h("button", { class: "btn", onclick: () => m.close() }, "Close")],
  });
}

async function pagePackage(ctx, el, encoded) {
  const name = decodeURIComponent(encoded);
  const selected = new Set();
  let first = true;
  const allBox = checkbox(false);
  const selInfo = h("span", { class: "muted" });
  const patchBtn = btn("Patch this package on selected hosts", () => openJobModal({
    kind: "patch", params: { hosts: [...selected], mode: "packages", packages: [name] },
    title: `Patch ${name} on ${plural(selected.size, "host")}`, fixedTarget: true, allowKindChange: false,
  }), { cls: "primary", ic: "patch" });
  const scanBtn = btn("Scan selected hosts", () => quickScan({ hosts: [...selected] }), { ic: "scan" });
  let hosts = [];
  let pageRows = [];
  let d = null;
  let serverIds = new Set();
  // Hosts / History tabs; the history is loaded when its tab opens (and on the 30 s refresh while open).
  let tab = ctx.query.get("tab") === "history" ? "history" : "hosts";
  const historyBox = h("div", null, h("div", { class: "empty" }, "Loading…"));
  const tabHosts = h("button", { type: "button", "aria-pressed": "false", onclick: () => setTab("hosts") }, "Hosts");
  const tabHistory = h("button", { type: "button", "aria-pressed": "false", onclick: () => setTab("history") }, "History");
  async function loadHistory() {
    try {
      const r = await api("GET", `/api/packages/${encodeURIComponent(name)}/history`);
      if (!ctx.dead) historyBox.replaceChildren(historyTable(r.events),
        r.events.length >= r.limit ? h("p", { class: "muted" }, `Newest ${r.limit} events shown.`) : null);
    } catch (e) { historyBox.replaceChildren(errorBox(e)); }
  }
  function setTab(t) {
    tab = t;
    [[tabHosts, "hosts"], [tabHistory, "history"]].forEach(([b, k]) => { b.classList.toggle("on", t === k); b.setAttribute("aria-pressed", String(t === k)); });
    if (t === "history") loadHistory();
    const hash = `${pkgHref(name)}${t === "history" ? "?tab=history" : ""}`;  // Um-13: the tab stays in the URL
    if (location.hash !== hash) history.replaceState(null, "", hash);
    render();
  }
  // Client-side paging of the host table; the selection survives page flips and the 30 s refresh.
  const pager = makePager(() => render());
  const selectAllLink = linkBtn("", () => {
    hosts.forEach((x) => selected.add(x.host_id));
    render();
  }, "hidden");
  allBox.setAttribute("aria-label", "Select every host on this page");
  const sync = () => {
    selInfo.textContent = selected.size ? `${selected.size} selected` : "";
    patchBtn.disabled = scanBtn.disabled = !selected.size;
    allBox.checked = pageRows.length > 0 && pageRows.every((x) => selected.has(x.host_id)); // the page on screen
    selectAllLink.textContent = `select all ${hosts.length}`;
    selectAllLink.classList.toggle("hidden", !(allBox.checked && hosts.some((x) => !selected.has(x.host_id))));
  };
  allBox.addEventListener("change", () => {
    pageRows.forEach((x) => (allBox.checked ? selected.add(x.host_id) : selected.delete(x.host_id)));
    render();
  });

  async function load() {
    d = await api("GET", `/api/packages/${encodeURIComponent(name)}`);
    if (ctx.dead) return;
    hosts = d.hosts;
    if (first) {
      // the AnsiPatch server is never preselected (UM-5); ticking it asks first
      try { serverIds = new Set((await api("GET", "/api/hosts")).filter((x) => x.is_server).map((x) => x.id)); } catch { /* no badge */ }
      hosts.filter((x) => x.pending.length && !serverIds.has(x.host_id)).forEach((x) => selected.add(x.host_id)); // preselect: update pending
      first = false;
    }
    for (const id of [...selected]) if (!hosts.some((x) => x.host_id === id)) selected.delete(id);
    render();
  }
  function render() {
    const s = d.summary;
    pageRows = pager.slice(hosts);
    const rows = pageRows.map((x) => {
      const box = checkbox(selected.has(x.host_id));
      box.setAttribute("aria-label", `Select ${x.host_name}`);
      const own = serverIds.has(x.host_id);
      box.addEventListener("change", async () => {
        if (own && box.checked) { box.checked = false; box.checked = await confirmServerHost({ name: x.host_name }); }
        if (box.checked) selected.add(x.host_id); else selected.delete(x.host_id);
        sync();
      });
      return h("tr", null,
        h("td", { class: "check" }, box),
        h("td", { class: "host-cell" }, h("a", { href: `#/hosts/${x.host_id}` }, x.host_name), own ? serverBadge() : null, h("div", { class: "cell-sub" }, x.os || "")),
        h("td", null, h("span", { class: "badges" }, x.groups.map((g) => h("span", { class: "chip" }, g)))),
        h("td", { class: "mono" }, x.has_inventory
          ? (x.installed.length ? x.installed.map((i) => h("div", null, i.version, i.arch ? h("span", { class: "faint" }, ` ${i.arch}`) : null)) : h("span", { class: "faint" }, "not installed"))
          : h("span", { class: "badge yellow", title: "No package inventory yet: scan this host" }, "no data")),
        h("td", { class: "mono" }, x.pending_new_version || h("span", { class: "faint" }, "-"),
          x.is_security ? h("span", { class: "badge red ms" }, "security") : null),
        h("td", null, x.has_inventory ? timeEl(x.last_pkg_sync_at) : "-",
          x.stale ? h("span", { class: "badge yellow ms" }, "stale") : null));
    });
    // B-3: the newest pending version inside each OS release - never compared across distributions
    const pv = s.pending_versions || [];
    const tiles = h("div", { class: "tiles" },
      tile("Installed on", s.installed_hosts, `of ${plural(d.hosts_total, "host")}`),
      tile("Pending update", s.pending_hosts, "host(s)", "orange", null, s.pending_hosts > 0),
      tile("Security", s.security_hosts, "host(s) with a security update", "red", null, s.security_hosts > 0),
      tile("Pending versions", pv.length ? h("span", { class: "tile-versions" }, pv.slice(0, 3).map((g) => h("span", { class: "tile-version", title: `${g.release}: ${plural(g.hosts, "host")}` },
        breakable(g.newest), pv.length > 1 || g.release ? h("span", { class: "rel" }, `${g.release} · ${plural(g.hosts, "host")}`) : null)))
        : h("span", { class: "tile-version" }, "-"),
      pv.length > 3 ? `+${plural(pv.length - 3, "other release")}` : (pv.length ? "newest per OS release" : "no pending update"), "green"));
    // Um-15: an unknown name is said so, instead of a row of zeros
    const unknown = !hosts.length;
    fill(el,
      pageHead([h("h1", { class: "pkg-title" }, d.name), h("a", { href: lastPackagesHash, class: "muted" }, "back to search")], unknown ? [] : [patchBtn, scanBtn]),
      unknown ? h("div", { class: "callout" }, "No host has a package called ", h("strong", { class: "mono" }, d.name),
        " installed or pending (hosts without a package inventory are not counted).") : tiles,
      unknown ? null : h("div", { class: "grid grid-2 mb" },
        panel("Installed versions", versionChips(s.versions, 12)),
        panel("Available versions (pending updates)", versionChips(s.new_versions, 12))),
      noDataCallout(d.hosts_no_data.filter((x) => !hosts.some((y) => y.host_id === x.id)), "may have it installed too"),
      h("div", { class: "seg mb" }, tabHosts, tabHistory),
      tab === "history"
        ? panel(h("h2", null, "Version history"), historyBox, { flush: true })
        : panel(h("div", { class: "actions" }, h("h2", null, "Hosts"), selInfo, selectAllLink), [h("div", { class: "table-wrap" }, h("table", null,
          h("thead", null, h("tr", null, h("th", { class: "check" }, allBox), ["Host", "Groups", "Installed", "Available", "Inventory synced"].map((x) => h("th", null, x)))),
          h("tbody", null, rows.length ? rows : emptyRow(6, "No host with an inventory has this package installed or pending.")))),
        pager.bar], { flush: true, actions: pager.pageSize }));
    sync();
  }
  await load();
  setTab(tab);
  ctx.every(30000, () => load().then(() => (tab === "history" ? loadHistory() : null)).catch(() => {}));
}

// Host page > "Installed" tab: lazy-loaded, own search, paginated, sticky toolbar.
function installedTab(hostId, ctx = null, getHost = () => null) {
  let loaded = false;
  const search = h("input", { type: "search", placeholder: "Filter installed packages (2+ chars, * ? globs)", maxlength: "100", "aria-label": "Filter installed packages", autocomplete: "off", spellcheck: "false" });
  const info = h("span", { class: "muted" });
  const tbody = h("tbody");
  const pager = makePager(() => load().catch(toastError), { size: 200 });
  async function load() {
    const q = search.value.trim();
    const qs = new URLSearchParams({ limit: String(pager.limit), offset: String(pager.offset) });
    if (searchable(q)) qs.set("q", q);
    let r;
    try { r = await api("GET", `/api/hosts/${hostId}/packages?${qs}`); } catch (e) { tbody.replaceChildren(emptyRow(5, e.message)); return; }
    info.textContent = r.last_pkg_sync_at ? `${r.total} package(s) - inventory synced ${relTime(r.last_pkg_sync_at)}` : "";
    // B-8: "never scanned" and "scanned before 2.2 (no inventory)" are different situations
    const hostNow = getHost();
    const noInventory = hostNow && !hostNow.last_scan_at ? "Never scanned – run a scan."
      : "No package inventory yet: the last scan predates AnsiPatch 2.2 – run a scan.";
    tbody.replaceChildren(...(r.items.length ? r.items.map((p) => h("tr", null,
      h("td", { class: "mono" }, h("a", { href: pkgHref(p.name) }, p.name)),
      h("td", { class: "mono cell-sub" }, p.version),
      h("td", { class: "cell-sub" }, p.arch || "-"),
      h("td", { class: "mono" }, p.new_version || h("span", { class: "faint" }, "-"),
        p.is_security ? h("span", { class: "badge red ms" }, "security") : null),
      h("td", { class: "right" }, linkBtn("History", () => openPackageHistoryModal(hostId, p.name))))) : [emptyRow(5, r.last_pkg_sync_at ? "No package matches." : noInventory)]));
    pager.update(r.items.length, r.total);
  }
  search.addEventListener("input", debounce(() => { pager.reset(); load(); }, 300));
  const toolbar = h("div", { class: "toolbar" }, search, pager.pageSize, h("span", { class: "spacer" }), info);
  const el = stickyToolbar(toolbar, h("div", null,
    toolbar,
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Package", "Installed", "Arch", "Available", ""].map((x) => h("th", null, x)))), tbody)),
    pager.bar), ctx);
  return { el, show: () => { if (!loaded) { loaded = true; load(); } } };
}

/* ============================================================== jobs */
async function cancelJob(job, after) {
  const queued = job.status === "queued";
  const text = queued ? `Cancel job #${job.id}? It has not started yet: nothing runs on the hosts.`
    : `Cancel job #${job.id}? The running playbook is stopped; hosts already patched stay patched.`;
  if (!(await confirmDialog("Cancel job", text, "Cancel job", true, queued ? "Keep it queued" : "Keep running"))) return;
  try {
    const r = await api("POST", `/api/jobs/${job.id}/cancel`);
    toast(`Job #${job.id}: ${r.status}`, "info");
    after();
  } catch (e) { toastError(e); }
}

// X-Total-Count of GET /api/jobs (null when absent: the pager then guesses from full pages).
function totalHeader(headers) {
  const v = headers && headers.get("X-Total-Count");
  return v !== null && v !== undefined && /^\d+$/.test(v) ? Number(v) : null;
}

// Filters and pager live in the URL (#/jobs?status=running&kind=patch&q=&host=3&offset=50&limit=100):
// links can point at a filtered list and Back returns to it (2.7, Um-16 / Um-3).
const JOB_KINDS = ["scan", "patch", "rollback", "reboot", "etc-diff", "etc-restore"];
const JOB_STATUSES = ["queued", "running", "success", "partial", "failed", "canceled"];
async function pageJobs(ctx, el) {
  const q0 = ctx.query;
  const kind = select([["", "All types"], ...JOB_KINDS.map((k) => [k, KIND_LABELS[k]])], JOB_KINDS.includes(q0.get("kind")) ? q0.get("kind") : "");
  kind.setAttribute("aria-label", "Job type");
  const status = select([["", "Any status"], ...JOB_STATUSES.map((x) => [x, x])], JOB_STATUSES.includes(q0.get("status")) ? q0.get("status") : "");
  status.setAttribute("aria-label", "Job status");
  const search = h("input", { type: "search", placeholder: "Search name or #id…", maxlength: "100", "aria-label": "Search jobs",
    autocomplete: "off", spellcheck: "false", value: q0.get("q") || "" });
  const wantHost = /^\d+$/.test(q0.get("host") || "") ? q0.get("host") : "";
  const hostSel = h("select", { "aria-label": "Host" }, h("option", { value: "" }, "All hosts"));
  try {
    const hosts = await api("GET", "/api/hosts");
    hostSel.append(...hosts.map((x) => h("option", { value: String(x.id), selected: String(x.id) === wantHost }, x.name)));
  } catch (e) { /* the list works without the host filter */ }
  if (wantHost && hostSel.value !== wantHost) hostSel.append(h("option", { value: wantHost, selected: true }, `host #${wantHost}`));
  const body = h("div");
  const pager = makePager(() => load().catch(toastError));
  pager.restore(q0.get("offset"), q0.get("limit"));
  const filtered = () => !!(search.value.trim() || kind.value || status.value || hostSel.value);
  const clear = linkBtn("Clear filters", () => {
    search.value = kind.value = status.value = hostSel.value = "";
    pager.reset();
    load().catch(toastError);
  }, "hidden");
  function writeUrl() {
    const u = new URLSearchParams();
    if (search.value.trim()) u.set("q", search.value.trim());
    if (kind.value) u.set("kind", kind.value);
    if (status.value) u.set("status", status.value);
    if (hostSel.value) u.set("host", hostSel.value);
    if (pager.offset) u.set("offset", String(pager.offset));
    if (pager.limit !== 50) u.set("limit", String(pager.limit));
    const hash = `#/jobs${[...u].length ? `?${u}` : ""}`;
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }
  async function load() {
    writeUrl();
    clear.classList.toggle("hidden", !filtered());
    const qs = new URLSearchParams({ limit: String(pager.limit), offset: String(pager.offset) });
    if (search.value.trim()) qs.set("q", search.value.trim());
    if (kind.value) qs.set("kind", kind.value);
    if (status.value) qs.set("status", status.value);
    if (hostSel.value) qs.set("host_id", hostSel.value);
    const { data: jobs, headers } = await api("GET", `/api/jobs?${qs}`, undefined, { withHeaders: true });
    if (ctx.dead) return;
    body.replaceChildren(jobsTable(jobs, { onCancel: (j) => cancelJob(j, load),
      empty: filtered() ? "No job matches the filters." : "No jobs yet." }));
    pager.update(jobs.length, totalHeader(headers));
  }
  [kind, status, hostSel].forEach((x) => x.addEventListener("change", () => { pager.reset(); load().catch(toastError); }));
  search.addEventListener("input", debounce(() => { pager.reset(); load().catch(toastError); }, 250));
  await load();
  const toolbar = h("div", { class: "toolbar" }, search, kind, status, hostSel, clear, h("span", { class: "spacer" }), pager.pageSize);
  el.replaceChildren(
    pageHead(h("h1", null, "Jobs"), [btn("New job", () => openJobModal(), { cls: "primary", ic: "plus" })]),
    stickyToolbar(toolbar, panel(null, [toolbar, body, pager.bar], { flush: true }), ctx));
  ctx.every(5000, () => load().catch(() => {}));
}

function lineClass(ev) {
  const t = ev.event_type || "";
  if (t.startsWith("ansipatch")) return "ansipatch";
  if (t === "playbook_on_task_start" || t === "playbook_on_play_start" || t === "playbook_on_handler_task_start") return "task";
  if (t === "runner_on_failed" || t === "runner_on_unreachable") return "failed";
  if (t === "runner_on_skipped") return "skipped";
  if (t === "playbook_on_stats") return "stats";
  if (t === "verbose") return "verbose";
  if (t === "runner_on_ok") return ev.stdout.startsWith("changed") ? "changed" : "ok";
  return "";
}

// Rollback plan item actions (see app/rollback.py classify()).
const RB_ACTIONS = {
  downgrade: ["downgrade", "blue", "Goes back to the checkpoint version"],
  reinstall: ["reinstall", "purple", "Removed by the patch - reinstalled at the checkpoint version"],
  excluded: ["excluded - stateful", "red", "Matches Settings > Rollback exclusions (database/stateful package): NOT rolled back"],
  kernel: ["kernel - not touched", "", "Kernels are never downgraded: boot the previous kernel from GRUB"],
  new: ["new - left installed", "", "Installed by the patch, no previous version to go back to"],
  invalid: ["invalid", "red", "Unexpected package name or version - skipped"],
};
const rbBadge = (action, reason) => {
  const [label, color, tip] = RB_ACTIONS[action] || [action, "", ""];
  return h("span", { class: `badge ${color}`, title: reason || tip }, label);
};

// 2.7 (F-25): helper directories (may hold an /etc archive) still on some host after the job
const CLEANUP_ATTEMPTS = 3;  // app/runner.py MAX_CLEANUP_ATTEMPTS
function cleanupBadge(job) {
  const c = (job.summary && job.summary.cleanup) || {};
  const failed = Object.keys(c.failed || {});
  // N-1: a failed attempt that is retried stays "pending"; "failed" only once AnsiPatch gave up
  if (job.cleanup_pending && !isActive(job) && !c.gave_up) {
    return failed.length
      ? h("span", { class: "badge orange", title: `Not cleaned yet: ${failed.join(", ")} (attempt ${c.attempts || 1} of ${CLEANUP_ATTEMPTS}) - retried when AnsiPatch starts` }, "cleanup pending (retry at restart)")
      : h("span", { class: "badge orange", title: "Helper directories are removed when AnsiPatch starts" }, "cleanup pending");
  }
  return c.gave_up ? h("span", { class: "badge red", title: `Remove /var/lib/ansipatch/jobs/${job.id} by hand on: ${failed.join(", ")}` }, "cleanup failed") : null;
}

// Hosts table of a job: the columns depend on the kind (Um-18) - a reboot has no package columns,
// an /etc job shows files, a filesystem rollback shows its snapshot instead of package counts (UM-8).
function jobHostColumns(job) {
  const p = job.params || {};
  const fsRollback = job.kind === "rollback" && p.method === "fs";
  const pkgJob = job.kind === "patch" || (job.kind === "rollback" && !fsRollback);
  const cols = [
    ["Host", (jh) => (jh.host_id ? h("a", { href: `#/hosts/${jh.host_id}` }, jh.host_name) : jh.host_name), () => ({ class: "nowrap", translate: "no" })],
    ["Status", (jh) => statusBadge(jh.status)],
  ];
  if (pkgJob) {
    cols.push(["Packages", (jh) => {
      const n = (jh.changed_pkgs || []).length;
      return n ? `${n}${(jh.result || {}).dry_run ? " (would)" : ""}` : "0";
    }]);
  }
  if (fsRollback) cols.push(["Filesystem snapshot", (jh) => fsRollbackCell(jh, !!p.dry_run)]);
  if (job.kind === "scan" || job.kind === "patch" || job.kind === "rollback") {
    cols.push(["Pending (all / sec)", (jh) => {
      const r = jh.result || {};
      return r.updates_total !== undefined ? [countEl(r.updates_total), " / ", countEl(r.updates_security, true)] : "-";
    }]);
  }
  if (job.kind !== "etc-diff" && job.kind !== "etc-restore") {
    cols.push(["Reboot", (jh) => {
      const r = jh.result || {};
      // 2.8: a reboot job leaves a host that does not need a reboot alone (result.skipped, host "ok");
      // UM-1: one whose check could not tell is skipped too - amber, the reason and its warning say so
      const skipped = job.kind === "reboot" && r.skipped && !r.rebooted;
      const unknown = skipped && r.reason === REBOOT_REASON_UNKNOWN;
      return [r.rebooted ? h("span", { class: "badge blue" }, "rebooted")
        : unknown ? h("span", { class: "badge orange", title: "Not rebooted: AnsiPatch could not tell whether the host needs a reboot (see its warning). Use Force reboot to reboot it anyway." }, "skipped")
          : skipped ? h("span", { class: "badge", title: "Not rebooted: the host did not need a reboot. Use Force reboot to reboot it anyway." }, "skipped")
            : r.reboot_required ? h("span", { class: "badge orange" }, "required") : r.os ? "no" : "-",
      skipped ? h("div", { class: "cell-sub" }, r.reason || "no reboot required") : null,
      job.kind === "reboot" && r.kernel ? h("div", { class: "cell-sub mono" }, r.kernel) : null];
    }]);
  }
  if (job.kind === "etc-diff") {
    cols.push(["Files", (jh) => {
      const s = (jh.result || {}).summary;
      return s ? `${s.modified || 0} modified, ${s.added || 0} added, ${s.removed || 0} removed` : "-";
    }]);
  }
  if (job.kind === "etc-restore") {
    cols.push(["Files", (jh) => {
      const r = jh.result || {};
      const failed = Object.keys(r.failed && typeof r.failed === "object" ? r.failed : {}).length;  // 2.7 F-26
      if (!r.restored) return "-";
      return [`${plural(r.restored.length, "file")} restored`,
        failed ? h("span", { class: "badge red ms-sm" }, `${failed} failed`) : null];
    }]);
  }
  cols.push(
    ["Recap", (jh) => {
      const recap = jh.recap || {};
      return Object.keys(recap).length ? `ok ${recap.ok || 0} / chg ${recap.changed || 0} / fail ${recap.failures || 0} / unr ${recap.dark || 0}` : "-";
    }, () => ({ class: "cell-sub nowrap" })],
    ["Error", (jh) => errorHead(jh.error), (jh) => ({ class: "cell-err", title: errorTitle(jh.error) })]);
  return cols;  // [header, cell(jh), optional td attributes(jh)]
}

// UM-8: what a filesystem rollback checked or did on one host. result.fs_verified (2.7) =
// {snapshot, type, would_merge, merged, rebooted}; results written before it only have fs_merged/rebooted.
function fsVerified(jh) {
  const r = jh.result || {};
  const v = r.fs_verified && typeof r.fs_verified === "object" ? r.fs_verified : null;
  return { v, snapshot: v && v.snapshot, merged: v ? !!v.merged : !!r.fs_merged, rebooted: v ? !!v.rebooted : !!r.rebooted };
}
function fsRollbackCell(jh, dry) {
  const f = fsVerified(jh);
  const sub = (...parts) => h("div", { class: "cell-sub" }, f.snapshot ? h("span", { class: "mono", translate: "no" }, f.snapshot) : null,
    f.snapshot && parts.length ? " - " : null, ...parts);
  const rebootedText = `Rebooted: ${f.rebooted ? "yes" : "no"}`;
  if (jh.status === "pending" || jh.status === "running") return "-";
  if (jh.status === "failed" || jh.status === "canceled") {
    return f.merged ? h("span", null, h("span", { class: "badge red" }, "merged, then failed"), sub(rebootedText))
      : h("span", null, h("span", { class: "badge orange" }, dry ? "check failed" : "not merged"), sub());
  }
  if (dry) {
    return f.v && !f.v.would_merge ? h("span", null, h("span", { class: "badge orange" }, "check failed"), sub())
      : h("span", null, h("span", { class: "badge green" }, "verified"), sub("would merge and reboot"));
  }
  return f.merged ? h("span", null, h("span", { class: "badge blue" }, "merged"), sub(rebootedText))
    : h("span", null, h("span", { class: "badge orange" }, "not merged"), sub());
}

function jobHostRows(job) {
  const rows = [];
  const cols = jobHostColumns(job);
  const fsRollback = job.kind === "rollback" && (job.params || {}).method === "fs";
  for (const jh of job.hosts) {
    const r = jh.result || {};
    const changed = jh.changed_pkgs || [];
    const plan = fsRollback ? [] : (jh.plan || []);
    const dry = r.dry_run;
    rows.push(h("tr", null, cols.map(([, cell, attrs]) => h("td", attrs ? attrs(jh) : null, cell(jh)))));
    const warnings = r.warnings || [];
    // 2.7: scan - job ids whose filesystem snapshot the prune removed on this host
    const fsRemoved = job.kind === "scan" && Array.isArray(r.fs_removed) ? r.fs_removed : [];
    if ((!fsRollback && changed.length) || warnings.length || plan.length || fsRemoved.length) {
      const verb = job.kind === "rollback" ? (dry ? "would be rolled back" : "rolled back") : (dry ? "would be upgraded" : "changed");
      const skipped = plan.filter((it) => it.action !== "downgrade" && it.action !== "reinstall");
      const arrow = (a, b) => h("span", { class: "arrow" }, `${a} -> ${b}`);
      // 2.7: rollback (apt) - the snapshot that really served each version (after snapshot probing)
      const used = job.kind === "rollback" && r.snapshots_used && typeof r.snapshots_used === "object" ? r.snapshots_used : {};
      const planSnap = new Map(plan.map((it) => [it.name, it.snapshot]));
      const usedChip = (name) => {
        const ts = used[name];
        if (!ts) return null;
        const moved = planSnap.get(name) && planSnap.get(name) !== ts;
        return h("span", { class: `badge src${moved ? " blue" : ""}`, translate: "no",
          title: moved ? `The plan said snapshot ${planSnap.get(name)}; the host found this version in snapshot ${ts} (snapshot probing)`
            : `Downloaded from snapshot ${ts}` }, `snapshot ${ts}`);
      };
      rows.push(h("tr", { class: "expand-row" }, h("td", { colspan: cols.length },
        !fsRollback && changed.length ? h("details", null, h("summary", null, `${changed.length} package(s) ${verb} on ${jh.host_name}`),
          h("ul", { class: "pkg-list" }, changed.map((c) => h("li", null, pkgName(c.name), " ", arrow(c.from || "(new)", c.to || "(removed)"),
            " ", planSnap.has(c.name) ? null : usedChip(c.name))))) : null,  // with a plan, the chip sits on the plan line
        plan.length ? h("details", null, h("summary", null, `Confirmed plan: ${plan.length - skipped.length} to roll back, ${skipped.length} left as they are`),
          h("ul", { class: "pkg-list" }, plan.map((it) => h("li", null, pkgName(it.name), " ", arrow(it.from || "(removed)", it.to || "-"), " ", rbBadge(it.action, it.reason), " ", usedChip(it.name))))) : null,
        fsRemoved.length ? h("div", { class: "cell-sub" }, `Filesystem snapshot${fsRemoved.length > 1 ? "s" : ""} of `,
          fsRemoved.flatMap((j, i) => [i ? ", " : null, h("a", { href: `#/jobs/${j}` }, `job #${j}`)]),
          " removed by this scan (filesystem snapshot clean-up).") : null,
        warnings.map((w) => h("div", { class: "cell-sub warn-line" }, `warning: ${w}`)))));
    }
  }
  return rows;
}

function checkpointsPanel(job) {
  const cps = job.checkpoints || [];
  const linked = job.rollbacks || [];
  // B-5: rollbacks and /etc compares/restores of this job are listed apart
  const rbs = linked.filter((r) => !r.kind || r.kind === "rollback");
  const etcJobs = linked.filter((r) => r.kind === "etc-diff" || r.kind === "etc-restore");
  if (!cps.length && !linked.length) return null;
  const dry = !!(job.params && job.params.dry_run);
  // No archive: since 2.3.1 a dry run does not take one; before, it was fetched and discarded
  // (size kept); a real run's archive can also be pruned by retention.
  const noArchive = (c) => dry && !c.etc_archive_size
    ? h("span", { class: "faint", title: "Dry runs change nothing, so no /etc archive is taken. The package manifest is recorded as usual." }, "skipped (dry run)")
    : h("span", { class: "faint", title: "Dry runs before 2.3.1 verified the /etc archive and discarded it; pruned checkpoints lose it too." },
      c.etc_archive_size ? `discarded (${fmtBytes(c.etc_archive_size)})` : "-");
  const rows = cps.map((c) => h("tr", null,
    h("td", null, c.host_id ? h("a", { href: `#/hosts/${c.host_id}` }, c.host_name) : c.host_name),
    h("td", { class: "nowrap" }, fmtTime(c.created_at)),
    // Um-20: the snapshot.ubuntu.com timestamp means nothing for dnf hosts
    c.pkg_mgr === "dnf" ? h("td", { class: "faint", title: "dnf hosts get old versions from their own repositories: no snapshot ID" }, "n/a (dnf)")
      : h("td", { class: "mono" }, c.ts_snapshot),
    h("td", null, c.pkg_count),
    h("td", { class: "cell-sub mono" }, (c.kernels || []).map((k) => h("div", null, k, k === c.running_kernel ? h("span", { class: "badge green ms-sm" }, "running") : null))),
    h("td", { class: "nowrap" }, c.has_etc_archive
      ? h("a", { href: `/api/checkpoints/${c.id}/etc`, download: "", class: "dl-link", title: "tar.gz of /etc taken before the patch (contains secrets)" }, icon("download"), fmtBytes(c.etc_archive_size))
      : noArchive(c)),
    h("td", null, fsSnapshotCell(c.fs_snapshot)),
    h("td", { class: "right nowrap" }, c.has_etc_archive && c.host_id ? btn("Compare /etc…", () => compareEtc(c), { cls: "small", ic: "scan" }) : null)));
  const chips = (list) => list.map((r) => h("a", { href: `#/jobs/${r.id}`, class: "chip", title: r.name || "" },
    `#${r.id} `, r.kind && r.kind !== "rollback" ? `${KIND_LABELS[r.kind]} ` : null, statusBadge(r.status), r.dry_run ? " dry run" : ""));
  return panel("Checkpoints & rollbacks", [
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["Host", "Taken", "Snapshot ID", "Packages", "Kernels", "/etc archive", "Filesystem snapshot", ""].map((x) => h("th", null, x)))),
      h("tbody", null, rows.length ? rows : emptyRow(8, "No checkpoint was captured by this job.")))),
    rbs.length ? h("div", { class: "toolbar flat" }, h("span", { class: "muted" }, "Rollbacks of this job:"), chips(rbs)) : null,
    etcJobs.length ? h("div", { class: "toolbar flat" }, h("span", { class: "muted" }, "/etc compares & restores:"), chips(etcJobs)) : null,
  ], { flush: true });
}

/* ---- filesystem snapshots (2.6) ---- */
function fsSnapshotCell(fs) {
  if (!fs) return h("span", { class: "faint" }, "-");
  if (!fs.name) return h("span", { class: "faint", title: fs.reason || "" }, fs.type === "none" ? "not LVM/btrfs" : "none");
  const label = fs.type.startsWith("lvm") ? `${fs.vg}/${fs.name}` : fs.name;
  let state = null;
  if (fs.used_at) state = h("span", { class: "badge ms" }, `merged by #${fs.used_by_job}`);
  else if (fs.removed_at) state = h("span", { class: "badge ms" }, "removed");
  else if (fs.replaced_by) state = h("span", { class: "badge ms", title: "One AnsiPatch snapshot per host: a later patch replaced it" }, `replaced by job #${fs.replaced_by}`);
  else if (fs.current) state = h("span", { class: "badge green ms" }, "current");
  return h("span", { class: "mono cell-sub", title: `${fs.type}${fs.boot_separate ? ", /boot separate" : ""}` }, label, state);
}

function hostFsPanel(host, reload) {
  const fs = host.fs_snapshot;
  if (!fs) return null;
  const where = fs.type.startsWith("lvm") ? `${fs.vg}/${fs.name} (snapshot of ${fs.vg}/${fs.lv})` : `.ansipatch/${fs.name} (snapshot of subvolume ${fs.subvol})`;
  const remove = btn("Remove snapshot…", async () => {
    const ok = await confirmDialog("Remove filesystem snapshot", h("div", null,
      h("p", { class: "mt0" }, `Remove ${where} on ${host.name}? Patch job #${fs.job_id} can then only be rolled back package by package.`),
      h("p", { class: "muted" }, "Runs a scan job that deletes the snapshot.")), "Remove", true);
    if (!ok) return;
    try {
      // the snapshot shown here: the server refuses (409) when a newer patch replaced it meanwhile
      const r = await api("POST", `/api/hosts/${host.id}/fs-snapshot/remove`, { checkpoint_id: fs.checkpoint_id });
      toast(h("span", null, "Job ", h("a", { href: `#/jobs/${r.id}` }, `#${r.id}`), " queued."), "success");
      reload();
    } catch (e) { toastError(e); }
  }, { cls: "small danger", ic: "trash" });
  return panel(h("div", { class: "actions" }, h("h2", null, "Filesystem snapshot"), remove), h("div", { class: "kv" },
    [["Snapshot", h("span", { class: "mono" }, where)], ["Type", fs.type],
      ["Taken by", h("a", { href: `#/jobs/${fs.job_id}` }, `patch job #${fs.job_id}`)], ["Taken", fmtTime(fs.created_at)],
      // B-9: an lvm-thin snapshot reports the origin's size, not what the snapshot uses
      ["Size", fs.type === "lvm-thin" ? `thin – grows with changes${fs.size_bytes ? ` (origin ${fmtBytes(fs.size_bytes)})` : ""}`
        : (fs.size_bytes ? fmtBytes(fs.size_bytes) : "-")],
      ["/boot", fs.boot_separate ? `separate (kernel ${fs.kernel || "?"} is selected for the rollback boot)` : "inside the snapshot"]]
      .map(([k, v]) => h("div", null, h("span", null, k), h("span", null, v)))), { cls: "mb" });
}

/* ---- /etc compare + restore (2.6) ---- */
async function compareEtc(c) {
  const ok = await confirmDialog("Compare /etc", h("div", null,
    h("p", { class: "mt0" }, `Archive the current /etc of ${c.host_name} and compare it with the checkpoint${c.created_at ? ` taken ${fmtTime(c.created_at)}` : ""}.`),
    h("p", { class: "muted" }, "Read-only on the host. The comparison runs on the AnsiPatch server; nothing is extracted.")), "Compare");
  if (!ok) return;
  try {
    const r = await api("POST", `/api/checkpoints/${c.id}/etc-diff`, {});
    location.hash = `#/jobs/${r.id}`;
  } catch (e) { toastError(e); }
}

const ETC_STATUS = { modified: "orange", added: "blue", removed: "red", same: "" };
const ETC_FILTERS = [["changed", "Changed"], ["all", "All"], ["modified", "Modified"], ["added", "Added"], ["removed", "Removed"]];
async function showEtcDiff(jobId, path) {
  let text;
  try {
    const r = await fetch(`/api/jobs/${jobId}/etc-diff/${path.split("/").map(encodeURIComponent).join("/")}`, { credentials: "same-origin" });
    if (!r.ok) throw new Error(r.status === 404 ? "No diff stored for this file." : `HTTP ${r.status}`);
    text = await r.text();
  } catch (e) { toastError(e); return; }
  const m = openModal({ title: path, wide: true, body: h("pre", { class: "diff-view" }, text),
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Close")] });
}

// Result of an etc-diff job: filterable table, diff per file, restore of the selected files.
function etcDiffView(job, host) {
  const res = host.result || {};
  const entries = res.entries || [];
  const selected = new Set();
  const filter = select(ETC_FILTERS, "changed");
  filter.setAttribute("aria-label", "Show files");
  const info = h("span", { class: "muted" });
  const tbody = h("tbody");
  const restoreBtn = btn("Restore selected…", () => restore(), { cls: "danger", ic: "undo" });
  const pager = makePager(() => render(), { sizes: [200, 500, 1000], size: 200 });
  const shown = () => entries.filter((e) => filter.value === "all" || (filter.value === "changed" ? e.status !== "same" : e.status === filter.value));
  const pair = (a, b) => (a === undefined ? b ?? "-" : b === undefined ? a : a === b ? a : `${a} → ${b}`);
  function render() {
    const list = shown();
    const page = pager.slice(list);
    tbody.replaceChildren(...(page.length ? page.map((e) => {
      const box = checkbox(selected.has(e.path));
      box.disabled = !e.restorable || e.status === "same";
      box.setAttribute("aria-label", `Select ${e.path}`);
      box.addEventListener("change", () => { if (box.checked) selected.add(e.path); else selected.delete(e.path); sync(); });
      // Um-24: a disabled checkbox says why (on the cell: disabled inputs get no hover)
      const why = !box.disabled ? null : e.status === "same" ? "Unchanged since the checkpoint"
        : e.status === "added" ? "Added since the checkpoint - a restore never deletes files"
          : "Not restorable: only regular files of the checkpoint archive are written back";
      return h("tr", { class: e.status === "same" ? "muted-row" : "" },
        h("td", { class: "check", title: why }, box),
        h("td", { class: "mono" }, breakable(e.path), e.type !== "file" ? h("span", { class: "badge ms" }, e.type) : null),
        h("td", null, h("span", { class: `badge ${ETC_STATUS[e.status] || ""}` }, e.status),
          e.changes && e.changes.length ? h("span", { class: "cell-sub" }, ` ${e.changes.join(", ")}`) : null),
        h("td", { class: "mono cell-sub nowrap" }, e.type === "symlink" ? pair(e.target_old, e.target_new)
          : pair(e.size_old === undefined ? undefined : fmtBytes(e.size_old), e.size_new === undefined ? undefined : fmtBytes(e.size_new))),
        h("td", { class: "mono cell-sub" }, pair(e.mode_old, e.mode_new), " ", pair(e.owner_old, e.owner_new)),
        h("td", { class: "right" }, e.diff ? linkBtn("Diff", () => showEtcDiff(job.id, e.path)) : null));
    }) : [emptyRow(6, entries.length ? "No file in this view." : "No result yet.")]));
    pager.update(page.length, list.length);
    sync();
  }
  function sync() {
    const s = res.summary || {};
    info.textContent = `${s.modified || 0} modified, ${s.added || 0} added, ${s.removed || 0} removed, ${s.same || 0} unchanged`
      + (selected.size ? ` - ${selected.size} selected` : "");
    restoreBtn.disabled = !selected.size;
  }
  async function restore() {
    const files = [...selected].sort();
    const ok = await confirmDialog(`Restore ${plural(files.length, "file")} on ${host.host_name}?`, h("div", null,
      h("p", { class: "mt0" }, "These files get their checkpoint content, mode and owner back. The current versions are saved on the host first (/var/backups/ansipatch/etc-restore-<job>.tar.gz). Files added since the checkpoint are not deleted. No service is restarted."),
      h("ul", { class: "etc-files" }, files.slice(0, 50).map((f) => h("li", { class: "mono" }, f)),
        files.length > 50 ? h("li", null, `… and ${files.length - 50} more`) : null)), "Restore", true);
    if (!ok) return;
    await busy(restoreBtn, async () => {
      try {
        const r = await api("POST", `/api/checkpoints/${res.checkpoint_id}/etc-restore`, { files });
        location.hash = `#/jobs/${r.id}`;
      } catch (e) { toastError(e); }
    });
  }
  filter.addEventListener("change", () => { pager.reset(); render(); });
  render();
  // names (2.6) or {name, reason} - listed once each
  const rejected = [...new Set((res.rejected || []).map((r) => (typeof r === "string" ? r : `${r.name || r.path || "?"} (${r.reason || "refused"})`)))];
  const notes = [
    res.truncated ? h("div", { class: "callout warn" }, "The archive holds more files than AnsiPatch compares (20 000): the list is incomplete.") : null,
    res.diff_truncated ? h("div", { class: "callout warn" }, "The diffs of this host exceed 2 MB: some changed text files show no diff.") : null,
    (res.rejected || []).length ? h("div", { class: "callout warn" }, `Ignored ${plural(rejected.length, "archive member")} that cannot be compared: ${rejected.slice(0, 5).join(", ")}`) : null,
  ];
  return panel(h("div", { class: "actions" }, h("h2", null, `/etc of ${host.host_name} vs. checkpoint`), info), [notes,
    h("div", { class: "toolbar" }, filter, pager.pageSize, h("span", { class: "spacer" }), restoreBtn),
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", { class: "check" }), ["File", "Status", "Size / target", "Mode · owner", ""].map((x) => h("th", null, x)))),
      tbody)), pager.bar], { flush: true });
}

function etcRestorePanel(job) {
  return panel("Restored /etc files", job.hosts.map((x) => {
    const r = x.result || {};
    // 2.7 F-26: a restore stops at the first file it cannot write - result.failed = {path: reason};
    // the files after it were not written at all
    const failed = Object.entries(r.failed && typeof r.failed === "object" ? r.failed : {});
    const done = new Set([...(r.restored || []), ...failed.map(([f]) => f)]);
    const notWritten = failed.length ? (job.params.files || []).filter((f) => !done.has(f) && !done.has(`/${f}`)) : [];
    return h("div", null,
      failed.length ? h("div", { class: "callout err" }, h("strong", null, `Restore stopped on ${x.host_name}: `),
        `${plural(failed.length, "file")} could not be written`,
        notWritten.length ? ` and ${plural(notWritten.length, "file")} after it ${notWritten.length === 1 ? "was" : "were"} not written` : "",
        ". The files listed as restored are in place; the others are unchanged.",
        h("ul", { class: "etc-files" }, failed.map(([f, why]) => h("li", null, h("span", { class: "mono" }, f), ` - ${why}`)),
          notWritten.map((f) => h("li", { class: "mono muted" }, `${f} (not written)`)))) : null,
      (r.restored || []).length ? h("div", { class: "callout warn" }, "Services are not restarted automatically: restart the affected services or reboot the host.") : null,
      r.backup ? h("p", null, "Previous versions saved on ", h("strong", null, x.host_name), " in ", h("code", null, r.backup)) : null,
      h("ul", { class: "etc-files" }, (r.restored || (job.params.files || [])).map((f) => h("li", { class: "mono" }, f))));
  }));
}

// Where the rollback's snapshot ID of a package comes from (app/rollback.py assign_snapshots).
const SNAPSHOT_SOURCES = {
  verified: ["green", "verified", "An earlier rollback (or rollback dry run) already downloaded this exact version from this snapshot."],
  launchpad: ["blue", "launchpad", "From Launchpad's publishing history: the version was still in <codename>-updates at this time."],
  "install-time": ["", "install time", "From when the old version was installed on a host - not verified. A version installed by an earlier rollback or by hand may not be in this snapshot."],
  repo: ["", "repo", "dnf host: the old version comes from the host's enabled repositories (not from the vault of earlier point releases)."],
};
function snapshotSourceBadge(source) {
  const s = SNAPSHOT_SOURCES[source];
  return s ? h("span", { class: `badge src ${s[0]}`, title: s[2] }, s[1]) : null;
}

const RB_WARNINGS_SEEN = "ansipatch-rb-warnings-seen";
// onBlocked(reasons): the preview says no host can be rolled back -> the job page disables its button.
// again (2.7 F-22): {preview, notice, keep} - the server refused the POST because the plan changed
// since the preview (409 {error, preview}); the dialog is drawn again from that new preview, with
// the notice on top and the user's choices (keep) restored, so they review and confirm once more.
async function openRollbackModal(job, onBlocked = null, again = null) {
  let pv;
  let hostList = [];
  let done = [];
  // UM-3: successful real rollbacks of this job (their hosts are fetched to dim them below)
  const doneLinks = (job.rollbacks || []).filter((r) => r.kind === "rollback" && r.status === "success" && !r.dry_run);
  try {
    [pv, hostList, done] = await Promise.all([
      again && again.preview ? again.preview : api("GET", `/api/jobs/${job.id}/rollback-preview`),
      api("GET", "/api/hosts").catch(() => []),
      Promise.all(doneLinks.map((r) => api("GET", `/api/jobs/${r.id}`).catch(() => null))),
    ]);
  } catch (e) { toastError(e); return; }
  const serverIds = new Set(hostList.filter((x) => x.is_server).map((x) => x.id));
  const rolledBy = new Map();  // host id -> rollback job that already rolled it back
  for (const rj of done.filter(Boolean)) {
    for (const jh of rj.hosts || []) {
      if (jh.host_id && (jh.status === "changed" || jh.status === "ok") && !rolledBy.has(jh.host_id)) rolledBy.set(jh.host_id, rj);
    }
  }
  const fsHosts = pv.eligible_hosts_fs || [];
  const refusal = (x) => x.error || (x.fs && x.fs.reason) || "not eligible";

  // UM-4: nothing to roll back -> the reasons first, without the warnings and the form
  if (!pv.eligible_hosts.length && !fsHosts.length) {
    const reasons = pv.hosts.map((x) => `${x.host_name}: ${refusal(x)}`);
    const m0 = openModal({
      title: `Roll back patch job #${job.id}`,
      body: [again && again.notice ? h("p", { class: "mt0" }, "The plan changed since you opened the dialog.") : null,
        h("div", { class: "callout err" }, "No host of this job can be rolled back."),
        h("ul", { class: "rb-refused" }, pv.hosts.map((x) => h("li", null, h("strong", null, x.host_name), ": ", refusal(x))))],
      foot: [h("button", { class: "btn", onclick: () => m0.close() }, "Close")],
    });
    if (onBlocked) onBlocked(reasons);
    return;
  }

  const picks = [];  // [host entry, checkbox] - every host with a checkpoint, enabled per method
  // Um-22: the filesystem method is offered only when a host has a usable snapshot
  const method = h("select", { "aria-label": "Rollback method" },
    h("option", { value: "packages", selected: !!pv.eligible_hosts.length || !fsHosts.length }, "Packages (apt / dnf)"),
    h("option", { value: "fs", disabled: !fsHosts.length, selected: !pv.eligible_hosts.length && !!fsHosts.length },
      fsHosts.length ? "Filesystem snapshot (reboots the host)" : "Filesystem snapshot (no snapshot available)"));
  const blocks = pv.hosts.map((x) => {
    const box = checkbox(false);
    box.disabled = !x.eligible;
    picks.push([x, box]);
    const f = x.fs || {};
    const fsLine = h("div", { class: f.available ? "fs-line" : "fs-line muted" }, f.available
      ? [`filesystem snapshot ${f.snapshot} (${f.type})`, f.boot_separate ? `, /boot separate: boots kernel ${f.kernel_at_checkpoint || "?"}` : "",
        (f.other_mounts || []).length ? h("span", { class: "warn-line" }, ` - not reverted: ${f.other_mounts.join(", ")}`) : null]
      : `filesystem snapshot: ${f.reason || "not available"}`);
    const c = x.counts || {};
    const isApt = x.pkg_mgr !== "dnf";  // dnf: no snapshot column, the enabled repositories serve the old versions
    const rows = x.items.map((it) => h("tr", { class: it.action === "downgrade" || it.action === "reinstall" ? "" : "muted-row" },
      h("td", { class: "mono" }, pkgName(it.name)),
      h("td", { class: "mono cell-sub" }, it.from || "(removed)"),
      h("td", { class: "mono" }, it.to || "-"),
      h("td", null, rbBadge(it.action, it.reason)),
      isApt ? h("td", { class: "mono cell-sub snap-col", title: it.installed_at ? `old version installed ${fmtTime(it.installed_at)}` : "" },
        it.snapshot || "", snapshotSourceBadge(it.snapshot_source)) : h("td", { class: "snap-col" }, snapshotSourceBadge(it.snapshot_source))));
    const cp = x.checkpoint;
    const rb = rolledBy.get(x.host_id);
    return h("div", { class: `rb-host ${x.eligible ? "" : "off"} ${rb ? "rolled" : ""}` },
      h("div", { class: "rb-head" }, checkLabel(box, h("strong", null, x.host_name)),
        serverIds.has(x.host_id) ? serverBadge() : null,
        rb ? h("a", { class: "badge", href: `#/jobs/${rb.id}`, title: "A real rollback of this job already ran on this host" }, `rolled back by #${rb.id}`) : null,
        h("span", { class: "badges" },
          c.downgrade ? h("span", { class: "badge blue" }, `${c.downgrade} downgrade`) : null,
          c.reinstall ? h("span", { class: "badge purple" }, `${c.reinstall} reinstall`) : null,
          c.excluded ? h("span", { class: "badge red", title: "Stateful packages from the exclusion list are NOT rolled back" }, `${c.excluded} excluded`) : null,
          c.kernel ? h("span", { class: "badge" }, `${c.kernel} kernel`) : null,
          c.new ? h("span", { class: "badge" }, `${c.new} new`) : null),
        x.pkg_mgr ? h("span", { class: "badge" }, x.pkg_mgr) : null,
        cp ? h("span", { class: "cell-sub" }, `checkpoint ${x.pkg_mgr === "dnf" ? fmtTime(cp.created_at) : cp.ts_snapshot} - ${cp.pkg_count} packages${cp.has_etc_archive ? `, /etc ${fmtBytes(cp.etc_archive_size)}` : ""}`) : null),
      x.error ? h("div", { class: `callout pkg-only ${x.refused ? "err" : ""}` }, x.error) : null,
      fsLine,
      (x.warnings || []).map((w) => h("div", { class: "warn-line" }, `warning: ${w}`)),
      rows.length ? h("details", { open: rows.length <= 25 },
        h("summary", null, `${rows.length} package(s) changed by job #${job.id}`),
        h("div", { class: "table-wrap rb-table" }, h("table", null,
          h("thead", null, h("tr", null, ["Package", "Now", "Back to", "Action"].map((t) => h("th", null, t)),
            h("th", { class: "snap-col" }, isApt ? "Snapshot" : "Source"))),
          h("tbody", null, rows)))) : null);
  });
  // UM-2: a rollback starts as a dry run, like a patch; the box sits next to the button
  const dryRun = checkbox(true);
  const restart = checkbox(true);
  const reboot = select(Object.entries(REBOOT_LABELS), "never");
  const serial = h("input", { type: "number", min: "1", max: "100", value: "1" });
  const nameInput = h("input", { type: "text", maxlength: "100", autocomplete: "off" });
  const err = errText();
  const submit = h("button", { class: "btn primary", type: "button" }, icon("undo"), h("span", null, "Roll back"));
  // 2.6: run later = a one-off schedule (re-planned when it fires)
  const runAt = h("input", { type: "datetime-local", "aria-label": "Run at (local time)" });
  const scheduleBtn = h("button", { class: "btn", type: "button" }, icon("schedules"), "Schedule…");
  const chosen = () => picks.filter(([, b]) => b.checked && !b.disabled).map(([x]) => x);
  const isFs = () => method.value === "fs";
  // B-6: the server text starts with the same words as the bold title
  const fsText = String(pv.fs_warning || "").replace(/^Filesystem snapshot rollback[:.]?\s*/i, "");
  const fsWarn = h("div", { class: "callout err" }, h("strong", null, "Filesystem snapshot rollback. "),
    fsText ? fsText[0].toUpperCase() + fsText.slice(1) : "");
  // Um-28: the six bullets fold away once they have been read
  let seen = false;
  try { seen = store.get(RB_WARNINGS_SEEN) === "1"; } catch { /* storage blocked */ }
  const pkgWarn = h("details", { class: "callout warn rb-warn-box", open: !seen },
    h("summary", null, h("strong", null, "A package rollback is not a time machine"), ` - what it does not undo (${pv.warnings.length})`),
    h("ul", { class: "rb-warn" }, pv.warnings.map((w) => h("li", null, w))));
  store.set(RB_WARNINGS_SEEN, "1");
  const left = pv.hosts.filter((x) => !x.eligible && !(x.fs && x.fs.available));
  const leftOut = left.length ? h("div", { class: "callout" }, h("strong", null, `Left out (${left.length}): `),
    left.map((x, i) => [i ? "; " : "", `${x.host_name} - ${refusal(x)}`])) : null;
  const doneCallout = doneLinks.length ? h("div", { class: "callout warn" }, "Already rolled back by ",
    doneLinks.map((r, i) => [i ? ", " : "", h("a", { href: `#/jobs/${r.id}` }, `#${r.id}`), r.finished_at ? ` (${fmtTime(r.finished_at)})` : ""]),
    ". The “Now” versions below come from the patch report and are probably out of date; those hosts are not ticked - "
    + "a new rollback re-checks the live versions and will most likely change nothing.") : null;
  const restartField = checkLabel(restart, "Restart services that use the replaced libraries (needrestart / needs-restarting)");
  const rebootField = field("Reboot policy", reboot);
  const body = h("div", null);
  function syncMethod() {
    picks.forEach(([x, b]) => {
      const ok = isFs() ? !!(x.fs && x.fs.available) : x.eligible;
      b.disabled = !ok;
      // not pre-ticked: hosts already rolled back (UM-3) and the AnsiPatch server (UM-5)
      b.checked = ok && !rolledBy.has(x.host_id) && !serverIds.has(x.host_id);
      b.closest(".rb-host").classList.toggle("off", !ok);
    });
    body.classList.toggle("fs-mode", isFs());
    fsWarn.classList.toggle("hidden", !isFs());
    pkgWarn.classList.toggle("hidden", isFs());
    restartField.classList.toggle("hidden", isFs());
    rebootField.classList.toggle("hidden", isFs());
    sync();
  }
  const sync = () => {
    const hosts = chosen();
    const n = hosts.length;
    submit.disabled = !n;
    scheduleBtn.disabled = !n;
    submit.classList.toggle("primary", dryRun.checked);
    submit.classList.toggle("danger", !dryRun.checked);
    submit.lastChild.textContent = dryRun.checked ? `Check ${plural(n, "host")}` : isFs() ? `Revert ${plural(n, "host")} and reboot` : `Roll back ${plural(n, "host")}`;
    nameInput.placeholder = `Optional - auto: ${autoJobName("rollback", { dry_run: dryRun.checked },
      hosts.map((x) => ({ id: x.host_id, name: x.host_name })), job.id)}`;
  };
  picks.forEach(([x, b]) => b.addEventListener("change", async () => {
    if (serverIds.has(x.host_id) && b.checked) {
      b.checked = false;
      b.checked = await confirmServerHost(x);
    }
    sync();
  }));
  dryRun.addEventListener("change", sync);
  method.addEventListener("change", syncMethod);
  // F-22: shown when the dialog was drawn again from the server's new preview
  const changedCallout = again && again.notice ? h("div", { class: "callout err", role: "alert", title: again.notice },
    h("strong", null, "The rollback plan changed since you opened this dialog. "),
    "Nothing was started. The plan below is the new one: review it and confirm again.") : null;
  fill(body,
    changedCallout,
    field("Method", method, "Packages: downgrade what the patch changed. Filesystem snapshot: the whole root filesystem goes back to the checkpoint (LVM/btrfs hosts patched by AnsiPatch 2.6+)."),
    leftOut, doneCallout, pkgWarn, fsWarn,
    h("p", { class: "muted rb-intro" }, "Rollback exclusions (Settings): ",
      pv.exclude_patterns.length ? h("code", null, pv.exclude_patterns.join(", ")) : "none",
      ". Versions shown as “Now” come from the patch report; each host is re-checked before anything changes."),
    blocks.length ? blocks : h("div", { class: "empty" }, "This job has no hosts."),
    h("div", { class: "field-row rb-options" }, rebootField, field("Serial", serial, "Hosts rolled back at the same time.")),
    field("Name", nameInput, "Shown in the job list. Leave empty for the automatic name."),
    h("div", { class: "actions rb-checks" }, restartField),
    field("Run at", h("div", { class: "inline-row" }, runAt, scheduleBtn),
      "Optional, your local time: creates a one-off schedule instead of starting now. The plan is computed again when it runs."),
    err);
  const m = openModal({
    title: `Roll back patch job #${job.id}`, wide: true,
    body,
    foot: [checkLabel(dryRun, "Dry run - only check on the hosts"), h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), submit],
  });
  dryRun.closest("label").classList.add("foot-check");
  dryRun.closest("label").title = "Packages: every old version can be downloaded; filesystem: the snapshot is there. Nothing changes.";
  syncMethod();
  // F-22: the dialog drawn again after a 409 keeps what the user had chosen; hosts that can no
  // longer be rolled back stay unticked (their checkbox is disabled by the new preview)
  if (again && again.keep) {
    const k = again.keep;
    if (k.method === "fs" && !method.querySelector('option[value="fs"]').disabled) { method.value = "fs"; syncMethod(); }
    dryRun.checked = k.dry;
    restart.checked = k.restart;
    reboot.value = k.reboot;
    serial.value = k.serial;
    nameInput.value = k.name;
    runAt.value = k.runAt;
    picks.forEach(([x, b]) => { if (!b.disabled) b.checked = k.hosts.has(x.host_id); });
    sync();
  }
  // what the user chose, to draw the dialog again with it (F-22)
  const choices = () => ({
    method: method.value, dry: dryRun.checked, restart: restart.checked, reboot: reboot.value, serial: serial.value,
    name: nameInput.value, runAt: runAt.value, hosts: new Set(chosen().map((x) => x.host_id)),
  });
  async function start(later) {
    err.textContent = "";
    const hosts = chosen();
    if (!hosts.length) return;
    const when = later ? fromLocalInput(runAt.value) : null;
    if (later && !when) { invalid(err, runAt, "Pick the date and time to run the rollback at."); return; }
    const dry = dryRun.checked;
    const total = hosts.reduce((a, x) => a + x.counts.downgrade + x.counts.reinstall, 0);
    const own = hosts.map((x) => ({ host_name: x.host_name, is_server: serverIds.has(x.host_id) }));
    if (!dry || later) {
      const names = hosts.map((x) => x.host_name).join(", ");
      let what;  // Um-23: a dry run is "checked", not "goes back"
      if (isFs()) {
        what = dry ? `The filesystem snapshot of ${plural(hosts.length, "host")} is checked - nothing is merged, no reboot: ${names}.`
          : `The root filesystem of ${plural(hosts.length, "host")} goes back to the checkpoint and the host(s) REBOOT: ${names}. Everything written on / since then is lost.`;
      } else {
        what = dry ? `${plural(total, "package")} would be checked (downloadable, installable) on ${plural(hosts.length, "host")}: ${names}. Nothing changes.`
          : `${plural(total, "package")} go back to their checkpoint versions on ${plural(hosts.length, "host")}: ${names}.`;
      }
      // B-2: a filesystem revert always reboots; the restart / reboot options do not apply to it
      const opts = isFs()
        ? [h("li", null, "Reboot: always (filesystem revert)")]
        : [h("li", null, `Restart services: ${restart.checked ? "yes" : "no"}`), h("li", null, `Reboot: ${REBOOT_LABELS[reboot.value]}`)];
      const ok = await confirmDialog(later ? "Schedule the rollback?" : "Roll back for real?", h("div", null,
        h("p", { class: "mt0" }, what),
        h("ul", null, later ? h("li", null, `Runs once at ${fmtTime(when)}${dry ? " (dry run)" : ""}`) : null,
          dry ? null : opts, h("li", null, `Serial: ${serial.value || 1} host(s) at a time`)),
        dry ? null : serverCallout(own)),
      later ? "Create schedule" : "Start rollback", !dry);
      if (!ok) return;
    }
    await busy(later ? scheduleBtn : submit, async () => {
      try {
        const body = {
          hosts: hosts.map((x) => x.host_id), dry_run: dry,
          serial: Math.max(1, parseInt(serial.value || "1", 10) || 1),
          name: nameInput.value.trim() || null,
        };
        if (isFs()) body.method = "fs";
        else Object.assign(body, { restart_services: restart.checked, reboot: reboot.value });
        // F-22: the plan this dialog showed - one fingerprint per method (null/absent: older server)
        const fingerprint = isFs() ? pv.fingerprint_fs : pv.fingerprint;
        if (fingerprint) body.fingerprint = fingerprint;
        if (later) body.run_at = when;
        const r = await api("POST", `/api/jobs/${job.id}/rollback`, body);
        m.close();
        if (later) {
          toast(`Rollback scheduled for ${fmtTime(r.schedule.once_at)}.`, "success");
          location.hash = "#/schedules";
          return;
        }
        toast(h("span", null, "Rollback job ", h("a", { href: `#/jobs/${r.id}` }, `#${r.id}`), " queued."), "success");
        location.hash = `#/jobs/${r.id}`;
      } catch (e) {
        // F-22: the plan changed since this preview -> 409 {error, preview}: draw the dialog again from
        // the new preview, keep the user's choices, nothing starts until they confirm again
        const fresh = e.status === 409 && e.detail && typeof e.detail === "object" ? e.detail.preview : null;
        if (fresh && Array.isArray(fresh.hosts)) {
          m.close();
          openRollbackModal(job, onBlocked, { preview: fresh, notice: e.message, keep: choices() });
          return;
        }
        if (e.status === 409) {  // a job holds the host, the source job changed... (detail is a string)
          fill(err, e.message, " ", linkBtn("Reload the plan", () => { m.close(); openRollbackModal(job, onBlocked); }));
          return;
        }
        formError(err, e, { serial, name: nameInput, run_at: runAt });
      }
    });
  }
  submit.addEventListener("click", () => start(false));
  scheduleBtn.addEventListener("click", () => start(true));
}

// UM-4: reasons why no host of a patch job can be rolled back, from what the job page already has
// (checkpoints, host results). Only certain refusals count: when in doubt the button stays enabled
// and the rollback dialog (server preview) decides. -> ["web1: …", …] or null.
function rollbackBlock(job) {
  const cps = new Map((job.checkpoints || []).map((c) => [c.host_name, c]));
  const reasons = [];
  for (const jh of job.hosts || []) {
    const cp = cps.get(jh.host_name);
    const fs = cp && cp.fs_snapshot;
    if (fs && fs.name && !fs.used_at && !fs.removed_at && !fs.replaced_by) return null;  // a filesystem rollback may work
    const r = jh.result || {};
    const mgr = (cp && cp.pkg_mgr) || r.pkg_mgr;
    const os = (cp && cp.os) || r.os || "";
    let why = null;
    if (!jh.host_id) why = "the host was deleted from AnsiPatch";
    else if (!cp) why = "no checkpoint";
    else if (!(jh.changed_pkgs || []).length) why = "the patch changed no package";
    else if (mgr && mgr !== "apt" && mgr !== "dnf") why = `unsupported package manager ${mgr}`;
    else if (mgr === "apt" && !os.startsWith("Ubuntu")) why = `package rollback needs Ubuntu (apt) or dnf - this host runs ${os || "an unknown OS"}`;
    if (!why) return null;
    reasons.push(`${jh.host_name}: ${why}`);
  }
  return reasons.length ? reasons : null;
}

// Um-19: a failed job says which hosts failed and why, before ansible-playbook's exit code.
function problemSummary(job) {
  const bad = (job.hosts || []).filter((x) => x.status === "failed");
  if (!bad.length) return [];
  const unreachable = bad.filter((x) => (x.recap && x.recap.dark) || /unreachable/i.test(x.error || ""));
  const failed = bad.filter((x) => !unreachable.includes(x));
  const line = (list, what) => {
    const shown = list.slice(0, 5).map((x) => `${x.host_name}${x.error ? ` (${errorHead(x.error).slice(0, 120)})` : ""}`);
    return `${plural(list.length, "host")} ${what}: ${shown.join(", ")}${list.length > 5 ? `, … ${list.length - 5} more` : ""}`;
  };
  return [unreachable.length ? line(unreachable, "unreachable") : null, failed.length ? line(failed, "failed") : null].filter(Boolean);
}

// Um-18: "lab-alma9" / "lab-alma9, lab-alma10" / "group lab (5 hosts)" instead of "1 host(s) (1 host(s))".
function targetsText(job) {
  const p = job.params || {};
  const names = (job.hosts || []).map((x) => x.host_name);
  if (!p.all_hosts && !(p.groups || []).length && names.length && names.length <= 3) return names.join(", ");
  const what = p.all_hosts ? "all hosts" : (p.groups || []).length ? targetsSummary(p) : null;
  return what ? `${what} (${plural(job.host_count, "host")})` : plural(job.host_count, "host");
}

// result.reason of a host a reboot job skipped because its check could not tell (helper status, UM-1)
const REBOOT_REASON_UNKNOWN = "cannot tell if a reboot is needed";
// Skipped hosts of a finished reboot job: summary.unknown (UM-1) = the ones whose check could not tell.
function rebootSkipped(job) {
  const sum = job.kind === "reboot" && !isActive(job) && job.summary ? job.summary : {};
  const skipped = Array.isArray(sum.skipped) ? sum.skipped : [];
  const unknown = Array.isArray(sum.unknown) ? sum.unknown.filter((n) => skipped.includes(n)) : [];
  return { skipped, unknown, notNeeded: skipped.filter((n) => !unknown.includes(n)) };
}

// Job page "Reboot with Force…": the skipped hosts that still exist, in the reboot dialog with Force ticked.
async function rebootSkippedWithForce(names) {
  let hosts;
  try { hosts = await api("GET", "/api/hosts"); } catch (e) { toastError(e); return; }
  const list = hosts.filter((x) => names.includes(x.name));
  if (!list.length) { toast(`${names.length === 1 ? "This host no longer exists" : "None of these hosts exists any more"} - nothing to reboot.`, "info"); return; }
  await rebootHosts(list, list.length === 1 ? `Reboot ${list[0].name}` : "Reboot the skipped hosts", { forceOn: true });
}

// 2.8: a finished reboot job that left hosts alone says so (information, not a warning) - grouped by
// reason (UM-1), with a button to reboot them with Force.
function rebootSkippedNote(job) {
  const { skipped, unknown, notNeeded } = rebootSkipped(job);
  if (!skipped.length) return null;
  const names = (list) => (list.length <= 8 ? h("span", { class: "muted", translate: "no" }, ` (${list.join(", ")})`) : null);
  return h("div", { class: "callout" },
    notNeeded.length ? h("div", null, h("strong", null, `${plural(notNeeded.length, "host")} skipped - no reboot required`), names(notNeeded), ".") : null,
    unknown.length ? h("div", null, h("strong", null, `${plural(unknown.length, "host")} skipped - AnsiPatch could not tell whether ${unknown.length === 1 ? "it needs" : "they need"} a reboot`),
      names(unknown), ` - see ${unknown.length === 1 ? "its warning" : "their warnings"}.`) : null,
    h("div", null, `Use Force reboot to reboot ${skipped.length === 1 ? "it" : "them"} anyway.`,
      btn("Reboot with Force…", () => rebootSkippedWithForce(skipped), { cls: "small", ic: "power", title: "Open the reboot dialog for the skipped hosts, Force reboot ticked" })));
}

async function pageJob(ctx, el, id) {
  let job = null;
  let etcView = null;
  let previewBlock = null;  // reasons found by the rollback dialog (no host eligible)
  const events = [];
  let hostFilter = "";
  const consoleEl = h("div", { class: "console", role: "log", "aria-label": "Job console", tabindex: "0" });
  const live = h("span", { class: "live", role: "status" });
  const autoScroll = checkbox(true);
  const hostSel = h("select", { class: "auto", "aria-label": "Show console lines of host" });
  // Shown when auto-scroll is off and new lines arrived below the visible part of the console.
  const atBottom = () => consoleEl.scrollHeight - consoleEl.scrollTop - consoleEl.clientHeight < 24;
  const jumpBtn = btn("Latest", () => { consoleEl.scrollTop = consoleEl.scrollHeight; jumpBtn.classList.remove("show"); },
    { cls: "small console-jump", ic: "down", title: "Scroll to the newest line" });
  consoleEl.addEventListener("scroll", () => { if (atBottom()) jumpBtn.classList.remove("show"); }, { passive: true });
  const headEl = h("div"), metaEl = h("div", { class: "mb" }), hostsEl = h("div", { class: "mb" });
  let pending = [];
  let flushQueued = false;

  const setLive = (text, on) => live.replaceChildren(h("span", { class: `dot ${on ? "green" : ""}` }), text);
  // Ansible prints a blank line before each TASK header: drop leading newlines on screen (the log keeps them).
  const renderLine = (ev) => h("span", { class: `ln ${lineClass(ev)}` }, h("span", { class: "ts" }, fmtClock(ev.ts)),
    String(ev.stdout ?? "").replace(/^(\r?\n)+/, ""));
  const matches = (ev) => !hostFilter || !ev.host || ev.host === hostFilter;
  function flush() {
    flushQueued = false;
    if (!pending.length) return;
    const wasAtBottom = atBottom();
    consoleEl.append(...pending.map(renderLine));
    pending = [];
    if (autoScroll.checked) consoleEl.scrollTop = consoleEl.scrollHeight;
    else if (!wasAtBottom) jumpBtn.classList.add("show");
  }
  function addEvent(ev) {
    events.push(ev);
    if (!matches(ev)) return;
    pending.push(ev);
    if (!flushQueued) { flushQueued = true; requestAnimationFrame(flush); }
  }
  function rerenderConsole() {
    pending = [];
    consoleEl.replaceChildren(...events.filter(matches).map(renderLine));
    if (autoScroll.checked) consoleEl.scrollTop = consoleEl.scrollHeight;
  }
  hostSel.addEventListener("change", () => { hostFilter = hostSel.value; rerenderConsole(); });

  function saveText(text, filename) {
    const a = h("a", { href: URL.createObjectURL(new Blob([text], { type: "text/plain" })), download: filename });
    document.body.append(a);
    a.click();
    a.remove();
  }
  // The whole log comes from GET /api/jobs/{id}/log (round 2a: the console replay may be cut);
  // an older server without it -> the lines this page received.
  async function downloadLog(e) {
    const b = e.currentTarget;
    await busy(b, async () => {
      try {
        const r = await fetch(`/api/jobs/${id}/log`, { credentials: "same-origin" });
        if (r.ok) { saveText(await r.text(), `ansipatch-job-${id}.log`); return; }
        if (r.status === 401) { showLogin(SESSION_EXPIRED); return; }
      } catch { /* network error: fall back to the console */ }
      saveText(events.map((ev) => `${ev.ts} ${ev.stdout}`).join("\n") + "\n", `ansipatch-job-${id}.log`);
    });
  }

  function render() {
    const p = job.params || {};
    const dry = hasDryRun(job);
    const fsRollback = job.kind === "rollback" && p.method === "fs";
    const status = job.canceling && isActive(job) ? "canceling" : job.status;
    const actions = [isActive(job) ? btn("Cancel", () => cancelJob(job, refresh), { cls: "danger", ic: "stop" }) : null];
    let blocked = null;
    if (job.kind === "patch" && !dry) {
      // UM-4: disabled, with the reason, when no host can be rolled back
      blocked = job.rollback_available ? (previewBlock || rollbackBlock(job)) : null;
      const reason = !job.rollback_available ? (job.rollback_reason || "") : blocked ? `No host can be rolled back - ${blocked.join("; ")}` : null;
      const rb = btn("Rollback…", () => openRollbackModal(job, (reasons) => { previewBlock = reasons; render(); }), { cls: "warn", ic: "undo",
        title: reason || "Preview, then downgrade what this job changed" });
      rb.disabled = !!reason;
      actions.push(rb);
    }
    if (job.kind === "etc-diff" && p.checkpoint_id && job.hosts.length && job.hosts[0].host_id && !isActive(job)) {
      // Um-21: an interrupted or old compare can be run again from here
      actions.push(btn("Compare again", () => compareEtc({ id: p.checkpoint_id, host_name: job.hosts[0].host_name }), { ic: "redo" }));
    }
    if (job.kind === "rollback" || job.kind === "etc-diff" || job.kind === "etc-restore") {
      if (job.source_job) actions.push(btn(`Source job #${job.source_job.id}`, () => { location.hash = `#/jobs/${job.source_job.id}`; }, { ic: "patch" }));
    } else {
      // a patch is always re-run as a dry run first (README: patch jobs default to dry run)
      const again = job.kind === "patch"
        ? { kind: "patch", params: { ...p, dry_run: true }, title: `Run job #${job.id} again - dry run first` }
        : { kind: job.kind, params: p, title: `Run job #${job.id} again` };
      actions.push(btn("Run again", () => openJobModal({ ...again, allowKindChange: false }), { ic: "redo" }));
    }
    headEl.replaceChildren(pageHead(
      [h("h1", null, jobTitle(job)), h("span", { class: "job-id" }, `#${job.id}`), kindBadge(job.kind),
        dry ? h("span", { class: "badge" }, "dry run") : null, statusBadge(status), cleanupBadge(job)],
      actions));
    const items = [
      ["Trigger", job.trigger], ["Targets", targetsText(job)],
      ["Created", fmtTime(job.created_at)], ["Started", fmtTime(job.started_at)], ["Finished", fmtTime(job.finished_at)],
      ["Duration", duration(job.started_at, job.finished_at)]];
    if (job.kind === "patch") {
      items.push(["Mode", MODE_LABELS[p.mode] || p.mode], ["Reboot policy", REBOOT_LABELS[p.reboot] || p.reboot],
        ["Serial", `${p.serial} host(s) at a time`], ["Autoremove", p.autoremove ? "yes" : "no"]);
      if (p.packages && p.packages.length) items.push(["Packages", pkgNames(p.packages)]);
    } else if (job.kind === "rollback") {
      items.push(["Rollback of", job.source_job_id ? h("a", { href: `#/jobs/${job.source_job_id}` }, `patch job #${job.source_job_id}`) : "(source job purged)"],
        ["Method", fsRollback ? "filesystem snapshot" : "packages"]);
      if (fsRollback) {
        // B-2: a filesystem revert always reboots; restart/reboot options do not apply
        items.push(["Reboot", "always (filesystem revert)"]);
        if (!dry && !isActive(job)) {
          const rebooted = job.hosts.filter((x) => fsVerified(x).rebooted).length;
          items.push(["Rebooted", rebooted ? `yes (${plural(rebooted, "host")})` : "no"]);
        }
      } else {
        items.push(["Restart services", p.restart_services ? "yes" : "no"], ["Reboot policy", REBOOT_LABELS[p.reboot] || p.reboot]);
      }
      items.push(["Serial", `${p.serial} host(s) at a time`]);
    } else if (job.kind === "reboot") {
      const sum = job.summary || {};
      items.push(["Force reboot", forceText(p.force ?? sum.force)], ["Serial", `${p.serial || 1} host(s) at a time`]);
      // 2.8: summary.rebooted / skipped (host names) - absent on jobs from older versions
      if (!isActive(job) && Array.isArray(sum.rebooted)) items.push(["Rebooted", sum.rebooted.length ? plural(sum.rebooted.length, "host") : "none"]);
      const { skipped, unknown } = rebootSkipped(job);
      if (skipped.length) {
        items.push(["Skipped", !unknown.length ? `${plural(skipped.length, "host")} - no reboot required`
          : unknown.length === skipped.length ? `${plural(skipped.length, "host")} - could not be checked`
            : `${plural(skipped.length, "host")} - ${skipped.length - unknown.length} no reboot required, ${unknown.length} could not be checked`]);
      }
    } else if (job.kind === "etc-diff" || job.kind === "etc-restore") {
      items.push(["Checkpoint", job.source_job_id ? h("a", { href: `#/jobs/${job.source_job_id}` }, `#${p.checkpoint_id} of patch job #${job.source_job_id}`) : `#${p.checkpoint_id}`]);
      if (job.kind === "etc-restore") items.push(["Files", String((p.files || []).length)]);
    }
    if (job.summary && job.summary.rescan_job_id) {
      items.push(["Rescan", h("span", null, h("a", { href: `#/jobs/${job.summary.rescan_job_id}` }, `job #${job.summary.rescan_job_id}`),
        h("span", { class: "muted" }, " - queued because the job was cut short while packages may have been changing"))]);
    }
    if (job.summary && job.summary.changed_packages !== undefined && (job.kind === "patch" || (job.kind === "rollback" && !fsRollback)) && !dry) {
      items.push([job.kind === "rollback" ? "Packages rolled back" : "Packages changed", String(job.summary.changed_packages)]);
    }
    const cpPanel = job.kind === "patch" ? checkpointsPanel(job) : null;
    // the /etc compare view keeps its filter and selection: built once, when the result is there
    const etcHost = job.kind === "etc-diff" ? job.hosts.find((x) => x.result && x.result.entries) : null;
    if (etcHost && !etcView) etcView = etcDiffView(job, etcHost);
    const waiting = job.status === "queued" && (job.waiting_for || []).length
      ? h("div", { class: "callout" }, "Queued — waiting for ", ...job.waiting_for.flatMap((w, i) => [
        i ? ", " : null, `${w.host} (`, h("a", { href: `#/jobs/${w.job_id}` }, `job #${w.job_id}`), ")"]),
        ". A host runs one job at a time; this job starts when that one has finished.")
      : null;
    const problems = isActive(job) ? [] : problemSummary(job);
    const summaryError = job.summary && job.summary.error;
    // 2.7 F-25: summary.cleanup = {done, failed: {host: reason}, attempts, gave_up?}
    const cleanup = (job.summary && job.summary.cleanup) || {};
    const cleanupFailed = Object.entries(cleanup.failed && typeof cleanup.failed === "object" ? cleanup.failed : {});
    // N-1: same words as cleanupBadge() - "did not succeed, retried" until AnsiPatch gives up
    const cleanupHosts = cleanupFailed.length <= 3 ? cleanupFailed.map(([host]) => host).join(", ") : plural(cleanupFailed.length, "host");
    const cleanupList = () => h("ul", { class: "m0" }, cleanupFailed.map(([host, why]) => h("li", null, h("strong", null, host), ` - ${why}`)));
    const cleanupNote = !cleanupFailed.length || isActive(job) ? null : cleanup.gave_up
      ? h("div", { class: "callout err" }, h("strong", null, `Cleanup gave up after ${plural(cleanup.attempts || CLEANUP_ATTEMPTS, "attempt")}`),
        " – remove ", h("code", null, `/var/lib/ansipatch/jobs/${job.id}`), " by hand on these hosts (it may hold an /etc archive):",
        cleanupList())
      : job.cleanup_pending ? h("div", { class: "callout warn" },
        h("strong", null, `Cleanup of ${cleanupHosts} did not succeed`), ` (attempt ${cleanup.attempts || 1} of ${CLEANUP_ATTEMPTS}); `,
        "it is retried when AnsiPatch starts. Until then the job's helper files (and its /etc archive) stay there.",
        cleanupList()) : null;
    fill(metaEl,
      waiting,
      problems.length || summaryError ? h("div", { class: "callout err" },
        problems.map((line) => h("div", null, line)),
        summaryError ? h("div", { class: problems.length ? "cell-sub" : "" }, summaryError) : null) : null,
      job.summary && (job.summary.warnings || []).length
        ? h("div", { class: "callout warn" }, "Warnings:", h("ul", null, job.summary.warnings.map((w) => h("li", null, w)))) : null,
      rebootSkippedNote(job),
      cleanupNote,
      blocked ? h("div", { class: "callout" }, h("strong", null, "No host of this job can be rolled back. "),
        h("ul", { class: "m0" }, blocked.map((r) => h("li", null, r)))) : null,
      panel("Details", h("div", { class: "kv" }, items.map(([k, v]) => h("div", null, h("span", null, k), h("span", null, v))))),
      cpPanel ? h("div", { class: "mt" }, cpPanel) : null,
      etcView ? h("div", { class: "mt" }, etcView) : null,
      job.kind === "etc-restore" && !isActive(job) ? h("div", { class: "mt" }, etcRestorePanel(job)) : null);
    const cols = jobHostColumns(job);
    hostsEl.replaceChildren(panel("Hosts", h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, cols.map(([label]) => h("th", null, label)))),
      h("tbody", null, job.hosts.length ? jobHostRows(job) : emptyRow(cols.length, "No hosts.")))), { flush: true }));
    const keep = hostSel.value;
    hostSel.replaceChildren(h("option", { value: "" }, "All hosts"), ...job.hosts.map((x) => h("option", { value: x.host_name, selected: x.host_name === keep }, x.host_name)));
  }
  async function refresh() {
    try {
      job = await api("GET", `/api/jobs/${id}`);
    } catch (e) {
      if (e.status !== 401) toastError(e);
      return;
    }
    if (!ctx.dead) render();
  }
  const scheduleRefresh = debounce(refresh, 400);

  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/jobs/${id}`);
    let closedByUs = false;
    ctx.onCleanup(() => { closedByUs = true; ws.close(); });
    setLive("connecting…", false);
    ws.onopen = () => setLive("live", true);
    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.type === "event") { addEvent(msg); return; }
      // "gap" (F-27): live messages were dropped; the server already resent the missed events - reload the job state
      if (msg.type === "gap") { scheduleRefresh(); return; }
      // The server closes the socket right after a terminal "job" message; record it now so
      // onclose does not mistake a finished job for a dropped connection.
      if (msg.type === "job" && msg.status && job) job.status = msg.status;
      scheduleRefresh();
    };
    const restart = () => {
      if (ctx.dead) return;
      events.length = 0;
      pending = [];
      consoleEl.replaceChildren();
      connect();
    };
    ws.onclose = (e) => {
      if (closedByUs || ctx.dead) return;
      if (e.code === 4401) { setLive("session expired", false); if (state.user) showLogin(SESSION_EXPIRED); return; }
      if (e.code === 4404) { setLive("job not found", false); return; }
      scheduleRefresh();
      if (isActive(job)) {
        setLive("reconnecting…", false);
        setTimeout(restart, 3000);
      } else {
        setLive("finished", false);
      }
    };
  }

  job = await api("GET", `/api/jobs/${id}`);
  render();
  el.replaceChildren(headEl, metaEl, hostsEl, panel(h("div", { class: "actions" }, h("h2", null, "Console"), live), h("div", { class: "console-wrap" }, consoleEl, jumpBtn), {
    flush: true,
    actions: [hostSel, checkLabel(autoScroll, "Auto-scroll"), btn("Download log", downloadLog, { cls: "small", ic: "download", title: "The whole log of this job as a text file" })],
  }));
  connect();
  ctx.every(10000, () => { if (isActive(job)) refresh(); }); // durations + safety net if a WS message was missed
}

/* ============================================================== schedules */
const CRON_PRESETS = [
  ["", "Presets…"], ["0 6 * * *", "Daily at 06:00"], ["0 */6 * * *", "Every 6 hours"], ["0 * * * *", "Hourly"],
  ["30 7 * * 1-5", "Weekdays at 07:30"], ["0 2 * * 0", "Sundays at 02:00"], ["0 3 1 * *", "Monthly, 1st at 03:00"],
];

// <input type="datetime-local"> works in the workstation's time zone; the API takes UTC ISO strings.
function toLocalInput(iso) {
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
function fromLocalInput(value) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString().replace(/\.\d{3}Z$/, "Z");
}
function onceInput(iso) {
  const d = iso ? new Date(iso) : new Date(Date.now() + 3600 * 1000);
  return h("input", { type: "datetime-local", value: toLocalInput(d.toISOString()), "aria-label": "Run at (local time)" });
}
const SCHEDULE_REBOOT_NOTE = "A reboot schedule reboots the hosts in the targets that need a reboot at that time (Force reboot: every host) – make sure it is a maintenance window.";

async function openScheduleModal(sched, onSaved) {
  const isRollback = sched && sched.kind === "rollback";
  let form = null;
  // one callout per kind (Um-25): the patch advice only for patch schedules
  const patchNote = h("div", { class: "callout warn" }, "Scheduled patch jobs run unattended. Keep dry run on until the plan looks right, and pick the reboot policy deliberately.");
  // The schedule's name also names its jobs, so the job form's own name field is hidden.
  // UM-5: a new schedule starts with no target - "All hosts" is one deliberate click away.
  if (!isRollback) {
    try {
      form = await jobForm({ kind: sched ? sched.kind : "scan", params: sched ? sched.params : {},
        withName: false, kinds: ["scan", "patch", "reboot"], rebootNote: SCHEDULE_REBOOT_NOTE,
        onKind: (k) => patchNote.classList.toggle("hidden", k !== "patch") });
    } catch (e) { toastError(e); return; }
  }
  const name = h("input", { type: "text", value: sched ? sched.name : "", placeholder: "Nightly security patch", autocomplete: "off" });
  const repeat = select([["cron", "Repeat (cron)"], ["once", "Once at"]], sched && sched.once_at ? "once" : "cron");
  if (isRollback) repeat.disabled = true;  // a rollback undoes one patch job: it runs once
  const cron = h("input", { type: "text", class: "mono", value: sched && sched.cron ? sched.cron : "0 6 * * *", autocomplete: "off", spellcheck: "false" });
  const once = onceInput(sched && sched.once_at);
  const presets = select(CRON_PRESETS, "");
  presets.setAttribute("aria-label", "Cron presets");
  const preview = h("div", { class: "hint", "aria-live": "polite" });
  const cronField = h("label", { class: "field" }, h("span", null, "Cron (min hour day month weekday)"),
    h("div", { class: "inline-row" }, cron, presets), preview);
  const onceField = field("Run at", once, "Your local time; the job runs once, then the schedule is switched off.");
  const syncRepeat = () => {
    cronField.classList.toggle("hidden", repeat.value !== "cron");
    onceField.classList.toggle("hidden", repeat.value !== "once");
  };
  repeat.addEventListener("change", syncRepeat);
  syncRepeat();
  const enabled = checkbox(sched ? sched.enabled : true);
  const err = errText();
  const save = h("button", { class: "btn primary" }, sched ? "Save" : "Create schedule");
  const check = debounce(async () => {
    try {
      const r = await api("POST", "/api/schedules/preview", { cron: cron.value });
      // B-10: an expression that matches no date ("0 6 31 2 *") never runs - the server says
      // valid: false "this schedule never runs ..." (2.7); an older server: valid with no next run
      const never = r.valid && !(r.next_runs || []).length;
      const why = String(r.error || "invalid cron expression");
      preview.classList.toggle("bad", !r.valid || never);
      preview.textContent = never ? "This schedule never runs: no date matches the expression."
        : r.valid ? `Next runs: ${r.next_runs.map(fmtTime).join("  |  ")}` : `${why[0].toUpperCase()}${why.slice(1)}.`.replace(/\.\.$/, ".");
    } catch (e) { preview.classList.add("bad"); preview.textContent = e.message; }
  }, 300);
  cron.addEventListener("input", check);
  presets.addEventListener("change", () => { if (presets.value) { cron.value = presets.value; check(); } presets.value = ""; });
  check();
  const rollbackInfo = isRollback ? h("div", { class: "callout warn" }, "Rollback of patch job ",
    sched.source_job_id ? h("a", { href: `#/jobs/${sched.source_job_id}` }, `#${sched.source_job_id}`) : "(deleted)",
    `${sched.params.dry_run ? " (dry run)" : ""}. The plan is computed again when it runs; hosts that can no longer be rolled back are left out.`) : null;
  const m = openModal({
    title: sched ? `Edit schedule: ${sched.name}` : "New schedule", wide: true,
    body: [h("div", { class: "field-row" }, field("Name", name), field("When", repeat)),
      cronField, onceField,
      h("div", { class: "field" }, checkLabel(enabled, "Enabled")),
      isRollback ? rollbackInfo : patchNote,
      form ? form.el : null, err],
    foot: [h("button", { class: "btn", onclick: () => m.close() }, "Cancel"), save],
  });
  save.addEventListener("click", () => busy(save, async () => {
    err.textContent = "";
    const { kind, params } = form ? form.read() : { kind: "rollback", params: sched.params };
    if (!name.value.trim()) { invalid(err, name, "Enter a name for the schedule."); return; }
    if (form && !form.targetCount(params)) { err.textContent = "Select at least one host or group."; return; }
    const body = { name: name.value.trim(), kind, params, enabled: enabled.checked };
    if (repeat.value === "once") {
      body.once_at = fromLocalInput(once.value);
      if (!body.once_at) { invalid(err, once, "Pick a date and time."); return; }
    } else body.cron = cron.value;
    if (isRollback) body.source_job_id = sched.source_job_id;
    // UM-5: a reboot or real-patch schedule that reaches the AnsiPatch server is confirmed separately
    const own = form && (kind === "reboot" || (kind === "patch" && !params.dry_run)) ? form.targetHosts(params).filter((x) => x.is_server) : [];
    if (own.length && !(await confirmDialog("Schedule includes the AnsiPatch server", h("div", null,
      h("p", { class: "mt0" }, `This ${kind} schedule reaches ${own.map((x) => x.name).join(", ")}.`),
      serverCallout(own)), "Save anyway", true))) return;
    try {
      await api(sched ? "PUT" : "POST", sched ? `/api/schedules/${sched.id}` : "/api/schedules", body);
      toast("Schedule saved.", "success");
      m.close();
      onSaved();
    } catch (e) { formError(err, e, { name, cron, once_at: once }); }
  }));
}

// Body of PUT /api/schedules/{id} for a stored schedule (toggle on/off).
function scheduleBody(sc, enabled) {
  const body = { name: sc.name, kind: sc.kind, params: sc.params, enabled };
  if (sc.once_at) body.once_at = sc.once_at; else body.cron = sc.cron;
  if (sc.kind === "rollback") body.source_job_id = sc.source_job_id;
  return body;
}

// "Run now" of a schedule (review F-13): what will run, on which hosts, with which options. Scans run
// without asking; a real patch, a reboot and a non-dry-run rollback get a red button.
async function confirmScheduleRun(sc) {
  const p = sc.params || {};
  if (sc.kind === "scan") return true;
  if (sc.kind === "rollback") {
    return confirmDialog("Run rollback now",
      `Roll back patch job #${sc.source_job_id} now${p.dry_run ? " (dry run)" : ""}? The one-off schedule is then used up.`,
      "Run now", !p.dry_run);
  }
  let hosts = [];
  try { hosts = await api("GET", "/api/hosts"); } catch (e) { /* the summary below still names the targets */ }
  const matched = p.all_hosts ? hosts
    : hosts.filter((x) => (p.hosts || []).includes(x.id) || x.groups.some((g) => (p.groups || []).includes(g)));
  const names = matched.map((x) => x.name + (x.is_server ? " (this server)" : ""));
  const items = [["Job", KIND_LABELS[sc.kind] || sc.kind],
    ["Targets", `${targetsSummary(p)} → ${plural(names.length, "host")}` + (names.length
      ? ` (${names.slice(0, 8).join(", ")}${names.length > 8 ? ", …" : ""})` : "")]];
  if (sc.kind === "patch") {
    items.push(["Mode", MODE_LABELS[p.mode] || p.mode], ["Reboot policy", REBOOT_LABELS[p.reboot] || p.reboot],
      ["Dry run", p.dry_run ? "yes - nothing is changed" : "no - packages are upgraded now"]);
  } else if (sc.kind === "reboot") {
    items.push(["Force reboot", forceText(p.force)], ["Serial", `${p.serial || 1} host(s) at a time`]);
  }
  // Um-6: a reboot schedule previews its hosts like the reboot dialog (read-only, from the last scan)
  let groups = null;
  if (sc.kind === "reboot" && matched.length) {
    groups = rebootGroups(matched);
    groups.setForced(!!p.force);
  }
  const real = !(sc.kind === "patch" && p.dry_run);
  const reboots = sc.kind === "reboot" || (sc.kind === "patch" && !p.dry_run && p.reboot && p.reboot !== "never");
  const server = real ? serverCallout(matched) : null;
  return confirmDialog(`Run “${sc.name}” now`, h("div", null,
    h("div", { class: "kv" }, items.map(([k, v]) => h("div", null, h("span", null, k), h("span", null, v)))),
    groups ? h("div", { class: "mt" }, ...groups.els) : null,
    server ? h("div", { class: "mt" }, server) : null,
    reboots ? h("div", { class: "callout warn mb0" }, rebootWarning({ one: matched.length === 1, serverShown: !!server,
      force: sc.kind === "reboot" && !!p.force })) : null), "Run now", real);
}

async function pageSchedules(ctx, el) {
  const tbody = h("tbody");
  let list = [];
  let hosts = [];  // for the host names behind "group lab" / "3 hosts" (tooltip, Um-25)
  const pager = makePager(() => render()); // client-side, keeps its page across the 30 s refresh
  const countInfo = h("span", { class: "muted" });
  async function toggle(sc, on) {
    try {
      await api("PUT", `/api/schedules/${sc.id}`, scheduleBody(sc, on));
      toast(`Schedule ${on ? "enabled" : "disabled"}.`, "success");
    } catch (e) { toastError(e); }
    load();
  }
  async function load() {
    [list, hosts] = await Promise.all([api("GET", "/api/schedules"), api("GET", "/api/hosts").catch(() => hosts)]);
    if (ctx.dead) return;
    render();
  }
  function targetsCell(sc) {
    const p = sc.params || {};
    if (sc.kind === "rollback") return h("span", { class: "muted" }, p.hosts && p.hosts.length ? plural(p.hosts.length, "host") : "every eligible host");
    const missing = sc.missing_groups || [];
    const matched = p.all_hosts ? hosts : hosts.filter((x) => (p.hosts || []).includes(x.id) || x.groups.some((g) => (p.groups || []).includes(g)));
    const title = matched.length ? matched.map((x) => x.name).join(", ") : "no host matches";
    const text = targetsSummary(p, missing);
    const viaGroups = p.all_hosts || (p.groups || []).some((g) => !missing.includes(g));
    return [text !== "-" ? h("span", { title }, text, viaGroups ? h("span", { class: "cell-sub" }, ` (${plural(matched.length, "host")})`) : null) : null,
      // a missing group appears once, as the badge (Um-25)
      missing.map((g) => h("span", { class: "badge red ms", title: "This group no longer exists: the schedule matches no host through it. Edit the schedule." },
        `missing group: ${g}`))];
  }
  function jobCell(sc) {
    const p = sc.params || {};
    if (sc.kind === "patch") return [kindBadge(sc.kind), h("div", { class: "cell-sub" },
      `${MODE_LABELS[p.mode] || p.mode}, ${REBOOT_LABELS[p.reboot] || p.reboot}${p.dry_run ? ", dry run" : ""}`)];
    if (sc.kind === "rollback") return [kindBadge(sc.kind), h("div", { class: "cell-sub" }, "of job ",
      sc.source_job_id ? h("a", { href: `#/jobs/${sc.source_job_id}` }, `#${sc.source_job_id}`) : "(deleted)",
      p.dry_run ? ", dry run" : "")];
    if (sc.kind === "reboot") return [kindBadge(sc.kind), h("div", { class: "cell-sub" }, `serial ${p.serial || 1}`,
      p.force ? h("span", { class: "chip ms-sm", title: "Force reboot: every host in the targets is rebooted, even one that does not need it" }, "force") : null)];
    return [kindBadge(sc.kind)];
  }
  // Um-23: a one-off schedule that already ran cannot run again - its button says so
  function runNowButton(sc, ranOnce) {
    const b = btn("Run now", (e) => busy(e.currentTarget, async () => {  // disabled while asking and sending
      if (!(await confirmScheduleRun(sc))) return;
      try {
        const r = await api("POST", `/api/schedules/${sc.id}/run`);
        toast(h("span", null, "Job ", h("a", { href: `#/jobs/${r.id}` }, `#${r.id}`), " queued."), "success");
        load();
      } catch (err) { toastError(err); load(); }
    }), { cls: "small", ic: "play", title: ranOnce ? `This one-off schedule already ran (job #${sc.last_job_id || "?"})` : null });
    b.disabled = !!ranOnce;
    return b;
  }
  function render() {
    const page = pager.slice(list);
    const flagged = list.filter((sc) => (sc.missing_groups || []).length).length;
    countInfo.textContent = `${plural(list.length, "schedule")}, ${list.filter((sc) => sc.enabled).length} enabled`
      + (flagged ? ` - ${flagged} target a missing group` : "");
    tbody.replaceChildren(...(page.length ? page.map((sc) => {
      const sw = h("input", { type: "checkbox", checked: sc.enabled, "aria-label": `Schedule ${sc.name} enabled` });
      sw.addEventListener("change", () => toggle(sc, sw.checked));
      const p = sc.params || {};
      const ranOnce = sc.once_at && !sc.enabled && sc.last_run_at;
      return h("tr", { class: ranOnce ? "dim" : "" },
        h("td", null, h("label", { class: "switch", title: sc.enabled ? "Enabled" : "Disabled" }, sw, h("span"))),
        h("td", null, h("strong", null, sc.name),
          sc.last_error ? h("div", { class: "cell-err", title: sc.last_error }, sc.last_error) : null),
        h("td", null, jobCell(sc)),
        h("td", null, sc.once_at ? h("span", { title: fmtTime(sc.once_at) }, `once ${fmtTime(sc.once_at)}`) : h("code", null, sc.cron)),
        h("td", null, targetsCell(sc)),
        h("td", null, sc.next_run_at ? h("span", { title: fmtTime(sc.next_run_at) }, `${fmtTime(sc.next_run_at)} (${relTime(sc.next_run_at)})`) : h("span", { class: "faint" }, sc.enabled ? "-" : "disabled")),
        h("td", null, sc.last_run_at ? [timeEl(sc.last_run_at), sc.last_job_id ? [" ", h("a", { href: `#/jobs/${sc.last_job_id}` }, `#${sc.last_job_id}`)] : null] : h("span", { class: "faint" }, "never")),
        h("td", { class: "right nowrap" },
          runNowButton(sc, ranOnce),
          btn("", () => openScheduleModal(sc, load), { cls: "small ghost", ic: "edit", title: "Edit" }),
          btn("", async () => {
            if (!(await confirmDialog("Delete schedule", `Delete schedule “${sc.name}”?`, "Delete", true))) return;
            try {
              await api("DELETE", `/api/schedules/${sc.id}`);
              toast(`Schedule ${sc.name} deleted.`, "success");  // Um-25
              load();
            } catch (e) { toastError(e); }
          }, { cls: "small ghost", ic: "trash", title: "Delete" })));
    }) : [emptyRow(8, "No schedules.")]));
  }
  await load();
  const toolbar = h("div", { class: "toolbar" }, countInfo, h("span", { class: "spacer" }), pager.pageSize);
  el.replaceChildren(
    pageHead(h("h1", null, "Schedules"), [btn("New schedule", () => openScheduleModal(null, load), { cls: "primary", ic: "plus" })]),
    stickyToolbar(toolbar, panel(null, [toolbar,
      h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, ["On", "Name", "Job", "When", "Targets", "Next run", "Last run", ""].map((x) => h("th", null, x)))),
      tbody)), pager.bar], { flush: true }), ctx),
    h("p", { class: "muted" }, "Cron times use the AnsiPatch server's timezone (standard 5-field cron; 0 or 7 = Sunday). "
      + "One-off times are entered and shown in your browser's time zone. Rollbacks are scheduled from the Rollback dialog of a patch job."));
  ctx.every(30000, () => load().catch(() => {}));
}

// Settings field: label, a one-line hint, the long explanation behind a "?" toggle (Um-27).
function settingsField(id, label, input, hint = null, more = null) {
  input.id = `set-${id}`;
  const moreEl = more ? h("span", { class: "hint more hidden", id: `set-${id}-more` }, more) : null;
  const helpBtn = more ? h("button", { type: "button", class: "help-btn", "aria-expanded": "false", "aria-controls": `set-${id}-more`,
    "aria-label": `More about ${label}`, title: "More", onclick: () => {
      const open = moreEl.classList.toggle("hidden") === false;
      helpBtn.setAttribute("aria-expanded", String(open));
    } }, "?") : null;
  return h("div", { class: "field" },
    h("span", { class: "field-label" }, h("label", { for: input.id }, label), helpBtn),
    input, hint ? h("span", { class: "hint" }, hint) : null, moreEl);
}

async function pageSettings(ctx, el) {
  const [cfg, sys] = await Promise.all([api("GET", "/api/settings"), api("GET", "/api/system")]);
  const num = (key, min, max) => h("input", { type: "number", class: "num", min: String(min), max: String(max), value: String(cfg[key]), inputmode: "numeric", autocomplete: "off" });
  const inputs = {
    ssh_key_path: h("input", { type: "text", class: "mono", value: cfg.ssh_key_path, placeholder: "/home/ubuntu/.ssh/id_ed25519", autocomplete: "off", spellcheck: "false" }),
    ssh_common_args: h("input", { type: "text", class: "mono", value: cfg.ssh_common_args, autocomplete: "off", spellcheck: "false" }),
    default_ssh_user: h("input", { type: "text", value: cfg.default_ssh_user, autocomplete: "off", spellcheck: "false" }),
    max_concurrent_jobs: num("max_concurrent_jobs", 1, 16),
    stale_days: num("stale_days", 1, 365),
    job_timeout_min: num("job_timeout_min", 5, 1440),
    apt_lock_timeout: num("apt_lock_timeout", 30, 3600),
    job_retention_days: num("job_retention_days", 7, 3650),
    reboot_timeout: num("reboot_timeout", 60, 7200),
    rollback_exclude: h("input", { type: "text", class: "mono", value: cfg.rollback_exclude, placeholder: "postgresql*, mysql*, mariadb*", autocomplete: "off", spellcheck: "false" }),
    checkpoint_retention_days: num("checkpoint_retention_days", 1, 3650),
    snapshot_lookup: select([["launchpad", "Launchpad (api.launchpad.net)"], ["off", "Off - install time only"]], cfg.snapshot_lookup),
    snapshot_probe_max: num("snapshot_probe_max", 0, 6),
    fs_snapshot: select([["auto", "Auto - when the root is on LVM or btrfs"], ["off", "Off"]], cfg.fs_snapshot),
    fs_snapshot_max_gb: num("fs_snapshot_max_gb", 1, 64),
  };
  const labels = {
    ssh_key_path: "Private key path", ssh_common_args: "Extra SSH arguments", default_ssh_user: "Default SSH user",
    max_concurrent_jobs: "Max concurrent jobs", job_timeout_min: "Job timeout (minutes)",
    apt_lock_timeout: "apt lock wait (seconds)", stale_days: "Host is stale after (days)",
    job_retention_days: "Keep job history (days)", reboot_timeout: "Reboot timeout (seconds)",
    rollback_exclude: "Rollback exclusions", checkpoint_retention_days: "Keep checkpoints (days)",
    snapshot_lookup: "Snapshot lookup", snapshot_probe_max: "Earlier snapshots to try",
    fs_snapshot: "Filesystem snapshot", fs_snapshot_max_gb: "Thick LVM snapshot size (GiB)",
  };
  const f = (key, hint = null, more = null) => settingsField(key, labels[key], inputs[key], hint, more);
  // Um-26: unsaved edits are noticed (leaving the page asks, closing the tab warns)
  const snapshot = () => JSON.stringify(Object.values(inputs).map((x) => x.value));
  let saved = snapshot();
  const dirty = () => snapshot() !== saved;
  ctx.guard = dirty;
  const onUnload = (e) => { if (dirty()) { e.preventDefault(); e.returnValue = ""; } };
  window.addEventListener("beforeunload", onUnload);
  ctx.onCleanup(() => window.removeEventListener("beforeunload", onUnload));
  const status = h("span", { class: "muted save-state", "aria-live": "polite" });
  const err = errText();
  const save = h("button", { class: "btn primary", type: "submit" }, "Save settings");
  const form = h("form", {
    novalidate: true,
    oninput: () => { status.textContent = dirty() ? "Unsaved changes" : ""; },
    onchange: () => { status.textContent = dirty() ? "Unsaved changes" : ""; },
    onsubmit: (e) => {
      e.preventDefault();
      busy(save, async () => {
        err.textContent = "";
        const body = {};
        for (const [k, inp] of Object.entries(inputs)) {
          if (inp.type !== "number") { body[k] = inp.value; continue; }
          // checked here with the field's name: the browser's own check blocked the submit silently (Um-26)
          const v = inp.value.trim(), min = Number(inp.min), max = Number(inp.max);
          if (!/^\d+$/.test(v) || Number(v) < min || Number(v) > max) {
            invalid(err, inp, `${labels[k]} must be a whole number from ${min} to ${max}.`);
            return;
          }
          body[k] = Number(v);
        }
        try {
          await api("PUT", "/api/settings", body);
          saved = snapshot();
          status.textContent = "";
          toast("Settings saved.", "success");
        } catch (ex) { formError(err, ex, inputs); }
      });
    },
  },
  h("h3", { class: "section-title" }, "SSH"),
  f("ssh_key_path", "Path on the AnsiPatch server. Empty = ssh defaults (~/.ssh/id_*, ssh-agent)."),
  f("ssh_common_args", "Passed as ansible_ssh_common_args.", "accept-new trusts a host key on first contact but still rejects changed keys."),
  f("default_ssh_user", "Used when a host has no user. Non-root users need passwordless sudo."),
  h("h3", { class: "section-title" }, "Jobs"),
  h("div", { class: "field-row compact" },
    f("max_concurrent_jobs", "1–16"),
    f("job_timeout_min", "5–1440"),
    f("apt_lock_timeout", "30–3600", "How long to wait for apt-daily / unattended-upgrades to release the dpkg lock."),
    f("reboot_timeout", "60–7200", "Wait for a rebooted host: reboot jobs and the reboot policy of patch/rollback."),
    f("stale_days", "1–365"),
    f("job_retention_days", "7–3650")),
  h("h3", { class: "section-title" }, "Checkpoints & rollback"),
  f("rollback_exclude", "Package globs never downgraded, comma or space separated.",
    "Databases and other stateful packages: shown in red in the rollback preview and left as they are."),
  h("div", { class: "field-row compact" },
    f("checkpoint_retention_days", "1–3650", "Manifest + /etc archive taken before each patch (a few MB per host). Also removed with their job."),
    f("snapshot_probe_max", "0–6, 0 = off",
      "When a version is still missing from its snapshot, the host tries up to this many earlier snapshots (1, 3, 7, 14, 30, 60 days before). Each try downloads one -updates index (1-3 MB). A version found this way is remembered as verified."),
    f("fs_snapshot_max_gb", "Thick LVM only, 1–64",
      "Taken from the free space of the volume group (no snapshot with less than 1 GiB free). A thick snapshot that fills up becomes invalid. Thin snapshots need no size.")),
  h("div", { class: "field-row" },
    f("snapshot_lookup", "How a rollback finds when an old version was in the archive.",
      "Used when no earlier rollback verified the version yet. Launchpad needs HTTPS from the AnsiPatch server to api.launchpad.net (through the HTTPS_PROXY of the ansipatch service, if any); off = install time only."),
    f("fs_snapshot", "Root snapshot with every real patch checkpoint (LVM or btrfs).",
      "Taken when the root is on LVM (thin or thick) or a btrfs subvolume mounted by name. One AnsiPatch snapshot per host: the next patch replaces it. Allows a rollback of the whole root (with a reboot).")),
  err, h("div", { class: "actions" }, save, status));

  const sysKv = h("div", { class: "kv" }, [
    ["AnsiPatch", sys.version], ["Python", sys.python], ["ansible-core", sys.ansible_core || "not installed"],
    ["ansible-runner", sys.ansible_runner || "not installed"],
    ["ansible-playbook", sys.ansible_playbook || h("span", { class: "text-red" }, "not found in PATH")],
    ["Data directory", h("span", { class: "mono" }, sys.data_dir)],
    // round 2a: the addresses used to recognise the host running AnsiPatch ("this server")
    Array.isArray(sys.local_addresses) ? ["Server addresses", h("span", { class: "mono" }, sys.local_addresses.join(", ") || "-")] : null,
  ].filter(Boolean).map(([k, v]) => h("div", null, h("span", null, k), h("span", null, v))));

  el.replaceChildren(pageHead(h("h1", null, "Settings")),
    h("div", { class: "grid grid-3-2" },
      panel("Configuration", form),
      h("div", { class: "grid stack" },
        panel("Change admin password", passwordForm(() => {})),
        panel("System", sysKv))));
}

fitTables();
boot();
