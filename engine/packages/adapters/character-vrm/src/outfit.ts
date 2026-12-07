import type { VRM, VRMHumanBoneName } from '@pixiv/three-vrm';
import { partGroups, type Outfit } from '@yuri3d/schema';
import * as THREE from 'three';

/**
 * Taking parts off a character and putting other characters' parts on it. A part is one material,
 * named as in the file. A borrowed part keeps its own shape and is moved with this character's
 * bones: each of its vertices follows the bone it followed before, shifted by how far that bone sits
 * from where the other character's did. Models with VRoid's bone names fit each other closely; others
 * fit by their humanoid bones.
 */

export interface BorrowedParts {
  /** The model the parts come from. */
  url: string;
  parts: readonly string[];
}

export interface OutfitLoadOptions {
  hide?: readonly string[];
  wear?: readonly BorrowedParts[];
}

/**
 * Turns an outfit as data into load options: the other models' URLs, with their parts together.
 * A model the view cannot find is reported and left out.
 */
export function outfitOptions(outfit: Outfit | undefined, urlOf: (asset: string) => string | undefined, report: (line: string) => void = () => {}): { outfit?: OutfitLoadOptions } {
  if (!outfit || (!outfit.hide?.length && !outfit.wear?.length)) return {};
  const wear = new Map<string, string[]>();
  for (const worn of outfit.wear ?? []) {
    const url = urlOf(worn.asset);
    if (!url) {
      report(`outfit: no model ${worn.asset} to borrow ${worn.part} from`);
      continue;
    }
    wear.set(url, [...(wear.get(url) ?? []), worn.part]);
  }
  return { outfit: { hide: outfit.hide ?? [], wear: [...wear].map(([url, parts]) => ({ url, parts })) } };
}

const materialsOf = (mesh: THREE.Mesh): THREE.Material[] => (Array.isArray(mesh.material) ? mesh.material : [mesh.material]);

/** The part a mesh draws: its surface material's name, without the outline's suffix. */
export const partOf = (mesh: THREE.Mesh): string => (materialsOf(mesh)[0]?.name ?? '').replace(/ \(Outline\)$/, '');

const meshesOf = (root: THREE.Object3D): THREE.Mesh[] => {
  const meshes: THREE.Mesh[] = [];
  root.traverse((object) => {
    if ((object as THREE.Mesh).isMesh) meshes.push(object as THREE.Mesh);
  });
  return meshes;
};

/** Removes the meshes drawing these parts. Returns the parts it found. */
export function hideParts(scene: THREE.Object3D, hide: readonly string[]): Set<string> {
  const wanted = new Set(hide);
  const found = new Set<string>();
  for (const mesh of meshesOf(scene)) {
    const part = partOf(mesh);
    if (!wanted.has(part)) continue;
    found.add(part);
    mesh.removeFromParent();
    mesh.geometry.dispose();
  }
  return found;
}

const scratchMatrix = new THREE.Matrix4();
const skin = new THREE.Matrix4();
const position = new THREE.Vector3();
const normal = new THREE.Vector3();
const normalMatrix = new THREE.Matrix3();

/** The vertex positions and normals a skinned mesh has in its current pose, in world space. */
function posedGeometry(mesh: THREE.SkinnedMesh): THREE.BufferGeometry {
  const geometry = mesh.geometry.clone();
  geometry.morphAttributes = {};
  geometry.morphTargetsRelative = false;
  const positions = geometry.getAttribute('position') as THREE.BufferAttribute;
  const normals = geometry.getAttribute('normal') as THREE.BufferAttribute | undefined;
  const indices = geometry.getAttribute('skinIndex');
  const weights = geometry.getAttribute('skinWeight');
  const { bones, boneInverses } = mesh.skeleton;
  for (let vertex = 0; vertex < positions.count; vertex++) {
    skin.set(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0);
    for (let k = 0; k < 4; k++) {
      const weight = weights.getComponent(vertex, k);
      if (weight === 0) continue;
      const bone = indices.getComponent(vertex, k);
      scratchMatrix.multiplyMatrices(bones[bone]!.matrixWorld, boneInverses[bone]!);
      for (let e = 0; e < 16; e++) skin.elements[e]! += scratchMatrix.elements[e]! * weight;
    }
    // The same order as three's skinning shader, then the mesh's own world matrix.
    skin.premultiply(mesh.bindMatrixInverse).multiply(mesh.bindMatrix).premultiply(mesh.matrixWorld);
    position.fromBufferAttribute(positions, vertex).applyMatrix4(skin);
    positions.setXYZ(vertex, position.x, position.y, position.z);
    if (normals) {
      normalMatrix.getNormalMatrix(skin);
      normal.fromBufferAttribute(normals, vertex).applyMatrix3(normalMatrix).normalize();
      normals.setXYZ(vertex, normal.x, normal.y, normal.z);
    }
  }
  geometry.computeBoundingSphere();
  return geometry;
}

/** A bone of the wearer for each bone of the other model, and the bone of the other model it matched. */
function boneMatcher(wearer: VRM, from: VRM): (bone: THREE.Bone) => { wearer: THREE.Object3D; matched: THREE.Object3D } {
  const byName = new Map<string, THREE.Object3D>();
  wearer.scene.traverse((object) => {
    if ((object as THREE.Bone).isBone && !byName.has(object.name)) byName.set(object.name, object);
  });
  const humanName = new Map<THREE.Object3D, VRMHumanBoneName>();
  for (const [name, bone] of Object.entries(from.humanoid.rawHumanBones)) {
    if (bone?.node) humanName.set(bone.node, name as VRMHumanBoneName);
  }
  const hips = wearer.humanoid.getRawBoneNode('hips') ?? wearer.scene;
  return (bone) => {
    for (let at: THREE.Object3D | null = bone; at; at = at.parent) {
      const human = humanName.get(at);
      const viaHumanoid = human ? wearer.humanoid.getRawBoneNode(human) : null;
      if (viaHumanoid) return { wearer: viaHumanoid, matched: at };
      const viaName = byName.get(at.name);
      if (viaName) return { wearer: viaName, matched: at };
    }
    return { wearer: hips, matched: from.humanoid.getRawBoneNode('hips') ?? from.scene };
  };
}

/** How far a borrowed part is kept outside the wearer's skin. */
const CLEARANCE = 0.006;
/** How far a part may be pushed out, so a garment cut close to a different body is fixed but a cape is left alone. */
const MOST_PUSH = 0.1;
/** How far to one side a point of skin may be and still count as under a point of the garment. */
const UNDER = 0.025;
const CELL = 0.04;

/** The wearer's skin at rest, in its scene's space: points and their outward normals, by grid cell. */
function skinOf(wearer: VRM, toWearer: THREE.Matrix4): Map<string, { point: THREE.Vector3; normal: THREE.Vector3 }[]> {
  const meshes = meshesOf(wearer.scene).filter((mesh) => (mesh as THREE.SkinnedMesh).isSkinnedMesh) as THREE.SkinnedMesh[];
  const body = new Set(partGroups(meshes.map(partOf)).filter((group) => group.kind === 'body').flatMap((group) => group.parts));
  const cells = new Map<string, { point: THREE.Vector3; normal: THREE.Vector3 }[]>();
  const normalToWearer = new THREE.Matrix3().getNormalMatrix(toWearer);
  for (const mesh of meshes) {
    if (!body.has(partOf(mesh))) continue;
    const posed = posedGeometry(mesh);
    const positions = posed.getAttribute('position');
    const normals = posed.getAttribute('normal');
    if (!normals) continue;
    for (let i = 0; i < positions.count; i++) {
      const point = new THREE.Vector3().fromBufferAttribute(positions, i).applyMatrix4(toWearer);
      const normal = new THREE.Vector3().fromBufferAttribute(normals, i).applyMatrix3(normalToWearer).normalize();
      const key = `${Math.floor(point.x / CELL)},${Math.floor(point.y / CELL)},${Math.floor(point.z / CELL)}`;
      const cell = cells.get(key);
      if (cell) cell.push({ point, normal });
      else cells.set(key, [{ point, normal }]);
    }
    posed.dispose();
  }
  return cells;
}

const offset = new THREE.Vector3();
const vertex = new THREE.Vector3();

/**
 * Moves a borrowed part's vertices out of the wearer's skin, along the skin's normal. A garment made
 * for a slimmer body would otherwise have the wearer's body showing through it.
 */
function clearOfSkin(geometry: THREE.BufferGeometry, skin: Map<string, { point: THREE.Vector3; normal: THREE.Vector3 }[]>): void {
  const positions = geometry.getAttribute('position') as THREE.BufferAttribute;
  for (let i = 0; i < positions.count; i++) {
    vertex.fromBufferAttribute(positions, i);
    const [cx, cy, cz] = [Math.floor(vertex.x / CELL), Math.floor(vertex.y / CELL), Math.floor(vertex.z / CELL)];
    let nearest: { point: THREE.Vector3; normal: THREE.Vector3 } | null = null;
    let nearestDistance = Infinity;
    for (let dx = -1; dx <= 1; dx++) {
      for (let dy = -1; dy <= 1; dy++) {
        for (let dz = -1; dz <= 1; dz++) {
          for (const candidate of skin.get(`${cx + dx},${cy + dy},${cz + dz}`) ?? []) {
            const distance = candidate.point.distanceToSquared(vertex);
            if (distance < nearestDistance) {
              nearest = candidate;
              nearestDistance = distance;
            }
          }
        }
      }
    }
    if (!nearest) continue;
    offset.subVectors(vertex, nearest.point);
    const along = offset.dot(nearest.normal);
    const aside = Math.sqrt(Math.max(0, offset.lengthSq() - along * along));
    // A point already under the skin is pushed out whatever is beside it; one just outside only if the skin is under it.
    if (along >= CLEARANCE || (along >= 0 && aside > UNDER) || CLEARANCE - along > MOST_PUSH) continue;
    vertex.addScaledVector(nearest.normal, CLEARANCE - along);
    positions.setXYZ(i, vertex.x, vertex.y, vertex.z);
  }
  positions.needsUpdate = true;
  geometry.computeBoundingSphere();
}

/** A borrowed part's positions where its bones draw it now, in its parent's space; with its faces. */
function drawnGeometry(mesh: THREE.SkinnedMesh): THREE.BufferGeometry {
  const positions = mesh.geometry.getAttribute('position');
  const drawn = new Float32Array(positions.count * 3);
  for (let i = 0; i < positions.count; i++) {
    mesh.applyBoneTransform(i, vertex.fromBufferAttribute(positions, i));
    drawn.set([vertex.x, vertex.y, vertex.z], i * 3);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(drawn, 3));
  const index = mesh.geometry.getIndex();
  if (index) geometry.setIndex(index);
  return geometry;
}

const wearerQuaternion = new THREE.Quaternion();
const matchedPosition = new THREE.Vector3();
const unitScale = new THREE.Vector3(1, 1, 1);

/**
 * Puts parts of `from` on `wearer`. Both must be at rest and face the same way, as after
 * `VRMUtils.rotateVRM0`. Returns the new meshes and the parts it found.
 */
export function fitParts(wearer: VRM, from: VRM, parts: readonly string[]): { meshes: THREE.SkinnedMesh[]; found: Set<string> } {
  const wanted = new Set(parts);
  const found = new Set<string>();
  const meshes: THREE.SkinnedMesh[] = [];
  wearer.scene.updateMatrixWorld(true);
  from.scene.updateMatrixWorld(true);
  const match = boneMatcher(wearer, from);
  const toWearer = wearer.scene.matrixWorld.clone().invert();
  let skin: ReturnType<typeof skinOf> | null = null;
  // Parts skinned to the same donor bones get the same wearer bones and inverses, so they share one
  // skeleton: three.js computes bone matrices once a frame per skeleton object, not per mesh.
  const skeletons = new Map<string, THREE.Skeleton>();
  for (const source of meshesOf(from.scene)) {
    const part = partOf(source);
    const skinned = source as THREE.SkinnedMesh;
    if (!wanted.has(part) || !skinned.isSkinnedMesh) continue;
    found.add(part);
    const geometry = posedGeometry(skinned);
    geometry.applyMatrix4(toWearer);
    const key = skinned.skeleton.bones.map((bone) => bone.uuid).join();
    let skeleton = skeletons.get(key);
    if (!skeleton) {
      const bones: THREE.Bone[] = [];
      const inverses: THREE.Matrix4[] = [];
      for (const bone of skinned.skeleton.bones) {
        const { wearer: target, matched } = match(bone);
        // A vertex keeps its offset from the matched bone, measured in the wearer's bone orientation.
        target.getWorldQuaternion(wearerQuaternion);
        matched.getWorldPosition(matchedPosition);
        bones.push(target as THREE.Bone);
        inverses.push(new THREE.Matrix4().compose(matchedPosition, wearerQuaternion, unitScale).invert());
      }
      skeleton = new THREE.Skeleton(bones, inverses);
      skeletons.set(key, skeleton);
    }
    // Its own materials, so disposing one wearer leaves the other model and other wearers drawing.
    const material = Array.isArray(skinned.material) ? skinned.material.map((each) => each.clone()) : skinned.material.clone();
    const mesh = new THREE.SkinnedMesh(geometry, material);
    mesh.name = `worn ${part}`;
    mesh.castShadow = true;
    mesh.frustumCulled = false;
    mesh.renderOrder = skinned.renderOrder;
    wearer.scene.add(mesh);
    mesh.updateMatrixWorld(true);
    mesh.bind(skeleton, mesh.matrixWorld);
    // The part is still shaped for the other body until its bones move it, so the skin is compared
    // with where it is drawn. Its bones only move it, never turn it, so a push there is the same push here.
    skin ??= skinOf(wearer, toWearer);
    const drawn = drawnGeometry(mesh);
    const before = drawn.getAttribute('position').clone();
    // On a curved body, a point pushed clear of one point of skin can be inside the next.
    for (let pass = 0; pass < 3; pass++) clearOfSkin(drawn, skin);
    const stored = geometry.getAttribute('position') as THREE.BufferAttribute;
    const pushed = drawn.getAttribute('position');
    for (let i = 0; i < stored.count; i++) {
      stored.setXYZ(i, stored.getX(i) + pushed.getX(i) - before.getX(i), stored.getY(i) + pushed.getY(i) - before.getY(i), stored.getZ(i) + pushed.getZ(i) - before.getZ(i));
    }
    stored.needsUpdate = true;
    geometry.computeBoundingSphere();
    meshes.push(mesh);
  }
  // In first person, borrowed hair or a hat must leave the camera's view like the wearer's own head.
  if (wearer.firstPerson && meshes.length) wearer.firstPerson.meshAnnotations.push({ meshes, type: 'auto' });
  return { meshes, found };
}

/**
 * How far outside the skin a borrowed part may be for the skin under it to count as covered, and how
 * far inside: a garment cut for a smaller chest lies inside a larger one, which would bulge through it.
 */
const COVER_OUTSIDE = 0.05;
const COVER_INSIDE = 0.035;
const COVER_ASIDE = 0.03;

/**
 * Stops drawing the wearer's skin where borrowed parts cover it, as VRoid does under a model's own
 * clothes. A garment made for a slimmer body has large faces the skin would bulge through between
 * its points. Only triangles with all three corners covered go. Returns how many went.
 */
export function hideCoveredSkin(wearer: VRM, borrowed: readonly THREE.SkinnedMesh[]): number {
  if (!borrowed.length) return 0;
  wearer.scene.updateMatrixWorld(true);
  const toWearer = wearer.scene.matrixWorld.clone().invert();
  const normalToWearer = new THREE.Matrix3().getNormalMatrix(toWearer);
  // Where the borrowed parts are drawn: their corners and the middles of their faces.
  const cover = new Map<string, THREE.Vector3[]>();
  const keyOf = (point: THREE.Vector3) => `${Math.floor(point.x / CELL)},${Math.floor(point.y / CELL)},${Math.floor(point.z / CELL)}`;
  const addCover = (point: THREE.Vector3) => {
    const key = keyOf(point);
    const cell = cover.get(key);
    if (cell) cell.push(point);
    else cover.set(key, [point]);
  };
  for (const mesh of borrowed) {
    mesh.skeleton.update();
    const positions = drawnGeometry(mesh).getAttribute('position');
    const corner = (i: number) => new THREE.Vector3().fromBufferAttribute(positions, i);
    for (let i = 0; i < positions.count; i++) addCover(corner(i));
    const index = mesh.geometry.getIndex();
    if (index) {
      for (let i = 0; i + 2 < index.count; i += 3) {
        addCover(corner(index.getX(i)).add(corner(index.getX(i + 1))).add(corner(index.getX(i + 2))).divideScalar(3));
      }
    }
  }

  const skinMeshes = meshesOf(wearer.scene).filter((mesh) => (mesh as THREE.SkinnedMesh).isSkinnedMesh && !borrowed.includes(mesh as THREE.SkinnedMesh)) as THREE.SkinnedMesh[];
  const body = new Set(partGroups(skinMeshes.map(partOf)).filter((group) => group.kind === 'body').flatMap((group) => group.parts));
  let removed = 0;
  for (const mesh of skinMeshes) {
    const index = mesh.geometry.getIndex();
    if (!body.has(partOf(mesh)) || !index) continue;
    // Outline materials draw the same triangles as a second group; any other split is left alone.
    if (mesh.geometry.groups.some((group) => group.start !== 0 || group.count < index.count)) continue;
    const posed = posedGeometry(mesh);
    const positions = posed.getAttribute('position');
    const normals = posed.getAttribute('normal');
    if (!normals) continue;
    const covered = new Uint8Array(positions.count);
    const point = new THREE.Vector3();
    const normal = new THREE.Vector3();
    for (let i = 0; i < positions.count; i++) {
      point.fromBufferAttribute(positions, i).applyMatrix4(toWearer);
      normal.fromBufferAttribute(normals, i).applyMatrix3(normalToWearer).normalize();
      const [cx, cy, cz] = [Math.floor(point.x / CELL), Math.floor(point.y / CELL), Math.floor(point.z / CELL)];
      search: for (let dx = -1; dx <= 1; dx++) {
        for (let dy = -1; dy <= 1; dy++) {
          for (let dz = -1; dz <= 1; dz++) {
            for (const candidate of cover.get(`${cx + dx},${cy + dy},${cz + dz}`) ?? []) {
              offset.subVectors(candidate, point);
              const along = offset.dot(normal);
              if (along < -COVER_INSIDE || along > COVER_OUTSIDE) continue;
              if (offset.lengthSq() - along * along > COVER_ASIDE * COVER_ASIDE) continue;
              covered[i] = 1;
              break search;
            }
          }
        }
      }
    }
    posed.dispose();
    const kept: number[] = [];
    for (let i = 0; i + 2 < index.count; i += 3) {
      const [a, b, c] = [index.getX(i), index.getX(i + 1), index.getX(i + 2)];
      if (covered[a] && covered[b] && covered[c]) removed += 1;
      else kept.push(a, b, c);
    }
    if (kept.length === index.count) continue;
    mesh.geometry.setIndex(kept);
    for (const group of mesh.geometry.groups) group.count = kept.length;
  }
  return removed;
}

export { meshesOf };
