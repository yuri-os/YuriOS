/** @vitest-environment jsdom */
/* Approving an imported card, and the narrower yes beside it (SPEC §30.3). */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const PAGE = readFileSync(resolve(process.cwd(), 'dashboard/index.html'), 'utf8');
const json = (body, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { 'content-type': 'application/json' },
});
let approvals;

beforeEach(async () => {
  document.body.innerHTML = PAGE.slice(PAGE.indexOf('<body'), PAGE.lastIndexOf('</body>'))
    .replace(/^<body[^>]*>/, '').replace(/<script[\s\S]*?<\/script>/g, '');
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
  approvals = [];
  vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
    if (url === '/api/characters') return json({ characters: [
      { id: 'mika', name: 'Mika', review_required: true } ] });
    if (url.endsWith('/approve')) {
      approvals.push(options.body);
      return json({ character: { id: 'mika', name: 'Mika' }, started: true, error: null });
    }
    return json({});
  }));
  vi.resetModules();
  await import('../dashboard/dashboard.js');
  await vi.waitFor(() => expect(document.querySelector('[data-character-id="mika"]')).not.toBeNull());
  document.querySelector('[data-character-id="mika"] [data-action="details"]').click();
});

afterEach(() => { vi.unstubAllGlobals(); });

it('approves with her switches as they are', async () => {
  document.getElementById('approve-open').click();
  await vi.waitFor(() => expect(approvals).toEqual([undefined]));
});

it.each(['approve-chat-only', 'review-dialog-chat-only'])(
  '%s turns her hands off in the same request', async (id) => {
    if (id.startsWith('review-dialog')) {
      document.getElementById('drawer-text').click();       // a parked room opens the dialog
      expect(document.getElementById('review-dialog').open).toBe(true);
    }
    document.getElementById(id).click();
    await vi.waitFor(() => expect(approvals.map(JSON.parse)).toEqual([{ hands: false }]));
  });

it('disables the sibling approve button while approval is in flight', async () => {
  let finish;
  const origFetch = globalThis.fetch;
  vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
    if (url.endsWith('/approve')) {
      approvals.push(options.body);
      await new Promise((resolve) => { finish = resolve; });
      return json({ character: { id: 'mika', name: 'Mika' }, started: true, error: null });
    }
    return origFetch(url, options);
  }));
  const chatOnly = document.getElementById('approve-chat-only');
  const full = document.getElementById('approve-open');
  chatOnly.click();
  await vi.waitFor(() => expect(approvals).toHaveLength(1));
  expect(chatOnly.disabled).toBe(true);
  expect(full.disabled).toBe(true);
  full.click();
  expect(approvals).toHaveLength(1);
  finish();
  await vi.waitFor(() => expect(full.disabled).toBe(false));
  expect(chatOnly.disabled).toBe(false);
});
