// Formular für einen Job, mit Ordnerauswahl.
import { action, api, field, h, options } from "./ui.js";

const DAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"];

function folderPicker(input, source, label) {
  const panel = h("div", { class: "picker", hidden: true });
  const button = h("button", { type: "button", "aria-expanded": "false", "aria-label": `${label} auswählen` }, "Auswählen");
  const open = async (path) => {
    panel.replaceChildren(h("p", { class: "soft small" }, "Ordner werden geladen …"));
    try {
      const answer = await api("GET", `/api/folders/${source}?path=${encodeURIComponent(path)}`);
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
  return h("div", {}, h("div", { class: "with-button" }, input, button), panel);
}

// job = null legt einen neuen an. done(gespeicherterJob | null) schließt das Formular.
export function jobForm(job, settings, done) {
  const isNew = !job;
  const values = job ?? { kind: "backup", name: "", local_path: "", remote_path: "", schedule: "daily 03:00", paused: false, keep_days: 90 };
  const [often, first, second] = values.schedule.split(" ");
  const base = settings.remote_root.replace(/^\/my-files\//, "");

  const name = h("input", { value: values.name, required: true, autocomplete: "off" });
  const kind = options(h("select"), [["backup", "Backup mit alten Versionen"], ["sync", "Sync in beide Richtungen"]], values.kind);
  const local = h("input", { value: values.local_path, required: true, spellcheck: "false", placeholder: `${settings.nas_root}/…` });
  const remote = h("input", { value: values.remote_path, required: true, spellcheck: "false" });
  const repeat = options(h("select"), [["hourly", "Stündlich"], ["daily", "Täglich"], ["weekly", "Wöchentlich"], ["manual", "Nur von Hand"]], often);
  const weekday = options(h("select"), DAYS.map((d, i) => [String(i), d]), often === "weekly" ? first : "6");
  const time = h("input", { type: "time", value: (often === "weekly" ? second : first) || "03:00", required: true });
  const terms = [[30, "30 Tage"], [90, "90 Tage"], [365, "1 Jahr"], [0, "Unbegrenzt"]];
  if (values.kind === "backup" && !terms.some(([d]) => d === values.keep_days)) terms.unshift([values.keep_days, `${values.keep_days} Tage`]);
  const keep = options(h("select"), terms, String(values.keep_days ?? 90));
  const paused = h("input", { type: "checkbox", checked: values.paused });

  const remoteField = field("Ordner in Proton Drive", remote, "", folderPicker(remote, "cloud", "Ordner in Proton Drive"));
  const cloudButton = remoteField.querySelector("button");
  const dayField = field("Wochentag", weekday);
  const timeField = field("Uhrzeit", time);
  const keepField = field("Alte Versionen behalten", keep);
  const summary = h("p", { class: "soft", "aria-live": "polite" });
  const problem = h("p", { class: "note error", role: "alert", hidden: true });
  const show = (text) => { problem.textContent = text; problem.hidden = false; };

  let ownRemote = !isNew;  // bis zur ersten eigenen Eingabe folgt der Cloud-Ordner dem Namen
  const refresh = () => {
    const backup = kind.value === "backup";
    if (!ownRemote) {
      const folder = name.value.trim().replaceAll("/", "-");
      remote.value = folder && (backup ? folder : `/my-files/${folder}`);
    }
    const moved = !isNew && remote.value !== values.remote_path;
    remoteField.querySelector(".hint").textContent = moved
      ? "Neuer Ordner: Der Job beginnt dort von vorn, die bisherigen Dateien bleiben am alten Ort."
      : backup ? `Liegt in Proton Drive unter ${base}/${remote.value || "…"}` : "Beginnt mit /my-files/";
    cloudButton.hidden = backup;
    if (backup) remoteField.querySelector(".picker").hidden = true;
    keepField.hidden = !backup;
    dayField.hidden = repeat.value !== "weekly";
    timeField.hidden = !["daily", "weekly"].includes(repeat.value);
    const moment = { hourly: "jede Stunde", daily: `täglich um ${time.value}`,
      weekly: `jeden ${DAYS[weekday.value]} um ${time.value}`, manual: "nur, wenn du ihn startest" }[repeat.value];
    summary.textContent = paused.checked ? "Pausiert: Läuft erst wieder, wenn du ihn startest."
      : backup ? `Sichert ${moment}. Was du auf dem NAS löschst, bleibt als alte Version erhalten.`
        : `Gleicht ${moment} beide Seiten ab. Was du auf einer Seite löschst, verschwindet auch auf der anderen.`;
  };
  remote.addEventListener("input", () => { ownRemote = remote.value !== ""; });

  const save = h("button", { class: "main" }, isNew ? "Job speichern" : "Änderungen speichern");
  const confirm = h("div", { class: "note error", hidden: true },
    h("p", {}, `„${values.name}“ entfernen? Deine Dateien auf dem NAS und in Proton Drive bleiben unverändert.`), h("p", {}),
    h("div", { class: "actions" },
      action("Job entfernen", async () => { await api("DELETE", `/api/jobs/${values.id}`); done(null); }, show, { class: "danger" }),
      h("button", { type: "button", onclick: () => { confirm.hidden = true; } }, "Behalten")));

  const form = h("form", { class: "panel" },
    h("h2", {}, isNew ? "Neuer Job" : `${values.name} bearbeiten`),
    h("div", { class: "fields" }, field("Name", name), isNew && field("Art", kind)),
    h("div", { class: "fields" }, field("Ordner auf dem NAS", local, undefined, folderPicker(local, "nas", "Ordner auf dem NAS")), remoteField),
    h("div", { class: "fields" }, field("Wie oft", repeat), dayField, timeField, keepField),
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
    const schedule = { hourly: "hourly", manual: "manual", daily: `daily ${time.value}`,
      weekly: `weekly ${weekday.value} ${time.value}` }[repeat.value];
    const body = { kind: kind.value, name: name.value, local_path: local.value.trim(), remote_path: remote.value.trim(),
      schedule, paused: paused.checked, keep_days: Number(keep.value) };
    try {
      done(await api(isNew ? "POST" : "PUT", isNew ? "/api/jobs" : `/api/jobs/${values.id}`, body));
    } catch (error) {
      show(error.message);
    } finally {
      save.disabled = false;
    }
  });
  refresh();
  return form;
}
