/* The switchboard's model-download banner (SPEC §2.4).
 *
 * A restart onto a GGUF that is not on disk yet begins with gigabytes of
 * download, and the switchboard is the page a restart lands on. It used to
 * show every character idle while nothing they said could be answered. This
 * strip names the file, how far it is, and how long is left, for as long as a
 * download runs — then goes.
 *
 * It polls GET /api/models/gguf/downloads, the trade /api/boot already makes:
 * the switchboard has no event stream of its own to hear it on. Once a second
 * while something downloads; every ten seconds otherwise, because a download
 * can begin while the page is open (a GGUF saved in House settings). */

import { failureMessage, retryButton, retryTransfer } from "../shared/download-recovery.js";

const FAST_MS = 1000;
const IDLE_MS = 10000;

/** One fetch's row: the server's own line, and a bar when it knows the size. */
export function downloadRow(snap, doc = document, send = fetch) {
  const row = doc.createElement("div");
  row.className = "download-row";
  row.dataset.state = snap.state;
  const text = doc.createElement("span");
  text.className = "download-text";
  if (snap.state === "failed") {
    text.textContent = failureMessage(snap);
    row.append(text);
    if (snap.retryable) {
      const retry = retryButton(snap, async () => {
        try {
          const next = await retryTransfer(snap.model, undefined, send);
          row.replaceWith(downloadRow(next, doc, send));
        } catch {
          text.textContent = "Couldn’t reach YuriOS. Check your connection and try again.";
        }
      }, "button button-quiet");
      row.append(retry);
    }
    return row;
  }
  const bar = doc.createElement("progress");
  bar.setAttribute("aria-label", snap.filename || snap.model);
  bar.className = "download-bar";
  bar.max = 1;
  if (snap.state === "downloading" && snap.total_bytes > 0) bar.value = snap.done_bytes / snap.total_bytes;
  text.textContent = snap.detail;
  row.append(bar, text);
  return row;
}

export function startDownloadBanner(banner, { fetchImpl = fetch, schedule = setTimeout } = {}) {
  const tick = async () => {
    let active = [];
    try {
      const r = await fetchImpl("/api/models/gguf/downloads", { cache: "no-store" });
      if (r.ok) active = (await r.json()).downloads || [];
    } catch { /* restarting: the next look will say */ }
    // Keep a focused retry button (and its countdown) in place between polls.
    const failed = active.length && active.every((s) => s.state === "failed");
    const key = failed ? JSON.stringify(active.map((s) => [s.model, s.error, s.retryable])) : "";
    if (key && key === previous && !banner.querySelector("progress")) {
      schedule(tick, IDLE_MS);
      return;
    }
    previous = key;
    banner.hidden = active.length === 0;
    const label = document.createElement("b");
    label.textContent = active.length === 1 ? "Her model" : "Her models";
    banner.replaceChildren(...(active.length ? [label, ...active.map((s) => downloadRow(s, document, fetchImpl))] : []));
    schedule(tick, active.length && !failed ? FAST_MS : IDLE_MS);
  };
  let previous = "";
  tick();
}
