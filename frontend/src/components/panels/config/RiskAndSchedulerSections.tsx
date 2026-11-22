import React from 'react';
import { type NumericParamConfig, RISK_PARAMS, SCHEDULER_PARAMS } from './ConfigParamConstants';

interface NumericParamGridSectionProps {
  title: string;
  subtitle: string;
  params: NumericParamConfig[];
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
  defaultUnitSpace?: boolean;
  extraCard?: React.ReactNode;
}

const NumericParamGridSection: React.FC<NumericParamGridSectionProps> = ({
  title,
  subtitle,
  params,
  isAdmin,
  getFieldValue,
  updateField,
  defaultUnitSpace = false,
  extraCard,
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
    <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px' }}>
      <h3 style={{ fontSize: '16px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 6px 0', letterSpacing: '0.02em' }}>
        {title}
      </h3>
      <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>{subtitle}</p>
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: '16px' }}>
      {params.map((param) => {
        const val = Number(getFieldValue(param.key, param.defaultVal));
        return (
          <div
            key={param.key.join('.')}
            style={{
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              padding: '14px 16px',
              background: 'var(--color-surface)',
              border: '1px solid var(--color-rule)',
              borderRadius: '2px',
              gap: '12px',
              boxShadow: 'var(--shadow-card)',
            }}
          >
            <div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '6px' }}>
                <label style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em', fontFamily: 'var(--font-precision)' }}>
                  {param.label}
                </label>
                <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink-muted)', background: 'var(--color-desktop)', padding: '2px 6px', borderRadius: '2px', border: '1px solid var(--color-rule)', whiteSpace: 'nowrap' }}>
                  {param.rangeText}
                </span>
              </div>
              <p style={{ fontSize: '11px', color: 'var(--color-ink-muted)', margin: 0, lineHeight: 1.4 }}>{param.description}</p>
            </div>

            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginTop: 'auto' }}>
              <input
                type="number"
                step={param.step}
                min={param.min}
                max={param.max}
                disabled={!isAdmin}
                value={isNaN(val) ? param.defaultVal : val}
                onChange={(e) => {
                  const parsed = param.isInteger ? parseInt(e.target.value, 10) : parseFloat(e.target.value);
                  updateField(param.key, isNaN(parsed) ? param.defaultVal : parsed);
                }}
                style={{
                  width: '120px',
                  height: '32px',
                  padding: '4px 10px',
                  borderRadius: '2px',
                  background: isAdmin ? 'var(--color-paper)' : 'var(--color-paper-raised)',
                  border: '1px solid var(--color-rule)',
                  color: isAdmin ? 'var(--color-ink)' : 'var(--color-ink-muted)',
                  fontFamily: 'var(--font-mono, monospace)',
                  fontSize: '13px',
                  fontWeight: 600,
                  textAlign: 'right',
                  fontVariantNumeric: 'tabular-nums',
                  outline: 'none',
                  boxSizing: 'border-box',
                  cursor: isAdmin ? 'text' : 'not-allowed',
                  flexShrink: 0,
                }}
              />
              <span style={{ height: '32px', minWidth: '46px', padding: '0 8px', boxSizing: 'border-box', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', background: 'var(--color-desktop)', border: '1px solid var(--color-rule)', borderRadius: '2px', fontFamily: 'var(--font-mono, monospace)', fontSize: '11px', fontWeight: 700, color: 'var(--color-brass)', letterSpacing: '0.04em', userSelect: 'none', flexShrink: 0 }}>
                {param.unit}
              </span>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)', marginLeft: 'auto', whiteSpace: 'nowrap' }}>
                def: {param.defaultVal}{defaultUnitSpace ? ` ${param.unit}` : param.unit === '%' ? '%' : ''}
              </span>
            </div>
          </div>
        );
      })}
      {extraCard}
    </div>
  </div>
);

interface SectionBaseProps {
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
}

export const RiskConfigSection: React.FC<SectionBaseProps> = ({ isAdmin, getFieldValue, updateField }) => {
  const rawUsd = getFieldValue(['trading', 'risk', 'max_risk_amount_usd'], null);
  const isUncapped = rawUsd === null || rawUsd === undefined || rawUsd === '';
  const numUsd = isUncapped ? 1000 : Number(rawUsd);

  return (
    <NumericParamGridSection
      title="Risk Parameters (settings.yaml: trading.risk)"
      subtitle="Hard quantitative guardrails enforced by RiskGate before order authorization and trigger execution."
      params={RISK_PARAMS}
      isAdmin={isAdmin}
      getFieldValue={getFieldValue}
      updateField={updateField}
      extraCard={
        <div
          key="trading.risk.max_risk_amount_usd"
          style={{
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
            padding: '14px 16px',
            background: 'var(--color-surface)',
            border: '1px solid var(--color-rule)',
            borderRadius: '2px',
            gap: '12px',
            boxShadow: 'var(--shadow-card)',
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '6px' }}>
              <label style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em', fontFamily: 'var(--font-precision)' }}>
                Max Risk Cap (USD)
              </label>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink-muted)', background: 'var(--color-desktop)', padding: '2px 6px', borderRadius: '2px', border: '1px solid var(--color-rule)', whiteSpace: 'nowrap' }}>
                {isUncapped ? 'null (Pure % Compounding)' : '$10 – $50,000'}
              </span>
            </div>
            <p style={{ fontSize: '11px', color: 'var(--color-ink-muted)', margin: 0, lineHeight: 1.4 }}>
              Hard USD ceiling per trade. Leave uncapped (null) for pure percentage compounding guarded by margin headroom.
            </p>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: 'auto', flexWrap: 'wrap' }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '11px', fontFamily: 'var(--font-mono)', cursor: isAdmin ? 'pointer' : 'not-allowed' }}>
              <input
                type="checkbox"
                disabled={!isAdmin}
                checked={isUncapped}
                onChange={(e) => updateField(['trading', 'risk', 'max_risk_amount_usd'], e.target.checked ? null : 1000)}
              />
              Uncapped (null)
            </label>
            {!isUncapped && (
              <input
                type="number"
                step={50}
                min={10}
                max={50000}
                disabled={!isAdmin}
                value={isNaN(numUsd) ? 1000 : numUsd}
                onChange={(e) => {
                  const parsed = parseFloat(e.target.value);
                  updateField(['trading', 'risk', 'max_risk_amount_usd'], isNaN(parsed) ? 1000 : parsed);
                }}
                style={{ width: '120px', height: '32px', padding: '4px 10px', borderRadius: '2px', background: isAdmin ? 'var(--color-paper)' : 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', color: isAdmin ? 'var(--color-ink)' : 'var(--color-ink-muted)', fontFamily: 'var(--font-mono, monospace)', fontSize: '13px', fontWeight: 600, textAlign: 'right' }}
              />
            )}
          </div>
        </div>
      }
    />
  );
};

export const SchedulerConfigSection: React.FC<SectionBaseProps> = ({ isAdmin, getFieldValue, updateField }) => (
  <NumericParamGridSection
    title="Scheduler & Background Tasks (settings.yaml: scheduler)"
    subtitle="Execution frequency for graph analysis cycles, news monitoring, and trigger evaluators."
    params={SCHEDULER_PARAMS}
    isAdmin={isAdmin}
    getFieldValue={getFieldValue}
    updateField={updateField}
    defaultUnitSpace={true}
  />
);
