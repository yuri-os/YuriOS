/* The support bundle, from House settings (SPEC §36.7).
 *
 * The same redacted zip `yurios doctor --bundle` writes, without a terminal: the
 * server writes it into `.yurios/support/` and this hands it to the browser to
 * save. Nothing is sent anywhere — attaching it to an issue is the person's call,
 * so the panel says what is in it before the button and where the copy is after.
 */
import { api, button, el, section, status } from "./ui.js";

const apiPath = (path) => window.YuriOSSettings?.apiPath(path) || path;

export function sizeLabel(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function supportSection({ request = api, save = saveFile } = {}) {
  const note = status();
  const result = el("p", { className: "sec-status", hidden: true });
  const write = button("Write a support bundle", async () => {
    write.disabled = true;
    result.hidden = true;
    note.say("Writing the bundle — this takes a few seconds…");
    try {
      const made = await request("/api/house/support-bundle", { method: "POST" });
      note.say("");
      const link = el("a", { className: "text-link", href: apiPath(made.url),
        download: made.filename, textContent: made.filename });
      result.replaceChildren(
        "Saved ", link, ` (${sizeLabel(made.size)}). A copy stays in `,
        el("code", { textContent: made.folder }),
        ". Nothing was sent anywhere: open it and read it before you attach it to an issue.");
      result.hidden = false;
      save(link);
    } catch (error) {
      note.say(`Couldn't write the bundle: ${error.message}`, "error");
    } finally {
      write.disabled = false;
    }
  });
  const panel = section("Support bundle", [
    el("p", { className: "sec-text", textContent: "For a bug report: versions, why she last stopped, what .env selects "
      + "against what is installed, disk space, and the end of the log with secrets, your name "
      + "and your home folder scrubbed out. It never holds her Vault, memories, journals, "
      + "prompts, pictures, cards or any key. The log tail can still name a page she read." }),
    el("p", { className: "sec-text" }, "The same as ",
      el("code", { textContent: "yurios doctor --bundle" }), " in a terminal."),
    el("div", { className: "row-actions" }, write), note.node, result,
  ]);
  panel.classList.add("sec-prose");
  return panel;
}

/** Start the browser's own download of a same-origin link. */
function saveFile(link) {
  link.click();
}
