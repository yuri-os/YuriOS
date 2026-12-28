/* The boot log (SPEC §6.4) — the kernel-style wake-up panel shown while her
 * local voice models load (world/boot.py). It polls /api/boot, NOT the
 * /api/events bus: that stream only opens after the enter gesture (main.js),
 * and this is what fills the ~minute of cold-model loading *before* it.
 *
 * Classic script, like chat.js, so both pages get it. It mounts into the enter
 * card's #boot-list when there is one (the sanctuary page), and otherwise —
 * desktop-pet mode, where there's no gate — floats a small overlay that fades
 * itself out once she's ready. */
(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
  const DESKTOP = document.documentElement.classList.contains('desktop');
  const POLL_MS = 500;

  // state → how it reads in the log: a fixed-width tag + a colour class
  const TAG = {
    pending: ['wait', 'pend'],
    loading: ['····', 'load'],
    ready:   [' ok ', 'ok'],
    failed:  ['fail', 'fail'],
    skipped: ['skip', 'skip'],
  };

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function row(svc) {
    const [tag, cls] = TAG[svc.state] || TAG.pending;
    const el = document.createElement('div');
    el.className = 'bt-row';
    let detail = svc.detail || '';
    if (svc.state === 'loading' && detail) detail += '…';
    const secs = svc.seconds != null ? `${svc.seconds.toFixed(1)}s` : '';
    el.innerHTML =
      `<span class="bt-tag bt-${cls}">[${tag}]</span>` +
      `<span class="bt-label">${esc(svc.label)}</span>` +
      `<span class="bt-detail">${esc(detail)}</span>` +
      `<span class="bt-secs">${secs}</span>`;
    return el;
  }

  function build(mount) {
    const panel = document.createElement('div');
    panel.className = 'boot-panel';
    const head = document.createElement('div');
    head.className = 'bt-head';
    const list = document.createElement('div');
    list.className = 'bt-list';
    let summary;
    if (mount.id === 'boot-list') {
      head.setAttribute('role', 'status');
      head.textContent = 'Checking startup…';
      const details = document.createElement('details');
      summary = document.createElement('summary');
      summary.textContent = 'Startup details';
      details.append(summary, list);
      panel.append(head, details);
    } else {
      panel.append(head, list);
    }
    mount.appendChild(panel);
    return { panel, head, list, summary };
  }

  // The gate paints before any bus is open (the stream connects on the enter
  // click), so /api/boot carries her name: with several characters registered,
  // a room labelled with the first one's name is worse than a slow one.
  function name(who) {
    if (!who || document.documentElement.dataset.charNamed === who) return;
    document.documentElement.dataset.charNamed = who;
    for (const el of document.querySelectorAll('[data-char-name]'))
      el.textContent = who;
    // `data-room` on <html> names the page (chat.js titles it the same way)
    document.title = `${who} / ${document.documentElement.dataset.room || 'Sanctuary'}`;
  }

  function render(ui, snap) {
    name(snap.character);
    ui.list.replaceChildren(...snap.services.map(row));
    const secs = `${snap.elapsed.toFixed(1)}s`;
    const failed = snap.services.filter(s => s.state === 'failed');
    if (snap.done) ui.panel.classList.add(failed.length ? 'bt-degraded' : 'bt-ready');
    if (ui.summary) {
      const status = roomStatus(snap, failed);
      if (ui.head.textContent !== status) ui.head.textContent = status;
      ui.summary.textContent = `Startup details · ${secs}`;
    } else if (snap.done) {
      ui.head.textContent = failed.length
        ? `awake — some services degraded · ${secs}`
        : `she's awake · ${secs}`;
    } else {
      ui.head.textContent = `waking her up… · ${secs}`;
    }
  }

  function roomStatus(snap, failed) {
    if (failed.some(s => s.key === 'models' || s.key === 'server'))
      return 'Check the chat model and its connection in House settings.';
    if (!snap.done) return 'Starting services…';
    if (failed.length === 1 && failed[0].key === 'embed')
      return 'Memory search is unavailable. You can still chat.';
    if (failed.length) return 'Some features are unavailable. Check startup details.';
    if (snap.services.some(s => s.key === 'embed' && ['loading', 'pending'].includes(s.state)))
      return 'Memory search is still loading. You can start chatting.';
    return 'Startup complete.';
  }

  function start() {
    // sanctuary page: fill the enter card. desktop/anything else: float one.
    let mount = document.getElementById('boot-list');
    let overlay = null;
    if (!mount || DESKTOP) {
      overlay = document.createElement('div');
      overlay.id = 'boot-overlay';
      document.body.appendChild(overlay);
      mount = overlay;
    }
    const ui = build(mount);

    let stopped = false;
    async function tick() {
      if (stopped) return;
      try {
        const r = await fetch(apiPath('/api/boot'), { cache: 'no-store' });
        if (r.status === 404) { stopped = true; ui.panel.remove(); return; }
        const snap = await r.json();
        render(ui, snap);
        window.dispatchEvent(new CustomEvent('boot-status', { detail: snap }));
        if (snap.done) {
          stopped = true;
          // in the enter card the panel goes when the gate does; a floating
          // overlay bows out on its own a beat after she's ready
          if (overlay) {
            overlay.classList.add('leaving');
            setTimeout(() => overlay.remove(), 2500);
          }
          return;
        }
      } catch {
        /* server still coming up, or a blip — keep polling */
      }
      setTimeout(tick, POLL_MS);
    }
    tick();
  }

  const startWhenReady = () => runtimeReady.then(start);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', startWhenReady);
  } else {
    startWhenReady();
  }
})();
