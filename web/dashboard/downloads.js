/* The switchboard's model-download banner (SPEC §2.4).
 *
 * A restart onto a GGUF that is not on disk yet begins with gigabytes of
 * download, and the switchboard is the page a restart lands on. It used to
 * show every character idle while nothing they said could be answered. This
 * strip names the file, how far it is, and how long is left, for as long as a
 * download runs — then goes. One that failed stays until it is retried or
 * dismissed: her model may have been changed since, and nothing else clears it.
 *
 * It polls GET /api/models/gguf/downloads, the trade /api/boot already makes:
 * the switchboard has no event stream of its own to hear it on. Once a second
 * while something downloads; every ten seconds otherwise, because a download
 * can begin while the page is open (a GGUF saved in House settings). */

import { dismissTransfer, failureMessage, retryButton, retryTransfer, technicalDetails } from "../shared/download-recovery.js";

const FAST_MS = 1000;
const IDLE_MS = 10000;

/** One fetch's row: the server's own line, and a bar when it knows the size. */
export function downloadRow(snap, doc = document, send = fetch) {
  const row = doc.createElement("div");
  row.className = "download-row";
  row.dataset.state = snap.state;
  row.dataset.attempt = snap.attempt_id || snap.model;
  const text = doc.createElement("span");
  text.className = "download-text";
  if (snap.state === "failed") {
    text.textContent = failureMessage(snap);
    row.append(text);
    if (snap.retryable || snap.discard_id) {
      const retry = retryButton(snap, async () => {
        try {
          const next = await retryTransfer(snap, undefined, send);
          row.replaceWith(downloadRow(next, doc, send));
        } catch (error) {
          text.textContent = error.message;
        }
      }, "button button-quiet");
      row.append(retry);
    }
    const dismiss = doc.createElement("button");
    dismiss.type = "button";
    dismiss.className = "button button-quiet";
    dismiss.textContent = "Dismiss";
    dismiss.setAttribute("aria-label", `Dismiss the message about ${snap.filename || snap.model}`);
    dismiss.onclick = async () => {
      dismiss.disabled = true;
      try {
        await dismissTransfer(snap, send);
        const banner = row.parentElement;
        row.remove();
        if (banner && !banner.querySelector(".download-row")) banner.hidden = true;
      } catch (error) {
        text.textContent = error.message;
        dismiss.disabled = false;
      }
    };
    row.append(dismiss);
    if (snap.error || snap.detail) row.append(technicalDetails(snap.error || snap.detail));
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

export function startDownloadBanner(banner, { fetchImpl = fetch, schedule = setTimeout, onChange = () => {} } = {}) {
  let misses = 0;
  const tick = async () => {
    let active;
    try {
      const r = await fetchImpl("/api/models/gguf/downloads", {
        cache: "no-store", signal: AbortSignal.timeout?.(10000),
      });
      if (r.ok) active = (await r.json()).downloads || [];
    } catch { /* restarting: the next look will say */ }
    if (!active) {
      // A missed poll says nothing about the outcome of a transfer.
      if (++misses === 4) onChange(null);
      schedule(tick, FAST_MS);
      return;
    }
    misses = 0;
    onChange(active);
    banner.hidden = active.length === 0;
    const label = banner.querySelector("b") || document.createElement("b");
    if (!label.parentElement) banner.append(label);
    const title = active.length === 1 ? "Her model" : "Her models";
    if (label.textContent !== title) label.textContent = title;
    // Keep each failed attempt's focused controls and countdown in place
    // even while a different model is downloading. Removing and re-appending
    // a button would drop its keyboard focus.
    const old = new Map([...banner.querySelectorAll(".download-row")].map(row => [row.dataset.attempt, row]));
    for (const snap of active) {
      const id = snap.attempt_id || snap.model;
      const row = old.get(id);
      old.delete(id);
      if (row && row.dataset.state === "failed" && snap.state === "failed") continue;
      const next = downloadRow(snap, document, fetchImpl);
      if (row) row.replaceWith(next);
      else banner.append(next);
    }
    for (const row of old.values()) row.remove();
    if (!active.length) label.remove();
    schedule(tick, active.some(s => s.state !== "failed") ? FAST_MS : IDLE_MS);
  };
  tick();
}
