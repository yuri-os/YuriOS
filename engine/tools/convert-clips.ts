/**
 * Converts humanoid clips from the CC0 Quaternius Universal Animation Library GLB to VRMA, and
 * records them in a project's sources.json. The VRMA loader treats a file's rest pose as a T-pose,
 * so the library's own A_TPose clip becomes the rest pose and clip rotations stay unchanged.
 *
 * Usage: node tools/convert-clips.ts <AnimationLibrary_Godot_Standard.glb> <project-dir>
 */
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import * as THREE from 'three';

const SOURCE_URL = 'https://opengameart.org/content/universal-animation-library';
const SOURCE_SHA256 = '1b7bf67866360665426bb99e4c71bd619f19b408453c24e30f0c3071601eee5c';
const LICENSE = { name: 'CC0 1.0', url: 'https://creativecommons.org/publicdomain/zero/1.0/', credit: 'Quaternius', status: 'open', allowRedistribution: true, allowCommercial: true, allowViolent: true };

const CLIPS = [
  { id: 'clip.walk', file: 'walk.vrma', name: 'Walk_Loop', loop: true, measureStride: true },
  { id: 'clip.run', file: 'run.vrma', name: 'Jog_Fwd_Loop', loop: true, measureStride: true },
  { id: 'clip.interact', file: 'interact.vrma', name: 'Interact', loop: false, measureStride: false },
];

const BONES: Record<string, string> = {
  'DEF-hips': 'hips', 'DEF-spine.001': 'spine', 'DEF-spine.002': 'chest', 'DEF-spine.003': 'upperChest', 'DEF-neck': 'neck', 'DEF-head': 'head',
};
for (const [side, name] of [['L', 'left'], ['R', 'right']] as const) {
  Object.assign(BONES, {
    [`DEF-shoulder.${side}`]: `${name}Shoulder`, [`DEF-upper_arm.${side}`]: `${name}UpperArm`, [`DEF-forearm.${side}`]: `${name}LowerArm`, [`DEF-hand.${side}`]: `${name}Hand`,
    [`DEF-thigh.${side}`]: `${name}UpperLeg`, [`DEF-shin.${side}`]: `${name}LowerLeg`, [`DEF-foot.${side}`]: `${name}Foot`, [`DEF-toe.${side}`]: `${name}Toes`,
    [`DEF-thumb.01.${side}`]: `${name}ThumbMetacarpal`, [`DEF-thumb.02.${side}`]: `${name}ThumbProximal`, [`DEF-thumb.03.${side}`]: `${name}ThumbDistal`,
  });
  for (const [finger, vrm] of [['index', 'Index'], ['middle', 'Middle'], ['ring', 'Ring'], ['pinky', 'Little']]) {
    Object.assign(BONES, {
      [`DEF-f_${finger}.01.${side}`]: `${name}${vrm}Proximal`, [`DEF-f_${finger}.02.${side}`]: `${name}${vrm}Intermediate`, [`DEF-f_${finger}.03.${side}`]: `${name}${vrm}Distal`,
    });
  }
}

interface GltfNode { name: string; children?: number[]; translation?: number[]; rotation?: number[]; scale?: number[]; mesh?: number; skin?: number }
interface Sampler { input: number; output: number; interpolation?: string }
interface Channel { sampler: number; target: { node: number; path: string } }
interface Animation { name: string; samplers: Sampler[]; channels: Channel[] }
interface Accessor { bufferView: number; byteOffset?: number; count: number; type: string; componentType: number }
interface Gltf { nodes: GltfNode[]; animations: Animation[]; accessors: Accessor[]; bufferViews: { byteOffset?: number; byteStride?: number }[]; scenes: { nodes: number[] }[] }

const [sourcePath, projectDir] = process.argv.slice(2);
if (!sourcePath || !projectDir) {
  console.error('Usage: node tools/convert-clips.ts <library.glb> <project-dir>');
  process.exit(2);
}

const raw = await readFile(sourcePath);
const sha = createHash('sha256').update(raw).digest('hex');
if (sha !== SOURCE_SHA256) throw new Error(`Unexpected source: expected ${SOURCE_SHA256}, found ${sha}`);
const jsonLength = raw.readUInt32LE(12);
const gltf = JSON.parse(raw.subarray(20, 20 + jsonLength).toString('utf8')) as Gltf;
const binary = raw.subarray(20 + jsonLength + 8);

const COMPONENTS: Record<string, number> = { SCALAR: 1, VEC3: 3, VEC4: 4 };
function readFloats(index: number): Float32Array {
  const accessor = gltf.accessors[index]!;
  if (accessor.componentType !== 5126) throw new Error(`Accessor ${index} is not float`);
  const view = gltf.bufferViews[accessor.bufferView]!;
  const start = (view.byteOffset ?? 0) + (accessor.byteOffset ?? 0);
  const size = COMPONENTS[accessor.type]!;
  const out = new Float32Array(accessor.count * size);
  for (let i = 0; i < out.length; i++) out[i] = binary.readFloatLE(start + i * 4);
  return out;
}

const clipOf = (name: string) => {
  const clip = gltf.animations.find((animation) => animation.name === name);
  if (!clip) throw new Error(`The library has no clip ${name}`);
  return clip;
};
const channelsOf = (clip: Animation, path: string) => new Map(clip.channels.filter((c) => c.target.path === path).map((c) => [c.target.node, c]));

const parents = new Map<number, number>();
gltf.nodes.forEach((node, index) => node.children?.forEach((child) => parents.set(child, index)));
const indexOf = new Map(gltf.nodes.map((node, index) => [node.name, index]));
const armature = gltf.nodes.map((node, index) => index).filter((index) => {
  const node = gltf.nodes[index]!;
  return node.mesh === undefined && node.skin === undefined;
});

// --- The T-pose rest.
const tPose = clipOf('A_TPose');
const tRotations = channelsOf(tPose, 'rotation');
const tTranslations = channelsOf(tPose, 'translation');
const restRotation = (node: number): number[] => {
  const channel = tRotations.get(node);
  return channel ? [...readFloats(tPose.samplers[channel.sampler]!.output).slice(0, 4)] : gltf.nodes[node]!.rotation ?? [0, 0, 0, 1];
};
const restTranslation = (node: number): number[] => {
  const channel = tTranslations.get(node);
  return channel ? [...readFloats(tPose.samplers[channel.sampler]!.output).slice(0, 3)] : gltf.nodes[node]!.translation ?? [0, 0, 0];
};

/** World positions for a pose, given a per-node local rotation and translation. */
function worldPosition(node: number, rotation: (n: number) => number[], translation: (n: number) => number[]): THREE.Vector3 {
  const matrix = new THREE.Matrix4();
  const chain: number[] = [];
  for (let at: number | undefined = node; at !== undefined; at = parents.get(at)) chain.unshift(at);
  const local = new THREE.Matrix4();
  for (const link of chain) {
    const scale = link === node || !gltf.nodes[link]!.scale ? [1, 1, 1] : gltf.nodes[link]!.scale!;
    local.compose(new THREE.Vector3().fromArray(translation(link)), new THREE.Quaternion().fromArray(rotation(link)), new THREE.Vector3().fromArray(scale));
    matrix.multiply(local);
  }
  return new THREE.Vector3().setFromMatrixPosition(matrix);
}

const need = (name: string) => {
  const index = indexOf.get(name);
  if (index === undefined) throw new Error(`The library has no bone ${name}`);
  return index;
};
const hipsNode = need('DEF-hips');
const restHipsHeight = worldPosition(hipsNode, restRotation, restTranslation).y;
const leftHand = worldPosition(need('DEF-hand.L'), restRotation, restTranslation);
const rightHand = worldPosition(need('DEF-hand.R'), restRotation, restTranslation);
const leftFoot = worldPosition(need('DEF-foot.L'), restRotation, restTranslation);
if (leftHand.x <= 0 || rightHand.x >= 0) throw new Error('Expected a rig facing +Z, with its left hand on +X');
if (Math.abs(leftHand.y - rightHand.y) > 0.01) throw new Error('The T-pose is not level');
console.log(`Rest pose: hips ${restHipsHeight.toFixed(3)} m, left hand x ${leftHand.x.toFixed(3)} y ${leftHand.y.toFixed(3)}, left foot y ${leftFoot.y.toFixed(3)}`);

/** Linear sample of a channel's output, with quaternions normalized. */
function sampler(clip: Animation, channel: Channel | undefined, size: number): ((time: number) => number[]) | null {
  if (!channel) return null;
  const times = readFloats(clip.samplers[channel.sampler]!.input);
  const values = readFloats(clip.samplers[channel.sampler]!.output);
  return (time) => {
    let i = 0;
    while (i < times.length - 2 && times[i + 1]! < time) i++;
    const span = times[i + 1] !== undefined ? times[i + 1]! - times[i]! : 0;
    const t = span > 0 ? Math.max(0, Math.min(1, (time - times[i]!) / span)) : 0;
    const a = [...values.slice(i * size, (i + 1) * size)];
    const b = span > 0 ? [...values.slice((i + 1) * size, (i + 2) * size)] : a;
    if (size === 4) return new THREE.Quaternion().fromArray(a).slerp(new THREE.Quaternion().fromArray(b), t).toArray() as number[];
    return a.map((value, k) => value + (b[k]! - value) * t);
  };
}

/** Distance a loop's feet cover per cycle, in multiples of hip height, measured from the stance. */
function measureStride(clip: Animation, duration: number): number {
  const rotations = channelsOf(clip, 'rotation');
  const translations = channelsOf(clip, 'translation');
  const rotationAt = new Map<number, (time: number) => number[]>();
  const translationAt = new Map<number, (time: number) => number[]>();
  const foot = need('DEF-foot.L');
  for (let at: number | undefined = foot; at !== undefined; at = parents.get(at)) {
    const r = sampler(clip, rotations.get(at), 4);
    const t = sampler(clip, translations.get(at), 3);
    if (r) rotationAt.set(at, r);
    if (t) translationAt.set(at, t);
  }
  let min = Infinity;
  let max = -Infinity;
  for (let step = 0; step <= 120; step++) {
    const time = (step / 120) * duration;
    const position = worldPosition(
      foot,
      (n) => rotationAt.get(n)?.(time) ?? gltf.nodes[n]!.rotation ?? [0, 0, 0, 1],
      (n) => translationAt.get(n)?.(time) ?? gltf.nodes[n]!.translation ?? [0, 0, 0],
    );
    min = Math.min(min, position.z);
    max = Math.max(max, position.z);
  }
  // A foot sweeps one step length back relative to the body; a full cycle is two steps.
  return (2 * (max - min)) / restHipsHeight;
}

// --- Writing VRMA.
function buildVrma(clip: Animation): Buffer {
  const nodeMap = new Map<number, number>();
  armature.forEach((index, position) => nodeMap.set(index, position));
  const nodes = armature.map((index) => {
    const node = gltf.nodes[index]!;
    const children = (node.children ?? []).filter((child) => nodeMap.has(child)).map((child) => nodeMap.get(child)!);
    return {
      name: node.name,
      translation: restTranslation(index),
      rotation: restRotation(index),
      ...(BONES[node.name] ? {} : node.scale ? { scale: node.scale } : {}),
      ...(children.length ? { children } : {}),
    };
  });
  const humanBones: Record<string, { node: number }> = {};
  for (const [bone, vrm] of Object.entries(BONES)) humanBones[vrm] = { node: nodeMap.get(need(bone))! };

  const chunks: Buffer[] = [];
  const bufferViews: unknown[] = [];
  const accessors: unknown[] = [];
  let offset = 0;
  const addAccessor = (values: Float32Array, type: string, minMax?: [number, number]) => {
    const bytes = Buffer.from(values.buffer, values.byteOffset, values.byteLength);
    chunks.push(bytes);
    bufferViews.push({ buffer: 0, byteOffset: offset, byteLength: bytes.length });
    accessors.push({ bufferView: bufferViews.length - 1, componentType: 5126, count: values.length / COMPONENTS[type]!, type, ...(minMax ? { min: [minMax[0]], max: [minMax[1]] } : {}) });
    offset += bytes.length;
    return accessors.length - 1;
  };

  const samplers: unknown[] = [];
  const channels: unknown[] = [];
  for (const channel of clip.channels) {
    const name = gltf.nodes[channel.target.node]!.name;
    if (!nodeMap.has(channel.target.node)) continue;
    const isHipsTranslation = channel.target.node === hipsNode && channel.target.path === 'translation';
    const isBoneRotation = Boolean(BONES[name]) && channel.target.path === 'rotation';
    if (!isHipsTranslation && !isBoneRotation) {
      // Motion on the parents of the hips would be lost, so the clip must not have any.
      if (!BONES[name] && (channel.target.path === 'rotation' || channel.target.path === 'translation')) {
        const values = readFloats(clip.samplers[channel.sampler]!.output);
        const size = channel.target.path === 'rotation' ? 4 : 3;
        for (let i = size; i < values.length; i++) {
          if (Math.abs(values[i]! - values[i % size]!) > 1e-3) throw new Error(`${clip.name}: ${name} moves, which a VRMA cannot carry`);
        }
      }
      continue;
    }
    const source = clip.samplers[channel.sampler]!;
    const times = readFloats(source.input);
    const input = addAccessor(times, 'SCALAR', [times[0]!, times[times.length - 1]!]);
    const output = addAccessor(readFloats(source.output), isHipsTranslation ? 'VEC3' : 'VEC4');
    samplers.push({ input, output, interpolation: source.interpolation === 'STEP' ? 'STEP' : 'LINEAR' });
    channels.push({ sampler: samplers.length - 1, target: { node: nodeMap.get(channel.target.node)!, path: channel.target.path } });
  }

  const payload = Buffer.concat(chunks);
  const json = Buffer.from(JSON.stringify({
    asset: { version: '2.0', generator: 'Yuri3DEngine tools/convert-clips.ts' },
    extensionsUsed: ['VRMC_vrm_animation'],
    extensions: { VRMC_vrm_animation: { specVersion: '1.0', humanoid: { humanBones } } },
    scene: 0,
    scenes: [{ nodes: gltf.scenes[0]!.nodes.filter((index) => nodeMap.has(index)).map((index) => nodeMap.get(index)!) }],
    nodes,
    animations: [{ name: clip.name, samplers, channels }],
    accessors,
    bufferViews,
    buffers: [{ byteLength: payload.length }],
  }));
  const jsonPadded = Buffer.concat([json, Buffer.alloc((4 - (json.length % 4)) % 4, 0x20)]);
  const binPadded = Buffer.concat([payload, Buffer.alloc((4 - (payload.length % 4)) % 4, 0)]);
  const header = Buffer.alloc(20);
  header.writeUInt32LE(0x46546c67, 0);
  header.writeUInt32LE(2, 4);
  header.writeUInt32LE(12 + 8 + jsonPadded.length + 8 + binPadded.length, 8);
  header.writeUInt32LE(jsonPadded.length, 12);
  header.writeUInt32LE(0x4e4f534a, 16);
  const binHeader = Buffer.alloc(8);
  binHeader.writeUInt32LE(binPadded.length, 0);
  binHeader.writeUInt32LE(0x004e4942, 4);
  return Buffer.concat([header, jsonPadded, binHeader, binPadded]);
}

interface Source { id: string; [key: string]: unknown }
const assetsDir = resolve(projectDir, 'assets');
const sourcesPath = resolve(assetsDir, 'sources.json');
const sources = (JSON.parse(await readFile(sourcesPath, 'utf8')) as Source[]).filter((source) => !CLIPS.some((clip) => clip.id === source.id));

for (const spec of CLIPS) {
  const clip = clipOf(spec.name);
  let duration = 0;
  for (const channel of clip.channels) {
    const times = readFloats(clip.samplers[channel.sampler]!.input);
    duration = Math.max(duration, times[times.length - 1]!);
  }
  const stride = spec.measureStride ? measureStride(clip, duration) : null;
  const bytes = buildVrma(clip);
  await writeFile(resolve(assetsDir, 'runtime', spec.file), bytes);
  sources.push({
    id: spec.id,
    kind: 'vrma',
    file: `runtime/${spec.file}`,
    sha256: createHash('sha256').update(bytes).digest('hex'),
    source: `${SOURCE_URL} (AnimationLibrary_Godot_Standard.glb, clip ${spec.name}, sha256 ${SOURCE_SHA256})`,
    license: LICENSE,
    clip: {
      loop: spec.loop,
      durationSeconds: Number(duration.toFixed(4)),
      strideHipHeights: stride === null ? null : Number(stride.toFixed(4)),
      mask: 'fullBody',
      requiredBones: ['hips', 'leftUpperLeg', 'rightUpperLeg', 'leftLowerLeg', 'rightLowerLeg', 'leftFoot', 'rightFoot', 'leftUpperArm', 'rightUpperArm', 'spine', 'head'],
    },
  });
  console.log(`${spec.id}: ${spec.name}, ${duration.toFixed(2)} s, ${bytes.length} bytes${stride === null ? '' : `, stride ${stride.toFixed(2)} hip heights`}`);
}
await writeFile(sourcesPath, `${JSON.stringify(sources, null, 2)}\n`);
