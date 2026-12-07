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

test.describe('Monika Live Dashboard E2E (Real FastAPI + SQLite + RiskGate)', () => {
  test('Journey 1: Dashboard loads cleanly with zero console/page errors and real FastAPI telemetry', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');

    const header = page.locator('header.liquid-glass-chrome');
    await expect(header).toBeVisible();
    await expect(header.getByText('PAPER')).toBeVisible();
    await expect(header.getByText(/\b(DB|SQLITE)\b/)).toBeVisible({ timeout: 10_000 });
    await expect(header.getByText('STREAM')).toBeVisible({ timeout: 10_000 });
    await expect(header.getByRole('button', { name: 'New Order', exact: true })).toBeVisible();
    await expect(page.locator('#pause-trading-btn')).toBeVisible();
    await expect(page.locator('#emergency-halt-btn')).toBeVisible();
    await expect(header.getByText('MT5', { exact: true })).toBeVisible();
    await expect(page.getByPlaceholder('Ask me anything')).toBeVisible();

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 2: Navigates across all 7 Swiss Editorial workspaces without runtime errors', async ({ page }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await expect(dockNav).toBeVisible();

    await dockNav.getByRole('button', { name: 'Brief & Data' }).click();
    await expect(page.getByRole('main')).toContainText(/Macro Synthesis|No daily brief/i);

    await subNav.getByRole('button', { name: 'Asset Analysis' }).click();
    await expect(page.getByRole('main')).toContainText(/Dispatches/i);

    await subNav.getByRole('button', { name: 'Trade Signals' }).click();
    await expect(page.getByRole('main')).toContainText(/AI & Quant|Triggers & MT5/i);

    await subNav.getByRole('button', { name: 'News' }).click();
    await expect(page.getByRole('main')).toContainText(/RSS Only|articles/i);

    await subNav.getByRole('button', { name: 'Twitter' }).click();
    await expect(page.getByRole('main')).toContainText(/All Handles|tweets/i);

    await subNav.getByRole('button', { name: 'VIX' }).click();
    await expect(page.getByRole('main')).toContainText(/EURUSD|VIX/i);

    await subNav.getByRole('button', { name: 'CME FedWatch' }).click();
    await expect(page.getByRole('main')).toContainText(/FEDWATCH|FOMC/i);

    await subNav.getByRole('button', { name: 'Sentiment' }).click();
    await expect(page.getByRole('main')).toContainText(/SENTIMENT|FEAR & GREED/i);

    await subNav.getByRole('button', { name: 'Calendar & COT' }).click();
    await expect(page.getByRole('main')).toContainText(/CALENDAR|COT/i);

    await dockNav.getByRole('button', { name: 'Terminal' }).click();
    await expect(page.getByRole('main')).toContainText(/POSITION LEDGER/i);

    await dockNav.getByRole('button', { name: 'Performance' }).click();
    await expect(page.getByRole('main')).toContainText(/performance|graduation|equity|paper/i);

    await dockNav.getByRole('button', { name: 'Lab' }).click();
    await expect(page.getByRole('main')).toContainText(/backtest/i);

    await dockNav.getByRole('button', { name: 'Settings' }).click();
    await expect(page.getByRole('main')).toContainText(/configuration|paper_trading|risk/i);

    await dockNav.getByRole('button', { name: 'System' }).click();
    await expect(page.getByRole('main')).toContainText(/mechanical fortress|risk|drawdown/i);

    await subNav.getByRole('button', { name: 'Pipeline DAG' }).click();
    await expect(page.getByRole('main')).toContainText(/pipeline|graph|steer/i);

    await subNav.getByRole('button', { name: 'Traces & Activity' }).click();
    await expect(page.getByRole('main')).toContainText(/trace|observability|lineage|activity/i);

    await dockNav.getByRole('button', { name: 'Chat' }).click();
    await expect(page.getByPlaceholder('Ask me anything')).toBeVisible();

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 3: Submits real Manual Paper Order via UI -> RiskGate -> SQLite -> visible in UI', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/?tab=trading_terminal');
    const header = page.locator('header.liquid-glass-chrome');
    await header.getByRole('button', { name: 'New Order', exact: true }).click();

    const authDialog = page.getByRole('dialog', { name: /DASHBOARD AUTHENTICATION/i });
    await expect(authDialog).toBeVisible();
    await authDialog.locator('#dashboard-api-key-input').fill(readLocalAdminToken());
    await authDialog.getByRole('button', { name: 'Authenticate & Connect' }).click();

    const orderDialog = page.getByRole('dialog');
    await expect(orderDialog.getByText('Manual Order Ticket')).toBeVisible();

    await orderDialog.getByPlaceholder('Optional SL').fill('1.08000');
    await orderDialog.getByPlaceholder('Optional TP').fill('1.09500');

    const submitBtn = orderDialog.getByRole('button', { name: /SUBMIT BUY 0\.1 LOTS/i });
    await expect(submitBtn).toBeEnabled({ timeout: 10_000 });
    await submitBtn.click();

    await expect(orderDialog.getByText(/Order executed successfully!/i)).toBeVisible();
    await expect(orderDialog).toBeHidden({ timeout: 5_000 });

    const table = page.locator('table.ws-clean-table');
    await expect(table).toBeVisible();
    await expect(table).toContainText('EURUSD');
    await expect(table).toContainText('0.1');

    // Reload browser page cleanly to verify SQLite persistence across sessions
    await page.reload();
    await expect(page.locator('table.ws-clean-table')).toContainText('EURUSD');
    await expect(page.locator('table.ws-clean-table')).toContainText('BUY');

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 4: Triggers real Emergency Kill Switch via UI -> verifies HALTED state -> resumes cleanly', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    await page.goto('/');
    const header = page.locator('header.liquid-glass-chrome');

    await page.locator('#emergency-halt-btn').click();
    const killModal = page.getByRole('dialog');
    await expect(killModal.getByText('Emergency Circuit Breaker')).toBeVisible();
    await killModal.getByRole('button', { name: 'Liquidate & Halt Now' }).click();

    await expect(header.getByText('■ HALTED')).toBeVisible({ timeout: 10_000 });
    const resumeBtn = header.getByRole('button', { name: 'Resume Trading' });
    await expect(resumeBtn).toBeVisible();

    const haltedRiskRes = await page.request.get('/api/v1/risk');
    expect(haltedRiskRes.ok()).toBe(true);
    const haltedRisk = (await haltedRiskRes.json()) as { trading_paused?: boolean };
    expect(haltedRisk.trading_paused).toBe(true);

    // Clean recovery via UI confirmation modal
    await resumeBtn.click();
    const resumeModal = page.getByRole('dialog');
    await expect(resumeModal.getByText('Resume Autonomous Trading')).toBeVisible();
    await resumeModal.getByRole('button', { name: 'Resume Trading' }).click();

    await expect(header.getByText('■ HALTED')).toBeHidden({ timeout: 10_000 });
    const resumedRiskRes = await page.request.get('/api/v1/risk');
    expect(resumedRiskRes.ok()).toBe(true);
    const resumedRisk = (await resumedRiskRes.json()) as { trading_paused?: boolean };
    expect(resumedRisk.trading_paused).toBe(false);

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 5: Fail-closed auth & RiskGate bad-order rejection boundaries hold', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    // 1. Invalid API key must be rejected fail-closed with 401
    const badKeyRes = await page.request.post('/api/v1/actions/emergency-kill', {
      headers: { 'X-API-Key': 'invalid-e2e-api-key-999' },
      data: {},
    });
    expect(badKeyRes.status()).toBe(401);

    // 2. Spoofed X-Forwarded-For remote locality must lose localhost privilege (401/403)
    const spoofedRemoteRes = await page.request.post('/api/v1/actions/emergency-kill', {
      headers: { 'X-Forwarded-For': '203.0.113.50' },
      data: {},
    });
    expect([401, 403]).toContain(spoofedRemoteRes.status());

    // 3. Forged/un-previewed order submit without preview_token must fail closed with 422
    const unpreviewedRes = await page.request.post('/api/v1/orders/submit', {
      headers: { 'X-API-Key': readLocalAdminToken() },
      data: {
        symbol: 'EURUSD',
        direction: 'buy',
        order_type: 'buy',
        volume: 0.1,
        sl: 1.08,
      },
    });
    expect(unpreviewedRes.status()).toBe(422);

    // 4. UI Manual Order with invalid BUY geometry (SL above current entry) blocks submission
    await page.goto('/?tab=trading_terminal');
    const header = page.locator('header.liquid-glass-chrome');
    await header.getByRole('button', { name: 'New Order', exact: true }).click();

    const authDialog = page.getByRole('dialog', { name: /DASHBOARD AUTHENTICATION/i });
    await authDialog.locator('#dashboard-api-key-input').fill(readLocalAdminToken());
    await authDialog.getByRole('button', { name: 'Authenticate & Connect' }).click();

    const orderDialog = page.getByRole('dialog');
    await expect(orderDialog.getByText('Manual Order Ticket')).toBeVisible();
    await orderDialog.getByPlaceholder('Optional SL').fill('1.12000');
    await orderDialog.getByPlaceholder('Optional TP').fill('1.09500');

    await expect(orderDialog.getByText(/geometry violation|Stop loss/i)).toBeVisible({ timeout: 10_000 });
    await expect(orderDialog.getByRole('button', { name: /SUBMIT BUY 0\.1 LOTS/i })).toBeDisabled();

    expect(pageErrors).toEqual([]);
  });

  test('Journey 6: Pro Chart panes, persistent drawing, Pending Limit modify/cancel, and Closed Trade History + CSV', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    await page.goto('/?tab=trading_terminal');

    // Unlock docked Order Desk via AuthModal button
    const unlockBtn = page.getByRole('button', { name: 'UNLOCK ORDER DESK' });
    await expect(unlockBtn).toBeVisible({ timeout: 10_000 });
    await unlockBtn.click();
    const authDialog = page.getByRole('dialog', { name: /DASHBOARD AUTHENTICATION/i });
    await authDialog.locator('#dashboard-api-key-input').fill(adminToken);
    await authDialog.getByRole('button', { name: 'Authenticate & Connect' }).click();

    // 1. Verify Pro Chart 1 / 2 / 3 pane buttons and persisted Drawing API roundtrip
    await page.getByRole('button', { name: /1 · FULL CHART/i }).click();
    await page.getByRole('button', { name: /3 · CHART \+ 2 IND/i }).click();
    const drawCreate = await page.request.post('/api/v1/market/drawings/EURUSD', {
      headers: { 'X-API-Key': adminToken },
      data: { drawing_type: 'horizontal', timeframe: 'H4', label: 'E2E Sup', points: [{ time: 1732204800, price: 1.081 }] },
    });
    expect(drawCreate.ok()).toBe(true);
    await page.reload();
    await expect(page.getByText('OBJECTS: 1')).toBeVisible({ timeout: 10_000 });

    // 2. Place a Pending BUY_LIMIT order via docked Order Ticket, Modify it, then Cancel it
    await page.getByLabel('Order Execution Type').selectOption('limit');
    await page.getByPlaceholder('Required Trigger').fill('1.08300');
    await page.getByPlaceholder('Optional SL').fill('1.08000');
    await page.getByPlaceholder('Optional TP').fill('1.09200');
    const pendingSubmit = page.getByRole('button', { name: /SUBMIT BUY LIMIT 0\.1 LOTS/i });
    await expect(pendingSubmit).toBeEnabled({ timeout: 10_000 });
    await pendingSubmit.click();
    await expect(page.getByText(/Pending BUY_LIMIT placed!/i)).toBeVisible({ timeout: 10_000 });

    await page.getByRole('button', { name: /PENDING ORDERS \(1\)/i }).click();
    await expect(page.getByText('BUY_LIMIT', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: /MODIFY/i }).first().click();
    await page.getByLabel('Modify Trigger Price').fill('1.08250');
    await page.getByRole('button', { name: /SAVE & RE-VALIDATE/i }).click();
    await expect(page.getByRole('button', { name: /CANCEL/i }).first()).toBeVisible();
    await page.getByRole('button', { name: /CANCEL/i }).first().click();
    await expect(page.getByRole('button', { name: /PENDING ORDERS \(0\)/i })).toBeVisible({ timeout: 10_000 });

    // 3. Navigate to Performance -> Trade History & verify API + CSV endpoint
    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await dockNav.getByRole('button', { name: 'Performance' }).click();
    await subNav.getByRole('button', { name: 'Trade History' }).click();
    await expect(page.getByRole('heading', { name: /Closed Trade History/i })).toBeVisible({ timeout: 10_000 });

    const csvRes = await page.request.get('/api/v1/trades/history/export', {
      headers: { 'X-API-Key': adminToken },
    });
    expect(csvRes.status()).toBe(200);
    expect(csvRes.headers()['content-type']).toContain('text/csv');

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 7: Strategy Studio Visual/Python validation & Benchmark Lab smoke', async ({ page }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    await page.goto('/?tab=strategy_backtest');

    // Open Strategy Studio & authenticate via header New Order modal or AuthModal
    await page.getByRole('button', { name: /STRATEGY STUDIO/i }).click();
    await expect(page.getByText('STRATEGY STUDIO WORKBENCH')).toBeVisible({ timeout: 10_000 });

    // Export Visual -> Python & test fail-closed AST frame escape block
    await page.getByLabel('Strategy Name').fill('E2E Golden Pulse');
    await page.getByRole('button', { name: 'EXPORT TO PYTHON' }).click();
    await expect(page.getByLabel('Python Strategy Code')).toBeVisible({ timeout: 10_000 });

    const codeEditor = page.getByLabel('Python Strategy Code');
    await codeEditor.fill('def evaluate(bars, indicators):\n    return bars.gi_frame\n');
    await page.getByRole('button', { name: 'VALIDATE SANDBOX AST' }).click();
    await expect(page.getByText(/Disallowed attribute 'gi_frame'/i)).toBeVisible({ timeout: 10_000 });

    // Restore clean code, validate, save, reload, verify persistence, and delete
    await codeEditor.fill('def evaluate(bars, indicators):\n    return None\n');
    await page.getByRole('button', { name: 'VALIDATE SANDBOX AST' }).click();
    await expect(page.getByText(/AST sandbox security/i)).toBeVisible({ timeout: 10_000 });

    // Create & delete via REST with admin token + verify in UI
    const createRes = await page.request.post('/api/v1/backtest/strategies', {
      headers: { 'X-API-Key': adminToken },
      data: {
        name: 'E2E Saved Strat',
        mode: 'python',
        symbol: 'XAUUSD',
        timeframe: 'H1',
        python_code: 'def evaluate(bars, indicators):\n    return None\n',
      },
    });
    expect(createRes.ok()).toBe(true);
    const createdJson = await createRes.json();
    const stratId = createdJson.strategy.id;

    await page.reload();
    await page.getByRole('button', { name: /STRATEGY STUDIO/i }).click();
    await expect(page.getByText('E2E Saved Strat')).toBeVisible({ timeout: 10_000 });

    const delRes = await page.request.delete(`/api/v1/backtest/strategies/${encodeURIComponent(stratId)}`, {
      headers: { 'X-API-Key': adminToken },
    });
    expect(delRes.ok()).toBe(true);

    // Navigate to LLM Benchmark Lab
    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await dockNav.getByRole('button', { name: 'Lab' }).click();
    await subNav.getByRole('button', { name: 'LLM Benchmark' }).click();
    await expect(page.getByText('SELECT TASK ROLE TO EVALUATE')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText('AGENT GROUP:')).toBeVisible({ timeout: 10_000 });

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 8: 7-tab Settings, Engine & Data, Global Search, Restricted Assets, Safe-Mode Downgrade + Kill Reachability + Elevate, Vault & Harness Telemetry', async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();

    // Authenticate first via NEW ORDER modal (avoids initial unauthenticated 401 console noise on Admin Settings)
    await page.goto('/?tab=chat_main');
    const header = page.locator('header.liquid-glass-chrome');
    await header.getByRole('button', { name: 'New Order', exact: true }).click();
    const authDialog = page.getByRole('dialog', { name: /DASHBOARD AUTHENTICATION/i });
    await expect(authDialog).toBeVisible();
    await authDialog.locator('#dashboard-api-key-input').fill(adminToken);
    await authDialog.getByRole('button', { name: 'Authenticate & Connect' }).click();
    await expect(page.getByText('Manual Order Ticket')).toBeVisible({ timeout: 10_000 });
    await page.keyboard.press('Escape');

    // Navigate to Settings via Floating Bottom Dock
    const dockNav = page.getByRole('navigation', { name: 'Workspace Navigation', exact: true });
    const subNav = page.getByRole('navigation', { name: 'Sub-workspace Navigation' });
    await dockNav.getByRole('button', { name: 'Settings' }).click();
    await expect(page.getByText(/ROLE: ADMIN/i)).toBeVisible({ timeout: 10_000 });

    // Confirm removed clutter (Raw YAML Viewer & LLM Task Roles Snapshot) is absent
    await expect(page.getByText(/Raw YAML Viewer/i)).toHaveCount(0);
    await expect(page.getByText(/LLM Task Roles Snapshot/i)).toHaveCount(0);

    // Tab 1: Trade & Risk (Restricted Asset add/remove & Spread Multiplier UI)
    await page.getByRole('button', { name: /Asset Universe & Spreads/i }).click();
    await page.getByLabel('Add restricted asset').fill('USDJPY');
    await page.getByRole('button', { name: 'RESTRICT ASSET' }).click();
    await expect(page.getByLabel('Unrestrict USDJPY')).toBeVisible();
    await page.getByLabel('Unrestrict USDJPY').click();

    // Global Settings Search jumps cleanly to Engine & Data -> TimesFM
    const globalSearch = page.getByLabel('Search all settings and credentials');
    await globalSearch.click();
    await globalSearch.fill('Enable TimesFM Forecasting');
    await page.getByRole('option').first().click();
    await expect(page.getByText(/Sidecar Runtime & Model Parameters/i)).toBeVisible({ timeout: 10_000 });

    // Tab 2: Engine & Data
    await subNav.getByRole('button', { name: 'Engine & Data', exact: true }).click();
    await expect(page.getByText(/AI Pipeline & Quality/i)).toBeVisible({ timeout: 10_000 });

    // Tab 3: App (Audio toggle, Safe-Mode downgrade keeping Emergency Halt enabled, Elevate with Admin token)
    await subNav.getByRole('button', { name: 'App', exact: true }).click();
    await expect(page.getByText(/TACTILE AUDIO ENGINE/i)).toBeVisible();
    await page.getByRole('button', { name: /^(ACTIVE|MUTED)$/i }).click();

    await page.getByRole('button', { name: 'SWITCH TO READ-ONLY VIEWER SAFE MODE' }).click();
    await expect(page.getByText(/EFFECTIVE: VIEWER/i)).toBeVisible({ timeout: 10_000 });
    await expect(header.getByRole('button', { name: /emergency halt/i })).toBeEnabled();

    await page.getByLabel('Admin token or elevation PIN').fill(adminToken);
    await page.getByRole('button', { name: 'ELEVATE TO ADMIN' }).click();
    await expect(page.getByText('Admin session restored.')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/EFFECTIVE: ADMIN/i)).toBeVisible({ timeout: 10_000 });

    // Tab 4: LLM
    await subNav.getByRole('button', { name: 'LLM', exact: true }).click();
    await expect(page.getByText(/AGENT TASK ROLE ROUTING BY GROUP/i)).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/CUSTOM MODEL CATALOG & LIVE PROBE/i)).toBeVisible();

    // Tab 5: Budget
    await subNav.getByRole('button', { name: 'Budget', exact: true }).click();
    await expect(page.getByText(/LLM BUDGET CIRCUIT BREAKER & RATE LIMITERS/i)).toBeVisible({ timeout: 10_000 });

    // Tab 6: Plugins & MCP
    await subNav.getByRole('button', { name: 'Plugins & MCP', exact: true }).click();
    await expect(page.getByText(/MCP CLIENT SERVERS & INBOUND SSE SERVER/i)).toBeVisible({ timeout: 10_000 });

    // Tab 7: Credential (incl. Host-Protected read-only tab & Playwright Cookies)
    await subNav.getByRole('button', { name: 'Credential', exact: true }).click();
    await expect(page.getByText(/MASKED ENV CREDENTIAL VAULT/i)).toBeVisible({ timeout: 10_000 });
    await page.getByRole('tab', { name: /Host-Protected/i }).click();
    await expect(page.getByText('MONIKA_ORDER_SIGNING_SECRET')).toBeVisible({ timeout: 10_000 });
    await expect(page.getByText(/PLAYWRIGHT COOKIE SESSIONS/i)).toBeVisible();

    // Workspace VII: Harness Telemetry card
    await dockNav.getByRole('button', { name: 'System' }).click();
    await subNav.getByRole('button', { name: 'Traces & Activity' }).click();
    await expect(page.getByText(/RECURSIVE HARNESS TELEMETRY/i)).toBeVisible({ timeout: 10_000 });

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });

  test('Journey 9: Persists UI preferences via API and hydrates across browser reload', async ({ page }) => {
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    page.on('console', (msg: ConsoleMessage) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text());
    });
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const adminToken = readLocalAdminToken();
    await page.goto('/');

    // Persist dark theme + Terminal tab via P2-D PUT /api/v1/config/ui-preferences
    const putResp = await page.request.put('/api/v1/config/ui-preferences', {
      headers: { Authorization: `Bearer ${adminToken}` },
      data: { theme: 'dark', active_tab: 'trading_terminal', chart_timeframe: 'H1' },
    });
    expect(putResp.status()).toBe(200);

    try {
      await page.reload();
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark', { timeout: 10_000 });
      await expect(page.getByRole('main')).toContainText(/POSITION LEDGER/i, { timeout: 10_000 });
    } finally {
      await page.request.put('/api/v1/config/ui-preferences', {
        headers: { Authorization: `Bearer ${adminToken}` },
        data: { theme: 'light', active_tab: 'chat', chart_timeframe: 'H4' },
      });
    }

    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
