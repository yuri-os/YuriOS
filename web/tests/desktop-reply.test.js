/** @vitest-environment jsdom */
// The pet hides #messages. Exercise chat and the muted composer together so
// finishing the turn cannot silently erase the only visible copy of her reply.
import { afterEach, expect, it, vi } from 'vitest';
import { initVoice } from '../js/voice.js';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.WorldVoice;
  document.documentElement.classList.remove('desktop');
  document.body.innerHTML = '';
});

async function room(desktop = true) {
  document.documentElement.classList.toggle('desktop', desktop);
  document.body.innerHTML = `
    <div id="messages" hidden></div><p id="caption" aria-live="polite"></p>
    <div class="composer"><input id="text"><button id="send">send</button></div>
    <button id="mic"></button><span id="status"></span><span id="latency"></span>`;
  const els = Object.fromEntries(['text', 'send', 'caption', 'mic', 'status', 'latency']
    .map((id) => [id, document.getElementById(id)]));
  let stream;
  vi.stubGlobal('EventSource', class { constructor() { stream = this; } });
  window.WorldControls = { isVoiceMuted: () => true };
  const requests = [];
  const history = [{ id: 'old', role: 'assistant', text: 'Yesterday' }];
  vi.stubGlobal('fetch', async (url, init) => {
    const json = (data) => ({ ok: true, json: async () => data });
    if (url.startsWith('/api/history')) return json({ messages: [...history] });
    if (url === '/api/inbox' || url === '/api/greeting') return json({});
    if (url === '/api/chat') return new Promise((resolve) => {
      const { client_id, text } = JSON.parse(init.body);
      const user = { id: 'u-' + client_id, role: 'user', text, client_id };
      requests.push({ user, finish: (message) => resolve(json({ user_message: user, message })) });
    });
    throw new Error('unexpected request ' + url);
  });
  await import('../js/chat.js');
  await window.WorldChat.connect();
  stream.onopen();
  initVoice({ viseme: {}, els });
  const idle = () => !els.send.classList.contains('processing');
  await vi.waitFor(() => expect(idle() && document.querySelector('#messages .her')).toBeTruthy());
  expect(els.caption.textContent).toBe('');
  return {
    caption: els.caption, idle,
    emit: (event) => stream.onmessage({ data: JSON.stringify(event) }),
    reconnect(...missed) {
      history.push(...missed);
      stream.onopen();
    },
    send(text) {
      els.text.value = text;
      els.send.click();
      return requests.at(-1);
    },
  };
}

it('shows the draft and the full reply before HTTP finishes, even with a late receipt', async () => {
  const { caption, emit, send, idle } = await room();
  const first = send('Hello');
  emit({ type: 'draft', text: 'I am' });
  expect(caption.textContent).toBe('I am');
  const reply = { type: 'message', id: 'a1', role: 'assistant', text: 'I am here.',
                  reply_to: first.user.client_id };
  emit(reply);
  expect(idle()).toBe(true);
  expect(caption.textContent).toBe(reply.text);
  const second = send('Still there?');
  emit({ type: 'message', ...second.user });
  emit({ type: 'draft', text: 'Still here' });
  first.finish(reply);
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(caption.textContent).toBe('Still here');
  emit({ type: 'draft_cancel' });
  expect(caption.textContent).toBe('');
});

it('keeps the HTTP-only reply visible as plain text after the muted turn ends', async () => {
  const { caption, send, idle } = await room();
  const text = 'Line one\n<em>Line two</em>';
  send('Hello').finish({ id: 'a2', role: 'assistant', text });
  await vi.waitFor(() => expect(idle()).toBe(true));
  expect(caption.textContent).toBe(text);
  expect(caption.children).toHaveLength(0);
});

it('still captions a reply recovered into the hidden transcript before HTTP finishes', async () => {
  const { caption, send, idle, reconnect } = await room();
  const turn = send('Are you there?');
  const reply = { id: 'a3', role: 'assistant', text: 'Yes, I am.' };
  reconnect(turn.user, reply);
  await vi.waitFor(() => expect(document.querySelectorAll('#messages .her')).toHaveLength(2));
  turn.finish(reply);
  await vi.waitFor(() => expect(idle()).toBe(true));
  expect(caption.textContent).toBe(reply.text);
});

it('leaves browser captions to audio playback', async () => {
  const { caption, emit } = await room(false);
  emit({ type: 'draft', text: 'Hello' });
  emit({ type: 'message', role: 'assistant', id: 'a', text: 'Hello!' });
  expect(caption.textContent).toBe('');
});
