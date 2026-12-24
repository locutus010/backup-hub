// Proton verbinden: Link anfordern, anzeigen, auf das Ergebnis warten.
import { action, api, h } from "./ui.js";

export function connectBox(label, done, style = "main") {
  const box = h("div", { "aria-live": "polite" });
  let timer = null;
  let closed = false;

  const show = (text) => idle(text);
  const idle = (problem) => box.replaceChildren(
    ...(problem ? [h("p", { class: "note error" }, problem), h("p", {})] : []),
    h("div", { class: "actions" }, action(label, async () => {
      await api("POST", "/api/proton/login");
      await poll();
    }, show, { class: style })));

  const waiting = (url) => {
    if (box.querySelector("a")?.href === url) return;
    box.replaceChildren(
      h("p", {}, url ? "Öffne den Link und melde dich bei Proton an. Das geht auch auf einem anderen Gerät." : "Der Link wird geholt …"),
      h("p", {}),
      h("div", { class: "actions" },
        url && h("a", { class: "button main", href: url, target: "_blank", rel: "noopener noreferrer" }, "Bei Proton anmelden"),
        url && navigator.clipboard && action("Link kopieren", () => navigator.clipboard.writeText(url), show),
        action("Abbrechen", async () => {
          clearTimeout(timer);
          await api("POST", "/api/proton/cancel");
          idle();
        }, show, { class: "plain" })),
      h("p", { class: "soft small" }, (url ? "Diese Seite merkt von selbst, wenn du fertig bist. " : "")
        + "Backup Hub ist kein offizielles Programm von Proton und wird von Proton nicht unterstützt."));
  };

  const poll = async () => {
    clearTimeout(timer);
    let state;
    try {
      state = (await api("GET", "/api/proton")).login;
    } catch {
      state = null;
    }
    if (closed) return;
    if (state?.state === "connected") return done();
    if (state?.state === "failed") return idle(state.message);
    if (state?.state === "idle") return idle();
    if (state) waiting(state.url);
    timer = setTimeout(poll, 1500);
  };

  idle();
  // Läuft schon eine Anmeldung, etwa nach dem Neuladen der Seite, dort weitermachen.
  api("GET", "/api/proton").then(({ login }) => { if (!closed && login.state === "waiting") poll(); }, () => {});
  return { el: box, close: () => { closed = true; clearTimeout(timer); } };
}
