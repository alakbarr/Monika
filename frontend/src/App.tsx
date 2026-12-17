import React, { useState, useEffect, Suspense } from 'react';
import { Header } from './components/layout/Header';
import { BreadcrumbBar } from './components/layout/BreadcrumbBar';
import { GlobalStatusBar } from './components/layout/GlobalStatusBar';
import { MobileNavDrawer } from './components/layout/MobileNavDrawer';
import { NAV_ITEMS, WORKSPACES } from './components/layout/navigation';
import { BootSequence } from './components/ui/BootSequence';
import { LocalEngineBootScreen } from './components/ui/LocalEngineBootScreen';
import { CommandPalette } from './components/ui/CommandPalette';
import { KeyboardShortcutsPanel } from './components/ui/KeyboardShortcutsPanel';
import { WeekendGapBanner } from './components/ui/WeekendGapBanner';
import { ManualOrderDrawer } from './components/ui/ManualOrderDrawer';
import { AuthModal } from './components/ui/AuthModal';
import { ErrorBoundary } from './components/ui/ErrorBoundary';
import { Skeleton } from './components/ui/Skeleton';
import { AddNodeModal } from './components/nodes/AddNodeModal';
import { SyncToVpsModal } from './components/nodes/SyncToVpsModal';
import { OnboardingHub } from './components/onboarding/OnboardingHub';
import { SpotlightTour } from './components/onboarding/SpotlightTour';
import { MobileRemoteShell } from './components/mobile/MobileRemoteShell';
import { QrPairingWelcome } from './components/mobile/QrPairingWelcome';
import { MacroBriefPanel } from './components/panels/MacroBriefPanel';
import { PerformancePanel } from './components/panels/PerformancePanel';
import { EdgeMetricsPanel } from './components/panels/EdgeMetricsPanel';
import { ActivityFeed } from './components/panels/ActivityFeed';
import { SystemPanel } from './components/panels/SystemPanel';
import { RiskPanel } from './components/panels/RiskPanel';
import { AgentChatPanel } from './components/panels/AgentChatPanel';
import { api, getStoredToken } from './lib/api';
import { getNativeBridge, type SupervisorStatusSnapshot } from './lib/nativeBridge';
import { NODE_CHANGED_EVENT, NODE_MISMATCH_EVENT, nodeRegistry, useNodeRegistry } from './lib/nodeRegistry';
import { useDashboardStore } from './store/dashboardStore';
import { useWebSocket } from './hooks/useWebSocket';
import { usePolling } from './hooks/usePolling';
import './App.css';

const TerminalWorkspace = React.lazy(() =>
  import('./components/panels/TerminalWorkspace').then((m) => ({ default: m.TerminalWorkspace }))
);
const ClosedTradesHistoryPanel = React.lazy(() =>
  import('./components/panels/ClosedTradesHistoryPanel').then((m) => ({ default: m.ClosedTradesHistoryPanel }))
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
const BacktestPanel = React.lazy(() =>
  import('./components/panels/BacktestPanel').then((m) => ({ default: m.BacktestPanel }))
);
const ObservabilityPanel = React.lazy(() =>
  import('./components/panels/ObservabilityPanel').then((m) => ({ default: m.ObservabilityPanel }))
);
const SettingsWorkspace = React.lazy(() =>
  import('./components/panels/SettingsWorkspace').then((m) => ({ default: m.SettingsWorkspace }))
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

function detectMobileViewport(): boolean {
  return window.matchMedia('(max-width: 768px)').matches;
}

const App: React.FC = () => {
  const { activeTab, setActiveTab, setTheme, brief, fetchAll, standbyMode, isAuthenticated } =
    useDashboardStore();
  const { zeroNodeIdle } = useNodeRegistry();

  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [cmdPaletteOpen, setCmdPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [manualOrderOpen, setManualOrderOpen] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [pendingOpenManualOrder, setPendingOpenManualOrder] = useState(false);
  const [addNodeOpen, setAddNodeOpen] = useState(false);
  const [syncVpsOpen, setSyncVpsOpen] = useState(false);
  const [tourOpen, setTourOpen] = useState(false);
  const [onboardingDismissed, setOnboardingDismissed] = useState(false);
  const [nodeMismatchNotice, setNodeMismatchNotice] = useState<string | null>(null);
  const [isMobileViewport, setIsMobileViewport] = useState<boolean>(detectMobileViewport);
  const [supervisorStatus, setSupervisorStatus] = useState<SupervisorStatusSnapshot | null>(null);
  const [retryingBoot, setRetryingBoot] = useState(false);

  useEffect(() => {
    void nodeRegistry.bootstrapFromNative();
    const bridge = getNativeBridge();
    if (bridge.getPlatform() !== 'tauri-windows') return;

    let cancelled = false;
    let unlistenStatus: (() => void) | null = null;
    let unlistenReady: (() => void) | null = null;

    if (bridge.getSupervisorStatus) {
      void bridge.getSupervisorStatus().then((snap) => {
        if (!cancelled && snap) setSupervisorStatus(snap);
      });
    }
    if (bridge.subscribeTauriEvent) {
      void bridge
        .subscribeTauriEvent<SupervisorStatusSnapshot>('monika://supervisor-status', (snap) => {
          if (!cancelled && snap) setSupervisorStatus(snap);
        })
        .then((fn) => {
          unlistenStatus = fn;
        })
        .catch(() => {});
      void bridge
        .subscribeTauriEvent('monika://bootstrap-ready', () => {
          if (!cancelled) void nodeRegistry.bootstrapFromNative();
        })
        .then((fn) => {
          unlistenReady = fn;
        })
        .catch(() => {});
    }

    return () => {
      cancelled = true;
      unlistenStatus?.();
      unlistenReady?.();
    };
  }, []);

  useEffect(() => {
    const bridge = getNativeBridge();
    if (bridge.getPlatform() !== 'tauri-windows') return;
    if (!zeroNodeIdle || supervisorStatus?.deploymentMode === 'remote_only') return;

    const timer = window.setInterval(() => {
      if (bridge.getSupervisorStatus) {
        void bridge.getSupervisorStatus().then((snap) => {
          if (snap) setSupervisorStatus(snap);
        });
      }
      void nodeRegistry.bootstrapFromNative();
    }, 1000);
    return () => window.clearInterval(timer);
  }, [zeroNodeIdle, supervisorStatus?.deploymentMode]);

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 768px)');
    const handleViewportChange = (ev: MediaQueryListEvent) => {
      setIsMobileViewport(ev.matches);
    };
    mq.addEventListener('change', handleViewportChange);
    return () => mq.removeEventListener('change', handleViewportChange);
  }, []);

  useEffect(() => {
    const handleMismatch = (ev: Event) => {
      const detail = (ev as CustomEvent<{ detail?: string }>).detail?.detail;
      setNodeMismatchNotice(detail || 'Active node changed on server (HTTP 409). Refreshing telemetry.');
    };
    const handleNodeChanged = () => {
      setNodeMismatchNotice(null);
    };
    window.addEventListener(NODE_MISMATCH_EVENT, handleMismatch);
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => {
      window.removeEventListener(NODE_MISMATCH_EVENT, handleMismatch);
      window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    };
  }, []);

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
      useDashboardStore.setState({ isAuthenticated: false });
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
    if (!(isAuthenticated || getStoredToken())) {
      setPendingOpenManualOrder(true);
      setAuthModalOpen(true);
    } else {
      setManualOrderOpen(true);
    }
  };

  useWebSocket();
  usePolling();

  const searchParams = new URLSearchParams(window.location.search);
  const isSetupRoute =
    window.location.pathname === '/setup' ||
    searchParams.get('onboarding') === '1' ||
    activeTab === 'setup';
  const isSetupView = isSetupRoute || (standbyMode && !onboardingDismissed);
  const isMobileShell = getNativeBridge().getPlatform() === 'tauri-android' || isMobileViewport;
  const showDesktopLocalBoot =
    zeroNodeIdle &&
    getNativeBridge().getPlatform() === 'tauri-windows' &&
    supervisorStatus?.deploymentMode !== 'remote_only';

  const openSetupHub = () => {
    setOnboardingDismissed(false);
    setActiveTab('setup');
  };

  const handleExitSetup = (options?: { startTour?: boolean }) => {
    setOnboardingDismissed(true);
    if (activeTab === 'setup') {
      setActiveTab('chat');
    }
    const exitParams = new URLSearchParams(window.location.search);
    if (window.location.pathname === '/setup' || exitParams.has('onboarding')) {
      const nextUrl = new URL(window.location.href);
      nextUrl.pathname = '/';
      nextUrl.searchParams.delete('onboarding');
      window.history.replaceState({}, '', nextUrl.toString());
    }
    if (options?.startTour) {
      setTourOpen(true);
    }
  };

  const handleCompleteTour = () => {
    setTourOpen(false);
    void api.completeOnboarding({ mark_tour_completed: true, promote_engine: false }).catch(() => {});
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', minHeight: '100vh', background: 'var(--color-canvas)' }}>
      <AddNodeModal isOpen={addNodeOpen} onClose={() => setAddNodeOpen(false)} />
      <SyncToVpsModal isOpen={syncVpsOpen} onClose={() => setSyncVpsOpen(false)} />
      <SpotlightTour isOpen={tourOpen} onComplete={handleCompleteTour} />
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

      {nodeMismatchNotice && (
        <div
          role="alert"
          style={{
            padding: '8px 16px',
            background: 'var(--color-warn-bg)',
            borderBottom: '1px solid var(--color-warn-border)',
            color: 'var(--color-warn)',
            fontSize: '12px',
            fontFamily: 'var(--font-mono)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '8px',
          }}
        >
          <span>{nodeMismatchNotice}</span>
          <button type="button" className="ws-btn-subtle" onClick={() => setNodeMismatchNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      {showDesktopLocalBoot ? (
        <LocalEngineBootScreen
          supervisorStatus={supervisorStatus}
          retrying={retryingBoot}
          onRetry={() => {
            setRetryingBoot(true);
            const br = getNativeBridge();
            if (br.restartLocalSupervisors) {
              void br
                .restartLocalSupervisors()
                .then((snap) => {
                  if (snap) setSupervisorStatus(snap);
                  return nodeRegistry.bootstrapFromNative();
                })
                .catch(() => {})
                .finally(() => setRetryingBoot(false));
            } else {
              setRetryingBoot(false);
            }
          }}
          onOpenLogs={() => {
            void getNativeBridge().openLogsDirectory?.();
          }}
          onOpenAddNode={() => setAddNodeOpen(true)}
        />
      ) : zeroNodeIdle ? (
        <QrPairingWelcome onOpenAddNode={() => setAddNodeOpen(true)} />
      ) : isSetupView ? (
        <main role="main" className="main-content" style={{ flex: 1 }}>
          <OnboardingHub
            onExitToDashboard={handleExitSetup}
            onOpenAddNode={() => setAddNodeOpen(true)}
          />
        </main>
      ) : isMobileShell ? (
        <MobileRemoteShell
          onOpenAddNode={() => setAddNodeOpen(true)}
          onOpenSyncVps={() => setSyncVpsOpen(true)}
          onOpenSetup={openSetupHub}
        />
      ) : (
        <>
          <BootSequence />
          <CommandPalette isOpen={cmdPaletteOpen} onClose={() => setCmdPaletteOpen(false)} />
          <KeyboardShortcutsPanel isOpen={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
          <ManualOrderDrawer isOpen={manualOrderOpen} onClose={() => setManualOrderOpen(false)} onOrderSuccess={fetchAll} />

          <Header
            onOpenMobileNav={() => setMobileNavOpen(true)}
            onOpenManualOrder={handleOpenManualOrder}
            onOpenAddNode={() => setAddNodeOpen(true)}
            onOpenSyncVps={() => setSyncVpsOpen(true)}
            onOpenSetup={openSetupHub}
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
                {activeTab === 'chat' && <AgentChatPanel />}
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
                  <Suspense fallback={<Skeleton height="540px" />}>
                    <TerminalWorkspace />
                  </Suspense>
                )}

                {/* Workspace 4: Performance */}
                {activeTab === 'performance_metrics' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '28px' }}>
                    <PerformancePanel />
                    <EdgeMetricsPanel />
                  </div>
                )}
                {activeTab === 'trade_history' && (
                  <Suspense fallback={<Skeleton height="400px" />}>
                    <ClosedTradesHistoryPanel />
                  </Suspense>
                )}

                {/* Workspace 5: Lab */}
                {activeTab === 'strategy_backtest' && <BacktestPanel />}
                {activeTab === 'llm_benchmark' && <BenchmarkPanel />}

                {/* Workspace 6: Settings */}
                {activeTab.startsWith('settings_') && (
                  <SettingsWorkspace
                    onOpenAuthModal={() => setAuthModalOpen(true)}
                    onOpenSetup={openSetupHub}
                  />
                )}

                {/* Workspace 7: System & Observability */}
                {activeTab === 'sys_risk_monitor' && <RiskPanel />}
                {activeTab === 'sys_dag' && <GraphVisualizerPanel />}
                {activeTab === 'sys_observability' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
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
        </>
      )}
    </div>
  );
};

export default App;
