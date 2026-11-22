import React from 'react';
import { inputStyle } from './ConfigParamConstants';

interface FieldProps {
  isAdmin: boolean;
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  updateField: (path: string[], val: unknown) => void;
}

export const SymbolsConfigSection: React.FC<{ getFieldValue: FieldProps['getFieldValue'] }> = ({ getFieldValue }) => {
  const syms = (getFieldValue(['trading', 'asset_universe'], ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY']) as string[]) || [];
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div style={{ borderBottom: '1px solid var(--color-border)', paddingBottom: '16px' }}>
        <h3 style={{ fontSize: '18px', fontWeight: 700, color: 'var(--color-text-white)', margin: '0 0 6px 0' }}>Symbol Watchlist &amp; Targets</h3>
        <p style={{ fontSize: '13px', color: 'var(--color-text-muted)', margin: 0 }}>Active instruments evaluated in multi-asset LangGraph cycles.</p>
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '10px' }}>
          {syms.map((s, idx) => (
            <div key={s + idx} style={{ display: 'flex', alignItems: 'center', gap: '8px', padding: '8px 14px', background: 'rgba(255,255,255,0.06)', border: '1px solid var(--color-border)', borderRadius: 'var(--radius-pill)', fontFamily: 'var(--font-mono)', fontWeight: 700, color: 'var(--color-text-white)' }}>
              <span>{s}</span>
            </div>
          ))}
        </div>
        <p style={{ fontSize: '12px', color: 'var(--color-text-muted)' }}>
          Symbol modifications are synchronized across the Stage 1 Macro and Stage 2 Per-Asset nodes.
        </p>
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
