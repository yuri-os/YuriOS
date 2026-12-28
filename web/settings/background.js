/* Only the local, supervised house can be quit here (SPEC §11.3.1). */
import { api, confirmButton, el, section, status } from "./ui.js";

export function backgroundSection(house, dirtyCount, onQuit, request = api) {
  const note = status();
  note.node.setAttribute("role", "status");
  const local = Boolean(house.folders);
  const quit = confirmButton("Quit YuriOS", "Quit for everyone?", async () => {
    if (dirtyCount()) {
      note.say("Save or discard your changes before quitting.", "warn");
      return;
    }
    quit.disabled = true;
    note.say("Asking YuriOS to quit…");
    try {
      await request("/api/house/quit", { method: "POST", body: { boot_id: house.boot_id } });
      onQuit();
    } catch (error) {
      note.say(`Couldn’t confirm that YuriOS is quitting. ${error.message}`, "error");
      quit.disabled = false;
    }
  });

  const panel = section(house.restartable ? "Running in the background" : "Running YuriOS", [
    el("p", { className: "sec-text" }, "Closing this tab keeps YuriOS running. ",
      !local ? "To quit, use the computer running YuriOS."
        : house.restartable ? "Quitting stops all companions, conversations in progress and downloads "
          + "on this computer. An unfinished chat model download will start over. "
          + "Other devices will disconnect. Saved conversations stay here."
          : house.why_not),
    local && house.restartable ? el("div", { className: "row-actions" }, quit) : null,
    note.node,
  ]);
  panel.classList.add("sec-prose");
  return panel;
}
