import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { PluginItem, PluginCatalogItem } from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { InstalledPluginsView } from './plugins/InstalledPluginsView';
import {
  CustomPipInstallerView,
  MarketplacePluginsView,
  PluginConsoleModal,
} from './plugins/MarketplaceAndPipViews';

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
  const [statusBanner, setStatusBanner] = useState<{ type: 'ok' | 'err'; message: string } | null>(null);
  const [uninstallTarget, setUninstallTarget] = useState<string | null>(null);
  const [installTarget, setInstallTarget] = useState<string | null>(null);
  const [customPackage, setCustomPackage] = useState<string>('');
  const [installing, setInstalling] = useState<boolean>(false);
  const [consoleOutput, setConsoleOutput] = useState<string | null>(null);
  const [showConsoleModal, setShowConsoleModal] = useState<boolean>(false);

  const loadData = async () => {
    setLoading(true);
    try {
      const [pluginsRes, catalogRes] = await Promise.all([api.plugins(), api.pluginCatalog()]);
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
        setPlugins((prev) =>
          prev.map((p) => (p.id === plugin.id ? { ...p, enabled: nextState, status: nextState ? 'ACTIVE' : 'DISABLED' } : p))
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
      setConsoleOutput(res.output || `[Harness.Installer] Successfully installed ${packageName}. Refreshing plugins list...`);
      if (res?.plugins) setPlugins(res.plugins);
      else await loadData();
    } catch (err: unknown) {
      setConsoleOutput(`[ERROR] Installation failed:\n${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setInstalling(false);
    }
  };

  const executeUninstall = async (packageName: string) => {
    sounds.playClick('toggle');
    setActionPendingId(packageName);
    setStatusBanner(null);
    try {
      const res = await api.pluginUninstall(packageName);
      setStatusBanner({ type: 'ok', message: res.output || `Package ${packageName} uninstalled successfully.` });
      if (res?.plugins) setPlugins(res.plugins);
      else await loadData();
    } catch (err: unknown) {
      setStatusBanner({ type: 'err', message: `Failed to uninstall package: ${err instanceof Error ? err.message : String(err)}` });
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
      <div className="liquid-glass-panel" style={{ padding: '16px 20px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px', borderLeft: '3px solid var(--color-brass)' }}>
        <div>
          <span className="editorial-kicker">I. MODULAR EXTENSION HARNESS &amp; LIFECYCLE</span>
          <h2 style={{ fontFamily: 'var(--font-display)', fontSize: 'var(--text-title-lg)', fontWeight: 400, letterSpacing: '-0.02em', color: 'var(--color-ink)', margin: '2px 0 0 0' }}>
            Plugin Marketplace &amp; Harness Host
          </h2>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
          <div style={{ fontFamily: 'var(--font-precision)', fontSize: '0.85rem', padding: '6px 12px', borderRadius: '4px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)' }}>
            Active: <strong style={{ color: 'var(--color-ledger-green)' }}>{activeCount}</strong> / {plugins.length}
          </div>
          <button
            onClick={() => {
              sounds.playClick('typewriter');
              loadData();
            }}
            disabled={loading}
            className="win-btn"
            style={{ fontFamily: 'var(--font-precision)', fontSize: '0.82rem', padding: '6px 14px', cursor: loading ? 'not-allowed' : 'pointer' }}
          >
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </div>

      {statusBanner && (
        <div style={{ padding: '10px 14px', borderRadius: '4px', background: statusBanner.type === 'ok' ? 'var(--color-profit-bg)' : 'var(--color-loss-bg)', color: statusBanner.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)', border: `1px solid ${statusBanner.type === 'ok' ? 'var(--color-profit)' : 'var(--color-loss)'}`, display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px', fontFamily: 'var(--font-precision)' }}>
          <span>{statusBanner.message}</span>
          <button type="button" aria-label="Dismiss status message" onClick={() => setStatusBanner(null)} style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700, minWidth: '24px', minHeight: '24px' }}>✕</button>
        </div>
      )}

      <div style={{ display: 'flex', gap: '8px', borderBottom: '1px solid var(--color-rule)', paddingBottom: '2px' }}>
        {([
          ['installed', `Installed Plugins (${plugins.length})`],
          ['marketplace', `Marketplace Catalog (${catalog.length})`],
          ['custom', 'Custom Local (pip)'],
        ] as const).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              sounds.playClick('typewriter');
              setActiveSubView(key);
            }}
            className={`tab-btn ${activeSubView === key ? 'active' : ''}`}
            style={{
              fontFamily: 'var(--font-heading)',
              fontSize: '0.9rem',
              padding: '6px 18px',
              minHeight: '28px',
              color: activeSubView === key ? 'var(--text-primary)' : 'var(--text-secondary)',
              background: activeSubView === key ? 'var(--bg-surface)' : 'var(--bg-elevated)',
              border: '1px solid var(--border-default)',
              borderBottom: activeSubView === key ? '1px solid var(--bg-surface)' : '1px solid var(--border-default)',
              borderTopLeftRadius: '4px',
              borderTopRightRadius: '4px',
              cursor: 'pointer',
              fontWeight: activeSubView === key ? 700 : 500,
            }}
          >
            {label}
          </button>
        ))}
      </div>

      {activeSubView === 'installed' && (
        <InstalledPluginsView
          plugins={filteredPlugins}
          categories={categories}
          searchQuery={searchQuery}
          setSearchQuery={setSearchQuery}
          selectedCategory={selectedCategory}
          setSelectedCategory={setSelectedCategory}
          actionPendingId={actionPendingId}
          onToggle={handleToggle}
          onUninstall={setUninstallTarget}
        />
      )}

      {activeSubView === 'marketplace' && (
        <MarketplacePluginsView catalog={catalog} plugins={plugins} installing={installing} isAdmin={isAdmin} onInstall={handleInstall} />
      )}

      {activeSubView === 'custom' && (
        <CustomPipInstallerView customPackage={customPackage} setCustomPackage={setCustomPackage} installing={installing} isAdmin={isAdmin} onInstall={handleInstall} />
      )}

      {showConsoleModal && (
        <PluginConsoleModal installing={installing} consoleOutput={consoleOutput} onClose={() => setShowConsoleModal(false)} />
      )}

      <ConfirmModal
        isOpen={installTarget !== null}
        title="CONFIRM PIP PLUGIN INSTALLATION"
        actionSummary={`Install third-party package "${installTarget || ''}" into the runtime Python environment?`}
        danger={true}
        confirmLabel="INSTALL PACKAGE"
        cancelLabel="CANCEL"
        onConfirm={() => { if (installTarget) executeInstall(installTarget); }}
        onCancel={() => setInstallTarget(null)}
      />

      <ConfirmModal
        isOpen={uninstallTarget !== null}
        title="UNINSTALL PLUGIN PACKAGE"
        actionSummary={`Are you sure you want to uninstall package ${uninstallTarget || ''}?`}
        danger={true}
        confirmLabel="UNINSTALL"
        cancelLabel="CANCEL"
        onConfirm={() => { if (uninstallTarget) executeUninstall(uninstallTarget); }}
        onCancel={() => setUninstallTarget(null)}
      />
    </div>
  );
};
