/** @vitest-environment jsdom */
/* Her committed line ends the wait for the request it names (SPEC §10.5) —
 * and only that one. The request behind it is still writing her memory, so
 * the release has to survive what that request does afterwards, including
 * failing after the composer has moved on to your next line. */
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.WorldVoice;
  delete window.YuriOSRuntime;
  window.localStorage.clear();
  document.body.innerHTML = '';
});

function deferred() {
  let settle;
  let fail;
  const promise = new Promise((resolve, reject) => { settle = resolve; fail = reject; });
  return { promise, settle, fail };
}

/** A room whose greeting is quiet and whose /api/chat requests each wait on
 *  a handle the test settles, in the order they were made. */
async function room() {
  document.body.innerHTML = `
    <div class="composer"><input id="text"><button id="send">send</button></div>
    <button id="mic"></button><span id="mic-label"></span>
    <span id="status"></span><span id="caption"></span><span id="latency"></span>`;
  const els = {
    text: document.getElementById('text'),
    send: document.getElementById('send'),
    mic: document.getElementById('mic'),
    micLabel: document.getElementById('mic-label'),
    status: document.getElementById('status'),
    caption: document.getElementById('caption'),
    latency: document.getElementById('latency'),
  };
  const chats = [];
  const fetchMock = vi.fn(async (url, init) => {
    if (String(url) === '/api/greeting') {
      return { ok: true, json: async () => ({ session_id: 's1', message: null }) };
    }
    if (String(url) === '/api/chat') {
      const held = deferred();
      chats.push({ body: JSON.parse(init.body), ...held });
      return held.promise;
    }
    if (String(url) === '/api/chat/cancel') return { ok: true, json: async () => ({}) };
    throw new Error(`unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);
  window.YuriOSRuntime = {
    apiPath: (p) => p, httpPath: (p) => p, wsUrl: (p) => p, sessionKey: () => 'test.session',
  };
  window.WorldControls = { isVoiceMuted: () => true };
  window.WorldChat = {
    capabilities: { image_input: false },
    addPendingUser: vi.fn(), confirmUser: vi.fn(), receiveMessage: vi.fn(),
    failPending: vi.fn(), stopPending: vi.fn(), setBusy: vi.fn(), typing: vi.fn(),
    markSending: vi.fn(),
  };
  const { initVoice } = await import('../js/voice.js');
  initVoice({ viseme: { context: vi.fn() }, els });
  // the greeting comes back quiet and frees the composer
  await vi.waitFor(() => expect(els.send.classList.contains('processing')).toBe(false));
  return { els, chats };
}

const busy = (els) => els.send.classList.contains('processing');
const say = (els, text) => {
  els.text.value = text;
  els.text.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
};
const ok = (body) => ({ ok: true, json: async () => body });

it('releases only the request her line names', async () => {
  const { els, chats } = await room();
  say(els, 'hello');
  expect(busy(els)).toBe(true);
  const mine = chats[0].body.client_id;

  window.WorldVoice.replyArrived('someone-elses-request');
  expect(busy(els)).toBe(true);                     // a reply to Telegram is not ours
  window.WorldVoice.replyArrived(mine);
  expect(busy(els)).toBe(false);                    // …this one is
});

it('a late failure behind an answered line marks nothing and ends nothing', async () => {
  const { els, chats } = await room();
  say(els, 'first');
  const first = chats[0].body.client_id;
  window.WorldVoice.replyArrived(first);            // her reply is on screen
  say(els, 'second');                               // …so you go on
  await vi.waitFor(() => expect(chats).toHaveLength(2));
  expect(busy(els)).toBe(true);

  // the first request's memory write breaks, after the fact
  chats[0].settle({ ok: false, status: 502, json: async () => ({ detail: 'persist failed' }) });
  await new Promise((r) => setTimeout(r, 0));

  expect(window.WorldChat.failPending).not.toHaveBeenCalled();
  expect(busy(els)).toBe(true);                     // the second line is still hers to answer
  chats[1].settle(ok({ session_id: 's1' }));
  await vi.waitFor(() => expect(busy(els)).toBe(false));
});

it('a picture she is still developing holds the composer past her line', async () => {
  const { els, chats } = await room();
  say(els, 'send me a photo');
  const id = chats[0].body.client_id;
  const ev = (detail) => window.dispatchEvent(new CustomEvent('world-ev', { detail }));

  ev({ type: 'selfie_status', state: 'started', id: 'p1', client_id: id });
  window.WorldVoice.replyArrived(id);
  expect(busy(els)).toBe(true);                     // the photo is not here yet

  ev({ type: 'selfie_status', state: 'done', id: 'p1', client_id: id });
  expect(busy(els)).toBe(false);
});

it('a queued line says it is sending when it leaves the queue', async () => {
  const { els, chats } = await room();
  say(els, 'first');
  say(els, 'queued');
  const [, queuedId, , receipt] = window.WorldChat.addPendingUser.mock.calls[1];
  expect(receipt).toBe('queued');
  expect(window.WorldChat.markSending).not.toHaveBeenCalled();

  chats[0].settle(ok({ session_id: 's1' }));
  await vi.waitFor(() => expect(chats).toHaveLength(2));
  expect(window.WorldChat.markSending).toHaveBeenCalledWith(queuedId);
  expect(chats[1].body.client_id).toBe(queuedId);
});

it('Stop is a button beside Send while she answers, and takes the queue', async () => {
  const { els, chats } = await room();
  const stop = document.querySelector('.stop-turn');
  expect(stop).not.toBeNull();
  expect(stop.hidden).toBe(true);                   // nothing to stop yet

  say(els, 'first');
  say(els, 'queued');
  expect(stop.hidden).toBe(false);
  const [, queuedId] = window.WorldChat.addPendingUser.mock.calls[1];

  stop.click();
  expect(window.WorldChat.stopPending).toHaveBeenCalledWith(chats[0].body.client_id);
  expect(window.WorldChat.stopPending).toHaveBeenCalledWith(queuedId);
  expect(busy(els)).toBe(false);
  expect(stop.hidden).toBe(true);
  expect(chats).toHaveLength(1);                    // the queued line never went
});
