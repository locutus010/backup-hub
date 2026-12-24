// Verlauf aller Läufe mit Log.
import { action, api, h, options, outcome, upper, when } from "./ui.js";

function logBox(run) {
  const box = h("pre", { tabindex: "0", "aria-label": `Log von ${run.job_name}` });
  let offset = 0;
  let timer = null;
  let closed = false;
  const load = async () => {
    try {
      const answer = await api("GET", `/api/runs/${run.id}/log?offset=${offset}`);
      if (closed) return;
      const following = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      if (answer.text) box.append(answer.text);
      if (following) box.scrollTop = box.scrollHeight;
      const more = answer.next > offset;
      offset = answer.next;
      if (more || answer.running) timer = setTimeout(load, more ? 0 : 1500);
      else if (!offset) box.textContent = "Kein Log mehr vorhanden. Logs werden nach 30 Tagen gelöscht.";
    } catch (error) {
      if (!closed) box.textContent = error.message;
    }
  };
  load();
  return { box, close: () => { closed = true; clearTimeout(timer); } };
}

export function runsView(main, { rest }) {
  const list = h("ul", { class: "rows" });
  const more = h("div", { class: "actions" });
  const problem = h("p", { class: "note error", role: "alert", hidden: true });
  const filter = h("select", { "aria-label": "Job" });
  const open = new Map();
  let last = null;
  let known = "";
  const [wantedJob, wantedRun] = (rest ?? "").split("/");

  const row = (run) => {
    const [text, tone] = outcome(run);
    const item = h("li");
    const button = h("button", { class: "run", "aria-expanded": "false" },
      h("strong", { class: "break" }, run.job_name), h("span", { class: `break ${tone}` }, text),
      h("span", { class: "soft small" }, upper(when(run.started_at))));
    const toggle = () => {
      if (open.has(run.id)) {
        open.get(run.id).close();
        open.get(run.id).box.remove();
        open.delete(run.id);
      } else {
        const log = logBox(run);
        open.set(run.id, log);
        item.append(log.box);
      }
      button.setAttribute("aria-expanded", String(open.has(run.id)));
    };
    button.addEventListener("click", toggle);
    item.append(button);
    if (String(run.id) === wantedRun) toggle();
    return item;
  };

  const load = async (append) => {
    const query = new URLSearchParams();
    if (filter.value) query.set("job", filter.value);
    if (append && last) query.set("before", last);
    const { runs } = await api("GET", `/api/runs?${query}`);
    if (!append) {
      for (const log of open.values()) log.close();
      open.clear();
      list.replaceChildren();
    }
    list.append(...runs.map(row));
    last = runs.at(-1)?.id;
    if (!append && !runs.length) list.append(h("li", { class: "soft" }, "Noch keine Läufe."));
    more.replaceChildren(...(runs.length === 50 ? [action("Ältere anzeigen", () => load(true), show)] : []));
  };
  const show = (text) => { problem.textContent = text; problem.hidden = false; };
  const reload = () => load(false).then(() => { problem.hidden = true; }, (error) => show(error.message));

  filter.addEventListener("change", reload);
  main.replaceChildren(h("div", { class: "spread lead" }, h("h1", {}, "Läufe"), h("div", {}, filter)),
    problem, h("div", { class: "panel" }, list), h("p", {}), more);

  return {
    update(status) {
      const jobs = status.jobs.map((job) => [job.id, job.name]);
      if (!filter.options.length) options(filter, [["", "Alle Jobs"], ...jobs], jobs.some(([id]) => id === wantedJob) ? wantedJob : "");
      // Neu laden, wenn ein Lauf dazukam oder endete, aber nie ein gerade gelesenes Log zuklappen.
      const now = JSON.stringify(status.jobs.map((job) => [job.id, job.last_run?.id, job.state === "running"]));
      if (now !== known && !open.size) reload();
      known = now;
    },
    close() {
      for (const log of open.values()) log.close();
    },
  };
}
