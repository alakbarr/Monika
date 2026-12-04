export type DrawingToolId =
  | 'cursor'
  | 'trendline'
  | 'horizontal'
  | 'ray'
  | 'rect'
  | 'fib'
  | 'text';

export type PersistedDrawingType = Exclude<DrawingToolId, 'cursor'>;

export interface ChartDrawingPoint {
  time: number;
  price: number;
}

export interface NormalizedChartDrawing {
  id: string;
  drawing_type: PersistedDrawingType;
  points: ChartDrawingPoint[];
  label?: string | null;
  color: string;
  lineWidth: number;
}

export interface ScreenPoint {
  x: number;
  y: number;
}
