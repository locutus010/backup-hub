// Mit einem Anbieter verbinden: Proton über einen Link im Browser, Filen mit E-Mail und Passwort.
import { action, api, field, h } from "./ui.js";

const UNOFFICIAL = "Backup Hub ist kein offizielles Programm von Proton oder Filen und wird von beiden nicht unterstützt.";

const note = (text) => (text ? [h("p", { class: "note error", role: "alert" }, text), h("p", {})] : []);

// Fragt nach, bis die Anmeldung entschieden ist.
function follow(id, { waiting, failed, done }) {
  let timer = null;
  let closed = false;
  const poll = async () => {
    clearTimeout(timer);
    let login = null;
    try {
      ({ login } = (await api("GET", "/api/clouds"))[id]);
    } catch { /* kurz nicht erreichbar: weiter nachfragen */ }
    if (closed) return;
    if (login?.state === "connected") return done();
    if (login?.state === "failed" || login?.state === "idle") return failed(login.message);
    if (login) waiting(login.url);
    timer = setTimeout(poll, 1000);
  };
  // Läuft schon eine Anmeldung, etwa nach dem Neuladen der Seite, dort weitermachen.
  api("GET", "/api/clouds").then((clouds) => { if (!closed && clouds[id].login.state === "waiting") poll(); }, () => {});
  return { poll, pause: () => clearTimeout(timer), close: () => { closed = true; clearTimeout(timer); } };
}

function protonBox(label, done, style) {
  const box = h("div", { "aria-live": "polite" });
  const idle = (problem) => box.replaceChildren(...note(problem), h("div", { class: "actions" }, action(label, async () => {
    await api("POST", "/api/clouds/proton/login");
    await watch.poll();
  }, idle, { class: style })));

  const waiting = (url) => {
    if (url && box.querySelector("a")?.href === url) return;
    box.replaceChildren(
      h("p", {}, url ? "Öffne den Link und melde dich bei Proton an. Das geht auch auf einem anderen Gerät." : "Der Link wird geholt …"),
      h("p", {}),
      h("div", { class: "actions" },
        url && h("a", { class: "button main", href: url, target: "_blank", rel: "noopener noreferrer" }, "Bei Proton anmelden"),
        url && navigator.clipboard && action("Link kopieren", () => navigator.clipboard.writeText(url), idle),
        action("Abbrechen", async () => {
          watch.pause();
          await api("POST", "/api/clouds/proton/cancel");
          idle();
        }, idle, { class: "plain" })),
      h("p", { class: "soft small" }, `${url ? "Diese Seite merkt von selbst, wenn du fertig bist. " : ""}${UNOFFICIAL}`));
  };

  const watch = follow("proton", { waiting, failed: idle, done });
  idle();
  return { el: box, close: watch.close };
}

function filenBox(label, done, style) {
  const email = h("input", { type: "email", autocomplete: "off", spellcheck: "false", required: true });
  const password = h("input", { type: "password", autocomplete: "off", required: true });
  const code = h("input", { inputmode: "numeric", autocomplete: "off", spellcheck: "false" });
  const problem = h("div");
  const button = h("button", { class: "main" }, "Anmelden");
  const status = h("p", { class: "soft", role: "status" });
  const waiting = () => {
    button.disabled = true;
    status.textContent = "Wird angemeldet, das dauert einen Moment …";
  };
  const failed = (text) => {
    button.disabled = false;
    status.textContent = "";
    problem.replaceChildren(...note(text));
  };
  const watch = follow("filen", { waiting, failed, done });

  const form = h("form", {}, problem,
    h("div", { class: "fields" }, field("E-Mail bei Filen", email), field("Passwort bei Filen", password),
      field("2FA-Code", code, "Leer lassen, wenn du keinen hast.")),
    // Über HTTPS oder auf dem eigenen Rechner liest niemand mit.
    !window.isSecureContext && h("div", { class: "note warn" },
      h("p", {}, "Deine Eingaben gehen ohne HTTPS unverschlüsselt durch dein Heimnetz. Sicherer ist das Terminal des NAS:"),
      h("code", { class: "break" }, "docker exec -it backup-hub backup-hub login filen")),
    h("p", {}), h("div", { class: "actions" }, button, status), h("p", {}),
    h("p", { class: "soft small" }, `Backup Hub merkt sich nicht dein Passwort, sondern die Anmeldung, die Filen dafür ausstellt. ${UNOFFICIAL}`));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    problem.replaceChildren();
    waiting();
    const body = { email: email.value.trim(), password: password.value, code: code.value.trim() };
    password.value = "";
    code.value = "";
    try {
      await api("POST", "/api/clouds/filen/login", body);
      await watch.poll();
    } catch (error) {
      failed(error.message);
    }
  });
  if (style) return { el: form, close: watch.close };
  // Schon verbunden: Das Formular kommt erst auf Wunsch.
  const box = h("div", {}, h("button", { type: "button", onclick: () => { box.replaceChildren(form); email.focus(); } }, label));
  return { el: box, close: watch.close };
}

export function connectBox(id, connected, done) {
  const label = connected ? "Neu verbinden" : { proton: "Mit Proton verbinden", filen: "Mit Filen verbinden" }[id];
  return { proton: protonBox, filen: filenBox }[id](label, done, connected ? "" : "main");
}
