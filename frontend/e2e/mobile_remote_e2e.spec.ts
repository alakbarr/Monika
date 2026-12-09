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
});
