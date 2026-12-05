import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../../lib/api';
import { UI_REFRESH_DRAWINGS_EVENT } from '../../../store/uiBridgeCommands';
import { normalizeDrawingItem, requiredPointsForTool } from './geometry';
import { ChartDrawingsPrimitive } from './DrawingPrimitive';
import type { ChartDrawingPoint, DrawingToolId, NormalizedChartDrawing } from './types';

export function useChartDrawings(symbol: string, timeframe: string) {
  const [drawings, setDrawings] = useState<NormalizedChartDrawing[]>([]);
  const [activeTool, setActiveTool] = useState<DrawingToolId>('cursor');
  const [draftPoints, setDraftPoints] = useState<ChartDrawingPoint[]>([]);
  const [selectedDrawingId, setSelectedDrawingId] = useState<string | null>(null);
  const [textDraftLabel, setTextDraftLabel] = useState<string>('');
  const [busy, setBusy] = useState<boolean>(false);
  const [drawingError, setDrawingError] = useState<string | null>(null);

  const primitiveRef = useRef<ChartDrawingsPrimitive>(new ChartDrawingsPrimitive());
  const draftRef = useRef<ChartDrawingPoint[]>([]);
  const activeToolRef = useRef<DrawingToolId>('cursor');
  const textLabelRef = useRef<string>('');
  const symbolRef = useRef<string>(symbol);
  const timeframeRef = useRef<string>(timeframe);

  draftRef.current = draftPoints;
  activeToolRef.current = activeTool;
  textLabelRef.current = textDraftLabel;
  symbolRef.current = symbol;
  timeframeRef.current = timeframe;

  useEffect(() => {
    primitiveRef.current.setState({
      drawings,
      selectedId: selectedDrawingId,
      draftPoints,
      activeTool: activeTool === 'cursor' ? null : activeTool,
    });
  }, [drawings, selectedDrawingId, draftPoints, activeTool]);

  useEffect(() => {
    let active = true;
    const loadDrawings = () => {
      const sym = (symbol || '').trim().toUpperCase();
      setDraftPoints([]);
      setSelectedDrawingId(null);
      setDrawingError(null);
      if (!sym) {
        setDrawings([]);
        return;
      }
      api
        .marketDrawings(sym)
        .then((res) => {
          if (!active) return;
          const parsed = (res.items ?? [])
            .map(normalizeDrawingItem)
            .filter((d): d is NormalizedChartDrawing => d !== null);
          setDrawings(parsed);
        })
        .catch((err) => {
          if (!active) return;
          setDrawingError(err instanceof Error ? err.message : 'Unable to load chart drawings.');
          setDrawings([]);
        });
    };
    loadDrawings();
    const handleRefreshEvent = () => loadDrawings();
    window.addEventListener(UI_REFRESH_DRAWINGS_EVENT, handleRefreshEvent);
    return () => {
      active = false;
      window.removeEventListener(UI_REFRESH_DRAWINGS_EVENT, handleRefreshEvent);
    };
  }, [symbol]);

  const handleSelectTool = useCallback((tool: DrawingToolId) => {
    setActiveTool(tool);
    setDraftPoints([]);
    setSelectedDrawingId(null);
    setDrawingError(null);
  }, []);

  const handleDeleteSelected = useCallback(async () => {
    if (!selectedDrawingId) return;
    setBusy(true);
    setDrawingError(null);
    try {
      await api.deleteMarketDrawing(selectedDrawingId);
      setDrawings((prev) => prev.filter((d) => d.id !== selectedDrawingId));
      setSelectedDrawingId(null);
    } catch (err) {
      setDrawingError(err instanceof Error ? err.message : 'Failed to delete drawing.');
    } finally {
      setBusy(false);
    }
  }, [selectedDrawingId]);

  const handleClearAll = useCallback(async () => {
    if (drawings.length === 0) return;
    setBusy(true);
    setDrawingError(null);
    try {
      const results = await Promise.allSettled(
        drawings.map((d) => api.deleteMarketDrawing(d.id).then(() => d.id))
      );
      const deletedIds = new Set<string>();
      for (const r of results) {
        if (r.status === 'fulfilled') deletedIds.add(r.value);
      }
      setDrawings((prev) => prev.filter((d) => !deletedIds.has(d.id)));
      setSelectedDrawingId(null);
    } finally {
      setBusy(false);
    }
  }, [drawings]);

  const handleChartCoordinateClick = useCallback(
    async (point: ChartDrawingPoint | null, screenPt: { x: number; y: number } | null) => {
      const tool = activeToolRef.current;
      if (tool === 'cursor') {
        if (screenPt) {
          const hitId = primitiveRef.current.findHitDrawingId(screenPt.x, screenPt.y);
          setSelectedDrawingId(hitId);
        } else {
          setSelectedDrawingId(null);
        }
        return;
      }

      if (!point) return;
      const needed = requiredPointsForTool(tool);
      const nextPoints = [...draftRef.current, point];
      if (nextPoints.length < needed) {
        setDraftPoints(nextPoints);
        return;
      }

      setDraftPoints([]);
      setBusy(true);
      setDrawingError(null);
      try {
        const label = tool === 'text' ? textLabelRef.current.trim() || 'NOTE' : undefined;
        const res = await api.createMarketDrawing(symbolRef.current, {
          drawing_type: tool,
          timeframe: timeframeRef.current || 'H4',
          label,
          points: nextPoints.map((pt) => ({ time: pt.time, price: pt.price })),
        });
        const created = res.drawing ? normalizeDrawingItem(res.drawing) : null;
        if (created) {
          setDrawings((prev) => [...prev, created]);
          setSelectedDrawingId(created.id);
        }
        setActiveTool('cursor');
      } catch (err) {
        setDrawingError(err instanceof Error ? err.message : 'Failed to save drawing.');
      } finally {
        setBusy(false);
      }
    },
    []
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setDraftPoints([]);
        setActiveTool('cursor');
        setSelectedDrawingId(null);
        return;
      }
      const targetTag = (e.target as HTMLElement | null)?.tagName;
      if (targetTag === 'INPUT' || targetTag === 'TEXTAREA' || targetTag === 'SELECT') {
        return;
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && selectedDrawingId) {
        void handleDeleteSelected();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [handleDeleteSelected, selectedDrawingId]);

  return {
    primitive: primitiveRef.current,
    drawings,
    activeTool,
    draftPoints,
    selectedDrawingId,
    textDraftLabel,
    setTextDraftLabel,
    busy,
    drawingError,
    handleSelectTool,
    handleDeleteSelected,
    handleClearAll,
    handleChartCoordinateClick,
  };
}
