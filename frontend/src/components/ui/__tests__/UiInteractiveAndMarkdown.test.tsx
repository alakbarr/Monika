import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { AnalogDial } from '../AnalogDial';
import { BootSequence } from '../BootSequence';
import {
  AudioToggleIcon,
  CrtMonitorIcon,
  FloppyDiskIcon,
  FolderDeskIcon,
  GlobeDeskIcon,
  MagnifierDeskIcon,
  MailDeskIcon,
  NotebookDeskIcon,
  TelegraphDeskIcon,
  TrashDeskIcon,
  WaxSealDeskIcon,
} from '../Icons';
import { KeyboardShortcutsPanel } from '../KeyboardShortcutsPanel';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { VuMeter } from '../VuMeter';
import { WindowFrame } from '../WindowFrame';

describe('Interactive UI components & MarkdownRenderer coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
    window.history.replaceState({}, '', '/');
  });

  afterEach(() => {
    vi.useRealTimers();
    sessionStorage.clear();
    window.history.replaceState({}, '', '/');
    vi.restoreAllMocks();
  });

  it('AnalogDial covers valid/invalid values, equal min/max, dangerZone standard & inverted arcs, label & empty unit', () => {
    render(<AnalogDial value={80} min={0} max={100} label="Exposure" unit="%" dangerZone={25} />);
    render(<AnalogDial value={60} min={0} max={100} dangerZone={45} dangerInverted />);
    render(<AnalogDial value={20} min={0} max={100} dangerZone={75} dangerInverted unit="" />);
    render(<AnalogDial value={90} min={0} max={100} dangerZone={80} dangerInverted unit="pts" />);
    render(<AnalogDial value={10} min={10} max={10} dangerZone={10} />);
    render(<AnalogDial value={Number.NaN} />);

    expect(screen.getByText('Exposure')).toBeInTheDocument();
    expect(screen.getByText('80.0')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('BootSequence skips when query param/reduced-motion/sessionStorage set, and dismisses via timer, keys, click, or storage error', () => {
    vi.useFakeTimers();
    const onComplete = vi.fn();

    window.history.replaceState({}, '', '/?noboot=1');
    const { unmount: unmountUrl } = render(<BootSequence onComplete={onComplete} />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(onComplete).toHaveBeenCalledTimes(1);
    unmountUrl();

    window.history.replaceState({}, '', '/');
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockReturnValue({
        matches: true,
        media: '(prefers-reduced-motion: reduce)',
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }),
    );
    const { unmount: unmountReduced } = render(<BootSequence onComplete={onComplete} />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    unmountReduced();

    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockReturnValue({
        matches: false,
        media: '(prefers-reduced-motion: reduce)',
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      }),
    );
    sessionStorage.setItem('monika_boot_seen', 'true');
    const { unmount: unmountSeen } = render(<BootSequence />);
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    unmountSeen();

    sessionStorage.clear();
    const { unmount: unmountKey } = render(<BootSequence onComplete={onComplete} />);
    expect(screen.getByRole('status', { name: 'Booting Monika Autonomous Desk' })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'a' });
    expect(screen.getByRole('status')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    unmountKey();

    sessionStorage.clear();
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceeded');
    });
    render(<BootSequence onComplete={onComplete} />);
    expect(screen.getByRole('status')).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(150);
    });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(setItemSpy).toHaveBeenCalled();
  });

  it('Icons renders every architectural linework icon including muted and active audio states', () => {
    const { container } = render(
      <div>
        <FolderDeskIcon size={20} />
        <CrtMonitorIcon />
        <FloppyDiskIcon />
        <MailDeskIcon />
        <NotebookDeskIcon />
        <TelegraphDeskIcon />
        <WaxSealDeskIcon />
        <GlobeDeskIcon />
        <TrashDeskIcon />
        <AudioToggleIcon muted={false} />
        <AudioToggleIcon muted={true} />
        <MagnifierDeskIcon />
      </div>,
    );
    expect(container.querySelectorAll('svg')).toHaveLength(12);
  });

  it('KeyboardShortcutsPanel handles closed, Escape vs other keys, backdrop click, and Close button', () => {
    const onClose = vi.fn();
    const { rerender, container } = render(<KeyboardShortcutsPanel isOpen={false} onClose={onClose} />);
    expect(container.firstChild).toBeNull();

    rerender(<KeyboardShortcutsPanel isOpen={true} onClose={onClose} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText('Keyboard Navigation & Command Reference'));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(2);

    fireEvent.click(screen.getByRole('dialog', { name: 'Keyboard Shortcuts' }));
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('MarkdownRenderer covers all markdown nodes, code copy success/reset/error, and streaming cursor', async () => {
    vi.useFakeTimers();
    const writeTextMock = vi
      .fn()
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error('Clipboard blocked'));
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextMock },
    });

    const md = [
      '# Title H1',
      '## Title H2',
      '### Title H3',
      '#### Title H4',
      'Paragraph with **strong**, *italic*, [link](https://example.com), and `inlineCode()`.',
      '- Unordered item',
      '1. Ordered item',
      '> Quoted line',
      '---',
      '| Metric | Value |\n| --- | --- |\n| Sharpe | 2.1 |',
      '```typescript',
      'const alpha = 1;',
      '```',
      '```',
      'plain fence',
      '```',
    ].join('\n\n');

    const { container } = render(<MarkdownRenderer content={md} className="custom-md" isStreaming={true} />);
    expect(screen.getByText('TYPESCRIPT')).toBeInTheDocument();
    expect(screen.getByText('CODE')).toBeInTheDocument();
    expect(container.querySelector('.typewriter-cursor')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'link' })).toHaveAttribute('href', 'https://example.com');

    const copyButtons = screen.getAllByRole('button', { name: /COPY/i });
    await act(async () => {
      fireEvent.click(copyButtons[0]);
      await Promise.resolve();
    });
    expect(screen.getByText('COPIED')).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(screen.queryByText('COPIED')).not.toBeInTheDocument();

    // Second copy triggers rejection catch safely
    await act(async () => {
      fireEvent.click(copyButtons[1]);
      await Promise.resolve();
    });
    expect(writeTextMock).toHaveBeenCalledTimes(2);
  });

  it('VuMeter covers invalid, normal, warn, critical, and equal min/max states', () => {
    render(<VuMeter label="Drawdown" value={null} />);
    render(<VuMeter label="Margin" value={40} warnThreshold={70} critThreshold={85} />);
    render(<VuMeter label="Heat" value={75} warnThreshold={70} critThreshold={85} />);
    render(<VuMeter label="Limit" value={92} warnThreshold={70} critThreshold={85} />);
    render(<VuMeter label="Flat" value={5} min={5} max={5} />);

    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.getByText('40.0')).toBeInTheDocument();
    expect(screen.getByText('75.0')).toBeInTheDocument();
    expect(screen.getByText('92.0')).toBeInTheDocument();
  });

  it('WindowFrame covers collapsed default, toolbar, statusBar, actions, maximize toggle, focus, and close', () => {
    const onClose = vi.fn();
    const onFocus = vi.fn();

    render(
      <WindowFrame
        title="Terminal Window"
        icon={<span data-testid="wf-icon">W</span>}
        toolbar={<span>Toolbar Strip</span>}
        statusBar={<span>Ready</span>}
        actions={<button type="button">Action</button>}
        onClose={onClose}
        onFocus={onFocus}
      >
        <span>Frame Body</span>
      </WindowFrame>,
    );

    expect(screen.getByTestId('wf-icon')).toBeInTheDocument();
    expect(screen.getByText('Toolbar Strip')).toBeInTheDocument();
    expect(screen.getByText('Frame Body')).toBeInTheDocument();
    expect(screen.getByText('Ready')).toBeInTheDocument();

    // Toggle maximize on and off
    fireEvent.click(screen.getByRole('button', { name: 'Expand Section' }));
    fireEvent.click(screen.getByRole('button', { name: 'Exit Fullscreen' }));

    fireEvent.click(screen.getByText('Frame Body'));
    expect(onFocus).toHaveBeenCalled();

    const closeBtn = screen.getByRole('button', { name: 'Close' });
    fireEvent.click(closeBtn);
    expect(onClose).toHaveBeenCalledTimes(1);

    render(
      <WindowFrame title="Collapsed Frame" defaultCollapsed toolbar={<span>Hidden Toolbar</span>}>
        <span>Hidden Body</span>
      </WindowFrame>,
    );
    expect(screen.queryByText('Hidden Toolbar')).not.toBeInTheDocument();
    expect(screen.queryByText('Hidden Body')).not.toBeInTheDocument();
  });
});
