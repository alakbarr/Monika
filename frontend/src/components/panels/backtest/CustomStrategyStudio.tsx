import React, { useMemo, useState } from 'react';
import { Trash2 } from 'lucide-react';
import { api } from '../../../lib/api';
import type { CustomStrategyItem, IndicatorCatalogItem } from '../../../types/openapi';

export interface VisualRuleCondition {
  id: string;
  left: { indicator: string; params: Record<string, number> };
  op: '<' | '<=' | '>' | '>=' | '==' | 'crosses_above' | 'crosses_below';
  right: { type: 'constant'; value: number } | { type: 'indicator'; indicator: string; params: Record<string, number> };
}

export interface VisualRulesDraft {
  entry_logic: 'ALL' | 'ANY';
  long_rules: VisualRuleCondition[];
  short_rules: VisualRuleCondition[];
  risk: {
    sl_mode: 'atr' | 'pct';
    sl_atr_mult: number;
    tp_atr_mult: number;
    sl_pct: number;
    tp_pct: number;
    risk_per_trade_pct: number;
    max_holding_bars: number;
  };
}

const DEFAULT_PYTHON_TEMPLATE = `def evaluate(bars, indicators):
    rsi_seq = indicators.get("rsi_14")
    ema21 = indicators.get("ema_21")
    ema50 = indicators.get("ema_50")
    if not rsi_seq or not ema21 or not ema50:
        return None
    r, e21, e50 = rsi_seq[-1], ema21[-1], ema50[-1]
    if r is None or e21 is None or e50 is None:
        return None
    close_px = bars[-1]["close"]
    if e21 > e50 and r < 45:
        return {"direction": "buy", "confidence": 0.78, "rationale": "EMA trend + RSI pullback"}
    if e21 < e50 and r > 55:
        return {"direction": "sell", "confidence": 0.78, "rationale": "EMA downtrend + RSI rally"}
    return None
`;

const DEFAULT_VISUAL_RULES: VisualRulesDraft = {
  entry_logic: 'ALL',
  long_rules: [
    {
      id: 'long-1',
      left: { indicator: 'rsi', params: { period: 14 } },
      op: '<',
      right: { type: 'constant', value: 35 },
    },
  ],
  short_rules: [
    {
      id: 'short-1',
      left: { indicator: 'rsi', params: { period: 14 } },
      op: '>',
      right: { type: 'constant', value: 65 },
    },
  ],
  risk: {
    sl_mode: 'atr',
    sl_atr_mult: 1.5,
    tp_atr_mult: 3.0,
    sl_pct: 1.0,
    tp_pct: 2.0,
    risk_per_trade_pct: 1.0,
    max_holding_bars: 48,
  },
};

const BASE_SYMBOLS = ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'US100', 'BTCUSD'];
const TIMEFRAMES = ['M15', 'H1', 'H4', 'D1'];
const OPERATORS: VisualRuleCondition['op'][] = ['<', '<=', '>', '>=', '==', 'crosses_above', 'crosses_below'];

interface CustomStrategyStudioProps {
  indicators: IndicatorCatalogItem[];
  strategies: CustomStrategyItem[];
  onRefreshStrategies: () => Promise<void>;
  onCustomBacktestQueued: (strategyName: string) => void;
}

export const CustomStrategyStudio: React.FC<CustomStrategyStudioProps> = ({
  indicators,
  strategies,
  onRefreshStrategies,
  onCustomBacktestQueued,
}) => {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [name, setName] = useState('Momentum RSI + EMA Lab');
  const [description, setDescription] = useState('');
  const [mode, setMode] = useState<'visual' | 'python'>('visual');
  const [symbol, setSymbol] = useState('XAUUSD');
  const [timeframe, setTimeframe] = useState('H1');
  const [visualRules, setVisualRules] = useState<VisualRulesDraft>(DEFAULT_VISUAL_RULES);
  const [pythonCode, setPythonCode] = useState(DEFAULT_PYTHON_TEMPLATE);
  const [aiPrompt, setAiPrompt] = useState('');
  const [aiLoading, setAiLoading] = useState(false);
  const [backtestDays, setBacktestDays] = useState(90);
  const [initialEquity, setInitialEquity] = useState(10000);
  const [busy, setBusy] = useState(false);
  const [statusBanner, setStatusBanner] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const symbolOptions = useMemo(
    () => (BASE_SYMBOLS.includes(symbol) ? BASE_SYMBOLS : [...BASE_SYMBOLS, symbol]),
    [symbol]
  );

  const indicatorOptions = useMemo(
    () =>
      indicators.length > 0
        ? indicators
        : [
            { id: 'close', label: 'Close Price', category: 'Price & Volume', default_key: 'close', params: {} },
            { id: 'ema', label: 'EMA', category: 'Trend', default_key: 'ema_21', params: { period: { default: 21 } } },
            { id: 'rsi', label: 'RSI', category: 'Momentum', default_key: 'rsi_14', params: { period: { default: 14 } } },
            { id: 'smc_bullish_bos', label: 'SMC Bullish BOS', category: 'SMC', default_key: 'smc_bullish_bos', params: {} },
          ],
    [indicators]
  );

  const loadStrategyIntoEditor = (s: CustomStrategyItem) => {
    setSelectedId(s.id);
    setName(s.name);
    setDescription(s.description || '');
    setMode(s.mode === 'python' ? 'python' : 'visual');
    setSymbol(s.symbol || 'XAUUSD');
    setTimeframe(s.timeframe || 'H1');
    if (s.visual_rules) {
      setVisualRules(s.visual_rules as unknown as VisualRulesDraft);
    }
    if (s.python_code) {
      setPythonCode(s.python_code);
    } else if (s.compiled_code) {
      setPythonCode(s.compiled_code);
    }
    setStatusBanner(null);
  };

  const resetNewStrategy = (nextMode: 'visual' | 'python') => {
    setSelectedId(null);
    setName(nextMode === 'visual' ? 'New Visual Strategy' : 'New Python Strategy');
    setDescription('');
    setMode(nextMode);
    setVisualRules(DEFAULT_VISUAL_RULES);
    setPythonCode(DEFAULT_PYTHON_TEMPLATE);
    setStatusBanner(null);
  };

  const addRule = (side: 'long_rules' | 'short_rules') => {
    const newRule: VisualRuleCondition = {
      id: `${side}-${Date.now()}`,
      left: { indicator: 'close', params: {} },
      op: '>',
      right: { type: 'indicator', indicator: 'ema', params: { period: 21 } },
    };
    setVisualRules((prev) => ({ ...prev, [side]: [...prev[side], newRule] }));
  };

  const removeRule = (side: 'long_rules' | 'short_rules', id: string) => {
    setVisualRules((prev) => ({ ...prev, [side]: prev[side].filter((r) => r.id !== id) }));
  };

  const updateRule = (side: 'long_rules' | 'short_rules', id: string, updater: (r: VisualRuleCondition) => VisualRuleCondition) => {
    setVisualRules((prev) => ({
      ...prev,
      [side]: prev[side].map((r) => (r.id === id ? updater(r) : r)),
    }));
  };

  const handleValidate = async () => {
    setBusy(true);
    try {
      const res = await api.validateCustomStrategy({
        mode,
        strategy_id: selectedId,
        visual_rules: mode === 'visual' ? (visualRules as unknown as Record<string, unknown>) : null,
        python_code: mode === 'python' ? pythonCode : null,
      });
      if (res.valid) {
        if (res.compiled_code && mode === 'visual') {
          setPythonCode(res.compiled_code);
        }
        setStatusBanner({ kind: 'ok', text: 'Strategy validated — AST sandbox security & causal checks passed.' });
      } else {
        setStatusBanner({ kind: 'err', text: res.error || 'Strategy validation failed.' });
      }
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Validation request failed.' });
    } finally {
      setBusy(false);
    }
  };

  const handleExportToPython = async () => {
    setBusy(true);
    try {
      const res = await api.validateCustomStrategy({
        mode: 'visual',
        visual_rules: visualRules as unknown as Record<string, unknown>,
      });
      if (!res.valid || !res.compiled_code) {
        setStatusBanner({ kind: 'err', text: res.error || 'Could not compile visual rules to Python.' });
        return;
      }
      setPythonCode(res.compiled_code);
      setMode('python');
      setStatusBanner({ kind: 'ok', text: 'Visual rules exported cleanly to causal Python strategy code.' });
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Export failed.' });
    } finally {
      setBusy(false);
    }
  };

  const handleAiDraft = async () => {
    if (aiPrompt.trim().length < 5) {
      setStatusBanner({ kind: 'err', text: 'Enter at least 5 characters describing the strategy idea.' });
      return;
    }
    setAiLoading(true);
    try {
      const draft = await api.aiDraftStrategy({
        prompt: aiPrompt.trim(),
        symbol,
        timeframe,
        mode,
      });
      setName(draft.name);
      setDescription(draft.description);
      if (draft.visual_rules) {
        setVisualRules(draft.visual_rules as unknown as VisualRulesDraft);
      }
      setPythonCode(draft.python_code);
      setStatusBanner({
        kind: draft.valid ? 'ok' : 'err',
        text: draft.valid
          ? `AI Draft generated (${draft.model_used}) and verified by AST sandbox.`
          : draft.validation_error || 'Draft requires manual review.',
      });
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'AI draft failed.' });
    } finally {
      setAiLoading(false);
    }
  };

  const saveCurrentStrategy = async (): Promise<CustomStrategyItem> => {
    const payload = {
      name: name.trim() || 'Untitled Strategy',
      description: description.trim() || null,
      mode,
      symbol,
      timeframe,
      visual_rules: visualRules as unknown as Record<string, unknown>,
      python_code: mode === 'python' ? pythonCode : null,
    };
    const res = selectedId
      ? await api.updateCustomStrategy(selectedId, payload)
      : await api.createCustomStrategy(payload);
    setSelectedId(res.strategy.id);
    await onRefreshStrategies();
    return res.strategy;
  };

  const handleSave = async () => {
    setBusy(true);
    try {
      const saved = await saveCurrentStrategy();
      setStatusBanner({
        kind: saved.last_validation_status === 'valid' ? 'ok' : 'err',
        text:
          saved.last_validation_status === 'valid'
            ? `Saved "${saved.name}" (${saved.symbol} ${saved.timeframe}).`
            : saved.last_validation_error || 'Saved with validation warnings.',
      });
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Save failed.' });
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (id: string) => {
    setBusy(true);
    try {
      await api.deleteCustomStrategy(id);
      if (selectedId === id) {
        resetNewStrategy(mode);
      }
      await onRefreshStrategies();
      setStatusBanner({ kind: 'ok', text: `Deleted strategy ${id}.` });
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Delete failed.' });
    } finally {
      setBusy(false);
    }
  };

  const handleRunCustomBacktest = async () => {
    setBusy(true);
    try {
      const saved = await saveCurrentStrategy();
      const res = await api.triggerBacktest({
        days: backtestDays,
        mode: 'custom',
        initial_equity: initialEquity,
        step_hours: 1,
        custom_strategy_id: saved.id,
        symbol,
        timeframe,
      });
      setStatusBanner({ kind: 'ok', text: res.message || `Custom backtest queued for ${saved.name}.` });
      onCustomBacktestQueued(saved.name);
    } catch (err) {
      setStatusBanner({ kind: 'err', text: err instanceof Error ? err.message : 'Failed to queue custom backtest.' });
    } finally {
      setBusy(false);
    }
  };

  const renderRuleList = (side: 'long_rules' | 'short_rules', label: string) => (
    <div style={{ border: '1px solid var(--color-rule-soft)', borderRadius: '10px', padding: '12px', background: 'var(--color-well)' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px', gap: '8px' }}>
        <strong style={{ fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink)' }}>{label}</strong>
        <button type="button" className="ws-btn-subtle" onClick={() => addRule(side)} style={{ whiteSpace: 'nowrap' }}>
          + ADD CONDITION
        </button>
      </div>
      {visualRules[side].length === 0 ? (
        <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No rules configured on this side.</div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          {visualRules[side].map((rule) => {
            const rightIsConst = rule.right.type === 'constant';
            const leftMeta = indicatorOptions.find((i) => i.id === rule.left.indicator);
            const hasPeriod = Boolean(leftMeta?.params && 'period' in leftMeta.params);
            return (
              <div key={rule.id} style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
                <select
                  aria-label={`${label} left indicator`}
                  className="ws-field-control"
                  value={rule.left.indicator}
                  onChange={(e) =>
                    updateRule(side, rule.id, (r) => ({ ...r, left: { indicator: e.target.value, params: {} } }))
                  }
                >
                  {indicatorOptions.map((ind) => (
                    <option key={ind.id} value={ind.id}>
                      {ind.label}
                    </option>
                  ))}
                </select>
                {hasPeriod && (
                  <input
                    type="number"
                    className="ws-field-control tabular-nums"
                    min={2}
                    max={300}
                    aria-label="Left period"
                    value={rule.left.params.period ?? 14}
                    onChange={(e) =>
                      updateRule(side, rule.id, (r) => ({
                        ...r,
                        left: { ...r.left, params: { ...r.left.params, period: Number(e.target.value) || 14 } },
                      }))
                    }
                    style={{ width: '64px' }}
                  />
                )}
                <select
                  aria-label={`${label} operator`}
                  className="ws-field-control"
                  value={rule.op}
                  onChange={(e) =>
                    updateRule(side, rule.id, (r) => ({ ...r, op: e.target.value as VisualRuleCondition['op'] }))
                  }
                >
                  {OPERATORS.map((op) => (
                    <option key={op} value={op}>
                      {op}
                    </option>
                  ))}
                </select>
                <select
                  aria-label={`${label} target type`}
                  className="ws-field-control"
                  value={rightIsConst ? 'constant' : 'indicator'}
                  onChange={(e) =>
                    updateRule(side, rule.id, (r) => ({
                      ...r,
                      right:
                        e.target.value === 'constant'
                          ? { type: 'constant', value: 50 }
                          : { type: 'indicator', indicator: 'ema', params: { period: 21 } },
                    }))
                  }
                >
                  <option value="constant">Constant</option>
                  <option value="indicator">Indicator</option>
                </select>
                {rightIsConst ? (
                  <input
                    type="number"
                    className="ws-field-control tabular-nums"
                    step="any"
                    aria-label={`${label} constant value`}
                    value={(rule.right as { type: 'constant'; value: number }).value}
                    onChange={(e) =>
                      updateRule(side, rule.id, (r) => ({
                        ...r,
                        right: { type: 'constant', value: Number(e.target.value) || 0 },
                      }))
                    }
                    style={{ width: '80px' }}
                  />
                ) : (
                  <select
                    aria-label={`${label} right indicator`}
                    className="ws-field-control"
                    value={(rule.right as { type: 'indicator'; indicator: string }).indicator}
                    onChange={(e) =>
                      updateRule(side, rule.id, (r) => ({
                        ...r,
                        right: { type: 'indicator', indicator: e.target.value, params: {} },
                      }))
                    }
                  >
                    {indicatorOptions.map((ind) => (
                      <option key={ind.id} value={ind.id}>
                        {ind.label}
                      </option>
                    ))}
                  </select>
                )}
                <button
                  type="button"
                  className="ws-icon-btn"
                  aria-label={`Remove rule ${rule.id}`}
                  title="Remove condition"
                  onClick={() => removeRule(side, rule.id)}
                  style={{ color: 'var(--color-loss)' }}
                >
                  <Trash2 size={12} />
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );

  return (
    <div className="ws-lab-studio-grid">
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">CUSTOM STRATEGIES</span>
            <span className="ws-section-sub" style={{ fontFamily: 'var(--font-mono)' }}>{strategies.length} saved</span>
          </div>

          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            <div style={{ display: 'flex', gap: '6px' }}>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => resetNewStrategy('visual')}
                style={{ flex: 1, justifyContent: 'center', whiteSpace: 'nowrap' }}
              >
                + VISUAL
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => resetNewStrategy('python')}
                style={{ flex: 1, justifyContent: 'center', whiteSpace: 'nowrap' }}
              >
                + PYTHON
              </button>
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
              {strategies.length === 0 ? (
                <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', lineHeight: 1.45 }}>
                  No custom strategies saved yet. Draft with AI or build rules on the right.
                </div>
              ) : (
                strategies.map((s) => (
                  <div
                    key={s.id}
                    className={`ws-sidebar-item ${selectedId === s.id ? 'ws-sidebar-item--active' : ''}`}
                    style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: '6px' }}
                  >
                    <button
                      type="button"
                      onClick={() => loadStrategyIntoEditor(s)}
                      style={{ textAlign: 'left', background: 'none', border: 'none', cursor: 'pointer', flex: 1, padding: 0, color: 'var(--color-ink)', minWidth: 0 }}
                    >
                      <div style={{ fontWeight: 600, fontSize: '12.5px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {s.name}
                      </div>
                      <div style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                        {(s.mode || 'visual').toUpperCase()} · {s.symbol} {s.timeframe}
                      </div>
                    </button>
                    <span className={`ws-pill ${s.last_validation_status === 'valid' ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                      {(s.last_validation_status || 'unvalidated').toUpperCase()}
                    </span>
                    <button
                      type="button"
                      className="ws-icon-btn"
                      aria-label={`Delete ${s.name}`}
                      title={`Delete ${s.name}`}
                      onClick={() => handleDelete(s.id)}
                      style={{ color: 'var(--color-loss)', borderColor: 'transparent', background: 'transparent' }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>

        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">AI STRATEGY COPILOT</span>
          </div>
          <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
              Generate causal strategies verified by AST sandbox
            </div>
            <textarea
              aria-label="AI Strategy Prompt"
              className="ws-field-control ws-field-control--full"
              rows={3}
              placeholder="e.g., Build an SMC BOS + RSI < 35 XAUUSD pullback strategy with 1.5x ATR stop..."
              value={aiPrompt}
              onChange={(e) => setAiPrompt(e.target.value)}
            />
            <button type="button" className="ws-btn-subtle" disabled={aiLoading} onClick={handleAiDraft} style={{ justifyContent: 'center' }}>
              {aiLoading ? 'DRAFTING...' : 'GENERATE AI DRAFT'}
            </button>
          </div>
        </div>
      </div>

      <div className="ws-surface">
        <div className="ws-section-head">
          <div>
            <span className="ws-section-title">STRATEGY STUDIO WORKBENCH</span>
            <div className="ws-section-sub">
              {mode === 'visual' ? 'Zero-Lookahead Visual Rule Compiler' : 'Confined Win32/Subprocess Python Evaluator'}
            </div>
          </div>
          <div className="ws-seg-group">
            <button
              type="button"
              className={`ws-seg-btn ${mode === 'visual' ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setMode('visual')}
            >
              VISUAL BUILDER
            </button>
            <button
              type="button"
              className={`ws-seg-btn ${mode === 'python' ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setMode('python')}
            >
              PYTHON CODE
            </button>
          </div>
        </div>

        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          {statusBanner && (
            <div
              style={{
                padding: '9px 12px',
                borderRadius: '8px',
                border: `1px solid ${statusBanner.kind === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                background: statusBanner.kind === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                color: statusBanner.kind === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
                fontSize: '12px',
              }}
            >
              {statusBanner.text}
            </div>
          )}

          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(180px, 2fr) minmax(105px, 1fr) minmax(85px, 1fr)', gap: '8px' }}>
            <input
              aria-label="Strategy Name"
              className="ws-field-control ws-field-control--full"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Strategy Name"
            />
            <select
              aria-label="Strategy Symbol"
              className="ws-field-control ws-field-control--full"
              value={symbol}
              onChange={(e) => setSymbol(e.target.value)}
            >
              {symbolOptions.map((sym) => (
                <option key={sym} value={sym}>
                  {sym}
                </option>
              ))}
            </select>
            <select
              aria-label="Strategy Timeframe"
              className="ws-field-control ws-field-control--full"
              value={timeframe}
              onChange={(e) => setTimeframe(e.target.value)}
            >
              {TIMEFRAMES.map((tf) => (
                <option key={tf} value={tf}>
                  {tf}
                </option>
              ))}
            </select>
          </div>

          {mode === 'visual' ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
              <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'center' }}>
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                  <span>LOGIC:</span>
                  <select
                    aria-label="Entry Logic Combinator"
                    className="ws-field-control"
                    value={visualRules.entry_logic}
                    onChange={(e) =>
                      setVisualRules((prev) => ({ ...prev, entry_logic: e.target.value === 'ANY' ? 'ANY' : 'ALL' }))
                    }
                  >
                    <option value="ALL">ALL CONDITIONS (AND)</option>
                    <option value="ANY">ANY CONDITION (OR)</option>
                  </select>
                </label>

                <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                  <span>SL ATR MULT:</span>
                  <input
                    type="number"
                    className="ws-field-control tabular-nums"
                    step="0.1"
                    aria-label="SL ATR Multiplier"
                    value={visualRules.risk.sl_atr_mult}
                    onChange={(e) =>
                      setVisualRules((prev) => ({
                        ...prev,
                        risk: { ...prev.risk, sl_atr_mult: Number(e.target.value) || 1.5 },
                      }))
                    }
                    style={{ width: '64px' }}
                  />
                </label>

                <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                  <span>TP ATR MULT:</span>
                  <input
                    type="number"
                    className="ws-field-control tabular-nums"
                    step="0.1"
                    aria-label="TP ATR Multiplier"
                    value={visualRules.risk.tp_atr_mult}
                    onChange={(e) =>
                      setVisualRules((prev) => ({
                        ...prev,
                        risk: { ...prev.risk, tp_atr_mult: Number(e.target.value) || 3.0 },
                      }))
                    }
                    style={{ width: '64px' }}
                  />
                </label>

                <button type="button" className="ws-btn-subtle" disabled={busy} onClick={handleExportToPython}>
                  EXPORT TO PYTHON
                </button>
              </div>

              {renderRuleList('long_rules', 'LONG ENTRY CONDITIONS')}
              {renderRuleList('short_rules', 'SHORT ENTRY CONDITIONS')}
            </div>
          ) : (
            <div>
              <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
                Contract: <code>def evaluate(bars, indicators):</code> — strictly synchronous causal prefix slice, read-only NumPy, AST-enforced zero frame/IO escapes.
              </div>
              <textarea
                aria-label="Python Strategy Code"
                className="ws-field-control ws-field-control--full"
                rows={13}
                value={pythonCode}
                onChange={(e) => setPythonCode(e.target.value)}
                style={{ fontFamily: 'var(--font-mono)', fontSize: '12px' }}
              />
            </div>
          )}

          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: '10px',
              paddingTop: '12px',
              borderTop: '1px solid var(--color-rule-soft)',
            }}
          >
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              <button type="button" className="ws-btn-subtle" disabled={busy} onClick={handleValidate}>
                VALIDATE SANDBOX AST
              </button>
              <button type="button" className="ws-btn-subtle" disabled={busy} onClick={handleSave}>
                SAVE STRATEGY
              </button>
            </div>

            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                <span>Days</span>
                <input
                  type="number"
                  className="ws-field-control tabular-nums"
                  aria-label="Custom Backtest Days"
                  min={5}
                  max={365}
                  value={backtestDays}
                  onChange={(e) => setBacktestDays(Number(e.target.value) || 90)}
                  style={{ width: '68px' }}
                />
              </label>

              <label style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                <span>Equity ($)</span>
                <input
                  type="number"
                  className="ws-field-control tabular-nums"
                  aria-label="Custom Backtest Initial Equity"
                  min={100}
                  step={100}
                  value={initialEquity}
                  onChange={(e) => setInitialEquity(Number(e.target.value) || 10000)}
                  style={{ width: '88px' }}
                />
              </label>

              <button type="button" className="ws-btn-primary" disabled={busy} onClick={handleRunCustomBacktest}>
                {busy ? 'QUEUING...' : 'RUN CUSTOM BACKTEST'}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
