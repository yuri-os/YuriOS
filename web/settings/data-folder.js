/* The running installation, which can live apart from the program (SPEC §45.2).
 * Only a direct local browser receives these paths. */
import { api, button, el, section, status } from "./ui.js";

export function dataFolderSection({ root, data }, request = api) {
  const note = status();
  note.node.setAttribute("role", "status");
  const open = button("Open data folder", async () => {
    open.disabled = true;
    note.say("Opening the folder…");
    try {
      await request("/api/house/open-data-folder", { method: "POST", body: {} });
      note.say("If no window appears, copy the folder path into your file manager.");
    } catch (error) {
      note.say(error.message, "error");
    } finally {
      open.disabled = false;
    }
  });
  const panel = section("Your data", [
    el("p", { className: "sec-text" }, "YuriOS keeps your settings in ",
      el("code", { textContent: root }), ". This folder can contain private keys. Keep it private."),
    el("p", { className: "sec-text" }, "Your characters and conversations are in ",
      el("code", { textContent: data }), ". To save a copy of a companion, choose Backups on the switchboard."),
    el("div", { className: "row-actions" }, open), note.node,
  ]);
  panel.classList.add("sec-prose");
  return panel;
}
