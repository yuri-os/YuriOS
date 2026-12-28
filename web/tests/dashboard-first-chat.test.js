/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';
import { beginWelcome, LAST_CHAT } from '../shared/first-chat.js';

const page = readFileSync(resolve(process.cwd(), 'dashboard/index.html'), 'utf8');
const $ = selector => document.querySelector(selector);
const yuri = { id: 'yuri', name: 'Yuri', state: 'ready', created_at: 'a', model: 'gguf/test' };
const mika = { id: 'mika', name: 'Mika', state: 'ready', created_at: 'b', unread: { count: 2 } };

async function board(list, downloads = []) {
  document.body.innerHTML = new DOMParser().parseFromString(page, 'text/html').body.innerHTML;
  beginWelcome({ character_id: yuri.id, character_created_at: yuri.created_at });
  vi.stubGlobal('fetch', vi.fn(async path => {
    if (path === '/api/characters') return list();
    if (path === '/api/models/gguf/downloads') return Response.json({ downloads });
    return Response.json({});
  }));
  vi.resetModules();
  await import('../dashboard/dashboard.js');
  await vi.waitFor(() => expect($('#character-grid').getAttribute('aria-busy')).toBe('false'));
}

afterEach(() => {
  document.body.replaceChildren();
  localStorage.clear();
  vi.unstubAllGlobals();
});

it('keeps both cards, their order, entrances and unread marks when a different tab finishes a chat', async () => {
  await board(() => Response.json({ characters: [yuri, mika] }));
  expect($('#welcome-note').textContent).toContain('Choose a character');
  expect($('#welcome-room').hidden).toBe(true);
  expect($('#welcome-text').hidden).toBe(true);
  $('#welcome-dismiss').click();
  expect(document.activeElement.id).toBe('character-grid');
  const cards = () => Array.from(document.querySelectorAll('.character-card'), c => c.dataset.characterId);
  const order = cards();
  expect(order).toHaveLength(2);
  const remember = (id, created, room) => {
    localStorage.setItem(LAST_CHAT, JSON.stringify({ id, created, room, at: Date.now() }));
    window.dispatchEvent(new StorageEvent('storage', { key: LAST_CHAT }));
  };
  remember('yuri', 'a', 'live2d');
  expect($('.last-chat[href]').pathname).toBe('/characters/yuri/live2d');
  remember('mika', 'b', 'text');
  expect(document.querySelectorAll('.last-chat[href]')).toHaveLength(1);
  expect($('.last-chat[href]').pathname).toBe('/characters/mika/text/');
  expect($('[data-character-id="mika"] .enter-character').pathname).toBe('/characters/mika/sanctuary/');
  expect($('[data-character-id="mika"] .unread-badge').textContent).toContain('2');
  expect(cards()).toEqual(order);
  remember('mika', 'previous', 'text');
  expect($('.last-chat[href]')).toBeNull();
});

it('keeps the character visible but waits for the selected model before inviting a first turn', async () => {
  await board(() => Response.json({ characters: [yuri] }),
    [{ model: yuri.model, state: 'downloading', detail: 'Getting ready' }]);
  expect($('.character-card')).not.toBeNull();
  expect($('#welcome-note').textContent).toContain('progress');
  expect($('#welcome-room').hidden).toBe(true);
  expect($('#welcome-text').hidden).toBe(true);
});

it('offers a read-only retry after a registry failure and then shows both first-chat choices', async () => {
  let attempts = 0;
  await board(() => ++attempts === 1
    ? Response.json({ detail: '<img src=bad>' }, { status: 503 })
    : Response.json({ characters: [yuri] }));
  expect($('#notice details').textContent).toContain('<img src=bad>');
  expect($('#notice img')).toBeNull();
  expect($('#empty-state').hidden).toBe(true);
  expect($('#first-chat').hidden).toBe(true);
  $('#notice button').click();
  await vi.waitFor(() => expect($('#first-chat').hidden).toBe(false));
  expect($('#notice').hidden).toBe(true);
  expect($('#welcome-room').pathname).toBe('/characters/yuri/sanctuary/');
  expect($('#welcome-text').pathname).toBe('/characters/yuri/text/');
  expect(attempts).toBe(2);
});
