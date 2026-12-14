/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const CHAT_SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');
const GALLERY_SOURCE = readFileSync(resolve(process.cwd(), 'js/gallery.js'), 'utf8');

const ROOM = `
  <div id="messages"></div>
  <div class="composer"><input id="text"><button id="send">send</button></div>
  <button id="mic"></button><span id="mic-label"></span>
  <span id="status"></span><span id="caption"></span><span id="latency"></span>
`;

beforeEach(() => {
  document.body.innerHTML = ROOM;
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })));
  window.YuriOSRuntime = {
    apiPath: (path) => path,
    httpPath: (path) => path,
    wsUrl: (path) => path,
    sessionKey: () => 'test.session',
  };
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldGallery;
  delete window.YuriOSRuntime;
});

it('chat.js escapes quotes in markdown links and rejects javascript: image URLs', () => {
  window.eval(CHAT_SOURCE);
  window.WorldChat.confirmUser({
    id: 'm1',
    role: 'assistant',
    text: '[click](https://example.com/"onmouseover="alert(1))',
    image_url: 'javascript:alert(1)',
  });
  const root = document.getElementById('messages');
  expect(root.querySelector('[onmouseover]')).toBeNull();
  expect(root.querySelector('a[href^="javascript:"]')).toBeNull();
  expect(root.querySelector('img')).toBeNull();
});

it('gallery.js escapes double quotes in selfie captions without breaking out of alt', async () => {
  document.body.innerHTML = '<div id="gallery"></div>';
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({
      items: [{
        name: 'shot"onerror="x.png',
        url: '/selfies/shot.png',
        caption: 'cozy " onerror="alert(1)" x="',
        created_at: '2026-12-15T12:00:00',
        backend: 'fake',
        seed: 42,
        bytes: 1234,
      }],
      total: 1,
      rated: 0,
      has_more: false,
    }),
  })));
  window.eval(GALLERY_SOURCE);
  window.dispatchEvent(new Event('gallery-open'));
  await new Promise((r) => setTimeout(r, 20));
  const pane = document.getElementById('gallery');
  const img = pane.querySelector('img');
  expect(img).not.toBeNull();
  expect(img.getAttribute('onerror')).toBeNull();
  expect(img.getAttribute('alt')).toBe('cozy " onerror="alert(1)" x="');
  expect(pane.querySelector('[onerror]')).toBeNull();
});
