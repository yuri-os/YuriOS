import { defineConfig } from '@playwright/test';

export const VIEW_TOKEN = 'e2e-view-token';
export const BRIDGE_TOKEN = 'e2e-bridge-token';
export const PORT = 8771;

/** Requests the real GPU. The view's stats report which renderer was actually used. */
export const GPU_ARGS = ['--no-sandbox', '--enable-gpu', '--ignore-gpu-blocklist'];

export default defineConfig({
  testDir: './tests/e2e',
  outputDir: './test-results',
  timeout: 240_000,
  expect: { timeout: 60_000 },
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: {
    viewport: { width: 1280, height: 720 },
    headless: process.env['YURI3D_HEADED'] !== '1',
    launchOptions: { args: GPU_ARGS },
    screenshot: 'only-on-failure',
  },
});
