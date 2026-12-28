/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  document.body.replaceChildren();
  delete window.YuriOSRuntime;
  vi.unstubAllGlobals();
});

it.each(['index.html', 'text/index.html'])('keeps %s inert until entry is wired', file => {
  const html = readFileSync(resolve(process.cwd(), file), 'utf8');
  const page = new DOMParser().parseFromString(html, 'text/html');
  expect(page.getElementById('enter-btn').disabled).toBe(true);
  expect(page.querySelector('#enter-btn + #boot-list')).not.toBeNull();
});

it.each([
  ['embed', 'Memory search is unavailable. You can still chat.'],
  ['models', 'Check the chat model and its connection in House settings.'],
])('summarizes a failed %s while keeping technical details available', async (key, message) => {
  document.body.innerHTML = '<div id="boot-list"></div>';
  window.YuriOSRuntime = { apiPath: p => p };
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    character: 'Mika', done: true, elapsed: 2.45,
    services: [{ key, label: 'Test service', state: 'failed', detail: '<img src=bad>' }],
  })));
  vi.resetModules();
  await import('../js/boot.js');
  await vi.waitFor(() => expect(document.querySelector('[role=status]')?.textContent).toBe(message));
  const details = document.querySelector('#boot-list details');
  expect(details.open).toBe(false);
  expect(details.querySelector('summary').textContent).toContain('Startup details');
  expect(details.textContent).toContain('<img src=bad>');
  expect(details.querySelector('img')).toBeNull();
});
