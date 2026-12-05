// ==============================================================================
// File: src/components/panels/AutonomousMissionsTab.tsx
// Description: Autonomous Missions List, Detail, Pareto Frontier & HITL Approval UI
// ==============================================================================

import React, { useCallback, useEffect, useState } from 'react';
import { api } from '../../lib/api';
import { asArray, formatErrorMessage } from '../../lib/safeCollection';
import { useDashboardStore } from '../../store/dashboardStore';
import type { MissionDetailResponse } from '../../types/openapi';
import { CheckCircle2, FileText, Pause, Play, PlusCircle, RefreshCw, Send, XCircle } from 'lucide-react';

type MissionRecordLike = Record<string, unknown>;

function fmtNum(val: unknown, decimals = 2, suffix = ''): string {
  return typeof val === 'number' && Number.isFinite(val) ? `${val.toFixed(decimals)}${suffix}` : '—';
}

function statusPillClass(status: string): string {
  if (status === 'COMPLETED' || status === 'APPROVED' || status === 'LIVE') return 'ws-pill ws-pill--gain';
  if (status === 'FAILED' || status === 'CANCELLED' || status === 'HALTED_BY_ESTOP' || status === 'REJECTED') {
    return 'ws-pill ws-pill--loss';
  }
  if (status === 'PAUSED' || status === 'AWAITING_APPROVAL' || status === 'AWAITING_OPERATOR_DECISION') {
    return 'ws-pill ws-pill--warn';
  }
  return 'ws-pill';
}

export const AutonomousMissionsTab: React.FC = () => {
  const { userRole, fetchUserRole } = useDashboardStore();
  const isOperatorOrAdmin = userRole === 'operator' || userRole === 'admin';

  const [missions, setMissions] = useState<MissionRecordLike[]>([]);
  const [selectedMissionId, setSelectedMissionId] = useState<string | null>(null);
  const [detail, setDetail] = useState<MissionDetailResponse | null>(null);
  const [deliverables, setDeliverables] = useState<MissionRecordLike[]>([]);
  const [steerInput, setSteerInput] = useState('');
  const [loadingList, setLoadingList] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [notice, setNotice] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const loadMissions = useCallback(async () => {
    setLoadingList(true);
    try {
      const res = await api.listMissions();
      const rows = asArray(res.missions) as MissionRecordLike[];
      setMissions(rows);
      if (rows.length > 0) {
        const firstId = String(rows[0].mission_id);
        setSelectedMissionId((prev) => (prev && rows.some((r) => String(r.mission_id) === prev) ? prev : firstId));
      } else {
        setSelectedMissionId(null);
        setDetail(null);
        setDeliverables([]);
      }
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setLoadingList(false);
    }
  }, []);

  const loadMissionDetail = useCallback(async (missionId: string) => {
    try {
      const [det, deliv] = await Promise.all([
        api.getMissionDetail(missionId),
        api.getMissionDeliverables(missionId),
      ]);
      setDetail(det);
      setDeliverables(asArray(deliv.deliverables) as MissionRecordLike[]);
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    }
  }, []);

  useEffect(() => {
    void fetchUserRole();
    void loadMissions();
  }, [fetchUserRole, loadMissions]);

  useEffect(() => {
    if (selectedMissionId) {
      void loadMissionDetail(selectedMissionId);
    }
  }, [selectedMissionId, loadMissionDetail]);

  const runAction = async (missionId: string, fn: () => Promise<string>) => {
    setActionBusy(true);
    setNotice(null);
    try {
      const msg = await fn();
      setNotice({ type: 'ok', text: msg });
      await Promise.all([loadMissions(), loadMissionDetail(missionId)]);
    } catch (err: unknown) {
      setNotice({ type: 'err', text: formatErrorMessage(err) });
    } finally {
      setActionBusy(false);
    }
  };

  const handleSteer = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = steerInput.trim();
    if (!text || !selectedMissionId) return;
    await runAction(selectedMissionId, async () => {
      const res = await api.steerMission(selectedMissionId, { instruction: text });
      setSteerInput('');
      return res.message || `Steering directive #${res.event_id} queued`;
    });
  };

  const mission = (detail?.mission || missions.find((m) => String(m.mission_id) === selectedMissionId) || null) as MissionRecordLike | null;
  const missionIdStr = mission ? String(mission.mission_id) : '';
  const missionStatus = mission ? String(mission.status || 'UNKNOWN') : '';
  const budgetObj = (mission?.budget && typeof mission.budget === 'object' ? mission.budget : {}) as MissionRecordLike;
  const currentWave = Number(mission?.current_wave ?? 0);
  const maxWaves = Number(budgetObj.max_waves ?? 12);
  const paidCostUsd = Number(mission?.paid_cost_usd ?? 0);
  const remainingAudits = detail?.remaining_holdout_audits ?? 0;
  const paretoFrontier = asArray(detail?.pareto_frontier) as MissionRecordLike[];
  const pendingApprovals = asArray(detail?.pending_approvals) as MissionRecordLike[];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '12px', flex: 1, minHeight: 0 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '10px', flexShrink: 0 }}>
        <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
          {missions.length} Autonomous Missions
        </span>
        <button
          type="button"
          onClick={() => void loadMissions()}
          disabled={loadingList}
          aria-label="Refresh missions"
          className="editorial-btn header-icon-btn"
        >
          <RefreshCw size={13} className={loadingList ? 'spin-anim' : ''} />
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
            flexShrink: 0,
          }}
        >
          {notice.text}
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: '270px 1fr', gap: '14px', flex: 1, minHeight: 0, overflow: 'hidden' }}>
        <div className="ws-sidebar-pane">
          <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '4px' }}>
            {missions.length === 0 ? (
              <div style={{ padding: '16px', fontSize: '12px', color: 'var(--color-ink-muted)', textAlign: 'center' }}>
                No autonomous missions found.
              </div>
            ) : (
              missions.map((m) => {
                const mid = String(m.mission_id);
                const mStatus = String(m.status || 'QUEUED');
                const isSelected = mid === selectedMissionId;
                return (
                  <button
                    key={mid}
                    type="button"
                    onClick={() => setSelectedMissionId(mid)}
                    className={`ws-sidebar-item${isSelected ? ' ws-sidebar-item--active' : ''}`}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '6px', width: '100%' }}>
                      <span style={{ fontSize: '12px', fontWeight: 600, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {String(m.goal || mid)}
                      </span>
                      <span className={statusPillClass(mStatus)} style={{ fontSize: '10px', flexShrink: 0 }}>
                        {mStatus}
                      </span>
                    </div>
                    <span style={{ fontSize: '10.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                      {mid} · Wave {Number(m.current_wave ?? 0)}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </div>

        <div className="ws-surface" style={{ display: 'flex', flexDirection: 'column', minHeight: 0, overflowY: 'auto', padding: '14px 16px', gap: '14px' }}>
          {!mission ? (
            <div style={{ flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '12.5px', color: 'var(--color-ink-muted)' }}>
              Select an autonomous mission to inspect progress and deliverables.
            </div>
          ) : (
            <>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px', flexWrap: 'wrap', borderBottom: '1px solid var(--color-rule-soft)', paddingBottom: '12px' }}>
                <div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '14px', color: 'var(--color-ink)' }}>{String(mission.goal || mission.mission_id)}</strong>
                    <span className={statusPillClass(missionStatus)}>{missionStatus}</span>
                  </div>
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)', marginTop: '4px' }}>
                    Wave {currentWave} / {maxWaves} · Cost ${paidCostUsd.toFixed(2)} · Holdout Audits Left: {remainingAudits}
                  </div>
                </div>

                <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    disabled={!isOperatorOrAdmin || actionBusy}
                    onClick={() => void runAction(missionIdStr, async () => (await api.pauseMission(missionIdStr)).message || 'Mission paused')}
                    className="editorial-btn editorial-btn--ghost"
                    style={{ height: '28px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                  >
                    <Pause size={12} /> Pause
                  </button>
                  <button
                    type="button"
                    disabled={!isOperatorOrAdmin || actionBusy}
                    onClick={() => void runAction(missionIdStr, async () => (await api.resumeMission(missionIdStr)).message || 'Mission resumed')}
                    className="editorial-btn editorial-btn--ghost"
                    style={{ height: '28px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                  >
                    <Play size={12} /> Resume
                  </button>
                  <button
                    type="button"
                    disabled={!isOperatorOrAdmin || actionBusy}
                    onClick={() => void runAction(missionIdStr, async () => (await api.extendMission(missionIdStr, { extra_waves: 12 })).message || 'Extended +12 waves')}
                    className="editorial-btn editorial-btn--ghost"
                    style={{ height: '28px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                  >
                    <PlusCircle size={12} /> +12 Waves
                  </button>
                  <button
                    type="button"
                    disabled={!isOperatorOrAdmin || actionBusy}
                    onClick={() => void runAction(missionIdStr, async () => (await api.cancelMission(missionIdStr)).message || 'Mission cancelled')}
                    className="editorial-btn editorial-btn-danger"
                    style={{ height: '28px', padding: '0 9px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                  >
                    <XCircle size={12} /> Cancel
                  </button>
                </div>
              </div>

              <form onSubmit={handleSteer} style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                <input
                  type="text"
                  aria-label="Steer mission"
                  value={steerInput}
                  onChange={(e) => setSteerInput(e.target.value)}
                  disabled={!isOperatorOrAdmin || actionBusy}
                  placeholder="Steer mission (e.g., focus on XAUUSD M15 breakout)..."
                  className="ws-field-control"
                  style={{ flex: 1, height: '32px', fontSize: '12.5px' }}
                />
                <button
                  type="submit"
                  disabled={!isOperatorOrAdmin || actionBusy || !steerInput.trim()}
                  className="editorial-btn editorial-btn-primary"
                  style={{ height: '32px', padding: '0 12px', fontSize: '12px', display: 'inline-flex', alignItems: 'center', gap: '5px' }}
                >
                  <Send size={12} /> Steer
                </button>
              </form>

              {pendingApprovals.length > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  <span className="ws-section-title">PENDING HITL PROFILE APPROVALS</span>
                  {pendingApprovals.map((app) => {
                    const approvalId = String(app.approval_id);
                    const profileId = String(app.profile_id);
                    const targetMode = String(app.target_mode || 'PAPER');
                    const payload = (app.payload && typeof app.payload === 'object' ? app.payload : {}) as MissionRecordLike;
                    const scorecard = (payload.scorecard && typeof payload.scorecard === 'object' ? payload.scorecard : payload) as MissionRecordLike;
                    return (
                      <div key={approvalId} className="ws-mini-card" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                            <strong style={{ fontSize: '12.5px' }}>{profileId}</strong>
                            <span className={targetMode === 'LIVE' ? 'ws-pill ws-pill--loss' : 'ws-pill ws-pill--gain'}>
                              {targetMode}
                            </span>
                          </div>
                          <div style={{ display: 'flex', gap: '6px' }}>
                            <button
                              type="button"
                              disabled={!isOperatorOrAdmin || actionBusy}
                              onClick={() =>
                                void runAction(missionIdStr, async () =>
                                  (await api.approveMissionProfile(missionIdStr, { approval_id: approvalId })).message ||
                                  `Approved ${profileId}`,
                                )
                              }
                              className="editorial-btn editorial-btn-primary"
                              style={{ height: '28px', padding: '0 10px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                            >
                              <CheckCircle2 size={12} /> Approve
                            </button>
                            <button
                              type="button"
                              disabled={!isOperatorOrAdmin || actionBusy}
                              onClick={() =>
                                void runAction(missionIdStr, async () =>
                                  (await api.rejectMissionProfile(missionIdStr, { approval_id: approvalId })).message ||
                                  `Rejected ${profileId}`,
                                )
                              }
                              className="editorial-btn editorial-btn-danger"
                              style={{ height: '28px', padding: '0 10px', fontSize: '11.5px', display: 'inline-flex', alignItems: 'center', gap: '4px' }}
                            >
                              <XCircle size={12} /> Reject
                            </button>
                          </div>
                        </div>

                        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(110px, 1fr))', gap: '6px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                          <div>OOS PF: <strong>{fmtNum(scorecard.oos_pf)}</strong></div>
                          <div>Trades/wk: <strong>{fmtNum(scorecard.trades_per_week, 1)}</strong></div>
                          <div>Prof Wks: <strong>{fmtNum(scorecard.profitable_weeks_pct, 1, '%')}</strong></div>
                          <div>MaxDD: <strong>{fmtNum(scorecard.max_drawdown_pct, 1, '%')}</strong></div>
                          <div>DSR: <strong>{fmtNum(scorecard.dsr, 3)}</strong></div>
                          <div>FDR q: <strong>{fmtNum(scorecard.fdr_q, 3)}</strong></div>
                          <div>CSCV PBO: <strong>{fmtNum(scorecard.cscv_pbo, 3)}</strong></div>
                          <div>RT Cost: <strong>{fmtNum(scorecard.rt_cost_ratio, 3)}</strong></div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}

              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                <span className="ws-section-title">PARETO FRONTIER ({paretoFrontier.length})</span>
                {paretoFrontier.length === 0 ? (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No Pareto frontier trials recorded yet.</div>
                ) : (
                  <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                    <thead>
                      <tr style={{ textAlign: 'left', borderBottom: '1px solid var(--color-rule-soft)', color: 'var(--color-ink-muted)' }}>
                        <th style={{ padding: '6px 4px' }}>Candidate</th>
                        <th style={{ padding: '6px 4px' }}>PF</th>
                        <th style={{ padding: '6px 4px' }}>Trades/wk</th>
                        <th style={{ padding: '6px 4px' }}>Max DD</th>
                        <th style={{ padding: '6px 4px' }}>Gate</th>
                      </tr>
                    </thead>
                    <tbody>
                      {paretoFrontier.map((trial, idx) => {
                        const pfVal = trial.oos_pf ?? trial.val_pf ?? trial.is_pf;
                        const passed = Boolean(trial.passed_gate);
                        return (
                          <tr key={String(trial.param_hash || idx)} style={{ borderBottom: '1px solid var(--color-rule-soft)' }}>
                            <td style={{ padding: '6px 4px' }}>{String(trial.param_hash || `trial-${idx + 1}`)}</td>
                            <td style={{ padding: '6px 4px' }}>{fmtNum(pfVal)}</td>
                            <td style={{ padding: '6px 4px' }}>{fmtNum(trial.trades_per_week, 1)}</td>
                            <td style={{ padding: '6px 4px' }}>{fmtNum(trial.max_drawdown_pct, 1, '%')}</td>
                            <td style={{ padding: '6px 4px' }}>
                              <span className={passed ? 'ws-pill ws-pill--gain' : 'ws-pill ws-pill--loss'} style={{ fontSize: '10px' }}>
                                {passed ? 'PASS' : 'FAIL'}
                              </span>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                <span className="ws-section-title">DELIVERABLES ({deliverables.length})</span>
                {deliverables.length === 0 ? (
                  <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>No deliverables generated yet.</div>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    {deliverables.map((item, idx) => {
                      const sizeVal = typeof item.size_bytes === 'number' ? `${item.size_bytes} B` : String(item.extension || 'file');
                      return (
                        <div key={String(item.path || idx)} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '12px', fontFamily: 'var(--font-mono)', padding: '6px 8px', borderRadius: '6px', background: 'var(--color-canvas)' }}>
                          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                            <FileText size={12} /> {String(item.name || item.path)}
                          </span>
                          <span style={{ color: 'var(--color-ink-muted)' }}>
                            {String(item.path)} · {sizeVal}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
