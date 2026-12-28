/* The local computer's recorded language model downloads (SPEC §45.2).
 * Send only the server's selection ID. A displayed path is never an input. */
import { api, button, el, section, status } from "./ui.js";
import { bytes } from "./checkpoint-list.js";

export function modelLibrarySection(changed = () => {}, request = api) {
  const note = status();
  note.node.setAttribute("role", "status");
  const list = el("div", { className: "model-library" });
  const refresh = button("Show downloads", () => load());
  const panel = section("Downloaded models", [
    el("p", { className: "sec-text", textContent: "Review local chat and utility models saved by YuriOS. "
      + "Voice, memory and image downloads are separate. Removing a model keeps your conversations." }),
    el("div", { className: "row-actions" }, refresh), note.node, list,
  ]);
  panel.classList.add("sec-prose");

  function row(file, boot, available) {
    const name = file.model.replace(/^gguf\//, "");
    const size = bytes(file.bytes);
    const details = el("div", {},
      el("strong", { textContent: name }),
      el("p", { textContent: `${size} · ${available ? file.source : file.uses.join(", ") || "No current selection"}`,
        title: `${file.bytes.toLocaleString()} bytes` }));
    const actions = el("div", { className: "model-actions" });
    const entry = el("div", { className: "model-entry" }, details, actions);
    const action = button(available ? "Reuse file" : file.refused ? "Discard" : "Remove", () => {
      if (available) {
        change("reuse", { id: file.id, boot_id: boot, model: file.model });
        return;
      }
      const cancel = button("Cancel", () => {
        actions.replaceChildren(action);
        action.focus();
      });
      const confirm = button("Confirm removal", () => change("remove", { id: file.id, boot_id: boot }));
      confirm.classList.add("is-armed");
      actions.replaceChildren(el("span", { textContent: file.refused
        ? "Discard this failed copy? Choose the model again to download and check a fresh copy."
        : file.shared
        ? "Remove this installation’s link? Other copies will keep the disk space."
        : `Remove this file? Using it again may require a ${size} download.` }), cancel, confirm);
      cancel.focus();
    });
    action.setAttribute("aria-label", `${action.textContent} ${name}`);
    if (file.refused) details.append(el("p", { textContent: "Failed its safety check. YuriOS did not open this file." }));
    if (file.shared) details.append(el("p", { textContent: "Shared disk space" }));
    if (file.blocked) details.append(el("p", { textContent: file.blocked }));
    else actions.append(action);
    return entry;
  }

  async function change(action, body) {
    if (refresh.disabled) return;
    refresh.disabled = true;
    list.inert = true;
    note.say(action === "reuse" ? "Checking the file…" : "Removing the file…");
    try {
      const result = await request(`/api/house/models/${action}`, { method: "POST", body });
      changed();
      await load(action === "reuse" ? "File ready here. Your model choices are unchanged."
        : result.shared ? "Removed here. Shared data remains on disk." : "Model removed.");
    } catch (error) {
      list.replaceChildren();
      note.say(`${error.message} Refresh to check the current files.`, "error");
    } finally {
      list.inert = false;
      refresh.disabled = false;
      refresh.focus();
    }
  }

  async function load(message) {
    refresh.disabled = true;
    note.say("Checking downloads…");
    try {
      const report = await request("/api/house/models");
      list.replaceChildren(el("p", { className: "sec-text" }, "Model folder ",
        el("code", { textContent: report.cache })),
      ...report.files.map(file => row(file, report.boot_id, false)));
      if (!report.files.length) list.append(el("p", { className: "sec-text",
        textContent: "No recorded language model downloads here." }));
      if (report.available.length) list.append(
        el("p", { className: "sec-text", textContent: "Also on this computer · Reuse shares disk space. "
          + "It leaves the other installation, your conversations and your current model choice alone." }),
        ...report.available.map(file => row(file, report.boot_id, true)));
      refresh.textContent = "Refresh downloads";
      note.say(message || "", "ok");
    } catch (error) {
      list.replaceChildren();
      note.say([message, error.message].filter(Boolean).join(" "), "error");
    } finally {
      refresh.disabled = false;
    }
  }
  return panel;
}
