import React, { useState } from 'react';

interface FieldProps {
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
}

const NOOP_UPDATE: FieldProps['updateField'] = () => {};

export const SymbolsConfigSection: React.FC<{
  getFieldValue: FieldProps['getFieldValue'];
  isAdmin?: boolean;
  updateField?: FieldProps['updateField'];
}> = ({ getFieldValue, isAdmin = false, updateField = NOOP_UPDATE }) => {
  const [newPermitted, setNewPermitted] = useState('');
  const [newRestricted, setNewRestricted] = useState('');
  const [newSpreadSym, setNewSpreadSym] = useState('');
  const [newSpreadMult, setNewSpreadMult] = useState('2.5');

  const rawUniverse = getFieldValue(['trading', 'asset_universe'], ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY']);
  const syms = Array.isArray(rawUniverse) ? (rawUniverse as string[]) : [];
  const rawRestricted = getFieldValue(['trading', 'restricted_assets'], []);
  const restricted = Array.isArray(rawRestricted) ? (rawRestricted as string[]) : [];
  const rawSpread = getFieldValue(['execution', 'max_spread_multiplier'], {});
  const spreadMap =
    rawSpread && typeof rawSpread === 'object' && !Array.isArray(rawSpread)
      ? (rawSpread as Record<string, number>)
      : {};

  const canEdit = Boolean(isAdmin);

  const handleAddPermitted = () => {
    const clean = newPermitted.trim().toUpperCase();
    if (!clean) return;
    if (!syms.includes(clean)) {
      const nextUniverse = [...syms, clean];
      updateField(['trading', 'asset_universe'], nextUniverse);
      updateField(['trading', 'symbols'], nextUniverse);
    }
    if (restricted.includes(clean)) {
      updateField(
        ['trading', 'restricted_assets'],
        restricted.filter((r) => r !== clean),
      );
    }
    setNewPermitted('');
  };

  const handleRemovePermitted = (sym: string) => {
    const nextUniverse = syms.filter((s) => s !== sym);
    updateField(['trading', 'asset_universe'], nextUniverse);
    updateField(['trading', 'symbols'], nextUniverse);
  };

  const handleAddRestricted = () => {
    const clean = newRestricted.trim().toUpperCase();
    if (!clean) return;
    if (!restricted.includes(clean)) {
      updateField(['trading', 'restricted_assets'], [...restricted, clean]);
    }
    if (syms.includes(clean)) {
      const nextUniverse = syms.filter((s) => s !== clean);
      updateField(['trading', 'asset_universe'], nextUniverse);
      updateField(['trading', 'symbols'], nextUniverse);
    }
    setNewRestricted('');
  };

  const handleRemoveRestricted = (sym: string) => {
    updateField(
      ['trading', 'restricted_assets'],
      restricted.filter((s) => s !== sym),
    );
  };

  const handleSpreadChange = (sym: string, val: number) => {
    if (!Number.isFinite(val) || val <= 0) return;
    updateField(['execution', 'max_spread_multiplier'], { ...spreadMap, [sym]: val });
  };

  const handleAddSpread = () => {
    const clean = newSpreadSym.trim().toUpperCase();
    const mult = parseFloat(newSpreadMult);
    if (!clean || !Number.isFinite(mult) || mult <= 0) return;
    updateField(['execution', 'max_spread_multiplier'], { ...spreadMap, [clean]: mult });
    setNewSpreadSym('');
  };

  const handleRemoveSpread = (sym: string) => {
    const next = { ...spreadMap };
    delete next[sym];
    updateField(['execution', 'max_spread_multiplier'], next);
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '18px' }}>
      <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
        <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
          Asset Universe, Restricted Symbols &amp; Spread Guardrails
        </h3>
        <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>
          Permitted assets synchronize Stage 1/2 evaluations. Restricted assets hard-block new entries in RiskGate while always keeping close/SL-tighten active.
        </p>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-gain)', fontFamily: 'var(--font-mono)' }}>
          Permitted Asset Universe ({syms.length})
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
          {syms.map((s, idx) => (
            <span
              key={`${s}-${idx}`}
              className="ws-pill"
              style={{
                padding: '4px 10px',
                fontFamily: 'var(--font-mono)',
                fontSize: '11.5px',
                color: 'var(--color-ink)',
              }}
            >
              <span>{s}</span>
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove permitted ${s}`}
                  onClick={() => handleRemovePermitted(s)}
                  style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700, padding: '0 2px', minWidth: '18px', minHeight: '18px' }}
                >
                  ×
                </button>
              )}
            </span>
          ))}
        </div>
        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              aria-label="Add permitted symbol"
              placeholder="e.g. XAGUSD"
              value={newPermitted}
              onChange={(e) => setNewPermitted(e.target.value)}
              className="ws-field-control"
              style={{ width: '180px', fontFamily: 'var(--font-mono)' }}
            />
            <button type="button" className="ws-btn-subtle" onClick={handleAddPermitted} style={{ whiteSpace: 'nowrap' }}>
              ADD PERMITTED
            </button>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '16px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
          Restricted Assets Fail-Closed Denylist ({restricted.length})
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
          {restricted.length === 0 ? (
            <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No assets restricted.</span>
          ) : (
            restricted.map((s) => (
              <span
                key={`restricted-${s}`}
                className="ws-pill ws-pill--loss"
                style={{
                  padding: '4px 10px',
                  fontFamily: 'var(--font-mono)',
                  fontSize: '11.5px',
                }}
              >
                <span>{s}</span>
                {canEdit && (
                  <button
                    type="button"
                    aria-label={`Unrestrict ${s}`}
                    onClick={() => handleRemoveRestricted(s)}
                    style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700, padding: '0 2px', minWidth: '18px', minHeight: '18px' }}
                  >
                    ×
                  </button>
                )}
              </span>
            ))
          )}
        </div>
        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              aria-label="Add restricted asset"
              placeholder="e.g. BTCUSD"
              value={newRestricted}
              onChange={(e) => setNewRestricted(e.target.value)}
              className="ws-field-control"
              style={{ width: '180px', fontFamily: 'var(--font-mono)' }}
            />
            <button type="button" className="ws-btn-subtle" onClick={handleAddRestricted} style={{ whiteSpace: 'nowrap' }}>
              RESTRICT ASSET
            </button>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '16px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-warn)', fontFamily: 'var(--font-mono)' }}>
          Per-Symbol Max Spread Multipliers (execution.max_spread_multiplier)
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '8px' }}>
          {Object.entries(spreadMap).map(([sym, mult]) => (
            <div
              key={`spread-${sym}`}
              className="ws-mini-card"
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '8px',
                padding: '8px 10px',
              }}
            >
              <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: '12px', color: 'var(--color-ink)' }}>{sym}</span>
              <input
                type="number"
                step={0.1}
                min={0.1}
                disabled={!canEdit}
                aria-label={`Max spread ${sym}`}
                value={Number(mult)}
                onChange={(e) => handleSpreadChange(sym, parseFloat(e.target.value))}
                className="ws-field-control tabular-nums"
                style={{ width: '76px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', textAlign: 'right' }}
              />
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove spread rule ${sym}`}
                  onClick={() => handleRemoveSpread(sym)}
                  style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700 }}
                >
                  ×
                </button>
              )}
            </div>
          ))}
        </div>
        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              aria-label="Spread symbol"
              placeholder="Symbol (e.g. XAUUSD)"
              value={newSpreadSym}
              onChange={(e) => setNewSpreadSym(e.target.value)}
              className="ws-field-control"
              style={{ width: '175px', fontFamily: 'var(--font-mono)' }}
            />
            <input
              aria-label="Spread multiplier"
              type="number"
              step={0.1}
              min={0.1}
              value={newSpreadMult}
              onChange={(e) => setNewSpreadMult(e.target.value)}
              className="ws-field-control tabular-nums"
              style={{ width: '96px', fontFamily: 'var(--font-mono)', textAlign: 'right' }}
            />
            <button type="button" className="ws-btn-subtle" onClick={handleAddSpread} style={{ whiteSpace: 'nowrap' }}>
              SET SPREAD LIMIT
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export const LlmConfigSection: React.FC<{ getFieldValue: FieldProps['getFieldValue'] }> = ({ getFieldValue }) => {
  const roles = getFieldValue(['llm', 'task_roles'], {}) as Record<string, Record<string, unknown>>;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
        <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
          LLM Task Role Routing (settings.yaml: llm.task_roles)
        </h3>
        <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>
          Specialized roles mapped to primary providers with automated fallback ladders.
        </p>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="ws-clean-table tabular-nums">
          <thead>
            <tr>
              <th style={{ textAlign: 'left' }}>Role Name</th>
              <th style={{ textAlign: 'left' }}>Primary Model</th>
              <th style={{ textAlign: 'left' }}>Fallback 1</th>
              <th style={{ textAlign: 'right' }}>Temperature</th>
              <th style={{ textAlign: 'right' }}>Max Tokens</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(roles).map(([roleName, roleCfg]) => (
              <tr key={roleName}>
                <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-ink)' }}>{roleName}</td>
                <td style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--color-ink)' }}>{String(roleCfg.primary || '-')}</td>
                <td style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', color: 'var(--color-ink-muted)' }}>{String(roleCfg.fallback_1 || '-')}</td>
                <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{String(roleCfg.temperature ?? 0.0)}</td>
                <td style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{String(roleCfg.max_tokens ?? 8192)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

export const PaperConfigSection: React.FC<FieldProps & { onRequestDisablePaper: () => void }> = ({
  isAdmin,
  getFieldValue,
  updateField,
  onRequestDisablePaper,
}) => {
  const isEnabled = Boolean(
    getFieldValue(['paper_trading', 'enabled'], true) && getFieldValue(['trading', 'paper_trading', 'enabled'], true)
  );
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
        <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
          Paper Trading Policy
        </h3>
        <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>
          Controls synthetic forward testing and edge metrics accumulation.
        </p>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <label htmlFor="paper_enabled" className="ws-switch" style={{ fontSize: '13px', fontWeight: 600 }}>
          <input
            type="checkbox"
            id="paper_enabled"
            disabled={!isAdmin}
            checked={isEnabled}
            onChange={(e) => {
              if (!e.target.checked && isEnabled) {
                onRequestDisablePaper();
              } else {
                updateField(['paper_trading', 'enabled'], e.target.checked);
                updateField(['trading', 'paper_trading', 'enabled'], e.target.checked);
              }
            }}
          />
          <span className="ws-switch-track" aria-hidden="true" />
          <span>Enable Paper Trading (Mandatory Safety Layer)</span>
        </label>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', maxWidth: '300px' }}>
          <label style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase' }}>
            Streak Loss Policy
          </label>
          <select
            disabled={!isAdmin}
            value={String(getFieldValue(['trading', 'paper_trading', 'streak_loss_policy'], 'warn_and_scale'))}
            onChange={(e) => updateField(['trading', 'paper_trading', 'streak_loss_policy'], e.target.value)}
            className="ws-field-control ws-field-control--full"
            style={{ fontFamily: 'var(--font-mono)' }}
          >
            <option value="warn_and_scale">warn_and_scale</option>
            <option value="strict">strict</option>
            <option value="disabled">disabled</option>
          </select>
        </div>
      </div>
    </div>
  );
};

export const RawConfigSection: React.FC<{
  isAdmin: boolean;
  rawViewMode: 'yaml' | 'schema';
  setRawViewMode: (m: 'yaml' | 'schema') => void;
  rawYaml: string;
  setRawYaml?: (v: string) => void;
  schema: Record<string, unknown> | null;
}> = ({ isAdmin, rawViewMode, setRawViewMode, rawYaml, setRawYaml, schema }) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
    <div style={{ borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
      <div>
        <h3 style={{ fontSize: '15px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 4px 0' }}>
          {rawViewMode === 'yaml' ? 'settings.yaml (Raw Text)' : 'TradingAgentConfig (JSON Schema)'}
        </h3>
        <p style={{ fontSize: '12px', color: 'var(--color-ink-muted)', margin: 0 }}>
          {rawViewMode === 'yaml'
            ? isAdmin
              ? 'Live editable YAML buffer validated against TradingAgentConfig before saving.'
              : 'Direct read-only inspection of the active configuration file.'
            : 'Pydantic JSON schema used for runtime validation and form constraints.'}
        </p>
      </div>
      <div className="ws-seg-group">
        {(['yaml', 'schema'] as const).map((m) => (
          <button
            key={m}
            type="button"
            className={`ws-seg-btn ${rawViewMode === m ? 'ws-seg-btn--active' : ''}`}
            onClick={() => setRawViewMode(m)}
          >
            {m === 'yaml' ? 'Raw YAML' : 'JSON Schema'}
          </button>
        ))}
      </div>
    </div>

    <textarea
      readOnly={rawViewMode === 'schema' || !isAdmin}
      value={rawViewMode === 'yaml' ? rawYaml : JSON.stringify(schema || {}, null, 2)}
      onChange={(e) => { if (rawViewMode === 'yaml' && setRawYaml) setRawYaml(e.target.value); }}
      rows={24}
      className="ws-field-control ws-field-control--full"
      style={{
        fontFamily: 'var(--font-mono)',
        fontSize: '12px',
        lineHeight: 1.5,
        padding: '12px 14px',
        resize: 'vertical',
        cursor: rawViewMode === 'yaml' && isAdmin ? 'text' : 'default',
      }}
    />
  </div>
);
