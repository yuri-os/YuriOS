import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import type { AssetEntry } from '@yuri3d/schema';

const SIZE = 256;
const STORE = 'thumbnails';
/** The renderer is let go this long after its last picture, so an idle page holds no extra GPU context. */
const IDLE_MS = 5000;

/** Pictures already drawn, by file hash, so a changed file gets a new one and an unchanged one never redraws. */
const drawn = new Map<string, string>();

/** The browser's own store, so characters, which are slow to load, are drawn once per machine. */
function openStore(): Promise<IDBDatabase | null> {
  return new Promise((done) => {
    try {
      const request = indexedDB.open('yuri3d-asset-library', 1);
      request.onupgradeneeded = () => request.result.createObjectStore(STORE);
      request.onsuccess = () => done(request.result);
      request.onerror = () => done(null);
    } catch {
      done(null);
    }
  });
}

let store: Promise<IDBDatabase | null> | null = null;

async function stored(key: string): Promise<string | null> {
  const db = await (store ??= openStore());
  if (!db) return null;
  return new Promise((done) => {
    try {
      const request = db.transaction(STORE).objectStore(STORE).get(key);
      request.onsuccess = () => done(typeof request.result === 'string' ? request.result : null);
      request.onerror = () => done(null);
    } catch {
      done(null);
    }
  });
}

async function keep(key: string, url: string): Promise<void> {
  const db = await (store ??= openStore());
  try {
    db?.transaction(STORE, 'readwrite').objectStore(STORE).put(url, key);
  } catch {
    // A full or blocked store only means drawing it again next time.
  }
}

function dispose(object: THREE.Object3D): void {
  object.traverse((node) => {
    const mesh = node as THREE.Mesh;
    mesh.geometry?.dispose();
    for (const material of ([] as THREE.Material[]).concat(mesh.material ?? [])) {
      for (const value of Object.values(material)) if (value instanceof THREE.Texture) value.dispose();
      material.dispose();
    }
  });
}

/**
 * Draws models one at a time on one small renderer of its own, so the world's renderer is never
 * touched. Pictures need no drawing: their own file is their thumbnail.
 */
export class ThumbnailMaker {
  private renderer: THREE.WebGLRenderer | null = null;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(30, 1, 0.01, 1000);
  private queue: Promise<unknown> = Promise.resolve();
  private readonly pending = new Map<string, Promise<string | null>>();
  private idle: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x5a5048, 2.2));
    const sun = new THREE.DirectionalLight(0xffffff, 2.4);
    sun.position.set(3, 5, 4);
    this.scene.add(sun);
  }

  /** What the library can show at once, without waiting. */
  ready(asset: AssetEntry, assetBase: string): string | null {
    if (asset.kind === 'image') return `${assetBase}${asset.uri}?v=${asset.sha256.slice(0, 12)}`;
    return drawn.get(asset.sha256) ?? null;
  }

  /** A data URL of the model, or null for a clip, or for a model that would not load. */
  draw(asset: AssetEntry, assetBase: string): Promise<string | null> {
    const ready = this.ready(asset, assetBase);
    if (ready || asset.kind === 'vrma') return Promise.resolve(ready);
    const key = asset.sha256;
    const waiting = this.pending.get(key);
    if (waiting) return waiting;
    const result = stored(key).then((found) => {
      if (found) return found;
      const run = this.queue.then(() => this.render(asset, `${assetBase}${asset.uri}?v=${key.slice(0, 12)}`)).finally(() => this.restLater());
      this.queue = run.catch(() => null);
      return run;
    }).then((url) => {
      if (url) {
        drawn.set(key, url);
        void keep(key, url);
      }
      this.pending.delete(key);
      return url;
    }, () => {
      this.pending.delete(key);
      return null;
    });
    this.pending.set(key, result);
    return result;
  }

  private restLater(): void {
    if (this.idle !== null) clearTimeout(this.idle);
    this.idle = setTimeout(() => {
      this.idle = null;
      if (this.pending.size > 0) return this.restLater();
      this.renderer?.dispose();
      this.renderer?.forceContextLoss();
      this.renderer = null;
    }, IDLE_MS);
  }

  private async render(asset: AssetEntry, url: string): Promise<string | null> {
    if (this.idle !== null) clearTimeout(this.idle);
    this.idle = null;
    if (!this.renderer) {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
      this.renderer.setSize(SIZE, SIZE, false);
      this.renderer.outputColorSpace = THREE.SRGBColorSpace;
      this.renderer.setClearColor(0x000000, 0);
    }
    const renderer = this.renderer;
    const gltf = await new GLTFLoader().loadAsync(url);
    const model = gltf.scene;
    this.scene.add(model);
    try {
      model.updateMatrixWorld(true);
      const box = new THREE.Box3().setFromObject(model);
      if (box.isEmpty()) return null;
      const size = box.getSize(new THREE.Vector3());
      const center = box.getCenter(new THREE.Vector3());
      const character = asset.kind === 'vrm';
      // A character is framed from the chest up, facing the camera: VRM 0 models face -Z and VRM 1 models +Z.
      const facing = character && asset.character?.vrmVersion === '0' ? -1 : 1;
      let direction: THREE.Vector3;
      let radius: number;
      if (character) {
        center.y = box.max.y - size.y * 0.2;
        radius = size.y * 0.24;
        direction = new THREE.Vector3(0.25 * facing, 0.08, facing).normalize();
      } else {
        radius = Math.max(size.length() / 2, 0.01);
        direction = new THREE.Vector3(1, 0.75, 1.35).normalize();
      }
      const distance = radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2)) * 1.02;
      this.camera.position.copy(center).addScaledVector(direction, distance);
      this.camera.near = Math.max(distance / 100, 0.001);
      this.camera.far = distance * 10;
      this.camera.updateProjectionMatrix();
      this.camera.lookAt(center);
      renderer.render(this.scene, this.camera);
      return renderer.domElement.toDataURL('image/png');
    } finally {
      this.scene.remove(model);
      dispose(model);
    }
  }
}

/** One for the whole page, shared by the library and the editor's Furnish list. */
export const thumbnails = new ThumbnailMaker();
