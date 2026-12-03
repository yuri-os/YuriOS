/**
 * Switchboard "Worlds" section (SPEC §40.6).
 *
 * Subscribes once to the house-level SSE bus `/api/worlds/events` (zero polling),
 * renders live world cards, and drives the three-path Create World wizard
 * (city preset, real place lat/lon/radius, template).
 */
import { $, element, errorMessage, setBusy } from "../shared/dom.js";
import { worldsApi } from "./api.js";

const WORLD_STATE_META = Object.freeze({
  RUNNING: { label: "Running", color: "var(--acid)" },
  STARTING: { label: "Starting", color: "var(--amber)" },
  STOPPED: { label: "Stopped", color: "var(--dim)" },
  CRASHED: { label: "Crashed", color: "var(--red)" },
});

function formatWorldClock(hour) {
  if (typeof hour !== "number" || !Number.isFinite(hour)) return "—";
  const h = Math.floor(((hour % 24) + 24) % 24);
  const m = Math.floor((hour % 1) * 60);
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

export function initWorldsBoard({ toast }) {
  const grid = $("#world-grid");
  const empty = $("#world-empty");
  const capacityLabel = $("#world-capacity");
  const createBtn = $("#create-world-open");
  const dialog = $("#create-world-dialog");
  const form = $("#create-world-form");
  const errorBox = $("#create-world-error");
  const jobsBox = $("#world-jobs");
  if (!grid || !dialog || !form) return { refresh: () => {} };

  const state = {
    worlds: new Map(),
    presets: [],
    maxRunning: 2,
    jobs: new Map(),
    source: null,
  };

  function renderCapacity() {
    if (!capacityLabel) return;
    const running = [...state.worlds.values()].filter(
      (w) => w.state === "RUNNING" || w.state === "STARTING",
    ).length;
    capacityLabel.textContent = `${running}/${state.maxRunning} running`;
  }

  function renderJobs() {
    if (!jobsBox) return;
    const active = [...state.jobs.values()].filter((j) => j.status === "queued" || j.status === "running");
    jobsBox.hidden = active.length === 0;
    jobsBox.replaceChildren(...active.map((job) =>
      element("div", { className: "world-job-row" },
        element("strong", {}, job.world_id),
        element("span", {}, `${job.detail || job.status} (${Math.round((job.progress || 0) * 100)}%)`),
      ),
    ));
  }

  function worldCard(world) {
    const meta = WORLD_STATE_META[world.state] || WORLD_STATE_META.STOPPED;
    const chip = element("span", { className: "status-chip" },
      element("i", { className: "status-dot", attrs: { "aria-hidden": "true" } }),
      document.createTextNode(meta.label));
    chip.style.setProperty("--state-color", meta.color);

    const assigned = Array.isArray(world.assigned_residents) ? world.assigned_residents : [];
    const residentCount = assigned.length;
    const freeUnits = Array.isArray(world.free_units)
      ? world.free_units.length
      : (Array.isArray(world.units) && world.units.length > 0 ? Math.max(0, world.units.length - residentCount) : null);

    const facts = element("dl", { className: "world-facts" },
      element("div", {}, element("dt", {}, "Scene"), element("dd", {}, world.scene || world.preset || "—")),
      element("div", {}, element("dt", {}, "Clock"), element("dd", {},
        `${formatWorldClock(world.time_of_day)}${world.weather ? ` · ${world.weather}` : ""}`)),
      element("div", {}, element("dt", {}, "Residents"), element("dd", {},
        `${residentCount} / ${world.max_active_residents || 8}${freeUnits !== null ? ` (${freeUnits} free)` : ""}`)),
      element("div", {}, element("dt", {}, "Views"), element("dd", {}, String(world.active_views || 0))),
    );

    const enterLink = element("a", {
      className: "button button-primary",
      attrs: { href: `/worlds/${encodeURIComponent(world.id)}/` },
    }, "Enter");

    const editLink = element("a", {
      className: "button button-quiet",
      attrs: { href: `/worlds/${encodeURIComponent(world.id)}/?edit=1` },
    }, "Edit");

    const startStopBtn = world.state === "RUNNING" || world.state === "STARTING"
      ? element("button", { className: "button button-quiet", attrs: { type: "button" } }, "Stop")
      : element("button", { className: "button button-quiet", attrs: { type: "button" } }, "Start");

    startStopBtn.addEventListener("click", async () => {
      const stopping = world.state === "RUNNING" || world.state === "STARTING";
      setBusy(startStopBtn, true, stopping ? "Stopping..." : "Starting...");
      try {
        const res = stopping ? await worldsApi.stop(world.id) : await worldsApi.start(world.id);
        if (res?.world) {
          state.worlds.set(res.world.id, res.world);
          render();
        }
      } catch (err) {
        toast(errorMessage(err), "error");
      } finally {
        setBusy(startStopBtn, false, stopping ? "Stopping..." : "Starting...");
      }
    });

    const restartBtn = element("button", {
      className: "button button-quiet",
      attrs: { type: "button" },
    }, "Restart");
    restartBtn.addEventListener("click", async () => {
      setBusy(restartBtn, true, "Restarting...");
      try {
        const res = await worldsApi.restart(world.id);
        if (res?.world) {
          state.worlds.set(res.world.id, res.world);
          render();
        }
      } catch (err) {
        toast(errorMessage(err), "error");
      } finally {
        setBusy(restartBtn, false, "Restarting...");
      }
    });

    const archiveBtn = element("button", {
      className: "danger-link world-archive-btn",
      attrs: { type: "button" },
    }, "Remove");
    archiveBtn.addEventListener("click", async () => {
      if (!window.confirm(`Remove world "${world.name}" from the switchboard?`)) return;
      try {
        await worldsApi.remove(world.id);
        state.worlds.delete(world.id);
        render();
        toast(`Removed ${world.name}`);
      } catch (err) {
        toast(errorMessage(err), "error");
      }
    });

    const residentStrip = assigned.length > 0
      ? element("div", { className: "world-residents" },
        ...assigned.map((r) => element("a", {
          className: "world-resident-pill",
          attrs: { href: `/worlds/${encodeURIComponent(world.id)}/?resident=${encodeURIComponent(r.id)}` },
        }, r.unit ? `${r.name} · ${r.unit}` : r.name)))
      : null;

    const errNote = world.error
      ? element("p", { className: "world-card-error" }, world.error)
      : null;

    return element("article", { className: "world-card", attrs: { "data-world-id": world.id } },
      element("div", { className: "world-card-head" },
        element("div", {},
          element("p", { className: "eyebrow" }, world.preset || "world"),
          element("h3", {}, world.name),
        ),
        chip,
      ),
      facts,
      ...(residentStrip ? [residentStrip] : []),
      ...(errNote ? [errNote] : []),
      element("div", { className: "world-card-actions" },
        enterLink,
        editLink,
        startStopBtn,
        restartBtn,
        archiveBtn,
      ),
    );
  }

  function render() {
    const items = [...state.worlds.values()].sort((a, b) => a.name.localeCompare(b.name));
    grid.setAttribute("aria-busy", "false");
    renderCapacity();
    renderJobs();
    if (empty) empty.hidden = items.length > 0;
    grid.replaceChildren(...items.map(worldCard));
  }

  function populatePresetSelects() {
    const citySel = $("#world-city-preset");
    const tmplSel = $("#world-template-preset");
    if (!citySel || !tmplSel || state.presets.length === 0) return;
    citySel.replaceChildren(...state.presets
      .filter((p) => p.kind === "city")
      .map((p) => element("option", { attrs: { value: p.id } }, `${p.label} — ${p.description}`)));
    tmplSel.replaceChildren(...state.presets
      .filter((p) => p.kind === "template")
      .map((p) => element("option", { attrs: { value: p.id } }, `${p.label} — ${p.description}`)));
  }

  // Only the House Tower is built to a layout (SPEC §40.10); the other cities are fixed scenes.
  const towerPreset = () => form.elements.city_preset?.value === "house-tower";

  function syncWizardKind() {
    const kind = form.elements.kind?.value || "city";
    for (const group of form.querySelectorAll("[data-wizard-kind]")) {
      group.hidden = group.dataset.wizardKind !== kind
        || ("towerOpts" in group.dataset && !towerPreset());
    }
  }

  form.addEventListener("change", (event) => {
    if (event.target.name === "kind" || event.target.name === "city_preset") syncWizardKind();
  });

  createBtn?.addEventListener("click", () => {
    errorBox.textContent = "";
    form.reset();
    syncWizardKind();
    dialog.showModal();
  });
  $("#create-world-empty")?.addEventListener("click", () => {
    errorBox.textContent = "";
    form.reset();
    syncWizardKind();
    dialog.showModal();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorBox.textContent = "";
    const kind = form.elements.kind.value;
    const name = form.elements.name.value.trim();
    if (!name) {
      errorBox.textContent = "Give the world a name.";
      return;
    }
    const clockMode = form.elements.clock_mode.value;
    const startNow = Boolean(form.elements.start_now.checked);
    const submitBtn = $("#create-world-submit");
    setBusy(submitBtn, true, "Creating...");
    try {
      if (kind === "real_place") {
        const lat = Number(form.elements.lat.value);
        const lon = Number(form.elements.lon.value);
        const radius = Number(form.elements.radius.value || 600);
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
          throw new Error("Enter valid latitude and longitude.");
        }
        const res = await worldsApi.createJob({
          kind: "real_place",
          name,
          lat,
          lon,
          radius,
          clock_mode: clockMode,
          start: startNow,
        });
        if (res?.job) state.jobs.set(res.job.id, res.job);
        renderJobs();
        dialog.close();
        toast(`Importing map for ${name}…`);
      } else {
        const preset = kind === "template"
          ? form.elements.template_preset.value
          : form.elements.city_preset.value;
        const payload = {
          name,
          preset,
          clock_mode: clockMode,
          start: startNow,
        };
        if (kind === "city" && towerPreset()) {
          // Sent as typed: the host builds exactly this layout or refuses it with a reason.
          const floors = form.elements.floors?.value.trim();
          const unitsPerFloor = form.elements.units_per_floor?.value.trim();
          if (floors) payload.floors = Number(floors);
          if (unitsPerFloor) payload.units_per_floor = Number(unitsPerFloor);
        }
        const res = await worldsApi.create(payload);
        if (res?.world) state.worlds.set(res.world.id, res.world);
        render();
        dialog.close();
        toast(res?.warning ? `${name} created (${res.warning})` : `Created ${name}`);
      }
    } catch (err) {
      errorBox.textContent = errorMessage(err);
    } finally {
      setBusy(submitBtn, false, "Creating...");
    }
  });

  async function refresh() {
    try {
      const res = await worldsApi.list();
      state.presets = res.presets || [];
      state.maxRunning = res.max_running_worlds || 2;
      state.worlds.clear();
      for (const w of res.worlds || []) state.worlds.set(w.id, w);
      populatePresetSelects();
      render();
    } catch {
      grid.setAttribute("aria-busy", "false");
    }
  }

  function connectEvents() {
    if (typeof EventSource === "undefined") return;
    state.source?.close();
    const es = new EventSource("/api/worlds/events");
    state.source = es;
    es.onmessage = (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }
      if (msg.type === "hello" && Array.isArray(msg.worlds)) {
        state.maxRunning = msg.max_running_worlds || state.maxRunning;
        state.worlds.clear();
        for (const w of msg.worlds) state.worlds.set(w.id, w);
        render();
      } else if (msg.type === "world" && msg.world?.id) {
        state.worlds.set(msg.world.id, msg.world);
        render();
      } else if (msg.type === "world_removed" && msg.world_id) {
        state.worlds.delete(msg.world_id);
        render();
      } else if (msg.type === "world_job" && msg.job?.id) {
        state.jobs.set(msg.job.id, msg.job);
        if (msg.job.status === "failed") toast(`World creation failed: ${msg.job.error}`, "error");
        renderJobs();
      }
    };
  }

  window.addEventListener("pagehide", () => state.source?.close());
  void refresh();
  connectEvents();
  return {
    refresh,
    listWorlds: () => [...state.worlds.values()].sort((a, b) => a.name.localeCompare(b.name)),
  };
}
