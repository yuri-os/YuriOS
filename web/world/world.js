import { analyserLevelSource, createWorldSocketLink, mountWorldView } from "@yuri3d/view";
import { request } from "../shared/http.js";

function worldIdFromPath() {
  const match = /^\/worlds\/([^/]+)/.exec(location.pathname);
  if (match) return decodeURIComponent(match[1]);
  const params = new URLSearchParams(location.search);
  return params.get("world") || "";
}

function initialResidentFromQuery() {
  const params = new URLSearchParams(location.search);
  return (params.get("resident") || "").trim();
}

function formatWorldClock(env) {
  if (!env || typeof env.time !== "number") return "";
  const hours = Math.floor(env.time) % 24;
  const mins = Math.floor((env.time % 1) * 60);
  const hh = String(hours).padStart(2, "0");
  const mm = String(mins).padStart(2, "0");
  return `${hh}:${mm}${env.weather ? ` · ${env.weather}` : ""}`;
}

const el = {
  stage: document.getElementById("world-stage"),
  name: document.getElementById("world-name"),
  meta: document.getElementById("world-meta"),
  clock: document.getElementById("world-clock"),
  residentBar: document.getElementById("resident-bar"),
  cameraBar: document.getElementById("camera-bar"),
  freecamBtn: document.getElementById("freecam-btn"),
  qualityWrap: document.getElementById("quality-wrap"),
  qualitySelect: document.getElementById("quality-select"),
  panelToggle: document.getElementById("panel-toggle"),
  panel: document.getElementById("companion-panel"),
  cpPortrait: document.getElementById("cp-portrait"),
  cpName: document.getElementById("cp-name"),
  cpPresence: document.getElementById("cp-presence"),
  cpUnit: document.getElementById("cp-unit"),
  cpVisit: document.getElementById("cp-visit"),
  cpClose: document.getElementById("cp-close"),
  cpLinkText: document.getElementById("cp-link-text"),
  cpLinkMind: document.getElementById("cp-link-mind"),
  cpLinkStudio: document.getElementById("cp-link-studio"),
  cpInnerLife: document.getElementById("cp-inner-life"),
  cpMessages: document.getElementById("cp-messages"),
  cpForm: document.getElementById("cp-form"),
  cpInput: document.getElementById("cp-input"),
  cpSend: document.getElementById("cp-send"),
  cpVoice: document.getElementById("cp-voice"),
  cpMic: document.getElementById("cp-mic"),
  leaseBanner: document.getElementById("lease-banner"),
  claimLease: document.getElementById("claim-lease"),
  promptPill: document.getElementById("prompt-pill"),
  toast: document.getElementById("world-toast"),
  gate: document.getElementById("world-gate"),
  gateEyebrow: document.getElementById("gate-eyebrow"),
  gateTitle: document.getElementById("gate-title"),
  gateCopy: document.getElementById("gate-copy"),
  gateError: document.getElementById("gate-error"),
  gateStart: document.getElementById("gate-start"),
};

const worldId = worldIdFromPath();
const queryResident = initialResidentFromQuery();

let currentWorld = null;
let viewHandle = null;
let socketLink = null;
let eventSource = null;
let toastTimer = 0;

// Focused resident chrome state (SPEC §40.7)
let focusedId = queryResident || "";
let panelOpen = Boolean(queryResident);
let arrivedOnce = false;
let residentSSE = null;
let draftNode = null;
let lastViewFreecam = false;

// Per-speaker WebAudio AnalyserNode lip-sync + voice socket (SPEC §5.1, §40.7)
let audioCtx = null;
const speakerGraphs = new Map(); // cid -> { analyser, levelSource, nextTime, sinks[] }
let voiceWs = null;
let voiceCid = "";
let voiceEnabled = false;
let micActive = false;
let micStream = null;
let micProcessor = null;

function ensureAudioContext() {
  if (!audioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    audioCtx = new Ctx();
  }
  if (audioCtx.state === "suspended") void audioCtx.resume();
  return audioCtx;
}

function speakerGraphFor(cid) {
  let graph = speakerGraphs.get(cid);
  if (!graph) {
    const ctx = ensureAudioContext();
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    analyser.connect(ctx.destination);
    const levelSource = analyserLevelSource(analyser);
    graph = { analyser, levelSource, nextTime: 0, sinks: [] };
    speakerGraphs.set(cid, graph);
  }
  viewHandle?.setSpeakerAudioLevel(cid, graph.levelSource);
  return graph;
}

function playSpeakerPcm(cid, pcmFloat32, sampleRate = 24000) {
  const ctx = ensureAudioContext();
  const graph = speakerGraphFor(cid);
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

function stopSpeakerPlayback(cid) {
  const graph = speakerGraphs.get(cid);
  if (!graph) return;
  for (const s of graph.sinks) {
    try { s.stop(); } catch { /* ignore */ }
  }
  graph.sinks = [];
  graph.nextTime = 0;
}

function showToast(message) {
  el.toast.textContent = message;
  el.toast.hidden = !message;
  clearTimeout(toastTimer);
  if (message) {
    toastTimer = setTimeout(() => { el.toast.hidden = true; }, 4500);
  }
}

function showGate({ eyebrow, title, copy, error = "", showStart = false, starting = false }) {
  el.gate.hidden = false;
  el.gateEyebrow.textContent = eyebrow;
  el.gateTitle.textContent = title;
  el.gateCopy.textContent = copy;
  el.gateError.textContent = error;
  el.gateError.hidden = !error;
  el.gateStart.hidden = !showStart;
  el.gateStart.disabled = starting;
  el.gateStart.textContent = starting ? "Starting…" : "Start & Enter";
}

function hideGate() {
  el.gate.hidden = true;
}

function unmountView() {
  if (viewHandle) {
    viewHandle.dispose();
    viewHandle = null;
  }
  socketLink = null;
  el.cameraBar.hidden = true;
  el.qualityWrap.hidden = true;
  el.leaseBanner.hidden = true;
  el.promptPill.hidden = true;
}

function assignedResidents() {
  return Array.isArray(currentWorld?.assigned_residents) ? currentWorld.assigned_residents : [];
}

function nearSet() {
  return new Set(Array.isArray(currentWorld?.near_residents) ? currentWorld.near_residents : []);
}

let lastResidentBarKey = "";

function renderResidentBar() {
  const residents = assignedResidents();
  const near = nearSet();
  el.residentBar.hidden = residents.length === 0;
  el.panelToggle.hidden = residents.length === 0;
  if (residents.length === 0) {
    lastResidentBarKey = "";
    return;
  }

  const nextKey = JSON.stringify([focusedId, [...near].sort(), residents.map((r) => [r.id, r.name, r.unit])]);
  if (nextKey === lastResidentBarKey) {
    if (focusedId) updatePresenceBadge();
    return;
  }
  lastResidentBarKey = nextKey;

  el.residentBar.replaceChildren(...residents.map((r) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `resident-chip${near.has(r.id) ? " is-near" : ""}`;
    btn.setAttribute("aria-pressed", String(r.id === focusedId));
    const dot = document.createElement("span");
    dot.className = "near-dot";
    btn.append(dot, document.createTextNode(r.unit ? `${r.name} · ${r.unit}` : r.name));
    btn.addEventListener("click", () => {
      panelOpen = true;
      focusResident(r.id, { arrive: false });
    });
    return btn;
  }));

  if (focusedId) updatePresenceBadge();
}

function updatePresenceBadge() {
  if (!focusedId) return;
  const near = nearSet();
  if (lastViewFreecam) {
    el.cpPresence.textContent = "Freecam";
    el.cpPresence.className = "cp-presence";
  } else if (near.has(focusedId)) {
    el.cpPresence.textContent = "Near";
    el.cpPresence.className = "cp-presence is-near";
  } else {
    el.cpPresence.textContent = "Away";
    el.cpPresence.className = "cp-presence";
  }
}

function appendBubble(role, text, { draft = false, imageUrl = "" } = {}) {
  const div = document.createElement("div");
  div.className = `cp-msg ${role}${draft ? " draft" : ""}`;
  div.textContent = text || "";
  if (imageUrl) {
    const img = document.createElement("img");
    img.src = imageUrl;
    img.alt = "Shared image";
    div.appendChild(img);
  }
  el.cpMessages.appendChild(div);
  el.cpMessages.scrollTop = el.cpMessages.scrollHeight;
  return div;
}

function closeResidentStream() {
  if (residentSSE) {
    residentSSE.close();
    residentSSE = null;
  }
  draftNode = null;
}

function closeVoiceSocket() {
  stopMic();
  if (voiceWs) {
    try { voiceWs.close(); } catch { /* ignore */ }
    voiceWs = null;
  }
  voiceCid = "";
  voiceEnabled = false;
  el.cpVoice.setAttribute("aria-pressed", "false");
  el.cpMic.hidden = true;
}

function stopMic() {
  micActive = false;
  el.cpMic.setAttribute("aria-pressed", "false");
  if (micProcessor) {
    try { micProcessor.disconnect(); } catch { /* ignore */ }
    micProcessor = null;
  }
  if (micStream) {
    for (const track of micStream.getTracks()) track.stop();
    micStream = null;
  }
}

async function toggleMic() {
  if (!voiceEnabled || !voiceWs || voiceWs.readyState !== WebSocket.OPEN) {
    showToast("Enable Voice first to use the microphone.");
    return;
  }
  if (micActive) {
    stopMic();
    return;
  }
  try {
    const ctx = ensureAudioContext();
    micStream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 16000 } });
    const src = ctx.createMediaStreamSource(micStream);
    micProcessor = ctx.createScriptProcessor(2048, 1, 1);
    micProcessor.onaudioprocess = (ev) => {
      if (!micActive || !voiceWs || voiceWs.readyState !== WebSocket.OPEN) return;
      const input = ev.inputBuffer.getChannelData(0);
      // Downsample cleanly to 16kHz Int16 PCM for /ws/voice
      const ratio = ctx.sampleRate / 16000;
      const outLen = Math.max(1, Math.floor(input.length / ratio));
      const pcm = new Int16Array(outLen);
      for (let i = 0; i < outLen; i++) {
        const s = Math.max(-1, Math.min(1, input[Math.floor(i * ratio)] || 0));
        pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      voiceWs.send(pcm.buffer);
    };
    src.connect(micProcessor);
    micProcessor.connect(ctx.destination);
    micActive = true;
    el.cpMic.setAttribute("aria-pressed", "true");
  } catch (err) {
    showToast(`Mic unavailable: ${err?.message || err}`);
    stopMic();
  }
}

function openVoiceFor(cid) {
  closeVoiceSocket();
  if (!cid) return;
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const wsUrl = `${scheme}://${location.host}/ws/characters/${encodeURIComponent(cid)}/voice`;
  speakerGraphFor(cid);
  const ws = new WebSocket(wsUrl);
  ws.binaryType = "arraybuffer";
  voiceWs = ws;
  voiceCid = cid;
  voiceEnabled = true;
  el.cpVoice.setAttribute("aria-pressed", "true");
  el.cpMic.hidden = false;

  let currentSr = 24000;
  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "hello", session_id: `world-${worldId}-${cid}` }));
  };
  ws.onmessage = (event) => {
    if (typeof event.data === "string") {
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      if (msg.type === "audio_start" && typeof msg.sample_rate === "number") {
        currentSr = msg.sample_rate;
      } else if (msg.type === "bargein_ack") {
        stopSpeakerPlayback(cid);
      } else if (msg.type === "error" && msg.message) {
        showToast(msg.message);
      }
      return;
    }
    if (event.data instanceof ArrayBuffer && event.data.byteLength >= 2) {
      const i16 = new Int16Array(event.data);
      const f32 = new Float32Array(i16.length);
      for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
      playSpeakerPcm(cid, f32, currentSr);
    }
  };
  ws.onclose = () => {
    if (voiceWs === ws) closeVoiceSocket();
  };
  ws.onerror = () => {
    showToast("Voice socket disconnected.");
  };
}

async function arriveAt(cid) {
  if (!worldId || !cid) return;
  try {
    await request(`/api/worlds/${encodeURIComponent(worldId)}/arrive`, {
      method: "POST",
      body: JSON.stringify({ actor_id: cid }),
    });
  } catch (err) {
    showToast(err?.message || String(err));
  }
}

async function focusResident(cid, { arrive = false } = {}) {
  const residents = assignedResidents();
  const target = residents.find((r) => r.id === cid);
  if (!target) {
    el.panel.hidden = true;
    return;
  }
  const changed = focusedId !== cid;
  focusedId = cid;
  el.panel.hidden = !panelOpen;
  el.cpPortrait.src = target.portrait_url || `/api/characters/${encodeURIComponent(cid)}/portrait`;
  el.cpName.textContent = target.name;
  el.cpUnit.textContent = target.unit ? `${target.unit} · ${currentWorld?.name || ""}` : (currentWorld?.name || "");
  el.cpLinkText.href = `/characters/${encodeURIComponent(cid)}/text/`;
  el.cpLinkMind.href = `/characters/${encodeURIComponent(cid)}/mind/`;
  el.cpLinkStudio.href = `/studio/?character=${encodeURIComponent(cid)}`;
  updatePresenceBadge();
  renderResidentBar();

  if (arrive && currentWorld?.state === "RUNNING") {
    void arriveAt(cid);
  } else if (currentWorld?.state === "RUNNING") {
    void request(`/api/worlds/${encodeURIComponent(worldId)}/focus`, {
      method: "POST",
      body: JSON.stringify({ actor_id: cid }),
    }).catch(() => {});
  }

  if (!changed && residentSSE) return;
  if (voiceEnabled && voiceCid !== cid) openVoiceFor(cid);

  closeResidentStream();
  el.cpMessages.replaceChildren();
  el.cpInnerLife.textContent = "";

  try {
    const hist = await request(`/api/characters/${encodeURIComponent(cid)}/history?limit=24`);
    const rows = Array.isArray(hist?.messages) ? hist.messages : [];
    for (const row of rows) {
      appendBubble(row.role === "user" ? "user" : "assistant", row.text || "", { imageUrl: row.image_url || "" });
    }
  } catch {
    // Character may be parked; panel stays usable once started.
  }

  // SPEC §40.7: World page opens character SSE with presence=0 so spatial presence governs user_present.
  const es = new EventSource(`/api/characters/${encodeURIComponent(cid)}/events?presence=0&body=1`);
  residentSSE = es;
  es.onmessage = (event) => {
    let ev;
    try { ev = JSON.parse(event.data); } catch { return; }
    if (ev.type === "draft") {
      if (!draftNode) draftNode = appendBubble("assistant", ev.text || "", { draft: true });
      else {
        draftNode.textContent = ev.text || "";
        el.cpMessages.scrollTop = el.cpMessages.scrollHeight;
      }
    } else if (ev.type === "draft_cancel") {
      draftNode?.remove();
      draftNode = null;
    } else if (ev.type === "message") {
      draftNode?.remove();
      draftNode = null;
      appendBubble(ev.role === "user" ? "user" : "assistant", ev.text || "", { imageUrl: ev.image_url || "" });
    } else if (ev.type === "mind" || ev.type === "activity") {
      const label = ev.state || ev.activity || ev.status || "";
      if (label) el.cpInnerLife.textContent = String(label);
    }
  };
}

function syncViewHud(state) {
  const clockText = formatWorldClock(state.environment);
  el.clock.textContent = clockText;
  el.clock.hidden = !clockText;

  el.meta.textContent = `${state.sceneId || currentWorld?.scene || ""} · ${state.fps} fps · tick ${state.tick}`;
  if (state.stats) {
    const s = state.stats;
    el.meta.title = `cpu ${s.cpuMsP50}ms (upd ${s.updateMsP50}ms, rnd ${s.renderMsP50}ms) · draws ${s.drawCalls} · tris ${s.triangles} · ${s.gpu}`;
  }
  el.promptPill.textContent = state.prompt;
  el.promptPill.hidden = !state.prompt;

  el.cameraBar.hidden = state.cameras.length === 0;
  el.qualityWrap.hidden = false;
  for (const btn of el.cameraBar.querySelectorAll("button[data-camera]")) {
    const mode = btn.dataset.camera;
    btn.hidden = !state.cameras.includes(mode);
    btn.setAttribute("aria-pressed", String(!state.freecam && state.cameraMode === mode));
  }
  el.freecamBtn.setAttribute("aria-pressed", String(state.freecam));
  if (lastViewFreecam !== state.freecam) {
    lastViewFreecam = state.freecam;
    updatePresenceBadge();
  }
}

function mountLiveWorld() {
  if (viewHandle || !worldId) return;
  hideGate();
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const wsUrl = `${scheme}://${location.host}/ws/worlds/${encodeURIComponent(worldId)}/view`;
  socketLink = createWorldSocketLink(wsUrl, {
    onLease(lease) {
      el.leaseBanner.hidden = lease.active;
      viewHandle?.setInputEnabled(lease.active);
    },
    onError(message) {
      showToast(message);
    },
  });

  viewHandle = mountWorldView(el.stage, socketLink, {
    quality: el.qualitySelect.value,
    personaBound: true,
    onWelcome() {
      hideGate();
      // Re-attach any active per-speaker WebAudio analysers onto newly mounted bodies.
      for (const [cid, graph] of speakerGraphs.entries()) {
        viewHandle?.setSpeakerAudioLevel(cid, graph.levelSource);
      }
      if (focusedId && !arrivedOnce) {
        arrivedOnce = true;
        void arriveAt(focusedId);
      }
    },
    onActorSelect(actorId) {
      if (assignedResidents().some((r) => r.id === actorId)) {
        panelOpen = true;
        void focusResident(actorId, { arrive: false });
      }
    },
    onState(state) {
      syncViewHud(state);
    },
    onInputAttempt() {
      if (!el.leaseBanner.hidden) {
        showToast("Another tab holds avatar control — click Take control to drive.");
      }
    },
    onError(message) {
      showToast(message);
    },
    onClose() {
      unmountView();
      if (currentWorld && currentWorld.state === "RUNNING") {
        showGate({
          eyebrow: "Connection closed",
          title: currentWorld.name,
          copy: "Disconnected from the world view. The simulation keeps running in the background.",
          showStart: false,
        });
      }
    },
  });
}

function applyWorldStatus(world) {
  currentWorld = world;
  document.title = `YuriOS / ${world.name}`;
  el.name.textContent = world.name;
  el.meta.textContent = `${world.scene} · ${world.state}`;

  renderResidentBar();
  const residents = assignedResidents();
  const hadFocus = Boolean(focusedId);
  if (!focusedId && residents.length > 0) {
    focusedId = residents[0].id;
  }
  if (focusedId && residents.some((r) => r.id === focusedId) && (!hadFocus || !residentSSE)) {
    void focusResident(focusedId, { arrive: false });
  }

  if (world.state === "RUNNING") {
    mountLiveWorld();
    return;
  }

  unmountView();
  if (world.state === "STARTING") {
    showGate({
      eyebrow: "Starting simulation",
      title: world.name,
      copy: `Booting headless world (${world.scene})… You will enter automatically as soon as it is ready.`,
      showStart: true,
      starting: true,
    });
  } else if (world.state === "CRASHED") {
    showGate({
      eyebrow: "World crashed",
      title: world.name,
      copy: "The simulation process stopped after repeated crashes. Your character runtimes were not affected.",
      error: world.error || "Crash loop detected",
      showStart: true,
    });
  } else {
    showGate({
      eyebrow: "World stopped",
      title: world.name,
      copy: `${world.scene} is currently stopped. Start it to enter and walk around — closing this tab later will keep the world running.`,
      showStart: true,
    });
  }
}

el.gateStart.addEventListener("click", async () => {
  if (!worldId) return;
  el.gateStart.disabled = true;
  el.gateStart.textContent = "Starting…";
  el.gateError.hidden = true;
  try {
    const res = await request(`/api/worlds/${encodeURIComponent(worldId)}/start`, { method: "POST" });
    if (res?.world) applyWorldStatus(res.world);
  } catch (err) {
    el.gateStart.disabled = false;
    el.gateStart.textContent = "Start & Enter";
    el.gateError.textContent = err?.message || String(err);
    el.gateError.hidden = false;
  }
});

el.claimLease.addEventListener("click", () => {
  socketLink?.claimLease();
});

el.cameraBar.addEventListener("click", (event) => {
  const btn = event.target.closest("button");
  if (!btn || !viewHandle) return;
  if (btn === el.freecamBtn) {
    viewHandle.setFreeCam(!viewHandle.getState().freecam);
  } else if (btn.dataset.camera) {
    viewHandle.setCameraMode(btn.dataset.camera);
  }
});

el.qualitySelect.addEventListener("change", () => {
  viewHandle?.setQuality(el.qualitySelect.value);
});

el.panelToggle.addEventListener("click", () => {
  panelOpen = !panelOpen;
  el.panel.hidden = !panelOpen;
  if (panelOpen && focusedId) void focusResident(focusedId, { arrive: false });
});

el.cpClose.addEventListener("click", () => {
  panelOpen = false;
  el.panel.hidden = true;
});

el.cpVisit.addEventListener("click", () => {
  if (focusedId) void arriveAt(focusedId);
});

el.cpVoice.addEventListener("click", () => {
  if (voiceEnabled) closeVoiceSocket();
  else if (focusedId) openVoiceFor(focusedId);
});

el.cpMic.addEventListener("click", () => {
  void toggleMic();
});

el.cpForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = el.cpInput.value.trim();
  if (!text || !focusedId) return;
  el.cpInput.value = "";
  if (voiceEnabled && voiceWs && voiceWs.readyState === WebSocket.OPEN) {
    voiceWs.send(JSON.stringify({ type: "text", text }));
    return;
  }
  el.cpSend.disabled = true;
  try {
    await request(`/api/characters/${encodeURIComponent(focusedId)}/chat`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
  } catch (err) {
    showToast(err?.message || String(err));
  } finally {
    el.cpSend.disabled = false;
  }
});

window.addEventListener("pagehide", () => {
  eventSource?.close();
  closeResidentStream();
  closeVoiceSocket();
  unmountView();
});

async function boot() {
  if (!worldId) {
    showGate({ eyebrow: "Missing world", title: "No world selected", copy: "Open a world from the switchboard." });
    return;
  }
  try {
    const res = await request(`/api/worlds/${encodeURIComponent(worldId)}`);
    applyWorldStatus(res.world);
  } catch (err) {
    showGate({
      eyebrow: "Unavailable",
      title: "Could not open world",
      copy: "This world may have been removed or the host is unreachable.",
      error: err?.message || String(err),
    });
    return;
  }

  eventSource = new EventSource("/api/worlds/events");
  eventSource.onmessage = (event) => {
    let payload;
    try { payload = JSON.parse(event.data); } catch { return; }
    if (payload.type === "hello" && Array.isArray(payload.worlds)) {
      const match = payload.worlds.find((w) => w.id === worldId);
      if (match) applyWorldStatus(match);
    } else if (payload.type === "world" && payload.world?.id === worldId) {
      applyWorldStatus(payload.world);
    } else if (payload.type === "world_removed" && payload.world_id === worldId) {
      unmountView();
      showGate({ eyebrow: "Removed", title: "World deleted", copy: "This world was removed from the switchboard." });
    }
  };
}

void boot();
