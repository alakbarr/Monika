import React, { useMemo, useState } from 'react';
import { Plus, Search, ShieldAlert, TrendingUp } from 'lucide-react';

interface SymbolsConfigSectionProps {
  getFieldValue: (path: string[], fallback?: unknown) => unknown;
  canEdit?: boolean;
  updateField?: (path: string[], val: unknown) => void;
}

const NOOP_UPDATE: NonNullable<SymbolsConfigSectionProps['updateField']> = () => {};

type AssetClassKey = 'Indices' | 'Metals' | 'Energy' | 'Crypto' | 'FX' | 'Other';

const INDEX_SYMBOLS = new Set(['US500', 'US100', 'US30', 'JP225', 'DE30', 'DE40', 'UK100', 'EU50', 'FR40', 'AU200', 'HK50', 'SPX500', 'NAS100']);
const ENERGY_SYMBOLS = new Set(['XTIUSD', 'XBRUSD', 'USOIL', 'UKOIL', 'WTI', 'BRENT', 'NATGAS']);
const CRYPTO_PREFIXES = ['BTC', 'ETH', 'SOL', 'XRP', 'ADA', 'BNB', 'DOGE', 'LTC'];
const FX_CURRENCIES = new Set(['USD', 'EUR', 'GBP', 'JPY', 'AUD', 'NZD', 'CAD', 'CHF']);

function classifySymbol(sym: string): AssetClassKey {
  const upper = sym.toUpperCase().replace(/[^A-Z0-9]/g, '');
  if (INDEX_SYMBOLS.has(upper)) return 'Indices';
  if (upper.startsWith('XAU') || upper.startsWith('XAG') || upper.startsWith('XPT') || upper.startsWith('XPD') || upper === 'GOLD') {
    return 'Metals';
  }
  if (ENERGY_SYMBOLS.has(upper)) return 'Energy';
  if (CRYPTO_PREFIXES.some((p) => upper.startsWith(p))) return 'Crypto';
  if (upper.length === 6 && FX_CURRENCIES.has(upper.slice(0, 3)) && FX_CURRENCIES.has(upper.slice(3, 6))) {
    return 'FX';
  }
  return 'Other';
}

const CLASS_ORDER: AssetClassKey[] = ['Indices', 'Metals', 'Energy', 'Crypto', 'FX', 'Other'];

export const SymbolsConfigSection: React.FC<SymbolsConfigSectionProps> = ({
  getFieldValue,
  canEdit: canEditProp = false,
  updateField = NOOP_UPDATE,
}) => {
  const [newPermitted, setNewPermitted] = useState('');
  const [newRestricted, setNewRestricted] = useState('');
  const [newSpreadSym, setNewSpreadSym] = useState('');
  const [newSpreadMult, setNewSpreadMult] = useState('2.5');
  const [assetFilter, setAssetFilter] = useState('');

  const rawUniverse = getFieldValue(['trading', 'asset_universe'], ['XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY']);
  const syms = useMemo(() => (Array.isArray(rawUniverse) ? (rawUniverse as string[]) : []), [rawUniverse]);
  const rawRestricted = getFieldValue(['trading', 'restricted_assets'], []);
  const restricted = Array.isArray(rawRestricted) ? (rawRestricted as string[]) : [];
  const rawSpread = getFieldValue(['execution', 'max_spread_multiplier'], {});
  const spreadMap =
    rawSpread && typeof rawSpread === 'object' && !Array.isArray(rawSpread)
      ? (rawSpread as Record<string, number>)
      : {};

  const canEdit = Boolean(canEditProp);
  const filterQ = assetFilter.trim().toUpperCase();

  const groupedSyms = useMemo(() => {
    const groups: Record<AssetClassKey, string[]> = {
      Indices: [],
      Metals: [],
      Energy: [],
      Crypto: [],
      FX: [],
      Other: [],
    };
    for (const s of syms) {
      if (filterQ && !s.toUpperCase().includes(filterQ)) continue;
      groups[classifySymbol(s)].push(s);
    }
    return CLASS_ORDER.filter((cls) => groups[cls].length > 0).map((cls) => ({
      cls,
      items: groups[cls],
    }));
  }, [syms, filterQ]);

  const handleAddPermitted = () => {
    const tokens = newPermitted
      .split(/[\s,]+/)
      .map((t) => t.trim().toUpperCase())
      .filter(Boolean);
    if (tokens.length === 0) return;
    const nextUniverse = [...syms];
    let nextRestricted = [...restricted];
    for (const tok of tokens) {
      if (!nextUniverse.includes(tok)) nextUniverse.push(tok);
      nextRestricted = nextRestricted.filter((r) => r !== tok);
    }
    updateField(['trading', 'asset_universe'], nextUniverse);
    updateField(['trading', 'symbols'], nextUniverse);
    if (nextRestricted.length !== restricted.length) {
      updateField(['trading', 'restricted_assets'], nextRestricted);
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
          Permitted instruments sync Stage 1 &amp; 2 evaluations. Restricted assets hard-block new entries in RiskGate while keeping close &amp; SL-tighten active.
        </p>
      </div>

      {/* Permitted Asset Universe grouped by Asset Class */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '10px', flexWrap: 'wrap' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 700, color: 'var(--color-gain)' }}>
            <TrendingUp size={14} />
            <span>Permitted Asset Universe ({syms.length})</span>
          </div>
          {syms.length > 6 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <Search size={13} color="var(--color-ink-muted)" />
              <input
                type="search"
                aria-label="Filter permitted symbols"
                placeholder="Filter symbols..."
                value={assetFilter}
                onChange={(e) => setAssetFilter(e.target.value)}
                className="ws-field-control"
                style={{ width: '165px', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
              />
            </div>
          )}
        </div>

        {groupedSyms.length === 0 ? (
          <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            {syms.length === 0 ? 'No permitted assets configured.' : 'No symbols match your filter.'}
          </span>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {groupedSyms.map(({ cls, items }) => (
              <div
                key={cls}
                style={{
                  padding: '10px 12px',
                  borderRadius: '10px',
                  border: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-well)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '8px',
                }}
              >
                <div style={{ fontSize: '11px', fontWeight: 700, color: 'var(--color-ink-muted)', letterSpacing: '0.04em', textTransform: 'uppercase' }}>
                  {cls} ({items.length})
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                  {items.map((s) => (
                    <span
                      key={s}
                      className="ws-pill"
                      style={{ padding: '4px 10px', fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink)', background: 'var(--color-canvas)' }}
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
              </div>
            ))}
          </div>
        )}

        {canEdit && (
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              aria-label="Add permitted symbol"
              placeholder="e.g. XAGUSD or EURUSD, GBPUSD"
              value={newPermitted}
              onChange={(e) => setNewPermitted(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  handleAddPermitted();
                }
              }}
              className="ws-field-control"
              style={{ width: '240px', fontFamily: 'var(--font-mono)' }}
            />
            <button type="button" className="ws-btn-subtle" onClick={handleAddPermitted} style={{ whiteSpace: 'nowrap' }}>
              <Plus size={12} /> ADD PERMITTED
            </button>
          </div>
        )}
      </div>

      {/* Restricted Denylist */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '16px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', fontWeight: 700, color: 'var(--color-loss)' }}>
          <ShieldAlert size={14} />
          <span>Restricted Assets Denylist ({restricted.length})</span>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
          {restricted.length === 0 ? (
            <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No assets restricted.</span>
          ) : (
            restricted.map((s) => (
              <span
                key={`restricted-${s}`}
                className="ws-pill ws-pill--loss"
                style={{ padding: '4px 10px', fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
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
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  handleAddRestricted();
                }
              }}
              className="ws-field-control"
              style={{ width: '180px', fontFamily: 'var(--font-mono)' }}
            />
            <button type="button" className="ws-btn-subtle" onClick={handleAddRestricted} style={{ whiteSpace: 'nowrap' }}>
              RESTRICT ASSET
            </button>
          </div>
        )}
      </div>

      {/* Spread Multipliers */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', borderTop: '1px solid var(--color-rule-soft)', paddingTop: '16px' }}>
        <div>
          <div style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>
            Per-Symbol Max Spread Multipliers
          </div>
          <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
            Reject new fills when live broker spread exceeds this multiple of normal spread.
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '8px' }}>
          {Object.entries(spreadMap).map(([sym, mult]) => (
            <div
              key={`spread-${sym}`}
              className="ws-mini-card"
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '8px', padding: '8px 10px' }}
            >
              <span style={{ fontFamily: 'var(--font-mono)', fontWeight: 700, fontSize: '12px', color: 'var(--color-ink)' }}>{sym}</span>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <input
                  type="number"
                  step={0.1}
                  min={0.1}
                  disabled={!canEdit}
                  aria-label={`Max spread ${sym}`}
                  value={Number(mult)}
                  onChange={(e) => handleSpreadChange(sym, parseFloat(e.target.value))}
                  className="ws-field-control tabular-nums"
                  style={{ width: '74px', background: 'var(--color-canvas)', fontFamily: 'var(--font-mono)', textAlign: 'right' }}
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
