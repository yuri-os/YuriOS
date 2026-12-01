/**
 * The studio's stage: renderer, camera, a plain floor to stand on, a small room to walk round, the
 * lights the look panel drives, and the panel she can look and point at. It owns no character.
 */
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

export function createStage() {
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  const pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
  renderer.setPixelRatio(pixelRatio);
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.localClippingEnabled = true;                                // clothing wipes on and off along a clipping plane
  renderer.setClearColor(0x211e2d);
  document.body.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x14151f);
  {
    const reflectionRoom = new RoomEnvironment();
    const pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(reflectionRoom, 0.04).texture;
    scene.environmentIntensity = 0.35;
    reflectionRoom.dispose(); pmrem.dispose();
  }
  const camera = new THREE.PerspectiveCamera(35, window.innerWidth / window.innerHeight, 0.05, 60);
  camera.position.set(0.5, 2.0, 8.2);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 1.0, 0);
  controls.enableDamping = true;
  controls.maxPolarAngle = Math.PI * 0.52;
  controls.minDistance = 0.35;
  controls.maxDistance = 14;

  // ---------------------------------------------------------------- room
  const RW = 7, RD = 6, RH = 2.7;                                      // width (x), depth (z), wall height
  function canvasTexture(w: number, h: number, draw: (g: CanvasRenderingContext2D, w: number, h: number) => void) {
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    draw(c.getContext('2d')!, w, h);
    const t = new THREE.CanvasTexture(c);
    t.colorSpace = THREE.SRGBColorSpace;
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.anisotropy = 8;
    return t;
  }
  let seed = 7;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const planks = canvasTexture(1024, 1024, (g, w, h) => {
    const rows = 8, ph = h / rows;
    for (let r = 0; r < rows; r++) {
      let x = -rnd() * 300;
      while (x < w) {
        const len = 260 + rnd() * 240, l = 52 + rnd() * 10;
        g.fillStyle = `hsl(${24 + rnd() * 8} ${30 + rnd() * 10}% ${l}%)`;
        g.fillRect(x, r * ph, len, ph);
        g.strokeStyle = 'rgba(40,25,15,.10)';
        for (let i = 0; i < 5; i++) { const y = r * ph + rnd() * ph; g.beginPath(); g.moveTo(x, y); g.lineTo(x + len, y + (rnd() - 0.5) * 6); g.stroke(); }
        g.fillStyle = 'rgba(30,18,10,.55)';
        g.fillRect(x + len - 2, r * ph, 2, ph);
        x += len;
      }
      g.fillStyle = 'rgba(30,18,10,.55)';
      g.fillRect(0, r * ph, w, 2);
    }
  });
  planks.repeat.set(RW / 2, RD / 2);
  const std = (color: THREE.ColorRepresentation, extra: THREE.MeshStandardMaterialParameters = {}) => new THREE.MeshStandardMaterial({ color, roughness: 0.85, ...extra });
  const room = new THREE.Group();
  scene.add(room);
  room.visible = false;
  const studio = new THREE.Group(); scene.add(studio);
  const studioFloor = new THREE.Mesh(new THREE.PlaneGeometry(200, 200), new THREE.MeshStandardMaterial({ color: 0x292333, roughness: .95 }));
  studioFloor.rotation.x = -Math.PI / 2; studioFloor.receiveShadow = true; studio.add(studioFloor);
  const platform = new THREE.Mesh(new THREE.CircleGeometry(1.05, 96), new THREE.MeshStandardMaterial({ color: 0x44394e, roughness: .8 }));
  platform.rotation.x = -Math.PI / 2; platform.position.y = .001; platform.receiveShadow = true; studio.add(platform);
  const add = (geo: THREE.BufferGeometry, mat: THREE.Material, x: number, y: number, z: number, opt: { ry?: number; rx?: number; cast?: boolean } = {}) => {
    const m = new THREE.Mesh(geo, mat);
    m.position.set(x, y, z);
    if (opt.ry) m.rotation.y = opt.ry;
    if (opt.rx) m.rotation.x = opt.rx;
    m.castShadow = opt.cast !== false;
    m.receiveShadow = true;
    room.add(m);
    return m;
  };
  add(new THREE.PlaneGeometry(RW, RD), new THREE.MeshStandardMaterial({ map: planks, roughness: 0.7 }), 0, 0, 0, { rx: -Math.PI / 2, cast: false });
  const wallMat = std(0xd8d2e4);
  const trimMat = std(0xf4f1f8);
  // walls face inwards and are single sided, so the camera can look in from outside
  for (const [w, x, z, ry] of [[RW, 0, -RD / 2, 0], [RW, 0, RD / 2, Math.PI], [RD, -RW / 2, 0, Math.PI / 2], [RD, RW / 2, 0, -Math.PI / 2]] as [number, number, number, number][]) {
    add(new THREE.PlaneGeometry(w, RH), wallMat, x, RH / 2, z, { ry, cast: false });
    const b = add(new THREE.BoxGeometry(w, 0.1, 0.03), trimMat, x, 0.05, z, { ry, cast: false });
    b.translateZ(0.015);
  }
  // window on the back wall
  add(new THREE.BoxGeometry(2.3, 1.5, 0.06), trimMat, -1.2, 1.55, -RD / 2 + 0.03, { cast: false });
  add(new THREE.PlaneGeometry(2.1, 1.3), new THREE.MeshBasicMaterial({ color: 0xcfe4ff }), -1.2, 1.55, -RD / 2 + 0.065, { cast: false });
  add(new THREE.BoxGeometry(0.05, 1.3, 0.03), trimMat, -1.2, 1.55, -RD / 2 + 0.075, { cast: false });
  add(new THREE.BoxGeometry(2.1, 0.05, 0.03), trimMat, -1.2, 1.55, -RD / 2 + 0.075, { cast: false });
  // rug + coffee table in the middle (the walk loops around them)
  add(new THREE.CircleGeometry(1.25, 48), std(0x4a3f6e, { roughness: 1 }), 0, 0.006, 0.1, { rx: -Math.PI / 2, cast: false });
  add(new THREE.CircleGeometry(1.05, 48), std(0x6a5a99, { roughness: 1 }), 0, 0.008, 0.1, { rx: -Math.PI / 2, cast: false });
  add(new THREE.CylinderGeometry(0.42, 0.42, 0.04, 40), std(0x8a6a4c, { roughness: 0.5 }), 0, 0.42, 0.1);
  add(new THREE.CylinderGeometry(0.05, 0.16, 0.40, 16), std(0x3a3340), 0, 0.20, 0.1);
  // sofa against the back wall
  const sofa = std(0x7f86a8), sofaD = std(0x676e90);
  add(new THREE.BoxGeometry(2.0, 0.42, 0.85), sofa, 1.6, 0.21, -2.5);
  add(new THREE.BoxGeometry(2.0, 0.55, 0.22), sofaD, 1.6, 0.66, -2.82);
  add(new THREE.BoxGeometry(0.2, 0.62, 0.85), sofaD, 0.5, 0.31, -2.5);
  add(new THREE.BoxGeometry(0.2, 0.62, 0.85), sofaD, 2.7, 0.31, -2.5);
  add(new THREE.BoxGeometry(0.5, 0.14, 0.5), std(0xd9a7c7), 1.1, 0.50, -2.45, { ry: 0.3 });
  // bookshelf, left wall
  const bookcaseStart = room.children.length;
  add(new THREE.BoxGeometry(0.35, 1.9, 1.3), std(0x5a4636), -RW / 2 + 0.18, 0.95, -1.4);
  for (let i = 0; i < 4; i++) {
    for (let j = 0; j < 7; j++) {
      add(new THREE.BoxGeometry(0.22, 0.26 + rnd() * 0.08, 0.10 + rnd() * 0.05), std(new THREE.Color().setHSL(rnd(), 0.35, 0.55)), -RW / 2 + 0.33, 0.35 + i * 0.44, -1.93 + j * 0.17, { cast: false });
    }
  }
  for (const object of room.children.slice(bookcaseStart)) object.userData.occlusionCluster = 'bookcase';
  // plant, floor lamp
  add(new THREE.CylinderGeometry(0.2, 0.15, 0.36, 20), std(0xc9c2bb), 2.9, 0.18, 2.3);
  add(new THREE.IcosahedronGeometry(0.42, 1), std(0x4f8a5b, { flatShading: true }), 2.9, 0.85, 2.3);
  add(new THREE.CylinderGeometry(0.02, 0.02, 1.5, 10), std(0x2c2c34), -2.9, 0.75, 2.3);
  add(new THREE.CylinderGeometry(0.14, 0.14, 0.03, 20), std(0x2c2c34), -2.9, 0.015, 2.3);
  add(new THREE.CylinderGeometry(0.14, 0.22, 0.3, 24, 1, true), new THREE.MeshBasicMaterial({ color: 0xffe6b8, side: THREE.DoubleSide }), -2.9, 1.6, 2.3, { cast: false });
  const lamp = new THREE.PointLight(0xffd9a0, 6, 6, 2);
  lamp.position.set(-2.9, 1.55, 2.3);
  scene.add(lamp);
  lamp.visible = false;

  // ---------------------------------------------------------------- light (three-vrm's MToon: a directional light of PI = fully lit)
  const hemi = new THREE.HemisphereLight(0xf2ecff, 0x6a5f78, 0.9); scene.add(hemi);
  const sun = new THREE.DirectionalLight(0xffffff, Math.PI * 0.85);
  sun.position.set(2.5, 5.5, 4.5);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -5, right: 5, top: 5, bottom: -5, near: 0.5, far: 16 });
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.02;
  scene.add(sun);
  const fill = new THREE.DirectionalLight(0xc7d9ff, .25); fill.position.set(-3, 2, 1); scene.add(fill);
  const rimLight = new THREE.DirectionalLight(0xd7b6ed, .45); rimLight.position.set(1, 2, -3); scene.add(rimLight);


  // the walk path: a loop around the table
  const path = new THREE.CatmullRomCurve3(([[-2.1, 1.7], [0.2, 2.1], [2.2, 1.5], [2.5, -0.1], [1.5, -1.35], [-0.4, -1.25], [-2.2, -1.5], [-2.6, 0.2]] as [number, number][])
    .map(([x, z]) => new THREE.Vector3(x, 0, z)), true, 'catmullrom', 0.5);
  const walker = new THREE.Group();
  scene.add(walker);
  // the shared screen she can look and point at: a small panel beside her
  const sharedScreen = new THREE.Group();
  sharedScreen.visible = false;
  {
    const shown = canvasTexture(512, 320, (g, w, h) => {
      g.fillStyle = '#f4f1f8'; g.fillRect(0, 0, w, h);
      g.fillStyle = '#6a5a99'; g.fillRect(0, 0, w, 34);
      g.fillStyle = '#c9bfdc';
      for (let i = 0; i < 9; i++) g.fillRect(28, 60 + i * 26, 180 + ((i * 97) % 230), 10);
      g.fillStyle = '#e4a3c4'; g.fillRect(330, 150, 150, 130);
    });
    const back = new THREE.Mesh(new THREE.BoxGeometry(0.50, 0.32, 0.012), new THREE.MeshStandardMaterial({ color: 0x2a2633, roughness: 0.6 }));
    const front = new THREE.Mesh(new THREE.PlaneGeometry(0.47, 0.29), new THREE.MeshBasicMaterial({ map: shown }));
    front.position.z = 0.007;
    sharedScreen.add(back, front);
    walker.add(sharedScreen);
  }
  window.addEventListener('resize', () => { camera.aspect = window.innerWidth / window.innerHeight; camera.updateProjectionMatrix(); renderer.setSize(window.innerWidth, window.innerHeight); });

  return { renderer, pixelRatio, scene, camera, controls, room, studio, lamp, walker, sharedScreen, path, pathLength: path.getLength(), rnd, lights: { sun, hemi, back: rimLight } };
}
export type StudioStage = ReturnType<typeof createStage>;
