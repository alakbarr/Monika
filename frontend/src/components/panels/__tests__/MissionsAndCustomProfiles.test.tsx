import '@testing-library/jest-dom/vitest';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { SubAgentsWorkspace } from '../SubAgentsWorkspace';
import { AutonomousMissionsTab } from '../AutonomousMissionsTab';
import { StrategyProfileGovernanceCard } from '../config/StrategyProfileGovernanceCard';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';

const mockHierarchy = {
  status: 'success',
  critical_execution_locked: false,
  critical_reason: null,
  groups: [
    {
      group_id: 'orchestration',
      label: 'Orchestration',
      description: 'Monika + 7 Leads',
      is_orchestration: true,
      interrupted: false,
      report_count: 0,
      lead: { role: 'monika', effective_config_role: 'monika', model: 'm1', is_fast_reflex: false },
      subagents: [],
    },
  ],
};

const mockMission1 = {
  mission_id: 'm-1',
  goal: 'Discover XAUUSD M15 Breakout',
  status: 'AWAITING_APPROVAL',
  current_wave: 4,
  paid_cost_usd: 1.45,
  budget: { max_waves: 12 },
};

const mockMission2 = {
  mission_id: 'm-2',
  status: 'PAUSED',
};

describe('Missions & Custom Strategy Profiles', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ isAuthenticated: true, fetchAuthStatus: vi.fn().mockResolvedValue(undefined) });
  });

  it('api.ts exposes all typed mission and strategy profile rollback endpoints', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({ status: 'success' }),
    });
    vi.stubGlobal('fetch', fetchMock);

    await api.listMissions();
    await api.listMissions('RUNNING', 10);
    await api.getMissionDetail('m-1');
    await api.steerMission('m-1', { instruction: 'focus XAUUSD' });
    await api.pauseMission('m-1');
    await api.resumeMission('m-1');
    await api.extendMission('m-1');
    await api.extendMission('m-1', { extra_waves: 12 });
    await api.cancelMission('m-1');
    await api.approveMissionProfile('m-1', { approval_id: 'app-1' });
    await api.rejectMissionProfile('m-1', { approval_id: 'app-1', note: 'too risky' });
    await api.getMissionDeliverables('m-1');
    await api.rollbackStrategyProfile();

    expect(fetchMock).toHaveBeenCalledTimes(13);
    expect(fetchMock.mock.calls[0][0]).toContain('/api/v1/missions');
    expect(fetchMock.mock.calls[1][0]).toContain('/api/v1/missions?status=RUNNING&limit=10');
    expect(fetchMock.mock.calls[12][0]).toContain('/api/v1/config/strategy-profile/rollback');
    vi.unstubAllGlobals();
  });

  it('SubAgentsWorkspace switches to Autonomous Missions tab and back cleanly', async () => {
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue(mockHierarchy as never);
    vi.spyOn(api, 'configModels').mockResolvedValue({ models: [] } as never);
    vi.spyOn(api, 'agentGroupMessages').mockResolvedValue({ messages: [] } as never);
    vi.spyOn(api, 'agentGroupReports').mockResolvedValue({ reports: [] } as never);
    vi.spyOn(api, 'listMissions').mockResolvedValue({ missions: [] } as never);

    render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByText('1 Agent Rooms')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('tab', { name: 'Autonomous Missions' }));
    await waitFor(() => expect(screen.getByText('No autonomous missions found.')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('tab', { name: 'Sub-Agents' }));
    await waitFor(() => expect(screen.getByText('1 Agent Rooms')).toBeInTheDocument());
  });

  it('AutonomousMissionsTab renders detail, Pareto frontier, HITL 8-point scorecard, deliverables & actions', async () => {
    vi.spyOn(api, 'listMissions').mockResolvedValue({
      missions: [
        mockMission1,
        mockMission2,
        { mission_id: 'm-3', goal: 'Failed Run', status: 'FAILED', current_wave: 1 },
        { mission_id: 'm-4' },
      ],
    } as never);
    vi.spyOn(api, 'getMissionDetail').mockImplementation(async (id: string) => {
      if (id === 'm-2') {
        return {
          mission: { mission_id: 'm-2' },
          remaining_holdout_audits: 2,
          pareto_frontier: [],
          pending_approvals: [],
        } as never;
      }
      return {
        mission: mockMission1,
        remaining_holdout_audits: 4,
        pareto_frontier: [
          { param_hash: 'p-pass', oos_pf: 2.35, trades_per_week: 12.5, max_drawdown_pct: 6.2, passed_gate: true },
          { param_hash: 'p-val', val_pf: 1.5, trades_per_week: 8.0, max_drawdown_pct: 14.0, passed_gate: false },
          { is_pf: 1.1, trades_per_week: null, max_drawdown_pct: 9.0, passed_gate: false },
        ],
        pending_approvals: [
          {
            approval_id: 'app-1',
            profile_id: 'custom_xau_v1',
            target_mode: 'PAPER',
            payload: {
              scorecard: {
                oos_pf: 2.35,
                trades_per_week: 12.5,
                profitable_weeks_pct: 72.0,
                max_drawdown_pct: 6.2,
                dsr: 0.981,
                fdr_q: 0.012,
                cscv_pbo: 0.14,
                rt_cost_ratio: 0.08,
              },
            },
          },
          {
            approval_id: 'app-2',
            profile_id: 'custom_xau_live',
            target_mode: 'LIVE',
            payload: {
              oos_pf: 2.5,
              trades_per_week: 14.0,
              profitable_weeks_pct: 75.0,
              max_drawdown_pct: 5.5,
              dsr: 0.99,
              fdr_q: 0.01,
              cscv_pbo: 0.1,
              rt_cost_ratio: 0.07,
            },
          },
          {
            approval_id: 'app-3',
            profile_id: 'custom_minimal',
          },
        ],
      } as never;
    });
    vi.spyOn(api, 'getMissionDeliverables').mockImplementation(async (id: string) => {
      if (id === 'm-2') return { deliverables: [] } as never;
      return {
        deliverables: [
          { name: 'report.md', path: 'missions/m-1/report.md', size_bytes: 2048 },
          { path: 'missions/m-1/chart.png', extension: '.png' },
          { name: 'raw.log' },
        ],
      } as never;
    });

    const steerSpy = vi.spyOn(api, 'steerMission').mockResolvedValue({ event_id: 7, instruction: 'focus', mission_id: 'm-1' } as never);
    const pauseSpy = vi.spyOn(api, 'pauseMission').mockResolvedValue({ mission_id: 'm-1', mission_status: 'PAUSED' } as never);
    const resumeSpy = vi.spyOn(api, 'resumeMission').mockResolvedValue({ mission_id: 'm-1', mission_status: 'RUNNING' } as never);
    const extendSpy = vi.spyOn(api, 'extendMission').mockResolvedValue({ mission_id: 'm-1', mission_status: 'RUNNING' } as never);
    const cancelSpy = vi.spyOn(api, 'cancelMission').mockResolvedValue({ mission_id: 'm-1', mission_status: 'CANCELLED' } as never);
    const approveSpy = vi.spyOn(api, 'approveMissionProfile').mockResolvedValue({ approval_id: 'app-1', status: 'success' } as never);
    const rejectSpy = vi.spyOn(api, 'rejectMissionProfile').mockResolvedValue({ approval_id: 'app-2', status: 'success' } as never);

    render(<AutonomousMissionsTab />);
    await waitFor(() => expect(screen.getByText('4 Autonomous Missions')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText('p-pass')).toBeInTheDocument());

    expect(screen.getByText('Wave 4 / 12 · Cost $1.45 · Holdout Audits Left: 4')).toBeInTheDocument();
    expect(screen.getByText('custom_xau_v1')).toBeInTheDocument();
    expect(screen.getAllByText('PAPER').length).toBe(2);
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(screen.getByText('report.md')).toBeInTheDocument();

    // Steer submit (empty no-op then real)
    fireEvent.submit(screen.getByLabelText('Steer mission').closest('form')!);
    expect(steerSpy).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('Steer mission'), { target: { value: 'focus XAUUSD' } });
    fireEvent.submit(screen.getByLabelText('Steer mission').closest('form')!);
    await waitFor(() => expect(steerSpy).toHaveBeenCalledWith('m-1', { instruction: 'focus XAUUSD' }));
    await waitFor(() => expect(screen.getByText('Steering directive #7 queued')).toBeInTheDocument());

    // Pause, Resume, Extend, Cancel
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    await waitFor(() => expect(pauseSpy).toHaveBeenCalledWith('m-1'));
    await waitFor(() => expect(screen.getByText('Mission paused')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Resume/i }));
    await waitFor(() => expect(resumeSpy).toHaveBeenCalledWith('m-1'));
    await waitFor(() => expect(screen.getByText('Mission resumed')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /\+12 Waves/i }));
    await waitFor(() => expect(extendSpy).toHaveBeenCalledWith('m-1', { extra_waves: 12 }));

    fireEvent.click(screen.getByRole('button', { name: /Cancel/i }));
    await waitFor(() => expect(cancelSpy).toHaveBeenCalledWith('m-1'));

    // Approve & Reject HITL
    const approveBtns = screen.getAllByRole('button', { name: /Approve/i });
    fireEvent.click(approveBtns[0]);
    await waitFor(() => expect(approveSpy).toHaveBeenCalledWith('m-1', { approval_id: 'app-1' }));

    const rejectBtns = screen.getAllByRole('button', { name: /Reject/i });
    fireEvent.click(rejectBtns[1]);
    await waitFor(() => expect(rejectSpy).toHaveBeenCalledWith('m-1', { approval_id: 'app-2' }));
    await waitFor(() => expect(screen.getByText('Rejected custom_xau_live')).toBeInTheDocument());

    // Select second mission (empty pareto & deliverables)
    fireEvent.click(screen.getByRole('button', { name: /m-2 · Wave 0/i }));
    await waitFor(() => expect(screen.getByText('No Pareto frontier trials recorded yet.')).toBeInTheDocument());
    expect(screen.getByText('No deliverables generated yet.')).toBeInTheDocument();

    // Refresh button
    fireEvent.click(screen.getByRole('button', { name: 'Refresh missions' }));
    await waitFor(() => expect(api.listMissions).toHaveBeenCalled());
  });

  it('AutonomousMissionsTab handles API errors and unauthenticated owner state cleanly', async () => {
    useDashboardStore.setState({ isAuthenticated: false });
    vi.spyOn(api, 'listMissions').mockRejectedValueOnce(new Error('missions offline'));

    const { rerender } = render(<AutonomousMissionsTab />);
    await waitFor(() => expect(screen.getByText('missions offline')).toBeInTheDocument());

    vi.spyOn(api, 'listMissions').mockResolvedValueOnce({
      missions: [{ mission_id: 'm-ok', goal: 'Completed Mission', status: 'COMPLETED', current_wave: 12 }],
    } as never);
    vi.spyOn(api, 'getMissionDetail').mockRejectedValueOnce(new Error('detail error'));
    vi.spyOn(api, 'getMissionDeliverables').mockResolvedValueOnce({ deliverables: [] } as never);

    fireEvent.click(screen.getByRole('button', { name: 'Refresh missions' }));
    await waitFor(() => expect(screen.getByText('detail error')).toBeInTheDocument());

    // Action error when authenticated
    useDashboardStore.setState({ isAuthenticated: true });
    rerender(<AutonomousMissionsTab />);
    vi.spyOn(api, 'pauseMission').mockRejectedValueOnce(new Error('pause failed'));
    fireEvent.click(screen.getByRole('button', { name: /Pause/i }));
    await waitFor(() => expect(screen.getByText('pause failed')).toBeInTheDocument());

    // Loading detail state when no mission resolved yet
    vi.spyOn(api, 'listMissions').mockResolvedValueOnce({ missions: [{ mission_id: 'm-slow' }] } as never);
    vi.spyOn(api, 'getMissionDetail').mockImplementation(() => new Promise(() => {}) as never);
    vi.spyOn(api, 'getMissionDeliverables').mockImplementation(() => new Promise(() => {}) as never);
    render(<AutonomousMissionsTab />);
  });

  it('StrategyProfileGovernanceCard supports custom profiles, certification badge, custom_strategy_ids & 1-Click Rollback', async () => {
    let configState: Record<string, unknown> = {
      trading: {
        strategy_profile: 'penta_multi_asset',
        decision_mode: 'hybrid',
        edge_strategy: {
          custom_strategy_ids: ['existing_custom'],
          custom_profile_certification_hmac: 'hmac-prev',
          strategies: { existing_custom: { enabled: true } },
        },
      },
    };
    const setConfig = vi.fn((updater) => {
      configState = typeof updater === 'function' ? updater(configState) : updater;
    });
    const updateField = vi.fn();
    const onProfilesRefresh = vi.fn();

    const profilesInfo = {
      active_profile: 'custom_alpha_v1',
      decision_mode: 'quant_profile',
      previous_strategy_profile: 'penta_multi_asset',
      custom_strategy_ids: ['custom_xau_brk'],
      profiles: [
        {
          profile_id: 'custom_alpha_v1',
          short_name: 'Custom Alpha V1',
          decision_mode: 'quant_profile',
          is_custom: true,
          custom_strategy_ids: ['custom_xau_brk'],
          statistical_certification: { oos_pf: 2.4, certification_hmac: 'hmac-123' },
          strategies: { custom_xau_brk: { enabled: true } },
          expected_trades_per_year: '600',
          expected_win_rate_pct: '68%',
          expected_cagr_pct: '31%',
          expected_max_dd_pct: '7.5%',
        },
        {
          profile_id: 'custom_fallback_v2',
          short_name: 'Custom Fallback V2',
          decision_mode: 'quant_profile',
          is_custom: true,
          expected_trades_per_year: '300',
          expected_win_rate_pct: '61%',
          expected_cagr_pct: '20%',
          expected_max_dd_pct: '5.0%',
        },
      ],
    };

    const rollbackSpy = vi.spyOn(api, 'rollbackStrategyProfile').mockResolvedValueOnce({
      rolled_back_to: 'penta_multi_asset',
    } as never);
    vi.spyOn(api, 'strategyProfiles').mockResolvedValueOnce({
      active_profile: 'penta_multi_asset',
      decision_mode: 'hybrid',
      previous_strategy_profile: null,
      profiles: profilesInfo.profiles,
    } as never);

    render(
      <StrategyProfileGovernanceCard
        canEdit={true}
        profilesInfo={profilesInfo as never}
        getFieldValue={(path, fb) => {
          let cur: unknown = configState;
          for (const seg of path) {
            cur = cur && typeof cur === 'object' ? (cur as Record<string, unknown>)[seg] : undefined;
          }
          return cur !== undefined ? cur : fb;
        }}
        updateField={updateField}
        setConfig={setConfig}
        onProfilesRefresh={onProfilesRefresh}
      />,
    );

    expect(screen.getAllByText('CUSTOM · 8/8 CERTIFIED').length).toBe(2);
    expect(screen.getByLabelText('Custom: custom_xau_brk')).toBeInTheDocument();
    expect(screen.getByLabelText('Custom: existing_custom')).toBeInTheDocument();

    // Selecting custom profile preserves custom_strategy_ids and HMAC
    fireEvent.click(screen.getByRole('button', { name: /Custom Alpha V1/i }));
    const edge = (configState.trading as Record<string, unknown>).edge_strategy as Record<string, unknown>;
    expect(edge.custom_strategy_ids).toEqual(['custom_xau_brk']);
    expect(edge.custom_profile_certification_hmac).toBe('hmac-123');

    // Selecting custom profile without custom_strategy_ids falls back to prevEdge.custom_strategy_ids
    fireEvent.click(screen.getByRole('button', { name: /Custom Fallback V2/i }));
    const edge2 = (configState.trading as Record<string, unknown>).edge_strategy as Record<string, unknown>;
    expect(edge2.custom_strategy_ids).toEqual(['custom_xau_brk']);

    // Selecting custom profile with empty prevEdge falls back to []
    configState = {};
    fireEvent.click(screen.getByRole('button', { name: /Custom Fallback V2/i }));
    const edge3 = (configState.trading as Record<string, unknown>).edge_strategy as Record<string, unknown>;
    expect(edge3.custom_strategy_ids).toEqual([]);

    // 1-Click Rollback error then success
    rollbackSpy.mockRejectedValueOnce(new Error('rollback denied'));
    // First click was mocked above to succeed; let's test success first!
    fireEvent.click(screen.getByRole('button', { name: /1-Click Rollback \(penta_multi_asset\)/i }));
    await waitFor(() => expect(screen.getByText('Rolled back to penta_multi_asset')).toBeInTheDocument());
    expect(onProfilesRefresh).toHaveBeenCalled();

    // Now test rollback error when previous_strategy_profile is still present
    const profilesWithPrev = { ...profilesInfo, previous_strategy_profile: 'pure_quant' };
    render(
      <StrategyProfileGovernanceCard
        canEdit={true}
        profilesInfo={profilesWithPrev as never}
        getFieldValue={(_p, fb) => fb}
        updateField={updateField}
        setConfig={setConfig}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: /1-Click Rollback \(pure_quant\)/i }));
    await waitFor(() => expect(screen.getByText('rollback denied')).toBeInTheDocument());

    // Null profilesInfo fallback & non-array stagedCustomIds
    render(
      <StrategyProfileGovernanceCard
        canEdit={false}
        profilesInfo={null}
        getFieldValue={() => null}
        updateField={updateField}
        setConfig={setConfig}
      />,
    );
  });
});
