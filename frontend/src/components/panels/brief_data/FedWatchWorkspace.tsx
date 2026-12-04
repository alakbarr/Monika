import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { parseFomcMeetingTimestamp } from '../../../lib/editorialFormatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { FedWatchResponse } from '../../../types/openapi';
import { FedWatchDetailCard } from '../market_data/FedWatchCotRow';

interface FedMeetingEntry {
  id?: number;
  meeting_date?: string;
  fetched_at?: string | null;
  probabilities?: {
    current_rate_ref?: number;
    most_likely?: string;
    probabilities?: Record<string, { probability?: number; action?: string } | number>;
    [key: string]: unknown;
  };
}

export const FedWatchWorkspace: React.FC = () => {
  const [fedwatch, setFedwatch] = useState<FedWatchResponse | null>(null);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const fwRes = await api.marketFedWatch();
      setFedwatch(fwRes);
      setSelectedIdx(0);
    } catch (err) {
      setErrorMsg(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Sort chronologically so the nearest upcoming FOMC meeting is always first
  const meetings = useMemo(() => {
    const raw = asArray<FedMeetingEntry>(fedwatch?.fedwatch);
    return [...raw].sort(
      (a, b) => parseFomcMeetingTimestamp(a.meeting_date) - parseFomcMeetingTimestamp(b.meeting_date),
    );
  }, [fedwatch]);

  const selectedMeeting = meetings[selectedIdx] || meetings[0];
  const singleMeetingView: FedWatchResponse | null = fedwatch && selectedMeeting
    ? { ...fedwatch, fedwatch: [selectedMeeting as Record<string, unknown>] }
    : fedwatch;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          {meetings.map((m, idx) => (
            <button
              key={`${m.meeting_date || idx}-${m.id || idx}`}
              type="button"
              onClick={() => setSelectedIdx(idx)}
              className={`ws-chip ${idx === selectedIdx ? 'ws-chip--active' : ''}`}
              style={{ fontFamily: 'var(--font-mono)' }}
            >
              {m.meeting_date || `Meeting ${idx + 1}`}
            </button>
          ))}
        </div>

        <button
          type="button"
          className="ws-icon-btn monika-tooltip"
          aria-label="Refresh FedWatch"
          data-tooltip={loading ? 'Syncing...' : 'Refresh FedWatch'}
          onClick={() => void loadData()}
          disabled={loading}
        >
          <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
        </button>
      </div>

      {errorMsg && (
        <div role="alert" className="ws-surface ws-section-body" style={{ borderColor: 'var(--color-loss-border)', color: 'var(--color-loss)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
          FedWatch feed error: {errorMsg}
        </div>
      )}

      <FedWatchDetailCard fedwatch={singleMeetingView} />

      <div className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">Upcoming FOMC Meetings Schedule</span>
          <span className="ws-section-sub tabular-nums">{meetings.length} meetings (chronological)</span>
        </div>

        {meetings.length === 0 && !loading ? (
          <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
            No upcoming FOMC meeting probability snapshots available yet.
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table">
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left' }}>Meeting Date</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Ref Rate</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Most Likely Outcome</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Snapshot Synced</th>
                </tr>
              </thead>
              <tbody>
                {meetings.map((m, idx) => {
                  const probObj = m.probabilities || {};
                  const rawRef = probObj.current_rate_ref;
                  const rateRef = typeof rawRef === 'number' && rawRef > 0 ? (rawRef < 1 ? rawRef * 100 : rawRef) : null;
                  return (
                    <tr
                      key={`${m.meeting_date || idx}-${m.id || idx}`}
                      onClick={() => setSelectedIdx(idx)}
                      style={{
                        cursor: 'pointer',
                        background: idx === selectedIdx ? 'var(--color-well)' : undefined,
                      }}
                    >
                      <td style={{ fontFamily: 'var(--font-mono)', fontWeight: 700 }}>{m.meeting_date || '—'}</td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {rateRef != null ? `${rateRef.toFixed(2)}%` : 'UNVERIFIED'}
                      </td>
                      <td>
                        <span className={idx === selectedIdx ? 'ws-pill ws-pill--warn' : 'ws-pill'}>
                          {probObj.most_likely ? String(probObj.most_likely) : 'UNVERIFIED'}
                        </span>
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                        {fmt.utc(m.fetched_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
