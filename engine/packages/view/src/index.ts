/// <reference types="vite/client" />
import { watchKeyboard } from '@yuri3d/adapter-browser-input';
import { VrmLibrary, analyserLevelSource, outfitOptions, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { dressBody } from '@yuri3d/adapter-companion';
import { FIRST_PERSON_ONLY_LAYER, ProceduralCat, THIRD_PERSON_ONLY_LAYER, ThreeStage, catWorldFromScene, type CatPerson, type PickVolume } from '@yuri3d/adapter-three';
import { fetchWorldFiles, AutoQuality, WorldRenderer, type AdaptiveSnapshot, type GrassFootprint, type WorldQuality, type WorldQualityMode } from '@yuri3d/adapter-three/world';
import { DEFAULT_LIFE_SIM_LIMITS, EyeFollower, FixedZoneRig, LifeSimRig, ThirdPersonRig, applyLookDelta, firstPersonPose, segmentHitsBox, type CameraBlocker } from '@yuri3d/camera';
import { DEFAULT_TIER_THRESHOLDS, selectBodyTier, type AudioLevelSource, type BodyTier } from '@yuri3d/core';
import { SnapshotBuffer, type SimulationLink } from '@yuri3d/runtime/view';
import { DEFAULT_ART_PROFILE } from '@yuri3d/schema';
import type { ActorPresentation, ActorSnapshot, ArtProfile, AssetEntry, AssetResult, CameraMode, EditResult, EnvironmentState, HostToView, InputKey, SceneUnit, SessionSnapshot, Vec3, ViewStats, ViewToHost, Welcome } from '@yuri3d/schema';
import * as THREE from 'three';
import WorldWorker from './world-worker.ts?worker&inline';

export { analyserLevelSource };
export type { AssetResult, AudioLevelSource, CameraMode, EditResult, EnvironmentState, HostToView, PickVolume, SceneUnit, SimulationLink, ViewStats, ViewToHost, Welcome, WorldQuality, WorldQualityMode };

const LOOK_SEND_MS = 33;
const ORBIT_DRAG_RADIANS = 0.005;
const DRAG_THRESHOLD_PX = 5;
const WORLD_SHADOW_EXTENT = 40;


export interface LeaseMessage {
  type: 'lease';
  active: boolean;
  holder?: string | null;
  viewers?: number;
}

export interface WorldSocketOptions {
  onLease?: (lease: LeaseMessage) => void;
  onOpen?: () => void;
  onError?: (error: string) => void;
}

export interface WorldSocketLink extends SimulationLink {
  claimLease(): void;
}

/**
 * Opens a WebSocket to YuriOS's `/ws/worlds/{wid}/view` proxy, intercepting single-avatar
 * input-lease control messages before forwarding engine `HostToView` messages to the view.
 */
export function createWorldSocketLink(url: string, options: WorldSocketOptions = {}): WorldSocketLink {
  const socket = new WebSocket(url);
  const outgoing: string[] = [];
  const messageListeners: Array<(message: HostToView) => void> = [];
  const closeListeners: Array<() => void> = [];
  const earlyMessages: HostToView[] = [];

  const sendRaw = (payload: unknown) => {
    const text = JSON.stringify(payload);
    if (socket.readyState === WebSocket.OPEN) socket.send(text);
    else if (socket.readyState === WebSocket.CONNECTING) outgoing.push(text);
  };

  socket.addEventListener('open', () => {
    for (const text of outgoing.splice(0)) socket.send(text);
    options.onOpen?.();
  });

  socket.addEventListener('message', (event) => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(String(event.data));
    } catch {
      return;
    }
    if (parsed && typeof parsed === 'object' && (parsed as { type?: unknown }).type === 'lease') {
      options.onLease?.(parsed as LeaseMessage);
      return;
    }
    const message = parsed as HostToView;
    if (messageListeners.length === 0) earlyMessages.push(message);
    else for (const listener of messageListeners) listener(message);
  });

  socket.addEventListener('error', () => {
    options.onError?.('World socket error');
  });

  socket.addEventListener('close', () => {
    for (const listener of closeListeners) listener();
  });

  return {
    send(message: ViewToHost) {
      sendRaw(message);
    },
    claimLease() {
      sendRaw({ type: 'lease.claim' });
    },
    onMessage(listener) {
      messageListeners.push(listener);
      for (const held of earlyMessages.splice(0)) listener(held);
    },
    onClose(listener) {
      closeListeners.push(listener);
    },
    close() {
      socket.close();
    },
  };
}

export interface WorldViewState {
  tick: number;
  fps: number;
  sceneId: string;
  cameraMode: CameraMode;
  cameras: CameraMode[];
  controlled: string | null;
  freecam: boolean;
  inputEnabled: boolean;
  personaBound: boolean;
  qualityMode: WorldQualityMode;
  environment: EnvironmentState | null;
  prompt: string;
  hasWorldMap: boolean;
  worldAttribution: string | null;
  bodiesReady: number;
  bodiesExpected: number;
  stats: ViewStats | null;
}

export interface MountWorldViewOptions {
  quality?: WorldQualityMode;
  personaBound?: boolean;
  inputEnabled?: boolean;
  profile?: string;
  onWelcome?: (welcome: Welcome) => void;
  onState?: (state: WorldViewState) => void;
  onActorSelect?: (actorId: string) => void;
  /** The user used the `talk` verb on another actor (E, R, or a click on her): the page opens the conversation. */
  onActorTalk?: (actorId: string) => void;
  onInputAttempt?: () => void;
  onError?: (message: string) => void;
  onClose?: () => void;
}

export interface SpatialAudioState {
  listener: {
    position: Vec3;
    forward: Vec3;
    up: Vec3;
  };
  actors: Record<string, Vec3>;
}

export interface EditorInteractionHooks {
  onClick(ndcX: number, ndcY: number): boolean;
  onHover?(ndcX: number, ndcY: number): void;
  onEditResult?(result: EditResult): void;
  onAssetResult?(result: AssetResult): void;
  onWelcome?(welcome: Welcome): void;
  onKeyDown?(event: KeyboardEvent): boolean;
  onCancel?(): void;
}

export interface EditorViewBridge {
  pick(ndcX: number, ndcY: number, volumes?: readonly PickVolume[]): { id: string; point: Vec3 } | null;
  groundPoint(ndcX: number, ndcY: number): Vec3 | null;
  setDebugSelection(box: { center: Vec3; halfExtents: Vec3 } | null): void;
  send(message: ViewToHost): void;
  welcome(): Welcome | null;
  cameraMode(): CameraMode;
  setCamera(mode: CameraMode): void;
  release(): void;
  setInteractionHooks(hooks: EditorInteractionHooks | null): void;
}

export interface WorldViewHandle {
  setCameraMode(mode: CameraMode): void;
  setFreeCam(enabled: boolean): void;
  setQuality(mode: WorldQualityMode): void;
  setInputEnabled(enabled: boolean): void;
  setSpeakerAudioLevel(actorId: string, source: AudioLevelSource | null): void;
  getSpatialAudioState(): SpatialAudioState;
  getEditorBridge(): EditorViewBridge;
  focusControlled(immediately?: boolean): void;
  getState(): WorldViewState;
  dispose(): void;
}

interface ActorView {
  body: VrmBody | null;
  /** Marks a body that cannot be shown. Null while one loads: nothing is drawn until she can be. */
  placeholder: THREE.Object3D | null;
  gazeTarget: THREE.Object3D;
  height: number;
  key: string;
  vrmUrl: string | undefined;
  avatar: string | null;
}

const LOW_TIER_THRESHOLDS = { fullDistance: 3, reducedDistance: 9 };

function isConstrainedViewport(): boolean {
  if (typeof window === 'undefined') return false;
  const narrow = Math.min(window.innerWidth || 1280, window.innerHeight || 720) <= 768;
  const coarse = typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches;
  return narrow || coarse;
}

function yieldMainThread(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * Mounts an embeddable 3D world view into `container` (SPEC §40.3).
 *
 * Contains no development bridge, studio editor, or authoring panels. Respects
 * persona-bound rules (no T/Y time jumps, no quickload) and single-avatar input leases.
 */
export function mountWorldView(container: HTMLElement, link: SimulationLink, options: MountWorldViewOptions = {}): WorldViewHandle {
  const canvas = document.createElement('canvas');
  canvas.style.width = '100%';
  canvas.style.height = '100%';
  canvas.style.display = 'block';
  canvas.style.outline = 'none';
  canvas.tabIndex = 0;
  container.replaceChildren(canvas);

  const stage = new ThreeStage(canvas);
  const library = new VrmLibrary();

  const resize = () => {
    const width = Math.max(1, container.clientWidth || window.innerWidth);
    const height = Math.max(1, container.clientHeight || window.innerHeight);
    stage.resize(width, height);
  };
  const resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => resize()) : null;
  resizeObserver?.observe(container);
  window.addEventListener('resize', resize);
  resize();

  const actors = new Map<string, ActorView>();
  const speakerAudio = new Map<string, AudioLevelSource | null>();
  const bodyLoadMs: Record<string, number> = {};
  const diagnostics = new Set<string>();
  const tierCounts: Record<BodyTier, number> = { full: 0, reduced: 0, distant: 0 };
  let bodyLoadQueue: Promise<void> = Promise.resolve();
  let apartmentCat: ProceduralCat | null = null;
  const catPeople: CatPerson[] = [];
  const frameTimes: number[] = [];
  const updateTimes: number[] = [];
  const renderTimes: number[] = [];
  const cpuTimes: number[] = [];
  const gaze = new THREE.Object3D();
  stage.scene.add(gaze);

  let disposed = false;
  let rafId = 0;
  let welcome: Welcome | null = null;
  let editorHooks: EditorInteractionHooks | null = null;
  let firstPersonBody: VrmBody | null = null;
  const eyeFollower = new EyeFollower();
  let firstFrame = true;
  let artProfile: ArtProfile = DEFAULT_ART_PROFILE;
  let buffer: SnapshotBuffer | null = null;
  let assets = new Map<string, AssetEntry>();
  let idleUrl: string | undefined;

  const rig = new LifeSimRig();
  const followRig = new ThirdPersonRig();
  const zoneRig = new FixedZoneRig();
  let worldView: WorldRenderer | null = null;
  let autoQuality: AutoQuality | null = null;
  let adaptiveState: AdaptiveSnapshot | null = null;
  let worldKey = '';
  let worldGeneration = 0;
  let worldQualityMode: WorldQualityMode = options.quality ?? 'auto';
  let inputEnabled = options.inputEnabled ?? true;
  let freecam = false;
  let personaBound = options.personaBound ?? true;

  let heldKeys: InputKey[] = [];
  let cameraMode: CameraMode = 'follow';
  let controlled: string | null = null;
  let lookYaw = 0;
  let lookPitch = 0;
  let lookDirty = false;
  let lastLookSent = 0;
  let locked = false;
  let turnKeys = 0;
  let session: SessionSnapshot | null = null;
  let renderedVisuals = '';
  let renderedProps = '';
  let cameraBlockers: readonly CameraBlocker[] = [];
  let lastFps = 0;
  let lastViewStats: ViewStats | null = null;
  let lastPrompt = '';
  let lastStateEmit = 0;

  const looksWithPointer = (mode: CameraMode) => !freecam && (mode === 'firstPerson' || mode === 'thirdPerson');

  const command = (body: { type: string; [key: string]: unknown }) => {
    if (!inputEnabled) {
      options.onInputAttempt?.();
      return;
    }
    link.send({ type: 'command', command: body });
  };

  const sendKeys = () => {
    if (!inputEnabled || freecam) {
      link.send({ type: 'input', keys: [] });
      return;
    }
    link.send({ type: 'input', keys: looksWithPointer(cameraMode) && !locked ? [] : heldKeys });
  };

  const currentWorldAttribution = (): string | null => {
    const sources = welcome?.scene.world?.data.sources;
    if (!sources || sources.length === 0) return welcome?.scene.world ? 'Map data © OpenStreetMap contributors (ODbL) · Terrain Tiles' : null;
    const labels = sources.map((s) => (s.attribution ? `${s.attribution}` : s.name));
    return labels.join(' · ');
  };

  const currentState = (): WorldViewState => ({
    tick: buffer?.latest()?.tick ?? 0,
    fps: lastFps,
    sceneId: welcome?.scene.id ?? '',
    cameraMode,
    cameras: welcome?.scene.cameras ?? [],
    controlled,
    freecam,
    inputEnabled,
    personaBound,
    qualityMode: worldQualityMode,
    environment: buffer?.latest()?.environment ?? null,
    prompt: lastPrompt,
    hasWorldMap: Boolean(welcome?.scene.world),
    worldAttribution: currentWorldAttribution(),
    bodiesReady: [...actors.values()].filter((actor) => actor.body).length,
    bodiesExpected: (buffer?.latest()?.actors ?? []).filter((actor) => actor.avatar || actor.vrmUrl).length,
    stats: lastViewStats,
  });

  const emitState = () => {
    if (!disposed) options.onState?.(currentState());
  };

  const setWorld = async (message: Welcome) => {
    const world = message.scene.world;
    const key = world ? JSON.stringify([message.session, message.assetBase, world]) : '';
    if (key === worldKey) return;
    worldKey = key;
    const generation = ++worldGeneration;
    if (worldView) stage.setRoomVisible(worldView.root, true);
    worldView?.dispose();
    worldView = null;
    autoQuality = null;
    adaptiveState = null;
    stage.setPixelRatioScale(1);
    stage.setGroundProbe(null);
    if (!world) {
      stage.setWorldScale(null);
      stage.applyArtProfile(artProfile);
      rig.setLimits(DEFAULT_LIFE_SIM_LIMITS);
      return;
    }
    const { min, max } = world.data.bounds;
    rig.setLimits({ ...DEFAULT_LIFE_SIM_LIMITS, maxDistance: 250, panRadius: Math.hypot(Math.max(-min[0], max[0]), Math.max(-min[1], max[1])) });
    stage.setWorldScale({ near: 0.1, far: (world.settings.viewDistance ?? 1500) + 500, shadowExtent: WORLD_SHADOW_EXTENT });
    try {
      const files = await fetchWorldFiles(message.assetBase, world);
      if (disposed || generation !== worldGeneration) return;
      const grassExclusions: GrassFootprint[] = [];
      for (const box of message.scene.staticBoxes ?? []) {
        if (box.invisible) continue;
        grassExclusions.push({
          kind: 'box',
          minX: box.center[0] - box.halfExtents[0],
          maxX: box.center[0] + box.halfExtents[0],
          minZ: box.center[2] - box.halfExtents[2],
          maxZ: box.center[2] + box.halfExtents[2],
          minY: box.center[1] - box.halfExtents[1],
          maxY: box.center[1] + box.halfExtents[1],
        });
      }
      for (const floor of message.scene.structures?.floors ?? []) {
        const points = floor.points.flat();
        let minX = Infinity, minZ = Infinity, maxX = -Infinity, maxZ = -Infinity;
        for (const [px, pz] of floor.points) {
          if (px < minX) minX = px;
          if (px > maxX) maxX = px;
          if (pz < minZ) minZ = pz;
          if (pz > maxZ) maxZ = pz;
        }
        grassExclusions.push({ kind: 'poly', points, minX, maxX, minZ, maxZ, y: floor.y ?? 0 });
      }
      const effectiveLow = worldQualityMode === 'low' || (worldQualityMode === 'auto' && isConstrainedViewport());
      const quality: WorldQuality = worldQualityMode === 'auto' ? (effectiveLow ? 'low' : 'high') : worldQualityMode;
      const view = new WorldRenderer(stage.renderer, stage.scene, {
        files,
        movingCasters: stage.shadows.moving,
        rooms: stage.rooms,
        setRoomVisible: (object, visible) => stage.setRoomVisible(object, visible),
        quality,
        grassExclusions,
        createWorker: () => new WorldWorker(),
        assetUrl: (id) => {
          const asset = assets.get(id);
          return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
        },
        onError: (line) => {
          diagnostics.add(line);
          options.onError?.(line);
        },
      });
      worldView = view;
      if (worldQualityMode === 'auto') {
        autoQuality = new AutoQuality({ initialStep: effectiveLow ? 0 : 4 });
        adaptiveState = autoQuality.snapshot();
        if (effectiveLow) {
          stage.setLowQuality(true);
          view.setDetailScale(0.7);
        }
      } else if (worldQualityMode === 'low') {
        stage.setLowQuality(true);
        view.setDetailScale(0.65);
      } else {
        stage.setLowQuality(false, artProfile);
      }
      apartmentCat?.setLowQuality(effectiveLow);
      stage.setGroundProbe((origin, direction) => view.groundHit(origin, direction));
      emitState();
    } catch (error) {
      if (generation !== worldGeneration || disposed) return;
      worldKey = '';
      const msg = `world: ${String(error)}`;
      diagnostics.add(msg);
      options.onError?.(msg);
    }
  };

  const clipOptions = () => {
    const url = (id: string) => {
      const asset = assets.get(id);
      return asset ? `${welcome!.assetBase}${asset.uri}` : undefined;
    };
    const loop = (id: string) => {
      const stride = assets.get(id)?.clip?.strideHipHeights;
      return stride ? { url: url(id)!, strideHipHeights: stride } : undefined;
    };
    const walkClip = loop('clip.walk');
    const runClip = loop('clip.run');
    const interactClipUrl = url('clip.interact');
    return { ...(walkClip ? { walkClip } : {}), ...(runClip ? { runClip } : {}), ...(interactClipUrl ? { interactClipUrl } : {}) };
  };

  const outfitUrl = (id: string) => {
    const entry = assets.get(id);
    return entry ? `${welcome!.assetBase}${entry.uri}` : undefined;
  };

  const outfitOf = (actor: string) => {
    const outfit = welcome?.scene.outfits?.[actor];
    const off = welcome?.scene.characters?.[actor]?.outfit?.hide ?? [];
    if (!off.length) return outfit;
    return { ...outfit, hide: [...new Set([...(outfit?.hide ?? []), ...off])] };
  };

  const resolveActorUrl = (actor: ActorSnapshot): { url: string; footOffset?: number; height: number } | null => {
    // Host-supplied VRM URL takes precedence without requiring manifest pre-registration (SPEC §40.7).
    if (actor.vrmUrl) {
      return { url: actor.vrmUrl, height: actor.height ?? 1.55 };
    }
    const asset = actor.avatar ? assets.get(actor.avatar) : undefined;
    if (!asset || !welcome) return null;
    return {
      url: `${welcome.assetBase}${asset.uri}`,
      ...(asset.character?.footOffset !== undefined ? { footOffset: asset.character.footOffset } : {}),
      height: actor.height ?? asset.character?.height ?? 1.5,
    };
  };

  const bodyKey = (actor: ActorSnapshot) => {
    const asset = actor.avatar ? assets.get(actor.avatar) : undefined;
    return JSON.stringify([actor.vrmUrl ?? null, asset?.uri, asset?.sha256, asset?.character, welcome?.scene.outfits?.[actor.id] ?? null, welcome?.scene.characters?.[actor.id] ?? null, idleUrl, clipOptions(), artProfile.id]);
  };

  const removeActorView = (id: string) => {
    const existing = actors.get(id);
    if (!existing) return;
    if (existing.body && existing.body === firstPersonBody) firstPersonBody = null;
    existing.body?.dispose();
    existing.placeholder?.removeFromParent();
    existing.gazeTarget.removeFromParent();
    actors.delete(id);
    delete bodyLoadMs[id];
  };

  const ensureActor = (actor: ActorSnapshot) => {
    if (!welcome) return;
    const existing = actors.get(actor.id);
    if (existing) {
      // Fast O(1) path for the 60fps render loop: skip JSON key rebuild when body refs did not change.
      if (existing.vrmUrl === actor.vrmUrl && existing.avatar === actor.avatar) return;
      const nextKey = bodyKey(actor);
      if (existing.key === nextKey) {
        existing.vrmUrl = actor.vrmUrl;
        existing.avatar = actor.avatar;
        return;
      }
      // Hot body swap (e.g. Studio changed her VRM): replace cleanly.
      removeActorView(actor.id);
    }
    const nextKey = bodyKey(actor);
    const actorGaze = new THREE.Object3D();
    actorGaze.position.copy(gaze.position);
    stage.scene.add(actorGaze);
    const view: ActorView = {
      body: null,
      placeholder: null,
      gazeTarget: actorGaze,
      height: actor.height ?? 1.5,
      key: nextKey,
      vrmUrl: actor.vrmUrl,
      avatar: actor.avatar,
    };
    actors.set(actor.id, view);
    const resolved = resolveActorUrl(actor);
    if (!resolved) {
      view.placeholder = stage.createPlaceholder(actor.id);
      diagnostics.add(`asset: ${actor.id} has no loadable avatar, showing a placeholder`);
      return;
    }
    view.height = resolved.height;
    const started = performance.now();

    // Stagger asynchronous VRM parse + GPU upload one resident at a time with main-thread
    // yields so dynamically arriving residents never stall active views (SPEC §40.7).
    const loadTask = async () => {
      if (disposed || actors.get(actor.id) !== view) return;
      await yieldMainThread();
      if (disposed || actors.get(actor.id) !== view) return;
      const body = await library.load({
        url: resolved.url,
        actorId: actor.id,
        ...(resolved.footOffset !== undefined ? { footOffset: resolved.footOffset } : {}),
        idleClipUrl: idleUrl,
        ...clipOptions(),
        gazeTarget: actorGaze,
        art: artProfile.characters,
        ...outfitOptions(outfitOf(actor.id), outfitUrl, (line) => diagnostics.add(line)),
      });
      if (disposed || actors.get(actor.id) !== view) {
        body.dispose();
        return;
      }
      await yieldMainThread();
      if (!disposed && actors.get(actor.id) === view) await stage.prepare(body.root);
      if (disposed || actors.get(actor.id) !== view) {
        body.dispose();
        return;
      }
      bodyLoadMs[actor.id] = Math.round(performance.now() - started);
      for (const diagnostic of body.capabilities.diagnostics) diagnostics.add(diagnostic);
      const character = welcome?.scene.characters?.[actor.id];
      if (character) dressBody(body.vrm, character);
      const audioSrc = speakerAudio.get(actor.id) ?? null;
      if (audioSrc) body.setAudioLevelSource(audioSrc);
      view.body = body;
      stage.shadows.moving.add(body.root);
      emitState();
    };

    bodyLoadQueue = bodyLoadQueue.then(loadTask).catch((error: unknown) => {
      if (disposed) return;
      if (actors.get(actor.id) === view && !view.body) view.placeholder = stage.createPlaceholder(actor.id);
      const msg = `asset: ${actor.id} failed to load: ${String(error)}`;
      diagnostics.add(msg);
      options.onError?.(msg);
    });
  };

  const mountApartmentCat = (message: Welcome) => {
    apartmentCat?.dispose();
    apartmentCat = null;
    const firstUnit = message.scene.units?.[0];
    if (!firstUnit) return;
    const low = worldQualityMode === 'low' || (worldQualityMode === 'auto' && isConstrainedViewport());
    apartmentCat = new ProceduralCat({
      world: catWorldFromScene(firstUnit, message.scene.models, message.scene.staticBoxes, message.scene.structures),
      camera: stage.camera,
      lowQuality: low,
      // Furniture tops come from the drawn models, which load after this.
      probe: (x, z, top, bottom) => stage.surfaceBelow(x, z, top, bottom),
    });
    stage.shadows.moving.add(apartmentCat.root);
  };

  link.onMessage((message) => {
    if (disposed) return;
    switch (message.type) {
      case 'welcome': {
        const previousActors = new Map(actors);
        actors.clear();
        firstPersonBody = null;
        firstFrame = true;
        renderedVisuals = '';
        renderedProps = '';
        cameraBlockers = message.scene.staticBoxes;
        welcome = message;
        if (message.personaBound !== undefined) personaBound = message.personaBound;
        assets = new Map(message.assets.map((asset) => [asset.id, asset]));
        idleUrl = message.assets.find((asset) => asset.id === 'clip.idle') ? `${message.assetBase}${assets.get('clip.idle')!.uri}` : undefined;
        buffer = new SnapshotBuffer(message.stepMs);
        buffer.push(message.snapshot, performance.now());
        {
          if (message.scene.world) {
            stage.setWorldScale({ near: 0.1, far: (message.scene.world.settings.viewDistance ?? 1500) + 500, shadowExtent: WORLD_SHADOW_EXTENT });
          } else {
            stage.setWorldScale(null);
          }
          const asked = options.profile;
          const chosen = message.artProfiles.find((profile) => profile.id === (asked ?? message.artProfile));
          artProfile = chosen ?? message.artProfiles.find((profile) => profile.id === message.artProfile) ?? DEFAULT_ART_PROFILE;
          stage.applyArtProfile(artProfile);
        }
        for (const actor of message.snapshot.actors) {
          const view = previousActors.get(actor.id);
          if (view?.body && view.key === bodyKey(actor)) {
            actors.set(actor.id, view);
            previousActors.delete(actor.id);
          }
        }
        for (const [id, view] of previousActors) {
          view.body?.dispose();
          view.placeholder?.removeFromParent();
          view.gazeTarget.removeFromParent();
          delete bodyLoadMs[id];
        }
        {
          const reportStructure = (error: string) => {
            diagnostics.add(error);
            options.onError?.(error);
          };
          const urlOfAsset = (id: string) => {
            const asset = message.assets.find((candidate) => candidate.id === id);
            return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
          };
          for (const error of stage.setStaticBoxes(message.scene.staticBoxes, { materials: message.materials, urlOf: urlOfAsset, onLoadError: reportStructure })) reportStructure(error);
          for (const error of stage.setStructures(message.scene.structures, message.materials, urlOfAsset, reportStructure)) reportStructure(error);
          stage.setRooms(message.scene.units ?? [], message.scene.staticBoxes, message.scene.structures);
          stage.setLights(message.scene.lights ?? []);
        }
        mountApartmentCat(message);
        if (worldQualityMode === 'low' || (worldQualityMode === 'auto' && isConstrainedViewport())) {
          stage.setLowQuality(true);
        }
        link.send({ type: 'view.state', freecam });
        void setWorld(message);
        void stage.setModels(message.scene.models, (id) => {
          const asset = message.assets.find((candidate) => candidate.id === id);
          return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
        }, message.snapshot.actors.find(a => a.id === message.snapshot.session?.controlled)?.position).then((errors) => {
          for (const error of errors) {
            diagnostics.add(error);
            options.onError?.(error);
          }
        });
        options.onWelcome?.(message);
        editorHooks?.onWelcome?.(message);
        emitState();
        break;
      }
      case 'snapshot':
        buffer?.push(message.snapshot, performance.now());
        break;
      case 'edit.result':
        editorHooks?.onEditResult?.(message);
        break;
      case 'asset.result':
        editorHooks?.onAssetResult?.(message);
        break;
      case 'error':
        options.onError?.(`${message.code}: ${message.message}`);
        break;
    }
  });

  link.onClose(() => {
    if (!disposed) options.onClose?.();
  });

  const focusControlled = (immediately = false) => {
    const actor = buffer?.latest()?.actors.find((candidate) => candidate.id === controlled);
    if (actor) rig.focus(actor.position[0], actor.position[2], immediately);
  };

  const capturePointer = () => {
    if (!inputEnabled) {
      options.onInputAttempt?.();
      return;
    }
    void Promise.resolve(canvas.requestPointerLock?.()).catch(() => undefined);
  };

  const setCameraMode = (mode: CameraMode) => {
    const wasFreecam = freecam;
    freecam = false;
    if (wasFreecam) link.send({ type: 'view.state', freecam: false });
    command({ type: 'SetCamera', camera: mode });
    if (looksWithPointer(mode)) capturePointer();
    else if (document.pointerLockElement === canvas) document.exitPointerLock();
    emitState();
  };

  const setFreeCam = (enabled: boolean) => {
    freecam = enabled;
    link.send({ type: 'view.state', freecam });
    if (freecam) {
      if (document.pointerLockElement === canvas) document.exitPointerLock();
      focusControlled(true);
    }
    sendKeys();
    emitState();
  };

  const pickVolumes = (): PickVolume[] => {
    const seen = buffer?.latest()?.actors ?? [];
    const bodies = seen
      .filter((actor) => actor.id !== controlled || cameraMode !== 'firstPerson')
      .map((actor) => ({ id: actor.id, position: actor.position, radius: 0.35, height: actors.get(actor.id)?.height ?? 1.5 }));
    const drawn = new Set(welcome?.scene.staticBoxes.map((box) => box.id));
    const flat = (session?.interactables ?? [])
      .filter((item) => !drawn.has(item.id) && !seen.some((actor) => actor.id === item.id))
      .map((item) => ({ id: item.id, position: [item.position[0], 0, item.position[2]] as Vec3, radius: 0.65, height: 0.3 }));
    return [...bodies, ...flat];
  };

  const useVerb = (target: string, verb: string, queue: boolean) => {
    if (!controlled) return;
    if (verb === 'talk' && target !== controlled && actors.has(target)) options.onActorTalk?.(target);
    if (queue) command({ type: 'QueueAction', actor: controlled, action: { kind: 'interact', target, verb } });
    else command({ type: 'Interact', actor: controlled, target, verb });
  };

  const useNearby = (verbIndex = 0) => {
    const usable = session?.available[0];
    const verb = usable?.verbs[verbIndex];
    if (usable && verb) useVerb(usable.target, verb, false);
  };

  const actOnPick = (x: number, y: number, queue: boolean, verbIndex?: number) => {
    const hit = stage.pick(x, y, pickVolumes());
    if (!hit || !controlled) return;
    if (hit.id !== controlled && actors.has(hit.id)) {
      options.onActorSelect?.(hit.id);
    }
    const target = session?.interactables.find((item) => item.id === hit.id);
    if (target && target.id !== controlled && target.verbs.length > 0) {
      const verb = target.verbs[verbIndex ?? 0];
      if (verb) useVerb(target.id, verb, queue);
      return;
    }
    if (queue) command({ type: 'QueueAction', actor: controlled, action: { kind: 'moveTo', x: hit.point[0], z: hit.point[2] } });
  };

  const interact = (verbIndex = 0) => {
    if (cameraMode === 'thirdPerson') return useNearby(verbIndex);
    if (!locked) return;
    actOnPick(0, 0, false, verbIndex);
  };

  const stopKeyboard = watchKeyboard(window as never, (keys) => {
    heldKeys = keys;
    if (keys.length > 0 && !inputEnabled && !freecam) {
      options.onInputAttempt?.();
      return;
    }
    sendKeys();
  });

  let pointerStart: { x: number; y: number; button: number; dragged: boolean } | null = null;
  const onPointerDown = (event: PointerEvent) => {
    canvas.focus();
    if (!inputEnabled && !freecam) {
      options.onInputAttempt?.();
    }
    if (looksWithPointer(cameraMode)) {
      if (!locked) capturePointer();
      else if (event.button === 0) interact();
      return;
    }
    if (cameraMode === 'fixedZone' && !freecam) {
      if (event.button === 0) useNearby();
      return;
    }
    pointerStart = { x: event.clientX, y: event.clientY, button: event.button, dragged: false };
  };

  const onPointerMove = (event: PointerEvent) => {
    if (locked && inputEnabled) {
      const next = applyLookDelta(lookYaw, lookPitch, event.movementX, event.movementY);
      lookYaw = next.yaw;
      lookPitch = next.pitch;
      lookDirty = true;
      return;
    }
    if (!pointerStart) {
      if (editorHooks?.onHover && (cameraMode === 'lifeSim' || freecam)) {
        const rect = canvas.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          const ndcX = ((event.clientX - rect.left) / rect.width) * 2 - 1;
          const ndcY = -((event.clientY - rect.top) / rect.height) * 2 + 1;
          editorHooks.onHover(ndcX, ndcY);
        }
      }
      return;
    }
    if (cameraMode !== 'lifeSim' && !freecam) return;
    if (Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y) > DRAG_THRESHOLD_PX) pointerStart.dragged = true;
    if (pointerStart.dragged) rig.drag(-event.movementX * ORBIT_DRAG_RADIANS, event.movementY * ORBIT_DRAG_RADIANS);
  };

  const onPointerUp = (event: PointerEvent) => {
    const start = pointerStart;
    pointerStart = null;
    if (!start || start.dragged) return;
    if (editorHooks && start.button === 0 && (cameraMode === 'lifeSim' || freecam)) {
      const rect = canvas.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) {
        const ndcX = ((event.clientX - rect.left) / rect.width) * 2 - 1;
        const ndcY = -((event.clientY - rect.top) / rect.height) * 2 + 1;
        if (editorHooks.onClick(ndcX, ndcY)) return;
      }
    }
    if (freecam || cameraMode !== 'lifeSim') return;
    if (!inputEnabled) return;
    if (start.button === 2 && controlled) {
      command({ type: 'CancelAction', actor: controlled });
      return;
    }
    if (start.button !== 0) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const ndcX = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    const ndcY = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    actOnPick(ndcX, ndcY, true);
  };

  const onContextMenu = (event: MouseEvent) => event.preventDefault();
  const onWheel = (event: WheelEvent) => {
    if (cameraMode === 'lifeSim' || freecam) {
      event.preventDefault();
      rig.zoom(event.deltaY > 0 ? 1.1 : 1 / 1.1);
    }
  };
  const onPointerLockChange = () => {
    locked = document.pointerLockElement === canvas;
    sendKeys();
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.repeat) return;
    const target = event.target as HTMLElement | null;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable)) return;
    if (editorHooks) {
      if (event.code === 'Escape') {
        editorHooks.onCancel?.();
        return;
      }
      if (editorHooks.onKeyDown?.(event)) {
        event.preventDefault();
        return;
      }
    }
    switch (event.code) {
      case 'KeyV': {
        const list = welcome?.scene.cameras ?? [];
        const at = list.indexOf(cameraMode);
        const next = at < 0 ? list.at(-1) : list[(at + 1) % list.length];
        if (next && next !== cameraMode) setCameraMode(next);
        break;
      }
      case 'KeyE':
        if (cameraMode === 'fixedZone') useNearby();
        else if (looksWithPointer(cameraMode)) interact();
        else turnKeys = -1;
        break;
      case 'KeyR':
        if (cameraMode === 'fixedZone') useNearby(1);
        else if (looksWithPointer(cameraMode)) interact(1);
        break;
      case 'KeyQ':
        if (cameraMode === 'lifeSim' || freecam) turnKeys = 1;
        break;
      case 'KeyF':
        if (cameraMode === 'lifeSim' || freecam) focusControlled();
        break;
    }
  };
  const onKeyUp = (event: KeyboardEvent) => {
    if (event.code === 'KeyE' || event.code === 'KeyQ') turnKeys = 0;
  };
  const onBlur = () => {
    turnKeys = 0;
    pointerStart = null;
  };

  canvas.addEventListener('pointerdown', onPointerDown);
  window.addEventListener('pointermove', onPointerMove);
  window.addEventListener('pointerup', onPointerUp);
  canvas.addEventListener('contextmenu', onContextMenu);
  canvas.addEventListener('wheel', onWheel, { passive: false });
  document.addEventListener('pointerlockchange', onPointerLockChange);
  window.addEventListener('keydown', onKeyDown);
  window.addEventListener('keyup', onKeyUp);
  window.addEventListener('blur', onBlur);

  const syncSession = (next: SessionSnapshot) => {
    const previousMode = cameraMode;
    const previousControlled = controlled;
    session = next;
    cameraMode = next.camera;
    controlled = next.controlled;
    if (looksWithPointer(next.camera) && !locked && !lookDirty) {
      lookYaw = next.lookYaw;
      lookPitch = next.lookPitch;
    }
    if (previousMode !== next.camera || previousControlled !== next.controlled) {
      if (looksWithPointer(next.camera)) {
        lookYaw = next.lookYaw;
        lookPitch = next.lookPitch;
        lookDirty = false;
      }
      if (next.camera === 'lifeSim' && (previousMode !== 'lifeSim' || previousControlled !== next.controlled)) {
        focusControlled(previousMode === 'follow');
      }
      if (!looksWithPointer(next.camera) && document.pointerLockElement === canvas) document.exitPointerLock();
      sendKeys();
    }
    const visualsKey = JSON.stringify(next.visuals ?? null);
    if (visualsKey !== renderedVisuals) {
      renderedVisuals = visualsKey;
      stage.setGroundPatches(next.visuals?.patches ?? []);
      void stage.setPlayModels(next.visuals?.models ?? [], (id) => {
        const asset = assets.get(id);
        return asset ? `${welcome!.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
      }).then((errors) => {
        for (const error of errors) diagnostics.add(error);
      });
    }
    const propsKey = JSON.stringify(next.props ?? null);
    if (propsKey !== renderedProps) {
      renderedProps = propsKey;
      const opened = next.props?.opened ?? [];
      const placed = next.props?.placed ?? [];
      stage.setPropChanges(opened, placed);
      cameraBlockers = [...(welcome?.scene.staticBoxes ?? []).filter((box) => !opened.includes(box.id)), ...placed];
    }
    emitState();
  };

  let previous = performance.now();
  let lastStats = previous;
  let lastSessionSynced: SessionSnapshot | null = null;
  let frameCounter = 0;
  let cachedFirstPersonPrompt = '';
  const actorPositions: Vec3[] = [];
  const sampledHeadPositions = new Map<string, Vec3>();
  const listenerForward = new THREE.Vector3(0, 0, -1);
  const listenerUp = new THREE.Vector3(0, 1, 0);

  const frame = (now: number) => {
    if (disposed) return;
    const started = performance.now();
    rafId = requestAnimationFrame(frame);
    frameCounter += 1;
    const frameMs = now - previous;
    const dt = Math.min(0.1, frameMs / 1000);
    frameTimes.push(frameMs);
    previous = now;
    if (!welcome || !buffer) return;

    const sampled = buffer.sample(performance.now());
    const latestSession = buffer.latest()?.session ?? null;
    if (latestSession && latestSession !== lastSessionSynced) {
      lastSessionSynced = latestSession;
      syncSession(latestSession);
    }
    const controlledId = controlled;
    const focus = sampled.find((actor) => actor.id === controlledId) ?? sampled[0];
    const focusBody = focus ? actors.get(focus.id)?.body ?? null : null;

    const activeCamera: CameraMode = freecam ? 'lifeSim' : cameraMode;
    const wantedFirstPerson = activeCamera === 'firstPerson' ? focusBody : null;
    if (wantedFirstPerson !== firstPersonBody) {
      firstPersonBody?.setFirstPersonActive(false);
      if (wantedFirstPerson) wantedFirstPerson.enableFirstPerson(FIRST_PERSON_ONLY_LAYER, THIRD_PERSON_ONLY_LAYER);
      wantedFirstPerson?.setFirstPersonActive(true);
      firstPersonBody = wantedFirstPerson;
      eyeFollower.reset();
    }
    stage.setFirstPersonView(activeCamera === 'firstPerson');

    if (autoQuality && worldView) {
      const nextQuality = autoQuality.sample(frameMs);
      if (nextQuality) {
        if (adaptiveState?.tier !== nextQuality.tier) worldView.setQuality(nextQuality.tier);
        adaptiveState = nextQuality;
        stage.setPixelRatioScale(nextQuality.pixelRatioScale);
        worldView.setDetailScale(nextQuality.detailScale);
      }
    }
    const adaptiveCadence = adaptiveState?.shadowCadence ?? 1;
    stage.setShadowCadence(activeCamera === 'lifeSim' ? 2 : adaptiveCadence);
    stage.setCeilingsVisible(activeCamera !== 'lifeSim');

    if (focus) {
      if (looksWithPointer(activeCamera) && inputEnabled && lookDirty && now - lastLookSent >= LOOK_SEND_MS) {
        command({ type: 'Look', yaw: lookYaw, pitch: lookPitch });
        lookDirty = false;
        lastLookSent = now;
      }
      if (activeCamera === 'firstPerson') {
        const measured = focusBody?.eyePosition();
        const height = actors.get(focus.id)?.height ?? 1.5;
        const root = focusBody?.root;
        const eye: Vec3 = measured && root
          ? eyeFollower.update(measured, [root.position.x, root.position.y, root.position.z], root.rotation.y, focus.position, focus.yaw, dt)
          : [focus.position[0], focus.position[1] + height * 0.92, focus.position[2]];
        stage.applyPose(firstPersonPose(eye, lookYaw, lookPitch));
        stage.setCutaway(null, segmentHitsBox);
      } else if (activeCamera === 'lifeSim') {
        const held = new Set(heldKeys);
        rig.pan((held.has('right') ? 1 : 0) - (held.has('left') ? 1 : 0), (held.has('forward') ? 1 : 0) - (held.has('back') ? 1 : 0), dt);
        rig.rotate(turnKeys, dt);
        if (worldView) {
          const ground = worldView.world.standingHeight(rig.pivotX, rig.pivotZ);
          rig.pivotY = Math.abs(ground - rig.pivotY) > 20 ? ground : rig.pivotY + (ground - rig.pivotY) * Math.min(1, dt * 4);
        } else rig.pivotY = 0;
        const pose = rig.update(dt, cameraBlockers);
        stage.applyPose(pose);
        const height = actors.get(focus.id)?.height ?? 1.5;
        stage.setCutaway([focus.position[0], focus.position[1] + height * 0.6, focus.position[2]], segmentHitsBox);
      } else if (activeCamera === 'thirdPerson') {
        const pose = followRig.update(focus.position, actors.get(focus.id)?.height ?? 1.5, lookYaw, lookPitch, dt, cameraBlockers);
        stage.applyPose(worldView ? { ...pose, position: worldView.clampCamera(pose.target, pose.position) } : pose);
        stage.setCutaway(null, segmentHitsBox);
      } else if (activeCamera === 'fixedZone') {
        const zones = welcome.scene.cameraZones;
        const zone = zones.find((candidate) => candidate.id === session?.cameraZone) ?? zones[0];
        const height = actors.get(focus.id)?.height ?? 1.5;
        if (zone) stage.applyPose(zoneRig.update(zone, [focus.position[0], focus.position[1] + height * 0.6, focus.position[2]], dt));
        stage.setCutaway(null, segmentHitsBox);
      } else {
        stage.follow(focus.position, actors.get(focus.id)?.height ?? 1.5, firstFrame ? 0 : dt);
        stage.setCutaway(null, segmentHitsBox);
      }
      firstFrame = false;
    }

    stage.updateRooms();
    gaze.position.copy(stage.camera.position);
    sampledHeadPositions.clear();
    for (let i = 0; i < sampled.length; i++) {
      const a = sampled[i]!;
      const h = actors.get(a.id)?.height ?? 1.6;
      sampledHeadPositions.set(a.id, [a.position[0], a.position[1] + h * 0.85, a.position[2]]);
    }
    if (worldView) {
      actorPositions.length = sampled.length;
      for (let i = 0; i < sampled.length; i++) actorPositions[i] = sampled[i]!.position;
      stage.setRoomVisible(worldView.root, stage.rooms.exteriorVisible);
      worldView.vivid = artProfile.cinematic?.vivid ?? 0;
      const lighting = worldView.update(stage.camera, focus?.position ?? null, actorPositions, buffer.latest()?.environment ?? null, dt);
      stage.setLighting(lighting);
    }

    let nextPrompt = '';
    if (!inputEnabled) {
      nextPrompt = '';
    } else if ((activeCamera === 'fixedZone' || activeCamera === 'thirdPerson') && session) {
      const usable = session.available[0];
      nextPrompt = activeCamera === 'thirdPerson' && !locked ? 'Click to control' : usable ? `E: ${usable.verbs[0]} ${usable.label}${usable.verbs[1] ? `  R: ${usable.verbs[1]}` : ''}` : '';
    } else if (activeCamera === 'firstPerson' && session) {
      if (!locked) {
        cachedFirstPersonPrompt = 'Click to control';
      } else if (frameCounter % 4 === 0) {
        const hit = stage.pick(0, 0, pickVolumes());
        const usable = hit ? session.available.find((item) => item.target === hit.id) : undefined;
        cachedFirstPersonPrompt = usable ? `E: ${usable.verbs[0]} ${usable.label}${usable.verbs[1] ? `  R: ${usable.verbs[1]}` : ''}` : '';
      }
      nextPrompt = cachedFirstPersonPrompt;
    }
    if (nextPrompt !== lastPrompt) {
      lastPrompt = nextPrompt;
      emitState();
    }

    const updateStart = performance.now();
    tierCounts.full = tierCounts.reduced = tierCounts.distant = 0;
    const activeIds = new Set(sampled.map((a) => a.id));
    for (const id of [...actors.keys()]) {
      if (!activeIds.has(id)) removeActorView(id);
    }

    const resolveLookAtTarget = (actor: ActorSnapshot, view: ActorView, lookAt: NonNullable<ActorPresentation['lookAt']>): THREE.Object3D | null => {
      if (lookAt.mode === 'none') return null;
      if (lookAt.mode === 'camera') return gaze;
      if (lookAt.entity) {
        const other = sampled.find((candidate) => candidate.id === lookAt.entity);
        if (other) {
          const otherHeight = actors.get(other.id)?.height ?? 1.5;
          view.gazeTarget.position.set(other.position[0], other.position[1] + otherHeight * 0.88, other.position[2]);
          return view.gazeTarget;
        }
      }
      if (lookAt.anchor && welcome?.scene.units) {
        const unit = (actor.unitId ? welcome.scene.units.find((u) => u.id === actor.unitId) : welcome.scene.units[0]);
        const anchorPos = unit?.anchors[lookAt.anchor];
        if (anchorPos) {
          view.gazeTarget.position.set(anchorPos[0], anchorPos[1] + 1.3, anchorPos[2]);
          return view.gazeTarget;
        }
      }
      if (lookAt.target) {
        view.gazeTarget.position.set(lookAt.target[0], lookAt.target[1], lookAt.target[2]);
        return view.gazeTarget;
      }
      return gaze;
    };

    const lowQualityActive = worldQualityMode === 'low' || adaptiveState?.tier === 'low';
    const tierThresholds = lowQualityActive ? LOW_TIER_THRESHOLDS : DEFAULT_TIER_THRESHOLDS;

    for (const actor of sampled) {
      ensureActor(actor);
      const view = actors.get(actor.id)!;
      const visible = stage.isVisible(actor.position, Math.max(1.2, view.height));
      if (!view.body) {
        if (view.placeholder) {
          view.placeholder.visible = visible;
          view.placeholder.position.set(actor.position[0], actor.position[1], actor.position[2]);
        }
        continue;
      }
      const distance = focus ? Math.hypot(actor.position[0] - focus.position[0], actor.position[2] - focus.position[2]) : 0;
      const tier = selectBodyTier({ controlled: actor.id === controlledId, visible, distance }, tierThresholds);
      tierCounts[tier] += 1;
      view.body.setTier(tier);
      stage.shadows.setMovingVisible(view.body.root, visible);
      if (actor.presentation) {
        view.body.applyPresentation(
          actor.presentation,
          (lookAt) => resolveLookAtTarget(actor, view, lookAt),
          (animSpec) => {
            const targetBody = view.body;
            if (!targetBody) return;
            void library.loadOverlayClip(targetBody, animSpec.url)
              .then((clip) => {
                if (!disposed && view.body === targetBody) {
                  targetBody.playOverlayClip(clip, animSpec.loop, animSpec.fadeIn);
                }
              })
              .catch((err: unknown) => {
                diagnostics.add(`animation: failed to load ${animSpec.url}: ${String(err)}`);
              });
          },
        );
      }
      view.body.update(actor, dt);
    }

    if (apartmentCat) {
      const env = buffer.latest()?.environment;
      const raining = env?.weather === 'rain' || env?.weather === 'storm';
      apartmentCat.setWeather({ hour: env?.time ?? 14, rain: raining ? 0.4 + 0.6 * (env?.intensity ?? 1) : env?.weather === 'overcast' ? 0.2 : 0, snow: env?.snow ?? 0 });
      catPeople.length = sampled.length;
      for (let i = 0; i < sampled.length; i++) {
        const a = sampled[i]!;
        const person = catPeople[i] ??= { id: a.id, position: a.position, speed: 0, controlled: false };
        person.id = a.id;
        person.position = a.position;
        person.speed = a.speed;
        person.controlled = a.id === controlledId;
      }
      apartmentCat.setPeople(catPeople);
      apartmentCat.update(dt);
      stage.shadows.setMovingVisible(apartmentCat.root, stage.isVisible(apartmentCat.root.position.toArray(), 0.65));
    }

    const renderStart = performance.now();
    stage.render();
    updateTimes.push(renderStart - updateStart);
    renderTimes.push(performance.now() - renderStart);
    cpuTimes.push(performance.now() - started);

    if (now - lastStats >= 1000) {
      const sorted = frameTimes.splice(0).sort((a, b) => a - b);
      const at = (fraction: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * fraction))] ?? 0;
      const medianOf = (values: number[]) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0;
      const updateMsP50 = medianOf(updateTimes.splice(0));
      const renderMsP50 = medianOf(renderTimes.splice(0));
      const cpu = cpuTimes.splice(0).sort((a, b) => a - b);
      const cpuAt = (fraction: number) => cpu[Math.min(cpu.length - 1, Math.floor(cpu.length * fraction))] ?? 0;
      const worldMsMax = Object.fromEntries(Object.entries(worldView?.takeTimings() ?? {}).map(([step, ms]) => [step, Number(ms.toFixed(2))]));
      const info = stage.info();
      const heap = (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory?.usedJSHeapSize;
      lastFps = Math.round((sorted.length * 1000) / (now - lastStats));
      const stats: ViewStats = {
        fps: lastFps,
        frameMsP50: Number(at(0.5).toFixed(2)),
        frameMsP95: Number(at(0.95).toFixed(2)),
        frameMsMax: Number((sorted[sorted.length - 1] ?? 0).toFixed(2)),
        longFrames: sorted.filter((ms) => ms >= 50).length,
        cpuMsP50: Number(cpuAt(0.5).toFixed(2)),
        cpuMsP95: Number(cpuAt(0.95).toFixed(2)),
        updateMsP50: Number(updateMsP50.toFixed(2)),
        renderMsP50: Number(renderMsP50.toFixed(2)),
        worldMsMax,
        drawCalls: info.drawCalls,
        triangles: info.triangles,
        textures: info.textures,
        geometries: info.geometries,
        bodiesReady: [...actors.values()].filter((actor) => actor.body).length,
        bodiesExpected: sampled.filter((actor) => actor.avatar).length,
        tiers: { ...tierCounts },
        bodyLoadMs: { ...bodyLoadMs },
        heapMb: heap ? Math.round(heap / 1048576) : null,
        gpu: stage.gpuName(),
        viewport: [canvas.width, canvas.height],
        diagnostics: [...diagnostics],
      };
      lastViewStats = stats;
      (window as unknown as { __yuriosViewStats?: ViewStats }).__yuriosViewStats = stats;
      lastStats = now;
      if (inputEnabled) link.send({ type: 'stats', stats });
      if (now - lastStateEmit >= 1000) {
        lastStateEmit = now;
        emitState();
      }
    }
  };
  rafId = requestAnimationFrame(frame);

  return {
    setCameraMode,
    setFreeCam,
    setQuality(mode: WorldQualityMode) {
      if (mode === worldQualityMode) return;
      worldQualityMode = mode;
      const low = mode === 'low' || (mode === 'auto' && isConstrainedViewport());
      stage.setLowQuality(low, artProfile);
      apartmentCat?.setLowQuality(low);
      autoQuality = mode === 'auto' ? new AutoQuality({ initialStep: low ? 0 : 4 }) : null;
      adaptiveState = autoQuality?.snapshot() ?? null;
      stage.setPixelRatioScale(adaptiveState?.pixelRatioScale ?? 1);
      worldView?.setQuality(mode === 'auto' ? (low ? 'low' : 'high') : mode);
      worldView?.setDetailScale(low ? 0.65 : 1);
      emitState();
    },
    setInputEnabled(enabled: boolean) {
      if (enabled === inputEnabled) return;
      inputEnabled = enabled;
      if (!enabled) {
        heldKeys = [];
        if (document.pointerLockElement === canvas) document.exitPointerLock();
      }
      sendKeys();
      emitState();
    },
    setSpeakerAudioLevel(actorId: string, source: AudioLevelSource | null) {
      if (source) speakerAudio.set(actorId, source);
      else speakerAudio.delete(actorId);
      actors.get(actorId)?.body?.setAudioLevelSource(source);
    },
    getSpatialAudioState(): SpatialAudioState {
      stage.camera.getWorldDirection(listenerForward);
      listenerUp.copy(stage.camera.up).applyQuaternion(stage.camera.quaternion).normalize();
      const actorMap: Record<string, Vec3> = {};
      for (const [id, pos] of sampledHeadPositions) actorMap[id] = [pos[0], pos[1], pos[2]];
      return {
        listener: {
          position: [stage.camera.position.x, stage.camera.position.y, stage.camera.position.z],
          forward: [listenerForward.x, listenerForward.y, listenerForward.z],
          up: [listenerUp.x, listenerUp.y, listenerUp.z],
        },
        actors: actorMap,
      };
    },
    getEditorBridge(): EditorViewBridge {
      return {
        pick(ndcX, ndcY, volumes) {
          return stage.pick(ndcX, ndcY, volumes ?? []);
        },
        groundPoint(ndcX, ndcY) {
          return stage.groundPoint(ndcX, ndcY);
        },
        setDebugSelection(box) {
          stage.setDebugSelection(box);
        },
        send(message) {
          link.send(message);
        },
        welcome() {
          return welcome;
        },
        cameraMode() {
          return cameraMode;
        },
        setCamera(mode) {
          setCameraMode(mode);
        },
        release() {
          if (document.pointerLockElement === canvas) document.exitPointerLock();
        },
        setInteractionHooks(hooks) {
          editorHooks = hooks;
          if (!hooks) stage.setDebugSelection(null);
        },
      };
    },
    focusControlled,
    getState: currentState,
    dispose() {
      if (disposed) return;
      disposed = true;
      cancelAnimationFrame(rafId);
      stopKeyboard();
      resizeObserver?.disconnect();
      window.removeEventListener('resize', resize);
      canvas.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      canvas.removeEventListener('contextmenu', onContextMenu);
      canvas.removeEventListener('wheel', onWheel);
      document.removeEventListener('pointerlockchange', onPointerLockChange);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onBlur);
      if (document.pointerLockElement === canvas) document.exitPointerLock();
      if (worldView) stage.setRoomVisible(worldView.root, true);
      worldView?.dispose();
      apartmentCat?.dispose();
      apartmentCat = null;
      for (const view of actors.values()) {
        view.body?.dispose();
        view.placeholder?.removeFromParent();
        view.gazeTarget.removeFromParent();
      }
      actors.clear();
      speakerAudio.clear();
      stage.dispose();
      link.close();
    },
  };
}
