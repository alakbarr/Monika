import React from 'react';
import { Card } from '../../ui/Card';
import { Badge } from '../../ui/Badge';
import { Skeleton } from '../../ui/Skeleton';
import { TypewriterButton } from '../../ui/TypewriterButton';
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
}) => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
    <Card header={<span>TRADING CYCLE EVENT LOG &amp; CRYPTOGRAPHIC PROVENANCE</span>}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <span style={{ fontSize: '12px', fontWeight: 700, color: 'var(--color-ink-muted)' }}>CYCLE ID:</span>
          {availableCycles.length > 0 ? (
            <select
              value={lineageCycleId}
              onChange={(e) => {
                setLineageCycleId(e.target.value);
                fetchLineage(e.target.value);
              }}
              style={{
                padding: '6px 10px',
                background: 'var(--color-surface)',
                border: '1px solid var(--color-rule)',
                color: 'var(--color-ink)',
                fontSize: '12px',
                fontFamily: 'var(--font-precision)',
                borderRadius: '2px',
                minWidth: '220px',
              }}
            >
              {availableCycles.map((cid) => (
                <option key={cid} value={cid}>{cid}</option>
              ))}
            </select>
          ) : (
            <input
              type="text"
              value={lineageCycleId}
              onChange={(e) => setLineageCycleId(e.target.value)}
              placeholder="Enter cycle_id to inspect"
              style={{
                padding: '6px 10px',
                background: 'var(--color-surface)',
                border: '1px solid var(--color-rule)',
                color: 'var(--color-ink)',
                fontSize: '12px',
                fontFamily: 'var(--font-precision)',
                borderRadius: '2px',
                minWidth: '220px',
              }}
            />
          )}
          <TypewriterButton size="sm" onClick={() => fetchLineage(lineageCycleId)} disabled={lineageLoading}>
            <Search size={12} /> TRACE LINEAGE
          </TypewriterButton>
          {selectedSeq !== null && (
            <TypewriterButton size="sm" variant="secondary" onClick={() => { setSelectedSeq(null); fetchLineage(lineageCycleId); }}>
              CLEAR ANCESTOR FILTER
            </TypewriterButton>
          )}
        </div>

        {lineageData && (
          <div style={{
            padding: '12px 16px',
            background: lineageData.integrity_valid ? 'rgba(74, 185, 120, 0.08)' : 'rgba(235, 87, 87, 0.08)',
            border: `1px solid ${lineageData.integrity_valid ? 'var(--color-profit)' : 'var(--color-loss)'}`,
            borderRadius: '2px',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: '10px',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
              {lineageData.integrity_valid ? (
                <ShieldCheck size={20} color="var(--color-profit)" />
              ) : (
                <ShieldAlert size={20} color="var(--color-loss)" />
              )}
              <div>
                <div style={{ fontWeight: 800, fontSize: '13px', color: lineageData.integrity_valid ? 'var(--color-profit)' : 'var(--color-loss)' }}>
                  {lineageData.integrity_valid ? 'CRYPTO INTEGRITY VERIFIED — SHA-256 Hash Chain Unbroken' : 'INTEGRITY ALERT — Hash Chain Tampered or Broken'}
                </div>
                <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                  {lineageData.integrity_valid
                    ? `Total ${lineageData.total_events} monotonic event-sourced records verified against origin SHA-256 hash.`
                    : `Validation error: ${lineageData.integrity_error}`}
                </div>
              </div>
            </div>

            <div style={{ display: 'flex', gap: '14px', fontSize: '12px', fontFamily: 'var(--font-precision)' }}>
              <span>EVENTS: <b>{lineageData.total_events}</b></span>
              <span>START: <b>{lineageData.start_time ? new Date(lineageData.start_time).toLocaleTimeString() : '-'}</b></span>
              <span>END: <b>{lineageData.end_time ? new Date(lineageData.end_time).toLocaleTimeString() : '-'}</b></span>
            </div>
          </div>
        )}
      </div>
    </Card>

    <Card header={
      <span>
        {selectedSeq !== null ? `ANCESTOR PROVENANCE CHAIN FOR EVENT #${selectedSeq}` : `MONOTONIC EVENT CHAIN (${lineageData?.events?.length || 0})`}
      </span>
    }>
      {lineageLoading ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <Skeleton height="40px" />
          <Skeleton height="40px" />
          <Skeleton height="40px" />
        </div>
      ) : !lineageData || (lineageData.events ?? []).length === 0 ? (
        <div style={{ padding: '32px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '13px' }}>
          No events found for cycle {lineageCycleId}.
        </div>
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px', textAlign: 'left' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid var(--color-rule)', color: 'var(--color-ink-muted)' }}>
                <th style={{ padding: '8px 10px' }}>SEQ</th>
                <th style={{ padding: '8px 10px' }}>EVENT TYPE</th>
                <th style={{ padding: '8px 10px' }}>TIMESTAMP</th>
                <th style={{ padding: '8px 10px' }}>CHAIN HASH</th>
                <th style={{ padding: '8px 10px' }}>PARENTS</th>
                <th style={{ padding: '8px 10px', textAlign: 'right' }}>ACTION</th>
              </tr>
            </thead>
            <tbody>
              {(selectedSeq !== null && (lineageData.lineage ?? []).length > 0 ? (lineageData.lineage ?? []) : (lineageData.events ?? [])).map((rawEv) => {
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
                      borderBottom: '1px solid var(--color-rule)',
                      background: isHighlighted ? 'rgba(232, 185, 74, 0.12)' : 'transparent',
                    }}
                  >
                    <td style={{ padding: '8px 10px', fontWeight: 800, color: 'var(--color-brass)' }}>#{ev.seq}</td>
                    <td style={{ padding: '8px 10px' }}>
                      <Badge variant={ev.event_type.includes('order') ? 'profit' : ev.event_type.includes('risk') ? 'warn' : 'neutral'}>
                        {ev.event_type}
                      </Badge>
                    </td>
                    <td style={{ padding: '8px 10px', color: 'var(--color-ink-muted)', fontVariantNumeric: 'tabular-nums' }}>
                      {new Date(ev.timestamp).toLocaleTimeString()}
                    </td>
                    <td style={{ padding: '8px 10px', fontFamily: 'monospace', fontSize: '11px', color: 'var(--color-ink-soft)' }} title={ev.chain_hash || ''}>
                      {ev.chain_hash ? `${ev.chain_hash.slice(0, 10)}...${ev.chain_hash.slice(-6)}` : '-'}
                    </td>
                    <td style={{ padding: '8px 10px' }}>
                      {ev.source_event_seqs && ev.source_event_seqs.length > 0 ? (
                        <div style={{ display: 'flex', gap: '4px' }}>
                          {ev.source_event_seqs.map((s: number) => (
                            <span key={s} style={{ fontSize: '11px', padding: '1px 4px', background: 'var(--color-surface)', border: '1px solid var(--color-rule)', borderRadius: '2px' }}>
                              #{s}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)' }}>origin</span>
                      )}
                    </td>
                    <td style={{ padding: '8px 10px', textAlign: 'right' }}>
                      <TypewriterButton
                        size="sm"
                        variant={isHighlighted ? 'primary' : 'secondary'}
                        onClick={() => {
                          setSelectedSeq(ev.seq);
                          fetchLineage(lineageCycleId, ev.seq);
                        }}
                      >
                        TRACE
                      </TypewriterButton>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  </div>
);
