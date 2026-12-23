/** @vitest-environment jsdom */
/**
 * "Pair a phone" draws a link that works once (SPEC §11.1), so every opening of
 * the panel has to ask for a new one, and say so — a panel that kept the last
 * drawing would hand the second phone a spent code.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const SETTINGS = readFileSync(resolve(process.cwd(), 'shared/settings.js'), 'utf8');

let minted;
let origins;
let answer;

const button = (label) =>
  [...document.querySelectorAll('button')].find((b) => b.textContent === label);
const panel = () => document.querySelector('.set-pair');
const link = () => document.querySelector('.set-pair-link');

beforeEach(async () => {
  document.body.innerHTML = `
    <button id="settings-open" type="button"></button>
    <dialog id="settings"><form id="settings-form">
      <span id="settings-path"></span><button type="button" id="settings-close"></button>
      <div id="settings-body"></div>
      <footer class="settings-foot"><span id="settings-note"></span>
        <button type="button" id="settings-save">save</button></footer>
    </form></dialog>`;
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  minted = 0;
  origins = ['http://192.168.1.20:8768', 'http://10.0.0.5:8768'];
  answer = {};
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/settings') {
      return new Response(JSON.stringify({ env_path: '/x/.env', groups: [{ title: 'Server',
        advanced: false, fields: [{ key: 'OWNER_TOKEN', type: 'password', configured: true }] }] }));
    }
    if (url === '/api/pairing') {
      minted += 1;
      return new Response(JSON.stringify({ configured: true, live: true, reachable: true,
        token: 'the-owner-token', code: `code-${minted}`,
        links: origins.map((origin) => ({ origin, url: `${origin}/auth?code=code-${minted}`,
          qr: '<svg></svg>' })), ...answer }));
    }
    return new Response('{}', { status: 404 });
  }));
  window.YuriOSRuntime = { apiPath: (p) => p };
  delete window.YuriOSSettings;
  // eslint-disable-next-line no-new-func
  new Function(SETTINGS)();
  document.getElementById('settings-open').click();
  await vi.waitFor(() => expect(button('pair a phone')).toBeTruthy());
});

afterEach(() => { vi.unstubAllGlobals(); });

it('draws a one-use link, and a fresh one each time it is opened', async () => {
  button('pair a phone').click();
  await vi.waitFor(() => expect(link().href).toContain('code=code-1'));
  expect(link().href).not.toContain('the-owner-token');
  expect(panel().textContent).toContain('works once');

  button('pair a phone').click();
  expect(panel().hidden).toBe(true);
  button('pair a phone').click();
  await vi.waitFor(() => expect(link().href).toContain('code=code-2'));
});

it('does not say to scan when there is nothing to scan', async () => {
  origins = [];
  button('pair a phone').click();
  await vi.waitFor(() => expect(panel().textContent).toContain('No address on this machine'));
  expect(panel().textContent).not.toContain('Scan this');
});

// A restart voids every unspent code, so the panel may only say to restart and
// then open it again: never to restart and scan what it has already drawn.
it('asks for a fresh code after a restart when the saved token differs', async () => {
  answer = { live: false };
  button('pair a phone').click();
  await vi.waitFor(() => expect(panel().textContent).toContain('restart her and open this again'));
  expect(panel().textContent).toContain('voids this code');
  expect(panel().textContent).not.toContain('before scanning');
  expect(link().href).toContain('code=code-1');      // good until that restart
});

it('promises no code on a loopback bind until she has restarted', async () => {
  origins = [];
  answer = { reachable: false, host: '127.0.0.1' };
  button('pair a phone').click();
  await vi.waitFor(() => expect(panel().textContent).toContain('is loopback'));
  expect(panel().textContent).toContain('then open this again for a code to scan');
  expect(panel().textContent).not.toContain('this code works');
});

it('says a saved token is waiting for a restart when she runs without one', async () => {
  origins = [];
  answer = { configured: false, live: false, token: '', code: '' };
  button('pair a phone').click();
  await vi.waitFor(() => expect(panel().textContent).toContain('running without one'));
  expect(panel().textContent).not.toContain('Generate one');
});
