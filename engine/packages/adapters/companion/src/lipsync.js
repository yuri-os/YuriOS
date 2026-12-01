// Lip synchronisation. Two sources, as in the specification:
//  - phoneme timing: a timeline of visemes with start times. A real TTS engine supplies it; here textToTimeline()
//    stands in for the engine (a rough English spelling-to-viseme pass with speech-like timing).
//  - audio: band energies of the sound being played (any Web Audio node) are turned into visemes.
// MockVoice is a small formant synthesiser that "speaks" a timeline, so the mouth can be judged against sound
// without any speech engine. None of this talks to a server.
import { VISEMES } from './face.js';

const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };

// ------------------------------------------------------------------ text -> viseme timeline (the mock TTS front end)
// [spelling, [[viseme, weight, seconds], ...]]; longest match first. Weights are relative, capped later.
const V = (v, w = 1, d = 0.105) => [v, w, d], C = (v, w = 0.3, d = 0.06) => [v, w, d];
const RULES = [
  ['tion', [C('ou', 0.4), V('aa', 0.45, 0.07), C('ih', 0.25)]], ['ough', [V('oh', 0.9, 0.13)]], ['augh', [V('aa', 0.9, 0.12)]],
  ['igh', [V('aa', 0.9, 0.08), V('ih', 0.7, 0.07)]], ['eau', [V('oh', 1, 0.12)]], ['ing', [V('ih', 0.75, 0.07), C('ih', 0.22)]],
  ['ee', [V('ih', 1, 0.13)]], ['ea', [V('ih', 0.95, 0.12)]], ['oo', [V('ou', 1, 0.12)]], ['ou', [V('aa', 0.85, 0.07), V('ou', 0.8, 0.07)]],
  ['ow', [V('aa', 0.8, 0.07), V('ou', 0.8, 0.07)]], ['oa', [V('oh', 1, 0.13)]], ['oi', [V('oh', 0.9, 0.07), V('ih', 0.8, 0.07)]],
  ['oy', [V('oh', 0.9, 0.07), V('ih', 0.8, 0.07)]], ['ai', [V('ee', 0.9, 0.07), V('ih', 0.75, 0.06)]], ['ay', [V('ee', 0.9, 0.07), V('ih', 0.75, 0.06)]],
  ['au', [V('oh', 0.95, 0.12)]], ['aw', [V('oh', 0.95, 0.12)]], ['ie', [V('ih', 0.95, 0.12)]], ['ey', [V('ee', 0.9, 0.07), V('ih', 0.7, 0.06)]],
  ['ue', [V('ou', 0.95, 0.12)]], ['ew', [V('ou', 0.95, 0.12)]], ['er', [V('ee', 0.5, 0.09)]], ['ir', [V('ee', 0.5, 0.09)]], ['ur', [V('ee', 0.5, 0.09)]],
  ['ar', [V('aa', 0.95, 0.12)]], ['or', [V('oh', 0.95, 0.12)]],
  ['th', [C('ih', 0.28)]], ['sh', [C('ou', 0.45, 0.075)]], ['ch', [C('ou', 0.45, 0.07)]], ['ph', [C('ff', 0.9, 0.07)]], ['wh', [C('ou', 0.7, 0.06)]],
  ['ck', [C('ih', 0.2, 0.055)]], ['ng', [C('ih', 0.2, 0.06)]], ['qu', [C('ou', 0.7, 0.07)]],
  ['a', [V('aa', 1.0)]], ['e', [V('ee', 0.9)]], ['i', [V('ih', 0.8, 0.09)]], ['o', [V('oh', 1.0)]], ['u', [V('aa', 0.6, 0.09)]], ['y', [V('ih', 0.8, 0.09)]],
  ['m', [C('pp', 1, 0.075)]], ['b', [C('pp', 1, 0.07)]], ['p', [C('pp', 1, 0.07)]], ['f', [C('ff', 0.9, 0.075)]], ['v', [C('ff', 0.85, 0.065)]],
  ['w', [C('ou', 0.75, 0.06)]], ['r', [C('ou', 0.35, 0.055)]], ['l', [C('ih', 0.3, 0.055)]], ['j', [C('ou', 0.45, 0.065)]],
  ['s', [C('ih', 0.3, 0.07)]], ['z', [C('ih', 0.3, 0.065)]], ['t', [C('ih', 0.24, 0.05)]], ['d', [C('ih', 0.24, 0.05)]], ['n', [C('ih', 0.22, 0.055)]],
  ['k', [C('ih', 0.18, 0.055)]], ['g', [C('ih', 0.18, 0.055)]], ['c', [C('ih', 0.2, 0.055)]], ['h', [C('aa', 0.2, 0.045)]], ['x', [C('ih', 0.25, 0.08)]], ['q', [C('ih', 0.2, 0.055)]],
];
const isVowel = (v) => v === 'aa' || v === 'ee' || v === 'oh' || v === 'ih' || v === 'ou';
const SMALL = new Set(['a', 'an', 'the', 'of', 'to', 'in', 'on', 'at', 'is', 'it', 'and', 'or', 'but', 'so', 'for', 'be', 'am', 'are', 'was', 'with', 'my', 'me', 'you', 'your', 'i', 'that', 'this', 'do', 'if', 'as', 'we', 'he', 'she']);

/** text -> { duration, segments: [{ t, d, v, w, stress, word }], words: [{ t, d, text, stress, index }], pauses: [t] }
 *  rate: speaking speed (1 = about 2.6 words a second) */
export function textToTimeline(text, { rate = 1 } = {}) {
  const segments = [], words = [], pauses = [];
  let t = 0.06;
  const found = [...String(text).matchAll(/[A-Za-z']+|[0-9]+|[.,!?;:…-]+|\s+/g)], tokens = found.map((m) => m[0]);
  for (let k = 0; k < tokens.length; k++) {
    const tok = tokens[k];
    if (/^\s+$/.test(tok)) { t += 0.035 / rate; continue; }
    if (/^[.,!?;:…-]+$/.test(tok)) {
      const pause = /\.\.\.|…/.test(tok) ? 0.55 : /[.!?]/.test(tok) ? 0.38 : /[,;:]/.test(tok) ? 0.20 : 0.1;
      pauses.push(t); t += pause / rate; continue;
    }
    const raw = tok.replace(/'/g, ''), w = /^[0-9]+$/.test(raw) ? 'number' : raw.toLowerCase();
    const next = tokens.slice(k + 1).find((x) => !/^\s+$/.test(x)) || '';
    const loud = (raw.length > 1 && raw === raw.toUpperCase()) || /!/.test(next);
    const stressed = loud || (!SMALL.has(w) && w.length >= 3);
    const start = t, first = segments.length;
    let i = 0, vowels = 0;
    while (i < w.length) {
      if (w[i] === 'e' && i === w.length - 1 && i > 1 && vowels > 0) break;                 // silent e
      if (i > 0 && w[i] === w[i - 1] && !'aeiou'.includes(w[i])) { i++; continue; }           // doubled consonant
      const rule = RULES.find(([s]) => w.startsWith(s, i));
      if (!rule) { i++; continue; }
      for (const [v, weight, d] of rule[1]) {
        const vowel = isVowel(v) && weight >= 0.45;
        const stress = vowel && stressed && vowels === 0 ? 1 : 0;
        if (vowel) vowels++;
        const dur = d * (stress ? 1.28 : 1) * (loud && vowel ? 1.15 : 1) / rate;
        segments.push({ t, d: dur, v, w: clamp(weight * (stress ? 1.1 : 0.9) * (loud ? 1.1 : 1), 0, 1.15), stress, word: words.length });
        t += dur;
      }
      i += rule[0].length;
    }
    if (segments.length > first) words.push({ t: start, d: t - start, text: raw, stress: stressed ? (loud ? 1 : 0.7) : 0.25, index: found[k].index });
  }
  return { duration: t + 0.12, segments, words, pauses, text: String(text), question: /\?\s*$/.test(text) };
}

/** a timeline from a real engine's viseme events: [{ time (s), viseme, duration?, weight? }]; unknown names map by first letter */
export function timelineFromVisemes(events, text = '') {
  const alias = { a: 'aa', aa: 'aa', e: 'ee', ee: 'ee', eh: 'ee', i: 'ih', ih: 'ih', o: 'oh', oh: 'oh', u: 'ou', ou: 'ou', pp: 'pp', m: 'pp', b: 'pp', p: 'pp', ff: 'ff', f: 'ff', v: 'ff', sil: null, rest: null };
  const segments = [];
  events.forEach((e, i) => {
    const v = alias[String(e.viseme).toLowerCase()];
    const nextT = events[i + 1] ? events[i + 1].time : e.time + 0.1;
    if (v) segments.push({ t: e.time, d: e.duration ?? Math.max(0.03, nextT - e.time), v, w: e.weight ?? 0.9, stress: e.stress ? 1 : 0, word: 0 });
  });
  const end = segments.length ? segments[segments.length - 1].t + segments[segments.length - 1].d : 0;
  return { duration: end + 0.12, segments, words: [], pauses: [], text, question: false };
}

/** viseme weights at time t of a timeline. Shapes start forming before their sound (anticipation) and overlap their
 *  neighbours (coarticulation); a lip closure wins over the vowels around it. Returns the summed weight. */
export function sampleTimeline(timeline, t, out, lead = 0.03) {
  for (const v of VISEMES) out[v] = 0;
  const S = timeline.segments, tt = t + lead;
  // segments near tt (the list is in time order)
  let lo = 0, hi = S.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (S[m].t + S[m].d + 0.12 < tt) lo = m + 1; else hi = m; }
  for (let i = lo; i < S.length; i++) {
    const s = S[i];
    if (s.t - 0.1 > tt) break;
    const closureLike = s.v === 'pp' || s.v === 'ff';
    const attack = closureLike ? 0.035 : 0.065, release = closureLike ? 0.035 : 0.085;
    const up = smooth((tt - (s.t - attack)) / attack), down = 1 - smooth((tt - (s.t + s.d)) / release);
    const w = s.w * Math.min(up, down);
    if (w > out[s.v]) out[s.v] = w;
  }
  const shut = clamp(Math.max(out.pp, out.ff * 0.6), 0, 1);
  let sum = 0;
  for (const v of VISEMES) { if (isVowel(v)) out[v] *= 1 - 0.92 * shut; sum += out[v]; }
  return sum;
}

// ------------------------------------------------------------------ audio -> visemes
/** One analyser frame (byte magnitudes, as AnalyserNode.getByteFrequencyData gives) -> viseme weights.
 *  Vowels are told apart by where the energy sits: open "a" has its first formant high (700 Hz and up), "o"/"u" keep
 *  nearly everything under 1 kHz, "e"/"i" have a strong second formant around 2 - 3 kHz. Returns loudness 0..1. */
export function spectrumToVisemes(bytes, sampleRate, out, gate = 0.045) {
  for (const v of VISEMES) out[v] = 0;
  const hz = sampleRate / 2 / bytes.length;
  let low = 0, lowF = 0, high = 0, hiss = 0, all = 0;
  for (let i = 1; i < bytes.length; i++) {
    const f = i * hz;
    if (f > 9000) break;
    const a = bytes[i] / 255, p = a * a;
    if (f >= 150 && f < 1150) { low += p; lowF += p * f; }
    else if (f >= 1700 && f < 3400) high += p;
    else if (f >= 4200) hiss += p;
    if (f >= 150) all += p;
  }
  const n = Math.max(1, 3400 / hz);
  const level = Math.sqrt((low + high) / n);                                  // loudness of the voiced range
  if (all < 1e-6) return 0;
  const loud = smooth((level - gate) / 0.22);
  if (hiss / all > 0.55) { out.ff = 0.5 * smooth((Math.sqrt(hiss / n) - gate) / 0.2); out.ih = 0.2 * out.ff; return loud * 0.3; }
  if (loud <= 0) return 0;
  const f1 = low > 0 ? lowF / low : 500;                                      // where the low energy sits
  const front = smooth((high / (low + high + 1e-9) - 0.10) / 0.22);           // e / i: energy up at 2 - 3 kHz
  const openness = smooth((f1 - 600) / 170);                                  // 0: closed (i, u), 1: open (a)
  const back = 1 - front;
  out.aa = loud * back * openness;
  out.oh = loud * back * (1 - openness) * smooth((f1 - 470) / 110);
  out.ou = loud * back * (1 - openness) * (1 - smooth((f1 - 470) / 110));
  out.ee = loud * front * smooth((f1 - 360) / 160);
  out.ih = loud * front * (1 - smooth((f1 - 360) / 160));
  return loud;
}

// ------------------------------------------------------------------ the mock voice (browser only)
const FORMANTS = { aa: [850, 1250, 2800], ee: [520, 2050, 2700], ih: [300, 2550, 3100], oh: [500, 880, 2600], ou: [330, 780, 2400] };
/** A tiny formant synthesiser: a buzz through three band-pass filters, hiss for f / s / sh, silence for closures.
 *  It makes babble with the rhythm and vowel colours of the text, enough to judge the lip sync by ear. */
export class MockVoice {
  constructor(context) {
    const c = this.context = context;
    this.output = c.createGain(); this.output.gain.value = 0.5;
    this.osc = c.createOscillator(); this.osc.type = 'sawtooth'; this.osc.frequency.value = 225;
    this.vibrato = c.createOscillator(); this.vibrato.frequency.value = 5.2;
    const vg = c.createGain(); vg.gain.value = 3; this.vibrato.connect(vg); vg.connect(this.osc.frequency);
    this.voiced = c.createGain(); this.voiced.gain.value = 0;
    this.osc.connect(this.voiced);
    this.filters = [0, 1, 2].map((i) => {
      const f = c.createBiquadFilter(); f.type = 'bandpass'; f.Q.value = [7, 9, 9][i]; f.frequency.value = FORMANTS.aa[i];
      const g = c.createGain(); g.gain.value = [1, 0.55, 0.2][i];
      this.voiced.connect(f); f.connect(g); g.connect(this.output);
      return f;
    });
    const len = c.sampleRate, buf = c.createBuffer(1, len, c.sampleRate), d = buf.getChannelData(0);
    let seed = 1234567;
    for (let i = 0; i < len; i++) { seed = (seed * 16807) % 2147483647; d[i] = seed / 1073741823.5 - 1; }
    this.noise = c.createBufferSource(); this.noise.buffer = buf; this.noise.loop = true;
    this.hiss = c.createGain(); this.hiss.gain.value = 0;
    const hp = c.createBiquadFilter(); hp.type = 'highpass'; hp.frequency.value = 4500;
    this.noise.connect(hp); hp.connect(this.hiss); this.hiss.connect(this.output);
    this.osc.start(); this.vibrato.start(); this.noise.start();
  }
  /** schedule a timeline; returns the context time at which it starts */
  speak(timeline, { pitch = 225, delay = 0.06 } = {}) {
    const c = this.context, t0 = c.currentTime + delay, g = this.voiced.gain, h = this.hiss.gain, f0 = this.osc.frequency;
    this.stop(c.currentTime);
    const D = timeline.duration;
    for (const s of timeline.segments) {
      const at = t0 + s.t, vowel = isVowel(s.v);
      // pitch: falls through the sentence, lifts on stress, rises at the end of a question
      const fall = 1 - 0.14 * (s.t / D) + (timeline.question && s.t > D - 0.6 ? 0.25 * (s.t - (D - 0.6)) / 0.6 : 0);
      f0.setTargetAtTime(pitch * fall * (s.stress ? 1.12 : 1), at, 0.03);
      if (vowel) {
        const F = FORMANTS[s.v];
        this.filters.forEach((flt, i) => flt.frequency.setTargetAtTime(F[i], at, 0.018));
        g.setTargetAtTime(0.5 * Math.min(1, s.w + 0.25), at, 0.012);
        h.setTargetAtTime(0, at, 0.01);
      } else if (s.v === 'pp') {
        g.setTargetAtTime(0.0, at, 0.008); h.setTargetAtTime(0, at, 0.008);
      } else if (s.v === 'ff') {
        g.setTargetAtTime(0.03, at, 0.01); h.setTargetAtTime(0.16, at, 0.01);
      } else {
        g.setTargetAtTime(0.14, at, 0.012); h.setTargetAtTime(s.w > 0.28 ? 0.05 : 0.0, at, 0.01);
      }
    }
    for (const p of timeline.pauses) { g.setTargetAtTime(0, t0 + p, 0.02); h.setTargetAtTime(0, t0 + p, 0.02); }
    g.setTargetAtTime(0, t0 + D - 0.12, 0.03); h.setTargetAtTime(0, t0 + D - 0.12, 0.02);
    return t0;
  }
  stop(at = this.context.currentTime) {
    for (const p of [this.voiced.gain, this.hiss.gain, this.osc.frequency, ...this.filters.map((f) => f.frequency)]) p.cancelScheduledValues(at);
    this.voiced.gain.setTargetAtTime(0, at, 0.025); this.hiss.gain.setTargetAtTime(0, at, 0.02);
  }
}

// ------------------------------------------------------------------ the lip-sync driver
/** Keeps the current viseme weights. One of: a timeline on a clock, or an audio analyser. */
export class LipSync {
  constructor() {
    this.weights = Object.fromEntries(VISEMES.map((v) => [v, 0]));
    this.timeline = null; this.clock = null; this.t = 0; this.started = 0;
    this.analyser = null; this.bytes = null; this.sampleRate = 48000;
    this.active = false;                          // a mouth-moving source is running
    this.level = 0;                               // 0..1 loudness / articulation right now
    this.mode = 'none'; this.peak = 0.2;
    this.cursor = { word: -1, segment: -1 };
    this.onWord = null; this.onStress = null; this.onPause = null; this.onEnd = null;
    this._tmp = Object.fromEntries(VISEMES.map((v) => [v, 0]));
  }
  /** play a timeline. clock(): seconds since its start (an audio clock keeps mouth and sound together); without one the
   *  timeline runs on update(dt). */
  play(timeline, clock = null) {
    this.timeline = timeline; this.clock = clock; this.t = 0; this.mode = 'timeline'; this.active = true;
    this.cursor = { word: -1, segment: -1, pause: -1 };
  }
  /** follow sound instead: an AnalyserNode (fftSize 1024 or so, little smoothing) */
  listen(analyser) {
    this.analyser = analyser; this.bytes = new Uint8Array(analyser.frequencyBinCount); this.sampleRate = analyser.context.sampleRate;
    this.mode = 'audio'; this.active = true; this.timeline = null;
  }
  /** stop at once (an interruption): the mouth eases shut through the face's own smoothing */
  stop() {
    const was = this.active;
    this.timeline = null; this.clock = null; this.analyser = null; this.mode = 'none'; this.active = false; this.level = 0;
    for (const v of VISEMES) this.weights[v] = 0;
    return was;
  }
  /** move a running timeline to the start of one of its words (browser speech engines report word boundaries) */
  syncToWord(index) { const w = this.timeline?.words[index]; if (w && !this.clock) this.t = w.t; }

  update(dt) {
    if (this.mode === 'timeline' && this.timeline) {
      const T = this.timeline;
      this.t = this.clock ? this.clock() : this.t + dt;
      this.level = clamp(sampleTimeline(T, this.t, this.weights), 0, 1);
      // events for the body: words, stressed syllables, pauses
      const S = T.segments;
      while (this.cursor.segment + 1 < S.length && S[this.cursor.segment + 1].t <= this.t + 0.08) {       // a beat lands a little ahead of the sound
        const s = S[++this.cursor.segment];
        if (s.stress && this.onStress) this.onStress(s, T.words[s.word]);
      }
      while (this.cursor.word + 1 < T.words.length && T.words[this.cursor.word + 1].t <= this.t) { const w = T.words[++this.cursor.word]; if (this.onWord) this.onWord(w, this.cursor.word); }
      while (this.cursor.pause + 1 < T.pauses.length && T.pauses[this.cursor.pause + 1] <= this.t) { this.cursor.pause++; if (this.onPause) this.onPause(T.pauses[this.cursor.pause]); }
      if (this.t >= T.duration) { this.stop(); if (this.onEnd) this.onEnd(true); }
    } else if (this.mode === 'audio' && this.analyser) {
      this.analyser.getByteFrequencyData(this.bytes);
      const raw = spectrumToVisemes(this.bytes, this.sampleRate, this._tmp);
      this.peak = Math.max(this.peak * (1 - dt * 0.12), raw, 0.2);             // follow the loudness of this voice
      const gain = Math.min(3, 0.85 / this.peak);
      this.level = clamp(raw * gain, 0, 1);
      for (const v of VISEMES) this.weights[v] = clamp(this._tmp[v] * gain, 0, 1);
    }
  }
}
