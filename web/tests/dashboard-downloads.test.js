/**
 * @vitest-environment jsdom
 */
import { expect, it } from 'vitest';

import { startDownloadBanner } from '../dashboard/downloads.js';

/* The switchboard's model-download banner (dashboard/downloads.js, SPEC §2.4):
 * a restart onto a GGUF not yet on disk lands here, and the page used to show
 * every character idle while 6 GB arrived in silence. */

const reply = (downloads) => async () => ({ ok: true, json: async () => ({ downloads }) });

it('distinguishes a lost connection from an empty list while waiting for first chat', async () => {
  const queue = [], changes = [];
  const missed = async () => { throw new Error('offline'); };
  const polls = [missed, missed, missed, missed, reply([])];
  startDownloadBanner(document.createElement('div'), {
    fetchImpl: () => polls.shift()(), schedule: tick => queue.push(tick),
    onChange: active => changes.push(active),
  });
  await new Promise(resolve => setTimeout(resolve, 0));
  while (polls.length) await queue.shift()();
  expect(changes).toEqual([null, []]);
});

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

it('offers a discarded model again, and only by a click that names that attempt', async () => {
  const banner = document.createElement('div');
  const gone = { state: 'failed', model: 'gguf/example/file', retryable: false, retry_after: 0,
    discarded: true, ask_again: true, discard_id: '', attempt_id: 'attempt' };
  const requests = [];
  startDownloadBanner(banner, {
    fetchImpl: async (url, options) => {
      if (options.method !== 'POST') return reply([gone])();
      requests.push(JSON.parse(options.body));
      return { ok: true, json: async () => ({ ...gone, state: 'downloading', detail: 'Starting' }) };
    },
    schedule: () => {},
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(banner.textContent).toContain('You discarded the copy');
  [...banner.querySelectorAll('button')].find((b) => b.textContent === 'Download again').click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(requests).toEqual([{ model: gone.model, attempt_id: 'attempt', again: true }]);
});

it('keeps a failed download visible and offers retry only for an interrupted transfer', async () => {
  const banner = document.createElement('div');
  const failed = { state: 'failed', model: 'gguf/example/file', retryable: true, retry_after: 0, attempt_id: 'first' };
  const requests = [];
  startDownloadBanner(banner, {
    fetchImpl: async (url, options) => {
      if (options.method === 'POST') {
        requests.push({ url, body: JSON.parse(options.body) });
        return { ok: true, json: async () => ({ ...failed, state: 'downloading', detail: 'Resuming' }) };
      }
      return reply([failed, { ...failed, model: 'gguf/other/model', retryable: false, error: 'Load failed' }])();
    },
    schedule: () => {},
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(banner.querySelector('progress')).toBeNull();
  const retries = [...banner.querySelectorAll('button')].filter((b) => b.textContent === 'Retry download');
  expect(retries).toHaveLength(1);
  expect(banner.textContent).toContain('couldn’t load');
  const [button] = retries;
  button.click();
  button.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(requests).toEqual([{ url: '/api/models/gguf/download', body: { model: failed.model, attempt_id: 'first' } }]);
  expect(banner.textContent).toContain('Resuming');
});

it('dismisses a failure, and shows what the server said when it refuses', async () => {
  const banner = document.createElement('div');
  const failed = { state: 'failed', model: 'gguf/a/b', retryable: true, retry_after: 0, error: 'Lost' };
  const requests = [];
  let answer = { ok: false, json: async () => ({ detail: 'That model id is not valid.' }) };
  startDownloadBanner(banner, {
    fetchImpl: async (url, options) => {
      if (options.method !== 'POST') return reply([failed])();
      requests.push([url, JSON.parse(options.body)]);
      return answer;
    },
    schedule: () => {},
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  const [retry, dismiss] = banner.querySelectorAll('button');
  retry.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(banner.textContent).toContain('That model id is not valid.');
  answer = { ok: true, json: async () => ({ ok: true }) };
  dismiss.click();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(requests[1]).toEqual(['/api/models/gguf/download/dismiss', { model: 'gguf/a/b' }]);
  expect(banner.hidden).toBe(true);
});

it('keeps retry focused during a second transfer and a missed poll, until the attempt changes', async () => {
  const banner = document.createElement('div');
  document.body.append(banner);
  const failed = { state: 'failed', model: 'gguf/a/b', retryable: true, attempt_id: 'one',
    error: 'Connection lost', retry_after: 0 };
  const running = { state: 'downloading', model: 'gguf/c/d', attempt_id: 'two', detail: 'Loading' };
  const queue = [];
  const polls = [reply([failed, running]), reply([failed, { ...running, detail: 'Halfway' }]),
    async () => { throw new Error('offline'); }, reply([{ ...failed, attempt_id: 'new', retry_after: 10 }])];
  try {
    startDownloadBanner(banner, { fetchImpl: () => polls.shift()(), schedule: tick => queue.push(tick) });
    await new Promise(resolve => setTimeout(resolve, 0));
    const button = banner.querySelector('button');
    button.focus();
    await queue.shift()();
    expect(banner.textContent).toContain('Halfway');
    expect(document.activeElement).toBe(button);
    await queue.shift()();
    expect(document.activeElement).toBe(button);
    await queue.shift()();
    expect(button.isConnected).toBe(false);
    expect(banner.querySelector('button').disabled).toBe(true);
  } finally {
    banner.remove();
  }
});
