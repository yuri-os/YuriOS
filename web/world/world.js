import { createWorldSocketLink, mountWorldView } from "@yuri3d/view";
import { request } from "../shared/http.js";

function worldIdFromPath() {
  const match = /^\/worlds\/([^/]+)/.exec(location.pathname);
  if (match) return decodeURIComponent(match[1]);
  const params = new URLSearchParams(location.search);
  return params.get("world") || "";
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
  cameraBar: document.getElementById("camera-bar"),
  freecamBtn: document.getElementById("freecam-btn"),
  qualityWrap: document.getElementById("quality-wrap"),
  qualitySelect: document.getElementById("quality-select"),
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
let currentWorld = null;
let viewHandle = null;
let socketLink = null;
let eventSource = null;
let toastTimer = 0;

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

function syncViewHud(state) {
  const clockText = formatWorldClock(state.environment);
  el.clock.textContent = clockText;
  el.clock.hidden = !clockText;

  el.meta.textContent = `${state.sceneId || currentWorld?.scene || ""} · ${state.fps} fps · tick ${state.tick}`;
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

window.addEventListener("pagehide", () => {
  eventSource?.close();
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
