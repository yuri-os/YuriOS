/* A restart can spend minutes loading a local model (SPEC §11.3.1). Waiting
 * longer repeats only the read. Sending another restart would lose progress. */
export const RESTART_WAIT_MS = 180_000;

export async function waitForBoot(before, { say, actions, reload, buttonClass, status }) {
  actions.replaceChildren();
  say("YuriOS is restarting. This page will reload when it’s ready.");
  status?.focus();
  const started = Date.now();
  let slow = false;
  while (Date.now() - started < RESTART_WAIT_MS) {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    try {
      const response = await fetch("/api/house", { cache: "no-store", signal: AbortSignal.timeout?.(5000) });
      const now = response.ok && await response.json();
      if (now?.boot_id && now.boot_id !== before) {
        reload();
        return;
      }
    } catch { /* the server is expected to be unreachable for a while */ }
    if (!slow && Date.now() - started >= 30000) {
      slow = true;
      say("Still waiting for YuriOS. Loading a model for the first time can take several minutes.");
    }
  }
  say("YuriOS is taking longer than expected. Keep waiting or open YuriOS again on the computer "
    + "where it’s installed. Your saved settings are still there.", "warn");
  const more = document.createElement("button");
  more.type = "button";
  more.className = buttonClass;
  more.textContent = "Keep waiting";
  more.onclick = () => waitForBoot(before, { say, actions, reload, buttonClass, status });
  actions.append(more);
  if (status) more.focus();
}
