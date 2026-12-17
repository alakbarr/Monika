import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Badge, type BadgeVariant } from '../Badge';
import { PhasedRationaleView, SpecialistMatrixItemView } from '../EditorialViews';
import { StructuredThesisView } from '../StructuredThesisView';
import { EmptyState } from '../EmptyState';
import { MonikaInfiniteIcon } from '../MonikaInfiniteIcon';
import { Skeleton, SkeletonCard, SkeletonText } from '../Skeleton';
import { StatusIndicator } from '../StatusIndicator';
import { TypewriterButton } from '../TypewriterButton';
import { useDashboardStore } from '../../../store/dashboardStore';
import { sounds } from '../../../lib/soundEffects';

describe('UI primitives comprehensive coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ theme: 'light' });
  });

  it('Badge renders all variants, sizes, dot toggles, and unknown fallback', () => {
    const variants: BadgeVariant[] = [
      'active', 'paused', 'error', 'neutral', 'profit', 'loss', 'warn',
      'info', 'buy', 'sell', 'wait', 'avoid', 'trading', 'analysis', 'risk', 'system', 'scraping',
    ];
    for (const v of variants) {
      render(<Badge variant={v} size="md">{v}</Badge>);
    }
    render(<Badge>{'default-badge'}</Badge>);
    render(<Badge variant={'unknown' as never} size="sm" dot={false}>fallback</Badge>);
    expect(screen.getByText('default-badge')).toBeInTheDocument();
    expect(screen.getByText('fallback')).toBeInTheDocument();
  });

  it('EditorialViews renders PhasedRationaleView variants and SpecialistMatrixItemView types', () => {
    render(<PhasedRationaleView text="" />);
    expect(screen.getByText('No detailed rationale recorded.')).toBeInTheDocument();

    render(<PhasedRationaleView text="[Macro Phase] Bullish bias. [Technical Phase] Entry near support." variant="card" />);
    render(<PhasedRationaleView text="[Phase A] Confirmation text." variant="modal" />);
    render(<PhasedRationaleView text="Single paragraph fallback rationale." variant="broadsheet" />);

    render(
      <SpecialistMatrixItemView
        labelKey="macro_assessment"
        value={{
          trend_bias: 'bullish momentum',
          risk_alert: 'bearish divergence',
          note: 'neutral equilibrium',
        }}
      />,
    );
    render(<SpecialistMatrixItemView labelKey="gate_passed" value={true} />);
    render(<SpecialistMatrixItemView labelKey="gate_blocked" value={false} />);
    render(<SpecialistMatrixItemView labelKey="evaluated_at" value="2026-11-24T00:00:00Z" />);
    render(<SpecialistMatrixItemView labelKey="empty_metric" value={null} />);
    expect(screen.getByText('TRUE (YES)')).toBeInTheDocument();
    expect(screen.getByText('FALSE (NO)')).toBeInTheDocument();
  });

  it('StructuredThesisView renders empty, plain text, full structured bull, and partial bear payloads', () => {
    render(<StructuredThesisView content={null} type="bull" />);
    expect(screen.getByText(/No bullish thesis recorded/i)).toBeInTheDocument();

    render(<StructuredThesisView content="" type="bear" />);
    expect(screen.getByText(/No bearish dissent recorded/i)).toBeInTheDocument();

    render(<StructuredThesisView content="First thesis sentence. Second supporting detail. Third sentence here." type="bull" />);
    expect(screen.getByText(/First thesis sentence\. Second supporting detail\./)).toBeInTheDocument();

    render(
      <StructuredThesisView
        type="bull"
        symbol="EURUSD"
        content={{
          bull_thesis: 'Liquidity sweep triggered.',
          strength_score: 8,
          evidence_cited: ['H4 order block', 'DXY rejection'],
          key_levels: ['1.0850', '1.0920'],
          falsification_triggers: ['Close below 1.0800'],
          proposed_entry: 1.086,
          proposed_sl: 1.081,
          proposed_tp: 1.096,
          rr_ratio: 2.0,
          extra_meta: { desk: 'FX-G10' },
          extra_tags: ['SMC', 'OB'],
          extra_note: 'Confirmed in London open',
        }}
      />,
    );
    expect(screen.getByText(/Strength: 8\/10/)).toBeInTheDocument();
    expect(screen.getByText('Evidence Cited')).toBeInTheDocument();
    expect(screen.getByText('Key Price Levels')).toBeInTheDocument();
    expect(screen.getByText('Falsification Triggers')).toBeInTheDocument();
    expect(screen.getByText('Desk: FX-G10')).toBeInTheDocument();
    expect(screen.getByText('Confirmed in London open')).toBeInTheDocument();

    render(
      <StructuredThesisView
        type="bear"
        content={{
          risk_severity: 7,
          key_points: ['Liquidity tightening', 'RSI overbought'],
          symbol: 'EURUSD',
          side: 'BEAR',
          evidence_cited: [],
          key_levels: [],
          falsification_triggers: [],
          empty_tw_tags: [],
          empty_rk_note: '',
          empty_undef: undefined,
          empty_null: null,
        }}
      />,
    );
    expect(screen.getByText(/Risk Severity: 7\/10/)).toBeInTheDocument();
    expect(screen.getByText('Liquidity tightening')).toBeInTheDocument();
    expect(screen.queryByText(/Empty Tw Tags/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Empty Rk Note/i)).not.toBeInTheDocument();

    render(<StructuredThesisView type="bull" content={{ thesis: 'Scoreless narrative object.' }} />);
    expect(screen.getByText('Scoreless narrative object.')).toBeInTheDocument();
  });

  it('EmptyState and MonikaInfiniteIcon render all states', () => {
    const onAction = vi.fn();
    render(
      <EmptyState
        title="NO TRADES"
        message="Ledger empty"
        icon={<span data-testid="empty-icon">E</span>}
        actionLabel="REFRESH"
        onAction={onAction}
        compact
      />,
    );
    expect(screen.getByTestId('empty-icon')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
    expect(onAction).toHaveBeenCalledTimes(1);

    render(<EmptyState message="Default non-compact" icon={<span>Icon</span>} actionLabel="GO" onAction={onAction} />);
    render(<EmptyState message="Without action" />);

    render(<MonikaInfiniteIcon glow size={32} className="logo-cls" />);
    render(<MonikaInfiniteIcon />);
    expect(screen.getAllByAltText('Monika Sculptural Möbius Infinity Logo')).toHaveLength(2);
  });

  it('Skeleton, StatusIndicator, and TypewriterButton render all branches', () => {
    render(<Skeleton />);
    render(<SkeletonCard width="80%" />);
    render(<SkeletonText rows={2} />);
    render(<SkeletonText />);

    render(<StatusIndicator status="connected" label="MT5" size="md" tooltip="Live feed" />);
    render(<StatusIndicator status={'bogus' as never} size="sm" />);
    expect(screen.getByLabelText('MT5: ONLINE')).toBeInTheDocument();
    expect(screen.getByLabelText('UNKNOWN')).toBeInTheDocument();

    const playSpy = vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    const onBtnClick = vi.fn();
    render(
      <TypewriterButton variant="primary" size="lg" icon={<span data-testid="btn-icon">*</span>} onClick={onBtnClick}>
        Execute
      </TypewriterButton>,
    );
    expect(screen.getByTestId('btn-icon')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Execute/i }));
    expect(playSpy).toHaveBeenCalled();
    expect(onBtnClick).toHaveBeenCalledTimes(1);

    render(<TypewriterButton disabled>Disabled Btn</TypewriterButton>);
    expect(screen.getByRole('button', { name: 'Disabled Btn' })).toBeDisabled();
  });
});
