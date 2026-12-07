import { describe, expect, it, vi } from 'vitest';

import { createSpatialAudioMixer, decodeBase64Float32 } from '../world/spatial-audio.js';

function makeFakeAudioContext() {
  const panners = [];
  const analysers = [];
  const sources = [];
  const listener = {
    positionX: { value: 0 },
    positionY: { value: 0 },
    positionZ: { value: 0 },
    forwardX: { value: 0 },
    forwardY: { value: 0 },
    forwardZ: { value: -1 },
    upX: { value: 0 },
    upY: { value: 1 },
    upZ: { value: 0 },
  };
  const destination = { kind: 'destination' };
  const gains = [];
  const ctx = {
    currentTime: 1.0,
    destination,
    listener,
    createGain() {
      const g = {
        gain: { value: 1, setTargetAtTime(v) { this.value = v; }, cancelScheduledValues() {} },
        connectedTo: [],
        connect(target) { this.connectedTo.push(target); },
        disconnect() { this.connectedTo = []; },
      };
      gains.push(g);
      return g;
    },
    createPanner() {
      const p = {
        panningModel: '',
        distanceModel: '',
        refDistance: 0,
        maxDistance: 0,
        rolloffFactor: 0,
        positionX: { value: 0 },
        positionY: { value: 0 },
        positionZ: { value: 0 },
        connectedTo: [],
        connect(target) { this.connectedTo.push(target); },
        disconnect() { this.connectedTo = []; },
      };
      panners.push(p);
      return p;
    },
    createAnalyser() {
      const a = {
        fftSize: 0,
        connectedTo: [],
        connect(target) { this.connectedTo.push(target); },
        disconnect() { this.connectedTo = []; },
      };
      analysers.push(a);
      return a;
    },
    createBuffer(_ch, len, sr) {
      return {
        length: len,
        sampleRate: sr,
        duration: len / sr,
        copied: null,
        copyToChannel(arr) { this.copied = arr; },
      };
    },
    createBufferSource() {
      const s = {
        buffer: null,
        startedAt: null,
        stopped: false,
        connectedTo: [],
        connect(target) { this.connectedTo.push(target); },
        start(when) { this.startedAt = when; },
        stop() { this.stopped = true; },
      };
      sources.push(s);
      return s;
    },
  };
  return { ctx, panners, analysers, sources, gains };
}

describe('spatial-audio mixer (SPEC §40.9)', () => {
  it('routes each speaker through AnalyserNode -> PannerNode -> master gain and binds VRM level source', () => {
    const { ctx, panners, analysers, sources, gains } = makeFakeAudioContext();
    const bound = [];
    const mixer = createSpatialAudioMixer({
      getContext: () => ctx,
      createLevelSource: (analyser) => ({ analyser, sample: () => 0.4 }),
      bindActorLevel: (id, src) => bound.push([id, src]),
    });

    mixer.playPcm('yuri', new Float32Array([0.1, -0.2, 0.3, -0.4]), 24000);
    mixer.playPcm('hana', new Float32Array([0.5, 0.5]), 24000);

    expect(panners).toHaveLength(2);
    expect(analysers).toHaveLength(2);
    expect(panners[0].panningModel).toBe('HRTF');
    // The lip-sync tap is ahead of the panner: her mouth does not shrink with distance.
    expect(analysers[0].connectedTo).toEqual([panners[0]]);
    expect(gains).toHaveLength(1);
    expect(panners[0].connectedTo).toEqual([gains[0]]);
    expect(panners[1].connectedTo).toEqual([gains[0]]);
    expect(gains[0].connectedTo).toEqual([ctx.destination]);
    expect(sources[0].connectedTo).toEqual([analysers[0]]);
    expect(sources[1].connectedTo).toEqual([analysers[1]]);
    expect(bound.map(([id]) => id)).toEqual(['yuri', 'hana']);
    expect(mixer.hasActiveSpeakers()).toBe(true);
  });

  it('updates listener pose and per-speaker 3D PannerNode positions from world view state', () => {
    const { ctx, panners } = makeFakeAudioContext();
    const mixer = createSpatialAudioMixer({
      getContext: () => ctx,
      createLevelSource: () => () => 0,
      bindActorLevel: vi.fn(),
    });
    mixer.ensureSpeaker('yuri');
    mixer.ensureSpeaker('hana');

    mixer.updateSpatial({
      listener: { position: [1, 2, 3], forward: [0, 0, 1], up: [0, 1, 0] },
      actors: { yuri: [4, 5, 6], hana: [-2, 5, 1] },
    });

    expect([ctx.listener.positionX.value, ctx.listener.positionY.value, ctx.listener.positionZ.value]).toEqual([1, 2, 3]);
    expect([ctx.listener.forwardX.value, ctx.listener.forwardY.value, ctx.listener.forwardZ.value]).toEqual([0, 0, 1]);
    expect([panners[0].positionX.value, panners[0].positionY.value, panners[0].positionZ.value]).toEqual([4, 5, 6]);
    expect([panners[1].positionX.value, panners[1].positionY.value, panners[1].positionZ.value]).toEqual([-2, 5, 1]);
  });

  it('decodes base64 Float32 PCM and stops playback cleanly on barge-in', () => {
    const { ctx, sources } = makeFakeAudioContext();
    const mixer = createSpatialAudioMixer({
      getContext: () => ctx,
      createLevelSource: () => () => 0,
      bindActorLevel: vi.fn(),
    });

    const orig = new Float32Array([0.25, -0.5, 0.75]);
    const b64 = Buffer.from(orig.buffer).toString('base64');
    const decoded = decodeBase64Float32(b64);
    expect([...decoded]).toEqual([0.25, -0.5, 0.75]);

    mixer.playPcm('yuri', decoded, 24000);
    expect(mixer.hasActiveSpeakers()).toBe(true);
    mixer.stopSpeaker('yuri');
    expect(sources[0].stopped).toBe(true);
    expect(mixer.hasActiveSpeakers()).toBe(false);
  });

  it('mutes every voice at the master gain and lets the embedded room feed a speaker chain', () => {
    const { ctx, analysers, gains } = makeFakeAudioContext();
    const bound = [];
    const mixer = createSpatialAudioMixer({
      getContext: () => ctx,
      createLevelSource: (analyser) => ({ analyser }),
      bindActorLevel: (id, src) => bound.push([id, src]),
    });

    mixer.setMuted(true);
    const entry = mixer.analyserFor('iris');
    expect(entry).toBe(analysers[0]);
    expect(gains[0].gain.value).toBe(0);
    mixer.setMuted(false);
    expect(gains[0].gain.value).toBe(1);
    expect(mixer.isMuted()).toBe(false);

    mixer.dropSpeaker('iris');
    expect(analysers[0].connectedTo).toEqual([]);
    expect(bound.at(-1)).toEqual(['iris', null]);
    expect(mixer.speakerIds()).toEqual([]);
    // A fresh chain on the next use, not the one that was torn down.
    expect(mixer.analyserFor('iris')).toBe(analysers[1]);
  });
});
