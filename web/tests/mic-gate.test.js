/** @vitest-environment jsdom */
/* A noisy microphone must not hold an utterance open (SPEC §9.1): the bar for
 * speech follows the room, and an utterance with no silence in it still ends. */
import { afterEach, expect, it, vi } from 'vitest';
import { createMicGate, cutRumble, FLOOR_FRAMES, SPEECH_RMS } from '../js/mic-gate.js';

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.WorldControls;
  delete window.YuriOSRuntime;
  window.localStorage.clear();
  document.body.innerHTML = '';
});

it('gates a quiet room at the fixed level', () => {
  const gate = createMicGate();
  for (let i = 0; i < 50; i++) expect(gate.isSpeech(0.002)).toBe(false);
  expect(gate.isSpeech(SPEECH_RMS)).toBe(true);
});

it('calls steady noise silence, and a voice over it speech', () => {
  const gate = createMicGate();
  for (let i = 0; i < 50; i++) expect(gate.isSpeech(0.04)).toBe(false);
  expect(gate.isSpeech(0.12)).toBe(true);
});

it('adapts when the noise starts after the mic did', () => {
  const gate = createMicGate();
  gate.isSpeech(0);
  for (let i = 0; i < FLOOR_FRAMES; i++) gate.isSpeech(0.04);
  expect(gate.isSpeech(0.04)).toBe(false);
});

const biquad = () => ({
  frequency: {}, Q: {}, to: null, connect(next) { this.to = next; }, disconnect() {} });

it('puts the mic through a high-pass before anything measures it', () => {
  const made = [];
  const source = biquad();
  const end = cutRumble({ createBiquadFilter: () => { made.push(biquad()); return made.at(-1); } }, source);
  expect(made.map((f) => [f.type, f.frequency.value])).toEqual([['highpass', 100], ['highpass', 100]]);
  expect(source.to).toBe(made[0]);
  expect(made[0].to).toBe(made[1]);
  expect(end).toBe(made[1]);
});

/** A room with its mic open: `hear(rms, n)` plays n frames at that level. */
async function openMic() {
  document.body.innerHTML = `
    <div class="composer"><input id="text"><button id="send">send</button></div>
    <button id="mic"></button><span id="mic-label"></span>
    <span id="status"></span><span id="caption"></span><span id="latency"></span>`;
  const by = (id) => document.getElementById(id);
  const sent = [];
  let socket;
  vi.stubGlobal('WebSocket', class {
    constructor() { this.readyState = 1; socket = this; }
    send(data) { sent.push(typeof data === 'string' ? JSON.parse(data).type : 'frame'); }
    close() {}
  });
  const node = { connect() {}, disconnect() {} };
  vi.stubGlobal('AudioContext', class {
    createMediaStreamSource() { return { connect() {} }; }
    createScriptProcessor() { return node; }
    createBiquadFilter() { return biquad(); }
    resume() {}
    async close() {}
  });
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })));
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true, value: { getUserMedia: async () => ({ getTracks: () => [] }) } });
  window.YuriOSRuntime = {
    apiPath: (p) => p, httpPath: (p) => p, wsUrl: (p) => p, sessionKey: () => 'test.session' };
  window.WorldControls = { isVoiceMuted: () => true };
  const { initVoice } = await import('../js/voice.js');
  initVoice({ viseme: { context: () => ({ resume() {} }) }, els: {
    text: by('text'), send: by('send'), mic: by('mic'), micLabel: by('mic-label'),
    status: by('status'), caption: by('caption'), latency: by('latency') } });
  await new Promise((r) => setTimeout(r, 0));      // the arrival greeting settles
  by('mic').click();
  await vi.waitFor(() => expect(node.onaudioprocess).toBeTruthy());
  socket.onmessage({ data: JSON.stringify({ type: 'ready', tts: 'kokoro' }) });
  const hear = (rms, n) => {
    for (let i = 0; i < n; i++) {
      node.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(512).fill(rms) } });
    }
  };
  return { hear, sent, status: by('status') };
}

const count = (sent, type) => sent.filter((t) => t === type).length;

it('ends a turn spoken in a noisy room, and sends nothing for the noise', async () => {
  const { hear, sent, status } = await openMic();
  hear(0.04, 200);
  expect(count(sent, 'frame')).toBe(0);
  hear(0.2, 30);
  expect(status.textContent).toBe('listening');
  hear(0.04, 10);
  expect(count(sent, 'endpoint')).toBe(1);
  expect(status.textContent).toBe('online');
});

it('endpoints before the server\u2019s 60 s ceiling when no silence ever comes', async () => {
  const { hear, sent } = await openMic();
  // loud, with a dip often enough that the floor never climbs to meet it
  for (let i = 0; i < 40 && !count(sent, 'endpoint'); i++) { hear(0.2, 49); hear(0.001, 1); }
  expect(count(sent, 'endpoint')).toBe(1);
  expect(count(sent, 'frame') * 32).toBeLessThan(60000);
});
