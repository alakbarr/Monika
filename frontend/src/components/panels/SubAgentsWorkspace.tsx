// ==============================================================================
// File: src/components/panels/SubAgentsWorkspace.tsx
// Description: Workspace I — Hierarchical Sub-Agents Rooms, Reports & Live Model Sync
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { Card } from '../ui/Card';
import { Badge } from '../ui/Badge';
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
import { Bot, FileText, PauseOctagon, RefreshCw, Send, ShieldAlert, Zap } from 'lucide-react';

export const SubAgentsWorkspace: React.FC = () => {
  const { userRole } = useDashboardStore();
  const isAdmin = userRole === 'admin';
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [groups, setGroups] = useState<AgentGroupItem[]>([]);
  const [criticalLocked, setCriticalLocked] = useState(false);
  const [criticalReason, setCriticalReason] = useState<string | null>(null);
  const [models, setModels] = useState<ModelCatalogEntryItem[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<string>('orchestration');
  const [viewMode, setViewMode] = useState<'feed' | 'reports'>('feed');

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
  }, [loadHierarchyAndModels]);

  const activeGroup = groups.find((g) => g.group_id === selectedGroupId) ?? groups[0];
  const activeGroupId = activeGroup?.group_id;
  const activeLeadRole = activeGroup?.lead.role;

  useEffect(() => {
    if (!activeGroupId || !activeLeadRole) return;
    setTargetRole(activeLeadRole);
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
      setNotice({ type: 'ok', text: `Synced ${res.role} -> ${newModel} (live across Chat & Settings)` });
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
      setNotice({ type: 'ok', text: `Cooperative interrupt issued for ${activeGroup.label}` });
      await loadHierarchyAndModels();
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-precision)' }}>
      <Card padding="14px 18px" style={{ borderLeft: '3px solid var(--color-brass)' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '12px' }}>
          <div>
            <span className="editorial-kicker">I. HIERARCHICAL MULTI-AGENT COMMAND ROOMS</span>
            <h2 style={{ fontFamily: 'var(--font-display)', fontSize: 'var(--text-title-lg)', fontWeight: 400, margin: '2px 0 0 0', color: 'var(--color-ink)' }}>
              Sub-Agents Hierarchy, Task Reports &amp; Cooperative Interrupts
            </h2>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            {criticalLocked && (
              <Badge variant="error" size="sm">
                EXECUTION LOCKED ({criticalReason})
              </Badge>
            )}
            <button
              type="button"
              onClick={() => void loadHierarchyAndModels()}
              disabled={loadingHierarchy}
              className="editorial-btn"
              style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}
            >
              <RefreshCw size={12} /> REFRESH
            </button>
          </div>
        </div>
      </Card>

      {notice && (
        <div
          role="alert"
          style={{
            padding: '10px 14px',
            border: `1px solid ${notice.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)'}`,
            borderLeft: `3px solid ${notice.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)'}`,
            background: 'var(--color-paper-raised)',
            color: notice.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
            fontSize: '12px',
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '280px 1fr', gap: '16px', minHeight: '620px' }}>
        {/* Left Sidebar: Orchestration + 7 Domain Groups */}
        <Card padding="12px" style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
          <div className="editorial-kicker" style={{ padding: '4px 6px' }}>
            COMMAND ROOMS ({groups.length})
          </div>
          {groups.map((grp) => {
            const isSelected = grp.group_id === activeGroup?.group_id;
            return (
              <button
                key={grp.group_id}
                type="button"
                onClick={() => setSelectedGroupId(grp.group_id)}
                style={{
                  textAlign: 'left',
                  padding: '10px 12px',
                  border: isSelected ? '1px solid var(--color-brass)' : '1px solid var(--color-rule)',
                  borderLeft: isSelected ? '3px solid var(--color-brass)' : '1px solid var(--color-rule)',
                  background: isSelected ? 'var(--color-paper)' : 'var(--color-paper-raised)',
                  cursor: 'pointer',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: '4px',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px' }}>
                  <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink)' }}>{grp.label}</span>
                  <div style={{ display: 'flex', gap: '4px' }}>
                    {grp.interrupted && <Badge variant="warn" size="sm">INT</Badge>}
                    <Badge variant="neutral" size="sm">{grp.report_count}</Badge>
                  </div>
                </div>
                <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  Lead: {grp.lead.role} · {asArray(grp.subagents).length} sub
                </span>
              </button>
            );
          })}
        </Card>

        {/* Right Room Detail */}
        <Card padding="0" style={{ display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          {activeGroup ? (
            <>
              <div style={{ padding: '14px 16px', borderBottom: '1px solid var(--color-rule)', background: 'var(--color-paper)' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', flexWrap: 'wrap' }}>
                  <div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <strong style={{ fontSize: '14px', color: 'var(--color-ink)' }}>{activeGroup.label}</strong>
                      <Badge variant={activeGroup.is_orchestration ? 'active' : 'neutral'} size="sm">
                        {activeGroup.is_orchestration ? 'MONIKA + 7 LEADS ONLY' : `LEAD: ${activeGroup.lead.role}`}
                      </Badge>
                    </div>
                    <p style={{ margin: '4px 0 0 0', fontSize: '12px', color: 'var(--color-ink-muted)' }}>{activeGroup.description}</p>
                  </div>
                  <div style={{ display: 'flex', gap: '6px' }}>
                    <button
                      type="button"
                      onClick={() => setViewMode('feed')}
                      className={viewMode === 'feed' ? 'editorial-btn editorial-btn-primary' : 'editorial-btn'}
                    >
                      ROOM FEED ({messages.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => setViewMode('reports')}
                      className={viewMode === 'reports' ? 'editorial-btn editorial-btn-primary' : 'editorial-btn'}
                    >
                      <FileText size={12} /> REPORTS ({reports.length})
                    </button>
                  </div>
                </div>

                {/* Member Roster + Live Inline Model Selector */}
                <div style={{ marginTop: '12px', display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
                  {allMembers.map((member) => (
                    <div
                      key={member.role}
                      style={{
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: '6px',
                        padding: '4px 8px',
                        border: '1px solid var(--color-rule)',
                        background: 'var(--color-paper-raised)',
                        fontSize: '11px',
                      }}
                    >
                      <Bot size={11} />
                      <span style={{ fontWeight: 700, color: 'var(--color-ink)' }}>{member.role}</span>
                      {member.is_fast_reflex && (
                        <span
                          title="Sub-100ms FAST-REFLEX classifier: model configurable, free-form chat disabled"
                          style={{
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: '2px',
                            padding: '1px 4px',
                            background: 'var(--color-win-yellow)',
                            color: 'var(--color-on-win-yellow)',
                            fontSize: '10px',
                            fontWeight: 700,
                          }}
                        >
                          <Zap size={9} /> FAST-REFLEX
                        </span>
                      )}
                      <select
                        aria-label={`Model for ${member.role}`}
                        value={member.primary_model || ''}
                        disabled={!isAdmin || savingRole === member.role}
                        onChange={(e) => void handleModelChange(member, e.target.value)}
                        title={`Live model override for ${member.effective_config_role}`}
                        style={{
                          height: '22px',
                          fontSize: '11px',
                          background: 'var(--color-paper)',
                          border: '1px solid var(--color-rule)',
                          color: 'var(--color-ink)',
                          padding: '0 4px',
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
              </div>

              {/* Timeline Body */}
              <div style={{ flex: 1, overflowY: 'auto', padding: '16px', display: 'flex', flexDirection: 'column', gap: '10px', minHeight: '280px' }}>
                {loadingRoom && <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>Loading room timeline...</div>}

                {!loadingRoom && viewMode === 'feed' && messages.length === 0 && (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', padding: '24px', textAlign: 'center' }}>
                    No messages or reports recorded in {activeGroup.label} yet.
                  </div>
                )}

                {!loadingRoom &&
                  viewMode === 'feed' &&
                  messages.map((m) => (
                    <div
                      key={m.id}
                      style={{
                        padding: '10px 12px',
                        border: '1px solid var(--color-rule)',
                        borderLeft:
                          m.message_type === 'interrupt'
                            ? '3px solid var(--color-ledger-red)'
                            : m.message_type === 'report'
                              ? '3px solid var(--color-brass)'
                              : '3px solid var(--color-rule)',
                        background: m.sender_role === 'user' ? 'var(--color-paper)' : 'var(--color-paper-raised)',
                      }}
                    >
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '4px' }}>
                        <span>
                          <strong>{m.sender_role}</strong>
                          {m.target_role ? ` → ${m.target_role}` : ''} · [{m.message_type}]
                        </span>
                        <span>{fmt.utc(m.created_at)}</span>
                      </div>
                      <div style={{ fontSize: '12px', color: 'var(--color-ink)', whiteSpace: 'pre-wrap' }}>{m.content}</div>
                    </div>
                  ))}

                {!loadingRoom && viewMode === 'reports' && reports.length === 0 && (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', padding: '24px', textAlign: 'center' }}>
                    No scheduled completion reports emitted for {activeGroup.label} yet.
                  </div>
                )}

                {!loadingRoom &&
                  viewMode === 'reports' &&
                  reports.map((r) => (
                    <div key={r.id} style={{ padding: '12px', border: '1px solid var(--color-rule)', borderLeft: '3px solid var(--color-brass)', background: 'var(--color-paper-raised)' }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '4px' }}>
                        <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>{r.title}</strong>
                        <Badge variant="active" size="sm">{r.status}</Badge>
                      </div>
                      <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', marginBottom: '6px' }}>
                        {r.agent_role} {r.symbol ? `· ${r.symbol}` : ''} · {fmt.utc(r.created_at)}
                      </div>
                      <div style={{ fontSize: '12px', color: 'var(--color-ink)', whiteSpace: 'pre-wrap' }}>{r.summary}</div>
                    </div>
                  ))}
              </div>

              {/* Dispatch + Cooperative Interrupt Footer */}
              <div style={{ padding: '12px 16px', borderTop: '1px solid var(--color-rule)', background: 'var(--color-paper)', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <form onSubmit={handleSendChat} style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                  <select
                    aria-label="Target agent"
                    value={targetRole}
                    onChange={(e) => setTargetRole(e.target.value)}
                    style={{ height: '32px', fontSize: '11px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', padding: '0 8px' }}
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
                        : `Dispatch instruction to ${targetRole} inside ${activeGroup.label}...`
                    }
                    style={{
                      flex: 1,
                      minWidth: '220px',
                      height: '32px',
                      padding: '0 10px',
                      background: 'var(--color-paper-raised)',
                      border: '1px solid var(--color-rule)',
                      color: 'var(--color-ink)',
                      fontSize: '12px',
                    }}
                  />
                  <button
                    type="submit"
                    disabled={!isOperatorOrAdmin || isTargetFastReflex || sending || !inputText.trim()}
                    className="editorial-btn editorial-btn-primary"
                    style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', height: '32px' }}
                  >
                    <Send size={12} /> {sending ? 'SENDING...' : 'DISPATCH'}
                  </button>
                </form>

                <div style={{ display: 'flex', gap: '8px', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap' }}>
                  <input
                    type="text"
                    value={interruptReason}
                    onChange={(e) => setInterruptReason(e.target.value)}
                    disabled={!isOperatorOrAdmin || criticalLocked}
                    placeholder="Optional cooperative interrupt note (takes effect at next LLM stage boundary)..."
                    style={{
                      flex: 1,
                      minWidth: '200px',
                      height: '28px',
                      padding: '0 8px',
                      background: 'var(--color-paper-raised)',
                      border: '1px solid var(--color-rule)',
                      color: 'var(--color-ink)',
                      fontSize: '11px',
                    }}
                  />
                  <button
                    type="button"
                    onClick={() => void handleInterrupt()}
                    disabled={!isOperatorOrAdmin || criticalLocked}
                    title={
                      criticalLocked
                        ? 'Locked during active broker order execution — use Emergency Halt instead'
                        : 'Request cooperative stage-boundary interrupt'
                    }
                    className="editorial-btn"
                    style={{
                      display: 'inline-flex',
                      alignItems: 'center',
                      gap: '5px',
                      color: 'var(--color-ledger-red)',
                      borderColor: 'var(--color-ledger-red)',
                    }}
                  >
                    {criticalLocked ? <ShieldAlert size={12} /> : <PauseOctagon size={12} />}
                    COOPERATIVE INTERRUPT
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div style={{ padding: '32px', textAlign: 'center', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
              Loading hierarchical agent rooms...
            </div>
          )}
        </Card>
      </div>
    </div>
  );
};
