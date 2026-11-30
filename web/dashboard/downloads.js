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

const FAST_MS = 1000;
const IDLE_MS = 10000;

/** One fetch's row: the server's own line, and a bar when it knows the size. */
export function downloadRow(snap, doc = document) {
  const row = doc.createElement("div");
  row.className = "download-row";
  row.dataset.state = snap.state;
  const bar = doc.createElement("progress");
  bar.className = "download-bar";
  bar.max = 1;
  if (snap.state === "downloading" && snap.total_bytes > 0) bar.value = snap.done_bytes / snap.total_bytes;
  const text = doc.createElement("span");
  text.className = "download-text";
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
    banner.hidden = active.length === 0;
    const label = document.createElement("b");
    label.textContent = active.length === 1 ? "Her model" : "Her models";
    banner.replaceChildren(...(active.length ? [label, ...active.map((s) => downloadRow(s))] : []));
    schedule(tick, active.length ? FAST_MS : IDLE_MS);
  };
  tick();
}
