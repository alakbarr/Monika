import { createSeriesMarkers, type ISeriesApi, type Time } from 'lightweight-charts';
import type { getChartPalette } from '../../../theme/tokens';
import type { ChartPivotPoints, ClientCandle } from '../../../lib/chartWorkspaceHelpers';
import type { ChartStructurePayload, MarketStructureResponse } from '../../../types/openapi';
import type { ActivePositionOverlay, AiProposalOverlay, ChartWorkspaceConfig, DraftOrderOverlay } from '../../../types/ui';
import { computeVisibleVolumeProfile } from './chartUtils';

type ChartPalette = ReturnType<typeof getChartPalette>;
type CandlePriceLine = ReturnType<ISeriesApi<'Candlestick'>['createPriceLine']>;

export function renderDraftOrderLines(
  candleSeries: ISeriesApi<'Candlestick'>,
  draftOrderOverlay: DraftOrderOverlay | null | undefined,
  palette: ChartPalette
): CandlePriceLine[] {
  const created: CandlePriceLine[] = [];
  if (!draftOrderOverlay) return created;
  const dirTag = draftOrderOverlay.direction || 'ORDER';
  if (typeof draftOrderOverlay.entry === 'number' && draftOrderOverlay.entry > 0) {
    created.push(
      candleSeries.createPriceLine({
        price: draftOrderOverlay.entry,
        color: palette.aiEntry,
        lineWidth: 2,
        lineStyle: 2,
        title: `DRAFT ${dirTag}${draftOrderOverlay.orderType ? ` (${draftOrderOverlay.orderType.toUpperCase()})` : ''}`,
      })
    );
  }
  if (typeof draftOrderOverlay.sl === 'number' && draftOrderOverlay.sl > 0) {
    created.push(
      candleSeries.createPriceLine({
        price: draftOrderOverlay.sl,
        color: palette.posSl,
        lineWidth: 1,
        lineStyle: 2,
        title: `DRAFT ${dirTag} SL`,
      })
    );
  }
  if (typeof draftOrderOverlay.tp === 'number' && draftOrderOverlay.tp > 0) {
    created.push(
      candleSeries.createPriceLine({
        price: draftOrderOverlay.tp,
        color: palette.posTp,
        lineWidth: 1,
        lineStyle: 2,
        title: `DRAFT ${dirTag} TP`,
      })
    );
  }
  return created;
}

export function renderPriceLinesAndMarkers(params: {
  candleSeries: ISeriesApi<'Candlestick'>;
  candles: ClientCandle[];
  overlays: ChartWorkspaceConfig['overlays'];
  serverPivots: ChartPivotPoints | null;
  structureData: ChartStructurePayload | MarketStructureResponse | null;
  activePositions: ActivePositionOverlay[];
  latestAiProposal: AiProposalOverlay | null;
  draftOrderOverlay?: DraftOrderOverlay | null;
  symbol: string;
  palette: ChartPalette;
}): CandlePriceLine[] {
  const {
    candleSeries,
    candles,
    overlays,
    serverPivots,
    structureData,
    activePositions,
    latestAiProposal,
    draftOrderOverlay,
    symbol,
    palette,
  } = params;
  const created: CandlePriceLine[] = [];

  if (overlays.pivot_points?.enabled && serverPivots) {
    const levels: Array<[number | null | undefined, string, 2 | 3, string]> = [
      [serverPivots.pivot, palette.pivotP, 2, 'Pivot P'],
      [serverPivots.r1, palette.pivotR, 2, 'Pivot R1'],
      [serverPivots.s1, palette.pivotS, 2, 'Pivot S1'],
      [serverPivots.r2, palette.pivotR, 3, 'Pivot R2'],
      [serverPivots.s2, palette.pivotS, 3, 'Pivot S2'],
    ];
    for (const [price, color, lineStyle, title] of levels) {
      if (typeof price === 'number') {
        created.push(candleSeries.createPriceLine({ price, color, lineWidth: 1, lineStyle, title }));
      }
    }
  }

  if (overlays.smc_order_blocks && structureData?.order_blocks) {
    for (const ob of structureData.order_blocks.slice(0, 4)) {
      const isBullish = (ob.direction || ob.type)?.toLowerCase() === 'bullish';
      const color = isBullish ? palette.obBull : palette.obBear;
      const high = ob.price_high ?? ob.top;
      const low = ob.price_low ?? ob.bottom;
      if (typeof high === 'number' && typeof low === 'number') {
        created.push(
          candleSeries.createPriceLine({
            price: high,
            color,
            lineWidth: 1,
            lineStyle: 2,
            title: `OB High (${isBullish ? 'Bull' : 'Bear'})`,
          }),
          candleSeries.createPriceLine({ price: low, color, lineWidth: 1, lineStyle: 2, title: 'OB Low' })
        );
      }
    }
  }

  if (overlays.smc_fvg && structureData?.fair_value_gaps) {
    for (const fvg of structureData.fair_value_gaps.slice(0, 3)) {
      const isBullish = (fvg.direction || fvg.type)?.toLowerCase() === 'bullish';
      const color = isBullish ? palette.fvgBull : palette.fvgBear;
      const high = fvg.gap_high ?? fvg.top_price ?? fvg.top;
      const low = fvg.gap_low ?? fvg.bottom_price ?? fvg.bottom;
      if (typeof high === 'number' && typeof low === 'number') {
        created.push(
          candleSeries.createPriceLine({ price: high, color, lineWidth: 1, lineStyle: 3, title: 'FVG High' }),
          candleSeries.createPriceLine({ price: low, color, lineWidth: 1, lineStyle: 3, title: 'FVG Low' })
        );
      }
    }
  }

  if (overlays.smc_liquidity && structureData?.liquidity_pools) {
    for (const pool of structureData.liquidity_pools.slice(0, 3)) {
      if (typeof pool.price === 'number') {
        created.push(
          candleSeries.createPriceLine({
            price: pool.price,
            color: palette.eqPoolColor,
            lineWidth: 1,
            lineStyle: 2,
            title: `Liq Pool (${pool.type || 'EQ'})`,
          })
        );
      }
    }
  }

  const breaks = structureData?.structure_breaks || structureData?.breaks;
  if (overlays.smc_bos && breaks) {
    const markers: Array<{
      time: Time;
      position: 'belowBar' | 'aboveBar';
      color: string;
      shape: 'arrowUp' | 'arrowDown';
      text: string;
    }> = [];
    for (const sb of breaks.slice(-8)) {
      if (sb.time) {
        const isBull = (sb.direction || '').toLowerCase() === 'bullish';
        markers.push({
          time: sb.time as Time,
          position: isBull ? 'belowBar' : 'aboveBar',
          color: sb.type === 'CHoCH' ? palette.chochColor : palette.bosColor,
          shape: isBull ? 'arrowUp' : 'arrowDown',
          text: `${sb.type || 'BOS'} (${sb.direction || ''})`,
        });
      }
    }
    if (markers.length > 0) {
      try {
        createSeriesMarkers(candleSeries, markers);
      } catch {
        // ignore out-of-range markers
      }
    }
  }

  if (overlays.volume_profile) {
    const vp = structureData?.volume_profile || computeVisibleVolumeProfile(candles);
    if (vp && typeof vp.poc === 'number') {
      created.push(
        candleSeries.createPriceLine({ price: vp.poc, color: palette.pocColor, lineWidth: 2, lineStyle: 0, title: 'VP POC' }),
        candleSeries.createPriceLine({ price: vp.vah, color: palette.vahValColor, lineWidth: 1, lineStyle: 2, title: 'VP VAH' }),
        candleSeries.createPriceLine({ price: vp.val, color: palette.vahValColor, lineWidth: 1, lineStyle: 2, title: 'VP VAL' })
      );
    }
  }

  const conePriceAnchor = candles.length > 0 ? candles[candles.length - 1].close : null;
  if (overlays.timesfm_cone && structureData?.timesfm_cone && conePriceAnchor) {
    const cone = structureData.timesfm_cone;
    const q = cone.quantiles;
    const drift = cone.drift || 0.0;
    const q10Val = q?.q10?.[q.q10.length - 1] ?? conePriceAnchor * (1 + drift - 0.004);
    const q50Val = q?.q50?.[q.q50.length - 1] ?? conePriceAnchor * (1 + drift);
    const q90Val = q?.q90?.[q.q90.length - 1] ?? conePriceAnchor * (1 + drift + 0.004);
    created.push(
      candleSeries.createPriceLine({ price: q50Val, color: palette.timesfmMedian, lineWidth: 2, lineStyle: 1, title: 'TimesFM q50' }),
      candleSeries.createPriceLine({ price: q90Val, color: palette.timesfmCone, lineWidth: 1, lineStyle: 2, title: 'TimesFM q90' }),
      candleSeries.createPriceLine({ price: q10Val, color: palette.timesfmCone, lineWidth: 1, lineStyle: 2, title: 'TimesFM q10' })
    );
  }

  if (overlays.show_positions && activePositions && activePositions.length > 0) {
    for (const pos of activePositions) {
      if (pos.symbol.toUpperCase() === symbol.toUpperCase() && typeof pos.entry_price === 'number') {
        created.push(
          candleSeries.createPriceLine({
            price: pos.entry_price,
            color: palette.posEntry,
            lineWidth: 2,
            lineStyle: 0,
            title: `POS #${pos.ticket ?? pos.id} ${pos.direction.toUpperCase()}`,
          })
        );
        if (typeof pos.sl === 'number' && pos.sl > 0) {
          created.push(
            candleSeries.createPriceLine({ price: pos.sl, color: palette.posSl, lineWidth: 1, lineStyle: 2, title: `SL #${pos.ticket ?? pos.id}` })
          );
        }
        if (typeof pos.tp === 'number' && pos.tp > 0) {
          created.push(
            candleSeries.createPriceLine({ price: pos.tp, color: palette.posTp, lineWidth: 1, lineStyle: 2, title: `TP #${pos.ticket ?? pos.id}` })
          );
        }
      }
    }
  }

  if (overlays.show_ai_proposals && latestAiProposal) {
    if (latestAiProposal.symbol.toUpperCase() === symbol.toUpperCase() && typeof latestAiProposal.entry_price === 'number') {
      const confStr = latestAiProposal.confidence ? ` (${(latestAiProposal.confidence * 100).toFixed(0)}%)` : '';
      created.push(
        candleSeries.createPriceLine({
          price: latestAiProposal.entry_price,
          color: palette.aiEntry,
          lineWidth: 2,
          lineStyle: 1,
          title: `AI ${latestAiProposal.decision.toUpperCase()}${confStr}`,
        })
      );
      if (typeof latestAiProposal.sl === 'number' && latestAiProposal.sl > 0) {
        created.push(candleSeries.createPriceLine({ price: latestAiProposal.sl, color: palette.aiSl, lineWidth: 1, lineStyle: 2, title: 'AI SL' }));
      }
      if (typeof latestAiProposal.tp === 'number' && latestAiProposal.tp > 0) {
        created.push(candleSeries.createPriceLine({ price: latestAiProposal.tp, color: palette.aiTp, lineWidth: 1, lineStyle: 2, title: 'AI TP' }));
      }
    }
  }

  created.push(...renderDraftOrderLines(candleSeries, draftOrderOverlay, palette));

  return created;
}
