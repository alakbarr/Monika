import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { TokenAuditPanel } from '../TokenAuditPanel';
import { TokenCharts } from '../tokens/TokenCharts';
import { TokenRoleTable } from '../tokens/TokenRoleTable';
import { TokenSummaryCardsRow } from '../tokens/TokenSummaryCardsRow';
import { TokenRecentStreamCard } from '../tokens/TokenRecentStreamCard';
import { api } from '../../../lib/api';

const sampleSummary = {
  total_cost_usd: 1.2345,
  total_calls: 42,
  cache_hit_rate_pct: 78.4,
  cached_tokens: 15000,
  total_tokens: 48000,
  thinking_tokens: 8000,
  thinking_pct_of_output: 24.5,
  avg_latency_ms: 820,
  success_count: 40,
  fallback_count: 1,
  error_count: 1,
};

const sampleRoles = [
  {
    task_role: 'macro_analyst',
    subsystem: 'stage1',
    calls: 15,
    fallback_calls: 2,
    avg_input: 1200,
    avg_output: 400,
    sum_input: 18000,
    sum_output: 6000,
    sum_thinking: 2000,
    sum_cached: 5000,
    sum_total: 24000,
    thinking_pct: 35.2,
    avg_latency_ms: 950,
    sum_cost_usd: 0.75,
  },
  {
    task_role: 'risk_arbiter',
    subsystem: 'debate',
    calls: 10,
    fallback_calls: 0,
    avg_input: 800,
    avg_output: 200,
    sum_input: 8000,
    sum_output: 2000,
    sum_thinking: 300,
    sum_cached: 1000,
    sum_total: 10000,
    thinking_pct: 12.0,
    avg_latency_ms: 410,
    sum_cost_usd: 0.25,
  },
];

const sampleSubsystems = [
  {
    subsystem: 'stage1',
    calls: 15,
    sum_total: 24000,
    sum_cached: 5000,
    sum_cost_usd: 0.75,
    pct_cost: 60,
    pct_tokens: 50,
  },
  {
    subsystem: 'debate',
    calls: 10,
    sum_total: 10000,
    sum_cached: 1000,
    sum_cost_usd: 0.25,
    pct_cost: 20,
    pct_tokens: 10,
  },
];

const sampleSymbols = [
  { symbol: 'EURUSD', calls: 20, sum_total: 25000, sum_thinking: 4000, sum_cost_usd: 0.8 },
  { symbol: 'XAUUSD', calls: 12, sum_total: 15000, sum_thinking: 2000, sum_cost_usd: 0.4 },
];

const sampleLogs = [
  {
    id: 1,
    timestamp: '2026-11-24T08:30:00Z',
    task_role: 'macro_analyst',
    subsystem: 'stage1',
    model: 'gemini-pro',
    model_name: 'gemini-pro',
    provider: 'google',
    symbol: 'EURUSD',
    input_tokens: 1200,
    output_tokens: 450,
    cached_tokens: 600,
    total_tokens: 1650,
    cost_usd: 0.01234,
    cost_estimate: 0.01234,
    execution_time_ms: 740,
    status: 'success',
  },
  {
    id: 2,
    timestamp: '',
    task_role: '',
    task_name: 'fallback_check',
    subsystem: 'debate',
    model: 'gemini-flash',
    model_name: 'gemini-flash',
    provider: 'google',
    symbol: null,
    input_tokens: 500,
    output_tokens: 120,
    cached_tokens: 0,
    total_tokens: 620,
    cost_usd: 0.001,
    status: 'failed',
  },
  {
    id: 3,
    timestamp: '2026-11-24T08:35:00Z',
    task_role: '',
    task_name: '',
    subsystem: 'reserve',
    model: 'gemini-flash',
    model_name: 'gemini-flash',
    provider: 'google',
    symbol: 'XAUUSD',
    input_tokens: 300,
    output_tokens: 100,
    total_tokens: 400,
    cost_usd: 0,
    status: '',
  },
];

const mockAllTokenApis = (overrides: {
  summary?: Record<string, unknown> | null;
  roles?: { items?: unknown[] } | null;
  subsystems?: { items?: unknown[] } | null;
  symbols?: { items?: unknown[] } | null;
  recent?: { items?: unknown[] } | null;
  contextTracker?: Record<string, unknown> | null;
  turnCost?: Record<string, unknown> | null;
  rejectAll?: boolean;
} = {}) => {
  if (overrides.rejectAll) {
    vi.spyOn(api, 'tokensSummary').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokensRoles').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokensSubsystems').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokensSymbols').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokensRecent').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokenContextTracker').mockRejectedValue(new Error('offline'));
    vi.spyOn(api, 'tokenPerTurnCost').mockRejectedValue(new Error('offline'));
    return;
  }
  vi.spyOn(api, 'tokensSummary').mockResolvedValue((overrides.summary === undefined ? sampleSummary : overrides.summary) as never);
  vi.spyOn(api, 'tokensRoles').mockResolvedValue((overrides.roles === undefined ? { items: sampleRoles } : overrides.roles) as never);
  vi.spyOn(api, 'tokensSubsystems').mockResolvedValue((overrides.subsystems === undefined ? { items: sampleSubsystems } : overrides.subsystems) as never);
  vi.spyOn(api, 'tokensSymbols').mockResolvedValue((overrides.symbols === undefined ? { items: sampleSymbols } : overrides.symbols) as never);
  vi.spyOn(api, 'tokensRecent').mockResolvedValue((overrides.recent === undefined ? { items: sampleLogs } : overrides.recent) as never);
  vi.spyOn(api, 'tokenContextTracker').mockResolvedValue(
    (overrides.contextTracker === undefined
      ? { utilization_pct: 45, used_tokens: 45000, max_context_window: 100000, model: 'gemini-pro' }
      : overrides.contextTracker) as never,
  );
  vi.spyOn(api, 'tokenPerTurnCost').mockResolvedValue(
    (overrides.turnCost === undefined
      ? { avg_cost_per_turn_usd: 0.0294, total_turns: 42, cycle_count: 7 }
      : overrides.turnCost) as never,
  );
};

describe('TokenAuditPanel and tokens subcomponents', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('loads data, displays NORMAL tier, supports time-window switch, refresh, search, subsystem filter, and sorting', async () => {
    mockAllTokenApis();
    render(<TokenAuditPanel />);

    expect(screen.queryByText(/Token Consumption & Expenditure Ledger/i)).not.toBeInTheDocument();

    await screen.findByText(/Token Consumption & Expenditure Ledger/i);

    expect(screen.getByText('NORMAL')).toBeInTheDocument();
    expect(screen.getByText('$1.2345')).toBeInTheDocument();
    expect(screen.getByText('55.0%')).toBeInTheDocument();
    expect(screen.getByText('STAGE1')).toBeInTheDocument();
    expect(screen.getByText('(2 fb)')).toBeInTheDocument();
    expect(screen.getByText('3 events')).toBeInTheDocument();
    expect(screen.getByText('fallback_check')).toBeInTheDocument();
    expect(screen.getByText('unknown')).toBeInTheDocument();
    expect(screen.getByText('UNVERIFIED')).toBeInTheDocument();
    expect(screen.getByText('failed')).toBeInTheDocument();
    expect(screen.getByText(/Exceeds budget by \+30\.0%/)).toBeInTheDocument();

    // Sort symbols (string + numeric, toggle asc/desc, switch columns)
    const symHeader = screen.getByText('Symbol', { selector: 'div' });
    fireEvent.click(symHeader);
    fireEvent.click(symHeader);
    const callsHeaders = screen.getAllByText('Calls', { selector: 'div' });
    fireEvent.click(callsHeaders[0]);
    fireEvent.click(callsHeaders[0]);
    fireEvent.click(screen.getByText('Total Tokens', { selector: 'div' }));
    fireEvent.click(screen.getByText('Thinking', { selector: 'div' }));
    fireEvent.click(screen.getByText('Cost (USD)', { selector: 'div' }));

    // Sort roles (string + numeric, toggle asc/desc, switch columns)
    const roleHeader = screen.getByText('Role / Subsystem', { selector: 'div' });
    fireEvent.click(roleHeader);
    fireEvent.click(roleHeader);
    fireEvent.click(callsHeaders[1]);
    fireEvent.click(callsHeaders[1]);
    fireEvent.click(screen.getByText('Total Tokens (Bar)', { selector: 'div' }));
    fireEvent.click(screen.getByText('Thinking %', { selector: 'div' }));
    fireEvent.click(screen.getByText('Avg Latency', { selector: 'div' }));
    fireEvent.click(screen.getByText('Total Cost', { selector: 'div' }));

    // Filter by subsystem and search input
    const select = screen.getByRole('combobox');
    fireEvent.change(select, { target: { value: 'stage1' } });
    expect(screen.getByText('1 roles')).toBeInTheDocument();

    fireEvent.change(select, { target: { value: 'all' } });
    const searchInput = screen.getByPlaceholderText('Filter role...');
    fireEvent.change(searchInput, { target: { value: 'debate' } });
    expect(screen.getByText('1 roles')).toBeInTheDocument();

    fireEvent.change(searchInput, { target: { value: 'nonexistent-role' } });
    expect(screen.getByText('No roles match the selected filter.')).toBeInTheDocument();

    // Switch hours window -> 6H
    fireEvent.click(screen.getByLabelText('Filter token ledger to last 6H'));
    await waitFor(() => {
      expect(api.tokensSummary).toHaveBeenCalledWith(6);
    });
    await screen.findByText(/Token Consumption & Expenditure Ledger/i);

    // Click REFRESH
    const refreshBtn = screen.getByText('REFRESH').closest('button') as HTMLButtonElement;
    fireEvent.click(refreshBtn);
    await waitFor(() => {
      expect(api.tokensSummary).toHaveBeenCalledTimes(3);
      expect(screen.getByText('REFRESH').closest('button')).not.toBeDisabled();
    });
  }, 25000);

  it('computes DEGRADED, COMPRESSED, and UNVERIFIED budget tiers and handles rejected/empty API responses', async () => {
    // 1. All rejected -> UNVERIFIED + empty states
    mockAllTokenApis({ rejectAll: true });
    const first = render(<TokenAuditPanel />);
    await screen.findByText('UNVERIFIED');
    expect(screen.getByText('No subsystem data recorded in this time window.')).toBeInTheDocument();
    expect(screen.getByText('No per-symbol activity found.')).toBeInTheDocument();
    expect(screen.getByText('No recent token events found.')).toBeInTheDocument();
    expect(screen.getByText('UNVERIFIED — telemetry offline')).toBeInTheDocument();
    first.unmount();

    // 2. DEGRADED via high utilization (>80) + missing items arrays fallback
    mockAllTokenApis({
      summary: { ...sampleSummary, cache_hit_rate_pct: 55, error_count: 0 },
      roles: {},
      subsystems: {},
      symbols: {},
      recent: {},
      contextTracker: { utilization_pct: 85, used_tokens: undefined, max_context_window: undefined, model: '' },
      turnCost: null,
    });
    const second = render(<TokenAuditPanel />);
    await screen.findByText('DEGRADED');
    expect(screen.getByText('15.0%')).toBeInTheDocument();
    second.unmount();

    // 3. DEGRADED via error_count > 5 when contextTracker is null
    mockAllTokenApis({
      summary: { ...sampleSummary, error_count: 7, cache_hit_rate_pct: 80 },
      contextTracker: null,
    });
    const third = render(<TokenAuditPanel />);
    await screen.findByText('DEGRADED');
    third.unmount();

    // 4. COMPRESSED via utilization > 60
    mockAllTokenApis({
      summary: { ...sampleSummary, error_count: 0, cache_hit_rate_pct: 60 },
      contextTracker: { utilization_pct: 65, used_tokens: 65000, max_context_window: 100000 },
    });
    const fourth = render(<TokenAuditPanel />);
    await screen.findByText('COMPRESSED');
    fourth.unmount();

    // 5. COMPRESSED via cache_hit_rate_pct < 40
    mockAllTokenApis({
      summary: { ...sampleSummary, error_count: 0, cache_hit_rate_pct: 25 },
      contextTracker: { utilization_pct: 20 },
    });
    const fifth = render(<TokenAuditPanel />);
    await screen.findByText('COMPRESSED');
    fifth.unmount();

    // 6. NORMAL when contextTracker is null but summary is healthy (with undefined error_count fallback)
    mockAllTokenApis({
      summary: { ...sampleSummary, error_count: undefined, cache_hit_rate_pct: 55 },
      contextTracker: null,
    });
    const sixth = render(<TokenAuditPanel />);
    await screen.findByText('NORMAL');
    sixth.unmount();
  }, 25000);

  it('catches synchronous error thrown during fetchData and logs it without crashing', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    mockAllTokenApis();
    vi.spyOn(api, 'tokensSummary').mockImplementationOnce(() => {
      throw new Error('sync boom');
    });

    render(<TokenAuditPanel />);
    await screen.findByText(/Token Consumption & Expenditure Ledger/i);
    expect(errSpy).toHaveBeenCalledWith('Failed to load token audit data:', expect.any(Error));
  }, 15000);

  it('covers nullish metric fallbacks in TokenCharts, TokenRoleTable, TokenSummaryCardsRow, and TokenRecentStreamCard', () => {
    const noopSort = vi.fn();
    const renderIcon = () => <span>*</span>;

    render(
      <TokenSummaryCardsRow
        hours={24}
        summary={null}
        contextTracker={{}}
        turnCost={null}
        subsystems={[]}
        budgetTier="COMPRESSED"
      />,
    );
    expect(screen.getByText('COMPRESSED')).toBeInTheDocument();

    render(
      <TokenCharts
        subsystems={[
          {
            subsystem: 'stage2',
            calls: 1,
            sum_total: undefined as never,
            sum_cached: 0,
            sum_cost_usd: undefined as never,
            pct_cost: undefined as never,
            pct_tokens: undefined as never,
          },
        ]}
        sortedSymbols={[
          {
            symbol: 'GBPUSD',
            calls: 2,
            sum_total: 100,
            sum_thinking: 10,
            sum_cost_usd: undefined as never,
          },
        ]}
        maxSymTokens={100}
        symSortKey="sum_cost_usd"
        symSortAsc={false}
        toggleSymSort={noopSort}
        renderSortIcon={renderIcon}
      />,
    );
    expect(screen.getByText('STAGE2')).toBeInTheDocument();
    expect(within(screen.getByText('GBPUSD').closest('tr') as HTMLElement).getByText('$0.0000')).toBeInTheDocument();

    render(
      <TokenRoleTable
        filteredAndSortedRoles={[
          {
            task_role: 'sparse_role',
            subsystem: 'stage2',
            calls: 3,
            fallback_calls: 0,
            avg_input: undefined as never,
            avg_output: undefined as never,
            sum_input: 0,
            sum_output: 0,
            sum_thinking: 0,
            sum_cached: 0,
            sum_total: 100,
            thinking_pct: undefined as never,
            avg_latency_ms: undefined as never,
            sum_cost_usd: undefined as never,
          },
        ]}
        maxRoleTokens={100}
        roleSortKey="sum_total"
        roleSortAsc={false}
        toggleRoleSort={noopSort}
        roleSearch=""
        setRoleSearch={vi.fn()}
        subsystemFilter="all"
        setSubsystemFilter={vi.fn()}
        availableSubsystems={['stage2']}
        renderSortIcon={renderIcon}
      />,
    );
    expect(screen.getByText('sparse_role')).toBeInTheDocument();
    expect(within(screen.getByText('sparse_role').closest('tr') as HTMLElement).getByText('0.0%')).toBeInTheDocument();
    expect(screen.getByText('$0.00000')).toBeInTheDocument();

    render(
      <TokenRecentStreamCard
        recentLogs={[
          {
            id: 99,
            timestamp: '2026-11-24T09:00:00Z',
            task_role: 'ok_role',
            subsystem: 'stage1',
            model: 'm',
            input_tokens: 10,
            output_tokens: 5,
            total_tokens: 15,
            cost_usd: 0,
            status: 'completed',
          },
        ]}
      />,
    );
    expect(screen.getByText('OK')).toBeInTheDocument();
  });
});
