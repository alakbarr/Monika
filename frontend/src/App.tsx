import React, { useState, useEffect, Suspense } from 'react';
import { Header } from './components/layout/Header';
import { BreadcrumbBar } from './components/layout/BreadcrumbBar';
import { GlobalStatusBar } from './components/layout/GlobalStatusBar';
import { MobileNavDrawer } from './components/layout/MobileNavDrawer';
import { OverviewDeskView } from './components/layout/OverviewDeskView';
import { NAV_ITEMS, WORKSPACES } from './components/layout/navigation';
import { BootSequence } from './components/ui/BootSequence';
import { CommandPalette } from './components/ui/CommandPalette';
import { KeyboardShortcutsPanel } from './components/ui/KeyboardShortcutsPanel';
import { WeekendGapBanner } from './components/ui/WeekendGapBanner';
import { ManualOrderDrawer } from './components/ui/ManualOrderDrawer';
import { AuthModal } from './components/ui/AuthModal';
import { ErrorBoundary } from './components/ui/ErrorBoundary';
import { Skeleton } from './components/ui/Skeleton';
import { PositionsTable } from './components/panels/PositionsTable';
import { AnalysisGrid } from './components/panels/AnalysisGrid';
import { DecisionDossierModal } from './components/panels/DecisionDossierModal';
import { MacroBriefPanel } from './components/panels/MacroBriefPanel';
import { PerformancePanel } from './components/panels/PerformancePanel';
import { EdgeMetricsPanel } from './components/panels/EdgeMetricsPanel';
import { MarketDataPanel } from './components/panels/MarketDataPanel';
import { ActivityFeed } from './components/panels/ActivityFeed';
import { SystemPanel } from './components/panels/SystemPanel';
import { RiskPanel } from './components/panels/RiskPanel';
import { AgentChatPanel } from './components/panels/AgentChatPanel';
import { getStoredToken } from './lib/api';
import type { AnalysisItem } from './types/openapi';
import { useDashboardStore } from './store/dashboardStore';
import { useWebSocket } from './hooks/useWebSocket';
import { usePolling } from './hooks/usePolling';
import './App.css';

const GraphVisualizerPanel = React.lazy(() =>
  import('./components/panels/GraphVisualizerPanel').then((m) => ({ default: m.GraphVisualizerPanel }))
);
const DebateOutcomesPanel = React.lazy(() =>
  import('./components/panels/DebateOutcomesPanel').then((m) => ({ default: m.DebateOutcomesPanel }))
);
const MemoryBrowserPanel = React.lazy(() =>
  import('./components/panels/MemoryBrowserPanel').then((m) => ({ default: m.MemoryBrowserPanel }))
);
const SkillManagerPanel = React.lazy(() =>
  import('./components/panels/SkillManagerPanel').then((m) => ({ default: m.SkillManagerPanel }))
);
const BenchmarkPanel = React.lazy(() =>
  import('./components/panels/BenchmarkPanel').then((m) => ({ default: m.BenchmarkPanel }))
);
const TokenAuditPanel = React.lazy(() =>
  import('./components/panels/TokenAuditPanel').then((m) => ({ default: m.TokenAuditPanel }))
);
const BacktestPanel = React.lazy(() =>
  import('./components/panels/BacktestPanel').then((m) => ({ default: m.BacktestPanel }))
);
const SignalsTriggersPanel = React.lazy(() =>
  import('./components/panels/SignalsTriggersPanel').then((m) => ({ default: m.SignalsTriggersPanel }))
);
const ObservabilityPanel = React.lazy(() =>
  import('./components/panels/ObservabilityPanel').then((m) => ({ default: m.ObservabilityPanel }))
);
const ConfigEditorPanel = React.lazy(() =>
  import('./components/panels/ConfigEditorPanel').then((m) => ({ default: m.ConfigEditorPanel }))
);
const PluginManagerPanel = React.lazy(() =>
  import('./components/panels/PluginManagerPanel').then((m) => ({ default: m.PluginManagerPanel }))
);
const TerminalPanel = React.lazy(() =>
  import('./components/panels/TerminalPanel').then((m) => ({ default: m.TerminalPanel }))
);
const SessionBrowserPanel = React.lazy(() =>
  import('./components/panels/SessionBrowserPanel').then((m) => ({ default: m.SessionBrowserPanel }))
);

const App: React.FC = () => {
  const { activeTab, setActiveTab, setTheme, brief, analyses, selectedSymbol, fetchAll, setAgentSheetOpen } =
    useDashboardStore();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [cmdPaletteOpen, setCmdPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [manualOrderOpen, setManualOrderOpen] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [pendingOpenManualOrder, setPendingOpenManualOrder] = useState(false);
  const [dossierAnalysis, setDossierAnalysis] = useState<AnalysisItem | null>(null);
  const [showSmcChart, setShowSmcChart] = useState(false);

  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdPaletteOpen((prev) => !prev);
        return;
      }
      const target = e.target as HTMLElement | null;
      if (target && (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)) return;

      if (e.key === '?' || (e.shiftKey && e.key === '/')) {
        e.preventDefault();
        setShortcutsOpen((prev) => !prev);
        return;
      }

      if (!e.metaKey && !e.ctrlKey && !e.altKey) {
        const keyLower = e.key.toLowerCase();
        if (keyLower === 't') {
          e.preventDefault();
          const currTheme = useDashboardStore.getState().theme;
          setTheme(currTheme === 'dark' ? 'light' : 'dark');
          return;
        }
        if (keyLower === 'c') {
          e.preventDefault();
          setActiveTab('terminal');
          return;
        }
        if (keyLower === 'r') {
          e.preventDefault();
          fetchAll();
          return;
        }
      }

      if (!e.metaKey && !e.ctrlKey && ['1', '2', '3', '4', '5'].includes(e.key)) {
        const targetWs = WORKSPACES[parseInt(e.key, 10) - 1];
        if (targetWs) {
          e.preventDefault();
          setActiveTab(targetWs.defaultTab);
        }
      }
    };

    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [setActiveTab, setTheme, fetchAll]);

  useEffect(() => {
    const handleAuthError = () => {
      if (!getStoredToken()) setAuthModalOpen(true);
    };
    window.addEventListener('dashboard-auth-error', handleAuthError);
    window.addEventListener('monika:auth-error', handleAuthError);
    return () => {
      window.removeEventListener('dashboard-auth-error', handleAuthError);
      window.removeEventListener('monika:auth-error', handleAuthError);
    };
  }, []);

  const handleOpenManualOrder = () => {
    if (!getStoredToken()) {
      setPendingOpenManualOrder(true);
      setAuthModalOpen(true);
    } else {
      setManualOrderOpen(true);
    }
  };

  useWebSocket();
  usePolling();

  const latestDispatch = analyses && analyses.length > 0 ? analyses[0] : null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', minHeight: '100vh', background: 'var(--color-canvas)' }}>
      <BootSequence />
      <CommandPalette isOpen={cmdPaletteOpen} onClose={() => setCmdPaletteOpen(false)} />
      <KeyboardShortcutsPanel isOpen={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
      <ManualOrderDrawer isOpen={manualOrderOpen} onClose={() => setManualOrderOpen(false)} onOrderSuccess={fetchAll} />
      <AuthModal
        isOpen={authModalOpen}
        onClose={() => {
          setAuthModalOpen(false);
          setPendingOpenManualOrder(false);
        }}
        onSuccess={() => {
          setAuthModalOpen(false);
          fetchAll();
          if (pendingOpenManualOrder) {
            setPendingOpenManualOrder(false);
            setManualOrderOpen(true);
          }
        }}
      />
      <DecisionDossierModal
        isOpen={Boolean(dossierAnalysis)}
        onClose={() => setDossierAnalysis(null)}
        analysisId={dossierAnalysis?.id}
        symbol={dossierAnalysis?.symbol}
      />

      <Header
        onOpenMobileNav={() => setMobileNavOpen(true)}
        onOpenAuthModal={() => setAuthModalOpen(true)}
        onOpenManualOrder={handleOpenManualOrder}
      />
      <MobileNavDrawer
        isOpen={mobileNavOpen}
        activeTab={activeTab}
        tabs={NAV_ITEMS}
        onSelectTab={setActiveTab}
        onClose={() => setMobileNavOpen(false)}
      />
      <BreadcrumbBar />

      <main role="main" className="main-content" style={{ flex: 1 }}>
        <WeekendGapBanner />
        <ErrorBoundary resetKey={activeTab}>
          <Suspense
            fallback={
              <div style={{ padding: '24px 0', display: 'flex', flexDirection: 'column', gap: '16px' }}>
                <Skeleton height="120px" />
                <Skeleton height="360px" />
              </div>
            }
          >
            {activeTab === 'overview' && (
              <OverviewDeskView
                brief={brief}
                latestDispatch={latestDispatch}
                selectedSymbol={selectedSymbol || 'EURUSD'}
                showSmcChart={showSmcChart}
                onToggleSmcChart={() => setShowSmcChart((prev) => !prev)}
                onOpenDossier={setDossierAnalysis}
                onOpenBriefTab={setActiveTab}
              />
            )}
            {activeTab === 'positions' && <PositionsTable />}
            {activeTab === 'signals' && <SignalsTriggersPanel />}
            {activeTab === 'market' && <MarketDataPanel />}
            {activeTab === 'debates' && <DebateOutcomesPanel />}
            {activeTab === 'analysis' && <AnalysisGrid />}
            {activeTab === 'graph' && <GraphVisualizerPanel />}
            {activeTab === 'memory' && <MemoryBrowserPanel />}
            {activeTab === 'skills' && <SkillManagerPanel />}
            {activeTab === 'brief' && <MacroBriefPanel brief={brief} />}
            {activeTab === 'risk' && <RiskPanel />}
            {activeTab === 'performance' && <PerformancePanel />}
            {activeTab === 'edge' && <EdgeMetricsPanel />}
            {activeTab === 'backtest' && <BacktestPanel />}
            {activeTab === 'benchmark' && <BenchmarkPanel />}
            {activeTab === 'tokens' && <TokenAuditPanel />}
            {activeTab === 'config' && <ConfigEditorPanel />}
            {activeTab === 'observability' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '32px' }}>
                <ObservabilityPanel />
                <ActivityFeed />
              </div>
            )}
            {activeTab === 'plugins' && <PluginManagerPanel />}
            {activeTab === 'system' && <SystemPanel />}
            {activeTab === 'terminal' && <TerminalPanel />}
            {activeTab === 'sessions' && <SessionBrowserPanel />}
            {activeTab === 'chat' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span className="section-kicker">FULLSCREEN AGENT DIALOGUE &amp; TELEGRAPH CONSOLE</span>
                  <button type="button" onClick={() => setAgentSheetOpen(true)} className="editorial-btn">
                    OPEN IN FLOATING DOCK SHEET
                  </button>
                </div>
                <AgentChatPanel />
              </div>
            )}
          </Suspense>
        </ErrorBoundary>
      </main>

      <GlobalStatusBar onOpenCommandPalette={() => setCmdPaletteOpen(true)} />
    </div>
  );
};

export default App;
