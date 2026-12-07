import { describe, expect, it } from 'vitest';
import { DEFAULT_LOOK, DEFAULT_THIRD_PERSON, EyeFollower, FixedZoneRig, LifeSimRig, ThirdPersonRig, applyLookDelta, clearShare, firstPersonPose, liftClear, segmentHitsBox, type CameraBlocker } from './index.ts';

describe('first person', () => {
  it('looks along +Z at yaw 0, and up with positive pitch', () => {
    const pose = firstPersonPose([0, 1.5, 0], 0, 0);
    expect(pose.position[2]).toBeCloseTo(0.05);
    expect(pose.target[2] - pose.position[2]).toBeCloseTo(1);
    expect(pose.target[1]).toBeCloseTo(1.5);
    expect(firstPersonPose([0, 1.5, 0], 0, 0.5).target[1]).toBeGreaterThan(1.5);
  });

  it('turns right when the pointer moves right, and looks up when it moves up', () => {
    const { yaw } = applyLookDelta(0, 0, 100, 0);
    const pose = firstPersonPose([0, 0, 0], yaw, 0);
    expect(pose.target[0]).toBeLessThan(0); // right of +Z is -X
    expect(applyLookDelta(0, 0, 0, -100).pitch).toBeGreaterThan(0);
    expect(applyLookDelta(0, 0, 0, -100, { ...DEFAULT_LOOK, invertY: true }).pitch).toBeLessThan(0);
  });

  it('moves the eye forward when looking down, staying inside the capsule', () => {
    const level = firstPersonPose([0, 1.5, 0], 0, 0).position[2];
    const down = firstPersonPose([0, 1.5, 0], 0, -1.4).position[2];
    expect(down).toBeGreaterThan(level + 0.15);
    expect(down).toBeLessThan(0.25);
    expect(firstPersonPose([0, 1.5, 0], 0, 1).position[2]).toBeCloseTo(level);
  });

  it('cannot look past straight up or down', () => {
    expect(applyLookDelta(0, 0, 0, -1e6).pitch).toBeCloseTo(1.4);
    expect(applyLookDelta(0, 0, 0, 1e6).pitch).toBeCloseTo(-1.4);
  });
});

describe('first-person eye', () => {
  const head = (sway: number, bob: number): [number, number, number] => [sway, 1.5 + bob, 0.1];

  it('starts on the head, and moves with the feet at once', () => {
    const eye = new EyeFollower();
    expect(eye.update(head(0, 0), [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60)).toEqual([0, 1.5, 0.1]);
    const moved = eye.update(head(0, 0), [0, 0, 0], 0, [0.3, 0.1, 0], 0, 1 / 60);
    expect(moved[0]).toBeCloseTo(0.3);
    expect(moved[1]).toBeCloseTo(1.6);
  });

  it('keeps about a third of a one-second sway', () => {
    const eye = new EyeFollower();
    const dt = 1 / 60;
    let low = Infinity;
    let high = -Infinity;
    let lowY = Infinity;
    let highY = -Infinity;
    for (let frame = 0; frame < 600; frame++) {
      const phase = 2 * Math.PI * frame * dt;
      const at = eye.update(head(0.0225 * Math.sin(phase), 0.0275 * Math.sin(phase)), [0, 0, 0], 0, [0, 0, 0], 0, dt);
      if (frame < 300) continue;
      low = Math.min(low, at[0]);
      high = Math.max(high, at[0]);
      lowY = Math.min(lowY, at[1]);
      highY = Math.max(highY, at[1]);
    }
    expect(high - low).toBeLessThan(0.045 * 0.4);
    expect(high - low).toBeGreaterThan(0.045 * 0.2);
    expect(highY - lowY).toBeLessThan(0.055 * 0.4);
  });

  it('turns with the body without easing', () => {
    const eye = new EyeFollower();
    eye.update([0, 1.5, 0.1], [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60);
    // Last drawn facing +Z with the head 10 cm ahead; this frame the body faces +X.
    const turned = eye.update([0, 1.5, 0.1], [0, 0, 0], 0, [0, 0, 0], Math.PI / 2, 1 / 60);
    expect(turned[0]).toBeCloseTo(0.1);
    expect(turned[2]).toBeCloseTo(0);
  });

  it('follows the head down when sitting, within a couple of seconds', () => {
    const eye = new EyeFollower();
    eye.update(head(0, 0), [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60);
    let at = eye.update(head(0, -0.5), [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60);
    expect(at[1]).toBeGreaterThan(1.45);
    for (let frame = 0; frame < 120; frame++) at = eye.update(head(0, -0.5), [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60);
    expect(at[1]).toBeCloseTo(1.0, 1);
    eye.reset();
    expect(eye.update(head(0, 0), [0, 0, 0], 0, [0, 0, 0], 0, 1 / 60)[1]).toBeCloseTo(1.5);
  });
});

describe('life-sim rig', () => {
  it('looks at its pivot from above', () => {
    const rig = new LifeSimRig();
    rig.focus(3, -2, true);
    const pose = rig.update(0);
    expect(pose.target[0]).toBeCloseTo(3);
    expect(pose.target[2]).toBeCloseTo(-2);
    expect(pose.position[1]).toBeGreaterThan(pose.target[1]);
  });

  it('pans relative to where it looks', () => {
    const rig = new LifeSimRig();
    rig.yaw = 0; // looking along +Z
    rig.pan(0, 1, 0.1);
    expect(rig.pivotZ).toBeGreaterThan(0);
    expect(rig.pivotX).toBeCloseTo(0);
    const before = rig.pivotX;
    rig.pan(1, 0, 0.1);
    expect(rig.pivotX).toBeLessThan(before); // right of +Z is -X
  });

  it('keeps zoom, tilt and pan inside their limits', () => {
    const rig = new LifeSimRig();
    rig.zoom(1e-3);
    expect(rig.distance).toBe(4);
    rig.zoom(1e6);
    expect(rig.distance).toBe(30);
    rig.drag(0, 100);
    expect(rig.tilt).toBe(1.35);
    rig.drag(0, -100);
    expect(rig.tilt).toBe(0.35);
    for (let i = 0; i < 1000; i++) rig.pan(0, 1, 0.1);
    expect(Math.hypot(rig.pivotX, rig.pivotZ)).toBeLessThanOrEqual(40.001);
  });

  it('eases toward a focus, and panning takes over from it', () => {
    const rig = new LifeSimRig();
    rig.focus(10, 0);
    for (let i = 0; i < 120; i++) rig.update(1 / 60);
    expect(rig.pivotX).toBeCloseTo(10, 1);
    rig.focus(0, 0);
    rig.pan(1, 0, 0.01);
    const at = rig.pivotX;
    rig.update(1 / 60);
    expect(rig.pivotX).toBe(at);
  });
});

describe('segmentHitsBox', () => {
  const center: [number, number, number] = [0, 1, 0];
  const half: [number, number, number] = [5, 1, 0.2];
  it('finds a wall between two points, and ignores one that is not', () => {
    expect(segmentHitsBox([0, 1, -5], [0, 1, 5], center, half)).toBe(true);
    expect(segmentHitsBox([0, 3, -5], [0, 3, 5], center, half)).toBe(false);
    expect(segmentHitsBox([0, 1, 1], [0, 1, 5], center, half)).toBe(false);
  });
});

describe('life-sim camera collision', () => {
  // A wall along X, 2.5 m tall, like the fixture room's. The rig looks along -Z from +Z at yaw π.
  const wall: CameraBlocker = { center: [0, 1.25, 4], halfExtents: [5, 1.25, 0.15] };
  const CLEARANCE = 0.3;
  const inWall = (point: readonly number[], box = wall, margin = CLEARANCE) =>
    Math.abs(point[0]! - box.center[0]) < box.halfExtents[0] + margin &&
    Math.abs(point[1]! - box.center[1]) < box.halfExtents[1] + margin &&
    Math.abs(point[2]! - box.center[2]) < box.halfExtents[2] + margin;
  const lowRig = () => {
    const rig = new LifeSimRig();
    rig.tilt = 0.35;
    rig.distance = 4;
    return rig;
  };

  it('does nothing when no box is near', () => {
    const rig = lowRig();
    const free = rig.update(0);
    const blocked = rig.update(0, [{ center: [50, 1, 50], halfExtents: [1, 1, 1] }]);
    expect(blocked.position).toEqual(free.position);
  });

  it('would enter the wall without collision, and does not with it', () => {
    const rig = lowRig();
    expect(inWall(rig.update(0).position)).toBe(true);
    const pose = rig.update(0, [wall]);
    expect(inWall(pose.position)).toBe(false);
    expect(pose.position[2]).toBeLessThan(wall.center[2]); // moved in, on the pivot's side
    expect(pose.target).toEqual([0, 0.9, 0]);
  });

  it('never enters a wall while orbiting, panning and zooming', () => {
    const rig = new LifeSimRig();
    const boxes: CameraBlocker[] = [wall, { center: [5, 1.25, 0], halfExtents: [0.15, 1.25, 4] }];
    for (let frame = 0; frame < 2000; frame++) {
      rig.drag(0.01, Math.sin(frame * 0.01) * 0.01);
      rig.zoom(frame % 400 < 200 ? 0.995 : 1.005);
      rig.pan(Math.sin(frame * 0.02), Math.cos(frame * 0.013), 1 / 60);
      const { position } = rig.update(1 / 60, boxes);
      for (const box of boxes) expect(inWall(position, box)).toBe(false);
    }
  });

  it('returns to its orbit gradually, without passing through the wall', () => {
    const rig = lowRig();
    const open = rig.update(0).position;
    const held = rig.update(0, [wall]).position;
    const next = rig.update(1 / 60, []).position; // the wall has gone
    expect(next[2]).toBeGreaterThan(held[2]);
    expect(next[2]).toBeLessThan(open[2]);
    let last = next;
    for (let frame = 0; frame < 300; frame++) last = rig.update(1 / 60, []).position;
    expect(last[2]).toBeCloseTo(open[2], 2);
  });

  it('stays on the pivot side of a wall until the orbit itself is clear', () => {
    const rig = lowRig();
    rig.update(0, [wall]);
    const pose = rig.update(1 / 60, [wall]);
    expect(pose.position[2]).toBeLessThan(wall.center[2]);
  });

  it('goes up when the pivot is inside the box', () => {
    const rig = lowRig();
    rig.yaw = Math.PI / 2; // looking along the wall, so the whole line stays inside it
    rig.focus(0, 4, true);
    const pose = rig.update(0, [wall]);
    expect(inWall(pose.position)).toBe(false);
    expect(pose.position[1]).toBeGreaterThan(2.5);
  });

  it('finds the first clear point past several boxes', () => {
    const first: CameraBlocker = { center: [0, 0, 1], halfExtents: [1, 1, 0.1] };
    const second: CameraBlocker = { center: [0, 0, 2], halfExtents: [1, 1, 0.1] };
    const share = clearShare([0, 0, 0.9], [0, 0, 5], [first, second], 0, 0.5)!;
    expect(share).toBeCloseTo((2.6 - 0.9) / 4.1, 3);
    expect(clearShare([0, 0, 1], [0, 0, 1.05], [first], 0, 0.5)).toBeNull();
    expect(liftClear([0, 0, 1], [first], 0.5)[1]).toBeCloseTo(1.5, 3);
  });
});

describe('third person', () => {
  const feet: [number, number, number] = [0, 0, 0];
  const wall: CameraBlocker = { center: [0, 1, -1.5], halfExtents: [5, 2, 0.2] };

  it('sits behind the actor at its distance, and aims past the shoulder', () => {
    const pose = new ThirdPersonRig().update(feet, 1.6, 0, 0, 1 / 60);
    expect(pose.position[2]).toBeCloseTo(-DEFAULT_THIRD_PERSON.distance);
    expect(pose.target[0]).toBeCloseTo(-DEFAULT_THIRD_PERSON.shoulder);
  });

  it('comes in front of a wall at once, and eases back out when it is gone', () => {
    const rig = new ThirdPersonRig();
    const held = rig.update(feet, 1.6, 0, 0, 1 / 60, [wall]);
    expect(held.position[2]).toBeGreaterThan(wall.center[2] + wall.halfExtents[2]);
    const next = rig.update(feet, 1.6, 0, 0, 1 / 60);
    expect(next.position[2]).toBeLessThan(held.position[2]);
    expect(next.position[2]).toBeGreaterThan(-DEFAULT_THIRD_PERSON.distance);
    for (let i = 0; i < 240; i++) rig.update(feet, 1.6, 0, 0, 1 / 60);
    expect(rig.update(feet, 1.6, 0, 0, 1 / 60).position[2]).toBeCloseTo(-DEFAULT_THIRD_PERSON.distance);
  });

  it('never ends up inside a wall, whichever way it swings', () => {
    const rig = new ThirdPersonRig();
    for (let i = 0; i < 360; i++) {
      const { position } = rig.update(feet, 1.6, (i / 180) * Math.PI, 0, 1 / 60, [wall]);
      const inside = Math.abs(position[0] - wall.center[0]) < wall.halfExtents[0] && Math.abs(position[1] - wall.center[1]) < wall.halfExtents[1] && Math.abs(position[2] - wall.center[2]) < wall.halfExtents[2];
      expect(inside).toBe(false);
    }
  });
});

describe('fixed zones', () => {
  const zone = (id: string, x: number, extra = {}) => ({ id, min: [0, 0, 0] as [number, number, number], max: [1, 1, 1] as [number, number, number], position: [x, 2, 0] as [number, number, number], target: [0, 0, 0] as [number, number, number], ...extra });

  it('cuts at once by default', () => {
    const rig = new FixedZoneRig();
    expect(rig.update(zone('a', 5), [0, 0, 0], 1 / 60).position[0]).toBe(5);
    expect(rig.update(zone('b', -5), [0, 0, 0], 1 / 60).position[0]).toBe(-5);
    expect(rig.changes).toBe(1);
  });

  it('eases in where a zone asks to, starting from where the camera was', () => {
    const rig = new FixedZoneRig();
    rig.update(zone('a', 5), [0, 0, 0], 1 / 60);
    const blended = zone('b', -5, { blendSeconds: 1 });
    const first = rig.update(blended, [0, 0, 0], 0.1).position[0];
    expect(first).toBeGreaterThan(4);
    expect(first).toBeLessThan(5);
    const middle = rig.update(blended, [0, 0, 0], 0.4).position[0];
    expect(middle).toBeCloseTo(0, 5);
    expect(rig.update(blended, [0, 0, 0], 1).position[0]).toBe(-5);
  });

  it('follows the actor only in a tracking zone, from its fixed position', () => {
    const rig = new FixedZoneRig();
    const focus: [number, number, number] = [3, 1, 3];
    expect(rig.update(zone('a', 5), focus, 1 / 60).target).toEqual([0, 0, 0]);
    const tracked = rig.update(zone('b', 5, { track: true }), focus, 1 / 60);
    expect(tracked.target).toEqual(focus);
    expect(tracked.position).toEqual([5, 2, 0]);
  });
});
