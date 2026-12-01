import * as THREE from 'three';
import { describe, expect, it, vi } from 'vitest';
import { ChunkBatch } from './batch.ts';

/** A strip of triangles whose every vertex says which chunk and vertex it is. */
function chunkGeometry(id: number, vertices: number): THREE.BufferGeometry {
  const positions = new Float32Array(vertices * 3);
  const tag = new Float32Array(vertices);
  for (let i = 0; i < vertices; i++) {
    positions.set([id * 1000 + i, id, i % 7], i * 3);
    tag[i] = id;
  }
  const indices: number[] = [];
  for (let i = 0; i + 2 < vertices; i++) indices.push(i, i + 1, i + 2);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute('tag', new THREE.BufferAttribute(tag, 1));
  geometry.setIndex(new THREE.BufferAttribute(new Uint32Array(indices), 1));
  geometry.computeBoundingSphere();
  geometry.computeBoundingBox();
  return geometry;
}

/** Checks that every chunk in the batch still has its own triangles, pointing at its own vertices. */
function expectIntact(batch: ChunkBatch, parent: THREE.Object3D, live: Map<string, { id: number; vertices: number }>): void {
  const mesh = parent.children[0] as THREE.BatchedMesh;
  const position = mesh.geometry.getAttribute('position');
  const tag = mesh.geometry.getAttribute('tag');
  const index = mesh.geometry.getIndex()!;
  const wrong: string[] = [];
  for (const [key, { id, vertices }] of live) {
    const range = batch.rangeOf(key);
    if (!range || !range.visible || range.vertexCount !== vertices || range.indexCount !== Math.max(0, vertices - 2) * 3) {
      wrong.push(`${key}: range ${JSON.stringify(range)}`);
      continue;
    }
    for (let i = 0; i < vertices; i++) {
      if (position.getX(range.vertexStart + i) !== id * 1000 + i || tag.getX(range.vertexStart + i) !== id) {
        wrong.push(`${key}: vertex ${i}`);
        break;
      }
    }
    for (let i = 0; i < range.indexCount; i++) {
      if (index.getX(range.indexStart + i) - range.vertexStart !== Math.floor(i / 3) + (i % 3)) {
        wrong.push(`${key}: index ${i}`);
        break;
      }
    }
  }
  expect(wrong).toEqual([]);
}

describe('chunk batch', () => {
  it('draws added chunks and hides one let go', () => {
    const parent = new THREE.Group();
    const batch = new ChunkBatch(parent, new THREE.MeshBasicMaterial(), { name: 'test', castShadow: false, receiveShadow: false });
    batch.add('a', chunkGeometry(1, 30));
    batch.add('b', chunkGeometry(2, 50));
    expect(parent.children).toHaveLength(1);
    expectIntact(batch, parent, new Map([['a', { id: 1, vertices: 30 }], ['b', { id: 2, vertices: 50 }]]));
    batch.remove('a');
    expect(batch.rangeOf('a')).toBeNull();
    batch.dispose();
    expect(parent.children).toHaveLength(0);
  });

  it('puts a chunk in the slot one let go, when it fits', () => {
    const parent = new THREE.Group();
    const batch = new ChunkBatch(parent, new THREE.MeshBasicMaterial(), { name: 'test', castShadow: false, receiveShadow: false });
    batch.add('a', chunkGeometry(1, 40));
    const slot = batch.rangeOf('a')!.vertexStart;
    batch.add('b', chunkGeometry(2, 40));
    const unused = (parent.children[0] as THREE.BatchedMesh).unusedVertexCount;
    batch.remove('a');
    batch.add('c', chunkGeometry(3, 30));
    expect(batch.rangeOf('c')!.vertexStart).toBe(slot);
    expect((parent.children[0] as THREE.BatchedMesh).unusedVertexCount).toBe(unused);
    expectIntact(batch, parent, new Map([['b', { id: 2, vertices: 40 }], ['c', { id: 3, vertices: 30 }]]));
  });

  it('takes more chunks than it first had room to draw', () => {
    const parent = new THREE.Group();
    const batch = new ChunkBatch(parent, new THREE.MeshBasicMaterial(), { name: 'test', castShadow: false, receiveShadow: false });
    const live = new Map<string, { id: number; vertices: number }>();
    for (let i = 0; i < 700; i++) {
      batch.add(`k${i}`, chunkGeometry(i, 12));
      live.set(`k${i}`, { id: i, vertices: 12 });
    }
    expect((parent.children[0] as THREE.BatchedMesh).maxInstanceCount).toBeGreaterThanOrEqual(700);
    expectIntact(batch, parent, live);
  });

  it('keeps every chunk whole through packing and growing', () => {
    const parent = new THREE.Group();
    const batch = new ChunkBatch(parent, new THREE.MeshBasicMaterial(), { name: 'test', castShadow: false, receiveShadow: false });
    const live = new Map<string, { id: number; vertices: number }>();
    const packed = vi.spyOn(THREE.BatchedMesh.prototype, 'optimize');
    const grown = vi.spyOn(THREE.BatchedMesh.prototype, 'setGeometrySize');
    let seed = 11;
    const random = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    // Big chunks fill the starting buffers within a few dozen, so this both packs and grows.
    for (let step = 0; step < 600; step++) {
      const keys = [...live.keys()];
      if (keys.length > 40 || (keys.length > 0 && random() < 0.4)) {
        const key = keys[Math.floor(random() * keys.length)]!;
        batch.remove(key);
        live.delete(key);
      } else {
        const vertices = 3 + Math.floor(random() * random() * 9000);
        const key = `k${step}`;
        batch.add(key, chunkGeometry(step, vertices));
        live.set(key, { id: step, vertices });
      }
      if (step % 50 === 0) expectIntact(batch, parent, live);
    }
    expectIntact(batch, parent, live);
    expect(packed.mock.calls.length).toBeGreaterThan(grown.mock.calls.length);
    expect(grown).toHaveBeenCalled();
    packed.mockRestore();
    grown.mockRestore();
  });

  it('adds tiles hidden and toggles visibility in place without freeing slots', () => {
    const parent = new THREE.Group();
    const batch = new ChunkBatch(parent, new THREE.MeshBasicMaterial(), { name: 'terrain', castShadow: false, receiveShadow: true });
    batch.add('tile-0', chunkGeometry(1, 24), false);
    expect(batch.has('tile-0')).toBe(true);
    expect(batch.rangeOf('tile-0')!.visible).toBe(false);
    const start = batch.rangeOf('tile-0')!.vertexStart;
    batch.setVisible('tile-0', true);
    expect(batch.rangeOf('tile-0')!.visible).toBe(true);
    expect(batch.rangeOf('tile-0')!.vertexStart).toBe(start);
    batch.setVisible('tile-0', false);
    expect(batch.rangeOf('tile-0')!.visible).toBe(false);
    batch.dispose();
  });
});
