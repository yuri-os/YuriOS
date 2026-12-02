/* The conversation's width, dragged (SPEC §2.6).
 *
 * The column's width is one custom property — `--chat-w` on `:root` — and the
 * scene, the top bar and the caption all hang off it (`right: var(--chat-w)`),
 * so resizing is one property write and the 3D stage follows by itself: it
 * observes its container with a ResizeObserver, so the canvas re-fits without a
 * window resize.
 *
 * A grip on the column's left edge, a drag, and a remembered width. It is a
 * `separator` to assistive tech, not a decoration: focusable, arrow keys move
 * it, and a double-click puts it back where the house set it.
 *
 * Loaded by chat.js on every room, installed only on a column that opts in with
 * `data-resizable` — the sanctuary's. The text room centres its transcript and
 * the Live2D page frames its column at a fixed width; neither has an edge.
 *
 * The narrow-window layout (≤ 720px) is a drawer, not a sidebar: the sheet hides
 * the grip there, and the chosen width is withheld until the window is wide again.
 */

const KEY = 'yurios.chat-w';
const MIN = 300;                       // narrow enough for a phone, wide enough for a bubble
const EDGE = 96;                       // the scene keeps at least this much to look at

const root = document.documentElement;
const clamp = (px, max) => Math.max(MIN, Math.min(px, max));

function maxWidth() {
  return Math.max(MIN, window.innerWidth - EDGE);
}

function apply(px) {
  root.style.setProperty('--chat-w', `${Math.round(px)}px`);
}

export function installChatResize() {
  const column = document.getElementById('chat-col');
  // Only a column whose page lays itself out off `--chat-w` has an edge to drag,
  // and that page says so: `<aside id="chat-col" data-resizable>`. The Live2D
  // page's column sits in a centred frame at a fixed width, so writing the
  // property there would move nothing, and a grip that moves nothing is a dead
  // tab stop a screen reader announces as a control.
  if (!column || !('resizable' in column.dataset)) return null;
  // `--chat-w: 0px` under the narrow-window media query: the column is a drawer
  // under the room there, not a sidebar with an edge. The sheet hides the grip
  // there, and the width the reader chose must not be written either — an inline
  // `--chat-w` on :root outranks the media query's, and would push the scene
  // aside on a phone. So the narrow layout is followed live, both ways: a window
  // dragged narrow drops the property, and one widened again gets it back.
  const narrowQuery = window.matchMedia?.('(max-width: 720px)');
  const narrow = () => Boolean(narrowQuery?.matches);

  const houseWidth = () => Number.parseFloat(getComputedStyle(column).width) || 352;
  const saved = Number.parseFloat(window.localStorage?.getItem(KEY) || '');
  let custom = Number.isFinite(saved);               // a width the reader chose
  let width = custom ? clamp(saved, maxWidth()) : (narrow() ? 352 : houseWidth());
  if (custom && !narrow()) apply(width);

  const grip = document.createElement('div');
  grip.className = 'chat-resize';
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-label', 'resize the conversation');
  grip.tabIndex = 0;
  column.append(grip);

  const announce = () => {
    grip.setAttribute('aria-valuenow', String(Math.round(width)));
    grip.setAttribute('aria-valuemin', String(MIN));
    grip.setAttribute('aria-valuemax', String(Math.round(maxWidth())));
  };
  const resize = (px) => {
    width = clamp(px, maxWidth());
    custom = true;
    apply(width);
    announce();
    // The stage re-fits off its own ResizeObserver; this is only for anything
    // that listens for a window resize instead.
    window.dispatchEvent(new Event('resize'));
  };
  // Every way of moving the edge is remembered, the keyboard's as well as a drag's.
  const remember = () => {
    try { window.localStorage?.setItem(KEY, String(Math.round(width))); } catch { /* private mode */ }
  };

  let dragging = null;                 // {startX, startWidth} while the pointer is down

  grip.addEventListener('pointerdown', (ev) => {
    dragging = { startX: ev.clientX, startWidth: width };
    grip.setPointerCapture?.(ev.pointerId);
    grip.classList.add('dragging');
    ev.preventDefault();
  });
  grip.addEventListener('pointermove', (ev) => {
    if (!dragging) return;
    // the column is on the right: dragging towards the room makes it wider
    resize(dragging.startWidth - (ev.clientX - dragging.startX));
  });
  const end = (ev) => {
    if (!dragging) return;
    dragging = null;
    grip.classList.remove('dragging');
    grip.releasePointerCapture?.(ev?.pointerId);
    remember();
  };
  grip.addEventListener('pointerup', end);
  grip.addEventListener('pointercancel', end);

  grip.addEventListener('keydown', (ev) => {
    const step = ev.shiftKey ? 64 : 16;
    const to = ev.key === 'ArrowLeft' ? width + step
      : ev.key === 'ArrowRight' ? width - step
        : ev.key === 'Home' ? MIN
          : ev.key === 'End' ? maxWidth() : null;
    if (to === null) return;
    ev.preventDefault();
    resize(to);
    remember();
  });

  // Back to the house width: the property, not a number, so a later theme that
  // changes the default is respected.
  grip.addEventListener('dblclick', () => {
    root.style.removeProperty('--chat-w');
    custom = false;
    width = houseWidth();
    announce();
    try { window.localStorage?.removeItem(KEY); } catch { /* private mode */ }
    window.dispatchEvent(new Event('resize'));
  });

  // The window moved under the column: into the drawer layout, out of it, or to
  // a width the chosen one no longer leaves the room its sliver in. Nothing is
  // dispatched from here — this answers a resize, it does not cause one.
  const follow = () => {
    if (!custom || !grip.isConnected) return;       // a grip no longer on the page owns nothing
    if (narrow()) { root.style.removeProperty('--chat-w'); return; }
    width = clamp(width, maxWidth());
    apply(width);
    announce();
  };
  narrowQuery?.addEventListener?.('change', follow);
  window.addEventListener('resize', follow);

  announce();
  return grip;
}
