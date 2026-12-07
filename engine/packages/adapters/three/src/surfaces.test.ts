import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { boxFaceSizes, flickerLevel } from './index.ts';

describe('boxFaceSizes', () => {
  it('gives each face of a three.js box its size in metres along u and along v', () => {
    const size: [number, number, number] = [2, 0.5, 3];
    const geometry = new THREE.BoxGeometry(...size);
    const position = geometry.getAttribute('position');
    const uv = geometry.getAttribute('uv');
    boxFaceSizes(size).forEach(([alongU, alongV], face) => {
      const corners = [0, 1, 2, 3].map((i) => face * 4 + i);
      // Between two corners that differ only in u, the distance moved is the face's size along u.
      const spanFor = (moving: 0 | 1) => {
        for (const a of corners) for (const b of corners) {
          const du = Math.abs(uv.getX(a) - uv.getX(b));
          const dv = Math.abs(uv.getY(a) - uv.getY(b));
          if ((moving === 0 ? du === 1 && dv === 0 : dv === 1 && du === 0)) {
            return Math.hypot(position.getX(a) - position.getX(b), position.getY(a) - position.getY(b), position.getZ(a) - position.getZ(b));
          }
        }
        throw new Error(`face ${face} has no such corners`);
      };
      expect(spanFor(0), `face ${face} along u`).toBeCloseTo(alongU, 9);
      expect(spanFor(1), `face ${face} along v`).toBeCloseTo(alongV, 9);
    });
  });
});

describe('flickerLevel', () => {
  it('stays between full and the share it may drop by, and does drop now and then', () => {
    const levels = Array.from({ length: 2000 }, (_, i) => flickerLevel(i / 60, 1.3, 0.2));
    expect(Math.max(...levels)).toBeLessThanOrEqual(1);
    expect(Math.min(...levels)).toBeGreaterThanOrEqual(0.8 - 1e-9);
    // A dip takes the light to its lowest, about one moment in fifteen.
    expect(levels.filter((level) => level < 0.84).length).toBeGreaterThan(20);
    expect(flickerLevel(5, 1.3, 0)).toBe(1);
  });
});
