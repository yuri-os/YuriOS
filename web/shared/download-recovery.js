/* A retry asks for the same file, without posting a connection, a key or
 * another change to settings. It starts the file again from the beginning, so
 * nothing here promises that saved data will be reused (SPEC §2.4). */
import { detailMessage } from "./http.js";

/** The server's own words as a sentence, so more can follow them. */
const sentence = (text) => (!text || /[.!?…]$/.test(text) ? text : `${text}.`);

export function failureMessage(snap) {
  const name = snap.filename || snap.model;
  if (snap.refused) {
    return `${name} didn’t pass its safety check, so YuriOS hasn’t opened it. `
      + `Choose another model. ${sentence(`Reason: ${snap.error || snap.detail}`)}`;
  }
  if (!snap.retryable) {
    return `YuriOS couldn’t load ${name}. Choose another model or restart YuriOS. ${snap.error || snap.detail}`;
  }
  const amount = snap.done_bytes > 0 ? ` after ${new Intl.NumberFormat(undefined, {
    style: "unit", unit: "megabyte", maximumFractionDigits: 1,
  }).format(snap.done_bytes / 1e6)}` : "";
  const reason = snap.error || snap.detail || "";
  // What isn't recognised is shown as it came: a guess would send people to fix
  // a connection that was never the problem.
  let advice = "Check your connection and available storage.";
  if (reason) advice += ` ${sentence(`The error was: ${reason}`)}`;
  if (/disk space|no space left/i.test(reason)) advice = sentence(reason);
  else if (/\b(?:401|403)\b|gated repo|unauthorized/i.test(reason))
    advice = "The model provider denied access. Check your account or choose a public model.";
  else if (/\b404\b|not found|no unambiguous/i.test(reason))
    advice = "Check the model name and version, or choose another model.";
  else if (/permission denied|read-only/i.test(reason))
    advice = "Check that YuriOS can write to the download folder.";
  return `The download of ${name} stopped${amount}. ${advice} Retrying starts it from the beginning.`;
}

export function retryButton(snap, retry, className) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  button.textContent = "Retry download";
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

export const retryTransfer = (model, path = "/api/models/gguf/download", send = fetch) =>
  post(path, { model }, send, "Couldn’t retry the download.");

/** Puts a failure away. The model stays as it was: this only clears the notice. */
export const dismissTransfer = ({ model, attempt_id }, send = fetch) =>
  post("/api/models/gguf/download/dismiss", { model, attempt_id }, send, "Couldn’t dismiss this message.");
