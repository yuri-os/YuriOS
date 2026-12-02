/** @vitest-environment jsdom */
/* She speaks first only into a room where nobody is mid-sentence (SPEC §9.8):
 * a line already in the box is someone present and composing, and an opener
 * over it is worse than silence. */
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.YuriOSRuntime;
  window.localStorage.clear();
  document.body.innerHTML = '';
});

async function boot({ typed = '' } = {}) {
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
  els.text.value = typed;
  const fetchMock = vi.fn(async (url) => {
    if (String(url) === '/api/greeting') {
      return { ok: true, json: async () => ({ session_id: 's1', message: null }) };
    }
    throw new Error(`unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetchMock);
  window.YuriOSRuntime = {
    apiPath: (p) => p, httpPath: (p) => p, wsUrl: (p) => p, sessionKey: () => 'k',
  };
  window.WorldControls = { isVoiceMuted: () => true };
  window.WorldChat = {
    capabilities: { image_input: false },
    addPendingUser: vi.fn(), confirmUser: vi.fn(), receiveMessage: vi.fn(),
    failPending: vi.fn(), stopPending: vi.fn(), setBusy: vi.fn(), typing: vi.fn(),
  };
  const { initVoice } = await import('../js/voice.js');
  initVoice({ viseme: { context: vi.fn() }, els });
  await new Promise((resolve) => setTimeout(resolve, 30));
  return { fetchMock, els };
}

it('asks for a greeting when the box is empty', async () => {
  const { fetchMock } = await boot();
  expect(fetchMock).toHaveBeenCalledWith('/api/greeting', expect.anything());
});

it('says nothing when a line is already in the box', async () => {
  const { fetchMock } = await boot({ typed: 'i was just about to say' });
  const greeted = fetchMock.mock.calls.some(([url]) => url === '/api/greeting');
  expect(greeted).toBe(false);
});
