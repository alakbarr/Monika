import React, { useState, useEffect, Suspense } from 'react';
import { Header } from './components/layout/Header';
import { BreadcrumbBar } from './components/layout/BreadcrumbBar';
import { GlobalStatusBar } from './components/layout/GlobalStatusBar';
import { MobileNavDrawer } from './components/layout/MobileNavDrawer';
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
import { MacroBriefPanel } from './components/panels/MacroBriefPanel';
import { PerformancePanel } from './components/panels/PerformancePanel';
import { EdgeMetricsPanel } from './components/panels/EdgeMetricsPanel';
import { ActivityFeed } from './components/panels/ActivityFeed';
import { SystemPanel } from './components/panels/SystemPanel';
import { RiskPanel } from './components/panels/RiskPanel';
import { AgentChatPanel } from './components/panels/AgentChatPanel';
import { getStoredToken } from './lib/api';
import { useDashboardStore } from './store/dashboardStore';
import { useWebSocket } from './hooks/useWebSocket';
import { usePolling } from './hooks/usePolling';
import './App.css';

const CandlestickChart = React.lazy(() =>
  import('./components/charts/CandlestickChart').then((m) => ({ default: m.CandlestickChart }))
);
const GraphVisualizerPanel = React.lazy(() =>
  import('./components/panels/GraphVisualizerPanel').then((m) => ({ default: m.GraphVisualizerPanel }))
);
const AssetAnalysisWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/AssetAnalysisWorkspace').then((m) => ({ default: m.AssetAnalysisWorkspace }))
);
const TradeSignalWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/TradeSignalWorkspace').then((m) => ({ default: m.TradeSignalWorkspace }))
);
const NewsFeedWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/NewsFeedWorkspace').then((m) => ({ default: m.NewsFeedWorkspace }))
);
const TwitterFeedWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/TwitterFeedWorkspace').then((m) => ({ default: m.TwitterFeedWorkspace }))
);
const VixWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/VixWorkspace').then((m) => ({ default: m.VixWorkspace }))
);
const FedWatchWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/FedWatchWorkspace').then((m) => ({ default: m.FedWatchWorkspace }))
);
const SentimentWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/SentimentWorkspace').then((m) => ({ default: m.SentimentWorkspace }))
);
const CalendarCotWorkspace = React.lazy(() =>
  import('./components/panels/brief_data/CalendarCotWorkspace').then((m) => ({ default: m.CalendarCotWorkspace }))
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
const SubAgentsWorkspace = React.lazy(() =>
  import('./components/panels/SubAgentsWorkspace').then((m) => ({ default: m.SubAgentsWorkspace }))
);

const App: React.FC = () => {
  const { activeTab, setActiveTab, setTheme, brief, selectedSymbol, fetchAll, setAgentSheetOpen } =
    useDashboardStore();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [cmdPaletteOpen, setCmdPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [manualOrderOpen, setManualOrderOpen] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [pendingOpenManualOrder, setPendingOpenManualOrder] = useState(false);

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
          setActiveTab('trading_terminal');
          return;
        }
        if (keyLower === 'r') {
          e.preventDefault();
          fetchAll();
          return;
        }
      }

      if (!e.metaKey && !e.ctrlKey && ['1', '2', '3', '4', '5', '6', '7'].includes(e.key)) {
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
            {/* Workspace 1: Chat */}
            {activeTab === 'chat' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span className="section-kicker">MONIKA ORCHESTRATOR · INTERACTIVE COMMAND DESK</span>
                  <button type="button" onClick={() => setAgentSheetOpen(true)} className="editorial-btn">
                    OPEN IN FLOATING DOCK SHEET
                  </button>
                </div>
                <AgentChatPanel />
              </div>
            )}
            {activeTab === 'sessions' && <SessionBrowserPanel />}
            {activeTab === 'subagents' && <SubAgentsWorkspace />}
            {activeTab === 'memories' && <MemoryBrowserPanel />}
            {activeTab === 'skills' && <SkillManagerPanel />}

            {/* Workspace 2: Brief & Data */}
            {activeTab === 'macro' && <MacroBriefPanel brief={brief} />}
            {activeTab === 'asset_analysis' && <AssetAnalysisWorkspace />}
            {activeTab === 'trade_signals' && <TradeSignalWorkspace />}
            {activeTab === 'news' && <NewsFeedWorkspace />}
            {activeTab === 'twitter' && <TwitterFeedWorkspace />}
            {activeTab === 'vix' && <VixWorkspace />}
            {activeTab === 'fedwatch' && <FedWatchWorkspace />}
            {activeTab === 'sentiment' && <SentimentWorkspace />}
            {activeTab === 'calendar_cot' && <CalendarCotWorkspace />}

            {/* Workspace 3: Terminal */}
            {activeTab === 'trading_terminal' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '24px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
                  <span className="section-kicker">MULTI-PANE CHART WORKSTATION &amp; ACTIVE ORDER LEDGER</span>
                  <button type="button" onClick={handleOpenManualOrder} className="editorial-btn editorial-btn-primary">
                    OPEN ORDER TICKET
                  </button>
                </div>
                <CandlestickChart initialSymbol={selectedSymbol || 'EURUSD'} height={540} />
                <PositionsTable />
              </div>
            )}

            {/* Workspace 4: Performance */}
            {activeTab === 'performance_metrics' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '28px' }}>
                <PerformancePanel />
                <EdgeMetricsPanel />
              </div>
            )}

            {/* Workspace 5: Lab */}
            {activeTab === 'strategy_backtest' && <BacktestPanel />}
            {activeTab === 'llm_benchmark' && <BenchmarkPanel />}

            {/* Workspace 6: Settings */}
            {activeTab === 'settings_trade_risk' && <ConfigEditorPanel />}
            {activeTab === 'settings_budget' && <TokenAuditPanel />}
            {activeTab === 'settings_plugins_mcp' && <PluginManagerPanel />}

            {/* Workspace 7: System & Observability */}
            {activeTab === 'sys_risk_monitor' && <RiskPanel />}
            {activeTab === 'sys_dag' && <GraphVisualizerPanel />}
            {activeTab === 'sys_observability' && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '32px' }}>
                <ObservabilityPanel />
                <ActivityFeed />
              </div>
            )}
            {activeTab === 'sys_diagnostics' && <SystemPanel />}
            {activeTab === 'sys_pty' && <TerminalPanel />}
          </Suspense>
        </ErrorBoundary>
      </main>

      <GlobalStatusBar onOpenCommandPalette={() => setCmdPaletteOpen(true)} />
    </div>
  );
};

export default App;
