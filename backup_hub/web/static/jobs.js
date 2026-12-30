// Übersicht: Zustand in einem Satz, je Job eine Zeile mit den letzten Tagen, dem letzten und dem nächsten Lauf.
import { setupBox } from "./cloud.js";
import { jobForm } from "./form.js";
import { drag } from "./sort.js";
import { action, api, cloudPath, count, h, icon, nasFolders, onDisk, outcome, target, upper, when } from "./ui.js";

const names = (jobs) => new Intl.ListFormat("de-DE").format(jobs.map((job) => job.name));

// Startet dieser Job, sobald seine Platte angeschlossen wird?
const waits = (job) => job.waiting || (!job.present && !job.paused && job.schedule === "connect");

function nextRun(job) {
  if (job.paused) return ["Pausiert"];
  if (waits(job)) return ["Wartet auf die Platte", "Startet beim Anschließen"];
  if (job.schedule === "connect") return ["Beim nächsten Anschließen"];
  return job.next_at ? [upper(when(job.next_at)), job.schedule_text.split(" um ")[0]] : ["Nur von Hand"];
}

function headline(status) {
  const { jobs, clouds } = status;
  if (status.config_error) return ["Die Konfiguration ist nicht lesbar.", "Bis das behoben ist, läuft kein Job."];
  if (!jobs.length) return ["Noch ist nichts eingerichtet.", "Leg fest, welcher NAS-Ordner gesichert oder abgeglichen werden soll."];
  const cut = Object.keys(clouds).filter((id) => clouds[id].connected === false && jobs.some((job) => job.cloud === id));
  if (cut.length) return [cut.length > 1 ? "Deine Clouds sind nicht verbunden." : `${clouds[cut[0]].label} ist nicht verbunden.`,
    `Bis dahin können diese Jobs nicht laufen: ${names(jobs.filter((job) => cut.includes(job.cloud)))}.`];
  const blocked = jobs.filter((job) => job.blocked_run);
  const broken = jobs.filter((job) => job.problem && !job.blocked_run);
  const active = jobs.filter((job) => job.state === "running");
  if (blocked.length) return [`${names(blocked)} ${blocked.length > 1 ? "warten" : "wartet"} auf deine Entscheidung.`,
    broken.length ? `Probleme gab es bei ${names(broken)}.` : "Alles andere läuft weiter."];
  if (broken.length) return [`Bei ${names(broken)} gab es ein Problem.`, "Was los ist, steht unten beim Job."];
  if (active.length) return [`${names(active)} ${active.length > 1 ? "laufen" : "läuft"} gerade.`, "Du kannst die Seite schließen, es geht im Hintergrund weiter."];
  const waiting = jobs.filter(waits);
  const next = jobs.filter((job) => job.next_at && !job.waiting).sort((a, b) => a.next_at.localeCompare(b.next_at))[0];
  const never = jobs.filter((job) => !job.last_run);
  return [never.length === jobs.length ? "Alles bereit für den ersten Lauf." : "Alles in Ordnung.",
    [next && `Als Nächstes: ${next.name}, ${when(next.next_at)}.`,
      waiting.length > 0 && `${names(waiting)} ${waiting.length > 1 ? "starten, sobald ihre Platte" : "startet, sobald die Platte"} angeschlossen ist.`]
      .filter(Boolean).join(" ") || "Kein Job läuft von selbst, starte sie bei Bedarf."];
}

function grouped(planned, total) {
  const groups = Map.groupBy ? Map.groupBy(planned, ([what]) => what) : planned.reduce((map, item) =>
    map.set(item[0], [...(map.get(item[0]) ?? []), item]), new Map());
  return [...[...groups].map(([what, items]) => h("details", { open: planned.length <= 12 },
    h("summary", {}, `${upper(what)}: ${count(items.length, "Datei", "Dateien")}`),
    h("ul", {}, items.map(([, path]) => h("li", { class: "break" }, path))))),
  total > planned.length && h("p", { class: "small" }, `Gezeigt sind die ersten ${planned.length} von ${total.toLocaleString("de-DE")} Dateien.`)];
}

// NAS-Bereich und je Anbieter die Ordner für Backups.
const loadSettings = async () => {
  const [settings, clouds] = await Promise.all([api("GET", "/api/settings"), api("GET", "/api/clouds")]);
  return { ...settings, clouds };
};

export function jobsView(main, { refresh }) {
  let settings = null;
  let known = "";
  let editing = null;  // "neu" oder Kennung des Jobs
  let sorting = false;  // von der Bewegung einer Zeile bis zur gespeicherten Reihenfolge
  const boxes = new Map();  // Anbieter, die gerade nicht verbunden sind
  let alerts = "";
  const lists = new Map();  // geladene Löschlisten je Lauf
  const problems = new Map();  // Fehlermeldung je Job

  const title = h("h1", {});
  const subtitle = h("p", { class: "soft" });
  const add = h("button", { type: "button", class: "main", hidden: true, onclick: () => edit("neu") }, icon("add"), "Job anlegen");
  const alert = h("div");
  const formSlot = h("div", { class: "new-job" });
  const said = h("p", { class: "sr", role: "status" });
  const list = h("ul", { class: "jobs" });
  const table = h("div", { class: "table" }, h("div", { class: "job labels", "aria-hidden": "true" }, h("span", {}, "Job"), h("span", {}, "Letzte 14 Tage"),
    h("span", {}, "Letzter Lauf"), h("span", {}, "Nächster Lauf"), h("span")), list);
  main.replaceChildren(h("div", { class: "spread lead" }, h("div", { "aria-live": "polite" }, title, subtitle), add), alert, formSlot, table, said);

  let status = null;
  const redraw = () => { known = ""; if (status) update(status); };

  const edit = async (which) => {
    try {
      settings ??= await loadSettings();
    } catch (error) {
      alert.replaceChildren(h("p", { class: "note error banner", role: "alert" }, error.message));
      return;
    }
    editing = null;  // ein schon offenes Formular schließen
    formSlot.replaceChildren();
    redraw();
    editing = which;
    const job = status.jobs.find((j) => j.id === which) ?? null;
    const form = jobForm(job, settings, status, () => {
      editing = null;
      formSlot.replaceChildren();
      redraw();
      refresh();
      add.focus();
    });
    add.hidden = which === "neu";
    if (job) list.querySelector(`[data-job="${CSS.escape(job.id)}"]`).replaceChildren(form);
    else formSlot.replaceChildren(form);
    form.querySelector("input").focus();
    form.scrollIntoView({ block: "nearest" });
  };

  const send = (job, label, path, body, attrs) => action(label, async () => {
    problems.delete(job.id);
    await api("POST", `/api/jobs/${job.id}/${path}`, body);
    await refresh();
  }, (text) => { problems.set(job.id, text); redraw(); }, { "data-key": `${job.id}-${path}`, ...attrs });

  const decision = (job) => {
    const deletions = lists.get(job.blocked_run);
    const n = job.last_run.deletions;
    return h("div", { class: `note warn${deletions ? "" : " spread"}` },
      h("p", { class: "break" }, `Angehalten: ${count(n, "Datei würde", "Dateien würden")} gelöscht, ungewöhnlich viele. Bisher ist nichts passiert.`),
      deletions
        ? [grouped(deletions, deletions.length),
          h("p", { class: "small" }, `Gelöschtes liegt ${job.trash_days ? count(job.trash_days, "Tag", "Tage") : "unbegrenzt"} im NAS-Papierkorb oder im Papierkorb von ${target(job, status.clouds)}. `
            + "Willst du die Dateien behalten, leg sie dort wieder an, wo sie fehlen, und versuch es erneut."), h("p", {}),
          h("div", { class: "actions" }, send(job, `${count(n, "Datei", "Dateien")} löschen`, "run", { approved_run: job.blocked_run }, { class: "danger" }),
            send(job, "Erneut versuchen", "run", {}, { "data-key": `${job.id}-nochmal` }))]
        : [action("Liste ansehen", async () => {
          lists.set(job.blocked_run, (await api("GET", `/api/runs/${job.blocked_run}`)).deletions);
          redraw();
        }, (text) => { problems.set(job.id, text); redraw(); }, { "data-key": `${job.id}-liste` })]);
  };

  const reorder = async (ids, moved) => {
    sorting = true;
    alert.querySelector(".unsorted")?.remove();
    try {
      await api("PUT", "/api/order", { jobs: ids });
      const place = (job) => (ids.includes(job.id) ? ids.indexOf(job.id) : ids.length);
      status = { ...status, jobs: status.jobs.toSorted((a, b) => place(a) - place(b)) };
      said.textContent = `${moved.name} steht jetzt an Stelle ${place(moved) + 1} von ${status.jobs.length}.`;
    } catch (error) {
      alert.append(h("p", { class: "note error banner unsorted", role: "alert" }, `Die Reihenfolge wurde nicht gespeichert: ${error.message}`));
    }
    sorting = false;
    redraw();  // nach einem Fehler steht damit wieder die alte da
    refresh();
  };

  const step = (job, by) => {
    if (sorting) return;
    const ids = status.jobs.map((j) => j.id);
    const at = ids.indexOf(job.id);
    ids.splice(at + by, 0, ...ids.splice(at, 1));
    reorder(ids, job);
  };

  // Der Griff ist für Maus und Finger, mit der Tastatur geht dasselbe über das Menü.
  const grip = (job) => h("span", { class: "grip", "aria-hidden": "true", title: "Ziehen, um die Reihenfolge zu ändern", onpointerdown: (event) => {
    if (sorting || event.button || !event.isPrimary) return;
    sorting = true;
    drag(event, event.currentTarget.closest("li"), (moved) => {
      if (moved) reorder([...list.children].map((row) => row.dataset.job), job);
      else sorting = false;
    });
  } }, icon("grip"));

  // Alles, was man selten braucht. Solange es offen ist, wird die Liste nicht neu gezeichnet.
  const menu = (job, idle) => {
    const id = `menue-${job.id}`;
    const box = h("div", { id, popover: "auto", class: "menu" },
      idle && job.present && !job.blocked_run && send(job, "Nur prüfen", "check"),
      idle && h("button", { type: "button", "data-key": `${job.id}-edit`, onclick: () => edit(job.id) }, "Bearbeiten"),
      job.kind !== "photos" && h("a", { class: "button", href: `#/dateien/${job.id}` }, "Dateien ansehen"),
      h("a", { class: "button", href: `#/laeufe/${job.id}` }, "Verlauf ansehen"),
      job !== status.jobs[0] && h("button", { type: "button", "data-key": `${job.id}-hoch`, onclick: () => step(job, -1) }, "Nach oben"),
      job !== status.jobs.at(-1) && h("button", { type: "button", "data-key": `${job.id}-runter`, onclick: () => step(job, 1) }, "Nach unten"));
    const button = h("button", { type: "button", class: "icon", popovertarget: id, "aria-label": `Mehr zu ${job.name}`, "data-key": `${job.id}-mehr` }, icon("more"));
    box.addEventListener("toggle", (event) => {
      if (event.newState !== "open") {
        if (box.isConnected) redraw();
        return;
      }
      const at = button.getBoundingClientRect();
      const below = at.bottom + box.offsetHeight + 12 < innerHeight;
      box.style.top = `${below ? at.bottom + 4 : at.top - box.offsetHeight - 4}px`;
      box.style.left = `${Math.max(8, at.right - box.offsetWidth)}px`;
    });
    box.addEventListener("click", () => box.hidePopover());
    return [button, box];
  };

  // Höhe und Farbe zeigen, wie ein Tag endete. Für Vorleseprogramme steht dasselbe im Namen des Links.
  const WORDS = { ok: "ohne Fehler", warn: "mit Hinweisen", failed: "gescheitert", none: "ohne Lauf" };
  const history = (job) => {
    const day = (date) => new Date(`${date}T12:00`).toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "long" });
    const text = Object.entries(WORDS).map(([state, words]) => {
      const days = job.days.filter((d) => d.state === state);
      return days.length && `${days.length} ${words}${state === "failed" ? ` (${days.map((d) => day(d.day)).join("; ")})` : ""}`;
    }).filter(Boolean).join(", ");
    return h("a", { class: "days", href: `#/laeufe/${job.id}`, "aria-label": `Verlauf von ${job.name}, letzte 14 Tage: ${text}` }, job.days.map((d) => h("span", { class: d.state,
      title: `${day(d.day)}: ${WORDS[d.state]}${d.runs > 1 ? `, ${d.runs} Läufe` : ""}${d.files ? `, ${count(d.files, "Datei", "Dateien")}` : ""}` })));
  };

  const card = (job) => {
    const [backup, photos] = [job.kind === "backup", job.kind === "photos"];
    const look = job.kind === "sync" ? "sync" : "backup";  // die Farbe sagt: eine Richtung oder beide
    const provider = settings?.clouds[job.cloud];
    const cloud = onDisk(job) ? `${job.disk_name}/backup-hub/aktuell/${job.remote_path}` : photos ? `Fotos aus ${target(job, status.clouds)}` : !provider ? job.remote_path : cloudPath(provider, backup ? `${provider.remote_root}/${job.remote_path}` : job.remote_path);
    const folders = nasFolders(job).map((folder) => folder.path);
    const idle = job.state === "idle";
    const { progress, check } = job;
    const [text, tone] = job.last_run ? outcome(job.last_run) : ["Noch nie gelaufen", ""];
    const mark = !job.last_run ? "idle" : job.blocked_run || tone === "warn" ? "warn" : tone === "bad" ? "bad" : "ok";
    const now = [];
    const [first, second] = nextRun(job);
    if (idle) {
      now.push(h("div", { class: `last ${mark}` }, icon(mark), h("div", {}, h("span", { class: "sr" }, "Letzter Lauf: "),
        h("span", { class: "break" }, job.blocked_run ? "Wartet auf dich" : tone === "bad" ? "Gescheitert" : text), job.last_run && h("span", { class: "line soft small" }, upper(when(job.last_run.finished_at ?? job.last_run.started_at))))),
      h("div", { class: !job.paused && job.next_at && !waits(job) ? "next due" : "next" }, h("span", { class: "sr" }, "Nächster Lauf: "), first,
        second && h("span", { class: "line soft small" }, second)));
    } else {
      const busy = Boolean(progress?.total);
      let words = { queued: "Wartet, bis der laufende Job fertig ist", checking: "Vergleicht, ohne etwas zu ändern …" }[job.state] ?? `Vergleicht NAS und ${onDisk(job) ? "Platte" : "Cloud"} …`;
      if (job.state === "stopping") words = "Wird angehalten …";
      else if (busy) words = `${progress.done.toLocaleString("de-DE")} von ${count(progress.total, "Datei", "Dateien")}`;
      else if (progress?.current) words = progress.current;
      now.push(h("div", { class: "busy" }, h("div", { class: "spread" }, h("span", {}, words), busy && h("strong", {}, `${Math.floor(100 * progress.done / progress.total)} %`)),
        job.state !== "queued" && h("progress", { class: look, max: busy ? progress.total : undefined, value: busy ? progress.done : undefined, "aria-label": `Fortschritt ${job.name}` }),
        busy && progress.current && h("span", { class: "file-now soft small", title: progress.current }, progress.current)));
    }
    return h("li", { "data-job": job.id, class: job.paused ? "paused" : "" },
      status.jobs.length > 1 && grip(job),
      h("div", { class: "job" },
        h("div", { class: "who" }, h("h2", { class: "break" }, job.name),
          h("p", { class: "path small", title: `${folders.join(", ")} ${photos ? "←" : backup ? "→" : "↔"} ${cloud}` }, h("span", { class: "soft break" }, folders[0]),
            folders.length > 1 && h("span", { class: "soft others" }, h("span", { "aria-hidden": "true" }, `+${folders.length - 1}`),
              h("span", { class: "sr" }, `und ${count(folders.length - 1, "weiterer Ordner", "weitere Ordner")}`)),
            h("span", { class: `way ${look}` }, icon(photos ? "left" : backup ? "right" : "both"),
              h("span", { class: "sr" }, photos ? "Fotos aus" : backup ? "Backup nach" : "Sync mit"), h("span", { class: "soft" }, target(job, status.clouds))))),
        history(job), now,
        h("div", { class: "actions" }, idle
          ? job.present && !job.blocked_run && send(job, [icon("play"), "Starten"], "run", undefined, { "aria-label": `${job.name} jetzt starten` })
          : job.state !== "stopping" && send(job, [icon("stop"), job.state === "queued" ? "Nicht starten" : "Anhalten"], "cancel"), menu(job, idle))),
      job.blocked_run && idle ? decision(job) : null,
      job.problem && !job.blocked_run && idle && h("div", { class: `note ${tone === "warn" ? "warn" : "error"} spread` }, h("p", { class: "break" }, job.problem),
        job.last_run && h("a", { href: `#/laeufe/${job.id}/${job.last_run.id}` }, "Log ansehen")),
      problems.has(job.id) && h("p", { class: "note error", role: "alert" }, problems.get(job.id)),
      check && idle && !job.blocked_run && h("div", { class: `note ${check.status === "ok" ? look : "error"}` },
        h("p", {}, check.status !== "ok" ? check.message : check.total
          ? `Geprüft ${when(check.at)}: ${count(check.total, "Datei wäre", "Dateien wären")} zu bearbeiten. Geändert wurde nichts.`
          : `Geprüft ${when(check.at)}: Alles aktuell, nichts zu tun.`), grouped(check.planned, check.total)));
  };

  // Nur Anbieter, die ein Job benutzt: Von den anderen soll hier nichts stehen.
  const warn = ({ config_error: broken, clouds, jobs }) => {
    const used = Object.entries(clouds).filter(([id]) => jobs.some((job) => job.cloud === id));
    const key = JSON.stringify([broken, used]);
    if (key === alerts) return;
    alerts = key;
    const notes = broken ? [h("p", { class: "note error break banner" }, broken)] : [];
    for (const [id, cloud] of used) {
      if (cloud.connected !== false) {
        boxes.get(id)?.close();
        boxes.delete(id);
        if (cloud.message) notes.push(h("p", { class: "note warn break banner" }, cloud.message));
        continue;
      }
      if (!boxes.has(id)) {
        const box = setupBox(id, false, refresh);
        box.panel = h("section", { class: "panel banner" }, h("h2", {}, `${cloud.label} verbinden`), h("p", {}), box.el);
        boxes.set(id, box);
      }
      notes.push(boxes.get(id).panel);
    }
    const focus = document.activeElement;
    alert.replaceChildren(...notes);
    if (alert.contains(focus)) focus.focus();
  };

  const update = (now) => {
    status = now;
    [title.textContent, subtitle.textContent] = headline(now);
    add.hidden = editing === "neu" || Boolean(now.config_error);
    table.hidden = !now.jobs.length;
    formSlot.firstElementChild?.showDisks(now.disks);
    warn(now);
    if (editing && editing !== "neu") return;  // ein offenes Formular nie unter den Fingern austauschen
    if (sorting || list.querySelector(":popover-open")) return;  // ein offenes Menü oder eine gezogene Zeile auch nicht
    const text = JSON.stringify([now.jobs, settings, [...problems], [...lists.keys()]]);
    if (text === known) return;
    known = text;
    const focus = document.activeElement?.dataset?.key;
    table.classList.toggle("sortable", now.jobs.length > 1);
    list.replaceChildren(...now.jobs.map(card));
    if (focus) {  // den Knopf gibt es im neuen Zustand vielleicht nicht mehr, das Menü des Jobs schon
      const at = (key) => list.querySelector(`[data-key="${CSS.escape(key)}"]`);
      (at(focus) ?? at(`${focus.slice(0, focus.lastIndexOf("-"))}-mehr`))?.focus();
    }
  };

  loadSettings().then((answer) => { settings = answer; redraw(); }, () => {});
  return { update, close: () => boxes.forEach((box) => box.close()) };
}
