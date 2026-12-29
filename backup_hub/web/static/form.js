// Formular für einen Job, mit Ordnerauswahl.
import { action, api, cloudPath, field, h, icon, nasFolders, options, size } from "./ui.js";

const DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"];

function folderPicker(input, address, label, extra) {
  const panel = h("div", { class: "picker", hidden: true });
  const button = h("button", { type: "button", "aria-expanded": "false", "aria-label": `${label} auswählen` }, "Auswählen");
  const open = async (path) => {
    panel.replaceChildren(h("p", { class: "soft small" }, "Ordner werden geladen …"));
    try {
      const answer = await api("GET", `/api/folders/${address()}path=${encodeURIComponent(path)}`);
      const go = (target) => {
        input.value = target;
        input.dispatchEvent(new Event("input"));
        open(target);
      };
      panel.replaceChildren(
        h("p", { class: "small break" }, answer.path),
        h("ul", {},
          answer.parent && h("li", {}, h("button", { type: "button", onclick: () => go(answer.parent) }, "Eine Ebene höher")),
          answer.folders.map((f) => h("li", {}, h("button", { type: "button", onclick: () => go(f.path) }, f.name)))),
        ...(answer.folders.length ? [] : [h("p", { class: "soft small" }, "Keine Unterordner.")]),
        h("div", { class: "actions" }, h("button", { type: "button", onclick: toggle }, "Fertig")));
      panel.querySelector("button")?.focus();
    } catch (error) {
      if (path) return open("");
      panel.replaceChildren(h("p", { class: "note error" }, error.message));
    }
  };
  const toggle = () => {
    panel.hidden = !panel.hidden;
    button.setAttribute("aria-expanded", String(!panel.hidden));
    if (panel.hidden) button.focus();
    else open(input.value);
  };
  button.addEventListener("click", toggle);
  return h("div", {}, h("div", { class: "with-button" }, input, button, extra), panel);
}

let rowIds = 0;

// Die NAS-Ordner eines Jobs. Ein Backup kann mehrere haben, die anderen Arten nutzen nur die erste Zeile.
function folderList(folders, placeholder, changed) {
  const rows = [];
  const label = h("label", {}, "Ordner auf dem NAS");
  const list = h("ul", { class: "folders" });
  const hint = h("p", { class: "hint", id: `ordner-hinweis-${++rowIds}`, "aria-live": "polite" });
  const add = h("button", { type: "button", class: "plain", onclick: () => { append({ path: "", name: null }).input.focus(); changed(); } }, icon("add"), "Weiterer Ordner");
  const append = ({ path, name }) => {
    const input = h("input", { value: path, required: true, spellcheck: "false", placeholder, id: `ordner-${++rowIds}`, "aria-describedby": hint.id });
    const remove = h("button", { type: "button", class: "icon", title: "Ordner entfernen", onclick: () => {
      rows.splice(rows.indexOf(row), 1);
      row.el.remove();
      changed();
      add.focus();
    } }, icon("trash"));
    const row = { input, name, remove, el: h("li", {}, folderPicker(input, () => "nas?", "Ordner auf dem NAS", remove)) };
    rows.push(row);
    list.append(row.el);
    return row;
  };
  folders.forEach(append);
  const show = (several, text) => {
    add.hidden = !several;
    label.htmlFor = rows[0].input.id;
    rows.forEach((row, i) => {
      row.el.hidden = row.input.disabled = i > 0 && !several;
      row.remove.hidden = !several || rows.length < 2;
      if (i) row.input.setAttribute("aria-label", `Ordner ${i + 1} auf dem NAS`);
      else row.input.removeAttribute("aria-label");
      row.remove.setAttribute("aria-label", `Ordner ${i + 1} entfernen`);
    });
    if (hint.textContent !== text) hint.textContent = text;
  };
  return { el: h("div", { class: "field" }, label, list, add, hint), show,
    value: () => rows.map((row) => ({ path: row.input.value.trim(), name: row.name })) };
}

// job = null legt einen neuen an. done(gespeicherterJob | null) schließt das Formular.
// status = Stand der Verbindungen und Platten. form.showDisks(disks) reicht später angeschlossene Platten nach.
const DISK = { root: "/", remote_root: "/backup-hub/aktuell" };

export function jobForm(job, settings, { clouds, disks }, done) {
  const isNew = !job;
  const values = job ?? { kind: "backup", name: "", local_path: "", remote_path: "", schedule: "daily 03:00", paused: false, keep_days: 90, trash_days: 30 };
  const [often, first, second] = values.schedule.split(" ");
  const ids = Object.keys(clouds);
  const cloud = options(h("select"), [...ids.map((id) => [id, clouds[id].label]), ["disk", "Festplatte am NAS"]], values.cloud ?? ids.find((id) => clouds[id].connected) ?? ids[0]);

  const name = h("input", { value: values.name, required: true, autocomplete: "off" });
  const album = ids.find((id) => settings.clouds[id].photos);  // der Anbieter mit einer Foto-Zeitleiste
  const kind = options(h("select"), [["backup", "Backup mit alten Versionen"], ["sync", "Sync in beide Richtungen"],
    ["photos", `Fotos aus ${settings.clouds[album]?.label} laden`]], values.kind);
  const local = folderList(isNew ? [{ path: "", name: null }] : nasFolders(values), `${settings.nas_root}/…`, () => refresh());
  const remote = h("input", { value: values.remote_path, required: true, spellcheck: "false" });
  const repeat = options(h("select"), [["hourly", "Stündlich"], ["daily", "Täglich"], ["weekly", "Wöchentlich"], ["connect", "Bei jedem Anschließen"], ["manual", "Nur von Hand"]], often);
  const disk = h("select");
  const weekday = options(h("select"), DAYS.map((d, i) => [String(i), d]), often === "weekly" ? first : "6");
  const time = h("input", { type: "time", value: (often === "weekly" ? second : first) || "03:00", required: true });
  const terms = [[30, "30 Tage"], [90, "90 Tage"], [365, "1 Jahr"], [0, "Unbegrenzt"]];
  if (values.kind === "backup" && !terms.some(([d]) => d === values.keep_days)) terms.unshift([values.keep_days, `${values.keep_days} Tage`]);
  const keep = options(h("select"), terms, String(values.keep_days ?? 90));
  const trash = h("input", { type: "number", min: "0", max: "36500", step: "1", inputmode: "numeric", required: true, value: String(values.trash_days ?? 30) });
  const paused = h("input", { type: "checkbox", checked: values.paused });

  const remoteField = field("Ordner in der Cloud", remote, "", folderPicker(remote, () => `cloud?cloud=${cloud.value}&`, "Ordner in der Cloud"));
  const cloudButton = remoteField.querySelector("button");
  const cloudField = field("Ziel", cloud, "");
  const diskField = field("Platte", disk, "");
  const remoteLabel = remoteField.querySelector("label");
  const dayField = field("Wochentag", weekday);
  const timeField = field("Uhrzeit", time);
  const keepField = field("Alte Versionen behalten", keep);
  const trashField = field("Tage im NAS-Papierkorb", trash, "");
  const summary = h("p", { class: "soft", "aria-live": "polite" });
  const problem = h("p", { class: "note error", role: "alert", hidden: true });
  const show = (text) => { problem.textContent = text; problem.hidden = false; };

  let known = null;
  let mapped = true;
  const showDisks = (now) => {
    const key = JSON.stringify(now.found.map((d) => [d.id, d.name]));
    mapped = now.mapped;
    if (key !== known) {
      known = key;
      const chosen = disk.value;
      disk.replaceChildren();
      options(disk, now.found.map((d) => [d.id || `neu:${d.name}`, `${d.name}, ${size(d.free)} frei`]), chosen);
      if (disk.selectedIndex < 0) disk.selectedIndex = 0;
    }
    refresh();
  };

  let ownRemote = !isNew;  // bis zur ersten eigenen Eingabe folgt der Cloud-Ordner dem Namen
  const refresh = () => {
    const [backup, photos] = [kind.value === "backup", kind.value === "photos"];
    const onDisk = cloud.value === "disk";
    const provider = onDisk ? DISK : settings.clouds[cloud.value];
    kind.querySelector('[value="sync"]').disabled = onDisk;
    kind.querySelector('[value="photos"]').hidden = kind.querySelector('[value="photos"]').disabled = cloud.value !== album;
    cloudField.querySelector("label").textContent = photos ? "Quelle" : "Ziel";
    const folders = local.value();
    const several = backup && folders.length > 1;
    // Der Ordner direkt im Job-Ordner darf umziehen, jeder andere Pfad ist ein neuer Ordner.
    const dropped = isNew ? [] : nasFolders(values).filter((old) => !folders.some((f) => f.path === old.path || (old.name === "" && f.name === "")));
    local.show(backup, photos ? "Darin entstehen Ordner nach Aufnahmedatum, etwa 2026/2026-12. Er muss beschreibbar sein."
      : dropped.length ? `Nach dem Speichern nicht mehr gesichert: ${dropped.map((f) => f.path).join(", ")}. Was davon schon im Backup liegt, bleibt dort.` : "");
    remoteField.hidden = remote.disabled = photos;
    repeat.querySelector('[value="connect"]').hidden = repeat.querySelector('[value="connect"]').disabled = !onDisk;
    diskField.hidden = !onDisk;
    disk.required = isNew && onDisk;
    remoteLabel.textContent = onDisk ? "Ordner auf der Platte" : "Ordner in der Cloud";
    diskField.querySelector(".hint").textContent = !mapped ? "Der Container sieht noch keine Platten. In der Anleitung steht, welche Zeile im Stack fehlt."
      : !disk.options.length ? "Keine Platte angeschlossen. Häng sie in Unraid ein, sie erscheint dann hier."
        : disk.value.startsWith("neu:") ? "Beim Speichern bekommt sie eine kleine Kennungsdatei. Sonst bleibt alles auf ihr, wie es ist." : "";
    const top = provider.root === "/" ? "/" : `${provider.root}/`;
    cloudField.querySelector(".hint").textContent = onDisk ? "Die Dateien liegen dort unverschlüsselt." : clouds[cloud.value].connected === false
      ? "Noch nicht verbunden. Das geht in den Einstellungen, speichern kannst du trotzdem." : "";
    if (!ownRemote) {
      const folder = name.value.trim().replaceAll("/", "-");
      remote.value = folder && (backup ? folder : `${top}${folder}`);
    }
    const moved = !isNew && remote.value !== values.remote_path;
    remoteField.querySelector(".hint").textContent = moved
      ? "Neuer Ordner: Der Job beginnt dort von vorn, die bisherigen Dateien bleiben am alten Ort."
      : backup ? `Liegt dort unter ${cloudPath(provider, provider.remote_root)}/${remote.value || "…"}${!several ? ""
        : folders.some((f) => f.name === "") ? ", jeder weitere Ordner in einem eigenen Unterordner" : ", jeder Ordner in einem eigenen Unterordner"}` : `Beginnt mit ${top}`;
    cloudButton.hidden = backup;
    if (backup) remoteField.querySelector(".picker").hidden = true;
    keepField.hidden = !backup;
    trashField.hidden = trash.disabled = kind.value !== "sync";  // ausgeblendet darf es das Speichern nicht aufhalten
    const days = trash.value === "" ? NaN : Number(trash.value);
    const shorter = values.kind === "sync" && !isNew && days > 0 && (values.trash_days === 0 || days < values.trash_days);
    trashField.querySelector(".hint").textContent = days === 0 ? "0 heißt: Der Papierkorb wird nie automatisch geleert."
      : shorter ? "Kürzer als bisher: Der nächste Lauf löscht alles Ältere endgültig." : "Danach endgültig gelöscht. 0 heißt nie.";
    dayField.hidden = repeat.value !== "weekly";
    timeField.hidden = !["daily", "weekly"].includes(repeat.value);
    const moment = { hourly: "jede Stunde", daily: `täglich um ${time.value}`,
      weekly: `jeden ${DAYS[weekday.value]} um ${time.value}`, connect: "jedes Mal, wenn du die Platte anschließt",
      manual: "nur, wenn du ihn startest" }[repeat.value];
    summary.textContent = paused.checked ? "Pausiert: Läuft erst wieder, wenn du ihn startest."
      : photos ? `Lädt ${moment} alle Fotos und Videos, die noch fehlen. In ${provider.label} ändert sich nie etwas, und was du am Handy löschst, bleibt auf dem NAS.`
      : onDisk ? `Sichert ${moment}. ${["connect", "manual"].includes(repeat.value) ? "" : "Fehlt die Platte, startet der Job, sobald sie wieder da ist. "}Was du auf dem NAS löschst, bleibt als alte Version erhalten, abgelaufene Versionen werden endgültig gelöscht.`
      : backup ? `Sichert ${moment}. Was du auf dem NAS löschst, bleibt als alte Version erhalten.`
        : `Gleicht ${moment} beide Seiten ab. Was du auf einer Seite löschst, verschwindet auch auf der anderen.`;
  };
  kind.addEventListener("change", refresh);
  cloud.addEventListener("change", () => {
    if (cloud.value === "disk" || (kind.value === "photos" && cloud.value !== album)) kind.value = "backup";
    if (cloud.value === "disk") repeat.value = "connect";
    else if (repeat.value === "connect") repeat.value = "daily";
    refresh();
  });
  cloud.addEventListener("change", () => {  // eine offene Ordnerliste gehört noch zum anderen Anbieter
    remoteField.querySelector(".picker").hidden = true;
    remoteField.querySelector("button").setAttribute("aria-expanded", "false");
  });
  remote.addEventListener("input", () => { ownRemote = remote.value !== ""; });

  const save = h("button", { class: "main" }, isNew ? "Job speichern" : "Änderungen speichern");
  const confirm = h("div", { class: "note error", hidden: true },
    h("p", {}, `„${values.name}“ entfernen? Deine Dateien auf dem NAS und ${values.cloud === "disk" ? "auf der Platte" : "in der Cloud"} bleiben unverändert.`), h("p", {}),
    h("div", { class: "actions" },
      action("Job entfernen", async () => { await api("DELETE", `/api/jobs/${values.id}`); done(null); }, show, { class: "danger" }),
      h("button", { type: "button", onclick: () => { confirm.hidden = true; } }, "Behalten")));

  const form = h("form", { class: "panel" },
    h("h2", {}, isNew ? "Neuer Job" : `${values.name} bearbeiten`),
    h("div", { class: "fields" }, field("Name", name), isNew && cloudField, isNew && diskField, isNew && field("Art", kind)),
    h("div", { class: "fields" }, local.el, remoteField),
    h("div", { class: "fields" }, field("Wie oft", repeat), dayField, timeField, keepField, trashField),
    !isNew && h("p", {}, h("label", { class: "check" }, paused, "Zeitplan pausieren")),
    h("p", {}), summary, problem, confirm, h("p", {}),
    h("div", { class: "spread" },
      h("div", { class: "actions" }, save, h("button", { type: "button", onclick: () => done(null) }, "Abbrechen")),
      !isNew && h("button", { type: "button", class: "plain", onclick: () => { confirm.hidden = false; confirm.querySelector("button").focus(); } }, "Job entfernen …")));
  form.addEventListener("input", refresh);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    save.disabled = true;
    problem.hidden = true;
    const schedule = { hourly: "hourly", manual: "manual", connect: "connect", daily: `daily ${time.value}`,
      weekly: `weekly ${weekday.value} ${time.value}` }[repeat.value];
    const body = { kind: kind.value, name: name.value, schedule, paused: paused.checked, cloud: cloud.value,
      ...(kind.value === "backup" ? { folders: local.value() } : { local_path: local.value()[0].path }),
      ...(kind.value !== "photos" && { remote_path: remote.value.trim() }),
      ...{ sync: { trash_days: Number(trash.value) }, backup: { keep_days: Number(keep.value) } }[kind.value] };
    try {
      if (isNew && cloud.value === "disk") {
        const fresh = disk.value.startsWith("neu:");
        body.disk = fresh ? (await api("POST", "/api/disks", { name: disk.value.slice(4) })).id : disk.value;
      }
      done(await api(isNew ? "POST" : "PUT", isNew ? "/api/jobs" : `/api/jobs/${values.id}`, body));
    } catch (error) {
      show(error.message);
    } finally {
      save.disabled = false;
    }
  });
  form.showDisks = showDisks;
  showDisks(disks);
  return form;
}
