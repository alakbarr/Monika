import React from 'react';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { Search, ShieldCheck, ShieldAlert } from 'lucide-react';
import type { CycleLineageResponse } from '../../../types/openapi';

interface LineageTabProps {
  availableCycles: string[];
  lineageCycleId: string;
  setLineageCycleId: (v: string) => void;
  lineageData: CycleLineageResponse | null;
  lineageLoading: boolean;
  selectedSeq: number | null;
  setSelectedSeq: (v: number | null) => void;
  fetchLineage: (cycleId?: string, seq?: number) => void;
}

export const LineageTab: React.FC<LineageTabProps> = ({
  availableCycles,
  lineageCycleId,
  setLineageCycleId,
  lineageData,
  lineageLoading,
  selectedSeq,
  setSelectedSeq,
  fetchLineage,
}) => {
  const events = lineageData?.events ?? [];
  const lineage = lineageData?.lineage ?? [];

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">TRADING CYCLE EVENT LOG &amp; CRYPTOGRAPHIC PROVENANCE</span>
        </div>
        <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
          <div className="ws-toolbar-group">
            <span style={{ fontSize: '11.5px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>CYCLE ID:</span>
            {availableCycles.length > 0 ? (
              <select
                className="ws-select"
                value={lineageCycleId}
                onChange={(e) => {
                  setLineageCycleId(e.target.value);
                  fetchLineage(e.target.value);
                }}
                style={{ minWidth: '220px' }}
              >
                {availableCycles.map((cid) => (
                  <option key={cid} value={cid}>{cid}</option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                className="ws-field-control"
                value={lineageCycleId}
                onChange={(e) => setLineageCycleId(e.target.value)}
                placeholder="Enter cycle_id to inspect"
                style={{ minWidth: '220px' }}
              />
            )}
            <button type="button" className="ws-btn-subtle" onClick={() => fetchLineage(lineageCycleId)} disabled={lineageLoading}>
              <Search size={12} />
              <span>TRACE LINEAGE</span>
            </button>
            {selectedSeq !== null && (
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => {
                  setSelectedSeq(null);
                  fetchLineage(lineageCycleId);
                }}
              >
                CLEAR ANCESTOR FILTER
              </button>
            )}
          </div>

          {lineageData && (
            <div
              style={{
                padding: '12px 14px',
                background: lineageData.integrity_valid ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                border: `1px solid ${lineageData.integrity_valid ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                borderRadius: '9px',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                flexWrap: 'wrap',
                gap: '10px',
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                {lineageData.integrity_valid ? (
                  <ShieldCheck size={20} color="var(--color-gain)" />
                ) : (
                  <ShieldAlert size={20} color="var(--color-loss)" />
                )}
                <div>
                  <div style={{ fontWeight: 700, fontSize: '12.5px', color: lineageData.integrity_valid ? 'var(--color-gain)' : 'var(--color-loss)' }}>
                    {lineageData.integrity_valid ? 'CRYPTO INTEGRITY VERIFIED — SHA-256 Hash Chain Unbroken' : 'INTEGRITY ALERT — Hash Chain Tampered or Broken'}
                  </div>
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-secondary)', marginTop: '2px' }}>
                    {lineageData.integrity_valid
                      ? `Total ${lineageData.total_events} monotonic event-sourced records verified against origin SHA-256 hash.`
                      : `Validation error: ${lineageData.integrity_error}`}
                  </div>
                </div>
              </div>

              <div className="tabular-nums" style={{ display: 'flex', gap: '14px', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                <span>EVENTS: <b>{lineageData.total_events}</b></span>
                <span>START: <b>{lineageData.start_time ? new Date(lineageData.start_time).toLocaleTimeString() : '-'}</b></span>
                <span>END: <b>{lineageData.end_time ? new Date(lineageData.end_time).toLocaleTimeString() : '-'}</b></span>
              </div>
            </div>
          )}
        </div>
      </section>

      <section className="ws-surface">
        <div className="ws-section-head">
          <span className="ws-section-title">
            {selectedSeq !== null ? `ANCESTOR PROVENANCE CHAIN FOR EVENT #${selectedSeq}` : `MONOTONIC EVENT CHAIN (${events.length})`}
          </span>
        </div>
        <div className="ws-section-body" style={{ padding: lineageLoading || events.length === 0 ? '16px' : 0 }}>
          {lineageLoading ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <Skeleton height="40px" />
              <Skeleton height="40px" />
              <Skeleton height="40px" />
            </div>
          ) : events.length === 0 ? (
            <div style={{ padding: '20px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
              No events found for cycle {lineageCycleId}.
            </div>
          ) : (
            <div style={{ overflowX: 'auto' }}>
              <table className="ws-clean-table" style={{ fontSize: '12px', textAlign: 'left' }}>
                <thead>
                  <tr>
                    <th>SEQ</th>
                    <th>EVENT TYPE</th>
                    <th>TIMESTAMP</th>
                    <th>CHAIN HASH</th>
                    <th>PARENTS</th>
                    <th style={{ textAlign: 'right' }}>ACTION</th>
                  </tr>
                </thead>
                <tbody>
                  {(selectedSeq !== null && lineage.length > 0 ? lineage : events).map((rawEv) => {
                    const ev = rawEv as {
                      seq: number;
                      event_type: string;
                      timestamp: string;
                      chain_hash?: string | null;
                      source_event_seqs?: number[];
                    };
                    const isHighlighted = ev.seq === selectedSeq;
                    return (
                      <tr
                        key={ev.seq}
                        style={{
                          background: isHighlighted ? 'var(--color-warn-bg)' : undefined,
                        }}
                      >
                        <td className="tabular-nums" style={{ fontWeight: 700, fontFamily: 'var(--font-mono)', color: 'var(--color-warn)' }}>
                          #{ev.seq}
                        </td>
                        <td>
                          <Badge variant={ev.event_type.includes('order') ? 'profit' : ev.event_type.includes('risk') ? 'warn' : 'neutral'} dot={false}>
                            {ev.event_type}
                          </Badge>
                        </td>
                        <td className="tabular-nums" style={{ color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
                          {new Date(ev.timestamp).toLocaleTimeString()}
                        </td>
                        <td style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-secondary)' }} title={ev.chain_hash || ''}>
                          {ev.chain_hash ? `${ev.chain_hash.slice(0, 10)}...${ev.chain_hash.slice(-6)}` : '-'}
                        </td>
                        <td>
                          {ev.source_event_seqs && ev.source_event_seqs.length > 0 ? (
                            <div style={{ display: 'flex', gap: '4px' }}>
                              {ev.source_event_seqs.map((s: number) => (
                                <span key={s} className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>
                                  #{s}
                                </span>
                              ))}
                            </div>
                          ) : (
                            <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>origin</span>
                          )}
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          <button
                            type="button"
                            className={`ws-btn-subtle ${isHighlighted ? 'ws-btn-subtle--active' : ''}`}
                            onClick={() => {
                              setSelectedSeq(ev.seq);
                              fetchLineage(lineageCycleId, ev.seq);
                            }}
                          >
                            TRACE
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
    </div>
  );
};
