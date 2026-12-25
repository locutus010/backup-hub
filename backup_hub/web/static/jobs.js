// Übersicht: Zustand in einem Satz, je Job eine Strecke vom NAS zur Cloud.
import { setupBox } from "./cloud.js";
import { jobForm } from "./form.js";
import { action, api, cloudPath, count, h, icon, outcome, upper, when } from "./ui.js";

const names = (jobs) => new Intl.ListFormat("de-DE").format(jobs.map((job) => job.name));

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
  const next = jobs.filter((job) => job.next_at).sort((a, b) => a.next_at.localeCompare(b.next_at))[0];
  const never = jobs.filter((job) => !job.last_run);
  return [never.length === jobs.length ? "Alles bereit für den ersten Lauf." : "Alles in Ordnung.",
    next ? `Als Nächstes: ${next.name}, ${when(next.next_at)}.` : "Kein Job läuft von selbst, starte sie bei Bedarf."];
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
  const boxes = new Map();  // Anbieter, die gerade nicht verbunden sind
  let alerts = "";
  const lists = new Map();  // geladene Löschlisten je Lauf
  const problems = new Map();  // Fehlermeldung je Job

  const title = h("h1", {});
  const subtitle = h("p", { class: "soft" });
  const add = h("button", { type: "button", class: "main", hidden: true, onclick: () => edit("neu") }, "Job anlegen");
  const alert = h("div");
  const formSlot = h("div");
  const list = h("ul", { class: "jobs" });
  main.replaceChildren(h("div", { class: "spread lead" }, h("div", { "aria-live": "polite" }, title, subtitle), add), alert, formSlot, list);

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
    const form = jobForm(job, settings, status.clouds, () => {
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
    return h("div", { class: "note warn" },
      h("p", {}, `Angehalten: ${count(n, "Datei würde", "Dateien würden")} gelöscht, ungewöhnlich viele. Bisher ist nichts passiert.`),
      deletions
        ? [grouped(deletions, deletions.length),
          h("p", { class: "small" }, `Gelöschtes liegt 30 Tage im NAS-Papierkorb oder im Papierkorb von ${status.clouds[job.cloud].label}. `
            + "Willst du die Dateien behalten, leg sie dort wieder an, wo sie fehlen, und versuch es erneut."), h("p", {}),
          h("div", { class: "actions" }, send(job, `${count(n, "Datei", "Dateien")} löschen`, "run", { approved_run: job.blocked_run }, { class: "danger" }),
            send(job, "Erneut versuchen", "run", {}, { "data-key": `${job.id}-nochmal` }))]
        : [h("p", {}), action("Liste ansehen", async () => {
          lists.set(job.blocked_run, (await api("GET", `/api/runs/${job.blocked_run}`)).deletions);
          redraw();
        }, (text) => { problems.set(job.id, text); redraw(); }, { "data-key": `${job.id}-liste` })]);
  };

  const card = (job) => {
    const backup = job.kind === "backup";
    const provider = settings?.clouds[job.cloud];
    const cloud = !provider ? job.remote_path : cloudPath(provider, backup ? `${provider.remote_root}/${job.remote_path}` : job.remote_path);
    const idle = job.state === "idle";
    const label = backup ? ["Backup", icon("right")] : [icon("left"), "Sync", icon("right")];
    const [text] = job.last_run ? outcome(job.last_run) : [""];
    const { progress, check } = job;
    let state;
    if (idle) {
      state = h("p", { class: "soft" }, job.last_run && !job.problem
        ? `${upper(when(job.last_run.finished_at ?? job.last_run.started_at))}: ${text}` : !job.last_run && !job.problem ? "Noch nie gelaufen" : "");
    } else if (job.state === "queued") {
      state = h("p", { class: "soft" }, "Wartet, bis der laufende Job fertig ist");
    } else {
      const busy = Boolean(progress?.total);
      let words = job.state === "checking" ? "Vergleicht NAS und Cloud, ohne etwas zu ändern …" : "Vergleicht NAS und Cloud …";
      if (job.state === "stopping") words = "Wird angehalten, sobald der aktuelle Schritt fertig ist …";
      else if (busy) words = `${progress.done.toLocaleString("de-DE")} von ${count(progress.total, "Datei", "Dateien")} erledigt`;
      else if (progress?.current) words = progress.current; // die Cloud ist gerade nicht erreichbar
      state = h("div", {}, h("progress", { class: job.kind, max: busy ? progress.total : undefined, value: busy ? progress.done : undefined, "aria-label": `Fortschritt ${job.name}` }),
        h("p", {}, words), busy && progress.current && h("span", { class: "busy-file soft small" }, progress.current));
    }
    return h("li", { class: "panel", "data-job": job.id },
      h("div", { class: "spread" }, h("h2", { class: "break" }, job.name), h("span", { class: "soft" }, job.paused ? "Pausiert" : job.schedule_text)),
      h("div", { class: "route" }, h("span", { class: "break" }, job.local_path), h("span", { class: `wire ${job.kind}` }, h("span", {}, label)), h("span", { class: "break" }, cloud, h("span", { class: "soft small line" }, status.clouds[job.cloud].label))),
      job.blocked_run && idle ? decision(job) : null,
      job.problem && !job.blocked_run && idle && h("div", { class: "note error" }, h("p", { class: "break" }, job.problem),
        job.last_run && h("p", { class: "small" }, h("a", { href: `#/laeufe/${job.id}/${job.last_run.id}` }, "Log ansehen"))),
      problems.has(job.id) && h("p", { class: "note error", role: "alert" }, problems.get(job.id)),
      check && idle && !job.blocked_run && h("div", { class: `note ${check.status === "ok" ? job.kind : "error"}` },
        h("p", {}, check.status !== "ok" ? check.message : check.total
          ? `Geprüft ${when(check.at)}: ${count(check.total, "Datei wäre", "Dateien wären")} zu bearbeiten. Geändert wurde nichts.`
          : `Geprüft ${when(check.at)}: Alles aktuell, nichts zu tun.`), grouped(check.planned, check.total)),
      h("div", { class: "spread card-foot" }, state,
        h("div", { class: "actions" }, idle
          ? [h("button", { type: "button", class: "plain", "data-key": `${job.id}-edit`, onclick: () => edit(job.id) }, "Bearbeiten"),
            !job.blocked_run && send(job, "Prüfen", "check"), !job.blocked_run && send(job, "Jetzt starten", "run")]
          : job.state === "stopping" ? null : send(job, job.state === "queued" ? "Nicht starten" : "Anhalten", "cancel"))));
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
    warn(now);
    if (editing && editing !== "neu") return;  // ein offenes Formular nie unter den Fingern austauschen
    const text = JSON.stringify([now.jobs, settings, [...problems], [...lists.keys()]]);
    if (text === known) return;
    known = text;
    const focus = document.activeElement?.dataset?.key;
    // Was auf dich wartet, steht oben.
    const rank = (job) => (job.blocked_run ? 0 : job.problem ? 1 : 2);
    list.replaceChildren(...now.jobs.toSorted((a, b) => rank(a) - rank(b)).map(card));
    if (focus) list.querySelector(`[data-key="${CSS.escape(focus)}"]`)?.focus();
  };

  loadSettings().then((answer) => { settings = answer; redraw(); }, () => {});
  return { update, close: () => boxes.forEach((box) => box.close()) };
}
