import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import { OrderTicketForm } from '../ui/OrderTicketForm';
import { ManualOrderDrawer } from '../ui/ManualOrderDrawer';
import { WeekendGapBanner } from '../ui/WeekendGapBanner';
import { DiscoveryBrowserModal } from '../panels/settings/llm/DiscoveryBrowserModal';
import { ClosedTradesHistoryPanel } from '../panels/ClosedTradesHistoryPanel';
import { MemoryBrowserPanel } from '../panels/MemoryBrowserPanel';
import { NewsFeedWorkspace } from '../panels/brief_data/NewsFeedWorkspace';
import { MobilePositionsApprovals } from '../mobile/MobilePositionsApprovals';
import { PositionsTable } from '../panels/PositionsTable';
import { resetNativeBridge, setNativeBridge, createWebAdapter } from '../../lib/nativeBridge';

function createDeferred<T>() {
  let resolve!: (val: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function doubleClickSync(el: HTMLElement) {
  const reactPropsKey = Object.keys(el).find((k) => k.startsWith('__reactProps$'));
  const handler = reactPropsKey ? (el as unknown as Record<string, { onClick?: (e: unknown) => void }>)[reactPropsKey]?.onClick : undefined;
  if (handler) {
    act(() => {
      handler({ preventDefault: () => {}, stopPropagation: () => {} });
      handler({ preventDefault: () => {}, stopPropagation: () => {} });
    });
  } else {
    act(() => {
      fireEvent.click(el);
      fireEvent.click(el);
    });
  }
}

describe('Frontend race-condition guards (RC-10, RC-24, RC-28)', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-18T18:00:00Z'));
    resetNativeBridge();
    useDashboardStore.setState({
      positions: [
        {
          id: 1,
          mt5_ticket: 1001,
          symbol: 'EURUSD',
          direction: 'buy',
          volume: 0.1,
          entry_price: 1.1,
          price_current: 1.105,
          sl: 1.095,
          tp: 1.12,
          swap: 0,
          pnl: 50,
          floating_pnl: 50,
          status: 'open',
          opened_at: '2026-12-18T10:00:00Z',
        } as never,
      ],
      isAuthenticated: true,
      loading: false,
      fetchQuick: vi.fn().mockResolvedValue(undefined),
      fetchAll: vi.fn().mockResolvedValue(undefined),
      marketQuotes: {},
    });
  });

  afterEach(() => {
    resetNativeBridge();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('OrderTicketForm aborts in-flight preview, ignores AbortError & stale resolve, and guards double-submit (RC-10)', async () => {
    const first = createDeferred<never>();
    const second = createDeferred<never>();
    const signals: AbortSignal[] = [];
    vi.spyOn(api, 'previewManualOrder').mockImplementation((_req, opts) => {
      if (opts?.signal) signals.push(opts.signal);
      if (signals.length === 1) return first.promise;
      if (signals.length === 2) return second.promise;
      return Promise.resolve({
        risk_gate_allowed: true,
        preview_token: 'tok-double',
        expires_at: 9999999999,
        entry_price: 1.1,
        estimated_risk_usd: 10,
      } as never);
    });

    const { unmount } = render(<OrderTicketForm isOpen variant="drawer" initialSymbol="EURUSD" />);
    await act(async () => {
      vi.advanceTimersByTime(400);
    });
    expect(signals.length).toBe(1);

    fireEvent.click(screen.getByRole('button', { name: 'SELL' }));
    expect(signals[0].aborted).toBe(true);
    await act(async () => {
      first.reject(new DOMException('Aborted', 'AbortError'));
      vi.advanceTimersByTime(400);
    });
    expect(signals.length).toBe(2);

    unmount();
    expect(signals[1].aborted).toBe(true);
    await act(async () => {
      second.resolve({ risk_gate_allowed: true, preview_token: 'stale' } as never);
    });

    const dSubmit = createDeferred<never>();
    const submitSpy = vi.spyOn(api, 'submitManualOrder').mockReturnValue(dSubmit.promise);
    const { container } = render(<OrderTicketForm isOpen variant="drawer" initialSymbol="EURUSD" />);
    await act(async () => {
      vi.advanceTimersByTime(400);
      await Promise.resolve();
    });
    const form = container.querySelector('form')!;
    const reactPropsKey = Object.keys(form).find((k) => k.startsWith('__reactProps$'))!;
    const onSubmit = (form as unknown as Record<string, { onSubmit: (e: { preventDefault: () => void }) => void }>)[reactPropsKey].onSubmit;
    act(() => {
      onSubmit({ preventDefault: () => {} });
      onSubmit({ preventDefault: () => {} });
    });
    expect(submitSpy).toHaveBeenCalledTimes(1);
    await act(async () => {
      dSubmit.resolve({ status: 'ok', ticket: 88 } as never);
    });
  });

  it('ManualOrderDrawer resets close timer on repeated order success', async () => {
    const onClose = vi.fn();
    const { rerender } = render(<ManualOrderDrawer isOpen onClose={onClose} />);
    vi.spyOn(api, 'previewManualOrder').mockResolvedValue({
      risk_gate_allowed: true,
      preview_token: 'tok',
      expires_at: 9999999999,
      entry_price: 1.1,
      estimated_risk_usd: 10,
    } as never);
    vi.spyOn(api, 'submitManualOrder').mockResolvedValue({ status: 'ok', ticket: 55 } as never);
    await act(async () => {
      vi.advanceTimersByTime(400);
      await Promise.resolve();
    });
    const submitBtn1 = screen.getByRole('button', { name: /SUBMIT BUY/i });
    await act(async () => {
      fireEvent.click(submitBtn1);
      await Promise.resolve();
    });
    // Trigger a fresh preview & second submit inside 1.5s to exercise timer reset branch (line 37)
    fireEvent.click(screen.getByRole('button', { name: 'SELL' }));
    await act(async () => {
      vi.advanceTimersByTime(400);
      await Promise.resolve();
    });
    const submitBtn2 = screen.getByRole('button', { name: /SUBMIT SELL/i });
    await act(async () => {
      fireEvent.click(submitBtn2);
      await Promise.resolve();
    });
    rerender(<ManualOrderDrawer isOpen={false} onClose={onClose} />);
    await act(async () => {
      vi.advanceTimersByTime(1600);
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('WeekendGapBanner ignores synchronous double-click flatten (RC-24)', async () => {
    const d = createDeferred<never>();
    const closeSpy = vi.spyOn(api, 'closePosition').mockReturnValue(d.promise);
    render(<WeekendGapBanner />);
    fireEvent.click(screen.getByRole('button', { name: /Flatten/i }));
    doubleClickSync(screen.getByRole('button', { name: 'CONFIRM FLATTEN' }));
    expect(closeSpy).toHaveBeenCalledTimes(1);
    await act(async () => {
      d.resolve({ status: 'ok' } as never);
    });
  });

  it('PositionsTable guards synchronous double-click on BE, bulk BE, modify, close, and batch close (RC-24)', async () => {
    const dBe = createDeferred<never>();
    const beSpy = vi.spyOn(api, 'breakevenPosition').mockReturnValue(dBe.promise);
    const dBulk = createDeferred<never>();
    const bulkSpy = vi.spyOn(api, 'bulkBreakeven').mockReturnValue(dBulk.promise);
    const dMod = createDeferred<never>();
    const modSpy = vi.spyOn(api, 'positionModify').mockReturnValue(dMod.promise);
    const dClose = createDeferred<never>();
    const closeSpy = vi.spyOn(api, 'closePosition').mockReturnValue(dClose.promise);
    const dBatch = createDeferred<never>();
    const batchSpy = vi.spyOn(api, 'closeBatchPositions').mockReturnValue(dBatch.promise);
    render(<PositionsTable />);

    const beBtn = screen.getAllByTitle(/Break.?Even/i).find((el) => el.textContent?.trim() !== 'BULK BE')!;
    doubleClickSync(beBtn);
    expect(beSpy).toHaveBeenCalledTimes(1);

    doubleClickSync(screen.getByRole('button', { name: 'BULK BE' }));
    expect(bulkSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTitle(/Edit|Modify|SL\/TP/i));
    doubleClickSync(screen.getByRole('button', { name: /Save|Apply|Confirm Modify|Update/i }));
    expect(modSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTitle(/Liquidate or partially close/i));
    doubleClickSync(screen.getByRole('button', { name: /CONFIRM CLOSE/i }));
    expect(closeSpy).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'CLOSE ALL' }));
    doubleClickSync(screen.getByRole('button', { name: /CONFIRM.*CLOSE|CLOSE ALL POSITIONS|CONFIRM/i }));
    expect(batchSpy).toHaveBeenCalledTimes(1);

    await act(async () => {
      dBe.resolve({ status: 'ok' } as never);
      dBulk.resolve({ message: 'done' } as never);
      dMod.resolve({ status: 'ok' } as never);
      dClose.resolve({ status: 'ok' } as never);
      dBatch.resolve({ closed_count: 1 } as never);
    });
  });

  it('MobilePositionsApprovals ignores concurrent approve, BE, and close clicks (RC-24)', async () => {
    const adapter = createWebAdapter();
    setNativeBridge({
      ...adapter,
      getPlatform: () => 'tauri-android',
      authenticateBiometric: vi.fn().mockResolvedValue(true),
    });
    vi.spyOn(api, 'triggers').mockResolvedValue({
      items: [{ id: 77, trigger_type: 'manual_approval', condition: '{}', status: 'pending' }],
    } as never);
    vi.spyOn(api, 'ensureLocalSession').mockResolvedValue(undefined);
    const dApprove = createDeferred<never>();
    const approveSpy = vi.spyOn(api, 'approveTrade').mockReturnValue(dApprove.promise);
    const dBe = createDeferred<never>();
    const beSpy = vi.spyOn(api, 'breakevenPosition').mockReturnValue(dBe.promise);
    const dClose = createDeferred<never>();
    const closeSpy = vi.spyOn(api, 'closePosition').mockReturnValue(dClose.promise);

    render(<MobilePositionsApprovals />);
    await act(async () => {
      await Promise.resolve();
    });

    const approveBtn = screen.getByRole('button', { name: /Approve/i });
    doubleClickSync(approveBtn);
    await act(async () => {
      await Promise.resolve();
    });
    expect(approveSpy).toHaveBeenCalledTimes(1);
    await act(async () => {
      dApprove.resolve({ status: 'ok' } as never);
    });

    doubleClickSync(screen.getByRole('button', { name: /BE|Break/i }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(beSpy).toHaveBeenCalledTimes(1);
    await act(async () => {
      dBe.resolve({ status: 'ok' } as never);
    });

    fireEvent.click(screen.getByRole('button', { name: /^Close$/i }));
    doubleClickSync(screen.getByRole('button', { name: /Close Position/i }));
    await act(async () => {
      await Promise.resolve();
    });
    expect(closeSpy).toHaveBeenCalledTimes(1);
    await act(async () => {
      dClose.resolve({ status: 'ok' } as never);
    });
  });

  it('Wave 3 panels drop stale resolved/rejected responses after unmount (RC-28)', async () => {
    const dDisc = createDeferred<never>();
    const dDiscReject = createDeferred<never>();
    const dHist = createDeferred<never>();
    const dMemSearch = createDeferred<never>();
    const dMemPlaybook = createDeferred<never>();
    const dNews = createDeferred<never>();
    let discCall = 0;
    vi.spyOn(api, 'modelDiscovery').mockImplementation(() => (++discCall === 1 ? dDisc.promise : dDiscReject.promise));
    vi.spyOn(api, 'tradeHistory').mockReturnValue(dHist.promise);
    vi.spyOn(api, 'memorySearch').mockReturnValue(dMemSearch.promise);
    vi.spyOn(api, 'memoryPlaybooks').mockReturnValue(dMemPlaybook.promise);
    vi.spyOn(api, 'newsFeed').mockReturnValue(dNews.promise);

    const onError = vi.fn();
    const u1 = render(<DiscoveryBrowserModal isOpen canEdit onClose={vi.fn()} onImported={vi.fn()} onError={onError} />);
    const u1b = render(<DiscoveryBrowserModal isOpen canEdit onClose={vi.fn()} onImported={vi.fn()} onError={onError} />);
    const u2 = render(<ClosedTradesHistoryPanel />);
    const u3 = render(<MemoryBrowserPanel />);
    fireEvent.change(screen.getByPlaceholderText(/Search/i), { target: { value: 'eurusd' } });
    const u4 = render(<MemoryBrowserPanel />);
    fireEvent.click(u4.container.querySelectorAll('button')[2]);
    const u5 = render(<NewsFeedWorkspace />);

    u1.unmount();
    u1b.unmount();
    u2.unmount();
    u3.unmount();
    u4.unmount();
    u5.unmount();

    await act(async () => {
      dDisc.resolve({ providers: {} } as never);
      dDiscReject.reject(new Error('stale disc err'));
      dHist.reject(new Error('stale hist err'));
      dMemSearch.resolve({} as never);
      dMemPlaybook.resolve([] as never);
      dNews.reject(new Error('stale news err'));
      await Promise.resolve();
    });
    expect(onError).not.toHaveBeenCalled();
  });
});
