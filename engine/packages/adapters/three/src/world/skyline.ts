import * as THREE from 'three';
import { regionKey, type RegionIndex } from './region.ts';

/** Small skyline available before the first region. A completed chunk replaces exactly its boxes. */
export class Skyline {
  readonly mesh: THREE.InstancedMesh;
  private readonly ranges = new Map<string, [number, number]>();
  private readonly keysByRegion = new Map<string, string[]>();
  private readonly original: Float32Array;
  private readonly hidden = new THREE.Matrix4().makeScale(0, 0, 0);

  constructor(index: RegionIndex, keys: string[]) {
    this.mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(), new THREE.MeshLambertMaterial({ color: '#817e7c' }), index.skyline.length);
    this.mesh.name = 'distant skyline';
    const matrix = new THREE.Matrix4();
    index.skyline.forEach(([ordinal,x,y,z,X,Y,Z], i) => {
      const key = keys[ordinal!]!;
      const range = this.ranges.get(key);
      if (range) range[1]++;
      else {
        this.ranges.set(key, [i, 1]);
        const [cx, cz] = key.split('_').map(Number) as [number, number];
        const region = regionKey(cx, cz);
        let list = this.keysByRegion.get(region);
        if (!list) this.keysByRegion.set(region, list = []);
        list.push(key);
      }
      matrix.makeScale(X!-x!, Y!-y!, Z!-z!).setPosition((x!+X!)/2, (y!+Y!)/2, (z!+Z!)/2);
      this.mesh.setMatrixAt(i, matrix);
    });
    this.original = this.mesh.instanceMatrix.array.slice() as Float32Array;
    this.mesh.computeBoundingSphere();
  }

  show(key: string, visible: boolean): void {
    const range = this.ranges.get(key);
    if (!range) return;
    const [first, count] = range;
    const matrix = this.mesh.instanceMatrix;
    if (visible) matrix.array.set(this.original.subarray(first*16, (first+count)*16), first*16);
    else for (let i = first; i < first+count; i++) this.mesh.setMatrixAt(i, this.hidden);
    matrix.addUpdateRange(first*16, count*16);
    matrix.needsUpdate = true;
  }

  showRegion(key: string, visible: boolean): void {
    for (const chunk of this.keysByRegion.get(key) ?? []) this.show(chunk, visible);
  }

  dispose(): void {
    this.mesh.geometry.dispose();
    (this.mesh.material as THREE.Material).dispose();
    this.mesh.dispose();
  }
}
