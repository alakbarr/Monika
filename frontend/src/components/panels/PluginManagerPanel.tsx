import React, { useEffect, useState } from 'react';
import { api } from '../../lib/api';
import type { PluginItem, PluginCatalogItem } from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { ConfirmModal } from '../ui/ConfirmModal';
import { useDashboardStore } from '../../store/dashboardStore';
import { InstalledPluginsView } from './plugins/InstalledPluginsView';
import { PluginConfigDrawer } from './plugins/PluginConfigDrawer';
import {
  CustomPipInstallerView,
  MarketplacePluginsView,
  PluginConsoleModal,
} from './plugins/MarketplaceAndPipViews';

export const PluginManagerPanel: React.FC = () => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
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
  const [configPlugin, setConfigPlugin] = useState<PluginItem | null>(null);
  const [configSchema, setConfigSchema] = useState<Record<string, unknown> | null>(null);
  const [configLoading, setConfigLoading] = useState<boolean>(false);
  const [configError, setConfigError] = useState<string | null>(null);

  const handleConfigure = async (plugin: PluginItem) => {
    setConfigPlugin(plugin);
    setConfigSchema(null);
    setConfigError(null);
    setConfigLoading(true);
    try {
      const schema = await api.pluginSchema(plugin.id);
      setConfigSchema(schema);
    } catch (err: unknown) {
      setConfigError(err instanceof Error ? err.message : String(err));
    } finally {
      setConfigLoading(false);
    }
  };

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
    setInstallTarget(packageName.trim());
  };

  const executeInstall = async (packageName: string) => {
    setInstallTarget(null);
    if (!isAuthenticated) {
      setStatusBanner({ type: 'err', message: 'Authentication required: Installing plugins requires an authenticated owner session.' });
      return;
    }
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
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          <span className="ws-section-title" style={{ fontSize: '14px' }}>
            Plugin Marketplace &amp; Harness Host
          </span>
          <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
            Active: <strong style={{ color: 'var(--color-gain)' }}>{activeCount}</strong>/{plugins.length}
          </span>
        </div>

        <div className="ws-toolbar-group">
          <div className="ws-seg-group">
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
                className={`ws-seg-btn ${activeSubView === key ? 'ws-seg-btn--active' : ''}`}
              >
                {label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => {
              sounds.playClick('typewriter');
              loadData();
            }}
            disabled={loading}
            className="ws-btn-subtle"
          >
            {loading ? 'Refreshing...' : 'Refresh'}
          </button>
        </div>
      </div>

      {statusBanner && (
        <div
          style={{
            padding: '10px 14px',
            borderRadius: '10px',
            background: statusBanner.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: statusBanner.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
            border: `1px solid ${statusBanner.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            fontSize: '12px',
            fontFamily: 'var(--font-mono)',
          }}
        >
          <span>{statusBanner.message}</span>
          <button
            type="button"
            aria-label="Dismiss status message"
            onClick={() => setStatusBanner(null)}
            style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', fontWeight: 700, minWidth: '24px', minHeight: '24px' }}
          >
            ✕
          </button>
        </div>
      )}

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
          onConfigure={handleConfigure}
        />
      )}

      {activeSubView === 'marketplace' && (
        <MarketplacePluginsView catalog={catalog} plugins={plugins} installing={installing} canEdit={isAuthenticated} onInstall={handleInstall} />
      )}

      {activeSubView === 'custom' && (
        <CustomPipInstallerView customPackage={customPackage} setCustomPackage={setCustomPackage} installing={installing} canEdit={isAuthenticated} onInstall={handleInstall} />
      )}

      {showConsoleModal && (
        <PluginConsoleModal installing={installing} consoleOutput={consoleOutput} onClose={() => setShowConsoleModal(false)} />
      )}

      {configPlugin && (
        <PluginConfigDrawer
          plugin={configPlugin}
          schema={configSchema}
          loading={configLoading}
          error={configError}
          onClose={() => setConfigPlugin(null)}
        />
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
