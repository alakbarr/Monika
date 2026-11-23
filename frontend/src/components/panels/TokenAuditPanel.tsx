import React, { useEffect, useState, useCallback, useMemo } from 'react';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import type { TokenSummaryResponse, TokenPerTurnCostResponse } from '../../types/openapi';
import type { TokenRoleItem, TokenSubsystemItem, TokenSymbolItem, TokenRecentLog } from '../../types/ui';
import { RefreshCw, ArrowUpDown, ArrowUp, ArrowDown } from 'lucide-react';
import { TokenCharts } from './tokens/TokenCharts';
import { TokenRoleTable } from './tokens/TokenRoleTable';
import { TokenSummaryCardsRow } from './tokens/TokenSummaryCardsRow';
import { TokenRecentStreamCard } from './tokens/TokenRecentStreamCard';

export const TokenAuditPanel: React.FC = () => {
  const [hours, setHours] = useState<number>(24);
  const [loading, setLoading] = useState<boolean>(true);
  const [refreshing, setRefreshing] = useState<boolean>(false);
  const [summary, setSummary] = useState<TokenSummaryResponse | null>(null);
  const [roles, setRoles] = useState<TokenRoleItem[]>([]);
  const [subsystems, setSubsystems] = useState<TokenSubsystemItem[]>([]);
  const [symbols, setSymbols] = useState<TokenSymbolItem[]>([]);
  const [recentLogs, setRecentLogs] = useState<TokenRecentLog[]>([]);
  const [contextTracker, setContextTracker] = useState<Record<string, unknown> | null>(null);
  const [turnCost, setTurnCost] = useState<TokenPerTurnCostResponse | null>(null);
  const [roleSearch, setRoleSearch] = useState<string>('');
  const [subsystemFilter, setSubsystemFilter] = useState<string>('all');
  const [symSortKey, setSymSortKey] = useState<keyof TokenSymbolItem>('sum_cost_usd');
  const [symSortAsc, setSymSortAsc] = useState<boolean>(false);
  const [roleSortKey, setRoleSortKey] = useState<keyof TokenRoleItem>('sum_total');
  const [roleSortAsc, setRoleSortAsc] = useState<boolean>(false);

  const budgetTier = useMemo<'NORMAL' | 'COMPRESSED' | 'DEGRADED' | 'UNVERIFIED'>(() => {
    if (!contextTracker && !summary) return 'UNVERIFIED';
    const util = Number(contextTracker?.utilization_pct ?? 0);
    const errors = summary?.error_count ?? 0;
    const hitRate = summary?.cache_hit_rate_pct;
    if (util > 80 || errors > 5) return 'DEGRADED';
    if (util > 60 || (hitRate != null && hitRate < 40)) return 'COMPRESSED';
    return 'NORMAL';
  }, [contextTracker, summary]);

  const fetchData = useCallback(async (isRefresh = false) => {
    if (isRefresh) setRefreshing(true);
    else setLoading(true);
    try {
      const [sumRes, rolesRes, subsRes, symsRes, logsRes, ctxRes, turnRes] = await Promise.allSettled([
        api.tokensSummary(hours),
        api.tokensRoles(hours),
        api.tokensSubsystems(hours),
        api.tokensSymbols(hours),
        api.tokensRecent(50),
        api.tokenContextTracker(),
        api.tokenPerTurnCost(hours),
      ]);
      if (sumRes.status === 'fulfilled') setSummary(sumRes.value);
      if (rolesRes.status === 'fulfilled') setRoles(rolesRes.value.items || []);
      if (subsRes.status === 'fulfilled') setSubsystems(subsRes.value.items || []);
      if (symsRes.status === 'fulfilled') setSymbols(symsRes.value.items || []);
      if (logsRes.status === 'fulfilled') setRecentLogs(logsRes.value.items || []);
      if (ctxRes.status === 'fulfilled') setContextTracker(ctxRes.value as unknown as Record<string, unknown>);
      if (turnRes.status === 'fulfilled') setTurnCost(turnRes.value);
    } catch (err) {
      console.error('Failed to load token audit data:', err);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [hours]);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const toggleSymSort = (key: keyof TokenSymbolItem) => {
    if (symSortKey === key) setSymSortAsc((prev) => !prev);
    else { setSymSortKey(key); setSymSortAsc(false); }
  };

  const toggleRoleSort = (key: keyof TokenRoleItem) => {
    if (roleSortKey === key) setRoleSortAsc((prev) => !prev);
    else { setRoleSortKey(key); setRoleSortAsc(false); }
  };

  const maxRoleTokens = useMemo(() => Math.max(...roles.map((r) => r.sum_total), 1), [roles]);
  const maxSymTokens = useMemo(() => Math.max(...symbols.map((s) => s.sum_total), 1), [symbols]);
  const availableSubsystems = useMemo(() => Array.from(new Set(roles.map((r) => r.subsystem))).sort(), [roles]);

  const filteredAndSortedRoles = useMemo(() => {
    return roles
      .filter((r) => {
        const matchesSub = subsystemFilter === 'all' || r.subsystem === subsystemFilter;
        const matchesSearch = !roleSearch || r.task_role.toLowerCase().includes(roleSearch.toLowerCase()) || r.subsystem.toLowerCase().includes(roleSearch.toLowerCase());
        return matchesSub && matchesSearch;
      })
      .sort((a, b) => {
        const vA = a[roleSortKey];
        const vB = b[roleSortKey];
        if (typeof vA === 'string' && typeof vB === 'string') return roleSortAsc ? vA.localeCompare(vB) : vB.localeCompare(vA);
        return roleSortAsc ? Number(vA) - Number(vB) : Number(vB) - Number(vA);
      });
  }, [roles, subsystemFilter, roleSearch, roleSortKey, roleSortAsc]);

  const sortedSymbols = useMemo(() => {
    return [...symbols].sort((a, b) => {
      const vA = a[symSortKey];
      const vB = b[symSortKey];
      if (typeof vA === 'string' && typeof vB === 'string') return symSortAsc ? vA.localeCompare(vB) : vB.localeCompare(vA);
      return symSortAsc ? Number(vA) - Number(vB) : Number(vB) - Number(vA);
    });
  }, [symbols, symSortKey, symSortAsc]);

  const renderSortIcon = (current: string, key: string, asc: boolean) => {
    if (current !== key) return <ArrowUpDown size={11} style={{ opacity: 0.3, marginLeft: 4 }} />;
    return asc ? <ArrowUp size={11} style={{ marginLeft: 4, color: 'var(--color-brass)' }} /> : <ArrowDown size={11} style={{ marginLeft: 4, color: 'var(--color-brass)' }} />;
  };

  if (loading) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        <Skeleton height={100} />
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '16px' }}>
          <Skeleton height={90} /><Skeleton height={90} /><Skeleton height={90} /><Skeleton height={90} />
        </div>
        <Skeleton height={300} />
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div className="liquid-glass-panel" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '16px 20px', flexWrap: 'wrap', gap: '12px', borderLeft: '3px solid var(--color-brass)' }}>
        <div>
          <span className="editorial-kicker">I. COMPUTE ECONOMICS &amp; KV-CACHE EFFICIENCY</span>
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: 'var(--text-title-lg)', fontWeight: 400, margin: '2px 0 0 0', color: 'var(--color-ink)', letterSpacing: '-0.02em' }}>
            Token Consumption &amp; Expenditure Ledger
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', minHeight: '30px', boxSizing: 'border-box', background: 'var(--color-surface)', padding: '2px', borderRadius: 'var(--radius-sm)', border: '1px solid var(--color-rule)' }}>
            {[{ label: '6H', val: 6 }, { label: '24H', val: 24 }, { label: '7D', val: 168 }, { label: '30D', val: 720 }].map((t) => (
              <button
                key={t.val}
                type="button"
                aria-label={`Filter token ledger to last ${t.label}`}
                onClick={() => setHours(t.val)}
                className="typewriter-btn"
                style={{ minWidth: '28px', minHeight: '24px', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', padding: '2px 10px', background: hours === t.val ? 'var(--color-brass)' : 'transparent', color: hours === t.val ? 'var(--color-on-inverted)' : 'var(--color-ink)', border: 'none', borderRadius: '1px', fontSize: '11px', fontWeight: hours === t.val ? 700 : 500, cursor: 'pointer', fontFamily: 'var(--font-precision)' }}
              >
                {t.label}
              </button>
            ))}
          </div>

          <button
            onClick={() => fetchData(true)}
            disabled={refreshing}
            className="typewriter-btn"
            style={{ display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: '6px', height: '28px', boxSizing: 'border-box', padding: '0 12px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', color: 'var(--color-ink)', fontSize: '11px', textTransform: 'uppercase', letterSpacing: '0.04em', cursor: refreshing ? 'not-allowed' : 'pointer', fontFamily: 'var(--font-precision)' }}
          >
            <RefreshCw size={12} className={refreshing ? 'animate-spin' : ''} />
            {refreshing ? 'REFRESHING...' : 'REFRESH'}
          </button>
        </div>
      </div>

      <TokenSummaryCardsRow hours={hours} summary={summary} contextTracker={contextTracker} turnCost={turnCost} subsystems={subsystems} budgetTier={budgetTier} />

      <TokenCharts subsystems={subsystems} sortedSymbols={sortedSymbols} maxSymTokens={maxSymTokens} symSortKey={symSortKey} symSortAsc={symSortAsc} toggleSymSort={toggleSymSort} renderSortIcon={renderSortIcon} />

      <TokenRoleTable
        filteredAndSortedRoles={filteredAndSortedRoles}
        maxRoleTokens={maxRoleTokens}
        roleSortKey={roleSortKey}
        roleSortAsc={roleSortAsc}
        toggleRoleSort={toggleRoleSort}
        roleSearch={roleSearch}
        setRoleSearch={setRoleSearch}
        subsystemFilter={subsystemFilter}
        setSubsystemFilter={setSubsystemFilter}
        availableSubsystems={availableSubsystems}
        renderSortIcon={renderSortIcon}
      />

      <TokenRecentStreamCard recentLogs={recentLogs} />
    </div>
  );
};
