import { expect, test, type ConsoleMessage } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

function readLocalAdminToken(): string {
  const e2eHome = process.env.MONIKA_E2E_HOME;
  if (!e2eHome) {
    throw new Error('MONIKA_E2E_HOME environment variable is required for E2E token lookup');
  }
  const tokenPath = path.join(e2eHome, 'data', 'runtime_admin_token');
  return fs.readFileSync(tokenPath, 'utf-8').trim();
}

test.describe('Unified Dynamic Model & Provider Studio E2E', () => {
  test('Provider CRUD + Model CRUD + Discovery Browser persist across reload with zero console errors', async ({
    page,
  }) => {
    test.setTimeout(60_000);
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();

    await page.goto('/?tab=chat_main');
    const header = page.locator('header.liquid-glass-chrome');
    await expect(header.getByText(/\b(DB|SQLITE)\b/)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByPlaceholder('Ask me anything')).toBeVisible({ timeout: 10_000 });
    await header.getByRole('button', { name: 'New Order', exact: true }).click();
    const authDialog = page.getByRole('dialog', { name: /DASHBOARD AUTHENTICATION/i });
    await expect(authDialog).toBeVisible();
    await authDialog.locator('#dashboard-api-key-input').fill(adminToken);
    await authDialog.getByRole('button', { name: 'Authenticate & Connect' }).click();
    await expect(page.getByText('Manual Order Ticket')).toBeVisible({ timeout: 10_000 });
    await page.keyboard.press('Escape');

    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await dockNav.getByRole('button', { name: 'Settings' }).click();
    await expect(page.getByText(/SESSION: OWNER/i)).toBeVisible({ timeout: 10_000 });

    await subNav.getByRole('button', { name: 'LLM', exact: true }).click();
    await expect(page.getByText(/PROVIDER, ROUTER & HARNESS STUDIO/i)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/CUSTOM MODEL CATALOG & LIVE PROBE/i)).toBeVisible({ timeout: 10_000 });

    // Create a custom router provider and verify persistence across browser reload
    await page.getByRole('button', { name: /ADD PROVIDER/i }).click();
    await page.getByLabel('Provider ID').fill('e2e_custom_router');
    await page.getByLabel('Provider display name').fill('E2E Custom Router');
    await page.getByLabel('Provider kind').selectOption('router');
    await page.getByLabel('Provider protocol').selectOption('openai_chat');
    await page.getByLabel('Provider auth mode').selectOption('api_key');
    await page.getByLabel('Provider base URL').fill('https://router.example.com/v1');
    await page.getByLabel('Provider API key env').fill('E2E_CUSTOM_ROUTER_API_KEY');
    await page.getByRole('button', { name: 'SAVE PROVIDER' }).click();
    await expect(page.getByText('E2E Custom Router')).toBeVisible({ timeout: 10_000 });

    await page.reload();
    await expect(header.getByText(/\b(DB|SQLITE)\b/)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByPlaceholder('Ask me anything')).toBeVisible({ timeout: 10_000 });
    await dockNav.getByRole('button', { name: 'Settings' }).click();
    await subNav.getByRole('button', { name: 'LLM', exact: true }).click();
    await expect(page.getByText(/PROVIDER, ROUTER & HARNESS STUDIO/i)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText('E2E Custom Router')).toBeVisible({ timeout: 10_000 });

    // Edit provider display name
    await page.getByLabel('Edit provider e2e_custom_router').click();
    await page.getByLabel('Provider display name').fill('E2E Updated Router');
    await page.getByRole('button', { name: 'SAVE PROVIDER' }).click();
    await expect(page.getByText('E2E Updated Router')).toBeVisible({ timeout: 10_000 });

    // Register advanced model targeting the custom router provider
    await page.getByRole('button', { name: '+ ADVANCED MODEL' }).click();
    const editorDialog = page.getByRole('dialog', { name: 'Model Editor' });
    await expect(editorDialog).toBeVisible();
    await editorDialog.getByLabel('Editor Model ID').fill('e2e-custom/model-alpha');
    await editorDialog.getByLabel('Editor Provider').selectOption('e2e_custom_router');
    await editorDialog.getByLabel('Editor Wire Model').fill('model-alpha');
    await editorDialog.getByLabel('Editor Display Name').fill('E2E Model Alpha');
    await editorDialog.getByRole('button', { name: 'SAVE MODEL SPEC' }).click();

    const searchInput = page.getByLabel('Search catalog models');
    await searchInput.fill('e2e-custom/model-alpha');
    await expect(page.getByLabel('Edit model e2e-custom/model-alpha')).toBeVisible({ timeout: 10_000 });

    // Update model via Editor
    await page.getByLabel('Edit model e2e-custom/model-alpha').click();
    const editDialog = page.getByRole('dialog', { name: 'Model Editor' });
    await editDialog.getByLabel('Editor Display Name').fill('E2E Model Alpha Revised');
    await editDialog.getByRole('button', { name: 'SAVE MODEL SPEC' }).click();
    await expect(page.getByRole('status')).toContainText(/Saved model/i, { timeout: 10_000 });

    // Open and close Discovery Browser cleanly
    await page.getByRole('button', { name: 'DISCOVERY', exact: true }).click();
    const discoveryDialog = page.getByRole('dialog', { name: 'Discovery Browser' });
    await expect(discoveryDialog).toBeVisible();
    await discoveryDialog.getByRole('button', { name: 'CLOSE', exact: true }).click();
    await expect(discoveryDialog).toBeHidden();

    // Clean up created model & provider so E2E state stays tidy
    await page.getByLabel('Delete model e2e-custom/model-alpha').click();
    await expect(page.getByText(/Deleted model 'e2e-custom\/model-alpha'/i)).toBeVisible({ timeout: 10_000 });
    await searchInput.fill('');

    await page.getByLabel('Delete provider e2e_custom_router').click();
    await expect(page.getByText('E2E Updated Router')).toBeHidden({ timeout: 10_000 });

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
