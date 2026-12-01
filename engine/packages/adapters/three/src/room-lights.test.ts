import { describe, expect, it } from 'vitest';
import { roomLights } from './index.ts';

const ceiling = (id: string, size: [number, number], light?: unknown) => ({
  id,
  points: [[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]] as [number, number][],
  y: 2.7,
  ...(light !== undefined ? { light: light as false } : {}),
});

describe('roomLights', () => {
  it('lights a small room with one bulb in its middle, just under the ceiling', () => {
    const [light, ...rest] = roomLights({ walls: [], ceilings: [ceiling('box', [3, 2.5])] });
    expect(rest).toEqual([]);
    expect(light!.position[0]).toBe(1.5);
    expect(light!.position[1]).toBeCloseTo(2.4, 9);
    expect(light!.position[2]).toBe(1.25);
    // As bright on the floor straight under it as the default asks.
    expect(light!.intensity / (2.38 * 2.38)).toBeCloseTo(1.2, 5);
    expect(light!.distance).toBeGreaterThan(Math.hypot(1.5, 1.25, 2.38));
  });

  it('spreads up to four over a large ceiling, and no more than eight in all', () => {
    expect(roomLights({ walls: [], ceilings: [ceiling('house', [8, 6])] }).map((light) => light.position.slice(0, 1).concat(light.position.slice(2)))).toEqual([[2, 1.5], [6, 1.5], [2, 4.5], [6, 4.5]]);
    expect(roomLights({ walls: [], ceilings: ['a', 'b', 'c'].map((id) => ceiling(id, [20, 20])) })).toHaveLength(8);
  });

  it('leaves a ceiling dark when it says so, and scales and tints one that asks', () => {
    expect(roomLights({ walls: [], ceilings: [ceiling('dark', [4, 4], false)] })).toEqual([]);
    const [plain] = roomLights({ walls: [], ceilings: [ceiling('plain', [3, 3])] });
    const [dim] = roomLights({ walls: [], ceilings: [ceiling('dim', [3, 3], { intensity: 0.5, color: '#a0c0ff' })] });
    expect(dim!.intensity).toBeCloseTo(plain!.intensity / 2, 6);
    expect(dim!.color).toBe('#a0c0ff');
  });

  it('measures bulb drop from the storey floor on upper tower floors instead of sea level', () => {
    const floorY = 69.82;
    const ceilY = 72.82;
    const [light] = roomLights({
      walls: [{ id: 'w1', from: [0, 0], to: [4, 0], y: floorY, height: 3 }],
      ceilings: [{ id: 'apt-20a', points: [[0, 0], [4, 0], [4, 4], [0, 4]], y: ceilY, light: { color: '#ffd9b8', intensity: 0.9 } }],
    });
    expect(light).toBeDefined();
    expect(light!.position[1]).toBeCloseTo(ceilY - 0.3, 6);
    const drop = (ceilY - 0.3) - (floorY + 0.02);
    expect(light!.intensity).toBeCloseTo(1.2 * drop * drop * 0.9, 4);
    expect(light!.intensity).toBeLessThan(20);
    expect(light!.distance).toBeLessThan(12);

    // Even without matching walls, a high-altitude ceiling falls back to a 3m storey height.
    const [floating] = roomLights({
      walls: [],
      ceilings: [{ id: 'apt-20b', points: [[0, 0], [4, 0], [4, 4], [0, 4]], y: ceilY }],
    });
    expect(floating!.intensity).toBeLessThan(20);
    expect(floating!.distance).toBeLessThan(12);
  });
});
