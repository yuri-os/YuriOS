/* The house's background lane on the switchboard (SPEC §44).
 *
 * Every character's own thinking — goal steps, free time, reading, blocks,
 * DREAM — waits in one queue on this node. This strip says what is running,
 * what is waiting and why, and whether the lane is holding everything (the
 * data disk running out). A waiting job can be set aside: it stays out of her
 * choices for an hour, then comes back. A running step is never stopped.
 *
 * It is hidden when there is nothing to say, and it reads the lane's own event
 * stream rather than polling.
 */
import { element } from "../shared/dom.js";
import { request } from "../shared/http.js";

const timeOf = (ts) => (Number.isFinite(ts)
  ? new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");

/** The strip's rows for one lane snapshot; `onSetAside(id)` for a waiting job. */
export function renderBackground(snapshot, onSetAside) {
  const rows = [];
  if (snapshot.held) {
    rows.push(element("div", { className: "background-row background-held" },
      element("span", { text: snapshot.held })));
  }
  for (const job of snapshot.running || []) {
    rows.push(element("div", { className: "background-row background-running" },
      element("span", { className: "background-who", text: job.name }),
      element("span", { className: "background-what", text: job.what }),
      element("span", { className: "background-state",
        text: `running since ${timeOf(job.started_at)}` })));
  }
  for (const job of snapshot.queued || []) {
    const aside = element("button", { className: "button button-quiet background-aside",
      text: "Set aside",
      attrs: { type: "button", title: "Keep this out of her choices for an hour",
        "aria-label": `Set aside ${job.name}'s ${job.what}` } });
    aside.addEventListener("click", () => onSetAside(job.id, aside));
    rows.push(element("div", { className: "background-row background-queued" },
      element("span", { className: "background-who", text: job.name }),
      element("span", { className: "background-what", text: job.what }),
      element("span", { className: "background-state",
        text: `waiting (${job.rank}) — ${job.reason}` }),
      aside));
  }
  return rows;
}

export function initBackgroundStrip({ root, list, toast = () => {} }) {
  if (!root || !list) return null;
  const state = { source: null };

  async function setAside(id, button) {
    button.disabled = true;
    try {
      show(await request(`/api/house/background/${encodeURIComponent(id)}/cancel`,
        { method: "POST" }));
    } catch (error) {
      button.disabled = false;
      toast(error.message || "Couldn't set that aside.", "error");
    }
  }

  function show(snapshot) {
    const rows = renderBackground(snapshot || {}, setAside);
    list.replaceChildren(...rows);
    root.hidden = rows.length === 0;
  }

  function connect() {
    if (typeof EventSource === "undefined") return;
    state.source?.close();
    const es = new EventSource("/api/house/background/events");
    state.source = es;
    es.onmessage = (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      if (msg.type === "background") show(msg);
      if (msg.type === "activity_settings") window.dispatchEvent(new Event("activity-settings"));
    };
  }

  window.addEventListener("pagehide", () => state.source?.close());
  connect();
  return { show };
}
