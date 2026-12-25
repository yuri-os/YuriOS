import * as THREE from 'three';
import type { EnvironmentState, Vec3 } from '@yuri3d/schema';
import { SLAB, insideRing, moonPhase, skyLight, wallPieces, type BuildingLayout, type SkyLight, type WorldModel } from '@yuri3d/world';
import { meshKinds, regionKey, type CookedRegion } from './region.ts';
import type { RoomVisibility } from '../room-visibility.ts';
import { Skyline } from './skyline.ts';
import type { Regions } from './load.ts';
import type { WorldQuality } from './auto-quality.ts';
import { ChunkBatch } from './batch.ts';
import { localBuilder, modelOf, workerBuilder, type Builder, type ChunkMeshes, type WorldFiles } from './builder.ts';
import { GrassLayer, NearMaps, type GrassFootprint } from './grass.ts';
import { paintProceduralGround } from './ground-textures.ts';
import { createWorldUniforms, glassMaterial, roadMaterial, surfaceMaterial, terrainMaterial, waterMaterial, waveNormals, type WorldUniforms } from './materials.ts';
import type { BuildingDetail, MeshData } from './meshes.ts';
import { Precipitation, SkyDome } from './sky.ts';
import { LAYER, SURFACE_LAYERS } from './surfaces.ts';
import { TreeLayer } from './trees.ts';

/**
 * Draws an imported world: ground in batched quadtree tiles that grow coarser with distance,
 * buildings as painted shells far off and whole within reach, roads, water, trees, grass, sky and
 * weather. Triangles are made in a worker; this page only uploads them and decides what is near.
 */

export type { WorldQuality };

export interface WorldRendererOptions {
  files: WorldFiles;
  movingCasters?: THREE.Group;
  rooms?: RoomVisibility;
  setRoomVisible?(object: THREE.Object3D, visible: boolean): void;
  /** A project asset's URL, or undefined when the project lacks it. */
  assetUrl(id: string): string | undefined;
  quality?: WorldQuality;
  /** Makes a worker to build in, in place of the default one. Where there are no workers, building happens in this page between frames. */
  createWorker?: () => Worker;
  /** Authored scene floor/plaza footprints that should stay clear of 3D grass blades. */
  grassExclusions?: readonly GrassFootprint[];
  onError?(message: string): void;
}

/** What the stage should light the world with this frame. */
export interface WorldLighting {
  direction: Vec3;
  color: Vec3;
  intensity: number;
  sky: Vec3;
  ground: Vec3;
  ambient: number;
  fog: { color: Vec3; density: number };
}

export interface WorldRenderStats {
  terrainTiles: number;
  chunks: number;
  buildingsWhole: number;
  trees: number;
  pending: number;
}

/** `wholeLimit` caps the buildings drawn whole, nearest first: a city block has hundreds within reach. */
const QUALITY: Record<WorldQuality, { grassRadius: number; grassSpacing: number; detailRadius: number; wholeLimit: number; textureSize: number; trees: { near: number; mid: number; far: number }; split: number; drops: number }> = {
  low: { grassRadius: 0, grassSpacing: 1, detailRadius: 40, wholeLimit: 24, textureSize: 256, trees: { near: 25, mid: 90, far: 450 }, split: 1.4, drops: 5000 },
  medium: { grassRadius: 26, grassSpacing: 0.28, detailRadius: 55, wholeLimit: 40, textureSize: 512, trees: { near: 35, mid: 120, far: 700 }, split: 1.7, drops: 9000 },
  high: { grassRadius: 38, grassSpacing: 0.24, detailRadius: 70, wholeLimit: 64, textureSize: 512, trees: { near: 50, mid: 180, far: 1100 }, split: 2.0, drops: 14000 },
  ultra: { grassRadius: 44, grassSpacing: 0.22, detailRadius: 85, wholeLimit: 88, textureSize: 512, trees: { near: 65, mid: 240, far: 1400 }, split: 2.2, drops: 18000 },
};
const TILE_CELLS = 32;
/** Requests to the builder at once, so a near tile is never stuck behind a queue of far ones. */
const MAX_PENDING = 10;
/** Whole buildings have requests of their own, so they are not kept waiting while a city's chunks load. */
const MAX_PENDING_WHOLE = 4;
const DOOR_REACH = 1.6;
/** How far the camera moves before the chunks in reach are listed again, once all of them are in hand. */
const CHUNK_RECHECK = 8;
/** How far the camera moves before the ground's tiles are chosen again, unless a request has settled since. */
const TERRAIN_RECHECK = 4;
/** How far the focus moves before nearby whole-building candidates are re-evaluated. */
const WHOLE_RECHECK = 4;
const DEFAULT_VIEW = 1500;

interface TerrainTile {
  key: string;
  x0: number;
  z0: number;
  size: number;
  ready: boolean;
  visible: boolean;
  pending: boolean;
  used: number;
}

interface ChunkView {
  key: string;
  cx: number;
  cz: number;
  pending: boolean;
  used: number;
}

interface WholeBuilding {
  index: number;
  objects: THREE.Object3D[];
  bounds: THREE.Box3;
  doors: Float32Array;
  /** Each door's swing now, 0 shut to 1 open. */
  swing: Float32Array;
  doorMesh: THREE.InstancedMesh | null;
  pending: boolean;
  wanted: boolean;
}

/** Turns a built mesh into a geometry. */
export function geometryOf(data: MeshData): THREE.BufferGeometry {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(data.positions, 3));
  geometry.setAttribute('normal', new THREE.BufferAttribute(data.normals, 3));
  for (const [name, attribute] of Object.entries(data.attributes)) geometry.setAttribute(name, new THREE.BufferAttribute(attribute.array, attribute.size));
  geometry.setIndex(new THREE.BufferAttribute(data.indices, 1));
  if (data.bounds) {
    geometry.boundingBox = new THREE.Box3(new THREE.Vector3(...data.bounds.min), new THREE.Vector3(...data.bounds.max));
    geometry.boundingSphere = geometry.boundingBox.getBoundingSphere(new THREE.Sphere());
  } else {
    geometry.computeBoundingSphere();
    geometry.computeBoundingBox();
  }
  return geometry;
}

export class WorldRenderer {
  readonly root = new THREE.Group();
  readonly world: WorldModel;
  private readonly rooms?: RoomVisibility;
  private readonly setRoomVisible: (object: THREE.Object3D, visible: boolean) => void;
  private readonly streamBox = new THREE.Box3();
  private nextVisibilityCheck = 0;
  private wasIndoors = false;
  private readonly regionViews = new Map<string, { objects: THREE.Mesh[]; users: number }>();
  private readonly regions?: Regions;
  private readonly skyline?: Skyline;
  private readonly movingCasters: THREE.Group;
  private installedRegion = false;
  private readonly uploads: (() => void)[] = [];
  private readonly retryAt = new Map<string, number>();
  private readonly renderer: THREE.WebGLRenderer;
  private readonly scene: THREE.Scene;
  private readonly builder: Builder;
  private readonly uniforms: WorldUniforms;
  private quality: (typeof QUALITY)[WorldQuality];
  /** How painted the sky and light are, 0 to 1: an art profile's `cinematic.vivid`. */
  vivid = 0;
  private readonly viewDistance: number;
  private readonly onError: (message: string) => void;
  private readonly materials: {
    terrain: THREE.Material;
    shell: THREE.Material;
    shellDepth: THREE.Material;
    exterior: THREE.Material;
    /**
     * The bridges' own, though they look like `exterior`: a material drawn both in a batch and alone
     * would have its shader swapped for the other kind each time, every frame.
     */
    bridge: THREE.Material;
    bridgeDepth: THREE.Material;
    interior: THREE.Material;
    road: THREE.Material;
    glass: THREE.Material;
    water: THREE.ShaderMaterial;
    door: THREE.MeshStandardMaterial;
  };
  private readonly disposables: { dispose(): void }[] = [];
  private readonly tiles = new Map<string, TerrainTile>();
  private readonly rootTiles: { x0: number; z0: number; size: number }[] = [];
  private readonly minTile: number;
  /** Where the ground's tiles were last chosen, and whether a request has settled since, which may change the choice. */
  private terrainAt: [number, number, number] | null = null;
  private terrainDirty = true;
  private readonly chunks = new Map<string, ChunkView>();
  /** Terrain tiles and every chunk's shells, roads, bridges and water, a draw call each. */
  private readonly batches: { terrain: ChunkBatch; shells: ChunkBatch; roads: ChunkBatch; bridges: ChunkBatch; water: ChunkBatch };
  /** Where the chunks in reach were last listed, and whether every one of them had been asked for then. */
  private chunksListedAt: [number, number] | null = null;
  private chunksComplete = false;
  private nearbyChunks: [number, number][] = [];
  private wholeAt: [number, number, number] | null = null;
  private wholeDirty = true;
  private detailScale = 1;
  private readonly chunkFirst = new Map<string, number>();
  private readonly buildingChunk: { cx: number; cz: number; index: number; minX: number; minZ: number; maxX: number; maxZ: number; minY: number; maxY: number }[] = [];
  private readonly whole = new Map<number, WholeBuilding>();
  private readonly hidden: THREE.DataTexture;
  private readonly trees: TreeLayer;
  private readonly maps: NearMaps;
  private grass: GrassLayer | null;
  private readonly sky: SkyDome;
  private weather: Precipitation;
  private readonly doorGeometry: THREE.BoxGeometry;
  private pending = 0;
  private pendingWhole = 0;
  private frame = 0;
  private seconds = 0;
  private flash = 0;
  private nextFlash = 8;
  private lastLight: SkyLight | null = null;
  private disposed = false;
  /** The slowest each step took since `takeTimings`, in ms. */
  private timings: Record<string, number> = {};
  private readonly matrix = new THREE.Matrix4();
  private readonly quaternion = new THREE.Quaternion();
  private readonly up = new THREE.Vector3(0, 1, 0);
  private readonly focusVec = new THREE.Vector3();
  private readonly doorPos = new THREE.Vector3();
  private readonly doorScale = new THREE.Vector3();

  constructor(renderer: THREE.WebGLRenderer, scene: THREE.Scene, options: WorldRendererOptions) {
    this.rooms = options.rooms;
    this.setRoomVisible = options.setRoomVisible ?? ((object, visible) => { object.visible = visible; });
    this.regions = options.files.regions;
    this.movingCasters = options.movingCasters ?? this.root;
    if (this.regions) {
      this.skyline = new Skyline(this.regions.index, options.files.file.chunks);
      this.root.add(this.skyline.mesh);
    }
    this.renderer = renderer;
    this.scene = scene;
    this.world = modelOf(options.files);
    this.quality = QUALITY[options.quality ?? 'high'];
    this.viewDistance = options.files.settings.viewDistance ?? DEFAULT_VIEW;
    this.onError = options.onError ?? ((message) => console.warn(message));
    this.root.name = 'world';
    scene.add(this.root);

    let builder: Builder | null = null;
    try {
      // Written out here, so a bundler sees the worker and builds it as its own file.
      const worker = options.createWorker ? options.createWorker() : typeof Worker !== 'undefined' ? new Worker(new URL('./worker.ts', import.meta.url), { type: 'module' }) : null;
      if (worker) builder = workerBuilder(worker, options.files);
    } catch (error) {
      this.onError(`world: no worker (${String(error)}), building in the page`);
    }
    this.builder = builder ?? localBuilder(this.world);

    this.uniforms = createWorldUniforms();
    this.uniforms.uSurfaces.value = this.surfaceTexture(options.assetUrl);
    const land = this.world.land;
    const landTexture = new THREE.DataTexture(land.data, land.columns, land.rows, THREE.RedFormat, THREE.UnsignedByteType);
    landTexture.needsUpdate = true;
    this.uniforms.uLand.value = landTexture;
    this.uniforms.uLandInfo.value.set(land.originX, land.originZ, land.cellSize);
    this.uniforms.uLandSize.value.set(land.columns, land.rows);
    this.disposables.push(landTexture);

    // Buildings are numbered in chunk order, so a shell knows which byte says it is hidden.
    let total = 0;
    for (const [ordinal, key] of this.world.file.chunks.entries()) {
      const [cx, cz] = key.split('_').map(Number) as [number, number];
      this.chunkFirst.set(key, total);
      this.indexBuildings(cx, cz, total);
      total += this.regions?.index.counts[ordinal] ?? this.world.chunk(cx, cz)?.buildings.length ?? 0;
    }
    const width = 256;
    this.hidden = new THREE.DataTexture(new Uint8Array(width * Math.max(1, Math.ceil(total / width))), width, Math.max(1, Math.ceil(total / width)), THREE.RedFormat, THREE.UnsignedByteType);
    this.hidden.needsUpdate = true;
    this.uniforms.uHidden.value = this.hidden;
    this.disposables.push(this.hidden);

    const snow = LAYER['snow']!;
    const rock = LAYER['rock']!;
    const shell = surfaceMaterial(this.uniforms, { exterior: true, shell: true, snowLayer: snow });
    shell.shadowSide = THREE.DoubleSide;
    const shellDepth = new THREE.MeshDepthMaterial({ depthPacking: THREE.RGBADepthPacking });
    shellDepth.onBeforeCompile = (shader) => {
      shader.uniforms['uHidden'] = this.uniforms.uHidden;
      shader.vertexShader = shader.vertexShader
        .replace('#include <common>', '#include <common>\nattribute float building;\nuniform sampler2D uHidden;')
        .replace('#include <begin_vertex>', `#include <begin_vertex>
{
  ivec2 hiddenSize = textureSize(uHidden, 0);
  int b = int(building + 0.5);
  if (texelFetch(uHidden, ivec2(b % hiddenSize.x, b / hiddenSize.x), 0).r > 0.5) transformed = vec3(0.0, -1.0e6, 0.0);
}`);
    };
    shellDepth.customProgramCacheKey = () => 'yuri3d-shell-depth';
    const normals = waveNormals();
    this.disposables.push(normals);
    this.materials = {
      terrain: terrainMaterial(this.uniforms, snow, rock),
      shell,
      shellDepth,
      exterior: surfaceMaterial(this.uniforms, { exterior: true, shell: false, snowLayer: snow }),
      bridge: surfaceMaterial(this.uniforms, { exterior: true, shell: false, snowLayer: snow }),
      bridgeDepth: new THREE.MeshDepthMaterial(),
      interior: surfaceMaterial(this.uniforms, { exterior: false, shell: false, snowLayer: snow }),
      road: roadMaterial(this.uniforms, snow),
      glass: glassMaterial(this.uniforms),
      water: waterMaterial(this.uniforms, normals),
      door: new THREE.MeshStandardMaterial({ color: '#7a5636', roughness: 0.7 }),
    };
    this.materials.water.uniforms['uWeather'] = this.uniforms.uWeather;
    this.materials.water.uniforms['uWind'] = this.uniforms.uWind;
    this.disposables.push(...Object.values(this.materials));
    this.batches = {
      terrain: new ChunkBatch(this.root, this.materials.terrain, { name: 'terrain', castShadow: false, receiveShadow: true, initialChunks: 256 }),
      shells: new ChunkBatch(this.root, this.materials.shell, { name: 'buildings', castShadow: true, receiveShadow: true, customDepthMaterial: this.materials.shellDepth }),
      roads: new ChunkBatch(this.root, this.materials.road, { name: 'roads', castShadow: false, receiveShadow: true }),
      bridges: new ChunkBatch(this.root, this.materials.bridge, { name: 'bridges', castShadow: true, receiveShadow: true, customDepthMaterial: this.materials.bridgeDepth }),
      water: new ChunkBatch(this.root, this.materials.water, { name: 'water', castShadow: false, receiveShadow: false, renderOrder: 1 }),
    };
    this.doorGeometry = new THREE.BoxGeometry(1, 1, 0.05).translate(0.5, 0.5, 0);
    this.disposables.push(this.doorGeometry);

    // Urban density drives night skyline reflections on water and atmospheric horizon bounce.
    const cityGlow = Math.min(1.15, Math.max(0.18, total / 2500));
    this.materials.water.uniforms['uCityGlow']!.value = cityGlow;

    // The ground's tiles: as fine as the height data, no finer, and as few roots as cover the world.
    const { min, max } = this.world.file.bounds;
    this.minTile = this.world.terrain.spacing * TILE_CELLS;
    const span = Math.max(max[0] - min[0], max[1] - min[1]);
    let rootSize = this.minTile;
    while (rootSize < span && rootSize < this.minTile * 64) rootSize *= 2;
    for (let z = min[1]; z < max[1]; z += rootSize) for (let x = min[0]; x < max[0]; x += rootSize) this.rootTiles.push({ x0: x, z0: z, size: rootSize });

    const barkUrl = options.assetUrl('texture.world-bark');
    const bark = barkUrl ? new THREE.TextureLoader().load(barkUrl, undefined, undefined, () => this.onError('world: texture texture.world-bark did not load')) : null;
    if (bark) {
      bark.wrapS = bark.wrapT = THREE.RepeatWrapping;
      bark.colorSpace = THREE.SRGBColorSpace;
      this.disposables.push(bark);
    }
    this.trees = new TreeLayer(renderer, this.uniforms, bark, this.quality.trees);
    this.root.add(this.trees.group);
    this.maps = new NearMaps(this.world, options.grassExclusions);
    this.grass = this.quality.grassRadius > 0 ? new GrassLayer(this.uniforms, this.maps, this.quality.grassRadius, this.quality.grassSpacing) : null;
    if (this.grass) this.root.add(this.grass.mesh);
    this.sky = new SkyDome(renderer);
    this.sky.setCityGlow(cityGlow);
    this.root.add(this.sky.mesh);
    this.weather = new Precipitation(this.maps.cover, this.maps.coverInfo, this.quality.drops, Math.round(this.quality.drops * 0.6));
    this.root.add(this.weather.rain, this.weather.snow);
  }

  private indexBuildings(cx: number, cz: number, first: number): void {
    const buildings = this.world.chunk(cx, cz)?.buildings ?? [];
    buildings.forEach((building, index) => {
      let minX = Infinity, minZ = Infinity, maxX = -Infinity, maxZ = -Infinity;
      for (let i = 0; i < building.points.length; i += 2) {
        minX = Math.min(minX, building.points[i]!);
        maxX = Math.max(maxX, building.points[i]!);
        minZ = Math.min(minZ, building.points[i + 1]!);
        maxZ = Math.max(maxZ, building.points[i + 1]!);
      }
      this.buildingChunk[first + index] = { cx, cz, index, minX, minZ, maxX, maxZ, minY: building.base + (building.minHeight ?? 0), maxY: building.base + building.height };
    });
  }

  // --- Textures

  /** One array of every surface, each layer a project texture made the same size, or its colour. */
  private surfaceTexture(assetUrl: (id: string) => string | undefined): THREE.DataArrayTexture {
    const size = this.quality.textureSize;
    const layers = SURFACE_LAYERS.length;
    const data = new Uint8Array(size * size * 4 * layers);
    let seed = 3;
    const random = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    SURFACE_LAYERS.forEach((layer, index) => {
      const offset = index * size * size * 4;
      const [r, g, b] = layer.color.map((value) => Math.round(Math.pow(value, 1 / 2.2) * 255)) as [number, number, number];
      for (let i = 0; i < size * size; i++) {
        const n = 0.9 + random() * 0.2;
        data[offset + i * 4] = Math.min(255, r * n);
        data[offset + i * 4 + 1] = Math.min(255, g * n);
        data[offset + i * 4 + 2] = Math.min(255, b * n);
        data[offset + i * 4 + 3] = 255;
      }
    });
    const texture = new THREE.DataArrayTexture(data, size, size, layers);
    texture.format = THREE.RGBAFormat;
    texture.type = THREE.UnsignedByteType;
    texture.colorSpace = THREE.SRGBColorSpace;
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    texture.magFilter = THREE.LinearFilter;
    texture.minFilter = THREE.LinearMipmapLinearFilter;
    texture.generateMipmaps = true;
    texture.anisotropy = Math.min(8, this.renderer.capabilities.getMaxAnisotropy());
    texture.needsUpdate = true;
    this.disposables.push(texture);
    void this.loadSurfaces(texture, data, size, assetUrl);
    return texture;
  }

  /** Draws each texture into its layer when it arrives, then sends the array to the GPU once. */
  private async loadSurfaces(texture: THREE.DataArrayTexture, data: Uint8Array, size: number, assetUrl: (id: string) => string | undefined): Promise<void> {
    if (typeof document === 'undefined' && typeof OffscreenCanvas === 'undefined') return;
    const canvas = typeof OffscreenCanvas !== 'undefined' ? new OffscreenCanvas(size, size) : Object.assign(document.createElement('canvas'), { width: size, height: size });
    const context = canvas.getContext('2d', { willReadFrequently: true }) as CanvasRenderingContext2D | null;
    if (!context) return;
    const missing: string[] = [];
    const procedural = new Set<number>();
    // Paint seamless top-down procedural ground layers synchronously so they appear on frame 1
    // without racing the shared canvas against async asset fetches.
    SURFACE_LAYERS.forEach((layer, index) => {
      if (paintProceduralGround(layer.asset, context, size)) {
        data.set(context.getImageData(0, 0, size, size).data, index * size * size * 4);
        texture.addLayerUpdate(index);
        procedural.add(index);
      }
    });
    if (procedural.size && !this.disposed) texture.needsUpdate = true;
    await Promise.all(SURFACE_LAYERS.map(async (layer, index) => {
      if (procedural.has(index)) return;
      const url = assetUrl(layer.asset);
      if (!url) {
        missing.push(layer.asset);
        return;
      }
      try {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const bitmap = await createImageBitmap(await response.blob(), { resizeWidth: size, resizeHeight: size, resizeQuality: 'high' });
        if (this.disposed) return;
        context.clearRect(0, 0, size, size);
        context.drawImage(bitmap, 0, 0, size, size);
        bitmap.close();
        data.set(context.getImageData(0, 0, size, size).data, index * size * size * 4);
        texture.addLayerUpdate(index);
      } catch (error) {
        this.onError(`world: texture ${layer.asset} did not load (${String(error)})`);
      }
    }));
    if (missing.length) this.onError(`world: no texture for ${missing.join(', ')}, drawn in plain colours`);
    if (!this.disposed) texture.needsUpdate = true;
  }

  // --- Each frame

  /**
   * Brings the world up to date for a camera: what is near enough to draw and how finely, the sky,
   * the light and the weather. `actors` open doors they come close to. Returns the light to use.
   */
  update(camera: THREE.PerspectiveCamera, focus: Vec3 | null, actors: readonly Vec3[], environment: EnvironmentState | null, dtSeconds: number): WorldLighting {
    this.frame += 1;
    this.seconds += dtSeconds;
    const cx = camera.position.x;
    const cz = camera.position.z;
    const centre = focus ?? [cx, camera.position.y, cz];
    const env = environment ?? { time: 11, day: 0, dayOfYear: 172, latitude: this.world.file.origin.lat, weather: 'clear', previous: 'clear', intensity: 1, wind: [1.5, 0.5], wetness: 0, snow: 0 } satisfies EnvironmentState;
    const light = this.vivid > 0 ? this.paint(skyLight(env), this.vivid) : skyLight(env);
    this.sky.setVivid(this.vivid);
    this.lastLight = light;

    const started = performance.now();
    let at = started;
    const deadline = performance.now() + 2;
    // WebGL uploads a new region on its first draw, after these callbacks return.
    // Charge one new region per frame even when constructing its buffer views is cheap.
    this.installedRegion = false;
    while (this.uploads.length && !this.installedRegion && performance.now() < deadline) this.uploads.shift()!();
    this.updateTerrain(camera);
    at = this.lap('ground', at);
    this.updateChunks(cx, cz);
    at = this.lap('chunks', at);
    this.updateWhole(centre);
    if (this.rooms) {
      for (const region of this.regionViews.values()) for (const mesh of region.objects) {
        const visible = this.rooms.sees(mesh.geometry.boundingBox!);
        if (visible !== mesh.visible) this.setRoomVisible(mesh, visible);
      }
      for (const building of this.whole.values()) {
        if (building.pending) continue;
        const visible = this.rooms.sees(building.bounds);
        for (const part of building.objects) if (visible !== part.visible) this.setRoomVisible(part, visible);
      }
    }
    at = this.lap('whole buildings', at);
    this.updateDoors(actors, dtSeconds);
    at = this.lap('doors', at);
    if (this.trees.update(cx, cz)) this.renderer.shadowMap.needsUpdate = true;
    at = this.lap('trees', at);
    this.maps.update(centre[0], centre[2], 12, !!this.regions);
    at = this.lap('maps', at);
    this.grass?.update(centre[0], centre[2], focus ? this.focusVec.set(focus[0], focus[1], focus[2]) : null);
    at = this.lap('grass', at);

    // Lightning in a storm: now and then the sky flashes. Only how it looks, so not seeded.
    if (env.weather === 'storm' && env.intensity > 0.5) {
      this.nextFlash -= dtSeconds;
      if (this.nextFlash <= 0) {
        this.flash = 1;
        this.nextFlash = 4 + Math.random() * 14;
      }
    }
    this.flash = Math.max(0, this.flash - dtSeconds * 5);
    const flash = this.flash > 0.6 || (this.flash > 0.2 && this.flash < 0.35) ? this.flash : 0;

    const u = this.uniforms;
    u.uWeather.value.set(env.wetness, env.snow, light.rain, this.seconds);
    u.uNight.value = light.night;
    u.uSunDir.value.set(...light.direct);
    u.uSunLight.value.setRGB(...light.directColor).multiplyScalar(light.directIntensity);
    u.uWind.value.set(env.wind[0], env.wind[1]);
    this.sky.update(camera, light, moonPhase(env.dayOfYear), env.wind, this.seconds, flash);
    this.weather.update(camera.position, light.rain, light.snow, env.wind, this.seconds, 1 - light.night);
    const water = this.materials.water.uniforms;
    (water['uSunDir']!.value as THREE.Vector3).set(...light.direct);
    (water['uSunColor']!.value as THREE.Color).setRGB(...light.directColor).multiplyScalar(Math.min(1.5, light.directIntensity));
    (water['uSky']!.value as THREE.Color).setRGB(...light.skyColor);
    (water['uHorizon']!.value as THREE.Color).setRGB(...light.fogColor);
    water['uAmbient']!.value = Math.max(0.05, light.ambientIntensity * (1 - light.night * 0.9));

    // Bright surfaces need the sky's light on them; it is blurred again only when the sky has changed.
    this.scene.environment = this.sky.environment(this.renderer, light, this.seconds);
    this.scene.environmentIntensity = 0.45 + 0.35 * (1 - light.night);
    this.lap('sky and weather', at);
    this.lap('update', started);

    // The air: thick enough at the view distance that nothing ends at a line, thicker in bad weather.
    const reach = 1.6 / this.viewDistance;
    const density = Math.sqrt(reach * reach + light.fogDensity * light.fogDensity * 4);
    const fogScale = 1 + flash;
    return {
      direction: light.direct,
      color: light.directColor,
      intensity: light.directIntensity + flash * 2,
      sky: light.skyColor,
      ground: light.groundColor,
      ambient: light.ambientIntensity * 0.55 + flash * 1.5,
      fog: { color: [light.fogColor[0] * fogScale, light.fogColor[1] * fogScale, light.fogColor[2] * fogScale], density },
    };
  }

  /** Moves the light toward a painted look: a deeper sky, a stronger sun, and shade the colour of the sky. */
  private paint(light: SkyLight, vivid: number): SkyLight {
    const grey = Math.min(1, Math.max(0, (light.turbidity - 2.5) / 9.5));
    const day = Math.min(1, Math.max(0, (light.sun[1] + 0.06) / 0.2));
    const low = 1 - Math.min(1, Math.max(0, (light.sun[1] - 0.05) / 0.4));
    const amount = vivid * (1 - grey) * day;
    // A painted night is blue and can be seen in: moonlight, not darkness.
    const night = vivid * light.night;
    const blend = (from: Vec3, high: Vec3, warm: Vec3, dark: Vec3): Vec3 =>
      [0, 1, 2].map((i) => {
        const lit = from[i]! + (high[i]! + (warm[i]! - high[i]!) * low - from[i]!) * amount;
        return lit + (dark[i]! - lit) * night * (1 - 0.35 * grey);
      }) as Vec3;
    return {
      ...light,
      skyColor: blend(light.skyColor, [0.07, 0.24, 0.62], [0.15, 0.2, 0.48], [0.035, 0.07, 0.19]),
      fogColor: blend(light.fogColor, [0.5, 0.72, 0.94], [0.74, 0.58, 0.6], [0.06, 0.1, 0.2]),
      directIntensity: light.directIntensity * (1 + 0.2 * vivid + 4 * night),
      // The deeper sky colour carries less light, so there is more of it.
      ambientIntensity: light.ambientIntensity * (1 + 1.3 * amount) + 2.4 * night,
    };
  }

  setQuality(tier: WorldQuality): void {
    const quality = QUALITY[tier];
    if (quality === this.quality) return;
    this.quality = quality;
    this.grass?.dispose();
    this.grass = quality.grassRadius ? new GrassLayer(this.uniforms, this.maps, quality.grassRadius, quality.grassSpacing) : null;
    if (this.grass) this.root.add(this.grass.mesh);
    this.weather.dispose();
    this.weather = new Precipitation(this.maps.cover, this.maps.coverInfo, quality.drops, Math.round(quality.drops * 0.6));
    this.root.add(this.weather.rain, this.weather.snow);
    this.detailScale = -1;
    this.setDetailScale(1);
  }

  /** Scales LOD, tree and whole-building radii at runtime (for adaptive quality). */
  setDetailScale(scale: number): void {
    const clamped = Math.max(0.65, Math.min(1.3, scale));
    if (Math.abs(clamped - this.detailScale) < 0.02) return;
    this.detailScale = clamped;
    this.terrainDirty = true;
    this.wholeDirty = true;
    this.trees.setDistances({
      near: Math.round(this.quality.trees.near * clamped),
      mid: Math.round(this.quality.trees.mid * clamped),
      far: Math.round(this.quality.trees.far * clamped),
    });
  }

  get light(): SkyLight | null {
    return this.lastLight;
  }

  /** Keeps the slowest time of a step, and returns now, for the next step to start from. */
  private lap(step: string, since: number): number {
    const now = performance.now();
    if (now - since > (this.timings[step] ?? 0)) this.timings[step] = now - since;
    return now;
  }

  /**
   * The slowest each step took since the last call, in ms: the parts of `update`, and the work done
   * when the worker hands back a ground tile, a chunk or a building, which runs between frames.
   */
  takeTimings(): Record<string, number> {
    const timings = this.timings;
    this.timings = {};
    return timings;
  }

  private request<T>(request: Parameters<Builder['request']>[0], done: (result: T) => void, failed: () => void): void {
    const whole = request.type === 'detail';
    const settle = () => {
      if (whole) {
        this.pendingWhole -= 1;
        this.wholeDirty = true;
      } else {
        this.pending -= 1;
        // A free request slot or a new tile can change what the ground shows.
        this.terrainDirty = true;
      }
    };
    if (whole) this.pendingWhole += 1;
    else this.pending += 1;
    const job = this.builder.request(request);
    job.then((result) => {
      if (!this.disposed) this.uploads.push(() => { settle(); done(result as T); });
    }, (error: unknown) => {
      settle();
      if (this.disposed) return;
      this.onError(`world: could not build ${request.type} (${String(error)})`);
      failed();
    });
  }

  // --- Ground

  private tile(x0: number, z0: number, size: number): TerrainTile {
    const key = `${size}:${x0}:${z0}`;
    let tile = this.tiles.get(key);
    if (!tile) {
      tile = { key, x0, z0, size, ready: false, visible: false, pending: false, used: 0 };
      this.tiles.set(key, tile);
    }
    return tile;
  }

  private ensureTile(tile: TerrainTile): void {
    if (tile.ready || tile.pending || this.pending >= MAX_PENDING) return;
    tile.pending = true;
    this.request<MeshData>({ type: 'terrain', x0: tile.x0, z0: tile.z0, size: tile.size, cells: TILE_CELLS }, (data) => {
      const started = performance.now();
      tile.pending = false;
      if (this.tiles.get(tile.key) !== tile) return;
      const geometry = geometryOf(data);
      this.batches.terrain.add(tile.key, geometry, false);
      geometry.dispose();
      tile.ready = true;
      tile.visible = false;
      this.lap('ground tile arrives', started);
    }, () => { tile.pending = false; });
  }

  /**
   * Splits a tile while the camera is close to it compared with its size, but only once all four of
   * its children are ready, so the ground never has a hole while finer tiles arrive. All tiles share
   * one `BatchedMesh`, collapsing ~200 ground draw calls to a single draw.
   */
  private updateTerrain(camera: THREE.PerspectiveCamera): void {
    const { x, y, z } = camera.position;
    const at = this.terrainAt;
    if (!this.terrainDirty && at && Math.hypot(x - at[0], y - at[1], z - at[2]) < TERRAIN_RECHECK) return;
    this.terrainAt = [x, y, z];
    this.terrainDirty = false;
    const shown = new Set<TerrainTile>();
    const splitFactor = this.quality.split * this.detailScale;
    const visit = (x0: number, z0: number, size: number) => {
      const tile = this.tile(x0, z0, size);
      tile.used = this.frame;
      const dx = Math.max(x0 - x, 0, x - (x0 + size));
      const dz = Math.max(z0 - z, 0, z - (z0 + size));
      const ground = this.world.terrain.sample(Math.min(Math.max(x, x0), x0 + size), Math.min(Math.max(z, z0), z0 + size));
      const distance = Math.hypot(dx, dz, Math.max(0, y - ground) * 0.5);
      const split = size > this.minTile && distance < size * splitFactor;
      if (split) {
        const half = size / 2;
        const children = [[x0, z0], [x0 + half, z0], [x0, z0 + half], [x0 + half, z0 + half]] as const;
        const ready = children.every(([cx0, cz0]) => this.tile(cx0, cz0, half).ready);
        if (ready || !tile.ready) {
          for (const [cx0, cz0] of children) {
            const child = this.tile(cx0, cz0, half);
            if (!child.ready) this.ensureTile(child);
          }
          if (ready) {
            for (const [cx0, cz0] of children) visit(cx0, cz0, half);
            return;
          }
        } else {
          for (const [cx0, cz0] of children) this.ensureTile(this.tile(cx0, cz0, half));
        }
      }
      if (tile.ready) shown.add(tile);
      else this.ensureTile(tile);
    };
    for (const root of this.rootTiles) visit(root.x0, root.z0, root.size);
    for (const tile of this.tiles.values()) {
      const want = shown.has(tile);
      if (tile.ready && tile.visible !== want) {
        tile.visible = want;
        this.batches.terrain.setVisible(tile.key, want);
      }
      // Tiles not wanted for a while are let go.
      if (!want && tile.ready && this.frame - tile.used > 600 && tile.size < this.rootTiles[0]!.size) {
        this.batches.terrain.remove(tile.key);
        this.tiles.delete(tile.key);
      }
    }
  }

  /** Where a ray first meets the ground, by stepping along it, or null if it never does within reach. */
  groundHit(origin: Vec3, direction: Vec3, reach = 2000): Vec3 | null {
    const t = this.world.terrain;
    let previous = 0;
    let step = 0.5;
    for (let s = 0.5; s < reach; s += step) {
      const x = origin[0] + direction[0] * s;
      const y = origin[1] + direction[1] * s;
      const z = origin[2] + direction[2] * s;
      if (y <= t.sample(x, z)) {
        // Halve back to the crossing.
        let lo = previous;
        let hi = s;
        for (let i = 0; i < 12; i++) {
          const mid = (lo + hi) / 2;
          if (origin[1] + direction[1] * mid <= t.sample(origin[0] + direction[0] * mid, origin[2] + direction[2] * mid)) hi = mid;
          else lo = mid;
        }
        return [origin[0] + direction[0] * hi, origin[1] + direction[1] * hi, origin[2] + direction[2] * hi];
      }
      previous = s;
      step = Math.min(8, 0.5 + s * 0.02);
    }
    return null;
  }

  // --- Chunks: shells, roads, bridges, water and trees

  private updateChunks(x: number, z: number): void {
    // Listing and sorting a city's thousand chunks took 1.5 to 3 ms a frame, so once every chunk in
    // reach has been asked for, they are listed again only after the camera has moved on.
    const listed = this.chunksListedAt;
    const indoors = this.rooms?.indoors ?? false;
    const moved = !listed || Math.hypot(x - listed[0], z - listed[1]) >= CHUNK_RECHECK;
    if (this.chunksComplete && !moved) return;
    if (moved || indoors !== this.wasIndoors || (indoors && this.seconds >= this.nextVisibilityCheck)) {
      this.chunksListedAt = [x, z];
      this.wasIndoors = indoors;
      this.nextVisibilityCheck = this.seconds + 0.5;
      const nearby = this.world.chunksNear(x, z, this.viewDistance).map(chunk => {
        const [cx, cz] = chunk;
        const distance = this.chunkDistance(cx, cz, x, z);
        let priority = 0;
        if (indoors && this.regions && distance > this.world.chunkSize * 2) {
          const b = this.world.chunkBounds(cx, cz), pad = this.world.chunkSize * 4;
          this.streamBox.min.set(b.x0 - pad, this.world.terrain.min - 100, b.z0 - pad);
          this.streamBox.max.set(b.x1 + pad, this.world.terrain.max + 1000, b.z1 + pad);
          if (!this.rooms!.sees(this.streamBox)) priority = 1;
        }
        return { chunk, distance, priority };
      });
      // Fill the window view first. Use remaining frames to prepare nearby streets before
      // an exit or camera cut reveals them all at once. The room still controls their draws.
      nearby.sort((a, b) => a.priority - b.priority || a.distance - b.distance);
      this.nearbyChunks = nearby.map(entry => entry.chunk);
    }
    const near = this.nearbyChunks;
    let complete = true;
    for (const [cx, cz] of near) {
      const key = `${cx}_${cz}`;
      if (!this.chunkFirst.has(key)) continue;
      let view = this.chunks.get(key);
      if (!view) {
        if ((this.retryAt.get(key) ?? 0) > performance.now()) { complete = false; continue; }
        if (this.pending >= MAX_PENDING) {
          complete = false;
          break;
        }
        view = { key, cx, cz, pending: true, used: this.frame };
        this.chunks.set(key, view);
        const chunkView = view;
        const failed = () => {
          this.retryAt.set(key, performance.now() + 2000);
          this.chunks.delete(key);
          this.chunksComplete = false;
        };
        if (this.regions) {
          this.pending++;
          this.regions.chunk(cx, cz).then(({ chunk, region, key: regionId }) => {
            if (this.disposed) return;
            this.uploads.push(() => {
              this.pending--;
              if (!this.world.chunk(cx, cz)) {
                this.world.installCookedChunk(chunk.data);
                this.builder.install(chunk.data);
                this.indexBuildings(cx, cz, this.chunkFirst.get(key)!);
                this.maps.install(cx, cz, chunk.grass);
                this.wholeDirty = true;
              }
              this.showRegion(regionId, region);
              this.trees.setChunk(key, chunk.trees);
              chunkView.pending = false;
            });
          }, error => {
            this.pending--;
            if (this.disposed) return;
            this.onError(`world: could not stream region (${String(error)})`);
            failed();
          });
        } else {
          this.request<ChunkMeshes>({ type: 'chunk', cx, cz, firstIndex: this.chunkFirst.get(key)! }, meshes => {
            this.showChunk(chunkView, meshes);
          }, failed);
        }
      }
      view.used = this.frame;
    }
    const keep = this.viewDistance * 1.25;
    for (const view of this.chunks.values()) {
      if (view.pending || this.chunkDistance(view.cx, view.cz, x, z) < keep) continue;
      this.dropChunk(view);
    }
    this.chunksComplete = complete;
  }

  private chunkDistance(cx: number, cz: number, x: number, z: number): number {
    const b = this.world.chunkBounds(cx, cz);
    return Math.hypot(Math.max(b.x0 - x, 0, x - b.x1), Math.max(b.z0 - z, 0, z - b.z1));
  }

  private showRegion(key: string, region: CookedRegion): void {
    const existing = this.regionViews.get(key);
    if (existing) { existing.users++; return; }
    const objects: THREE.Mesh[] = [];
    for (const kind of meshKinds) {
      const data = region.meshes[kind];
      if (!data) continue;
      const material = { shells: this.materials.shell, roads: this.materials.road, bridges: this.materials.bridge, water: this.materials.water }[kind];
      const mesh = new THREE.Mesh(geometryOf(data), material);
      mesh.name = `region ${key} ${kind}`;
      mesh.matrixAutoUpdate = false;
      mesh.castShadow = kind === 'shells' || kind === 'bridges';
      mesh.receiveShadow = kind !== 'water';
      if (kind === 'shells') mesh.customDepthMaterial = this.materials.shellDepth;
      if (kind === 'bridges') mesh.customDepthMaterial = this.materials.bridgeDepth;
      if (kind === 'water') mesh.renderOrder = 1;
      this.root.add(mesh);
      objects.push(mesh);
    }
    this.regionViews.set(key, { objects, users: 1 });
    this.installedRegion = true;
    for (const { data } of region.chunks) this.skyline?.show(data.chunk.join('_'), false);
    this.renderer.shadowMap.needsUpdate = true;
  }

  private showChunk(view: ChunkView, meshes: ChunkMeshes): void {
    view.pending = false;
    if (this.chunks.get(view.key) !== view) return;
    for (const kind of ['shells', 'roads', 'bridges', 'water'] as const) {
      const data = meshes[kind];
      if (data) {
        const geometry = geometryOf(data);
        this.batches[kind].add(view.key, geometry);
        geometry.dispose();
      }
    }
    this.skyline?.show(view.key, false);
    this.renderer.shadowMap.needsUpdate = true;
    this.trees.setChunk(view.key, meshes.trees);
  }

  private dropChunk(view: ChunkView): void {
    for (const kind of ['shells', 'roads', 'bridges', 'water'] as const) this.batches[kind].remove(view.key);
    this.trees.setChunk(view.key, null);
    if (this.regions && !view.pending) {
      const key = regionKey(view.cx, view.cz);
      const group = this.regionViews.get(key)!;
      if (--group.users === 0) {
        for (const mesh of group.objects) { this.setRoomVisible(mesh, true); mesh.removeFromParent(); mesh.geometry.dispose(); }
        this.regionViews.delete(key);
        this.skyline?.showRegion(key, true);
      }
    }
    this.renderer.shadowMap.needsUpdate = true;
    this.chunks.delete(view.key);
  }

  // --- Buildings drawn whole

  /**
   * Buildings within reach of the focus are drawn whole, with openings, rooms and doors, in place of
   * their shells. Reach is measured up and down too: from the 30th floor of a tower, the roofs below
   * show only their shells.
   */
  private updateWhole(centre: Vec3): void {
    const [x, y, z] = centre;
    const at = this.wholeAt;
    if (!this.wholeDirty && at && Math.hypot(x - at[0], y - at[1], z - at[2]) < WHOLE_RECHECK) return;
    this.wholeAt = [x, y, z];
    this.wholeDirty = false;
    const reach = this.quality.detailRadius * this.detailScale;
    const limit = Math.max(12, Math.round(this.quality.wholeLimit * this.detailScale));
    const near = new Set<number>();
    for (const [cx, cz] of this.world.chunksNear(x, z, reach + this.world.chunkSize / 2)) {
      const first = this.chunkFirst.get(`${cx}_${cz}`);
      if (first === undefined) continue;
      const count = this.world.chunk(cx, cz)?.buildings.length ?? 0;
      for (let i = 0; i < count; i++) {
        const d = this.boxDistance(first + i, x, y, z);
        const current = this.whole.get(first + i);
        // A little further to let one go than to take it, so walking along the edge does not flicker.
        if (d < reach || (current && d < reach * 1.2)) near.add(first + i);
      }
    }
    if (near.size > limit) {
      // Too many to draw whole: the nearest are, and the rest keep their shells.
      const nearest = [...near].sort((a, b) => this.boxDistance(a, x, y, z) - this.boxDistance(b, x, y, z)).slice(0, limit);
      near.clear();
      for (const index of nearest) near.add(index);
    }
    for (const [index, entry] of this.whole) {
      entry.wanted = near.has(index);
      if (!entry.wanted && !entry.pending) this.dropWhole(entry);
    }
    // Nearest first.
    const order = [...near].filter((index) => !this.whole.has(index)).sort((a, b) => this.boxDistance(a, x, y, z) - this.boxDistance(b, x, y, z));
    for (const index of order) {
      if (this.pendingWhole >= MAX_PENDING_WHOLE) {
        this.wholeDirty = true;
        break;
      }
      const box = this.buildingChunk[index]!;
      const entry: WholeBuilding = { index, objects: [], bounds: new THREE.Box3(), doors: new Float32Array(0), swing: new Float32Array(0), doorMesh: null, pending: true, wanted: true };
      this.whole.set(index, entry);
      this.request<BuildingDetail>({ type: 'detail', cx: box.cx, cz: box.cz, index: box.index, number: index }, (detail) => {
        const started = performance.now();
        this.showWhole(entry, detail);
        this.lap('building arrives', started);
      }, () => this.whole.delete(index));
    }
  }

  private boxDistance(index: number, x: number, y: number, z: number): number {
    const box = this.buildingChunk[index]!;
    return Math.hypot(Math.max(box.minX - x, 0, x - box.maxX), Math.max(box.minY - y, 0, y - box.maxY), Math.max(box.minZ - z, 0, z - box.maxZ));
  }

  private setHidden(index: number, hidden: boolean): void {
    (this.hidden.image.data as Uint8Array)[index] = hidden ? 255 : 0;
    this.hidden.needsUpdate = true;
  }

  private showWhole(entry: WholeBuilding, detail: BuildingDetail): void {
    entry.pending = false;
    if (!entry.wanted || this.whole.get(entry.index) !== entry) {
      this.whole.delete(entry.index);
      return;
    }
    const add = (data: MeshData | null, material: THREE.Material, cast: boolean) => {
      if (!data) return;
      const mesh = new THREE.Mesh(geometryOf(data), material);
      mesh.castShadow = cast;
      mesh.receiveShadow = true;
      mesh.name = `building ${entry.index}`;
      // Built in world space and never moved; a city block can have dozens of these in reach.
      mesh.matrixAutoUpdate = false;
      this.root.add(mesh);
      entry.objects.push(mesh);
      entry.bounds.union(mesh.geometry.boundingBox!);
    };
    add(detail.exterior, this.materials.exterior, true);
    add(detail.interior, this.materials.interior, true);
    add(detail.glass, this.materials.glass, false);
    const count = detail.doors.length / 8;
    entry.doors = detail.doors;
    entry.swing = new Float32Array(count);
    if (count > 0) {
      const doors = new THREE.InstancedMesh(this.doorGeometry, this.materials.door, count);
      doors.castShadow = true;
      doors.receiveShadow = true;
      doors.name = `doors ${entry.index}`;
      // The doors swing through their instance matrices; the mesh itself stays where it is.
      doors.matrixAutoUpdate = false;
      doors.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      const outside = new THREE.Color('#5a3a26');
      const inside = new THREE.Color('#b59a78');
      for (let i = 0; i < count; i++) doors.setColorAt(i, detail.doors[i * 8 + 7]! > 0.5 ? outside : inside);
      entry.doorMesh = doors;
      this.placeDoors(entry);
      // Include the entire arc of each door even if the building bounds stop at its hinge.
      for (let i = 0; i < count; i++) {
        const o = i * 8, d = entry.doors, width = d[o + 3]! + 0.05;
        entry.bounds.expandByPoint(this.doorPos.set(d[o]! - width, d[o + 1]!, d[o + 2]! - width));
        entry.bounds.expandByPoint(this.doorPos.set(d[o]! + width, d[o + 1]! + d[o + 4]!, d[o + 2]! + width));
      }
      this.movingCasters.add(doors);
      entry.objects.push(doors);
    }
    this.setHidden(entry.index, true);
    this.renderer.shadowMap.needsUpdate = true;
  }

  private dropWhole(entry: WholeBuilding): void {
    for (const object of entry.objects) {
      this.setRoomVisible(object, true);
      object.removeFromParent();
      if (object !== entry.doorMesh) (object as THREE.Mesh).geometry.dispose();
    }
    entry.doorMesh?.dispose();
    this.setHidden(entry.index, false);
    this.whole.delete(entry.index);
    this.renderer.shadowMap.needsUpdate = true;
  }

  /** Doors swing open as someone comes near and close behind them. */
  private updateDoors(actors: readonly Vec3[], dt: number): void {
    for (const entry of this.whole.values()) {
      if (!entry.doorMesh) continue;
      let moved = false;
      for (let i = 0; i < entry.swing.length; i++) {
        const o = i * 8;
        const d = entry.doors;
        const yaw = d[o + 5]!;
        const half = d[o + 3]! / 2;
        const mx = d[o]! + Math.cos(yaw) * half;
        const mz = d[o + 2]! - Math.sin(yaw) * half;
        let near = false;
        for (const [ax, ay, az] of actors) {
          if (Math.abs(ay - d[o + 1]!) < 2 && Math.hypot(ax - mx, az - mz) < DOOR_REACH) {
            near = true;
            break;
          }
        }
        const goal = near ? 1 : 0;
        const now = entry.swing[i]!;
        if (now === goal) continue;
        entry.swing[i] = goal > now ? Math.min(1, now + dt * 2.2) : Math.max(0, now - dt * 1.4);
        moved = true;
      }
      if (moved) this.placeDoors(entry);
    }
  }

  private placeDoors(entry: WholeBuilding): void {
    const mesh = entry.doorMesh;
    if (!mesh) return;
    const d = entry.doors;
    for (let i = 0; i < entry.swing.length; i++) {
      const o = i * 8;
      const swing = entry.swing[i]!;
      const eased = swing * swing * (3 - 2 * swing);
      this.quaternion.setFromAxisAngle(this.up, d[o + 5]! + d[o + 6]! * eased * (Math.PI * 0.5));
      this.doorPos.set(d[o]!, d[o + 1]!, d[o + 2]!);
      this.doorScale.set(d[o + 3]!, d[o + 4]!, 1);
      this.matrix.compose(this.doorPos, this.quaternion, this.doorScale);
      mesh.setMatrixAt(i, this.matrix);
    }
    mesh.instanceMatrix.needsUpdate = true;
    mesh.computeBoundingSphere();
  }

  // --- The camera

  /**
   * Keeps a camera out of the ground, walls and floors between it and what it looks at: returns
   * where the camera may be, along the line from `target` to `position`.
   */
  clampCamera(target: Vec3, position: Vec3): Vec3 {
    const dx = position[0] - target[0];
    const dy = position[1] - target[1];
    const dz = position[2] - target[2];
    const length = Math.hypot(dx, dy, dz);
    if (length < 1e-3) return position;
    let share = 1;
    const clearance = 0.25;
    for (const building of this.world.buildingsNear((target[0] + position[0]) / 2, (target[2] + position[2]) / 2, length / 2 + 1)) {
      const layout = this.world.layout(building);
      share = Math.min(share, this.wallShare(layout, target, [dx, dy, dz], clearance / length));
      share = Math.min(share, this.floorShare(layout, target, [dx, dy, dz], clearance / length));
    }
    let out: Vec3 = [target[0] + dx * share, target[1] + dy * share, target[2] + dz * share];
    // Not below the ground anywhere along the way to it: raise the camera instead.
    const ground = this.world.terrain.sample(out[0], out[2]) + 0.3;
    if (out[1] < ground && !this.world.buildingAt(out[0], out[2])) out = [out[0], ground, out[2]];
    return out;
  }

  /** How far along the line a wall's solid part, not its openings, first stops it. */
  private wallShare(layout: BuildingLayout, from: Vec3, along: Vec3, margin: number): number {
    let best = 1;
    for (const wall of layout.walls) {
      const wx = wall.bx - wall.ax;
      const wz = wall.bz - wall.az;
      const length = Math.hypot(wx, wz);
      if (length < 0.05) continue;
      const ux = wx / length;
      const uz = wz / length;
      // Across the wall: inward for an outside wall, from its middle for one between rooms.
      const nx = uz;
      const nz = -ux;
      const lo = wall.exterior ? 0 : -wall.thickness / 2;
      const hi = wall.exterior ? wall.thickness : wall.thickness / 2;
      const p0 = (from[0] - wall.ax) * nx + (from[2] - wall.az) * nz;
      const dp = along[0] * nx + along[2] * nz;
      if (Math.abs(dp) < 1e-6) continue;
      // Where the line enters the wall's slab.
      const enter = dp > 0 ? (lo - p0) / dp : (hi - p0) / dp;
      if (enter < -1e-3 || enter >= best) continue;
      const s = (from[0] + along[0] * enter - wall.ax) * ux + (from[2] + along[2] * enter - wall.az) * uz;
      const y = from[1] + along[1] * enter;
      if (s < -0.1 || s > length + 0.1 || y < wall.y0 || y > wall.y1) continue;
      const pieces = wallPieces(length, wall.y0, wall.y1, wall.openings);
      if (pieces.some((piece) => s >= piece.s0 - 0.05 && s <= piece.s1 + 0.05 && y >= piece.y0 - 0.05 && y <= piece.y1 + 0.05)) best = Math.max(0.05, enter - margin);
    }
    return best;
  }

  /** How far along the line a floor or ceiling of the building stops it, while it is inside. */
  private floorShare(layout: BuildingLayout, from: Vec3, along: Vec3, margin: number): number {
    if (!layout.interior) return 1;
    let best = 1;
    const heights = [...layout.levels.flatMap((level) => (level.index > 0 ? [level.y, level.y - SLAB] : [level.y])), layout.wallTop];
    for (const y of heights) {
      if (Math.abs(along[1]) < 1e-6) continue;
      const t = (y - from[1]) / along[1];
      if (t <= 1e-3 || t >= best) continue;
      const x = from[0] + along[0] * t;
      const z = from[2] + along[2] * t;
      if (this.world.buildingAt(x, z)?.id !== layout.id) continue;
      // The stairwell is open from the first floor up.
      if (layout.stairHole && y > layout.floorY + 0.5 && y < layout.wallTop - 0.01 && insideRing(x, z, layout.stairHole)) continue;
      best = Math.max(0.05, t - margin);
    }
    return best;
  }

  stats(): WorldRenderStats {
    let tiles = 0;
    for (const tile of this.tiles.values()) if (tile.visible) tiles += 1;
    return { terrainTiles: tiles, chunks: [...this.chunks.values()].filter((view) => !view.pending).length, buildingsWhole: [...this.whole.values()].filter((entry) => !entry.pending).length, trees: this.trees.count, pending: this.pending + this.pendingWhole };
  }

  dispose(): void {
    this.disposed = true;
    this.uploads.length = 0;
    this.skyline?.dispose();
    this.builder.dispose();
    this.tiles.clear();
    for (const view of [...this.chunks.values()]) this.dropChunk(view);
    for (const batch of Object.values(this.batches)) batch.dispose();
    for (const entry of [...this.whole.values()]) this.dropWhole(entry);
    this.trees.dispose();
    this.grass?.dispose();
    this.maps.dispose();
    this.sky.dispose();
    this.weather.dispose();
    for (const item of this.disposables) item.dispose();
    if (this.scene.environment) this.scene.environment = null;
    this.root.removeFromParent();
  }
}
