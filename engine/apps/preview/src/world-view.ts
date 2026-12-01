/// <reference types="vite/client" />
import { watchKeyboard } from '@yuri3d/adapter-browser-input';
import { VrmLibrary, outfitOptions, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { dressBody } from '@yuri3d/adapter-companion';
import { FIRST_PERSON_ONLY_LAYER, THIRD_PERSON_ONLY_LAYER, ThreeStage, type CameraInfo, type PickVolume } from '@yuri3d/adapter-three';
import type { AdaptiveSnapshot, AutoQuality, GrassFootprint, WorldFiles, WorldQuality, WorldQualityMode, WorldRenderer } from '@yuri3d/adapter-three/world';
import { DEFAULT_LIFE_SIM_LIMITS, EyeFollower, FixedZoneRig, LifeSimRig, ThirdPersonRig, applyLookDelta, firstPersonPose, segmentHitsBox, type CameraBlocker } from '@yuri3d/camera';
import { selectBodyTier, type BodyTier } from '@yuri3d/core';
import { SnapshotBuffer, type SimulationLink } from '@yuri3d/runtime/view';
import { DEFAULT_ART_PROFILE } from '@yuri3d/schema';
import type { ActorSnapshot, ArtProfile, AssetEntry, CameraMode, HostToView, InputKey, SessionSnapshot, Vec3, ViewStats, WeatherKind, Welcome, WorldChunk } from '@yuri3d/schema';
import { GameUi } from './game-ui.ts';
import type { Inspector } from './inspector.ts';
import type { AssetLibrary } from './asset-library.ts';
import type { CharacterEditor } from './character-editor.ts';
import type { WorldEditor } from './world-editor.ts';
import { readSave, writeSave } from './saves.ts';
import * as THREE from 'three';

const params = new URLSearchParams(location.search);
const canvas = document.getElementById('scene') as HTMLCanvasElement;
const hud = document.getElementById('hud')!;
const errorBox = document.getElementById('error')!;
const queueBox = document.getElementById('queue')!;
const crosshair = document.getElementById('crosshair')!;
const promptBox = document.getElementById('prompt')!;
const noticeBox = document.getElementById('notice')!;
const dialogueBox = document.getElementById('dialogue')!;
const button = (id: string) => document.getElementById(id) as HTMLButtonElement;
/** A packaged game: it runs its own world, has no authoring tools, and plays one scene. */
const RELEASE = import.meta.env.VITE_YURI3D_RELEASE === '1';
/** Half the height of something tall enough to hide a room behind it, such as a wall. */
const TALL_HALF_HEIGHT = 1;
const QUICK_SLOT = 'quick';
const CAMERA_BUTTONS: Record<string, CameraMode> = { 'camera-life-sim': 'lifeSim', 'camera-first-person': 'firstPerson', 'camera-third-person': 'thirdPerson', 'camera-fixed': 'fixedZone' };
/** How often look direction is sent to the world. Looking is applied locally at once. */
const LOOK_SEND_MS = 33;
const ORBIT_DRAG_RADIANS = 0.005;
const DRAG_THRESHOLD_PX = 5;
/** `?tiers=off` renders every character at full detail, for measuring what the tiers save. */
const tiersEnabled = params.get('tiers') !== 'off';
/** `?shadow=off` and `?outline=off` force those passes off everywhere, to measure each one's cost. */
const forcedDetail = params.has('shadow') || params.has('outline')
  ? { shadow: params.get('shadow') !== 'off', outline: params.get('outline') !== 'off' }
  : null;
/** `?quality=auto|low|medium|high|ultra` for an imported world. Default `auto` starts at `high` and adapts to keep 60 fps. */
const worldQualityMode: WorldQualityMode = (['auto', 'low', 'medium', 'high', 'ultra'] as const).find((value) => value === params.get('quality')) ?? 'auto';
const worldQuality: WorldQuality = worldQualityMode === 'auto' ? 'high' : worldQualityMode;
/** The square around the camera's target that has shadows in a world, in metres from its middle. */
const WORLD_SHADOW_EXTENT = 40;
const WEATHERS: WeatherKind[] = ['clear', 'cloudy', 'overcast', 'fog', 'rain', 'storm', 'snow'];

/** Runs `run` on every item, at most `limit` at a time, and gives the results in order. */
async function inBatches<T, R>(items: readonly T[], limit: number, run: (item: T) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const index = next++;
      results[index] = await run(items[index]!);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return results;
}

/** Chunk files fetched at once when falling back to individual files (static builds). */
const CHUNK_FETCHES = 16;

/** Everything an imported world is drawn from, fetched from the project beside its `world.json`. */
async function fetchWorldFiles(assetBase: string, world: NonNullable<Welcome['scene']['world']>): Promise<WorldFiles> {
  const folder = `${assetBase}${world.base}`;
  const get = async (name: string) => {
    const response = await fetch(`${folder}${name}`);
    if (!response.ok) throw new Error(`Could not load ${world.base}${name}: HTTP ${response.status}`);
    return response;
  };
  const fetchChunks = async (): Promise<WorldChunk[]> => {
    // Prefer the single gzipped chunk bundle endpoint (1 request instead of 1,500+ for large cities).
    const bundled = await fetch(`${folder}chunks.bundle.json`).catch(() => null);
    if (bundled?.ok) return (await bundled.json()) as WorldChunk[];
    return inBatches(world.data.chunks, CHUNK_FETCHES, async (key) => (await get(`chunks/${key}.json`)).json() as Promise<WorldChunk>);
  };
  const [terrain, landcover, chunks] = await Promise.all([
    get(world.data.terrain.file).then(async (response) => new Uint8Array(await response.arrayBuffer())),
    get(world.data.landcover.file).then(async (response) => new Uint8Array(await response.arrayBuffer())),
    fetchChunks(),
  ]);
  return { file: world.data, terrain, landcover, chunks, settings: world.settings };
}

interface ActorView {
  body: VrmBody | null;
  placeholder: THREE.Object3D;
  height: number;
  /** What the body was loaded from. A new world that would load the same keeps the body. */
  key: string;
}

/** Draws a world in 3D. Everything here loads only for a scene that has one. */
export async function runWorldView(link: SimulationLink): Promise<void> {
  const stage = new ThreeStage(canvas);
  const library = new VrmLibrary();
  let inspector: Inspector | null = null;
  let worldEditor: WorldEditor | null = null;
  let characterEditor: CharacterEditor | null = null;
  let assetLibrary: AssetLibrary | null = null;
  /** The pages that cover the world, during which the world neither moves its actor nor draws. */
  const covered = () => !!characterEditor?.open || !!assetLibrary?.open;
  const resize = () => stage.resize(window.innerWidth, window.innerHeight);
  window.addEventListener('resize', resize);
  resize();

  const actors = new Map<string, ActorView>();
  const bodyLoadMs: Record<string, number> = {};
  const diagnostics = new Set<string>();
  const tierCounts: Record<BodyTier, number> = { full: 0, reduced: 0, distant: 0 };
  const frameTimes: number[] = [];
  const updateTimes: number[] = [];
  const renderTimes: number[] = [];
  const cpuTimes: number[] = [];
  const gaze = new THREE.Object3D();
  stage.scene.add(gaze);

  let welcome: Welcome | null = null;
  let firstPersonBody: VrmBody | null = null;
  const eyeFollower = new EyeFollower();
  let firstFrame = true;
  let artProfile: ArtProfile = DEFAULT_ART_PROFILE;
  let buffer: SnapshotBuffer | null = null;
  let assets = new Map<string, AssetEntry>();
  let idleUrl: string | undefined;
  /** The imported world the scene stands on, once its files have loaded. */
  // Declared before the world is set up, which welcome does as soon as the view attaches.
  const rig = new LifeSimRig();
  let worldView: WorldRenderer | null = null;
  let autoQuality: AutoQuality | null = null;
  let adaptiveState: AdaptiveSnapshot | null = null;
  let worldKey = '';
  let worldGeneration = 0;

  /** Draws the scene's world, keeping the one already drawn when a new welcome brings the same. */
  const setWorld = async (message: Welcome) => {
    const world = message.scene.world;
    const key = world ? JSON.stringify([message.assetBase, world.base, world.settings, world.data]) : '';
    if (key === worldKey) return;
    worldKey = key;
    const generation = ++worldGeneration;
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
    // Over a town the view zooms out far enough to see streets, and pans anywhere on the map.
    const { min, max } = world.data.bounds;
    rig.setLimits({ ...DEFAULT_LIFE_SIM_LIMITS, maxDistance: 250, panRadius: Math.hypot(Math.max(-min[0], max[0]), Math.max(-min[1], max[1])) });
    stage.setWorldScale({ near: 0.1, far: (world.settings.viewDistance ?? 1500) + 500, shadowExtent: WORLD_SHADOW_EXTENT });
    const started = performance.now();
    try {
      const [files, { WorldRenderer, AutoQuality }] = await Promise.all([fetchWorldFiles(message.assetBase, world), import('@yuri3d/adapter-three/world')]);
      if (generation !== worldGeneration) return;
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
      const view = new WorldRenderer(stage.renderer, stage.scene, {
        files,
        quality: worldQuality,
        grassExclusions,
        assetUrl: (id) => {
          const asset = assets.get(id);
          return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
        },
        onError: (line) => {
          diagnostics.add(line);
          console.warn(line);
        },
      });
      worldView = view;
      if (worldQualityMode === 'auto') {
        autoQuality = new AutoQuality();
        adaptiveState = autoQuality.snapshot();
      }
      stage.setGroundProbe((origin, direction) => view.groundHit(origin, direction));
      console.info(`world ${world.data.id}: files and renderer ready in ${Math.round(performance.now() - started)} ms`);
    } catch (error) {
      diagnostics.add(`world: ${String(error)}`);
      console.error(error);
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
  /** What an actor wears: its scene outfit, and the pieces its character has off. */
  const outfitOf = (actor: string) => {
    const outfit = welcome?.scene.outfits?.[actor];
    const off = welcome?.scene.characters?.[actor]?.outfit?.hide ?? [];
    if (!off.length) return outfit;
    return { ...outfit, hide: [...new Set([...(outfit?.hide ?? []), ...off])] };
  };
  /** Everything a body is loaded from, so a body is only loaded again when one of them changed. */
  const bodyKey = (actor: ActorSnapshot) => {
    const asset = actor.avatar ? assets.get(actor.avatar) : undefined;
    return JSON.stringify([asset?.uri, asset?.sha256, asset?.character, welcome?.scene.outfits?.[actor.id] ?? null, welcome?.scene.characters?.[actor.id] ?? null, idleUrl, clipOptions(), artProfile.id]);
  };

  const ensureActor = (actor: ActorSnapshot) => {
    if (actors.has(actor.id) || !welcome) return;
    const view: ActorView = { body: null, placeholder: stage.createPlaceholder(actor.id), height: 1.5, key: bodyKey(actor) };
    actors.set(actor.id, view);
    const asset = actor.avatar ? assets.get(actor.avatar) : undefined;
    if (!asset) {
      diagnostics.add(`asset: ${actor.id} has no loadable avatar, showing a placeholder`);
      return;
    }
    view.height = asset.character?.height ?? view.height;
    const started = performance.now();
    library.load({
      url: `${welcome.assetBase}${asset.uri}`,
      actorId: actor.id,
      footOffset: asset.character?.footOffset,
      idleClipUrl: idleUrl,
      ...clipOptions(),
      gazeTarget: gaze,
      art: artProfile.characters,
      ...outfitOptions(outfitOf(actor.id), outfitUrl, (line) => diagnostics.add(line)),
    }).then(async (body) => {
      // Its placeholder stays until the body can be drawn without a pause.
      if (actors.get(actor.id) === view) await stage.prepare(body.root);
      if (actors.get(actor.id) !== view) {
        body.dispose(); // the world was replaced while this body loaded
        return;
      }
      bodyLoadMs[actor.id] = Math.round(performance.now() - started);
      for (const diagnostic of body.capabilities.diagnostics) diagnostics.add(diagnostic);
      if (forcedDetail) body.overrideDetail(forcedDetail);
      // A character of the project brings its own skin look and spring settings.
      const character = welcome?.scene.characters?.[actor.id];
      if (character) dressBody(body.vrm, character);
      view.body = body;
      view.placeholder.removeFromParent();
      stage.scene.add(body.root);
    }).catch((error: unknown) => {
      diagnostics.add(`asset: ${actor.id} failed to load: ${String(error)}`);
      console.error(error);
    });
  };

  /** While set, a click on the ground goes here instead of walking there. */
  let placingHandler: ((x: number, z: number) => void) | null = null;
  // Before the first listener, because a world in this page delivers its welcome as soon as one exists.
  let renderedVisuals = '';
  let renderedProps = '';
  let cameraBlockers: readonly CameraBlocker[] = [];
  const gameUi = new GameUi({
    command: (body) => link.send({ type: 'command', command: body }),
    actor: () => controlled,
    notify: (text) => notify(text),
    release: () => {
      if (document.pointerLockElement) document.exitPointerLock();
    },
    pickWorld: (handler) => { placingHandler = handler; },
  });

  link.onMessage((message) => {
    switch (message.type) {
      case 'edit.result':
        inspector?.receiveEdit(message);
        worldEditor?.receiveEdit(message);
        characterEditor?.receiveEdit(message);
        assetLibrary?.receiveEdit(message);
        break;
      case 'asset.result':
        worldEditor?.receiveAsset(message);
        assetLibrary?.receiveAsset(message);
        break;
      case 'welcome':
        // A world can be replaced while this page is open, so nothing from the old one may survive,
        // except bodies that would load exactly as they are: every saved edit replaces the world.
        const previousActors = new Map(actors);
        actors.clear();
        firstPersonBody = null;
        firstFrame = true;
        renderedVisuals = '';
        renderedProps = '';
        cameraBlockers = message.scene.staticBoxes;
        gameUi.reset();
        welcome = message;
        assets = new Map(message.assets.map((asset) => [asset.id, asset]));
        idleUrl = message.assets.find((asset) => asset.id === 'clip.idle') ? `${message.assetBase}${assets.get('clip.idle')!.uri}` : undefined;
        buffer = new SnapshotBuffer(message.stepMs);
        buffer.push(message.snapshot, performance.now());
        {
          // `?profile=` previews another look. It changes this view only, never the world.
          const asked = params.get('profile');
          const chosen = message.artProfiles.find((profile) => profile.id === (asked ?? message.artProfile));
          if (asked && !chosen) diagnostics.add(`art: no profile named ${asked}, using ${message.artProfile}`);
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
          view.placeholder.removeFromParent();
          delete bodyLoadMs[id];
        }
        {
          const reportStructure = (error: string) => {
            diagnostics.add(error);
            console.error(error);
          };
          const urlOfAsset = (id: string) => {
            const asset = message.assets.find((candidate) => candidate.id === id);
            return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
          };
          for (const error of stage.setStaticBoxes(message.scene.staticBoxes, { materials: message.materials, urlOf: urlOfAsset, onLoadError: reportStructure })) reportStructure(error);
          for (const error of stage.setStructures(message.scene.structures, message.materials, urlOfAsset, reportStructure)) reportStructure(error);
          stage.setLights(message.scene.lights ?? []);
        }
        for (const id of ['camera-life-sim', 'camera-first-person', 'camera-third-person', 'camera-fixed']) button(id).hidden = !message.scene.cameras.includes(CAMERA_BUTTONS[id]!);
        void setWorld(message);
        inspector?.worldChanged();
        worldEditor?.worldChanged();
        characterEditor?.worldChanged();
        assetLibrary?.worldChanged();
        void stage.setModels(message.scene.models, (id) => {
          const asset = message.assets.find((candidate) => candidate.id === id);
          // The hash in the URL stops a reload from reusing an older copy of a changed file.
          return asset ? `${message.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
        }).then((errors) => {
          for (const error of errors) {
            diagnostics.add(error);
            console.error(error);
          }
        });
        break;
      case 'snapshot':
        buffer?.push(message.snapshot, performance.now());
        break;
      case 'inspect.result':
        inspector?.receive(message.id, message.inspection);
        break;
      case 'capture.request': {
        const camera = stage.cameraInfo();
        const tick = buffer?.latest()?.tick ?? 0;
        try {
          const png = stage.capturePng();
          link.send({ type: 'capture.result', id: message.id, pngBase64: png.base64, tick, viewport: [png.width, png.height], camera });
        } catch (error) {
          link.send({ type: 'capture.result', id: message.id, error: String(error), tick, viewport: [0, 0], camera });
        }
        break;
      }
      case 'error':
        console.warn('Host reported', message.code, message.message);
        break;
    }
  });

  /** For tests that drive the real pointer: where a world point appears, in page pixels. */
  (window as unknown as { __yuri3dScreenOf: (point: Vec3) => [number, number] }).__yuri3dScreenOf = (point) => {
    const projected = new THREE.Vector3(point[0], point[1], point[2]).project(stage.camera);
    return [((projected.x + 1) / 2) * window.innerWidth, ((1 - projected.y) / 2) * window.innerHeight];
  };

  /** For tests: where the camera is on this frame, without taking a capture. */
  (window as unknown as { __yuri3dCamera: () => CameraInfo }).__yuri3dCamera = () => stage.cameraInfo();
  (window as unknown as { __yuri3dArtProfile: () => string }).__yuri3dArtProfile = () => artProfile.id;
  (window as unknown as { __yuri3dModelCount: () => number }).__yuri3dModelCount = () => stage.modelCount();
  (window as unknown as { __yuri3dOverlays: () => string[] }).__yuri3dOverlays = () => stage.debugLayerNames();
  (window as unknown as { __yuri3dPlayModels: () => number }).__yuri3dPlayModels = () => stage.playModelCount();
  (window as unknown as { __yuri3dPropState: () => { placed: number; hidden: string[] } }).__yuri3dPropState = () => stage.propState();

  link.onClose(() => {
    errorBox.textContent = 'Disconnected from the world. It keeps running; reload this page to view it again.';
  });

  // --- Control state. The world owns the mode and selection; this view owns only how it looks there.
  const followRig = new ThirdPersonRig();
  const zoneRig = new FixedZoneRig();
  (window as unknown as { __yuri3dZoneChanges: () => number }).__yuri3dZoneChanges = () => zoneRig.changes;
  /** The pointer turns the view in these. */
  const looksWithPointer = (mode: CameraMode) => mode === 'firstPerson' || mode === 'thirdPerson';
  let heldKeys: InputKey[] = [];
  let cameraMode: CameraMode = 'follow';
  let controlled: string | null = null;
  let lookYaw = 0;
  let lookPitch = 0;
  let lookDirty = false;
  let lastLookSent = 0;
  let locked = false;
  let turnKeys = 0;
  let requestCounter = 0;
  const pendingSaves = new Map<string, string>();
  let session: SessionSnapshot | null = null;
  let renderedDialogue = '';

  const command = (body: { type: string; [key: string]: unknown }) => link.send({ type: 'command', command: body });
  const notify = (text: string) => {
    noticeBox.textContent = text;
    setTimeout(() => {
      if (noticeBox.textContent === text) noticeBox.textContent = '';
    }, 2500);
  };

  // Keys drive the actor only while the player actually has control of it.
  const sendKeys = () => link.send({ type: 'input', keys: (looksWithPointer(cameraMode) && !locked) || covered() ? [] : heldKeys });
  const stopKeyboard = watchKeyboard(window as never, (keys) => {
    heldKeys = keys;
    sendKeys();
  });

  /** The browser may refuse without a recent gesture. The prompt then asks for a click. */
  const capturePointer = () => {
    void Promise.resolve(canvas.requestPointerLock()).catch(() => undefined);
  };

  const setCamera = (mode: CameraMode) => {
    command({ type: 'SetCamera', camera: mode });
    if (looksWithPointer(mode)) capturePointer();
    else if (document.pointerLockElement) document.exitPointerLock();
  };

  const nextCamera = () => {
    const list = welcome?.scene.cameras ?? [];
    const at = list.indexOf(cameraMode);
    const next = at < 0 ? list.at(-1) : list[(at + 1) % list.length];
    if (next && next !== cameraMode) setCamera(next);
  };

  const selectNextActor = () => {
    const ids = buffer?.latest()?.actors.map((actor) => actor.id) ?? [];
    if (ids.length === 0) return;
    command({ type: 'SelectActor', actor: ids[(ids.indexOf(controlled ?? '') + 1) % ids.length]! });
  };

  const focusOnControlled = (immediately = false) => {
    const actor = buffer?.latest()?.actors.find((candidate) => candidate.id === controlled);
    if (actor) rig.focus(actor.position[0], actor.position[2], immediately);
  };

  const save = () => {
    const id = `save-${++requestCounter}`;
    pendingSaves.set(id, QUICK_SLOT);
    link.send({ type: 'save.request', id });
  };

  const load = async () => {
    try {
      const stored = await readSave(QUICK_SLOT);
      if (!stored) {
        notify('No saved game yet');
        return;
      }
      link.send({ type: 'load.request', id: `load-${++requestCounter}`, save: stored });
    } catch (error) {
      notify(`Could not read the save: ${String(error)}`);
    }
  };

  // Actors are picked by a box around the capsule, because a VRM's own triangles are too costly to test.
  const pickVolumes = (): PickVolume[] => {
    const seen = buffer?.latest()?.actors ?? [];
    const bodies = seen
      .filter((actor) => actor.id !== controlled || cameraMode !== 'firstPerson')
      .map((actor) => ({ id: actor.id, position: actor.position, radius: 0.35, height: actors.get(actor.id)?.height ?? 1.5 }));
    // Soil has nothing solid to click on, so it gets a low box of its own.
    const drawn = new Set(welcome?.scene.staticBoxes.map((box) => box.id));
    const flat = (session?.interactables ?? [])
      .filter((item) => !drawn.has(item.id) && !seen.some((actor) => actor.id === item.id))
      .map((item) => ({ id: item.id, position: [item.position[0], 0, item.position[2]] as Vec3, radius: 0.65, height: 0.3 }));
    return [...bodies, ...flat];
  };

  const interactableAt = (id: string) => session?.interactables.find((item) => item.id === id);

  const useVerb = (target: string, verb: string, queue: boolean) => {
    if (!controlled) return;
    if (queue) command({ type: 'QueueAction', actor: controlled, action: { kind: 'interact', target, verb } });
    else command({ type: 'Interact', actor: controlled, target, verb });
  };

  /** `verbIndex` picks directly, with no menu, for first person where the pointer is captured. */
  const actOnPick = (x: number, y: number, queue: boolean, verbIndex?: number, menuAt?: { x: number; y: number }) => {
    const hit = stage.pick(x, y, pickVolumes());
    if (!hit || !controlled) return;
    const target = interactableAt(hit.id);
    if (target && target.id !== controlled && target.verbs.length > 0) {
      if (verbIndex === undefined && menuAt && target.verbs.length > 1) {
        gameUi.openVerbMenu(menuAt.x, menuAt.y, target.verbs, (verb) => useVerb(target.id, verb, queue));
        return;
      }
      const verb = target.verbs[verbIndex ?? 0];
      if (verb) useVerb(target.id, verb, queue);
      return;
    }
    if (buffer?.latest()?.actors.some((actor) => actor.id === hit.id)) {
      if (hit.id !== controlled) command({ type: 'SelectActor', actor: hit.id });
      return;
    }
    if (queue) command({ type: 'QueueAction', actor: controlled, action: { kind: 'moveTo', x: hit.point[0], z: hit.point[2] } });
  };

  // --- Pointer. The canvas only receives what the interface above it did not take.
  let pointerStart: { x: number; y: number; button: number; dragged: boolean } | null = null;
  canvas.addEventListener('pointerdown', (event) => {
    canvas.focus();
    if (looksWithPointer(cameraMode)) {
      if (!locked) capturePointer();
      else if (event.button === 0) interact();
      return;
    }
    if (cameraMode === 'fixedZone') {
      if (event.button === 0) useNearby();
      return;
    }
    pointerStart = { x: event.clientX, y: event.clientY, button: event.button, dragged: false };
  });
  window.addEventListener('pointermove', (event) => {
    if (locked) {
      const next = applyLookDelta(lookYaw, lookPitch, event.movementX, event.movementY);
      lookYaw = next.yaw;
      lookPitch = next.pitch;
      lookDirty = true;
      return;
    }
    if (cameraMode === 'lifeSim' && worldEditor?.open && !pointerStart?.dragged && event.target === canvas) {
      worldEditor.hover((event.clientX / window.innerWidth) * 2 - 1, -(event.clientY / window.innerHeight) * 2 + 1);
    }
    if (!pointerStart || cameraMode !== 'lifeSim') return;
    if (Math.hypot(event.clientX - pointerStart.x, event.clientY - pointerStart.y) > DRAG_THRESHOLD_PX) pointerStart.dragged = true;
    if (pointerStart.dragged) rig.drag(-event.movementX * ORBIT_DRAG_RADIANS, event.movementY * ORBIT_DRAG_RADIANS);
  });
  window.addEventListener('pointerup', (event) => {
    const start = pointerStart;
    pointerStart = null;
    if (!start || start.dragged || cameraMode !== 'lifeSim') return;
    if (start.button === 2 && controlled) {
      command({ type: 'CancelAction', actor: controlled });
      return;
    }
    if (start.button !== 0) return;
    gameUi.closeVerbMenu();
    // While building, a click builds rather than walks.
    if (worldEditor?.open && worldEditor.click((event.clientX / window.innerWidth) * 2 - 1, -(event.clientY / window.innerHeight) * 2 + 1)) return;
    if (placingHandler) {
      // The floor itself, because clicking on something already there means right there, not next to it.
      const ground = stage.groundPoint((event.clientX / window.innerWidth) * 2 - 1, -(event.clientY / window.innerHeight) * 2 + 1);
      if (ground) placingHandler(ground[0], ground[2]);
      return;
    }
    actOnPick((event.clientX / window.innerWidth) * 2 - 1, -(event.clientY / window.innerHeight) * 2 + 1, true, undefined, { x: event.clientX, y: event.clientY });
  });
  canvas.addEventListener('contextmenu', (event) => event.preventDefault());
  canvas.addEventListener('wheel', (event) => {
    event.preventDefault();
    if (cameraMode === 'lifeSim') rig.zoom(event.deltaY > 0 ? 1.1 : 1 / 1.1);
  }, { passive: false });

  /** Uses whatever is at the center of the screen, under the same rules as a life-sim click. */
  const interact = (verbIndex = 0) => {
    if (cameraMode === 'thirdPerson') return useNearby(verbIndex);
    if (!locked) return;
    actOnPick(0, 0, false, verbIndex);
  };

  /** With no crosshair to aim, use the first thing in reach. The rules are the same as any other way. */
  const useNearby = (verbIndex = 0) => {
    const usable = session?.available[0];
    const verb = usable?.verbs[verbIndex];
    if (usable && verb) useVerb(usable.target, verb, false);
  };

  document.addEventListener('pointerlockchange', () => {
    locked = document.pointerLockElement === canvas;
    sendKeys();
  });

  // Dynamic, so a packaged game leaves the authoring tools out of its bundle altogether. Its page
  // has no buttons or panels for them either.
  if (!RELEASE) {
    const release = () => {
      if (document.pointerLockElement) document.exitPointerLock();
    };
    inspector = new (await import('./inspector.ts')).Inspector({
      stage,
      send: (message) => link.send(message),
      welcome: () => welcome,
      profile: () => artProfile,
      cameraMode: () => cameraMode,
      actors: () => buffer?.latest()?.actors ?? [],
      diagnostics: () => [...diagnostics],
      release,
    });
    worldEditor = new (await import('./world-editor.ts')).WorldEditor({
      stage,
      send: (message) => link.send(message),
      welcome: () => welcome,
      cameraMode: () => cameraMode,
      setCamera: (mode) => setCamera(mode),
      release,
    });
    characterEditor = new (await import('./character-editor.ts')).CharacterEditor({
      send: (message) => link.send(message),
      welcome: () => welcome,
      profile: () => artProfile,
      release,
    });
    button('inspect').addEventListener('click', () => inspector?.toggle());
    button('build').addEventListener('click', () => worldEditor?.toggle());
    assetLibrary = new (await import('./asset-library.ts')).AssetLibrary({
      send: (message) => link.send(message),
      welcome: () => welcome,
      profile: () => artProfile,
      release,
      furnish: (asset) => {
        assetLibrary?.toggle();
        if (!worldEditor?.open) worldEditor?.toggle();
        worldEditor?.furnishWith(asset);
      },
    });
    button('characters').addEventListener('click', () => {
      if (assetLibrary?.open) assetLibrary.toggle();
      characterEditor?.toggle();
    });
    button('assets').addEventListener('click', () => {
      if (characterEditor?.open) characterEditor.toggle();
      assetLibrary?.toggle();
    });
    button('studio').addEventListener('click', openStudio);
  }

  /** The character studio is its own page: one character on a stage, with everything about it to edit. */
  function openStudio(): void {
    const query = new URLSearchParams(location.search);
    const character = controlled ? welcome?.scene.characters?.[controlled]?.id : undefined;
    const studio = new URLSearchParams({ ...(query.get('token') ? { token: query.get('token')! } : {}), ...(character ? { character } : {}) });
    window.open(`studio.html?${studio}`, 'yuri3d-studio');
  }

  window.addEventListener('keydown', (event) => {
    if (event.repeat) return;
    if (characterEditor?.open) {
      if (characterEditor.key(event)) event.preventDefault();
      return;
    }
    if (assetLibrary?.open) {
      if (assetLibrary.key(event)) event.preventDefault();
      return;
    }
    if (worldEditor?.open && worldEditor.key(event)) {
      event.preventDefault();
      return;
    }
    switch (event.code) {
      case 'F2': event.preventDefault(); inspector?.toggle(); break;
      case 'F3': event.preventDefault(); worldEditor?.toggle(); break;
      case 'F4': event.preventDefault(); characterEditor?.toggle(); break;
      case 'F6': event.preventDefault(); assetLibrary?.toggle(); break;
      case 'F7': if (!RELEASE) { event.preventDefault(); openStudio(); } break;
      case 'Escape': worldEditor?.cancel(); break;
      case 'KeyV': nextCamera(); break;
      case 'KeyE':
        if (cameraMode === 'fixedZone') useNearby();
        else if (looksWithPointer(cameraMode)) interact();
        else turnKeys = -1;
        break;
      case 'KeyR':
        if (cameraMode === 'fixedZone') useNearby(1);
        else if (looksWithPointer(cameraMode)) interact(1);
        break;
      case 'Space': event.preventDefault(); gameUi.activityAct(); break;
      case 'KeyQ': if (cameraMode === 'lifeSim') turnKeys = 1; break;
      case 'KeyF': if (cameraMode === 'lifeSim') focusOnControlled(); break;
      // Time and weather, for a scene with an environment: T moves the clock on an hour, Y changes the weather.
      case 'KeyT': {
        const environment = buffer?.latest()?.environment;
        if (environment) command({ type: 'SetTime', time: (environment.time + 1) % 24 });
        break;
      }
      case 'KeyY': {
        const environment = buffer?.latest()?.environment;
        if (environment) command({ type: 'SetWeather', weather: WEATHERS[(WEATHERS.indexOf(environment.weather) + 1) % WEATHERS.length]! });
        break;
      }
      case 'Tab': event.preventDefault(); selectNextActor(); break;
      case 'F5': event.preventDefault(); save(); break;
      case 'F9': event.preventDefault(); void load(); break;
      default: {
        const digit = /^Digit([1-9])$/.exec(event.code);
        if (digit) gameUi.selectSlot(Number(digit[1]) - 1);
      }
    }
  });
  window.addEventListener('keyup', (event) => {
    if (event.code === 'KeyE' || event.code === 'KeyQ') turnKeys = 0;
  });
  window.addEventListener('blur', () => {
    turnKeys = 0;
    pointerStart = null;
  });

  button('camera-life-sim').addEventListener('click', () => setCamera('lifeSim'));
  button('camera-first-person').addEventListener('click', () => setCamera('firstPerson'));
  button('camera-third-person').addEventListener('click', () => setCamera('thirdPerson'));
  button('camera-fixed').addEventListener('click', () => setCamera('fixedZone'));
  button('next-actor').addEventListener('click', selectNextActor);
  button('focus').addEventListener('click', () => focusOnControlled());
  button('save').addEventListener('click', save);
  button('load').addEventListener('click', () => void load());

  const syncSession = (next: SessionSnapshot) => {
    const previousMode = cameraMode;
    const previousControlled = controlled;
    session = next;
    cameraMode = next.camera;
    controlled = next.controlled;
    // An agent looks through the world. A held pointer is the source of truth only while captured.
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
        // A world that just loaded or switched has nothing to ease from.
        focusOnControlled(previousMode === 'follow');
      }
      if (!looksWithPointer(next.camera) && document.pointerLockElement) document.exitPointerLock();
      sendKeys();
    }

    for (const [id, mode] of Object.entries(CAMERA_BUTTONS)) button(id).setAttribute('aria-pressed', String(next.camera === mode));
    crosshair.hidden = next.camera !== 'firstPerson';
    queueBox.textContent = next.queue.length === 0 ? '' : ['Queue', ...next.queue.map((item, index) => `${index + 1}. ${item.kind === 'interact' ? item.target : `walk to ${item.x.toFixed(1)}, ${item.z.toFixed(1)}`}${item.walking ? ' …' : ''}`)].join('\n');

    gameUi.update(next);
    const visualsKey = JSON.stringify(next.visuals ?? null);
    if (visualsKey !== renderedVisuals) {
      renderedVisuals = visualsKey;
      stage.setGroundPatches(next.visuals?.patches ?? []);
      void stage.setPlayModels(next.visuals?.models ?? [], (id) => {
        const asset = assets.get(id);
        return asset ? `${welcome!.assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}` : undefined;
      }).then((errors) => {
        for (const error of errors) {
          diagnostics.add(error);
          console.error(error);
        }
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

    const dialogueKey = JSON.stringify(next.conversation);
    if (dialogueKey !== renderedDialogue) {
      renderedDialogue = dialogueKey;
      dialogueBox.hidden = !next.conversation;
      dialogueBox.replaceChildren();
      if (next.conversation) {
        const actorId = next.controlled;
        const name = document.createElement('strong');
        name.textContent = next.interactables.find((item) => item.id === next.conversation!.partner)?.label ?? next.conversation.partner;
        const line = document.createElement('div');
        line.textContent = next.conversation.text;
        dialogueBox.append(name, line);
        next.conversation.choices.forEach((label, choice) => {
          const option = document.createElement('button');
          option.type = 'button';
          option.textContent = `${choice + 1}. ${label}`;
          option.addEventListener('click', () => command({ type: 'ChooseDialogue', actor: actorId, choice }));
          dialogueBox.append(option);
        });
        // Choosing needs a free pointer.
        if (document.pointerLockElement) document.exitPointerLock();
      }
    }
  };

  link.onMessage((message) => {
    if (message.type === 'save.result') {
      const slot = pendingSaves.get(message.id);
      pendingSaves.delete(message.id);
      if (!slot || !message.save) {
        notify(`Save failed: ${message.error ?? 'no data returned'}`);
        return;
      }
      writeSave(slot, message.save).then(
        () => notify('Saved'),
        (error: unknown) => notify(`Save failed: ${String(error)}`),
      );
    } else if (message.type === 'load.result') {
      gameUi.reset();
      notify(message.error ? `Could not load: ${message.error}` : 'Loaded');
    }
  });
  window.addEventListener('pagehide', () => {
    stopKeyboard();
    link.close();
  });

  let previous = performance.now();
  let lastStats = previous;
  let lastSessionSynced: SessionSnapshot | null = null;
  let frameCounter = 0;
  let cachedFirstPersonPrompt = '';
  const actorPositions: Vec3[] = [];

  const frame = (now: number) => {
    const started = performance.now();
    requestAnimationFrame(frame);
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

    // Only the body the camera is looking out of hides its head.
    const wantedFirstPerson = cameraMode === 'firstPerson' ? focusBody : null;
    if (wantedFirstPerson !== firstPersonBody) {
      firstPersonBody?.setFirstPersonActive(false);
      if (wantedFirstPerson && !wantedFirstPerson.enableFirstPerson(FIRST_PERSON_ONLY_LAYER, THIRD_PERSON_ONLY_LAYER)) {
        diagnostics.add(`firstPerson: ${focus!.id} has no first-person data, so its head may show`);
      }
      wantedFirstPerson?.setFirstPersonActive(true);
      firstPersonBody = wantedFirstPerson;
      eyeFollower.reset();
    }
    stage.setFirstPersonView(cameraMode === 'firstPerson');
    // Adaptive quality can relax shadow cadence and pixel ratio if frames drop below 60 fps.
    if (autoQuality && worldView && !covered()) {
      const nextQuality = autoQuality.sample(frameMs);
      if (nextQuality) {
        adaptiveState = nextQuality;
        stage.setPixelRatioScale(nextQuality.pixelRatioScale);
        worldView.setDetailScale(nextQuality.detailScale);
      }
    }
    const adaptiveCadence = adaptiveState?.shadowCadence ?? 1;
    // Close cameras show a one-frame-old shadow as shaking, so only the far life-sim camera (or adaptive fallback) saves the pass.
    stage.setShadowCadence(cameraMode === 'lifeSim' ? 2 : adaptiveCadence);
    stage.setCeilingsVisible(cameraMode !== 'lifeSim');

    if (focus) {
      if (looksWithPointer(cameraMode) && lookDirty && now - lastLookSent >= LOOK_SEND_MS) {
        command({ type: 'Look', yaw: lookYaw, pitch: lookPitch });
        lookDirty = false;
        lastLookSent = now;
      }
      if (cameraMode === 'firstPerson') {
        const measured = focusBody?.eyePosition();
        const height = actors.get(focus.id)?.height ?? 1.5;
        // The eye is measured where the body was drawn last frame, and the body moves to this frame's
        // position only further down. It is put on this frame's feet, so after a long frame the camera
        // is not left behind the body, looking at its back, and the walk's sway is eased out of it.
        const root = focusBody?.root;
        const eye: Vec3 = measured && root
          ? eyeFollower.update(measured, [root.position.x, root.position.y, root.position.z], root.rotation.y, focus.position, focus.yaw, dt)
          : [focus.position[0], focus.position[1] + height * 0.92, focus.position[2]];
        stage.applyPose(firstPersonPose(eye, lookYaw, lookPitch));
        stage.setCutaway(null, segmentHitsBox);
      } else if (cameraMode === 'lifeSim') {
        const held = new Set(heldKeys);
        rig.pan((held.has('right') ? 1 : 0) - (held.has('left') ? 1 : 0), (held.has('forward') ? 1 : 0) - (held.has('back') ? 1 : 0), dt);
        rig.rotate(turnKeys, dt);
        // On a world the ground is hundreds of metres up and rises and falls, so the pivot follows it.
        if (worldView) {
          const ground = worldView.world.standingHeight(rig.pivotX, rig.pivotZ);
          rig.pivotY = Math.abs(ground - rig.pivotY) > 20 ? ground : rig.pivotY + (ground - rig.pivotY) * Math.min(1, dt * 4);
        } else rig.pivotY = 0;
        const pose = rig.update(dt, cameraBlockers);
        stage.applyPose(pose);
        const height = actors.get(focus.id)?.height ?? 1.5;
        if (worldEditor?.open) {
          // While building, every wall between the camera and what is being looked at fades, seen from above,
          // because one the line passes over still hides the floor just behind it. Furniture stays, unless it is in the way.
          stage.setCutaway(pose.target, (from, to, center, halfExtents) => (halfExtents[1] >= TALL_HALF_HEIGHT
            ? segmentHitsBox([from[0], center[1], from[2]], [to[0], center[1], to[2]], center, halfExtents)
            : segmentHitsBox(from, to, center, halfExtents)));
        } else {
          stage.setCutaway([focus.position[0], focus.position[1] + height * 0.6, focus.position[2]], segmentHitsBox);
        }
      } else if (cameraMode === 'thirdPerson') {
        const pose = followRig.update(focus.position, actors.get(focus.id)?.height ?? 1.5, lookYaw, lookPitch, dt, cameraBlockers);
        // In a world, walls, floors and the ground hold the camera in, between it and the actor.
        stage.applyPose(worldView ? { ...pose, position: worldView.clampCamera(pose.target, pose.position) } : pose);
        stage.setCutaway(null, segmentHitsBox);
      } else if (cameraMode === 'fixedZone') {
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
    gaze.position.copy(stage.camera.position);
    if (worldView) {
      actorPositions.length = sampled.length;
      for (let i = 0; i < sampled.length; i++) actorPositions[i] = sampled[i]!.position;
      const lighting = worldView.update(stage.camera, focus?.position ?? null, actorPositions, buffer.latest()?.environment ?? null, dt);
      stage.setLighting(lighting);
    }

    if ((cameraMode === 'fixedZone' || cameraMode === 'thirdPerson') && session) {
      const usable = session.available[0];
      promptBox.textContent = cameraMode === 'thirdPerson' && !locked ? 'Click to control' : usable ? `E: ${usable.verbs[0]} ${usable.label}${usable.verbs[1] ? `  R: ${usable.verbs[1]}` : ''}` : '';
    } else if (cameraMode === 'firstPerson' && session) {
      if (!locked) {
        cachedFirstPersonPrompt = 'Click to control';
      } else if (frameCounter % 4 === 0) {
        const hit = stage.pick(0, 0, pickVolumes());
        const usable = hit ? session.available.find((item) => item.target === hit.id) : undefined;
        cachedFirstPersonPrompt = usable ? `E: ${usable.verbs[0]} ${usable.label}${usable.verbs[1] ? `  R: ${usable.verbs[1]}` : ''}` : '';
      }
      promptBox.textContent = cachedFirstPersonPrompt;
    } else {
      promptBox.textContent = '';
    }

    const updateStart = performance.now();
    tierCounts.full = tierCounts.reduced = tierCounts.distant = 0;
    // The character page covers the world, so its characters wait to load and move until it closes.
    for (const actor of covered() ? [] : sampled) {
      ensureActor(actor);
      const view = actors.get(actor.id)!;
      const visible = stage.isVisible(actor.position, Math.max(1.2, view.height));
      if (!view.body) {
        view.placeholder.position.set(actor.position[0], actor.position[1], actor.position[2]);
        continue;
      }
      const distance = focus ? Math.hypot(actor.position[0] - focus.position[0], actor.position[2] - focus.position[2]) : 0;
      const tier = tiersEnabled ? selectBodyTier({ controlled: actor.id === controlledId, visible, distance }) : 'full';
      tierCounts[tier] += 1;
      view.body.setTier(tier);
      view.body.root.visible = visible || !tiersEnabled;
      view.body.update(actor, dt);
    }
    const renderStart = performance.now();
    // The character page and the asset library cover the world, so the world need not be drawn too.
    if (!covered()) stage.render();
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
      const stats: ViewStats = {
        fps: Math.round((sorted.length * 1000) / (now - lastStats)),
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
      lastStats = now;
      link.send({ type: 'stats', stats });
      (window as unknown as { __yuri3dStats: ViewStats }).__yuri3dStats = stats;
      const environment = buffer.latest()?.environment;
      const world = worldView?.stats();
      hud.textContent = [
        `${stats.fps} fps  p95 ${stats.frameMsP95} ms  max ${Math.round(stats.frameMsMax)} ms  cpu p95 ${stats.cpuMsP95} ms  tick ${buffer.latest()?.tick ?? 0}`,
        `${stats.bodiesReady}/${stats.bodiesExpected} bodies  ${stats.drawCalls} draws  ${stats.triangles} tris  ${stats.textures} tex`,
        ...(world ? [`world: ${world.terrainTiles} ground tiles  ${world.chunks} chunks  ${world.buildingsWhole} buildings whole  ${world.trees} trees${world.pending ? `  ${world.pending} building` : ''}${adaptiveState ? `  quality ${adaptiveState.tier} (${Math.round(adaptiveState.pixelRatioScale * 100)}%)` : ''}`] : []),
        ...(world ? [`world slowest: ${Object.entries(worldMsMax).filter(([step]) => step !== 'update').sort((a, b) => b[1] - a[1]).slice(0, 3).map(([step, ms]) => `${step} ${ms.toFixed(1)}`).join('  ')} ms`] : []),
        ...(environment ? [`${String(Math.floor(environment.time)).padStart(2, '0')}:${String(Math.floor((environment.time % 1) * 60)).padStart(2, '0')}  ${environment.weather}  T: +1 hour  Y: weather`] : []),
        'WASD or arrows to move, Shift to run',
      ].join('\n');
    }
  };
  requestAnimationFrame(frame);
}
