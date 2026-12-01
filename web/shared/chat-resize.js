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
 * Loaded by chat.js only where there is a column beside a body — the text room
 * centres its transcript and has no edge to drag.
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
  if (!column) return null;
  // `--chat-w: 0px` under the narrow-window media query: the column is a drawer
  // under the room there, not a sidebar with an edge.
  if (window.matchMedia?.('(max-width: 720px)')?.matches) return null;

  let width = Number.parseFloat(getComputedStyle(column).width) || 352;
  const saved = Number.parseFloat(window.localStorage?.getItem(KEY) || '');
  if (Number.isFinite(saved)) { width = clamp(saved, maxWidth()); apply(width); }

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
    apply(width);
    announce();
    // The stage re-fits off its own ResizeObserver; this is only for anything
    // that listens for a window resize instead.
    window.dispatchEvent(new Event('resize'));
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
    try { window.localStorage?.setItem(KEY, String(Math.round(width))); } catch { /* private mode */ }
  };
  grip.addEventListener('pointerup', end);
  grip.addEventListener('pointercancel', end);

  grip.addEventListener('keydown', (ev) => {
    const step = ev.shiftKey ? 64 : 16;
    if (ev.key === 'ArrowLeft') { resize(width + step); ev.preventDefault(); }
    else if (ev.key === 'ArrowRight') { resize(width - step); ev.preventDefault(); }
    else if (ev.key === 'Home') { resize(MIN); ev.preventDefault(); }
    else if (ev.key === 'End') { resize(maxWidth()); ev.preventDefault(); }
  });

  // Back to the house width: the property, not a number, so a later theme that
  // changes the default is respected.
  grip.addEventListener('dblclick', () => {
    root.style.removeProperty('--chat-w');
    width = Number.parseFloat(getComputedStyle(column).width) || 352;
    announce();
    try { window.localStorage?.removeItem(KEY); } catch { /* private mode */ }
    window.dispatchEvent(new Event('resize'));
  });

  announce();
  return grip;
}
