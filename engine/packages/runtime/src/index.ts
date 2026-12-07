import { MultiLevelNav, NavGrid, type MultiLevelLeg, type NavPortal } from '@yuri3d/adapter-nav-grid';
import { FixedStepClock, Simulation, type Command, type CommandOutcome, type PhysicsWorld, type SimEvent } from '@yuri3d/core';
import { CONTROL_ENTITY, controlOf, createControlPackage, newControl } from '@yuri3d/gameplay-control';
import { conversationView, dialoguePackage, startConversation } from '@yuri3d/gameplay-dialogue';
import { availableInteractions, createInteractionPackage, propBlocks, type ActionQueue, type Gesture, type Interactable, type Prop } from '@yuri3d/gameplay-interaction';
import {
  locomotionPackage,
  newLocomotion,
  type Avatar,
  type Capsule,
  type Locomotion,
  type Transform,
} from '@yuri3d/gameplay-locomotion';
import {
  AssetManifest,
  Character,
  PROTOCOL_VERSION,
  ArtProfile,
  DEFAULT_ART_PROFILE,
  ProjectFile,
  SAVE_FORMAT_VERSION,
  SaveFile,
  SceneFile,
  ViewToHost,
  newerFormat,
  newerSaveMessage,
  parse,
  validate,
  type ActorPresentation,
  type AssetEntry,
  type CaptureResult,
  type HostToView,
  type Inspection,
  type InputKey,
  type SceneUnit,
  type SessionSnapshot,
  type StaticBox,
  type Vec3,
  type ViewStats,
  type WorldSnapshot,
} from '@yuri3d/schema';
import type { AssetJobService, AssetResult, EditService, Outfit } from '@yuri3d/schema';
import { gamePacks, parseContent, type GameContent } from './game-content.ts';
import type { SimulationLink } from './view.ts';
import { EMPTY_STRUCTURES, checkStructures, structureBoxes, structureRamps } from '@yuri3d/structures';
import { createEnvironmentPackage, environmentOf, publicEnvironment } from '@yuri3d/gameplay-environment';
import { clockOf } from '@yuri3d/gameplay-time';
import { checkLifts, createLiftPackage, goVerb, liftEntity, type LiftCar } from '@yuri3d/gameplay-lift';
import { WorldModel, WorldNav, WorldStreamer, worldPackage } from '@yuri3d/world';
import { WorldChunk, WorldFile } from '@yuri3d/schema';

export type { MultiLevelLeg, NavPortal } from '@yuri3d/adapter-nav-grid';

/** The running state of the environment a live edit carries into the rebuilt world. */
const CARRIED_ENVIRONMENT = [
  'time', 'day', 'dayOfYear', 'weather', 'previous', 'intensity', 'wind', 'wetness', 'snow',
  'timeScale', 'nextChange', 'rng', 'windAngle',
] as const;
export type { SimulationLink } from './view.ts';
export { GameContent, contentAssets } from './game-content.ts';
export { SCENE_CLIPS, sceneAssets, sceneMaterials } from './packaging.ts';
export { Scenario, playReplay, readSessionPath, runScenario, stateHash, type Replay, type ScenarioReport } from './scenario.ts';

export interface WorldData {
  project: ProjectFile;
  scene: SceneFile;
  manifest: AssetManifest;
  artProfiles: ArtProfile[];
  artProfile: string;
  /** What the scene's game packs play with. Null for a scene that has none. */
  content: GameContent | null;
  /** The characters the scene's actors name, by character ID. */
  characters?: Record<string, Character>;
  /** The world the scene stands on, loaded, and its folder within the project. */
  world?: WorldModel;
  worldPath?: string;
}

/** A world's files as read from a project, before they are checked. */
export interface RawWorld {
  file: unknown;
  terrain: Uint8Array;
  landcover: Uint8Array;
  chunks: unknown[];
  /** The world's folder within the project, ending in a slash. */
  path: string;
}

const DEFAULT_CAPSULE_RADIUS = 0.25;
const DEFAULT_CAPSULE_HEIGHT = 1.6;
const INSPECT_EVENTS = 64;

/** Validates project data as a whole, so a broken reference fails before anything loads. */
export function validateWorldData(raw: { project: unknown; scene: unknown; manifest: unknown; artProfiles?: Record<string, unknown>; content?: unknown; characters?: Record<string, unknown>; world?: RawWorld }): WorldData {
  const project = parse(ProjectFile, raw.project, 'project');
  const scene = parse(SceneFile, raw.scene, 'scene');
  const manifest = parse(AssetManifest, raw.manifest, 'asset manifest');

  const assets = new Map(manifest.assets.map((asset) => [asset.id, asset]));
  if (assets.size !== manifest.assets.length) throw new Error('Asset manifest has duplicate IDs');
  const characters: Record<string, Character> = {};
  for (const [id, character] of Object.entries(raw.characters ?? {})) characters[id] = parse(Character, character, `character ${id}`);
  const ids = new Set<string>();
  for (const entity of scene.entities) {
    if (ids.has(entity.id)) throw new Error(`Scene ${scene.id} has duplicate entity ${entity.id}`);
    ids.add(entity.id);
    const avatar = entity.components['avatar'] as Avatar | undefined;
    if (avatar) {
      if (avatar.character) {
        const character = characters[avatar.character];
        if (!character) throw new Error(`Entity ${entity.id} is character ${avatar.character}, which the project does not have`);
        // The character decides the model, so a new version of it reaches every scene that uses it.
        avatar.asset = character.model.asset;
      }
      const asset = assets.get(avatar.asset);
      if (!asset) throw new Error(`Entity ${entity.id} references unknown asset ${avatar.asset}`);
      if (asset.kind !== 'vrm') throw new Error(`Entity ${entity.id} avatar ${avatar.asset} is not a VRM`);
      for (const worn of avatar.outfit?.wear ?? []) {
        const from = assets.get(worn.asset);
        if (!from) throw new Error(`Entity ${entity.id} wears ${worn.part} from unknown asset ${worn.asset}`);
        if (from.kind !== 'vrm') throw new Error(`Entity ${entity.id} wears ${worn.part} from ${worn.asset}, which is not a VRM`);
      }
    }
  }
  const boxIds = new Set(scene.staticBoxes.map((box) => box.id));
  for (const model of scene.models ?? []) {
    if (ids.has(model.id) || boxIds.has(model.id)) throw new Error(`Scene ${scene.id} has duplicate ID ${model.id}`);
    ids.add(model.id);
    const asset = assets.get(model.asset);
    if (!asset) throw new Error(`Model ${model.id} references unknown asset ${model.asset}`);
    if (asset.kind !== 'glb') throw new Error(`Model ${model.id} uses ${model.asset}, which is not a GLB`);
  }
  for (const box of structureBoxes(scene.structures)) {
    if (ids.has(box.id) || boxIds.has(box.id)) throw new Error(`Scene ${scene.id} has duplicate ID ${box.id}, which a wall's parts are named`);
  }
  for (const structure of [...(scene.structures?.walls ?? []), ...(scene.structures?.floors ?? []), ...(scene.structures?.ceilings ?? [])]) {
    if (ids.has(structure.id) || boxIds.has(structure.id)) throw new Error(`Scene ${scene.id} has duplicate ID ${structure.id}`);
  }
  const materials = project.materials ?? {};
  for (const [id, material] of Object.entries(materials)) {
    if (!material.texture) continue;
    const texture = assets.get(material.texture);
    if (!texture) throw new Error(`Material ${id} uses unknown texture ${material.texture}`);
    if (texture.kind !== 'image') throw new Error(`Material ${id} uses ${material.texture}, which is not an image`);
  }
  for (const box of scene.staticBoxes) {
    if (box.material && !materials[box.material]) throw new Error(`Box ${box.id} uses unknown material ${box.material}`);
  }
  const lightIds = new Set<string>();
  for (const light of scene.lights ?? []) {
    if (lightIds.has(light.id)) throw new Error(`Scene ${scene.id} has duplicate light ${light.id}`);
    lightIds.add(light.id);
    if (light.kind === 'point' && light.shadows) throw new Error(`Light ${light.id} is a bulb, and only a spot casts shadows`);
    if (light.kind === 'point' && (light.target || light.angle !== undefined || light.penumbra !== undefined)) throw new Error(`Light ${light.id} is a bulb, which has no target, angle or penumbra`);
    const target = light.target;
    if (target && target.every((value, axis) => value === light.position[axis])) throw new Error(`Light ${light.id} aims at itself`);
  }
  const structureProblems = checkStructures(scene.structures, materials);
  if (structureProblems.length > 0) throw new Error(`Scene ${scene.id} has broken structures: ${structureProblems.join('; ')}`);
  const liftProblems = checkLifts(scene.lifts ?? [], scene.entities);
  if (liftProblems.length > 0) throw new Error(`Scene ${scene.id} has broken lifts: ${liftProblems.join('; ')}`);
  if (scene.controlled && !ids.has(scene.controlled)) throw new Error(`Scene controls unknown entity ${scene.controlled}`);
  const zones = scene.cameraZones ?? [];
  if (new Set(zones.map((zone) => zone.id)).size !== zones.length) throw new Error(`Scene ${scene.id} has duplicate camera zones`);
  if ((scene.camera === 'fixedZone' || scene.cameras?.includes('fixedZone')) && zones.length === 0) throw new Error(`Scene ${scene.id} uses the fixedZone camera but has no zones`);
  if (scene.presentation === 'story') {
    if (scene.staticBoxes.length > 0 || scene.models?.length || scene.structures || zones.length > 0) throw new Error(`Story scene ${scene.id} cannot have boxes, models, structures or camera zones`);
    for (const entity of scene.entities) {
      if (entity.components['transform']) throw new Error(`Story scene ${scene.id} cannot place ${entity.id} in space`);
    }
  }

  const artProfiles = Object.keys(project.artProfiles ?? {}).map((key) => {
    const profile = parse(ArtProfile, raw.artProfiles?.[key], `art profile ${key}`);
    if (profile.id !== key) throw new Error(`Art profile ${key} has the ID ${profile.id}`);
    return profile;
  });
  const artProfile = scene.artProfile ?? project.artProfile ?? artProfiles[0]?.id ?? DEFAULT_ART_PROFILE.id;
  if (artProfiles.length === 0 && artProfile === DEFAULT_ART_PROFILE.id) artProfiles.push(DEFAULT_ART_PROFILE);
  if (!artProfiles.some((profile) => profile.id === artProfile)) throw new Error(`Project uses unknown art profile ${artProfile}`);
  if (scene.content && !project.content?.[scene.content]) throw new Error(`Scene ${scene.id} plays unknown content ${scene.content}`);
  const content = scene.content ? parseContent(raw.content, scene, manifest) : null;
  if (content?.packs.includes('dating') && scene.presentation !== 'story') throw new Error(`Scene ${scene.id} plays the dating pack, which only has a story presentation so far`);
  let world: WorldModel | undefined;
  if (scene.world) {
    if (scene.presentation === 'story') throw new Error(`Story scene ${scene.id} cannot stand on a world`);
    if (!project.worlds?.[scene.world.id]) throw new Error(`Scene ${scene.id} stands on world ${scene.world.id}, which the project does not have`);
    if (!raw.world) throw new Error(`World ${scene.world.id} was not loaded`);
    const file = parse(WorldFile, raw.world.file, `world ${scene.world.id}`);
    if (file.id !== scene.world.id) throw new Error(`World ${scene.world.id} has the ID ${file.id}`);
    const chunks = raw.world.chunks.map((chunk, index) => parse(WorldChunk, chunk, `world ${file.id} chunk ${file.chunks[index] ?? index}`));
    world = WorldModel.fromFiles(file, raw.world.terrain, raw.world.landcover, chunks, scene.world);
  }
  return {
    project, scene, manifest, artProfiles, artProfile, content, ...(Object.keys(characters).length ? { characters } : {}),
    ...(world ? { world, worldPath: raw.world!.path } : {}),
  };
}

/** Solid props among these entities, as boxes for the renderer and navigation. */
function boxesOfProps(entities: Iterable<[string, Record<string, unknown>]>): StaticBox[] {
  const boxes: StaticBox[] = [];
  for (const [id, components] of entities) {
    const prop = components['prop'] as Prop | undefined;
    const transform = components['transform'] as Transform | undefined;
    if (prop && transform && propBlocks(prop)) boxes.push({ id, center: transform.position, halfExtents: prop.halfExtents, ...(prop.color ? { color: prop.color } : {}) });
  }
  return boxes;
}

export const propBoxes = (scene: SceneFile): StaticBox[] => boxesOfProps(scene.entities.map((entity) => [entity.id, entity.components]));

const modelBoxes = (scene: SceneFile): StaticBox[] => (scene.models ?? []).flatMap((model) => {
  if (!model.collider) return [];
  const [x, y, z] = model.collider.offset ?? [0, 0, 0];
  return [{ id: model.id, center: [model.position[0] + x, model.position[1] + y, model.position[2] + z] as Vec3, halfExtents: model.collider.halfExtents, invisible: true }];
});

/** What collides whatever happens in play. */
const fixedBoxes = (scene: SceneFile) => [...scene.staticBoxes, ...modelBoxes(scene), ...structureBoxes(scene.structures)];
const allBoxes = (scene: SceneFile) => [...scene.staticBoxes, ...propBoxes(scene), ...modelBoxes(scene), ...structureBoxes(scene.structures)];

const insidePolygon = (x: number, z: number, points: readonly (readonly [number, number])[]): boolean => {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i++) {
    const [xi, zi] = points[i]!;
    const [xj, zj] = points[j]!;
    if ((zi > z) !== (zj > z) && x < ((xj - xi) * (z - zi)) / (zj - zi) + xi) inside = !inside;
  }
  return inside;
};

/**
 * The floors that the controlled actor cannot walk onto from where the scene starts it: rooms with no
 * way in, or whose way in is blocked. A floor too small for anyone to stand on is not counted.
 */
export function cutOffFloors(scene: SceneFile): string[] {
  const floors = scene.structures?.floors ?? [];
  const start = scene.entities.find((entity) => entity.id === scene.controlled)?.components['transform'] as Transform | undefined;
  if (!floors.length || !start || scene.presentation === 'story') return [];
  const grid = new NavGrid(allBoxes(scene), { radius: DEFAULT_CAPSULE_RADIUS });
  const reachable = grid.reachableFrom([start.position[0], start.position[2]]);
  const step = 0.25;
  return floors.filter((floor) => {
    const xs = floor.points.map((point) => point[0]);
    const zs = floor.points.map((point) => point[1]);
    let standing = false;
    for (let x = Math.min(...xs) + step / 2; x < Math.max(...xs); x += step) {
      for (let z = Math.min(...zs) + step / 2; z < Math.max(...zs); z += step) {
        if (!insidePolygon(x, z, floor.points) || !grid.isOpen(x, z)) continue;
        if (reachable(x, z)) return false;
        standing = true;
      }
    }
    return standing;
  }).map((floor) => floor.id);
}

/** Physics is loaded only by a world that uses it, so a story game never downloads it. */
async function createPhysics(): Promise<PhysicsWorld> {
  const { RapierPhysicsWorld, initRapier } = await import('@yuri3d/adapter-rapier');
  await initRapier();
  return new RapierPhysicsWorld();
}

/** Builds stair and lift portals for hierarchical multi-level navigation (SPEC §40.8). */
function extractNavPortals(scene: SceneFile): NavPortal[] {
  const portals: NavPortal[] = [];
  for (const stair of scene.structures?.stairs ?? []) {
    portals.push({ kind: 'stair', id: stair.id, from: stair.from, to: stair.to });
  }
  const entityPos = new Map<string, Vec3>();
  for (const entity of scene.entities) {
    const tr = entity.components['transform'] as Transform | undefined;
    if (tr?.position) entityPos.set(entity.id, tr.position);
  }
  for (const lift of scene.lifts ?? []) {
    const stopPoints = lift.stops.map((stop) => {
      const doorPos = entityPos.get(stop.door);
      const callButtonPos = entityPos.get(stop.call);
      const panelPos = entityPos.get(stop.panel);
      let nx = 0;
      let nz = 1;
      if (doorPos) {
        const dx = doorPos[0] - stop.car[0];
        const dz = doorPos[2] - stop.car[2];
        const len = Math.hypot(dx, dz);
        if (len > 1e-3) {
          nx = dx / len;
          nz = dz / len;
        }
      }
      const exitPos: Vec3 = doorPos
        ? [doorPos[0] + nx * 1.1, stop.car[1], doorPos[2] + nz * 1.1]
        : [stop.car[0], stop.car[1], stop.car[2] + lift.halfExtents[2] + 1.1];
      const callPos: Vec3 = callButtonPos
        ? [callButtonPos[0] + nx * 0.65, stop.car[1], callButtonPos[2] + nz * 0.65]
        : exitPos;
      // Stand inside the car within comfortable reach of the lift panel.
      let carPos: Vec3 = [...stop.car] as Vec3;
      if (panelPos) {
        const maxDx = Math.max(0, lift.halfExtents[0] - 0.4);
        const maxDz = Math.max(0, lift.halfExtents[2] - 0.4);
        const px = Math.max(-maxDx, Math.min(maxDx, (panelPos[0] - stop.car[0]) * 0.5));
        const pz = Math.max(-maxDz, Math.min(maxDz, (panelPos[2] - stop.car[2]) * 0.5));
        carPos = [stop.car[0] + px, stop.car[1], stop.car[2] + pz];
      }
      return { stop, callPos, carPos, exitPos };
    });
    for (let i = 0; i < stopPoints.length; i++) {
      const a = stopPoints[i]!;
      for (let j = 0; j < stopPoints.length; j++) {
        if (i === j) continue;
        const b = stopPoints[j]!;
        portals.push({
          kind: 'lift',
          id: `${lift.id}:${a.stop.id}->${b.stop.id}`,
          liftId: lift.id,
          fromStop: i,
          toStop: j,
          fromLabel: a.stop.label,
          toLabel: b.stop.label,
          callEntity: a.stop.call,
          panelEntity: a.stop.panel,
          goVerb: goVerb(b.stop.label),
          callPos: a.callPos,
          carPos: a.carPos,
          exitPos: b.exitPos,
        });
      }
    }
  }
  return portals;
}

/** Fixture demo NPC IDs baked into upstream scene JSON that persona-bound YuriOS worlds strip (SPEC §40.7). */
function fixtureDemoNpcIds(scene: SceneFile): Set<string> {
  const out = new Set<string>();
  for (const entity of scene.entities) {
    if (entity.id === scene.controlled) continue;
    if (entity.components['avatar']) out.add(entity.id);
  }
  return out;
}

/** Builds a world from scene data, or from a validated save of that scene. */
export async function createSimulation(data: WorldData, seed: number, save?: SaveFile, personaBound = false): Promise<Simulation> {
  const skipNpcs = personaBound ? fixtureDemoNpcIds(data.scene) : new Set<string>();
  const story = data.scene.presentation === 'story';
  const physics = story ? null : await createPhysics();
  // Props can have opened or been placed since the scene began, so a save says which there are now.
  const fixed = fixedBoxes(data.scene);
  const props = save ? boxesOfProps(Object.entries(save.entities)) : propBoxes(data.scene);
  const boxes = [...fixed, ...props];
  const packs = data.content ? gamePacks(data.content, fixed) : { packages: [], verbs: {} };
  const world = data.world;
  const streamer = world && physics ? new WorldStreamer(world) : null;
  const environment = data.scene.environment ? [createEnvironmentPackage(data.scene.environment, world?.file.origin.lat ?? 35, seed)] : [];
  const lifts = data.scene.lifts?.length ? createLiftPackage(data.scene.lifts, fixed) : null;
  const portals = story ? [] : extractNavPortals(data.scene);
  const unitElevations = (data.scene.units ?? []).map((unit) => unit.bounds.min[1]);
  const multiLevel = !story && (portals.length > 0 || unitElevations.length > 0);
  const navigation = story
    ? null
    : multiLevel
      ? new MultiLevelNav(boxes, {
        radius: DEFAULT_CAPSULE_RADIUS,
        // A world's ground slopes: the ground level is wherever a person stands on it, not one height.
        ...(world ? { groundNav: new WorldNav(world, boxes, { radius: DEFAULT_CAPSULE_RADIUS }), groundHeight: (x: number, z: number) => world.standingHeight(x, z) } : {}),
        elevations: unitElevations,
        portals,
      })
      : world
        ? new WorldNav(world, boxes, { radius: DEFAULT_CAPSULE_RADIUS })
        : new NavGrid(boxes, { radius: DEFAULT_CAPSULE_RADIUS });
  const sim = new Simulation({
    seed,
    physics,
    navigation,
    packages: [
      ...(streamer ? [worldPackage(streamer)] : []),
      locomotionPackage, createInteractionPackage({ talk: startConversation, ...packs.verbs, ...lifts?.verbs }), dialoguePackage, createControlPackage({ ...(data.scene.cameraZones ? { zones: data.scene.cameraZones } : {}), ...(data.scene.controlScheme ? { scheme: data.scene.controlScheme } : {}) }),
      ...environment, ...(lifts ? [lifts.package] : []), ...packs.packages,
    ],
  });
  for (const box of boxes) physics?.addStaticBox(box.id, box.center, box.halfExtents);
  const ramps = structureRamps(data.scene.structures);
  if (ramps.length) physics?.addStaticShapes?.('structures.stairs', ramps.map((ramp) => ({ kind: 'box', center: ramp.center, halfExtents: ramp.halfExtents, rotation: ramp.rotation })));
  // The ground under everyone must be there before they are, or they fall through it.
  const starts = (save ? Object.values(save.entities) : data.scene.entities.map((entity) => entity.components))
    .map((components) => (components['transform'] as Transform | undefined)?.position).filter((position): position is Vec3 => !!position);
  if (streamer && physics) streamer.update(physics, starts, Infinity);

  if (save) {
    for (const [id, components] of Object.entries(save.entities)) {
      if (skipNpcs.has(id)) continue;
      sim.spawnFromData(id, components);
      const transform = components['transform'] as Transform | undefined;
      const capsule = components['capsule'] as Capsule | undefined;
      if (transform && capsule) physics?.addCapsule(id, transform.position, capsule.radius, capsule.height);
    }
    const problems = sim.checkPackageState();
    if (problems.length > 0) throw new Error(problems.join('; '));
    sim.restoreCounters(save as never);
    physics?.step(sim.stepMs / 1000);
    return sim;
  }

  const assets = new Map(data.manifest.assets.map((asset) => [asset.id, asset]));
  for (const entity of data.scene.entities) {
    if (skipNpcs.has(entity.id)) continue;
    const components = { ...entity.components };
    const avatar = components['avatar'] as Avatar | undefined;
    if (components['prop']) {
      sim.spawnFromData(entity.id, components);
      continue;
    }
    if (components['transform'] && components['locomotion'] === undefined) {
      components['locomotion'] = newLocomotion();
    }
    // On a world, a scene places people by where they stand on the map; the ground decides how high.
    const placed = components['transform'] as Transform | undefined;
    if (world && placed) {
      const ground = world.standingHeight(placed.position[0], placed.position[2]);
      if (placed.position[1] < ground) components['transform'] = { ...placed, position: [placed.position[0], ground + 0.02, placed.position[2]] };
    }
    if (components['locomotion'] && !components['actionQueue']) components['actionQueue'] = { items: [] } satisfies ActionQueue;
    if (components['locomotion'] && !components['conversation']) components['conversation'] = null;
    if (components['locomotion'] && !components['capsule']) {
      // Measured at import, so the simulation never has to parse a VRM.
      const height = avatar ? assets.get(avatar.asset)?.character?.eyeHeight : undefined;
      components['capsule'] = { radius: DEFAULT_CAPSULE_RADIUS, height: height ? height * 1.08 : 1.6 } satisfies Capsule;
    }
    sim.spawnFromData(entity.id, components);
    const transform = components['transform'] as Transform | undefined;
    const capsule = components['capsule'] as Capsule | undefined;
    if (transform && capsule) physics?.addCapsule(entity.id, transform.position, capsule.radius, capsule.height);
  }
  const controlled = data.scene.controlled ?? null;
  const yaw = controlled ? sim.world.get<Transform>(controlled, 'transform')?.yaw ?? 0 : 0;
  sim.spawnFromData(CONTROL_ENTITY, { control: newControl(controlled, data.scene.camera ?? 'follow', yaw) });
  sim.spawnPackageState();
  physics?.step(sim.stepMs / 1000);
  return sim;
}

/** How the props differ from the scene the view was told about. */
function propChanges(sim: Simulation): NonNullable<SessionSnapshot['props']> {
  const opened: string[] = [];
  const placed: StaticBox[] = [];
  for (const id of sim.world.query('prop', 'transform')) {
    const prop = sim.world.get<Prop>(id, 'prop')!;
    if (prop.opened) opened.push(id);
    else if (prop.placed) placed.push({ id, center: sim.world.get<Transform>(id, 'transform')!.position, halfExtents: prop.halfExtents, ...(prop.color ? { color: prop.color } : {}) });
  }
  return { opened, placed };
}

function sessionOf(sim: Simulation): SessionSnapshot | undefined {
  const control = controlOf(sim.world);
  if (!control) return undefined;
  const actor = control.controlled;
  const reader = { world: sim.world, physics: sim.physics, tick: sim.tick };
  const queue = actor ? sim.world.get<ActionQueue>(actor, 'actionQueue') : undefined;
  return {
    controlled: actor,
    camera: control.camera,
    lookYaw: control.lookYaw,
    lookPitch: control.lookPitch,
    available: actor ? availableInteractions(reader, actor) : [],
    interactables: sim.world.query('interactable', 'transform').map((id) => {
      const interactable = sim.world.get<Interactable>(id, 'interactable')!;
      const verbs = interactable.disabled ? interactable.verbs.filter((verb) => !interactable.disabled!.includes(verb)) : interactable.verbs;
      return { id, label: interactable.label, verbs, uses: interactable.uses, position: sim.world.get<Transform>(id, 'transform')!.position };
    }),
    queue: (queue?.items ?? []).map((item) => ({ id: item.id, kind: item.kind, target: item.target, x: item.x, z: item.z, walking: item.navId !== null })),
    conversation: actor ? conversationView(sim, actor) : null,
    packs: sim.observePackages(actor),
    messages: [...sim.messages],
    cameraZone: control.zone ?? null,
    props: propChanges(sim),
    visuals: sim.packageVisuals(),
  };
}

/** Host-managed resident metadata stored on a dynamic resident entity (SPEC §40.7). */
export interface ResidentComponent {
  characterId: string;
  name: string;
  unitId?: string;
  vrmUrl?: string;
  height?: number;
  eyeHeight?: number;
  driver: 'external' | 'schedule';
}

/** Input specification for spawning or updating a dynamic resident in a live WorldHost. */
export interface ResidentSpec {
  actorId: string;
  characterId: string;
  name: string;
  unitId?: string;
  vrmUrl?: string;
  avatarAsset?: string;
  height?: number;
  eyeHeight?: number;
  radius?: number;
  position?: Vec3;
  yaw?: number;
  driver?: 'external' | 'schedule';
}

function clonePresentation(pres: ActorPresentation): ActorPresentation {
  return {
    seq: pres.seq,
    ...(pres.expression ? { expression: { ...pres.expression } } : {}),
    ...(pres.expressionRaw ? { expressionRaw: { ...pres.expressionRaw } } : {}),
    ...(pres.lookAt ? {
      lookAt: {
        ...(pres.lookAt.mode !== undefined ? { mode: pres.lookAt.mode } : {}),
        ...(pres.lookAt.target ? { target: [...pres.lookAt.target] as Vec3 } : {}),
        ...(pres.lookAt.entity !== undefined ? { entity: pres.lookAt.entity } : {}),
        ...(pres.lookAt.anchor !== undefined ? { anchor: pres.lookAt.anchor } : {}),
      },
    } : {}),
    ...(pres.bones ? { bones: Object.fromEntries(Object.entries(pres.bones).map(([k, v]) => [k, [...v] as Vec3])) } : {}),
    ...(pres.materialColors ? { materialColors: { ...pres.materialColors } } : {}),
    ...(pres.mouth !== undefined ? { mouth: pres.mouth } : {}),
    ...(pres.animation ? { animation: { ...pres.animation } } : {}),
  };
}

export function snapshotOf(
  sim: Simulation,
  residents?: ReadonlyMap<string, ResidentComponent>,
  presentations?: ReadonlyMap<string, ActorPresentation>,
): WorldSnapshot {
  const actors = sim.world.query('transform', 'locomotion').map((id) => {
    const transform = sim.world.get<Transform>(id, 'transform')!;
    const locomotion = sim.world.get<Locomotion>(id, 'locomotion')!;
    const avatar = sim.world.get<Avatar>(id, 'avatar');
    const gesture = sim.world.get<Gesture>(id, 'gesture');
    const resident = residents?.get(id);
    const presentation = presentations?.get(id);
    return {
      id,
      position: transform.position,
      yaw: transform.yaw,
      ...(transform.teleportSeq !== undefined ? { teleportSeq: transform.teleportSeq } : {}),
      speed: locomotion.speed,
      mode: locomotion.mode,
      grounded: locomotion.grounded,
      avatar: avatar?.asset ?? null,
      ...(resident?.name ? { name: resident.name } : {}),
      ...(resident?.vrmUrl ? { vrmUrl: resident.vrmUrl } : {}),
      ...(resident?.unitId ? { unitId: resident.unitId } : {}),
      ...(resident?.height !== undefined ? { height: resident.height } : {}),
      ...(resident?.eyeHeight !== undefined ? { eyeHeight: resident.eyeHeight } : {}),
      ...(presentation ? { presentation: clonePresentation(presentation) } : {}),
      ...(gesture ? { gesture } : {}),
    };
  });
  const session = sessionOf(sim);
  const environment = environmentOf(sim.world);
  return {
    tick: sim.tick,
    actors,
    ...(session ? { session } : {}),
    ...(environment ? { environment: publicEnvironment(environment) } : {}),
  };
}

export interface ViewConnection {
  id: string;
  /** Handles a raw message from the view. Invalid messages are reported, never thrown. */
  receive(message: unknown): void;
  detach(): void;
}

/** What a view may ask for. It cannot move other actors except through the controlled one. */
const VIEW_COMMANDS = new Set(['Look', 'SetCamera', 'SelectActor', 'Interact', 'QueueAction', 'CancelAction', 'ReorderAction', 'ChooseDialogue', 'EndDialogue', 'SelectItem', 'Buy', 'Sell', 'CloseShop', 'UseItem', 'RestoreCheckpoint', 'PlaceObject', 'RotateObject', 'UndoPlacement', 'RedoPlacement', 'ActivityAct', 'StoryAdvance', 'StoryChoose', 'StorySkip']);

export class SaveError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(`${code}: ${message}`);
    this.code = code;
  }
}

interface AttachedView {
  id: string;
  send(message: HostToView): void;
}

export interface CaptureOutcome extends CaptureResult {
  viewId: string;
}

export interface TickTiming {
  p50: number;
  p95: number;
  max: number;
  samples: number;
}

export interface WorldHostOptions {
  data: WorldData;
  seed?: number;
  session?: string;
  assetBase?: string;
  /** Snapshots are sent every N ticks. */
  snapshotEvery?: number;
  captureTimeoutMs?: number;
  /** Lets views read the whole world and pause it. For authoring only, never a shipped game. */
  inspection?: boolean;
  /** Lets views change project files. For authoring only, never a shipped game. */
  editor?: EditService;
  /** Lets views run generation jobs. For authoring only, never a shipped game. */
  assets?: AssetJobService;
  /** Persona-bound worlds forbid save rewind and interactive time/weather jumps (SPEC §40.5). */
  personaBound?: boolean;
}

export interface DisplacedActor {
  actorId: string;
  from: Vec3;
  to: Vec3;
  reason: string;
}

export interface ReloadEvent {
  displaced: DisplacedActor[];
}

function checkPositionSafe(pos: Vec3, radius: number, height: number, boxes: readonly StaticBox[]): string | null {
  const footY = pos[1];
  const bodyMinY = footY + 0.16;
  const bodyMaxY = footY + Math.max(0.4, height - 0.05);
  let supported = footY <= 0.25;
  for (const box of boxes) {
    const minX = box.center[0] - box.halfExtents[0];
    const maxX = box.center[0] + box.halfExtents[0];
    const minY = box.center[1] - box.halfExtents[1];
    const maxY = box.center[1] + box.halfExtents[1];
    const minZ = box.center[2] - box.halfExtents[2];
    const maxZ = box.center[2] + box.halfExtents[2];
    if (!supported && pos[0] >= minX - radius && pos[0] <= maxX + radius && pos[2] >= minZ - radius && pos[2] <= maxZ + radius) {
      if (maxY >= footY - 0.45 && maxY <= footY + 0.22) supported = true;
    }
    if (maxY <= bodyMinY || minY >= bodyMaxY) continue;
    if (pos[0] + radius * 0.85 > minX && pos[0] - radius * 0.85 < maxX && pos[2] + radius * 0.85 > minZ && pos[2] - radius * 0.85 < maxZ) {
      return `obstructed by ${box.id}`;
    }
  }
  return supported ? null : 'floor removed beneath actor';
}

/** Owns one running world. Works the same whether or not any view is attached. */
export class WorldHost {
  readonly session: string;
  readonly personaBound: boolean;
  private worldData: WorldData;
  private mapRevision = 0;
  private readonly assetBase: string;
  private readonly snapshotEvery: number;
  private readonly captureTimeoutMs: number;
  private readonly inspectionEnabled: boolean;
  private readonly editor: EditService | undefined;
  private readonly assets: AssetJobService | undefined;
  private sim: Simulation;
  private clock: FixedStepClock;
  private paused = false;
  private reloading = false;
  private seed: number;
  private timer: ReturnType<typeof setInterval> | null = null;
  private lastAdvance = 0;
  private readonly views = new Map<string, AttachedView>();
  private readonly viewFreecam = new Map<string, boolean>();
  private readonly viewChangeListeners = new Set<() => void>();
  private readonly tickListeners = new Set<(tick: number) => void>();
  private readonly reloadListeners = new Set<(event: ReloadEvent) => void>();
  private readonly residents = new Map<string, ResidentComponent>();
  private readonly presentations = new Map<string, ActorPresentation>();
  private readonly stats = new Map<string, ViewStats>();
  private readonly pendingCaptures = new Map<string, { resolve(result: CaptureOutcome): void; reject(error: Error): void; timer: ReturnType<typeof setTimeout>; viewId: string }>();
  private counter = 0;
  private lastKeys: readonly InputKey[] = [];
  private readonly tickWork: number[] = [];
  protocolErrors = 0;

  private constructor(options: WorldHostOptions, sim: Simulation, seed: number) {
    this.worldData = options.data;
    this.session = options.session ?? `world-${Date.now().toString(36)}`;
    this.personaBound = options.personaBound ?? false;
    this.assetBase = options.assetBase ?? '';
    this.snapshotEvery = options.snapshotEvery ?? 2;
    this.captureTimeoutMs = options.captureTimeoutMs ?? 10_000;
    this.inspectionEnabled = options.inspection ?? false;
    this.editor = options.editor;
    this.assets = options.assets;
    this.sim = sim;
    this.seed = seed;
    this.clock = new FixedStepClock(sim.stepMs);
  }

  static async create(options: WorldHostOptions): Promise<WorldHost> {
    const seed = options.seed ?? options.data.project.seed;
    const personaBound = options.personaBound ?? false;
    return new WorldHost(options, await createSimulation(options.data, seed, undefined, personaBound), seed);
  }

  get data(): WorldData {
    return this.worldData;
  }

  /**
   * Replaces the running world with validated new data at a safe tick boundary (SPEC §40.10).
   * If the new world cannot be built this throws, and the old one keeps running untouched.
   * Dynamic residents (and persona-bound user positions) are preserved where still supported
   * and unobstructed; any displaced actor moves to a valid spawn and is reported via `onReload`.
   */
  async reload(data: WorldData): Promise<void> {
    const next = await createSimulation(data, this.seed, undefined, this.personaBound);
    this.reloading = true;
    const displaced: DisplacedActor[] = [];
    try {
      const previous = this.sim;
      const savedResidents: Array<{
        actorId: string;
        resident: ResidentComponent;
        position: Vec3;
        yaw: number;
        radius: number;
        height: number;
      }> = [];
      for (const [actorId, resident] of this.residents.entries()) {
        const tr = previous.world.get<Transform>(actorId, 'transform');
        const cap = previous.world.get<Capsule>(actorId, 'capsule');
        savedResidents.push({
          actorId,
          resident: { ...resident },
          position: tr ? [...tr.position] as Vec3 : [0, 0.02, 0],
          yaw: tr?.yaw ?? 0,
          radius: cap?.radius ?? DEFAULT_CAPSULE_RADIUS,
          height: cap?.height ?? resident.height ?? DEFAULT_CAPSULE_HEIGHT,
        });
      }
      const prevControlledId = controlOf(previous.world)?.controlled ?? null;
      const prevControlledTr = prevControlledId ? previous.world.get<Transform>(prevControlledId, 'transform') : undefined;
      const prevControlledCap = prevControlledId ? previous.world.get<Capsule>(prevControlledId, 'capsule') : undefined;
      const prevControlledPos: Vec3 | null = prevControlledTr ? [...prevControlledTr.position] as Vec3 : null;
      const prevControlledYaw = prevControlledTr?.yaw ?? 0;

      const sameScene = this.worldData.scene.id === data.scene.id;
      this.worldData = data;
      this.mapRevision++;
      // A live edit changes the place, not the time (SPEC §40.10): the tick, the event
      // sequence and the action counter go on from where they were, so a host holding
      // an event cursor or a tick-based schedule is not left ahead of a restarted clock.
      const carried = previous.serialize();
      next.restoreCounters({
        tick: carried.tick,
        rng: carried.rng,
        actionCounter: carried.actionCounter,
        eventSeq: carried.eventSeq,
        pendingCommands: [],
      });
      // An edit of the same scene keeps its hour, day and weather too; the scene's own
      // settings (latitude, whether weather cycles) come from the edited data. A different
      // scene starts from its own sky.
      const prevEnv = environmentOf(previous.world);
      const nextEnv = environmentOf(next.world);
      if (prevEnv && nextEnv && sameScene) {
        for (const key of CARRIED_ENVIRONMENT) {
          (nextEnv as Record<string, unknown>)[key] = structuredClone(prevEnv[key]);
        }
      }
      const prevClock = clockOf(previous.world);
      const nextClock = clockOf(next.world);
      if (prevClock && nextClock && sameScene) {
        nextClock.day = prevClock.day;
        nextClock.ticks = prevClock.ticks;
        nextClock.minute = prevClock.minute;
      }
      this.sim = next;
      previous.physics?.dispose();
      this.clock = new FixedStepClock(this.sim.stepMs);
      this.lastKeys = [];

      const boxes = fixedBoxes(data.scene);
      const nextUnits = data.scene.units ?? [];
      const fallbackSpawn = (unitId?: string): Vec3 => {
        const matched = unitId ? nextUnits.find((u) => u.id === unitId) : undefined;
        if (matched && !checkPositionSafe(matched.spawn, DEFAULT_CAPSULE_RADIUS, DEFAULT_CAPSULE_HEIGHT, boxes)) {
          return [...matched.spawn] as Vec3;
        }
        for (const u of nextUnits) {
          if (!checkPositionSafe(u.spawn, DEFAULT_CAPSULE_RADIUS, DEFAULT_CAPSULE_HEIGHT, boxes)) {
            return [...u.spawn] as Vec3;
          }
        }
        const ctrlId = controlOf(this.sim.world)?.controlled;
        const ctrlTr = ctrlId ? this.sim.world.get<Transform>(ctrlId, 'transform') : undefined;
        if (ctrlTr) return [ctrlTr.position[0] + 1.2, ctrlTr.position[1], ctrlTr.position[2]];
        return [0, 0.02, 0];
      };

      // Re-seat the user's walking avatar in persona-bound worlds (relocating to valid spawn if displaced).
      if (this.personaBound && prevControlledId && prevControlledPos && this.sim.world.has(prevControlledId)) {
        const reason = checkPositionSafe(
          prevControlledPos,
          prevControlledCap?.radius ?? DEFAULT_CAPSULE_RADIUS,
          prevControlledCap?.height ?? DEFAULT_CAPSULE_HEIGHT,
          boxes,
        );
        const curTr = this.sim.world.get<Transform>(prevControlledId, 'transform');
        if (!reason) {
          this.teleportActor(prevControlledId, prevControlledPos, prevControlledYaw);
        } else {
          const safeTo: Vec3 = curTr ? [...curTr.position] as Vec3 : fallbackSpawn();
          displaced.push({ actorId: prevControlledId, from: prevControlledPos, to: safeTo, reason });
        }
      }

      // Re-seat dynamic residents in the reloaded world, relocating any displaced by removed/added geometry.
      for (const saved of savedResidents) {
        const reason = checkPositionSafe(saved.position, saved.radius, saved.height, boxes);
        const targetPos = reason ? fallbackSpawn(saved.resident.unitId) : saved.position;
        if (reason) {
          displaced.push({ actorId: saved.actorId, from: saved.position, to: targetPos, reason });
        }
        this.addResident({
          actorId: saved.actorId,
          characterId: saved.resident.characterId,
          name: saved.resident.name,
          ...(saved.resident.unitId ? { unitId: saved.resident.unitId } : {}),
          ...(saved.resident.vrmUrl ? { vrmUrl: saved.resident.vrmUrl } : {}),
          height: saved.height,
          ...(saved.resident.eyeHeight !== undefined ? { eyeHeight: saved.resident.eyeHeight } : {}),
          radius: saved.radius,
          driver: saved.resident.driver,
          position: targetPos,
          yaw: saved.yaw,
        });
      }

      for (const view of this.views.values()) view.send(this.welcome());
    } finally {
      this.reloading = false;
    }
    for (const listener of this.reloadListeners) listener({ displaced });
  }

  /**
   * Takes a new asset manifest, as written when a generation job registers an asset, without
   * restarting: views get a new welcome, so a new asset can be chosen at once, and actors stay where
   * they are. The scene keeps every asset it used, because registering only adds or replaces.
   */
  useManifest(manifest: AssetManifest): void {
    this.worldData = { ...this.worldData, manifest };
    for (const view of this.views.values()) view.send(this.welcome());
  }

  /** What each actor wears, when any wears something other than its model as it comes. */
  private outfits(): { outfits?: Record<string, Outfit> } {
    const outfits: Record<string, Outfit> = {};
    for (const id of this.sim.world.query('avatar')) {
      const outfit = this.sim.world.get<Avatar>(id, 'avatar')?.outfit;
      if (outfit && (outfit.hide?.length || outfit.wear?.length)) outfits[id] = outfit;
    }
    return Object.keys(outfits).length ? { outfits } : {};
  }

  /** The definition of each actor that is a character of the project. */
  private characters(): { characters?: Record<string, Character> } {
    const characters: Record<string, Character> = {};
    for (const id of this.sim.world.query('avatar')) {
      const name = this.sim.world.get<Avatar>(id, 'avatar')?.character;
      const character = name ? this.worldData.characters?.[name] : undefined;
      if (character) characters[id] = character;
    }
    return Object.keys(characters).length ? { characters } : {};
  }

  private welcome(): HostToView {
    return {
      type: 'welcome',
      protocol: PROTOCOL_VERSION,
      session: this.session,
      stepMs: this.sim.stepMs,
      scene: {
        id: this.data.scene.id,
        controlled: this.controlled,
        staticBoxes: allBoxes(this.data.scene),
        models: this.data.scene.models ?? [],
        structures: this.data.scene.structures ?? EMPTY_STRUCTURES,
        presentation: this.data.scene.presentation ?? 'world',
        cameras: this.data.scene.cameras ?? ['lifeSim', 'firstPerson'],
        cameraZones: this.data.scene.cameraZones ?? [],
        ...this.outfits(),
        ...this.characters(),
        ...(this.data.world && this.data.scene.world ? { world: { settings: this.data.scene.world, data: this.data.world.file, base: this.data.worldPath ?? '', revision: this.mapRevision } } : {}),
        ...(this.data.scene.environment ? { environment: this.data.scene.environment } : {}),
        ...(this.data.scene.lights?.length ? { lights: this.data.scene.lights } : {}),
        ...(this.data.scene.units?.length ? { units: this.data.scene.units } : {}),
      },
      assets: this.data.manifest.assets,
      snapshot: this.snapshot(),
      assetBase: this.assetBase,
      artProfiles: this.data.artProfiles,
      artProfile: this.data.artProfile,
      materials: this.data.project.materials ?? {},
      ...(this.personaBound ? { personaBound: true } : {}),
    };
  }

  get simulation(): Simulation {
    return this.sim;
  }

  get tick(): number {
    return this.sim.tick;
  }

  get isPaused(): boolean {
    return this.paused;
  }

  get controlled(): string | null {
    return controlOf(this.sim.world)?.controlled ?? null;
  }

  get viewCount(): number {
    return this.views.size;
  }

  /** Number of attached views operating in walking-avatar mode (not freecam, SPEC §40.7). */
  get nonFreecamViewCount(): number {
    let count = 0;
    for (const id of this.views.keys()) {
      if (this.viewFreecam.get(id) !== true) count += 1;
    }
    return count;
  }

  /** True when at least one view is connected and every connected view is in freecam mode. */
  get allViewsFreecam(): boolean {
    return this.views.size > 0 && this.nonFreecamViewCount === 0;
  }

  /** Subscribe to view attach/detach/freecam changes. Returns an unsubscribe handle. */
  onViewChange(listener: () => void): () => void {
    this.viewChangeListeners.add(listener);
    return () => this.viewChangeListeners.delete(listener);
  }

  /** Subscribe to simulation ticks (fires deterministically after each step). */
  onTick(listener: (tick: number) => void): () => void {
    this.tickListeners.add(listener);
    return () => this.tickListeners.delete(listener);
  }

  /** Subscribe to live scene reloads (reports actors displaced by edited geometry, SPEC §40.10). */
  onReload(listener: (event: ReloadEvent) => void): () => void {
    this.reloadListeners.add(listener);
    return () => this.reloadListeners.delete(listener);
  }

  private notifyViewChange(): void {
    for (const listener of this.viewChangeListeners) listener();
  }

  /** Turns an actor's body to face a point on the ground plane, without moving it. */
  faceToward(actorId: string, point: Vec3): boolean {
    const transform = this.sim.world.get<Transform>(actorId, 'transform');
    if (!transform) return false;
    const dx = point[0] - transform.position[0];
    const dz = point[2] - transform.position[2];
    if (Math.hypot(dx, dz) < 1e-3) return false;
    transform.yaw = Math.atan2(dx, dz);
    return true;
  }

  /** Switch a dynamic resident between external mind control and engine schedule fallback (SPEC §40.8). */
  setResidentDriver(actorId: string, driver: 'external' | 'schedule'): boolean {
    const res = this.residents.get(actorId);
    if (!res) return false;
    res.driver = driver;
    return true;
  }

  /** Inspect dynamic resident metadata for `actorId`, if registered. */
  getResident(actorId: string): ResidentComponent | undefined {
    return this.residents.get(actorId);
  }

  /** Plans a hierarchical multi-storey route across floors, stairs, and lifts (SPEC §40.8). */
  planMultiLevel(from: Vec3, to: Vec3, options: { snapTarget?: boolean } = {}): MultiLevelLeg[] | null {
    const nav = this.sim.navigation;
    if (!nav) return [{ kind: 'walk', floorY: to[1], to: [to[0], to[2]] }];
    if (nav instanceof MultiLevelNav) {
      return nav.planMultiLevel(from, to, options);
    }
    if (Math.abs(from[1] - to[1]) > 1.2) return null;
    const path = nav.findPath([from[0], from[2]], [to[0], to[2]]);
    return path ? [{ kind: 'walk', floorY: from[1], to: [to[0], to[2]] }] : null;
  }

  /** Current state of a scene lift car by lift ID (SPEC §40.8). */
  liftState(liftId: string): { at: number; target: number | null; phase: string; ticks: number; riders: string[] } | null {
    const lift = this.data.scene.lifts?.find((item) => item.id === liftId);
    if (!lift) return null;
    const car = this.sim.world.get<LiftCar>(liftEntity(lift), 'lift');
    if (!car) return null;
    return { at: car.at, target: car.target, phase: car.phase, ticks: car.ticks, riders: [...car.riders] };
  }

  /** Current locomotion goal/finished snapshot for one actor (used by host-yurios intent executor). */
  actorLocomotionState(actorId: string): {
    position: Vec3;
    goal: [number, number] | null;
    actionId: string | null;
    finished: { actionId: string | null; result: 'completed' | 'blocked' | 'cancelled' } | null;
  } | null {
    const tr = this.sim.world.get<Transform>(actorId, 'transform');
    const l = this.sim.world.get<Locomotion>(actorId, 'locomotion');
    if (!tr || !l) return null;
    return {
      position: [...tr.position] as Vec3,
      goal: l.goal ? [l.goal[0], l.goal[1]] : null,
      actionId: l.actionId,
      finished: l.finished ? { ...l.finished } : null,
    };
  }

  /** Available interaction verbs for a specific actor right now (used for EnginePerception). */
  availableInteractionsFor(actorId: string): { target: string; label: string; verbs: string[] }[] {
    return availableInteractions({ world: this.sim.world, physics: this.sim.physics }, actorId);
  }

  /** All interactable entities currently in the world with positions and active verbs. */
  interactables(): { id: string; label: string; verbs: string[]; position: Vec3; range: number }[] {
    return this.sim.world.query('interactable', 'transform').map((id) => {
      const interactable = this.sim.world.get<Interactable>(id, 'interactable')!;
      const verbs = interactable.disabled
        ? interactable.verbs.filter((verb) => !interactable.disabled!.includes(verb))
        : [...interactable.verbs];
      return {
        id,
        label: interactable.label,
        verbs,
        position: [...this.sim.world.get<Transform>(id, 'transform')!.position] as Vec3,
        range: interactable.range,
      };
    });
  }

  /** Addressable residential units authored in the current scene (SPEC §40.7). */
  get units(): readonly SceneUnit[] {
    return this.data.scene.units ?? [];
  }

  /**
   * Spawns or updates a dynamic resident actor in the running Rapier world and notifies
   * attached views immediately (SPEC §40.7).
   */
  addResident(spec: ResidentSpec): { position: Vec3; unitId: string | null } {
    const unit = spec.unitId ? this.units.find((u) => u.id === spec.unitId) : undefined;
    const radius = spec.radius ?? DEFAULT_CAPSULE_RADIUS;
    const height = spec.height ?? (spec.eyeHeight ? spec.eyeHeight * 1.08 : 1.6);
    const defaultAsset = spec.avatarAsset
      ?? this.data.manifest.assets.find((asset) => asset.kind === 'vrm')?.id
      ?? null;

    if (this.sim.world.has(spec.actorId)) {
      const existingRes = this.residents.get(spec.actorId);
      const updatedRes: ResidentComponent = {
        characterId: spec.characterId,
        name: spec.name,
        ...(spec.unitId ? { unitId: spec.unitId } : {}),
        ...(spec.vrmUrl ? { vrmUrl: spec.vrmUrl } : existingRes?.vrmUrl ? { vrmUrl: existingRes.vrmUrl } : {}),
        ...(spec.height !== undefined ? { height: spec.height } : existingRes?.height !== undefined ? { height: existingRes.height } : {}),
        ...(spec.eyeHeight !== undefined ? { eyeHeight: spec.eyeHeight } : existingRes?.eyeHeight !== undefined ? { eyeHeight: existingRes.eyeHeight } : {}),
        driver: spec.driver ?? existingRes?.driver ?? 'external',
      };
      this.residents.set(spec.actorId, updatedRes);
      const existingInteractable = this.sim.world.get<Interactable>(spec.actorId, 'interactable');
      if (existingInteractable) {
        existingInteractable.label = spec.name;
      }
      if (spec.position) {
        this.teleportActor(spec.actorId, spec.position, spec.yaw);
      } else if (unit && existingRes?.unitId !== spec.unitId) {
        this.teleportActor(spec.actorId, unit.spawn, spec.yaw ?? 0);
      } else if (this.views.size > 0) {
        this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
      }
      const transform = this.sim.world.get<Transform>(spec.actorId, 'transform');
      return {
        position: transform ? [...transform.position] as Vec3 : [0, 0, 0],
        unitId: updatedRes.unitId ?? null,
      };
    }

    let pos: Vec3;
    if (spec.position) {
      pos = [...spec.position] as Vec3;
    } else if (unit) {
      pos = [...unit.spawn] as Vec3;
    } else {
      const ctrl = this.controlled ? this.sim.world.get<Transform>(this.controlled, 'transform') : undefined;
      pos = ctrl ? [ctrl.position[0] + 1.5, ctrl.position[1], ctrl.position[2]] : [0, 0.02, 0];
    }

    const resident: ResidentComponent = {
      characterId: spec.characterId,
      name: spec.name,
      ...(spec.unitId ? { unitId: spec.unitId } : {}),
      ...(spec.vrmUrl ? { vrmUrl: spec.vrmUrl } : {}),
      ...(spec.height !== undefined ? { height: spec.height } : {}),
      ...(spec.eyeHeight !== undefined ? { eyeHeight: spec.eyeHeight } : {}),
      driver: spec.driver ?? 'external',
    };
    const components: Record<string, unknown> = {
      transform: { position: pos, yaw: spec.yaw ?? 0 } satisfies Transform,
      locomotion: newLocomotion(),
      actionQueue: { items: [] } satisfies ActionQueue,
      conversation: null,
      capsule: { radius, height } satisfies Capsule,
      interactable: { label: spec.name, verbs: ['talk'], range: 2.8, uses: 0 } satisfies Interactable,
      ...(defaultAsset ? { avatar: { asset: defaultAsset } satisfies Avatar } : {}),
    };
    this.sim.spawnFromData(spec.actorId, components);
    this.residents.set(spec.actorId, resident);
    this.sim.physics?.addCapsule(spec.actorId, pos, radius, height);
    if (this.views.size > 0) {
      this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
    }
    return { position: pos, unitId: resident.unitId ?? null };
  }

  /** Despawns a dynamic resident actor and removes its Rapier capsule (SPEC §40.7). */
  removeResident(actorId: string): boolean {
    if (!this.sim.world.has(actorId)) return false;
    this.residents.delete(actorId);
    this.presentations.delete(actorId);
    this.sim.physics?.removeBody(actorId);
    this.sim.world.despawn(actorId);
    if (this.views.size > 0) {
      this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
    }
    return true;
  }

  /** Teleports an actor (including the user's walking avatar for `user.arrive`) safely. */
  teleportActor(actorId: string, position: Vec3, yaw?: number): boolean {
    const transform = this.sim.world.get<Transform>(actorId, 'transform');
    if (!transform) return false;
    transform.position = [position[0], position[1], position[2]];
    transform.teleportSeq = (transform.teleportSeq ?? 0) + 1;
    if (yaw !== undefined) transform.yaw = yaw;
    const locomotion = this.sim.world.get<Locomotion>(actorId, 'locomotion');
    if (locomotion) {
      locomotion.speed = 0;
      locomotion.mode = 'idle';
      locomotion.input = [0, 0];
      locomotion.path = [];
    }
    const queue = this.sim.world.get<ActionQueue>(actorId, 'actionQueue');
    if (queue) queue.items = [];
    const capsule = this.sim.world.get<Capsule>(actorId, 'capsule');
    if (capsule && this.sim.physics) {
      this.sim.physics.removeBody(actorId);
      this.sim.physics.addCapsule(actorId, transform.position, capsule.radius, capsule.height);
    }
    if (actorId === this.controlled && yaw !== undefined) {
      const ctrl = controlOf(this.sim.world);
      if (ctrl) ctrl.lookYaw = yaw;
    }
    if (this.views.size > 0) {
      this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
    }
    return true;
  }

  /** Applies a YuriOS §4 presentation op onto a resident actor and pushes to attached views. */
  applyPresentation(actorId: string, op: string, params: Record<string, unknown> = {}): boolean {
    if (!this.sim.world.has(actorId)) return false;
    const existing = this.presentations.get(actorId);
    const pres: ActorPresentation = existing ? clonePresentation(existing) : { seq: 0 };
    pres.seq += 1;

    switch (op) {
      case 'expression': {
        const name = typeof params['name'] === 'string' ? params['name'] : 'neutral';
        const intensity = typeof params['intensity'] === 'number' ? Math.max(0, Math.min(1, params['intensity'])) : 1;
        const resetMs = typeof params['reset_ms'] === 'number' ? Math.max(0, Math.round(params['reset_ms'])) : 3000;
        pres.expression = { name, intensity, resetMs, seq: pres.seq };
        break;
      }
      case 'expression_raw': {
        const raw = params['values'];
        if (raw && typeof raw === 'object') {
          const next: Record<string, number> = { ...(pres.expressionRaw ?? {}) };
          for (const [k, v] of Object.entries(raw as Record<string, unknown>)) {
            if (typeof v === 'number' && Number.isFinite(v)) next[k] = Math.max(0, Math.min(1, v));
          }
          pres.expressionRaw = next;
        }
        break;
      }
      case 'look_at': {
        const next: NonNullable<ActorPresentation['lookAt']> = {};
        if (params['mode'] === 'camera' || params['mode'] === 'none') next.mode = params['mode'];
        if (typeof params['entity'] === 'string' && params['entity']) next.entity = params['entity'];
        if (typeof params['anchor'] === 'string' && params['anchor']) next.anchor = params['anchor'];
        const target = params['target'];
        if (Array.isArray(target) && target.length === 3 && typeof target[0] === 'number' && typeof target[1] === 'number' && typeof target[2] === 'number') {
          next.target = [target[0], target[1], target[2]];
        } else if (target && typeof target === 'object') {
          const tObj = target as Record<string, unknown>;
          if (typeof tObj['x'] === 'number' && typeof tObj['y'] === 'number' && typeof tObj['z'] === 'number') {
            next.target = [tObj['x'], tObj['y'], tObj['z']];
          }
        }
        pres.lookAt = next;
        break;
      }
      case 'bone': {
        const name = typeof params['name'] === 'string' ? params['name'] : '';
        const euler = params['euler'];
        if (name && euler && typeof euler === 'object') {
          const eObj = euler as Record<string, unknown>;
          const x = typeof eObj['x'] === 'number' ? eObj['x'] : 0;
          const y = typeof eObj['y'] === 'number' ? eObj['y'] : 0;
          const z = typeof eObj['z'] === 'number' ? eObj['z'] : 0;
          pres.bones = { ...(pres.bones ?? {}), [name]: [x, y, z] };
        }
        break;
      }
      case 'bone_reset': {
        const name = typeof params['name'] === 'string' ? params['name'] : '';
        if (!name) {
          pres.bones = {};
        } else if (pres.bones) {
          const next = { ...pres.bones };
          delete next[name];
          pres.bones = next;
        }
        break;
      }
      case 'mouth': {
        const value = typeof params['value'] === 'number' ? Math.max(0, Math.min(1, params['value'])) : 0;
        pres.mouth = value;
        break;
      }
      case 'material_color': {
        const material = typeof params['material'] === 'string' ? params['material'] : '';
        const color = typeof params['color'] === 'string' ? params['color'] : '';
        if (material && color) {
          pres.materialColors = { ...(pres.materialColors ?? {}), [material]: color };
        }
        break;
      }
      case 'animation': {
        const url = typeof params['url'] === 'string' ? params['url'] : '';
        if (url) {
          pres.animation = {
            url,
            loop: params['loop'] !== false,
            fadeIn: typeof params['fadeIn'] === 'number' ? Math.max(0, params['fadeIn']) : 0.3,
            seq: pres.seq,
          };
        }
        break;
      }
      case 'load_model': {
        const url = typeof params['url'] === 'string' ? params['url'] : '';
        const res = this.residents.get(actorId);
        if (url && res) {
          res.vrmUrl = url;
        }
        break;
      }
      default:
        break;
    }

    this.presentations.set(actorId, pres);
    if (this.views.size > 0) {
      this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
    }
    return true;
  }

  get droppedSteps(): number {
    return this.clock.droppedSteps;
  }

  /** Starts real-time ticking. Time spent paused does not build up. */
  start(now: () => number = () => performance.now()): void {
    if (this.timer) return;
    this.lastAdvance = now();
    this.timer = setInterval(() => {
      const current = now();
      this.advance(current - this.lastAdvance);
      this.lastAdvance = current;
    }, Math.max(1, Math.floor(this.sim.stepMs / 2)));
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  advance(elapsedMs: number): number {
    if (this.paused || this.reloading) return 0;
    const steps = this.clock.advance(elapsedMs);
    for (let i = 0; i < steps; i++) this.runTick();
    return steps;
  }

  pause(): void {
    this.paused = true;
    this.clock.reset();
  }

  resume(): void {
    this.paused = false;
    this.clock.reset();
  }

  /** Advances an exact number of ticks. Requires a paused world, so nothing else moves it. */
  stepTicks(count: number): void {
    if (!this.paused) throw new Error('Pause the world before stepping it');
    for (let i = 0; i < count; i++) this.runTick();
  }

  async reset(seed = this.seed): Promise<void> {
    const previous = this.sim;
    this.sim = await createSimulation(this.data, seed, undefined, this.personaBound);
    this.seed = seed;
    previous.physics?.dispose();
    this.clock = new FixedStepClock(this.sim.stepMs);
    this.lastKeys = [];
    this.broadcast({ type: 'snapshot', snapshot: snapshotOf(this.sim) });
  }

  /** The whole world as plain data. Restoring it continues exactly as if never interrupted. */
  checkpoint(): SaveFile {
    const { tick, rng, actionCounter, eventSeq, pendingCommands, entities } = this.sim.serialize();
    return {
      formatVersion: SAVE_FORMAT_VERSION,
      projectId: this.data.project.id,
      sceneId: this.data.scene.id,
      packages: { ...this.sim.packageVersions },
      savedAt: new Date().toISOString(),
      tick,
      rng,
      actionCounter,
      eventSeq,
      pendingCommands,
      entities,
    };
  }

  /** Replaces the running world, or throws SaveError and leaves it untouched. */
  async restore(raw: unknown): Promise<void> {
    // Checked before the rest, because a newer save may hold fields this engine has never heard of.
    const newer = newerFormat(raw, SAVE_FORMAT_VERSION, 'formatVersion');
    if (newer !== null) throw new SaveError('FUTURE_SAVE', newerSaveMessage(newer));
    const parsed = validate(SaveFile, raw);
    if (!parsed.ok) throw new SaveError('INVALID_SAVE', parsed.errors.join('; '));
    const save = parsed.value;
    if (save.projectId !== this.data.project.id) throw new SaveError('WRONG_PROJECT', `Save belongs to project ${save.projectId}, not ${this.data.project.id}`);
    if (save.sceneId !== this.data.scene.id) throw new SaveError('WRONG_SCENE', `Save belongs to scene ${save.sceneId}, not ${this.data.scene.id}`);
    for (const [id, version] of Object.entries(this.sim.packageVersions)) {
      const saved = save.packages[id];
      if (saved === undefined) throw new SaveError('PACKAGE_MISMATCH', `Save was made without package ${id}`);
      if (saved.split('.')[0] !== version.split('.')[0]) throw new SaveError('PACKAGE_MISMATCH', `Save used ${id} ${saved}, this build has ${version}`);
    }

    let next: Simulation;
    try {
      next = await createSimulation(this.data, this.seed, save, this.personaBound);
    } catch (error) {
      throw new SaveError('INVALID_SAVE', (error as Error).message);
    }
    const previous = this.sim;
    this.sim = next;
    previous.physics?.dispose();
    this.clock = new FixedStepClock(this.sim.stepMs);
    this.lastKeys = [...(controlOf(this.sim.world)?.keys ?? [])];
    this.broadcast({ type: 'snapshot', snapshot: snapshotOf(this.sim) });
  }

  submit(command: Command): void {
    this.sim.submit(command);
  }

  outcome(requestId: string): CommandOutcome | undefined {
    return this.sim.outcome(requestId);
  }

  eventsSince(seq: number): SimEvent[] {
    return this.sim.eventsSince(seq);
  }

  snapshot(): WorldSnapshot {
    return snapshotOf(this.sim, this.residents, this.presentations);
  }

  /** The one path from held keys to movement, for browser keyboards and agents alike. */
  applyKeys(keys: readonly InputKey[]): void {
    if (!this.controlled) return;
    const unchanged = keys.length === this.lastKeys.length && keys.every((key) => this.lastKeys.includes(key));
    this.lastKeys = [...keys];
    if (!unchanged) this.sim.submit({ type: 'Input', keys: [...keys] });
  }

  attachView(send: (message: HostToView) => void): ViewConnection {
    const id = `view-${++this.counter}`;
    const view: AttachedView = { id, send };
    this.views.set(id, view);
    this.viewFreecam.set(id, false);
    send(this.welcome());
    this.notifyViewChange();
    return {
      id,
      receive: (raw) => this.receiveFromView(id, raw),
      detach: () => this.detachView(id),
    };
  }

  viewStats(): ViewStats | null {
    for (const id of this.views.keys()) {
      const stats = this.stats.get(id);
      if (stats) return stats;
    }
    return null;
  }

  /** Asks the first attached view for a rendered frame. A headless world has none to give. */
  capture(): Promise<CaptureOutcome> {
    const view = this.views.values().next().value as AttachedView | undefined;
    if (!view) return Promise.reject(new Error('NO_VIEW: no view is attached to render a capture'));
    const id = `capture-${++this.counter}`;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pendingCaptures.delete(id);
        reject(new Error('CAPTURE_TIMEOUT: the view did not return a capture'));
      }, this.captureTimeoutMs);
      this.pendingCaptures.set(id, { resolve, reject, timer, viewId: view.id });
      view.send({ type: 'capture.request', id });
    });
  }

  /** The whole world as data. `nav` adds the walkable grid, which is large. */
  inspect(nav = false): Inspection {
    return {
      tick: this.sim.tick,
      paused: this.paused,
      entities: this.sim.serialize().entities as Inspection['entities'],
      events: this.sim.eventsSince(0).slice(-INSPECT_EVENTS) as Inspection['events'],
      ...(nav ? { nav: this.sim.navigation?.describeGrid?.() ?? null } : {}),
    };
  }

  tickTiming(): TickTiming {
    const sorted = [...this.tickWork].sort((a, b) => a - b);
    const at = (fraction: number) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * fraction))] ?? 0;
    return { p50: at(0.5), p95: at(0.95), max: sorted.at(-1) ?? 0, samples: sorted.length };
  }

  dispose(): void {
    this.stop();
    for (const id of [...this.views.keys()]) this.detachView(id);
    this.sim.physics?.dispose();
  }

  private runTick(): void {
    const started = performance.now();
    this.sim.step();
    this.tickWork.push(performance.now() - started);
    if (this.tickWork.length > 1200) this.tickWork.shift();
    for (const listener of this.tickListeners) listener(this.sim.tick);
    if (this.views.size > 0 && this.sim.tick % this.snapshotEvery === 0) {
      this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
    }
  }

  /** Shows every view the current state, for a caller stepping a paused world. */
  publish(): void {
    this.broadcast({ type: 'snapshot', snapshot: this.snapshot() });
  }

  private broadcast(message: HostToView): void {
    for (const view of this.views.values()) view.send(message);
  }

  private detachView(id: string): void {
    this.views.delete(id);
    this.viewFreecam.delete(id);
    this.stats.delete(id);
    for (const [captureId, pending] of this.pendingCaptures) {
      if (pending.viewId !== id) continue;
      clearTimeout(pending.timer);
      this.pendingCaptures.delete(captureId);
      pending.reject(new Error('NO_VIEW: the view left before returning a capture'));
    }
    this.notifyViewChange();
  }

  private receiveFromView(id: string, raw: unknown): void {
    const result = validate(ViewToHost, raw);
    if (!result.ok) {
      this.protocolErrors += 1;
      this.views.get(id)?.send({ type: 'error', code: 'INVALID_MESSAGE', message: result.errors.join('; ') });
      return;
    }
    const message = result.value;
    if (message.type === 'input') this.applyKeys(message.keys);
    else if (message.type === 'view.state') {
      const prev = this.viewFreecam.get(id) === true;
      if (prev !== message.freecam) {
        this.viewFreecam.set(id, message.freecam);
        this.notifyViewChange();
      }
    }
    else if (message.type === 'stats') this.stats.set(id, message.stats);
    else if (message.type === 'inspect.request' || message.type === 'inspect.control') {
      if (!this.inspectionEnabled) {
        this.protocolErrors += 1;
        this.views.get(id)?.send({ type: 'error', code: 'INSPECTION_DISABLED', message: 'This world does not allow inspection' });
      } else if (message.type === 'inspect.request') {
        this.views.get(id)?.send({ type: 'inspect.result', id: message.id, inspection: this.inspect(message.nav) });
      } else {
        if (message.action === 'pause') this.pause();
        else if (message.action === 'resume') this.resume();
        else if (this.paused) {
          this.stepTicks(message.ticks ?? 1);
          // Snapshots normally skip ticks, but a step must always show its result.
          this.broadcast({ type: 'snapshot', snapshot: snapshotOf(this.sim) });
        }
      }
    } else if (message.type === 'edit.request') {
      const fail = (code: string, text: string) => this.views.get(id)?.send({ type: 'edit.result', id: message.id, ok: false, code, message: text });
      if (!this.editor) {
        this.protocolErrors += 1;
        fail('EDITING_DISABLED', 'This world does not allow editing');
      } else {
        this.editor.run(message.call).then(
          (outcome) => this.views.get(id)?.send({ type: 'edit.result', id: message.id, ok: true, outcome }),
          (error: Error & { code?: string }) => fail(error.code ?? 'EDIT_FAILED', error.message),
        );
      }
    } else if (message.type === 'asset.request') {
      const reply = (result: AssetResult) => this.views.get(id)?.send(result);
      if (!this.assets) {
        this.protocolErrors += 1;
        reply({ type: 'asset.result', id: message.id, ok: false, code: 'GENERATION_DISABLED', message: 'This world does not run generation jobs' });
      } else {
        const assets = this.assets;
        const { call } = message;
        Promise.resolve().then((): unknown => {
          switch (call.action) {
            case 'generate': return assets.submit(call.request);
            case 'cancel': return assets.cancel(call.job);
            case 'status': return call.job ? assets.status(call.job) : { jobs: assets.list() };
            case 'describe': return assets.describe(call.assets, call.changes);
            case 'usage': return assets.usage();
            case 'delete': return assets.remove(call.assets);
            case 'deleted': return assets.deleted().then((deleted) => ({ deleted }));
            case 'restore': return assets.restore(call.entry);
          }
        }).then(
          (result) => reply({ type: 'asset.result', id: message.id, ok: true, result }),
          (error: Error & { code?: string }) => reply({ type: 'asset.result', id: message.id, ok: false, code: error.code ?? 'JOB_FAILED', message: error.message }),
        );
      }
    } else if (message.type === 'save.request') {
      this.views.get(id)?.send({ type: 'save.result', id: message.id, save: this.checkpoint() });
    } else if (message.type === 'load.request') {
      if (this.personaBound) {
        this.protocolErrors += 1;
        this.views.get(id)?.send({ type: 'load.result', id: message.id, error: 'REWIND_DISABLED: cannot reload saves on a persona-bound world' });
      } else {
        this.restore(message.save).then(
          () => this.views.get(id)?.send({ type: 'load.result', id: message.id }),
          (error: unknown) => this.views.get(id)?.send({ type: 'load.result', id: message.id, error: (error as Error).message }),
        );
      }
    } else if (message.type === 'command') {
      if (this.personaBound && (message.command.type === 'RestoreCheckpoint' || message.command.type === 'SetTime' || message.command.type === 'SetWeather')) {
        this.protocolErrors += 1;
        this.views.get(id)?.send({ type: 'error', code: 'COMMAND_NOT_ALLOWED', message: `Persona-bound world refuses ${message.command.type}` });
      } else if (VIEW_COMMANDS.has(message.command.type)) this.sim.submit(message.command);
      else {
        this.protocolErrors += 1;
        this.views.get(id)?.send({ type: 'error', code: 'COMMAND_NOT_ALLOWED', message: `A view cannot send ${message.command.type}` });
      }
    }
    else {
      const pending = this.pendingCaptures.get(message.id);
      if (!pending || pending.viewId !== id) return;
      clearTimeout(pending.timer);
      this.pendingCaptures.delete(message.id);
      if (message.error) pending.reject(new Error(`CAPTURE_FAILED: ${message.error}`));
      else pending.resolve({ ...message, viewId: id });
    }
  }
}

/** A link for a world that runs in the same page as its view. */
export function createLocalLink(host: WorldHost): SimulationLink {
  const listeners: Array<(message: HostToView) => void> = [];
  const closers: Array<() => void> = [];
  const backlog: HostToView[] = [];
  const connection = host.attachView((message) => {
    if (listeners.length === 0) backlog.push(message);
    for (const listener of listeners) listener(message);
  });
  return {
    send: (message) => connection.receive(message),
    onMessage(listener) {
      listeners.push(listener);
      for (const message of backlog.splice(0)) listener(message);
    },
    onClose: (listener) => closers.push(listener),
    close() {
      connection.detach();
      for (const closer of closers) closer();
    },
  };
}

export type { AssetEntry };
