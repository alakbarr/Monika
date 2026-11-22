import React from 'react';
import type { PluginItem } from '../../../types/openapi';

interface InstalledPluginsViewProps {
  plugins: PluginItem[];
  categories: string[];
  searchQuery: string;
  setSearchQuery: (v: string) => void;
  selectedCategory: string;
  setSelectedCategory: (v: string) => void;
  actionPendingId: string | null;
  onToggle: (plugin: PluginItem) => void;
  onUninstall: (id: string) => void;
}

export const InstalledPluginsView: React.FC<InstalledPluginsViewProps> = ({
  plugins,
  categories,
  searchQuery,
  setSearchQuery,
  selectedCategory,
  setSelectedCategory,
  actionPendingId,
  onToggle,
  onUninstall,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
    <div style={{ display: 'flex', gap: '12px', flexWrap: 'wrap', alignItems: 'center', background: 'var(--color-paper)', padding: '10px 14px', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-card)' }}>
      <input
        type="text"
        placeholder="Search plugins by name, id, description..."
        value={searchQuery}
        onChange={(e) => setSearchQuery(e.target.value)}
        style={{ flex: '1 1 250px', padding: '6px 12px', fontFamily: 'var(--font-precision)', fontSize: '0.85rem', border: '1px solid var(--color-rule)', borderRadius: '4px', background: 'var(--color-paper-raised)', color: 'var(--color-ink)' }}
      />
      <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
        <span style={{ fontFamily: 'var(--font-precision)', fontSize: '0.82rem', color: 'var(--color-ink-soft)' }}>Category:</span>
        <select
          value={selectedCategory}
          onChange={(e) => setSelectedCategory(e.target.value)}
          style={{ padding: '6px 10px', fontFamily: 'var(--font-precision)', fontSize: '0.82rem', border: '1px solid var(--color-rule)', borderRadius: '4px', background: 'var(--color-paper-raised)', color: 'var(--color-ink)' }}
        >
          {categories.map((c) => <option key={c} value={c}>{c.toUpperCase()}</option>)}
        </select>
      </div>
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))', gap: '14px' }}>
      {plugins.map((plugin) => {
        const isPending = actionPendingId === plugin.id;
        const isActive = plugin.enabled;
        const isDegraded = plugin.status.startsWith('DEGRADED');

        return (
          <div
            key={plugin.id}
            className="win-window ledger-card"
            style={{
              background: 'var(--color-paper-raised)',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-card)',
              padding: '16px',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              gap: '12px',
              boxShadow: 'var(--shadow-card)',
              opacity: isActive ? 1 : 0.72,
              transition: 'opacity 0.2s ease',
            }}
          >
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                <div>
                  <div style={{ fontFamily: 'var(--font-heading)', fontSize: '1rem', fontWeight: 700, color: 'var(--color-ink)' }}>{plugin.name}</div>
                  <div style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '0.78rem', color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                    id: {plugin.id} • v{plugin.version}
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px' }}>
                  <span
                    style={{
                      fontFamily: 'var(--font-mono, monospace)',
                      fontSize: '11px',
                      fontWeight: 700,
                      padding: '2px 8px',
                      borderRadius: '3px',
                      background: isDegraded ? 'var(--color-warn-dim)' : isActive ? 'var(--color-profit-dim)' : 'var(--color-paper-subtle)',
                      color: isDegraded ? 'var(--color-text-warn)' : isActive ? 'var(--color-text-profit)' : 'var(--color-ink-soft)',
                      border: `1px solid ${isDegraded ? 'var(--color-warn)' : isActive ? 'var(--color-profit)' : 'var(--color-rule)'}`,
                    }}
                  >
                    {isDegraded ? 'DEGRADED' : isActive ? 'ACTIVE' : 'DISABLED'}
                  </span>
                  <span style={{ fontFamily: 'var(--font-precision)', fontSize: '11px', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>
                    {plugin.category} • {plugin.origin}
                  </span>
                </div>
              </div>

              <div style={{ fontFamily: 'var(--font-body)', fontSize: '0.84rem', color: 'var(--color-ink)', marginTop: '10px', lineHeight: 1.4 }}>
                {plugin.description || 'No description provided.'}
              </div>

              {plugin.status_message && (
                <div style={{ marginTop: '8px', padding: '6px 8px', borderRadius: '4px', background: 'var(--color-warn-dim)', border: '1px solid var(--color-warn)', fontFamily: 'var(--font-mono, monospace)', fontSize: '11px', color: 'var(--color-text-warn)' }}>
                  {plugin.status_message}
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderTop: '1px solid var(--color-rule)', paddingTop: '10px', marginTop: '4px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                {plugin.can_uninstall && (
                  <button
                    type="button"
                    onClick={() => onUninstall(plugin.id)}
                    disabled={isPending}
                    style={{ fontFamily: 'var(--font-precision)', fontSize: '11px', padding: '3px 8px', background: 'var(--color-loss-dim)', color: 'var(--color-text-loss)', border: '1px solid var(--color-loss)', borderRadius: '3px', cursor: 'pointer' }}
                  >
                    Uninstall
                  </button>
                )}
              </div>

              <button
                type="button"
                onClick={() => onToggle(plugin)}
                disabled={isPending || !plugin.can_toggle}
                style={{
                  fontFamily: 'var(--font-heading)',
                  fontSize: '0.8rem',
                  fontWeight: 700,
                  padding: '6px 14px',
                  borderRadius: '4px',
                  cursor: plugin.can_toggle && !isPending ? 'pointer' : 'not-allowed',
                  background: isActive ? 'var(--color-profit)' : 'var(--color-paper)',
                  color: isActive ? 'var(--color-paper-raised)' : 'var(--color-ink-soft)',
                  border: `1px solid ${isActive ? 'var(--color-profit)' : 'var(--color-rule)'}`,
                  display: 'flex',
                  alignItems: 'center',
                  gap: '6px',
                  transition: 'all 0.15s ease',
                }}
                title={!plugin.can_toggle ? 'Core invariant cannot be toggled off' : 'Click to toggle ON/OFF'}
              >
                <span>{isPending ? '...' : isActive ? '●' : '○'}</span>
                <span>{isPending ? 'Updating...' : isActive ? 'ON (Active)' : 'OFF (Standby)'}</span>
              </button>
            </div>
          </div>
        );
      })}
    </div>
  </div>
);
