import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { RefreshCw, X } from 'lucide-react';
import { api } from '../../../../lib/api';
import { formatErrorMessage } from '../../../../lib/safeCollection';
import type { ModelDiscoveryEntryItem, ProviderDiscoveryStatusItem } from '../../../../types/openapi';

interface DiscoveryBrowserModalProps {
  isOpen: boolean;
  canEdit: boolean;
  initialProvider?: string;
  onClose: () => void;
  onImported: (msg: string) => Promise<void>;
  onError: (msg: string) => void;
}

export const DiscoveryBrowserModal: React.FC<DiscoveryBrowserModalProps> = ({
  isOpen,
  canEdit,
  initialProvider,
  onClose,
  onImported,
  onError,
}) => {
  const [providersMap, setProvidersMap] = useState<Record<string, ProviderDiscoveryStatusItem>>({});
  const [providerFilter, setProviderFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [onlyNew, setOnlyNew] = useState(true);
  const [selected, setSelected] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [importing, setImporting] = useState(false);

  const loadSeqRef = useRef(0);
  const loadDiscovery = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    try {
      const res = await api.modelDiscovery();
      if (seq !== loadSeqRef.current) return;
      setProvidersMap(res.providers || {});
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      onError(formatErrorMessage(err));
    } finally {
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    if (!isOpen) return;
    setProviderFilter(initialProvider || 'all');
    setSelected([]);
    void loadDiscovery();
    return () => {
      loadSeqRef.current += 1;
    };
  }, [isOpen, initialProvider, loadDiscovery]);

  const providerIds = useMemo(() => Object.keys(providersMap).sort(), [providersMap]);

  const flatEntries = useMemo(() => {
    const out: ModelDiscoveryEntryItem[] = [];
    const q = search.trim().toLowerCase();
    for (const pid of providerIds) {
      if (providerFilter !== 'all' && pid !== providerFilter) continue;
      for (const m of providersMap[pid]?.models || []) {
        if (onlyNew && m.already_in_catalog) continue;
        if (q && !m.id.toLowerCase().includes(q) && !m.wire_model.toLowerCase().includes(q)) continue;
        out.push(m);
      }
    }
    return out;
  }, [providerIds, providersMap, providerFilter, search, onlyNew]);

  if (!isOpen) return null;

  const toggleSelect = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleSyncLive = async () => {
    setSyncing(true);
    try {
      const targets = providerFilter !== 'all' ? [providerFilter] : undefined;
      const res = await api.discoverModels({ provider_ids: targets });
      setProvidersMap(res.providers || {});
    } catch (err) {
      onError(formatErrorMessage(err));
    } finally {
      setSyncing(false);
    }
  };

  const handleImport = async () => {
    setImporting(true);
    try {
      const res = await api.importModels({ model_ids: selected });
      setSelected([]);
      onClose();
      await onImported(`Imported ${res.count ?? 0} discovered model(s).`);
    } catch (err) {
      onError(formatErrorMessage(err));
    } finally {
      setImporting(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Discovery Browser"
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(0, 0, 0, 0.55)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 10000,
        padding: '20px',
      }}
    >
      <div
        className="ws-surface"
        style={{ width: '100%', maxWidth: '760px', maxHeight: '88vh', display: 'flex', flexDirection: 'column', gap: '12px', padding: '18px' }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '13px' }}>
            UPSTREAM DISCOVERY BROWSER ({flatEntries.length} MATCHES)
          </strong>
          <button type="button" aria-label="Close discovery browser" className="ws-icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
          <select
            aria-label="Discovery provider filter"
            value={providerFilter}
            onChange={(e) => setProviderFilter(e.target.value)}
            className="ws-field-control"
          >
            <option value="all">All Providers ({providerIds.length})</option>
            {providerIds.map((pid) => (
              <option key={pid} value={pid}>{pid}</option>
            ))}
          </select>
          <input
            aria-label="Search discovered models"
            placeholder="Filter model ID..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="ws-field-control"
            style={{ flex: 1, minWidth: '180px' }}
          />
          <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px' }}>
            <input type="checkbox" checked={onlyNew} onChange={(e) => setOnlyNew(e.target.checked)} /> Hide in-catalog
          </label>
          {canEdit && (
            <button type="button" className="ws-btn-subtle" disabled={syncing} onClick={handleSyncLive}>
              <RefreshCw size={11} /> {syncing ? 'SYNCING...' : 'SYNC LIVE'}
            </button>
          )}
        </div>

        <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '6px', maxHeight: '420px' }}>
          {loading ? (
            <div style={{ padding: '16px', fontSize: '12px' }}>Loading discovered catalog...</div>
          ) : flatEntries.length === 0 ? (
            <div style={{ padding: '16px', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
              No discovered entries match the current filter.
            </div>
          ) : (
            flatEntries.map((entry) => (
              <label
                key={entry.id}
                className="ws-mini-card"
                style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', cursor: 'pointer', gap: '8px' }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
                  {canEdit && (
                    <input
                      type="checkbox"
                      aria-label={`Select ${entry.id}`}
                      checked={selected.includes(entry.id)}
                      onChange={() => toggleSelect(entry.id)}
                    />
                  )}
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 700 }}>{entry.id}</div>
                    <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                      {entry.provider} · ctx {entry.context_window} · {entry.is_free ? 'FREE' : `$${entry.input_per_1m}/1M`}
                    </div>
                  </div>
                </div>
                <span className="ws-pill" style={{ fontSize: '10px' }}>
                  {entry.already_in_catalog ? 'IN CATALOG' : 'NEW'}
                </span>
              </label>
            ))
          )}
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
          <button type="button" className="ws-btn-subtle" onClick={onClose}>CLOSE</button>
          {canEdit && (
            <button
              type="button"
              className="ws-btn-primary"
              disabled={importing || selected.length === 0}
              onClick={handleImport}
            >
              {importing ? 'IMPORTING...' : `IMPORT SELECTED (${selected.length})`}
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
