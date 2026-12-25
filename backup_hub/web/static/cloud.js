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

// Bereich eines Anbieters in den Einstellungen.
export function cloudPanel(id, label, refresh) {
  const state = h("p", { class: "soft", role: "status" }, "Wird geprüft …");
  const slot = h("div");
  const root = h("input", { required: true, spellcheck: "false" });
  const archive = h("input", { required: true, spellcheck: "false" });
  const saved = h("p", { role: "status", hidden: true });
  const save = h("button", {}, "Ordner speichern");
  const folders = h("form", {}, h("h3", {}, "Ordner für Backups"),
    h("div", { class: "fields" }, field("Backups", root, "Änderst du das, beginnen alle Backups am neuen Ort von vorn."), field("Alte Versionen", archive)),
    save, saved);
  const program = h("div");
  const more = h("div", { class: "parts", hidden: true }, folders, h("section", {}, h("h3", {}, cli(id)), program));
  const el = h("section", { class: "panel" }, h("h2", {}, label), state, h("p", {}), slot, more);

  let box = null;
  let known = "";
  let timer = null;
  let filled = false;
  let closed = false;

  folders.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    try {
      await api("PUT", `/api/clouds/${id}/settings`, { remote_root: root.value.trim(), archive_root: archive.value.trim() });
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
    if (!filled) [root.value, archive.value] = [cloud.remote_root, cloud.archive_root];
    filled = true;
    program.replaceChildren(...versions(id, cloud, reload));
    if (!more.hidden && cloud.install.state === "loading") timer = setTimeout(reload, 1000);
  };

  return {
    el,
    update({ connected, message, cli: ready }) {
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
