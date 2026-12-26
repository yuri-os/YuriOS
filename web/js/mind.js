/* The inner-life panel (SPEC §24.3) — "what did you do while I was gone?"
 * as a page, not a vibe.
 *
 * Second tab of the chat column. Reads /api/mind (activity state, budget,
 * goals, queued self-edits), /api/timers, /api/mind/blocks/panel (where you
 * two are, and a block stage parked for your answer — §41.7) and
 * /api/mind/journal (her [she]
 * lines out of the shared episodic journal), and refreshes live off the same
 * one bus chat.js already subscribes to: every event is re-dispatched as a
 * `world-ev` CustomEvent, and this panel reacts to the relevant state events. The
 * approve/reject buttons on a queued self-edit POST a decision — which lands
 * as a signal the loop consumes on its next tick, exactly like everything
 * else that happens to her.
 */
import { STATE_META, canonicalState } from '../shared/activity-state.js';
import { detailMessage, request } from '../shared/http.js';
import { thinking } from '../shared/thinking.js';

(() => {
  const runtimeReady = window.YuriOSRuntime
    ? Promise.resolve()
    : import('/shared/runtime.js').catch(() => {});
  const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
  const panel = document.getElementById('innerlife');
  const filesPanel = document.getElementById('files');
  const galleryPanel = document.getElementById('gallery');
  const messagesEl = document.getElementById('messages');
  const tabChat = document.getElementById('tab-chat');
  const tabMind = document.getElementById('tab-mind');
  const tabFiles = document.getElementById('tab-files');
  const tabGallery = document.getElementById('tab-gallery');
  // The gallery is the one optional panel: a page that carries the transcript
  // and the inner life but no shelf (a future room, a cut-down client) should
  // lose the tab, not the whole script.
  if (!panel || !filesPanel || !tabChat || !tabMind || !tabFiles) return;

  let open = false;
  let activeView = 'now';
  let daysShown = 3;
  let latest = 0;
  const positions = new Map();
  let refreshTimer = null;
  let busy = false;               // is she reading? decides the refresh cadence
  const droppingGoals = new Set();
  // A timer you cancelled: id -> what its button says while the request is out
  // (or why it failed). Kept here because the panel is rebuilt on every
  // `timers` event, and a rebuilt live button would read as a click that missed.
  const cancellingTimers = new Map();
  const openDesks = new Set();    // goal ids whose desk file is unfolded
  const deskCache = new Map();    // id -> { text, missing }
  const deskPending = new Map();  // id -> request token; superseded fetches are ignored
  const deskPaths = new Map();
  // A queued self-edit you are rewriting: id -> the text so far. Kept here, not
  // in the DOM, because the panel is rebuilt every few seconds while you type.
  const editDrafts = new Map();
  const editErrors = new Map();   // id -> why the server refused your version
  const wholeOpen = new Set();    // ids whose "whole file" fold is open
  const pendingById = new Map();  // id -> the entry as last fetched
  // A parked block stage you answered: name -> in-flight status while the
  // request runs, and name -> last error (kept beside the buttons so you can
  // retry or read a 409 replacement reason).
  const answeringBlocks = new Map();
  const blockErrors = new Map();
  let lastHtml = '';
  // The shelf is the one list here that grows without bound — every page she
  // reads is filed on it — so it is fetched a page at a time, newest first.
  const SHELF_PAGE = 20;
  let shelfPage = 0;              // which page of the shelf you are on
  let shelf = null;               // { files, total, page } as last fetched, or null
  let shelfSerial = 0;            // a listing older than the newest is dropped
  const SLOW = 20000;             // DORMANT ticks are slow
  const FAST = 2000;              // a passage takes seconds; a bar should move

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function section(title, bodyHtml) {
    return `<section class="il-sec"><h3>${title}</h3>${bodyHtml}</section>`;
  }

  function navigation(counts) {
    const item = (id, label, count) => {
      const on = activeView === id;
      return `<button type="button" role="tab" class="${on ? 'on' : ''}" ` +
        `id="il-tab-${id}" tabindex="${on ? 0 : -1}" data-il-view="${id}" aria-controls="il-page-${id}" ` +
        `aria-selected="${on}"><span>${label}</span>` +
        (count ? `<small>${count}</small>` : '') + '</button>';
    };
    return '<nav class="il-nav" role="tablist" aria-label="Inner life sections">' +
      item('now', 'now', counts.now) + item('plans', 'plans', counts.plans) +
      item('history', 'history', counts.history) + '</nav>';
  }

  function page(id, html) {
    const on = activeView === id;
    return `<div id="il-page-${id}" class="il-page" role="tabpanel" ` +
      `aria-labelledby="il-tab-${id}" data-il-page="${id}"${on ? '' : ' hidden'}>${html}</div>`;
  }

  function remaining(due) {
    const seconds = Math.max(0, Number(due) - Date.now() / 1000);
    if (seconds < 60) return seconds > 0 ? 'in less than a minute' : 'due now';
    const minutes = Math.ceil(seconds / 60);
    if (minutes < 60) return `in ${plural(minutes, 'minute', 'minutes')}`;
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    return `in ${plural(hours, 'hour', 'hours')}${rest ? ` ${rest}m` : ''}`;
  }

  function nextBeat(at) {
    const d = new Date(Number(at) * 1000);
    if (at == null || Number.isNaN(d.getTime())) return '';
    if (d.getTime() <= Date.now()) return ', next due now';
    const clock = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit',
                                             second: '2-digit' });
    return `, next by <time datetime="${d.toISOString()}">${esc(clock)}</time>`;
  }

  function timerSection(timerState) {
    const timers = [...(timerState?.timers || [])]
      .filter(timer => Number.isFinite(Number(timer.due)))
      .sort((a, b) => a.due - b.due);
    const listed = new Set(timers.map(timer => String(timer.id)));
    for (const id of cancellingTimers.keys()) {
      if (!listed.has(id)) cancellingTimers.delete(id);
    }
    const body = timers.length
      ? '<ol class="il-timers">' + timers.map(timer => {
          const at = new Date(Number(timer.due) * 1000);
          const clock = Number.isFinite(at.getTime())
            ? at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
          const label = timer.label || 'timer';
          const pending = cancellingTimers.get(String(timer.id));
          return `<li><span class="il-timer-label">${esc(label)}</span>` +
            `<strong>${esc(remaining(timer.due))}</strong>` +
            `<button type="button" class="il-cancel" data-timer="${esc(timer.id)}"` +
            ` aria-label="${esc(`cancel timer: ${label}`)}"` +
            `${pending === 'cancelling…' ? ' disabled' : ''}>${esc(pending || 'cancel')}</button>` +
            (clock ? `<time datetime="${at.toISOString()}">${esc(clock)}</time>` : '') +
            '</li>';
        }).join('') + '</ol>'
      : '<p class="il-off">no timers pending</p>';
    return { html: section('timers', body), count: timers.length };
  }

  // A quiet stretch writes the same line every time she wakes — "thought about
  // X; chose not to interrupt" four times in an hour is four true entries and
  // one fact. Fold consecutive entries with identical text into one, spanning
  // the stretch. Runs AFTER the `hers` filter, so an entry this panel doesn't
  // show can't break a run the reader sees as continuous. Day files are
  // chronological, so `time` is the first and `until` the last.
  function collapse(entries) {
    const out = [];
    for (const e of entries) {
      const last = out[out.length - 1];
      if (last && last.text === e.text) {
        last.until = e.time;
        last.count += 1;
      } else {
        out.push({ ...e, until: e.time, count: 1 });
      }
    }
    return out;
  }

  function journalLine(e) {
    const when = e.count > 1 ? `${esc(e.time)} – ${esc(e.until)}` : esc(e.time);
    const times = e.count > 1 ? ` <span class="il-x">×${e.count}</span>` : '';
    return `<li><span class="il-t">${when}${times}</span> ${esc(e.text)}</li>`;
  }

  // ---- her reading (SPEC §7.7, §24.3) -------------------------------------
  //
  // A `research` call answers in 12ms and then spends the next half hour of
  // this machine on documents nobody has seen. These three blocks are that
  // made visible: what she's reading, what it costs in model calls, and the
  // buttons that stop it without losing the document.

  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

  const OVER = ['done', 'error', 'stopped'];
  const liveRuns = (read) => (read?.runs || []).filter(r => !OVER.includes(r.stage));
  const countLive = (read) => liveRuns(read).length + (read?.reading ? 1 : 0);

  // A stop is cooperative: it lands after the passage she's on, which is a
  // model call away — but the click has to look like it landed *now*. This set
  // is what the button reads from in the gap between the POST and the server
  // admitting it; the moment the server says `stopping`, the server is the one
  // telling the truth and the optimistic note is dropped.
  const asked = new Set();          // "" = the read in flight, otherwise a run id

  function pausing(key, serverSays) {
    if (serverSays) asked.delete(key);
    return serverSays || asked.has(key);
  }

  function stopButton(key, off, label) {
    return `<button class="il-stop" data-stop="${esc(key)}"` +
      `${off ? ' disabled' : ''}>${off ? 'busy pausing' : label}</button>`;
  }

  function bar(done, total) {
    const pct = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
    return `<span class="il-bar"><i style="width:${pct}%"></i></span>`;
  }

  function readingNow(r) {
    if (!r) return '';
    const how = r.digested ? 'in notes' : 'word for word';
    const off = pausing('', Boolean(r.stopping));
    return `<div class="il-read">` +
      `<p class="il-read-doc">${esc(r.doc)}` +
      `<span class="il-prov"> · ${how}${r.resumed ? ' · resumed' : ''}` +
      `${off ? ' · stopping after this passage' : ''}</span></p>` +
      bar(r.done, r.passages) +
      `<p class="il-read-n">${r.done} / ${r.passages} passages · ` +
      `${r.calls_done} of ~${r.calls} model calls</p>` +
      stopButton('', off, 'stop reading') + '</div>';
  }

  function runRow(run) {
    const live = !OVER.includes(run.stage);
    const pages = run.pages || [];
    const bits = [esc(run.stage)];
    if (run.found != null) bits.push(plural(run.found, 'result', 'results'));
    if (pages.length) bits.push(`${run.read}/${pages.length} read`);
    if (run.calls) bits.push(`~${run.calls} model calls`);
    bits.push(`${Math.round(run.elapsed_s)}s`);
    return `<div class="il-run${live ? ' on' : ''}">` +
      `<p class="il-run-top"><b>${esc(run.topic)}</b>` +
      (live ? stopButton(run.id, pausing(run.id, run.stage === 'stopping'), 'stop')
            : '') +
      `</p><p class="il-prov">${bits.map(esc).join(' · ')}</p>` +
      (pages.length
        ? '<ul class="il-pages">' + pages.map(p =>
            `<li class="p-${esc(p.state)}"><span class="il-t">${esc(p.state)}</span> ` +
            `${esc(p.title || p.url)}` +
            (p.calls ? ` <span class="il-prov">(~${p.calls} calls)</span>` : '') +
            '</li>').join('') + '</ul>'
        : '') + '</div>';
  }

  function heldRow(h) {
    const left = h.passages ? `${h.passages - h.done} of ${h.passages} passages` :
      'not started';
    return `<div class="il-held"><p class="il-held-doc">${esc(h.doc)}</p>` +
      `<p class="il-prov">${esc(h.reason)} · ${esc(left)} left` +
      (h.remaining_calls ? ` · ~${h.remaining_calls} model calls to finish` : '') +
      `</p><button class="il-go" data-resume="${esc(h.doc)}">resume reading</button>` +
      '</div>';
  }

  function readingSections(read) {
    const n = countLive(read);
    busy = n > 0;
    markTab(n);
    if (!read) return { now: '', history: '', live: 0, held: 0 };
    // forget the optimistic notes for anything that has since finished — a run
    // id that comes round again must not inherit an old click's "pausing"
    if (!read.reading) asked.delete('');
    const ids = new Set(liveRuns(read).map(r => r.id));
    for (const key of [...asked]) if (key && !ids.has(key)) asked.delete(key);

    const runs = (read.runs || []).slice().reverse();
    const live = runs.filter(r => !OVER.includes(r.stage));
    let now = '';
    if (read.reading || live.length) {
      now += section('she is reading',
        (readingNow(read.reading) + live.map(runRow).join('')) ||
        '<p class="il-off">looking things up</p>');
    }
    if ((read.held || []).length) {
      now += section('held — waiting on you',
        '<p class="il-off">stopped, and kept. Nothing here is read again ' +
        'until you say so.</p>' + read.held.map(heldRow).join(''));
    }
    const past = runs.filter(r => OVER.includes(r.stage));
    let history = '';
    if (past.length && !live.length) {
      history = section('what she looked up', past.slice(0, 3).map(runRow).join(''));
    }
    return { now, history, live: n, held: (read.held || []).length };
  }

  // Her own goals are marked as hers and nothing else about them is hidden:
  // the raw provenance stays visible beside the plain-language tag, because
  // `strategy:2026-08-23` is the thing you would grep for and "she filed this"
  // is the thing you can read at a glance. Both, not one. `goal:<id>` is one a
  // goal step filed (SPEC §22.1c) and `muse:<day>` one her free time filed
  // (§22.7) — hers as much as the night's.
  const HERS = ['strategy:', 'goal:', 'muse:'];

  function visibleIntentions(goals) {
    const crossed = (g) => g.state === 'abandoned' || droppingGoals.has(g.id);
    return [
      ...goals.filter(g => !crossed(g)),
      ...goals.filter(crossed).slice(-5),
    ];
  }

  function deskPath(g) {
    // MindLoop.GOAL_DESK — the snapshot names it so this panel does not invent it.
    return g.desk || `goals/${g.id}.md`;
  }

  function deskBody(id) {
    const cached = deskCache.get(id);
    if (!cached) return 'opening…';
    if (cached.missing) return "she hasn't written this one up yet.";
    return cached.text;
  }

  function goalRow(g) {
    deskPaths.set(g.id, deskPath(g));
    const hers = HERS.some(p => String(g.provenance || '').startsWith(p));
    const abandoned = g.state === 'abandoned';
    if (abandoned) droppingGoals.delete(g.id);
    const dropping = !abandoned && droppingGoals.has(g.id);
    const open = !abandoned && !dropping;
    const looking = openDesks.has(g.id);
    const status = {active: 'Working', pending: 'Queued', waiting: 'Waiting', abandoned: 'Cancelled'}[g.state];
    const progress = [status, g.waiting_on ? 'For ' + g.waiting_on : '',
      g.steps ? plural(g.steps, 'step', 'steps') : '', g.last_step ? when(g.last_step) : '']
      .filter(Boolean).join(' · ');
    return `<li class="g-${esc(open ? g.state : 'abandoned')}` +
      `${hers ? ' g-hers' : ''}">` +
      `<span class="il-progress">${esc(progress)}</span><span class="il-goal-line">` +
      (hers ? '<span class="il-hers">she filed this</span> ' : '') +
      `${esc(g.text)}` +
      `</span>` +
      `<span class="il-goal-actions">` +
      `<button type="button" class="il-look" data-desk="${esc(g.id)}" ` +
      `data-path="${esc(deskPath(g))}">` +
      `${looking ? 'fold file away' : 'view file'}</button>` +
      (open ? `<button type="button" class="il-drop" data-goal="${esc(g.id)}">let go` +
              '</button>' : '') +
      `</span>` +
      `<span class="il-prov">(${esc(g.kind)} · ${esc(g.provenance)}` +
      `${open ? '' : dropping ? ' · letting go' : ' · let go'})</span>` +
      (looking
        ? `<pre class="il-content il-desk">${esc(deskBody(g.id))}</pre>`
        : '') +
      '</li>';
  }

  // ---- finished lately (SPEC §22.8, §24.3) ----------------------------------
  // A goal used to leave this panel the moment it was done, and took with it
  // the one place the file she wrote for you overnight could be found. The last
  // few days' finished work, newest first: what it was, when, whether she has
  // told you, and every file the work went to — each opening in place.
  const FINISHED_DAYS = 3;

  function finishedLately(goals) {
    const since = Date.now() - FINISHED_DAYS * 86400000;
    const at = (g) => new Date(g.closed || '').getTime();
    return goals
      .filter(g => g.state === 'done' && g.kind === 'task' &&
        !String(g.provenance || '').startsWith('maintenance:') &&
        Number.isFinite(at(g)) && at(g) >= since)
      .sort((a, b) => at(b) - at(a));
  }

  function madeRow(g, path) {
    const id = `made:${g.id}:${path}`;
    deskPaths.set(id, path);
    const looking = openDesks.has(id);
    const cached = deskCache.get(id);
    const body = !cached ? 'opening…'
      : cached.missing ? 'it is no longer on her desk.' : cached.text;
    return `<li><code class="il-path">${esc(path)}</code>` +
      `<button type="button" class="il-look" data-desk="${esc(id)}" ` +
      `data-path="${esc(path)}">${looking ? 'fold it away' : 'open'}</button>` +
      `<button data-workspace="${esc(path)}">Open in Files</button>` +
      (looking ? `<pre class="il-content il-desk">${esc(body)}</pre>` : '') +
      '</li>';
  }

  function finishedRow(g) {
    deskPaths.set(g.id, deskPath(g));
    const hers = HERS.some(p => String(g.provenance || '').startsWith(p));
    const looking = openDesks.has(g.id);
    const made = g.made || [];
    return `<li class="g-done${g.heard ? '' : ' g-untold'}${hers ? ' g-hers' : ''}">` +
      `<span class="il-goal-line">` +
      (g.heard ? '' : '<span class="il-untold">new</span> ') +
      (hers ? '<span class="il-hers">she filed this</span> ' : '') +
      `${esc(g.text)}</span>` +
      `<span class="il-goal-actions">` +
      `<button type="button" class="il-look" data-desk="${esc(g.id)}" ` +
      `data-path="${esc(deskPath(g))}">` +
      `${looking ? 'fold her notes away' : 'her notes'}</button></span>` +
      `<span class="il-prov">finished ${esc(when(g.closed))} · ` +
      `${g.heard ? 'she has told you' : 'not mentioned to you yet'} · ` +
      `${esc(g.kind)} · ${esc(g.provenance)}</span>` +
      (made.length
        ? '<ul class="il-made">' + made.map(p => madeRow(g, p)).join('') + '</ul>'
        : '') +
      (looking ? `<pre class="il-content il-desk">${esc(deskBody(g.id))}</pre>` : '') +
      '</li>';
  }

  // ---- documents you handed her (SPEC §34.6) ---------------------------------
  // Newest first. A waiting one says when she will get to it; a read one says
  // what came of it. Each opens in place, in the viewer a goal's desk file uses.
  function when(iso) {
    const d = new Date(iso || '');
    if (Number.isNaN(d.getTime())) return '';
    const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return d.toDateString() === new Date().toDateString() ? time
      : `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${time}`;
  }

  function handedRow(h, wakes) {
    const id = `handed:${h.path}`;
    deskPaths.set(id, h.path);
    const looking = openDesks.has(id);
    const read = h.state === 'read';
    const gone = h.state === 'gone';
    const status = read ? `read ${when(h.read_at)}`
      : gone ? 'gone from her desk before she read it'
      : wakes ? 'not read yet' : "not read yet — she'll read it when you're back";
    const cached = deskCache.get(id);
    const body = !cached ? 'opening…'
      : cached.missing ? 'it is no longer on her desk.' : cached.text;
    return `<li class="h-${esc(h.state || 'waiting')}">` +
      `<span class="il-goal-line">` +
      (read || gone ? '' : '<span class="il-unread">unread</span> ') +
      `${esc(h.name || h.path)}</span>` +
      `<span class="il-prov">${esc(status)} · handed ${esc(when(h.at))} · ` +
      `${esc(h.path)}</span>` +
      (read && h.outcome ? `<span class="il-outcome">${esc(h.outcome)}</span>` : '') +
      (gone ? '' : `<span class="il-goal-actions"><button type="button" class="il-look" ` +
        `data-desk="${esc(id)}" data-path="${esc(h.path)}">` +
        `${looking ? 'fold it away' : 'view document'}</button></span>`) +
      (gone ? '' : `<button data-workspace="${esc(h.path)}">Open in Files</button>`) +
      (looking ? `<pre class="il-content il-desk">${esc(body)}</pre>` : '') +
      '</li>';
  }

  // The switch sits here, on the list it governs, rather than in the settings
  // dialog — a permission you can only find by leaving the page that shows you
  // why you'd want it is a permission nobody revokes in time. Two buttons side
  // by side, with the live one marked: no hunting for which way a checkbox
  // means "off".
  function filingSwitch(f) {
    if (!f) return '';
    const btn = (on, label) =>
      `<button class="il-sw${f.enabled === on ? ' on' : ''}" ` +
      `data-filing="${on}"${f.enabled === on ? ' disabled' : ''}>${label}</button>`;
    return '<p class="il-filing">goals of her own ' +
      btn(true, 'on') + btn(false, 'off') +
      `<span class="il-prov"> ${f.open} of ${f.max} open</span></p>`;
  }

  async function render() {
    const token = ++latest;
    await runtimeReady;
    let unavailable = 'Inner Life is unavailable. Try again shortly.';
    let state, journal, timerState, read = null, blockRows = [];
    try {
      // Timers live even when the mind is off and have their own runtime route.
      // Treat an older/degraded host without that route as an empty board rather
      // than losing the rest of this surface with it.
      const timerRequest = Promise.resolve()
        .then(() => fetch(apiPath('/api/timers')))
        .catch(() => null);
      // The shelf only when it is on screen (or never yet fetched): a heartbeat
      // every two seconds while she reads should not re-list the whole shelf
      // behind a view you are not looking at.
      const shelfRequest = activeView === 'plans' || !shelf ? loadShelf() : null;
      // Blocks (SPEC §41.7): only what the panel may show — a stage the block
      // and you both let it, and every stage parked for your answer. A host
      // without the route is a host without blocks, not a broken panel.
      const blockRequest = Promise.resolve()
        .then(() => fetch(apiPath('/api/mind/blocks/panel')))
        .then((res) => (res.ok ? res.json() : null))
        .catch(() => null);
      const [a, b, c, d, , blocks] = await Promise.all([
        fetch(apiPath('/api/mind')).catch(() => null),
        fetch(apiPath(`/api/mind/journal?days=${daysShown}`)).catch(() => null),
        fetch(apiPath('/api/mind/reading')).catch(() => null), timerRequest, shelfRequest, blockRequest]);
      timerState = d?.ok ? await d.json() : null;
      if (a?.status === 503) unavailable = 'Autonomous activity is off or still starting. You can still review memory and timers.';
      blockRows = blocks?.rows || [];
      if (!a?.ok) throw new Error(unavailable);
      state = await a.json();
      journal = b?.ok ? await b.json() : { days: [] };
      read = c?.ok ? await c.json() : null;
      if (token !== latest) return;
    } catch {
      if (token !== latest) return;
      busy = false;              // nothing to watch; back to the slow cadence
      markTab(0);
      repaint(section('Inner Life', `<p class="il-off">${unavailable}</p>
        <button data-memory>Review memory</button> <button data-reload>Retry</button>`) +
        (timerState ? timerSection(timerState).html : '<p role="status">Timers unavailable</p>'));
      return;
    }

    const stateLabel = STATE_META[canonicalState(state.state)].label;
    // "Where you two are: friend" — inside right now, under the state, because
    // it is the same kind of fact: where she is, not something she is doing.
    const whereHtml = blockRows.filter(r => r.value != null).map(row =>
      `<p class="il-block"><b>${esc(row.label)}:</b> ${esc(row.value)}` +
      (row.line ? `<span class="il-prov"> — ${esc(row.line)}</span>` : '') + '</p>').join('');
    // "by": a signal wakes her early, nothing wakes her late. Two different
    // counts on purpose — every line the chat tags "she spoke first" (a
    // greeting among them), and the Gate 2 reach-outs spent against the cap.
    const activity = {idle:'Taking a quiet moment', engaged:'Here with you',
      dormant:'Resting', dream:'Reflecting on earlier days'}[canonicalState(state.state)];
    const budgetSpent = Boolean(state.budget?.spent) || (
      state.budget?.daily_tokens > 0 && state.budget.spent_tokens >= state.budget.daily_tokens);
    const budgetHits = Number(state.budget?.recent_hits || 0);
    const budgetWarn = (budgetSpent || budgetHits >= 2)
      ? `<p class="il-budget-warn">${esc(budgetSpent
          ? (budgetHits >= 2
              ? `Daily thinking budget reached (${budgetHits}× in the last 7 days) — autonomous thinking is paused until midnight.`
              : 'Daily thinking budget reached — autonomous thinking is paused until midnight.')
          : `Daily thinking budget hit on ${budgetHits} of the last 7 days.`)} ` +
        '<a href="/settings/#mind">Raise MIND_DAILY_TOKENS</a></p>'
      : '';
    const today = thinking({ used: state.budget?.spent_tokens, local: state.budget?.local_tokens,
      cap: state.budget?.daily_tokens, capped: state.budget?.capped });
    const activityHtml = section('right now',
      `<h4 class="il-activity">${esc(activity || stateLabel)}</h4>${budgetWarn}${whereHtml}
       <details class="il-stats"><summary>Activity details</summary><p class="il-state"><b>${esc(stateLabel)}</b> · a heartbeat every ` +
      `${Math.round(state.cadence_s)}s` + nextBeat(state.next_tick_at) +
      (state.spoke_first_today != null
        ? ` · spoke first ${state.spoke_first_today}× today` : '') +
      ` · ${state.interrupts_today} of ${state.interrupts_per_day ?? '?'} ` +
      'reach-outs today' +
      (state.dream_backlog.length
        ? ` · ${state.dream_backlog.length} day(s) to dream on` : '') +
      `</p><p class="il-budget">thinking today: ${Number(today.value).toLocaleString()}` +
      (today.cap ? ` of ${Number(today.cap).toLocaleString()}` : '') +
      ` tokens · ${esc(today.note)}</p></details>`);

    const timers = timerSection(timerState);
    let nowHtml = '';

    // Above decisions and plans on purpose: this is the only block with
    // something spending the machine *while you read it*.
    const reading = readingSections(read);


    const edits = state.pending_edits || [];
    pendingById.clear();
    for (const e of edits) pendingById.set(e.id, e);
    for (const id of [...editDrafts.keys()]) {
      if (!pendingById.has(id)) { editDrafts.delete(id); editErrors.delete(id); }
    }
    const parked = blockRows.filter(r => r.pending);
    const parkedNames = new Set(parked.map(r => r.name));
    for (const name of [...blockErrors.keys()]) {
      if (!parkedNames.has(name)) blockErrors.delete(name);
    }
    if (edits.length || parked.length) {
      nowHtml += section('she asks — edits waiting on you',
        parked.map(blockAsk).join('') + edits.map(editBlock).join(''));
    }

    const questions = state.questions || [];
    if (questions.length) nowHtml += section('Waiting for you', questions.map(q =>
      `<div class="il-ready"><p>${esc(q.task)}</p><strong>${esc(q.text)}</strong>
       <goal-choice data-key="${esc(q.id)}"></goal-choice></div>`).join(''));
    if (state.interests?.length) nowHtml += section('Interests', state.interests.map(item =>
      `<div class="il-ready"><strong>${esc(item.title)}</strong>
       <p>${esc(item.next)}</p>
       ${item.since ? '<p>First noticed ' + shelfWhen(item.since) + '</p>' : ''}
       ${item.explored ? '<p>Last explored ' + shelfWhen(item.explored) + '</p>' : ''}
       ${item.mentioned ? '<p>Last mentioned ' + shelfWhen(item.mentioned) + '</p>' : ''}
       <details><summary>View source · ${esc(item.source)}</summary>
       <p>${esc(item.ref)}</p>
       ${item.source === 'Research' ? `<button data-shelf="${esc(item.ref)}">Open research</button>` : ''}
       ${item.source === 'Desk' ? `<button data-workspace="${esc(item.ref)}">Open in Files</button>` : ''}
       </details>
       <button data-explore="${esc(item.title)}">Explore together</button>
       <button data-aside="${esc(item.id)}">Set aside</button></div>`).join(''));

    const finished = finishedLately(state.goals || []);
    const untold = finished.filter(g => !g.heard).length;
    const ready = finished.filter(g => !g.heard && g.made?.length);
    if (ready.length) nowHtml += section('Ready for you', ready.map(g =>
      `<div class="il-ready"><p>${esc(g.text)}</p>
       <button data-workspace="${esc(g.made[0])}">Open result</button></div>`).join(''));
    nowHtml += reading.now + activityHtml + (timerState ? timers.html : '<p>Timers unavailable</p>');
    const goals = (state.goals || []).filter(g => g.state !== 'done');
    const maintenance = goals.filter(g => g.kind === 'maintenance' ||
      String(g.provenance || '').startsWith('maintenance:'));
    const order = ['waiting', 'active', 'pending', 'abandoned'];
    const intentions = visibleIntentions(goals.filter(g => !maintenance.includes(g)))
      .sort((a,b) => order.indexOf(a.state) - order.indexOf(b.state));
    const filing = state.goal_filing;
    let plansHtml = '';
    if (intentions.length || filing) {
      const labels = {waiting:'Waiting for input', active:'In progress', pending:'Up next', abandoned:'Cancelled'};
      const groups = new Map();
      for (const goal of intentions) {
        const label = labels[goal.state] || 'Open';
        if (!groups.has(label)) groups.set(label, []);
        groups.get(label).push(goal);
      }
      plansHtml += section('on her mind', filingSwitch(filing) +
        ([...groups].map(([label, rows]) => `<h4 class="il-activity">${label}</h4>` +
          '<ul class="il-goals">' + rows.map(goalRow).join('') + '</ul>').join('') ||
          '<p class="il-off">No current plans.</p>'));
    }
    if (finished.length) {
      plansHtml += section('finished lately',
        `<p class="il-off">${untold ? `${untold} she hasn’t mentioned yet` : 'all mentioned'}` +
        ` · the last ${FINISHED_DAYS} days, and where the work went</p>` +
        '<ul class="il-goals il-finished">' + finished.map(finishedRow).join('') + '</ul>');
    }
    if (maintenance.length) {
      plansHtml += '<details class="il-stats"><summary>System upkeep</summary>' + section('system upkeep',
        '<p class="il-off">automatic work kept separate from her own intentions</p>' +
        '<ul class="il-goals il-maintenance">' + maintenance.map(goalRow).join('') +
        '</ul>') + '</details>';
    }

    const handed = [...(state.handed || [])].reverse();
    const unread = handed.filter(h => (h.state || 'waiting') === 'waiting').length;
    if (handed.length) {
      plansHtml += section('handed to her',
        `<p class="il-off">${unread ? `${unread} not read yet` : 'all read'}` +
        ' · documents you gave her desk to read and decide about</p>' +
        '<ul class="il-goals il-handed">' +
        handed.map(h => handedRow(h, state.inbox_wake !== false)).join('') + '</ul>');
    }

    if (shelf?.total) plansHtml += section('the shelf', shelfBody(shelf));

    if (!plansHtml) plansHtml = section('plans', '<p class="il-off">nothing queued</p>');

    const days = journal.days || [];
    const historyHtml = section('Recent outcomes', finished.map(g =>
      `<details class="il-day"><summary>${esc(g.text)}</summary><p>${esc(when(g.closed))}</p>` +
      (g.made || []).map(path => `<button data-workspace="${esc(path)}">${esc(path)}</button>`).join('') +
      '</details>').join('') || '<p class="il-off">No recently finished tasks.</p>') +
      reading.history + section('Journal', days.map((d,i) =>
        `<details class="il-day" ${i ? '' : 'open'}><summary>${esc(d.day)}</summary><ul class="il-journal">` +
        collapse(d.entries.filter(e => e.hers)).map(journalLine).join('') + '</ul></details>'
      ).join('') || '<p class="il-off">No journal entries yet.</p>') +
      `<button data-days>${daysShown === 3 ? 'Show the last 30 days' : 'Show the last 3 days'}</button>`;

    const openGoals = goals.filter(g => g.state !== 'abandoned').length;
    // Pending decisions only (SPEC §42.6): a held read waits on the owner;
    // timers and live reads are activity, not asks.
    const needsAttention = questions.length + reading.held + edits.length + parked.length;
    const html = navigation({
      now: needsAttention,
      plans: openGoals + unread + untold,
      history: days.length,
    }) + page('now', nowHtml) + page('plans', plansHtml) + page('history', historyHtml);
    repaint(html);
  }

  // One page of the shelf into `shelf`. A page that has emptied under you —
  // documents forgotten since you paged to it — falls back to the last page
  // there still is. A failed listing keeps the last one rather than blanking it.
  async function loadShelf() {
    const token = ++shelfSerial;
    const fetchPage = async () => {
      const res = await fetch(apiPath(
        `/api/mind/research?offset=${shelfPage * SHELF_PAGE}&limit=${SHELF_PAGE}`));
      if (!res.ok) throw new Error(String(res.status));
      return res.json();
    };
    try {
      let got = await fetchPage();
      if (token !== shelfSerial) return;
      const last = Math.max(0, Math.ceil((got.total || 0) / SHELF_PAGE) - 1);
      if (shelfPage > last) {
        shelfPage = last;
        got = await fetchPage();
        if (token !== shelfSerial) return;
      }
      shelf = { files: got.files || [], total: got.total || 0, page: shelfPage };
    } catch { /* an older host, or a mind with no shelf: keep what we had */ }
  }

  function shelfWhen(mtime) {
    const d = new Date(Number(mtime) * 1000);
    if (mtime == null || Number.isNaN(d.getTime())) return '';
    const label = d.toLocaleString([], { year: 'numeric', month: 'short', day: 'numeric',
                                        hour: '2-digit', minute: '2-digit' });
    return `<time datetime="${d.toISOString()}" title="last modified">${esc(label)}</time>`;
  }

  // Newest first, each name the control that opens it, its last-modified date
  // beside it, and a pager under the list as soon as there is more than a page.
  function shelfBody({ files, total, page }) {
    const pages = Math.ceil(total / SHELF_PAGE);
    const first = page * SHELF_PAGE + 1;
    const rows = '<ul class="il-shelf">' + files.map(f =>
      `<li><button type="button" class="il-shelf-open" data-shelf="${esc(f.name)}" ` +
      `title="${esc(`read ${f.name}`)}">${esc(f.name)}</button>${shelfWhen(f.mtime)}</li>`
    ).join('') + '</ul>';
    const pager = pages > 1
      ? '<div class="il-shelf-pager">' +
        `<button type="button" class="il-turn" data-shelf-page="${page - 1}"` +
        `${page === 0 ? ' disabled' : ''}>‹ newer</button>` +
        `<span>${first}–${first + files.length - 1} of ${total} · page ` +
        `${page + 1} of ${pages}</span>` +
        `<button type="button" class="il-turn" data-shelf-page="${page + 1}"` +
        `${page >= pages - 1 ? ' disabled' : ''}>older ›</button></div>`
      : `<p class="il-off">${total === 1 ? 'one document' : `${total} documents`}` +
        ' · newest first</p>';
    return rows + pager;
  }

  // What a queued edit changes, then the whole file folded under it. A persona
  // proposal is the entire new file; the change is usually a few lines at the
  // end of it, and the reader came to rule on the change.
  function diffHtml(e) {
    const lines = e.diff || [];
    if (!lines.length) return '<p class="il-off">no change to the file as it stands</p>';
    // One block per line and nothing between them: the marker is drawn by the
    // stylesheet, in a gutter, so a wrapped line hangs under its own text.
    return `<div class="il-diff" data-keep="diff-${esc(e.id)}">` + lines.map(line => {
      if (line === '…') return '<span class="il-gap">…</span>';
      const cls = line[0] === '+' ? 'il-add' : line[0] === '-' ? 'il-del' : 'il-ctx';
      return `<span class="${cls}">${esc(line.slice(1))}</span>`;
    }).join('') + '</div>';
  }

  // A stage a block parked for you (§41.3 approve): she thinks she is there,
  // here is why, and the two answers. The evidence is the quotes the run moved
  // on — your own words, shown back to you, never anyone else's.
  function blockAsk(row) {
    const p = row.pending || {};
    const name = esc(row.name);
    const answering = answeringBlocks.get(row.name);
    const err = blockErrors.get(row.name);
    const quotes = (p.evidence || []).slice(0, 3)
      .map(q => `<li>“${esc(q)}”</li>`).join('');
    return `<div class="il-edit il-block-ask"><p><b>${esc(row.title || row.label)}</b>: ` +
      `she thinks she has reached <b>${esc(p.to)}</b>` +
      (p.from ? ` (from ${esc(p.from)})` : '') + '. Here’s why.</p>' +
      (quotes ? `<ul class="il-quotes">${quotes}</ul>` : '') +
      (answering
        ? `<p class="il-off">${esc(answering)}</p>`
        : `<div class="il-actions"><button type="button" class="il-ok" ` +
          `data-block-answer="yes" data-block="${name}" data-ref="${esc(p.id)}">approve</button>` +
          `<button type="button" class="il-no" data-block-answer="no" ` +
          `data-block="${name}" data-ref="${esc(p.id)}">not yet</button></div>` +
          (err ? `<p class="il-off">${esc(err)}</p>` : '')) +
      '</div>';
  }

  function editBlock(e) {
    const id = esc(e.id);
    const drafting = editDrafts.has(e.id);
    const error = editErrors.get(e.id);
    const body = drafting
      ? `<textarea class="il-draft" data-draft="${id}" data-keep="draft-${id}" ` +
        `spellcheck="false" aria-label="your version of ${esc(e.surface)}">` +
        `${esc(editDrafts.get(e.id))}</textarea>` +
        '<p class="il-off">approving applies your version instead of hers, ' +
        'checked by the same rules hers passed</p>'
      : (e.stale ? `<p class="il-stale">${esc(e.stale)} — reject it, or edit it ` +
          'into your own version</p><p class="il-label">what she asked to change</p>'
        : '<p class="il-label">what changes</p>') + diffHtml(e) +
        `<details class="il-whole" data-whole="${id}"${wholeOpen.has(e.id) ? ' open' : ''}>` +
        `<summary>${e.stale ? 'her whole version, as she wrote it' : 'the whole file after'}</summary>` +
        `<pre class="il-content" data-keep="whole-${id}">${esc(e.content)}</pre></details>`;
    return `<div class="il-edit" data-id="${id}">` +
      `<p class="il-surface">${esc(e.surface)}</p>` +
      `<p class="il-reason">${esc(e.reason)}</p>` + body +
      // a 409 says what the stale notice above now says; don't say it twice
      (error && (drafting || !e.stale) ? `<p class="il-err" role="alert">${esc(error)}</p>` : '') +
      '<div class="il-actions">' +
      // stale: hers can't be approved as written, only your version of it
      (e.stale && !drafting
        ? `<button class="il-ok" data-id="${id}" data-stale disabled ` +
          'title="the file changed since she asked">approve</button>'
        : `<button class="il-ok" data-id="${id}">${drafting ? 'approve my version' : 'approve'}</button>`) +
      `<button class="il-no" data-id="${id}">reject</button>` +
      (drafting
        ? `<button class="il-aside" data-unrevise="${id}">discard my changes</button>`
        : `<button class="il-aside" data-revise="${id}">edit</button>`) +
      '</div></div>';
  }

  // The panel is rebuilt on every refresh (seconds apart while she reads) and
  // on every journal or state event. Whatever you were reading or typing in it
  // must survive that: nothing is touched when nothing changed, and otherwise
  // each scroll box keeps its place and the box you were typing in keeps its
  // focus and caret.
  function repaint(html) {
    if (html === lastHtml) return;
    lastHtml = html;
    const scrolls = new Map();
    panel.querySelectorAll('[data-keep]').forEach(el => scrolls.set(el.dataset.keep, el.scrollTop));
    const active = document.activeElement;
    const focusKey = active && panel.contains(active) ? active.dataset?.keep : null;
    const caret = focusKey && typeof active.selectionStart === 'number'
      ? [active.selectionStart, active.selectionEnd, active.selectionDirection] : null;
    const expanded = new Map([...panel.querySelectorAll('details')].map(d =>
      [d.querySelector('summary')?.textContent, d.open]));
    const focusedTab = active?.dataset?.ilView;
    panel.innerHTML = html;
    panel.querySelectorAll('details').forEach(d => {
      const key = d.querySelector('summary')?.textContent;
      if (expanded.has(key)) d.open = expanded.get(key);
    });
    if (focusedTab) panel.querySelector('.il-nav .on')?.focus({ preventScroll:true });
    panel.querySelectorAll('[data-keep]').forEach(el => {
      if (scrolls.has(el.dataset.keep)) el.scrollTop = scrolls.get(el.dataset.keep);
    });
    if (focusKey) {
      const el = panel.querySelector(`[data-keep="${CSS.escape(focusKey)}"]`);
      if (el) {
        el.focus({ preventScroll: true });
        if (caret) el.setSelectionRange(...caret);
      }
    }
  }

  panel.addEventListener('click', async (ev) => {
    const explore = ev.target.closest('[data-explore]');
    if (explore) {
      const input = document.querySelector('#text');
      show('chat');
      if (input) {
        input.value += (input.value ? ' ' : '') + 'Let’s explore this together — ' + explore.dataset.explore;
        input.dispatchEvent(new Event('input', {bubbles:true}));
        input.focus();
      }
    }
    const aside = ev.target.closest('[data-aside]');
    if (!aside) return;
    aside.disabled = true;
    try {
      await request(apiPath('/api/mind/interests/' + encodeURIComponent(aside.dataset.aside) + '/aside'),
        {method:'POST',body:'{}'});
      await render();
    } catch (err) {
      aside.disabled = false;
      aside.textContent = detailMessage(err.message);
    }
  });

  panel.addEventListener('click', (ev) => {
    if (ev.target.closest('[data-days]')) {
      daysShown = daysShown === 3 ? 30 : 3;
      render().then(() => panel.querySelector('[data-days]')?.focus());
      return;
    }
    if (ev.target.closest('[data-reload]')) { render(); return; }
    const file = ev.target.closest('[data-workspace]');
    if (file) window.dispatchEvent(new CustomEvent('open-workspace', { detail:file.dataset.workspace }));
    const next = ev.target.closest?.('[data-il-view]')?.dataset.ilView;
    if (!next || next === activeView) return;
    positions.set(activeView, panel.scrollTop);
    activeView = next;
    panel.querySelectorAll('[data-il-view]').forEach(button => {
      const on = button.dataset.ilView === activeView;
      button.classList.toggle('on', on);
      button.setAttribute('aria-selected', String(on));
      button.tabIndex = on ? 0 : -1;
    });
    panel.querySelectorAll('[data-il-page]').forEach(view => {
      view.hidden = view.dataset.ilPage !== activeView;
    });
    panel.scrollTop = positions.get(next) || 0;
    // the shelf is only listed while it is in view, so arriving at it lists it
    if (activeView === 'plans') render();
  });

  panel.addEventListener('keydown', event => {
    if (!event.target.matches('[data-il-view]')) return;
    const tabs = [...panel.querySelectorAll('[data-il-view]')];
    const i = tabs.indexOf(event.target);
    const index = {ArrowRight:(i+1)%3, ArrowLeft:(i+2)%3, Home:0, End:2}[event.key];
    if (index == null) return;
    event.preventDefault();
    tabs[index].focus();
    tabs[index].click();
  });

  // the shelf: a name opens it in the chat's popup reader; the pager turns
  panel.addEventListener('click', (ev) => {
    const doc = ev.target.closest?.('[data-shelf]');
    if (doc) {
      window.WorldChat?.openShelfDoc?.(doc.dataset.shelf);
      return;
    }
    const turn = ev.target.closest?.('[data-shelf-page]');
    if (!turn || turn.disabled) return;
    shelfPage = Math.max(0, Number(turn.dataset.shelfPage) || 0);
    render();
  });

  // stop / resume. The stop button carries the run id, or "" for "whatever she
  // is reading this second" — the two are separate because a run can be stopped
  // before it has started reading anything.
  panel.addEventListener('click', async (ev) => {
    const el = ev.target;
    const stop = el?.dataset?.stop;
    const resume = el?.dataset?.resume;
    if (stop === undefined && resume === undefined) return;
    if (el.disabled) return;
    el.disabled = true;
    // "busy pausing" the instant it is clicked, and it stays that way through
    // every re-render until the passage in flight ends — the wait is the point,
    // and a button that says nothing during it reads as a button that missed.
    if (stop !== undefined) asked.add(stop);
    el.textContent = stop !== undefined ? 'busy pausing' : 'resuming…';
    try {
      await runtimeReady;
      const [path, body] = stop !== undefined
        ? ['/api/mind/reading/stop', stop ? { run: stop } : {}]
        : ['/api/mind/reading/resume', { doc: resume }];
      const res = await fetch(apiPath(path), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        asked.delete(stop);
        el.textContent = 'that didn’t take — try again';
      }
    } catch {
      asked.delete(stop);
      el.textContent = 'no answer from her';
    }
    // a stop lands after the passage she's on, so give it a beat before asking
    setTimeout(render, 900);
  }, true);

  panel.addEventListener('click', async (ev) => {
    const id = ev.target?.dataset?.id;
    if (!id || !(ev.target.classList.contains('il-ok') ||
                 ev.target.classList.contains('il-no'))) return;
    const approve = ev.target.classList.contains('il-ok');
    const decision = { approve };
    if (approve && editDrafts.has(id)) decision.content = editDrafts.get(id);
    ev.target.disabled = true;
    try {
      await runtimeReady;
      const res = await fetch(apiPath(`/api/mind/edits/${encodeURIComponent(id)}`), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(decision),
      });
      if (res.status === 422 || res.status === 409) {
        // your version was refused (422), or hers no longer applies to the
        // file as it is (409): keep what you have, say why, let you fix it
        const why = await res.json().catch(() => ({}));
        editErrors.set(id, `not applied — ${detailMessage(why, 'the server refused it')}`);
        ev.target.disabled = false;
        render();
        return;
      }
      editDrafts.delete(id);
      editErrors.delete(id);
    } catch { /* the next refresh shows the truth either way */ }
    setTimeout(render, 1500);           // the loop applies it on its next tick
  });

  // Rewrite a queued edit before ruling on it: the proposal becomes a text box
  // holding her whole file, and approving sends your version instead.
  panel.addEventListener('click', (ev) => {
    const revise = ev.target?.dataset?.revise;
    const unrevise = ev.target?.dataset?.unrevise;
    if (revise && pendingById.has(revise)) {
      const e = pendingById.get(revise);
      editDrafts.set(revise, String(e.draft ?? e.content ?? ''));
      render().then(() => panel.querySelector(
        `[data-draft="${CSS.escape(revise)}"]`)?.focus({ preventScroll: true }));
    } else if (unrevise) {
      editDrafts.delete(unrevise);
      editErrors.delete(unrevise);
      render();
    }
  });
  panel.addEventListener('input', (ev) => {
    const id = ev.target?.dataset?.draft;
    if (id && editDrafts.has(id)) editDrafts.set(id, ev.target.value);
  });
  // `toggle` doesn't bubble; capture it so an open fold stays open on refresh
  panel.addEventListener('toggle', (ev) => {
    const id = ev.target?.dataset?.whole;
    if (!id) return;
    if (ev.target.open) wholeOpen.add(id); else wholeOpen.delete(id);
  }, true);

  // The desk file behind a one-line goal (SPEC §22.3, §24.3). Same fetch as
  // a report card in the transcript: folded until asked for, cached after.
  panel.addEventListener('click', (ev) => {
    const el = ev.target.closest?.('.il-look');
    if (!el || el.disabled) return;
    const id = el.dataset.desk;
    const path = el.dataset.path;
    if (!id) return;
    toggleDesk(id, path);
  });

  async function toggleDesk(id, path) {
    if (openDesks.has(id)) {
      openDesks.delete(id);
      render();
      return;
    }
    openDesks.add(id);
    if (deskCache.has(id) && !deskCache.get(id).missing) {
      render();
      return;
    }
    await loadDesk(id, path);
  }

  async function loadDesk(id, path) {
    if (deskPending.has(id)) return;
    const request = Symbol();
    deskPending.set(id, request);
    deskCache.delete(id);
    render();
    try {
      await runtimeReady;
      const res = await fetch(apiPath(
        '/api/mind/workspace/file?path=' + encodeURIComponent(path || '')));
      if (res.ok) {
        const data = await res.json();
        if (deskPending.get(id) !== request) return;
        deskCache.set(id, { text: data.text || '(it is empty)', missing: false });
      } else {
        if (deskPending.get(id) !== request) return;
        deskCache.set(id, { text: '', missing: true });
      }
    } catch {
      if (deskPending.get(id) !== request) return;
      deskCache.set(id, { text: '', missing: true });
    } finally {
      if (deskPending.get(id) === request) deskPending.delete(id);
    }
    if (openDesks.has(id)) render();
  }

  // Letting go of a goal, and the filing switch. Separate from the self-edit
  // handler above because these two are not rulings on something she asked for
  // — she did not ask, and that is exactly why they have to be one click.
  panel.addEventListener('click', async (ev) => {
    const el = ev.target.closest?.('button');
    if (!el) return;
    const goal = el.classList.contains('il-drop') ? el.dataset.goal : undefined;
    const filing = el.dataset.filing;
    if (goal === undefined && filing === undefined) return;
    if (el.disabled) return;
    el.disabled = true;
    const row = goal !== undefined ? el.closest('li') : null;
    if (goal !== undefined) {
      // The route queues a decision for the mind's next tick. Show the decision
      // now, and remember it across API-driven rerenders, rather than restoring
      // an apparently live button while the signal is still in flight.
      droppingGoals.add(goal);
      row?.classList.add('g-abandoned');
      el.textContent = 'letting go…';
    }
    try {
      await runtimeReady;
      const [path, body] = goal !== undefined
        ? [`/api/mind/goals/${encodeURIComponent(goal)}/abandon`, {}]
        : ['/api/mind/goals/filing', { enabled: filing === 'true' }];
      const res = await fetch(apiPath(path), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        if (goal !== undefined) droppingGoals.delete(goal);
        row?.classList.remove('g-abandoned');
        el.textContent = 'that didn’t take';
        el.disabled = false;
      } else if (goal !== undefined) {
        render();
      }
    } catch {
      if (goal !== undefined) droppingGoals.delete(goal);
      row?.classList.remove('g-abandoned');
      el.textContent = 'no answer from her';
      el.disabled = false;
    }
    // A dropped goal lands on her next tick; the switch has already landed.
    setTimeout(render, goal !== undefined ? 1500 : 300);
  });

  // Your answer to a parked block stage (§41.3). The route applies it at once
  // and says so on the bus; the `block` event re-renders every open room.
  panel.addEventListener('click', async (ev) => {
    const el = ev.target.closest?.('button[data-block-answer]');
    const name = el?.dataset.block;
    if (!name || el.disabled) return;
    const approve = el.dataset.blockAnswer === 'yes';
    blockErrors.delete(name);
    answeringBlocks.set(name, approve ? 'saying yes…' : 'saying not yet…');
    render();
    try {
      await runtimeReady;
      // the question shown, by its id: a stage parked since is not this one
      const res = await fetch(apiPath(`/api/mind/blocks/${encodeURIComponent(name)}/pending`), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approve, ref: el.dataset.ref || '' }),
      });
      answeringBlocks.delete(name);
      if (!res.ok) {
        blockErrors.set(name, detailMessage(await res.json().catch(() => null),
          res.status === 409 ? 'that question was already answered or replaced' : 'that didn’t take'));
      }
    } catch {
      answeringBlocks.delete(name);
      blockErrors.set(name, 'no answer from her');
    }
    render();
  });

  // Cancelling a countdown (SPEC §7.5). The board's own write, so it is gone
  // the moment the route answers; the `timers` event that follows is what
  // takes the row away, in this room and every other one open.
  panel.addEventListener('click', async (ev) => {
    const el = ev.target.closest?.('button.il-cancel');
    const id = el?.dataset.timer;
    if (!id || el.disabled) return;
    cancellingTimers.set(id, 'cancelling…');
    el.disabled = true;
    el.textContent = 'cancelling…';
    try {
      await runtimeReady;
      const res = await fetch(apiPath(`/api/timers/${encodeURIComponent(id)}/cancel`), {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      if (res.ok) cancellingTimers.delete(id);
      else cancellingTimers.set(id, res.status === 404 ? 'already gone' : 'that didn’t take');
    } catch {
      cancellingTimers.set(id, 'no answer from her');
    }
    render();
  });

  // One timer, re-pitched every render: a progress bar that only moves every
  // 20s isn't progress, and polling every 2s for a panel that has been still
  // all afternoon is a waste of both ends. `busy` is set by readingSection().
  function pace() {
    clearTimeout(refreshTimer);
    refreshTimer = open
      ? setTimeout(() => render().then(pace), busy ? FAST : SLOW)
      : null;
  }

  // ---- the tab itself, seen from the chat side ----------------------------
  //
  // A research call answers in the transcript in 12ms and then spends the next
  // half hour on the other tab. If you stay in the chat there is nothing at all
  // to tell you any of that is happening — so the tab has to say it: a mark
  // while something of hers is running, and no mark the rest of the time.
  //
  // Event-driven, and only polling while it believes something is live: the
  // point of the pacing below is that a still afternoon costs nothing, and a
  // badge that polls behind a closed panel would give that back.
  let liveN = 0;
  let watchTimer = null;

  function markTab(n) {
    liveN = n;
    const on = n > 0 && !open;
    tabMind.classList.toggle('busy', on);
    if (on) {
      tabMind.title = `she has ${plural(n, 'thing', 'things')} running — ` +
        'reading, or looking something up';
    } else {
      tabMind.removeAttribute('title');
    }
  }

  async function watch() {
    clearTimeout(watchTimer);
    watchTimer = null;
    if (open) return;                  // the panel itself is the notification
    let n = 0;
    try {
      await runtimeReady;
      const res = await fetch(apiPath('/api/mind/reading'));
      n = res.ok ? countLive(await res.json()) : 0;
    } catch { /* no answer is not a run: leave the tab quiet */ }
    markTab(n);
    // again at the end, not only at the top: two events landing together mean
    // two of these in flight, and the loser's timer would otherwise be orphaned
    clearTimeout(watchTimer);
    watchTimer = n > 0 && !open ? setTimeout(watch, SLOW) : null;
  }

  function show(view) {
    const mind = view === 'mind';
    const files = view === 'files';
    const gallery = view === 'gallery';
    open = mind;
    document.documentElement.dataset.panel = view;
    [tabChat, tabMind, tabFiles, tabGallery].forEach(tab =>
      tab?.setAttribute('aria-pressed', String(tab.id === 'tab-' + view)));
    window.dispatchEvent(new CustomEvent('room-view', {detail:view}));
    panel.hidden = !mind;
    filesPanel.hidden = !files;
    if (galleryPanel) galleryPanel.hidden = !gallery;
    if (messagesEl) messagesEl.style.display = view === 'chat' ? '' : 'none';
    tabMind.classList.toggle('on', mind);
    tabFiles.classList.toggle('on', files);
    tabGallery?.classList.toggle('on', gallery);
    tabChat.classList.toggle('on', view === 'chat');
    clearTimeout(refreshTimer);
    refreshTimer = null;
    clearTimeout(watchTimer);
    watchTimer = null;
    markTab(liveN);
    if (mind) {
      render().then(pace);
    } else if (files) {
      window.dispatchEvent(new Event('files-open'));
    } else if (gallery) {
      // js/gallery.js loads its first page here and nowhere else: a shelf of
      // full-size PNGs is not something a room should fetch to keep hidden.
      window.dispatchEvent(new Event('gallery-open'));
    } else {
      // anything she said while this panel covered the transcript couldn't be
      // scrolled to — a hidden box has no height. Pin the bottom on the way back.
      window.WorldChat?.scrollToLatest?.();
      watch();
    }
  }

  tabChat.addEventListener('click', () => show('chat'));
  tabMind.addEventListener('click', () => show('mind'));
  tabFiles.addEventListener('click', () => show('files'));
  tabGallery?.addEventListener('click', () => show('gallery'));

  // live nudges off the one bus: a journal line, a state change, or a research
  // run starting or ending while the panel is open re-renders it — and re-paces
  // it, because a run beginning is exactly when the slow cadence stops doing.
  window.addEventListener('world-ev', (ev) => {
    const t = ev.detail?.type;
    if (t === 'workspace') {
      // A write may land before an older fetch completes. Retire both cached
      // results and pending requests; only the fresh response may repaint.
      deskCache.clear();
      deskPending.clear();
      for (const id of openDesks) loadDesk(id, deskPaths.get(id));
    }
    if (open && (t === 'goal_question' || t === 'memory' || t === 'journal' || t === 'mind' || t === 'research_status' ||
                 t === 'timers' || t === 'shelf' || t === 'block')) {
      render().then(pace);
    } else if (!open && !filesPanel.hidden && t === 'workspace') {
      window.dispatchEvent(new Event('files-refresh'));
    } else if (!open && filesPanel.hidden && (t === 'research_status' || t === 'mind')) {
      // a run starting is the whole reason for the mark; a tick is the only
      // beat a read off the shelf — which fires no research event — arrives on
      watch();
    }
  });

  // a run that was already going when this page loaded still lights the tab
  watch();
})();
