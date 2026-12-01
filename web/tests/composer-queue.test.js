/** @vitest-environment jsdom */
/* The composer stays live while she answers (SPEC §2.6): a line typed then is
 * queued — drawn at once, sent when the turn ahead of it finishes — and Stop
 * takes the queue with it. */
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.YuriOSRuntime;
  window.localStorage.clear();
  document.body.innerHTML = '';
});

function mount() {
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
  return els;
}

/** A composer whose greeting never returns until the test says so. */
async function roomWithHeldGreeting() {
  const els = mount();
  let release;
  const greeting = new Promise((resolve) => { release = resolve; });
  const calls = [];
  const fetchMock = vi.fn(async (url) => {
    calls.push(String(url));
    if (String(url) === '/api/greeting') {
      await greeting;
      return { ok: true, json: async () => ({ session_id: 's1' }) };
    }
    if (String(url) === '/api/chat') {
      return {
        ok: true,
        json: async () => ({
          session_id: 's1',
          user_message: { id: 'u1', role: 'user', text: 'queued line', client_id: 'c' },
          message: { id: 'a1', role: 'assistant', text: 'There you are.' },
        }),
      };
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
    addPendingUser: vi.fn(),
    confirmUser: vi.fn(),
    receiveMessage: vi.fn(),
    failPending: vi.fn(),
    stopPending: vi.fn(),
    setBusy: vi.fn(),
    typing: vi.fn(),
  };
  const { initVoice } = await import('../js/voice.js');
  initVoice({ viseme: { context: vi.fn() }, els });
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/greeting', expect.anything()));
  return { els, calls, release, fetchMock };
}

const typed = (els) => els.text.dispatchEvent(
  new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

it('keeps the input live and queues what you type while she answers', async () => {
  const { els, calls, release, fetchMock } = await roomWithHeldGreeting();

  // the greeting is in flight, and the composer does not shut
  expect(els.text.disabled).toBe(false);

  els.text.value = 'queued line';
  typed(els);

  expect(window.WorldChat.addPendingUser).toHaveBeenCalledTimes(1);
  const [, clientId, , receipt] = window.WorldChat.addPendingUser.mock.calls[0];
  expect(receipt).toBe('queued');
  expect(clientId).toBeTruthy();
  expect(els.text.value).toBe('');                       // the line left the box
  expect(calls).not.toContain('/api/chat');              // …but was not sent yet

  // the turn ahead of it lands, and the queue drains behind it
  release();
  await vi.waitFor(() => expect(calls).toContain('/api/chat'));
  const [, init] = fetchMock.mock.calls.find(([url]) => url === '/api/chat');
  const body = JSON.parse(init.body);
  expect(body.text).toBe('queued line');
  expect(body.client_id).toBe(clientId);                 // the line drawn is the line sent
  await vi.waitFor(() => expect(window.WorldChat.confirmUser).toHaveBeenCalled());
});

it('Escape takes the queue with the turn — a stop that leaves work behind is not one', async () => {
  const { els, calls } = await roomWithHeldGreeting();

  els.text.value = 'never sent';
  typed(els);
  const [, queuedId] = window.WorldChat.addPendingUser.mock.calls[0];

  els.text.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));

  expect(window.WorldChat.stopPending).toHaveBeenCalledWith(queuedId);
  expect(calls).toContain('/api/chat/cancel');
});
