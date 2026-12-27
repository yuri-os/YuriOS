/* The Hub owns the partial file. Retry asks it for the same file, without
 * posting a connection, a key or another change to settings (SPEC §2.4). */
import { detailMessage } from "./http.js";

export function failureMessage(snap) {
  const name = snap.filename || snap.model;
  if (!snap.retryable) {
    return `YuriOS couldn’t load ${name}. Choose another model or restart YuriOS. ${snap.error || snap.detail}`;
  }
  const amount = snap.done_bytes > 0 ? ` after ${new Intl.NumberFormat(undefined, {
    style: "unit", unit: "megabyte", maximumFractionDigits: 1,
  }).format(snap.done_bytes / 1e6)}` : "";
  const reason = snap.error || snap.detail || "";
  let advice = "Check your connection and available storage.";
  if (/disk space|no space left/i.test(reason)) advice = reason;
  else if (/401|403|gated repo|unauthorized/i.test(reason))
    advice = "The model provider denied access. Check your account or choose a public model.";
  else if (/404|not found|no unambiguous/i.test(reason))
    advice = "Check the model name and version, or choose another model.";
  else if (/permission denied|read-only/i.test(reason))
    advice = "Check that YuriOS can write to the download folder.";
  return `The download of ${name} stopped${amount}. ${advice} YuriOS will reuse saved data where possible.`;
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

export async function retryTransfer(model, path = "/api/models/gguf/download", send = fetch) {
  const response = await send(path, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model }) });
  const data = await response.json();
  if (!response.ok) throw new Error(detailMessage(data, "Couldn’t retry the download."));
  return data;
}
