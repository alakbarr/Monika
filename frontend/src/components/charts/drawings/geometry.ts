import type { ChartDrawingItem } from '../../../types/openapi';
import type {
  ChartDrawingPoint,
  DrawingToolId,
  NormalizedChartDrawing,
  PersistedDrawingType,
  ScreenPoint,
} from './types';

export const FIB_LEVELS: ReadonlyArray<{ ratio: number; label: string }> = [
  { ratio: 0, label: '0.0%' },
  { ratio: 0.236, label: '23.6%' },
  { ratio: 0.382, label: '38.2%' },
  { ratio: 0.5, label: '50.0%' },
  { ratio: 0.618, label: '61.8%' },
  { ratio: 0.786, label: '78.6%' },
  { ratio: 1, label: '100.0%' },
];

const VALID_DRAWING_TYPES: ReadonlySet<string> = new Set([
  'trendline',
  'horizontal',
  'ray',
  'rect',
  'fib',
  'text',
]);

export function requiredPointsForTool(tool: DrawingToolId): number {
  if (tool === 'cursor') return 0;
  if (tool === 'horizontal' || tool === 'text') return 1;
  return 2;
}

export function normalizeDrawingPoint(raw: Record<string, unknown>): ChartDrawingPoint | null {
  const rawTime = raw.time;
  const rawPrice = raw.price;
  const time = typeof rawTime === 'number' ? rawTime : Number(rawTime);
  const price = typeof rawPrice === 'number' ? rawPrice : Number(rawPrice);
  if (!Number.isFinite(time) || !Number.isFinite(price)) {
    return null;
  }
  return { time, price };
}

export function normalizeDrawingItem(item: ChartDrawingItem): NormalizedChartDrawing | null {
  if (!VALID_DRAWING_TYPES.has(item.drawing_type)) {
    return null;
  }
  const pts: ChartDrawingPoint[] = [];
  for (const rawPt of item.points ?? []) {
    const parsed = normalizeDrawingPoint(rawPt);
    if (parsed) pts.push(parsed);
  }
  const req = requiredPointsForTool(item.drawing_type as DrawingToolId);
  if (pts.length < req) {
    return null;
  }
  const rawStyle = item.style ?? {};
  const color =
    typeof rawStyle.color === 'string' && rawStyle.color.trim().length > 0
      ? rawStyle.color
      : '#b8860b';
  const rawWidth = Number(rawStyle.lineWidth);
  const lineWidth = Number.isFinite(rawWidth) && rawWidth > 0 ? rawWidth : 1.5;
  return {
    id: item.id,
    drawing_type: item.drawing_type as PersistedDrawingType,
    points: pts,
    label: item.label ?? null,
    color,
    lineWidth,
  };
}

export function distanceToSegment(
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number
): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const lenSq = dx * dx + dy * dy;
  if (lenSq <= 0) {
    return Math.hypot(px - x1, py - y1);
  }
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq));
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

export function extendRayEndpoint(
  p1: ScreenPoint,
  p2: ScreenPoint,
  canvasWidth: number,
  canvasHeight: number
): ScreenPoint {
  const dx = p2.x - p1.x;
  const dy = p2.y - p1.y;
  if (dx === 0 && dy === 0) {
    return { x: canvasWidth, y: p1.y };
  }
  const maxSpan = Math.max(canvasWidth, canvasHeight, 2000) * 2;
  const mag = Math.hypot(dx, dy);
  return {
    x: p1.x + (dx / mag) * maxSpan,
    y: p1.y + (dy / mag) * maxSpan,
  };
}

export function distanceToRay(
  px: number,
  py: number,
  x1: number,
  y1: number,
  x2: number,
  y2: number
): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const lenSq = dx * dx + dy * dy;
  if (lenSq <= 0) {
    return Math.hypot(px - x1, py - y1);
  }
  const t = Math.max(0, ((px - x1) * dx + (py - y1) * dy) / lenSq);
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

export function computeFibPrices(p1Price: number, p2Price: number): Array<{ label: string; price: number }> {
  const span = p1Price - p2Price;
  return FIB_LEVELS.map(({ ratio, label }) => ({
    label,
    price: p2Price + span * ratio,
  }));
}

export function hitTestDrawing(
  px: number,
  py: number,
  drawing: NormalizedChartDrawing,
  screenPoints: ScreenPoint[],
  fibYs: number[],
  tolerance = 8
): boolean {
  if (screenPoints.length === 0) return false;
  const p1 = screenPoints[0];

  if (drawing.drawing_type === 'horizontal') {
    return Math.abs(py - p1.y) <= tolerance;
  }

  if (drawing.drawing_type === 'text') {
    return Math.hypot(px - p1.x, py - p1.y) <= tolerance * 3;
  }

  if (screenPoints.length < 2) return false;
  const p2 = screenPoints[1];

  if (drawing.drawing_type === 'trendline') {
    return distanceToSegment(px, py, p1.x, p1.y, p2.x, p2.y) <= tolerance;
  }

  if (drawing.drawing_type === 'ray') {
    return distanceToRay(px, py, p1.x, p1.y, p2.x, p2.y) <= tolerance;
  }

  if (drawing.drawing_type === 'rect') {
    const minX = Math.min(p1.x, p2.x);
    const maxX = Math.max(p1.x, p2.x);
    const minY = Math.min(p1.y, p2.y);
    const maxY = Math.max(p1.y, p2.y);
    const nearEdge =
      distanceToSegment(px, py, minX, minY, maxX, minY) <= tolerance ||
      distanceToSegment(px, py, maxX, minY, maxX, maxY) <= tolerance ||
      distanceToSegment(px, py, minX, maxY, maxX, maxY) <= tolerance ||
      distanceToSegment(px, py, minX, minY, minX, maxY) <= tolerance;
    const inside = px >= minX && px <= maxX && py >= minY && py <= maxY;
    return nearEdge || inside;
  }

  // Fib retracement bands between minX and maxX
  const minX = Math.min(p1.x, p2.x);
  const maxX = Math.max(p1.x, p2.x);
  if (px < minX - tolerance || px > maxX + tolerance) {
    return false;
  }
  return fibYs.some((y) => Math.abs(py - y) <= tolerance);
}
