// Ein Anbieter: seine CLI laden und wechseln, verbinden, Ordner festlegen.
import { connectBox } from "./connect.js";
import { action, api, field, h } from "./ui.js";

const NAMES = { proton: "Proton", filen: "Filen" };
const cli = (id) => `${NAMES[id]}-CLI`;
const error = (text) => h("p", { class: "note error break", role: "alert" }, text);

const fetchCloud = async (id) => (await api("GET", "/api/clouds"))[id];

// Der nächste Schritt bis zur Verbindung: erst die CLI laden, dann anmelden.
export function setupBox(id, connected, done) {
  const el = h("div");
  let timer = null;
  let inner = null;
  let closed = false;

  const loader = ({ cli: { tested }, install }) => (install.state === "loading"
    ? [h("p", { role: "status" }, `Die ${cli(id)} wird geladen und geprüft …`), h("p", {}), h("progress", { class: "backup", "aria-label": `${cli(id)} laden` })]
    : [h("p", { class: "soft" }, `Backup Hub braucht dafür das Programm „${cli(id)}“. Es wird direkt vom Anbieter geladen und liegt danach im Config-Ordner.`),
      install.state === "failed" && error(install.message), h("p", {}),
      action(`${cli(id)} ${tested} laden`, async () => {
        await api("POST", `/api/clouds/${id}/cli`, { version: "tested" });
        await step();
      }, (text) => el.append(error(text)), { class: "main" })]).filter(Boolean);

  const step = async () => {
    clearTimeout(timer);
    let cloud;
    try {
      cloud = await fetchCloud(id);
    } catch (problem) {
      if (closed) return;
      el.replaceChildren(error(problem.message));
      timer = setTimeout(step, 3000);
      return;
    }
    if (closed) return;
    if (cloud.cli.source === "none") {
      el.replaceChildren(...loader(cloud));
      if (cloud.install.state === "loading") timer = setTimeout(step, 1000);
    } else if (!inner) {
      inner = connectBox(id, connected, done);
      el.replaceChildren(inner.el);
    }
  };

  step();
  return { el, close: () => { closed = true; clearTimeout(timer); inner?.close(); } };
}

// Welche CLI im Einsatz ist, und der Wechsel zu einer anderen Version.
function versions(id, cloud, reload) {
  const { source, version, previous, tested } = cloud.cli;
  if (source === "system") return [h("p", { class: "soft" }, `Benutzt wird die ${cli(id)}, die auf diesem System installiert ist.`)];
  if (cloud.install.state === "loading") return [h("p", { role: "status" }, "Die andere Version wird geladen und geprüft …")];
  const news = h("div", { "aria-live": "polite" }, cloud.install.state === "failed" && error(cloud.install.message));
  const show = (text) => news.replaceChildren(error(text));
  const load = (body) => async () => {
    await api("POST", `/api/clouds/${id}/cli`, body);
    await reload();
  };
  return [h("p", { class: "soft" }, `Version ${version}${version === tested ? ", damit ist Backup Hub getestet." : `. Getestet ist Backup Hub mit ${tested}.`}`),
    news, h("p", {}),
    h("div", { class: "actions" },
      action("Nach neuer Version suchen", async () => {
        const latest = await api("POST", `/api/clouds/${id}/cli/latest`);
        news.replaceChildren(...(latest.version === version ? [h("p", {}, "Du hast schon die neueste Version.")]
          : [h("p", {}, `${latest.version} ist verfügbar.${latest.tested ? "" : " Backup Hub ist damit nicht getestet."}`), h("p", {}),
            action(`${latest.version} laden`, load({ version: "latest", number: latest.version }), show)]));
      }, show),
      version !== tested && previous !== tested && action(`Getestete Version ${tested} laden`, load({ version: "tested" }), show),
      previous && action(`Zurück zu ${previous}`, async () => {
        await api("POST", `/api/clouds/${id}/cli/rollback`);
        await reload();
      }, show))];
}

// Was nach dem Abmelden noch gilt: Keine der beiden CLIs meldet die Sitzung beim Anbieter ab.
const COPIES = {
  proton: "Beim Anbieter bleibt die Sitzung bestehen. Beende sie zusätzlich in deinem Proton-Konto, wenn jemand eine Kopie des Config-Ordners haben könnte.",
  filen: "Könnte jemand eine Kopie des Config-Ordners haben, ändere zusätzlich dein Passwort bei Filen.",
};

// Abmelden mit Rückfrage. open() zeigt sie, el sitzt unter dem Kopf des Anbieters.
function signOut(id, refresh) {
  const button = h("button", { type: "button", hidden: true }, `Von ${NAMES[id]} abmelden …`);
  const result = h("p", { role: "status", tabindex: "-1", hidden: true });
  const tell = (text, look) => {
    ask.hidden = true;
    result.textContent = text;
    result.className = `note break ${look}`;
    result.hidden = false;
    result.focus();  // der Knopf, der bis eben den Fokus hatte, ist verschwunden
  };
  const close = () => { ask.hidden = true; button.focus(); };
  const ask = h("div", { class: "note warn", hidden: true },
    h("p", {}, `Backup Hub löscht die Anmeldedaten von ${NAMES[id]}. Deine Dateien, Jobs und alten Versionen bleiben. `
      + `Jobs mit ${NAMES[id]} laufen erst wieder, wenn du dich neu anmeldest.`),
    h("p", { class: "small" }, COPIES[id]), h("p", {}),
    h("div", { class: "actions" },
      action("Abmelden und Anmeldedaten löschen", async () => {
        await api("POST", `/api/clouds/${id}/logout`);
        tell("Abgemeldet, die Anmeldedaten sind gelöscht.", "backup");
        await refresh();
      }, (text) => tell(text, "error"), { class: "danger" }),
      h("button", { type: "button", onclick: close }, "Angemeldet bleiben")));
  button.addEventListener("click", () => {
    result.hidden = true;
    ask.hidden = false;
    ask.querySelector("button:last-child").focus();
  });
  return {
    button, el: h("div", {}, ask, result),
    update(connected, offline) {
      button.hidden = !(connected || offline);
      if (button.hidden) ask.hidden = true;
      if (connected && result.classList.contains("backup")) result.hidden = true;  // inzwischen wieder angemeldet
    },
  };
}

// Bereich eines Anbieters in den Einstellungen.
export function cloudPanel(id, label, refresh) {
  const state = h("p", { class: "soft", role: "status" }, "Wird geprüft …");
  const slot = h("div");
  const root = h("input", { required: true, spellcheck: "false" });
  const archive = h("input", { required: true, spellcheck: "false" });
  const deleted = h("input", { required: true, spellcheck: "false" });
  const saved = h("p", { role: "status", hidden: true });
  const save = h("button", {}, "Ordner speichern");
  const folders = h("form", {}, h("h3", {}, "Ordner für Backups"),
    h("div", { class: "fields paths" }, field("Backups", root, "Änderst du das, beginnen alle Backups am neuen Ort von vorn."),
      field("Alte Versionen", archive, "Frühere Fassungen geänderter Dateien."), field("Gelöschte Dateien", deleted, "Was auf dem NAS gelöscht wurde.")),
    save, saved);
  const program = h("div");
  const more = h("div", { class: "parts", hidden: true }, folders, h("section", {}, h("h3", {}, cli(id)), program));
  const leave = signOut(id, refresh);
  const el = h("section", { class: "panel" }, h("div", { class: "spread" }, h("div", {}, h("h2", {}, label), state), leave.button),
    leave.el, h("p", {}), slot, more);

  let box = null;
  let known = "";
  let timer = null;
  let filled = false;
  let closed = false;

  folders.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      await api("PUT", `/api/clouds/${id}/settings`, { remote_root: root.value.trim(), archive_root: archive.value.trim(),
        deleted_root: deleted.value.trim() });
      saved.textContent = "Ordner gespeichert.";
      saved.className = "note backup";
    } catch (problem) {
      saved.textContent = problem.message;
      saved.className = "note error";
    }
    saved.hidden = false;
    save.disabled = false;
  });

  const reload = async () => {
    clearTimeout(timer);
    let cloud;
    try {
      cloud = await fetchCloud(id);
    } catch (problem) {
      if (!closed) program.replaceChildren(error(problem.message));
      return;
    }
    if (closed) return;
    more.hidden = cloud.cli.source === "none";
    if (!filled) [root.value, archive.value, deleted.value] = [cloud.remote_root, cloud.archive_root, cloud.deleted_root];
    filled = true;
    program.replaceChildren(...versions(id, cloud, reload));
    if (!more.hidden && cloud.install.state === "loading") timer = setTimeout(reload, 1000);
  };

  return {
    el,
    update({ connected, message, cli: ready }) {
      leave.update(connected === true, connected === null && Boolean(message));
      state.textContent = connected ? "Verbunden." : !ready ? "Noch nicht eingerichtet." : message || "Wird geprüft …";
      const key = JSON.stringify([connected, ready]);
      if (key === known || (connected === null && message)) return;  // offline: Angefangenes stehen lassen
      known = key;
      box?.close();
      box = connected === null ? null : setupBox(id, connected, refresh);
      slot.replaceChildren(...(box ? [box.el] : []));
      reload();
    },
    close() {
      closed = true;
      clearTimeout(timer);
      box?.close();
    },
  };
}
