import type { RoomVisibility } from './room-visibility.ts';
import * as THREE from 'three';

/** Where a scene's boxes and structure pieces wait while their batches are drawn: picking sees them, the camera does not. */
export const BATCHED_LAYER = 11;

interface Piece {
  mesh: THREE.Mesh;
  /** Where it is drawn, and where it casts its shadow from if it casts one. */
  drawn: { batch: THREE.BatchedMesh; instance: number }[];
  shown: boolean;
}

/**
 * A scene's boxes or structure pieces drawn as one batch for each look they share, one draw call each.
 *
 * Each piece has a material of its own, so the life-sim camera can fade the ones in its way, and
 * every one above knee height is transparent, so fading never recompiles a shader mid-frame. Drawn
 * that way, the high-rise's 315 pieces were 315 transparent draws with a material change each. The
 * other cameras fade nothing, so while the cutaway is off the batches are drawn in their place, opaque
 * and with 24 materials between them. The pieces stay where they are, on a layer the camera leaves
 * out, so picking and the cutaway work on them as before, and a piece hidden there is hidden in its
 * batch.
 *
 * Shadows do not need the looks, so every piece that casts one is also in a single batch that draws
 * only into shadow maps. Each batch costs a draw and the upload of its list of what is in view in
 * every shadow pass, and casting from the look batches cost 51 of them a frame in the high-rise.
 */
export class StaticBatches {
  private readonly root = new THREE.Group();
  private pieces: Piece[] = [];
  private materials: THREE.MeshStandardMaterial[] = [];
  private casterMaterials: THREE.Material[] = [];
  private casterBatches: THREE.BatchedMesh[] = [];
  private active = false;

  private readonly rooms?: RoomVisibility;
  private readonly camera?: THREE.Camera;

  constructor(parent: THREE.Object3D, name: string, rooms?: RoomVisibility, camera?: THREE.Camera) {
    this.rooms = rooms;
    this.camera = camera;
    this.root.name = name;
    this.root.visible = false;
    parent.add(this.root);
  }

  /** Batches these meshes, in place of those batched before. Meshes the batches cannot take are left to draw alone. */
  build(meshes: readonly THREE.Mesh[]): void {
    this.clear();
    const groups = new Map<string, THREE.Mesh[]>();
    for (const mesh of meshes) {
      const key = lookOf(mesh);
      if (key === null) continue;
      groups.set(key, [...(groups.get(key) ?? []), mesh]);
    }
    const drawn = new Map<THREE.Mesh, { batch: THREE.BatchedMesh; instance: number }[]>();
    for (const group of groups.values()) {
      const first = group[0]!;
      const look = first.material as THREE.MeshStandardMaterial;
      const material = new THREE.MeshStandardMaterial({
        color: look.color,
        roughness: look.roughness,
        metalness: look.metalness,
        map: look.map,
        emissive: look.emissive,
        emissiveIntensity: look.emissiveIntensity,
        emissiveMap: look.emissiveMap,
        side: look.side,
        polygonOffset: look.polygonOffset,
        polygonOffsetFactor: look.polygonOffsetFactor,
        polygonOffsetUnits: look.polygonOffsetUnits,
      });
      this.materials.push(material);
      let vertices = 0;
      let indices = 0;
      for (const mesh of group) {
        vertices += mesh.geometry.getAttribute('position').count;
        indices += mesh.geometry.getIndex()!.count;
      }
      const batch = new THREE.BatchedMesh(group.length, vertices, indices, material);
      batch.name = `${this.root.name}: ${look.name || look.color.getHexString()}`;
      batch.receiveShadow = first.receiveShadow;
      const bounds: THREE.Box3[] = [];
      for (const mesh of group) {
        mesh.updateWorldMatrix(true, false);
        const instance = batch.addInstance(batch.addGeometry(mesh.geometry));
        batch.setMatrixAt(instance, mesh.matrixWorld);
        bounds[instance] = new THREE.Box3().setFromObject(mesh);
        drawn.set(mesh, [{ batch, instance }]);
      }
      const rooms = this.rooms;
      if (rooms) batch.customSort = (items, camera) => {
        if (rooms.culling && camera === this.camera) {
          let kept = 0;
          for (const item of items) {
            // BatchedMesh's multi-draw list carries the instance index alongside its draw range.
            if (rooms.sees(bounds[(item as typeof item & { index: number }).index]!)) items[kept++] = item;
          }
          items.length = kept;
        }
        items.sort((a,b) => a.z - b.z);
      };
      this.root.add(batch);
    }
    // The shadow casters, by which side of them casts: positions only, drawn into no colour or depth in the view.
    const casters = new Map<THREE.Side, THREE.Mesh[]>();
    for (const mesh of drawn.keys()) {
      if (!mesh.castShadow) continue;
      const side = (mesh.material as THREE.Material).side;
      casters.set(side, [...(casters.get(side) ?? []), mesh]);
    }
    for (const [side, group] of casters) {
      let vertices = 0;
      let indices = 0;
      for (const mesh of group) {
        vertices += mesh.geometry.getAttribute('position').count;
        indices += mesh.geometry.getIndex()!.count;
      }
      const material = new THREE.MeshBasicMaterial({ side, colorWrite: false, depthWrite: false });
      const depth = new THREE.MeshDepthMaterial({ side });
      this.casterMaterials.push(material, depth);
      const batch = new THREE.BatchedMesh(group.length, vertices, indices, material);
      batch.name = `${this.root.name}: shadows`;
      batch.visible = false;
      this.casterBatches.push(batch);
      batch.castShadow = true;
      // Its own, so the shared depth material is not switched between batched and single meshes in every shadow pass.
      batch.customDepthMaterial = depth;
      for (const mesh of group) {
        const shape = new THREE.BufferGeometry();
        shape.setAttribute('position', mesh.geometry.getAttribute('position'));
        shape.setIndex(mesh.geometry.getIndex());
        shape.boundingSphere = mesh.geometry.boundingSphere;
        const instance = batch.addInstance(batch.addGeometry(shape));
        batch.setMatrixAt(instance, mesh.matrixWorld);
        drawn.get(mesh)!.push({ batch, instance });
      }
      this.root.add(batch);
    }
    for (const [mesh, where] of drawn) this.pieces.push({ mesh, drawn: where, shown: true });
    // The batches carry their pieces' places in their instances, so they never move themselves.
    freezeTransforms(this.root);
    if (this.active) for (const piece of this.pieces) moveToBatchedLayer(piece.mesh, true);
    this.sync();
  }

  /** Draws the batches in place of the pieces, or the pieces again. */
  setActive(active: boolean): void {
    if (active === this.active) return;
    this.active = active;
    this.root.visible = active;
    for (const piece of this.pieces) moveToBatchedLayer(piece.mesh, active);
    this.sync();
  }

  /** Hides in its batch each piece hidden itself, or under a hidden group, such as an opened door or the ceilings. */
  sync(): void {
    if (!this.active) return;
    for (const piece of this.pieces) {
      const shown = shownInScene(piece.mesh);
      if (shown === piece.shown) continue;
      piece.shown = shown;
      for (const { batch, instance } of piece.drawn) batch.setVisibleAt(instance, shown);
    }
  }

  /** Only the native static shadow traversal needs these meshes in its draw list. */
  showCasters(show: boolean): void {
    for (const batch of this.casterBatches) batch.visible = show;
  }

  /** The batches' own materials, for a change of art profile to recompile. */
  forEachMaterial(visit: (material: THREE.Material) => void): void {
    for (const material of this.materials) visit(material);
  }

  dispose(): void {
    this.clear();
    this.root.removeFromParent();
  }

  private clear(): void {
    for (const piece of this.pieces) moveToBatchedLayer(piece.mesh, false);
    for (const batch of [...this.root.children] as THREE.BatchedMesh[]) {
      batch.removeFromParent();
      batch.dispose();
    }
    for (const material of [...this.materials, ...this.casterMaterials]) material.dispose();
    this.pieces = [];
    this.materials = [];
    this.casterMaterials = [];
    this.casterBatches = [];
  }
}

/**
 * Stops three.js recomposing the matrices of objects that never move once placed. With
 * `matrixAutoUpdate` on, every render rebuilt each one's matrix from its position, rotation and scale
 * and multiplied its world matrix again. In the New York tower that was about 850 boxes, structure
 * pieces and models, 2 ms of a frame whose budget is 16.7. Their matrices are brought up to date once
 * here. Hiding, fading and layers still work; anything that later moves a frozen object must call its
 * `updateMatrix()`.
 */
export function freezeTransforms(root: THREE.Object3D): void {
  root.traverse((object) => {
    if (!object.matrixAutoUpdate) return;
    object.updateMatrix();
    object.matrixAutoUpdate = false;
  });
  root.updateWorldMatrix(true, true);
}

/** What a mesh looks like, as far as a batch shares it, or null if it cannot be batched. */
function lookOf(mesh: THREE.Mesh): string | null {
  const material = mesh.material as THREE.MeshStandardMaterial;
  if (Array.isArray(mesh.material) || !material.isMeshStandardMaterial || !mesh.geometry.getIndex()) return null;
  return [
    material.color.getHexString(),
    material.roughness,
    material.metalness,
    material.map?.uuid ?? '',
    material.emissive.getHexString(),
    material.emissiveIntensity,
    material.emissiveMap?.uuid ?? '',
    material.side,
    material.polygonOffset ? `${material.polygonOffsetFactor},${material.polygonOffsetUnits}` : '',
    mesh.receiveShadow,
    Object.keys(mesh.geometry.attributes).sort().join(','),
  ].join('|');
}

function moveToBatchedLayer(mesh: THREE.Mesh, batched: boolean): void {
  if (batched) {
    mesh.layers.disable(0);
    mesh.layers.enable(BATCHED_LAYER);
  } else {
    mesh.layers.enable(0);
    mesh.layers.disable(BATCHED_LAYER);
  }
}

function shownInScene(object: THREE.Object3D): boolean {
  for (let at: THREE.Object3D | null = object; at; at = at.parent) if (!at.visible) return false;
  return true;
}
