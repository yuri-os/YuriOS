import * as THREE from 'three';
import { ShadowCache } from '../../packages/adapters/three/src/shadow-cache.ts';

/** Exercise real depth attachments, shadow cameras and native material sampling in WebGL. */
export function compareShadows() {
  const renderer = new THREE.WebGLRenderer({ antialias: false });
  const size = 160;
  renderer.setSize(size, size);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(45, 1, .1, 100);
  camera.position.set(6, 6, 7);
  camera.lookAt(0, 0, 0);
  const sun = new THREE.DirectionalLight(0xffffff, 2);
  sun.position.set(3, 5, 2);
  const spot = new THREE.SpotLight(0xffeebb, 40);
  spot.position.set(-4, 4, 2);
  for (const light of [sun, spot]) {
    light.castShadow = true;
    light.shadow.mapSize.set(512, 512);
    scene.add(light, light.target);
  }
  scene.add(new THREE.AmbientLight(0xffffff, .25));
  const material = new THREE.MeshStandardMaterial();
  const cube = new THREE.BoxGeometry();
  const box = (position: [number, number, number], scale: [number, number, number]) => {
    const mesh = new THREE.Mesh(cube, material);
    mesh.position.set(...position);
    mesh.scale.set(...scale);
    mesh.castShadow = mesh.receiveShadow = true;
    scene.add(mesh);
    return mesh;
  };
  const ground = box([0, -.25, 0], [10, .5, 10]);
  box([-1, .9, 0], [1, 1.8, 1]);
  const actor = box([1, .5, 1], [1, 1, 1]);
  const target = new THREE.WebGLRenderTarget(size, size);
  const read = (x: number) => {
    actor.position.x = x;
    renderer.setRenderTarget(target);
    renderer.render(scene, camera);
    const pixels = new Uint8Array(size * size * 4);
    renderer.readRenderTargetPixels(target, 0, 0, size, size, pixels);
    return pixels;
  };
  const positions = [1, -.2, .7, 1];
  const reference = positions.map(read);
  const cache = new ShadowCache(renderer, scene, () => {});
  cache.moving.add(actor);
  let staticDraws = 0;
  ground.onBeforeShadow = () => { staticDraws++; };
  const frames = positions.map((x, i) => {
    if (i === 3) cache.invalidate();
    staticDraws = 0;
    const actual = read(x);
    let maxError = 0;
    for (let j = 0; j < actual.length; j++) maxError = Math.max(maxError, Math.abs(actual[j]! - reference[i]![j]!));
    return { maxError, staticDraws };
  });
  cache.dispose();
  target.dispose();
  cube.dispose();
  material.dispose();
  sun.shadow.dispose();
  spot.shadow.dispose();
  renderer.dispose();
  return frames;
}

/** Crossing a spotlight's range must not change the number of shadow samplers in every material. */
export async function crossSpotlightRange() {
  const { ThreeStage } = await import('../../packages/adapters/three/src/index.ts');
  const stage = new ThreeStage(document.createElement('canvas'));
  try {
    stage.setLights([{ id: 'lamp', kind: 'spot', color: '#ffffff', intensity: 4, range: 5,
      position: [0, 3, 0], target: [0, 0, 0], shadows: true }]);
    const lamp = stage.scene.getObjectByName('pool-spot-0') as THREE.SpotLight;
    return [1, 120, 1].map(height => {
      stage.camera.position.y = height;
      stage.render();
      return [lamp.castShadow, lamp.shadow.autoUpdate, lamp.shadow.intensity];
    });
  } finally {
    stage.dispose();
  }
}
