// Anbieter, Passwort, Abmelden.
import { cloudPanel } from "./cloud.js";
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
  const panels = new Map();
  const slot = h("div", { class: "stack" });
  const old = h("input", { type: "password", autocomplete: "current-password", required: true });
  const fresh = h("input", { type: "password", autocomplete: "new-password", minlength: "10", required: true });
  const again = h("input", { type: "password", autocomplete: "new-password", required: true });

  main.replaceChildren(h("h1", { class: "lead" }, "Einstellungen"), h("div", { class: "stack" },
    slot,
    h("p", { class: "note warn" }, "Die Anmeldungen liegen unverschlüsselt im Config-Ordner des Containers. "
      + "Wer diesen Ordner lesen kann, kommt an alles in deiner Cloud. Gib ihn nicht als Netzwerkfreigabe frei."),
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

  return {
    update({ clouds }) {
      for (const [id, cloud] of Object.entries(clouds)) {
        if (!panels.has(id)) {
          panels.set(id, cloudPanel(id, cloud.label, refresh));
          slot.append(panels.get(id).el);
        }
        panels.get(id).update(cloud);
      }
    },
    close: () => panels.forEach((panel) => panel.close()),
  };
}
