import { chromium, defineConfig } from '@playwright/test';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const E2E_PORT = 18765;
const E2E_BASE_URL = `http://127.0.0.1:${E2E_PORT}`;

const e2eHome =
  process.env.MONIKA_E2E_HOME ||
  fs.mkdtempSync(path.join(os.tmpdir(), 'monika-fe-e2e-'));
process.env.MONIKA_E2E_HOME = e2eHome;

const currentDir = path.dirname(fileURLToPath(import.meta.url));
function resolvePythonExecutable(): string {
  if (process.env.MONIKA_E2E_PYTHON) {
    return process.env.MONIKA_E2E_PYTHON;
  }
  const winVenv = path.resolve(currentDir, '..', 'venv', 'Scripts', 'python.exe');
  if (fs.existsSync(winVenv)) {
    return winVenv;
  }
  const posixVenv = path.resolve(currentDir, '..', 'venv', 'bin', 'python');
  if (fs.existsSync(posixVenv)) {
    return posixVenv;
  }
  return process.platform === 'win32' ? 'python' : 'python3';
}
const pythonExe = resolvePythonExecutable();

function resolveChromiumExecutable(): string | undefined {
  const defaultPath = chromium.executablePath();
  if (fs.existsSync(defaultPath)) {
    return undefined;
  }
  const cacheRoot =
    process.env.PLAYWRIGHT_BROWSERS_PATH ||
    (process.platform === 'win32'
      ? path.join(process.env.LOCALAPPDATA || '', 'ms-playwright')
      : path.join(os.homedir(), '.cache', 'ms-playwright'));
  if (!cacheRoot || !fs.existsSync(cacheRoot)) {
    return undefined;
  }
  const candidates = fs
    .readdirSync(cacheRoot)
    .filter((entry) => entry.startsWith('chromium_headless_shell-') || entry.startsWith('chromium-'))
    .sort()
    .reverse();
  for (const dir of candidates) {
    const shellBin = path.join(cacheRoot, dir, 'chrome-headless-shell-win64', 'chrome-headless-shell.exe');
    if (fs.existsSync(shellBin)) return shellBin;
    const fullBin = path.join(cacheRoot, dir, 'chrome-win64', 'chrome.exe');
    if (fs.existsSync(fullBin)) return fullBin;
  }
  return undefined;
}

const resolvedExecutablePath = resolveChromiumExecutable();

export default defineConfig({
  testDir: './e2e',
  testMatch: /.*\.spec\.ts/,
  timeout: 30_000,
  retries: 0,
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  globalTeardown: './e2e/global_teardown.ts',
  use: {
    baseURL: E2E_BASE_URL,
    headless: true,
    trace: 'retain-on-failure',
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
  },
  projects: [
    {
      name: 'chromium',
      testIgnore: /mobile_.*\.spec\.ts/,
      use: {
        browserName: 'chromium',
        ...(resolvedExecutablePath ? { launchOptions: { executablePath: resolvedExecutablePath } } : {}),
      },
    },
    {
      name: 'mobile-chromium',
      testMatch: /mobile_.*\.spec\.ts/,
      use: {
        browserName: 'chromium',
        viewport: { width: 390, height: 844 },
        hasTouch: true,
        isMobile: true,
        ...(resolvedExecutablePath ? { launchOptions: { executablePath: resolvedExecutablePath } } : {}),
      },
    },
  ],
  webServer: {
    command: `"${pythonExe}" e2e/start_e2e_server.py`,
    url: `${E2E_BASE_URL}/api/v1/health`,
    reuseExistingServer: false,
    timeout: 45_000,
    env: {
      ...process.env,
      MONIKA_E2E_HOME: e2eHome,
      MONIKA_E2E_PORT: String(E2E_PORT),
    },
  },
});
