import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Badge, type BadgeVariant } from '../Badge';
import { Card } from '../Card';
import { PhasedRationaleView, SpecialistMatrixItemView } from '../EditorialViews';
import { StructuredThesisView } from '../StructuredThesisView';
import { EmptyState } from '../EmptyState';
import { ManualOrderRiskPreviewCard } from '../ManualOrderRiskPreviewCard';
import { MonikaInfiniteIcon } from '../MonikaInfiniteIcon';
import { SegmentedProgressBar } from '../SegmentedProgressBar';
import { Skeleton, SkeletonCard, SkeletonText } from '../Skeleton';
import { StatusIndicator } from '../StatusIndicator';
import { ThemeToggle } from '../ThemeToggle';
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

  it('Card renders variants, interactive click, header vs title, collapsible toggle, close button, and footer', () => {
    const onClick = vi.fn();
    const onClose = vi.fn();
    render(
      <Card
        title="Risk Panel"
        icon={<span data-testid="card-icon">I</span>}
        variant="coral"
        onClick={onClick}
        onClose={onClose}
        collapsible
        footer={<span>Card Footer</span>}
      >
        <span>Card Content</span>
      </Card>,
    );

    expect(screen.getByText('Risk Panel')).toBeInTheDocument();
    expect(screen.getByTestId('card-icon')).toBeInTheDocument();
    expect(screen.getByText('Card Content')).toBeInTheDocument();
    expect(screen.getByText('Card Footer')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Collapse Section' }));
    expect(screen.queryByText('Card Content')).not.toBeInTheDocument();
    expect(onClick).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Expand Section' }));
    expect(screen.getByText('Card Content')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Close Section' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onClick).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText('Risk Panel'));
    expect(onClick).toHaveBeenCalledTimes(1);

    render(
      <Card variant="green" header={<span>Custom Header</span>}>
        <span>Green Body</span>
      </Card>,
    );
    expect(screen.getByText('Custom Header')).toBeInTheDocument();
    render(<Card><span>Bare Card</span></Card>);
    expect(screen.getByText('Bare Card')).toBeInTheDocument();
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

  it('EmptyState, ManualOrderRiskPreviewCard, and MonikaInfiniteIcon render all states', () => {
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

    render(<ManualOrderRiskPreviewCard preview={null} loadingPreview={true} />);
    expect(screen.getByText('Calculating...')).toBeInTheDocument();
    expect(screen.getByText('Risk Gate warning')).toBeInTheDocument();

    render(
      <ManualOrderRiskPreviewCard
        loadingPreview={false}
        preview={{
          risk_amount: 50,
          reward_amount: 100,
          risk_reward_ratio: 2,
          passed_risk_gate: true,
        }}
      />,
    );
    expect(screen.getByText('$50.00')).toBeInTheDocument();
    expect(screen.getByText('1:2.00')).toBeInTheDocument();
    expect(screen.getByText('Deterministic RiskGate validation passed')).toBeInTheDocument();

    render(<ManualOrderRiskPreviewCard loadingPreview={false} preview={{ violations: ['Max exposure hit'] }} />);
    expect(screen.getByText('Max exposure hit')).toBeInTheDocument();

    render(
      <ManualOrderRiskPreviewCard
        loadingPreview={false}
        preview={{
          estimated_risk_usd: 75,
          estimated_reward_usd: 225,
          rr_ratio: 3,
          risk_gate_allowed: true,
        }}
      />,
    );
    expect(screen.getByText('$75.00')).toBeInTheDocument();
    expect(screen.getByText('$225.00')).toBeInTheDocument();
    expect(screen.getByText('1:3.00')).toBeInTheDocument();

    render(
      <ManualOrderRiskPreviewCard
        loadingPreview={false}
        preview={{
          estimated_risk_usd: 120,
          estimated_reward_usd: 60,
          rr_ratio: 0.5,
          risk_gate_allowed: false,
          risk_gate_reason: 'Daily loss cap reached',
        }}
      />,
    );
    expect(screen.getByText('$120.00')).toBeInTheDocument();
    expect(screen.getByText('Daily loss cap reached')).toBeInTheDocument();

    render(<MonikaInfiniteIcon glow size={32} className="logo-cls" />);
    render(<MonikaInfiniteIcon />);
    expect(screen.getAllByAltText('Monika Sculptural Möbius Infinity Logo')).toHaveLength(2);
  });

  it('SegmentedProgressBar, Skeleton, StatusIndicator, ThemeToggle, and TypewriterButton render all branches', () => {
    render(<SegmentedProgressBar value={75} max={100} label="Budget" valueDisplay="75%" variant="salmon" />);
    render(<SegmentedProgressBar value={10} max={0} variant={'unknown' as never} />);
    expect(screen.getByText('Budget')).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();

    render(<Skeleton />);
    render(<SkeletonCard width="80%" />);
    render(<SkeletonText rows={2} />);
    render(<SkeletonText />);

    render(<StatusIndicator status="connected" label="MT5" size="md" tooltip="Live feed" />);
    render(<StatusIndicator status={'bogus' as never} size="sm" />);
    expect(screen.getByLabelText('MT5: ONLINE')).toBeInTheDocument();
    expect(screen.getByLabelText('UNKNOWN')).toBeInTheDocument();

    render(<ThemeToggle className="custom-toggle" />);
    expect(screen.getByText('ALABASTER')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Switch to Dark Mode' }));
    expect(useDashboardStore.getState().theme).toBe('dark');
    expect(screen.getByText('GRAPHITE')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Switch to Light Mode' }));
    expect(useDashboardStore.getState().theme).toBe('light');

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
