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

test.describe('Monika Desktop Onboarding Hub & Multi-Node Switcher E2E', () => {
  test('Journey 10: /setup 4-step Onboarding Hub, real 185B QR pairing challenge, trader profile save, and Spotlight Tour', async ({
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

    await page.goto('/?onboarding=1');
    await expect(page.getByText('SETUP MONIKA')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText('PAPER SAFE DEFAULT')).toBeVisible();

    // Language toggle ID <-> EN
    await page.getByRole('button', { name: 'EN', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Set Up Monika' })).toBeVisible();
    await page.getByRole('button', { name: /ID/i }).click();
    await expect(page.getByRole('heading', { name: 'Siapkan Monika' })).toBeVisible();

    // Step 1 fail-closed empty API key check
    await page.getByRole('button', { name: /Tes & Simpan/i }).click();
    await expect(page.getByRole('alert')).toContainText(/API key is required/i);

    // Step 2 -> verify live poll toggle & proceed in Simulation Mode
    await page.getByRole('button', { name: /2\. MetaTrader 5/i }).click();
    await expect(page.getByRole('button', { name: /Live Poll:/i })).toBeVisible({ timeout: 10_000 });
    await page.getByRole('button', { name: /Lanjut Mode Simulasi/i }).click();

    // Step 3 -> real POST /api/v1/remote/pair/challenge -> 185B QR rendered cleanly
    await expect(page.getByRole('button', { name: /Buat QR Pairing/i })).toBeVisible();
    await page.getByRole('button', { name: /Buat QR Pairing/i }).click();
    await expect(page.getByAltText('Monika Pairing QR Code')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/Expires in \d+s · URI \d+ bytes/i)).toBeVisible();

    // Step 4 -> save Balanced profile (keeps existing E2E risk_pct 1.0%) via real POST /api/v1/onboarding/trader-profile
    await page.getByRole('button', { name: /4\. Profil & Tools/i }).click();
    await page.getByRole('button', { name: /Balanced/i }).click();
    await page.getByRole('button', { name: /Simpan Profil Risiko/i }).click();
    await expect(page.getByText(/Trader profile and RiskGate limits saved cleanly/i)).toBeVisible({ timeout: 10_000 });

    // Launch Monika -> opens 4-stop Spotlight Tour -> Finish cleanly
    await page.getByRole('button', { name: /Mulai Monika/i }).click();
    await expect(page.getByText(/SPOTLIGHT TOUR · 1\/4/i)).toBeVisible({ timeout: 10_000 });
    await page.getByRole('button', { name: /Lanjut/i }).click();
    await page.getByRole('button', { name: /Lanjut/i }).click();
    await page.getByRole('button', { name: /Lanjut/i }).click();
    await expect(page.getByText(/SPOTLIGHT TOUR · 4\/4/i)).toBeVisible();
    await page.getByRole('button', { name: /Selesai/i }).click();
    await expect(page.getByText(/SPOTLIGHT TOUR/i)).toHaveCount(0);
    await expect.poll(() => new URL(page.url()).searchParams.has('onboarding')).toBe(false);

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 11: Header Node Switcher, AddNodeModal URI parser, SyncToVpsModal, and Settings RemoteDevicesCard', async ({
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
    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await dockNav.getByRole('button', { name: 'Settings' }).click();
    await subNav.getByRole('button', { name: 'App', exact: true }).click();
    await expect(page.getByText(/REMOTE DEVICES & QR PAIRING/i)).toBeVisible({ timeout: 10_000 });

    // Generate pairing challenge right from Settings -> App
    await page.getByRole('button', { name: /PAIR NEW DEVICE \(QR\)/i }).click();
    await expect(page.getByAltText('Device Pairing QR')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/OTP:/i)).toBeVisible();

    // Open Header Node Switcher -> Add Node Modal -> live URI parser
    await page.getByRole('button', { name: 'Node Switcher' }).click();
    await expect(page.getByRole('menu', { name: 'Node Switcher Menu' })).toBeVisible();
    await page.getByRole('button', { name: /Tambah Node \/ VPS/i }).click();

    const addDialog = page.getByRole('dialog', { name: 'Add Remote Node' });
    await expect(addDialog).toBeVisible();
    await addDialog
      .getByLabel('Pairing URI')
      .fill('monika://pair?e=https://127.0.0.1:18765&c=AB12-CD34&p=testpin43&n=VPS+SG');
    await expect(addDialog.getByLabel('Node Endpoint URL')).toHaveValue('https://127.0.0.1:18765');
    await expect(addDialog.getByLabel('Pairing OTP Code')).toHaveValue('AB12-CD34');
    await expect(addDialog.getByLabel('Node Friendly Label')).toHaveValue('VPS SG');
    await addDialog.getByRole('button', { name: 'Cancel' }).click();
    await expect(addDialog).toHaveCount(0);

    // Open G45 Allowlist Sync modal and close via Escape
    await page.getByRole('button', { name: 'Node Switcher' }).click();
    await page.getByRole('button', { name: /Sync ke VPS/i }).click();
    const syncDialog = page.getByRole('dialog', { name: 'Sync Configuration to VPS' });
    await expect(syncDialog).toBeVisible();
    await expect(syncDialog.getByText(/ALLOWLIST SYNC TO TARGET NODE \(G45\)/i)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(syncDialog).toHaveCount(0);

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
