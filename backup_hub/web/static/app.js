// Rahmen: Anmeldung, Navigation, regelmäßiges Nachfragen.
import { api, field, h, icon, Problem } from "./ui.js";
import { filesView } from "./files.js";
import { jobsView } from "./jobs.js";
import { runsView } from "./runs.js";
import { settingsView } from "./settings.js";

const VIEWS = { jobs: ["Jobs", jobsView], dateien: ["Dateien", filesView], laeufe: ["Läufe", runsView],
  einstellungen: ["Einstellungen", settingsView] };
const ICONS = { jobs: "jobs", dateien: "folder", laeufe: "runs", einstellungen: "settings" };
const app = document.getElementById("app");
let view = null;
let timer = null;
let session = 0;

function gate(title, text, fields, label, send) {
  const problem = h("p", { class: "note error", role: "alert", hidden: true });
  const button = h("button", { class: "main" }, label);
  const form = h("form", { class: "panel" }, h("h1", {}, title), text && h("p", { class: "soft" }, text), fields, problem, button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    problem.hidden = true;
    try {
      await send();
      await start();
    } catch (error) {
      problem.textContent = error.message;
      problem.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
  stop();
  app.className = "";
  app.replaceChildren(h("main", { class: "gate" }, h("div", { class: "brand" }, h("img", { src: "/icon.svg", alt: "" }), "Backup Hub"), form));
  form.querySelector("input:not([hidden])").focus();
}

function setupPage() {
  const code = h("input", { autocomplete: "one-time-code", autocapitalize: "characters", spellcheck: "false", required: true });
  const password = h("input", { type: "password", autocomplete: "new-password", minlength: "10", required: true });
  const again = h("input", { type: "password", autocomplete: "new-password", required: true });
  gate("Willkommen bei Backup Hub", "Leg ein Passwort fest. Den Einmalcode findest du im Log des Containers.", [
    field("Einmalcode", code), field("Neues Passwort", password, "Mindestens 10 Zeichen."), field("Passwort wiederholen", again),
  ], "Passwort festlegen", async () => {
    if (password.value !== again.value) throw new Problem(400, "Die Passwörter stimmen nicht überein.");
    await api("POST", "/api/setup", { code: code.value, password: password.value });
  });
}

function loginPage() {
  const password = h("input", { type: "password", autocomplete: "current-password", required: true });
  gate("Anmelden", null, [
    h("input", { type: "text", autocomplete: "username", value: "backup-hub", hidden: true }), field("Passwort", password),
  ], "Anmelden", () => api("POST", "/api/login", { password: password.value }));
}

function stop() {
  session += 1;
  clearTimeout(timer);
  view?.close?.();
  view = null;
}

function shell() {
  const main = h("main");
  const offline = h("p", { class: "note error banner", role: "alert", hidden: true },
    "Backup Hub antwortet nicht. Ich versuche es weiter.");
  const links = Object.entries(VIEWS).map(([key, [name]]) => h("a", { href: `#/${key}` }, icon(ICONS[key]), h("span", {}, name)));
  const clouds = h("ul", { class: "clouds", "aria-label": "Verbindungen" });
  app.className = "shell";
  app.replaceChildren(h("header", { class: "rail" },
    h("div", { class: "brand" }, h("img", { src: "/icon.svg", alt: "" }), "Backup Hub"),
    h("nav", { "aria-label": "Bereiche" }, links), clouds), h("div", { class: "page" }, offline, main));
  const showClouds = (all) => clouds.replaceChildren(...Object.values(all).map((cloud) => {
    const [name, text] = cloud.connected ? ["ok", "Verbunden"] : cloud.connected === false ? ["bad", "Nicht verbunden"] : cloud.message ? ["warn", "Nicht erreichbar"] : ["idle", "Wird geprüft"];
    return h("li", { class: name }, icon(name), h("span", {}, cloud.label, h("span", { class: "line" }, text)));
  }));
  return { main, offline, links, showClouds };
}

async function start() {
  stop();
  const mine = session;
  let state;
  try {
    state = await api("GET", "/api/state");
  } catch (error) {
    app.replaceChildren(h("main", { class: "gate" }, h("p", { class: "note error", role: "alert" }, error.message)));
    timer = setTimeout(start, 3000);
    return;
  }
  if (state.setup) return setupPage();
  if (!state.signed_in) return loginPage();
  const parts = shell();

  // Nächste Abfrage erst nach der Antwort; im Hintergrund ruht sie.
  const poll = async () => {
    clearTimeout(timer);
    let wait = 15000;
    if (!document.hidden) {
      try {
        const status = await api("GET", "/api/status");
        if (mine !== session) return;
        parts.offline.hidden = true;
        parts.showClouds(status.clouds);
        view.update?.(status);
        if (Object.values(status.clouds).some((cloud) => cloud.connected === null && !cloud.message) || status.jobs.some((job) => job.state !== "idle")) wait = 2000;
      } catch (error) {
        if (mine !== session || error.status === 401) return;
        parts.offline.hidden = error.status !== 0;
        wait = 3000;
      }
    }
    if (mine === session) {
      clearTimeout(timer);
      timer = setTimeout(poll, wait);
    }
  };

  const open = () => {
    if (mine !== session) return;
    const [, key, rest] = location.hash.match(/^#\/(\w+)(?:\/(.*))?$/) ?? [];
    const name = VIEWS[key] ? key : "jobs";
    view?.close?.();
    for (const link of parts.links) {
      if (link.hash === `#/${name}`) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    document.title = `${VIEWS[name][0]} – Backup Hub`;
    view = VIEWS[name][1](parts.main, { refresh: poll, rest });
    poll();
  };
  window.onhashchange = open;
  document.onvisibilitychange = () => {
    if (!document.hidden && mine === session) poll();
  };
  open();
}

window.addEventListener("signed-out", () => {
  if (view) start();
});
start();
