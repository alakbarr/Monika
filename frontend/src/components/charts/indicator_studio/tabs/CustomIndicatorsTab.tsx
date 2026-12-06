import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../../../lib/api';
import type { CustomIndicatorItem, CustomIndicatorValidateResponse } from '../../../../types/openapi';
import type { ChartWorkspaceConfig, CustomChartIndicatorEntry } from '../../../../types/ui';

interface CustomIndicatorsTabProps {
  activeConfig: ChartWorkspaceConfig;
  commitConfig: (mutator: (prev: ChartWorkspaceConfig) => ChartWorkspaceConfig) => void;
  symbol: string;
}

const DEFAULT_STARTER_CODE = `def compute(df):
    return df["close"].rolling(14).mean()
`;

const inputStyle: React.CSSProperties = {
  width: '100%',
  padding: '6px 9px',
  fontSize: '12px',
  fontFamily: 'var(--font-sans)',
  background: 'var(--color-canvas)',
  border: '1px solid var(--color-rule-soft)',
  borderRadius: '7px',
  color: 'var(--color-ink)',
};

const statusBadgeColor = (status: string, stopFlag: boolean): string => {
  if (status === 'rejected') return 'var(--color-loss)';
  if (stopFlag || status === 'feasibility_stop') return 'var(--color-warn)';
  if (status === 'validated') return 'var(--color-gain)';
  return 'var(--color-ink-muted)';
};

export const CustomIndicatorsTab: React.FC<CustomIndicatorsTabProps> = ({
  activeConfig,
  commitConfig,
  symbol,
}) => {
  const [items, setItems] = useState<CustomIndicatorItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showBuilder, setShowBuilder] = useState(false);
  const [name, setName] = useState('');
  const [renderMode, setRenderMode] = useState<'overlay' | 'oscillator' | 'probability_band'>('oscillator');
  const [targetAccuracy, setTargetAccuracy] = useState(0.8);
  const [pythonCode, setPythonCode] = useState(DEFAULT_STARTER_CODE);
  const [validating, setValidating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [validationResult, setValidationResult] = useState<CustomIndicatorValidateResponse | null>(null);
  const [mql5Preview, setMql5Preview] = useState<{ filename: string; code: string } | null>(null);

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.customIndicators();
      setItems(Array.isArray(res.indicators) ? res.indicators : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load custom indicators');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const currentEntries = activeConfig.custom_indicators || [];

  const toggleCustomEntry = (ind: CustomIndicatorItem, enabled: boolean) => {
    commitConfig((prev) => {
      const list: CustomChartIndicatorEntry[] = Array.isArray(prev.custom_indicators)
        ? [...prev.custom_indicators]
        : [];
      const existingIdx = list.findIndex((e) => e.id === ind.id || e.slug === ind.slug);
      const mode: CustomChartIndicatorEntry['render_mode'] =
        ind.render_mode === 'overlay' || ind.render_mode === 'probability_band'
          ? ind.render_mode
          : 'oscillator';
      const nextItem: CustomChartIndicatorEntry = {
        id: ind.id,
        slug: ind.slug,
        name: ind.name,
        render_mode: mode,
        enabled,
      };
      if (existingIdx >= 0) {
        list[existingIdx] = nextItem;
      } else {
        list.push(nextItem);
      }
      prev.custom_indicators = list;
      return prev;
    });
  };

  const handleValidate = async () => {
    setValidating(true);
    setError(null);
    try {
      const report = await api.validateCustomIndicator({
        python_code: pythonCode,
        render_mode: renderMode,
        symbol,
        timeframe: activeConfig.timeframe || 'H1',
        horizon_bars: 5,
        target_accuracy: targetAccuracy,
        min_signals: 20,
      });
      setValidationResult(report);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Validation failed');
    } finally {
      setValidating(false);
    }
  };

  const handleSave = async () => {
    if (!name.trim()) {
      setError('Indicator name is required.');
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const res = await api.createCustomIndicator({
        name: name.trim(),
        render_mode: renderMode,
        python_code: pythonCode,
        symbol,
        timeframe: activeConfig.timeframe || 'H1',
        target_accuracy: targetAccuracy,
        is_active: true,
      });
      setShowBuilder(false);
      setName('');
      await loadList();
      if (res.indicator && res.indicator.validation_status !== 'rejected') {
        toggleCustomEntry(res.indicator, true);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save custom indicator');
    } finally {
      setSaving(false);
    }
  };

  const handleExportMql5 = async (indicatorId: string) => {
    setError(null);
    try {
      const res = await api.exportCustomIndicatorMql5(indicatorId);
      setMql5Preview({ filename: res.filename, code: res.mql5_code });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'MQL5 export failed');
    }
  };

  const handleDelete = async (ind: CustomIndicatorItem) => {
    setError(null);
    try {
      await api.deleteCustomIndicator(ind.id);
      commitConfig((prev) => {
        if (Array.isArray(prev.custom_indicators)) {
          prev.custom_indicators = prev.custom_indicators.filter((e) => e.id !== ind.id);
        }
        return prev;
      });
      await loadList();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Delete failed');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
        <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>
          Quantitative Fortress (AST + Dual Invariance + Wilson CI + Feasibility Stop)
        </span>
        <div style={{ display: 'flex', gap: '6px' }}>
          <button
            type="button"
            className="ws-chip"
            onClick={() => void loadList()}
            disabled={loading}
          >
            {loading ? 'Loading...' : 'Refresh'}
          </button>
          <button
            type="button"
            className={`ws-chip ${showBuilder ? 'ws-chip--active' : ''}`}
            onClick={() => setShowBuilder((v) => !v)}
          >
            {showBuilder ? 'Close Builder' : '+ New Custom Indicator'}
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
          style={{
            padding: '8px 10px',
            borderRadius: '8px',
            border: '1px solid var(--color-loss)',
            color: 'var(--color-loss)',
            fontSize: '12px',
          }}
        >
          {error}
        </div>
      )}

      {showBuilder && (
        <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr 1fr', gap: '8px' }}>
            <input
              type="text"
              placeholder="Indicator Name (e.g. Regime Probability)"
              aria-label="Custom Indicator Name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              style={inputStyle}
            />
            <select
              aria-label="Custom Render Mode"
              value={renderMode}
              onChange={(e) =>
                setRenderMode(e.target.value as 'overlay' | 'oscillator' | 'probability_band')
              }
              style={inputStyle}
            >
              <option value="oscillator">Oscillator Pane</option>
              <option value="probability_band">Probability Band [0, 1]</option>
              <option value="overlay">Price Overlay</option>
            </select>
            <input
              type="number"
              aria-label="Target Accuracy Threshold"
              step="0.05"
              min="0.55"
              max="0.95"
              value={targetAccuracy}
              onChange={(e) => setTargetAccuracy(Number(e.target.value) || 0.8)}
              style={inputStyle}
            />
          </div>

          <textarea
            aria-label="Custom Indicator Python Code"
            rows={5}
            value={pythonCode}
            onChange={(e) => setPythonCode(e.target.value)}
            style={{ ...inputStyle, fontFamily: 'var(--font-mono)', fontSize: '11.5px', resize: 'vertical' }}
          />

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', justifyContent: 'flex-end' }}>
            <button type="button" className="ws-chip" onClick={() => void handleValidate()} disabled={validating}>
              {validating ? 'Validating...' : 'Validate Fortress'}
            </button>
            <button type="button" className="ws-chip ws-chip--active" onClick={() => void handleSave()} disabled={saving}>
              {saving ? 'Saving...' : 'Save & Pin'}
            </button>
          </div>

          {validationResult && (
            <div
              style={{
                padding: '8px 10px',
                borderRadius: '8px',
                background: 'var(--color-well)',
                border: '1px solid var(--color-rule-soft)',
                fontSize: '11.5px',
                display: 'flex',
                flexDirection: 'column',
                gap: '4px',
              }}
            >
              <div style={{ fontWeight: 600, color: statusBadgeColor(validationResult.validation_status, Boolean(validationResult.honest_feasibility_stop)) }}>
                Status: {validationResult.validation_status}
                {validationResult.honest_feasibility_stop ? ' (Honest Feasibility Stop)' : ''}
              </div>
              <div style={{ fontFamily: 'var(--font-mono)' }}>
                Wilson 95% LCB: {((validationResult.wilson_lcb_95 ?? 0) * 100).toFixed(1)}% · Brier: {(validationResult.brier_score ?? 1).toFixed(4)} · ECE: {(validationResult.ece ?? 1).toFixed(4)}
              </div>
              <div style={{ color: 'var(--color-ink-muted)' }}>{validationResult.reason}</div>
            </div>
          )}
        </div>
      )}

      {items.length === 0 && !loading && (
        <div className="ws-mini-card" style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>
          No persisted custom indicators yet. Click &ldquo;+ New Custom Indicator&rdquo; or ask Monika Strategy Lab to author one.
        </div>
      )}

      {items.map((ind) => {
        const entry = currentEntries.find((c) => c.id === ind.id || c.slug === ind.slug);
        const isEnabled = Boolean(entry?.enabled);
        const isRejected = ind.validation_status === 'rejected';
        const stopFlag = Boolean(ind.honest_feasibility_stop);
        const status = ind.validation_status || 'unvalidated';

        return (
          <div key={ind.id} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px' }}>
              <label className="ws-switch" style={{ fontWeight: 600 }}>
                <input
                  type="checkbox"
                  checked={isEnabled}
                  disabled={isRejected}
                  onChange={(e) => toggleCustomEntry(ind, e.target.checked)}
                />
                <span className="ws-switch-track" />
                <span>{ind.name}</span>
              </label>

              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px' }}>
                <span style={{ fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                  {ind.render_mode}
                </span>
                <span style={{ fontWeight: 600, color: statusBadgeColor(status, stopFlag) }}>
                  {stopFlag ? 'FEASIBILITY STOP' : status.toUpperCase()}
                </span>
                <button type="button" className="ws-chip" onClick={() => void handleExportMql5(ind.id)}>
                  MQL5
                </button>
                <button type="button" className="ws-chip" onClick={() => void handleDelete(ind)}>
                  Delete
                </button>
              </div>
            </div>

            <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', paddingLeft: '38px' }}>
              slug={ind.slug}
              {typeof ind.wilson_lcb === 'number' ? ` · Wilson LCB=${(ind.wilson_lcb * 100).toFixed(1)}%` : ''}
              {typeof ind.brier_score === 'number' ? ` · Brier=${ind.brier_score.toFixed(4)}` : ''}
              {stopFlag ? ' · Strategy auto-activation blocked (fail-closed)' : ''}
            </div>
          </div>
        );
      })}

      {mql5Preview && (
        <div className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <strong style={{ fontSize: '12px', fontFamily: 'var(--font-mono)' }}>{mql5Preview.filename}</strong>
            <button type="button" className="ws-chip" onClick={() => setMql5Preview(null)}>
              Close MQL5
            </button>
          </div>
          <pre
            style={{
              margin: 0,
              padding: '8px',
              maxHeight: '160px',
              overflow: 'auto',
              fontSize: '11px',
              fontFamily: 'var(--font-mono)',
              background: 'var(--color-canvas)',
              borderRadius: '6px',
            }}
          >
            {mql5Preview.code}
          </pre>
        </div>
      )}
    </div>
  );
};
