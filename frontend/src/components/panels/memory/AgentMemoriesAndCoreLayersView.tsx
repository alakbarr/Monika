// ==============================================================================
// File: src/components/panels/memory/AgentMemoriesAndCoreLayersView.tsx
// Description: Per-Agent Isolated Memories CRUD & Core Trading Memory Layers
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { AgentMemoryItem, CoreMemoryLayersResponse } from '../../../types/openapi';
import { Lock, Plus, RefreshCw, Save, Trash2 } from 'lucide-react';

const DEFAULT_AGENTS = [
  'monika',
  'stage1_fundamental',
  'stage2_per_asset_primary',
  'debate_judge',
  'portfolio_synthesis',
  'strategy_discovery',
  'news_digest',
  'deep_research_synthesizer',
];

export const AgentMemoriesTab: React.FC = () => {
  const { userRole } = useDashboardStore();
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [agentId, setAgentId] = useState<string>('monika');
  const [agentOptions, setAgentOptions] = useState<string[]>(DEFAULT_AGENTS);
  const [memories, setMemories] = useState<AgentMemoryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [category, setCategory] = useState('general');
  const [memKey, setMemKey] = useState('');
  const [memValue, setMemValue] = useState('');
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editValue, setEditValue] = useState('');
  const [statusMsg, setStatusMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  useEffect(() => {
    api
      .agentsHierarchy()
      .then((res) => {
        const collected = new Set<string>(DEFAULT_AGENTS);
        for (const grp of asArray(res.groups)) {
          collected.add(grp.lead.role);
          for (const sub of asArray(grp.subagents)) collected.add(sub.role);
        }
        setAgentOptions(Array.from(collected));
      })
      .catch(() => {});
  }, []);

  const loadMemories = useCallback(async (targetAgent: string) => {
    setLoading(true);
    try {
      const res = await api.agentMemories(targetAgent, true);
      setMemories(asArray(res.memories));
    } catch (err: unknown) {
      setStatusMsg({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMemories(agentId);
  }, [agentId, loadMemories]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    try {
      await api.upsertAgentMemory(agentId, {
        category: category.trim() || 'general',
        key: memKey.trim(),
        value: memValue.trim(),
        source: 'user',
      });
      setMemKey('');
      setMemValue('');
      setStatusMsg({ type: 'ok', text: `Saved isolated memory for '${agentId}'.` });
      await loadMemories(agentId);
    } catch (err: unknown) {
      setStatusMsg({ type: 'err', text: formatErrorMessage(err) });
    }
  };

  const handleSaveEdit = async (item: AgentMemoryItem) => {
    setStatusMsg(null);
    try {
      await api.updateAgentMemory(agentId, item.id, { value: editValue.trim() });
      setEditingId(null);
      setStatusMsg({ type: 'ok', text: `Updated memory '${item.key}'.` });
      await loadMemories(agentId);
    } catch (err: unknown) {
      setStatusMsg({ type: 'err', text: formatErrorMessage(err) });
    }
  };

  const handleDelete = async (item: AgentMemoryItem) => {
    setStatusMsg(null);
    try {
      await api.deleteAgentMemory(agentId, item.id);
      setStatusMsg({ type: 'ok', text: `Deleted memory '${item.key}'.` });
      await loadMemories(agentId);
    } catch (err: unknown) {
      setStatusMsg({ type: 'err', text: formatErrorMessage(err) });
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      <Card padding="14px 16px">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span className="editorial-kicker">ISOLATED AGENT VAULT</span>
            <select
              aria-label="Select agent memory namespace"
              value={agentId}
              onChange={(e) => setAgentId(e.target.value)}
              style={{ height: '28px', padding: '0 8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '12px', fontWeight: 700 }}
            >
              {agentOptions.map((a) => (
                <option key={a} value={a}>{a}</option>
              ))}
            </select>
            <Badge variant="neutral" size="sm">{memories.length} notes</Badge>
          </div>
          <button type="button" onClick={() => void loadMemories(agentId)} className="editorial-btn" disabled={loading}>
            <RefreshCw size={12} /> RELOAD
          </button>
        </div>

        {statusMsg && (
          <div
            role="alert"
            style={{
              marginTop: '10px',
              padding: '8px 12px',
              borderLeft: `3px solid ${statusMsg.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)'}`,
              background: 'var(--color-paper)',
              color: statusMsg.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
              fontSize: '12px',
            }}
          >
            {statusMsg.text}
          </div>
        )}

        <form onSubmit={handleCreate} style={{ marginTop: '12px', display: 'grid', gridTemplateColumns: '140px 180px 1fr auto', gap: '8px', alignItems: 'center' }}>
          <input
            aria-label="Memory category"
            type="text"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            placeholder="category"
            disabled={!isOperatorOrAdmin}
            style={{ height: '30px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
          />
          <input
            aria-label="Memory key"
            type="text"
            value={memKey}
            onChange={(e) => setMemKey(e.target.value)}
            placeholder="unique key (e.g. boj_focus)"
            disabled={!isOperatorOrAdmin}
            style={{ height: '30px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
          />
          <input
            aria-label="Memory value"
            type="text"
            value={memValue}
            onChange={(e) => setMemValue(e.target.value)}
            placeholder="Curated factual note injected read-only into Block 3 user context..."
            disabled={!isOperatorOrAdmin}
            style={{ height: '30px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
          />
          <button
            type="submit"
            disabled={!isOperatorOrAdmin || !memKey.trim() || !memValue.trim()}
            className="editorial-btn editorial-btn-primary"
            style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', height: '30px' }}
          >
            <Plus size={12} /> ADD NOTE
          </button>
        </form>
      </Card>

      <Card padding="12px">
        {loading ? (
          <div style={{ padding: '20px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>Loading isolated memories...</div>
        ) : memories.length === 0 ? (
          <div style={{ padding: '20px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
            No isolated memory notes stored for <strong>{agentId}</strong> yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {memories.map((item) => (
              <div key={item.id} style={{ padding: '10px 12px', border: '1px solid var(--color-rule)', background: 'var(--color-paper)', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                    <Badge variant="neutral" size="sm">{item.category}</Badge>
                    <strong style={{ fontSize: '12px', color: 'var(--color-ink)' }}>{item.key}</strong>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>({item.source})</span>
                  </div>
                  <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>{fmt.utc(item.updated_at ?? null)}</span>
                    {isOperatorOrAdmin && (
                      <>
                        {editingId === item.id ? (
                          <button type="button" onClick={() => void handleSaveEdit(item)} className="editorial-btn editorial-btn-primary">
                            <Save size={11} /> SAVE
                          </button>
                        ) : (
                          <button
                            type="button"
                            onClick={() => {
                              setEditingId(item.id);
                              setEditValue(item.value);
                            }}
                            className="editorial-btn"
                          >
                            EDIT
                          </button>
                        )}
                        <button
                          type="button"
                          aria-label={`Delete memory ${item.key}`}
                          onClick={() => void handleDelete(item)}
                          className="editorial-btn"
                          style={{ color: 'var(--color-ledger-red)' }}
                        >
                          <Trash2 size={11} />
                        </button>
                      </>
                    )}
                  </div>
                </div>
                {editingId === item.id ? (
                  <textarea
                    aria-label={`Edit value for ${item.key}`}
                    value={editValue}
                    onChange={(e) => setEditValue(e.target.value)}
                    rows={2}
                    style={{ width: '100%', padding: '6px 8px', border: '1px solid var(--color-brass)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
                  />
                ) : (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink)', whiteSpace: 'pre-wrap' }}>{item.value}</div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
};

export const CoreMemoryLayersTab: React.FC = () => {
  const [layers, setLayers] = useState<CoreMemoryLayersResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    api
      .memoryCoreLayers(30)
      .then((res) => {
        setLayers(res);
        setError(null);
      })
      .catch((err: unknown) => {
        setError(formatErrorMessage(err));
      })
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return <Card padding="24px"><div style={{ textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>Loading Core Trading Memory Layers...</div></Card>;
  }
  if (error || !layers) {
    return <Card padding="20px"><div style={{ color: 'var(--color-ledger-red)', fontSize: '12px' }}>{error}</div></Card>;
  }

  const chronicles = asArray(layers.market_chronicle);

  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))', gap: '14px' }}>
      <Card padding="14px 16px" style={{ borderLeft: '3px solid var(--color-brass)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
          <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>Layer 0: {layers.trading_soul.filename}</strong>
          <Badge variant="warn" size="sm"><Lock size={10} /> READ-ONLY IDENTITY</Badge>
        </div>
        <pre style={{ margin: 0, maxHeight: '280px', overflowY: 'auto', whiteSpace: 'pre-wrap', fontSize: '11px', color: 'var(--color-ink-soft)' }}>
          {layers.trading_soul.content || 'TRADING_SOUL.md not configured yet.'}
        </pre>
      </Card>

      <Card padding="14px 16px">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
          <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>Layer 1: {layers.macro_reality.filename}</strong>
          <Badge variant="neutral" size="sm">ACTIVE MACRO REALITY</Badge>
        </div>
        <pre style={{ margin: 0, maxHeight: '280px', overflowY: 'auto', whiteSpace: 'pre-wrap', fontSize: '11px', color: 'var(--color-ink-soft)' }}>
          {layers.macro_reality.content || 'MACRO_REALITY.md not configured yet.'}
        </pre>
      </Card>

      <Card padding="14px 16px" style={{ gridColumn: '1 / -1' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
          <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>Layer 2: Persistent Market Chronicle ({chronicles.length})</strong>
        </div>
        {chronicles.length === 0 ? (
          <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No MarketChronicle entries persisted yet.</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {chronicles.map((c) => (
              <div key={c.id} style={{ padding: '10px 12px', border: '1px solid var(--color-rule)', background: 'var(--color-paper)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                  <strong style={{ fontSize: '12px', color: 'var(--color-ink)' }}>{c.title}</strong>
                  <div style={{ display: 'flex', gap: '6px' }}>
                    <Badge variant="warn" size="sm">{c.severity}</Badge>
                    <Badge variant="neutral" size="sm">{c.category}</Badge>
                  </div>
                </div>
                <div style={{ marginTop: '4px', fontSize: '12px', color: 'var(--color-ink-soft)' }}>{c.summary}</div>
                <div style={{ marginTop: '4px', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  {c.currencies_affected} · {fmt.utc(c.created_at)}
                </div>
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
};
