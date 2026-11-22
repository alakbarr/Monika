import React from 'react';
import type { PluginCatalogItem, PluginItem } from '../../../types/openapi';

interface MarketplacePluginsViewProps {
  catalog: PluginCatalogItem[];
  plugins: PluginItem[];
  installing: boolean;
  isAdmin: boolean;
  onInstall: (pkg: string) => void;
}

export const MarketplacePluginsView: React.FC<MarketplacePluginsViewProps> = ({
  catalog,
  plugins,
  installing,
  isAdmin,
  onInstall,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
    <div style={{ padding: '12px 16px', borderRadius: 'var(--radius-card)', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', fontFamily: 'var(--font-precision)', fontSize: '0.84rem', color: 'var(--color-ink)' }}>
      <strong>Curated Community Marketplace</strong>: Official plugins and verified extensions for Monika.
      Click <strong>1-Click Install</strong> to fetch via pip into Monika virtual environment.
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))', gap: '14px' }}>
      {catalog.map((item) => {
        const isInstalled = plugins.some((p) => p.id === item.id || p.name === item.name);
        return (
          <div key={item.id} className="win-window ledger-card" style={{ background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-card)', padding: '16px', display: 'flex', flexDirection: 'column', justifyContent: 'space-between', gap: '12px', boxShadow: 'var(--shadow-card)' }}>
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                <div>
                  <div style={{ fontFamily: 'var(--font-heading)', fontSize: '1rem', fontWeight: 700, color: 'var(--color-ink)' }}>{item.name}</div>
                  <div style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '0.78rem', color: 'var(--color-ink-soft)', marginTop: '2px' }}>
                    {item.package} • v{item.version}
                  </div>
                </div>
                <span style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '11px', padding: '2px 8px', borderRadius: '3px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}>
                  {item.category}
                </span>
              </div>

              <div style={{ fontFamily: 'var(--font-body)', fontSize: '0.84rem', color: 'var(--color-ink)', marginTop: '10px', lineHeight: 1.4 }}>{item.description}</div>
              <div style={{ fontFamily: 'var(--font-precision)', fontSize: '11px', color: 'var(--color-ink-soft)', marginTop: '8px' }}>Author: {item.author}</div>
            </div>

            <div style={{ borderTop: '1px solid var(--color-rule)', paddingTop: '10px', display: 'flex', justifyContent: 'flex-end' }}>
              <button
                onClick={() => onInstall(item.package)}
                disabled={installing || !isAdmin}
                title={!isAdmin ? 'Admin role required to install plugins' : undefined}
                className="win-btn"
                style={{
                  fontFamily: 'var(--font-heading)',
                  fontSize: '0.82rem',
                  fontWeight: 700,
                  padding: '6px 16px',
                  cursor: installing || !isAdmin ? 'not-allowed' : 'pointer',
                  background: isInstalled ? 'var(--color-paper-subtle)' : 'var(--color-paper-raised)',
                  color: isInstalled ? 'var(--color-ink-soft)' : 'var(--color-ink)',
                }}
              >
                {isInstalled ? '✓ Reinstall / Update' : '1-Click Install'}
              </button>
            </div>
          </div>
        );
      })}
    </div>
  </div>
);

interface CustomPipInstallerViewProps {
  customPackage: string;
  setCustomPackage: (v: string) => void;
  installing: boolean;
  isAdmin: boolean;
  onInstall: (pkg: string) => void;
}

export const CustomPipInstallerView: React.FC<CustomPipInstallerViewProps> = ({
  customPackage,
  setCustomPackage,
  installing,
  isAdmin,
  onInstall,
}) => (
  <div className="win-window ledger-card" style={{ background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-card)', padding: '20px', maxWidth: '680px', boxShadow: 'var(--shadow-card)' }}>
    <div style={{ fontFamily: 'var(--font-heading)', fontSize: '1.1rem', fontWeight: 700, color: 'var(--color-ink)', marginBottom: '8px' }}>
      Direct Pip Package Installation
    </div>
    <div style={{ fontFamily: 'var(--font-body)', fontSize: '0.85rem', color: 'var(--color-ink-soft)', marginBottom: '16px', lineHeight: 1.4 }}>
      Enter any valid Monika plugin package name (e.g. <code>monika-plugin-telegram-extended</code>),
      Git HTTPS URL (e.g. <code>https://github.com/user/monika-plugin-x.git</code>), or local <code>.whl</code> file path.
    </div>

    <div style={{ display: 'flex', gap: '8px', marginBottom: '14px' }}>
      <input
        type="text"
        placeholder="e.g. monika-plugin-deepseek"
        value={customPackage}
        onChange={(e) => setCustomPackage(e.target.value)}
        style={{ flex: 1, padding: '8px 12px', fontFamily: 'var(--font-mono, monospace)', fontSize: '0.85rem', border: '1px solid var(--color-rule)', borderRadius: '4px', background: 'var(--color-paper)', color: 'var(--color-ink)' }}
      />
      <button
        onClick={() => onInstall(customPackage)}
        disabled={installing || !customPackage.trim() || !isAdmin}
        title={!isAdmin ? 'Admin role required to install plugins' : undefined}
        className="win-btn"
        style={{ fontFamily: 'var(--font-heading)', fontSize: '0.85rem', fontWeight: 700, padding: '8px 20px', cursor: installing || !customPackage.trim() || !isAdmin ? 'not-allowed' : 'pointer' }}
      >
        {installing ? 'Installing...' : 'Install via pip'}
      </button>
    </div>

    <div style={{ fontFamily: 'var(--font-mono, monospace)', fontSize: '11px', color: 'var(--color-ink-soft)', background: 'var(--color-paper)', padding: '10px 12px', borderRadius: '4px', border: '1px solid var(--color-rule)' }}>
      Virtualenv Python: Executed via <code>sys.executable -m pip install</code>.<br />
      Security filter enforced: Dangerous shell tokens are strictly rejected.
    </div>
  </div>
);

export const PluginConsoleModal: React.FC<{
  installing: boolean;
  consoleOutput: string | null;
  onClose: () => void;
}> = ({ installing, consoleOutput, onClose }) => (
  <div style={{ position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, background: 'rgba(0, 0, 0, 0.65)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 9999, padding: '20px' }}>
    <div className="win-window ledger-card console-scanline" role="dialog" aria-modal="true" aria-labelledby="plugin-console-title" style={{ background: 'var(--color-console-bg)', color: 'var(--color-console-phosphor)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-card)', width: '100%', maxWidth: '720px', maxHeight: '80vh', display: 'flex', flexDirection: 'column', boxShadow: 'var(--shadow-elevated)', overflow: 'hidden' }}>
      <div className="win-titlebar" style={{ padding: '8px 14px', borderBottom: '1px solid var(--color-rule)', display: 'flex', justifyContent: 'space-between', alignItems: 'center', background: 'var(--color-win-yellow)', color: 'var(--color-on-win-yellow)' }}>
        <span id="plugin-console-title" style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', fontWeight: 700, letterSpacing: '0.05em' }}>
          {installing ? 'INSTALLING PLUGIN VIA PIP...' : 'TERMINAL INSTALLATION OUTPUT'}
        </span>
        <button type="button" onClick={onClose} disabled={installing} aria-label="Close terminal output" style={{ background: 'transparent', border: 'none', color: 'var(--color-on-win-yellow)', fontSize: '1rem', fontWeight: 'bold', cursor: installing ? 'not-allowed' : 'pointer' }}>
          ✕
        </button>
      </div>
      <div style={{ padding: '16px', overflowY: 'auto', fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', lineHeight: 1.6, whiteSpace: 'pre-wrap', flex: 1, minHeight: '260px', color: 'var(--color-console-phosphor)', background: 'var(--color-console-bg)' }}>
        {consoleOutput}
      </div>
      <div style={{ padding: '10px 16px', borderTop: '1px solid var(--color-rule)', display: 'flex', justifyContent: 'flex-end', background: 'var(--color-paper-raised)' }}>
        <button onClick={onClose} disabled={installing} className="win-btn" style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', padding: '6px 16px', cursor: installing ? 'not-allowed' : 'pointer' }}>
          {installing ? 'Please wait...' : 'Close'}
        </button>
      </div>
    </div>
  </div>
);
