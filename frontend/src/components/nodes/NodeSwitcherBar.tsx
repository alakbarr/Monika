import React, { useEffect, useRef, useState } from 'react';
import { ArrowLeftRight, ChevronDown, Plus, RefreshCw, Server, Settings2 } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { nodeRegistry, useNodeRegistry } from '../../lib/nodeRegistry';
import { useDashboardStore } from '../../store/dashboardStore';
import type { ExecutionLeaseStatusResponse } from '../../types/openapi';

interface NodeSwitcherBarProps {
  onOpenAddNode?: () => void;
  onOpenSyncVps?: () => void;
  onOpenSetup?: () => void;
}

export const NodeSwitcherBar: React.FC<NodeSwitcherBarProps> = ({
  onOpenAddNode,
  onOpenSyncVps,
  onOpenSetup,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];
  const { nodes, activeNode, activeNodeId, zeroNodeIdle } = useNodeRegistry();
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);

  const [open, setOpen] = useState(false);
  const [switchingId, setSwitchingId] = useState<string | null>(null);
  const [lease, setLease] = useState<ExecutionLeaseStatusResponse | null>(null);
  const [switchError, setSwitchError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    const handleOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('keydown', handleKey);
    document.addEventListener('mousedown', handleOutside);
    return () => {
      window.removeEventListener('keydown', handleKey);
      document.removeEventListener('mousedown', handleOutside);
    };
  }, [open]);

  useEffect(() => {
    if (!open || !isAuthenticated || zeroNodeIdle) return;
    let active = true;
    api
      .executionLeaseStatus()
      .then((res) => {
        if (active) setLease(res);
      })
      .catch(() => {
        if (active) setLease(null);
      });
    return () => {
      active = false;
    };
  }, [open, isAuthenticated, zeroNodeIdle, activeNodeId]);

  const handleSelectNode = async (nodeId: string) => {
    setSwitchingId(nodeId);
    setSwitchError(null);
    try {
      const profile = await nodeRegistry.switchActiveNode(nodeId);
      setOpen(false);
      void nodeRegistry.probeNodeEndpoints(profile);
    } catch (err) {
      setSwitchError(err instanceof Error ? err.message : 'Unable to switch active node.');
    } finally {
      setSwitchingId(null);
    }
  };

  const activeLabel = activeNode ? activeNode.label : zeroNodeIdle ? '0 Nodes' : 'This Desk';

  return (
    <div ref={containerRef} style={{ position: 'relative', display: 'inline-flex', alignItems: 'center' }}>
      <button
        type="button"
        aria-label="Node Switcher"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        className="ws-btn-subtle"
        style={{ height: '28px', padding: '0 9px', fontSize: '11px', fontFamily: 'var(--font-mono)' }}
      >
        <Server size={12} />
        <span>{activeLabel}</span>
        <ChevronDown size={12} />
      </button>

      {open && (
        <div
          role="menu"
          aria-label="Node Switcher Menu"
          className="ws-surface"
          style={{
            position: 'absolute',
            top: '34px',
            left: 0,
            minWidth: '270px',
            zIndex: 500,
            background: 'var(--color-canvas)',
            border: '1px solid var(--color-rule-strong)',
            boxShadow: 'var(--shadow-modal)',
            padding: '10px',
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '10.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            <span>ACTIVE NODE CONTROL</span>
            {lease && (
              <span className={`ws-pill ${lease.holding_live_lease ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
                {lease.holding_live_lease ? 'LIVE LEASE' : 'STANDBY'}
              </span>
            )}
          </div>

          {nodes.length === 0 ? (
            <div style={{ fontSize: '11.5px', color: 'var(--color-ink-secondary)', fontFamily: 'var(--font-mono)' }}>
              {zeroNodeIdle ? 'No remote nodes paired yet.' : 'Connected to local same-origin node.'}
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              {nodes.map((node) => {
                const isActive = node.nodeId === activeNode?.nodeId;
                return (
                  <button
                    key={node.nodeId}
                    type="button"
                    role="menuitem"
                    disabled={switchingId === node.nodeId}
                    onClick={() => void handleSelectNode(node.nodeId)}
                    className={isActive ? 'ws-btn-primary' : 'ws-btn-subtle'}
                    style={{ justifyContent: 'space-between', width: '100%' }}
                  >
                    <span>
                      {node.label} ({node.mode.toUpperCase()})
                    </span>
                    <span style={{ fontSize: '10px', opacity: 0.85 }}>
                      {switchingId === node.nodeId ? '...' : isActive ? 'ACTIVE' : 'SWITCH'}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {switchError && (
            <div role="alert" style={{ fontSize: '11px', color: 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
              {switchError}
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', paddingTop: '6px', borderTop: '1px solid var(--color-rule-soft)' }}>
            {onOpenAddNode && (
              <button
                type="button"
                className="ws-btn-subtle"
                style={{ justifyContent: 'flex-start', width: '100%' }}
                onClick={() => {
                  setOpen(false);
                  onOpenAddNode();
                }}
              >
                <Plus size={12} />
                <span>{t.nodeAddBtn}</span>
              </button>
            )}
            {onOpenSyncVps && (
              <button
                type="button"
                className="ws-btn-subtle"
                style={{ justifyContent: 'flex-start', width: '100%' }}
                onClick={() => {
                  setOpen(false);
                  onOpenSyncVps();
                }}
              >
                <ArrowLeftRight size={12} />
                <span>{t.nodeSyncBtn}</span>
              </button>
            )}
            {onOpenSetup && (
              <button
                type="button"
                className="ws-btn-subtle"
                style={{ justifyContent: 'flex-start', width: '100%' }}
                onClick={() => {
                  setOpen(false);
                  onOpenSetup();
                }}
              >
                <Settings2 size={12} />
                <span>{t.nodeSetupBtn}</span>
              </button>
            )}
            {activeNode && (
              <button
                type="button"
                className="ws-btn-subtle"
                style={{ justifyContent: 'flex-start', width: '100%' }}
                onClick={() => void nodeRegistry.probeNodeEndpoints(activeNode)}
              >
                <RefreshCw size={12} />
                <span>Probe Endpoint Failover</span>
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
