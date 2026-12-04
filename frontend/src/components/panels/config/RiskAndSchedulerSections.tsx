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
  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
    <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
      <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
        {title}
      </h3>
      <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>{subtitle}</p>
    </div>

    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: '12px' }}>
      {params.map((param) => {
        const val = Number(getFieldValue(param.key, param.defaultVal));
        return (
          <div
            key={param.key.join('.')}
            className="ws-mini-card"
            style={{
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              padding: '13px 15px',
              gap: '12px',
            }}
          >
            <div>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '4px' }}>
                <label style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                  {param.label}
                </label>
                <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                  {param.rangeText}
                </span>
              </div>
              <p style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', margin: 0, lineHeight: 1.4 }}>{param.description}</p>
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
                className="ws-field-control tabular-nums"
                style={{
                  width: '112px',
                  background: 'var(--color-canvas)',
                  fontFamily: 'var(--font-mono)',
                  fontSize: '13px',
                  fontWeight: 600,
                  textAlign: 'right',
                  cursor: isAdmin ? 'text' : 'not-allowed',
                  flexShrink: 0,
                }}
              />
              <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)', minWidth: '40px', justifyContent: 'center' }}>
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
          className="ws-mini-card"
          style={{
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
            padding: '13px 15px',
            gap: '12px',
          }}
        >
          <div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', marginBottom: '4px' }}>
              <label style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink)', textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Max Risk Cap (USD)
              </label>
              <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                {isUncapped ? 'null (Pure % Compounding)' : '$10 – $50,000'}
              </span>
            </div>
            <p style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', margin: 0, lineHeight: 1.4 }}>
              Hard USD ceiling per trade. Leave uncapped (null) for pure percentage compounding guarded by margin headroom.
            </p>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: 'auto', flexWrap: 'wrap' }}>
            <label className="ws-switch" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
              <input
                type="checkbox"
                disabled={!isAdmin}
                checked={isUncapped}
                onChange={(e) => updateField(['trading', 'risk', 'max_risk_amount_usd'], e.target.checked ? null : 1000)}
              />
              <span className="ws-switch-track" aria-hidden="true" />
              <span>Uncapped (null)</span>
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
                className="ws-field-control tabular-nums"
                style={{
                  width: '112px',
                  background: 'var(--color-canvas)',
                  fontFamily: 'var(--font-mono)',
                  fontSize: '13px',
                  fontWeight: 600,
                  textAlign: 'right',
                }}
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
