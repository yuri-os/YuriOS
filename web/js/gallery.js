/* Her gallery (SPEC §7.6) — the chat column's fourth tab: everything her
 * camera has made, newest first, and what you thought of each one.
 *
 * Three deliberate properties, because a shelf of full-size PNGs is the one
 * panel here that can genuinely cost something:
 *
 *   1. It loads on open and never before. There is no fetch at page load, no
 *      poll behind the tab, no prefetch "while you're chatting" — js/mind.js
 *      fires `gallery-open` when the tab is actually clicked, and that is the
 *      only thing that pulls a page. Thumbnails are the saved PNGs themselves
 *      (there is no thumbnailer, and a local socket does not need one), so
 *      every image also carries `loading="lazy"`: the ones below the fold of
 *      the column arrive when you scroll to them.
 *   2. It pages. /api/gallery is newest-first over the forge's own ledger
 *      (world/gallery.py), twelve to a page, so the thousandth shot costs what
 *      the tenth did.
 *   3. It rates. A score out of ten per picture, POSTed to an append-only
 *      sidecar — the missing feedback loop on a camera with a dozen knobs and
 *      no record of which settings ever took a good photograph. Clicking the
 *      score she already has takes it back off.
 *
 * And it says where each picture went (SPEC §18.2a): sent in the chat, seen
 * here, or still on her list of pictures not yet sent — with the days it has
 * left there, and a "Mark as seen" button that takes it off.
 *
 * The rating console is folded away by default, and opens for the whole grid
 * from one switch in the head. Ten buttons bolted under every picture is a
 * scoring form you have to look past to see the photograph, and most of the
 * time you are here to see the photograph; scoring is a pass you sit down to
 * make. Folded, a shot still shows the score it has — that is a fact about the
 * picture, not a control — and an unrated one shows nothing at all. The switch
 * is remembered per character, like the voice mute (js/controls.js): a panel
 * you have to re-open every time is not a mode, it is a chore.
 */
(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
  const httpPath = (path) => window.YuriOSRuntime?.httpPath(path) || path;
  const panel = document.getElementById('gallery');
  if (!panel) return;

  const SCORES = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];

  // Per character, and `window.localStorage?.` never a bare one, for the same
  // two reasons js/controls.js gives: two characters on a node do not share a
  // setting, and pywebview's private WebKitGTK has no storage global at all.
  const prefKey = () =>
    window.YuriOSRuntime?.sessionKey?.('yurios.pref.galleryRating') ??
    'yurios.pref.galleryRating';

  function remembered() {
    try { return window.localStorage?.getItem(prefKey()) === '1'; }
    catch (_) { return false; }
  }

  function remember(on) {
    try { window.localStorage?.setItem(prefKey(), on ? '1' : '0'); }
    catch (_) { /* full, or denied: the switch still works this session */ }
  }

  const state = {
    view: 'all', page: 0, limit: 12, items: [], total: 0, rated: 0,
    hasMore: false, loading: false, error: '',
    rating: false,                  // the console is folded until you open it
  };
  let serial = 0;                   // the page you asked for last is the one
                                    // that gets to paint (fast clicks on next)

  function esc(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function bytes(value = 0) {
    if (!value) return '';
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${Math.ceil(value / 1024)} KB`;
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }

  // The ledger stamps local ISO seconds (forge/types.py). A line the browser
  // can't parse simply doesn't get a date, the way the transcript does it.
  function stamp(value) {
    if (!value) return '';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleDateString([], { month: 'short', day: 'numeric' }) +
      ' ' + date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  async function request(path, init) {
    await runtimeReady;
    const response = await fetch(apiPath(path), init);
    if (!response.ok) throw new Error(await response.text());
    return response.json();
  }

  // ------------------------------------------------------------------ render
  function pips(shot) {
    const scored = Number.isInteger(shot.score);
    return SCORES.map((n) => {
      const on = scored && n <= shot.score;
      const now = scored && n === shot.score;
      return `<button class="gl-pip${on ? ' on' : ''}" data-score="${n}"` +
        ` aria-pressed="${now ? 'true' : 'false'}"` +
        ` title="${now ? 'click again to un-rate' : `rate ${n} out of 10`}">` +
        `${n}</button>`;
    }).join('');
  }

  // `gl-none` is the hook the folded state hangs on: an unrated shot has
  // nothing to report, so folded it reports nothing rather than a row of grey
  // saying so on every tile in the grid.
  const verdict = (shot) => Number.isInteger(shot.score)
    ? `<b>${shot.score}</b>/10` : 'not rated';

  // Where the picture went. Always rendered, so a repaint has a node to
  // replace; an empty one (an old shot sent before this was recorded, or one
  // whose days ran out) takes no room.
  function delivery(shot) {
    let inner = '';
    if (Number.isInteger(shot.unsent_days_left)) {
      const days = shot.unsent_days_left;
      inner = `<span>not sent yet · ${days} day${days === 1 ? '' : 's'} ` +
        `left on her list</span><button class="gl-seen" data-seen="1"` +
        ` title="Remove from her send list">` +
        `Mark as seen</button>`;
    } else if (shot.seen_by === 'chat') {
      inner = `<span>sent in chat${shot.seen_at ? ` · ${esc(stamp(shot.seen_at))}` : ''}</span>`;
    } else if (shot.seen_by) {
      inner = `<span>seen${shot.seen_at ? ` · ${esc(stamp(shot.seen_at))}` : ''}</span>` +
        `<button class="gl-seen" data-seen="0" title="put it back on her list">` +
        `undo</button>`;
    }
    return `<p class="gl-sent">${inner}</p>`;
  }

  function tile(shot) {
    const url = httpPath(shot.url);
    const caption = shot.caption || 'untitled';
    const none = Number.isInteger(shot.score) ? '' : ' gl-none';
    return `<figure class="gl-shot" data-name="${esc(shot.name)}">` +
      `<button class="gl-frame" aria-label="View ${esc(caption)}">` +
      `<img loading="lazy" decoding="async" src="${esc(url)}"` +
      ` alt="${esc(caption)}"></button>` +
      `<figcaption><p class="gl-caption">${esc(caption)}</p>` +
      `<time class="gl-meta">${esc(stamp(shot.created_at))}</time>` + delivery(shot) +
      `<div class="gl-rate" role="group" aria-label="rate this picture out of ten">` +
      `<span class="gl-verdict${none}">${verdict(shot)}</span>` +
      `<span class="gl-pips">${pips(shot)}</span></div></figcaption></figure>`;
  }

  function counted() {
    return (state.view === 'all' ? '' : 'Gallery · ') + (state.total === 1 ? '1 picture' : `${state.total} pictures`) +
      (state.rated ? ` · ${state.rated} rated` : '');
  }

  // Only where there is something to rate: a switch over an empty shelf is a
  // control with nothing behind it.
  function mode() {
    if (!state.items.length) return '';
    return `<button class="gl-mode" aria-expanded="${state.rating}"` +
      ` title="${state.rating ? 'hide the scores' : 'score these pictures'}">` +
      `rate</button>`;
  }

  function head() {
    const page = `page ${state.page + 1}`;
    const options = Object.entries({all: 'All pictures', waiting: 'Waiting to send',
      sent: 'Sent in chat', seen: 'Marked seen', unrated: 'Unrated'})
      .map(([key,label]) => `<option value="${key}"${state.view === key ? ' selected' : ''}>${label}</option>`).join('');
    return `<header class="gl-head"><select aria-label="Filter pictures">${options}</select><span class="gl-count">${esc(counted())}` +
      `</span>${mode()}<span class="gl-pager">` +
      `<button class="gl-step" data-step="-1"${state.page ? '' : ' disabled'}` +
      ` aria-label="newer">&lt;</button><span class="gl-page">${esc(page)}</span>` +
      `<button class="gl-step" data-step="1"${state.hasMore ? '' : ' disabled'}` +
      ` aria-label="older">&gt;</button></span></header>`;
  }

  function body() {
    if (state.error) {
      return `<p class="gl-empty">the shelf didn't answer — ` +
        `${esc(state.error)}</p>`;
    }
    if (state.loading && !state.items.length) {
      return '<p class="gl-empty">opening the shelf…</p>';
    }
    if (!state.items.length) {
      if (state.view !== 'all') return '<p class="gl-empty">No matching pictures on this page.</p>';
      return state.page
        ? '<p class="gl-empty">nothing further back than this.</p>'
        : '<p class="gl-empty">no photographs yet. Everything her camera ' +
          'makes lands here.</p>';
    }
    return `<div class="gl-grid">${state.items.map(tile).join('')}</div>`;
  }

  function render() {
    panel.innerHTML = head() + body();
    panel.classList.toggle('gl-busy', state.loading);
    panel.classList.toggle('gl-rating', state.rating);
  }

  // -------------------------------------------------------------------- load
  async function load(page = state.page, step = 0) {
    const token = ++serial;
    state.loading = true;
    state.error = '';
    render();
    try {
      const data = await request(
        `/api/gallery?page=${page}&limit=${state.limit}` +
        (state.view === 'all' ? '' : `&view=${state.view}`) +
        (step && state.view !== 'all'
          ? `&anchor=${encodeURIComponent(selected)}&direction=${step < 0 ? 'previous' : 'next'}` : ''));
      if (token !== serial) return;
      state.page = data.page ?? page;
      state.limit = data.limit || state.limit;
      state.items = data.items || [];
      state.total = data.total || 0;
      state.rated = data.rated || 0;
      state.hasMore = !!data.has_more;
      if (!state.items.length && state.page && state.view !== 'all' && !step) {
        return load(state.page - 1);
      }
      return data.target;
    } catch (error) {
      if (token !== serial) return;
      state.items = [];
      state.error = error.message || 'no answer from the local service';
    } finally {
      if (token === serial) {
        state.loading = false;
        render();
      }
    }
  }

  // ------------------------------------------------------------------ rating
  //
  // Optimistic: the pips light the moment you click, because the round trip is
  // a local file append and waiting for it would make a ten-click session feel
  // like network. A failure puts the old score back and says so — a rating
  // that silently didn't land is worse than one that visibly didn't.

  // Found by walking, not by an attribute selector: a file name is not a
  // selector, and quoting one that contains a quote is a bug waiting to happen.
  function figureFor(name) {
    return [...panel.querySelectorAll('.gl-shot')]
      .find((figure) => figure.dataset.name === name);
  }

  function repaint(shot) {
    const figure = figureFor(shot.name);
    if (!figure) return;
    figure.querySelector('.gl-pips').innerHTML = pips(shot);
    const said = figure.querySelector('.gl-verdict');
    said.innerHTML = verdict(shot);
    said.classList.toggle('gl-none', !Number.isInteger(shot.score));
    figure.querySelector('.gl-error')?.remove();   // the last failure, if any
    const line = panel.querySelector('.gl-count');
    if (line) line.textContent = counted();
    syncViewer(shot);
  }

  async function rate(name, score) {
    const shot = state.items.find((item) => item.name === name);
    if (!shot) return;
    const was = shot.score ?? null;
    // clicking the score it already has is how you take a rating back
    const next = was === score ? null : score;
    shot.score = next;
    state.rated += (next === null ? -1 : 0) + (was === null ? 1 : 0);
    repaint(shot);
    try {
      await request('/api/gallery/rate', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, score: next }),
      });
      refilter();
    } catch (error) {
      if (viewer.open && selected === name) viewer.querySelector('[role=status]').textContent = 'Score could not be saved.';
      shot.score = was;
      state.rated -= (next === null ? -1 : 0) + (was === null ? 1 : 0);
      repaint(shot);
      figureFor(name)?.querySelector('.gl-rate')
        ?.insertAdjacentHTML('beforeend',
          `<span class="gl-error">${esc(error.message || 'the score didn\'t save')}</span>`);
    }
  }

  // ------------------------------------------------------- they've seen it
  //
  // Not optimistic, unlike a score: whether it is still on her list, and for
  // how many days, is the server's answer to give.
  function repaintDelivery(shot) {
    const line = figureFor(shot.name)?.querySelector('.gl-sent');
    if (line) line.outerHTML = delivery(shot);
    syncViewer(shot);
  }

  function applySeen(shot, seen) {
    shot.seen_by = seen.seen ? seen.by ?? null : null;
    shot.seen_at = seen.seen ? seen.at ?? null : null;
    shot.unsent_days_left = Number.isInteger(seen.days_left) ? seen.days_left : null;
    repaintDelivery(shot);
  }

  async function markSeen(name, seen) {
    const shot = state.items.find((item) => item.name === name);
    if (!shot) return;
    try {
      const data = await request('/api/gallery/seen', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, seen }),
      });
      applySeen(shot, data.seen || {});
      if (viewer.open && selected === name) {
        const hint = viewer.querySelector('.gl-hint');
        if (hint) hint.hidden = seen;
        viewer.querySelector('.gl-seen')?.focus();
      }
      refilter();
    } catch (error) {
      if (viewer.open && selected === name) viewer.querySelector('[role=status]').textContent = 'Delivery could not be updated.';
      figureFor(name)?.querySelector('.gl-sent')
        ?.insertAdjacentHTML('beforeend',
          `<span class="gl-error">${esc(error.message || 'that didn\'t save')}</span>`);
    }
  }

  // The original stays in the room. Viewing alone never marks a delivery.
  const viewer = document.createElement('dialog');
  viewer.className = 'room-dialog gl-viewer';
  viewer.setAttribute('aria-label', 'Picture viewer');
  let selected = '';
  let refreshAfterClose = false;
  function syncViewer(shot) {
    if (viewer.open && selected === shot.name) {
      const focus = viewer.querySelector(':focus')?.dataset.score;
      viewer.querySelector('.gl-sent').outerHTML = delivery(shot);
      viewer.querySelector('.gl-pips').innerHTML = pips(shot);
      viewer.querySelector('.gl-verdict').innerHTML = verdict(shot);
      if (focus) viewer.querySelector(`[data-score="${focus}"]`)?.focus();
    }
  }
  function showPicture(shot) {
    if (!shot) return;
    selected = shot.name;
    const url = httpPath(shot.url);
    const meta = [shot.backend, shot.model, Number.isInteger(shot.seed) ? `Seed ${shot.seed}` : '',
      bytes(shot.bytes)].filter(Boolean).join(' · ');
    const index = state.items.indexOf(shot);
    const chat = [...document.querySelectorAll('#messages .her .msg-img')]
      .find(img => img.getAttribute('src') === url);
    viewer.innerHTML = `<header>
      <button data-move="-1"${!index && !state.page ? ' disabled' : ''}>← Previous</button>
      <button data-move="1"${index === state.items.length-1 && !state.hasMore ? ' disabled' : ''}>Next →</button>
      <button data-close autofocus>Close</button></header>
      <img src="${esc(url)}" alt="${esc(shot.caption)}">
      <div class="gl-info"><h2>${esc(shot.caption || 'Untitled')}</h2>
      <time>${esc(stamp(shot.created_at))}</time>${delivery(shot)}
      ${Number.isInteger(shot.unsent_days_left) ? '<p class="gl-hint">Marking it seen takes it off her send list.</p>' : ''}
      ${chat ? '<button data-chat>Show in chat</button>' : ''}
      <div class="gl-rate"><span class="gl-verdict">${verdict(shot)}</span>
      <span class="gl-pips" role="group" aria-label="Rate out of ten">${pips(shot)}</span></div>
      <p>Choose the same score again to clear it.</p>
      <details><summary>Picture details</summary><p>${esc(meta)}</p>
      <a href="${esc(url)}" target="_blank" rel="noopener">Open original</a></details>
      <p role="status"></p></div>`;
    if (chat) viewer.querySelector('[data-chat]').onclick = () => {
      viewer.close();
      document.getElementById('tab-chat')?.click();
      requestAnimationFrame(() => {
        window.WorldChat?.stopFollowing?.();
        chat.scrollIntoView({block: 'center'});
      });
    };
    if (!viewer.open) {
      document.body.append(viewer);
      viewer.showModal();
    }
  }

  async function move(step) {
    if (state.loading) return;
    const index = state.items.findIndex(s => s.name === selected) + step;
    if (state.items[index]) showPicture(state.items[index]);
    else if (step < 0 ? state.page : state.hasMore) {
      const target = await load(state.page + step, step);
      if (!viewer.open) return;
      if (!state.items.length) { viewer.close(); return; }
      showPicture(state.items.find(item => item.name === target) ?? state.items.at(step < 0 ? -1 : 0));
    }
    const button = viewer.querySelector(`[data-move="${step}"]`);
    (button.disabled ? viewer.querySelector('[data-close]') : button).focus();
  }

  viewer.addEventListener('close', () => {
    viewer.remove();
    const frame = figureFor(selected)?.querySelector('.gl-frame');
    frame?.focus({preventScroll:true});
    frame?.scrollIntoView?.({block:'nearest'});
    selected = '';
    if (refreshAfterClose) load();
    refreshAfterClose = false;
  });
  viewer.addEventListener('keydown', event => {
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      move(event.key === 'ArrowLeft' ? -1 : 1);
    }
  });
  viewer.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-close')) viewer.close();
    if (button.dataset.move) move(Number(button.dataset.move));
    if (button.dataset.score) rate(selected, Number(button.dataset.score));
    if (button.dataset.seen) markSeen(selected, button.dataset.seen === '1');
  });
  panel.addEventListener('change', event => {
    if (!event.target.matches('.gl-head select')) return;
    state.view = event.target.value;
    load(0).then(() => panel.querySelector('.gl-head select')?.focus());
  });
  function refilter() {
    if (state.view === 'all') return;
    if (viewer.open) refreshAfterClose = true;
    else load();
  }

  panel.addEventListener('click', (event) => {
    const frame = event.target.closest('.gl-frame');
    if (frame) {
      showPicture(state.items.find(s => s.name === frame.closest('.gl-shot').dataset.name));
      return;
    }
    // A class flip, not a re-render: re-painting the grid to open a row would
    // put every <img> in it back through the loader.
    if (event.target.closest('.gl-mode')) {
      state.rating = !state.rating;
      remember(state.rating);
      panel.classList.toggle('gl-rating', state.rating);
      const button = panel.querySelector('.gl-mode');
      button.setAttribute('aria-expanded', String(state.rating));
      button.title = state.rating ? 'hide the scores' : 'score these pictures';
      return;
    }
    const step = event.target.closest('.gl-step');
    if (step) {
      const next = state.page + Number(step.dataset.step);
      if (next >= 0) load(next);
      return;
    }
    const mark = event.target.closest('.gl-seen');
    if (mark) {
      const figure = mark.closest('.gl-shot');
      if (figure) markSeen(figure.dataset.name, mark.dataset.seen === '1');
      return;
    }
    const pip = event.target.closest('.gl-pip');
    if (pip) {
      const figure = pip.closest('.gl-shot');
      if (figure) rate(figure.dataset.name, Number(pip.dataset.score));
    }
  });

  // The tab, and only the tab (js/mind.js). Re-reading the same page on every
  // open is one small JSON request and it is how a shot taken while you were
  // in the transcript is already here when you come back. The remembered fold
  // is read here rather than at wiring time, like js/controls.js does it: the
  // key is scoped to the character and the runtime that knows which character
  // this is may still be a module load away.
  window.addEventListener('gallery-open', async () => {
    await runtimeReady;
    state.rating = remembered();
    load();
  });

  window.addEventListener('world-ev', (event) => {
    if (panel.hidden) return;
    const detail = event.detail || {};
    if (detail.type === 'gallery') refilter();
    if (detail.type === 'gallery' && detail.image && detail.action === 'seen') {
      // sent in a chat, or marked seen in another room (or this one's echo)
      const shot = state.items.find((item) => item.name === detail.image);
      if (shot) applySeen(shot, detail);
    } else if (detail.type === 'gallery' && detail.image) {
      // a score set in another open room — including this one's own echo,
      // which is why applying it is idempotent rather than a toggle
      const shot = state.items.find((item) => item.name === detail.image);
      if (shot && shot.score !== (detail.score ?? null)) {
        state.rated += (detail.score == null ? -1 : 0) +
                       (shot.score == null ? 1 : 0);
        shot.score = detail.score ?? null;
        repaint(shot);
      }
    } else if (detail.type === 'message' && detail.image_url &&
               detail.role !== 'user' && state.page === 0) {
      if (viewer.open) refreshAfterClose = true;
      else load(0);                 // she took one while the shelf was open
    }
  });
})();
