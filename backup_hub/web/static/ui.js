// Bausteine: Elemente, Symbole, Anfragen, Wortlaut. Texte kommen immer als Textknoten in die Seite.

export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (name === "value" || name === "checked" || name === "disabled" || name === "max") el[name] = value;
    else el.setAttribute(name, value === true ? "" : value);
  }
  el.append(...kids.flat(Infinity).filter((kid) => kid !== null && kid !== undefined && kid !== false));
  return el;
}

const PATHS = {
  jobs: "M2.5 4h11M2.5 8h11M2.5 12h7",
  runs: "M8 4.5V8l2.5 1.5M2.6 6.5a5.6 5.6 0 1 1-.2 2.8M2.5 3.5v3h3",
  settings: "M2.5 5h6M12 5h1.5M2.5 11H4M7.5 11h6M10.25 3.25v3.5M5.75 9.25v3.5",
  play: "M5.5 3.5v9l7-4.5z",
  stop: "M4.5 4.5h7v7h-7z",
  more: "M3.5 8h.01M8 8h.01M12.5 8h.01",
  grip: "M6 3.5h.01M10 3.5h.01M6 8h.01M10 8h.01M6 12.5h.01M10 12.5h.01",
  ok: "M3.5 8.5l3 3 6-7",
  warn: "M8 2.5l6 10.8H2zM8 6.8v2.7M8 11.4h.01",
  bad: "M4.5 4.5l7 7M11.5 4.5l-7 7",
  idle: "M4 8h8",
  add: "M8 3.5v9M3.5 8h9",
  open: "M6 4l4 4-4 4",
  trash: "M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5M6.8 7v3.5M9.2 7v3.5",
  both: "M2 5.5h11M10.5 3l2.5 2.5M14 10.5H3M5.5 13L3 10.5",
  right: "M2 8h12M10.5 4.5L14 8l-3.5 3.5",
  left: "M14 8H2M5.5 4.5L2 8l3.5 3.5",
  folder: "M2 4h4l1.5 2H14v7H2z",
  file: "M4 2h5l3 3v9H4z",
};

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [key, value] of Object.entries({ viewBox: "0 0 16 16", fill: "none", stroke: "currentColor",
    "stroke-width": "1.6", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) {
    svg.setAttribute(key, value);
  }
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}

export class Problem extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(method, path, body) {
  let response;
  try {
    response = await fetch(path, method === "GET" ? {} : {
      method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}),
    });
  } catch {
    throw new Problem(0, "Backup Hub antwortet nicht.");
  }
  const answer = await response.json().catch(() => ({}));
  if (response.ok) return answer;
  if (response.status === 401 && path !== "/api/login") window.dispatchEvent(new Event("signed-out"));
  throw new Problem(response.status, answer.error ?? "Unerwartete Antwort von Backup Hub.");
}

let ids = 0;

export function field(label, input, hint, extra) {
  input.id ||= `feld-${++ids}`;
  const note = hint === undefined ? null : h("p", { class: "hint", id: `${input.id}-hinweis` }, hint);
  if (note) input.setAttribute("aria-describedby", note.id);
  return h("div", { class: "field" }, h("label", { for: input.id }, label), extra ?? input, note);
}

export function options(select, entries, chosen) {
  select.append(...entries.map(([value, text]) => h("option", { value }, text)));
  select.value = chosen;
  return select;
}

// Knopf, der während der Anfrage gesperrt ist und Fehler an show weitergibt.
export function action(label, run, show, attrs = {}) {
  const button = h("button", { type: "button", ...attrs }, label);
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await run();
    } catch (error) {
      show(error.message);
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

export const count = (n, one, many) => `${n.toLocaleString("de-DE")} ${n === 1 ? one : many}`;

const clock = new Intl.DateTimeFormat("de-DE", { hour: "2-digit", minute: "2-digit" });
const day = new Intl.DateTimeFormat("de-DE", { day: "numeric", month: "long" });
const dayAndYear = new Intl.DateTimeFormat("de-DE", { day: "numeric", month: "long", year: "numeric" });

export function when(iso) {
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return "Zeitpunkt unbekannt";
  const midnight = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const now = new Date();
  const days = Math.round((midnight(moment) - midnight(now)) / 86400000);
  const names = { "-1": "gestern", 0: "heute", 1: "morgen" };
  const date = names[days] ?? (moment.getFullYear() === now.getFullYear() ? day : dayAndYear).format(moment);
  return `${date} um ${clock.format(moment)}`;
}

export function size(bytes) {
  if (bytes === null || bytes === undefined) return "";
  const units = ["Byte", "KB", "MB", "GB", "TB"];
  let i = 0;
  let value = bytes;
  while (value >= 1000 && i < units.length - 1) {
    value /= 1000;
    i += 1;
  }
  return `${value.toLocaleString("de-DE", { maximumFractionDigits: value < 10 && i ? 1 : 0 })} ${units[i]}`;
}

export const upper = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// Alle NAS-Ordner eines Jobs, nur ein Backup kann mehrere haben.
export const nasFolders = (job) => [{ path: job.local_path, name: job.folder ?? "" }, ...(job.more ?? [])];

// Wohin ein Job sichert.
export const onDisk = (job) => job.cloud === "disk";
export const target = (job, clouds) => (onDisk(job) ? job.disk_name : clouds[job.cloud].label);

// Cloud-Pfad, wie man ihn beim Anbieter sieht: ohne dessen festen Anfang.
export const cloudPath = (cloud, path) => path.slice(path.startsWith(`${cloud.root}/`) ? cloud.root.length + 1 : 1);

// Ergebnis eines Laufs in Worten, mit einer Klasse für die Farbe.
export function outcome(run) {
  const parts = run.mode === "photos" ? [[run.new_count, "geladen"]] : run.mode === "sync"
    ? [[run.new_count, "hochgeladen"], [run.changed_count, "heruntergeladen"], [run.deleted_count, "gelöscht"]]
    : [[run.new_count, "neu"], [run.changed_count, "geändert"], [run.deleted_count, "gelöscht"]];
  if (run.conflicts) parts.push([run.conflicts, run.conflicts === 1 ? "Konflikt" : "Konflikte"]);
  if (run.failed_count) parts.push([run.failed_count, "fehlgeschlagen"]);
  const numbers = parts.filter(([n]) => n).map(([n, word]) => `${n.toLocaleString("de-DE")} ${word}`).join(", ");
  switch (run.status) {
    case "running": return ["Läuft gerade", ""];
    case "stopped": return [`Angehalten${numbers ? `, bis dahin ${numbers}` : ""}`, ""];
    case "aborted": return ["Unterbrochen", "warn"];
    case "failed":
      if (run.deletions) return [`Angehalten: ${count(run.deletions, "Löschung wartet", "Löschungen warten")} auf dich`, "warn"];
      return [run.message, "bad"];
    default: return [numbers || "Nichts zu tun", run.failed_count || run.conflicts ? "warn" : "ok"];
  }
}
