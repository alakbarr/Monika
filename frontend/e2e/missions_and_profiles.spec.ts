import { expect, test } from '@playwright/test';

test.describe('Autonomous Missions & Custom Strategy Profiles E2E (Mocked API)', () => {
  test('Autonomous Missions tab: list, detail, Pareto Frontier, Steer, Extend, HITL Approve/Reject', async ({
    page,
  }) => {
    let currentWave = 4;
    let maxWaves = 12;

    await page.route('**/api/v1/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();

      if (url.endsWith('/api/v1/auth/status')) {
        return route.fulfill({ json: { authenticated: true, is_localhost: true, auth_required: false, auth_mode: 'local_session' } });
      }
      if (url.includes('/api/v1/agents/hierarchy')) {
        return route.fulfill({
          json: {
            status: 'success',
            critical_execution_locked: false,
            groups: [
              {
                group_id: 'orchestration',
                label: 'Orchestration',
                description: 'Monika + 7 Leads',
                is_orchestration: true,
                report_count: 0,
                lead: { role: 'monika', effective_config_role: 'monika', model: 'm1', is_fast_reflex: false },
                subagents: [],
              },
            ],
          },
        });
      }
      if (url.includes('/api/v1/config/models')) {
        return route.fulfill({ json: { status: 'success', models: [] } });
      }
      if (url.includes('/api/v1/agents/groups/')) {
        return route.fulfill({ json: { messages: [], reports: [] } });
      }
      if (url.endsWith('/api/v1/missions') && method === 'GET') {
        return route.fulfill({
          json: {
            status: 'success',
            count: 1,
            missions: [
              {
                mission_id: 'm-e2e-1',
                goal: 'Discover XAUUSD M15 Breakout',
                status: 'AWAITING_APPROVAL',
                current_wave: currentWave,
                paid_cost_usd: 1.25,
                budget: { max_waves: maxWaves },
              },
            ],
          },
        });
      }
      if (url.endsWith('/api/v1/missions/m-e2e-1') && method === 'GET') {
        return route.fulfill({
          json: {
            status: 'success',
            mission: {
              mission_id: 'm-e2e-1',
              goal: 'Discover XAUUSD M15 Breakout',
              status: 'AWAITING_APPROVAL',
              current_wave: currentWave,
              paid_cost_usd: 1.25,
              budget: { max_waves: maxWaves },
            },
            remaining_holdout_audits: 4,
            pareto_frontier: [
              {
                param_hash: 'cand-xau-1',
                oos_pf: 2.42,
                trades_per_week: 14.2,
                max_drawdown_pct: 5.8,
                passed_gate: true,
              },
            ],
            pending_approvals: [
              {
                approval_id: 'app-e2e-1',
                profile_id: 'custom_xau_m15_v1',
                target_mode: 'PAPER',
                payload: {
                  scorecard: {
                    oos_pf: 2.42,
                    trades_per_week: 14.2,
                    profitable_weeks_pct: 74.0,
                    max_drawdown_pct: 5.8,
                    dsr: 0.985,
                    fdr_q: 0.01,
                    cscv_pbo: 0.12,
                    rt_cost_ratio: 0.06,
                  },
                },
              },
            ],
          },
        });
      }
      if (url.endsWith('/api/v1/missions/m-e2e-1/deliverables')) {
        return route.fulfill({
          json: {
            mission_id: 'm-e2e-1',
            deliverables: [{ name: 'mission_report.md', path: 'missions/m-e2e-1/mission_report.md', size_bytes: 4096 }],
          },
        });
      }
      if (url.endsWith('/api/v1/missions/m-e2e-1/steer') && method === 'POST') {
        return route.fulfill({
          json: { event_id: 99, instruction: 'focus XAUUSD', mission_id: 'm-e2e-1', message: 'Steering queued #99' },
        });
      }
      if (url.endsWith('/api/v1/missions/m-e2e-1/extend') && method === 'POST') {
        maxWaves += 12;
        return route.fulfill({
          json: { mission_id: 'm-e2e-1', mission_status: 'RUNNING', message: 'Extended +12 waves' },
        });
      }
      if (url.endsWith('/api/v1/missions/m-e2e-1/approve-profile') && method === 'POST') {
        return route.fulfill({
          json: {
            approval_id: 'app-e2e-1',
            action_type: 'activate_strategy_profile',
            approval_status: 'APPROVED',
            mission_id: 'm-e2e-1',
            profile_id: 'custom_xau_m15_v1',
            message: 'Approved custom_xau_m15_v1',
          },
        });
      }
      return route.fulfill({ json: { status: 'success' } });
    });

    await page.goto('/?tab=subagents');
    await page.getByRole('tab', { name: 'Autonomous Missions' }).click();

    await expect(page.getByText('cand-xau-1')).toBeVisible();
    await expect(page.getByText('custom_xau_m15_v1')).toBeVisible();
    await expect(page.getByText('mission_report.md', { exact: true })).toBeVisible();

    await page.getByLabel('Steer mission').fill('focus XAUUSD');
    await page.getByRole('button', { name: 'Steer', exact: true }).click();
    await expect(page.getByText('Steering queued #99')).toBeVisible();

    await page.getByRole('button', { name: '+12 Waves' }).click();
    await expect(page.getByText('Wave 4 / 24')).toBeVisible();

    await page.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(page.getByText('Approved custom_xau_m15_v1')).toBeVisible();
  });

  test('Custom Strategy Profile badge & 1-Click Rollback flow', async ({ page }) => {
    let rolledBack = false;

    await page.route('**/api/v1/**', async (route) => {
      const url = route.request().url();
      const method = route.request().method();

      if (url.endsWith('/api/v1/auth/status')) {
        return route.fulfill({ json: { authenticated: true, is_localhost: true, auth_required: false, auth_mode: 'local_session' } });
      }
      if (url.endsWith('/api/v1/config/settings')) {
        return route.fulfill({
          json: {
            status: 'success',
            settings: {
              trading: {
                strategy_profile: 'custom_xau_v1',
                decision_mode: 'quant_profile',
                paper_trading: { enabled: true },
                edge_strategy: { custom_strategy_ids: ['custom_xau_brk'] },
              },
            },
            raw_yaml: 'trading:\n  strategy_profile: custom_xau_v1\n',
          },
        });
      }
      if (url.endsWith('/api/v1/config/strategy-profiles')) {
        return route.fulfill({
          json: {
            active_profile: rolledBack ? 'penta_multi_asset' : 'custom_xau_v1',
            decision_mode: 'quant_profile',
            previous_strategy_profile: rolledBack ? null : 'penta_multi_asset',
            custom_strategy_ids: ['custom_xau_brk'],
            profiles: [
              {
                profile_id: 'custom_xau_v1',
                short_name: 'Custom XAU V1',
                decision_mode: 'quant_profile',
                is_custom: true,
                custom_strategy_ids: ['custom_xau_brk'],
                statistical_certification: { oos_pf: 2.4, certification_hmac: 'hmac-e2e' },
                expected_trades_per_year: '500',
                expected_win_rate_pct: '69%',
                expected_cagr_pct: '29%',
                expected_max_dd_pct: '6.8%',
              },
            ],
          },
        });
      }
      if (url.endsWith('/api/v1/config/strategy-profile/rollback') && method === 'POST') {
        rolledBack = true;
        return route.fulfill({
          json: {
            status: 'success',
            rolled_back_to: 'penta_multi_asset',
            previous_profile: 'custom_xau_v1',
            message: 'Rolled back to penta_multi_asset',
          },
        });
      }
      return route.fulfill({ json: { status: 'success' } });
    });

    await page.goto('/?tab=settings');
    await expect(page.getByText('CUSTOM · 8/8 CERTIFIED')).toBeVisible();
    await expect(page.getByText('Custom: custom_xau_brk')).toBeVisible();

    await page.getByRole('button', { name: /1-Click Rollback \(penta_multi_asset\)/i }).click();
    await expect(page.getByText('Rolled back to penta_multi_asset')).toBeVisible();
  });
});
