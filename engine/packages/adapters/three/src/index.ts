import { DEFAULT_ART_PROFILE, type ArtProfile, type NavGridInfo, type SceneLight, type SceneModel, type SceneUnit, type StaticBox, type Structures, type SurfaceMaterial, type Vec3 } from '@yuri3d/schema';
import { DropIndex } from './drop-index.ts';
import { RoomVisibility } from './room-visibility.ts';
import { ShadowCache } from './shadow-cache.ts';
import { structureParts } from '@yuri3d/structures';
import * as THREE from 'three';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { CinematicPipeline } from './cinematic.ts';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { BATCHED_LAYER, StaticBatches, freezeTransforms } from './static-batches.ts';
export { catWorldFromScene, ProceduralCat, type CatPerson, type CatPlace, type CatWeather, type CatWorld, type ProceduralCatOptions, type SurfaceProbe } from './cat/index.ts';

export interface RenderInfo {
  drawCalls: number;
  triangles: number;
  textures: number;
  geometries: number;
}

export interface StagePose {
  position: Vec3;
  target: Vec3;
  fov: number;
}

/** A pickable actor, as a box from its feet up. */
export interface PickVolume {
  id: string;
  position: Vec3;
  radius: number;
  height: number;
}

export interface PickResult {
  id: string;
  point: Vec3;
}

export interface CameraInfo {
  position: Vec3;
  target: Vec3;
  fov: number;
}

const FOLLOW_OFFSET = new THREE.Vector3(0, 2.1, 5.2);
/**
 * Rendered frames between shadow map updates, by default. A skipped update leaves every shadow one
 * frame behind what casts it. That is invisible from the life-sim camera's distance, but close
 * behind a walking character it makes her own shadows jump every other frame.
 */
const SHADOW_CADENCE = 2;
/** Layers the VRM SDK's first-person setup uses. */
export const FIRST_PERSON_ONLY_LAYER = 9;
export const THIRD_PERSON_ONLY_LAYER = 10;
const CUTAWAY_OPACITY = 0.18;
/** A structure surface with no material. */
const STRUCTURE_COLOR = '#d9d4c7';
/** Boxes below this height never hide anything, so they are not cut away. */
const CUTAWAY_MIN_TOP = 0.6;
/** Warm, like indoor bulbs. */
const ROOM_LIGHT_COLOR = '#fff1dc';
/** About as bright on the floor under it as the sun adds outdoors, so a room is not a cave. */
const ROOM_LIGHT_FLOOR_LUX = 1.2;
/** Every light costs every lit pixel, so a big house shares out a few. */
const MAX_ROOM_LIGHTS = 8;
/**
 * Fixed-size WebGL light pool caps active shader lights so multi-storey towers never
 * compile 24-light PBR/MToon shaders (which stalls ANGLE/GLSL for tens of seconds) and
 * never toggle `light.visible` mid-walk (which causes flicker and shader recompiles).
 */
const MAX_POOLED_POINT_LIGHTS = 4;
const MAX_POOLED_SPOT_LIGHTS = 1;
const ROOM_LIGHT_SPACING = 3;
/** Default room height fallback when an upper-storey ceiling has no matching walls or floor. */
const DEFAULT_UPPER_ROOM_HEIGHT = 3;
/** Spatial cell size (m) for grouping instanced furniture so neighboring units and storeys frustum-cull cleanly. */
const MODEL_CELL_XZ_M = 8;
const MODEL_CELL_Y_M = 3.2;
/** How far the sun sits from the point it follows. */
const SUN_DISTANCE = Math.hypot(6, 16, 8);
const BOX_CORNERS = [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1], [0, 1, 0], [1, 1, 0], [1, 1, 1], [0, 1, 1]] as const;
const BOX_EDGES = [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]].map(([a, b]) => [BOX_CORNERS[a!]!, BOX_CORNERS[b!]!] as const);
const GROUND_PLANE = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
const COLLIDER_COLOR = '#35e0ff';
const INVISIBLE_COLLIDER_COLOR = '#ffb020';
const SELECTION_COLOR = '#ffffff';
const CLOSED_CELL_COLOR = '#ff3b4e';
const NAV_OVERLAY_HEIGHT = 0.04;
const TONE_MAPPING: Record<ArtProfile['toneMapping'], THREE.ToneMapping> = {
  none: THREE.NoToneMapping,
  neutral: THREE.NeutralToneMapping,
  aces: THREE.ACESFilmicToneMapping,
  agx: THREE.AgXToneMapping,
};

/** Materials from a project's library, and where their textures are, for painting boxes. */
export interface MaterialLibrary {
  materials: Readonly<Record<string, SurfaceMaterial>>;
  urlOf: (asset: string) => string | undefined;
  onLoadError?: (message: string) => void;
}

/**
 * The size in metres each face of a three.js box spans, in its face order (+x, -x, +y, -y, +z, -z)
 * and as (along u, along v), so a texture on a box tiles by metres the way it does on a wall.
 */
export function boxFaceSizes(size: Vec3): [number, number][] {
  const [w, h, d] = size;
  return [[d, h], [d, h], [w, d], [w, d], [w, h], [w, h]];
}

const unitHash = (n: number) => {
  const h = Math.imul((n | 0) ^ 0x9e3779b9, 0x85ebca6b);
  return ((h ^ (h >>> 13)) >>> 0) / 4294967296;
};

/**
 * A flickering light's share of its intensity at a moment: a slow hum, a faster buzz and now and
 * then a short dip, as a tired tube does. Between `1 - amount` and 1. Presentation only.
 */
export function flickerLevel(seconds: number, phase: number, amount: number): number {
  const hum = 0.5 + 0.5 * Math.sin(seconds * 2.1 + phase);
  const buzz = 0.5 + 0.5 * Math.sin(seconds * 17.3 + phase * 3.7);
  const dip = unitHash(Math.floor(seconds * 6 + phase * 10)) > 0.93 ? 1 : 0;
  return 1 - amount * Math.min(1, 0.25 * hum + 0.15 * buzz + 0.6 * dip);
}

/** One step of depth slope and two of the buffer's least steps: a millimetre or so at 20 m, under any trim's stand-off. */
export const WALL_DEPTH_OFFSET = { factor: 1, units: 2 } as const;

/**
 * Sets a wall a hair back in the depth buffer, so a box laid in its plane draws over it. Boxes are what
 * a scene dresses its walls with — a slab running into one, a frame, a door, a skirting — and a face of
 * one in a wall's plane fought the wall for the same pixels: which won changed with the angle, or with
 * the order the cutaway drew them in, and the surface flickered between their two textures.
 */
export function yieldToBoxes(material: THREE.Material): void {
  material.polygonOffset = true;
  material.polygonOffsetFactor = WALL_DEPTH_OFFSET.factor;
  material.polygonOffsetUnits = WALL_DEPTH_OFFSET.units;
}

/** A material from the library as three.js draws it. A textured material glows in its texture's colours. */
function libraryMaterial(authored: SurfaceMaterial | undefined, map: THREE.Texture | null, transparent: boolean, fallback: string): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({
    color: authored?.color ?? fallback,
    roughness: authored?.roughness ?? 0.9,
    metalness: authored?.metalness ?? 0,
    map,
    transparent,
  });
  if (authored?.emissive) {
    material.emissive.set(authored.emissive);
    material.emissiveIntensity = authored.emissiveIntensity ?? 1;
    material.emissiveMap = map;
  }
  return material;
}

export interface RoomLight {
  id: string;
  position: Vec3;
  color: string;
  intensity: number;
  distance: number;
}

function roomFloorElevation(structures: Structures, minX: number, maxX: number, minZ: number, maxZ: number, ceilingY: number): number {
  const pad = 0.5;
  let floorY = -Infinity;
  for (const wall of structures.walls ?? []) {
    const base = wall.y ?? 0;
    const height = ceilingY - base;
    if (height <= 0.5 || height > 8) continue;
    const wMinX = Math.min(wall.from[0], wall.to[0]);
    const wMaxX = Math.max(wall.from[0], wall.to[0]);
    const wMinZ = Math.min(wall.from[1], wall.to[1]);
    const wMaxZ = Math.max(wall.from[1], wall.to[1]);
    if (wMaxX < minX - pad || wMinX > maxX + pad || wMaxZ < minZ - pad || wMinZ > maxZ + pad) continue;
    if (base > floorY) floorY = base;
  }
  for (const floor of structures.floors ?? []) {
    const base = floor.y ?? 0;
    const height = ceilingY - base;
    if (height <= 0.5 || height > 8) continue;
    let fMinX = Infinity, fMaxX = -Infinity, fMinZ = Infinity, fMaxZ = -Infinity;
    for (const [fx, fz] of floor.points) {
      if (fx < fMinX) fMinX = fx;
      if (fx > fMaxX) fMaxX = fx;
      if (fz < fMinZ) fMinZ = fz;
      if (fz > fMaxZ) fMaxZ = fz;
    }
    if (fMaxX < minX - pad || fMinX > maxX + pad || fMaxZ < minZ - pad || fMinZ > maxZ + pad) continue;
    if (base > floorY) floorY = base;
  }
  if (Number.isFinite(floorY)) return floorY;
  return ceilingY <= 6 ? 0 : ceilingY - DEFAULT_UPPER_ROOM_HEIGHT;
}

interface PooledPointSource {
  id: string;
  position: Vec3;
  color: THREE.Color;
  baseIntensity: number;
  range: number;
  isRoomLight: boolean;
  flicker?: { phase: number; amount: number };
}

interface PooledSpotSource {
  id: string;
  position: Vec3;
  target: Vec3;
  color: THREE.Color;
  baseIntensity: number;
  range: number;
  angleRad: number;
  penumbra: number;
  shadows: boolean;
  flicker?: { phase: number; amount: number };
}

function smoothFade(value: number, edge0: number, edge1: number): number {
  if (value <= edge0) return 1;
  if (value >= edge1) return 0;
  const t = (value - edge0) / (edge1 - edge0);
  return 1 - t * t * (3 - 2 * t);
}

/**
 * The lights under ceilings: one to four per ceiling on a grid about 3 m apart, just below it, and
 * no shadows. They reach a little past the room, so little light leaks through its walls.
 */
export function roomLights(structures: Structures, maxLights = MAX_ROOM_LIGHTS): RoomLight[] {
  const litCeilings = (structures.ceilings ?? []).filter((ceiling) => ceiling.light !== false);
  // Multi-unit towers have many lit rooms; place two gentle bulbs down long rooms (one in short ones)
  // so apartments are evenly lit from doorway to window without harsh single-point ceiling glare.
  const multiRoom = litCeilings.length > 4;
  const lights: RoomLight[] = [];
  for (const ceiling of litCeilings) {
    const options = typeof ceiling.light === 'object' ? ceiling.light : {};
    const xs = ceiling.points.map((point) => point[0]);
    const zs = ceiling.points.map((point) => point[1]);
    const [minX, maxX, minZ, maxZ] = [Math.min(...xs), Math.max(...xs), Math.min(...zs), Math.max(...zs)];
    const spanX = maxX - minX;
    const spanZ = maxZ - minZ;
    const columns = multiRoom ? (spanX > 12 ? 2 : 1) : Math.min(2, Math.max(1, Math.round(spanX / ROOM_LIGHT_SPACING)));
    const rows = multiRoom ? (spanZ > 10 ? 2 : 1) : Math.min(2, Math.max(1, Math.round(spanZ / ROOM_LIGHT_SPACING)));
    const ceilingY = ceiling.y ?? 2.6;
    const dropFromCeiling = multiRoom ? 0.55 : 0.3;
    const y = Math.max(0.5, ceilingY - dropFromCeiling);
    const floorY = roomFloorElevation(structures, minX, maxX, minZ, maxZ, ceilingY);
    const drop = Math.max(0.5, y - (floorY + 0.02));
    const reach = Math.hypot(spanX / columns, spanZ / rows, drop) + 1;
    for (let row = 0; row < rows; row++) {
      for (let column = 0; column < columns; column++) {
        lights.push({
          id: `${ceiling.id}-light-${row * columns + column + 1}`,
          position: [minX + ((column + 0.5) * spanX) / columns, y, minZ + ((row + 0.5) * spanZ) / rows],
          color: options.color ?? ROOM_LIGHT_COLOR,
          intensity: ROOM_LIGHT_FLOOR_LUX * drop * drop * (options.intensity ?? 1),
          distance: reach,
        });
      }
    }
  }
  return Number.isFinite(maxLights) ? lights.slice(0, maxLights) : lights;
}

const _snapBack = new THREE.Vector3();
const _snapRight = new THREE.Vector3();
const _snapUp = new THREE.Vector3();
const _snapAxisY = new THREE.Vector3(0, 1, 0);

/**
 * Moves a shadow light's target to the nearest whole shadow-map texel, measured across the light's
 * view. A light that slides by part of a texel each frame makes every shadow edge crawl.
 * `toLight` points from the target to the light, and `texel` is the width one texel covers.
 */
export function snapToShadowTexels(target: THREE.Vector3, toLight: THREE.Vector3, texel: number, out = new THREE.Vector3()): THREE.Vector3 {
  // The same axes Object3D.lookAt gives the shadow camera, which looks down -toLight with +y up.
  _snapBack.copy(toLight).normalize();
  _snapRight.crossVectors(_snapAxisY, _snapBack);
  if (_snapRight.lengthSq() < 1e-12) _snapRight.set(1, 0, 0);
  _snapRight.normalize();
  _snapUp.crossVectors(_snapBack, _snapRight);
  const across = target.dot(_snapRight);
  const along = target.dot(_snapUp);
  out.copy(target)
    .addScaledVector(_snapRight, Math.round(across / texel) * texel - across)
    .addScaledVector(_snapUp, Math.round(along / texel) * texel - along);
  return out;
}

/** Line segments along each box's edges, as x, y, z triples. */
export function boxEdgePositions(boxes: readonly Pick<StaticBox, 'center' | 'halfExtents'>[]): Float32Array {
  const out = new Float32Array(boxes.length * BOX_EDGES.length * 6);
  let at = 0;
  for (const { center, halfExtents } of boxes) {
    for (const [a, b] of BOX_EDGES) {
      for (const corner of [a, b]) {
        for (let axis = 0; axis < 3; axis++) out[at++] = center[axis]! + (corner[axis]! ? halfExtents[axis]! : -halfExtents[axis]!);
      }
    }
  }
  return out;
}

/** Two triangles per run of closed cells in a row, as x, y, z triples at height `y`. */
export function closedCellPositions(nav: NavGridInfo, y: number): Float32Array {
  const out: number[] = [];
  for (let row = 0; row < nav.depth; row++) {
    let start = -1;
    for (let column = 0; column <= nav.width; column++) {
      const closed = column < nav.width && nav.open[row * nav.width + column] === '0';
      if (closed && start < 0) start = column;
      if (!closed && start >= 0) {
        const x0 = nav.originX + start * nav.cellSize;
        const x1 = nav.originX + column * nav.cellSize;
        const z0 = nav.originZ + row * nav.cellSize;
        const z1 = z0 + nav.cellSize;
        out.push(x0, y, z0, x0, y, z1, x1, y, z1, x0, y, z0, x1, y, z1, x1, y, z0);
        start = -1;
      }
    }
  }
  return new Float32Array(out);
}

export interface MaterialInfo {
  name: string;
  type: string;
  color: string | null;
  transparent: boolean;
  textures: number;
  outline: boolean;
}

/** Every texture the meshes under `root` are drawn with. */
function texturesOf(root: THREE.Object3D): Set<THREE.Texture> {
  const textures = new Set<THREE.Texture>();
  const collect = (value: unknown) => {
    if ((value as THREE.Texture | null)?.isTexture) textures.add(value as THREE.Texture);
  };
  root.traverse((child) => {
    const mesh = child as THREE.Mesh;
    if (!mesh.isMesh) return;
    for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
      Object.values(material).forEach(collect);
      // A shader material, such as a VRM's, keeps its textures in its uniforms.
      for (const uniform of Object.values((material as THREE.ShaderMaterial).uniforms ?? {})) collect(uniform.value);
    }
  });
  return textures;
}

/** What an object is drawn with, for an inspector. Each distinct material is listed once. */
export function describeMaterials(root: THREE.Object3D): MaterialInfo[] {
  const seen = new Map<string, MaterialInfo>();
  root.traverse((object) => {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh) return;
    for (const material of [mesh.material].flat()) {
      const record = material as unknown as Record<string, unknown> & { color?: THREE.Color; isOutline?: boolean; isMToonMaterial?: boolean; uniforms?: Record<string, { value: unknown }> };
      // MToon is a shader material, which keeps its textures in uniforms rather than as properties.
      const slots = [...Object.values(record), ...Object.values(record.uniforms ?? {}).map((uniform) => uniform.value)];
      const textures = new Set(slots.filter((value) => (value as THREE.Texture | null)?.isTexture)).size;
      const info = { name: material.name || '(unnamed)', type: record.isMToonMaterial ? 'MToon' : material.type, color: record.color ? `#${record.color.getHexString()}` : null, transparent: material.transparent, textures, outline: record.isOutline === true };
      seen.set(`${info.name}|${info.outline}|${info.type}|${info.color}`, info);
    }
  });
  return [...seen.values()];
}

export class ThreeStage {
  readonly renderer: THREE.WebGLRenderer;
  readonly scene = new THREE.Scene();
  readonly camera = new THREE.PerspectiveCamera(42, 1, 0.05, 200);
  private readonly target = new THREE.Vector3(0, 1, 0);
  private readonly followGoal = new THREE.Vector3();
  private frameIndex = 0;
  private readonly coldPrograms = new Set<THREE.Object3D>();
  private readonly warmGroup = new THREE.Group();
  private programsDirty = true;
  private programEnvironment?: THREE.Texture['mapping'];
  private shadowCadence = SHADOW_CADENCE;
  private readonly shadowCenter = new THREE.Vector3();
  readonly rooms = new RoomVisibility();
  readonly shadows: ShadowCache;
  private roomSource: { units: readonly SceneUnit[]; boxes: StaticBox[]; structures: Structures } | null = null;
  private roomModels = new Map<THREE.Object3D, THREE.Box3>();
  private hiddenByRoom = new Set<THREE.Object3D>();
  private readonly actorBounds = new THREE.Box3();
  private readonly frustum = new THREE.Frustum();
  private readonly projection = new THREE.Matrix4();
  private readonly sphere = new THREE.Sphere();
  private readonly shadowLight: THREE.DirectionalLight;
  private readonly ambientLight: THREE.HemisphereLight;
  private readonly sunOffset = new THREE.Vector3(6, 16, 8);
  /** How far the sun sits from the point its shadows centre on: further for a world's wider shadow area. */
  private sunDistance = SUN_DISTANCE;
  /** Set while a world drives the light, sky and fog, so an art profile only sets tone and shadows. */
  private worldLit = false;
  private readonly worldFog = new THREE.FogExp2('#9ab', 0.0005);
  /** Where a ray meets ground that is not the plane at zero, such as a world's terrain. */
  private groundProbe: ((origin: Vec3, direction: Vec3) => Vec3 | null) | null = null;
  private readonly placeholderGeometry = new THREE.CapsuleGeometry(0.25, 1, 4, 12);
  private readonly placeholderMaterial = new THREE.MeshStandardMaterial({ color: '#e0559a', transparent: true, opacity: 0.55 });
  private readonly staticMeshes: THREE.Mesh[] = [];
  private placedMeshes: THREE.Mesh[] = [];
  private readonly playRoot = new THREE.Group();
  private readonly playCache = new Map<string, Promise<THREE.Object3D>>();
  private playGeneration = 0;
  private groundPatches: THREE.InstancedMesh | null = null;
  private readonly modelRoot = new THREE.Group();
  /** Opaque instanced batches of cutaway-capable models, drawn whenever cutaway is off. */
  private readonly cutawayModelBatches = new THREE.Group();
  /** Individual transparent cutaway-capable models, shown only while cutaway is active. */
  private readonly cutawayModelSolos = new THREE.Group();
  /** Tall models that can stand between the camera and an actor, and so have their own materials. */
  private cutawayModels: { materials: THREE.Material[]; center: Vec3; halfExtents: Vec3 }[] = [];
  private readonly structureRoot = new THREE.Group();
  private structureDisposables: { dispose(): void }[] = [];
  private structureMeshes: THREE.Mesh[] = [];
  private cutawayWalls: { materials: THREE.Material[]; center: Vec3; halfExtents: Vec3 }[] = [];
  private ceilings: THREE.Object3D[] = [];
  private ceilingBounds: { minX: number; maxX: number; minZ: number; maxZ: number; y: number }[] = [];
  private readonly lightRoot = new THREE.Group();
  private scenePointSources: PooledPointSource[] = [];
  private roomPointSources: PooledPointSource[] = [];
  private sceneSpotSources: PooledSpotSource[] = [];
  private pointPool: THREE.PointLight[] = [];
  private spotPool: THREE.SpotLight[] = [];
  private cutawayActive = true;
  private pixelRatioScale = 1;
  private boxDisposables: { dispose(): void }[] = [];
  /** Draws through bloom while the art profile asks for it, and straight to the canvas otherwise. */
  private composer: { composer: EffectComposer; bloom: UnrealBloomPass } | null = null;
  private cinematic: CinematicPipeline | null = null;
  private readonly hazeColor = new THREE.Color();
  private gpu: string | null = null;
  /**
   * Loaded textures the GPU has not been sent yet, sent one a frame ahead of being drawn. Sent when
   * first drawn instead, a model's 2048 texture held the view still for 80 to 130 ms, and walking
   * through a furnished room brings its pieces into view one after another.
   */
  private readonly coldTextures = new Set<THREE.Texture>();
  private readonly size = new THREE.Vector2(1, 1);
  private roomEnvironment: THREE.Texture | null = null;
  private profile: ArtProfile = DEFAULT_ART_PROFILE;
  private modelDisposables: { dispose(): void }[] = [];
  private modelGeneration = 0;
  private totalModels = 0;
  private readonly debugRoot = new THREE.Group();
  private readonly debugLayers = new Map<string, THREE.Object3D & { geometry: THREE.BufferGeometry; material: THREE.Material }>();
  private readonly raycaster = new THREE.Raycaster();
  /** Floor-plan indexes of the models' triangles, for `surfaceBelow`. */
  private readonly meshDrops = new WeakMap<THREE.Mesh, DropIndex>();
  private readonly instanceDrops = new WeakMap<THREE.InstancedMesh, { boxes: THREE.Box3[]; indexes: (DropIndex | undefined)[] }>();
  private readonly surfaceMatrix = new THREE.Matrix4();
  private readonly pickPointer = new THREE.Vector2();
  private readonly pickBox = new THREE.Box3();
  private readonly pickHit = new THREE.Vector3();
  /** The boxes and structure pieces, batched by look for the cameras that fade nothing. */
  private readonly boxBatches: StaticBatches;
  private readonly structureBatches: StaticBatches;

  constructor(canvas: HTMLCanvasElement) {
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.autoUpdate = false;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.camera.layers.enable(THIRD_PERSON_ONLY_LAYER);
    this.raycaster.layers.enable(BATCHED_LAYER);
    this.boxBatches = new StaticBatches(this.scene, 'boxes', this.rooms, this.camera);
    this.structureBatches = new StaticBatches(this.scene, 'structures', this.rooms, this.camera);

    this.ambientLight = new THREE.HemisphereLight();
    this.scene.add(this.ambientLight);
    this.shadowLight = new THREE.DirectionalLight();
    // A tight depth range, because the bias is a share of it. The light sits about 19 m from its target.
    this.shadowLight.shadow.camera.near = 4;
    this.shadowLight.shadow.camera.far = 36;
    this.shadowLight.shadow.camera.left = -14;
    this.shadowLight.shadow.camera.right = 14;
    this.shadowLight.shadow.camera.top = 14;
    this.shadowLight.shadow.camera.bottom = -14;
    // About 0.6 cm. A larger bias removes the shadow of anything that close to the ground, which
    // leaves a gap under shoes and makes a character standing on the ground look like it floats.
    this.shadowLight.shadow.bias = -0.0002;
    this.structureRoot.name = 'structures';
    this.lightRoot.name = 'lights';
    // Several passes draw a bloomed frame, so the counts are reset once a frame rather than per pass.
    this.renderer.info.autoReset = false;
    this.scene.add(this.shadowLight, this.shadowLight.target, this.modelRoot, this.structureRoot, this.lightRoot, this.playRoot, this.debugRoot);
    this.shadows = new ShadowCache(this.renderer, this.scene, show => {
      this.boxBatches.showCasters(show);
      this.structureBatches.showCasters(show);
      for (const object of this.hiddenByRoom) object.visible = show;
    });
    this.applyArtProfile(DEFAULT_ART_PROFILE);
  }

  /** Call before adding materials where possible, because tone mapping and fog recompile shaders. */
  applyArtProfile(profile: ArtProfile): void {
    this.programsDirty = true;
    this.profile = profile;
    this.renderer.toneMapping = TONE_MAPPING[profile.toneMapping];
    this.renderer.toneMappingExposure = profile.exposure;
    this.applyCinematic(profile.cinematic ? profile : null);
    this.applyBloom(profile.cinematic ? null : profile.bloom ?? null);
    if (!this.worldLit) this.applyRoomEnvironment(profile.environment ?? 0);
    if (!this.worldLit) {
      this.scene.background = new THREE.Color(profile.sky);
      this.scene.fog = profile.fog ? new THREE.Fog(profile.fog.color, profile.fog.near, profile.fog.far) : null;
      this.ambientLight.color.set(profile.ambient.sky);
      this.ambientLight.groundColor.set(profile.ambient.ground);
      this.ambientLight.intensity = profile.ambient.intensity;
      this.shadowLight.color.set(profile.sun.color);
      this.shadowLight.intensity = profile.sun.intensity;
      // Always the same distance, because the shadow camera's depth range and bias rely on it.
      this.sunOffset.set(profile.sun.direction[0], profile.sun.direction[1], profile.sun.direction[2]).setLength(this.sunDistance);
    }
    const shadow = this.shadowLight.shadow;
    this.renderer.shadowMap.enabled = profile.shadows.enabled;
    this.shadowLight.castShadow = profile.shadows.enabled;
    if (shadow.mapSize.x !== profile.shadows.mapSize) {
      shadow.mapSize.set(profile.shadows.mapSize, profile.shadows.mapSize);
      shadow.map?.dispose();
      shadow.map = null;
    }
    this.renderer.shadowMap.needsUpdate = true;
    for (const mesh of this.staticMeshes) (mesh.material as THREE.Material).needsUpdate = true;
    for (const mesh of this.structureMeshes) (mesh.material as THREE.Material).needsUpdate = true;
    const recompile = (material: THREE.Material) => { material.needsUpdate = true; };
    this.boxBatches.forEachMaterial(recompile);
    this.structureBatches.forEachMaterial(recompile);
    this.modelRoot.traverse((object) => {
      const mesh = object as THREE.Mesh;
      if (mesh.isMesh) for (const material of [mesh.material].flat()) material.needsUpdate = true;
    });
  }

  /** The cinematic finish does its own bloom and tone mapping, so it replaces the bloom chain. */
  private applyCinematic(profile: ArtProfile | null): void {
    if (!profile) {
      this.cinematic?.dispose();
      this.cinematic = null;
      return;
    }
    this.cinematic ??= new CinematicPipeline(this.renderer);
    this.cinematic.configure(profile);
    this.cinematic.setSize(this.size.x, this.size.y, this.renderer.getPixelRatio());
  }

  private applyBloom(bloom: ArtProfile['bloom'] | null): void {
    if (!bloom) {
      if (this.composer) {
        this.composer.bloom.dispose();
        this.composer.composer.dispose();
        this.composer = null;
      }
      return;
    }
    if (!this.composer) {
      // Multisampled, because the canvas's own antialiasing does nothing for a frame drawn off it.
      const target = new THREE.WebGLRenderTarget(this.size.x, this.size.y, { type: THREE.HalfFloatType, samples: 4 });
      const composer = new EffectComposer(this.renderer, target);
      composer.addPass(new RenderPass(this.scene, this.camera));
      const pass = new UnrealBloomPass(this.size.clone(), bloom.strength, bloom.radius, bloom.threshold);
      composer.addPass(pass);
      // Tone maps and converts to the canvas's colours, which a frame drawn off the canvas skips.
      composer.addPass(new OutputPass());
      composer.setPixelRatio(this.renderer.getPixelRatio());
      composer.setSize(this.size.x, this.size.y);
      this.composer = { composer, bloom: pass };
    }
    this.composer.bloom.strength = bloom.strength;
    this.composer.bloom.radius = bloom.radius;
    this.composer.bloom.threshold = bloom.threshold;
  }

  /** A soft studio room for shiny and metal surfaces to reflect. A world's sky replaces it. */
  private applyRoomEnvironment(intensity: number): void {
    if (intensity <= 0) {
      if (this.scene.environment === this.roomEnvironment) this.scene.environment = null;
      return;
    }
    if (!this.roomEnvironment) {
      const generator = new THREE.PMREMGenerator(this.renderer);
      const room = new RoomEnvironment();
      this.roomEnvironment = generator.fromScene(room, 0.04).texture;
      room.dispose();
      generator.dispose();
    }
    this.scene.environment = this.roomEnvironment;
    this.scene.environmentIntensity = intensity;
  }

  /**
   * Lights placed in the scene. A spot that casts shadows draws the scene once more for its shadow
   * map, on the frames the sun's is drawn.
   */
  setLights(lights: readonly SceneLight[]): void {
    this.scenePointSources = [];
    this.sceneSpotSources = [];
    for (const [index, authored] of lights.entries()) {
      const flicker = authored.flicker ? { phase: unitHash(index + 1) * 6.28, amount: authored.flicker } : undefined;
      if (authored.kind === 'spot') {
        const [x, , z] = authored.position;
        this.sceneSpotSources.push({
          id: authored.id,
          position: authored.position,
          target: authored.target ?? [x, 0, z],
          color: new THREE.Color(authored.color),
          baseIntensity: authored.intensity,
          range: authored.range ?? 0,
          angleRad: THREE.MathUtils.degToRad(authored.angle ?? 35),
          penumbra: authored.penumbra ?? 0.4,
          shadows: Boolean(authored.shadows),
          ...(flicker ? { flicker } : {}),
        });
      } else {
        this.scenePointSources.push({
          id: authored.id,
          position: authored.position,
          color: new THREE.Color(authored.color),
          baseIntensity: authored.intensity,
          range: authored.range ?? 0,
          isRoomLight: false,
          ...(flicker ? { flicker } : {}),
        });
      }
    }
    this.rebuildLightPool();
  }

  /**
   * Allocates a small fixed pool of Three.js lights for the current scene so shader light counts
   * stay small and constant across floors (zero mid-walk shader recompiles).
   */
  private rebuildLightPool(): void {
    this.programsDirty = true;
    for (const light of this.lightRoot.children) (light as THREE.Light).dispose?.();
    this.lightRoot.clear();
    this.pointPool = [];
    this.spotPool = [];
    const totalPoints = this.scenePointSources.length + this.roomPointSources.length;
    const pointSlots = Math.min(MAX_POOLED_POINT_LIGHTS, totalPoints);
    for (let i = 0; i < pointSlots; i++) {
      const point = new THREE.PointLight('#ffffff', 0, 1, 2);
      point.name = `pool-point-${i}`;
      this.lightRoot.add(point);
      this.pointPool.push(point);
    }
    const spotSlots = Math.min(MAX_POOLED_SPOT_LIGHTS, this.sceneSpotSources.length);
    const shadowSlots = this.sceneSpotSources.filter(source => source.shadows).length;
    for (let i = 0; i < spotSlots; i++) {
      const spot = new THREE.SpotLight('#ffffff', 0, 1, Math.PI / 4, 0.4, 2);
      spot.name = `pool-spot-${i}`;
      spot.castShadow = i < shadowSlots;
      spot.shadow.mapSize.set(1024, 1024);
      spot.shadow.camera.near = 0.1;
      spot.shadow.camera.far = 30;
      spot.shadow.bias = -0.0004;
      this.lightRoot.add(spot, spot.target);
      this.spotPool.push(spot);
    }
    this.updateLightPool(performance.now() / 1000);
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** Assigns the nearest active lights into the fixed pool with smooth distance fading (no popping). */
  private updateLightPool(seconds: number): void {
    const cx = this.camera.position.x;
    const cy = this.camera.position.y;
    const cz = this.camera.position.z;

    if (this.pointPool.length > 0) {
      const scored: { src: PooledPointSource; intensity: number; score: number }[] = [];
      const evalSource = (src: PooledPointSource) => {
        const dx = src.position[0] - cx;
        const dy = Math.abs(src.position[1] - cy);
        const dz = src.position[2] - cz;
        const horiz = Math.hypot(dx, dz);
        let fade = 1;
        if (src.range > 0) {
          fade *= src.isRoomLight ? smoothFade(dy, 2.5, 3.3) : smoothFade(dy, 7.0, 10.5);
          fade *= smoothFade(horiz, src.range + 4, src.range + 12);
        }
        if (fade <= 0.001) return;
        const flick = src.flicker ? flickerLevel(seconds, src.flicker.phase, src.flicker.amount) : 1;
        const intensity = src.baseIntensity * flick * fade;
        const distSq = dx * dx + dy * dy * 4 + dz * dz;
        scored.push({ src, intensity, score: intensity / (1 + distSq * 0.04) });
      };
      for (const src of this.scenePointSources) evalSource(src);
      for (const src of this.roomPointSources) evalSource(src);
      scored.sort((a, b) => b.score - a.score);
      for (let i = 0; i < this.pointPool.length; i++) {
        const light = this.pointPool[i]!;
        const pick = scored[i];
        if (!pick) {
          light.intensity = 0;
          continue;
        }
        light.position.set(pick.src.position[0], pick.src.position[1], pick.src.position[2]);
        light.color.copy(pick.src.color);
        light.intensity = pick.intensity;
        light.distance = pick.src.range;
      }
    }

    if (this.spotPool.length > 0) {
      const scored: { src: PooledSpotSource; intensity: number; score: number }[] = [];
      for (const src of this.sceneSpotSources) {
        const dx = src.position[0] - cx;
        const dy = Math.abs(src.position[1] - cy);
        const dz = src.position[2] - cz;
        const horiz = Math.hypot(dx, dz);
        let fade = 1;
        if (src.range > 0) {
          fade *= smoothFade(dy, 7.0, 10.5) * smoothFade(horiz, src.range + 6, src.range + 16);
        }
        if (fade <= 0.001) continue;
        const flick = src.flicker ? flickerLevel(seconds, src.flicker.phase, src.flicker.amount) : 1;
        const intensity = src.baseIntensity * flick * fade;
        scored.push({ src, intensity, score: intensity / (1 + (dx * dx + dy * dy * 4 + dz * dz) * 0.02) });
      }
      scored.sort((a, b) => b.score - a.score);
      // Three compiles a different shader for each shadow count. Keep the sampler layout
      // fixed as the camera leaves a room, and disable the unused maps through their uniforms.
      const selected = scored.slice(0, this.spotPool.length);
      const shadowed = selected.filter(pick => pick.src.shadows && pick.intensity > 0.05);
      const others = selected.filter(pick => !pick.src.shadows || pick.intensity <= 0.05);
      for (const spot of this.spotPool) {
        const caster = spot.castShadow ? shadowed.shift() : undefined;
        const pick = caster ?? others.shift();
        spot.shadow.intensity = caster ? 1 : 0;
        spot.shadow.autoUpdate = !!caster;
        spot.shadow.needsUpdate = spot.castShadow && !spot.shadow.map;
        if (!pick) {
          spot.intensity = 0;
          continue;
        }
        spot.position.set(pick.src.position[0], pick.src.position[1], pick.src.position[2]);
        spot.target.position.set(pick.src.target[0], pick.src.target[1], pick.src.target[2]);
        spot.color.copy(pick.src.color);
        spot.intensity = pick.intensity;
        spot.distance = pick.src.range;
        spot.angle = pick.src.angleRad;
        spot.penumbra = pick.src.penumbra;
        const targetFar = pick.src.range || 30;
        if (spot.shadow.camera.far !== targetFar) {
          spot.shadow.camera.far = targetFar;
          spot.shadow.camera.updateProjectionMatrix();
        }
      }
    }
  }

  /**
   * Makes the view fit a world of kilometres, or a room again with null: how far the camera sees, and
   * the square around the camera's target that has shadows, in metres from its middle.
   */
  setWorldScale(scale: { near: number; far: number; shadowExtent: number } | null): void {
    this.programsDirty = true;
    const extent = scale?.shadowExtent ?? 14;
    this.sunDistance = scale ? extent * 3 : SUN_DISTANCE;
    const shadow = this.shadowLight.shadow;
    shadow.camera.left = shadow.camera.bottom = -extent;
    shadow.camera.right = shadow.camera.top = extent;
    shadow.camera.near = scale ? 1 : 4;
    shadow.camera.far = scale ? this.sunDistance * 2 : 36;
    // The same bias in metres as a room's, about 0.6 cm, as a share of the longer depth range.
    shadow.bias = (-0.0002 * 32) / (shadow.camera.far - shadow.camera.near);
    shadow.normalBias = scale ? 0.02 : 0;
    shadow.camera.updateProjectionMatrix();
    this.sunOffset.setLength(this.sunDistance);
    this.camera.near = scale?.near ?? 0.05;
    this.camera.far = scale?.far ?? 200;
    this.camera.updateProjectionMatrix();
    this.worldLit = !!scale;
    if (scale) {
      this.scene.fog = this.worldFog;
    } else {
      this.scene.environment = null;
      this.scene.environmentIntensity = 1;
      this.applyRoomEnvironment(this.profile.environment ?? 0);
    }
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** Ground that is not the plane at zero: picking and ground points then ask it where a ray lands. */
  setGroundProbe(probe: ((origin: Vec3, direction: Vec3) => Vec3 | null) | null): void {
    this.groundProbe = probe;
  }

  /** The light, sky and air a world's time and weather call for. Colours are linear, 0 to 1 or more. */
  setLighting(light: { direction: Vec3; color: Vec3; intensity: number; sky: Vec3; ground: Vec3; ambient: number; fog: { color: Vec3; density: number } | null }): void {
    this.sunOffset.set(light.direction[0], Math.max(0.05, light.direction[1]), light.direction[2]).setLength(this.sunDistance);
    this.shadowLight.color.setRGB(light.color[0], light.color[1], light.color[2], THREE.LinearSRGBColorSpace);
    this.shadowLight.intensity = light.intensity;
    this.ambientLight.color.setRGB(light.sky[0], light.sky[1], light.sky[2], THREE.LinearSRGBColorSpace);
    this.ambientLight.groundColor.setRGB(light.ground[0], light.ground[1], light.ground[2], THREE.LinearSRGBColorSpace);
    this.ambientLight.intensity = light.ambient;
    if (light.fog) {
      this.worldFog.color.setRGB(light.fog.color[0], light.fog.color[1], light.fog.color[2], THREE.LinearSRGBColorSpace);
      this.worldFog.density = light.fog.density;
      if (this.scene.fog !== this.worldFog) this.scene.fog = this.worldFog;
      if (!(this.scene.background instanceof THREE.Color)) this.scene.background = new THREE.Color();
      this.scene.background.copy(this.worldFog.color);
    } else if (this.scene.fog === this.worldFog) {
      this.scene.fog = null;
    }
  }

  /** Draws boxes, painted from `library` where a box names a material. Returns what could not be painted. */
  setStaticBoxes(boxes: StaticBox[], library?: MaterialLibrary): string[] {
    for (const mesh of this.staticMeshes) {
      mesh.removeFromParent();
      mesh.geometry.dispose();
      (mesh.material as THREE.Material).dispose();
    }
    for (const item of this.boxDisposables) item.dispose();
    this.boxDisposables = [];
    this.staticMeshes.length = 0;
    this.setPropChanges([], []);
    const errors: string[] = [];
    const textures = new Map<string, THREE.Texture | null>();
    for (const box of boxes) {
      if (box.invisible) continue;
      let painted: { material: SurfaceMaterial; map: THREE.Texture | null } | undefined;
      if (box.material) {
        const authored = library?.materials[box.material];
        if (!authored) errors.push(`boxes: ${box.id} uses unknown material ${box.material}`);
        else {
          if (!textures.has(box.material)) {
            const url = authored.texture ? library!.urlOf(authored.texture) : undefined;
            if (authored.texture && !url) errors.push(`boxes: material ${box.material} uses missing texture ${authored.texture}`);
            const texture = url ? this.loadSurfaceTexture(url, authored, () => library!.onLoadError?.(`boxes: texture ${authored.texture} did not load`)) : null;
            if (texture) this.boxDisposables.push(texture);
            textures.set(box.material, texture);
          }
          painted = { material: authored, map: textures.get(box.material)! };
        }
      }
      this.staticMeshes.push(this.addBoxMesh(box, painted));
    }
    this.boxBatches.build(this.staticMeshes);
    this.programsDirty = true;
    return errors;
  }

  /** A library texture, repeating by metres. */
  private loadSurfaceTexture(url: string, material: SurfaceMaterial, onError: () => void): THREE.Texture {
    const texture = new THREE.TextureLoader().load(url, (loaded) => {
      this.renderer.shadowMap.needsUpdate = true;
      this.coldTextures.add(loaded);
    }, undefined, onError);
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    const tile = material.tileSize ?? 1;
    texture.repeat.set(1 / tile, 1 / (material.tileHeight ?? tile));
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.anisotropy = Math.min(8, this.renderer.capabilities.getMaxAnisotropy());
    return texture;
  }

  private addBoxMesh(box: StaticBox, painted?: { material: SurfaceMaterial; map: THREE.Texture | null }): THREE.Mesh {
    const size: Vec3 = [box.halfExtents[0] * 2, box.halfExtents[1] * 2, box.halfExtents[2] * 2];
    const geometry = new THREE.BoxGeometry(size[0], size[1], size[2]);
    if (painted?.map) {
      const uv = geometry.getAttribute('uv') as THREE.BufferAttribute;
      boxFaceSizes(size).forEach(([u, v], face) => {
        for (let i = face * 4; i < face * 4 + 4; i++) uv.setXY(i, uv.getX(i) * u, uv.getY(i) * v);
      });
    }
    // Always transparent, because switching it later would recompile the shader mid-frame.
    const canCut = box.center[1] + box.halfExtents[1] > CUTAWAY_MIN_TOP;
    const material = painted ? libraryMaterial(painted.material, painted.map, canCut, box.color ?? '#8aa07a') : new THREE.MeshStandardMaterial({ color: box.color ?? '#8aa07a', roughness: 0.95, transparent: canCut });
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(box.center[0], box.center[1], box.center[2]);
    mesh.receiveShadow = true;
    mesh.castShadow = box.center[1] > 0;
    mesh.name = box.id;
    mesh.userData = { center: box.center, halfExtents: box.halfExtents };
    this.scene.add(mesh);
    // Boxes, and props placed in play, never move: opening one hides it and moving one rebuilds it.
    freezeTransforms(mesh);
    return mesh;
  }

  /**
   * Draws walls, floors and ceilings from their data. Each wall has its own materials, so it can fade
   * on its own when it blocks the view. Textures tile by their size in metres.
   */
  setStructures(structures: Structures, materials: Readonly<Record<string, SurfaceMaterial>>, urlOf: (asset: string) => string | undefined, onLoadError: (message: string) => void = () => {}): string[] {
    this.structureRoot.clear();
    for (const item of this.structureDisposables) item.dispose();
    this.structureDisposables = [];
    this.structureMeshes = [];
    this.cutawayWalls = [];
    this.ceilings = [];
    this.ceilingBounds = (structures.ceilings ?? []).map((c) => {
      const xs = c.points.map((p) => p[0]);
      const zs = c.points.map((p) => p[1]);
      return { minX: Math.min(...xs), maxX: Math.max(...xs), minZ: Math.min(...zs), maxZ: Math.max(...zs), y: c.y ?? 2.6 };
    });
    const errors: string[] = [];
    const textures = new Map<string, THREE.Texture | null>();
    const textureOf = (id: string, material: SurfaceMaterial): THREE.Texture | null => {
      if (textures.has(id)) return textures.get(id)!;
      const url = material.texture ? urlOf(material.texture) : undefined;
      if (material.texture && !url) errors.push(`structures: material ${id} uses missing texture ${material.texture}`);
      const texture = url ? this.loadSurfaceTexture(url, material, () => onLoadError(`structures: texture ${material.texture} did not load`)) : null;
      if (texture) this.structureDisposables.push(texture);
      textures.set(id, texture);
      return texture;
    };
    const materialFor = (id: string | null, transparent: boolean): THREE.MeshStandardMaterial => {
      const authored = id ? materials[id] : undefined;
      if (id && !authored) errors.push(`structures: unknown material ${id}`);
      const material = libraryMaterial(authored, id && authored ? textureOf(id, authored) : null, transparent, STRUCTURE_COLOR);
      this.structureDisposables.push(material);
      return material;
    };
    for (const part of structureParts(structures)) {
      const root = new THREE.Group();
      root.name = part.id;
      const partMaterials: THREE.Material[] = [];
      for (const group of part.groups) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.Float32BufferAttribute(group.positions, 3));
        geometry.setAttribute('normal', new THREE.Float32BufferAttribute(group.normals, 3));
        geometry.setAttribute('uv', new THREE.Float32BufferAttribute(group.uvs, 2));
        geometry.setIndex(group.indices);
        geometry.computeBoundingSphere();
        this.structureDisposables.push(geometry);
        // Walls are always transparent, because switching it later would recompile the shader mid-frame.
        const material = materialFor(group.material, part.kind === 'wall');
        if (part.kind === 'wall') yieldToBoxes(material);
        partMaterials.push(material);
        const mesh = new THREE.Mesh(geometry, material);
        mesh.name = part.id;
        mesh.castShadow = part.kind !== 'floor';
        mesh.receiveShadow = true;
        this.structureMeshes.push(mesh);
        root.add(mesh);
      }
      if (part.kind === 'wall') this.cutawayWalls.push({ materials: partMaterials, center: part.bounds.center, halfExtents: part.bounds.halfExtents });
      if (part.kind === 'ceiling') this.ceilings.push(root);
      this.structureRoot.add(root);
    }
    freezeTransforms(this.structureRoot);
    this.roomPointSources = roomLights(structures, Infinity).map((light) => ({
      id: light.id,
      position: light.position,
      color: new THREE.Color(light.color),
      baseIntensity: light.intensity,
      range: light.distance,
      isRoomLight: true,
    }));
    this.rebuildLightPool();
    this.structureBatches.build(this.structureMeshes);
    this.programsDirty = true;
    this.renderer.shadowMap.needsUpdate = true;
    return errors;
  }

  /** Ceilings hide a room from a camera above it, so the life-sim camera leaves them out. */
  setCeilingsVisible(visible: boolean): void {
    if (this.ceilings.every((ceiling) => ceiling.visible === visible)) return;
    for (const ceiling of this.ceilings) ceiling.visible = visible;
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** Shows what play has changed since the scene began: props opened, and props placed. */
  setPropChanges(opened: readonly string[], placed: readonly StaticBox[]): void {
    if (this.roomSource) {
      const {units, boxes, structures} = this.roomSource;
      this.rooms.configure(units, boxes.filter(b => !opened.includes(b.id)), structures);
    }
    for (const mesh of this.staticMeshes) mesh.visible = !opened.includes(mesh.name);
    for (const mesh of this.placedMeshes) {
      mesh.removeFromParent();
      mesh.geometry.dispose();
      (mesh.material as THREE.Material).dispose();
    }
    this.placedMeshes = placed.map((box) => this.addBoxMesh(box));
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** How many placed props are showing, and which scene boxes are hidden, for tests. */
  propState(): { placed: number; hidden: string[] } {
    return { placed: this.placedMeshes.length, hidden: this.staticMeshes.filter((mesh) => !mesh.visible).map((mesh) => mesh.name) };
  }

  /**
   * Replaces the scene's models. Models that can never block the view are instanced, so a field of
   * crops costs a few draws. A model that fails to load shows a placeholder, and its error is returned.
   */
  async setModels(models: readonly SceneModel[], urlOf: (asset: string) => string | undefined, focus?: Vec3): Promise<string[]> {
    const generation = ++this.modelGeneration;
    const errors: string[] = [];
    this.clearModels();
    this.modelRoot.add(this.cutawayModelBatches, this.cutawayModelSolos);
    this.cutawayModelBatches.visible = !this.cutawayActive;
    this.cutawayModelSolos.visible = this.cutawayActive;
    const byAsset = new Map<string, SceneModel[]>();
    for (const model of models) {
      const placements = byAsset.get(model.asset);
      if (placements) placements.push(model);
      else byAsset.set(model.asset, [model]);
    }
    const origin = focus ?? this.camera.position.toArray();
    const nearest = (placements: SceneModel[]) => {
      let best = Infinity;
      for (const { position: [x, y, z] } of placements) {
        best = Math.min(best, (x - origin[0]) ** 2 + (y - origin[1]) ** 2 + (z - origin[2]) ** 2);
      }
      return best;
    };
    const pending = [...byAsset.values()].map(items => ({ items, distance: nearest(items) }));
    pending.sort((a, b) => a.distance - b.distance);
    const loader = new GLTFLoader();
    const load = async () => {
      while (generation === this.modelGeneration && pending.length) {
        const { items } = pending.shift()!;
        const asset = items[0]!.asset;
        let source: THREE.Object3D | undefined;
        try {
          const url = urlOf(asset);
          if (!url) throw new Error('it is not in the manifest');
          source = (await loader.loadAsync(url)).scene;
        } catch (error) {
          errors.push(`asset: model ${asset} failed to load: ${String(error)}`);
        }
        const owned = new Set<{ dispose(): void }>();
        if (source) {
          source.updateMatrixWorld(true);
          source.traverse(object => {
            const mesh = object as THREE.Mesh;
            if (mesh.isMesh) for (const part of [mesh.geometry, ...[mesh.material].flat()]) owned.add(part);
          });
          for (const texture of texturesOf(source)) owned.add(texture);
        }
        if (generation !== this.modelGeneration) {
          for (const part of owned) part.dispose();
          return;
        }
        this.modelDisposables.push(...owned);
        this.installModels(items, source);
        this.totalModels += items.length;
        await new Promise<void>(resolve => requestAnimationFrame(() => resolve()));
      }
    };
    await Promise.all(Array.from({length: Math.min(3, pending.length)}, load));
    return errors;
  }

  private installModels(models: SceneModel[], source: THREE.Object3D | undefined): void {
    const disposables = this.modelDisposables;
    const installed: THREE.Object3D[] = [];
    const placed = new THREE.Matrix4();
    const placement = (model: SceneModel) => placed.compose(
      new THREE.Vector3(model.position[0], model.position[1], model.position[2]),
      new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), model.yaw ?? 0),
      new THREE.Vector3().setScalar(model.scale ?? 1),
    );
    // Measure height relative to the model's own base, not sea level, so upper-storey low props stay instanced.
    const canBlockView = (model: SceneModel) => model.collider !== undefined
      && (model.collider.offset?.[1] ?? 0) + model.collider.halfExtents[1] > CUTAWAY_MIN_TOP;

    const instancedAlways = new Map<string, { asset: string; items: SceneModel[]; castShadow: boolean }>();
    const instancedCutaway = new Map<string, { asset: string; items: SceneModel[]; castShadow: boolean }>();
    const isUnderCeiling = (model: SceneModel): boolean => {
      const [mx, my, mz] = model.position;
      for (const box of this.ceilingBounds) {
        if (mx >= box.minX && mx <= box.maxX && mz >= box.minZ && mz <= box.maxZ && box.y > my + 0.5 && box.y - my <= 5.5) {
          return true;
        }
      }
      return false;
    };
    const addGrouped = (map: Map<string, { asset: string; items: SceneModel[]; castShadow: boolean }>, model: SceneModel) => {
      const cx = Math.floor(model.position[0] / MODEL_CELL_XZ_M);
      const cy = Math.floor(model.position[1] / MODEL_CELL_Y_M);
      const cz = Math.floor(model.position[2] / MODEL_CELL_XZ_M);
      // Enclosed rooms under solid ceilings are lit by non-shadow indoor bulbs, so their props
      // do not need to render hundreds of thousands of triangles into the outdoor sun shadow map.
      const castShadow = !isUnderCeiling(model);
      const key = `${model.asset}@${cx},${cy},${cz},${castShadow ? 1 : 0}`;
      const existing = map.get(key);
      if (existing) existing.items.push(model);
      else map.set(key, { asset: model.asset, items: [model], castShadow });
    };
    for (const model of models) {
      const scene = source;
      if (!scene) {
        const marker = new THREE.Mesh(this.placeholderGeometry, this.placeholderMaterial);
        marker.position.set(model.position[0], model.position[1] + 0.75, model.position[2]);
        marker.name = `missing:${model.id}`;
        this.modelRoot.add(marker);
        installed.push(marker);
      } else if (canBlockView(model)) {
        installed.push(this.addSoloModel(model, scene, placement(model).clone(), disposables));
        addGrouped(instancedCutaway, model);
      } else {
        addGrouped(instancedAlways, model);
      }
    }
    const buildInstancedGroup = (groups: Map<string, { asset: string; items: SceneModel[]; castShadow: boolean }>, targetRoot: THREE.Group, prefix: string) => {
      for (const [key, { asset, items, castShadow }] of groups) {
        source!.traverse((object) => {
          const mesh = object as THREE.Mesh;
          if (!mesh.isMesh) return;
          const batch = new THREE.InstancedMesh(mesh.geometry, mesh.material, items.length);
          const world = new THREE.Matrix4();
          items.forEach((model, index) => batch.setMatrixAt(index, world.multiplyMatrices(placement(model), mesh.matrixWorld)));
          batch.castShadow = castShadow;
          batch.receiveShadow = true;
          batch.computeBoundingSphere();
          batch.name = `${prefix}:${key}`;
          disposables.push(batch);
          targetRoot.add(batch);
          installed.push(batch);
        });
      }
    };
    buildInstancedGroup(instancedAlways, this.modelRoot, 'models');
    buildInstancedGroup(instancedCutaway, this.cutawayModelBatches, 'models-batch');
    for (const object of installed) {
      freezeTransforms(object);
      this.roomModels.set(object, new THREE.Box3().setFromObject(object));
    }
    this.renderer.shadowMap.needsUpdate = true;
    if (source) {
      for (const texture of texturesOf(source)) this.coldTextures.add(texture);
      for (const root of installed) this.queuePrograms(root);
    }
  }

  private addSoloModel(model: SceneModel, scene: THREE.Object3D, matrix: THREE.Matrix4, disposables: { dispose(): void }[]): THREE.Group {
    const root = new THREE.Group();
    root.name = model.id;
    root.applyMatrix4(matrix);
    const materials: THREE.Material[] = [];
    scene.traverse((object) => {
      const source = object as THREE.Mesh;
      if (!source.isMesh) return;
      // Its own transparent copy, because switching later would recompile the shader mid-frame.
      const material = (source.material as THREE.Material).clone();
      material.transparent = true;
      materials.push(material);
      disposables.push(material);
      const mesh = new THREE.Mesh(source.geometry, material);
      mesh.applyMatrix4(source.matrixWorld);
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      root.add(mesh);
    });
    this.cutawayModelSolos.add(root);
    const [x, y, z] = model.collider!.offset ?? [0, 0, 0];
    this.cutawayModels.push({ materials, center: [model.position[0] + x, model.position[1] + y, model.position[2] + z], halfExtents: model.collider!.halfExtents });
    return root;
  }

  private setDebugLayer(name: string, layer: (THREE.Object3D & { geometry: THREE.BufferGeometry; material: THREE.Material }) | null): void {
    const previous = this.debugLayers.get(name);
    if (previous) {
      previous.removeFromParent();
      previous.geometry.dispose();
      previous.material.dispose();
      this.debugLayers.delete(name);
    }
    if (!layer) return;
    layer.name = `debug:${name}`;
    layer.renderOrder = 10;
    this.debugLayers.set(name, layer);
    this.debugRoot.add(layer);
  }

  private lines(boxes: readonly Pick<StaticBox, 'center' | 'halfExtents'>[], color: string, onTop: boolean): THREE.LineSegments<THREE.BufferGeometry, THREE.LineBasicMaterial> {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(boxEdgePositions(boxes), 3));
    const lines = new THREE.LineSegments(geometry, new THREE.LineBasicMaterial({ color, fog: false, depthTest: !onTop, transparent: onTop, toneMapped: false }));
    lines.frustumCulled = false;
    return lines;
  }

  /** Outlines colliders: one colour for boxes that are drawn, another for ones that are not. Null hides them. */
  setDebugColliders(boxes: readonly StaticBox[] | null): void {
    const solid = boxes?.filter((box) => !box.invisible && box.center[1] + box.halfExtents[1] > 0.001);
    const invisible = boxes?.filter((box) => box.invisible);
    this.setDebugLayer('colliders', solid?.length ? this.lines(solid, COLLIDER_COLOR, false) : null);
    this.setDebugLayer('invisible-colliders', invisible?.length ? this.lines(invisible, INVISIBLE_COLLIDER_COLOR, false) : null);
  }

  /** Shades the cells an actor cannot stand in. Null hides them. */
  setDebugNav(nav: NavGridInfo | null): void {
    if (!nav) {
      this.setDebugLayer('nav', null);
      return;
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(closedCellPositions(nav, NAV_OVERLAY_HEIGHT), 3));
    const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color: CLOSED_CELL_COLOR, transparent: true, opacity: 0.35, depthWrite: false, side: THREE.DoubleSide, fog: false, toneMapped: false }));
    mesh.frustumCulled = false;
    this.setDebugLayer('nav', mesh);
  }

  /** Marks what is selected, drawn over everything. Null hides it. */
  setDebugSelection(box: Pick<StaticBox, 'center' | 'halfExtents'> | null): void {
    this.setDebugLayer('selection', box ? this.lines([box], SELECTION_COLOR, true) : null);
  }

  /** Names of the overlays showing, for tests. */
  debugLayerNames(): string[] {
    return [...this.debugLayers.keys()];
  }

  /**
   * Replaces the models that come and go during play, such as crops. They never block the view or
   * collide, so they are always instanced. Files stay cached, because the same few keep coming back.
   */
  async setPlayModels(models: readonly { asset: string; position: Vec3 }[], urlOf: (asset: string) => string | undefined): Promise<string[]> {
    const generation = ++this.playGeneration;
    const errors: string[] = [];
    const assets = [...new Set(models.map((model) => model.asset))];
    const loaded = new Map<string, THREE.Object3D>();
    await Promise.all(assets.map(async (asset) => {
      const url = urlOf(asset);
      try {
        if (!url) throw new Error('it is not in the manifest');
        let scene = this.playCache.get(url);
        if (!scene) {
          scene = new GLTFLoader().loadAsync(url).then((gltf) => {
            gltf.scene.updateMatrixWorld(true);
            return gltf.scene;
          });
          this.playCache.set(url, scene);
        }
        loaded.set(asset, await scene);
      } catch (error) {
        errors.push(`asset: model ${asset} failed to load: ${String(error)}`);
      }
    }));
    if (generation !== this.playGeneration) return [];
    for (const child of [...this.playRoot.children]) {
      child.removeFromParent();
      (child as THREE.InstancedMesh).dispose();
    }
    for (const [asset, scene] of loaded) {
      const group = models.filter((model) => model.asset === asset);
      scene.traverse((object) => {
        const mesh = object as THREE.Mesh;
        if (!mesh.isMesh) return;
        const batch = new THREE.InstancedMesh(mesh.geometry, mesh.material, group.length);
        const placed = new THREE.Matrix4();
        const world = new THREE.Matrix4();
        group.forEach((model, index) => {
          placed.makeTranslation(model.position[0], model.position[1], model.position[2]);
          batch.setMatrixAt(index, world.multiplyMatrices(placed, mesh.matrixWorld));
        });
        batch.castShadow = true;
        batch.receiveShadow = true;
        batch.computeBoundingSphere();
        batch.name = `play:${asset}`;
        this.playRoot.add(batch);
      });
    }
    // Play models come and go by being replaced, never moved.
    freezeTransforms(this.playRoot);
    this.renderer.shadowMap.needsUpdate = true;
    return errors;
  }

  /** Thin dark patches over the ground, such as wet soil. */
  setGroundPatches(patches: readonly { center: Vec3; halfExtents: Vec3 }[]): void {
    this.groundPatches?.removeFromParent();
    this.groundPatches?.geometry.dispose();
    (this.groundPatches?.material as THREE.Material | undefined)?.dispose();
    this.groundPatches = null;
    if (patches.length === 0) return;
    const material = new THREE.MeshStandardMaterial({ color: '#2e1f14', roughness: 0.6, transparent: true, opacity: 0.55, depthWrite: false });
    const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 1, 1), material, patches.length);
    const matrix = new THREE.Matrix4();
    patches.forEach((patch, index) => {
      matrix.makeScale(patch.halfExtents[0] * 2, patch.halfExtents[1] * 2, patch.halfExtents[2] * 2);
      matrix.setPosition(patch.center[0], patch.center[1], patch.center[2]);
      mesh.setMatrixAt(index, matrix);
    });
    mesh.computeBoundingSphere();
    mesh.name = 'ground-patches';
    this.groundPatches = mesh;
    this.scene.add(mesh);
    freezeTransforms(mesh);
  }

  /** How many play models are showing, counting each instance. */
  playModelCount(): number {
    const seen = new Map<string, number>();
    for (const child of this.playRoot.children) seen.set(child.name, (child as THREE.InstancedMesh).count);
    return [...seen.values()].reduce((total, count) => total + count, 0);
  }

  /** What the placed models are drawn with. */
  modelMaterials(): MaterialInfo[] {
    return describeMaterials(this.modelRoot);
  }

  /** How many placed models are showing, counting each instance. */
  modelCount(): number {
    return this.totalModels;
  }

  private clearModels(): void {
    this.modelRoot.traverse(part => this.coldPrograms.delete(part));
    for (const obj of this.roomModels.keys()) this.hiddenByRoom.delete(obj);
    this.roomModels.clear();
    this.cutawayModelBatches.clear();
    this.cutawayModelSolos.clear();
    this.modelRoot.clear();
    for (const item of this.modelDisposables) {
      if (item instanceof THREE.Texture) this.coldTextures.delete(item);
      item.dispose();
    }
    this.modelDisposables = [];
    this.cutawayModels = [];
    this.totalModels = 0;
  }

  /** Shown while a character loads, and if it cannot load, so a missing body is never invisible. */
  createPlaceholder(name: string): THREE.Object3D {
    const mesh = new THREE.Mesh(this.placeholderGeometry, this.placeholderMaterial);
    mesh.position.y = 0.75;
    const root = new THREE.Group();
    root.name = `placeholder:${name}`;
    root.add(mesh);
    this.scene.add(root);
    return root;
  }

  /** M0's only camera. The rigs that replace it arrive in M1. */
  follow(position: Vec3, height: number, dtSeconds: number): void {
    const smoothing = dtSeconds <= 0 ? 1 : 1 - Math.exp(-dtSeconds * 6);
    this.target.lerp(this.followGoal.set(position[0], position[1] + height * 0.62, position[2]), smoothing);
    this.camera.position.copy(this.target).add(FOLLOW_OFFSET);
    this.camera.lookAt(this.target);
    this.placeShadowLight();
    this.camera.updateMatrixWorld();
    this.projection.multiplyMatrices(this.camera.projectionMatrix, this.camera.matrixWorldInverse);
    this.frustum.setFromProjectionMatrix(this.projection);
  }

  /** Centres the shadow map on the camera target, on whole texels so shadow edges hold still. */
  private placeShadowLight(): void {
    const shadow = this.shadowLight.shadow;
    const texel = (shadow.camera.right - shadow.camera.left) / shadow.mapSize.x;
    snapToShadowTexels(this.target, this.sunOffset, texel, this.shadowCenter);
    if (this.shadows?.moving.children.length && this.shadowLight.target.position.distanceToSquared(this.shadowCenter) < 0.25
      && this.followGoal.copy(this.shadowLight.position).sub(this.shadowLight.target.position).distanceToSquared(this.sunOffset) < 0.01) return;
    this.shadowLight.position.copy(this.shadowCenter).add(this.sunOffset);
    this.shadowLight.target.position.copy(this.shadowCenter);
  }

  /**
   * How many rendered frames share one shadow map update. 1 keeps shadows exact, which a camera close
   * to moving characters needs. 2 halves the shadow pass, for a camera far enough away to hide the lag.
   */
  setShadowCadence(frames: number): void {
    this.shadowCadence = Math.max(1, Math.round(frames));
  }

  /** Places the camera for a rig's pose. Shadows follow the target, as they do for `follow`. */
  applyPose(pose: StagePose): void {
    this.camera.position.set(pose.position[0], pose.position[1], pose.position[2]);
    this.target.set(pose.target[0], pose.target[1], pose.target[2]);
    this.camera.lookAt(this.target);
    if (this.camera.fov !== pose.fov) {
      this.camera.fov = pose.fov;
      this.camera.updateProjectionMatrix();
    }
    this.placeShadowLight();
    this.camera.updateMatrixWorld();
    this.projection.multiplyMatrices(this.camera.projectionMatrix, this.camera.matrixWorldInverse);
    this.frustum.setFromProjectionMatrix(this.projection);
  }

  /** In first person the camera sees the headless body; everywhere else, the whole one. */
  setFirstPersonView(enabled: boolean): void {
    if (enabled) {
      this.camera.layers.enable(FIRST_PERSON_ONLY_LAYER);
      this.camera.layers.disable(THIRD_PERSON_ONLY_LAYER);
    } else {
      this.camera.layers.disable(FIRST_PERSON_ONLY_LAYER);
      this.camera.layers.enable(THIRD_PERSON_ONLY_LAYER);
    }
  }

  /**
   * Fades boxes between the camera and a point. Presentation only: colliders and what actors can
   * perceive are not affected. Shadows still fall, because the box is still drawn.
   */
  setCutaway(focus: Vec3 | null, hits: (from: Vec3, to: Vec3, center: Vec3, halfExtents: Vec3) => boolean): void {
    // With nothing to fade, the batches draw the boxes, structures and tall models.
    this.boxBatches.setActive(focus === null);
    this.structureBatches.setActive(focus === null);
    this.cutawayModelBatches.visible = focus === null;
    this.cutawayModelSolos.visible = focus !== null;
    if (focus === null) {
      if (!this.cutawayActive) return;
      this.renderer.shadowMap.needsUpdate = true;
      this.cutawayActive = false;
      for (const mesh of this.staticMeshes) {
        const material = mesh.material as THREE.MeshStandardMaterial;
        if (material.transparent) material.opacity = 1;
      }
      for (const item of this.cutawayModels) for (const material of item.materials) material.opacity = 1;
      for (const item of this.cutawayWalls) for (const material of item.materials) material.opacity = 1;
      return;
    }
    if (!this.cutawayActive) this.renderer.shadowMap.needsUpdate = true;
    this.cutawayActive = true;
    const from: Vec3 = [this.camera.position.x, this.camera.position.y, this.camera.position.z];
    for (const mesh of this.staticMeshes) {
      const material = mesh.material as THREE.MeshStandardMaterial;
      if (!material.transparent) continue;
      const { center, halfExtents } = mesh.userData as { center: Vec3; halfExtents: Vec3 };
      material.opacity = hits(from, focus, center, halfExtents) ? CUTAWAY_OPACITY : 1;
    }
    for (const { materials, center, halfExtents } of this.cutawayModels) {
      const opacity = hits(from, focus, center, halfExtents) ? CUTAWAY_OPACITY : 1;
      for (const material of materials) material.opacity = opacity;
    }
    for (const { materials, center, halfExtents } of this.cutawayWalls) {
      const opacity = hits(from, focus, center, halfExtents) ? CUTAWAY_OPACITY : 1;
      for (const material of materials) material.opacity = opacity;
    }
  }

  /** Finds what is under a screen point, in -1..1 coordinates. Actors and boxes compete by distance. */
  pick(x: number, y: number, volumes: readonly PickVolume[]): PickResult | null {
    this.pickPointer.set(x, y);
    this.camera.updateMatrixWorld();
    this.raycaster.setFromCamera(this.pickPointer, this.camera);
    let best: PickResult | null = null;
    let bestDistance = Infinity;
    const consider = (id: string, point: THREE.Vector3) => {
      const distance = point.distanceTo(this.raycaster.ray.origin);
      if (distance >= bestDistance) return;
      bestDistance = distance;
      best = { id, point: [point.x, point.y, point.z] };
    };
    // The raycaster does not skip hidden objects by itself.
    const structures = this.structureMeshes.filter((mesh) => mesh.parent?.visible !== false);
    for (const hit of this.raycaster.intersectObjects([...this.staticMeshes.filter((mesh) => mesh.visible), ...this.placedMeshes, ...structures], false)) {
      consider(hit.object.name, hit.point);
      break;
    }
    for (const volume of volumes) {
      this.pickBox.min.set(volume.position[0] - volume.radius, volume.position[1], volume.position[2] - volume.radius);
      this.pickBox.max.set(volume.position[0] + volume.radius, volume.position[1] + volume.height, volume.position[2] + volume.radius);
      if (this.raycaster.ray.intersectBox(this.pickBox, this.pickHit)) consider(volume.id, this.pickHit);
    }
    if (this.groundProbe) {
      const { origin, direction } = this.raycaster.ray;
      const hit = this.groundProbe([origin.x, origin.y, origin.z], [direction.x, direction.y, direction.z]);
      if (hit) consider('ground', this.pickHit.set(hit[0], hit[1], hit[2]));
    }
    return best;
  }

  /**
   * The highest model surface straight below (x, z) between `top` and `bottom`, or null. Looks at the
   * drawn geometry, so it finds a sofa's cushion rather than its collider's top (SPEC §40.7).
   *
   * Only models whose bounds stand under the point are looked at, and of an instanced batch only the
   * instances that do; each is indexed by floor plan the first time (`DropIndex`). Casting a ray at
   * the model tree instead cost 4 to 14 ms a ray.
   */
  surfaceBelow(x: number, z: number, top: number, bottom: number): number | null {
    let best: number | null = null;
    const take = (h: number | null) => {
      if (h !== null && (best === null || h > best)) best = h;
    };
    const under = (box: THREE.Box3) => x >= box.min.x && x <= box.max.x && z >= box.min.z && z <= box.max.z && box.min.y <= top && box.max.y >= bottom;
    for (const [object, box] of this.roomModels) {
      // A model that can hide the view is drawn twice, in a batch and alone; the solo copy is enough.
      if (!under(box) || object.parent === this.cutawayModelBatches) continue;
      const batch = object as THREE.InstancedMesh;
      if (batch.isInstancedMesh) {
        let drops = this.instanceDrops.get(batch);
        if (!drops) {
          batch.geometry.boundingBox ?? batch.geometry.computeBoundingBox();
          drops = { boxes: [], indexes: [] };
          for (let i = 0; i < batch.count; i++) {
            batch.getMatrixAt(i, this.surfaceMatrix).premultiply(batch.matrixWorld);
            drops.boxes.push(batch.geometry.boundingBox!.clone().applyMatrix4(this.surfaceMatrix));
          }
          this.instanceDrops.set(batch, drops);
        }
        for (let i = 0; i < drops.boxes.length; i++) {
          if (!under(drops.boxes[i]!)) continue;
          let index = drops.indexes[i];
          if (!index) {
            batch.getMatrixAt(i, this.surfaceMatrix).premultiply(batch.matrixWorld);
            index = drops.indexes[i] = new DropIndex(batch.geometry, this.surfaceMatrix);
          }
          take(index.highest(x, z, top, bottom));
        }
        continue;
      }
      object.traverse((child) => {
        const mesh = child as THREE.Mesh;
        if (!mesh.isMesh || (mesh as THREE.InstancedMesh).isInstancedMesh) return;
        let index = this.meshDrops.get(mesh);
        if (!index) {
          mesh.updateWorldMatrix(true, false);
          index = new DropIndex(mesh.geometry, mesh.matrixWorld);
          this.meshDrops.set(mesh, index);
        }
        take(index.highest(x, z, top, bottom));
      });
    }
    return best;
  }

  /** Where a screen point meets the ground, ignoring anything standing on it. Null if it looks above the horizon. */
  groundPoint(x: number, y: number): Vec3 | null {
    this.pickPointer.set(x, y);
    this.camera.updateMatrixWorld();
    this.raycaster.setFromCamera(this.pickPointer, this.camera);
    if (this.groundProbe) {
      const { origin, direction } = this.raycaster.ray;
      return this.groundProbe([origin.x, origin.y, origin.z], [direction.x, direction.y, direction.z]);
    }
    const hit = this.raycaster.ray.intersectPlane(GROUND_PLANE, this.pickHit);
    return hit ? [hit.x, hit.y, hit.z] : null;
  }

  setRooms(units: readonly SceneUnit[], boxes: StaticBox[], structures: Structures): void {
    this.roomSource = { units, boxes, structures };
    this.rooms.configure(units, boxes, structures);
  }

  updateRooms(): void {
    this.rooms.update(this.camera.position, this.frustum, this.cutawayActive);
    for (const [object, bounds] of this.roomModels) this.setRoomVisible(object, this.rooms.sees(bounds));
  }

  setRoomVisible(object: THREE.Object3D, visible: boolean): void {
    if (object.parent === this.shadows.moving) {
      this.shadows.setMovingVisible(object, visible);
      return;
    }
    object.visible = visible;
    if (visible) this.hiddenByRoom.delete(object);
    else this.hiddenByRoom.add(object);
  }

  /** Tests against the frustum from the latest camera placement. */
  isVisible(position: Vec3, radius: number): boolean {
    this.sphere.center.set(position[0], position[1] + radius * 0.5, position[2]);
    this.sphere.radius = radius;
    return this.frustum.intersectsSphere(this.sphere) && this.rooms.sees(this.sphere.getBoundingBox(this.actorBounds));
  }

  /** Scales the renderer's pixel ratio (0.5..1) for adaptive/mobile quality without resizing layout. */
  setPixelRatioScale(scale: number): void {
    const clamped = Math.max(0.5, Math.min(1, scale));
    if (Math.abs(clamped - this.pixelRatioScale) < 0.01) return;
    this.pixelRatioScale = clamped;
    const ratio = Math.min(window.devicePixelRatio || 1, 2) * clamped;
    this.renderer.setPixelRatio(ratio);
    this.renderer.setSize(this.size.x, this.size.y, false);
    this.composer?.composer.setPixelRatio(ratio);
    this.composer?.composer.setSize(this.size.x, this.size.y);
    this.cinematic?.setSize(this.size.x, this.size.y, ratio);
  }

  /**
   * Toggles the low/mobile quality preset (SPEC §40.7): drops bloom and shadow passes
   * on constrained/mobile viewports while keeping full quality on desktop.
   */
  setLowQuality(low: boolean, artProfile?: ArtProfile): void {
    this.programsDirty = true;
    if (low) {
      this.applyCinematic(null);
      this.applyBloom(null);
      this.renderer.shadowMap.enabled = false;
      this.setPixelRatioScale(0.75);
    } else if (artProfile) {
      this.applyArtProfile(artProfile);
      this.setPixelRatioScale(1);
    }
  }

  resize(width: number, height: number): void {
    this.renderer.setSize(width, height, false);
    this.size.set(Math.max(1, width), Math.max(1, height));
    this.composer?.composer.setPixelRatio(this.renderer.getPixelRatio());
    this.composer?.composer.setSize(this.size.x, this.size.y);
    this.cinematic?.setSize(this.size.x, this.size.y, this.renderer.getPixelRatio());
    this.camera.aspect = width / Math.max(1, height);
    this.camera.updateProjectionMatrix();
  }

  /**
   * Gets an object ready to draw before it is added: its shaders compiled, off this thread where the
   * browser can, and each texture the GPU does not have yet sent on its own frame. Drawn cold, a
   * character's first frame holds the view still for most of a second.
   */
  async prepare(object: THREE.Object3D): Promise<void> {
    await this.withDisplayTarget(() => this.renderer.compileAsync(object, this.camera, this.scene));
    for (const texture of texturesOf(object)) {
      if ((this.renderer.properties.get(texture) as { __webglInit?: boolean }).__webglInit) continue;
      this.renderer.initTexture(texture);
      await new Promise((done) => requestAnimationFrame(done));
    }
    this.drawOnce(object);
  }

  /**
   * Draws `object` once, in the scene's light, into a one-pixel target. A skinned VRM's first draw
   * also compiles the shaders of its shadow, packs its blendshapes and uploads its meshes, which
   * held the view still for over a second when a character first walked into it.
   */
  private drawOnce(object: THREE.Object3D): void {
    const added = !object.parent;
    if (added) this.shadows.moving.add(object);
    const culled: THREE.Object3D[] = [];
    object.traverse((child) => {
      if (!child.frustumCulled) return;
      child.frustumCulled = false;
      culled.push(child);
    });
    const shown = object.visible;
    object.visible = true;
    const target = new THREE.WebGLRenderTarget(1, 1);
    const previous = this.renderer.getRenderTarget();
    this.renderer.shadowMap.needsUpdate = true;
    try {
      this.renderer.setRenderTarget(target);
      this.renderer.render(this.scene, this.camera);
    } finally {
      this.renderer.setRenderTarget(previous);
      target.dispose();
      object.visible = shown;
      for (const child of culled) child.frustumCulled = true;
      if (added) object.removeFromParent();
      this.renderer.shadowMap.needsUpdate = true;
    }
  }

  /** The bloom and cinematic passes draw into a linear target. Compiling for the canvas prepares a different program. */
  private withDisplayTarget<T>(compile: () => T): T {
    const previous = this.renderer.getRenderTarget();
    const target = this.cinematic?.target ?? this.composer?.composer.readBuffer ?? null;
    if (target === previous) return compile();
    this.renderer.setRenderTarget(target);
    try { return compile(); }
    finally { this.renderer.setRenderTarget(previous); }
  }

  private queuePrograms(root: THREE.Object3D): void {
    root.traverse(part => { if ((part as THREE.Mesh).isMesh) this.coldPrograms.add(part); });
  }

  /** Warm hidden geometry in small groups before a doorway or camera cut first exposes it. */
  private warmPrograms(): void {
    const mapping = this.scene.environment?.mapping;
    if (this.programsDirty || mapping !== this.programEnvironment) {
      this.programsDirty = false;
      this.programEnvironment = mapping;
      this.coldPrograms.clear();
      this.queuePrograms(this.scene);
    }
    if (!this.coldPrograms.size) return;
    for (const part of this.coldPrograms) {
      this.coldPrograms.delete(part);
      this.warmGroup.children.push(part);
      if (this.warmGroup.children.length === 12) break;
    }
    try { this.withDisplayTarget(() => this.renderer.compile(this.warmGroup, this.camera, this.scene)); }
    finally { this.warmGroup.children.length = 0; }
  }

  render(): void {
    this.sendColdTexture();
    this.boxBatches.sync();
    this.structureBatches.sync();
    // The shadow pass doubles character draws, so a far camera skips it on some frames.
    if (this.renderer.shadowMap.needsUpdate) this.shadows.invalidate();
    this.renderer.shadowMap.needsUpdate ||= this.frameIndex % this.shadowCadence === 0;
    this.frameIndex += 1;
    this.updateLightPool(performance.now() / 1000);
    this.warmPrograms();
    this.renderer.info.reset();
    if (this.cinematic) {
      const fog = this.scene.fog as THREE.Fog | THREE.FogExp2 | null;
      this.hazeColor.copy(fog ? fog.color : this.ambientLight.color);
      this.cinematic.render(this.scene, this.camera, { direction: this.sunOffset, color: this.shadowLight.color, intensity: this.shadowLight.intensity, haze: this.hazeColor });
    } else if (this.composer) this.composer.composer.render();
    else this.renderer.render(this.scene, this.camera);
  }

  /** Sends the GPU one waiting texture, skipping those already sent at their current version. */
  private sendColdTexture(): void {
    for (const texture of this.coldTextures) {
      this.coldTextures.delete(texture);
      if ((this.renderer.properties.get(texture) as { __version?: number }).__version === texture.version) continue;
      this.renderer.initTexture(texture);
      return;
    }
  }

  info(): RenderInfo {
    const { render, memory } = this.renderer.info;
    return { drawCalls: render.calls, triangles: render.triangles, textures: memory.textures, geometries: memory.geometries };
  }

  cameraInfo(): CameraInfo {
    const { x, y, z } = this.camera.position;
    return { position: [x, y, z], target: [this.target.x, this.target.y, this.target.z], fov: this.camera.fov };
  }

  /** Renders a fresh frame and reads it in the same task, while the buffer is still valid. */
  capturePng(): { base64: string; width: number; height: number } {
    this.render();
    const canvas = this.renderer.domElement;
    const data = canvas.toDataURL('image/png');
    return { base64: data.slice(data.indexOf(',') + 1), width: canvas.width, height: canvas.height };
  }

  /**
   * Read once and kept: asking WebGL makes the page wait for the GPU to finish what it was given,
   * about 20 ms in the high-rise, and the view reports its stats every second.
   */
  gpuName(): string {
    if (this.gpu === null) {
      const gl = this.renderer.getContext();
      const extension = gl.getExtension('WEBGL_debug_renderer_info');
      this.gpu = String(extension ? gl.getParameter(extension.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
    }
    return this.gpu;
  }

  dispose(): void {
    this.setStaticBoxes([]);
    this.setStructures({ walls: [] }, {}, () => undefined);
    this.boxBatches.dispose();
    this.structureBatches.dispose();
    this.setLights([]);
    this.applyCinematic(null);
    this.applyBloom(null);
    this.roomEnvironment?.dispose();
    this.setGroundPatches([]);
    this.playGeneration += 1;
    for (const child of [...this.playRoot.children]) (child as THREE.InstancedMesh).dispose();
    this.modelGeneration += 1;
    this.clearModels();
    for (const name of [...this.debugLayers.keys()]) this.setDebugLayer(name, null);
    this.placeholderGeometry.dispose();
    this.placeholderMaterial.dispose();
    this.shadows.dispose();
    this.renderer.dispose();
    // Browsers limit live WebGL contexts, so a closed preview must not keep one.
    this.renderer.forceContextLoss();
  }
}
