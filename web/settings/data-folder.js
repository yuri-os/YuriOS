/* The running installation, which can live apart from the program (SPEC §45.2).
 * Only a direct local browser receives these paths. */
import { api, button, el, section, status } from "./ui.js";
import { bytes } from "./checkpoint-list.js";

const categories = [
  ["models", "Model files"],
  ["conversations", "Conversation logs"],
  ["media", "Photos and uploads"],
  ["backups", "Backups and snapshots"],
];

export function dataFolderSection({ root, data }, request = api) {
  const note = status();
  note.node.setAttribute("role", "status");
  const result = el("div");
  const storage = status();
  storage.node.setAttribute("role", "status");
  const measure = button("Check storage", async () => {
    measure.disabled = true;
    storage.say("Checking file sizes…");
    try {
      const report = await request("/api/house/storage");
      result.replaceChildren(el("dl", { className: "storage-sizes" },
        ...categories.flatMap(([key, label]) => [
          el("dt", { textContent: label }), el("dd", { textContent: bytes(report.bytes[key]) }),
        ])),
      el("p", { className: "sec-text", textContent: "These estimates include archived companions, "
        + "partial downloads and model files shared with other apps. They exclude linked files, "
        + "other app data and backups you saved elsewhere." }));
      storage.say(report.partial ? "Some files were unreadable. These sizes are incomplete."
        : "Storage checked.", report.partial ? "warn" : "ok");
      measure.textContent = "Check again";
    } catch (error) {
      result.replaceChildren();
      storage.say(`Couldn’t check storage. ${error.message}`, "error");
    } finally {
      measure.disabled = false;
    }
  });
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
    el("div", { className: "row-actions" }, open, measure), note.node, storage.node, result,
  ]);
  panel.classList.add("sec-prose");
  return panel;
}
