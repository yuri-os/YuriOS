import { analyserLevelSource, createWorldSocketLink, mountWorldView } from "@yuri3d/view";
import { request } from "../shared/http.js";
import { createSpatialAudioMixer, decodeBase64Float32 } from "./spatial-audio.js";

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

function initialEditFromQuery() {
  const params = new URLSearchParams(location.search);
  return params.get("edit") === "1" || params.get("edit") === "true";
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
  editToggle: document.getElementById("edit-toggle"),
  editorPanel: document.getElementById("world-editor-panel"),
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
  cpRoom: document.getElementById("cp-room"),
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
const queryEdit = initialEditFromQuery();

let currentWorld = null;
let viewHandle = null;
let editorHandle = null;
let editorLoading = null;
let initialEditOpened = false;
let socketLink = null;
let eventSource = null;
let toastTimer = 0;

// Focused resident chrome state (SPEC §40.7)
let focusedId = queryResident || "";
let panelOpen = Boolean(queryResident);
let entryArrivalHandled = false;
let lastViewFreecam = false;
// The framed room (her text room, `?embed=world`): the one live character
// subscription this page holds, and whose voice the mixer is playing for her.
let roomId = "";
let roomReady = false;
let focusComposerWhenReady = false;

// Per-speaker 3D spatial WebAudio (AnalyserNode -> PannerNode -> master) and the
// multiplexed /ws/worlds/{wid}/audio socket for everyone else in earshot (SPEC §40.9).
let audioCtx = null;
let spatialSyncTimer = 0;
let voiceWs = null;
let voiceWanted = false;
let voiceRetryTimer = 0;

function ensureAudioContext() {
  if (!audioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    audioCtx = new Ctx();
  }
  if (audioCtx.state === "suspended") void audioCtx.resume();
  return audioCtx;
}

const spatialAudio = createSpatialAudioMixer({
  getContext: ensureAudioContext,
  createLevelSource: analyserLevelSource,
  bindActorLevel(actorId, levelSource) {
    viewHandle?.setSpeakerAudioLevel(actorId, levelSource);
  },
});

function startSpatialAudioSync() {
  if (spatialSyncTimer) return;
  // Every chain, not only the ones this page scheduled: the framed room plays
  // her replies into her chain itself, so `hasActiveSpeakers` cannot see them.
  spatialSyncTimer = window.setInterval(() => {
    if (!viewHandle || spatialAudio.speakerIds().length === 0) return;
    spatialAudio.updateSpatial(viewHandle.getSpatialAudioState());
  }, 50);
}

function stopSpatialAudioSync() {
  if (!spatialSyncTimer) return;
  clearInterval(spatialSyncTimer);
  spatialSyncTimer = 0;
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
  if (editorHandle) {
    editorHandle.dispose();
    editorHandle = null;
  }
  editorLoading = null;
  if (el.editToggle) {
    el.editToggle.hidden = true;
    el.editToggle.setAttribute("aria-pressed", "false");
  }
  if (viewHandle) {
    viewHandle.dispose();
    viewHandle = null;
  }
  socketLink = null;
  // Without a view, the last fps and tick it reported would stand frozen.
  showWorldState();
  el.cameraBar.hidden = true;
  el.qualityWrap.hidden = true;
  el.leaseBanner.hidden = true;
  el.promptPill.hidden = true;
}

function worldAssetApi() {
  const base = `/api/worlds/${encodeURIComponent(worldId)}/assets`;
  return {
    async submit(payload) {
      const res = await request(`${base}/generate`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      return res.job;
    },
    async list() {
      const res = await request(`${base}/jobs`);
      return Array.isArray(res?.jobs) ? res.jobs : [];
    },
    async status(jobId) {
      const res = await request(`${base}/jobs/${encodeURIComponent(jobId)}`);
      return res.job;
    },
    async cancel(jobId) {
      const res = await request(`${base}/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
      return res.job;
    },
    async providers() {
      const res = await request(`${base}/providers`);
      const trellis = res?.providers?.trellis || {};
      return { model: { ready: Boolean(trellis.configured), reason: trellis.reason || undefined } };
    },
  };
}

async function ensureEditor() {
  if (editorHandle) return editorHandle;
  if (!viewHandle || !el.editorPanel) return null;
  if (!editorLoading) {
    editorLoading = import("@yuri3d/editor")
      .then(({ mountWorldEditor }) => {
        if (!viewHandle || !el.editorPanel) return null;
        editorHandle = mountWorldEditor(el.editorPanel, viewHandle.getEditorBridge(), {
          assetApi: worldAssetApi(),
          onToggle(open) {
            el.editToggle?.setAttribute("aria-pressed", String(open));
          },
          onStatus(message) {
            if (message && message.includes("failed")) showToast(message);
          },
        });
        return editorHandle;
      })
      .finally(() => {
        editorLoading = null;
      });
  }
  return editorLoading;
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

function closeWorldAudio() {
  clearTimeout(voiceRetryTimer);
  voiceRetryTimer = 0;
  if (voiceWs) {
    const ws = voiceWs;
    voiceWs = null;
    try { ws.close(1000, "voice off"); } catch { /* ignore */ }
  }
}

/**
 * The world's other voices: residents talking near you, to you over another
 * channel, or to each other (SPEC §40.9). Open while her voice switch is on and
 * the world runs — the host synthesizes nothing for a world nobody is listening
 * to — and reopened if the host drops it while it is still wanted.
 */
function syncWorldAudio() {
  const wanted = voiceWanted && currentWorld?.state === "RUNNING" && Boolean(worldId);
  if (!wanted) {
    closeWorldAudio();
    return;
  }
  if (voiceWs || voiceRetryTimer) return;
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${scheme}://${location.host}/ws/worlds/${encodeURIComponent(worldId)}/audio`);
  ws.binaryType = "arraybuffer";
  voiceWs = ws;
  startSpatialAudioSync();

  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "hello", target: focusedId || undefined }));
  };
  ws.onmessage = (event) => {
    if (typeof event.data !== "string") return;
    let msg;
    try { msg = JSON.parse(event.data); } catch { return; }
    if (msg.type === "ping") {
      // The socket's idle guard counts client frames; an unanswered ping is a hang-up.
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "pong" }));
    } else if ((msg.type === "audio" || msg.type === "filler") && msg.speaker && msg.pcm) {
      const f32 = decodeBase64Float32(msg.pcm);
      if (f32.length > 0) {
        if (viewHandle) spatialAudio.updateSpatial(viewHandle.getSpatialAudioState());
        spatialAudio.playPcm(msg.speaker, f32, typeof msg.sr === "number" ? msg.sr : 24000);
      }
    } else if (msg.type === "bargein_ack") {
      if (msg.speaker) spatialAudio.stopSpeaker(msg.speaker);
    }
  };
  ws.onclose = () => {
    if (voiceWs !== ws) return;
    voiceWs = null;
    if (voiceWanted) {
      voiceRetryTimer = window.setTimeout(() => {
        voiceRetryTimer = 0;
        syncWorldAudio();
      }, 3000);
    }
  };
}

function roomUrl(cid) {
  const params = new URLSearchParams({ embed: "world", world: worldId });
  return `/characters/${encodeURIComponent(cid)}/text/?${params}`;
}

/** Frame `cid`'s room in the panel, letting go of the previous one's voice. */
function loadRoom(cid) {
  if (roomId === cid) return;
  const previous = roomId;
  roomId = cid;
  roomReady = false;
  el.cpRoom.src = roomUrl(cid);
  if (previous) spatialAudio.dropSpeaker(previous);
}

function closeRoom() {
  if (!roomId) return;
  const previous = roomId;
  roomId = "";
  roomReady = false;
  // Navigating away is what unloads her room (its sockets with it); removing
  // `src` would leave the old document running.
  el.cpRoom.src = "about:blank";
  spatialAudio.dropSpeaker(previous);
}

function tryFocusComposer() {
  if (!focusComposerWhenReady || !roomReady || el.panel.hidden) return;
  let input = null;
  try { input = el.cpRoom.contentDocument?.getElementById("text") || null; } catch { input = null; }
  if (!input) return;
  focusComposerWhenReady = false;
  el.cpRoom.focus();
  input.focus();
}

/** Put the cursor in her composer, now or as soon as her room has loaded. */
function focusComposer() {
  focusComposerWhenReady = true;
  // After the keydown that asked for it has finished: a focus moved inside the
  // handler would take the E itself as the first letter of the message.
  window.setTimeout(tryFocusComposer, 0);
}

el.cpRoom.addEventListener("load", () => {
  roomReady = Boolean(roomId);
  tryFocusComposer();
});

/**
 * What the framed room reaches for on this page (`web/text/text.js`). Same
 * origin by construction; a room opened on its own never sees it.
 */
window.YuriWorldEmbed = {
  /** A VisemeDriver-shaped handle on `cid`'s chain in the spatial mixer. */
  voiceGraph(cid) {
    return {
      context: () => ensureAudioContext(),
      get analyser() {
        const ctx = ensureAudioContext();
        // A room on its way out may still be draining its socket: its audio
        // goes nowhere rather than into a chain that has been taken down.
        if (cid !== roomId) return ctx.createGain();
        startSpatialAudioSync();
        return spatialAudio.analyserFor(cid);
      },
      setMuted: (muted) => spatialAudio.setMuted(muted),
      level: () => 0,
    };
  },
  setVoiceWanted(on) {
    voiceWanted = Boolean(on);
    syncWorldAudio();
  },
  returnFocus() {
    window.focus();
    el.stage.querySelector("canvas")?.focus();
  },
};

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

function focusResident(cid, { arrive = false } = {}) {
  const residents = assignedResidents();
  const target = residents.find((r) => r.id === cid);
  if (!target) {
    el.panel.hidden = true;
    return;
  }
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

  if (voiceWs && voiceWs.readyState === WebSocket.OPEN) {
    voiceWs.send(JSON.stringify({ type: "target", actor_id: cid }));
  }
  loadRoom(cid);
}

/** The user used `talk` on someone (E, R, or a click): open the conversation with her. */
function talkTo(actorId) {
  if (!assignedResidents().some((r) => r.id === actorId)) return;
  if (document.pointerLockElement) document.exitPointerLock();
  panelOpen = true;
  focusResident(actorId, { arrive: false });
  focusComposer();
}

function syncViewHud(state) {
  const clockText = formatWorldClock(state.environment);
  el.clock.textContent = clockText;
  el.clock.hidden = !clockText;

  // A figure space pads a one-digit fps to two digits' width, so a dip under ten does not nudge what sits beside the line.
  el.meta.textContent = `${state.sceneId || currentWorld?.scene || ""} · ${String(state.fps).padStart(2, "\u2007")} fps · tick ${state.tick}`;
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
  let welcomed = false;
  let holdsLease = false;
  function arriveOnEntry() {
    if (entryArrivalHandled || !welcomed || !holdsLease || !focusedId) return;
    entryArrivalHandled = true;
    void arriveAt(focusedId);
  }
  socketLink = createWorldSocketLink(wsUrl, {
    onLease(lease) {
      holdsLease = lease.active;
      // A spectator gaining control later is already in the room.
      if (!holdsLease) entryArrivalHandled = true;
      el.leaseBanner.hidden = lease.active;
      viewHandle?.setInputEnabled(lease.active);
      arriveOnEntry();
    },
    onError(message) {
      showToast(message);
    },
  });

  viewHandle = mountWorldView(el.stage, socketLink, {
    quality: el.qualitySelect.value,
    inputEnabled: holdsLease,
    personaBound: true,
    onWelcome() {
      hideGate();
      if (el.editToggle) el.editToggle.hidden = false;
      // Re-attach any active per-speaker WebAudio analysers onto newly mounted VRM bodies.
      for (const cid of spatialAudio.speakerIds()) {
        spatialAudio.ensureSpeaker(cid);
      }
      welcomed = true;
      arriveOnEntry();
      if (queryEdit && !initialEditOpened) {
        initialEditOpened = true;
        void ensureEditor().then((ed) => ed?.setOpen(true));
      }
    },
    onActorSelect(actorId) {
      if (assignedResidents().some((r) => r.id === actorId)) {
        panelOpen = true;
        focusResident(actorId, { arrive: false });
      }
    },
    onActorTalk(actorId) {
      talkTo(actorId);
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

/**
 * The line under the world's name. While a view is mounted it reports fps and tick (`syncViewHud`), and
 * the status poll must not write over it: the two took turns once a second, and the line's width jumping
 * shook everything beside it.
 */
function showWorldState() {
  if (viewHandle || !currentWorld) return;
  el.meta.textContent = `${currentWorld.scene} · ${currentWorld.state}`;
}

function applyWorldStatus(world) {
  currentWorld = world;
  document.title = `YuriOS / ${world.name}`;
  el.name.textContent = world.name;
  showWorldState();

  renderResidentBar();
  const residents = assignedResidents();
  if (!focusedId && residents.length > 0) {
    focusedId = residents[0].id;
  }
  if (!residents.some((r) => r.id === focusedId)) {
    closeRoom();
    el.panel.hidden = true;
  } else if (roomId !== focusedId) {
    focusResident(focusedId, { arrive: false });
  }

  syncWorldAudio();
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

el.editToggle?.addEventListener("click", () => {
  void ensureEditor().then((ed) => ed?.toggle());
});

el.panelToggle.addEventListener("click", () => {
  panelOpen = !panelOpen;
  el.panel.hidden = !panelOpen;
  if (panelOpen && focusedId) focusResident(focusedId, { arrive: false });
});

el.cpClose.addEventListener("click", () => {
  panelOpen = false;
  el.panel.hidden = true;
});

el.cpVisit.addEventListener("click", () => {
  if (focusedId) void arriveAt(focusedId);
});

// A world entered without a click (already RUNNING) has a suspended audio
// context until the first gesture anywhere on the page.
for (const type of ["pointerdown", "keydown"]) {
  window.addEventListener(type, () => {
    if (audioCtx?.state === "suspended") void audioCtx.resume();
  }, { capture: true });
}

window.addEventListener("pagehide", () => {
  eventSource?.close();
  voiceWanted = false;
  closeWorldAudio();
  stopSpatialAudioSync();
  spatialAudio.stopAll();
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
