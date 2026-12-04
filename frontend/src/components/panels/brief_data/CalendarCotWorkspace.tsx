import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { RefreshCw, Search } from 'lucide-react';
import { api } from '../../../lib/api';
import { fmt } from '../../../lib/formatters';
import { formatCftcMarket } from '../../../lib/editorialFormatters';
import { asArray } from '../../../lib/safeCollection';
import { useDashboardStore } from '../../../store/dashboardStore';
import type {
  COTReportItem,
  CalendarEventItem,
  SentimentCompositeResponse,
  YieldsResponse,
} from '../../../types/openapi';
import type { MacroEventRow } from '../market_data/MacroCalendarBiasRow';
import { TreasuryYieldsCard } from '../market_data/SentimentYieldsRow';

type ImpactFilter = 'all' | 'high' | 'medium' | 'low';

function impactPillClass(impact: string): string {
  const lower = impact.toLowerCase();
  if (lower === 'high') return 'ws-pill ws-pill--loss';
  if (lower === 'medium') return 'ws-pill ws-pill--warn';
  return 'ws-pill';
}

function biasPillClass(bias: string): string {
  const lower = bias.toLowerCase();
  if (lower === 'bullish') return 'ws-pill ws-pill--gain';
  if (lower === 'bearish') return 'ws-pill ws-pill--loss';
  return 'ws-pill';
}

export const CalendarCotWorkspace: React.FC = () => {
  const brief = useDashboardStore((s) => s.brief);
  const [calendar, setCalendar] = useState<CalendarEventItem[]>([]);
  const [yields, setYields] = useState<YieldsResponse | null>(null);
  const [cotRows, setCotRows] = useState<COTReportItem[]>([]);
  const [sentimentComp, setSentimentComp] = useState<SentimentCompositeResponse | null>(null);
  const [currencyFilter, setCurrencyFilter] = useState('');
  const [impactFilter, setImpactFilter] = useState<ImpactFilter>('all');
  const [selectedCotDate, setSelectedCotDate] = useState<string>('latest');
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

  const visibleEvents = macroEvents.filter(
    (evt) => impactFilter === 'all' || evt.impact === impactFilter,
  );

  const effectiveCot = useMemo(
    () => (cotRows.length > 0 ? cotRows : asArray<COTReportItem>(sentimentComp?.institutional_cot)),
    [cotRows, sentimentComp],
  );

  const reportDates = useMemo(() => {
    const unique = Array.from(new Set(effectiveCot.map((c) => c.report_date).filter((d): d is string => Boolean(d))));
    return unique.sort((a, b) => b.localeCompare(a));
  }, [effectiveCot]);

  const latestDate = reportDates[0] ?? null;

  const filteredCot = useMemo(() => {
    if (selectedCotDate === 'all' || !latestDate) return effectiveCot;
    const targetDate = selectedCotDate === 'latest' ? latestDate : selectedCotDate;
    return effectiveCot.filter((c) => c.report_date === targetDate);
  }, [effectiveCot, latestDate, selectedCotDate]);

  const currencyBias = brief?.structured?.currency_bias as Record<string, string> | undefined;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div className="ws-toolbar">
        <div className="ws-toolbar-group">
          <div className="ws-input-box">
            <Search size={12} color="var(--color-ink-muted)" />
            <input
              type="text"
              aria-label="Filter calendar by currency"
              placeholder="Filter currency (USD, EUR)"
              value={currencyFilter}
              onChange={(e) => setCurrencyFilter(e.target.value)}
              style={{ width: '170px' }}
            />
          </div>

          {(['all', 'high', 'medium', 'low'] as ImpactFilter[]).map((lvl) => (
            <button
              key={lvl}
              type="button"
              className={`ws-chip ${impactFilter === lvl ? 'ws-chip--active' : ''}`}
              onClick={() => setImpactFilter(lvl)}
            >
              {lvl === 'all' ? 'All Impact' : lvl.charAt(0).toUpperCase() + lvl.slice(1)}
            </button>
          ))}
        </div>

        <button
          type="button"
          className="ws-icon-btn monika-tooltip"
          aria-label="Refresh Calendar and COT"
          data-tooltip={loading ? 'Syncing...' : 'Refresh Calendar & COT'}
          onClick={() => void loadData()}
          disabled={loading}
        >
          <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
        </button>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(360px, 1fr))', gap: '16px' }}>
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Economic Calendar</span>
            <span className="ws-section-sub tabular-nums">{visibleEvents.length} events · next 7d</span>
          </div>
          {visibleEvents.length === 0 ? (
            <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
              No macroeconomic releases match current filters.
            </div>
          ) : (
            <div style={{ maxHeight: '340px', overflowY: 'auto' }}>
              <table className="ws-clean-table">
                <thead>
                  <tr>
                    <th scope="col" style={{ textAlign: 'left' }}>Time (UTC)</th>
                    <th scope="col" style={{ textAlign: 'left' }}>Ccy</th>
                    <th scope="col" style={{ textAlign: 'left' }}>Event</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Fcst / Act</th>
                    <th scope="col" style={{ textAlign: 'right' }}>Impact</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleEvents.map((evt, idx) => (
                    <tr key={idx}>
                      <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)', whiteSpace: 'nowrap' }}>
                        {evt.time}
                      </td>
                      <td>
                        <span className="ws-pill" style={{ fontFamily: 'var(--font-mono)' }}>{evt.currency}</span>
                      </td>
                      <td style={{ color: 'var(--color-ink)', fontSize: '12.5px' }}>{evt.event}</td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)', fontSize: '11.5px', whiteSpace: 'nowrap' }}>
                        {evt.actual ? (
                          <strong style={{ color: 'var(--color-gain)' }}>{evt.actual}</strong>
                        ) : (
                          <span style={{ color: 'var(--color-ink-muted)' }}>{evt.forecast}</span>
                        )}
                      </td>
                      <td style={{ textAlign: 'right' }}>
                        <span className={impactPillClass(evt.impact)}>{evt.impact.toUpperCase()}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <TreasuryYieldsCard yields={yields} />
      </div>

      {currencyBias && Object.keys(currencyBias).length > 0 && (
        <div className="ws-surface">
          <div className="ws-section-head">
            <span className="ws-section-title">Fundamental Currency Bias</span>
            <span className="ws-section-sub">From latest Macro Brief</span>
          </div>
          <div className="ws-section-body" style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
            {Object.entries(currencyBias).map(([cur, bias]) => (
              <div key={cur} className="ws-mini-card" style={{ padding: '7px 12px', display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                <strong style={{ fontFamily: 'var(--font-mono)', fontSize: '12.5px' }}>{cur}</strong>
                <span className={biasPillClass(bias)}>{bias.toUpperCase()}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="ws-surface">
        <div className="ws-section-head">
          <div className="ws-section-title">
            <span>CFTC Commitments of Traders (COT)</span>
            <span className="ws-pill tabular-nums" style={{ fontFamily: 'var(--font-mono)' }}>
              {filteredCot.length}
            </span>
          </div>

          {reportDates.length > 0 && (
            <select
              aria-label="Filter COT by report date"
              className="ws-select tabular-nums"
              value={selectedCotDate}
              onChange={(e) => setSelectedCotDate(e.target.value)}
              style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px' }}
            >
              <option value="latest">Latest · {latestDate}</option>
              {reportDates.slice(1).map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
              <option value="all">All Dates ({effectiveCot.length})</option>
            </select>
          )}
        </div>

        {filteredCot.length === 0 ? (
          <div style={{ padding: '24px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
            CFTC COT positioning report awaiting weekly synchronization.
          </div>
        ) : (
          <div style={{ overflowX: 'auto' }}>
            <table className="ws-clean-table">
              <thead>
                <tr>
                  <th scope="col" style={{ textAlign: 'left' }}>Instrument</th>
                  <th scope="col" style={{ textAlign: 'left' }}>Report Date</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Asset Mgr Net</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Leveraged Net</th>
                  <th scope="col" style={{ textAlign: 'right' }}>Total Net</th>
                </tr>
              </thead>
              <tbody>
                {filteredCot.map((cot, idx) => {
                  const mgrNet = (cot.asset_mgr_long ?? 0) - (cot.asset_mgr_short ?? 0);
                  const levNet = (cot.leveraged_long ?? 0) - (cot.leveraged_short ?? 0);
                  const totalNet = cot.net_position ?? mgrNet + levNet;
                  const market = formatCftcMarket(cot.market_code);
                  return (
                    <tr key={`${cot.market_code}-${cot.report_date || idx}-${idx}`}>
                      <td>
                        <strong style={{ color: 'var(--color-ink)' }}>{market.name}</strong>{' '}
                        <span style={{ fontFamily: 'var(--font-mono)', fontSize: '11px', color: 'var(--color-ink-muted)' }}>
                          {market.code}
                        </span>
                      </td>
                      <td className="tabular-nums" style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>
                        {cot.report_date || '—'}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {mgrNet >= 0 ? '+' : ''}{mgrNet.toLocaleString('en-US')}
                      </td>
                      <td className="tabular-nums" style={{ textAlign: 'right', fontFamily: 'var(--font-mono)' }}>
                        {levNet >= 0 ? '+' : ''}{levNet.toLocaleString('en-US')}
                      </td>
                      <td
                        className="tabular-nums"
                        style={{
                          textAlign: 'right',
                          fontWeight: 700,
                          color: totalNet >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                          fontFamily: 'var(--font-mono)',
                        }}
                      >
                        {totalNet >= 0 ? '+' : ''}{totalNet.toLocaleString('en-US')}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
