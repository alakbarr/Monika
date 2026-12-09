import React from 'react';
import type { PluginCatalogItem, PluginItem } from '../../../types/openapi';

interface MarketplacePluginsViewProps {
  catalog: PluginCatalogItem[];
  plugins: PluginItem[];
  installing: boolean;
  canEdit: boolean;
  onInstall: (pkg: string) => void;
}

export const MarketplacePluginsView: React.FC<MarketplacePluginsViewProps> = ({
  catalog,
  plugins,
  installing,
  canEdit,
  onInstall,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
    <div className="ws-surface" style={{ padding: '12px 16px', fontSize: '12.5px', color: 'var(--color-ink-secondary)' }}>
      <strong style={{ color: 'var(--color-ink)' }}>Curated Community Marketplace</strong>: Official plugins and verified extensions for Monika.
      Click <strong style={{ color: 'var(--color-ink)' }}>1-Click Install</strong> to fetch via pip into Monika virtual environment.
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))', gap: '12px' }}>
      {catalog.map((item) => {
        const isInstalled = plugins.some((p) => p.id === item.id || p.name === item.name);
        return (
          <div
            key={item.id}
            className="ws-surface"
            style={{
              padding: '15px 16px',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              gap: '12px',
            }}
          >
            <div>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                <div>
                  <div style={{ fontSize: '14px', fontWeight: 700, color: 'var(--color-ink)' }}>{item.name}</div>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                    {item.package} • v{item.version}
                  </div>
                </div>
                <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', textTransform: 'uppercase' }}>
                  {item.category}
                </span>
              </div>

              <div style={{ fontSize: '12.5px', color: 'var(--color-ink-secondary)', marginTop: '10px', lineHeight: 1.45 }}>{item.description}</div>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '8px' }}>Author: {item.author}</div>
            </div>

            <div style={{ borderTop: '1px solid var(--color-rule-soft)', paddingTop: '10px', display: 'flex', justifyContent: 'flex-end' }}>
              <button
                type="button"
                onClick={() => onInstall(item.package)}
                disabled={installing || !canEdit}
                title={!canEdit ? 'Owner authentication required to install plugins' : undefined}
                className={isInstalled ? 'ws-btn-subtle' : 'ws-btn-primary'}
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
  canEdit: boolean;
  onInstall: (pkg: string) => void;
}

export const CustomPipInstallerView: React.FC<CustomPipInstallerViewProps> = ({
  customPackage,
  setCustomPackage,
  installing,
  canEdit,
  onInstall,
}) => (
  <div className="ws-surface" style={{ padding: '18px 20px', maxWidth: '680px' }}>
    <div style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', marginBottom: '6px' }}>
      Direct Pip Package Installation
    </div>
    <div style={{ fontSize: '12.5px', color: 'var(--color-ink-muted)', marginBottom: '14px', lineHeight: 1.45 }}>
      Enter any valid Monika plugin package name (e.g. <code>monika-plugin-telegram-extended</code>),
      Git HTTPS URL (e.g. <code>https://github.com/user/monika-plugin-x.git</code>), or local <code>.whl</code> file path.
    </div>

    <div style={{ display: 'flex', gap: '8px', marginBottom: '14px', flexWrap: 'wrap' }}>
      <input
        type="text"
        placeholder="e.g. monika-plugin-deepseek"
        value={customPackage}
        onChange={(e) => setCustomPackage(e.target.value)}
        className="ws-field-control"
        style={{ flex: '1 1 260px', fontFamily: 'var(--font-mono)' }}
      />
      <button
        type="button"
        onClick={() => onInstall(customPackage)}
        disabled={installing || !customPackage.trim() || !canEdit}
        title={!canEdit ? 'Owner authentication required to install plugins' : undefined}
        className="ws-btn-primary"
      >
        {installing ? 'Installing...' : 'Install via pip'}
      </button>
    </div>

    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)', background: 'var(--color-well)', padding: '10px 12px', borderRadius: '8px', border: '1px solid var(--color-rule-soft)', lineHeight: 1.5 }}>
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
  <div
    style={{
      position: 'fixed',
      inset: 0,
      background: 'rgba(0, 0, 0, 0.58)',
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      zIndex: 10000,
      padding: '20px',
    }}
  >
    <div
      className="ws-surface"
      role="dialog"
      aria-modal="true"
      aria-labelledby="plugin-console-title"
      style={{
        width: '100%',
        maxWidth: '720px',
        maxHeight: '82vh',
        display: 'flex',
        flexDirection: 'column',
        boxShadow: 'var(--shadow-modal)',
      }}
    >
      <div className="ws-section-head" style={{ flexShrink: 0 }}>
        <span id="plugin-console-title" className="ws-section-title" style={{ fontFamily: 'var(--font-mono)' }}>
          {installing ? 'INSTALLING PLUGIN VIA PIP...' : 'TERMINAL INSTALLATION OUTPUT'}
        </span>
        <button
          type="button"
          onClick={onClose}
          disabled={installing}
          aria-label="Close terminal output"
          className="ws-icon-btn"
          style={{ borderColor: 'transparent', background: 'transparent', fontWeight: 700 }}
        >
          ✕
        </button>
      </div>

      <div
        style={{
          flex: 1,
          minHeight: 0,
          overflowY: 'auto',
          padding: '16px',
          fontFamily: 'var(--font-mono)',
          fontSize: '12px',
          lineHeight: 1.55,
          whiteSpace: 'pre-wrap',
          color: 'var(--color-console-phosphor)',
          background: 'var(--color-console-bg)',
        }}
      >
        {consoleOutput}
      </div>

      <div
        style={{
          padding: '10px 16px',
          borderTop: '1px solid var(--color-rule-soft)',
          display: 'flex',
          justifyContent: 'flex-end',
          flexShrink: 0,
          background: 'var(--color-canvas)',
        }}
      >
        <button type="button" onClick={onClose} disabled={installing} className="ws-btn-subtle">
          {installing ? 'Please wait...' : 'Close'}
        </button>
      </div>
    </div>
  </div>
);
