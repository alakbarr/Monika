import React from 'react';
import { Coins, Search } from 'lucide-react';
import type { TokenRoleItem } from '../../../types/ui';
import { fmt } from '../../../lib/formatters';

interface TokenRoleTableProps {
  filteredAndSortedRoles: TokenRoleItem[];
  maxRoleTokens: number;
  roleSortKey: keyof TokenRoleItem;
  roleSortAsc: boolean;
  toggleRoleSort: (key: keyof TokenRoleItem) => void;
  roleSearch: string;
  setRoleSearch: (s: string) => void;
  subsystemFilter: string;
  setSubsystemFilter: (s: string) => void;
  availableSubsystems: string[];
  renderSortIcon: (current: string, key: string, asc: boolean) => React.ReactNode;
}

export const TokenRoleTable: React.FC<TokenRoleTableProps> = ({
  filteredAndSortedRoles,
  maxRoleTokens,
  roleSortKey,
  roleSortAsc,
  toggleRoleSort,
  roleSearch,
  setRoleSearch,
  subsystemFilter,
  setSubsystemFilter,
  availableSubsystems,
  renderSortIcon,
}) => (
  <div className="ws-surface">
    <div className="ws-section-head">
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <Coins size={14} color="var(--color-warn)" />
        <span className="ws-section-title">Task Role Consumption Breakdown</span>
        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{filteredAndSortedRoles.length} roles</span>
      </div>

      <div className="ws-toolbar-group">
        <div className="ws-input-box">
          <Search size={13} color="var(--color-ink-muted)" />
          <input
            type="text"
            placeholder="Filter role..."
            value={roleSearch}
            onChange={(e) => setRoleSearch(e.target.value)}
            style={{ width: '125px', fontFamily: 'var(--font-mono)' }}
          />
        </div>

        <select
          value={subsystemFilter}
          onChange={(e) => setSubsystemFilter(e.target.value)}
          className="ws-select"
          style={{ fontFamily: 'var(--font-mono)' }}
        >
          <option value="all">All Subsystems</option>
          {availableSubsystems.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>
    </div>

    <div style={{ overflowX: 'auto' }}>
      <table className="ws-clean-table tabular-nums">
        <thead>
          <tr>
            <th onClick={() => toggleRoleSort('task_role')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center' }}>
                Role / Subsystem {renderSortIcon(roleSortKey, 'task_role', roleSortAsc)}
              </div>
            </th>
            <th onClick={() => toggleRoleSort('calls')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center' }}>
                Calls {renderSortIcon(roleSortKey, 'calls', roleSortAsc)}
              </div>
            </th>
            <th onClick={() => toggleRoleSort('sum_total')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center' }}>
                Total Tokens (Bar) {renderSortIcon(roleSortKey, 'sum_total', roleSortAsc)}
              </div>
            </th>
            <th style={{ textAlign: 'left' }}>Avg In / Out</th>
            <th onClick={() => toggleRoleSort('thinking_pct')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center' }}>
                Thinking % {renderSortIcon(roleSortKey, 'thinking_pct', roleSortAsc)}
              </div>
            </th>
            <th onClick={() => toggleRoleSort('avg_latency_ms')} style={{ textAlign: 'left', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center' }}>
                Avg Latency {renderSortIcon(roleSortKey, 'avg_latency_ms', roleSortAsc)}
              </div>
            </th>
            <th onClick={() => toggleRoleSort('sum_cost_usd')} style={{ textAlign: 'right', cursor: 'pointer', userSelect: 'none' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'flex-end' }}>
                Total Cost {renderSortIcon(roleSortKey, 'sum_cost_usd', roleSortAsc)}
              </div>
            </th>
          </tr>
        </thead>
        <tbody>
          {filteredAndSortedRoles.length > 0 ? (
            filteredAndSortedRoles.map((r) => {
              const roleBarPct = Math.min(100, Math.max(2, (r.sum_total / maxRoleTokens) * 100));
              return (
                <tr key={`${r.task_role}-${r.subsystem}`}>
                  <td>
                    <div style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-ink)' }}>{r.task_role}</div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{r.subsystem}</div>
                  </td>
                  <td style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    {r.calls}
                    {r.fallback_calls > 0 && (
                      <span style={{ color: 'var(--color-warn)', fontSize: '11px', marginLeft: '4px' }}>
                        ({r.fallback_calls} fb)
                      </span>
                    )}
                  </td>
                  <td>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '3px', fontFamily: 'var(--font-mono)' }}>
                      <span>{fmt.num(r.sum_total, 0)}</span>
                      <div style={{ height: '3px', background: 'var(--color-well)', borderRadius: '999px', overflow: 'hidden', width: '100px' }}>
                        <div style={{ width: `${roleBarPct}%`, height: '100%', background: 'var(--color-warn)', borderRadius: '999px' }} />
                      </div>
                    </div>
                  </td>
                  <td style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    {(r.avg_input ?? 0).toFixed(0)} / {(r.avg_output ?? 0).toFixed(0)}
                  </td>
                  <td>
                    <span
                      style={{
                        fontFamily: 'var(--font-mono)',
                        color: (r.thinking_pct ?? 0) > 30 ? 'var(--color-warn)' : 'var(--color-ink-muted)',
                        fontWeight: (r.thinking_pct ?? 0) > 30 ? 700 : 400,
                      }}
                    >
                      {(r.thinking_pct ?? 0).toFixed(1)}%
                    </span>
                  </td>
                  <td style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    {(r.avg_latency_ms ?? 0).toFixed(0)} ms
                  </td>
                  <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', color: 'var(--color-warn)', fontWeight: 700 }}>
                    ${(r.sum_cost_usd ?? 0).toFixed(5)}
                  </td>
                </tr>
              );
            })
          ) : (
            <tr>
              <td colSpan={7} style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)' }}>
                No roles match the selected filter.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  </div>
);
