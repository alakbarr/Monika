import React, { useState, useEffect, useRef, useCallback } from 'react';
import { api } from '../../lib/api';
import { getNativeBridge } from '../../lib/nativeBridge';
import type {
  CycleTraceSummaryResponse,
  GraphNodeItem as GraphNode,
  GraphStateResponse,
  TokenCyclesResponse,
} from '../../types/openapi';
import { GraphInspector } from './graph/GraphInspector';
import { GraphHeaderToolbar } from './graph/GraphHeaderToolbar';
import { GraphCanvasSvg } from './graph/GraphCanvasSvg';
import { GraphSteerModal } from './graph/GraphSteerModal';
import { computeGraphLayout, COMPACT_POSITIONS, WIDE_POSITIONS } from './graph/graphUtils';
import { ConfirmModal } from '../ui/ConfirmModal';

const NODE_WIDTH = 204;
const NODE_HEIGHT = 110;

export const GraphVisualizerPanel: React.FC = () => {
  const [graphData, setGraphData] = useState<GraphStateResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [selectedCycle, setSelectedCycle] = useState<string>('');
  const [selectedSymbol, setSelectedSymbol] = useState<string>('');
  const [layoutMode, setLayoutMode] = useState<'compact' | 'wide'>('compact');
  const [autoFit, setAutoFit] = useState<boolean>(true);

  const nodePositions = React.useMemo(() => {
    if (!graphData) return layoutMode === 'compact' ? COMPACT_POSITIONS : WIDE_POSITIONS;
    const edges = (graphData.edges ?? []).map((e) => ({
      from: String((e as { from?: string }).from ?? ''),
      to: String((e as { to?: string }).to ?? ''),
    }));
    return computeGraphLayout(graphData.nodes ?? [], edges, layoutMode);
  }, [graphData, layoutMode]);

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [copied, setCopied] = useState<boolean>(false);
  const [triggering, setTriggering] = useState<boolean>(false);
  const [triggerMsg, setTriggerMsg] = useState<string | null>(null);
  const [showConfirmCycleModal, setShowConfirmCycleModal] = useState<boolean>(false);

  const [showSteerModal, setShowSteerModal] = useState<boolean>(false);
  const [steerMessage, setSteerMessage] = useState<string>('');
  const [steerMode, setSteerMode] = useState<string>('steer');
  const [steerSymbols, setSteerSymbols] = useState<string>('');
  const [steerLoading, setSteerLoading] = useState<boolean>(false);

  const [cycleTrace, setCycleTrace] = useState<CycleTraceSummaryResponse | null>(null);
  const [cycleTokens, setCycleTokens] = useState<TokenCyclesResponse | null>(null);

  const [transform, setTransform] = useState<{ x: number; y: number; k: number }>({ x: 40, y: 30, k: 0.85 });
  const [isPanning, setIsPanning] = useState<boolean>(false);
  const panStartRef = useRef<{ startX: number; startY: number; initX: number; initY: number }>({ startX: 0, startY: 0, initX: 0, initY: 0 });
  const containerRef = useRef<HTMLDivElement>(null);
  const lastFetchedCycleRef = useRef<string | null>(null);
  const timersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

  const scheduleTimer = useCallback((fn: () => void, ms: number) => {
    const id = setTimeout(() => {
      timersRef.current.delete(id);
      fn();
    }, ms);
    timersRef.current.add(id);
  }, []);

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      timers.forEach((id) => clearTimeout(id));
      timers.clear();
    };
  }, []);

  const fitGraphToContainer = useCallback((mode: 'compact' | 'wide' = layoutMode) => {
    const el = containerRef.current;
    if (!el || !el.clientWidth || !el.clientHeight) return;
    const containerWidth = el.clientWidth;
    const containerHeight = el.clientHeight;

    const positions = Object.values(
      graphData
        ? computeGraphLayout(
            graphData.nodes ?? [],
            (graphData.edges ?? []).map((e) => ({
              from: String((e as { from?: string }).from ?? ''),
              to: String((e as { to?: string }).to ?? ''),
            })),
            mode
          )
        : mode === 'compact'
          ? COMPACT_POSITIONS
          : WIDE_POSITIONS
    );
    if (positions.length === 0) return;

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    positions.forEach((p) => {
      if (p.x < minX) minX = p.x;
      if (p.x + NODE_WIDTH > maxX) maxX = p.x + NODE_WIDTH;
      if (p.y < minY) minY = p.y;
      if (p.y + NODE_HEIGHT > maxY) maxY = p.y + NODE_HEIGHT;
    });

    if (mode === 'compact') {
      minX = Math.min(minX, 12);
      minY = Math.min(minY, 24);
      maxX = Math.max(maxX, 1520);
      maxY = Math.max(maxY, 470);
    }

    const padding = 12;
    const graphWidth = maxX - minX + padding * 2;
    const topReserved = 42;
    const usableHeight = Math.max(containerHeight - topReserved, 240);
    const graphHeight = maxY - minY + padding * 2;
    const clampedScale = Math.max(Math.min(containerWidth / graphWidth, usableHeight / graphHeight, 1.15), 0.35);

    setTransform({
      x: Math.round((containerWidth - (maxX - minX) * clampedScale) / 2 - minX * clampedScale),
      y: Math.round(topReserved + (usableHeight - (maxY - minY) * clampedScale) / 2 - minY * clampedScale),
      k: Number(clampedScale.toFixed(3)),
    });
  }, [graphData, layoutMode]);

  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const loadGraphState = useCallback(async (cycleId?: string, symbol?: string, isBackground: boolean = false) => {
    try {
      if (!isBackground && isMountedRef.current) setLoading(true);
      const [res, traceRes, tokensRes] = await Promise.all([
        api.graphState(cycleId, symbol || undefined),
        cycleId ? api.cycleTraceSummary(cycleId).catch(() => null) : Promise.resolve(null),
        api.tokenCycles(cycleId).catch(() => null),
      ]);
      if (!isMountedRef.current) return;
      setGraphData(res);
      setCycleTrace(traceRes);
      setCycleTokens(tokensRes);
      lastFetchedCycleRef.current = res.cycle_id;
      if (res.cycle_id && res.cycle_id !== selectedCycle) setSelectedCycle(res.cycle_id);
      setSelectedNodeId((curr) => curr || (res.nodes && res.nodes.length > 0 ? res.nodes[0].id : null));
    } catch (err) {
      console.error('Failed to load graph state:', err);
    } finally {
      if (!isBackground && isMountedRef.current) setLoading(false);
    }
  }, [selectedCycle]);

  useEffect(() => {
    loadGraphState(selectedCycle || undefined, selectedSymbol || undefined, false);
  }, [selectedCycle, selectedSymbol, loadGraphState]);

  useEffect(() => {
    const interval = setInterval(() => {
      loadGraphState(selectedCycle || undefined, selectedSymbol || undefined, true);
    }, 4000);
    return () => clearInterval(interval);
  }, [selectedCycle, selectedSymbol, loadGraphState]);

  useEffect(() => {
    const observer = new ResizeObserver(() => {
      if (autoFit) fitGraphToContainer();
    });
    observer.observe(containerRef.current!);
    return () => observer.disconnect();
  }, [autoFit, fitGraphToContainer]);

  useEffect(() => {
    if (autoFit && graphData) {
      const timer = setTimeout(() => fitGraphToContainer(), 50);
      return () => clearTimeout(timer);
    }
  }, [graphData, autoFit, fitGraphToContainer]);

  const handleZoom = (factor: number) => {
    setAutoFit(false);
    setTransform((curr) => ({ ...curr, k: Math.min(Math.max(curr.k * factor, 0.35), 2.2) }));
  };

  const handleReset = () => {
    setAutoFit(false);
    setTransform({ x: 40, y: 20, k: 0.85 });
  };

  const handleMouseDown = (e: React.MouseEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('g[style*="cursor: pointer"]')) return;
    setIsPanning(true);
    panStartRef.current = { startX: e.clientX, startY: e.clientY, initX: transform.x, initY: transform.y };
  };

  const handleMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!isPanning) return;
    const dx = e.clientX - panStartRef.current.startX;
    const dy = e.clientY - panStartRef.current.startY;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) setAutoFit(false);
    setTransform((curr) => ({ ...curr, x: panStartRef.current.initX + dx, y: panStartRef.current.initY + dy }));
  };

  const handleTriggerCycle = async () => {
    try {
      setTriggering(true);
      setTriggerMsg(null);
      const res = await api.triggerCycle(true, 'Manual trigger from LangGraph Visualizer');
      setTriggerMsg(`Cycle triggered successfully (${res.status || 'dispatched'})`);
      scheduleTimer(() => loadGraphState(), 1000);
    } catch (err: unknown) {
      setTriggerMsg(`Trigger failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setTriggering(false);
      scheduleTimer(() => setTriggerMsg(null), 6000);
    }
  };

  const handleCopyPayload = () => {
    void getNativeBridge().copyToClipboard(JSON.stringify(selectedNode!.output_payload, null, 2));
    setCopied(true);
    scheduleTimer(() => setCopied(false), 2000);
  };

  const handleSendSteer = async () => {
    try {
      setSteerLoading(true);
      const symList = steerSymbols.split(',').map((s) => s.trim().toUpperCase()).filter(Boolean);
      await api.steer({ message: steerMessage.trim(), mode: steerMode, symbols: symList.length > 0 ? symList : undefined });
      setTriggerMsg(`Steer directive successfully dispatched (${steerMode})`);
      setShowSteerModal(false);
      setSteerMessage('');
      setSteerSymbols('');
      scheduleTimer(() => setTriggerMsg(null), 6000);
    } catch (err: unknown) {
      setTriggerMsg(`Steer failed: ${err instanceof Error ? err.message : String(err)}`);
      scheduleTimer(() => setTriggerMsg(null), 6000);
    } finally {
      setSteerLoading(false);
    }
  };

  const selectedNode = (graphData?.nodes ?? []).find((n: GraphNode) => n.id === selectedNodeId) || null;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', height: '100%' }}>
      <GraphHeaderToolbar
        graphData={graphData}
        loading={loading}
        selectedCycle={selectedCycle}
        onSelectCycle={setSelectedCycle}
        selectedSymbol={selectedSymbol}
        onSelectSymbol={setSelectedSymbol}
        onOpenSteer={() => setShowSteerModal(true)}
        onZoom={handleZoom}
        onReset={handleReset}
        onTriggerCycle={() => setShowConfirmCycleModal(true)}
        triggering={triggering}
        layoutMode={layoutMode}
        onChangeLayoutMode={(mode) => {
          setLayoutMode(mode);
          if (autoFit) fitGraphToContainer(mode);
        }}
        autoFit={autoFit}
        onToggleAutoFit={() => {
          const next = !autoFit;
          setAutoFit(next);
          if (next) fitGraphToContainer();
        }}
        triggerMsg={triggerMsg}
      />

      <div className={selectedNode ? 'ws-sys-dag-grid' : 'ws-sys-dag-grid--solo'}>
        <GraphCanvasSvg
          containerRef={containerRef}
          graphData={graphData}
          loading={loading}
          layoutMode={layoutMode}
          transform={transform}
          isPanning={isPanning}
          autoFit={autoFit}
          nodePositions={nodePositions}
          nodeWidth={NODE_WIDTH}
          nodeHeight={NODE_HEIGHT}
          selectedNodeId={selectedNodeId}
          onSelectNode={setSelectedNodeId}
          onMouseDown={handleMouseDown}
          onMouseMove={handleMouseMove}
          onMouseUp={() => setIsPanning(false)}
          onMouseLeave={() => setIsPanning(false)}
        />

        {selectedNode && (
          <GraphInspector
            selectedNode={selectedNode}
            onClose={() => setSelectedNodeId(null)}
            copied={copied}
            onCopyPayload={handleCopyPayload}
            cycleTrace={cycleTrace}
            cycleTokens={cycleTokens}
          />
        )}
      </div>

      <GraphSteerModal
        isOpen={showSteerModal}
        onClose={() => setShowSteerModal(false)}
        steerMessage={steerMessage}
        setSteerMessage={setSteerMessage}
        steerMode={steerMode}
        setSteerMode={setSteerMode}
        steerSymbols={steerSymbols}
        setSteerSymbols={setSteerSymbols}
        steerLoading={steerLoading}
        onSend={handleSendSteer}
      />

      <ConfirmModal
        isOpen={showConfirmCycleModal}
        title="Execute LangGraph Architecture Cycle"
        actionSummary="Are you sure you want to manually trigger an execution cycle across the 5-stage pipeline?"
        details="This will evaluate Macro Reality, Tactical Confluence & SMC, Adversarial Debate, RiskGate Fortress, and Order Execution."
        confirmLabel="Run Cycle"
        cancelLabel="Cancel"
        onConfirm={() => {
          setShowConfirmCycleModal(false);
          handleTriggerCycle();
        }}
        onCancel={() => setShowConfirmCycleModal(false)}
      />
    </div>
  );
};
