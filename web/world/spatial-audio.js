/**
 * Per-speaker 3D spatial WebAudio mixer for the YuriOS World view (SPEC §40.9).
 *
 * Routes each speaking resident through a dedicated:
 *   BufferSourceNode -> AnalyserNode -> PannerNode (3D HRTF) -> master gain -> destination
 * and binds each speaker's `AnalyserNode` into `VrmBody.setAudioLevelSource`
 * so multiple residents within earshot speak spatially with independent lip sync.
 *
 * The analyser sits ahead of the panner and the master gain on purpose, as the
 * rooms' VisemeDriver does (SPEC §5.1): her mouth follows what she is saying,
 * not how loud it is where you stand, and muting the world silences the
 * speakers without freezing her face.
 *
 * `analyserFor(id)` is the entry for a source this mixer does not schedule
 * itself — the focused resident's own voice loop, running in the embedded
 * room, connects her playback there and gets the same panner and lip-sync.
 */

function setAudioParam(param, value, fallbackFn, ...fallbackArgs) {
  if (param && typeof param.value === "number") {
    param.value = value;
    return true;
  }
  if (typeof fallbackFn === "function") {
    fallbackFn(...fallbackArgs);
    return true;
  }
  return false;
}

export function decodeBase64Float32(b64) {
  if (!b64 || typeof b64 !== "string") return new Float32Array(0);
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const aligned = bytes.byteLength - (bytes.byteLength % 4);
  if (aligned <= 0) return new Float32Array(0);
  return new Float32Array(bytes.buffer, bytes.byteOffset, aligned / 4);
}

export function createSpatialAudioMixer({
  getContext,
  createLevelSource,
  bindActorLevel,
} = {}) {
  const speakers = new Map(); // speakerId -> { panner, analyser, levelSource, nextTime, sinks[] }
  let master = null;
  let muted = false;

  function output(ctx) {
    if (master) return master;
    if (typeof ctx.createGain !== "function") return ctx.destination;
    master = ctx.createGain();
    master.gain.value = muted ? 0 : 1;
    master.connect(ctx.destination);
    return master;
  }

  /** Silence every voice in the world without stopping a mouth (a short ramp: no click). */
  function setMuted(on) {
    muted = Boolean(on);
    if (!master) return;
    const ctx = getContext();
    const gain = master.gain;
    if (typeof gain.setTargetAtTime === "function") {
      gain.cancelScheduledValues?.(ctx.currentTime);
      gain.setTargetAtTime(muted ? 0 : 1, ctx.currentTime, 0.015);
    } else {
      gain.value = muted ? 0 : 1;
    }
  }

  function ensureSpeaker(speakerId) {
    let graph = speakers.get(speakerId);
    if (!graph) {
      const ctx = getContext();
      const panner = typeof ctx.createPanner === "function" ? ctx.createPanner() : null;
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 256;
      if (panner) {
        panner.panningModel = "HRTF";
        panner.distanceModel = "inverse";
        panner.refDistance = 1.5;
        panner.maxDistance = 16.0;
        panner.rolloffFactor = 1.2;
        analyser.connect(panner);
        panner.connect(output(ctx));
      } else {
        analyser.connect(output(ctx));
      }
      const levelSource = createLevelSource(analyser);
      graph = { panner, analyser, levelSource, nextTime: 0, sinks: [] };
      speakers.set(speakerId, graph);
    }
    bindActorLevel?.(speakerId, graph.levelSource);
    return graph;
  }

  function playPcm(speakerId, pcmFloat32, sampleRate = 24000) {
    if (!speakerId || !pcmFloat32 || pcmFloat32.length === 0) return;
    const ctx = getContext();
    const graph = ensureSpeaker(speakerId);
    const buffer = ctx.createBuffer(1, pcmFloat32.length, sampleRate);
    buffer.copyToChannel(pcmFloat32, 0);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(graph.analyser);
    const startAt = Math.max(ctx.currentTime, graph.nextTime);
    src.start(startAt);
    graph.nextTime = startAt + buffer.duration;
    graph.sinks.push(src);
    src.onended = () => {
      graph.sinks = graph.sinks.filter((s) => s !== src);
    };
  }

  function stopSpeaker(speakerId) {
    const graph = speakers.get(speakerId);
    if (!graph) return;
    for (const s of graph.sinks) {
      try { s.stop(); } catch { /* ignore */ }
    }
    graph.sinks = [];
    graph.nextTime = 0;
  }

  function stopAll() {
    for (const speakerId of speakers.keys()) stopSpeaker(speakerId);
  }

  /**
   * Take a speaker's chain down entirely: whatever is still queued into it —
   * including playback another page scheduled through `analyserFor` — goes
   * silent with it, and her body lets go of the level source.
   */
  function dropSpeaker(speakerId) {
    const graph = speakers.get(speakerId);
    if (!graph) return;
    stopSpeaker(speakerId);
    try { graph.analyser.disconnect?.(); } catch { /* ignore */ }
    try { graph.panner?.disconnect?.(); } catch { /* ignore */ }
    speakers.delete(speakerId);
    bindActorLevel?.(speakerId, null);
  }

  function updateSpatial(state) {
    if (!state || speakers.size === 0) return;
    const ctx = getContext();
    const listener = ctx?.listener;
    if (listener && state.listener) {
      const [lx, ly, lz] = state.listener.position || [0, 0, 0];
      const [fx, fy, fz] = state.listener.forward || [0, 0, -1];
      const [ux, uy, uz] = state.listener.up || [0, 1, 0];
      if (listener.positionX) {
        listener.positionX.value = lx;
        listener.positionY.value = ly;
        listener.positionZ.value = lz;
      } else if (typeof listener.setPosition === "function") {
        listener.setPosition(lx, ly, lz);
      }
      if (listener.forwardX && listener.upX) {
        listener.forwardX.value = fx;
        listener.forwardY.value = fy;
        listener.forwardZ.value = fz;
        listener.upX.value = ux;
        listener.upY.value = uy;
        listener.upZ.value = uz;
      } else if (typeof listener.setOrientation === "function") {
        listener.setOrientation(fx, fy, fz, ux, uy, uz);
      }
    }
    const actorMap = state.actors || {};
    for (const [speakerId, graph] of speakers.entries()) {
      const pos = actorMap[speakerId];
      if (!pos || !graph.panner) continue;
      const [ax, ay, az] = pos;
      if (graph.panner.positionX) {
        setAudioParam(graph.panner.positionX, ax);
        setAudioParam(graph.panner.positionY, ay);
        setAudioParam(graph.panner.positionZ, az);
      } else if (typeof graph.panner.setPosition === "function") {
        graph.panner.setPosition(ax, ay, az);
      }
    }
  }

  function hasActiveSpeakers() {
    for (const graph of speakers.values()) {
      if (graph.sinks.length > 0) return true;
    }
    return false;
  }

  return {
    ensureSpeaker,
    analyserFor: (speakerId) => ensureSpeaker(speakerId).analyser,
    playPcm,
    stopSpeaker,
    stopAll,
    dropSpeaker,
    setMuted,
    isMuted: () => muted,
    updateSpatial,
    hasActiveSpeakers,
    speakerIds: () => [...speakers.keys()],
  };
}
