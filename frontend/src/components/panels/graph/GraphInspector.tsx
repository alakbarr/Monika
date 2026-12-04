import React from 'react';
import { CheckCircle2, Clock, AlertCircle, X, Copy, Check, Activity, Coins } from 'lucide-react';
import type {
  CycleTraceSummaryResponse,
  GraphNodeItem as GraphNode,
  TokenCyclesResponse,
} from '../../../types/openapi';
import { getStageKicker, getStatusColor } from './graphUtils';

interface GraphInspectorProps {
  selectedNode: GraphNode;
  onClose: () => void;
  copied: boolean;
  onCopyPayload: () => void;
  cycleTrace?: CycleTraceSummaryResponse | null;
  cycleTokens?: (TokenCyclesResponse & { total_tokens?: number | null }) | null;
}

export const GraphInspector: React.FC<GraphInspectorProps> = ({
  selectedNode,
  onClose,
  copied,
  onCopyPayload,
  cycleTrace,
  cycleTokens,
}) => {
  return (
    <aside
      className="ws-surface"
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 0,
      }}
    >
      {/* Inspector Header */}
      <div
        className="ws-section-head"
        style={{
          padding: '12px 14px',
          alignItems: 'flex-start',
          flexWrap: 'nowrap',
        }}
      >
        <div style={{ minWidth: 0 }}>
          <div style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)', letterSpacing: '0.05em' }}>
            {getStageKicker(selectedNode.id, selectedNode.stage)}
          </div>
          <h3
            style={{
              margin: '2px 0 0 0',
              fontFamily: 'var(--font-display)',
              fontSize: '18px',
              fontWeight: 600,
              color: 'var(--color-ink)',
            }}
          >
            {selectedNode.name}
          </h3>
          <div
            style={{
              fontSize: '11px',
              color: 'var(--color-ink-muted)',
              marginTop: 2,
              fontFamily: 'var(--font-mono)',
            }}
          >
            NODE ID: {selectedNode.id}
          </div>
        </div>

        <button
          type="button"
          onClick={onClose}
          className="ws-icon-btn"
          title="Close Inspector"
          aria-label="Close Inspector"
        >
          <X size={14} />
        </button>
      </div>

      {/* Inspector Body Scroll */}
      <div
        style={{
          padding: '14px',
          overflowY: 'auto',
          flex: 1,
          minHeight: 0,
        }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', paddingBottom: '8px' }}>
          {/* Status & Timing Metrics */}
          <div className="ws-sys-kpi-2x2">
            <div className="ws-mini-card" style={{ padding: '9px 11px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>STATUS</span>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '5px',
                  marginTop: 3,
                  fontSize: '12px',
                  fontWeight: 600,
                  color: getStatusColor(selectedNode.status as 'done' | 'running' | 'pending' | 'failed' | 'skipped'),
                  textTransform: 'uppercase',
                  fontFamily: 'var(--font-mono)',
                }}
              >
                {selectedNode.status === 'done' && <CheckCircle2 size={13} />}
                {selectedNode.status === 'running' && <Clock size={13} />}
                {selectedNode.status === 'failed' && <AlertCircle size={13} />}
                {selectedNode.status === 'skipped' && <Activity size={13} />}
                <span>{selectedNode.status}</span>
              </div>
            </div>

            <div className="ws-mini-card" style={{ padding: '9px 11px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>DURATION</span>
              <div
                className="tabular-nums"
                style={{
                  marginTop: 3,
                  fontSize: '12px',
                  fontWeight: 600,
                  fontFamily: 'var(--font-mono)',
                  color: 'var(--color-ink)',
                }}
              >
                {selectedNode.status === 'skipped' ? 'BYPASSED' : `${((selectedNode.duration_ms ?? 0) / 1000).toFixed(2)}s`}
              </div>
            </div>

            <div className="ws-mini-card" style={{ padding: '9px 11px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>TOKENS (IN/OUT)</span>
              <div
                className="tabular-nums"
                style={{
                  marginTop: 3,
                  fontSize: '12px',
                  fontWeight: 600,
                  fontFamily: 'var(--font-mono)',
                  color: (selectedNode.tokens?.total ?? 0) > 0 ? 'var(--color-ink)' : 'var(--color-ink-secondary)',
                }}
              >
                {(selectedNode.tokens?.total ?? 0) > 0 ? (
                  `${selectedNode.tokens?.input ?? 0} / ${selectedNode.tokens?.output ?? 0}`
                ) : selectedNode.id === 'execution' ? (
                  <span style={{ fontSize: '11px' }}>0 (Deterministic MT5)</span>
                ) : selectedNode.id === 'risk_gate' ? (
                  <span style={{ fontSize: '11px' }}>0 (Rule-Based Fortress)</span>
                ) : selectedNode.status === 'skipped' ? (
                  <span style={{ fontSize: '11px' }}>0 (Skipped)</span>
                ) : (
                  '0 / 0'
                )}
              </div>
            </div>

            <div className="ws-mini-card" style={{ padding: '9px 11px' }}>
              <span className="ws-kpi-label" style={{ fontSize: '10.5px', fontFamily: 'var(--font-mono)' }}>EST. COST</span>
              <div
                className="tabular-nums"
                style={{
                  marginTop: 3,
                  fontSize: '12px',
                  fontWeight: 600,
                  fontFamily: 'var(--font-mono)',
                  color: 'var(--color-gain)',
                }}
              >
                ${(selectedNode.tokens?.cost_usd ?? 0).toFixed(4)}
              </div>
            </div>
          </div>

          {/* Error Alert if Failed */}
          {selectedNode.error && (
            <div
              style={{
                padding: '10px 12px',
                background: 'var(--color-loss-bg)',
                border: '1px solid var(--color-loss-border)',
                borderRadius: '8px',
                color: 'var(--color-loss)',
                fontSize: '11.5px',
                display: 'flex',
                alignItems: 'flex-start',
                gap: '8px',
              }}
            >
              <AlertCircle size={15} style={{ flexShrink: 0, marginTop: 1 }} />
              <div>
                <strong style={{ textTransform: 'uppercase' }}>Node Execution Error:</strong>
                <div style={{ marginTop: 4, fontFamily: 'var(--font-mono)' }}>
                  {selectedNode.error}
                </div>
              </div>
            </div>
          )}

          {/* Input Summary Section */}
          <div>
            <span style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
              INPUT SUMMARY
            </span>
            <div
              className="ws-mini-card"
              style={{
                marginTop: 6,
                fontSize: '12px',
                color: 'var(--color-ink)',
                fontFamily: 'var(--font-mono)',
                lineHeight: 1.5,
              }}
            >
              {selectedNode.input_summary || 'Standard pipeline state inputs'}
            </div>
          </div>

          {/* Output Decision / Payload Section */}
          <div>
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                marginBottom: 6,
              }}
            >
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                OUTPUT DECISION PAYLOAD
              </span>
              <button
                type="button"
                onClick={onCopyPayload}
                disabled={!selectedNode.output_payload}
                className="ws-btn-subtle"
                style={{ fontSize: '11px', padding: '2px 8px' }}
              >
                {copied ? <Check size={11} /> : <Copy size={11} />}
                <span>{copied ? 'COPIED' : 'COPY JSON'}</span>
              </button>
            </div>

            <div
              className="ws-mini-card"
              style={{
                maxHeight: '220px',
                overflowY: 'auto',
              }}
            >
              <pre
                style={{
                  margin: 0,
                  fontSize: '11px',
                  fontFamily: 'var(--font-mono)',
                  color: 'var(--color-ink)',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-all',
                  lineHeight: 1.5,
                }}
              >
                {selectedNode.output_payload
                  ? JSON.stringify(selectedNode.output_payload, null, 2)
                  : selectedNode.status === 'skipped'
                    ? `Node execution bypassed: ${selectedNode.input_summary}`
                    : selectedNode.status === 'pending'
                      ? 'Node has not executed yet in this cycle (Pending upstream step completion)'
                      : 'No output payload recorded for this node'}
              </pre>
            </div>
          </div>

          {/* Cycle Telemetry Summary */}
          {cycleTrace && (
            <div style={{ borderTop: '1px solid var(--color-rule-soft)', paddingTop: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '8px' }}>
                <Activity size={13} color="var(--color-ink-muted)" />
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                  CYCLE TRACE TELEMETRY — {cycleTrace.cycle_id || 'ACTIVE'}
                </span>
              </div>
              <div className="ws-sys-kpi-2x2" style={{ fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
                <div className="ws-mini-card" style={{ padding: '7px 9px' }}>
                  <span style={{ color: 'var(--color-ink-muted)' }}>Spans: </span>
                  <strong style={{ color: 'var(--color-ink)' }}>
                    {cycleTrace.spans?.length ??
                      (cycleTrace.summary?.span_count != null ? String(cycleTrace.summary.span_count) : '—')}
                  </strong>
                </div>
                <div className="ws-mini-card" style={{ padding: '7px 9px' }}>
                  <span style={{ color: 'var(--color-ink-muted)' }}>Root: </span>
                  <strong style={{ color: 'var(--color-ink)' }}>
                    {cycleTrace.summary?.root_name != null ? String(cycleTrace.summary.root_name) : 'Workflow'}
                  </strong>
                </div>
              </div>
            </div>
          )}

          {/* Cycle Token Cost Attribution */}
          {cycleTokens && (
            <div style={{ borderTop: '1px solid var(--color-rule-soft)', paddingTop: '12px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginBottom: '8px' }}>
                <Coins size={13} color="var(--color-gain)" />
                <span style={{ fontFamily: 'var(--font-mono)', fontSize: '10.5px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>
                  CYCLE TOKEN ATTRIBUTION
                </span>
              </div>
              <div className="ws-mini-card" style={{ padding: '9px 11px', fontSize: '11.5px', fontFamily: 'var(--font-mono)' }}>
                {cycleTokens.total_cost_usd != null && (
                  <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '4px' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Cycle Cost:</span>
                    <strong style={{ color: 'var(--color-gain)' }}>${Number(cycleTokens.total_cost_usd).toFixed(4)}</strong>
                  </div>
                )}
                {cycleTokens.total_tokens != null && (
                  <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                    <span style={{ color: 'var(--color-ink-muted)' }}>Total Tokens:</span>
                    <strong style={{ color: 'var(--color-ink)' }}>{Number(cycleTokens.total_tokens).toLocaleString()}</strong>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </aside>
  );
};
