import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { asArray } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type {
  COTReportItem,
  CalendarEventItem,
  SentimentCompositeResponse,
  YieldsResponse,
} from '../../../types/openapi';
import { Card } from '../../ui/Card';
import { MacroCalendarBiasRow, type MacroEventRow } from '../market_data/MacroCalendarBiasRow';
import { SentimentYieldsRow } from '../market_data/SentimentYieldsRow';

export const CalendarCotWorkspace: React.FC = () => {
  const brief = useDashboardStore((s) => s.brief);
  const [calendar, setCalendar] = useState<CalendarEventItem[]>([]);
  const [yields, setYields] = useState<YieldsResponse | null>(null);
  const [cotRows, setCotRows] = useState<COTReportItem[]>([]);
  const [sentimentComp, setSentimentComp] = useState<SentimentCompositeResponse | null>(null);
  const [currencyFilter, setCurrencyFilter] = useState('');
  const [loading, setLoading] = useState(true);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [calRes, yRes, cotRes, scRes] = await Promise.allSettled([
        api.calendarEvents({ currency: currencyFilter.trim() || undefined, days_ahead: 7, limit: 50 }),
        api.marketYields(),
        api.marketCot(undefined, 25),
        api.marketSentimentComposite(),
      ]);
      if (calRes.status === 'fulfilled') setCalendar(asArray<CalendarEventItem>(calRes.value));
      if (yRes.status === 'fulfilled') setYields(yRes.value);
      if (cotRes.status === 'fulfilled') setCotRows(asArray<COTReportItem>(cotRes.value));
      if (scRes.status === 'fulfilled') setSentimentComp(scRes.value);
    } finally {
      setLoading(false);
    }
  }, [currencyFilter]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const macroEvents: MacroEventRow[] =
    calendar.length > 0
      ? calendar.map((evt) => {
          const formatted = evt.event_time ? fmt.utc(evt.event_time) : 'Upcoming';
          return {
            time: formatted !== '—' ? formatted : 'Upcoming',
            currency: evt.currency || 'MACRO',
            event: evt.event_name,
            impact: (evt.impact || 'medium').toLowerCase(),
            forecast: evt.forecast || '—',
            previous: evt.previous || '—',
            actual: evt.actual,
            surprise: evt.surprise_score,
          };
        })
      : asArray<Record<string, unknown>>(brief?.structured?.key_upcoming_risks).map((evt) => ({
          time: String(evt.time || 'Upcoming'),
          currency: 'MACRO',
          event: String(evt.event || ''),
          impact: String(evt.expected_impact || 'medium').toLowerCase(),
          forecast: '—',
          previous: '—',
          actual: null,
          surprise: null,
        }));

  const effectiveCot = cotRows.length > 0 ? cotRows : asArray<COTReportItem>(sentimentComp?.institutional_cot);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '10px' }}>
        <input
          type="text"
          aria-label="Filter calendar by currency"
          placeholder="Filter calendar currency (USD, EUR)..."
          value={currencyFilter}
          onChange={(e) => setCurrencyFilter(e.target.value)}
          style={{ height: '30px', background: 'var(--color-paper)', border: '1px solid var(--color-rule)', color: 'var(--color-ink)', fontSize: '11px', fontFamily: 'var(--font-mono)', padding: '0 8px', width: '210px' }}
        />
        <button type="button" className="editorial-btn" onClick={() => void loadData()} disabled={loading}>
          <RefreshCw size={12} /> {loading ? 'SYNCING...' : 'REFRESH'}
        </button>
      </div>

      <MacroCalendarBiasRow
        macroEvents={macroEvents}
        currencyBias={brief?.structured?.currency_bias as Record<string, string> | undefined}
        pricedInAssessment={brief?.structured?.priced_in_assessment}
        contrarianOpportunities={brief?.structured?.contrarian_opportunities}
      />

      <SentimentYieldsRow fearGreed={null} yields={yields} />

      <Card title={`CFTC COMMITMENTS OF TRADERS (COT) POSITIONING (${effectiveCot.length})`} variant="yellow">
        {effectiveCot.length === 0 ? (
          <div style={{ padding: '20px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12px' }}>
            — CFTC COT positioning report awaiting weekly synchronization —
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ledger-table" style={{ width: '100%', borderCollapse: 'collapse', fontSize: '12px' }}>
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>MARKET</th>
                  <th scope="col" style={{ textAlign: 'left', padding: '8px' }}>REPORT DATE</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>ASSET MGR NET</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>LEVERAGED NET</th>
                  <th scope="col" style={{ textAlign: 'right', padding: '8px' }}>TOTAL NET</th>
                </tr>
              </thead>
              <tbody>
                {effectiveCot.map((cot, idx) => {
                  const mgrNet = (cot.asset_mgr_long ?? 0) - (cot.asset_mgr_short ?? 0);
                  const levNet = (cot.leveraged_long ?? 0) - (cot.leveraged_short ?? 0);
                  const totalNet = cot.net_position ?? mgrNet + levNet;
                  return (
                    <tr key={`${cot.market_code}-${idx}`} className="greenbar-row" style={{ borderBottom: '1px solid var(--color-rule)' }}>
                      <td style={{ padding: '8px', fontWeight: 800 }}>{cot.market_code}</td>
                      <td style={{ padding: '8px', fontFamily: 'var(--font-mono)', fontSize: '11px' }}>{cot.report_date || '—'}</td>
                      <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{mgrNet.toLocaleString()}</td>
                      <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontFamily: 'var(--font-mono)' }}>{levNet.toLocaleString()}</td>
                      <td className="tabular-nums" style={{ padding: '8px', textAlign: 'right', fontWeight: 800, color: totalNet >= 0 ? 'var(--color-profit)' : 'var(--color-loss)', fontFamily: 'var(--font-mono)' }}>
                        {totalNet >= 0 ? '+' : ''}
                        {totalNet.toLocaleString()}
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
};
