/**
 * The studio's sound: a synthesized mock voice whose phoneme timing drives the mouth, the browser's
 * own speech, an audio file to lip-sync to, and a drum loop for her to dance to. A real speech
 * engine replaces `say`; the character only ever sees a timeline, a clock or an analyser.
 */
import { MockVoice, textToTimeline, type Companion } from '@yuri3d/adapter-companion';

type Speech = { kind: 'analysed'; end: number; after: string } | { kind: 'clocked' } | { kind: 'browser'; wait: number; started: boolean; fallback: (() => void) | null } | null;
type Emotion = Record<string, number> | undefined;
const $ = (id: string) => document.getElementById(id) as HTMLInputElement;

export function createVoice(options: { companion: () => Companion | null; random: () => number; log: (kind: string, text: string) => void }) {
  const rnd = options.random;
  const yuriNow = () => options.companion()!;
  const audio: { ctx: AudioContext | null; voice: MockVoice | null; analyser: AnalyserNode | null; out: GainNode | null; beat: GainNode | null; noise: AudioBuffer | null; file: AudioBufferSourceNode | null } = { ctx: null, voice: null, analyser: null, out: null, beat: null, noise: null, file: null };
  function ensureAudio() {
    const AC = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return null;
    if (!audio.ctx) {
      const c = audio.ctx = new AC();
      audio.analyser = c.createAnalyser(); audio.analyser.fftSize = 1024; audio.analyser.smoothingTimeConstant = 0.3;
      audio.out = c.createGain(); audio.analyser.connect(audio.out); audio.out.connect(c.destination);
      audio.voice = new MockVoice(c); audio.voice.output.connect(audio.analyser);          // her voice passes the analyser; the beat does not
      audio.beat = c.createGain(); audio.beat.gain.value = 0.45; audio.beat.connect(c.destination);
      const n = audio.noise = c.createBuffer(1, c.sampleRate / 2, c.sampleRate), d = n.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = rnd() * 2 - 1;
    }
    if (audio.ctx!.state === 'suspended') void audio.ctx!.resume();
    return audio.ctx;
  }
  const audioReady = () => !!audio.ctx && audio.ctx.state === 'running';
  const outputDelay = () => (audio.ctx && (audio.ctx.outputLatency || audio.ctx.baseLatency)) || 0;
  // browsers only start sound after a click or key press: get the context going on the first one
  window.addEventListener('pointerdown', ensureAudio, true);
  window.addEventListener('keydown', ensureAudio, true);

  let speech: Speech = null, starting = false;                                 // what is making her voice right now
  function stopVoices() {
    if (audio.voice) audio.voice.stop();
    if (speech && speech.kind === 'browser' && window.speechSynthesis) window.speechSynthesis.cancel();
    if (audio.file) { const f = audio.file; audio.file = null; try { f.stop(); } catch { /* not started */ } }
    speech = null;
  }
  /** Make her speak: the mock of a TTS engine. Resolves true when she finished, false when she was cut off. */
  function say(text: string, emotion: Emotion, after = 'idle'): Promise<boolean> {
    text = String(text || '').trim();
    const yuri = options.companion();
    if (!text || !yuri) return Promise.resolve(false);
    const voice = $('voice').value, source = $('lipsrc').value, live = audioReady();
    const timeline = textToTimeline(text, { rate: yuri.P.tempo * (0.94 + 0.14 * yuri.arousal) * (voice === 'browser' ? 0.85 : 1) });
    starting = true;                                                   // her own "previous sentence was cut" event must not stop the new sound
    try {
      stopVoices();
      if (source === 'audio' && live && voice !== 'browser') {
        // no timing is handed over: the mouth works from the sound alone, as with a TTS engine that only gives audio
        audio.out!.gain.value = voice === 'silent' ? 0 : 1;
        const t0 = audio.voice!.speak(timeline);
        speech = { kind: 'analysed', end: t0 + timeline.duration + 0.1, after };
        return yuri.speakAudio(audio.analyser, { emotion, after }) as Promise<boolean>;
      }
      if (voice === 'mock' && live) {
        // phoneme timing on the audio clock: mouth and sound cannot drift apart
        audio.out!.gain.value = 1;
        const t0 = audio.voice!.speak(timeline) + outputDelay();
        speech = { kind: 'clocked' };
        return yuri.speak({ timeline, clock: () => audio.ctx!.currentTime - t0, emotion, after }) as Promise<boolean>;
      }
      if (voice === 'browser' && window.speechSynthesis && window.SpeechSynthesisUtterance) {
        // the browser's own speech: it gives no phonemes, only word boundaries, which pull the timeline along
        const u = new window.SpeechSynthesisUtterance(text);
        u.pitch = 1.3;
        const mine: NonNullable<Extract<Speech, { kind: 'browser' }>> = { kind: 'browser', wait: 3, started: false, fallback: null };
        speech = mine;
        return new Promise<boolean>((resolve) => {
          let settled = false;
          const finish = (ok: boolean) => { if (!settled) { settled = true; resolve(ok); } };
          const begin = () => { mine.started = true; starting = true; const p = yuri.speak({ timeline, emotion, after }) as Promise<boolean>; starting = false; void p.then(finish); };
          u.onstart = () => { if (speech === mine && !mine.started) begin(); };
          u.onboundary = (e: SpeechSynthesisEvent) => {
            if (speech !== mine || (e.name && e.name !== 'word')) return;
            let i = -1; for (const [k, w] of (timeline.words as { index: number }[]).entries()) if (w.index <= e.charIndex) i = k;
            if (i >= 0) yuri.lips.syncToWord(i);
          };
          u.onend = u.onerror = () => {
            if (speech !== mine) { finish(false); return; }
            speech = null;
            if (!mine.started) finish(false);
            else if (yuri.state === 'speaking' && yuri.speechInfo && yuri.speechInfo.timeline === timeline) yuri.stopSpeaking(after, false);
          };
          mine.fallback = () => { if (!mine.started) { window.speechSynthesis.cancel(); speech = null; begin(); } };   // the engine never started
          window.speechSynthesis.speak(u);
        });
      }
      return yuri.speak({ timeline, emotion, after }) as Promise<boolean>;                 // silent: the timeline runs on the animation clock
    } finally { starting = false; }
  }

  // music: a drum loop made on the spot, so she has a real beat to follow
  const music = { on: false, sound: false, bpm: 112, energy: 0.5, t0: 0, next: 0 };
  function drum(at: number, n: number) {
    const c = audio.ctx!, spb = 60 / music.bpm, e = music.energy;
    const hit = (node: AudioNode, peak: number, len: number) => { const g = c.createGain(); g.gain.setValueAtTime(peak, at); g.gain.exponentialRampToValueAtTime(0.001, at + len); node.connect(g); g.connect(audio.beat!); return g; };
    const kick = c.createOscillator(); kick.frequency.setValueAtTime(150, at); kick.frequency.exponentialRampToValueAtTime(48, at + 0.12);
    hit(kick, 0.9, 0.24); kick.start(at); kick.stop(at + 0.26);
    const noise = (when: number, freq: number, peak: number, len: number) => { const s = c.createBufferSource(); s.buffer = audio.noise!; const f = c.createBiquadFilter(); f.type = 'highpass'; f.frequency.value = freq; s.connect(f); hit(f, peak, len); s.start(when); s.stop(when + len + 0.02); };
    if (n % 2 === 1) noise(at, 1800, 0.16 + 0.3 * e, 0.14);                                 // back beat
    const hat = at + spb / 2;
    { const s = c.createBufferSource(); s.buffer = audio.noise!; const f = c.createBiquadFilter(); f.type = 'highpass'; f.frequency.value = 7000; const g = c.createGain();
      g.gain.setValueAtTime(0.05 + 0.14 * e, hat); g.gain.exponentialRampToValueAtTime(0.001, hat + 0.05); s.connect(f); f.connect(g); g.connect(audio.beat!); s.start(hat); s.stop(hat + 0.08); }
    const root = [110, 87.31, 130.81, 98][Math.floor(n / 4) % 4]!;                            // one chord a bar
    const bass = c.createOscillator(); bass.type = 'triangle'; bass.frequency.value = root;
    hit(bass, 0.32, spb * 0.9); bass.start(at); bass.stop(at + spb);
    const pluck = c.createOscillator(); pluck.type = 'square'; pluck.frequency.value = root * [4, 5, 6, 5][n % 4]!;
    const pg = c.createGain(); pg.gain.setValueAtTime(0.035 + 0.04 * e, hat); pg.gain.exponentialRampToValueAtTime(0.001, hat + spb * 0.45); pluck.connect(pg); pg.connect(audio.beat!); pluck.start(hat); pluck.stop(hat + spb * 0.5);
  }
  function scheduleBeats() {
    if (!music.on || !music.sound || !audioReady()) return;
    const c = audio.ctx!, spb = 60 / music.bpm, now = (c.currentTime - music.t0) / spb;
    if (music.next < now) music.next = Math.ceil(now);
    while (music.t0 + music.next * spb < c.currentTime + 0.25) { drum(music.t0 + music.next * spb, music.next); music.next++; }
  }
  function applyMusic() {
    const yuri = options.companion();
    if (!yuri) return;
    const on = $('music').checked, bpm = +$('bpm').value, energy = +$('musicenergy').value;
    $('bpmv').textContent = bpm + ' BPM';
    $('musicenergyv').textContent = energy < 0.34 ? 'head-bob' : energy < 0.67 ? 'light dancing' : 'full dance';
    if (!on) { if (music.on) { music.on = false; yuri.setContext({ music: null }); } return; }
    const sound = $('beat').checked && audioReady();
    if (sound) {
      const now = audio.ctx!.currentTime;
      if (!music.on || !music.sound) { music.t0 = now + 0.12; music.next = 0; }
      else if (bpm !== music.bpm) { music.t0 = now - (now - music.t0) * music.bpm / bpm; music.next = Math.ceil((now + 0.05 - music.t0) * bpm / 60); }   // keep the beat where it is
    }
    Object.assign(music, { on: true, sound, bpm, energy });
    yuri.setContext({ music: { bpm, energy, clock: sound ? () => audio.ctx!.currentTime - music.t0 - outputDelay() : null } });
  }
  /** Per step: end speech that was following a sound, and start browser speech that never began. */
  function tick(dt: number) {
    const yuri = options.companion();
    if (!yuri) return;
    if (speech && speech.kind === 'analysed' && audio.ctx!.currentTime >= speech.end) { const after = speech.after; speech = null; yuri.stopSpeaking(after, false); }
    if (speech && speech.kind === 'browser' && !speech.started && (speech.wait -= dt) <= 0) speech.fallback?.();
  }
  /** Plays an audio file through the analyser, so her mouth follows the sound. */
  async function playFile(file: File, emotion: Emotion) {
    const c = ensureAudio(), yuri = yuriNow();
    if (!c) { options.log('note', 'this browser has no Web Audio'); return; }
    try {
      const buffer = await c.decodeAudioData(await file.arrayBuffer());
      starting = true; stopVoices();
      const source = c.createBufferSource(); source.buffer = buffer; source.connect(audio.analyser!); audio.out!.gain.value = 1;
      audio.file = source;
      void yuri.speakAudio(audio.analyser, { emotion, after: 'idle' }); starting = false;
      source.onended = () => { if (audio.file === source) { audio.file = null; yuri.stopSpeaking('idle', false); } };
      source.start();
      options.log('note', `playing ${file.name}: her mouth follows the sound`);
    } catch (err) { starting = false; options.log('note', 'could not play that file: ' + ((err as Error)?.message || String(err))); }
  }
  /** A short sound for a laugh or a giggle, when nothing else is speaking. */
  function vocal(timeline: unknown) {
    if ($('voice').value !== 'silent' && audioReady() && !speech) { audio.out!.gain.value = 1; audio.voice!.speak(timeline, { pitch: 290, delay: 0.02 }); }
  }
  /** Her own "the last sentence was cut" must not stop the sound of the new one. */
  const onSpeechEnd = (interrupted: boolean) => { if (interrupted && !starting) stopVoices(); };
  return { audio, music, ensureAudio, audioReady, say, stopVoices, applyMusic, scheduleBeats, tick, playFile, vocal, onSpeechEnd, speechKind: () => speech?.kind ?? null };
}
export type StudioVoice = ReturnType<typeof createVoice>;
