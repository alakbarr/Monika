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
  onConfigure?: (plugin: PluginItem) => void;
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
  onConfigure,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
    <div className="ws-surface" style={{ padding: '10px 14px', display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
      <input
        type="text"
        placeholder="Search plugins by name, id, description..."
        value={searchQuery}
        onChange={(e) => setSearchQuery(e.target.value)}
        className="ws-field-control"
        style={{ flex: '1 1 250px', fontFamily: 'var(--font-mono)' }}
      />
      <div className="ws-toolbar-group">
        <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>Category:</span>
        <select
          value={selectedCategory}
          onChange={(e) => setSelectedCategory(e.target.value)}
          className="ws-field-control"
          style={{ fontFamily: 'var(--font-mono)' }}
        >
          {categories.map((c) => <option key={c} value={c}>{c.toUpperCase()}</option>)}
        </select>
      </div>
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))', gap: '12px' }}>
      {plugins.map((plugin) => {
        const isPending = actionPendingId === plugin.id;
        const isActive = plugin.enabled;
        const isDegraded = plugin.status.startsWith('DEGRADED');

        return (
          <div
            key={plugin.id}
            className="ws-surface"
            style={{
              padding: '15px 16px',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              gap: '12px',
              opacity: isActive ? 1 : 0.78,
              transition: 'opacity 0.2s ease',
            }}
          >
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                <div>
                  <div style={{ fontSize: '14px', fontWeight: 700, color: 'var(--color-ink)' }}>{plugin.name}</div>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                    id: {plugin.id} • v{plugin.version}
                  </div>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px' }}>
                  <span className={`ws-pill ${isDegraded ? 'ws-pill--warn' : isActive ? 'ws-pill--gain' : ''}`} style={{ fontFamily: 'var(--font-mono)' }}>
                    {isDegraded ? 'DEGRADED' : isActive ? 'ACTIVE' : 'DISABLED'}
                  </span>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>
                    {plugin.category} • {plugin.origin}
                  </span>
                </div>
              </div>

              <div style={{ fontSize: '12.5px', color: 'var(--color-ink-secondary)', marginTop: '10px', lineHeight: 1.45 }}>
                {plugin.description || 'No description provided.'}
              </div>

              {plugin.status_message && (
                <div style={{ marginTop: '8px', padding: '7px 10px', borderRadius: '8px', background: 'var(--color-warn-bg)', border: '1px solid var(--color-warn-border)', fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-warn)' }}>
                  {plugin.status_message}
                </div>
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '10px' }}>
              <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                {onConfigure && (
                  <button
                    type="button"
                    onClick={() => onConfigure(plugin)}
                    disabled={isPending}
                    className="ws-btn-subtle"
                  >
                    Configure
                  </button>
                )}
                {plugin.can_uninstall && (
                  <button
                    type="button"
                    onClick={() => onUninstall(plugin.id)}
                    disabled={isPending}
                    className="ws-btn-subtle"
                    style={{ borderColor: 'var(--color-loss-border)', background: 'var(--color-loss-bg)', color: 'var(--color-loss)' }}
                  >
                    Uninstall
                  </button>
                )}
              </div>

              <label
                className="ws-switch"
                style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}
                title={!plugin.can_toggle ? 'Core invariant cannot be toggled off' : 'Click to toggle ON/OFF'}
              >
                <input
                  type="checkbox"
                  aria-label={`Toggle ${plugin.name}`}
                  checked={isActive}
                  disabled={isPending || !plugin.can_toggle}
                  onChange={() => onToggle(plugin)}
                />
                <span className="ws-switch-track" aria-hidden="true" />
                <span>{isPending ? 'Updating...' : isActive ? 'Active' : 'Standby'}</span>
              </label>
            </div>
          </div>
        );
      })}
    </div>
  </div>
);
