/* The chat panel + the event stream (SPEC §2.6, §10) — one consumer for the
 * one bus. Classic script on purpose: both pages load it — the VRM sanctuary
 * (/, an ES-module app) and the vendored Live2D client (/live2d/, plain
 * scripts) — so the chat renderer and the SSE plumbing exist exactly once.
 *
 * It does three jobs, the YuriOS frontend split (frontends/sanctuary/app.js):
 *
 *   1. subscribe to /api/events and re-dispatch EVERY event as a
 *      `world-ev` CustomEvent on window — the page's stage adapter (bridge.js
 *      on the VRM page, events.js on the Live2D page) picks the `avatar` ones
 *      off that; this file never touches a body;
 *   2. render the chat: history backfill, the button at the top of the column
 *      that walks back through what came before it six lines at a time (§2.6),
 *      you/her bubbles, the accumulating draft while she speaks, the
 *      `proactive` tag when she spoke first, an <img> when a message
 *      carries `image_url` — a selfie of hers (SPEC §7.6) or a picture you sent
 *      her (§35), which are one lane and one renderer because they are one
 *      conversation — and a desk path she named in the line as a control that
 *      opens that file in place (SPEC §2.6), the same GET a report card uses.
 *      A tool chip that names one of her notes, a search or a web page makes
 *      that target a control too, opening it in a popup (SPEC §7.3).
 *
 *   3. draw the "read it out" button on her committed lines (SPEC §9.11) and
 *      report which one is lit. Only the affordance: pressing it hands a
 *      message id to js/voice.js, which owns the socket her voice comes back
 *      on, and the same file says through `markSpeaking` how far along it is.
 *
 *   4. draw 👍/👎 on her replies (SPEC §37) — on the lines the host says have a
 *      corpus record behind them, never on a guess — and keep every open room
 *      showing the same one through the `rating` event.
 *
 *   5. draw ‹ 2/3 › on her last reply (SPEC §39): ask her for another reply in
 *      its place, or go back to one she gave before. Only on the line the host
 *      marks `regenerable`, and repainted from the `swipe` event — the page
 *      never holds the other replies' words, only which one of how many.
 *
 * Sending is not here: typed input rides the voice socket exactly as before
 * (voice.js owns #text), so a typed turn keeps TurnController semantics —
 * TTS, barge-in, the works. The user bubble arrives back over the bus.
 */
(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
  const httpPath = (path) => window.YuriOSRuntime?.httpPath(path) || path;
  // SPEC §2.6: the transcript is live (Telegram, another room, a restart that
  // seeded the ring). Default fetch reuse of an earlier empty snapshot is a
  // blank column until a hard refresh; opt out the way /api/boot already does.
  const getFresh = (path) => fetch(apiPath(path), { cache: 'no-store' });
  const messages = document.getElementById('messages');
  // Both pets hide the transcript. Mirror live text here, never the history
  // loaded on entry. A draft owns only its own text node: cancelling it must
  // leave a newer caption (including a failure notice) alone.
  const caption = document.querySelector(':root.desktop #caption');
  let draftCaption = null;
  let draftEl = null;
  let typingEl = null;
  let charName = '';
  const pending = new Map();
  const pendingExpiry = new Map();
  //: how long an unconfirmed line of yours is still matched to its echo
  const PENDING_TTL_MS = 300000;

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  // Every committed entry carries `ts` — local ISO seconds, stamped by the host
  // clock when the line was posted (main.py post_message). Render it beside the
  // name: short date + wall time, with the full stamp on hover. A line without
  // a ts (or with one the browser can't parse) simply doesn't get one.
  function stamp(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    if (isNaN(d.getTime())) return '';
    const when = d.toLocaleDateString([], { month: 'short', day: 'numeric' }) +
                 ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return `<time class="when" datetime="${esc(ts)}" title="${esc(d.toLocaleString())}">` +
           `${esc(when)}</time>`;
  }

  // Whoever actually owns the overflow. In the two rooms with a body #messages
  // scrolls itself; in the text room (SPEC §6.7) it is a plain flex list inside
  // <main class="reader">, and pinning #messages there moves nothing — her reply
  // lands below the fold and you have to chase it. So walk up to the scrolling
  // ancestor once and pin that, and the one renderer keeps the latest line in
  // view on all three pages.
  let scrollEl = null;
  // True while the column follows the conversation. Only the reader ends that,
  // by moving *up* to read back — a reply landing mid-read must not yank the
  // view out from under them — and returning to the bottom resumes it, as does
  // sending a line of your own (forceScroll). Being away from the bottom is not
  // itself a reason to stop: a picture that finished loading, a thought that
  // opened or a taller composer all leave the view short with nobody having
  // scrolled, and reading that as "they left" is how the column stopped following.
  let pinned = true;
  let lastTop = 0;                 // where the column was last known to stand
  const NEAR_BOTTOM_PX = 48;

  function noteScroll() {
    const el = scrollEl;
    if (!el || !el.clientHeight) return;     // hidden behind another tab
    const away = el.scrollHeight - el.clientHeight - el.scrollTop;
    const up = el.scrollTop < lastTop - 1;
    lastTop = el.scrollTop;
    if (away <= 2) pinned = true;
    else if (up) pinned = false;             // however small the step
    else if (away < NEAR_BOTTOM_PX) pinned = true;
  }

  function scroller() {
    if (scrollEl && scrollEl.isConnected) return scrollEl;
    scrollEl = null;
    for (let el = messages; el && el !== document.body; el = el.parentElement) {
      const oy = getComputedStyle(el).overflowY;
      if (oy === 'auto' || oy === 'scroll') { scrollEl = el; break; }
    }
    if (!scrollEl) scrollEl = document.scrollingElement || document.body;
    scrollEl.addEventListener('scroll', noteScroll, { passive: true });
    followSize(scrollEl);
    return scrollEl;
  }

  /* Whatever changes height keeps the latest line in view, with no caller having
   * to remember to say so: every row is watched, and so is the column's own box,
   * which the composer and the picture tray below it make shorter. */
  function followSize(el) {
    if (typeof ResizeObserver !== 'function') return;
    const sizes = new ResizeObserver(scroll);
    sizes.observe(el);
    for (const row of messages.children) sizes.observe(row);
    new MutationObserver((changes) => {
      for (const { addedNodes, removedNodes } of changes) {
        removedNodes.forEach((n) => { if (n.nodeType === 1 && !n.isConnected) sizes.unobserve(n); });
        addedNodes.forEach((n) => { if (n.nodeType === 1 && n.isConnected) sizes.observe(n); });
      }
    }).observe(messages, { childList: true });
  }

  function scroll() {
    if (!messages) return;
    const el = scroller();
    if (!pinned) return;
    el.scrollTop = el.scrollHeight;
    lastTop = el.scrollTop;
  }

  function forceScroll() {
    pinned = true;
    scroll();
  }

  /** Something is about to take the reader to a line further up (the gallery's
   *  "Show in chat", a "Show" on the way back in): stay where it puts them. */
  function stopFollowing() { pinned = false; }

  /* A draft arrives a sentence at a time (SPEC §10.5) and the bus means it: a
   * `draft` carries the whole reply so far, so per-token drafts would be
   * quadratic traffic on queues that *drop* when full (`test_draft_cadence.py`
   * guards that). Swapping the sentence in whole, though, reads as a pop —
   * especially on a local model, where each one lands seconds apart and looks
   * like a new message arriving. So the bubble is *unfolded* to the new text
   * over a few frames: nothing invented, nothing reordered, the target is
   * always exactly what the host published, and a client that never paints a
   * frame (a screen reader, a reduced-motion setting) gets it whole.
   *
   * Two bounds keep it a cadence rather than a feature: a reply long enough
   * that unfolding it would be a scroll snaps in, and so does anything the
   * reader cannot see anyway. */
  const REVEAL_FRAMES = 8;         // a sentence unfolds in ~130 ms at 60 fps
  const REVEAL_MAX_CHARS = 1200;   // past this nobody is watching the unfold

  const raf = (cb) => (typeof window.requestAnimationFrame === 'function'
    ? window.requestAnimationFrame(cb) : setTimeout(() => cb(0), 16));
  const unraf = (id) => (typeof window.cancelAnimationFrame === 'function'
    ? window.cancelAnimationFrame(id) : clearTimeout(id));
  const reducedMotion = () =>
    window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true;

  let draftText = '';              // what the host has published so far
  let draftShown = 0;              // how much of it the bubble holds
  let draftStep = 1;               // characters per frame, this unfold
  let draftFrame = null;

  function paintDraft() {
    if (!draftEl) return;
    draftEl.innerHTML = `<span class="who">${herName()} · …</span>` +
                        esc(draftText.slice(0, draftShown));
    scroll();
  }

  function unfold() {
    draftFrame = null;
    draftShown = Math.min(draftText.length, draftShown + draftStep);
    paintDraft();
    if (draftShown < draftText.length) draftFrame = raf(unfold);
  }

  function dropDraft() {
    draftCaption?.remove();
    draftCaption = null;
    if (draftFrame !== null) { unraf(draftFrame); draftFrame = null; }
    draftText = '';
    draftShown = 0;
    if (draftEl) { draftEl.remove(); draftEl = null; settleControls(); }
  }

  /* She is typing (SPEC §2.6) — the dead air between your line and her first
   * word, which on a local model is where the minute goes: prefill, the reasoning
   * pass, the hands. The host says it on the bus (`typing`, sticky, so a room
   * opened mid-turn knows too) and the composer says it locally the moment it
   * takes a request; both arrive here as one bubble of dots. Taken down the
   * moment there is something to read: her first `draft`, her committed
   * `message`, the end of the turn, or `typing {on: false}` from the host.
   *
   * `role="status"` rather than a bare div: a screen reader hears "Yuri is
   * typing" once, and the dots themselves are decoration. */
  /* What the wait looks like (SPEC §2.6). Three dots by default — "she is
   * writing" — but when the host says the one model is busy with her own work
   * (`busy {on, label}`), the same bubble says what that work is instead:
   * "Yuri is writing in her journal — just a sec." The dots would be a lie
   * while the gate is held by the memory extractor, and on a local model that
   * is exactly the minute you are sitting through.
   *
   * A wait that is not a moment comes with its own words (`detail`), and they
   * take the place of "just a sec.": her model loading after a restart can be
   * minutes, and the line says how far it has got (SPEC §2.4). */
  let busyLabel = '';
  let busyDetail = '';

  function paintTyping() {
    if (!typingEl) return;
    const tail = busyDetail ? ` — ${esc(busyDetail)}` : ' — just a sec.';
    typingEl.innerHTML = busyLabel
      ? `<span class="typing-note">${herName()} is ${esc(busyLabel)}${tail}</span>`
      : `<span class="who">${herName()}</span>` +
        '<span class="typing-dots" aria-hidden="true">' +
        '<span></span><span></span><span></span></span>';
    typingEl.setAttribute('aria-label',
      busyLabel ? `${charName || 'She'} is ${busyLabel}` +
                  (busyDetail ? ` — ${busyDetail}` : '')
                : `${charName || 'She'} is typing`);
    scroll();
  }

  function addTyping() {
    if (!messages) return;
    if (!typingEl) {
      typingEl = document.createElement('div');
      typingEl.className = 'msg her typing';
      typingEl.setAttribute('role', 'status');
      // `herName()` is markup, not text — a `data-char-name` span the `hello`
      // renames afterwards. Escaped into `innerHTML` it printed the tag itself.
      messages.insertBefore(typingEl, draftAnchor() || firstQueued());
    }
    paintTyping();
  }

  function dropTyping() {
    if (!typingEl) return;
    typingEl.remove();
    typingEl = null;
  }

  /* A picture on its way (SPEC §7.6b). A render is seconds on a card and minutes
   * on a Mac, and between "let me take one" and the picture there was nothing to
   * read. `selfie_progress` says what the camera is doing, in the host's words,
   * with the steps and the time left when it knows them. The row is docked between
   * the column and the composer, so nothing said or scrolled moves it and it
   * covers nothing, until the picture (or the note that it failed) lands. The clock on it is this page's: a load or a hosted render sends
   * nothing for a while, and a number that moves is how you know it is alive. */
  const shots = new Map();              // id → { el, m }
  // Holds the rows, one under another, above the composer.
  let shotTray = null;
  let shotTimer = null;

  function span(seconds) {
    const s = Math.max(0, Math.round(seconds));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  /** Rounded the way anyone would say it: an estimate to the second is a claim. */
  function timeLeft(seconds) {
    if (!(seconds > 0)) return '';
    if (seconds < 10) return 'a few seconds left';
    if (seconds < 55) return `about ${Math.round(seconds / 10) * 10} s left`;
    return `about ${Math.max(1, Math.round(seconds / 60))} min left`;
  }

  function receiveShot(m) {
    if (!messages || !m.id) return;
    let shot = shots.get(m.id);
    if (!shot) {
      const el = document.createElement('div');
      el.className = 'shot';
      // Only the sentence is announced, and it changes with the phase; steps
      // and seconds are for the eye, or a screen reader would never stop.
      el.innerHTML = '<span class="shot-line" role="status"></span>' +
        '<span class="shot-bar" role="progressbar" aria-label="picture progress"><i></i></span>' +
        '<span class="shot-meta" aria-hidden="true"><span></span><span></span></span>';
      shot = { el, line: '' };
      shots.set(m.id, shot);
    }
    shot.m = m;
    shot.at = Date.now();
    const line = `${herName()} is taking a ${esc(m.noun || 'picture')}: ${esc(m.label || '')}`;
    if (line !== shot.line) {
      shot.line = line;
      shot.el.firstElementChild.innerHTML = line;
    }
    const bar = shot.el.querySelector('.shot-bar');
    const known = Number.isFinite(m.percent);
    bar.classList.toggle('unknown', !known);
    bar.firstElementChild.style.width = known ? `${m.percent}%` : '';
    if (known) bar.setAttribute('aria-valuenow', m.percent);
    else bar.removeAttribute('aria-valuenow');
    shot.el.classList.toggle('paused', m.phase === 'paused');
    paintShotClock(shot);
    if (!shotTray) {
      shotTray = document.createElement('div');
      shotTray.className = 'shots';
      const composer = document.querySelector('.composer');
      if (composer) composer.before(shotTray); else messages.after(shotTray);
    }
    if (shot.el.parentNode !== shotTray) {
      shotTray.appendChild(shot.el);
      scroll();                       // the column just got shorter
    }
    shotTimer ||= setInterval(() => shots.forEach(paintShotClock), 1000);
  }

  function paintShotClock({ el, m, at }) {
    const [taken, left] = el.querySelector('.shot-meta').children;
    const step = m.steps ? ` · step ${m.step} of ${m.steps}` : '';
    taken.textContent = (m.started ? span(Date.now() / 1000 - m.started) : '') + step;
    left.textContent = timeLeft((m.eta_s || 0) - (Date.now() - at) / 1000);
  }

  function dropShot(id) {
    shots.get(id)?.el.remove();
    shots.delete(id);
    if (!shots.size) {
      shotTray?.remove();
      shotTray = null;
      clearInterval(shotTimer);
      shotTimer = null;
    }
  }

  // SPEC §2.6 — a disclosure is always plain text. Don't turn a path or a
  // link the model considered into an action on the page.
  function thoughtLabel(m, ms = m.ms) {
    const seconds = Math.round(ms / 1000);
    const duration = ms < 1000 ? 'under a second'
      : seconds === 1 ? '1 second' : seconds + ' seconds';
    return (m.active ? 'Thinking for ' : 'Thought for ') + duration
      + (m.tokens ? ' · ' + m.tokens + ' tokens' : '')
      + (m.summary ? ' · summary' : '')
      + (m.truncated ? ' · truncated' : '');
  }

  // The last user choice seeds future replies. Keep each variant's own state
  // through the live-to-committed handoff and swipes. Backfilling history
  // must not expand and fetch a whole page of older replies.
  const thoughtStates = new Map();
  const thoughtPrefKey = () => {
    const key = 'yurios.pref.thoughtsOpen';
    return window.YuriOSRuntime?.sessionKey?.(key) ?? key;
  };
  let thoughtsOpen = false;
  // Read per reply, not once per page: another tab or room on this character
  // may have changed the default since this one connected.
  function startThought(id) {
    if (!id || thoughtStates.has(id)) return;
    try {
      const stored = window.localStorage?.getItem(thoughtPrefKey());
      if (stored != null) thoughtsOpen = stored === '1';
    } catch { /* Storage denied. Keep this page's last choice. */ }
    thoughtStates.set(id, thoughtsOpen);
  }

  function rememberThought(panel) {
    const id = panel.dataset.thoughtId;
    if (!id || thoughtStates.get(id) === panel.open) return;
    thoughtStates.set(id, panel.open);
    // The muted voice room commits her line before it clears the live panel,
    // so one reply can briefly show two. A choice on either holds for both.
    // A loop rather than an attribute selector: see markSpeaking on `CSS`.
    for (const other of messages?.querySelectorAll('.msg-thought') ?? []) {
      if (other !== panel && other.dataset.thoughtId === id) other.open = panel.open;
    }
    thoughtsOpen = panel.open;
    try { window.localStorage?.setItem(thoughtPrefKey(), thoughtsOpen ? '1' : '0'); }
    catch { /* Keep the choice for this page when storage is unavailable. */ }
  }

  function disclosure(m, live = false) {
    const panel = document.createElement('details');
    panel.className = 'msg-thought';
    // The transcript is a polite live region. A ticking timer and streaming
    // reasoning are not news to read out: the line she commits is.
    panel.setAttribute('aria-live', 'off');
    panel.dataset.thoughtId = m.id;
    if (!thoughtStates.has(m.id)) thoughtStates.set(m.id, false);
    panel.open = thoughtStates.get(m.id);
    const label = document.createElement('summary');
    label.textContent = thoughtLabel(m);
    const text = document.createElement('div');
    text.className = 'thought-text';
    panel.append(label, text);
    if (!live) panel.dataset.reasoning = m.id;
    return panel;
  }

  // Delegate so a cancelled regeneration that restores the old bubble from
  // its HTML also restores the ability to open it.
  messages?.addEventListener('toggle', async (e) => {
    const panel = e.target;
    rememberThought(panel);
    const key = panel.dataset.reasoning;
    if (!key || !panel.open || panel.dataset.loaded) return;
    const body = panel.querySelector('.thought-text');
    panel.dataset.loaded = '1';
    body.textContent = 'Loading…';
    try {
      const response = await getFresh('/api/reasoning/' + encodeURIComponent(key));
      if (response.status === 404) {
        body.textContent = 'This reasoning is no longer available.';
        return;
      }
      if (!response.ok) throw new Error();
      body.textContent = (await response.json()).text;
    } catch {
      delete panel.dataset.loaded;
      body.textContent = 'Couldn’t load reasoning. Close and reopen to retry.';
    }
  }, true);

  const liveThoughts = new Map();
  function clearThought(id) {
    const live = liveThoughts.get(id);
    if (!live) return;
    // Native toggle is asynchronous. The last click can precede the commit
    // by less than one event-loop turn.
    rememberThought(live.panel);
    clearInterval(live.timer);
    live.row.remove();
    liveThoughts.delete(id);
  }

  function receiveThought(m) {
    if (!messages || !m.id) return;
    if (m.clear) { clearThought(m.id); return; }
    let live = liveThoughts.get(m.id);
    if (!live) {
      dropTyping();
      const row = document.createElement('div');
      row.className = 'msg her reasoning';
      row.innerHTML = '<span class="who">' + herName() + '</span>';
      startThought(m.id);
      const panel = disclosure(m, true);
      row.append(panel);
      messages.insertBefore(row, (m.again && lineOf(m.again)) || draftAnchor() || firstQueued());
      live = { row, panel, timer: null };
      liveThoughts.set(m.id, live);
    }
    const { panel } = live;
    const body = panel.lastElementChild;
    const follow = body.scrollHeight - body.scrollTop - body.clientHeight < 30;
    if (m.delta) body.append(m.delta);
    if (follow) body.scrollTop = body.scrollHeight;
    const start = performance.now();
    const refresh = () => {
      const elapsed = m.active ? performance.now() - start : 0;
      const label = panel.firstElementChild;
      label.textContent = thoughtLabel(m, m.ms + elapsed);
      // The visible count ticks; the accessible name changes only when a pass
      // starts or ends, or a focused summary is read out every second.
      if (m.active) label.setAttribute('aria-label', 'Thinking');
      else label.removeAttribute('aria-label');
    };
    clearInterval(live.timer);
    refresh();
    if (m.active) live.timer = setInterval(refresh, 500);
    scroll();
  }

  const seen = new Set();               // a message can arrive live AND in the
                                        // history backfill — the id resolves it

  /* "read it out" (SPEC §9.11) — her line, in her voice, on demand. On hers
   * only, and only on a *committed* one: the socket resolves a replay out of
   * the transcript by id, so a bubble without one (your line, the accumulating
   * draft, an optimistic send) has nothing to ask for. This file draws it and
   * nothing else — js/voice.js owns the socket that answers, and says which
   * button is lit through `markSpeaking` below. */
  function speakButton(m, her) {
    if (!her || !m.id || !m.text) return '';
    return `<button type="button" class="msg-speak" data-message-id="${esc(m.id)}"` +
           ' title="read it out" aria-label="read it out">' +
           '<svg aria-hidden="true" viewBox="0 0 24 24">' +
           '<path d="M4 10v4h3l4 3V7l-4 3H4zM15.4 9.3a4 4 0 0 1 0 5.4"/>' +
           '</svg></button>';
  }

  /** Which line the voice socket is reading, and how far along it is:
   *  `waiting` while her voice loads and the ask is in flight, `speaking` once
   *  audio is arriving, `''` when it is over. One at a time by construction —
   *  she has one mouth — so this clears every other button before lighting one. */
  function markSpeaking(messageId, state) {
    if (!messages) return;
    // One pass over the buttons rather than an attribute selector: `CSS.escape`
    // is the only correct way to build one out of an id, and `CSS` is not a
    // global everywhere this runs (WebKitGTK under pywebview — the same reason
    // js/controls.js never touches a bare `localStorage`).
    for (const el of messages.querySelectorAll('.msg-speak')) {
      const lit = state && el.dataset.messageId === messageId;
      el.classList.toggle('waiting', lit && state === 'waiting');
      el.classList.toggle('speaking', lit && state === 'speaking');
      el.title = !lit ? 'read it out'
        : (state === 'waiting' ? 'getting her voice…' : 'stop reading it');
      el.setAttribute('aria-label', el.title);
    }
  }

  /* 👍/👎 (SPEC §37) — what you thought of one of her replies, for the corpus
   * export; she never hears it. Drawn only where the host said a line can be
   * rated: `rateable` on the line itself (history, or a voice reply filed
   * before it was drawn) or a `rating` event naming it (a text reply, filed a
   * moment after). A greeting, a reach-out or a selfie has no record to join
   * a rating to, and guessing from `proactive` here would offer a button the
   * host then refuses. */
  const ratings = new Map();            // id -> thumbs, the bus's latest word

  const THUMB_UP = '<path d="M7 11v10H4a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1h3z' +
    'M7 11l4-8a2.5 2.5 0 0 1 2.5 2.5V9h5.2a2 2 0 0 1 2 2.3l-1.2 8a2 2 0 0 1-2 1.7H7"/>';
  const THUMB_DOWN = '<path d="M17 13V3h3a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-3z' +
    'M17 13l-4 8a2.5 2.5 0 0 1-2.5-2.5V15H5.3a2 2 0 0 1-2-2.3l1.2-8a2 2 0 0 1 2-1.7H17"/>';

  function rateControl(id, thumbs) {
    const button = (value, label, path) =>
      `<button type="button" data-thumbs="${value}" title="${label}"` +
      ` aria-label="${label}" aria-pressed="${thumbs === value}">` +
      `<svg aria-hidden="true" viewBox="0 0 24 24">${path}</svg></button>`;
    return `<span class="msg-rate${thumbs ? ' rated' : ''}" data-message-id="${esc(id)}"` +
           ` data-thumbs="${thumbs}">` +
           button(1, 'a good reply', THUMB_UP) +
           button(-1, 'not a good reply', THUMB_DOWN) + '</span>';
  }

  function rateButtons(m, her) {
    if (!her || !m.id) return '';
    if (ratings.has(m.id)) return rateControl(m.id, ratings.get(m.id));
    return m.rateable ? rateControl(m.id, m.thumbs || 0) : '';
  }

  /** Show `thumbs` on one line of hers, drawing the control if the line did not
   *  have one yet — the text turn's order, where the line lands first and the
   *  word that it can be rated arrives once the turn is filed. */
  function applyRating(id, thumbs) {
    ratings.set(id, thumbs);
    if (!messages) return;
    const div = [...messages.querySelectorAll('.msg.her')]
      .find((el) => el.dataset.messageId === id);
    if (!div) return;                   // not drawn yet: painted from the map
    const group = div.querySelector('.msg-rate');
    if (!group) {
      div.querySelector('.who')?.insertAdjacentHTML('beforeend', rateControl(id, thumbs));
      return;
    }
    group.dataset.thumbs = String(thumbs);
    group.classList.toggle('rated', thumbs !== 0);
    for (const b of group.querySelectorAll('button')) {
      b.setAttribute('aria-pressed', String(Number(b.dataset.thumbs) === thumbs));
    }
  }

  function receiveRating(m) {
    const thumbs = Number(m.thumbs);
    if (!m.id || ![1, -1, 0].includes(thumbs)) return;
    applyRating(m.id, thumbs);
  }

  /** Press a thumb: the same one again takes it back. Shown at once and put
   *  back if the host refuses — a rating you pressed and then silently lost is
   *  worse than one that visibly did not take. */
  async function rate(button) {
    const group = button.closest('.msg-rate');
    const id = group?.dataset.messageId;
    if (!id || group.dataset.busy) return;
    const was = Number(group.dataset.thumbs || 0);
    const want = Number(button.dataset.thumbs);
    const next = was === want ? 0 : want;
    group.dataset.busy = '1';
    group.classList.remove('failed');
    applyRating(id, next);
    try {
      const r = await fetch(apiPath('/api/rate'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, thumbs: next }),
      });
      if (!r.ok) throw new Error(String(r.status));
    } catch {
      applyRating(id, was);
      group.classList.add('failed');
      group.title = "couldn't save that rating — try again";
    } finally {
      delete group.dataset.busy;
    }
  }

  /* ‹ 2/3 › (SPEC §39) — another reply in the place of her last one. The host
   * says which line can still be redone (`regenerable`) and, once you have
   * gone on from it, says it no longer can; this draws what it is told. ↻
   * past the last reply asks her for a new one — through the composer, which
   * locks and offers Stop as it does for any turn (voice.js) — and the new
   * reply streams *into* her line as drafts tagged `again`, then lands there
   * as a `swipe` event. */
  const swipeState = new Map();         // id -> {swipe, swipes, regenerable}
  const againLines = new Map();         // id -> the line as it was, while redone
  const againAsked = new Map();         // client id -> line id, redos asked here
  let busy = false;                     // the composer has a request in flight
  // …or a new line is arriving under it (a reply, a greeting — from any room):
  // a redo pressed now would only be refused once that line lands
  const held = () => busy || Boolean(draftEl);

  const REDO = '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/>';

  function swipeOf(m) {
    const known = swipeState.get(m.id) || {};
    return {
      swipe: Number(known.swipe ?? m.swipe ?? 0),
      swipes: Number(known.swipes ?? m.swipes ?? 1),
      regenerable: Boolean(known.regenerable ?? m.regenerable),
    };
  }

  function swipeControl(m, her) {
    if (!her || !m.id) return '';
    const { swipe, swipes, regenerable } = swipeOf(m);
    if (!regenerable) return '';
    const button = (dir, label, inner, disabled = false) =>
      `<button type="button" data-dir="${dir}" title="${label}" aria-label="${label}"` +
      `${disabled || held() ? ' disabled' : ''}>${inner}</button>`;
    const last = swipe >= swipes - 1;
    let html = '';
    if (swipes > 1) {
      html += button('prev', 'her earlier reply', '‹', swipe <= 0) +
              `<span class="count">${swipe + 1}/${swipes}</span>`;
    }
    html += last
      ? button('again', 'ask her for another reply',
               `<svg aria-hidden="true" viewBox="0 0 24 24">${REDO}</svg>`)
      : button('next', 'her next reply', '›');
    return `<span class="msg-swipe${swipes > 1 ? ' several' : ''}"` +
           ` data-message-id="${esc(m.id)}" data-swipe="${swipe}"` +
           ` data-swipes="${swipes}">${html}</span>`;
  }

  function lineOf(id) {
    return messages && [...messages.querySelectorAll('.msg.her')]
      .find((el) => el.dataset.messageId === id);
  }

  /** Her line as the host says it stands now: which reply of how many, whether
   *  it can still be redone, and the thumb on *that* reply — a rating belongs
   *  to a reply, so a swipe changes which one shows. */
  function receiveSwipe(m) {
    if (!m.id) return;
    const div = lineOf(m.id);
    const had = Number(swipeState.get(m.id)?.swipes ||
                       div?.querySelector('.msg-swipe')?.dataset.swipes || 1);
    swipeState.set(m.id, { swipe: m.swipe ?? 0, swipes: m.swipes ?? 1,
                           regenerable: Boolean(m.regenerable) });
    if (m.rateable) ratings.set(m.id, Number(m.thumbs || 0));
    else ratings.delete(m.id);
    // a reply more than this line had is the redo that was streaming into it
    // — asked for here or in another room — arriving for good
    if (Number(m.swipes || 1) > had) {
      startThought(m.reasoning?.id);
      againLines.delete(m.id);
      for (const [clientId, id] of againAsked) if (id === m.id) againAsked.delete(clientId);
    }
    if (!div) return;
    paint(div, { ...m, role: 'assistant' }, true);
    scroll();
  }

  /** Put the control's buttons in the state the line and the composer allow. */
  function settleControl(group) {
    if (!group) return;
    for (const b of group.querySelectorAll('button')) {
      b.disabled = held() || Boolean(group.dataset.busy) ||
        (b.dataset.dir === 'prev' && Number(group.dataset.swipe) <= 0);
    }
  }

  /** The composer took or released a request (voice.js): a redo or a switch
   *  waits for it, as a second line typed would. */
  function setBusy(on) {
    busy = Boolean(on);
    // No turn in flight means no draft is being written: whatever is still in
    // the bubble is the tail of one that has already committed (its commit can
    // land by a path that never calls addMsg — a recovery, a deduped line), and
    // leaving it there reads as her answer arriving twice.
    if (!busy) dropDraft();
    settleControls();
  }

  function settleControls() {
    if (!messages) return;
    for (const group of messages.querySelectorAll('.msg-swipe')) settleControl(group);
    for (const b of messages.querySelectorAll('.msg-retry button')) b.disabled = held();
  }

  function markFailed(id, why) {
    const group = lineOf(id)?.querySelector('.msg-swipe');
    if (!group) return;
    group.classList.add('failed');
    group.title = why;
  }

  /* A line of yours that never got its answer (SPEC §2.6): her turn on it
   * broke, was stopped, or came back empty. It stays — you said it — wearing
   * its receipt and two buttons: send it again (a fresh turn at the bottom,
   * through the composer, which takes the old line off as the new one lands)
   * or delete it. The host says which lines these are — live with an
   * `unanswered` event to every room, and on the history row after a reload —
   * so the buttons are the same in every room and survive a refresh. */
  const unansweredIds = new Set();
  const resendOf = new Map();           // client id -> the line it sends again

  function retryControl() {
    const off = held() ? ' disabled' : '';
    return '<span class="msg-retry">' +
      `<button type="button" data-act="resend" title="send it again"${off}>` +
      `<svg aria-hidden="true" viewBox="0 0 24 24">${REDO}</svg>resend</button>` +
      `<button type="button" data-act="discard" title="delete this line"${off}>× delete</button>` +
      '</span>';
  }

  function isUnanswered(m, her) {
    return !her && m.role !== 'tool' && m.role !== 'ask'
      && Boolean(m.unanswered || (m.id && unansweredIds.has(m.id)));
  }

  /** Put the receipt and the buttons on a line already drawn. */
  function markUnanswered(div, reason = 'no reply') {
    div.classList.remove('pending');
    div.classList.add('failed');
    const who = div.querySelector('.who');
    if (!who) return;
    let receipt = who.querySelector('.receipt');
    if (!receipt) {
      receipt = document.createElement('em');
      receipt.className = 'receipt';
      who.insertBefore(receipt, who.childNodes[1] || null);
    }
    // a reason already said stands ("stopped", "not received"); a line that
    // merely looked delivered now says what became of it
    if (['', 'received', 'sending…'].includes(receipt.textContent)) receipt.textContent = reason;
    if (!who.querySelector('.msg-retry')) who.insertAdjacentHTML('beforeend', retryControl());
  }

  function yourLine(id) {
    return messages && [...messages.querySelectorAll('.msg.you')]
      .find((el) => el.dataset.messageId === id);
  }

  function receiveUnanswered(m) {
    if (!m?.id) return;
    unansweredIds.add(m.id);
    const div = yourLine(m.id);
    if (div) markUnanswered(div);
  }

  function removeLine(id) {
    unansweredIds.delete(id);
    for (const el of messages ? [...messages.querySelectorAll('.msg')] : []) {
      if (el.dataset.messageId === id) el.remove();
    }
  }

  /** voice.js is sending this line again under this request id. */
  function beginResend(clientId, id) {
    resendOf.set(clientId, id);
  }

  async function retry(button) {
    const div = button.closest('.msg');
    if (!div || held() || button.disabled) return;
    const id = div.dataset.messageId;
    const said = div.dataset.said || '';
    if (button.dataset.act === 'resend') {
      if (id) window.WorldVoice?.resend?.(id, said, div.dataset.image || undefined);
      // never reached the host: there is nothing there to replace, so it is
      // simply said again, the way you would retype it
      else if (window.WorldVoice?.send?.(said)) div.remove();
      return;
    }
    if (!id) { div.remove(); return; }
    // deleting is the one press here that cannot be taken back: the second
    // press means it, and the first lapses on its own
    if (button.dataset.armed !== '1') {
      button.dataset.armed = '1';
      button.textContent = 'delete?';
      setTimeout(() => {
        if (button.isConnected && button.dataset.armed === '1') {
          delete button.dataset.armed;
          button.textContent = '× delete';
        }
      }, 4000);
      return;
    }
    button.disabled = true;
    try {
      const r = await fetch(apiPath('/api/chat/discard'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id }),
      });
      if (!r.ok) {
        let why = '';
        try { why = (await r.json()).detail || ''; } catch { /* not json */ }
        throw new Error(why || String(r.status));
      }
      removeLine(id);                     // the event may be late
    } catch (err) {
      button.disabled = false;
      delete button.dataset.armed;
      button.textContent = '× delete';
      button.title = "couldn't delete it" + (err?.message ? ` — ${err.message}` : '');
      button.closest('.msg-retry')?.classList.add('failed');
    }
  }

  /** Her line, being said again: the words arriving so far in place of the
   *  reply they replace, or — before the first of them — that reply dimmed
   *  under "· …". What it was is kept to put back if the redo goes nowhere. */
  function againDraft(id, text) {
    const div = lineOf(id);
    if (!div) return;
    // a redo streams into her line, so the dots come down with its first
    // draft too — not only at the commit (SPEC §2.6, §39.5)
    dropTyping();
    if (!againLines.has(id)) {
      againLines.set(id, { html: div.innerHTML, cls: div.className });
    }
    if (text) {
      div.className = 'msg her draft';
      div.innerHTML = `<span class="who">${herName()} · …</span>` + esc(text);
    } else if (!div.classList.contains('draft')) {
      // the head a draft wears, over the reply it is about to replace
      const was = document.createElement('div');
      was.innerHTML = againLines.get(id).html;
      was.querySelector('.who')?.remove();
      div.className = 'msg her regenerating';
      div.innerHTML = `<span class="who">${herName()} · …</span>` +
        `<div class="was">${was.innerHTML}</div>`;
    }
    scroll();
  }

  /** The redo went nowhere: the line as it was before it began. */
  function releaseLine(id) {
    const was = againLines.get(id);
    againLines.delete(id);
    const div = lineOf(id);
    if (!was || !div) return;
    div.className = was.cls;
    div.innerHTML = was.html;
    settleControl(div.querySelector('.msg-swipe'));
  }

  /** voice.js is asking for a redo of this line under this request id. */
  function beginAgain(id, clientId) {
    againAsked.set(clientId, id);
    againDraft(id, '');
  }

  async function swipeTo(button) {
    const group = button.closest('.msg-swipe');
    const id = group?.dataset.messageId;
    if (!id || group.dataset.busy || held()) return;
    const dir = button.dataset.dir;
    if (dir === 'again') {
      // a turn, so the composer runs it — and draws it as one
      window.WorldVoice?.regenerate?.(id);
      return;
    }
    const at = Number(group.dataset.swipe || 0);
    group.dataset.busy = '1';
    group.classList.remove('failed');
    settleControl(group);
    try {
      const r = await fetch(apiPath('/api/swipe'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id, swipe: at + (dir === 'prev' ? -1 : 1) }),
      });
      if (!r.ok) {
        let why = '';
        try { why = (await r.json()).detail || ''; } catch { /* not json */ }
        throw new Error(why || String(r.status));
      }
      const data = await r.json();
      if (data.message) receiveSwipe(data.message);   // the event may be late
    } catch (err) {
      // The host left the line as it was; put the control back and say why.
      const now = lineOf(id)?.querySelector('.msg-swipe');
      if (now) delete now.dataset.busy;
      settleControl(now);
      markFailed(id, "couldn't switch replies" + (err?.message ? ` — ${err.message}` : ''));
    }
  }

  messages?.addEventListener('click', (ev) => {
    const thumb = ev.target.closest?.('.msg-rate button');
    if (thumb) { rate(thumb); return; }
    const swiper = ev.target.closest?.('.msg-swipe button');
    if (swiper) { swipeTo(swiper); return; }
    const again = ev.target.closest?.('.msg-retry button');
    if (again) { retry(again); return; }
    const button = ev.target.closest?.('.msg-speak');
    if (button) window.WorldVoice?.speak?.(button.dataset.messageId);
  });

  // A path on her desk, named in the line (SPEC §2.6). Slash plus a known
  // suffix, optionally `workspace/` or `fs://workspace/` — not a URL, and not a
  // bare filename, which is how `README.md` in passing stays ordinary words.
  function deskPath(raw) {
    return String(raw || '').replace(/\\/g, '/')
      .replace(/^fs:\/\/workspace\//i, '')
      .replace(/^workspace\//i, '');
  }

  /* Markdown for her committed lines (SPEC §2.6) — a bounded subset, and the
   * bound is the point. The transcript is the one place where what she wrote
   * becomes DOM, so this is not a library plus a sanitiser: it escapes first,
   * never emits raw HTML, only links to http(s), and covers what her lines
   * actually use — paragraphs (single newlines kept: three lines are three
   * bubbles), emphasis, inline and fenced code, lists, quotes, headings, rules.
   *
   * Drafts never see this: a path still being spoken is not a pointer yet, and
   * half a `**bold**` is not emphasis (§2.6). Nothing nests either — emphasis
   * inside a link, a list inside a quote — because a subset that half-works is
   * worse than one whose edges are visible. A desk path is still a control, and
   * is only recognised outside code. */
  // Slash plus a known suffix, optionally `workspace/` or `fs://workspace/` —
  // not a URL, and not a bare filename, which is how `README.md` in passing
  // stays ordinary words.
  const DESK_FILE = /(?<![\w./])(?:fs:\/\/)?(?:workspace\/)?(?:[A-Za-z][\w-]*\/)+[\w.-]+\.(?:md|txt|json|ya?ml|csv|html?|py|js|css)\b/gi;

  const MD_BULLET = /^\s*[-*+]\s+(.*)$/;
  const MD_ORDERED = /^\s*\d+[.)]\s+(.*)$/;
  const MD_RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
  const MD_HEADING = /^\s{0,3}(#{1,6})\s+(.*)$/;
  const MD_QUOTE = /^\s*>\s?/;
  const MD_FENCE = /^\s*```/;

  function mdInlinePattern(withDesk) {
    return new RegExp(
      '(`[^`\\n]+`)' +                        // 1 — `code`, consumed before
      '|(\\*\\*[^*\\n]+\\*\\*)' +             // 2 — **strong**
      '|(\\*[^*\\n]+\\*)' +                   // 3 — *em* (her narration too)
      '|(\\[([^\\]\\n]+)\\]\\((https?:\\/\\/[^\\s)"\'<>]+)\\))' +   // 4 — [label](url)
      (withDesk ? '|(' + DESK_FILE.source + ')' : ''),        // 5 — a desk path
      'g');
  }

  function mdInline(text, pattern, seen) {
    const re = new RegExp(pattern.source, 'g');
    let html = '';
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      html += esc(text.slice(last, m.index));
      last = m.index + m[0].length;
      if (m[1]) {
        html += `<code class="md-inline">${esc(m[1].slice(1, -1))}</code>`;
      } else if (m[2]) {
        html += `<strong>${esc(m[2].slice(2, -2))}</strong>`;
      } else if (m[3]) {
        html += `<em>${esc(m[3].slice(1, -1))}</em>`;
      } else if (m[4]) {
        // The pattern already refuses anything but http(s); this is the belt
        // to that brace, so a javascript: URL can never reach an href.
        if (!/^https?:\/\//i.test(m[6])) { html += esc(m[4]); continue; }
        html += `<a href="${esc(m[6])}" target="_blank" rel="noopener noreferrer">` +
                `${esc(m[5])}</a>`;
      } else if (m[7]) {
        const raw = m[7];
        const path = deskPath(raw);
        html += `<button type="button" class="msg-file" data-path="${esc(path)}"` +
                ` title="read ${esc(path)}" aria-expanded="false">${esc(raw)}</button>`;
        if (path && !seen.includes(path)) seen.push(path);
      } else {
        html += esc(m[0]);
      }
    }
    return html + esc(text.slice(last));
  }

  function renderMarkdown(source) {
    const lines = String(source ?? '').replace(/\r\n?/g, '\n').split('\n');
    const pattern = mdInlinePattern(true);
    const seen = [];
    const inline = (line) => mdInline(line, pattern, seen);
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      if (MD_FENCE.test(line)) {
        const code = [];
        i += 1;
        while (i < lines.length && !MD_FENCE.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1;                                  // the closing fence, or the end
        out.push(`<pre class="md-code"><code>${esc(code.join('\n'))}</code></pre>`);
        continue;
      }
      if (!line.trim()) { i += 1; continue; }
      if (MD_RULE.test(line)) { out.push('<hr class="md-rule">'); i += 1; continue; }

      const heading = MD_HEADING.exec(line);
      if (heading) {
        // A bubble is not a document: `#` starts at h3, so a heading can never
        // tower over the room it is in.
        const level = Math.min(heading[1].length + 2, 6);
        out.push(`<h${level} class="md-h">${inline(heading[2])}</h${level}>`);
        i += 1;
        continue;
      }
      if (MD_QUOTE.test(line)) {
        const quoted = [];
        while (i < lines.length && MD_QUOTE.test(lines[i])) {
          quoted.push(inline(lines[i].replace(MD_QUOTE, '')));
          i += 1;
        }
        out.push(`<blockquote class="md-quote">${quoted.join('<br>')}</blockquote>`);
        continue;
      }

      const ordered = MD_ORDERED.test(line);
      const item = ordered ? MD_ORDERED : MD_BULLET;
      if (item.test(line)) {
        const items = [];
        while (i < lines.length && item.test(lines[i])) {
          items.push(`<li>${inline(item.exec(lines[i])[1])}</li>`);
          i += 1;
        }
        out.push(ordered ? `<ol class="md-list">${items.join('')}</ol>`
                         : `<ul class="md-list">${items.join('')}</ul>`);
        continue;
      }

      const para = [];
      while (i < lines.length && lines[i].trim() &&
             !MD_FENCE.test(lines[i]) && !MD_RULE.test(lines[i]) &&
             !MD_HEADING.test(lines[i]) && !MD_QUOTE.test(lines[i]) &&
             !MD_BULLET.test(lines[i]) && !MD_ORDERED.test(lines[i])) {
        para.push(inline(lines[i]));
        i += 1;
      }
      if (!para.length) { para.push(inline(lines[i])); i += 1; }   // never stall
      out.push(`<p class="md-p">${para.join('<br>')}</p>`);
    }

    // The cards the path controls open, folded away under the line (§2.6).
    for (const path of seen) {
      out.push(`<span class="msg-file-card" data-path="${esc(path)}" hidden>` +
               `<span class="msg-file-name">${esc(path)}</span>` +
               `<span class="msg-file-body"></span></span>`);
    }
    return out.join('');
  }

  function markFileOpen(msg, path, open) {
    if (!msg) return;
    for (const el of msg.querySelectorAll('.msg-file')) {
      if (el.dataset.path === path) el.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
  }

  function herName() {
    return `<span data-char-name>${esc(charName || 'her')}</span>`;
  }

  function body(m, her, receipt = '') {
    const failed = isUnanswered(m, her);
    if (failed && (!receipt || receipt === 'received')) receipt = 'no reply';
    // Her name carries `data-char-name`, so the `hello` that brings it renames
    // the rows history drew before it arrived (they would stay "her" otherwise).
    // SPEC §40.9: peer residents carry an explicit `speaker` descriptor so their
    // lines display their own name instead of "you".
    const peerLabel = !her && m.speaker && m.speaker.is_user === false && m.speaker.name
      ? esc(m.speaker.name)
      : 'you';
    let html = `<span class="who">${her ? herName() : peerLabel}` +
               // Which initiative this was (SPEC §2.6, §15.5). A murmur is
               // said to herself, so it must not wear the greeting's label — a
               // line that reads as "she spoke first" when it was thinking aloud
               // makes the room look like it ignored her.
               (m.origin === 'murmur' ? '<em class="murmur">· murmuring to herself</em>'
                : m.proactive ? '<em>· she spoke first</em>' : '') +
               (receipt ? `<em class="receipt">${esc(receipt)}</em>` : '') +
               (m.id && m.text && !failed && peerLabel === 'you' && document.querySelector('.open-memory')
                 ? `<button class="msg-memory" data-memory="${esc(m.id)}">${her ? 'Check memory' : 'Memory'}</button>`
                 : '') +
               stamp(m.ts) + speakButton(m, her) + rateButtons(m, her) +
               swipeControl(m, her) + (failed ? retryControl() : '') + '</span>';
    if (m.image_url) {
      // Hers is a selfie (SPEC §7.6); yours is a picture you sent her (§35) —
      // same element, same lane, and only the alt text knows the difference.
      const imageUrl = httpPath(m.image_url);
      const safeImg = typeof imageUrl === 'string' && !/[\s"'<>]/.test(imageUrl)
        && ((imageUrl.startsWith('/') && !imageUrl.startsWith('//'))
            || /^https?:\/\//i.test(imageUrl));
      if (safeImg) {
        const alt = her ? 'a selfie from her' : 'a picture you sent';
        html += `<a href="${esc(imageUrl)}" target="_blank" rel="noopener">` +
                `<img class="msg-img" src="${esc(imageUrl)}" alt="${esc(alt)}"></a>`;
      }
    }
    // Only hers (SPEC §2.6): the control is for a line that names a file on
    // *her* desk. Your own words are text — a path you typed or pasted is not
    // a pointer she offered, and turning it into one would make what you said
    // into buttons you did not put there.
    // Her committed lines get the bounded markdown subset (§2.6); yours stay
    // text — a path you typed is not a pointer she offered, and neither is your
    // `**bold**`.
    if (m.text) html += her ? renderMarkdown(m.text) : esc(m.text);
    // A report a night wrote and was told to deliver (SPEC §18.2a). The line
    // above is what she said about it; this is the thing itself, folded away
    // until asked for — a page of research pasted into the transcript would
    // bury the conversation it arrived in.
    if (her && m.question_id) {
      html += `<goal-choice data-key="${esc(m.question_id)}"></goal-choice>`;
    }
    if (m.report_path) {
      html += `<span class="msg-report" data-path="${esc(m.report_path)}">` +
              `<span class="report-title">${esc(m.report_title || m.report_path)}</span>` +
              `<span class="report-meta">${esc(m.report_path)}</span>` +
              '<button type="button" class="report-open">read it</button>' +
              '<span class="report-body" hidden></span></span>';
    }
    return html;
  }

  async function loadDeskFile(target, path, missing) {
    if (target.dataset.loaded) return;
    try {
      const url = apiPath('/api/mind/workspace/file?path=' +
                          encodeURIComponent(path || ''));
      const resp = await fetch(url, { credentials: 'same-origin' });
      if (!resp.ok) throw new Error(String(resp.status));
      target.textContent = (await resp.json()).text || '(it is empty)';
    } catch {
      // The desk is the source of truth and a line is only a pointer at it, so
      // a path whose file is gone is a real state, not a bug to hide.
      target.textContent = missing;
    }
    target.dataset.loaded = '1';
  }

  // One delegated listener rather than one per card: history backfill, the
  // inbox drain and a live delivery all produce the same markup, and only this
  // survives all three without remembering to re-bind.
  messages?.addEventListener('click', async (ev) => {
    const fileBtn = ev.target.closest?.('.msg-file');
    if (fileBtn) {
      const msg = fileBtn.closest('.msg');
      const path = fileBtn.dataset.path || '';
      const card = msg && [...msg.querySelectorAll('.msg-file-card')]
        .find((el) => el.dataset.path === path);
      const target = card?.querySelector('.msg-file-body');
      if (!card || !target) return;
      if (!card.hidden) {
        card.hidden = true;
        markFileOpen(msg, path, false);
        return;
      }
      if (!target.dataset.loaded) {
        fileBtn.disabled = true;
        try {
          await loadDeskFile(target, path, "that file isn't on her desk any more.");
        } finally {
          fileBtn.disabled = false;
        }
      }
      card.hidden = false;
      markFileOpen(msg, path, true);
      scroll();
      return;
    }
    const button = ev.target.closest?.('.report-open');
    if (!button) return;
    const card = button.closest('.msg-report');
    const target = card?.querySelector('.report-body');
    if (!card || !target) return;
    if (!target.hidden) {                       // a second press folds it away
      target.hidden = true;
      button.textContent = 'read it';
      return;
    }
    if (!target.dataset.loaded) {
      button.disabled = true;
      button.textContent = 'opening…';
      try {
        await loadDeskFile(target, card.dataset.path || '',
                           "that report isn't on her desk any more.");
      } finally {
        button.disabled = false;
      }
    }
    target.hidden = false;
    button.textContent = 'fold it away';
    scroll();
  });

  /* A chip that names something she looked at (SPEC §7.3) is a control that
   * shows it in a popup, so "what has she been reading" is a click on the chip
   * rather than a trip to another tab:
   *   - a note: the note as it is now, on the lines she read. A failed call
   *     links too — what she was trying to do to a note is the case most worth
   *     a look — and a note that isn't there says so in the popup;
   *   - a web_search: the results that came back, which ride on the chip
   *     because nothing else keeps them;
   *   - a read_page: her shelf copy of the page, with the way out to it. */
  const NOTE_TOOLS = new Set(['read_note', 'write_note', 'append_note', 'edit_note',
                              'count_note_lines']);
  const isWeb = (url) => typeof url === 'string' && /^https?:\/\/[^\s"'<>]+$/i.test(url);

  // What a chip opens, or null. The host sends `note`/`lines`, `results`/
  // `query` and `url`; a note or page chip from before it did still names its
  // target in its text — unless that was clipped, and a clipped path is not one
  // to fetch. An older search chip has nothing to show and stays text.
  function peekOf(m) {
    const parts = String(m.text || '').split(' · ');
    const named = parts.length >= 2 && parts[0] === m.tool && parts[1] && !parts[1].endsWith('…')
      ? parts[1] : '';
    if (typeof m.note === 'string' && m.note) {
      return { kind: 'note', path: m.note, lines: Array.isArray(m.lines) ? m.lines : null };
    }
    if (NOTE_TOOLS.has(m.tool) && named) {
      const span = /^lines (\d+)–(\d+)/.exec(parts[2] || '') || /^from line (\d+)/.exec(parts[2] || '');
      return { kind: 'note', path: named,
               lines: span ? [Number(span[1]), Number(span[2] || 0)] : null };
    }
    if (m.tool === 'web_search' && Array.isArray(m.results) && m.results.length) {
      return { kind: 'search', query: m.query || named || '', results: m.results };
    }
    if (m.tool === 'read_page') {
      const url = isWeb(m.url) ? m.url : isWeb(named) ? named : '';
      if (url) return { kind: 'page', url };
    }
    return null;
  }

  // What each control opens, by the key on its button — a search's rows are
  // too much to carry in an attribute, and this is the one place that reads it.
  const peeks = new Map();
  let peekKeys = 0;

  // The chip's words, with the target segment as the button when there is one.
  function chipLabel(m, peek) {
    const text = m.text || m.tool || '';
    const parts = text.split(' · ');
    if (!peek || parts.length < 2 || parts[0] !== m.tool) return esc(text);
    const key = `p${++peekKeys}`;
    peeks.set(key, peek);
    const title = peek.kind === 'note' ? `open ${peek.path}`
      : peek.kind === 'search' ? 'see what came back' : 'see the page she read';
    const note = peek.kind === 'note' ? ` data-note="${esc(peek.path)}"` : '';
    return `${esc(parts[0])} · <button type="button" class="tool-file" data-peek="${key}"` +
      `${note} title="${esc(title)}">${esc(parts[1])}</button>` +
      (parts.length > 2 ? esc(' · ' + parts.slice(2).join(' · ')) : '');
  }

  let peek = null;
  let peekSerial = 0;

  function peekDialog() {
    if (peek) return peek;
    peek = document.createElement('dialog');
    peek.className = 'note-peek';
    peek.setAttribute('aria-labelledby', 'note-peek-path');
    peek.innerHTML =
      '<div class="note-peek-frame">' +
        '<div class="note-peek-head">' +
          '<span class="note-peek-path" id="note-peek-path"></span>' +
          '<span class="note-peek-span"></span>' +
          '<button type="button" class="note-peek-x" aria-label="close"></button>' +
        '</div>' +
        '<div class="note-peek-body" tabindex="0"></div>' +
        '<div class="note-peek-foot"></div>' +
      '</div>';
    peek.querySelector('.note-peek-x').addEventListener('click', () => peek.close());
    // a press on the backdrop is a press on the <dialog> itself; the frame
    // covers everything inside it
    peek.addEventListener('click', (ev) => { if (ev.target === peek) peek.close(); });
    document.body.appendChild(peek);
    return peek;
  }

  function escLine(s) {
    return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  // A way out to the web: a new tab, telling the page nothing about this one.
  function outLink(url, label, cls = '') {
    return isWeb(url)
      ? `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`
      : `<span class="${cls}">${esc(label)}</span>`;
  }

  // Open the popup with a title, and hand back the parts a kind fills in —
  // plus `stale()`, true once another chip has been opened over this one.
  function showPeek(title, foot) {
    const dlg = peekDialog();
    const token = ++peekSerial;
    const parts = { body: dlg.querySelector('.note-peek-body'),
                    sub: dlg.querySelector('.note-peek-span'),
                    title: dlg.querySelector('.note-peek-path'),
                    stale: () => token !== peekSerial };
    parts.title.textContent = title;
    parts.sub.innerHTML = '';
    dlg.querySelector('.note-peek-foot').textContent = foot;
    parts.body.innerHTML = '<p class="note-peek-status">opening…</p>';
    parts.body.scrollTop = 0;
    if (!dlg.open) {
      if (typeof dlg.showModal === 'function') dlg.showModal();
      else dlg.setAttribute('open', '');
    }
    return parts;
  }

  async function getJson(path) {
    const resp = await fetch(apiPath(path), { credentials: 'same-origin', cache: 'no-store' });
    if (!resp.ok) throw new Error(String(resp.status));
    return resp.json();
  }

  async function openNote({ path, lines }) {
    const { body, sub, stale } = showPeek(path, 'her desk, as it is now — it may have changed since');
    let text;
    try {
      text = (await getJson('/api/mind/workspace/file?path=' + encodeURIComponent(path))).text ?? '';
    } catch {
      if (stale()) return;
      // a chip is a record of a call, and the note it named can be gone since
      body.innerHTML = '<p class="note-peek-status">that note isn\'t on her desk any more.</p>';
      return;
    }
    if (stale()) return;
    if (!text) {
      body.innerHTML = '<p class="note-peek-status">(it is empty)</p>';
      return;
    }
    const rows = text.replace(/\n$/, '').split('\n');
    const first = lines ? Math.max(1, lines[0]) : 0;
    const last = lines ? (lines[1] || rows.length) : 0;
    sub.textContent = lines
      ? `she read lines ${first}–${Math.min(last, rows.length)} of ${rows.length}`
      : `${rows.length} line${rows.length === 1 ? '' : 's'}`;
    body.innerHTML = rows.map((row, i) => {
      const n = i + 1;
      const read = lines && n >= first && n <= last ? ' read' : '';
      return `<div class="note-peek-line${read}"><span class="note-peek-n">${n}</span>` +
        `<span class="note-peek-t">${escLine(row) || ' '}</span></div>`;
    }).join('');
    const mark = body.querySelector('.note-peek-line.read');
    body.scrollTop = mark ? Math.max(0, mark.offsetTop - body.clientHeight / 4) : 0;
  }

  function openSearch({ query, results }) {
    const { body, sub } = showPeek(query ? `“${query}”` : 'her search',
                                   'what her search returned, kept when she made it');
    sub.textContent = `${results.length} result${results.length === 1 ? '' : 's'} came back`;
    body.innerHTML = '<ol class="peek-results">' + results.map((row) =>
      '<li>' + outLink(row.url, row.title || row.url, 'peek-result-title') +
      `<span class="peek-result-url">${esc(row.url)}</span>` +
      (row.snippet ? `<p class="peek-result-snippet">${esc(row.snippet)}</p>` : '') +
      '</li>').join('') + '</ol>';
  }

  // The shelf copy's header (world/research.py `as_document`): `# title`, then
  // `Source:` and `Retrieved:` lines, then the page.
  function shelfPage(text) {
    const page = { title: '', retrieved: '', body: text };
    const head = /^# (.*)\n\n(?:Source: .*\n)?(?:Retrieved: (.*)\n)?\n?/.exec(text);
    if (head) {
      page.title = head[1].trim();
      page.retrieved = (head[2] || '').trim();
      page.body = text.slice(head[0].length);
    }
    return page;
  }

  async function openPage({ url }) {
    const { body, sub, title, stale } = showPeek(url, 'her shelf copy of the page');
    sub.innerHTML = outLink(url, 'open the page ↗', 'peek-out');
    let text;
    try {
      text = (await getJson('/api/mind/research/page?url=' + encodeURIComponent(url))).text ?? '';
    } catch {
      if (stale()) return;
      // read is not the same as kept: with no mind running there is no shelf,
      // and a page is filed a moment after the turn that read it
      body.innerHTML = '<p class="note-peek-status">this page isn\'t on her shelf — ' +
        'she read it without keeping a copy. The link above is the page itself.</p>';
      return;
    }
    if (stale()) return;
    const page = shelfPage(text);
    if (page.title) title.textContent = page.title;
    if (page.retrieved) {
      peek.querySelector('.note-peek-foot').textContent =
        `her shelf copy of the page, kept ${page.retrieved.replace('T', ' ')}`;
    }
    body.innerHTML = `<div class="peek-prose">${escLine(page.body.trim()) || '(no text was kept)'}</div>`;
  }

  // Any document on her shelf, by its file name — what the inner-life panel's
  // shelf list opens (web/js/mind.js). A page she read carries the shelf-copy
  // header and gets the same title and way out as a `read_page` chip; a
  // document you gave her is shown as it is.
  async function openShelfDoc(name) {
    const { body, sub, title, stale } = showPeek(name, 'on her shelf, as it is now');
    let doc;
    try {
      doc = await getJson('/api/mind/research/file?name=' + encodeURIComponent(name));
    } catch {
      if (stale()) return;
      body.innerHTML = '<p class="note-peek-status">that document isn\'t on her shelf any more.</p>';
      return;
    }
    if (stale()) return;
    const text = doc.text ?? '';
    const source = /^# .*\n\nSource: (\S+)\n/.exec(text)?.[1] || '';
    let shown = text;
    if (source) {
      const page = shelfPage(text);
      if (page.title) title.textContent = page.title;
      if (isWeb(source)) sub.innerHTML = outLink(source, 'open the page ↗', 'peek-out');
      if (page.retrieved) {
        peek.querySelector('.note-peek-foot').textContent =
          `her shelf copy of the page, kept ${page.retrieved.replace('T', ' ')}`;
      }
      shown = page.body;
    }
    body.innerHTML = `<div class="peek-prose">${escLine(shown.trim()) || '(it is empty)'}</div>`;
  }

  messages?.addEventListener('click', (ev) => {
    const btn = ev.target.closest?.('.tool-file');
    const what = btn && peeks.get(btn.dataset.peek);
    if (!what) return;
    if (what.kind === 'note') openNote(what);
    else if (what.kind === 'search') openSearch(what);
    else openPage(what);
  });

  /* One bubble's classes and contents, wherever it is going to live: the live
   * append below, the optimistic line it lands on, and a restored one prepended
   * above the column all draw the same thing.
   *
   * `.unheard` marks a line you were *not* here for, which is why it is keyed on
   * the inbox snapshot taken at page load rather than on the event's own
   * `unheard` flag: a line arriving live is one you are watching arrive, and
   * captioning that "while you were away" would be a lie about the last second. */
  function paint(div, m, her, receipt = '') {
    if (m.role === 'ask') return paintAsk(div, m);
    // A hand she used (SPEC §7.3): a chip, not a bubble. `background` is one she
    // used working on her own rather than in something she said to you.
    if (m.role === 'tool') {
      const refused = m.verdict && m.verdict !== 'ok';
      div.className = 'msg tool' + (m.background ? ' background' : '')
        + (refused ? ' refused' : '');
      if (m.id) div.dataset.messageId = m.id;
      if (m.ts) div.dataset.ts = m.ts;
      const said = refused ? ` · ${m.verdict}${m.why ? ` (${m.why})` : ''}` : '';
      div.innerHTML = `<span class="tool-chip" title="${esc(m.tool || '')}">` +
        `<span class="tool-mark" aria-hidden="true">⚙</span>` +
        `${chipLabel(m, peekOf(m))}${esc(said)}${stamp(m.ts)}</span>`;
      return div;
    }
    if (m.unanswered && m.id && !her) unansweredIds.add(m.id);
    div.className = 'msg ' + (her ? 'her' : 'you') + (m.proactive ? ' proactive' : '')
      + (m.id && unheard.has(m.id) ? ' unheard' : '')
      + (isUnanswered(m, her) ? ' failed' : '');
    // what a resend says again: your words and picture, as you sent them
    if (!her) {
      div.dataset.said = m.text || '';
      if (m.image_url) div.dataset.image = m.image_url; else delete div.dataset.image;
    }
    delete div.dataset.clientId;
    // …but not out of reach. `clientId` is addMsg's adoption handle and has to
    // stop matching once this line is committed, or the next message carrying
    // the same id would adopt the div a second time. A turn can still fail
    // after its user line lands, though, and failPending has to find the line
    // it belongs to — so the id survives under a key only that lookup reads.
    if (!her && m.client_id) div.dataset.sentId = m.client_id;
    // the transcript id on the bubble, so the walk back can find the one line
    // it is anchored on without keeping a second map of the column
    if (m.id) div.dataset.messageId = m.id;
    if (m.ts) div.dataset.ts = m.ts;
    const previous = div.querySelector('.msg-thought');
    div.innerHTML = body(m, her, receipt);
    if (her && m.reasoning?.id) {
      // A rating/swipe update on the same variant must not close the panel.
      const panel = previous?.dataset.reasoning === m.reasoning.id
        ? previous : disclosure(m.reasoning);
      div.querySelector('.who').after(panel);
    }
    return div;
  }

  /* Where a committed line goes: after the last one said no later than it, not
   * merely at the bottom. Lines reach this page by three roads — the opening
   * backfill, the live stream, a reconnect's catch-up — and they do not arrive
   * in the order they were said: your line is confirmed the instant you send
   * it, while the history above it may still be in flight, and a backfill that
   * outlives the failsafe lands after live lines it predates. Appending put
   * older lines under newer ones.
   *
   * Rows with no `ts` — a line still sending, her draft, the "while you were
   * away" rule, the walk-back button — are stepped over rather than compared:
   * they mark a place in the column, not a moment. The common case, a line newer
   * than everything drawn, still costs one comparison. `ts` is compared as a
   * string, as merge() does: the host writes one ISO format throughout. */
  /* Something only you can answer, in the column as well as the inner-life
   * panel (SPEC §41.7, §23.2): a block stage parked for your OK, or an edit to
   * who she is that she queued. A row of its own (`role: "ask"`), so a reload
   * draws it; once answered — here, in the panel, on the mind page — it says
   * what you said instead of offering the buttons again. Never a bubble: she
   * did not say it, and it never reaches a prompt. */
  const asks = new Map();               // message id → the row, for its answer
  const askNotes = new Map();           // message id → "saying yes…" / an error

  function askAnswerText(ask, answer) {
    const kind = ask.kind === 'block' ? 'stage' : 'edit';
    if (answer.outcome === 'yes') {
      if (ask.kind === 'block') return `you said yes — ${ask.to}`;
      return answer.revised ? 'you approved your own version of it' : 'you approved it';
    }
    if (answer.outcome === 'no') {
      return ask.kind === 'block' ? `you said not yet — still ${ask.from || 'where she was'}`
                                  : 'you said no';
    }
    return `no longer waiting — this ${kind} was settled another way`;
  }

  function paintAsk(div, m) {
    asks.set(m.id, m);
    const ask = m.ask || {};
    const answered = m.answer && typeof m.answer === 'object';
    div.className = 'msg ask' + (answered ? ' settled' : '');
    if (m.id) div.dataset.messageId = m.id;
    if (m.ts) div.dataset.ts = m.ts;
    let body;
    if (ask.kind === 'block') {
      const quotes = (ask.evidence || []).map((q) => `<li>“${esc(q)}”</li>`).join('');
      body = `<p><b>${esc(ask.title || ask.block)}</b>: she thinks she has reached ` +
        `<b>${esc(ask.to)}</b>${ask.from ? ` (from ${esc(ask.from)})` : ''}. Here’s why.</p>` +
        (quotes ? `<ul class="ask-quotes">${quotes}</ul>` : '');
    } else {
      const what = ask.block
        ? `a block of her own, <b>${esc(ask.block)}</b>`
        : `a change to <b>${esc(String(ask.surface || '').split('/').pop())}</b>`;
      const diff = (ask.diff || []).map((line) => {
        const cls = line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : '';
        return `<span class="${cls}">${esc(line)}</span>`;
      }).join('\n');
      body = `<p>She’d like ${what}${ask.reason ? ` — ${esc(ask.reason)}` : ''}.</p>` +
        (diff ? `<details class="ask-diff"><summary>what changes</summary>` +
                `<pre>${diff}</pre></details>` : '');
    }
    const yes = 'approve';
    const no = ask.kind === 'block' ? 'not yet' : 'reject';
    const note = askNotes.get(m.id);
    const foot = answered
      ? `<p class="ask-answer">${esc(askAnswerText(ask, m.answer))}</p>`
      : `<div class="ask-actions">` +
        `<button type="button" class="ask-yes" data-ask-answer="yes"${note?.busy ? ' disabled' : ''}>${yes}</button>` +
        `<button type="button" class="ask-no" data-ask-answer="no"${note?.busy ? ' disabled' : ''}>${no}</button>` +
        (note ? `<span class="ask-note${note.error ? ' error' : ''}">${esc(note.text)}</span>` : '') +
        `</div>`;
    div.innerHTML = `<div class="ask-card"><p class="ask-head">she asks${stamp(m.ts)}</p>` +
      `${body}${foot}</div>`;
    return div;
  }

  function repaintAsk(id) {
    const m = asks.get(id);
    const div = m && messages && [...messages.querySelectorAll('.msg.ask')]
      .find((el) => el.dataset.messageId === id);
    if (div) paintAsk(div, m);
  }

  function settleAsk(id, answer) {
    const m = asks.get(id);
    if (!m || !answer) return;
    m.answer = answer;
    askNotes.delete(id);
    repaintAsk(id);
  }

  // Your answer goes the way the panel's does: a parked stage to its block's
  // route, which applies it at once; an edit to the self-edit route, which
  // her next tick applies. Either way the row changes when `ask_settled`
  // arrives — in this room and every other one open.
  messages?.addEventListener('click', async (ev) => {
    const button = ev.target.closest?.('button[data-ask-answer]');
    const div = button?.closest('.msg.ask');
    const m = div && asks.get(div.dataset.messageId);
    if (!m || button.disabled || m.answer) return;
    const ask = m.ask || {};
    const approve = button.dataset.askAnswer === 'yes';
    askNotes.set(m.id, { busy: true, text: approve ? 'saying yes…' : 'saying no…' });
    repaintAsk(m.id);
    const url = ask.kind === 'block'
      ? `/api/mind/blocks/${encodeURIComponent(ask.block || '')}/pending`
      : `/api/mind/edits/${encodeURIComponent(ask.ref || '')}`;
    let why = '';
    try {
      await runtimeReady;
      // A stage is named by the question you were shown, not by its block:
      // a run may have parked another one since, and this answer is not to
      // that one — the host refuses it (409) rather than deciding it. An
      // edit's id is already in its URL.
      const r = await fetch(apiPath(url), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(ask.kind === 'block' ? { approve, ref: ask.ref } : { approve }),
      });
      if (r.ok) {
        // an edit lands on her next tick (the ruling wakes her); until it
        // does, say so rather than look as if nothing happened
        if (!m.answer && ask.kind !== 'block') {
          askNotes.set(m.id, { busy: true, text: 'sent — it lands on her next tick' });
          repaintAsk(m.id);
        }
        return;
      }
      try { why = (await r.json()).detail || ''; } catch { /* not json */ }
      // the routes say why (a stale edit says how to fix it); a bare 404 is
      // an answer that landed from somewhere else first
      if (!why && r.status === 404) why = 'already answered';
    } catch {
      why = 'no answer from her';
    }
    if (!m.answer) {
      askNotes.set(m.id, { busy: false, error: true, text: why || "that didn't take" });
      repaintAsk(m.id);
    }
  });

  function placeInOrder(div, ts) {
    if (ts) {
      let first = null;
      for (let el = messages.lastElementChild; el; el = el.previousElementSibling) {
        const at = el.dataset?.ts;
        if (!at) continue;
        if (at <= ts) {
          // Right after it — and so *above* any line of yours still sending or
          // queued below it. That line has no stamp yet because the host has
          // not taken it: the host stamps a line when its turn takes the lock,
          // so whatever is committed while yours waits was said before it, in
          // this room or another (§2.6). Stepping past it drew her reply to
          // another tab under the line you had not yet been able to say.
          messages.insertBefore(div, el.nextElementSibling);   // null appends
          return;
        }
        first = el;
      }
      if (first) { messages.insertBefore(div, first); return; }
    }
    messages.insertBefore(div, typingEl || draftAnchor() || firstQueued());
  }

  /** The first line of yours still waiting in the composer's queue (§2.6), or
   *  null. It has not been said yet, so her lines, her draft and her typing
   *  dots all go above it until it leaves the queue. */
  function firstQueued() {
    return messages?.querySelector(':scope > .msg.queued') || null;
  }

  // the bottom of the column: above her draft while one is arriving, since the
  // draft is the rest of a reply and stays last
  function draftAnchor() {
    return draftEl && draftEl.parentNode === messages ? draftEl : null;
  }

  function addMsg(m) {
    if (!messages) return;
    if (m.id) {
      if (seen.has(m.id)) return;
      seen.add(m.id);
    }
    if (m.role === 'tool' || m.role === 'ask') {
      // Mid-reply, above the words still arriving: the draft is the rest of
      // the reply this call was made for, so it stays and stays last. An ask
      // is the same kind of row — on the page, never something she said.
      placeInOrder(paint(document.createElement('div'), m, true), m.ts);
      scroll();
      return;
    }
    const her = m.role !== 'user';
    const optimistic = m.client_id ? (pending.get(m.client_id) ||
      [...messages.children].find((el) => el.dataset.clientId === m.client_id)) : null;
    // An acknowledgement can ride a slow HTTP response after her next
    // draft has started. It only confirms our line.
    if (!optimistic) dropDraft();
    const div = optimistic || document.createElement('div');
    if (optimistic) {
      pending.delete(m.client_id);
      clearTimeout(pendingExpiry.get(m.client_id));
      pendingExpiry.delete(m.client_id);
    }
    paint(div, m, her, !her && m.client_id ? 'received' : '');
    if (!optimistic) placeInOrder(div, m.ts);
    if (optimistic) {
      window.dispatchEvent(new CustomEvent('chat-received', { detail: m }));
    }
    // an <img> has no height until it loads, so this lands short of a photo's
    // bottom; followSize finishes the job when it arrives
    scroll();
  }

  function addPendingUser(text, clientId, imageUrl, receipt = 'sending…') {
    if (!messages || !clientId || pending.has(clientId)) return;
    // If the inner-life drawer is open, sending is an explicit return to the
    // conversation. Reveal the transcript before inserting the line.
    document.getElementById('tab-chat')?.click();
    const message = {
      role: 'user', text, client_id: clientId, image_url: imageUrl,
      ts: new Date().toISOString(),
    };
    const div = document.createElement('div');
    div.className = receipt === 'queued' ? 'msg you pending queued' : 'msg you pending';
    div.dataset.clientId = clientId;
    div.dataset.said = text || '';
    if (imageUrl) div.dataset.image = imageUrl;
    div.innerHTML = body(message, false, receipt);
    pending.set(clientId, div);
    pendingExpiry.set(clientId, setTimeout(() => {
      if (pending.get(clientId) === div) pending.delete(clientId);
      pendingExpiry.delete(clientId);
    }, PENDING_TTL_MS));
    messages.appendChild(div);
    window.dispatchEvent(new CustomEvent('chat-sending', {
      detail: { text, client_id: clientId },
    }));
    forceScroll();
  }

  function failPending(clientId, reason = 'not received', detail = '') {
    // Not just the pending map: her line failing does not un-send yours, and
    // the user message arrives over SSE *before* the turn can fail, so addMsg
    // has already adopted the optimistic div and dropped it from `pending`.
    // Looking only there meant a failed turn was marked nowhere and the room
    // showed a question sitting answered-looking forever. Same fallback addMsg
    // uses to find its own optimistic line.
    if (!clientId) return;
    if (againAsked.has(clientId)) {
      // a redo: no line of yours to mark — hers goes back to the reply it had
      const id = againAsked.get(clientId);
      againAsked.delete(clientId);
      releaseLine(id);
      markFailed(id, "couldn't get another reply" + (detail ? ` — ${detail}` : ''));
      return;
    }
    const replaced = resendOf.get(clientId);
    resendOf.delete(clientId);
    const div = pending.get(clientId) || (messages && [...messages.children]
      .find((el) => el.dataset.sentId === clientId));
    if (!div) return;
    if (replaced && !div.dataset.messageId) {
      // a resend refused before the host drew it: the line it was sending is
      // still there, buttons and all — this copy was only ever ours
      pending.delete(clientId);
      div.remove();
      return;
    }
    const receipt = div.querySelector('.receipt');
    if (receipt) receipt.textContent = reason;
    if (div.dataset.messageId) unansweredIds.add(div.dataset.messageId);
    markUnanswered(div, reason);
    if (detail && !div.querySelector('.turn-help')) {
      const help = document.createElement('div');
      help.className = 'turn-help';
      help.textContent = reason === 'not received'
        ? 'Connection lost. Check whether your message arrived before sending it again.'
        : 'The reply didn’t finish. Check the connection or model, then choose Resend.';
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = 'Technical details';
      details.append(summary, document.createTextNode(detail));
      help.append(details);
      div.append(help);
    }
    return true;
  }

  /** A queued line leaves the queue (SPEC §2.6): its receipt goes from
   *  `queued` to `sending…`, and its expiry restarts — the clock that decides
   *  when an unconfirmed line stops being matched is about the request, and a
   *  line that waited out a slow turn in the queue had not made one yet. */
  function markSending(clientId) {
    const div = pending.get(clientId);
    if (!div) return;
    div.classList.remove('queued');
    const receipt = div.querySelector('.receipt');
    if (receipt) receipt.textContent = 'sending…';
    clearTimeout(pendingExpiry.get(clientId));
    pendingExpiry.set(clientId, setTimeout(() => {
      if (pending.get(clientId) === div) pending.delete(clientId);
      pendingExpiry.delete(clientId);
    }, PENDING_TTL_MS));
  }
  function stopPending(clientId) {
    resendOf.delete(clientId);
    if (againAsked.has(clientId)) {
      const id = againAsked.get(clientId);
      againAsked.delete(clientId);
      releaseLine(id);
      return;
    }
    const div = pending.get(clientId);
    if (!div) return;
    div.classList.remove('pending', 'queued');
    const receipt = div.querySelector('.receipt');
    if (receipt) receipt.textContent = 'stopped';
  }

  function addDraft(text) {
    if (!messages) return;
    if (caption) {
      if (!draftCaption?.isConnected) {
        draftCaption = document.createTextNode('');
        caption.replaceChildren(draftCaption);
        caption.scrollTop = 0;
      }
      draftCaption.data = text;
    }
    dropTyping();                       // her first words are here; the dots' job is done
    if (!draftEl) {
      draftEl = document.createElement('div');
      draftEl.className = 'msg her draft';
      messages.insertBefore(draftEl, firstQueued());   // null appends
      settleControls();
      paintDraft();                   // her name at once, so the bubble is never blank
    }
    // a reply that does not extend what is on screen is a different reply
    if (!text.startsWith(draftText)) {
      if (draftFrame !== null) { unraf(draftFrame); draftFrame = null; }
      draftShown = 0;
    }
    draftText = text;
    const pending = draftText.length - draftShown;
    if (pending <= 0) { paintDraft(); return; }
    if (reducedMotion() || pending > REVEAL_MAX_CHARS) {
      draftShown = draftText.length;
      paintDraft();
      return;
    }
    draftStep = Math.max(1, Math.ceil(pending / REVEAL_FRAMES));
    if (draftFrame === null) draftFrame = raf(unfold);
  }

  // The column's width is draggable on the room pages (shared/chat-resize.js):
  // one custom property, `--chat-w`, which the scene, the top bar and the
  // caption already hang off. The text room centres its transcript and has no
  // edge to drag, so the installer finds no column and does nothing.
  import('/shared/chat-resize.js')
    .then((mod) => mod.installChatResize?.())
    .catch(() => { /* a room without the module just keeps the house width */ });

  let es = null;

  // The backfill lands asynchronously, and the stream is already live by then:
  // a message that arrives in that gap would render ABOVE the older history it
  // follows — she answers before you asked. So live messages queue until the
  // backfill has been laid down, then replay in order behind it. (Only messages:
  // drafts and avatar ops are about *now* and never need re-ordering.)
  let backfilled = false;
  let queued = [];
  let recovering = false;
  let recoveryPending = false;

  function receiveMessage(message) {
    startThought(message.reasoning?.id);
    if (message.selfie_id) dropShot(message.selfie_id);
    // her line landing is the end of the waiting, whichever room sent it.
    // The draft goes with it here rather than only in `addMsg`, because a line
    // that arrives twice (SSE and the response body) is deduped there — and a
    // dim copy of her reply staying under the real one is exactly what a
    // left-standing draft looks like.
    if (message.role === 'assistant') {
      // SSE, the HTTP response and voice 'done' all come through here.
      // Transcript deduplication doesn't apply to the caption: a reconnect
      // may already have drawn this line in the hidden column.
      if (caption && message.text) {
        if (draftCaption?.isConnected) {
          draftCaption.data = message.text;
          draftCaption = null; // keep the reader's place in a long draft
        } else if (caption.textContent !== message.text) {
          caption.textContent = message.text;
          caption.scrollTop = 0;
        }
      }
      dropTyping();
      dropDraft();
    }
    // A locally submitted line is already visible. Confirm it immediately,
    // even while old history is still loading, instead of hiding its receipt
    // behind the backfill queue for up to five seconds.
    if (message.client_id && pending.has(message.client_id)) addMsg(message);
    else if (backfilled && !recovering) addMsg(message); else queued.push(message);
  }

  /* Her inbox (SPEC §18.4, §32.5) — what she reached out about while the room
   * was empty. The transcript ring is in memory, so a reach-out from last night
   * is gone the moment the daemon restarts; the inbox is on disk and is the only
   * copy that survives. Entries carry the same ids the ring does, so the two
   * merge by id and a message that is in both renders once. */
  const unheard = new Set();
  let markPending = false;

  function markInboxRead() {
    // Being in the room is the acknowledgement (§32.5) — no dismiss button, one
    // answer to "did you see this?". Debounced to a single call: a page that
    // opens and then receives three live lines should not POST four times.
    if (markPending) return;
    markPending = true;
    setTimeout(() => {
      markPending = false;
      fetch(apiPath('/api/inbox/read'), { method: 'POST' }).catch(() => {});
    }, 400);
  }

  async function loadInbox() {
    try {
      const r = await getFresh('/api/inbox');
      if (!r.ok) return [];
      const entries = (await r.json()).entries || [];
      for (const e of entries) if (e.id) unheard.add(e.id);
      // Inbox rows are already in the transcript's shape; `role` is the one
      // field the file does not keep, because everything in it is hers.
      return entries.map((e) => ({ ...e, role: 'assistant', proactive: true }));
    } catch { return []; }
  }

  /* history + whatever the inbox holds that history doesn't, in the order she
   * said things. Sorting by `ts` rather than concatenating matters after a
   * restart: the ring starts empty and refills with today, while the inbox still
   * holds last night — appending would put last night at the bottom. */
  function merge(history, pendingEntries) {
    const known = new Set(history.map((m) => m.id).filter(Boolean));
    const extra = pendingEntries.filter((e) => e.id && !known.has(e.id));
    if (!extra.length) return history;
    // An undated row sorts *last*, not first: `''` would put it above the
    // whole conversation and make it the walk-back anchor — an id the archive
    // has never heard of, which answers "nothing older" and retires the button.
    const when = (m) => String(m.ts || '\uffff');
    return [...history, ...extra].sort((a, b) => when(a).localeCompare(when(b)));
  }

  /* One rule, marked once: everything from here down arrived while you were
   * out. A per-message badge would repeat itself down a run of four lines she
   * left over an evening; a single divider says the same thing once. */
  function markWhileYouWereAway() {
    if (!messages) return;
    const first = messages.querySelector('.msg.unheard');
    if (!first || first.previousElementSibling?.classList.contains('while-away')) return;
    const rule = document.createElement('div');
    rule.className = 'while-away';
    rule.textContent = 'while you were away';
    messages.insertBefore(rule, first);
  }

  /* The walk back through the conversation (SPEC §2.6).
   *
   * A page opens on the last screenful, and — now that the ring is seeded from
   * `world/chatlog.py` — that is still the end of the last conversation after a
   * restart, not a blank column. Everything before it waits behind one button at
   * the top, six lines a press.
   *
   * Six, and not "all of it", because this is for *finding* something: you are
   * looking for what she called the thing, and a click that answers with two
   * hundred lines has scrolled you past it. It is also why the reader's place is
   * held across the insert — a column that jumps has lost the line you were
   * reading, which is the whole reason you pressed the button. */
  const EARLIER_PAGE = 6;
  /* …and a fresh page opens on that same six.
   *
   * It used to open on the route's default hundred, which put a threshold in
   * front of the control nobody asked for: the button cannot appear until the
   * archive holds *more* than the opening window, so a hundred lines of
   * conversation had to accumulate before the walk existed at all. The only
   * honest gate is "is there anything older" — so the opening window is the
   * step, and one earlier line is enough to earn the button. A press is what
   * turns a screenful into two, which is the whole shape of the feature. */
  const OPENING_PAGE = EARLIER_PAGE;
  /* Where the next press resumes — and it is an id the *archive* handed over,
   * never merely the oldest line on screen. Those differ after a restart: the
   * inbox (§18.4) is a separate file that predates `transcript.jsonl` on every
   * vault upgraded into it, so its rows sort above the whole log. Anchoring on
   * one asked the host to walk back from a line it never wrote, which answers
   * "nothing older" — the button retired on its first press and the walk was
   * dead on exactly the vaults that had a conversation to walk back through. */
  let oldestId = null;
  let earlierEl = null;        // the button, or null once the archive runs out
  let loadingEarlier = false;

  /* The bubble `oldestId` names. Everything the walk inserts goes immediately
   * above it, which is also where the button belongs: a row the archive does
   * not hold is older than anything the walk can fetch, so it keeps its place
   * at the top rather than being buried under lines it predates.
   *
   * A linear scan, not an attribute selector: building one out of an id needs
   * `CSS.escape`, and `CSS` is not a global everywhere this runs (markSpeaking
   * above says the same). */
  function anchorNode() {
    if (!messages || !oldestId) return null;
    for (const el of messages.children) {
      if (el.dataset?.messageId === oldestId) return el;
    }
    return null;
  }

  function showEarlier(hasMore) {
    if (!messages) return;
    if (!hasMore || !oldestId) {           // nothing older to offer: retire it
      earlierEl?.remove();
      earlierEl = null;
      return;
    }
    if (!earlierEl) {
      earlierEl = document.createElement('button');
      earlierEl.type = 'button';
      earlierEl.className = 'load-earlier';
      earlierEl.addEventListener('click', loadEarlier);
    }
    earlierEl.textContent = `load ${EARLIER_PAGE} earlier messages`;
    earlierEl.disabled = false;
    const at = anchorNode() || messages.firstChild;
    if (at && earlierEl.nextSibling !== at) messages.insertBefore(earlierEl, at);
  }

  /** One restored line, above everything already drawn. Never optimistic and
   *  never a draft — these are committed entries the host has had all along —
   *  so this shares the painter with the live path and nothing else. */
  function addOlder(m, anchor) {
    if (!messages) return;
    if (m.id) {
      if (seen.has(m.id)) return;
      seen.add(m.id);
    }
    messages.insertBefore(
      paint(document.createElement('div'), m, m.role !== 'user'), anchor);
  }

  let loadingEarlierPromise = null;

  async function loadEarlier() {
    if (loadingEarlierPromise) return loadingEarlierPromise;
    if (!oldestId || !earlierEl) return true;
    loadingEarlier = true;
    earlierEl.disabled = true;
    earlierEl.textContent = 'reading back…';
    const el = scroller();
    const fromBottom = el.scrollHeight - el.scrollTop;
    loadingEarlierPromise = (async () => {
      try {
        const resp = await getFresh('/api/history?limit=' + EARLIER_PAGE +
                                    '&before=' + encodeURIComponent(oldestId));
        if (!resp.ok) throw new Error(String(resp.status));
        const data = await resp.json();
        const older = data.messages || [];
        // above the line the walk is anchored on — normally the top of the column,
        // and after a restart just under the inbox rows the archive never held
        const anchor = anchorNode() || earlierEl.nextSibling;
        older.forEach((m) => addOlder(m, anchor));   // oldest first, so: in order
        if (older.length && older[0].id) oldestId = older[0].id;
        showEarlier(Boolean(data.has_more) && older.length > 0);
        el.scrollTop = el.scrollHeight - fromBottom;
        return true;
      } catch {
        // Nothing was prepended, so the only thing to repair is the label. Left
        // pressable: the usual cause is a daemon that is restarting under you.
        earlierEl.textContent = "couldn't reach further back — try again";
        earlierEl.disabled = false;
        return false;
      } finally {
        loadingEarlier = false;
        loadingEarlierPromise = null;
      }
    })();
    return loadingEarlierPromise;
  }

  /** One committed line's bubble, reading back a page at a time until it is
   *  drawn — or null once the archive ends without it. Throws on a transient
   *  history fetch failure so callers keep the button retryable. */
  async function reveal(id) {
    const find = () => [...(messages?.children || [])]
      .find((el) => el.dataset?.messageId === id) || null;
    let node = find();
    while (!node && earlierEl && oldestId) {
      const before = oldestId;
      const ok = await loadEarlier();
      if (!ok) throw new Error('history fetch failed');
      node = find();
      if (oldestId === before) break;
    }
    return node;
  }

  /* `history` is null when the failsafe gives up waiting: live lines start
   * drawing, and the opening history — which is still the history — is laid
   * down whenever it does arrive, in its place rather than dropped. */
  let historyLaid = false;

  function flushBackfill(history, hasMore = false, anchorId = null) {
    if (backfilled) {
      if (history && !historyLaid) layHistory(history, hasMore, anchorId);
      return;
    }
    // Optimistic lines must stay after older history even when the user submits
    // before the initial fetch returns.
    const optimistic = [...pending.values()];
    optimistic.forEach((el) => el.remove());
    if (history) history.forEach(addMsg);
    optimistic.forEach((el) => messages?.appendChild(el));
    backfilled = true;
    if (recoveryPending) {
      recoveryPending = false;
      recoverHistory();
    } else {
      queued.forEach(addMsg);             // addMsg dedups by id — an overlap is fine
      queued = [];
    }
    if (history) layHistory([], hasMore, anchorId);
  }

  function layHistory(history, hasMore, anchorId) {
    historyLaid = true;
    history.forEach(addMsg);              // placed by `ts`, above the live lines
    markWhileYouWereAway();
    // Anchored on the oldest line `/api/history` returned — not the oldest one
    // drawn, which after a restart is an inbox row the archive has no record of
    // and cannot walk back from.
    oldestId = anchorId;
    showEarlier(hasMore);
    window.dispatchEvent(new Event('room-history'));
    if (unheard.size) markInboxRead();
  }

  function recoverHistory() {
    if (!backfilled) {
      // Let the initial history + durable inbox merge land first. Starting a
      // history-only recovery now could win that race and suppress inbox rows.
      recoveryPending = true;
      return Promise.resolve();
    }
    if (recovering) {
      // Another reconnect happened while this snapshot was in flight. Run one
      // more afterward so the second disconnected interval is covered too.
      recoveryPending = true;
      return Promise.resolve();
    }
    recovering = true;
    return getFresh('/api/history').then((r) => {
      if (!r.ok) throw new Error(String(r.status));
      return r.json();
    }).then((d) => {
      // Recovery keeps the route's generous default on purpose — a long
      // disconnect can miss far more than the opening screenful. But that
      // window reaches back *behind* the top of the column: without this cut a
      // reconnect would fill in, above the anchor, the lines the walk-back
      // button exists to fetch. Everything from the anchor on is newer than the
      // column's top; an anchor the window no longer covers means more than a
      // window's worth arrived, and all of it is newer.
      const all = d.messages || [];
      const from = oldestId ? all.findIndex((m) => m.id === oldestId) : 0;
      const history = from > 0 ? all.slice(from) : all;
      // Announce only what this page has not already rendered. Replaying the
      // whole transcript on every reconnect — and re-dispatching a
      // chat-history-message per entry to every listener — is duplicate work
      // on a flaky link, not recovery. Computed before addMsg, which is what
      // fills `seen`.
      const missed = history.filter((m) => !m.id || !seen.has(m.id));
      for (const message of missed) {
        window.dispatchEvent(new CustomEvent('chat-history-message', {
          detail: { type: 'message', ...message },
        }));
      }
      missed.forEach(addMsg);
      // …and a question this page already drew, answered while it was not
      // listening (here, in another room, or by going stale), says so now. Left
      // with its buttons, it would answer whatever is waiting in its place.
      for (const m of history) {
        if (m.role === 'ask' && m.answer && !asks.get(m.id)?.answer) settleAsk(m.id, m.answer);
      }
    }).catch(() => {}).finally(() => {
      recovering = false;
      if (recoveryPending) {
        recoveryPending = false;
        recoverHistory();
      } else {
        queued.forEach(addMsg);
        queued = [];
      }
    });
  }

  function openStream(onStatus, recoverOnOpen = false) {
    // The text room draws no body: say so, and the situation block tells her
    // whether her face is on a screen right now (SPEC §2.5). The sanctuary and
    // the Live2D room are the default.
    //
    // Framed as a resident's panel on her World page (`?embed=world`), the room
    // has a body after all — the world draws it — and it is not presence: the
    // world page attaches with `presence=0` and spatial presence decides whether
    // you are with her (SPEC §40.7).
    const embedded = document.documentElement.dataset.embed === 'world';
    const bodiless = !embedded && document.documentElement.dataset.room === 'Text';
    const query = embedded ? '?presence=0' : (bodiless ? '?body=0' : '');
    const source = new EventSource(apiPath('/api/events') + query);
    es = source;
    let everOpened = false;
    source.onopen = () => {
      if (source !== es) return;
      onStatus?.(true);
      // One that finished while nobody was listening says nothing now; the
      // replay that follows draws the ones still going (SPEC §7.6b).
      [...shots.keys()].forEach(dropShot);
      // The first connection is covered by the initial backfill. A native
      // reconnect, or a fresh stream after the page was suspended, must repair
      // messages committed while this client was not receiving events.
      if (!everOpened) {
        everOpened = true;
        if (!recoverOnOpen) return;
      }
      recoverHistory();
    };
    source.onerror = () => {
      if (source === es) {
        liveThoughts.forEach((_, id) => clearThought(id));
        onStatus?.(false);
      } // EventSource auto-reconnects
    };
    source.onmessage = (e) => {
      if (source !== es) return;
      let m;
      try { m = JSON.parse(e.data); } catch { return; }
      // the stage adapters listen here (the YuriOS `yurios-ev` pattern)
      window.dispatchEvent(new CustomEvent('world-ev', { detail: m }));
      // …and one of them is not listening yet. `capabilities` is sticky on the
      // hub (SPEC §35.1), so it lands in the replay the instant this stream
      // opens — before the Live2D room has finished loading its avatar and got
      // around to importing voice.js, whose composer is the thing that wants
      // it. Held here, so a listener that arrives late can simply read it.
      if (m.type === 'capabilities') window.WorldChat.capabilities = m;
      // …and the composer's length nudge (shared/reply-length.js, SPEC §38), the
      // same way: sticky, replayed on open, read by a listener that came late
      if (m.type === 'reply_length') window.WorldChat.replyLength = m;
      if (m.type === 'brain') window.WorldChat.brain = m;
      // …and whether her model's server answers (shared/connection.js, §31.5)
      if (m.type === 'connection') window.WorldChat.connection = m;
      if (m.type === 'hello') {
        charName = m.character || '';
        // every label that names her at once — the chat head, the masthead, the
        // gate. One attribute, so a page can add a fourth without touching this.
        if (charName) {
          typingEl?.setAttribute('aria-label', `${charName} is typing`);
          for (const el of document.querySelectorAll('[data-char-name]'))
            el.textContent = charName;
          // …and the tab, which says which of her rooms this is: three pages run
          // this file now (`data-room` on <html>, default the 3D one).
          document.title =
            `${charName} / ${document.documentElement.dataset.room || 'Sanctuary'}`;
        }
      } else if (m.type === 'message') {
        // She filed this one as unheard because she could not know anyone was
        // here — but this page *is* here, and rendering it is being seen. Clear
        // it now, or a line you watched arrive keeps a badge on the switchboard.
        if (m.unheard) markInboxRead();
        receiveMessage(m);
        // Her committed line is the end of the turn for the reader, even though
        // the request behind it is still writing her memory (§10.5): release
        // the composer here so her reply does not arrive under a button that
        // still says "working". `reply_to` names the request it answers, so a
        // reply to Telegram or to another tab does not unlock this one. After
        // the line is drawn, not before: the release sends the next queued line,
        // and the reply has to be in the column above it first.
        if (m.role === 'assistant' && m.reply_to) window.WorldVoice?.replyArrived?.(m.reply_to, m.id);
      } else if (m.type === 'ask_settled') settleAsk(m.id, m.answer);
      else if (m.type === 'rating') receiveRating(m);
      else if (m.type === 'swipe') receiveSwipe(m);
      else if (m.type === 'unanswered') receiveUnanswered(m);
      else if (m.type === 'message_removed') removeLine(m.id);
      else if (m.type === 'reasoning') receiveThought(m);
      else if (m.type === 'draft') {
        if (m.again) againDraft(m.again, m.text); else addDraft(m.text);
      } else if (m.type === 'draft_cancel') {
        if (m.again) releaseLine(m.again); else dropDraft();
      } else if (m.type === 'selfie_progress') receiveShot(m);
      else if (m.type === 'selfie_status') {
        if (m.state !== 'started') dropShot(m.id);
      } else if (m.type === 'busy') {
        // Her own work is holding the model — say which work (SPEC §2.6).
        busyLabel = m.on ? String(m.label || '') : '';
        busyDetail = m.on ? String(m.detail || '') : '';
        paintTyping();
      } else if (m.type === 'typing') {
        // She is composing — or stopped (SPEC §2.6). Sticky, so this also
        // arrives for a turn another room, a phone or Telegram started.
        if (m.on) addTyping(); else dropTyping();
      }
    };
  }

  async function connect({ onStatus } = {}) {
    await runtimeReady;
    if (es) return;                       // one stream per page
    openStream(onStatus);
    // Browsers may freeze a background page without promptly noticing that its
    // TCP stream died. Native EventSource reconnect then never fires `onopen`,
    // so returning to the tab explicitly replaces the uncertain connection.
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'visible' || !es) return;
      es.close();
      liveThoughts.forEach((_, id) => clearThought(id));
      es = null;
      dropDraft();
      // …and the dots: a turn that ended while the tab was frozen published its
      // `typing {on: false}` into a socket nobody was reading (SPEC §2.6)
      dropTyping();
      // …and a redo another room was streaming: its end may be what was missed
      // (one of ours ends with its own answer). A redo still going re-marks
      // the line with its next draft.
      const ours = new Set(againAsked.values());
      for (const id of [...againLines.keys()]) if (!ours.has(id)) releaseLine(id);
      openStream(onStatus, true);
    });
    // backfill what was said before this page opened (SPEC §2.6) — and what she
    // said into the empty room before that (SPEC §18.4). The inbox fetch cannot
    // hold up the transcript: a failed one is an empty run, not a blank chat.
    Promise.all([
      getFresh('/api/history?limit=' + OPENING_PAGE).then((r) => r.json())
        .catch(() => ({})),
      loadInbox(),
    ]).then(([d, waiting]) => {
      const history = d.messages || [];
      window.WorldChat.opening = {
        created: d.character_created_at,
        newChat: Array.isArray(d.messages) && !d.has_more && !waiting.length &&
          !history.some(m => m.role === 'user' || m.reply_to),
      };
      flushBackfill(merge(history, waiting), Boolean(d.has_more),
                    history.find((m) => m.id)?.id || null);
    });
    // …and a hung fetch must never cost her a live word: give up waiting and
    // show what's arriving, out of order but present.
    setTimeout(() => flushBackfill(null), 5000);
  }

  // …and one for the inner-life tab: while that panel is up the transcript is
  // display:none, so the pin above lands on a box with no height. Coming back to
  // the chat re-pins it, or you return to wherever you were before she answered.
  window.WorldChat = {
    connect,
    // the last `capabilities` event, for a consumer that attached after it
    capabilities: null,
    // the last `reply_length` event (SPEC §38), the same arrangement
    replyLength: null,
    // the live reply model and thinking switch, for text-room options
    brain: null,
    scrollToLatest: scroll,
    stopFollowing,
    // a line by transcript id, read back into the column if it is not drawn
    reveal,
    // the shelf list on the inner-life tab opens its documents in this popup
    openShelfDoc,
    addPendingUser,
    confirmUser: addMsg,
    receiveMessage,
    failPending,
    stopPending,
    markSending,
    markSpeaking,
    receiveRating,
    receiveSwipe,
    beginAgain,
    beginResend,
    setBusy,
    // the composer's own half of "she is typing" (SPEC §2.6): the host's
    // `typing` event covers every other room and every other sender
    typing: (on) => (on ? addTyping() : dropTyping()),
  };
})();
