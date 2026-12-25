import { VRMLoaderPlugin, VRMUtils, type VRM, type VRMHumanBoneName } from '@pixiv/three-vrm';
import {
  VRMAnimationLoaderPlugin,
  VRMLookAtQuaternionProxy,
  createVRMAnimationClip,
  type VRMAnimation,
} from '@pixiv/three-vrm-animation';
import type { ActorPresentation, ArtProfile, Vec3 } from '@yuri3d/schema';
import { SeededRng, hashSeed, type AudioLevelSource, type BodyPresentationState, type BodyTier, type CharacterBody, type CharacterCapabilities } from '@yuri3d/core';
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { FootPlanter, type LegNodes } from './foot-plant.ts';
import { fitParts, hideCoveredSkin, hideParts, meshesOf, type OutfitLoadOptions } from './outfit.ts';

export { VRM } from '@pixiv/three-vrm';
export { fitParts, hideCoveredSkin, hideParts, outfitOptions, partOf, type BorrowedParts, type OutfitLoadOptions } from './outfit.ts';

/** Rendered frames between character updates at each tier. The update covers pose, face and springs. */
export const TIER_CADENCE: Record<BodyTier, number> = { full: 1, reduced: 2, distant: 6 };

export interface BodyDetail {
  shadow: boolean;
  outline: boolean;
}

/** What each tier draws. The shadow pass doubles a body's draws; see docs/budgets.md for measurements. */
export const TIER_DETAIL: Record<BodyTier, BodyDetail> = {
  full: { shadow: true, outline: true },
  reduced: { shadow: true, outline: false },
  distant: { shadow: false, outline: false },
};

const LIP_SYNC_GAIN = 4;
/** Per second. A mouth opens faster than it closes, so short syllables still show. */
const MOUTH_OPEN_RATE = 30;
const MOUTH_CLOSE_RATE = 12;

const WALK_STAND_IN = 'motion: walking uses the procedural stand-in until authored locomotion clips are sourced';
const NO_IDLE = 'motion: no idle clip, using a static relaxed pose';
const OPTIONAL_BONES: VRMHumanBoneName[] = ['neck', 'chest', 'upperChest', 'leftToes', 'rightToes', 'leftShoulder', 'rightShoulder'];
const STRIDE_METERS = 1.2;
const BLINK_MIN_S = 2.5;
const BLINK_MAX_S = 6;

/** Removes horizontal travel from hips position tracks. The simulation alone moves characters. */
export function stripRootTravel(clip: THREE.AnimationClip, hipsNodeName: string): THREE.AnimationClip {
  for (const track of clip.tracks) {
    if (track.name !== `${hipsNodeName}.position`) continue;
    const startX = track.values[0] ?? 0;
    const startZ = track.values[2] ?? 0;
    for (let i = 0; i < track.values.length; i += 3) {
      track.values[i] = startX;
      track.values[i + 2] = startZ;
    }
  }
  return clip;
}

const scratchEuler = new THREE.Euler();

/** Turns a rotation authored for +Z-forward into the normalized space of this VRM's version. */
export function boneRotation(metaVersion: '0' | '1', x: number, y: number, z: number, out: THREE.Quaternion): THREE.Quaternion {
  // VRM 0.x normalized rigs face -Z under the scene's 180° turn, which flips X and Z rotations.
  const sign = metaVersion === '0' ? -1 : 1;
  return out.setFromEuler(scratchEuler.set(x * sign, y, z * sign));
}

const materialsOf = (mesh: THREE.Mesh): THREE.Material[] => (Array.isArray(mesh.material) ? mesh.material : [mesh.material]);

/**
 * Merges skinned primitives that share a parent, skeleton and materials. VRoid models split hair
 * into dozens of these, and per-draw work dominates frame time. Primitives with morph targets are
 * left alone because expressions address them individually.
 */
export function mergePrimitives(root: THREE.Object3D): { before: number; after: number } {
  const groups = new Map<string, THREE.SkinnedMesh[]>();
  let before = 0;
  root.traverse((object) => {
    const mesh = object as THREE.SkinnedMesh;
    if (!mesh.isMesh) return;
    before += 1;
    if (!mesh.isSkinnedMesh || Object.keys(mesh.geometry.morphAttributes).length > 0 || !object.parent) return;
    const key = [object.parent.uuid, mesh.skeleton.uuid, ...materialsOf(mesh).map((m) => m.uuid), mesh.bindMatrix.elements.join()].join('|');
    const group = groups.get(key);
    if (group) group.push(mesh);
    else groups.set(key, [mesh]);
  });

  let removed = 0;
  for (const meshes of groups.values()) {
    if (meshes.length < 2) continue;
    for (const mesh of meshes) mesh.geometry.clearGroups();
    const geometry = mergeGeometries(meshes.map((mesh) => mesh.geometry), false);
    if (!geometry) continue; // incompatible attributes: drawing them separately still works
    const [first, ...rest] = meshes as [THREE.SkinnedMesh, ...THREE.SkinnedMesh[]];
    const materialCount = materialsOf(first).length;
    if (Array.isArray(first.material)) {
      const count = geometry.index ? geometry.index.count : geometry.attributes['position']!.count;
      for (let i = 0; i < materialCount; i++) geometry.addGroup(0, count, i);
    }
    first.geometry.dispose();
    first.geometry = geometry;
    for (const mesh of rest) {
      mesh.geometry.dispose();
      mesh.removeFromParent();
    }
    removed += rest.length;
  }
  return { before, after: before - removed };
}

/**
 * Points skinned copies at the skeleton of the mesh each was copied from. three-vrm's first-person
 * setup binds every headless copy to `new Skeleton(source.bones, source.boneInverses)`: the same bones
 * and the very same inverse array, but a skeleton of its own. Three.js computes and uploads bone
 * matrices once a frame per skeleton object, so each copy repeated its source's work: about twenty
 * extra skeletons for one VRoid player, 2.6 ms a frame. A copy is only repointed when its bones match
 * the source's one for one. Returns how many were.
 */
export function shareCopiedSkeletons(sources: Iterable<THREE.SkinnedMesh>, copies: Iterable<THREE.SkinnedMesh>): number {
  const byInverses = new Map<THREE.Matrix4[], THREE.Skeleton>();
  for (const mesh of sources) if (!byInverses.has(mesh.skeleton.boneInverses)) byInverses.set(mesh.skeleton.boneInverses, mesh.skeleton);
  let shared = 0;
  for (const copy of copies) {
    const own = copy.skeleton;
    const source = byInverses.get(own.boneInverses);
    if (!source || source === own) continue;
    if (own.bones.length !== source.bones.length || own.bones.some((bone, index) => bone !== source.bones[index])) continue;
    own.dispose();
    copy.skeleton = source;
    shared += 1;
  }
  return shared;
}

function skinnedMeshesOf(root: THREE.Object3D): THREE.SkinnedMesh[] {
  const meshes: THREE.SkinnedMesh[] = [];
  root.traverse((object) => {
    if ((object as THREE.SkinnedMesh).isSkinnedMesh) meshes.push(object as THREE.SkinnedMesh);
  });
  return meshes;
}

interface TextureRecord {
  textures: Map<string, THREE.Texture>;
  refs: number;
}

interface TextureSlot {
  material: THREE.Material & Record<string, unknown>;
  prop: string;
  key: string;
}

function textureSlots(scene: THREE.Object3D): TextureSlot[] {
  const slots: TextureSlot[] = [];
  const seenMaterials = new Set<THREE.Material>();
  const counts = new Map<string, number>();
  scene.traverse((object) => {
    const mesh = object as THREE.Mesh;
    if (!mesh.isMesh) return;
    for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
      if (seenMaterials.has(material)) continue;
      seenMaterials.add(material);
      const record = material as THREE.Material & Record<string, unknown>;
      for (const prop of Object.keys(TEXTURE_PROPS)) {
        if (!(record[prop] as THREE.Texture | null | undefined)?.isTexture) continue;
        const base = `${material.name}|${prop}`;
        const occurrence = counts.get(base) ?? 0;
        counts.set(base, occurrence + 1);
        slots.push({ material: record, prop, key: `${base}|${occurrence}` });
      }
    }
  });
  return slots;
}

const TEXTURE_PROPS: Record<string, true> = {
  map: true,
  normalMap: true,
  emissiveMap: true,
  shadeMultiplyTexture: true,
  shadingShiftTexture: true,
  matcapTexture: true,
  rimMultiplyTexture: true,
  outlineWidthMultiplyTexture: true,
  uvAnimationMaskTexture: true,
};

function closeImage(texture: THREE.Texture): void {
  (texture.image as { close?: () => void } | null)?.close?.();
  texture.dispose();
}

export interface LoopClipSource {
  url: string;
  strideHipHeights: number;
}

interface Donor {
  vrm: VRM;
  textures: Set<THREE.Texture>;
  timer: ReturnType<typeof setTimeout> | null;
  dropped: boolean;
}

/** How long a model parts were borrowed from stays parsed after its last use. */
const DONOR_KEPT_MS = 30_000;

interface LoadedClips {
  idle: THREE.AnimationClip | null;
  walk: { clip: THREE.AnimationClip; stride: number } | null;
  run: { clip: THREE.AnimationClip; stride: number } | null;
  interact: THREE.AnimationClip | null;
}

/** MToon policy from an art profile. */
export type CharacterArt = ArtProfile['characters'];

/** Reads how loud an analyser's signal is. Each speaker needs its own analyser. */
export function analyserLevelSource(analyser: Pick<AnalyserNode, 'fftSize' | 'getFloatTimeDomainData'>, gain = LIP_SYNC_GAIN): AudioLevelSource {
  const samples = new Float32Array(analyser.fftSize);
  return {
    level() {
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (let i = 0; i < samples.length; i++) sum += samples[i]! * samples[i]!;
      return Math.sqrt(sum / samples.length) * gain;
    },
  };
}

export interface VrmLoadOptions {
  url: string;
  actorId: string;
  /** Measured at import; moves the model so its feet meet the capsule's feet. */
  footOffset?: number;
  idleClipUrl?: string;
  walkClip?: LoopClipSource;
  runClip?: LoopClipSource;
  interactClipUrl?: string;
  gazeTarget?: THREE.Object3D;
  art?: CharacterArt;
  /** Parts to take off this model, and parts of other models to put on it. */
  outfit?: OutfitLoadOptions;
}

/**
 * Loads VRMs for one renderer. Each actor gets its own parsed VRM because a parsed VRM
 * cannot be cloned safely, but actors using the same file share one set of textures.
 */
export class VrmLibrary {
  private readonly loader: GLTFLoader;
  private readonly bytes = new Map<string, Promise<ArrayBuffer>>();
  private readonly textureSets = new Map<string, TextureRecord>();
  private readonly clips = new Map<string, Promise<VRMAnimation>>();
  /** Models parts are borrowed from, parsed once and kept a while, since outfits are tried one after another. */
  private readonly donors = new Map<string, Promise<Donor>>();
  /** How many live bodies draw with each borrowed texture. */
  private readonly textureUsers = new Map<THREE.Texture, number>();
  private readonly textureDonor = new Map<THREE.Texture, Donor>();

  constructor() {
    this.loader = new GLTFLoader();
    this.loader.register((parser) => new VRMLoaderPlugin(parser));
    this.loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
  }

  async load(options: VrmLoadOptions): Promise<VrmBody> {
    const buffer = await this.fetchBytes(options.url);
    const gltf = await this.loader.parseAsync(buffer, '');
    const vrm = gltf.userData['vrm'] as VRM | undefined;
    if (!vrm) throw new Error(`Not a VRM: ${options.url}`);

    const notes: string[] = [];
    const hide = options.outfit?.hide ?? [];
    if (hide.length) {
      const found = hideParts(vrm.scene, hide);
      for (const part of hide) if (!found.has(part)) notes.push(`outfit: ${options.actorId}'s model has no part ${part} to take off`);
    }
    VRMUtils.removeUnnecessaryVertices(vrm.scene);
    VRMUtils.combineSkeletons(vrm.scene);
    mergePrimitives(vrm.scene);
    // The SDK's first-person setup reparents every annotated mesh, including ones just merged away.
    for (const annotation of vrm.firstPerson?.meshAnnotations ?? []) {
      annotation.meshes = annotation.meshes.filter((mesh) => mesh.parent);
    }
    // Applied once here. Nothing else corrects facing, so all bodies face +Z.
    VRMUtils.rotateVRM0(vrm);
    vrm.scene.traverse((object) => {
      object.frustumCulled = false;
      if ((object as THREE.Mesh).isMesh) object.castShadow = true;
    });
    if (vrm.lookAt) {
      const proxy = new VRMLookAtQuaternionProxy(vrm.lookAt);
      proxy.name = 'lookAtQuaternionProxy';
      vrm.scene.add(proxy);
    }
    this.shareTextures(options.url, vrm.scene);
    // After sharing, so a borrowed material never joins this model's shared textures.
    const borrowed = new Set<THREE.Texture>();
    const borrowedMeshes: THREE.SkinnedMesh[] = [];
    for (const worn of options.outfit?.wear ?? []) {
      try {
        const { meshes, found } = fitParts(vrm, (await this.donor(worn.url)).vrm, worn.parts);
        borrowedMeshes.push(...meshes);
        for (const part of worn.parts) if (!found.has(part)) notes.push(`outfit: ${worn.url} has no part ${part} to put on ${options.actorId}`);
        for (const slot of meshes.flatMap((mesh) => textureSlots(mesh))) borrowed.add(slot.material[slot.prop] as THREE.Texture);
      } catch (error) {
        notes.push(`outfit: could not put on parts of ${worn.url}: ${String(error)}`);
      }
    }

    hideCoveredSkin(vrm, borrowedMeshes);

    const hips = vrm.humanoid.getNormalizedBoneNode('hips');
    const hipHeight = hips ? vrm.humanoid.normalizedRestPose['hips']?.position?.[1] ?? 1 : 1;
    const loadClip = async (url: string) => {
      const clip = createVRMAnimationClip(await this.fetchClip(url), vrm);
      return hips ? stripRootTravel(clip, hips.name) : clip;
    };
    const loadLoop = async (source: LoopClipSource) => ({ clip: await loadClip(source.url), stride: Math.max(0.1, source.strideHipHeights * hipHeight) });
    const clips: LoadedClips = {
      idle: options.idleClipUrl ? await loadClip(options.idleClipUrl) : null,
      walk: options.walkClip ? await loadLoop(options.walkClip) : null,
      run: options.runClip ? await loadLoop(options.runClip) : null,
      interact: options.interactClipUrl ? await loadClip(options.interactClipUrl) : null,
    };
    for (const texture of borrowed) this.textureUsers.set(texture, (this.textureUsers.get(texture) ?? 0) + 1);
    const body = new VrmBody(vrm, clips, options, () => {
      this.release(options.url);
      for (const texture of borrowed) this.letGo(texture);
    });
    body.capabilities.diagnostics.push(...notes);
    return body;
  }

  /** Loads a VRM animation clip and retargets it onto an already-loaded `VrmBody`. */
  async loadOverlayClip(body: VrmBody, url: string): Promise<THREE.AnimationClip> {
    const vrma = await this.fetchClip(url);
    const clip = createVRMAnimationClip(vrma, body.vrm);
    const hips = body.vrm.humanoid.getNormalizedBoneNode('hips');
    return hips ? stripRootTravel(clip, hips.name) : clip;
  }

  /**
   * Lets go of every model kept for borrowing from. Textures that live bodies draw with stay until
   * those bodies are disposed.
   */
  forgetDonors(): void {
    for (const url of [...this.donors.keys()]) void this.donors.get(url)!.then((donor) => this.dropDonor(url, donor), () => undefined);
  }

  /** Models kept for borrowing from, for leak checks. */
  get donorCount(): number {
    return this.donors.size;
  }

  /** A model to borrow parts from, parsed once; kept until it has gone unused for a while. */
  private donor(url: string): Promise<Donor> {
    let pending = this.donors.get(url);
    if (!pending) {
      pending = this.fetchBytes(url).then((bytes) => this.loader.parseAsync(bytes, '')).then((gltf) => {
        const vrm = gltf.userData['vrm'] as VRM | undefined;
        if (!vrm) throw new Error('not a VRM');
        // VRoid's primitives share one vertex buffer, so each part would carry the whole body.
        VRMUtils.removeUnnecessaryVertices(vrm.scene);
        VRMUtils.rotateVRM0(vrm);
        const donor: Donor = { vrm, textures: new Set(textureSlots(vrm.scene).map((slot) => slot.material[slot.prop] as THREE.Texture)), timer: null, dropped: false };
        for (const texture of donor.textures) this.textureDonor.set(texture, donor);
        return donor;
      });
      pending.catch(() => {
        this.donors.delete(url);
        this.bytes.delete(url);
      });
      this.donors.set(url, pending);
    }
    return pending.then((donor) => {
      if (donor.timer) clearTimeout(donor.timer);
      donor.timer = setTimeout(() => this.dropDonor(url, donor), DONOR_KEPT_MS);
      (donor.timer as { unref?: () => void }).unref?.();
      return donor;
    });
  }

  private dropDonor(url: string, donor: Donor): void {
    if (donor.dropped) return;
    donor.dropped = true;
    if (donor.timer) clearTimeout(donor.timer);
    this.donors.delete(url);
    this.bytes.delete(url);
    for (const texture of donor.textures) {
      if (this.textureUsers.has(texture)) continue;
      this.textureDonor.delete(texture);
      closeImage(texture);
    }
    for (const mesh of meshesOf(donor.vrm.scene)) {
      mesh.geometry.dispose();
      for (const material of materialsOf(mesh)) material.dispose();
    }
  }

  private letGo(texture: THREE.Texture): void {
    const users = (this.textureUsers.get(texture) ?? 1) - 1;
    if (users > 0) {
      this.textureUsers.set(texture, users);
      return;
    }
    this.textureUsers.delete(texture);
    // A texture of a model still kept for borrowing stays with it.
    if (this.textureDonor.get(texture)?.dropped === false) return;
    this.textureDonor.delete(texture);
    closeImage(texture);
  }

  /** Live texture sets, for leak checks. */
  get textureSetCount(): number {
    return this.textureSets.size;
  }

  private fetchBytes(url: string): Promise<ArrayBuffer> {
    let pending = this.bytes.get(url);
    if (!pending) {
      pending = fetch(url).then((response) => {
        if (!response.ok) throw new Error(`Could not load ${url}: HTTP ${response.status}`);
        return response.arrayBuffer();
      });
      pending.catch(() => this.bytes.delete(url));
      this.bytes.set(url, pending);
    }
    return pending;
  }

  private fetchClip(url: string): Promise<VRMAnimation> {
    let pending = this.clips.get(url);
    if (!pending) {
      pending = this.loader.loadAsync(url).then((gltf) => {
        const animation = (gltf.userData['vrmAnimations'] as VRMAnimation[] | undefined)?.[0];
        if (!animation) throw new Error(`Not a VRM animation: ${url}`);
        return animation;
      });
      pending.catch(() => this.clips.delete(url));
      this.clips.set(url, pending);
    }
    return pending;
  }

  private shareTextures(url: string, scene: THREE.Object3D): void {
    const slots = textureSlots(scene);
    const existing = this.textureSets.get(url);
    if (!existing) {
      const textures = new Map<string, THREE.Texture>();
      for (const slot of slots) textures.set(slot.key, slot.material[slot.prop] as THREE.Texture);
      this.textureSets.set(url, { textures, refs: 1 });
      return;
    }
    existing.refs += 1;
    const replaced = new Set<THREE.Texture>();
    for (const slot of slots) {
      const shared = existing.textures.get(slot.key);
      if (!shared) continue;
      replaced.add(slot.material[slot.prop] as THREE.Texture);
      slot.material[slot.prop] = shared;
    }
    for (const texture of replaced) closeImage(texture);
  }

  private release(url: string): void {
    const record = this.textureSets.get(url);
    if (!record) return;
    record.refs -= 1;
    if (record.refs > 0) return;
    for (const texture of record.textures.values()) closeImage(texture);
    this.textureSets.delete(url);
    this.bytes.delete(url);
  }
}

interface LocomotionLoop {
  action: THREE.AnimationAction;
  stride: number;
  duration: number;
}

/** Where walk has fully given way to run, matching the default locomotion speeds. */
const WALK_REFERENCE_SPEED = 1.4;
const RUN_REFERENCE_SPEED = 3.2;
const GESTURE_FADE_S = 0.2;
const NO_GESTURE = -1;

const WALK_BONES: VRMHumanBoneName[] = ['leftUpperLeg', 'rightUpperLeg', 'leftLowerLeg', 'rightLowerLeg', 'leftUpperArm', 'rightUpperArm'];
const scratch = new THREE.Quaternion();
const eyeScratch = new THREE.Vector3();
const DEG2RAD = Math.PI / 180;

/**
 * YuriOS §3.4 / §4 expression palette realised as VRM preset composites (SPEC §40.7).
 * Never touches `blink` or `aa` — those channels stay owned by blink and live lip-sync.
 */
export const EXPRESSION_PALETTE: Readonly<Record<string, { expr: readonly (readonly [string, number])[]; blend: number }>> = {
  happy:     { expr: [['happy', 0.7]],                                  blend: 0.4 },
  sad:       { expr: [['sad', 0.7], ['oh', 0.15]],                      blend: 0.4 },
  angry:     { expr: [['angry', 0.7], ['ee', 0.3]],                     blend: 0.3 },
  surprised: { expr: [['surprised', 0.8], ['oh', 0.4]],                 blend: 0.15 },
  neutral:   { expr: [['neutral', 1.0]],                                blend: 0.6 },
  relaxed:   { expr: [['relaxed', 0.75]],                               blend: 0.5 },
  shy:       { expr: [['sad', 0.25], ['happy', 0.3], ['relaxed', 0.35]], blend: 0.45 },
  thinking:  { expr: [['relaxed', 0.45], ['ee', 0.12]],                 blend: 0.5 },
  playful:   { expr: [['happy', 0.6], ['surprised', 0.2]],              blend: 0.25 },
  tender:    { expr: [['relaxed', 0.6], ['happy', 0.25]],               blend: 0.55 },
};

function easeInOutCubic(t: number): number {
  return t < 0.5 ? 4 * t * t * t : 1 - ((-2 * t + 2) ** 3) / 2;
}

const MTOON_OUT = 'gl_FragColor = vec4( col, diffuseColor.a );';
/** Materials whose blending `characters.clean` changed. */
const cleaned = new WeakSet<THREE.Material>();
/** The rim each material was authored with, for a profile that has none of its own. */
const authoredRim = new WeakMap<THREE.Material, { color: THREE.Color; power: number; lift: number; mix: number }>();
const eased = new WeakMap<THREE.Material, { value: number }>();

/** Has a toon material take `light` of what falls on it where it is bright, and ease toward white in place of clipping. 0 leaves it as it was. */
function easeLight(material: THREE.Material, light: number): void {
  const known = eased.get(material);
  if (known) known.value = light;
  if (known || light === 0) return;
  const uniform = { value: light };
  eased.set(material, uniform);
  const compile = material.onBeforeCompile;
  const key = material.customProgramCacheKey;
  material.onBeforeCompile = (shader, renderer) => {
    compile.call(material, shader, renderer);
    shader.uniforms['uTakeLight'] = uniform;
    shader.fragmentShader = `uniform float uTakeLight;\n${shader.fragmentShader.replace(MTOON_OUT, `if (uTakeLight > 0.0) {
    float peak = max(max(col.r, col.g), max(col.b, 1e-4));
    // Dim light is taken whole, so she can still be seen at night.
    float take = mix(1.0, uTakeLight, smoothstep(0.15, 0.9, peak));
    col *= take;
    peak *= take;
    if (peak > 0.6) col *= (0.6 + 0.36 * (1.0 - exp(-(peak - 0.6) / 0.6))) / peak;
  }
  ${MTOON_OUT}`)}`;
  };
  material.customProgramCacheKey = () => `${key.call(material)},eased`;
  material.needsUpdate = true;
}

export class VrmBody implements CharacterBody {
  /** Parent this under the scene. It carries the simulation's position and yaw. */
  readonly root = new THREE.Group();
  readonly capabilities: CharacterCapabilities;
  readonly vrm: VRM;
  private readonly mixer: THREE.AnimationMixer | null;
  private readonly hasIdle: boolean;
  private readonly idleAction: THREE.AnimationAction | null = null;
  private readonly walkLoop: LocomotionLoop | null = null;
  private readonly runLoop: LocomotionLoop | null = null;
  private readonly interactAction: THREE.AnimationAction | null = null;
  private gestureTick: number | null = null;
  private gestureTime = -1;
  private readonly version: '0' | '1';
  private readonly cosmetic: SeededRng;
  private readonly onDispose: () => void;
  /** The bones the stand-in walk swings, and the swing last applied to each. */
  private readonly walkBones: { name: VRMHumanBoneName; node: THREE.Object3D; swing: THREE.Quaternion }[] = [];
  private readonly feet: FootPlanter;
  private tier: BodyTier = 'full';
  private frame = 0;
  private pendingDt = 0;
  private walkPhase = 0;
  private stridePhase = 0;
  private walkWeight = 0;
  private blinkAt = 0;
  private blinkStart = -1;
  private blinkClock = 0;
  private disposed = false;
  private detailOverride = false;
  private readonly meshes: THREE.Mesh[] = [];
  private readonly outlineMaterials: THREE.Material[] = [];
  private detail: BodyDetail = TIER_DETAIL.full;
  private outlinesAllowed = true;
  private audioLevel: AudioLevelSource | null = null;
  private mouth = 0;
  private scriptedMouth = 0;
  // §4 presentation state (single final writer inside VrmBody, SPEC §40.7).
  private expressionName: string | null = null;
  private expressionProgress = 1;
  private expressionBlend = 0.4;
  private expressionResetRemaining = -1;
  private readonly expressionStart = new Map<string, number>();
  private readonly expressionTarget = new Map<string, number>();
  private readonly expressionRaw = new Map<string, number>();
  private readonly boneOverrides = new Map<string, { node: THREE.Object3D; target: THREE.Quaternion; applied: THREE.Quaternion }>();
  private readonly materialColors = new Map<string, string>();
  private lastPresentationSeq = -1;
  private lastExpressionSeq = -1;
  private lastAnimationSeq = -1;
  private overlayAction: THREE.AnimationAction | null = null;
  private firstPersonLayer: number | null = null;
  private firstPersonActive = false;
  /** The copies without a head, and the full meshes they stand in for. */
  private readonly firstPersonOnly: THREE.Object3D[] = [];
  private readonly thirdPersonOnly: THREE.Object3D[] = [];
  private readonly shadowPairs: { proxy: THREE.SkinnedMesh; original: THREE.SkinnedMesh }[] = [];
  private shadowOnlyMaterial: THREE.Material | null = null;

  constructor(vrm: VRM, clips: LoadedClips, options: VrmLoadOptions, onDispose: () => void) {
    this.vrm = vrm;
    vrm.scene.traverse((object) => {
      const mesh = object as THREE.Mesh;
      if (!mesh.isMesh) return;
      this.meshes.push(mesh);
      for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
        if ((material as unknown as { isOutline?: boolean }).isOutline) this.outlineMaterials.push(material);
      }
    });
    this.onDispose = onDispose;
    this.version = vrm.meta.metaVersion === '0' ? '0' : '1';
    this.cosmetic = new SeededRng(hashSeed(options.actorId));
    this.blinkAt = this.cosmetic.range(BLINK_MIN_S, BLINK_MAX_S);
    const idle = clips.idle;
    this.hasIdle = idle !== null;

    vrm.scene.position.y = -(options.footOffset ?? 0);
    this.root.add(vrm.scene);
    this.root.name = options.actorId;
    if (vrm.lookAt && options.gazeTarget) vrm.lookAt.target = options.gazeTarget;

    const legNodes = (side: 'left' | 'right'): LegNodes[] => {
      const node = (part: string) => vrm.humanoid.getNormalizedBoneNode(`${side}${part}` as VRMHumanBoneName);
      const [upper, lower, foot, toes] = [node('UpperLeg'), node('LowerLeg'), node('Foot'), node('Toes')];
      return upper && lower && foot ? [{ upper, lower, foot, ...(toes ? { toes } : {}) }] : [];
    };
    this.feet = new FootPlanter(this.root, [...legNodes('left'), ...legNodes('right')]);

    for (const name of WALK_BONES) {
      const node = vrm.humanoid.getNormalizedBoneNode(name);
      if (node) this.walkBones.push({ name, node, swing: new THREE.Quaternion() });
    }

    const diagnostics: string[] = [];
    const anyClip = idle ?? clips.walk ?? clips.run ?? clips.interact;
    this.mixer = anyClip ? new THREE.AnimationMixer(vrm.scene) : null;
    if (idle) {
      const action = this.mixer!.clipAction(idle);
      action.time = this.cosmetic.range(0, idle.duration); // actors should not breathe in unison
      action.play();
      this.idleAction = action;
    } else {
      diagnostics.push(NO_IDLE);
      this.applyRelaxedPose();
    }
    // Locomotion clips are placed by distance walked, not time, so they never advance on their own.
    const makeLoop = (source: { clip: THREE.AnimationClip; stride: number } | null): LocomotionLoop | null => {
      if (!source) return null;
      const action = this.mixer!.clipAction(source.clip);
      action.setEffectiveTimeScale(0);
      action.setEffectiveWeight(0);
      action.play();
      return { action, stride: source.stride, duration: source.clip.duration };
    };
    this.walkLoop = makeLoop(clips.walk);
    this.runLoop = makeLoop(clips.run);
    if (!this.walkLoop) diagnostics.push(WALK_STAND_IN);
    if (clips.interact) {
      const action = this.mixer!.clipAction(clips.interact);
      action.setLoop(THREE.LoopOnce, 1);
      action.setEffectiveTimeScale(0);
      action.setEffectiveWeight(0);
      action.play();
      this.interactAction = action;
    }
    this.capabilities = {
      version: this.version,
      expressions: vrm.expressionManager?.expressions.map((e) => e.expressionName) ?? [],
      missingOptionalBones: OPTIONAL_BONES.filter((name) => !vrm.humanoid.getNormalizedBoneNode(name)),
      springs: (vrm.springBoneManager?.joints.size ?? 0) > 0,
      diagnostics,
    };

    if (options.art) this.applyArt(options.art);

    // Reach the relaxed pose before the first render, so no T-pose is ever shown.
    this.mixer?.update(0);
    vrm.update(0);
    vrm.springBoneManager?.reset();
    this.root.updateMatrixWorld(true);
  }

  setTier(tier: BodyTier): void {
    if (tier === this.tier) return;
    // Springs that sat idle would snap when they resume against an old pose.
    if (this.tier === 'distant') this.vrm.springBoneManager?.reset();
    this.tier = tier;
    if (!this.detailOverride) this.applyDetail(TIER_DETAIL[tier]);
  }

  /**
   * Prepares this body for its own first-person camera. The camera sees a copy without the head,
   * and the full meshes keep casting shadows through shadow-only copies, because the shadow pass
   * skips anything hidden from the view camera. Costs extra draws, so it runs only on request.
   * A prepared body still looks whole until `setFirstPersonActive(true)`.
   */
  enableFirstPerson(firstPersonLayer: number, thirdPersonLayer: number): boolean {
    if (this.firstPersonLayer !== null) return true;
    const firstPerson = this.vrm.firstPerson;
    if (!firstPerson) return false;
    const before = new Set(skinnedMeshesOf(this.vrm.scene));
    firstPerson.setup({ firstPersonOnlyLayer: firstPersonLayer, thirdPersonOnlyLayer: thirdPersonLayer });
    // Before the shadow proxies below bind to the originals' skeletons, so every pair ends on one.
    shareCopiedSkeletons(before, skinnedMeshesOf(this.vrm.scene).filter((mesh) => !before.has(mesh)));
    const shadowOnly = new THREE.MeshBasicMaterial({ colorWrite: false, depthWrite: false });
    this.vrm.scene.traverse((object) => {
      const mesh = object as THREE.SkinnedMesh;
      if (!mesh.isMesh || !mesh.parent) return;
      if (mesh.layers.isEnabled(firstPersonLayer) && !mesh.layers.isEnabled(thirdPersonLayer)) {
        this.firstPersonOnly.push(mesh);
        mesh.castShadow = false; // the headless copy; its full original casts instead
      } else if (!mesh.layers.isEnabled(firstPersonLayer) && mesh.layers.isEnabled(thirdPersonLayer)) {
        this.thirdPersonOnly.push(mesh);
        if (!mesh.isSkinnedMesh) return;
        const proxy = new THREE.SkinnedMesh(mesh.geometry, shadowOnly);
        proxy.bind(mesh.skeleton, mesh.bindMatrix);
        proxy.frustumCulled = false;
        proxy.castShadow = true;
        proxy.renderOrder = -1;
        this.shadowPairs.push({ proxy, original: mesh });
        mesh.parent.add(proxy);
      }
    });
    this.shadowOnlyMaterial = shadowOnly;
    this.firstPersonLayer = firstPersonLayer;
    this.applyFirstPerson();
    return true;
  }

  /**
   * Chooses whether the first-person camera is looking out of this body. The camera's layers apply
   * to every actor, so a prepared body must show its full meshes on the first-person layer as well
   * once the camera has moved to someone else.
   */
  setFirstPersonActive(active: boolean): void {
    this.firstPersonActive = active;
    this.applyFirstPerson();
  }

  private applyFirstPerson(): void {
    const layer = this.firstPersonLayer;
    if (layer === null) return;
    const active = this.firstPersonActive;
    for (const mesh of this.firstPersonOnly) mesh.visible = active;
    for (const mesh of this.thirdPersonOnly) {
      if (active) mesh.layers.disable(layer);
      else mesh.layers.enable(layer);
    }
    for (const { proxy, original } of this.shadowPairs) {
      proxy.visible = active;
      original.castShadow = !active && this.detail.shadow;
    }
  }

  /** Where this body's eyes are, from the look-at origin, in world space. */
  eyePosition(): Vec3 | null {
    const lookAt = this.vrm.lookAt;
    if (!lookAt) return null;
    this.root.updateWorldMatrix(true, true);
    lookAt.getLookAtWorldPosition(eyeScratch);
    return [eyeScratch.x, eyeScratch.y, eyeScratch.z];
  }

  /** Forces what is drawn regardless of tier, for measuring what each pass costs. */
  overrideDetail(detail: BodyDetail): void {
    this.detailOverride = true;
    this.applyDetail(detail);
  }

  private applyDetail(detail: BodyDetail): void {
    this.detail = detail;
    for (const mesh of this.meshes) mesh.castShadow = detail.shadow;
    for (const material of this.outlineMaterials) material.visible = detail.outline && this.outlinesAllowed;
    this.applyFirstPerson();
  }

  /** Applies an art profile's MToon policy to this actor's own materials. */
  applyArt(art: CharacterArt): void {
    this.outlinesAllowed = art.outlines;
    for (const mesh of this.meshes) {
      for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) {
        if (material.toneMapped !== art.toneMapped) {
          material.toneMapped = art.toneMapped;
          material.needsUpdate = true;
        }
        const mtoon = material as THREE.Material & { isMToonMaterial?: boolean; isOutline?: boolean; giEqualizationFactor?: number; parametricRimColorFactor?: THREE.Color; parametricRimFresnelPowerFactor?: number; parametricRimLiftFactor?: number; rimLightingMixFactor?: number };
        if (mtoon.isMToonMaterial && art.giEqualization !== null) mtoon.giEqualizationFactor = art.giEqualization;
        if (mtoon.isMToonMaterial && !mtoon.isOutline && mtoon.parametricRimColorFactor) {
          const authored = authoredRim.get(material);
          if (art.rim) {
            if (!authored) authoredRim.set(material, { color: mtoon.parametricRimColorFactor.clone(), power: mtoon.parametricRimFresnelPowerFactor!, lift: mtoon.parametricRimLiftFactor!, mix: mtoon.rimLightingMixFactor! });
            mtoon.parametricRimColorFactor.set(art.rim.color).multiplyScalar(art.rim.strength);
            mtoon.parametricRimFresnelPowerFactor = 9 - 7 * art.rim.width;
            mtoon.parametricRimLiftFactor = 0;
            mtoon.rimLightingMixFactor = 1;
          } else if (authored) {
            mtoon.parametricRimColorFactor.copy(authored.color);
            mtoon.parametricRimFresnelPowerFactor = authored.power;
            mtoon.parametricRimLiftFactor = authored.lift;
            mtoon.rimLightingMixFactor = authored.mix;
            authoredRim.delete(material);
          }
        }
        if (mtoon.isMToonMaterial) easeLight(material, art.light ?? 0);
        // Writes an alpha of 0 and changes no colour: what the cinematic finish reads as "take no shade".
        if (art.clean && !material.transparent && material.blending === THREE.NormalBlending) {
          material.blending = THREE.CustomBlending;
          material.blendSrc = THREE.OneFactor;
          material.blendDst = THREE.ZeroFactor;
          material.blendSrcAlpha = THREE.ZeroFactor;
          material.blendDstAlpha = THREE.ZeroFactor;
          material.needsUpdate = true;
          cleaned.add(material);
        } else if (!art.clean && cleaned.delete(material)) {
          material.blending = THREE.NormalBlending;
          material.needsUpdate = true;
        }
      }
    }
    this.applyDetail(this.detail);
  }

  /** Drives this body's mouth from one speaker's audio. Null closes it. */
  setAudioLevelSource(source: AudioLevelSource | null): void {
    this.audioLevel = source;
  }

  /** Channel 4 scripted mouth override in [0, 1]; combined as max(liveAudio, scriptedMouth). */
  setScriptedMouth(value: number): void {
    this.scriptedMouth = Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 0;
  }

  /** Channel 2 — trigger a §3.4/§4 expression with eased blend and optional auto-reset. */
  setExpression(name: string, intensity = 1, resetMs = 3000): void {
    const spec = EXPRESSION_PALETTE[name];
    if (!spec) return;
    const manager = this.vrm.expressionManager;
    this.expressionName = name;
    this.expressionProgress = 0;
    this.expressionBlend = spec.blend;
    this.expressionResetRemaining = resetMs > 0 && name !== 'neutral' ? resetMs / 1000 : -1;
    this.expressionStart.clear();
    this.expressionTarget.clear();
    const scale = Math.min(1, Math.max(0, intensity));
    if (manager) {
      for (const expr of manager.expressions) {
        const key = expr.expressionName;
        if (key === 'blink' || key === 'aa') continue;
        this.expressionStart.set(key, manager.getValue(key) ?? 0);
        this.expressionTarget.set(key, 0);
      }
    }
    for (const [key, weight] of spec.expr) {
      if (key === 'blink' || key === 'aa') continue;
      if (!this.expressionStart.has(key)) {
        this.expressionStart.set(key, manager?.getValue(key) ?? 0);
      }
      this.expressionTarget.set(key, weight * scale);
    }
  }

  /** Channel 2 — direct raw blendshape weight overrides (respects `aa` ownership). */
  setExpressionRaw(values: Readonly<Record<string, number>>): void {
    this.expressionRaw.clear();
    for (const [key, value] of Object.entries(values)) {
      if (key === 'aa') continue;
      if (Number.isFinite(value)) this.expressionRaw.set(key, Math.min(1, Math.max(0, value)));
    }
  }

  /** Channel 5 — aim gaze at an Object3D or clear (`null` = straight ahead). */
  setGazeTarget(target: THREE.Object3D | null): void {
    if (this.vrm.lookAt) this.vrm.lookAt.target = target ?? undefined;
  }

  /** Channel 6 — override a humanoid bone's local rotation in Euler degrees. */
  setBoneOverride(name: string, eulerDeg: Vec3): void {
    const node = this.vrm.humanoid.getNormalizedBoneNode(name as VRMHumanBoneName);
    if (!node) return;
    const target = boneRotation(
      this.version,
      eulerDeg[0] * DEG2RAD,
      eulerDeg[1] * DEG2RAD,
      eulerDeg[2] * DEG2RAD,
      new THREE.Quaternion(),
    );
    const existing = this.boneOverrides.get(name);
    if (existing) {
      existing.target.copy(target);
    } else {
      this.boneOverrides.set(name, { node, target, applied: new THREE.Quaternion() });
    }
  }

  /** Release one bone override, or all overrides when `name` is omitted. */
  resetBoneOverride(name?: string): void {
    if (!name) {
      this.restoreBoneOverrides();
      this.boneOverrides.clear();
      return;
    }
    const existing = this.boneOverrides.get(name);
    if (existing) {
      existing.node.quaternion.multiply(existing.applied.clone().invert());
      existing.applied.identity();
      this.boneOverrides.delete(name);
    }
  }

  /** Tint a material by name (CSS hex string). Persistent on this body instance. */
  setMaterialColor(materialName: string, hexColor: string): void {
    this.materialColors.set(materialName, hexColor);
    const tint = new THREE.Color();
    try {
      tint.set(hexColor);
    } catch {
      return;
    }
    for (const mesh of this.meshes) {
      for (const material of materialsOf(mesh)) {
        if (material.name !== materialName) continue;
        const matRecord = material as THREE.Material & { color?: THREE.Color; shadeColorFactor?: THREE.Color };
        if (matRecord.color) matRecord.color.copy(tint);
        if (matRecord.shadeColorFactor) matRecord.shadeColorFactor.copy(tint).multiplyScalar(0.72);
        material.needsUpdate = true;
      }
    }
  }

  /** Play an overlay VRM animation clip (upper-body/gesture channel) through the single mixer. */
  playOverlayClip(clip: THREE.AnimationClip, loop = true, fadeIn = 0.3): void {
    if (!this.mixer) return;
    if (this.overlayAction) {
      this.overlayAction.fadeOut(Math.max(0.05, fadeIn));
      this.overlayAction = null;
    }
    const action = this.mixer.clipAction(clip);
    action.reset();
    action.setLoop(loop ? THREE.LoopRepeat : THREE.LoopOnce, loop ? Infinity : 1);
    action.clampWhenFinished = !loop;
    action.fadeIn(Math.max(0.05, fadeIn));
    action.play();
    this.overlayAction = action;
  }

  /**
   * Synchronises the latest host `ActorPresentation` snapshot onto this `VrmBody` (SPEC §40.7).
   * Idempotent by `presentation.seq`, so calling every frame is O(1) when unchanged.
   */
  applyPresentation(
    presentation: ActorPresentation | undefined,
    resolveLookAt?: (lookAt: NonNullable<ActorPresentation['lookAt']>) => THREE.Object3D | null,
    onAnimationUrl?: (spec: NonNullable<ActorPresentation['animation']>) => void,
  ): void {
    if (!presentation || presentation.seq === this.lastPresentationSeq) return;
    this.lastPresentationSeq = presentation.seq;

    if (presentation.expression && presentation.expression.seq !== this.lastExpressionSeq) {
      this.lastExpressionSeq = presentation.expression.seq;
      this.setExpression(presentation.expression.name, presentation.expression.intensity, presentation.expression.resetMs);
    }
    if (presentation.expressionRaw) {
      this.setExpressionRaw(presentation.expressionRaw);
    }
    if (presentation.mouth !== undefined) {
      this.setScriptedMouth(presentation.mouth);
    }
    if (presentation.bones) {
      for (const existing of [...this.boneOverrides.keys()]) {
        if (!(existing in presentation.bones)) this.resetBoneOverride(existing);
      }
      for (const [bone, euler] of Object.entries(presentation.bones)) {
        this.setBoneOverride(bone, euler);
      }
    }
    if (presentation.materialColors) {
      for (const [matName, hex] of Object.entries(presentation.materialColors)) {
        if (this.materialColors.get(matName) !== hex) this.setMaterialColor(matName, hex);
      }
    }
    if (presentation.lookAt && resolveLookAt) {
      this.setGazeTarget(resolveLookAt(presentation.lookAt));
    }
    if (presentation.animation && presentation.animation.seq !== this.lastAnimationSeq) {
      this.lastAnimationSeq = presentation.animation.seq;
      onAnimationUrl?.(presentation.animation);
    }
  }

  get currentTier(): BodyTier {
    return this.tier;
  }

  update(state: BodyPresentationState, dtSeconds: number): void {
    if (this.disposed) return;
    this.root.position.set(state.position[0], state.position[1], state.position[2]);
    this.root.rotation.y = state.yaw;

    this.pendingDt += dtSeconds;
    this.frame += 1;
    if (this.frame % TIER_CADENCE[this.tier] !== 0) return;
    const dt = this.pendingDt;
    this.pendingDt = 0;

    this.restoreBoneOverrides();
    this.feet.restoreClipPose();
    this.composePose(state, dt);
    if (this.tier === 'distant') this.feet.release();
    else this.feet.apply(dt, state.speed);
    this.applyBoneOverrides();
    this.composeFace(dt);

    if (this.tier === 'distant') {
      // Same order as vrm.update(), without the springs this tier does not run.
      this.vrm.humanoid.update();
      this.vrm.lookAt?.update(dt);
      this.vrm.expressionManager?.update();
      this.vrm.nodeConstraintManager?.update();
    } else {
      this.vrm.update(dt);
    }
  }

  private restoreBoneOverrides(): void {
    for (const override of this.boneOverrides.values()) {
      override.node.quaternion.multiply(scratch.copy(override.applied).invert());
      override.applied.identity();
    }
  }

  private applyBoneOverrides(): void {
    for (const override of this.boneOverrides.values()) {
      override.applied.copy(override.target);
      override.node.quaternion.multiply(override.applied);
    }
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.mixer?.stopAllAction();
    this.mixer?.uncacheRoot(this.vrm.scene);
    this.root.removeFromParent();
    const materials = new Set<THREE.Material>();
    this.vrm.scene.traverse((object) => {
      const mesh = object as THREE.Mesh;
      if (!mesh.isMesh) return;
      mesh.geometry.dispose();
      for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) materials.add(material);
      (mesh as unknown as THREE.SkinnedMesh).skeleton?.dispose();
    });
    for (const material of materials) material.dispose();
    this.shadowOnlyMaterial?.dispose();
    this.onDispose();
  }

  private composePose(state: BodyPresentationState, dt: number): void {
    const moving = state.mode !== 'idle';
    this.walkWeight += ((moving ? 1 : 0) - this.walkWeight) * Math.min(1, dt * 8);
    if (this.walkLoop) {
      this.composeAuthoredPose(state, dt);
      return;
    }

    // The last swing comes off first, so it never accumulates on a bone the clip leaves unkeyed. Not
    // a reset: the mixer skips writing a value that has not changed since the last frame, as at the
    // seam of a loop, and a reset bone would then show its rest pose, arms straight out.
    for (const { node, swing } of this.walkBones) {
      node.quaternion.multiply(swing.invert());
      swing.identity();
    }
    if (this.hasIdle) this.mixer!.update(dt);
    else this.applyRelaxedPose();

    // Distance drives the phase, so changing speed cannot make the feet skate.
    this.walkPhase += ((state.speed * dt) / STRIDE_METERS) * Math.PI * 2;
    if (this.walkWeight < 0.01) return;

    const amplitude = (state.mode === 'run' ? 0.62 : 0.42) * this.walkWeight;
    const stride = Math.sin(this.walkPhase) * amplitude;
    for (const { name, node, swing } of this.walkBones) {
      let x = 0;
      switch (name) {
        case 'leftUpperLeg': x = -stride; break;
        case 'rightUpperLeg': x = stride; break;
        case 'leftLowerLeg': x = Math.max(0, stride) * 1.3; break;
        case 'rightLowerLeg': x = Math.max(0, -stride) * 1.3; break;
        case 'leftUpperArm': x = stride * 0.5; break;
        case 'rightUpperArm': x = -stride * 0.5; break;
      }
      swing.copy(boneRotation(this.version, x, 0, 0, scratch));
      node.quaternion.multiply(swing);
    }
  }

  /** Blends idle, walk, run and a one-shot gesture, with walk and run sharing one stride phase. */
  private composeAuthoredPose(state: BodyPresentationState, dt: number): void {
    const walk = this.walkLoop!;
    const run = this.runLoop ?? walk;
    const runShare = this.runLoop ? Math.max(0, Math.min(1, (state.speed - WALK_REFERENCE_SPEED) / (RUN_REFERENCE_SPEED - WALK_REFERENCE_SPEED))) : 0;
    const stride = walk.stride + (run.stride - walk.stride) * runShare;
    // Distance drives the phase, so changing speed cannot make the feet skate.
    this.stridePhase = (this.stridePhase + (state.speed * dt) / stride) % 1;

    // Whatever gesture exists at this body's first update is old news: a view that joins later
    // must not replay it. Any change after that is a new one.
    const gestureTick = state.gesture?.tick ?? NO_GESTURE;
    if (this.gestureTick === null) this.gestureTick = gestureTick;
    else if (gestureTick !== this.gestureTick) {
      this.gestureTick = gestureTick;
      if (this.interactAction && gestureTick !== NO_GESTURE) this.gestureTime = 0;
    }
    let gestureWeight = 0;
    if (this.interactAction && this.gestureTime >= 0) {
      const duration = this.interactAction.getClip().duration;
      this.gestureTime += dt;
      if (this.gestureTime >= duration) this.gestureTime = -1;
      else {
        this.interactAction.time = this.gestureTime;
        gestureWeight = Math.min(1, this.gestureTime / GESTURE_FADE_S, (duration - this.gestureTime) / GESTURE_FADE_S);
        // A full-body gesture would fight the legs, so walking takes over from it.
        gestureWeight *= 1 - this.walkWeight;
      }
    }

    const moving = this.walkWeight * (1 - gestureWeight);
    walk.action.time = this.stridePhase * walk.duration;
    walk.action.setEffectiveWeight(moving * (this.runLoop ? 1 - runShare : 1));
    if (this.runLoop) {
      run.action.time = this.stridePhase * run.duration;
      run.action.setEffectiveWeight(moving * runShare);
    }
    this.interactAction?.setEffectiveWeight(gestureWeight);
    this.idleAction?.setEffectiveWeight((1 - this.walkWeight) * (1 - gestureWeight));
    if (!this.hasIdle && this.walkWeight < 0.01 && gestureWeight === 0) this.applyRelaxedPose();
    this.mixer!.update(dt);
  }

  private composeFace(dt: number): void {
    const manager = this.vrm.expressionManager;
    if (!manager) return;
    if (this.tier === 'distant') {
      // This tier has no face, and an expression left set would hold the mouth open.
      if (this.mouth !== 0) {
        this.mouth = 0;
        manager.setValue('aa', 0);
      }
      return;
    }

    // Channel 2: eased §3.4/§4 expression palette (never touches blink or aa).
    if (this.expressionResetRemaining > 0) {
      this.expressionResetRemaining -= dt;
      if (this.expressionResetRemaining <= 0) {
        this.expressionResetRemaining = -1;
        this.setExpression('neutral', 1, 0);
      }
    }
    if (this.expressionName && this.expressionProgress < 1) {
      this.expressionProgress = Math.min(1, this.expressionProgress + dt / Math.max(0.01, this.expressionBlend));
      const eased = easeInOutCubic(this.expressionProgress);
      for (const [key, target] of this.expressionTarget) {
        const start = this.expressionStart.get(key) ?? 0;
        manager.setValue(key, start + (target - start) * eased);
      }
    }
    for (const [key, value] of this.expressionRaw) {
      manager.setValue(key, value);
    }

    // Channel 4: live WebAudio analyser lip-sync blended with scripted mouth (max wins).
    const heard = this.audioLevel?.level() ?? 0;
    const liveLevel = Number.isFinite(heard) ? Math.min(1, Math.max(0, heard)) : 0;
    const target = Math.max(liveLevel, this.scriptedMouth);
    if (this.audioLevel || this.scriptedMouth > 0 || this.mouth !== 0) {
      const rate = target > this.mouth ? MOUTH_OPEN_RATE : MOUTH_CLOSE_RATE;
      this.mouth += (target - this.mouth) * (1 - Math.exp(-dt * rate));
      if (this.mouth < 0.001 && target === 0) this.mouth = 0;
      manager.setValue('aa', this.mouth);
    }

    // Blink controller (only when raw didn't explicitly override blink).
    if (!this.expressionRaw.has('blink')) {
      this.blinkClock += dt;
      if (this.blinkStart < 0 && this.blinkClock >= this.blinkAt) this.blinkStart = this.blinkClock;
      let blink = 0;
      if (this.blinkStart >= 0) {
        const t = this.blinkClock - this.blinkStart;
        blink = t < 0.06 ? t / 0.06 : t < 0.09 ? 1 : t < 0.2 ? 1 - (t - 0.09) / 0.11 : 0;
        if (t >= 0.2) {
          this.blinkStart = -1;
          this.blinkAt = this.blinkClock + this.cosmetic.range(BLINK_MIN_S, BLINK_MAX_S);
        }
      }
      manager.setValue('blink', blink);
    }
  }

  private applyRelaxedPose(): void {
    const left = this.vrm.humanoid.getNormalizedBoneNode('leftUpperArm');
    const right = this.vrm.humanoid.getNormalizedBoneNode('rightUpperArm');
    left?.quaternion.copy(boneRotation(this.version, 0, 0, 1.25, scratch));
    right?.quaternion.copy(boneRotation(this.version, 0, 0, -1.25, scratch));
  }
}
