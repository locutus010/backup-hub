// Dateien eines Jobs in der Cloud, ihre Versionen und der NAS-Papierkorb des Syncs.
import { action, api, count, h, icon, onDisk, options, size, upper, when } from "./ui.js";

const address = (job, path) => `#/dateien/${job}${path ? `/${encodeURIComponent(path)}` : ""}`;
const TRASH = "?papierkorb";

export function filesView(main, { rest }) {
  const inTrash = (rest ?? "").endsWith(TRASH);
  const [wanted, encoded = ""] = (rest ?? "").replace(TRASH, "").split("/");
  let path = "";
  try {
    path = decodeURIComponent(encoded);
  } catch { /* verstümmelte Adresse: oberste Ebene */ }

  const chooser = h("select", { "aria-label": "Job" });
  const crumbs = h("nav", { class: "crumbs", "aria-label": "Ordner" });
  const list = h("div", { class: "panel" }, h("p", { class: "soft" }, "Wird geladen …"));
  const side = h("aside", { class: "panel", "aria-live": "polite", hidden: true });
  const grid = h("div", { class: "browser" }, list, side);
  const top = h("div", { class: "spread lead" }, h("h1", {}, "Dateien"), h("div", {}, chooser));
  main.replaceChildren(top, crumbs, grid);
  chooser.addEventListener("change", () => { location.hash = address(chooser.value); });

  let job = null;
  let closed = false;
  let picked = 0;
  const failed = (box, error) => { if (!closed) box.replaceChildren(h("p", { class: "note error", role: "alert" }, error.message)); };

  const showCrumbs = () => {
    const parts = path ? path.split("/") : [];
    const items = [job.name, ...parts].map((name, i) => {
      const last = i === parts.length && !inTrash;
      return h("li", {}, last ? h("span", { "aria-current": "page" }, name) : h("a", { href: address(job.id, parts.slice(0, i).join("/")) }, name));
    });
    if (inTrash) items.push(h("li", {}, h("span", { "aria-current": "page" }, "NAS-Papierkorb")));
    crumbs.replaceChildren(h("ul", {}, items),
      ...(job.kind === "sync" && !inTrash ? [h("a", { href: `${address(job.id)}${TRASH}` }, "NAS-Papierkorb")] : []));
  };

  const describe = (entry) => [
    entry.kind === "other" ? "Online-Dokument, nur in der Cloud lesbar" : entry.deleted ? "Gelöscht" : size(entry.size),
    entry.conflict && "Konfliktfassung",
    entry.versions > 0 && !entry.deleted && count(entry.versions, "ältere Version", "ältere Versionen"),
  ].filter(Boolean).join(", ");

  const row = (entry) => {
    const full = path ? `${path}/${entry.name}` : entry.name;
    const content = [icon(entry.kind === "folder" ? "folder" : "file"), h("span", { class: "break name" }, entry.name),
      h("span", { class: "soft small meta" }, describe(entry))];
    const look = `entry${entry.deleted ? " gone" : ""}`;
    if (entry.kind === "folder") return h("li", {}, h("a", { class: look, href: address(job.id, full) }, content));
    if (entry.kind === "other") return h("li", {}, h("div", { class: look }, content));
    const button = h("button", { type: "button", class: look, "aria-pressed": "false" }, content);
    button.addEventListener("click", () => {
      list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-pressed", "true");
      showHistory(full, entry.name);
    });
    return h("li", {}, button);
  };

  const showFolder = async () => {
    const { entries } = await api("GET", `/api/jobs/${job.id}/files?path=${encodeURIComponent(path)}`);
    if (closed) return;
    list.replaceChildren(entries.length ? h("ul", { class: "rows" }, entries.map(row)) : h("p", { class: "soft" },
      path ? "Dieser Ordner ist leer." : "Hier ist noch nichts. Dateien erscheinen nach dem ersten Lauf."));
  };

  const LABELS = { current: "Aktueller Stand", changed: "Frühere Fassung", deleted: "Letzte Fassung vor dem Löschen" };

  const from = () => (onDisk(job) ? "von der Platte" : "aus der Cloud");

  const showHistory = async (full, name) => {
    const mine = ++picked;
    side.hidden = false;
    grid.classList.add("split");
    side.replaceChildren(h("p", { class: "soft" }, "Wird geladen …"));
    let versions;
    try {
      ({ versions } = await api("GET", `/api/jobs/${job.id}/history?path=${encodeURIComponent(full)}`));
    } catch (error) {
      return mine === picked && failed(side, error);
    }
    if (closed || mine !== picked) return;
    const backup = job.kind === "backup";
    const result = h("p", { role: "status", hidden: true });
    const tell = (text, look = "backup") => { result.textContent = text; result.className = `note break ${look}`; result.hidden = false; };
    const item = (version) => {
      const query = new URLSearchParams({ path: full, ...(version.id === null ? {} : { version: version.id }) });
      return h("li", { class: version.kind }, h("strong", {}, upper(when(version.saved_at))),
        h("p", { class: "soft small" }, `${LABELS[version.kind]}, ${size(version.size)}`),
        h("div", { class: "actions" },
          h("a", { class: "button", href: `/api/jobs/${job.id}/download?${query}`, download: name,
            onclick: () => tell(`Die Datei wird ${from()} geholt, danach beginnt der Download. Bei großen Dateien dauert das.`) }, "Herunterladen"),
          backup && action("Wiederherstellen", async () => {
            tell(`Wird ${from()} geholt …`);
            const answer = await api("POST", `/api/jobs/${job.id}/restore`, { path: full, version: version.id });
            tell(`Liegt jetzt auf dem NAS: ${job.local_path}/${answer.path}`);
          }, (text) => tell(text, "error"))));
    };
    side.replaceChildren(h("h2", { class: "break" }, name), result, h("ol", { class: "timeline" }, versions.map(item)),
      ...(backup ? versions.length < 2 && versions[0]?.kind === "current" ? [h("p", { class: "soft small" },
        "Noch keine älteren Versionen. Sie entstehen, sobald sich eine Datei ändert.")] : [h("p", { class: "soft small" },
        "Wiederherstellen überschreibt nichts: Ist der Name belegt, kommt die alte Fassung daneben.")]
        : [h("p", { class: "soft small" }, "Der Sync behält keine alten Versionen.")]));
    side.scrollIntoView({ block: "nearest" });
  };

  const showTrash = async (message) => {
    const { files, total } = await api("GET", `/api/jobs/${job.id}/trash`);
    if (closed) return;
    const problem = h("p", { class: "note error break", role: "alert", hidden: true });
    const show = (text) => { problem.textContent = text; problem.hidden = false; };
    // 2026-12-23_03-00-00 ist Ortszeit des NAS
    const moment = (stamp) => when(`${stamp.slice(0, 10)}T${stamp.slice(11).replaceAll("-", ":")}`);
    list.replaceChildren(h("p", { class: "soft" }, `Hierhin verschiebt der Sync, was in der Cloud gelöscht wurde. ${job.trash_days
      ? `Nach ${count(job.trash_days, "Tag", "Tagen")} räumt er es weg.` : "Er räumt es nicht weg."} Das änderst du beim Job unter „Bearbeiten“.`),
      ...(message ? [h("p", { class: "note sync break", role: "status" }, message)] : []), problem,
      files.length ? h("ul", { class: "rows" }, files.map((file) => h("li", { class: "spread entry" },
        h("span", { class: "break name" }, file.relpath, h("span", { class: "soft small line" }, `Gelöscht ${moment(file.stamp)}, ${size(file.size)}`)),
        action("Zurücklegen", async () => {
          const answer = await api("POST", `/api/jobs/${job.id}/put-back`, { stamp: file.stamp, path: file.relpath });
          await showTrash(`Liegt wieder auf dem NAS: ${job.local_path}/${answer.path}. Der nächste Sync lädt die Datei auch in die Cloud.`);
        }, show)))) : h("p", {}, "Der Papierkorb ist leer."),
      ...(total > files.length ? [h("p", { class: "soft small" }, `Gezeigt sind die neuesten ${files.length} von ${total.toLocaleString("de-DE")} Dateien.`)] : []));
  };

  return {
    update(status) {
      if (job) return;
      const jobs = status.jobs.filter((j) => j.kind !== "photos");
      if (!jobs.length && status.jobs.length) {
        chooser.hidden = true;
        list.replaceChildren(h("p", {}, "Geladene Fotos liegen als normale Dateien in ihrem Ordner auf dem NAS. Hier erscheinen nur Backups und Syncs."));
        return;
      }
      if (!jobs.length) {
        chooser.hidden = true;
        list.replaceChildren(h("p", {}, "Leg zuerst einen ", h("a", { href: "#/jobs" }, "Job"), " an. Danach siehst du hier seine Dateien."));
        return;
      }
      job = jobs.find((j) => j.id === wanted) ?? jobs[0];
      if (job.id !== wanted) path = "";
      options(chooser, jobs.map((j) => [j.id, j.name]), job.id);
      showCrumbs();
      (inTrash && job.kind === "sync" ? showTrash() : showFolder()).catch((error) => failed(list, error));
    },
    close() { closed = true; },
  };
}
