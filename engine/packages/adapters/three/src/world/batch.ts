import * as THREE from 'three';

/**
 * One kind of mesh of every chunk in reach, such as all the roads, drawn as one batch. The batch is a
 * single draw call however many chunks it holds, and still skips each chunk that is out of view, in
 * the shadow passes too. Drawn one mesh a chunk, a city in view cost about 800 draws and most of a
 * frame on the page.
 *
 * A chunk's triangles are copied into a slot of the batch's buffers, and only that slot is sent to the
 * GPU. A chunk let go leaves its slot hidden, for the next chunk that fits in it. When nothing fits
 * and the buffers are full, the hidden slots are removed and the rest packed together, and only if
 * that frees too little do the buffers grow. Packing and growing send much of the batch again, so
 * they stall a frame; they happen while a world loads and, rarely, after a long way travelled.
 */

export interface ChunkBatchOptions {
  name: string;
  castShadow: boolean;
  receiveShadow: boolean;
  customDepthMaterial?: THREE.Material;
  renderOrder?: number;
  /** Optional starting capacity in chunks, to avoid resizing mid-load for known-count batches like terrain. */
  initialChunks?: number;
}

interface Slot {
  geometry: number;
  instance: number;
  vertices: number;
  indices: number;
  visible: boolean;
}

/** A free slot is taken only by a chunk at least this share of its size, so big slots are not spent on small chunks. */
const SLOT_FILL = 0.5;
const GROWTH = 1.5;

export class ChunkBatch {
  private mesh: THREE.BatchedMesh | null = null;
  private readonly parent: THREE.Object3D;
  private readonly material: THREE.Material;
  private readonly options: ChunkBatchOptions;
  private readonly used = new Map<string, Slot>();
  private readonly free: Slot[] = [];
  private vertexCapacity = 0;
  private indexCapacity = 0;

  constructor(parent: THREE.Object3D, material: THREE.Material, options: ChunkBatchOptions) {
    this.parent = parent;
    this.material = material;
    this.options = options;
  }

  /**
   * Puts a chunk's mesh in the batch, in place of any it had under this key. The geometry must have an
   * index and its bounds computed, and is only read: it is never sent to the GPU itself.
   */
  add(key: string, geometry: THREE.BufferGeometry, visible = true): void {
    this.remove(key);
    const vertices = geometry.getAttribute('position').count;
    const indices = geometry.getIndex()!.count;
    const mesh = this.mesh ?? this.create(vertices, indices);

    // The smallest hidden slot it fits, if the chunk would fill enough of it.
    let best = -1;
    this.free.forEach((slot, index) => {
      if (slot.vertices < vertices || slot.indices < indices) return;
      if (vertices < slot.vertices * SLOT_FILL && indices < slot.indices * SLOT_FILL) return;
      if (best < 0 || slot.vertices < this.free[best]!.vertices) best = index;
    });
    if (best >= 0) {
      const [slot] = this.free.splice(best, 1);
      mesh.setGeometryAt(slot!.geometry, geometry);
      mesh.setVisibleAt(slot!.instance, visible);
      slot!.visible = visible;
      this.used.set(key, slot!);
      return;
    }

    this.makeRoom(vertices, indices);
    const live = this.mesh!;
    const id = live.addGeometry(geometry);
    if (live.instanceCount >= live.maxInstanceCount) live.setInstanceCount(Math.ceil(live.maxInstanceCount * GROWTH));
    const instance = live.addInstance(id);
    if (!visible) live.setVisibleAt(instance, false);
    this.used.set(key, { geometry: id, instance, vertices, indices, visible });
  }

  /** Toggles whether a live entry is drawn, without freeing or re-uploading its geometry. */
  setVisible(key: string, visible: boolean): void {
    const slot = this.used.get(key);
    if (!slot || !this.mesh || slot.visible === visible) return;
    slot.visible = visible;
    this.mesh.setVisibleAt(slot.instance, visible);
  }

  has(key: string): boolean {
    return this.used.has(key);
  }

  /** Where a chunk's triangles are in the batch's buffers, and whether it is drawn: for tests. */
  rangeOf(key: string): { vertexStart: number; vertexCount: number; indexStart: number; indexCount: number; visible: boolean } | null {
    const slot = this.used.get(key);
    if (!slot || !this.mesh) return null;
    const range = this.mesh.getGeometryRangeAt(slot.geometry)!;
    return { vertexStart: range.vertexStart, vertexCount: range.vertexCount, indexStart: range.indexStart, indexCount: range.indexCount, visible: this.mesh.getVisibleAt(slot.instance) };
  }

  remove(key: string): void {
    const slot = this.used.get(key);
    if (!slot || !this.mesh) return;
    this.used.delete(key);
    if (slot.visible) {
      slot.visible = false;
      this.mesh.setVisibleAt(slot.instance, false);
    }
    this.free.push(slot);
  }

  dispose(): void {
    this.mesh?.removeFromParent();
    this.mesh?.dispose();
    this.mesh = null;
    this.used.clear();
    this.free.length = 0;
  }

  private create(vertices: number, indices: number): THREE.BatchedMesh {
    const chunks = this.options.initialChunks ?? 48;
    // Room for a few dozen chunks like the first, and never under 64k vertices, so the index is 32-bit from the start.
    this.vertexCapacity = Math.max(65536 * 2, vertices * chunks);
    this.indexCapacity = Math.max(65536 * 6, indices * chunks);
    const mesh = new THREE.BatchedMesh(Math.max(256, chunks), this.vertexCapacity, this.indexCapacity, this.material);
    mesh.name = this.options.name;
    mesh.castShadow = this.options.castShadow;
    mesh.receiveShadow = this.options.receiveShadow;
    if (this.options.customDepthMaterial) mesh.customDepthMaterial = this.options.customDepthMaterial;
    mesh.renderOrder = this.options.renderOrder ?? 0;
    // The batch is all around the camera; each chunk in it is culled on its own.
    mesh.frustumCulled = false;
    // Chunks are placed by their geometry, so the batch itself never moves.
    mesh.matrixAutoUpdate = false;
    this.parent.add(mesh);
    this.mesh = mesh;
    return mesh;
  }

  /** Makes the unused end of the buffers hold this much: by packing out the hidden slots, or by growing. */
  private makeRoom(vertices: number, indices: number): void {
    const mesh = this.mesh!;
    if (mesh.unusedVertexCount >= vertices && mesh.unusedIndexCount >= indices) return;
    let liveVertices = vertices;
    let liveIndices = indices;
    for (const slot of this.used.values()) {
      liveVertices += slot.vertices;
      liveIndices += slot.indices;
    }
    if (this.free.length) {
      for (const slot of this.free) mesh.deleteGeometry(slot.geometry);
      this.free.length = 0;
      // Packed only when that leaves a good margin, so it is not done again a few chunks later.
      if (liveVertices * GROWTH <= this.vertexCapacity && liveIndices * GROWTH <= this.indexCapacity) {
        mesh.optimize();
        return;
      }
    }
    this.vertexCapacity = Math.max(this.vertexCapacity, Math.ceil(liveVertices * GROWTH));
    this.indexCapacity = Math.max(this.indexCapacity, Math.ceil(liveIndices * GROWTH));
    mesh.optimize();
    mesh.setGeometrySize(this.vertexCapacity, this.indexCapacity);
  }
}
