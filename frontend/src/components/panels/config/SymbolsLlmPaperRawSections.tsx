import React, { useState } from 'react';
import { inputStyle } from './ConfigParamConstants';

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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px' }}>
        <h3 style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-ink)', margin: '0 0 6px 0' }}>
          Asset Universe, Restricted Symbols &amp; Spread Guardrails
        </h3>
        <p style={{ fontSize: '13px', color: 'var(--color-ink-muted)', margin: 0 }}>
          Permitted assets synchronize Stage 1/2 evaluations. Restricted assets hard-block new entries in RiskGate while always keeping close/SL-tighten active.
        </p>
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-profit)', fontFamily: 'var(--font-mono)' }}>
          Permitted Asset Universe ({syms.length})
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
          {syms.map((s, idx) => (
            <div
              key={`${s}-${idx}`}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '6px',
                padding: '6px 12px',
                background: 'var(--color-surface)',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
                fontFamily: 'var(--font-mono)',
                fontWeight: 700,
                fontSize: '12px',
                color: 'var(--color-ink)',
              }}
            >
              <span>{s}</span>
              {canEdit && (
                <button
                  type="button"
                  aria-label={`Remove permitted ${s}`}
                  onClick={() => handleRemovePermitted(s)}
                  style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700, padding: '0 2px' }}
                >
                  ×
                </button>
              )}
            </div>
          ))}
        </div>
        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', maxWidth: '380px' }}>
            <input
              aria-label="Add permitted symbol"
              placeholder="e.g. XAGUSD"
              value={newPermitted}
              onChange={(e) => setNewPermitted(e.target.value)}
              style={inputStyle(true)}
            />
            <button type="button" className="typewriter-btn" onClick={handleAddPermitted}>
              ADD PERMITTED
            </button>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule)', paddingTop: '16px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
          Restricted Assets Fail-Closed Denylist ({restricted.length})
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
          {restricted.length === 0 ? (
            <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No assets restricted.</span>
          ) : (
            restricted.map((s) => (
              <div
                key={`restricted-${s}`}
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '6px',
                  padding: '6px 12px',
                  background: 'var(--color-loss-bg)',
                  border: '1px solid var(--color-loss)',
                  borderRadius: '2px',
                  fontFamily: 'var(--font-mono)',
                  fontWeight: 700,
                  fontSize: '12px',
                  color: 'var(--color-loss)',
                }}
              >
                <span>{s}</span>
                {canEdit && (
                  <button
                    type="button"
                    aria-label={`Unrestrict ${s}`}
                    onClick={() => handleRemoveRestricted(s)}
                    style={{ background: 'transparent', border: 'none', color: 'var(--color-loss)', cursor: 'pointer', fontWeight: 700, padding: '0 2px' }}
                  >
                    ×
                  </button>
                )}
              </div>
            ))
          )}
        </div>
        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', maxWidth: '380px' }}>
            <input
              aria-label="Add restricted asset"
              placeholder="e.g. BTCUSD"
              value={newRestricted}
              onChange={(e) => setNewRestricted(e.target.value)}
              style={inputStyle(true)}
            />
            <button type="button" className="typewriter-btn" onClick={handleAddRestricted}>
              RESTRICT ASSET
            </button>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule)', paddingTop: '16px' }}>
        <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em', color: 'var(--color-brass)', fontFamily: 'var(--font-mono)' }}>
          Per-Symbol Max Spread Multipliers (execution.max_spread_multiplier)
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: '10px' }}>
          {Object.entries(spreadMap).map(([sym, mult]) => (
            <div
              key={`spread-${sym}`}
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '8px',
                padding: '8px 10px',
                background: 'var(--color-surface)',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
              }}
            >
              <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: '12px' }}>{sym}</span>
              <input
                type="number"
                step={0.1}
                min={0.1}
                disabled={!canEdit}
                aria-label={`Max spread ${sym}`}
                value={Number(mult)}
                onChange={(e) => handleSpreadChange(sym, parseFloat(e.target.value))}
                style={{ width: '76px', padding: '4px 6px', fontFamily: 'var(--font-mono)', fontSize: '12px', textAlign: 'right', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)' }}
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
          <div style={{ display: 'flex', gap: '8px', maxWidth: '460px', flexWrap: 'wrap' }}>
            <input
              aria-label="Spread symbol"
              placeholder="Symbol (e.g. XAUUSD)"
              value={newSpreadSym}
              onChange={(e) => setNewSpreadSym(e.target.value)}
              style={{ ...inputStyle(true), width: '160px' }}
            />
            <input
              aria-label="Spread multiplier"
              type="number"
              step={0.1}
              min={0.1}
              value={newSpreadMult}
              onChange={(e) => setNewSpreadMult(e.target.value)}
              style={{ ...inputStyle(true), width: '100px' }}
            />
            <button type="button" className="typewriter-btn" onClick={handleAddSpread}>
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px' }}>
        <h3 style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-text-white)', margin: '0 0 6px 0' }}>LLM Task Role Routing (settings.yaml: llm.task_roles)</h3>
        <p style={{ fontSize: '13px', color: 'var(--color-text-muted)', margin: 0 }}>30+ specialized roles mapped to primary providers with automated fallback ladders.</p>
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '13px' }}>
          <thead>
            <tr style={{ borderBottom: '1px solid var(--color-border)', textAlign: 'left' }}>
              <th style={{ padding: '10px', color: 'var(--color-text-muted)' }}>Role Name</th>
              <th style={{ padding: '10px', color: 'var(--color-text-muted)' }}>Primary Model</th>
              <th style={{ padding: '10px', color: 'var(--color-text-muted)' }}>Fallback 1</th>
              <th style={{ padding: '10px', color: 'var(--color-text-muted)' }}>Temperature</th>
              <th style={{ padding: '10px', color: 'var(--color-text-muted)' }}>Max Tokens</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(roles).map(([roleName, roleCfg]) => (
              <tr key={roleName} style={{ borderBottom: '1px solid rgba(255,255,255,0.04)' }}>
                <td style={{ padding: '10px', fontFamily: 'var(--font-mono)', fontWeight: 600, color: 'var(--color-primary)' }}>{roleName}</td>
                <td style={{ padding: '10px', color: 'var(--color-text-white)' }}>{String(roleCfg.primary || '-')}</td>
                <td style={{ padding: '10px', color: 'var(--color-text-secondary)' }}>{String(roleCfg.fallback_1 || '-')}</td>
                <td style={{ padding: '10px', fontFamily: 'var(--font-mono)' }}>{String(roleCfg.temperature ?? 0.0)}</td>
                <td style={{ padding: '10px', fontFamily: 'var(--font-mono)' }}>{String(roleCfg.max_tokens ?? 8192)}</td>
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px' }}>
        <h3 style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-text-white)', margin: '0 0 6px 0' }}>Paper Trading Policy</h3>
        <p style={{ fontSize: '13px', color: 'var(--color-text-muted)', margin: 0 }}>Controls synthetic forward testing and edge metrics accumulation.</p>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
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
            style={{ width: 18, height: 18, accentColor: 'var(--color-primary)' }}
          />
          <label htmlFor="paper_enabled" style={{ fontSize: '14px', fontWeight: 600, color: 'var(--color-text-white)', cursor: 'pointer' }}>
            Enable Paper Trading (Mandatory Safety Layer)
          </label>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxWidth: '300px' }}>
          <label style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-text-secondary)', textTransform: 'uppercase' }}>
            Streak Loss Policy
          </label>
          <select
            disabled={!isAdmin}
            value={String(getFieldValue(['trading', 'paper_trading', 'streak_loss_policy'], 'warn_and_scale'))}
            onChange={(e) => updateField(['trading', 'paper_trading', 'streak_loss_policy'], e.target.value)}
            style={{ ...inputStyle(isAdmin), cursor: 'pointer' }}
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
  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
    <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
      <div>
        <h3 style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-text-white)', margin: '0 0 6px 0' }}>
          {rawViewMode === 'yaml' ? 'settings.yaml (Raw Text)' : 'TradingAgentConfig (JSON Schema)'}
        </h3>
        <p style={{ fontSize: '13px', color: 'var(--color-text-muted)', margin: 0 }}>
          {rawViewMode === 'yaml'
            ? 'Direct read-only inspection of the active configuration file.'
            : 'Pydantic JSON schema used for runtime validation and form constraints.'}
        </p>
      </div>
      <div style={{ display: 'flex', gap: '8px' }}>
        {(['yaml', 'schema'] as const).map((m) => (
          <button
            key={m}
            onClick={() => setRawViewMode(m)}
            style={{
              padding: '6px 14px',
              borderRadius: 'var(--radius-sm)',
              border: '1px solid var(--color-border)',
              background: rawViewMode === m ? 'var(--color-primary)' : 'var(--color-paper)',
              color: rawViewMode === m ? 'var(--color-on-primary)' : 'var(--color-text-secondary)',
              fontSize: '12px',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            {m === 'yaml' ? 'Raw YAML' : 'JSON Schema'}
          </button>
        ))}
      </div>
    </div>

    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
      {rawViewMode === 'yaml' && isAdmin && (
        <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-precision)' }}>
          Editable YAML buffer. Changes will be validated against TradingAgentConfig schema prior to persistence.
        </div>
      )}
      <textarea
        readOnly={rawViewMode === 'schema' || !isAdmin}
        value={rawViewMode === 'yaml' ? rawYaml : JSON.stringify(schema || {}, null, 2)}
        onChange={(e) => { if (rawViewMode === 'yaml' && setRawYaml) setRawYaml(e.target.value); }}
        rows={24}
        style={{
          width: '100%',
          background: 'var(--color-surface)',
          border: '1px solid var(--color-border)',
          borderRadius: '2px',
          color: 'var(--color-ink)',
          fontFamily: 'var(--font-precision)',
          fontSize: '12px',
          lineHeight: 1.5,
          padding: '14px',
          outline: 'none',
          resize: 'vertical',
          cursor: rawViewMode === 'yaml' && isAdmin ? 'text' : 'default',
        }}
      />
    </div>
  </div>
);
