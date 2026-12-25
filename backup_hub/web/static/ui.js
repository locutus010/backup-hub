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
  right: "M3 8h10M9 4l4 4-4 4",
  left: "M13 8H3m4-4L3 8l4 4",
  folder: "M2 4h4l1.5 2H14v7H2z",
  file: "M4 2h5l3 3v9H4z",
};

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [key, value] of Object.entries({ viewBox: "0 0 16 16", fill: "none", stroke: "currentColor",
    "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) {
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

// Cloud-Pfad, wie man ihn beim Anbieter sieht: ohne dessen festen Anfang.
export const cloudPath = (cloud, path) => path.slice(path.startsWith(`${cloud.root}/`) ? cloud.root.length + 1 : 1);

// Ergebnis eines Laufs in Worten, mit einer Klasse für die Farbe.
export function outcome(run) {
  const parts = run.mode === "sync"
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
