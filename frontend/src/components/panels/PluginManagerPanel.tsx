import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { PluginItem, PluginCatalogItem } from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';

export const PluginManagerPanel: React.FC = () => {
  const userRole = useDashboardStore((s) => s.userRole);
  const isAdmin = userRole === 'admin';
  const [activeSubView, setActiveSubView] = useState<'installed' | 'marketplace' | 'custom'>('installed');
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  const [catalog, setCatalog] = useState<PluginCatalogItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [selectedCategory, setSelectedCategory] = useState<string>('all');
  const [actionPendingId, setActionPendingId] = useState<string | null>(null);

  // In-app alert banner & confirm modal states
  const [statusBanner, setStatusBanner] = useState<{ type: 'ok' | 'err'; message: string } | null>(null);
  const [uninstallTarget, setUninstallTarget] = useState<string | null>(null);
  const [installTarget, setInstallTarget] = useState<string | null>(null);

  // Custom package install state
  const [customPackage, setCustomPackage] = useState<string>('');
  const [installing, setInstalling] = useState<boolean>(false);
  const [consoleOutput, setConsoleOutput] = useState<string | null>(null);
  const [showConsoleModal, setShowConsoleModal] = useState<boolean>(false);

  const loadData = async () => {
    setLoading(true);
    try {
      const [pluginsRes, catalogRes] = await Promise.all([
        api.plugins(),
        api.pluginCatalog(),
      ]);
      if (pluginsRes?.plugins) setPlugins(pluginsRes.plugins);
      if (catalogRes?.catalog) setCatalog(catalogRes.catalog);
    } catch (err) {
      console.error('Failed to load plugin data:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadData();
  }, []);

  const handleToggle = async (plugin: PluginItem) => {
    if (!plugin.can_toggle || actionPendingId) return;
    sounds.playClick('typewriter');
    setActionPendingId(plugin.id);
    const nextState = !plugin.enabled;

    try {
      const res = await api.pluginToggle(plugin.id, plugin.category, nextState);
      if (res?.plugins) {
        setPlugins(res.plugins);
      } else {
        // Fallback optimistic update
        setPlugins((prev) =>
          prev.map((p) =>
            p.id === plugin.id
              ? {
                  ...p,
                  enabled: nextState,
                  status: nextState ? 'ACTIVE' : 'DISABLED',
                }
              : p
          )
        );
      }
    } catch (err) {
      console.error('Failed to toggle plugin:', err);
      setStatusBanner({ type: 'err', message: `Failed to toggle plugin status: ${err}` });
    } finally {
      setActionPendingId(null);
    }
  };

  const handleInstall = (packageName: string) => {
    if (!isAdmin) {
      setStatusBanner({ type: 'err', message: 'Forbidden: Installing plugins requires Role.ADMIN privileges.' });
      return;
    }
    if (!packageName.trim() || installing) return;
    setInstallTarget(packageName.trim());
  };

  const executeInstall = async (packageName: string) => {
    setInstallTarget(null);
    if (!packageName.trim() || installing) return;
    sounds.playClick('toggle');
    setInstalling(true);
    setConsoleOutput(`[Harness.Installer] Running pip install: ${packageName.trim()}...\nPlease wait...`);
    setShowConsoleModal(true);

    try {
      const res = await api.pluginInstall(packageName.trim());
      setConsoleOutput(
        res.output ||
          `[Harness.Installer] Successfully installed ${packageName}. Refreshing plugins list...`
      );
      if (res?.plugins) {
        setPlugins(res.plugins);
      } else {
        await loadData();
      }
    } catch (err: unknown) {
      setConsoleOutput(`[ERROR] Installation failed:\n${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setInstalling(false);
    }
  };

  const handleUninstall = (packageName: string) => {
    setUninstallTarget(packageName);
  };

  const executeUninstall = async (packageName: string) => {
    sounds.playClick('toggle');
    setActionPendingId(packageName);
    setStatusBanner(null);

    try {
      const res = await api.pluginUninstall(packageName);
      setStatusBanner({
        type: 'ok',
        message: res.output || `Package ${packageName} uninstalled successfully.`,
      });
      if (res?.plugins) {
        setPlugins(res.plugins);
      } else {
        await loadData();
      }
    } catch (err: unknown) {
      setStatusBanner({
        type: 'err',
        message: `Failed to uninstall package: ${err instanceof Error ? err.message : String(err)}`,
      });
    } finally {
      setActionPendingId(null);
      setUninstallTarget(null);
    }
  };

  const categories = ['all', ...Array.from(new Set(plugins.map((p) => p.category)))];

  const filteredPlugins = plugins.filter((p) => {
    const matchesCat = selectedCategory === 'all' || p.category === selectedCategory;
    const matchesSearch =
      searchQuery === '' ||
      p.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
      p.id.toLowerCase().includes(searchQuery.toLowerCase()) ||
      (p.description || '').toLowerCase().includes(searchQuery.toLowerCase());
    return matchesCat && matchesSearch;
  });

  const activeCount = plugins.filter((p) => p.enabled).length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      {/* Swiss Liquid Glass Masthead */}
      <div
        className="liquid-glass-panel"
        style={{
          padding: '16px 20px',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '12px',
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">
            I. MODULAR EXTENSION HARNESS &amp; LIFECYCLE
          </span>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'var(--text-title-lg)',
              fontWeight: 400,
              letterSpacing: '-0.02em',
              color: 'var(--color-ink)',
              margin: '2px 0 0 0',
            }}
          >
            Plugin Marketplace &amp; Harness Host
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div
            style={{
              fontFamily: 'var(--font-precision)',
              fontSize: '0.85rem',
              padding: '6px 12px',
              borderRadius: '4px',
              background: 'var(--color-paper)',
              border: '1px solid var(--color-rule)',
            }}
          >
            Active: <strong style={{ color: 'var(--color-ledger-green)' }}>{activeCount}</strong> / {plugins.length}
          </div>

          <button
            onClick={() => {
              sounds.playClick('typewriter');
              loadData();
            }}
            disabled={loading}
            className="win-btn"
            style={{
              fontFamily: 'var(--font-precision)',
              fontSize: '0.82rem',
              padding: '6px 14px',
              cursor: loading ? 'not-allowed' : 'pointer',
            }}
          >
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </div>

      {/* In-App Status Banner */}
      {statusBanner && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: '4px',
            background: statusBanner.type === 'ok' ? 'var(--color-profit-bg, #065f4622)' : 'var(--color-loss-bg, #991b1b22)',
            color: statusBanner.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)',
            border: `1px solid ${statusBanner.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            fontSize: '12px',
            fontFamily: 'var(--font-precision)',
          }}
        >
          <span>{statusBanner.message}</span>
          <button
            type="button"
            onClick={() => setStatusBanner(null)}
            style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700 }}
          >
            ✕
          </button>
        </div>
      )}

      {/* View Switcher Tabs */}
      <div
        style={{
          display: 'flex',
          gap: '8px',
          borderBottom: '1px solid var(--color-rule)',
          paddingBottom: '2px',
        }}
      >
        <button
          type="button"
          onClick={() => {
            sounds.playClick('typewriter');
            setActiveSubView('installed');
          }}
          className={`tab-btn ${activeSubView === 'installed' ? 'active' : ''}`}
          style={{
            fontFamily: 'var(--font-heading)',
            fontSize: '0.9rem',
            padding: '6px 18px',
            minHeight: '28px',
            color: activeSubView === 'installed' ? 'var(--text-primary)' : 'var(--text-secondary)',
            background: activeSubView === 'installed' ? 'var(--bg-surface)' : 'var(--bg-elevated)',
            border: '1px solid var(--border-default)',
            borderBottom: activeSubView === 'installed' ? '1px solid var(--bg-surface)' : '1px solid var(--border-default)',
            borderTopLeftRadius: '4px',
            borderTopRightRadius: '4px',
            cursor: 'pointer',
            fontWeight: activeSubView === 'installed' ? 700 : 500,
          }}
        >
          Installed Plugins ({plugins.length})
        </button>

        <button
          type="button"
          onClick={() => {
            sounds.playClick('typewriter');
            setActiveSubView('marketplace');
          }}
          className={`tab-btn ${activeSubView === 'marketplace' ? 'active' : ''}`}
          style={{
            fontFamily: 'var(--font-heading)',
            fontSize: '0.9rem',
            padding: '6px 18px',
            minHeight: '28px',
            color: activeSubView === 'marketplace' ? 'var(--text-primary)' : 'var(--text-secondary)',
            background: activeSubView === 'marketplace' ? 'var(--bg-surface)' : 'var(--bg-elevated)',
            border: '1px solid var(--border-default)',
            borderBottom: activeSubView === 'marketplace' ? '1px solid var(--bg-surface)' : '1px solid var(--border-default)',
            borderTopLeftRadius: '4px',
            borderTopRightRadius: '4px',
            cursor: 'pointer',
            fontWeight: activeSubView === 'marketplace' ? 700 : 500,
          }}
        >
          Marketplace Catalog ({catalog.length})
        </button>

        <button
          type="button"
          onClick={() => {
            sounds.playClick('typewriter');
            setActiveSubView('custom');
          }}
          className={`tab-btn ${activeSubView === 'custom' ? 'active' : ''}`}
          style={{
            fontFamily: 'var(--font-heading)',
            fontSize: '0.9rem',
            padding: '6px 18px',
            minHeight: '28px',
            color: activeSubView === 'custom' ? 'var(--text-primary)' : 'var(--text-secondary)',
            background: activeSubView === 'custom' ? 'var(--bg-surface)' : 'var(--bg-elevated)',
            border: '1px solid var(--border-default)',
            borderBottom: activeSubView === 'custom' ? '1px solid var(--bg-surface)' : '1px solid var(--border-default)',
            borderTopLeftRadius: '4px',
            borderTopRightRadius: '4px',
            cursor: 'pointer',
            fontWeight: activeSubView === 'custom' ? 700 : 500,
          }}
        >
          Custom Local (pip)
        </button>
      </div>

      {/* VIEW 1: INSTALLED PLUGINS */}
      {activeSubView === 'installed' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          {/* Filter Bar */}
          <div
            style={{
              display: 'flex',
              gap: '12px',
              flexWrap: 'wrap',
              alignItems: 'center',
              background: 'var(--color-paper)',
              padding: '10px 14px',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-card)',
            }}
          >
            <input
              type="text"
              placeholder="Search plugins by name, id, description..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              style={{
                flex: '1 1 250px',
                padding: '6px 12px',
                fontFamily: 'var(--font-precision)',
                fontSize: '0.85rem',
                border: '1px solid var(--color-rule)',
                borderRadius: '4px',
                background: 'var(--color-paper-raised)',
                color: 'var(--color-ink)',
              }}
            />

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ fontFamily: 'var(--font-precision)', fontSize: '0.82rem', color: 'var(--color-ink-soft)' }}>
                Category:
              </span>
              <select
                value={selectedCategory}
                onChange={(e) => setSelectedCategory(e.target.value)}
                style={{
                  padding: '6px 10px',
                  fontFamily: 'var(--font-precision)',
                  fontSize: '0.82rem',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '4px',
                  background: 'var(--color-paper-raised)',
                  color: 'var(--color-ink)',
                }}
              >
                {categories.map((c) => (
                  <option key={c} value={c}>
                    {c.toUpperCase()}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Plugin Cards Grid */}
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))',
              gap: '14px',
            }}
          >
            {filteredPlugins.map((plugin) => {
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
                    {/* Header Row */}
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                      <div>
                        <div
                          style={{
                            fontFamily: 'var(--font-heading)',
                            fontSize: '1rem',
                            fontWeight: 700,
                            color: 'var(--color-ink)',
                          }}
                        >
                          {plugin.name}
                        </div>
                        <div
                          style={{
                            fontFamily: 'var(--font-mono, monospace)',
                            fontSize: '0.78rem',
                            color: 'var(--color-ink-soft)',
                            marginTop: '2px',
                          }}
                        >
                          id: {plugin.id} • v{plugin.version}
                        </div>
                      </div>

                      {/* Status Badges */}
                      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '4px' }}>
                        <span
                          style={{
                            fontFamily: 'var(--font-mono, monospace)',
                            fontSize: '11px',
                            fontWeight: 700,
                            padding: '2px 8px',
                            borderRadius: '3px',
                            background: isDegraded
                              ? 'var(--color-warn-dim)'
                              : isActive
                              ? 'var(--color-profit-dim)'
                              : 'var(--color-paper-subtle)',
                            color: isDegraded
                              ? 'var(--color-text-warn)'
                              : isActive
                              ? 'var(--color-text-profit)'
                              : 'var(--color-ink-soft)',
                            border: `1px solid ${
                              isDegraded ? 'var(--color-warn)' : isActive ? 'var(--color-profit)' : 'var(--color-rule)'
                            }`,
                          }}
                        >
                          {isDegraded ? 'DEGRADED' : isActive ? 'ACTIVE' : 'DISABLED'}
                        </span>

                        <span
                          style={{
                            fontFamily: 'var(--font-precision)',
                            fontSize: '11px',
                            color: 'var(--color-ink-soft)',
                            textTransform: 'uppercase',
                          }}
                        >
                          {plugin.category} • {plugin.origin}
                        </span>
                      </div>
                    </div>

                    {/* Description */}
                    <div
                      style={{
                        fontFamily: 'var(--font-body)',
                        fontSize: '0.84rem',
                        color: 'var(--color-ink)',
                        marginTop: '10px',
                        lineHeight: 1.4,
                      }}
                    >
                      {plugin.description || 'No description provided.'}
                    </div>

                    {/* Degraded Message if any */}
                    {plugin.status_message && (
                      <div
                        style={{
                          marginTop: '8px',
                          padding: '6px 8px',
                          borderRadius: '4px',
                          background: 'var(--color-warn-dim)',
                          border: '1px solid var(--color-warn)',
                          fontFamily: 'var(--font-mono, monospace)',
                          fontSize: '11px',
                          color: 'var(--color-text-warn)',
                        }}
                      >
                        {plugin.status_message}
                      </div>
                    )}
                  </div>

                  {/* Actions Bar */}
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      borderTop: '1px solid var(--color-rule)',
                      paddingTop: '10px',
                      marginTop: '4px',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      {plugin.can_uninstall && (
                        <button
                          type="button"
                          onClick={() => handleUninstall(plugin.id)}
                          disabled={isPending}
                          style={{
                            fontFamily: 'var(--font-precision)',
                            fontSize: '11px',
                            padding: '3px 8px',
                            background: 'var(--color-loss-dim)',
                            color: 'var(--color-text-loss)',
                            border: '1px solid var(--color-loss)',
                            borderRadius: '3px',
                            cursor: 'pointer',
                          }}
                        >
                          Uninstall
                        </button>
                      )}
                    </div>

                    {/* Instant ON/OFF Switch */}
                    <button
                      type="button"
                      onClick={() => handleToggle(plugin)}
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
      )}

      {/* VIEW 2: COMMUNITY MARKETPLACE */}
      {activeSubView === 'marketplace' && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div
            style={{
              padding: '12px 16px',
              borderRadius: 'var(--radius-card)',
              background: 'var(--color-paper)',
              border: '1px solid var(--color-rule)',
              fontFamily: 'var(--font-precision)',
              fontSize: '0.84rem',
              color: 'var(--color-ink)',
            }}
          >
            <strong>Curated Community Marketplace</strong>: Official plugins and verified extensions for Monika.
            Click <strong>1-Click Install</strong> to fetch via pip into Monika virtual environment.
          </div>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(360px, 1fr))',
              gap: '14px',
            }}
          >
            {catalog.map((item) => {
              const isInstalled = plugins.some((p) => p.id === item.id || p.name === item.name);

              return (
                <div
                  key={item.id}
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
                  }}
                >
                  <div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '8px' }}>
                      <div>
                        <div
                          style={{
                            fontFamily: 'var(--font-heading)',
                            fontSize: '1rem',
                            fontWeight: 700,
                            color: 'var(--color-ink)',
                          }}
                        >
                          {item.name}
                        </div>
                        <div
                          style={{
                            fontFamily: 'var(--font-mono, monospace)',
                            fontSize: '0.78rem',
                            color: 'var(--color-ink-soft)',
                            marginTop: '2px',
                          }}
                        >
                          {item.package} • v{item.version}
                        </div>
                      </div>

                      <span
                        style={{
                          fontFamily: 'var(--font-mono, monospace)',
                          fontSize: '11px',
                          padding: '2px 8px',
                          borderRadius: '3px',
                          background: 'var(--color-paper)',
                          border: '1px solid var(--color-rule)',
                          color: 'var(--color-ink-soft)',
                          textTransform: 'uppercase',
                        }}
                      >
                        {item.category}
                      </span>
                    </div>

                    <div
                      style={{
                        fontFamily: 'var(--font-body)',
                        fontSize: '0.84rem',
                        color: 'var(--color-ink)',
                        marginTop: '10px',
                        lineHeight: 1.4,
                      }}
                    >
                      {item.description}
                    </div>

                    <div
                      style={{
                        fontFamily: 'var(--font-precision)',
                        fontSize: '11px',
                        color: 'var(--color-ink-soft)',
                        marginTop: '8px',
                      }}
                    >
                      Author: {item.author}
                    </div>
                  </div>

                  <div
                    style={{
                      borderTop: '1px solid var(--color-rule)',
                      paddingTop: '10px',
                      display: 'flex',
                      justifyContent: 'flex-end',
                    }}
                  >
                    <button
                      onClick={() => handleInstall(item.package)}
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
      )}

      {/* VIEW 3: CUSTOM PIP INSTALLER */}
      {activeSubView === 'custom' && (
        <div
          className="win-window ledger-card"
          style={{
            background: 'var(--color-paper-raised)',
            border: '1px solid var(--color-rule)',
            borderRadius: 'var(--radius-card)',
            padding: '20px',
            maxWidth: '680px',
            boxShadow: 'var(--shadow-card)',
          }}
        >
          <div
            style={{
              fontFamily: 'var(--font-heading)',
              fontSize: '1.1rem',
              fontWeight: 700,
              color: 'var(--color-ink)',
              marginBottom: '8px',
            }}
          >
            Direct Pip Package Installation
          </div>
          <div
            style={{
              fontFamily: 'var(--font-body)',
              fontSize: '0.85rem',
              color: 'var(--color-ink-soft)',
              marginBottom: '16px',
              lineHeight: 1.4,
            }}
          >
            Enter any valid Monika plugin package name (e.g. <code>monika-plugin-telegram-extended</code>),
            Git HTTPS URL (e.g. <code>https://github.com/user/monika-plugin-x.git</code>), or local <code>.whl</code> file path.
          </div>

          <div style={{ display: 'flex', gap: '8px', marginBottom: '14px' }}>
            <input
              type="text"
              placeholder="e.g. monika-plugin-deepseek"
              value={customPackage}
              onChange={(e) => setCustomPackage(e.target.value)}
              style={{
                flex: 1,
                padding: '8px 12px',
                fontFamily: 'var(--font-mono, monospace)',
                fontSize: '0.85rem',
                border: '1px solid var(--color-rule)',
                borderRadius: '4px',
                background: 'var(--color-paper)',
                color: 'var(--color-ink)',
              }}
            />

            <button
              onClick={() => handleInstall(customPackage)}
              disabled={installing || !customPackage.trim() || !isAdmin}
              title={!isAdmin ? 'Admin role required to install plugins' : undefined}
              className="win-btn"
              style={{
                fontFamily: 'var(--font-heading)',
                fontSize: '0.85rem',
                fontWeight: 700,
                padding: '8px 20px',
                cursor: installing || !customPackage.trim() || !isAdmin ? 'not-allowed' : 'pointer',
              }}
            >
              {installing ? 'Installing...' : 'Install via pip'}
            </button>
          </div>

          <div
            style={{
              fontFamily: 'var(--font-mono, monospace)',
              fontSize: '11px',
              color: 'var(--color-ink-soft)',
              background: 'var(--color-paper)',
              padding: '10px 12px',
              borderRadius: '4px',
              border: '1px solid var(--color-rule)',
            }}
          >
            Virtualenv Python: Executed via <code>sys.executable -m pip install</code>.<br />
            Security filter enforced: Dangerous shell tokens are strictly rejected.
          </div>
        </div>
      )}

      {/* CONSOLE MODAL FOR LIVE PIP OUTPUT */}
      {showConsoleModal && (
        <div
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            bottom: 0,
            background: 'rgba(0, 0, 0, 0.65)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            zIndex: 9999,
            padding: '20px',
          }}
        >
          <div
            className="win-window ledger-card console-scanline"
            role="dialog"
            aria-modal="true"
            aria-labelledby="plugin-console-title"
            style={{
              background: 'var(--color-console-bg)',
              color: 'var(--color-console-phosphor)',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-card)',
              width: '100%',
              maxWidth: '720px',
              maxHeight: '80vh',
              display: 'flex',
              flexDirection: 'column',
              boxShadow: 'var(--shadow-elevated)',
              overflow: 'hidden',
            }}
          >
            <div
              className="win-titlebar"
              style={{
                padding: '8px 14px',
                borderBottom: '1px solid var(--color-rule)',
                display: 'flex',
                justifyContent: 'space-between',
                alignItems: 'center',
                background: 'var(--color-win-yellow)',
                color: 'var(--color-on-win-yellow)',
              }}
            >
              <span id="plugin-console-title" style={{ fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', fontWeight: 700, letterSpacing: '0.05em' }}>
                {installing ? 'INSTALLING PLUGIN VIA PIP...' : 'TERMINAL INSTALLATION OUTPUT'}
              </span>
              <button
                type="button"
                onClick={() => setShowConsoleModal(false)}
                disabled={installing}
                aria-label="Close terminal output"
                style={{
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--color-on-win-yellow)',
                  fontSize: '1rem',
                  fontWeight: 'bold',
                  cursor: installing ? 'not-allowed' : 'pointer',
                }}
              >
                ✕
              </button>
            </div>

            <div
              style={{
                padding: '16px',
                overflowY: 'auto',
                fontFamily: 'var(--font-precision)',
                fontSize: 'var(--text-body-sm)',
                lineHeight: 1.6,
                whiteSpace: 'pre-wrap',
                flex: 1,
                minHeight: '260px',
                color: 'var(--color-console-phosphor)',
                background: 'var(--color-console-bg)',
              }}
            >
              {consoleOutput}
            </div>

            <div
              style={{
                padding: '10px 16px',
                borderTop: '1px solid var(--color-rule)',
                display: 'flex',
                justifyContent: 'flex-end',
                background: 'var(--color-paper-raised)',
              }}
            >
              <button
                onClick={() => setShowConsoleModal(false)}
                disabled={installing}
                className="win-btn"
                style={{
                  fontFamily: 'var(--font-precision)',
                  fontSize: 'var(--text-body-sm)',
                  padding: '6px 16px',
                  cursor: installing ? 'not-allowed' : 'pointer',
                }}
              >
                {installing ? 'Please wait...' : 'Close'}
              </button>
            </div>
          </div>
        </div>
      )}

      <ConfirmModal
        isOpen={installTarget !== null}
        title="CONFIRM PIP PLUGIN INSTALLATION"
        actionSummary={`Install third-party package "${installTarget || ''}" into the runtime Python environment?`}
        danger={true}
        confirmLabel="INSTALL PACKAGE"
        cancelLabel="CANCEL"
        onConfirm={() => {
          if (installTarget) {
            executeInstall(installTarget);
          }
        }}
        onCancel={() => setInstallTarget(null)}
      />

      <ConfirmModal
        isOpen={uninstallTarget !== null}
        title="UNINSTALL PLUGIN PACKAGE"
        actionSummary={`Are you sure you want to uninstall package ${uninstallTarget || ''}?`}
        danger={true}
        confirmLabel="UNINSTALL"
        cancelLabel="CANCEL"
        onConfirm={() => {
          if (uninstallTarget) {
            executeUninstall(uninstallTarget);
          }
        }}
        onCancel={() => setUninstallTarget(null)}
      />
    </div>
  );
};
