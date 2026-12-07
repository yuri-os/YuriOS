import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { VrmLibrary } from '@yuri3d/adapter-character-vrm';
import type { AssetManifest } from '@yuri3d/schema';
import * as THREE from 'three';

export const FIXTURE_ORIGIN = 'http://fixture.invalid/';
let installed = false;

/** Lets the real loaders run in Node. Geometry and bones are real; only image decoding is skipped. */
export function installBrowserStubs(projectDir: string): void {
  if (installed) return;
  installed = true;
  const realFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    if (!url.startsWith(FIXTURE_ORIGIN)) return realFetch(input, init);
    return new Response(await readFile(resolve(projectDir, url.slice(FIXTURE_ORIGIN.length))));
  }) as typeof fetch;
  (globalThis as unknown as { createImageBitmap: unknown }).createImageBitmap = async () => ({ width: 1, height: 1, close() {} });
  (globalThis as unknown as { self: unknown }).self = globalThis;
  (globalThis as unknown as { ProgressEvent: unknown }).ProgressEvent = class extends Event {};
}

export interface GroundRow {
  state: 'idle' | 'walk' | 'run';
  /** Height of the lower foot's sole. Near 0 means something is on the ground. */
  lowestMin: number;
  lowestMax: number;
  /** Average height of each foot's sole. */
  leftMean: number;
  rightMean: number;
  /** How far an ankle moves over the state, measured on the bone so vertices cannot jump. */
  ankleTravelY: number;
  ankleTravelXZ: number;
  /** While a foot is planted, its average speed over the ground in m/s. 0 means no skating. */
  plantedSlip: number;
  /** The same motion along the direction of travel. Negative means the foot drifts backward. */
  plantedDrift: number;
  /** Average height of the ankle above its height in the bind pose. Above 0 with a sole on the ground means a raised heel. */
  ankleLift: number;
}

const STATES = [
  { state: 'idle', speed: 0, mode: 'idle', seconds: 6 },
  { state: 'walk', speed: 1.4, mode: 'walk', seconds: 3 },
  { state: 'run', speed: 3.2, mode: 'run', seconds: 3 },
] as const;
const FRAME = 1 / 60;
const SAMPLE_EVERY = 4;
/** A sole this close to the ground counts as planted. */
const PLANTED_HEIGHT = 0.02;

export async function measureGroundContact(projectDir: string, manifest: AssetManifest, assetId: string): Promise<GroundRow[]> {
  installBrowserStubs(projectDir);
  const entry = (id: string) => manifest.assets.find((asset) => asset.id === id)!;
  const url = (id: string) => `${FIXTURE_ORIGIN}${entry(id).uri}`;
  const library = new VrmLibrary();
  const body = await library.load({
    url: url(assetId),
    actorId: `measure-${assetId}`,
    footOffset: entry(assetId).character!.footOffset,
    idleClipUrl: url('clip.idle'),
    walkClip: { url: url('clip.walk'), strideHipHeights: entry('clip.walk').clip!.strideHipHeights! },
    runClip: { url: url('clip.run'), strideHipHeights: entry('clip.run').clip!.strideHipHeights! },
  });

  const humanoid = body.vrm.humanoid;
  const footBones = {
    left: new Set([humanoid.getRawBoneNode('leftFoot'), humanoid.getRawBoneNode('leftToes')]),
    right: new Set([humanoid.getRawBoneNode('rightFoot'), humanoid.getRawBoneNode('rightToes')]),
  };
  const ankles = { left: humanoid.getRawBoneNode('leftFoot')!, right: humanoid.getRawBoneNode('rightFoot')! };

  const soles: { mesh: THREE.SkinnedMesh; left: number[]; right: number[] }[] = [];
  const vertex = new THREE.Vector3();
  body.root.traverse((object) => {
    const mesh = object as THREE.SkinnedMesh;
    if (!mesh.isSkinnedMesh) return;
    const skinIndex = mesh.geometry.getAttribute('skinIndex');
    const skinWeight = mesh.geometry.getAttribute('skinWeight');
    const left: number[] = [];
    const right: number[] = [];
    for (let i = 0; i < skinIndex.count; i++) {
      let best = 0;
      let bone = -1;
      for (let k = 0; k < 4; k++) {
        const weight = skinWeight.getComponent(i, k);
        if (weight > best) {
          best = weight;
          bone = skinIndex.getComponent(i, k);
        }
      }
      const node = mesh.skeleton.bones[bone];
      if (node && footBones.left.has(node)) left.push(i);
      else if (node && footBones.right.has(node)) right.push(i);
    }
    if (left.length || right.length) soles.push({ mesh, left, right });
  });

  // The bind pose has flat feet, so this is the ankle height for a foot lying flat on the ground.
  const bindAnkleY = (bone: THREE.Object3D): number => {
    const { mesh } = soles[0]!;
    const index = mesh.skeleton.bones.indexOf(bone as THREE.Bone);
    const bind = mesh.skeleton.boneInverses[index]!.clone().invert().premultiply(mesh.bindMatrix.clone().invert());
    return new THREE.Vector3().setFromMatrixPosition(bind).y - entry(assetId).character!.footOffset;
  };
  const flatAnkle = { left: bindAnkleY(ankles.left), right: bindAnkleY(ankles.right) };

  const sample = () => {
    body.root.updateMatrixWorld(true);
    let left = Infinity;
    let right = Infinity;
    for (const { mesh, left: leftVertices, right: rightVertices } of soles) {
      mesh.skeleton.update();
      for (const i of leftVertices) {
        mesh.getVertexPosition(i, vertex);
        left = Math.min(left, vertex.applyMatrix4(mesh.matrixWorld).y);
      }
      for (const i of rightVertices) {
        mesh.getVertexPosition(i, vertex);
        right = Math.min(right, vertex.applyMatrix4(mesh.matrixWorld).y);
      }
    }
    return { z: body.root.position.z, left, right, leftAnkle: ankles.left.getWorldPosition(new THREE.Vector3()), rightAnkle: ankles.right.getWorldPosition(new THREE.Vector3()) };
  };

  const rows: GroundRow[] = [];
  for (const { state, speed, mode, seconds } of STATES) {
    const samples: ReturnType<typeof sample>[] = [];
    const settle = 60;
    const frames = settle + Math.round(seconds / FRAME);
    let z = 0;
    for (let frame = 0; frame < frames; frame++) {
      z += speed * FRAME; // moves as the simulation would, so slip is measured over the ground
      body.update({ position: [0, 0, z], yaw: 0, speed, mode }, FRAME);
      if (frame >= settle && frame % SAMPLE_EVERY === 0) samples.push(sample());
    }
    const average = (values: number[]) => values.reduce((a, b) => a + b, 0) / Math.max(1, values.length);
    const range = (values: number[]) => Math.max(...values) - Math.min(...values);
    const low = samples.map((row) => Math.min(row.left, row.right));
    // Relative to the moving root, because a walking ankle is meant to cover ground.
    const travel = (pick: 'leftAnkle' | 'rightAnkle') => ({
      y: range(samples.map((row) => row[pick].y)),
      xz: Math.hypot(range(samples.map((row) => row[pick].x)), range(samples.map((row) => row[pick].z - row.z))),
    });
    const slips: number[] = [];
    const drifts: number[] = [];
    const step = FRAME * SAMPLE_EVERY;
    for (let i = 1; i < samples.length; i++) {
      for (const [sole, ankle] of [['left', 'leftAnkle'], ['right', 'rightAnkle']] as const) {
        if (samples[i]![sole] > PLANTED_HEIGHT || samples[i - 1]![sole] > PLANTED_HEIGHT) continue;
        const dz = (samples[i]![ankle].z - samples[i - 1]![ankle].z) / step;
        const dx = (samples[i]![ankle].x - samples[i - 1]![ankle].x) / step;
        slips.push(Math.hypot(dx, dz));
        drifts.push(dz);
      }
    }
    rows.push({
      state,
      lowestMin: Math.min(...low),
      lowestMax: Math.max(...low),
      leftMean: average(samples.map((row) => row.left)),
      rightMean: average(samples.map((row) => row.right)),
      ankleTravelY: Math.max(travel('leftAnkle').y, travel('rightAnkle').y),
      ankleTravelXZ: Math.max(travel('leftAnkle').xz, travel('rightAnkle').xz),
      plantedSlip: average(slips),
      plantedDrift: average(drifts),
      ankleLift: average(samples.flatMap((row) => [
        ...(row.left <= PLANTED_HEIGHT ? [row.leftAnkle.y - flatAnkle.left] : []),
        ...(row.right <= PLANTED_HEIGHT ? [row.rightAnkle.y - flatAnkle.right] : []),
      ])),
    });
  }
  body.dispose();
  return rows;
}
