import React, { useState } from 'react';
import type { TraceSpanItem } from '../../../types/ui';

export const TraceWaterfallTimeline: React.FC<{ data: unknown }> = ({ data }) => {
  const [showJson, setShowJson] = useState(false);
  const [selectedSpan, setSelectedSpan] = useState<{
    id: string;
    name: string;
    kind: string;
    start: number;
    end: number;
    duration: number;
    depth: number;
    status: string;
    attributes: Record<string, unknown>;
  } | null>(null);

  const dataObj = (data && typeof data === 'object' ? data : {}) as {
    roots?: TraceSpanItem[];
    span_id?: string;
  };
  const roots: TraceSpanItem[] = Array.isArray(dataObj.roots)
    ? dataObj.roots
    : Array.isArray(data)
      ? (data as TraceSpanItem[])
      : dataObj.span_id
        ? [dataObj as unknown as TraceSpanItem]
        : [];

  const flatSpans: Array<{
    id: string;
    name: string;
    kind: string;
    start: number;
    end: number;
    duration: number;
    depth: number;
    status: string;
    attributes: Record<string, unknown>;
  }> = [];

  let minTime = Infinity;
  let maxTime = -Infinity;

  const traverse = (node: TraceSpanItem | null | undefined, depth = 0, path = '0') => {
    if (!node) return;
    const start = new Date(node.start_time || 0).getTime();
    const dur = Number(node.duration_ms || 0);
    const end = node.end_time ? new Date(node.end_time).getTime() : start + dur;

    if (start > 0) {
      if (start < minTime) minTime = start;
      if (end > maxTime) maxTime = end;
    }

    flatSpans.push({
      id: node.span_id || `span-${path}`,
      name: node.name || 'unnamed',
      kind: node.kind || 'span',
      start,
      end,
      duration: dur,
      depth,
      status: node.status || 'ok',
      attributes: node.attributes || {},
    });

    if (Array.isArray(node.children)) {
      node.children.forEach((c, idx) => traverse(c, depth + 1, `${path}.${idx}`));
    }
  };

  roots.forEach((r, idx) => traverse(r, 0, String(idx)));

  const totalRange = Math.max(1, maxTime - minTime);

  const getKindColor = (kind: string) => {
    switch (kind.toLowerCase()) {
      case 'cycle':
        return 'var(--color-loss)';
      case 'node':
        return 'var(--color-info)';
      case 'llm':
        return 'var(--color-warn)';
      case 'tool':
        return 'var(--color-gain)';
      default:
        return 'var(--color-ink-muted)';
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px' }}>
        <button
          type="button"
          className="ws-btn-subtle"
          onClick={() => setShowJson(!showJson)}
        >
          {showJson ? 'SWITCH TO WATERFALL' : 'VIEW RAW JSON'}
        </button>
      </div>

      {showJson ? (
        <pre
          style={{
            margin: 0,
            background: 'var(--color-well-sunken)',
            border: '1px solid var(--color-rule-soft)',
            padding: '12px',
            borderRadius: '8px',
            fontSize: '11px',
            fontFamily: 'var(--font-mono)',
            overflowX: 'auto',
            maxHeight: '350px',
          }}
        >
          <code>{JSON.stringify(data, null, 2)}</code>
        </pre>
      ) : flatSpans.length === 0 ? (
        <div style={{ padding: '20px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
          No span nodes found in trace tree.
        </div>
      ) : (
        <div
          className="ws-mini-card"
          style={{
            padding: '12px',
            maxHeight: '380px',
            overflowY: 'auto',
          }}
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {flatSpans.map((span) => {
              const relStart = span.start > 0 && minTime < Infinity ? Math.max(0, span.start - minTime) : 0;
              const leftPct = (relStart / totalRange) * 100;
              const widthPct = Math.max(1.5, (span.duration / totalRange) * 100);
              const isSelected = selectedSpan?.id === span.id;
              const barColor = getKindColor(span.kind);

              return (
                <div
                  key={span.id}
                  onClick={() => setSelectedSpan(isSelected ? null : span)}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: '12px',
                    padding: '5px 8px',
                    borderRadius: '6px',
                    background: isSelected ? 'var(--color-well-hover)' : 'var(--color-canvas)',
                    border: `1px solid ${isSelected ? 'var(--color-rule-strong)' : 'transparent'}`,
                    cursor: 'pointer',
                    fontSize: '11px',
                    fontFamily: 'var(--font-mono)',
                  }}
                >
                  <div style={{ width: '240px', minWidth: '240px', display: 'flex', alignItems: 'center', gap: '6px', paddingLeft: `${span.depth * 14}px`, overflow: 'hidden' }}>
                    <span
                      style={{
                        padding: '1px 5px',
                        fontSize: '10px',
                        fontWeight: 700,
                        borderRadius: '4px',
                        border: `1px solid ${barColor}`,
                        color: barColor,
                        textTransform: 'uppercase',
                        flexShrink: 0,
                      }}
                    >
                      {span.kind}
                    </span>
                    <span style={{ fontWeight: 600, color: 'var(--color-ink)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={span.name}>
                      {span.name}
                    </span>
                  </div>

                  <div style={{ flex: 1, height: '12px', background: 'var(--color-well-hover)', borderRadius: '999px', position: 'relative', overflow: 'hidden' }}>
                    <div
                      style={{
                        position: 'absolute',
                        left: `${leftPct}%`,
                        width: `${Math.min(100 - leftPct, widthPct)}%`,
                        height: '100%',
                        background: barColor,
                        opacity: 0.9,
                        borderRadius: '999px',
                        transition: 'width 0.2s ease',
                      }}
                      title={`${span.name} (${span.duration.toFixed(1)}ms)`}
                    />
                  </div>

                  <div className="tabular-nums" style={{ width: '110px', minWidth: '110px', textAlign: 'right', color: 'var(--color-ink-muted)', fontSize: '11px' }}>
                    <span style={{ fontWeight: 600, color: 'var(--color-ink)' }}>
                      {span.duration < 1000 ? `${span.duration.toFixed(0)}ms` : `${(span.duration / 1000).toFixed(2)}s`}
                    </span>
                    {span.attributes?.total_tokens != null ? (
                      <span style={{ marginLeft: '4px', color: 'var(--color-warn)' }}>
                        {String(span.attributes.total_tokens)}t
                      </span>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>

          {selectedSpan && (
            <div style={{ marginTop: '12px', padding: '10px 12px', borderTop: '1px solid var(--color-rule-soft)', background: 'var(--color-canvas)', borderRadius: '8px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}>
              <div style={{ fontWeight: 700, color: 'var(--color-ink)', marginBottom: '6px' }}>
                Span: {selectedSpan.name} [{selectedSpan.kind}] — Duration: {selectedSpan.duration}ms
              </div>
              <pre style={{ margin: 0, fontSize: '11px', maxHeight: '160px', overflowY: 'auto' }}>
                <code>{JSON.stringify(selectedSpan.attributes, null, 2)}</code>
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
