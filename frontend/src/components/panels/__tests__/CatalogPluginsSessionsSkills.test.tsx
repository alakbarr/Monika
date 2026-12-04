import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PluginManagerPanel } from '../PluginManagerPanel';
import { SessionBrowserPanel } from '../SessionBrowserPanel';
import { SkillManagerPanel } from '../SkillManagerPanel';
import { useDashboardStore } from '../../../store/dashboardStore';
import { api } from '../../../lib/api';
import { sounds } from '../../../lib/soundEffects';
import type {
  ConversationMessageItem,
  ConversationSessionItem,
  CrystallizedSkillItem,
  PluginCatalogItem,
  PluginItem,
  SkillStatsResponse,
} from '../../../types/openapi';

function makeDeferred<T>() {
  let resolve!: (val: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('Catalog & Ops panels: PluginManagerPanel, SessionBrowserPanel, SkillManagerPanel', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(sounds, 'playClick').mockImplementation(() => {});
    useDashboardStore.setState({ userRole: 'admin' });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  describe('PluginManagerPanel & plugin subcomponents', () => {
    const samplePlugins: PluginItem[] = [
      {
        id: 'ext-macro',
        name: 'Macro Extension',
        version: '1.2.0',
        category: 'data',
        origin: 'pip',
        enabled: true,
        status: 'ACTIVE',
        can_toggle: true,
        can_uninstall: true,
        description: 'Macro data feeds',
      },
      {
        id: 'ext-degraded',
        name: 'Degraded Feed',
        version: '0.9.1',
        category: 'broker',
        origin: 'local',
        enabled: false,
        status: 'DEGRADED: missing api key',
        status_message: 'Missing provider token',
        can_toggle: true,
        can_uninstall: false,
        description: '',
      },
      {
        id: 'core-risk',
        name: 'Core Risk Invariant',
        version: '2.0.0',
        category: 'risk',
        origin: 'builtin',
        enabled: true,
        status: 'ACTIVE',
        can_toggle: false,
        can_uninstall: false,
        description: 'Immutable RiskGate',
      },
    ];

    const sampleCatalog: PluginCatalogItem[] = [
      {
        id: 'ext-macro',
        name: 'Macro Extension',
        package: 'monika-plugin-macro',
        version: '1.2.0',
        category: 'data',
        author: 'Monika Team',
        description: 'Official macro extension',
      },
      {
        id: 'ext-sentiment',
        name: 'Sentiment Pro',
        package: 'monika-plugin-sentiment',
        version: '1.0.0',
        category: 'nlp',
        author: 'Community',
        description: 'News sentiment scorer',
      },
    ];

    it('handles initial load errors and undefined payloads', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      const pluginsSpy = vi.spyOn(api, 'plugins').mockRejectedValueOnce(new Error('Plugins offline')).mockResolvedValueOnce({} as never);
      const catalogSpy = vi.spyOn(api, 'pluginCatalog').mockRejectedValueOnce(new Error('Catalog offline')).mockResolvedValueOnce({} as never);

      render(<PluginManagerPanel />);
      await waitFor(() => expect(consoleSpy).toHaveBeenCalled());
      await waitFor(() => expect(screen.getByRole('button', { name: 'Refresh' })).not.toBeDisabled());
      expect(screen.getByText('Installed Plugins (0)')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
      await waitFor(() => expect(pluginsSpy).toHaveBeenCalledTimes(2));
      expect(catalogSpy).toHaveBeenCalledTimes(2);
    }, 20_000);

    it('toggles, searches, filters, and uninstalls plugins', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

      vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: samplePlugins });
      vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: sampleCatalog });

      const toggleDeferred = makeDeferred<{ status: string; plugins?: PluginItem[] }>();
      const toggleSpy = vi
        .spyOn(api, 'pluginToggle')
        .mockReturnValueOnce(toggleDeferred.promise)
        .mockResolvedValueOnce({ status: 'ok' }) // no plugins array -> local state fallback (true -> false)
        .mockResolvedValueOnce({ status: 'ok' }) // local state fallback (false -> true)
        .mockRejectedValueOnce(new Error('Toggle rejected'));

      const uninstallSpy = vi
        .spyOn(api, 'pluginUninstall')
        .mockResolvedValueOnce({ status: 'ok', package_name: 'ext-macro', output: 'Uninstalled ext-macro', plugins: samplePlugins })
        .mockResolvedValueOnce({ status: 'ok', package_name: 'ext-macro', output: '' })
        .mockRejectedValueOnce(new Error('Uninstall failed'))
        .mockRejectedValueOnce('raw uninstall fail');

      render(<PluginManagerPanel />);
      expect(await screen.findByText('Macro Extension')).toBeInTheDocument();
      expect(screen.getByText('Missing provider token')).toBeInTheDocument();
      expect(screen.getByText('No description provided.')).toBeInTheDocument();
      expect(screen.getByText('DEGRADED')).toBeInTheDocument();

      // Search & Category filtering
      const searchBox = screen.getByPlaceholderText('Search plugins by name, id, description...');
      fireEvent.change(searchBox, { target: { value: 'missing' } }); // matches nothing in name/id/desc
      expect(screen.queryByText('Macro Extension')).not.toBeInTheDocument();
      fireEvent.change(searchBox, { target: { value: 'macro' } });
      expect(screen.getByText('Macro Extension')).toBeInTheDocument();
      fireEvent.change(searchBox, { target: { value: '' } });

      const catSelect = screen.getByRole('combobox');
      fireEvent.change(catSelect, { target: { value: 'broker' } });
      expect(screen.getByText('Degraded Feed')).toBeInTheDocument();
      expect(screen.queryByText('Macro Extension')).not.toBeInTheDocument();
      fireEvent.change(catSelect, { target: { value: 'all' } });

      // Toggle while pending blocks concurrent toggle, then resolves with plugins
      const toggleButtons = screen.getAllByRole('button', { name: /ON \(Active\)|OFF \(Standby\)/i });
      fireEvent.click(toggleButtons[0]);
      expect(screen.getByText('Updating...')).toBeInTheDocument();
      fireEvent.click(toggleButtons[1]); // blocked because actionPendingId !== null
      expect(toggleSpy).toHaveBeenCalledTimes(1);

      await act(async () => {
        toggleDeferred.resolve({ status: 'ok', plugins: samplePlugins });
        await Promise.resolve();
        await Promise.resolve();
      });

      // Toggle fallback state update (OFF then ON)
      fireEvent.click(screen.getAllByRole('button', { name: /ON \(Active\)/i })[0]);
      await waitFor(() => expect(screen.getAllByRole('button', { name: /OFF \(Standby\)/i })).toHaveLength(2));
      fireEvent.click(screen.getAllByRole('button', { name: /OFF \(Standby\)/i })[0]);
      await waitFor(() => expect(screen.getAllByRole('button', { name: /ON \(Active\)/i })).toHaveLength(2));
      expect(toggleSpy).toHaveBeenCalledTimes(3);

      // Toggle failure banner + dismiss
      fireEvent.click(screen.getAllByRole('button', { name: /ON \(Active\)/i })[0]);
      expect(await screen.findByText(/Failed to toggle plugin status: Error: Toggle rejected/)).toBeInTheDocument();
      expect(consoleSpy).toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Dismiss status message' }));

      // Uninstall: Cancel -> Confirm (with output+plugins) -> Confirm (empty output, no plugins -> loadData) -> Error -> non-Error
      fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));
      expect(screen.getByText('UNINSTALL PLUGIN PACKAGE')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
      expect(screen.queryByText('UNINSTALL PLUGIN PACKAGE')).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));
      fireEvent.click(screen.getByRole('button', { name: 'UNINSTALL' }));
      expect(await screen.findByText('Uninstalled ext-macro')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));
      fireEvent.click(screen.getByRole('button', { name: 'UNINSTALL' }));
      expect(await screen.findByText('Package ext-macro uninstalled successfully.')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));
      fireEvent.click(screen.getByRole('button', { name: 'UNINSTALL' }));
      expect(await screen.findByText('Failed to uninstall package: Uninstall failed')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Uninstall' }));
      fireEvent.click(screen.getByRole('button', { name: 'UNINSTALL' }));
      expect(await screen.findByText('Failed to uninstall package: raw uninstall fail')).toBeInTheDocument();
      expect(uninstallSpy).toHaveBeenCalledTimes(4);
    }, 20_000);

    it('handles marketplace and custom pip installs with admin role gating and console modal', async () => {
      vi.spyOn(api, 'plugins').mockResolvedValue({ plugins: samplePlugins });
      vi.spyOn(api, 'pluginCatalog').mockResolvedValue({ catalog: sampleCatalog });

      const installDeferred = makeDeferred<{ status: string; package_name: string; output?: string; plugins?: PluginItem[] }>();
      const installSpy = vi
        .spyOn(api, 'pluginInstall')
        .mockReturnValueOnce(installDeferred.promise)
        .mockResolvedValueOnce({ status: 'ok', package_name: 'monika-plugin-custom', output: '' })
        .mockRejectedValueOnce(new Error('Pip failed'))
        .mockRejectedValueOnce('raw pip err');

      render(<PluginManagerPanel />);
      expect(await screen.findByText('Macro Extension')).toBeInTheDocument();

      // Non-admin blocks install buttons in Marketplace and Custom Local
      act(() => {
        useDashboardStore.setState({ userRole: 'viewer' });
      });
      fireEvent.click(screen.getByRole('button', { name: /Marketplace Catalog/i }));
      expect(screen.getByRole('button', { name: '✓ Reinstall / Update' })).toBeDisabled();
      expect(screen.getByRole('button', { name: '1-Click Install' })).toBeDisabled();

      fireEvent.click(screen.getByRole('button', { name: 'Custom Local (pip)' }));
      const pipInput = screen.getByPlaceholderText('e.g. monika-plugin-deepseek');
      fireEvent.change(pipInput, { target: { value: 'monika-plugin-custom' } });
      expect(screen.getByRole('button', { name: 'Install via pip' })).toBeDisabled();

      // Switch back to Admin, install from Marketplace: Cancel -> Confirm (pending modal -> resolve)
      act(() => {
        useDashboardStore.setState({ userRole: 'admin' });
      });
      fireEvent.click(screen.getByRole('button', { name: /Marketplace Catalog/i }));
      fireEvent.click(screen.getByRole('button', { name: '1-Click Install' }));
      expect(screen.getByText('CONFIRM PIP PLUGIN INSTALLATION')).toBeInTheDocument();
      // Downgrade role while confirmation modal is open -> runtime RBAC guard blocks install
      act(() => {
        useDashboardStore.setState({ userRole: 'viewer' });
      });
      fireEvent.click(screen.getByRole('button', { name: 'INSTALL PACKAGE' }));
      expect(screen.getByText('Forbidden: Installing plugins requires Role.ADMIN privileges.')).toBeInTheDocument();
      act(() => {
        useDashboardStore.setState({ userRole: 'admin' });
      });

      fireEvent.click(screen.getByRole('button', { name: '1-Click Install' }));
      expect(screen.getByText('CONFIRM PIP PLUGIN INSTALLATION')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));

      fireEvent.click(screen.getByRole('button', { name: '1-Click Install' }));
      fireEvent.click(screen.getByRole('button', { name: 'INSTALL PACKAGE' }));
      expect(screen.getByText('INSTALLING PLUGIN VIA PIP...')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Please wait...' })).toBeDisabled();

      await act(async () => {
        installDeferred.resolve({ status: 'ok', package_name: 'monika-plugin-sentiment', output: 'Installed ok', plugins: samplePlugins });
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText('TERMINAL INSTALLATION OUTPUT')).toBeInTheDocument();
      expect(screen.getByText('Installed ok')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Close terminal output' }));

      // Custom Pip install: success (empty output, no plugins), Error, non-Error
      fireEvent.click(screen.getByRole('button', { name: 'Custom Local (pip)' }));
      fireEvent.click(screen.getByRole('button', { name: 'Install via pip' }));
      fireEvent.click(screen.getByRole('button', { name: 'INSTALL PACKAGE' }));
      expect(await screen.findByText(/Successfully installed monika-plugin-custom/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Close' }));

      fireEvent.click(screen.getByRole('button', { name: 'Install via pip' }));
      fireEvent.click(screen.getByRole('button', { name: 'INSTALL PACKAGE' }));
      expect(await screen.findByText(/\[ERROR\] Installation failed:\s*Pip failed/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Close' }));

      fireEvent.click(screen.getByRole('button', { name: 'Install via pip' }));
      fireEvent.click(screen.getByRole('button', { name: 'INSTALL PACKAGE' }));
      expect(await screen.findByText(/\[ERROR\] Installation failed:\s*raw pip err/)).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Close' }));

      expect(installSpy).toHaveBeenCalledTimes(4);
    });
  });

  describe('SessionBrowserPanel & SessionTranscriptPane', () => {
    it('handles empty/non-array/error sessions and unmount during pending message fetch', async () => {
      vi.spyOn(api, 'sessions')
        .mockRejectedValueOnce(new Error('Sessions error'))
        .mockRejectedValueOnce('raw session err')
        .mockResolvedValueOnce('not-array' as never);

      render(<SessionBrowserPanel />);
      expect(await screen.findByText('Failed to load sessions: Sessions error')).toBeInTheDocument();
      expect(screen.getByText('No Session Selected')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Refresh sessions' }));
      expect(await screen.findByText('Failed to load sessions: raw session err')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Refresh sessions' }));
      expect(await screen.findByText('No sessions matching filter.')).toBeInTheDocument();

      // Test unmount while sessionMessages is pending (success & error branches)
      const pendingMsgOk = makeDeferred<ConversationMessageItem[]>();
      const pendingMsgErr = makeDeferred<ConversationMessageItem[]>();
      vi.spyOn(api, 'sessions').mockResolvedValue([{ session_id: 'sess-pending', source: 'dashboard', message_count: 1 }]);
      vi.spyOn(api, 'sessionMessages').mockReturnValueOnce(pendingMsgOk.promise).mockReturnValueOnce(pendingMsgErr.promise);

      const view1 = render(<SessionBrowserPanel />);
      await waitFor(() => expect(api.sessionMessages).toHaveBeenCalledTimes(1));
      view1.unmount();
      await act(async () => {
        pendingMsgOk.resolve([]);
        await Promise.resolve();
      });

      const view2 = render(<SessionBrowserPanel />);
      await waitFor(() => expect(api.sessionMessages).toHaveBeenCalledTimes(2));
      view2.unmount();
      await act(async () => {
        pendingMsgErr.reject(new Error('late error'));
        await Promise.resolve();
      });
    });

    it('renders sessions, filters, search, and full transcript messages & errors', async () => {
      const sessions: ConversationSessionItem[] = [
        {
          session_id: 'dash-001',
          source: 'dashboard',
          last_role: 'user',
          last_message: 'Check EURUSD exposure',
          first_active: '2026-11-24T00:00:00Z',
          last_active: '2026-11-24T01:00:00Z',
          message_count: 2,
        },
        {
          session_id: 'tg-002',
          source: 'telegram',
          last_role: 'assistant',
          last_message: 'Risk limit respected',
          first_active: '2026-11-24T00:10:00Z',
          last_active: null,
          message_count: 1,
        },
        {
          session_id: 'tg-003',
          source: 'telegram',
          last_message: '',
          first_active: null,
          last_active: null,
          message_count: 0,
        },
      ];

      const messages: ConversationMessageItem[] = [
        { id: 1, role: 'user', message: 'Check EURUSD exposure', timestamp: '2026-11-24T00:59:00Z' },
        { id: 2, role: 'assistant', message: 'Exposure within 1% budget', timestamp: null },
      ];

      const sessionsSpy = vi.spyOn(api, 'sessions').mockResolvedValue(sessions);
      const msgDeferred = makeDeferred<ConversationMessageItem[]>();
      const msgsSpy = vi
        .spyOn(api, 'sessionMessages')
        .mockReturnValueOnce(msgDeferred.promise)
        .mockResolvedValueOnce('not-array' as never)
        .mockRejectedValueOnce(new Error('Transcript read error'))
        .mockRejectedValueOnce('raw transcript err')
        .mockResolvedValue(messages);

      render(<SessionBrowserPanel />);
      await waitFor(() => expect(msgsSpy).toHaveBeenCalledWith('dash-001', 200));
      expect(screen.getByText('Loading transcript...')).toBeInTheDocument();

      await act(async () => {
        msgDeferred.resolve(messages);
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(screen.getByText('Exposure within 1% budget')).toBeInTheDocument();
      expect(screen.getAllByText('dash-001').length).toBeGreaterThanOrEqual(2);

      // Switch to tg-002 -> non-array fallback -> "No messages recorded in this session."
      fireEvent.click(screen.getByText('tg-002'));
      expect(await screen.findByText('No messages recorded in this session.')).toBeInTheDocument();

      // Switch to tg-003 -> Error thrown
      fireEvent.click(screen.getByText('tg-003'));
      expect(await screen.findByText('Failed to load messages for session tg-003: Transcript read error')).toBeInTheDocument();

      // Switch back to dash-001 -> raw string error
      fireEvent.click(screen.getByText('dash-001'));
      expect(await screen.findByText('Failed to load messages for session dash-001: raw transcript err')).toBeInTheDocument();

      // Search by last_message, no match, clear search
      const searchInput = screen.getByPlaceholderText('Search sessions...');
      fireEvent.change(searchInput, { target: { value: 'respected' } });
      expect(screen.getByText('tg-002')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /dash-001/ })).not.toBeInTheDocument();

      fireEvent.change(searchInput, { target: { value: 'nonexistent' } });
      expect(screen.getByText('No sessions matching filter.')).toBeInTheDocument();

      fireEvent.click(screen.getByLabelText('Clear session search'));
      expect(screen.getAllByText('dash-001').length).toBeGreaterThanOrEqual(1);

      // Filter tabs: Dashboard, Telegram, All
      fireEvent.click(screen.getByRole('button', { name: 'Dashboard' }));
      await waitFor(() => expect(sessionsSpy).toHaveBeenCalledWith('dashboard', 100));
      fireEvent.click(screen.getByRole('button', { name: 'Telegram' }));
      await waitFor(() => expect(sessionsSpy).toHaveBeenCalledWith('telegram', 100));
      fireEvent.click(screen.getByRole('button', { name: 'All' }));
      await waitFor(() => expect(sessionsSpy).toHaveBeenCalledWith(undefined, 100));
    }, 20_000);
  });

  describe('SkillManagerPanel & SkillCatalogAndModals', () => {
    it('handles initial load failures and empty skills list', async () => {
      const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
      vi.spyOn(api, 'skillsCrystallized')
        .mockRejectedValueOnce(new Error('Skills API down'))
        .mockRejectedValueOnce('raw skills err')
        .mockResolvedValueOnce({} as never);

      render(<SkillManagerPanel />);
      expect(await screen.findByText(/Skills API down/)).toBeInTheDocument();
      expect(consoleSpy).toHaveBeenCalled();

      fireEvent.click(screen.getByLabelText('Refresh skills catalog'));
      expect(await screen.findByText(/Failed to fetch crystallized skills/)).toBeInTheDocument();

      fireEvent.click(screen.getByLabelText('Refresh skills catalog'));
      expect(await screen.findByText('No crystallized skills match current filters.')).toBeInTheDocument();
    }, 20_000);

    it('filters skills and executes crystallize and curate workflows', async () => {
      const skillsPositive: CrystallizedSkillItem[] = [
        {
          name: 'london_sweep_eurusd',
          file: 'skills/london_sweep_eurusd.md',
          symbol: 'EURUSD',
          status: 'active',
          is_deprecated: false,
          description: 'Sweep liquidity at London open',
          win_rate: 0.75,
          win_count: 6,
          total_trades: 8,
          total_pnl_usd: 820.5,
          last_crystallized_at: '2026-11-24T01:00:00Z',
        },
        {
          name: 'ny_fade_xauusd',
          file: 'skills/ny_fade_xauusd.md',
          symbol: 'XAUUSD',
          status: 'active',
          is_deprecated: false,
          total_pnl_usd: -120.25,
          win_count: 2,
          total_trades: 5,
          last_crystallized_at: null,
        },
        {
          name: 'old_breakout_gbpusd',
          file: 'skills/old_breakout_gbpusd.md',
          symbol: 'GBPUSD',
          status: 'deprecated',
          is_deprecated: true,
          deprecation_reason: 'Edge decayed below 45%',
          win_rate: 0.4,
          win_count: 4,
          total_trades: 10,
          total_pnl_usd: -50,
        },
      ];

      vi.spyOn(api, 'skillsCrystallized').mockResolvedValue({ skills: skillsPositive });

      const crystallizeSpy = vi
        .spyOn(api, 'skillCrystallize')
        .mockResolvedValueOnce({ status: 'ok', count: 2 })
        .mockResolvedValueOnce({ status: 'ok' })
        .mockRejectedValueOnce(new Error('Synth error'))
        .mockRejectedValueOnce('raw synth err');

      const curateSpy = vi
        .spyOn(api, 'skillCurate')
        .mockResolvedValueOnce({ status: 'ok', pruned_count: 1 })
        .mockResolvedValueOnce({ status: 'ok' })
        .mockRejectedValueOnce(new Error('Curate error'))
        .mockRejectedValueOnce('raw curate err');

      render(<SkillManagerPanel />);
      expect(await screen.findByText('london_sweep_eurusd')).toBeInTheDocument();
      expect(screen.getByText('Edge decayed below 45%')).toBeInTheDocument();

      // Status filters & Symbol filters
      fireEvent.click(screen.getByRole('button', { name: 'Active' }));
      expect(screen.queryByText('old_breakout_gbpusd')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Deprecated' }));
      expect(screen.getByText('old_breakout_gbpusd')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'All' }));

      // Filter symbol to XAUUSD
      fireEvent.click(screen.getByRole('button', { name: 'XAUUSD' }));
      expect(screen.getByText('ny_fade_xauusd')).toBeInTheDocument();
      expect(screen.queryByText('london_sweep_eurusd')).not.toBeInTheDocument();

      // Crystallize with XAUUSD selected
      fireEvent.click(screen.getByRole('button', { name: 'Crystallize' }));
      expect(await screen.findByText(/Crystallization finished: 2 skill\(s\) synthesized or updated\./)).toBeInTheDocument();
      expect(crystallizeSpy).toHaveBeenCalledWith('XAUUSD');

      // Crystallize with All Assets selected (undefined arg & undefined count) + Error + non-Error
      fireEvent.click(screen.getByRole('button', { name: 'All Assets' }));
      fireEvent.click(screen.getByRole('button', { name: 'Crystallize' }));
      expect(await screen.findByText(/Crystallization finished: 0 skill\(s\) synthesized or updated\./)).toBeInTheDocument();
      expect(crystallizeSpy).toHaveBeenCalledWith(undefined);

      fireEvent.click(screen.getByRole('button', { name: 'Crystallize' }));
      expect(await screen.findByText(/Synth error/)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Crystallize' }));
      expect(await screen.findByText(/Crystallization failed/)).toBeInTheDocument();

      // Curate: count present -> undefined count -> Error -> non-Error
      fireEvent.click(screen.getByRole('button', { name: 'Curate' }));
      expect(await screen.findByText(/Curation complete: 1 degraded skill\(s\) evaluated\/pruned\./)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Curate' }));
      expect(await screen.findByText(/Curation complete: 0 degraded skill\(s\) evaluated\/pruned\./)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Curate' }));
      expect(await screen.findByText(/Curate error/)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Curate' }));
      expect(await screen.findByText(/Curation failed/)).toBeInTheDocument();
      expect(curateSpy).toHaveBeenCalledTimes(4);
    }, 20_000);

    it('opens stats modal and executes deprecate confirmation workflow', async () => {
      const skillsPositive: CrystallizedSkillItem[] = [
        {
          name: 'london_sweep_eurusd',
          file: 'skills/london_sweep_eurusd.md',
          symbol: 'EURUSD',
          status: 'active',
          is_deprecated: false,
          win_rate: 0.75,
          win_count: 6,
          total_trades: 8,
          total_pnl_usd: 820.5,
        },
        {
          name: 'ny_fade_xauusd',
          file: 'skills/ny_fade_xauusd.md',
          symbol: 'XAUUSD',
          status: 'active',
          is_deprecated: false,
          total_pnl_usd: -120.25,
          win_count: 2,
          total_trades: 5,
        },
      ];

      const skillsNegativeTotal: CrystallizedSkillItem[] = [
        {
          name: 'ny_fade_xauusd',
          file: 'skills/ny_fade_xauusd.md',
          symbol: 'XAUUSD',
          status: 'deprecated',
          is_deprecated: false,
          total_pnl_usd: -300,
          win_count: 1,
          total_trades: 5,
        },
        {
          name: 'zero_pnl_fallback',
          file: 'skills/zero_pnl_fallback.md',
          symbol: 'EURUSD',
          status: 'active',
          is_deprecated: false,
          win_count: 0,
          total_trades: 0,
        },
      ];

      const statsRich: SkillStatsResponse = {
        skill_name: 'london_sweep_eurusd',
        status: 'active',
        times_triggered: 10,
        wins_count: 7,
        losses_count: 3,
        win_rate: 0.7,
        recent_win_rate: 0.8,
        total_pnl: 820.5,
        recent_outcomes: [true, false, true],
        deprecation_reason: 'Shadow watch only',
      };

      const statsMinimal: SkillStatsResponse = {
        skill_name: 'ny_fade_xauusd',
        times_triggered: 5,
        wins_count: 2,
        losses_count: 3,
        total_pnl: -120.25,
        recent_win_rate: null,
        recent_outcomes: [],
      };

      vi.spyOn(api, 'skillsCrystallized')
        .mockResolvedValueOnce({ skills: skillsPositive })
        .mockResolvedValue({ skills: skillsNegativeTotal });

      const statsSpy = vi
        .spyOn(api, 'skillStats')
        .mockResolvedValueOnce(statsRich)
        .mockResolvedValueOnce(statsMinimal)
        .mockRejectedValueOnce(new Error('Stats error'))
        .mockRejectedValueOnce('raw stats err');

      const deprecateSpy = vi.spyOn(api, 'skillDeprecate').mockResolvedValueOnce({ status: 'ok' });

      render(<SkillManagerPanel />);
      expect(await screen.findByText('london_sweep_eurusd')).toBeInTheDocument();

      // Stats modal: rich -> minimal -> Error -> non-Error
      const statsBtns = screen.getAllByRole('button', { name: 'Stats' });
      fireEvent.click(statsBtns[0]);
      expect(await screen.findByText('SKILL ATTRIBUTION STATS: LONDON_SWEEP_EURUSD')).toBeInTheDocument();
      expect(screen.getByText('Shadow watch only')).toBeInTheDocument();
      fireEvent.click(screen.getByText('DISMISS'));

      fireEvent.click(statsBtns[1]);
      expect(await screen.findByText('SKILL ATTRIBUTION STATS: NY_FADE_XAUUSD')).toBeInTheDocument();
      fireEvent.click(screen.getByText('CLOSE'));

      fireEvent.click(statsBtns[0]);
      expect(await screen.findByText(/Failed to fetch stats: Stats error/)).toBeInTheDocument();

      fireEvent.click(statsBtns[0]);
      expect(await screen.findByText(/Failed to fetch stats: raw stats err/)).toBeInTheDocument();
      expect(statsSpy).toHaveBeenCalledTimes(4);

      // Deprecate modal: Cancel -> Confirm success (loads skillsNegativeTotal!)
      const pruneBtns = screen.getAllByRole('button', { name: 'Prune' });
      fireEvent.click(pruneBtns[0]);
      expect(screen.getByText('PRUNE / DEPRECATE SKILL')).toBeInTheDocument();
      fireEvent.click(screen.getByText('CANCEL'));
      expect(screen.queryByText('PRUNE / DEPRECATE SKILL')).not.toBeInTheDocument();

      fireEvent.click(screen.getAllByRole('button', { name: 'Prune' })[1]);
      fireEvent.click(screen.getByText('CONFIRM DEPRECATION'));
      expect(await screen.findByText(/Skill 'ny_fade_xauusd' marked as deprecated\./)).toBeInTheDocument();
      expect(deprecateSpy).toHaveBeenCalledTimes(1);
      expect(screen.getAllByText('−$300.00').length).toBeGreaterThanOrEqual(1);
    }, 20_000);

    it('handles deprecate API rejection errors cleanly', async () => {
      vi.spyOn(api, 'skillsCrystallized').mockResolvedValue({
        skills: [
          {
            name: 'test_skill',
            file: 'skills/test_skill.md',
            symbol: 'EURUSD',
            status: 'active',
            is_deprecated: false,
            total_pnl_usd: 10,
            win_count: 1,
            total_trades: 1,
          },
        ],
      });
      vi.spyOn(api, 'skillDeprecate')
        .mockRejectedValueOnce(new Error('Deprecate refused'))
        .mockRejectedValueOnce('raw dep err');

      render(<SkillManagerPanel />);
      fireEvent.click(await screen.findByRole('button', { name: 'Prune' }));
      fireEvent.click(screen.getByText('CONFIRM DEPRECATION'));
      expect(await screen.findByText(/Failed to deprecate: Deprecate refused/)).toBeInTheDocument();

      fireEvent.click(screen.getByText('CONFIRM DEPRECATION'));
      expect(await screen.findByText(/Failed to deprecate: raw dep err/)).toBeInTheDocument();
    }, 20_000);
  });
});
