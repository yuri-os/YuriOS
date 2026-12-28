/* Boot for the text room (SPEC §6.7) — the body page's js/main.js with the
 * whole middle removed. There is no stage, no VRM and no ControlBridge here: `avatar` events still arrive on the bus and this page
 * simply has nothing to realise them on, which is what makes it cheap.
 *
 * What is kept is everything that isn't a body:
 *
 *   - the enter gesture (SPEC §6.4) — autoplay policy, not rendering, is why it
 *     exists, so it stays: one click, then the sockets;
 *   - the audio graph: VisemeDriver owns the AudioContext and the analyser that
 *     voice.js plays her into. Nothing samples its level() here — there is no
 *     mouth to drive — but the graph is the graph;
 *   - the voice loop (js/voice.js), unchanged: mic, barge-in, typed turns;
 *   - the transcript and the inner-life panel, which are their own scripts and
 *     never knew about a body in the first place (js/chat.js, js/mind.js);
 *   - the context gauge (js/context.js), shared with the sanctuary so the two
 *     masthead readouts cannot disagree.
 *
 * `?embed=world` (SPEC §40.7) is this same room framed as the focused resident's
 * panel on her World page, so the world gets every feature here rather than a
 * second, thinner chat. Three things change and nothing else:
 *
 *   - no enter card: the world page is the room, and the first click anywhere in
 *     it (or in here) is the gesture that wakes the audio;
 *   - her voice plays through the world page's spatial mixer, not a VisemeDriver
 *     of our own: `YuriWorldEmbed.voiceGraph(id)` hands back the same three
 *     members voice.js uses (`context()`, `analyser`, `setMuted`), backed by her
 *     speaker's analyser → panner chain over there — so she is heard from where
 *     she stands and the analyser drives her body's mouth (§40.9);
 *   - the voice switch also tells the world page whether to listen to the
 *     world's other voices at all, so one switch governs every voice you hear.
 */
import { renderContext } from '../js/context.js';
import { VisemeDriver } from '../js/viseme.js';
import { initVoice } from '../js/voice.js';

const els = {
  status: document.getElementById('status'),
  avatarStatus: document.getElementById('avatar-status'),
  context: document.getElementById('context'),
  latency: document.getElementById('latency'),
  caption: document.getElementById('caption'),
  mic: document.getElementById('mic'),
  micLabel: document.getElementById('mic-label'),
  text: document.getElementById('text'),
  send: document.getElementById('send'),
  enter: document.getElementById('enter'),
  enterBtn: document.getElementById('enter-btn'),
};

// Her other two rooms. On a per-character route the links have to carry the id
// with them or they land on whoever the node calls primary — the same rule every
// path on this page follows (shared/runtime.js).
const id = window.YuriOSRuntime?.characterId;
if (id) {
  const scoped = `/characters/${encodeURIComponent(id)}`;
  document.getElementById('way-room').href = `${scoped}/sanctuary/`;
  document.getElementById('way-live2d').href = `${scoped}/live2d`;
}

const embedded = document.documentElement.dataset.embed === 'world';
// Same origin by construction (the host serves both pages); anything else, or a
// world page without the hook, falls back to a room of our own.
let worldHost = null;
if (embedded) {
  try { worldHost = window.parent !== window ? window.parent.YuriWorldEmbed || null : null; }
  catch (_) { worldHost = null; }
}
const viseme = (worldHost && id && worldHost.voiceGraph(id)) || new VisemeDriver();

// The local speaker switch is shared with the body rooms. It starts muted, and
// voice.js does not open the heavy audio socket until it is unmuted or the mic
// starts listening.
window.WorldControls.init({
  setMuted: (m) => viseme.setMuted(m),
});

if (worldHost) {
  addEventListener('voice-mute-change', (e) => {
    worldHost.setVoiceWanted?.(!e.detail?.muted);
  });
  // A click in here is a user gesture for the world page too (activation reaches
  // the parent), so this is where a world entered without one finds its sound.
  const wake = () => { try { viseme.context().resume(); } catch (_) { /* closed */ } };
  addEventListener('pointerdown', wake, { capture: true });
  addEventListener('keydown', wake, { capture: true });
  // Escape hands the keyboard back to the world, so walking on needs no click.
  addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || e.defaultPrevented) return;
    if (document.querySelector('dialog[open]')) return;
    worldHost.returnFocus?.();
  });
}

function enter() {
  viseme.context().resume();                   // she can speak now

  addEventListener('world-ev', (e) => {
    if (e.detail?.type === 'context') renderContext(els.context, e.detail);
  });
  window.WorldChat.connect({
    onStatus: (up) => {
      els.avatarStatus.classList.toggle('live', up);
      els.avatarStatus.textContent = up ? 'bus live' : 'bus down';
    },
  });

  initVoice({ viseme, els });
  if (!embedded) els.text.focus();             // a text room opens on the cursor
                                               // (a panel must not take the world's keys)
}

if (embedded) {
  els.enter.remove();
  enter();
} else {
  els.enterBtn.addEventListener('click', () => {
    els.enter.classList.add('leaving');
    setTimeout(() => els.enter.remove(), 500);
    enter();
  }, { once: true });
  els.enterBtn.disabled = false;
}
