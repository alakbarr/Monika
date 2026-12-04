import type { CanvasRenderingTarget2D } from 'fancy-canvas';
import type {
  IPrimitivePaneRenderer,
  IPrimitivePaneView,
  ISeriesPrimitive,
  PrimitiveHoveredItem,
  SeriesAttachedParameter,
  SeriesType,
  Time,
} from 'lightweight-charts';
import { computeFibPrices, extendRayEndpoint, hitTestDrawing } from './geometry';
import type { ChartDrawingPoint, NormalizedChartDrawing, ScreenPoint } from './types';

interface RenderableDrawing {
  drawing: NormalizedChartDrawing;
  screenPoints: ScreenPoint[];
  fibLevels: Array<{ label: string; y: number }>;
  selected: boolean;
}

class DrawingsPaneRenderer implements IPrimitivePaneRenderer {
  private readonly items: RenderableDrawing[];

  constructor(items: RenderableDrawing[]) {
    this.items = items;
  }

  draw(target: CanvasRenderingTarget2D): void {
    target.useMediaCoordinateSpace(({ context, mediaSize }) => {
      const width = mediaSize.width;
      const height = mediaSize.height;

      for (const item of this.items) {
        const { drawing, screenPoints, fibLevels, selected } = item;

        context.save();
        context.strokeStyle = selected ? '#d9534f' : drawing.color;
        context.fillStyle = selected ? '#d9534f' : drawing.color;
        context.lineWidth = selected ? drawing.lineWidth + 1 : drawing.lineWidth;
        context.font = '11px monospace';

        const p1 = screenPoints[0];

        if (drawing.drawing_type === 'horizontal') {
          context.beginPath();
          context.moveTo(0, p1.y);
          context.lineTo(width, p1.y);
          context.stroke();
          if (drawing.label) {
            context.fillText(drawing.label, 8, Math.max(12, p1.y - 4));
          }
        } else if (drawing.drawing_type === 'text') {
          context.beginPath();
          context.arc(p1.x, p1.y, 4, 0, Math.PI * 2);
          context.fill();
          const caption = drawing.label || 'NOTE';
          context.fillText(caption, p1.x + 8, Math.max(12, p1.y - 4));
        } else if (screenPoints.length >= 2) {
          const p2 = screenPoints[1];
          if (drawing.drawing_type === 'trendline') {
            context.beginPath();
            context.moveTo(p1.x, p1.y);
            context.lineTo(p2.x, p2.y);
            context.stroke();
          } else if (drawing.drawing_type === 'ray') {
            const end = extendRayEndpoint(p1, p2, width, height);
            context.beginPath();
            context.moveTo(p1.x, p1.y);
            context.lineTo(end.x, end.y);
            context.stroke();
          } else if (drawing.drawing_type === 'rect') {
            const rx = Math.min(p1.x, p2.x);
            const ry = Math.min(p1.y, p2.y);
            const rw = Math.abs(p2.x - p1.x);
            const rh = Math.abs(p2.y - p1.y);
            context.globalAlpha = 0.12;
            context.fillRect(rx, ry, rw, rh);
            context.globalAlpha = 1;
            context.strokeRect(rx, ry, rw, rh);
          } else if (drawing.drawing_type === 'fib') {
            const minX = Math.min(p1.x, p2.x);
            const maxX = Math.max(p1.x, p2.x);
            for (const lvl of fibLevels) {
              context.beginPath();
              context.moveTo(minX, lvl.y);
              context.lineTo(maxX, lvl.y);
              context.stroke();
              context.fillText(lvl.label, minX + 4, Math.max(12, lvl.y - 3));
            }
          }
        }

        if (selected) {
          for (const anchor of screenPoints) {
            context.beginPath();
            context.arc(anchor.x, anchor.y, 4, 0, Math.PI * 2);
            context.fill();
          }
        }

        context.restore();
      }
    });
  }
}

class DrawingsPaneView implements IPrimitivePaneView {
  private renderables: RenderableDrawing[] = [];

  setRenderables(items: RenderableDrawing[]): void {
    this.renderables = items;
  }

  zOrder(): 'top' {
    return 'top';
  }

  renderer(): IPrimitivePaneRenderer | null {
    if (this.renderables.length === 0) return null;
    return new DrawingsPaneRenderer(this.renderables);
  }
}

export class ChartDrawingsPrimitive implements ISeriesPrimitive<Time> {
  private attachedParam: SeriesAttachedParameter<Time, SeriesType> | null = null;
  private readonly paneView = new DrawingsPaneView();
  private drawings: NormalizedChartDrawing[] = [];
  private draftDrawing: NormalizedChartDrawing | null = null;
  private selectedId: string | null = null;
  private cachedRenderables: RenderableDrawing[] = [];

  attached(param: SeriesAttachedParameter<Time, SeriesType>): void {
    this.attachedParam = param;
    this.updateAllViews();
  }

  detached(): void {
    this.attachedParam = null;
  }

  setState(params: {
    drawings: NormalizedChartDrawing[];
    selectedId: string | null;
    draftPoints?: ChartDrawingPoint[];
    activeTool?: NormalizedChartDrawing['drawing_type'] | null;
  }): void {
    this.drawings = params.drawings;
    this.selectedId = params.selectedId;
    if (params.draftPoints && params.draftPoints.length > 0 && params.activeTool) {
      this.draftDrawing = {
        id: '__draft__',
        drawing_type: params.activeTool,
        points: params.draftPoints,
        color: '#2563eb',
        lineWidth: 1.5,
      };
    } else {
      this.draftDrawing = null;
    }
    this.updateAllViews();
    this.attachedParam?.requestUpdate();
  }

  updateAllViews(): void {
    const param = this.attachedParam;
    if (!param) {
      this.cachedRenderables = [];
      this.paneView.setRenderables([]);
      return;
    }
    const timeScale = param.chart.timeScale();
    const allItems = this.draftDrawing ? [...this.drawings, this.draftDrawing] : this.drawings;
    const next: RenderableDrawing[] = [];

    for (const drawing of allItems) {
      const screenPoints: ScreenPoint[] = [];
      for (const pt of drawing.points) {
        const y = param.series.priceToCoordinate(pt.price);
        if (y === null) continue;
        const x =
          drawing.drawing_type === 'horizontal'
            ? 0
            : timeScale.timeToCoordinate(pt.time as Time);
        if (x === null) continue;
        screenPoints.push({ x, y });
      }
      if (screenPoints.length === 0) continue;

      const fibLevels: Array<{ label: string; y: number }> = [];
      if (drawing.drawing_type === 'fib' && drawing.points.length >= 2) {
        for (const lvl of computeFibPrices(drawing.points[0].price, drawing.points[1].price)) {
          const fy = param.series.priceToCoordinate(lvl.price);
          if (fy !== null) {
            fibLevels.push({ label: `${lvl.label} (${lvl.price.toFixed(4)})`, y: fy });
          }
        }
      }

      next.push({
        drawing,
        screenPoints,
        fibLevels,
        selected: drawing.id === this.selectedId,
      });
    }

    this.cachedRenderables = next;
    this.paneView.setRenderables(next);
  }

  paneViews(): readonly IPrimitivePaneView[] {
    return [this.paneView];
  }

  findHitDrawingId(x: number, y: number): string | null {
    for (let idx = this.cachedRenderables.length - 1; idx >= 0; idx -= 1) {
      const item = this.cachedRenderables[idx];
      if (item.drawing.id === '__draft__') continue;
      if (
        hitTestDrawing(
          x,
          y,
          item.drawing,
          item.screenPoints,
          item.fibLevels.map((f) => f.y)
        )
      ) {
        return item.drawing.id;
      }
    }
    return null;
  }

  hitTest(x: number, y: number): PrimitiveHoveredItem | null {
    const id = this.findHitDrawingId(x, y);
    if (!id) return null;
    return {
      cursorStyle: 'pointer',
      externalId: id,
      zOrder: 'top',
    };
  }
}
