import React, { useState, useEffect, Suspense } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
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
import { Card } from './components/ui/Card';
import { Badge } from './components/ui/Badge';
import { CockpitBar } from './components/panels/CockpitBar';
import { PositionsTable } from './components/panels/PositionsTable';
import { AnalysisGrid } from './components/panels/AnalysisGrid';
import { DecisionDossierModal } from './components/panels/DecisionDossierModal';
import { PerformancePanel } from './components/panels/PerformancePanel';
import { EdgeMetricsPanel } from './components/panels/EdgeMetricsPanel';
import { MarketDataPanel } from './components/panels/MarketDataPanel';
import { ActivityFeed } from './components/panels/ActivityFeed';
import { SystemPanel } from './components/panels/SystemPanel';
import { RiskPanel } from './components/panels/RiskPanel';
import { AgentChatPanel } from './components/panels/AgentChatPanel';
import { getStoredToken } from './lib/api';
import { cleanDisplayText } from './lib/editorialFormatters';

// Code-split heavy institutional chart & panels (UX-037)
const CandlestickChart = React.lazy(() =>
  import('./components/charts/CandlestickChart').then((m) => ({ default: m.CandlestickChart }))
);

// Code-split heavy institutional panels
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

import { useDashboardStore } from './store/dashboardStore';
import { useWebSocket } from './hooks/useWebSocket';
import { usePolling } from './hooks/usePolling';
import { fmt, assessmentColor } from './lib/formatters';
import './App.css';

const formatMacroNarrative = (raw?: string | null): string => {
  if (!raw) return '';
  // Ensure any ### section headers have double newlines before and a newline after
  let text = raw.replace(/([^\n])\s*(###+\s+)/g, '$1\n\n$2');
  // If headers lack a newline after the title before body text:
  // e.g. "### 1. Macro Regime & Sentiment Global markets operate..."
  text = text.replace(
    /(###+\s+[^\n#]+?)(?=\s+(?:Global|Monetary|Yield|Commodities|Tactical|The|In|Across|[A-Z][a-z]+ markets))/g,
    '$1\n\n'
  );
  return text;
};

const App: React.FC = () => {
  const { activeTab, setActiveTab, setTheme, brief, analyses, selectedSymbol, fetchAll, setAgentSheetOpen } =
    useDashboardStore();
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [cmdPaletteOpen, setCmdPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [manualOrderOpen, setManualOrderOpen] = useState(false);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [pendingOpenManualOrder, setPendingOpenManualOrder] = useState(false);
  const [dossierAnalysis, setDossierAnalysis] = useState<any | null>(null);
  const [showSmcChart, setShowSmcChart] = useState(false);

  // Global keyboard shortcuts (1-5 chapters, Cmd/Ctrl+K palette, T theme, C console, R refresh, ? shortcuts)
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdPaletteOpen((prev) => !prev);
        return;
      }

      const target = e.target as HTMLElement | null;
      if (
        target &&
        (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName) || target.isContentEditable)
      ) {
        return;
      }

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

      if ((!e.metaKey && !e.ctrlKey) && ['1', '2', '3', '4', '5'].includes(e.key)) {
        const wsIndex = parseInt(e.key, 10) - 1;
        const targetWs = WORKSPACES[wsIndex];
        if (targetWs) {
          e.preventDefault();
          setActiveTab(targetWs.defaultTab);
        }
      }
    };

    window.addEventListener('keydown', handleGlobalKeyDown);
    return () => window.removeEventListener('keydown', handleGlobalKeyDown);
  }, [setActiveTab, setTheme, fetchAll]);

  // Listen for 401/403 authentication errors from api.ts
  useEffect(() => {
    const handleAuthError = () => {
      if (!getStoredToken()) {
        setAuthModalOpen(true);
      }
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
      <ManualOrderDrawer isOpen={manualOrderOpen} onClose={() => setManualOrderOpen(false)} />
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

      {/* L0 Whisper Horizon Safety Bar */}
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

      {/* Swiss Editorial Chapter Header & Sub-Navigation */}
      <BreadcrumbBar />

      {/* Open Architectural Canvas */}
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
          {/* CHAPTER I. CAPITAL — OVERVIEW DESK */}
          {activeTab === 'overview' && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '36px' }}>
              {/* Sculptural Hero Equity Monument, Interactive Scrubbing Curve & Telemetry Ribbon */}
              <CockpitBar
                showSmcChart={showSmcChart}
                onToggleSmcChart={() => setShowSmcChart((prev) => !prev)}
              />

              {/* Optional Live Multi-Asset SMC Candlestick Chart Drawer */}
              {showSmcChart && (
                <section
                  className="editorial-section swiss-crosshair"
                  style={{ borderTop: '1px solid var(--color-rule)', paddingTop: '20px' }}
                >
                  <div
                    style={{
                      display: 'flex',
                      justifyContent: 'space-between',
                      alignItems: 'center',
                      marginBottom: '14px',
                    }}
                  >
                    <span className="section-kicker">
                      MULTI-ASSET SMC STRUCTURE &amp; TIMESFM FORECAST CONE · {selectedSymbol || 'EURUSD'}
                    </span>
                  </div>
                  <Suspense fallback={<Skeleton height="440px" />}>
                    <CandlestickChart
                      key={selectedSymbol || 'EURUSD'}
                      initialSymbol={selectedSymbol || 'EURUSD'}
                      initialTimeframe="H4"
                      height={440}
                    />
                  </Suspense>
                </section>
              )}

              {/* Asymmetric 7:5 Split: Left Position Ledger (7 cols) + Right Editorial Investment Dispatch (5 cols) */}
              <div className="overview-grid">
                <div>
                  <PositionsTable />
                </div>

                <aside
                  className="overview-aside"
                  style={{
                    borderLeft: '1px solid var(--color-rule)',
                    paddingLeft: '28px',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: '28px',
                  }}
                >
                  {/* Editorial Investment Dispatch Pull-Quote */}
                  <section
                    className="editorial-section swiss-crosshair"
                    style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', gap: '14px' }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        marginBottom: '2px',
                      }}
                    >
                      <span className="section-kicker">LATEST INVESTMENT DISPATCH</span>
                      {latestDispatch && (() => {
                        const d = (latestDispatch.decision || 'wait').toLowerCase();
                        const variant = (d === 'buy' || d === 'sell' || d === 'wait' || d === 'avoid') ? d : 'wait';
                        return (
                          <Badge variant={variant}>
                            {(latestDispatch.decision || 'WAIT').toUpperCase()}
                          </Badge>
                        );
                      })()}
                    </div>

                    {latestDispatch ? (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                        <h2
                          style={{
                            margin: 0,
                            fontFamily: 'var(--font-editorial)',
                            fontSize: '24px',
                            fontWeight: 500,
                            color: 'var(--color-ink)',
                            lineHeight: 1.25,
                          }}
                        >
                          {latestDispatch.symbol} —{' '}
                          {latestDispatch.decision?.toUpperCase() === 'BUY'
                            ? 'Institutional Accumulation & Bullish Confluence'
                            : latestDispatch.decision?.toUpperCase() === 'SELL'
                            ? 'Distribution Supply Zone & Downside Asymmetry'
                            : 'Equilibrium Consolidation & Patience Protocol'}
                        </h2>

                        <blockquote
                          style={{
                            margin: 0,
                            padding: '14px 18px',
                            background: 'var(--color-surface-well)',
                            borderLeft: '3px solid var(--color-ink)',
                            borderRadius: '0 var(--radius-xs) var(--radius-xs) 0',
                            fontFamily: 'var(--font-editorial)',
                            fontStyle: 'italic',
                            fontSize: '17px',
                            color: 'var(--color-ink-secondary)',
                            lineHeight: 1.5,
                          }}
                        >
                          “{latestDispatch.rationale || 'Awaiting next multi-agent dialectic synthesis.'}”
                        </blockquote>

                        <div
                          style={{
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'space-between',
                            paddingTop: '12px',
                            borderTop: '1px solid var(--color-rule)',
                            fontFamily: 'var(--font-mono)',
                            fontSize: 'var(--text-xs)',
                            color: 'var(--color-ink-muted)',
                          }}
                        >
                          <span>
                            CONFIDENCE:{' '}
                            <strong style={{ color: 'var(--color-ink)' }}>
                              {latestDispatch.confidence != null
                                ? `${(latestDispatch.confidence <= 1
                                    ? latestDispatch.confidence * 100
                                    : latestDispatch.confidence
                                  ).toFixed(0)}%`
                                : '—'}
                            </strong>
                          </span>
                          <button
                            type="button"
                            onClick={() => setDossierAnalysis(latestDispatch)}
                            className="editorial-btn"
                            style={{ padding: '4px 10px' }}
                          >
                            OPEN DOSSIER →
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div
                        style={{
                          padding: '24px 0',
                          color: 'var(--color-ink-muted)',
                          fontFamily: 'var(--font-mono)',
                          fontSize: 'var(--text-xs)',
                        }}
                      >
                        — No intelligence dispatch archived yet —
                      </div>
                    )}
                  </section>

                  {/* Macro Regime Summary */}
                  <section
                    className="editorial-section swiss-crosshair"
                    style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', gap: '14px' }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                      }}
                    >
                      <span className="section-kicker">MACRO REGIME &amp; DAILY BRIEF</span>
                      <button
                        type="button"
                        onClick={() => setActiveTab('brief')}
                        className="editorial-btn"
                        style={{ padding: '4px 10px' }}
                      >
                        FULL BRIEF →
                      </button>
                    </div>

                    {brief?.structured && (
                      brief.structured.risk_sentiment ||
                      brief.structured.yield_curve_regime ||
                      brief.structured.systemic_liquidity_trend ||
                      brief.structured.key_data_points_used?.vix_close != null
                    ) && (
                      <div
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: '6px',
                          flexWrap: 'wrap',
                        }}
                      >
                        {brief.structured.risk_sentiment && (
                          <span
                            style={{
                              padding: '2px 7px',
                              fontSize: '10px',
                              fontFamily: 'var(--font-mono)',
                              fontWeight: 600,
                              background:
                                brief.structured.risk_sentiment === 'risk-off'
                                  ? 'var(--color-loss-soft)'
                                  : brief.structured.risk_sentiment === 'risk-on'
                                  ? 'var(--color-gain-soft)'
                                  : 'var(--color-surface-well)',
                              border: `1px solid ${
                                brief.structured.risk_sentiment === 'risk-off'
                                  ? 'var(--color-loss)'
                                  : brief.structured.risk_sentiment === 'risk-on'
                                  ? 'var(--color-gain)'
                                  : 'var(--color-rule)'
                              }`,
                              borderRadius: '2px',
                              color:
                                brief.structured.risk_sentiment === 'risk-off'
                                  ? 'var(--color-loss)'
                                  : brief.structured.risk_sentiment === 'risk-on'
                                  ? 'var(--color-gain)'
                                  : 'var(--color-ink)',
                              letterSpacing: '0.04em',
                            }}
                          >
                            SENTIMENT: {brief.structured.risk_sentiment.toUpperCase()}
                          </span>
                        )}
                        {brief.structured.yield_curve_regime && (
                          <span
                            style={{
                              padding: '2px 7px',
                              fontSize: '10px',
                              fontFamily: 'var(--font-mono)',
                              fontWeight: 600,
                              background: 'var(--color-surface-well)',
                              border: '1px solid var(--color-rule)',
                              borderRadius: '2px',
                              color: 'var(--color-ink)',
                              letterSpacing: '0.04em',
                            }}
                          >
                            CURVE: {brief.structured.yield_curve_regime.toUpperCase().replace(/_/g, ' ')}
                          </span>
                        )}
                        {brief.structured.systemic_liquidity_trend && (
                          <span
                            style={{
                              padding: '2px 7px',
                              fontSize: '10px',
                              fontFamily: 'var(--font-mono)',
                              fontWeight: 600,
                              background: 'var(--color-surface-well)',
                              border: '1px solid var(--color-rule)',
                              borderRadius: '2px',
                              color: 'var(--color-ink)',
                              letterSpacing: '0.04em',
                            }}
                          >
                            LIQUIDITY: {brief.structured.systemic_liquidity_trend.toUpperCase()}
                          </span>
                        )}
                        {brief.structured.key_data_points_used?.vix_close != null && (
                          <span
                            style={{
                              padding: '2px 7px',
                              fontSize: '10px',
                              fontFamily: 'var(--font-mono)',
                              fontWeight: 600,
                              background: 'var(--color-surface-well)',
                              border: '1px solid var(--color-rule)',
                              borderRadius: '2px',
                              color: 'var(--color-ink-muted)',
                              letterSpacing: '0.04em',
                            }}
                          >
                            VIX REF: {String(brief.structured.key_data_points_used.vix_close)}
                          </span>
                        )}
                      </div>
                    )}

                    <div
                      style={{
                        maxHeight: '320px',
                        overflowY: 'auto',
                        paddingRight: '6px',
                      }}
                    >
                      <ReactMarkdown
                        remarkPlugins={[remarkGfm]}
                        components={{
                          h1: ({ children }) => (
                            <h4
                              style={{
                                fontFamily: 'var(--font-mono)',
                                fontSize: '11px',
                                fontWeight: 700,
                                textTransform: 'uppercase',
                                letterSpacing: '0.06em',
                                color: 'var(--color-ink)',
                                borderBottom: '1px solid var(--color-rule)',
                                paddingBottom: '3px',
                                margin: '14px 0 6px 0',
                              }}
                            >
                              {children}
                            </h4>
                          ),
                          h2: ({ children }) => (
                            <h4
                              style={{
                                fontFamily: 'var(--font-mono)',
                                fontSize: '11px',
                                fontWeight: 700,
                                textTransform: 'uppercase',
                                letterSpacing: '0.06em',
                                color: 'var(--color-ink)',
                                borderBottom: '1px solid var(--color-rule)',
                                paddingBottom: '3px',
                                margin: '14px 0 6px 0',
                              }}
                            >
                              {children}
                            </h4>
                          ),
                          h3: ({ children }) => (
                            <h4
                              style={{
                                fontFamily: 'var(--font-mono)',
                                fontSize: '11px',
                                fontWeight: 700,
                                textTransform: 'uppercase',
                                letterSpacing: '0.06em',
                                color: 'var(--color-ink)',
                                borderBottom: '1px solid var(--color-rule)',
                                paddingBottom: '3px',
                                margin: '14px 0 6px 0',
                              }}
                            >
                              {children}
                            </h4>
                          ),
                          h4: ({ children }) => (
                            <h5
                              style={{
                                fontFamily: 'var(--font-mono)',
                                fontSize: '10px',
                                fontWeight: 700,
                                textTransform: 'uppercase',
                                letterSpacing: '0.05em',
                                color: 'var(--color-ink-secondary)',
                                margin: '10px 0 4px 0',
                              }}
                            >
                              {children}
                            </h5>
                          ),
                          p: ({ children }) => (
                            <p
                              style={{
                                margin: '0 0 10px 0',
                                fontSize: 'var(--text-body-sm)',
                                lineHeight: 1.65,
                                color: 'var(--color-ink-secondary)',
                              }}
                            >
                              {children}
                            </p>
                          ),
                          strong: ({ children }) => (
                            <strong style={{ color: 'var(--color-ink)', fontWeight: 600 }}>
                              {children}
                            </strong>
                          ),
                          em: ({ children }) => (
                            <em style={{ color: 'var(--color-ink)', fontStyle: 'italic' }}>
                              {children}
                            </em>
                          ),
                          ul: ({ children }) => (
                            <ul style={{ margin: '6px 0 10px 0', paddingLeft: '20px', color: 'var(--color-ink-secondary)' }}>
                              {children}
                            </ul>
                          ),
                          ol: ({ children }) => (
                            <ol style={{ margin: '6px 0 10px 0', paddingLeft: '20px', color: 'var(--color-ink-secondary)' }}>
                              {children}
                            </ol>
                          ),
                          li: ({ children }) => (
                            <li style={{ margin: '3px 0', lineHeight: 1.55, fontSize: 'var(--text-body-sm)' }}>
                              {children}
                            </li>
                          ),
                          blockquote: ({ children }) => (
                            <blockquote
                              style={{
                                margin: '8px 0',
                                padding: '8px 12px',
                                borderLeft: '2px solid var(--color-ink)',
                                background: 'var(--color-surface-well)',
                                fontStyle: 'italic',
                                color: 'var(--color-ink-secondary)',
                              }}
                            >
                              {children}
                            </blockquote>
                          ),
                        }}
                      >
                        {formatMacroNarrative(
                          brief?.structured?.macro_narrative ||
                            brief?.content_markdown ||
                            'Macroeconomic regime monitor active. Click Full Brief to inspect cross-asset yields, FedWatch probabilities, and central bank calendar.'
                        )}
                      </ReactMarkdown>
                    </div>
                  </section>
                </aside>
              </div>
            </div>
          )}

          {/* CHAPTER I SUB-VIEWS */}
          {activeTab === 'positions' && <PositionsTable />}
          {activeTab === 'signals' && <SignalsTriggersPanel />}
          {activeTab === 'market' && <MarketDataPanel />}

          {/* CHAPTER II. JOURNAL — DIALECTICS, DISPATCHES, BRIEF, DAG, MEMORY, SKILLS */}
          {activeTab === 'debates' && <DebateOutcomesPanel />}
          {activeTab === 'analysis' && <AnalysisGrid />}
          {activeTab === 'graph' && <GraphVisualizerPanel />}
          {activeTab === 'memory' && <MemoryBrowserPanel />}
          {activeTab === 'skills' && <SkillManagerPanel />}

          {activeTab === 'brief' && (
            <Card title="MACROECONOMIC INTELLIGENCE BRIEF">
              {brief ? (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                    <h2 className="editorial-headline" style={{ margin: 0 }}>
                      Daily Quantitative Macro Synthesis
                    </h2>
                    <span className="tabular-nums" style={{ fontSize: 'var(--text-xs)', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                      {fmt.utc(brief.generated_at)}
                    </span>
                  </div>

                  {(brief.structured?.macro_narrative || brief.content_markdown) && (
                    <div
                      style={{
                        padding: '18px 22px',
                        background: 'var(--color-paper-raised)',
                        border: '1px solid var(--color-rule)',
                        borderRadius: 'var(--radius-sm)',
                        fontFamily: 'var(--font-sans)',
                        fontSize: '14px',
                        lineHeight: 1.65,
                        color: 'var(--color-ink)',
                      }}
                    >
                      <div className="editorial-markdown">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>
                          {cleanDisplayText(brief.structured?.macro_narrative || brief.content_markdown || '')}
                        </ReactMarkdown>
                      </div>
                    </div>
                  )}

                  {brief.structured?.currency_bias && (
                    <div>
                      <div className="section-kicker" style={{ marginBottom: '12px' }}>
                        CURRENCY BIAS MATRIX
                      </div>
                      <div
                        style={{
                          display: 'grid',
                          gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))',
                          gap: '12px',
                        }}
                      >
                        {Object.entries(brief.structured.currency_bias).map(([pair, bias]) => {
                          const assessment = String(bias);
                          return (
                            <div
                              key={pair}
                              style={{
                                border: '1px solid var(--color-rule)',
                                padding: '14px',
                                background: 'var(--color-canvas)',
                              }}
                            >
                              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                                <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: 'var(--text-body-md)' }}>
                                  {pair}
                                </span>
                                <span
                                  style={{
                                    fontFamily: 'var(--font-mono)',
                                    fontSize: 'var(--text-xs)',
                                    fontWeight: 600,
                                    color: assessmentColor(assessment),
                                    textTransform: 'uppercase',
                                  }}
                                >
                                  {cleanDisplayText(assessment).toUpperCase()}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </div>
              ) : (
                <div style={{ textAlign: 'center', color: 'var(--color-ink-muted)', padding: '48px', fontFamily: 'var(--font-mono)' }}>
                  No daily brief generated yet.
                </div>
              )}
            </Card>
          )}

          {/* CHAPTER III. RISK — MECHANICAL FORTRESS, GRADUATION, EDGE */}
          {activeTab === 'risk' && <RiskPanel />}
          {activeTab === 'performance' && <PerformancePanel />}
          {activeTab === 'edge' && <EdgeMetricsPanel />}

          {/* CHAPTER IV. LAB — BACKTEST, BENCHMARK, TOKENS */}
          {activeTab === 'backtest' && <BacktestPanel />}
          {activeTab === 'benchmark' && <BenchmarkPanel />}
          {activeTab === 'tokens' && <TokenAuditPanel />}

          {/* CHAPTER V. ATELIER — CONFIG, OBSERVABILITY, PLUGINS, SYSTEM, TERMINAL, SESSIONS, CHAT */}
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
                <button
                  type="button"
                  onClick={() => setAgentSheetOpen(true)}
                  className="editorial-btn"
                >
                  OPEN IN FLOATING DOCK SHEET
                </button>
              </div>
              <AgentChatPanel />
            </div>
          )}
        </Suspense>
        </ErrorBoundary>
      </main>

      {/* Unified Bottom Floating Command Dock + Persistent Expandable Agent Sheet */}
      <GlobalStatusBar onOpenCommandPalette={() => setCmdPaletteOpen(true)} />
    </div>
  );
};

export default App;
