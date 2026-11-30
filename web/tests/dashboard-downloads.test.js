/**
 * @vitest-environment jsdom
 */
import { expect, it } from 'vitest';

import { startDownloadBanner } from '../dashboard/downloads.js';

/* The switchboard's model-download banner (dashboard/downloads.js, SPEC §2.4):
 * a restart onto a GGUF not yet on disk lands here, and the page used to show
 * every character idle while 6 GB arrived in silence. */

const reply = (downloads) => async () => ({ ok: true, json: async () => ({ downloads }) });

it('shows each download with its progress, and nothing when there is none', async () => {
  const banner = document.createElement('div');
  const later = [];
  startDownloadBanner(banner, {
    fetchImpl: reply([{ model: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M', state: 'downloading',
      done_bytes: 3, total_bytes: 4, detail: 'downloading YuriCore-9B-Q4_K_M.gguf (75%)' }]),
    schedule: (fn, ms) => later.push(ms),
  });
  await new Promise((r) => setTimeout(r, 0));
  expect(banner.hidden).toBe(false);
  expect(banner.textContent).toContain('YuriCore-9B-Q4_K_M.gguf (75%)');
  expect(banner.querySelector('progress').value).toBe(0.75);
  expect(later).toEqual([1000]);                  // looks again soon while one runs

  const quiet = document.createElement('div');
  const idle = [];
  startDownloadBanner(quiet, { fetchImpl: reply([]), schedule: (fn, ms) => idle.push(ms) });
  await new Promise((r) => setTimeout(r, 0));
  expect(quiet.hidden).toBe(true);
  expect(idle).toEqual([10000]);
});
