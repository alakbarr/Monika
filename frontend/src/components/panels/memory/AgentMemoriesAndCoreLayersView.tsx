// ==============================================================================
// File: src/components/panels/memory/AgentMemoriesAndCoreLayersView.tsx
// Description: Per-Agent Isolated Memories CRUD & Full-Width Core Memory Layers
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { MarkdownRenderer } from '../../ui/MarkdownRenderer';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, asString, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { AgentMemoryItem, CoreMemoryLayersResponse } from '../../../types/openapi';
import { Edit3, Lock, Plus, RefreshCw, Save, Trash2 } from 'lucide-react';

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
      <div className="ws-surface" style={{ padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: '12px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>Agent</span>
            <div className="ws-input-box">
              <select
                aria-label="Select agent memory namespace"
                value={agentId}
                onChange={(e) => setAgentId(e.target.value)}
                style={{ fontFamily: 'var(--font-mono)', fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}
              >
                {agentOptions.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </div>
            <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
              {memories.length} notes
            </span>
          </div>

          <button
            type="button"
            onClick={() => void loadMemories(agentId)}
            disabled={loading}
            aria-label="Reload agent notes"
            data-tooltip="Reload agent notes"
            className="editorial-btn header-icon-btn monika-tooltip monika-tooltip--right"
          >
            <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
          </button>
        </div>

        {statusMsg && (
          <div
            role="alert"
            style={{
              padding: '8px 12px',
              borderRadius: '8px',
              border: `1px solid ${statusMsg.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
              background: statusMsg.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
              color: statusMsg.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
              fontSize: '12px',
            }}
          >
            {statusMsg.text}
          </div>
        )}

        <form
          onSubmit={handleCreate}
          style={{ display: 'grid', gridTemplateColumns: '140px 180px 1fr auto', gap: '8px', alignItems: 'center' }}
        >
          <div className="ws-input-box">
            <input
              aria-label="Memory category"
              type="text"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              placeholder="Category"
              disabled={!isOperatorOrAdmin}
              style={{ width: '100%' }}
            />
          </div>
          <div className="ws-input-box">
            <input
              aria-label="Memory key"
              type="text"
              value={memKey}
              onChange={(e) => setMemKey(e.target.value)}
              placeholder="Key (e.g. boj_focus)"
              disabled={!isOperatorOrAdmin}
              style={{ width: '100%' }}
            />
          </div>
          <div className="ws-input-box">
            <input
              aria-label="Memory value"
              type="text"
              value={memValue}
              onChange={(e) => setMemValue(e.target.value)}
              placeholder="Curated factual note for this agent..."
              disabled={!isOperatorOrAdmin}
              style={{ width: '100%' }}
            />
          </div>
          <button
            type="submit"
            disabled={!isOperatorOrAdmin || !memKey.trim() || !memValue.trim()}
            className="editorial-btn editorial-btn-primary"
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '5px',
              height: '30px',
              padding: '0 12px',
              borderRadius: '8px',
              fontFamily: 'var(--font-sans)',
              fontSize: '12px',
              fontWeight: 600,
            }}
          >
            <Plus size={13} /> Add Note
          </button>
        </form>
      </div>

      <div className="ws-surface" style={{ padding: '14px 16px' }}>
        {loading ? (
          <div style={{ padding: '24px', textAlign: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
            Loading isolated memories...
          </div>
        ) : memories.length === 0 ? (
          <div style={{ padding: '28px', textAlign: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
            No isolated memory notes stored for <strong style={{ color: 'var(--color-ink)' }}>{agentId}</strong> yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {memories.map((item) => (
              <div
                key={item.id}
                style={{
                  padding: '11px 14px',
                  borderRadius: '9px',
                  border: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-well)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '6px',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '7px' }}>
                    <span className="ws-pill">{item.category}</span>
                    <strong style={{ fontSize: '12.5px', color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                      {item.key}
                    </strong>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>({item.source})</span>
                  </div>
                  <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
                    <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                      {fmt.utc(item.updated_at ?? null)}
                    </span>
                    {isOperatorOrAdmin && (
                      <>
                        {editingId === item.id ? (
                          <button
                            type="button"
                            aria-label={`Save memory ${item.key}`}
                            data-tooltip="Save note"
                            onClick={() => void handleSaveEdit(item)}
                            className="editorial-btn editorial-btn-primary header-icon-btn monika-tooltip"
                          >
                            <Save size={12} />
                          </button>
                        ) : (
                          <button
                            type="button"
                            aria-label={`Edit memory ${item.key}`}
                            data-tooltip="Edit note"
                            onClick={() => {
                              setEditingId(item.id);
                              setEditValue(item.value);
                            }}
                            className="editorial-btn header-icon-btn monika-tooltip"
                          >
                            <Edit3 size={12} />
                          </button>
                        )}
                        <button
                          type="button"
                          aria-label={`Delete memory ${item.key}`}
                          data-tooltip="Delete note"
                          onClick={() => void handleDelete(item)}
                          className="editorial-btn editorial-btn-danger header-icon-btn monika-tooltip monika-tooltip--right"
                        >
                          <Trash2 size={12} />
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
                    style={{
                      width: '100%',
                      padding: '8px 10px',
                      borderRadius: '8px',
                      border: '1px solid var(--color-rule-strong)',
                      background: 'var(--color-canvas)',
                      color: 'var(--color-ink)',
                      fontSize: '12.5px',
                      fontFamily: 'var(--font-sans)',
                      outline: 'none',
                    }}
                  />
                ) : (
                  <div style={{ fontSize: '13px', color: 'var(--color-ink)', lineHeight: '1.55', whiteSpace: 'pre-wrap' }}>
                    {item.value}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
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
    return (
      <div className="ws-surface" style={{ padding: '28px', textAlign: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
        Loading core memory layers...
      </div>
    );
  }
  if (error || !layers) {
    return (
      <div className="ws-surface" style={{ padding: '20px', color: 'var(--color-loss)', fontSize: '12.5px' }}>
        {error}
      </div>
    );
  }

  const chronicles = asArray(layers.market_chronicle);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      {/* Full-Width 50/50 Grid with Rendered Markdown */}
      <div className="ws-core-grid">
        <div className="ws-surface" style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <strong style={{ fontSize: '13.5px', color: 'var(--color-ink)' }}>
              Layer 0 · {layers.trading_soul.filename}
            </strong>
            <span className="ws-pill ws-pill--warn">
              <Lock size={10} /> Read-only
            </span>
          </div>
          <div style={{ maxHeight: '300px', overflowY: 'auto', fontSize: '12.5px', lineHeight: '1.65', color: 'var(--color-ink-secondary)', paddingRight: '6px' }}>
            <MarkdownRenderer content={layers.trading_soul.content || 'TRADING_SOUL.md not configured yet.'} />
          </div>
        </div>

        <div className="ws-surface" style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
            <strong style={{ fontSize: '13.5px', color: 'var(--color-ink)' }}>
              Layer 1 · {layers.macro_reality.filename}
            </strong>
            <span className="ws-pill ws-pill--gain">Active</span>
          </div>
          <div style={{ maxHeight: '300px', overflowY: 'auto', fontSize: '12.5px', lineHeight: '1.65', color: 'var(--color-ink-secondary)', paddingRight: '6px' }}>
            <MarkdownRenderer content={layers.macro_reality.content || 'MACRO_REALITY.md not configured yet.'} />
          </div>
        </div>
      </div>

      {/* Layer 2: Market Chronicle */}
      <div className="ws-surface" style={{ padding: '16px 18px', display: 'flex', flexDirection: 'column', gap: '10px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <strong style={{ fontSize: '13.5px', color: 'var(--color-ink)' }}>Layer 2 · Market Chronicle</strong>
          <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
            {chronicles.length} entries
          </span>
        </div>

        {chronicles.length === 0 ? (
          <div style={{ fontSize: '12.5px', color: 'var(--color-ink-muted)', padding: '12px 0' }}>
            No MarketChronicle entries persisted yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {chronicles.map((c) => {
              const titleNorm = asString(c.title).trim().toLowerCase();
              const summaryNorm = asString(c.summary).trim().toLowerCase();
              const showSummary = Boolean(summaryNorm && summaryNorm !== titleNorm);
              return (
                <div
                  key={c.id}
                  style={{
                    padding: '11px 14px',
                    borderRadius: '9px',
                    border: '1px solid var(--color-rule-soft)',
                    background: 'var(--color-well)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '10px', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '12.5px', color: 'var(--color-ink)', lineHeight: '1.45', flex: 1 }}>
                      {c.title}
                    </strong>
                    <div style={{ display: 'flex', gap: '5px', flexShrink: 0 }}>
                      <span className={`ws-pill ${String(c.severity).toLowerCase() === 'critical' ? 'ws-pill--loss' : 'ws-pill--warn'}`}>
                        {c.severity}
                      </span>
                      <span className="ws-pill">{c.category}</span>
                    </div>
                  </div>
                  {showSummary && (
                    <div style={{ marginTop: '5px', fontSize: '12.5px', lineHeight: '1.55', color: 'var(--color-ink-secondary)' }}>
                      {c.summary}
                    </div>
                  )}
                  <div style={{ marginTop: '5px', fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                    {c.currencies_affected} · {fmt.utc(c.created_at)}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
