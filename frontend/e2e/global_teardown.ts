import fs from 'node:fs';
import path from 'node:path';

export default async function globalTeardown(): Promise<void> {
  const e2eHome = process.env.MONIKA_E2E_HOME;
  if (!e2eHome) return;

  const resolved = path.resolve(e2eHome);
  const port = process.env.MONIKA_E2E_PORT || '18765';
  const tokenPath = path.join(resolved, 'data', 'runtime_admin_token');

  try {
    if (fs.existsSync(tokenPath)) {
      const token = fs.readFileSync(tokenPath, 'utf-8').trim();
      if (token) {
        await fetch(`http://127.0.0.1:${port}/api/v1/actions/shutdown`, {
          method: 'POST',
          headers: { 'X-API-Key': token },
        }).catch(() => {});
      }
    }
  } catch {
    // Best-effort graceful shutdown before file cleanup
  }

  for (let attempt = 0; attempt < 20; attempt += 1) {
    try {
      if (!fs.existsSync(resolved)) return;
      fs.rmSync(resolved, { recursive: true, force: true });
      if (!fs.existsSync(resolved)) return;
    } catch {
      // Wait for Uvicorn/SQLite handles to finish releasing
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
}
