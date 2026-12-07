import { Box3, Frustum, Matrix4, PerspectiveCamera, Vector3 } from 'three';
import type { SceneUnit, StaticBox } from '@yuri3d/schema';
import { describe, expect, it } from 'vitest';
import { RoomVisibility } from './room-visibility.ts';

const unit: SceneUnit = {
  id: 'unit', label: 'Apartment', floor: 1, arrival: [0, 1, 0], spawn: [0, 1, 0],
  bounds: { min: [-2, 0, -2], max: [2, 3, 2] }, anchors: {},
};
const solid = (id: string, center: StaticBox['center'], halfExtents: StaticBox['halfExtents']): StaticBox =>
  ({ id, center, halfExtents });
const boxAt = (x: number, y: number, z: number) =>
  new Box3().setFromCenterAndSize(new Vector3(x, y, z), new Vector3(0.2, 0.2, 0.2));
const walls = [
  solid('floor', [0, 0, 0], [2.2, .1, 2.2]), solid('ceiling', [0, 3, 0], [2.2, .1, 2.2]),
  solid('back', [0, 1.5, 2.1], [2.2, 1.5, .1]),
  solid('left', [-2.1, 1.5, 0], [.1, 1.5, 2.2]), solid('right', [2.1, 1.5, 0], [.1, 1.5, 2.2]),
  solid('sill', [0, .5, -2.1], [2.2, .5, .1]), solid('lintel', [0, 2.5, -2.1], [2.2, .5, .1]),
  solid('jamb-l', [-1.35, 1.5, -2.1], [.85, .5, .1]), solid('jamb-r', [1.35, 1.5, -2.1], [.85, .5, .1]),
];
function look(rooms: RoomVisibility, eye: Vector3, direction: Vector3, cutaway = false) {
  const camera = new PerspectiveCamera(90, 1, .01, 1000);
  camera.position.copy(eye);
  camera.lookAt(eye.clone().add(direction));
  camera.updateMatrixWorld();
  const frustum = new Frustum().setFromProjectionMatrix(new Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse));
  rooms.update(eye, frustum, cutaway);
}

describe('room visibility', () => {
  it('keeps the room and the window sightline and rejects walls and other floors', () => {
    const rooms = new RoomVisibility();
    rooms.configure([unit], walls);
    look(rooms, new Vector3(0, 1.5, 0), new Vector3(0, 0, -1));
    expect(rooms.sees(boxAt(0, 1.5, 1))).toBe(true);
    expect(rooms.sees(boxAt(0, 1.5, -10))).toBe(true);
    expect(rooms.sees(boxAt(6, 1.5, -10))).toBe(false);
    expect(rooms.sees(boxAt(0, 7, -10))).toBe(false);
    look(rooms, new Vector3(0, 1.5, 0), new Vector3(0, 0, 1));
    expect(rooms.exteriorVisible).toBe(false);
  });

  it('hides contents of a room approached from its closed side and restores them for the cutaway', () => {
    const rooms = new RoomVisibility();
    rooms.configure([unit], walls);
    const eye = new Vector3(0, 1.5, 8), forward = new Vector3(0, 0, -1);
    look(rooms, eye, forward);
    expect(rooms.sees(boxAt(0, 1.5, 0))).toBe(false);
    look(rooms, eye, forward, true);
    expect(rooms.sees(boxAt(0, 1.5, 0))).toBe(true);
    look(rooms, new Vector3(0, 1.5, -8), forward.negate());
    expect(rooms.sees(boxAt(0, 1.5, 0))).toBe(true);
  });

  it('keeps the floor the room stands on when no window is in view, though its top ends a hair below the bounds', () => {
    const raised: SceneUnit = { ...unit, bounds: { min: [-2, 100.45, -2], max: [2, 103, 2] } };
    const floor = solid('floor', [0, 100.39, 0], [2.2, 0.06, 2.2]);
    // Its bounds as the renderer takes them, from a mesh whose vertices are 32-bit: 0.06 is 0.0599999987 there.
    const top = floor.center[1] + Math.fround(floor.halfExtents[1]);
    expect(top).toBeLessThan(100.45);
    const rooms = new RoomVisibility();
    rooms.configure([raised], [floor, ...walls.slice(1).map((w) => ({ ...w, center: [w.center[0], w.center[1] + 100.45, w.center[2]] as StaticBox['center'] }))]);
    look(rooms, new Vector3(0, 102, 0), new Vector3(0, -1, 0.01));
    expect(rooms.culling).toBe(true);
    const seen = new Box3(new Vector3(-2.2, 100.33, -2.2), new Vector3(2.2, top, 2.2));
    expect(rooms.sees(seen)).toBe(true);
  });

  it('lets light and sight past invisible collision boxes', () => {
    const rooms = new RoomVisibility();
    rooms.configure([unit], [...walls, { ...solid('collider', [0, 1.5, -2.1], [2.2, 1.5, .1]), invisible: true }]);
    look(rooms, new Vector3(0, 1.5, 0), new Vector3(0, 0, -1));
    expect(rooms.sees(boxAt(0, 1.5, -10))).toBe(true);
  });
});
