import { randomBytes } from 'node:crypto';
import { resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { startWorldServer } from './index.ts';

const { values } = parseArgs({
  options: {
    project: { type: 'string' },
    scene: { type: 'string' },
    port: { type: 'string', default: '8770' },
    seed: { type: 'string' },
  },
});

if (!values.project) {
  console.error('Usage: world-host --project <dir> [--scene <name>] [--port <n>] [--seed <n>]');
  process.exit(2);
}

const projectDir = resolve(values.project);
const data = await loadProject(projectDir, values.scene);
const host = await WorldHost.create({ data, assetBase: '/world/', seed: values.seed ? Number(values.seed) : undefined });
const viewToken = process.env['YURI3D_VIEW_TOKEN'] ?? randomBytes(16).toString('hex');
const server = await startWorldServer({ host, projectDir, viewToken, port: Number(values.port) });
host.start();
console.log(JSON.stringify({ status: 'running', session: host.session, port: server.port, scene: data.scene.id }));

const shutdown = () => {
  host.dispose();
  void server.close().then(() => process.exit(0));
};
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
