import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { AssetImportError, inspectVrm, inspectVrma, readGlbJson } from './index.ts';

const runtime = new URL('../../../examples/m0-fixture/assets/runtime/', import.meta.url);
const load = (name: string) => new Uint8Array(readFileSync(new URL(name, runtime)));

function glb(json: unknown): Uint8Array {
  const text = new TextEncoder().encode(JSON.stringify(json));
  const padded = text.length + ((4 - (text.length % 4)) % 4);
  const out = new Uint8Array(20 + padded).fill(0x20);
  const view = new DataView(out.buffer);
  view.setUint32(0, 0x46546c67, true);
  view.setUint32(4, 2, true);
  view.setUint32(8, out.length, true);
  view.setUint32(12, padded, true);
  view.setUint32(16, 0x4e4f534a, true);
  out.set(text, 20);
  return out;
}

const code = (fn: () => unknown) => {
  try {
    fn();
  } catch (error) {
    return (error as AssetImportError).code;
  }
  return 'no error';
};

describe('container validation', () => {
  it('rejects files that are not GLB, are truncated, or are too large', () => {
    expect(code(() => readGlbJson(new Uint8Array(4), 100))).toBe('NOT_GLB');
    expect(code(() => readGlbJson(new Uint8Array(40), 100))).toBe('NOT_GLB');
    expect(code(() => readGlbJson(new Uint8Array(200), 100))).toBe('TOO_LARGE');
    const truncated = glb({}).slice(0, 22);
    expect(code(() => readGlbJson(truncated, 100))).toBe('NOT_GLB');
  });

  it('rejects external resources', () => {
    expect(code(() => readGlbJson(glb({ images: [{ uri: 'https://example.com/x.png' }] }), 1000))).toBe('EXTERNAL_RESOURCE');
    expect(code(() => readGlbJson(glb({ buffers: [{ uri: 'x.bin' }] }), 1000))).toBe('EXTERNAL_RESOURCE');
  });
});

describe('inspectVrm', () => {
  it('gives an actionable error for a plain GLB', () => {
    expect(code(() => inspectVrm(glb({ asset: { version: '2.0' } })))).toBe('NOT_VRM');
  });

  it('rejects a VRM with required bones missing', () => {
    const json = { extensions: { VRMC_vrm: { humanoid: { humanBones: { hips: { node: 0 } } } } } };
    expect(code(() => inspectVrm(glb(json)))).toBe('MISSING_BONES');
  });

  it('reads the real VRM 0.x starter model', () => {
    const report = inspectVrm(load('victoria.vrm'));
    expect(report.title).toBe('Victoria Rubin');
    expect(report.metrics.vrmVersion).toBe('0');
    expect(report.metrics.height).toBeGreaterThan(1.2);
    expect(report.metrics.height).toBeLessThan(2);
    expect(report.metrics.eyeHeight).toBeGreaterThan(1);
    expect(report.metrics.eyeHeight).toBeLessThan(report.metrics.height);
    expect(Math.abs(report.metrics.footOffset)).toBeLessThan(0.1);
    expect(report.license).toMatchObject({ name: 'CC0', status: 'open', allowRedistribution: true, allowViolent: true });
    expect(report.warnings.join()).toMatch(/first-person/);
  });

  it('reads the real VRM 1.0 model, including its license conditions', () => {
    const report = inspectVrm(load('seed-san.vrm'));
    expect(report.metrics.vrmVersion).toBe('1');
    expect(report.metrics.eyeHeight).toBeGreaterThan(1);
    expect(report.metrics.firstPersonAnnotations).toBeGreaterThan(0);
    expect(report.metrics.expressions).toContain('blink');
    expect(report.license).toMatchObject({ status: 'terms', credit: 'VirtualCast, Inc.', allowRedistribution: true });
  });
});

describe('inspectVrma', () => {
  it('accepts the idle clip and rejects a VRM passed as animation', () => {
    expect(() => inspectVrma(load('idle.vrma'))).not.toThrow();
    expect(code(() => inspectVrma(glb({ asset: { version: '2.0' } })))).toBe('NOT_VRMA');
  });
});
