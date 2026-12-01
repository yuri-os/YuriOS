/**
 * Automated visual quality and performance auditor + auto-tuner for any scene in a project.
 *
 * Inspects lights, shadows, art profile tone mapping & bloom, PBR materials, static batching and
 * imported-world view distance / biome settings. With `--apply`, writes safe visual and efficiency
 * improvements with backups and validates the project.
 *
 * Usage:
 *   npm run yuri3d -- optimize examples/m0-fixture --scene highrise
 *   npm run yuri3d -- optimize examples/m0-fixture --scene highrise --apply
 */
import { readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { Backups, validateProject } from '@yuri3d/authoring';
import { formatJson, type ArtProfile, type SceneFile, type SurfaceMaterial, type WorldFile } from '@yuri3d/schema';

export interface AuditFinding {
  severity: 'ok' | 'info' | 'warn';
  category: 'lighting' | 'visuals' | 'world' | 'performance';
  message: string;
  suggestion?: string;
}

export interface SceneOptimizationReport {
  scene: string;
  score: number;
  metrics: {
    staticBoxes: number;
    walls: number;
    models: number;
    lights: number;
    shadowSpots: number;
    emissiveMaterialsUsed: number;
    metallicMaterialsUsed: number;
    worldId: string | null;
    worldChunks: number;
    worldBuildings: number;
    viewDistance: number | null;
    biome: string | null;
  };
  findings: AuditFinding[];
  applied: string[];
}

export interface AuditInput {
  scene: SceneFile;
  profile: ArtProfile | null;
  materials: Readonly<Record<string, SurfaceMaterial>>;
  world: WorldFile | null;
}

function biomeOf(lat: number): string {
  const abs = Math.abs(lat);
  if (abs < 28) return 'subtropical (palms & banyans)';
  if (abs < 45) return 'temperate (street oaks, birches & park conifers)';
  return 'alpine (spruce, birch & mountain broadleaf)';
}

/** Pure audit & optional in-memory tuning of a scene + art profile, easily unit-tested. */
export function auditScene(input: AuditInput, apply = false): { report: SceneOptimizationReport; nextScene: SceneFile; nextProfile: ArtProfile | null } {
  const nextScene: SceneFile = structuredClone(input.scene);
  const nextProfile: ArtProfile | null = input.profile ? structuredClone(input.profile) : null;
  const findings: AuditFinding[] = [];
  const applied: string[] = [];
  let penalty = 0;

  const boxes = nextScene.staticBoxes ?? [];
  const walls = nextScene.structures?.walls ?? [];
  const models = nextScene.models ?? [];
  const lights = nextScene.lights ?? [];
  const shadowSpots = lights.filter((light) => light.kind === 'spot' && light.shadows).length;

  // Collect used material IDs across staticBoxes and walls.
  const usedMatIds = new Set<string>();
  for (const box of boxes) if (box.material) usedMatIds.add(box.material);
  for (const wall of walls) {
    if (wall.materials?.left) usedMatIds.add(wall.materials.left);
    if (wall.materials?.right) usedMatIds.add(wall.materials.right);
  }
  let emissiveMaterialsUsed = 0;
  let metallicMaterialsUsed = 0;
  for (const id of usedMatIds) {
    const mat = input.materials[id];
    if (!mat) continue;
    if (mat.emissive && (mat.emissiveIntensity ?? 1) > 0.5) emissiveMaterialsUsed += 1;
    if ((mat.metalness ?? 0) >= 0.4) metallicMaterialsUsed += 1;
  }

  // --- Lighting & shadows
  if (lights.length > 16) {
    penalty += 15;
    findings.push({ severity: 'warn', category: 'performance', message: `Scene has ${lights.length} lights (budget is 16)`, suggestion: 'Reduce placed lights to <= 16 or use emissive strips for secondary accents.' });
  } else {
    findings.push({ severity: 'ok', category: 'lighting', message: `Light count ${lights.length}/16 within budget` });
  }
  if (shadowSpots > 1) {
    penalty += 12;
    findings.push({ severity: 'warn', category: 'performance', message: `${shadowSpots} shadow-casting spotlights increase per-frame CPU shadow passes`, suggestion: 'Keep at most 1 shadow-casting key spotlight per room.' });
  }

  // --- Art profile & post-processing
  const isNight = (nextScene.environment?.time ?? 12) >= 19 || (nextScene.environment?.time ?? 12) <= 5.5;
  if (nextProfile) {
    if (nextProfile.toneMapping === 'none') {
      penalty += 10;
      findings.push({ severity: 'warn', category: 'visuals', message: 'Tone mapping is disabled; bright skies and neon highlights will clip', suggestion: 'Use ACES or AgX tone mapping.' });
      if (apply) {
        nextProfile.toneMapping = 'aces';
        applied.push('Enabled ACES filmic tone mapping on art profile');
      }
    }
    if (emissiveMaterialsUsed > 0 && !nextProfile.bloom) {
      penalty += 10;
      findings.push({ severity: 'warn', category: 'visuals', message: `Scene uses ${emissiveMaterialsUsed} emissive material(s) but art profile has no bloom`, suggestion: 'Enable subtle bloom (strength ~0.55, threshold ~1.0) so neon and lit signs glow.' });
      if (apply) {
        nextProfile.bloom = { strength: 0.58, radius: 0.5, threshold: 1.0 };
        applied.push('Enabled balanced bloom on art profile for emissive materials');
      }
    } else if (nextProfile.bloom) {
      if (nextProfile.bloom.threshold < 0.8) {
        penalty += 8;
        findings.push({ severity: 'warn', category: 'visuals', message: `Bloom threshold (${nextProfile.bloom.threshold}) is low and can wash out sunlit/character surfaces`, suggestion: 'Raise bloom threshold to >= 0.95.' });
        if (apply) {
          nextProfile.bloom.threshold = 0.98;
          applied.push('Raised bloom threshold to 0.98 to prevent washout');
        }
      } else {
        findings.push({ severity: 'ok', category: 'visuals', message: `Bloom configured (strength ${nextProfile.bloom.strength}, threshold ${nextProfile.bloom.threshold})` });
      }
    }
    if (metallicMaterialsUsed > 0 && (nextProfile.environment ?? 0) <= 0 && !nextScene.world) {
      penalty += 8;
      findings.push({ severity: 'warn', category: 'visuals', message: `Scene uses ${metallicMaterialsUsed} metallic material(s) with no reflection environment`, suggestion: 'Set profile environment intensity to 0.25–0.4.' });
      if (apply) {
        nextProfile.environment = 0.28;
        applied.push('Enabled reflection environment (0.28) for metallic materials');
      }
    }
    if (nextProfile.shadows.enabled && nextProfile.shadows.mapSize < 2048) {
      penalty += 6;
      findings.push({ severity: 'warn', category: 'visuals', message: `Shadow map size (${nextProfile.shadows.mapSize}) can look soft/blocky in large worlds`, suggestion: 'Set shadows.mapSize to 2048.' });
      if (apply) {
        nextProfile.shadows.mapSize = 2048;
        applied.push('Upgraded shadow map resolution to 2048');
      }
    }
  } else if (nextScene.world || emissiveMaterialsUsed > 0) {
    penalty += 10;
    findings.push({ severity: 'info', category: 'visuals', message: 'Scene uses default art profile; a dedicated city/biome profile improves atmosphere and bloom' });
  }

  // --- Imported world settings
  let worldChunks = 0;
  let worldBuildings = 0;
  let viewDistance: number | null = null;
  let biome: string | null = null;
  if (nextScene.world && input.world) {
    worldChunks = input.world.chunks.length;
    worldBuildings = input.world.counts?.['buildings'] ?? 0;
    biome = biomeOf(input.world.origin.lat);
    const halfSpan = Math.max(input.world.bounds.max[0] - input.world.bounds.min[0], input.world.bounds.max[1] - input.world.bounds.min[1]) / 2;
    const recommendedView = Math.min(2600, Math.max(900, Math.round(halfSpan * 0.88)));
    const vd = nextScene.world.viewDistance ?? 1500;
    viewDistance = vd;
    if (vd > halfSpan * 1.15) {
      penalty += 6;
      findings.push({ severity: 'warn', category: 'world', message: `viewDistance (${vd} m) exceeds world radius (${Math.round(halfSpan)} m), exposing the world edge`, suggestion: `Set viewDistance near ${recommendedView} m so fog hides the edge cleanly.` });
      if (apply) {
        nextScene.world.viewDistance = recommendedView;
        viewDistance = recommendedView;
        applied.push(`Tuned world.viewDistance to ${recommendedView} m to hide world edge seamlessly`);
      }
    } else if (vd < halfSpan * 0.5 && halfSpan >= 1200) {
      penalty += 5;
      findings.push({ severity: 'info', category: 'world', message: `viewDistance (${vd} m) is conservative for a ${Math.round(halfSpan)} m world`, suggestion: `Raise viewDistance toward ${recommendedView} m for a wider skyline vista.` });
      if (apply) {
        nextScene.world.viewDistance = recommendedView;
        viewDistance = recommendedView;
        applied.push(`Increased world.viewDistance to ${recommendedView} m for deeper skyline vista`);
      }
    } else {
      findings.push({ severity: 'ok', category: 'world', message: `World "${input.world.id}" (${worldChunks} chunks, ${worldBuildings} buildings, ${biome}), viewDistance ${vd} m` });
    }
    if (isNight && worldBuildings >= 1000) {
      findings.push({ severity: 'ok', category: 'visuals', message: 'Dense urban night scene: skyscraper curtain walls, night water skyline reflections and horizon bounce active automatically' });
    }
  }

  // --- Geometry batching health
  if (boxes.length > 450) {
    penalty += 5;
    findings.push({ severity: 'info', category: 'performance', message: `${boxes.length} static boxes: batched in first/third person, drawn individually in life-sim cutaway` });
  }

  const score = Math.max(0, Math.min(100, 100 - penalty));
  return {
    report: {
      scene: nextScene.id,
      score,
      metrics: {
        staticBoxes: boxes.length,
        walls: walls.length,
        models: models.length,
        lights: lights.length,
        shadowSpots,
        emissiveMaterialsUsed,
        metallicMaterialsUsed,
        worldId: nextScene.world?.id ?? null,
        worldChunks,
        worldBuildings,
        viewDistance,
        biome,
      },
      findings,
      applied,
    },
    nextScene,
    nextProfile,
  };
}

async function main(): Promise<void> {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      scene: { type: 'string' },
      apply: { type: 'boolean', default: false },
      json: { type: 'boolean', default: false },
    },
  });

  const projectDir = resolve(positionals[0] ?? 'examples/m0-fixture');
  const projectPath = join(projectDir, 'project.json');
  const project = JSON.parse(await readFile(projectPath, 'utf8')) as {
    entryScene: string;
    scenes: Record<string, string>;
    artProfiles?: Record<string, string>;
    materials?: Record<string, SurfaceMaterial>;
    worlds?: Record<string, string>;
  };

  const sceneNames = values.scene ? [values.scene] : Object.keys(project.scenes);
  const reports: SceneOptimizationReport[] = [];
  const backups = values.apply ? new Backups(projectDir) : null;
  let wroteAny = false;

  for (const name of sceneNames) {
    const rel = project.scenes[name];
    if (!rel) {
      console.error(`Project has no scene named "${name}"`);
      process.exit(1);
    }
    const sceneFull = join(projectDir, rel);
    const sceneText = await readFile(sceneFull, 'utf8');
    const scene = JSON.parse(sceneText) as SceneFile;
    const profileId = scene.artProfile;
    const profileRel = profileId ? project.artProfiles?.[profileId] : undefined;
    const profileFull = profileRel ? join(projectDir, profileRel) : null;
    const profileText = profileFull ? await readFile(profileFull, 'utf8').catch(() => null) : null;
    const profile = profileText ? (JSON.parse(profileText) as ArtProfile) : null;

    const worldRel = scene.world?.id ? project.worlds?.[scene.world.id] : undefined;
    const world = worldRel ? (JSON.parse(await readFile(join(projectDir, worldRel), 'utf8')) as WorldFile) : null;

    const { report, nextScene, nextProfile } = auditScene({ scene, profile, materials: project.materials ?? {}, world }, values.apply);
    reports.push(report);

    if (values.apply && report.applied.length > 0) {
      const nextSceneText = formatJson(nextScene);
      if (nextSceneText !== sceneText) {
        await backups!.keep(sceneFull, sceneText);
        await writeFile(sceneFull, nextSceneText);
        wroteAny = true;
      }
      if (profileFull && profileText && nextProfile) {
        const nextProfileText = formatJson(nextProfile);
        if (nextProfileText !== profileText) {
          await backups!.keep(profileFull, profileText);
          await writeFile(profileFull, nextProfileText);
          wroteAny = true;
        }
      }
    }
  }

  if (wroteAny) {
    const validation = await validateProject(projectDir);
    if (!validation.ok) {
      for (const problem of validation.problems) console.error(`${problem.file}: ${problem.message}`);
      process.exit(1);
    }
  }

  if (values.json) {
    console.log(JSON.stringify(reports.length === 1 ? reports[0] : reports, null, 2));
    return;
  }

  for (const report of reports) {
    console.log(`\nScene "${report.scene}" — quality/efficiency score: ${report.score}/100`);
    console.log(`  boxes=${report.metrics.staticBoxes} walls=${report.metrics.walls} models=${report.metrics.models} lights=${report.metrics.lights} (shadow spots=${report.metrics.shadowSpots})`);
    for (const finding of report.findings) {
      const tag = finding.severity === 'warn' ? '[WARN]' : finding.severity === 'info' ? '[INFO]' : '[ OK ]';
      console.log(`  ${tag} ${finding.message}${finding.suggestion ? ` -> ${finding.suggestion}` : ''}`);
    }
    for (const change of report.applied) console.log(`  [APPLIED] ${change}`);
  }
}

if (process.argv[1] === import.meta.filename) {
  await main();
}
