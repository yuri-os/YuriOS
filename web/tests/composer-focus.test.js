/** @vitest-environment jsdom */
/* The caret belongs in the box (SPEC §2.6): sending a line puts it back, and a
 * finished turn returns it only when the person never left the conversation. */
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.YuriOSRuntime;
  window.localStorage.clear();
  document.body.innerHTML = '';
});

async function room() {
  document.body.innerHTML = `
    <div class="composer"><input id="text"><button id="send">send</button></div>
    <button id="elsewhere">inner life</button>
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
  let answer;
  const reply = new Promise((resolve) => { answer = resolve; });
  const fetchMock = vi.fn(async (url) => {
    if (String(url) === '/api/greeting') {
      return { ok: true, json: async () => ({ session_id: 's1' }) };
    }
    if (String(url) === '/api/chat') {
      await reply;
      return {
        ok: true,
        json: async () => ({
          session_id: 's1',
          user_message: { id: 'u1', role: 'user', text: 'hello' },
          message: { id: 'a1', role: 'assistant', text: 'There you are.' },
        }),
      };
    }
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
  };
  const { initVoice } = await import('../js/voice.js');
  initVoice({ viseme: { context: vi.fn() }, els });
  await vi.waitFor(() => expect(
    els.send.classList.contains('processing')).toBe(false));
  return { els, answer };
}

it('pressing Send puts the caret back in the box, ready for the next line', async () => {
  const { els } = await room();
  els.text.value = 'hello';
  els.send.click();

  expect(document.activeElement).toBe(els.text);
});

it('a finished turn returns the caret when you never left the conversation', async () => {
  const { els, answer } = await room();
  els.text.value = 'hello';
  els.send.click();
  els.send.focus();                                 // still on the button you pressed
  answer();
  await vi.waitFor(() => expect(
    els.send.classList.contains('processing')).toBe(false));

  expect(document.activeElement).toBe(els.text);
});

it('…and not after you put the keyboard away to read her', async () => {
  const { els, answer } = await room();
  els.text.value = 'hello';
  els.send.click();
  expect(document.activeElement).toBe(els.text);    // the send gave it back…
  els.text.blur();                                  // …and you put the keyboard away
  answer();
  await vi.waitFor(() => expect(
    els.send.classList.contains('processing')).toBe(false));

  // focus on nothing is where a phone's dismissed keyboard leaves it: reclaiming
  // it would raise the keyboard over her reply (SPEC §2.6)
  expect(document.activeElement).toBe(document.body);
});

it('…but never steals it from somewhere you deliberately went', async () => {
  const { els, answer } = await room();
  els.text.value = 'hello';
  els.send.click();
  const elsewhere = document.getElementById('elsewhere');
  elsewhere.focus();                                // reading her inner life
  answer();
  await vi.waitFor(() => expect(
    els.send.classList.contains('processing')).toBe(false));

  expect(document.activeElement).toBe(elsewhere);
});
