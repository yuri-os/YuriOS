/* A retry asks for the same file, without posting a connection, a key or
 * another change to settings. It starts the file again from the beginning, so
 * nothing here promises that saved data will be reused (SPEC §2.4). */
import { detailMessage } from "./http.js";

/** The server's own words as a sentence, so more can follow them. */
const sentence = (text) => (!text || /[.!?…]$/.test(text) ? text : `${text}.`);

export function technicalDetails(reason) {
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Technical details";
  const text = document.createElement("p");
  text.textContent = reason;
  details.append(summary, text);
  return details;
}

export function failureMessage(snap) {
  const name = snap.filename || snap.model;
  if (snap.unreadable) {
    return `YuriOS couldn’t recheck ${name} after it failed its safety check. `
      + "Check access to the model folder and restart YuriOS, or check for a new copy.";
  }
  if (snap.discarded) {
    return `You discarded the copy of ${name} that didn’t pass its safety check. `
      + "Download it again or choose another model. YuriOS will check the new file before use.";
  }
  if (snap.refused) {
    const next = snap.discard_id
      ? "You can discard this copy and download again. YuriOS will check the new file before use."
      : snap.ask_again
        ? "It’s in a folder YuriOS doesn’t manage, so it stays there. "
          + "Check for a newer copy or choose another model."
        : "Choose another model.";
    return `${name} didn’t pass its safety check, so YuriOS hasn’t opened it. `
      + next;
  }
  if (!snap.retryable) {
    return `YuriOS couldn’t load ${name}. Choose another model or restart YuriOS.`;
  }
  const amount = snap.done_bytes > 0 ? ` after ${new Intl.NumberFormat(undefined, {
    style: "unit", unit: "megabyte", maximumFractionDigits: 1,
  }).format(snap.done_bytes / 1e6)}` : "";
  const reason = snap.error || snap.detail || "";
  // Keep the provider's original reason available under Technical details.
  let advice = "Check your connection and available storage.";
  if (/disk space|no space left/i.test(reason)) advice = sentence(reason);
  else if (/\b(?:401|403)\b|gated repo|unauthorized/i.test(reason))
    advice = "The model provider denied access. Check your account or choose a public model.";
  else if (/\b404\b|not found|no unambiguous/i.test(reason))
    advice = "Check the model name and version, or choose another model.";
  else if (/permission denied|read-only/i.test(reason))
    advice = "Check that YuriOS can write to the download folder.";
  return `The download of ${name} stopped${amount}. ${advice} Retrying starts it from the beginning.`;
}

/** Whether there is anything to press: some failures end only with another model. */
export const canRetry = (snap) => Boolean(snap.retryable || snap.discard_id || snap.ask_again);

export function retryButton(snap, retry, className) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  button.textContent = snap.discard_id ? "Discard and download again"
    : snap.discarded ? "Download again"
      : snap.ask_again ? "Check for a new copy" : "Retry download";
  if (snap.retry_after > 0) {
    button.disabled = true;
    button.textContent = `Retry in ${snap.retry_after} s`;
    const until = Date.now() + snap.retry_after * 1000;
    function tick() {
      if (!button.isConnected) return;
      const left = Math.ceil((until - Date.now()) / 1000);
      button.disabled = left > 0;
      button.textContent = left > 0 ? `Retry in ${left} s` : "Retry download";
      if (left > 0) setTimeout(tick, 1000);
    }
    setTimeout(tick, 1000);
  }
  button.onclick = async () => {
    if (snap.discard_id && !window.confirm(
      `Discard the failed copy of ${snap.filename || snap.model} and download the whole file again? `
      + "Your conversations will stay here.")) return;
    button.disabled = true;
    try { await retry(); } finally { button.disabled = false; }
  };
  return button;
}

async function post(path, body, send, fallback) {
  let response;
  try {
    response = await send(path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) });
  } catch {
    throw new Error("Couldn’t reach YuriOS. Check your connection and try again.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(detailMessage(data, fallback));
  return data;
}

export const retryTransfer = ({ model, attempt_id, discard_id, ask_again },
                              path = "/api/models/gguf/download", send = fetch) =>
  post(path, discard_id ? { model, attempt_id, discard_id }
    : ask_again ? { model, attempt_id, again: true } : { model, attempt_id }, send, "Couldn’t retry the download.");

/** Puts a failure away. The model stays as it was: this only clears the notice. */
export const dismissTransfer = ({ model, attempt_id }, send = fetch) =>
  post("/api/models/gguf/download/dismiss", { model, attempt_id }, send, "Couldn’t dismiss this message.");
