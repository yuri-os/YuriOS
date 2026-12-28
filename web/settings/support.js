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
  const path = "/api/house/support-bundle";
  const note = status();
  note.node.setAttribute("role", "status");
  const result = el("p", { className: "sec-status", hidden: true });
  const review = el("div", { className: "support-review", hidden: true });
  const preview = button("Preview report", async () => {
    preview.disabled = true;
    result.hidden = true;
    note.say("Preparing a local preview…");
    try {
      const data = await request(path + "/preview", { method: "POST" });
      if (!data.preview_id || !data.files) throw new Error("Try opening House settings again.");
      const body = { preview_id: data.preview_id };
      const summary = el("p", { className: "sec-text", textContent: data.summary, tabIndex: -1 });
      const cancel = button("Cancel", () => {
        reset();
        request(path + "/preview", { method: "DELETE", body }).catch(() => {});
      });
      const write = button("Save report", async () => {
        write.disabled = cancel.disabled = true;
        note.say("Saving the reviewed report…");
        try {
          const made = await request(path, { method: "POST", body });
          const link = el("a", { className: "text-link", href: apiPath(made.url),
            download: made.filename, textContent: made.filename });
          result.replaceChildren("Saved ", link, ` (${sizeLabel(made.size)}). A copy stays in `,
            el("code", { textContent: made.folder }), ". Nothing was sent anywhere.");
          reset();
          result.hidden = false;
          link.focus();
          save(link);
        } catch (error) {
          note.say(`Couldn’t save the report. ${error.message}`, "error");
          write.disabled = cancel.disabled = false;
        }
      }, "button button-primary");
      review.replaceChildren(summary,
        el("p", { className: "sec-text", textContent: "Check each file before sharing. Logs can still contain "
          + "names and web addresses. This preview expires in 10 minutes." }),
        ...Object.entries(data.files).map(([name, text]) => el("details", {},
          el("summary", { textContent: name }), el("pre", { textContent: text, tabIndex: 0 }))),
        el("div", { className: "row-actions" }, write, cancel));
      note.say("");
      preview.hidden = true;
      review.hidden = false;
      summary.focus();
    } catch (error) {
      note.say(`Couldn’t prepare the report. ${error.message}`, "error");
    } finally {
      preview.disabled = false;
    }
  });
  function reset() {
    review.replaceChildren();
    review.hidden = true;
    preview.hidden = false;
    preview.focus();
    note.say("");
  }
  const panel = section("Support bundle", [
    el("p", { className: "sec-text", textContent: "Review system details, settings, disk space and recent errors. "
      + "YuriOS hides keys and leaves out chats and memories. Nothing is uploaded. "
      + "Saving creates a ZIP on this computer and downloads a copy in your browser." }),
    el("div", { className: "row-actions" }, preview), review, note.node, result,
  ]);
  panel.classList.add("sec-prose");
  return panel;
}

/** Start the browser's own download of a same-origin link. */
function saveFile(link) {
  link.click();
}
