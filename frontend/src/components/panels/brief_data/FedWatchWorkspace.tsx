import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray, formatErrorMessage } from '../../../lib/safeCollection';
import type { FedWatchResponse } from '../../../types/openapi';
import { Badge } from '../../ui/Badge';
import { Card } from '../../ui/Card';
import { FedWatchCotRow } from '../market_data/FedWatchCotRow';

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

  const meetings = asArray<FedMeetingEntry>(fedwatch?.fedwatch);
  const selectedMeeting = meetings[selectedIdx] || meetings[0];
  const singleMeetingView: FedWatchResponse | null = fedwatch && selectedMeeting
    ? { ...fedwatch, fedwatch: [selectedMeeting as Record<string, unknown>] }
    : fedwatch;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <Card title={`ALL UPCOMING FOMC MEETINGS MATRIX (${meetings.length})`} variant="green">
        <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
              {meetings.map((m, idx) => (
                <button
                  key={`${m.meeting_date || idx}-${m.id || idx}`}
                  type="button"
                  onClick={() => setSelectedIdx(idx)}
                  className="editorial-btn"
                  style={{
                    background: idx === selectedIdx ? 'var(--color-ink)' : 'var(--color-paper-raised)',
                    color: idx === selectedIdx ? 'var(--color-surface)' : 'var(--color-ink)',
                  }}
                >
                  {m.meeting_date || `Meeting ${idx + 1}`}
                </button>
              ))}
            </div>
            <button type="button" className="editorial-btn" onClick={() => void loadData()} disabled={loading}>
              <RefreshCw size={12} /> {loading ? 'SYNCING...' : 'REFRESH'}
            </button>
          </div>

          {errorMsg && (
            <div role="alert" style={{ padding: '10px', border: '1px solid var(--color-loss)', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>
              FedWatch feed error: {errorMsg}
            </div>
          )}

          {meetings.length === 0 && !loading ? (
            <div style={{ padding: '20px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
              — No upcoming FOMC meeting probability snapshots available yet —
            </div>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
                <thead>
                  <tr>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>MEETING DATE</th>
                    <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>REF RATE</th>
                    <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>MOST LIKELY OUTCOME</th>
                    <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>SNAPSHOT SYNCED</th>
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
                        className="greenbar-row"
                        onClick={() => setSelectedIdx(idx)}
                        style={{
                          cursor: 'pointer',
                          borderBottom: '1px solid var(--color-rule)',
                          background: idx === selectedIdx ? 'var(--color-surface-well)' : undefined,
                        }}
                      >
                        <td style={{ padding: '8px', fontWeight: 800 }}>{m.meeting_date || '—'}</td>
                        <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                          {rateRef != null ? `${rateRef.toFixed(2)}%` : 'UNVERIFIED'}
                        </td>
                        <td style={{ padding: '8px' }}>
                          <Badge variant={idx === selectedIdx ? 'warn' : 'neutral'} size="sm">
                            {probObj.most_likely ? String(probObj.most_likely) : 'UNVERIFIED'}
                          </Badge>
                        </td>
                        <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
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
      </Card>

      <FedWatchCotRow fedwatch={singleMeetingView} sentimentComp={null} />
    </div>
  );
};
