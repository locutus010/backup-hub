// Proton-Verbindung, Ordner, Passwort.
import { connectBox } from "./connect.js";
import { api, field, h, Problem } from "./ui.js";

function section(title, intro, fields, label, send) {
  const result = h("p", { role: "status", hidden: true });
  const button = h("button", {}, label);
  const form = h("form", { class: "panel" }, h("h2", {}, title), h("p", { class: "soft" }, intro),
    h("div", { class: "fields" }, fields), result, h("p", {}), button);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    try {
      result.textContent = await send(form);
      result.className = "note backup";
    } catch (error) {
      result.textContent = error.message;
      result.className = "note error";
    }
    result.hidden = false;
    button.disabled = false;
  });
  return form;
}

export function settingsView(main, { refresh }) {
  const state = h("p", { class: "soft" }, "Wird geprüft …");
  const slot = h("div");
  let connect = null;
  let shown = null;

  const root = h("input", { required: true, spellcheck: "false" });
  const archive = h("input", { required: true, spellcheck: "false" });
  const old = h("input", { type: "password", autocomplete: "current-password", required: true });
  const fresh = h("input", { type: "password", autocomplete: "new-password", minlength: "10", required: true });
  const again = h("input", { type: "password", autocomplete: "new-password", required: true });

  main.replaceChildren(h("h1", { class: "lead" }, "Einstellungen"), h("div", { class: "stack" },
    h("section", { class: "panel" }, h("h2", {}, "Proton Drive"), state, h("p", {}), slot,
      h("p", { class: "note warn" }, "Die Anmeldung liegt unverschlüsselt im Config-Ordner des Containers. "
        + "Wer diesen Ordner lesen kann, kommt an dein ganzes Drive. Gib ihn nicht als Netzwerkfreigabe frei.")),
    section("Ordner für Backups", "Hier legen Backup-Jobs ihre Dateien und die alten Versionen in Proton Drive ab.",
      [field("Backups", root, "Änderst du das, beginnen alle Backups am neuen Ort von vorn."), field("Alte Versionen", archive)],
      "Ordner speichern", async () => {
        const answer = await api("PUT", "/api/settings", { remote_root: root.value.trim(), archive_root: archive.value.trim() });
        root.value = answer.remote_root;
        archive.value = answer.archive_root;
        return "Ordner gespeichert.";
      }),
    section("Passwort", "Nach dem Ändern müssen sich alle anderen Browser neu anmelden.",
      [field("Bisheriges Passwort", old), field("Neues Passwort", fresh, "Mindestens 10 Zeichen."), field("Neues Passwort wiederholen", again)],
      "Passwort ändern", async (form) => {
        if (fresh.value !== again.value) throw new Problem(400, "Die neuen Passwörter stimmen nicht überein.");
        await api("POST", "/api/password", { old: old.value, new: fresh.value });
        form.reset();
        return "Passwort geändert.";
      }),
    h("div", {}, h("button", { type: "button", onclick: async () => {
      await api("POST", "/api/logout").catch(() => {});
      window.dispatchEvent(new Event("signed-out"));
    } }, "Abmelden"))));

  api("GET", "/api/settings").then((answer) => {
    root.value = answer.remote_root;
    archive.value = answer.archive_root;
  }, () => {});

  return {
    update({ proton }) {
      state.textContent = proton.connected ? "Verbunden." : proton.message || "Wird geprüft …";
      if (shown === proton.connected || proton.connected === null) return;
      shown = proton.connected;
      connect?.close();
      connect = connectBox(shown ? "Neu verbinden" : "Mit Proton verbinden", () => { shown = undefined; refresh(); }, shown ? "" : "main");
      slot.replaceChildren(connect.el);
    },
    close: () => connect?.close(),
  };
}
