import * as THREE from 'three';

type Light = THREE.SpotLight | THREE.DirectionalLight;
interface Entry {
  depth: THREE.WebGLRenderTarget;
  pose: string;
  capturePending: boolean;
  revision: number;
  map: THREE.WebGLRenderTarget;
}

/** The static depth is kept per light. Seed the ordinary PCF target with it before drawing movers,
 * so receivers (including MToon) keep using Three's normal shadow material and comparison sampler. */
export class ShadowCache {
  readonly moving = new THREE.Group();
  private readonly entries = new Map<Light, Entry>();
  private readonly movingScene = new THREE.Scene();
  private revision = 0;
  private readonly uninstall: () => void;

  constructor(renderer: THREE.WebGLRenderer, stage: THREE.Scene, showCasters: (show: boolean) => void) {
    stage.add(this.moving);
    // Native shadow traversal only reads this hierarchy. Its matrices were updated in the main scene.
    this.movingScene.children.push(this.moving);
    const maps = renderer.shadowMap;
    const native = maps.render.bind(maps);
    maps.render = (lights, scene, camera) => {
      if (!maps.enabled || (!maps.autoUpdate && !maps.needsUpdate)) return;
      if (scene !== stage) {
        native(lights, scene, camera);
        return;
      }
      const hiddenMovers = this.moving.children.filter(child => !child.visible && child.userData.hiddenFromView);
      for (const child of hiddenMovers) child.visible = true;
      try {
        if (!this.moving.children.length || maps.type !== THREE.PCFShadowMap) {
          showCasters(true);
          try { native(lights, scene, camera); }
          finally { showCasters(false); }
          return;
        }
        renderCached(lights, scene, camera);
      } finally {
        for (const child of hiddenMovers) child.visible = false;
      }
    };
    const renderCached: typeof maps.render = (lights, scene, camera) => {
      for (const light of this.entries.keys()) if (!lights.includes(light)) this.drop(light);
      for (const source of lights) {
        maps.needsUpdate = true;
        if (!(source instanceof THREE.SpotLight || source instanceof THREE.DirectionalLight)) {
          showCasters(true);
          try { native([source], scene, camera); }
          finally { showCasters(false); }
          continue;
        }
        const shadow = source.shadow;
        if (!shadow.autoUpdate && !shadow.needsUpdate) continue;
        const pose = [source.matrixWorld.elements.slice(12, 15), source.target.matrixWorld.elements.slice(12, 15),
          source instanceof THREE.SpotLight ? [source.angle, source.distance, source.shadow.focus] : [],
          shadow.camera.projectionMatrix.elements, shadow.mapSize.toArray(), camera.layers.mask].join('|');
        let entry = this.entries.get(source);
        if (entry && entry.map === shadow.map && (entry.pose !== pose || entry.revision !== this.revision)) {
          // A travelling light or a stream of new casters would invalidate a copy immediately.
          // Draw both kinds together until consecutive updates share a light and static scene.
          showCasters(true);
          try { native([source], scene, camera); }
          finally { showCasters(false); }
          entry.pose = pose;
          entry.revision = this.revision;
          entry.capturePending = true;
          continue;
        }
        if (!entry || entry.capturePending || entry.map !== shadow.map) {
          this.moving.visible = false;
          try {
            showCasters(true);
            native([source], scene, camera);
          } finally {
            this.moving.visible = true;
            showCasters(false);
          }
          const map = shadow.map as THREE.WebGLRenderTarget | null;
          if (!map?.depthTexture) continue;
          if (!entry || entry.map !== map) {
            this.drop(source);
            const depth = map.clone();
            renderer.initRenderTarget(depth);
            entry = { depth, pose, capturePending: false, revision: this.revision, map };
            this.entries.set(source, entry);
          }
          renderer.copyTextureToTexture(map.depthTexture, entry.depth.depthTexture!);
          entry.pose = pose;
          entry.revision = this.revision;
          entry.capturePending = false;
        }
        const target = entry.map;
        const clear = renderer.clear;
        // The native shadow pass clears its target immediately before drawing its caster list.
        // Restore the cached depth at that point; keep skinned, alpha-tested and instanced depth draws native.
        renderer.clear = (...args) => {
          if (renderer.getRenderTarget() !== target) return clear.apply(renderer, args);
          renderer.copyTextureToTexture(entry.depth.depthTexture!, target.depthTexture!);
          renderer.setRenderTarget(target);
        };
        try {
          maps.needsUpdate = true;
          native([source], this.movingScene, camera);
        } finally {
          renderer.clear = clear;
        }
      }
      maps.needsUpdate = false;
    };
    this.uninstall = () => { maps.render = native; };
  }

  setMovingVisible(object: THREE.Object3D, visible: boolean): void {
    object.visible = visible;
    object.userData.hiddenFromView = !visible;
  }

  invalidate(): void { this.revision++; }

  private drop(light: Light): void {
    this.entries.get(light)?.depth.dispose();
    this.entries.delete(light);
  }

  dispose(): void {
    this.uninstall();
    for (const light of this.entries.keys()) this.drop(light);
    this.movingScene.children.length = 0;
  }
}
