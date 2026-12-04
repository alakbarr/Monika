// ==============================================================================
// File: src/components/panels/skills/SkillStudioTab.tsx
// Description: Minimalist Skills Studio, Clone, Editor & Compact Consumer Chips
// ==============================================================================

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../../lib/api';
import { asArray, asString, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { AgentGroupItem, SkillCatalogItem, SkillDetailResponse } from '../../../types/openapi';
import { Check, Copy, Plus, Save, Search, Shield, Trash2 } from 'lucide-react';

export const SkillStudioTab: React.FC = () => {
  const { userRole } = useDashboardStore();
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [catalog, setCatalog] = useState<SkillCatalogItem[]>([]);
  const [groups, setGroups] = useState<AgentGroupItem[]>([]);
  const [search, setSearch] = useState('');
  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);
  const [detail, setDetail] = useState<SkillDetailResponse | null>(null);

  const [creating, setCreating] = useState(false);
  const [slugInput, setSlugInput] = useState('');
  const [categoryInput, setCategoryInput] = useState('general');
  const [contentInput, setContentInput] = useState('');
  const [consumersInput, setConsumersInput] = useState<string[]>([]);

  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const selectedSlugRef = useRef<string | null>(selectedSlug);
  const creatingRef = useRef<boolean>(creating);
  selectedSlugRef.current = selectedSlug;
  creatingRef.current = creating;

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    try {
      const [catRes, hierRes] = await Promise.all([api.skillsList(), api.agentsHierarchy()]);
      const items = asArray(catRes.skills);
      setCatalog(items);
      setGroups(asArray(hierRes.groups));
      if (items.length > 0 && !selectedSlugRef.current && !creatingRef.current) {
        setSelectedSlug(items[0].name);
      }
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCatalog();
  }, [loadCatalog]);

  useEffect(() => {
    if (!selectedSlug || creating) return;
    api
      .skillDetail(selectedSlug)
      .then((res) => {
        setDetail(res);
        setContentInput(asString(res.content));
        setCategoryInput(asString(res.category, 'general'));
        setConsumersInput(asArray(res.consumers));
      })
      .catch((err: unknown) => {
        setNotice({ type: 'err', text: formatErrorMessage(err) });
      });
  }, [selectedSlug, creating]);

  const startNewSkill = () => {
    setCreating(true);
    setSelectedSlug(null);
    setDetail(null);
    setSlugInput('');
    setCategoryInput('general');
    setContentInput('# Custom Trading Skill\n\n## When to Use\nDescribe trigger conditions.\n\n## Procedure\n1. Verify deterministic RiskGate invariants.\n');
    setConsumersInput([]);
    setNotice(null);
  };

  const handleCloneProtected = (src: SkillDetailResponse) => {
    setCreating(true);
    setSlugInput(`${src.slug}_custom`);
    setCategoryInput('general');
    setContentInput(asString(src.content));
    setConsumersInput([...asArray(src.consumers)]);
    setDetail(null);
    setSelectedSlug(null);
  };

  const handleSaveSkill = async () => {
    setSaving(true);
    setNotice(null);
    try {
      if (creating) {
        const res = await api.createSkill({
          slug: slugInput.trim(),
          category: categoryInput,
          content: contentInput,
          consumers: consumersInput,
        });
        setCreating(false);
        setSelectedSlug(res.slug);
        setDetail(res);
        setNotice({ type: 'ok', text: `Created runtime skill '${res.slug}'.` });
      } else {
        const target = detail as SkillDetailResponse;
        const res = await api.updateSkill(target.slug, {
          category: categoryInput,
          content: contentInput,
        });
        setDetail(res);
        setNotice({ type: 'ok', text: `Updated runtime skill '${res.slug}'.` });
      }
      await loadCatalog();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setSaving(false);
    }
  };

  const handleSaveConsumers = async (target: SkillDetailResponse) => {
    setSaving(true);
    setNotice(null);
    try {
      const res = await api.updateSkillConsumers(target.slug, consumersInput);
      setNotice({ type: 'ok', text: `Updated consumer bindings for '${res.slug}' (${res.count} agent roles).` });
      await loadCatalog();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (target: SkillDetailResponse) => {
    setSaving(true);
    setNotice(null);
    try {
      await api.deleteSkill(target.slug);
      setDetail(null);
      setSelectedSlug(null);
      setNotice({ type: 'ok', text: `Deleted runtime skill '${target.slug}'.` });
      await loadCatalog();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setSaving(false);
    }
  };

  const toggleConsumer = (role: string) => {
    setConsumersInput((prev) => (prev.includes(role) ? prev.filter((r) => r !== role) : [...prev, role]));
  };

  const filteredCatalog = catalog.filter((s) =>
    !search.trim()
      ? true
      : s.name.toLowerCase().includes(search.toLowerCase()) ||
        asString(s.description).toLowerCase().includes(search.toLowerCase())
  );

  const consumerGroups = groups.filter((g) => !g.is_orchestration);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', height: 'calc(100vh - 236px)', minHeight: '460px' }}>
      {notice && (
        <div
          role="alert"
          style={{
            padding: '10px 14px',
            borderRadius: '8px',
            border: `1px solid ${notice.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
            background: notice.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
            color: notice.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
            fontSize: '12px',
            flexShrink: 0,
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '295px 1fr', gap: '14px', flex: 1, minHeight: 0, overflow: 'hidden' }}>
        {/* Left Skill Directory (flexShrink: 0 prevents clipping/squishing!) */}
        <div className="ws-sidebar-pane">
          <div style={{ display: 'flex', gap: '6px', flexShrink: 0 }}>
            <div className="ws-input-box" style={{ flex: 1, background: 'var(--color-canvas)' }}>
              <Search size={13} color="var(--color-ink-muted)" />
              <input
                aria-label="Filter skills"
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search skills..."
                style={{ width: '100%' }}
              />
            </div>
            {isOperatorOrAdmin && (
              <button
                type="button"
                onClick={startNewSkill}
                className="editorial-btn editorial-btn-primary"
                style={{
                  height: '30px',
                  padding: '0 10px',
                  borderRadius: '8px',
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '4px',
                  fontSize: '12px',
                  fontFamily: 'var(--font-sans)',
                  fontWeight: 600,
                }}
              >
                <Plus size={13} /> New
              </button>
            )}
          </div>

          <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', marginTop: '6px', padding: '0 4px', flexShrink: 0 }}>
            {loading ? 'Loading skills...' : `${filteredCatalog.length} skill(s)`}
          </div>

          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '4px', marginTop: '6px', paddingRight: '2px' }}>
            {filteredCatalog.map((item) => {
              const active = !creating && selectedSlug === item.name;
              return (
                <button
                  key={item.name}
                  type="button"
                  onClick={() => {
                    setCreating(false);
                    setSelectedSlug(item.name);
                  }}
                  className={`ws-sidebar-item${active ? ' ws-sidebar-item--active' : ''}`}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px', width: '100%' }}>
                    <span
                      style={{
                        fontSize: '12.5px',
                        fontWeight: 600,
                        color: 'var(--color-ink)',
                        fontFamily: 'var(--font-mono)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {item.name}
                    </span>
                    <div style={{ display: 'flex', gap: '4px', flexShrink: 0 }}>
                      {item.is_protected && (
                        <span className="ws-pill ws-pill--warn" style={{ fontSize: '10px', padding: '1px 6px' }}>
                          Core
                        </span>
                      )}
                      {item.is_runtime && (
                        <span className="ws-pill ws-pill--gain" style={{ fontSize: '10px', padding: '1px 6px' }}>
                          Runtime
                        </span>
                      )}
                    </div>
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                    {asArray(item.consumers).length > 0 ? `${asArray(item.consumers).length} bound roles` : 'All matching roles'}
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right Editor & Compact Consumer Matrix */}
        <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%' }}>
          <div
            style={{
              padding: '12px 16px',
              borderBottom: '1px solid var(--color-rule-soft)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              flexWrap: 'wrap',
              gap: '8px',
              flexShrink: 0,
            }}
          >
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                <strong style={{ fontSize: '13.5px', color: 'var(--color-ink)', fontFamily: 'var(--font-mono)' }}>
                  {creating ? 'New Custom Skill' : detail?.slug || 'Select a skill'}
                </strong>
                {!creating && detail?.is_protected && (
                  <span className="ws-pill ws-pill--warn">
                    <Shield size={10} /> Core Protected
                  </span>
                )}
              </div>
              {!creating && detail?.is_protected && (
                <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                  Locked by skills-lock.json. Clone to customize, or bind agent consumers below.
                </div>
              )}
            </div>

            <div style={{ display: 'flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap' }}>
              {!creating && detail?.is_protected && isOperatorOrAdmin && (
                <button
                  type="button"
                  onClick={() => handleCloneProtected(detail)}
                  className="editorial-btn editorial-btn--ghost"
                  style={{ height: '28px', padding: '0 10px', borderRadius: '8px', display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '12px', fontFamily: 'var(--font-sans)' }}
                >
                  <Copy size={12} /> Clone to Custom
                </button>
              )}
              {isOperatorOrAdmin && (creating || (detail && !detail.is_protected && detail.is_runtime)) && (
                <button
                  type="button"
                  onClick={() => void handleSaveSkill()}
                  disabled={saving}
                  className="editorial-btn editorial-btn-primary"
                  style={{ height: '28px', padding: '0 11px', borderRadius: '8px', display: 'inline-flex', alignItems: 'center', gap: '5px', fontSize: '12px', fontFamily: 'var(--font-sans)', fontWeight: 600 }}
                >
                  <Save size={12} /> {saving ? 'Saving...' : 'Save Skill'}
                </button>
              )}
              {!creating && detail && isOperatorOrAdmin && (
                <button
                  type="button"
                  onClick={() => void handleSaveConsumers(detail)}
                  disabled={saving}
                  className="editorial-btn editorial-btn-primary"
                  style={{ height: '28px', padding: '0 11px', borderRadius: '8px', fontSize: '12px', fontFamily: 'var(--font-sans)', fontWeight: 600 }}
                >
                  Save Consumers
                </button>
              )}
              {isOperatorOrAdmin && !creating && detail && !detail.is_protected && detail.is_runtime && (
                <button
                  type="button"
                  onClick={() => void handleDelete(detail)}
                  disabled={saving}
                  aria-label="Delete skill"
                  data-tooltip="Delete skill"
                  className="editorial-btn editorial-btn-danger header-icon-btn monika-tooltip monika-tooltip--right"
                >
                  <Trash2 size={13} />
                </button>
              )}
            </div>
          </div>

          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: '14px 16px', display: 'flex', flexDirection: 'column', gap: '14px' }}>
            {creating && (
              <div style={{ display: 'flex', gap: '8px' }}>
                <div className="ws-input-box" style={{ flex: 1 }}>
                  <input
                    aria-label="New skill slug"
                    type="text"
                    value={slugInput}
                    onChange={(e) => setSlugInput(e.target.value)}
                    placeholder="skill-slug-name"
                    style={{ width: '100%', fontFamily: 'var(--font-mono)' }}
                  />
                </div>
                <div className="ws-input-box">
                  <select
                    aria-label="Skill category"
                    value={categoryInput}
                    onChange={(e) => setCategoryInput(e.target.value)}
                    style={{ fontFamily: 'var(--font-mono)', cursor: 'pointer' }}
                  >
                    <option value="general">general</option>
                    <option value="trading">trading</option>
                    <option value="playbooks">playbooks</option>
                  </select>
                </div>
              </div>
            )}

            <textarea
              aria-label="Skill markdown content"
              value={contentInput}
              onChange={(e) => setContentInput(e.target.value)}
              readOnly={!creating && (!detail?.is_runtime || Boolean(detail?.is_protected) || !isOperatorOrAdmin)}
              rows={10}
              style={{
                width: '100%',
                minHeight: '200px',
                padding: '12px',
                borderRadius: '9px',
                border: '1px solid var(--color-rule-soft)',
                background: 'var(--color-well)',
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-mono)',
                fontSize: '12px',
                lineHeight: '1.55',
                outline: 'none',
                resize: 'vertical',
              }}
            />

            {/* Compact Toggle-Chip Consumer Matrix (Replaces oversized 24px checkboxes) */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '6px' }}>
                <strong style={{ fontSize: '12px', color: 'var(--color-ink)' }}>Agent Consumers</strong>
                <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                  {consumersInput.length === 0 ? 'Global domain default' : `${consumersInput.length} explicit roles`}
                </span>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: '8px' }}>
                <div style={{ padding: '9px 11px', borderRadius: '9px', border: '1px solid var(--color-rule-soft)', background: 'var(--color-well)' }}>
                  <div style={{ fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: '6px' }}>
                    Orchestrator
                  </div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px' }}>
                    <label className={`ws-consumer-chip${consumersInput.includes('monika') ? ' ws-consumer-chip--checked' : ''}`}>
                      <input
                        type="checkbox"
                        checked={consumersInput.includes('monika')}
                        disabled={!isOperatorOrAdmin}
                        onChange={() => toggleConsumer('monika')}
                      />
                      {consumersInput.includes('monika') && <Check size={11} aria-hidden="true" />}
                      <span>monika</span>
                    </label>
                  </div>
                </div>

                {consumerGroups.map((grp) => (
                  <div key={grp.group_id} style={{ padding: '9px 11px', borderRadius: '9px', border: '1px solid var(--color-rule-soft)', background: 'var(--color-well)' }}>
                    <div style={{ fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)', textTransform: 'uppercase', letterSpacing: '0.05em', marginBottom: '6px' }}>
                      {grp.label}
                    </div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px' }}>
                      {[grp.lead, ...asArray(grp.subagents)].map((m) => {
                        const checked = consumersInput.includes(m.role);
                        return (
                          <label key={m.role} className={`ws-consumer-chip${checked ? ' ws-consumer-chip--checked' : ''}`}>
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={!isOperatorOrAdmin}
                              onChange={() => toggleConsumer(m.role)}
                            />
                            {checked && <Check size={11} aria-hidden="true" />}
                            <span>{m.role}</span>
                          </label>
                        );
                      })}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
