/** @vitest-environment jsdom */
/* The conversation's width, dragged (SPEC §2.6): one custom property, a grip
 * that fills it, a remembered number, and a keyboard path that is not a
 * consolation prize. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

let installChatResize;

beforeEach(async () => {
  document.body.innerHTML = '<aside id="chat-col"><div id="messages"></div></aside>';
  window.localStorage.clear();
  document.documentElement.removeAttribute('style');
  // jsdom does no layout: no matchMedia unless a test wants one, and no
  // pointer capture on a plain element.
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false })));
  ({ installChatResize } = await import('../shared/chat-resize.js'));
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = '';
  document.documentElement.removeAttribute('style');
});

const grip = () => document.querySelector('#chat-col > .chat-resize');
const width = () => document.documentElement.style.getPropertyValue('--chat-w');
const pointer = (el, type, x) => el.dispatchEvent(
  new MouseEvent(type, { clientX: x, bubbles: true }));

it('drags the column wider toward the room, and remembers it', () => {
  installChatResize();
  const handle = grip();
  expect(handle).not.toBeNull();
  expect(handle.getAttribute('role')).toBe('separator');

  pointer(handle, 'pointerdown', 800);
  pointer(handle, 'pointermove', 700);         // 100px towards the scene
  expect(width()).toBe('452px');               // 352 + 100

  pointer(handle, 'pointerup', 700);
  expect(window.localStorage.getItem('yurios.chat-w')).toBe('452');
});

it('stops at a width the room can still be seen in — both ends', () => {
  installChatResize();
  const handle = grip();

  pointer(handle, 'pointerdown', 800);
  pointer(handle, 'pointermove', -4000);       // dragged far past the edge —
  expect(width()).toBe(`${window.innerWidth - 96}px`);   // the scene keeps its 96px

  pointer(handle, 'pointermove', 4000);        // …and squeezed to nothing
  expect(width()).toBe('300px');               // the floor a bubble still fits in
});

it('is a separator, not a decoration: arrows and Home/End move it', () => {
  installChatResize();
  const handle = grip();
  const key = (k, shift = false) => handle.dispatchEvent(
    new KeyboardEvent('keydown', { key: k, shiftKey: shift, bubbles: true }));

  key('ArrowLeft');
  expect(width()).toBe('368px');               // 352 + 16
  key('ArrowLeft', true);
  expect(width()).toBe('432px');               // shift is a coarser step
  key('ArrowRight');
  expect(width()).toBe('416px');
  key('Home');
  expect(width()).toBe('300px');
  key('End');
  expect(width()).toBe(`${window.innerWidth - 96}px`);
  expect(handle.getAttribute('aria-valuenow')).toBe(String(window.innerWidth - 96));
});

it('double-click puts the house width back', () => {
  window.localStorage.setItem('yurios.chat-w', '600');
  installChatResize();
  expect(width()).toBe('600px');

  grip().dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
  expect(width()).toBe('');                    // the property is gone, not set to 352
  expect(window.localStorage.getItem('yurios.chat-w')).toBeNull();
});

it('the narrow-window layout has no edge to drag', () => {
  vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true })));
  expect(installChatResize()).toBeNull();
  expect(grip()).toBeNull();
});

it('a room with no column is left alone', () => {
  document.body.innerHTML = '<main class="reader"><div id="messages"></div></main>';
  expect(installChatResize()).toBeNull();
});
