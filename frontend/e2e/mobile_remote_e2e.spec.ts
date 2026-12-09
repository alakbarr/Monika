import { expect, test, type ConsoleMessage } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

function readLocalAdminToken(): string {
  const e2eHome = process.env.MONIKA_E2E_HOME;
  if (!e2eHome) {
    throw new Error('MONIKA_E2E_HOME environment variable is required for E2E token lookup');
  }
  return fs.readFileSync(path.join(e2eHome, 'data', 'runtime_admin_token'), 'utf-8').trim();
}

test.describe('Monika Mobile Remote Shell E2E (390x844 Viewport + Real FastAPI)', () => {
  test('Mobile Journey 1: Renders 5-tab thumb navigation without Web PTY and switches all 5 views cleanly', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    await page.addInitScript((tok: string) => {
      window.sessionStorage.setItem('dashboard_api_key', tok);
    }, adminToken);

    await page.goto('/');

    const mobileNav = page.getByRole('navigation', { name: 'Mobile Remote Navigation' });
    await expect(mobileNav).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText('NET EQUITY')).toBeVisible();
    await expect(page.getByRole('navigation', { name: 'Workspace Navigation', exact: true })).toHaveCount(0);
    await expect(page.getByText(/SYSTEM TERMINAL PTY/i)).toHaveCount(0);

    // Switch across all 5 mobile tabs cleanly
    await mobileNav.getByRole('button', { name: 'Positions' }).click();
    await expect(page.getByText(/PENDING HITL APPROVALS/i)).toBeVisible();
    await expect(page.getByText(/OPEN POSITIONS/i)).toBeVisible();

    await mobileNav.getByRole('button', { name: 'Chat AI' }).click();
    await expect(page.getByPlaceholder('Ask me anything')).toBeVisible({ timeout: 10_000 });

    await mobileNav.getByRole('button', { name: 'Risk' }).click();
    await expect(page.getByText(/MECHANICAL FORTRESS/i)).toBeVisible({ timeout: 10_000 });

    await mobileNav.getByRole('button', { name: 'Control' }).click();
    await expect(page.getByText(/EMERGENCY KILL-SWITCH/i)).toBeVisible();

    await mobileNav.getByRole('button', { name: 'Cockpit' }).click();
    await expect(page.getByText('NET EQUITY')).toBeVisible();

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Mobile Journey 2: Slide-to-Kill ignores partial slide <92%, triggers Halt >=92%, and recovers cleanly', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    await page.addInitScript((tok: string) => {
      window.sessionStorage.setItem('dashboard_api_key', tok);
    }, adminToken);

    await page.goto('/');
    const mobileNav = page.getByRole('navigation', { name: 'Mobile Remote Navigation' });
    await mobileNav.getByRole('button', { name: 'Control' }).click();

    const killCard = page.getByRole('region', { name: 'Emergency Kill Control' });
    await expect(killCard.getByText('ARMED')).toBeVisible({ timeout: 10_000 });

    const slider = killCard.getByLabel('Slide to Emergency Kill');

    // Partial slide (50% < 92%) must snap back to 0 without halting trading
    await slider.fill('50');
    await slider.dispatchEvent('pointerup');
    await expect(slider).toHaveValue('0');
    const preRiskRes = await page.request.get('/api/v1/risk', {
      headers: { 'X-API-Key': adminToken },
    });
    expect(preRiskRes.ok()).toBe(true);
    const preRisk = (await preRiskRes.json()) as { trading_paused?: boolean };
    expect(preRisk.trading_paused).toBe(false);

    try {
      // Full slide >= 92% executes real POST /api/v1/actions/emergency-kill
      await slider.fill('96');
      await expect(killCard.getByText('HALTED')).toBeVisible({ timeout: 10_000 });

      const haltedRiskRes = await page.request.get('/api/v1/risk', {
        headers: { 'X-API-Key': adminToken },
      });
      expect(haltedRiskRes.ok()).toBe(true);
      const haltedRisk = (await haltedRiskRes.json()) as { trading_paused?: boolean };
      expect(haltedRisk.trading_paused).toBe(true);

      // Clean recovery
      await killCard.getByRole('button', { name: /Resume Trading/i }).click();
      await expect(killCard.getByText('ARMED')).toBeVisible({ timeout: 10_000 });
    } finally {
      // Always guarantee clean un-paused backend state even if assertion failed
      await page.request.post('/api/v1/actions/resume', {
        headers: { 'X-API-Key': adminToken },
        data: {},
      });
    }

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Mobile Journey 3: Compact QR pairing with multi-endpoint failover and fail-closed instant device revoke', async ({
    page,
    baseURL,
  }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    const liveOrigin = new URL(baseURL ?? 'http://127.0.0.1:8000').origin;

    // 1. Mint a real <=200B QR pairing challenge from live FastAPI
    const chalRes = await page.request.post('/api/v1/remote/pair/challenge', {
      headers: { 'X-API-Key': adminToken },
    });
    expect(chalRes.ok()).toBe(true);
    const chal = (await chalRes.json()) as { otp_code: string; qr_uri: string; cert_pin_sha256: string };
    expect(Buffer.byteLength(chal.qr_uri, 'utf-8')).toBeLessThanOrEqual(200);
    expect(chal.qr_uri).toMatch(/^monika:\/\/pair\?/);

    // 2. Open Mobile Remote Shell on 0-node idle screen (QrPairingWelcome)
    await page.addInitScript(() => {
      window.localStorage.clear();
      window.localStorage.setItem('monika_remote_only_v1', 'true');
    });
    await page.goto('/');
    await expect(page.getByText('0-NODE IDLE')).toBeVisible({ timeout: 10_000 });

    // 3. Pair using a multi-endpoint list where endpoint #1 is unreachable (simulating LAN->4G failover)
    await page.getByRole('button', { name: /Scan QR|Tambah Node/i }).click();
    const dialog = page.getByRole('dialog', { name: 'Add Remote Node' });
    await expect(dialog).toBeVisible();

    await dialog.getByLabel('Node Endpoint URL').fill(`http://127.0.0.1:1, ${liveOrigin}`);
    await dialog.getByLabel('Pairing OTP Code').fill(chal.otp_code);
    await dialog.getByLabel('Node Friendly Label').fill('Android E2E Node');
    await dialog.getByLabel('Client Device Name').fill('Pixel 9 E2E');
    await dialog.getByRole('button', { name: /Pair & Connect/i }).click();

    await expect(dialog).toBeHidden({ timeout: 10_000 });
    await expect(page.getByRole('navigation', { name: 'Mobile Remote Navigation' })).toBeVisible({ timeout: 10_000 });

    // 4. Verify real paired device exists and authenticates with X-Device-Token, then revoke fail-closed
    const listRes = await page.request.get('/api/v1/remote/devices', {
      headers: { 'X-API-Key': adminToken },
    });
    expect(listRes.ok()).toBe(true);
    const listBody = (await listRes.json()) as { devices: Array<{ id: string; device_name: string }> };
    const paired = listBody.devices.find((d) => d.device_name === 'Pixel 9 E2E');
    expect(paired).toBeDefined();

    // Retrieve device token stored in web sessionStorage by nativeBridge
    const deviceToken = await page.evaluate(() => {
      for (let i = 0; i < window.sessionStorage.length; i += 1) {
        const k = window.sessionStorage.key(i);
        if (k && k.startsWith('monika_keystore_v1:node_token:')) {
          return window.sessionStorage.getItem(k);
        }
      }
      return null;
    });
    expect(deviceToken).toMatch(/^mkd_/);

    const beforeRevoke = await page.request.get('/api/v1/overview', {
      headers: { 'X-Device-Token': deviceToken! },
    });
    expect(beforeRevoke.ok()).toBe(true);

    // 5. Instant Revoke -> subsequent request with same mkd_* token MUST fail closed with HTTP 401
    const revokeRes = await page.request.delete(`/api/v1/remote/devices/${paired!.id}`, {
      headers: { 'X-API-Key': adminToken },
    });
    expect(revokeRes.ok()).toBe(true);

    const afterRevoke = await page.request.get('/api/v1/overview', {
      headers: { 'X-Device-Token': deviceToken! },
    });
    expect(afterRevoke.status()).toBe(401);
    expect(pageErrors).toEqual([]);
  });
});
