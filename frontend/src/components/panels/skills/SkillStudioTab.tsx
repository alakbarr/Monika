// ==============================================================================
// File: src/components/panels/skills/SkillStudioTab.tsx
// Description: Dynamic Skills CRUD, Clone, Linter & Agent Consumer Matrix
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { api } from '../../../lib/api';
import { asArray, asString, formatErrorMessage } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type { AgentGroupItem, SkillCatalogItem, SkillDetailResponse } from '../../../types/openapi';
import { Copy, Plus, Save, Shield, Trash2, Users } from 'lucide-react';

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

  const loadCatalog = useCallback(async () => {
    setLoading(true);
    try {
      const [catRes, hierRes] = await Promise.all([api.skillsList(), api.agentsHierarchy()]);
      const items = asArray(catRes.skills);
      setCatalog(items);
      setGroups(asArray(hierRes.groups));
      if (items.length > 0 && !selectedSlug && !creating) {
        setSelectedSlug(items[0].name);
      }
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoading(false);
    }
  }, [selectedSlug, creating]);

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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
      {notice && (
        <div
          role="alert"
          style={{
            padding: '10px 14px',
            borderLeft: `3px solid ${notice.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)'}`,
            background: 'var(--color-paper-raised)',
            color: notice.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
            fontSize: '12px',
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '300px 1fr', gap: '14px' }}>
        {/* Left Skill Directory */}
        <Card padding="12px" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <div style={{ display: 'flex', gap: '6px' }}>
            <input
              aria-label="Filter skills"
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search skills..."
              style={{ flex: 1, height: '28px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '11px' }}
            />
            {isOperatorOrAdmin && (
              <button type="button" onClick={startNewSkill} className="editorial-btn editorial-btn-primary" style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
                <Plus size={12} /> NEW
              </button>
            )}
          </div>
          <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
            {loading ? 'Loading skills...' : `${filteredCatalog.length} skill(s)`}
          </div>
          <div style={{ maxHeight: '520px', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '5px' }}>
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
                  style={{
                    textAlign: 'left',
                    padding: '8px 10px',
                    border: active ? '1px solid var(--color-brass)' : '1px solid var(--color-rule)',
                    borderLeft: active ? '3px solid var(--color-brass)' : '1px solid var(--color-rule)',
                    background: active ? 'var(--color-paper)' : 'var(--color-paper-raised)',
                    cursor: 'pointer',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '4px' }}>
                    <strong style={{ fontSize: '12px', color: 'var(--color-ink)' }}>{item.name}</strong>
                    <div style={{ display: 'flex', gap: '4px' }}>
                      {item.is_protected && <Badge variant="warn" size="sm">CORE</Badge>}
                      {item.is_runtime && <Badge variant="active" size="sm">RUNTIME</Badge>}
                    </div>
                  </div>
                  <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>
                    {asArray(item.consumers).length > 0 ? `${asArray(item.consumers).length} bound roles` : 'All matching roles'}
                  </div>
                </button>
              );
            })}
          </div>
        </Card>

        {/* Right Editor & Consumer Matrix */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <Card padding="14px 16px">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px', marginBottom: '10px' }}>
              <div>
                <span className="editorial-kicker">{creating ? 'CREATE RUNTIME SKILL' : 'SKILL MARKDOWN STUDIO'}</span>
                <div style={{ fontSize: '14px', fontWeight: 700, color: 'var(--color-ink)' }}>
                  {creating ? 'New Custom Skill (runtime_skills/)' : detail?.slug || 'Select a skill'}
                </div>
              </div>
              <div style={{ display: 'flex', gap: '6px' }}>
                {!creating && detail?.is_protected && isOperatorOrAdmin && (
                  <button type="button" onClick={() => handleCloneProtected(detail)} className="editorial-btn">
                    <Copy size={12} /> CLONE TO CUSTOM
                  </button>
                )}
                {isOperatorOrAdmin && (creating || (detail && !detail.is_protected && detail.is_runtime)) && (
                  <button type="button" onClick={() => void handleSaveSkill()} disabled={saving} className="editorial-btn editorial-btn-primary">
                    <Save size={12} /> {saving ? 'SAVING...' : 'SAVE SKILL'}
                  </button>
                )}
                {isOperatorOrAdmin && !creating && detail && !detail.is_protected && detail.is_runtime && (
                  <button
                    type="button"
                    onClick={() => void handleDelete(detail)}
                    disabled={saving}
                    className="editorial-btn"
                    style={{ color: 'var(--color-ledger-red)' }}
                  >
                    <Trash2 size={12} /> DELETE
                  </button>
                )}
              </div>
            </div>

            {creating && (
              <div style={{ display: 'flex', gap: '8px', marginBottom: '10px' }}>
                <input
                  aria-label="New skill slug"
                  type="text"
                  value={slugInput}
                  onChange={(e) => setSlugInput(e.target.value)}
                  placeholder="skill-slug-name"
                  style={{ flex: 1, height: '30px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
                />
                <select
                  aria-label="Skill category"
                  value={categoryInput}
                  onChange={(e) => setCategoryInput(e.target.value)}
                  style={{ height: '30px', padding: '0 8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper-raised)', color: 'var(--color-ink)', fontSize: '12px' }}
                >
                  <option value="general">general</option>
                  <option value="trading">trading</option>
                  <option value="playbooks">playbooks</option>
                </select>
              </div>
            )}

            {!creating && detail?.is_protected && (
              <div style={{ marginBottom: '8px', fontSize: '11px', color: 'var(--color-ink-muted)', display: 'flex', alignItems: 'center', gap: '6px' }}>
                <Shield size={12} /> Protected core skill (locked by skills-lock.json). Clone it to customize, or assign consumers below.
              </div>
            )}

            <textarea
              aria-label="Skill markdown content"
              value={contentInput}
              onChange={(e) => setContentInput(e.target.value)}
              readOnly={!creating && (!detail?.is_runtime || Boolean(detail?.is_protected) || !isOperatorOrAdmin)}
              rows={12}
              style={{
                width: '100%',
                padding: '10px',
                border: '1px solid var(--color-rule)',
                background: 'var(--color-paper)',
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-precision)',
                fontSize: '12px',
              }}
            />
          </Card>

          {/* Agent Consumer Matrix */}
          <Card padding="14px 16px">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                <Users size={13} />
                <strong style={{ fontSize: '12px', color: 'var(--color-ink)' }}>
                  AGENT CONSUMERS ({consumersInput.length === 0 ? 'GLOBAL DOMAIN DEFAULT' : `${consumersInput.length} EXPLICIT ROLES`})
                </strong>
              </div>
              {!creating && detail && isOperatorOrAdmin && (
                <button type="button" onClick={() => void handleSaveConsumers(detail)} disabled={saving} className="editorial-btn editorial-btn-primary">
                  SAVE CONSUMERS
                </button>
              )}
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '10px' }}>
              <div style={{ padding: '8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper)' }}>
                <div className="editorial-kicker" style={{ marginBottom: '6px' }}>ORCHESTRATOR</div>
                <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={consumersInput.includes('monika')}
                    disabled={!isOperatorOrAdmin}
                    onChange={() => toggleConsumer('monika')}
                  />
                  <span>monika</span>
                </label>
              </div>
              {consumerGroups.map((grp) => (
                <div key={grp.group_id} style={{ padding: '8px', border: '1px solid var(--color-rule)', background: 'var(--color-paper)' }}>
                  <div className="editorial-kicker" style={{ marginBottom: '6px' }}>{grp.label}</div>
                  {[grp.lead, ...asArray(grp.subagents)].map((m) => (
                    <label key={m.role} style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '11px', cursor: 'pointer', marginBottom: '3px' }}>
                      <input
                        type="checkbox"
                        checked={consumersInput.includes(m.role)}
                        disabled={!isOperatorOrAdmin}
                        onChange={() => toggleConsumer(m.role)}
                      />
                      <span>{m.role}</span>
                    </label>
                  ))}
                </div>
              ))}
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
};
