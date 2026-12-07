// ==============================================================================
// File: src/components/panels/SubAgentsWorkspace.tsx
// Description: Workspace I — Minimalist Sub-Agents Rooms, Reports & Model Drawer
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../lib/api';
import { fmt } from '../../lib/formatters';
import { asArray, formatErrorMessage } from '../../lib/safeCollection';
import { useDashboardStore } from '../../store/dashboardStore';
import type {
  AgentGroupItem,
  AgentGroupMessageItem,
  AgentRoleMetaItem,
  AgentTaskReportItem,
  ModelCatalogEntryItem,
} from '../../types/openapi';
import { AutonomousMissionsTab } from './AutonomousMissionsTab';
import {
  ChevronDown,
  ChevronRight,
  PauseOctagon,
  RefreshCw,
  Send,
  ShieldAlert,
  SlidersHorizontal,
  Zap,
} from 'lucide-react';

export const SubAgentsWorkspace: React.FC = () => {
  const { userRole } = useDashboardStore();
  const isAdmin = userRole === 'admin';
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [workspaceTab, setWorkspaceTab] = useState<'agents' | 'missions'>('agents');
  const [groups, setGroups] = useState<AgentGroupItem[]>([]);
  const [criticalLocked, setCriticalLocked] = useState(false);
  const [criticalReason, setCriticalReason] = useState<string | null>(null);
  const [models, setModels] = useState<ModelCatalogEntryItem[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<string>('orchestration');
  const [viewMode, setViewMode] = useState<'feed' | 'reports'>('feed');
  const [modelsOpen, setModelsOpen] = useState(false);
  const [interruptOpen, setInterruptOpen] = useState(false);

  const [messages, setMessages] = useState<AgentGroupMessageItem[]>([]);
  const [reports, setReports] = useState<AgentTaskReportItem[]>([]);
  const [targetRole, setTargetRole] = useState<string>('monika');
  const [inputText, setInputText] = useState('');
  const [interruptReason, setInterruptReason] = useState('');

  const [loadingHierarchy, setLoadingHierarchy] = useState(false);
  const [loadingRoom, setLoadingRoom] = useState(false);
  const [sending, setSending] = useState(false);
  const [savingRole, setSavingRole] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const loadHierarchyAndModels = useCallback(async () => {
    setLoadingHierarchy(true);
    try {
      const [hier, cat] = await Promise.all([api.agentsHierarchy(), api.configModels()]);
      setGroups(asArray(hier.groups));
      setCriticalLocked(Boolean(hier.critical_execution_locked));
      setCriticalReason(hier.critical_reason ?? null);
      setModels(asArray(cat.models));
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoadingHierarchy(false);
    }
  }, []);

  const loadRoomData = useCallback(async (groupId: string) => {
    setLoadingRoom(true);
    try {
      const [msgRes, repRes] = await Promise.all([
        api.agentGroupMessages(groupId, 100),
        api.agentGroupReports(groupId, 50),
      ]);
      setMessages(asArray(msgRes.messages));
      setReports(asArray(repRes.reports));
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoadingRoom(false);
    }
  }, []);

  useEffect(() => {
    void loadHierarchyAndModels();
    const onCatalogEvent = () => {
      void loadHierarchyAndModels();
    };
    window.addEventListener('monika:catalog-updated', onCatalogEvent);
    return () => window.removeEventListener('monika:catalog-updated', onCatalogEvent);
  }, [loadHierarchyAndModels]);

  const activeGroup = groups.find((g) => g.group_id === selectedGroupId) ?? groups[0];
  const activeGroupId = activeGroup?.group_id;
  const activeLeadRole = activeGroup?.lead.role;

  useEffect(() => {
    if (!activeGroupId || !activeLeadRole) return;
    setTargetRole(activeLeadRole);
    setInterruptOpen(false);
    void loadRoomData(activeGroupId);
  }, [activeGroupId, activeLeadRole, loadRoomData]);

  const allMembers: AgentRoleMetaItem[] = activeGroup ? [activeGroup.lead, ...asArray(activeGroup.subagents)] : [];
  const selectedMember = allMembers.find((m) => m.role === targetRole);
  const isTargetFastReflex = Boolean(selectedMember?.is_fast_reflex);

  const handleModelChange = async (member: AgentRoleMetaItem, newModel: string) => {
    setSavingRole(member.role);
    setNotice(null);
    try {
      const res = await api.patchTaskRole(member.effective_config_role, {
        primary: newModel,
        reason: `Inline model update for ${member.role} from Sub-Agents workspace`,
      });
      setNotice({ type: 'ok', text: `Synced ${res.role} → ${newModel} (live across Chat & Settings)` });
      await loadHierarchyAndModels();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setSavingRole(null);
    }
  };

  const handleSendChat = async (e: React.FormEvent) => {
    e.preventDefault();
    setSending(true);
    setNotice(null);
    try {
      const res = await api.sendAgentGroupChat(activeGroup.group_id, {
        content: inputText.trim(),
        target_role: targetRole,
        sender_role: 'user',
      });
      setMessages((prev) => [...prev, res.user_message, res.agent_message]);
      setInputText('');
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setSending(false);
    }
  };

  const handleInterrupt = async () => {
    setNotice(null);
    try {
      const res = await api.interruptAgentGroup(
        activeGroup.group_id,
        interruptReason.trim() || `Operator cooperative interrupt on ${activeGroup.label}`
      );
      setMessages((prev) => [...prev, res.message]);
      setInterruptReason('');
      setInterruptOpen(false);
      setNotice({ type: 'ok', text: `Cooperative interrupt issued for ${activeGroup.label}` });
      await loadHierarchyAndModels();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', height: 'calc(100vh - 188px)', minHeight: '460px' }}>
      <div className="ws-seg-group" role="tablist" aria-label="Workspace mode" style={{ alignSelf: 'flex-start', flexShrink: 0 }}>
        <button
          type="button"
          role="tab"
          aria-selected={workspaceTab === 'agents'}
          onClick={() => setWorkspaceTab('agents')}
          className={`ws-seg-btn${workspaceTab === 'agents' ? ' ws-seg-btn--active' : ''}`}
        >
          Sub-Agents
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={workspaceTab === 'missions'}
          onClick={() => setWorkspaceTab('missions')}
          className={`ws-seg-btn${workspaceTab === 'missions' ? ' ws-seg-btn--active' : ''}`}
        >
          Autonomous Missions
        </button>
      </div>

      {workspaceTab === 'missions' ? (
        <AutonomousMissionsTab />
      ) : (
        <>
      {/* Slim Minimalist Toolbar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px', flexShrink: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            {groups.length} Agent Rooms
          </span>
          {criticalLocked && (
            <span className="ws-pill ws-pill--loss">
              <ShieldAlert size={11} /> Execution Locked ({criticalReason})
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={() => void loadHierarchyAndModels()}
          disabled={loadingHierarchy}
          aria-label="Refresh rooms"
          data-tooltip="Refresh hierarchy & models"
          className="editorial-btn header-icon-btn monika-tooltip monika-tooltip--right"
        >
          <RefreshCw size={13} className={loadingHierarchy ? 'spin-anim' : ''} />
        </button>
      </div>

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
            fontFamily: 'var(--font-sans)',
            flexShrink: 0,
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '270px 1fr', gap: '14px', flex: 1, minHeight: 0, overflow: 'hidden' }}>
        {/* Left Sidebar: Uniform Full-Width Agent Rooms */}
        <div className="ws-sidebar-pane">
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '4px', paddingRight: '2px' }}>
            {groups.map((grp) => {
              const isSelected = grp.group_id === activeGroup?.group_id;
              return (
                <button
                  key={grp.group_id}
                  type="button"
                  onClick={() => setSelectedGroupId(grp.group_id)}
                  className={`ws-sidebar-item${isSelected ? ' ws-sidebar-item--active' : ''}`}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px', width: '100%' }}>
                    <span
                      style={{
                        fontSize: '12.5px',
                        fontWeight: 600,
                        color: 'var(--color-ink)',
                        fontFamily: 'var(--font-sans)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {grp.label}
                    </span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '5px', flexShrink: 0 }}>
                      {grp.interrupted && <span className="ws-pill ws-pill--warn" style={{ fontSize: '10px', padding: '1px 5px' }}>INT</span>}
                      <span style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                        {grp.report_count}
                      </span>
                    </div>
                  </div>
                  <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', width: '100%' }}>
                    {grp.lead.role} · {asArray(grp.subagents).length} sub
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right Room Detail */}
        <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column', minHeight: 0, height: '100%' }}>
          {activeGroup ? (
            <>
              <div
                style={{
                  padding: '12px 16px',
                  borderBottom: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-canvas)',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '12px',
                  flexWrap: 'wrap',
                  flexShrink: 0,
                }}
              >
                <div style={{ minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '14px', color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>
                      {activeGroup.label}
                    </strong>
                    <span className={`ws-pill${activeGroup.is_orchestration ? ' ws-pill--gain' : ''}`}>
                      {activeGroup.is_orchestration ? 'Monika + 7 Leads' : `Lead: ${activeGroup.lead.role}`}
                    </span>
                  </div>
                  <p style={{ margin: '2px 0 0 0', fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-sans)' }}>
                    {activeGroup.description}
                  </p>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    aria-expanded={modelsOpen}
                    onClick={() => setModelsOpen((v) => !v)}
                    className="editorial-btn editorial-btn--ghost"
                    style={{
                      height: '30px',
                      padding: '0 10px',
                      borderRadius: '8px',
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '5px',
                      fontSize: '12px',
                      fontFamily: 'var(--font-sans)',
                      fontWeight: 500,
                    }}
                  >
                    <SlidersHorizontal size={12} />
                    <span>Models ({allMembers.length})</span>
                    {modelsOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  </button>

                  <div className="ws-seg-group" role="group" aria-label="Room view mode">
                    <button
                      type="button"
                      onClick={() => setViewMode('feed')}
                      className={`ws-seg-btn${viewMode === 'feed' ? ' ws-seg-btn--active' : ''}`}
                    >
                      Feed ({messages.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setViewMode('reports')}
                      className={`ws-seg-btn${viewMode === 'reports' ? ' ws-seg-btn--active' : ''}`}
                    >
                      Reports ({reports.length})
                    </button>
                  </div>
                </div>
              </div>

              {/* Collapsible Compact Aligned Model Grid */}
              {modelsOpen && (
                <div
                  style={{
                    padding: '10px 16px',
                    background: 'var(--color-well)',
                    borderBottom: '1px solid var(--color-rule-soft)',
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fill, minmax(250px, 1fr))',
                    gap: '6px',
                    maxHeight: '180px',
                    overflowY: 'auto',
                    flexShrink: 0,
                  }}
                >
                  {allMembers.map((member) => (
                    <div
                      key={member.role}
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: '8px',
                        padding: '4px 9px',
                        borderRadius: '8px',
                        border: '1px solid var(--color-rule-soft)',
                        background: 'var(--color-canvas)',
                        fontSize: '11px',
                      }}
                    >
                      <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', minWidth: 0 }}>
                        <span
                          style={{
                            fontWeight: 600,
                            color: 'var(--color-ink)',
                            fontFamily: 'var(--font-mono)',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                        >
                          {member.role}
                        </span>
                        {member.is_fast_reflex && (
                          <span
                            className="ws-pill ws-pill--warn"
                            title="Sub-100ms FAST-REFLEX classifier: model configurable, free-form chat disabled"
                            style={{ fontSize: '9.5px', padding: '0 5px' }}
                          >
                            <Zap size={9} /> FAST-REFLEX
                          </span>
                        )}
                      </div>
                      <select
                        aria-label={`Model for ${member.role}`}
                        value={member.primary_model || ''}
                        disabled={!isAdmin || savingRole === member.role}
                        onChange={(e) => void handleModelChange(member, e.target.value)}
                        style={{
                          maxWidth: '148px',
                          height: '24px',
                          fontSize: '11px',
                          background: 'transparent',
                          border: 'none',
                          color: 'var(--color-ink-secondary)',
                          fontFamily: 'var(--font-mono)',
                          outline: 'none',
                          cursor: 'pointer',
                        }}
                      >
                        {member.primary_model && !models.some((m) => m.model_id === member.primary_model) && (
                          <option value={member.primary_model}>{member.primary_model}</option>
                        )}
                        {models.map((m) => (
                          <option key={m.model_id} value={m.model_id}>
                            {m.model_id}
                          </option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
              )}

              {/* Timeline Body */}
              <div
                className="telegraph-viewport"
                style={{
                  flex: 1,
                  minHeight: 0,
                  overflowY: 'auto',
                  padding: '18px 20px',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '12px',
                }}
              >
                {loadingRoom && (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', textAlign: 'center', padding: '24px' }}>
                    Loading room timeline...
                  </div>
                )}

                {!loadingRoom && viewMode === 'feed' && messages.length === 0 && (
                  <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
                    No messages or reports recorded in {activeGroup.label} yet.
                  </div>
                )}

                {!loadingRoom &&
                  viewMode === 'feed' &&
                  messages.map((m) => {
                    const isUser = m.sender_role === 'user';
                    const isInterrupt = m.message_type === 'interrupt';
                    return (
                      <div
                        key={m.id}
                        style={{
                          display: 'flex',
                          flexDirection: 'column',
                          alignItems: isUser ? 'flex-end' : 'flex-start',
                          gap: '4px',
                        }}
                      >
                        <div style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', display: 'flex', gap: '8px' }}>
                          <span>
                            {m.sender_role}
                            {m.target_role ? ` → ${m.target_role}` : ''}
                          </span>
                          <span>{fmt.utc(m.created_at)}</span>
                        </div>
                        <div
                          style={{
                            maxWidth: isUser ? '76%' : '88%',
                            padding: '10px 14px',
                            borderRadius: isUser ? '16px 16px 4px 16px' : '10px',
                            border: isInterrupt
                              ? '1px solid var(--color-loss-border)'
                              : '1px solid var(--color-rule-soft)',
                            background: isInterrupt
                              ? 'var(--color-loss-bg)'
                              : isUser
                                ? 'var(--color-well)'
                                : 'var(--color-canvas)',
                            color: isInterrupt ? 'var(--color-loss)' : 'var(--color-ink)',
                            fontSize: '13px',
                            lineHeight: '1.6',
                            fontFamily: 'var(--font-sans)',
                            whiteSpace: 'pre-wrap',
                            wordBreak: 'break-word',
                          }}
                        >
                          {m.content}
                        </div>
                      </div>
                    );
                  })}

                {!loadingRoom && viewMode === 'reports' && reports.length === 0 && (
                  <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
                    No scheduled completion reports emitted for {activeGroup.label} yet.
                  </div>
                )}

                {!loadingRoom &&
                  viewMode === 'reports' &&
                  reports.map((r) => (
                    <div
                      key={r.id}
                      style={{
                        padding: '13px 16px',
                        borderRadius: '10px',
                        border: '1px solid var(--color-rule-soft)',
                        background: 'var(--color-canvas)',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
                        <strong style={{ fontSize: '13.5px', color: 'var(--color-ink)', fontFamily: 'var(--font-sans)' }}>{r.title}</strong>
                        <span className="ws-pill ws-pill--gain">{r.status}</span>
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '6px', fontFamily: 'var(--font-mono)' }}>
                        {r.agent_role} {r.symbol ? `· ${r.symbol}` : ''} · {fmt.utc(r.created_at)}
                      </div>
                      <div style={{ fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: '1.6', fontFamily: 'var(--font-sans)', whiteSpace: 'pre-wrap' }}>
                        {r.summary}
                      </div>
                    </div>
                  ))}
              </div>

              {/* Unified Chat-Style Composer + Collapsible Cooperative Interrupt */}
              <div
                style={{
                  padding: '10px 14px',
                  borderTop: '1px solid var(--color-rule-soft)',
                  background: 'var(--color-canvas)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '8px',
                  flexShrink: 0,
                }}
              >
                {interruptOpen && !criticalLocked && (
                  <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                    <input
                      type="text"
                      value={interruptReason}
                      onChange={(e) => setInterruptReason(e.target.value)}
                      disabled={!isOperatorOrAdmin}
                      placeholder="Optional interrupt reason (takes effect at next LLM stage boundary)..."
                      style={{
                        flex: 1,
                        height: '30px',
                        padding: '0 10px',
                        borderRadius: '8px',
                        border: '1px solid var(--color-loss-border)',
                        background: 'var(--color-loss-bg)',
                        color: 'var(--color-ink)',
                        fontSize: '12px',
                        outline: 'none',
                      }}
                    />
                    <button
                      type="button"
                      onClick={() => void handleInterrupt()}
                      disabled={!isOperatorOrAdmin}
                      className="editorial-btn editorial-btn-danger"
                      style={{ height: '30px', padding: '0 12px', borderRadius: '8px', fontSize: '11.5px', fontFamily: 'var(--font-sans)', fontWeight: 600 }}
                    >
                      Confirm Interrupt
                    </button>
                  </div>
                )}

                <form
                  onSubmit={handleSendChat}
                  style={{
                    display: 'flex',
                    gap: '8px',
                    alignItems: 'center',
                    padding: '6px 8px 6px 10px',
                    borderRadius: '12px',
                    background: 'var(--color-well)',
                    border: '1px solid var(--color-rule)',
                  }}
                >
                  <select
                    aria-label="Target agent"
                    value={targetRole}
                    onChange={(e) => setTargetRole(e.target.value)}
                    style={{
                      height: '28px',
                      fontSize: '11.5px',
                      background: 'var(--color-canvas)',
                      border: '1px solid var(--color-rule-soft)',
                      borderRadius: '7px',
                      color: 'var(--color-ink)',
                      fontFamily: 'var(--font-mono)',
                      padding: '0 7px',
                      outline: 'none',
                    }}
                  >
                    {allMembers.map((m) => (
                      <option key={m.role} value={m.role}>
                        {m.role}
                        {m.is_fast_reflex ? ' [FAST-REFLEX · NO CHAT]' : ''}
                      </option>
                    ))}
                  </select>

                  <input
                    type="text"
                    value={inputText}
                    onChange={(e) => setInputText(e.target.value)}
                    disabled={!isOperatorOrAdmin || isTargetFastReflex || sending}
                    placeholder={
                      isTargetFastReflex
                        ? 'FAST-REFLEX classifier does not accept free-form chat (configure model above)'
                        : `Message ${targetRole} in ${activeGroup.label}...`
                    }
                    style={{
                      flex: 1,
                      minWidth: '160px',
                      height: '30px',
                      padding: '0 4px',
                      background: 'transparent',
                      border: 'none',
                      color: 'var(--color-ink)',
                      fontSize: '13px',
                      fontFamily: 'var(--font-sans)',
                      outline: 'none',
                    }}
                  />

                  <button
                    type="button"
                    onClick={() => setInterruptOpen((v) => !v)}
                    disabled={!isOperatorOrAdmin || criticalLocked}
                    aria-label="Cooperative interrupt"
                    data-tooltip={
                      criticalLocked
                        ? 'Locked during active broker order execution — use Emergency Halt instead'
                        : 'Cooperative Interrupt'
                    }
                    className="editorial-btn editorial-btn-danger header-icon-btn monika-tooltip monika-tooltip--top"
                  >
                    {criticalLocked ? <ShieldAlert size={14} /> : <PauseOctagon size={14} />}
                  </button>

                  <button
                    type="submit"
                    disabled={!isOperatorOrAdmin || isTargetFastReflex || sending || !inputText.trim()}
                    aria-label="Send message"
                    data-tooltip="Send (Enter)"
                    className="editorial-btn editorial-btn-primary header-icon-btn monika-tooltip monika-tooltip--top monika-tooltip--right"
                    style={{ width: '32px', height: '32px', borderRadius: '9px' }}
                  >
                    <Send size={14} />
                  </button>
                </form>
              </div>
            </>
          ) : (
            <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
              Loading hierarchical agent rooms...
            </div>
          )}
        </div>
      </div>
        </>
      )}
    </div>
  );
};
