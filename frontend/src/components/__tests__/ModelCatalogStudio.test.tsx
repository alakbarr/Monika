import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ApiError, api } from '../../lib/api';
import { useDashboardStore } from '../../store/dashboardStore';
import { LlmSettingsTab } from '../panels/settings/LlmSettingsTab';
import { SubAgentsWorkspace } from '../panels/SubAgentsWorkspace';
import { BenchmarkTaskWizard } from '../panels/benchmark/BenchmarkTaskWizard';
import { ObservabilityPanel } from '../panels/ObservabilityPanel';
import { ProvidersManagerSection } from '../panels/settings/llm/ProvidersManagerSection';
import { ModelEditorModal } from '../panels/settings/llm/ModelEditorModal';
import { DiscoveryBrowserModal } from '../panels/settings/llm/DiscoveryBrowserModal';
import { ReplaceDeleteModal } from '../panels/settings/llm/ReplaceDeleteModal';
import type { ModelCatalogEntryItem, ProviderSpecItem } from '../../types/openapi';

const SAMPLE_PROVIDERS: ProviderSpecItem[] = [
  {
    id: 'openrouter',
    display_name: 'OpenRouter',
    kind: 'router',
    protocol: 'openai_chat',
    auth_mode: 'api_key',
    enabled: true,
    allow_local_endpoint: false,
    base_url: 'https://openrouter.ai/api/v1',
    api_key_env: 'OPENROUTER_API_KEY',
    discovery: { models_endpoint: 'https://openrouter.ai/api/v1/models' },
    model_count: 2,
    discovered_count: 3,
    discovery_status: 'ok',
  },
  {
    id: 'opencode',
    display_name: 'OpenCode',
    kind: 'harness',
    protocol: 'opencode_harness',
    auth_mode: 'cli_harness',
    enabled: false,
    allow_local_endpoint: false,
    model_count: 1,
    discovered_count: 0,
    discovery_status: null,
  },
];

const SAMPLE_MODELS: ModelCatalogEntryItem[] = [
  {
    model_id: 'meta-llama/llama-3.3-70b-instruct:free',
    provider: 'openrouter',
    model_name: 'meta-llama/llama-3.3-70b-instruct:free',
    wire_model: 'meta-llama/llama-3.3-70b-instruct:free',
    display_name: 'Llama 3.3 Free',
    context_window: 131072,
    max_output_tokens: 8192,
    supports_tool_calling: true,
    supports_caching: false,
    supports_vision: false,
    cost_tier: 'free',
    default_thinking: 'none',
    deprecated: false,
    aliases: ['llama-free'],
    tags: ['free'],
    pricing: { input_per_1m: 0, output_per_1m: 0, is_free: true },
    in_use_by: ['chat_fast'],
  },
  {
    model_id: 'openai/gpt-legacy',
    provider: 'openrouter',
    wire_model: 'openai/gpt-legacy',
    deprecated: true,
    in_use_by: [],
  },
];

describe('UDMC Model & Provider Studio Full Coverage', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ isAuthenticated: true });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('exercises all UDMC api client helpers against fetch cleanly', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: 'success' }),
    });
    vi.stubGlobal('fetch', fetchMock);

    await api.modelDiscovery();
    await api.discoverModels();
    await api.discoverModels({ provider_ids: ['openrouter'] });
    await api.importModels({ model_ids: ['openrouter/test:free'] });
    await api.updateCustomModel('meta-llama/llama-3.3-70b-instruct:free', { deprecated: false });
    await api.deleteCustomModel('meta-llama/llama-3.3-70b-instruct:free');
    await api.deleteCustomModel('meta-llama/llama-3.3-70b-instruct:free', 'openai/gpt-4o');
    await api.configProviders();
    await api.configProviders(false);
    await api.configProviderDetail('openrouter');
    await api.upsertProvider({ id: 'vllm', display_name: 'vLLM' });
    await api.updateProvider('vllm', { display_name: 'vLLM Updated' });
    await api.deleteProvider('vllm');
    await api.deleteProvider('vllm', true);
    await api.testProviderConnection('openrouter');
    await api.testProviderConnection('openrouter', 25);

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v1/config/models/meta-llama%2Fllama-3.3-70b-instruct%3Afree?replace_with=openai%2Fgpt-4o'),
      expect.objectContaining({ method: 'DELETE' }),
    );
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/api/v1/config/providers/vllm?force_cascade=true'),
      expect.objectContaining({ method: 'DELETE' }),
    );
  });

  it('exercises LlmSettingsTab with ProvidersManagerSection, Modals, 409 ReplaceDelete, and WS event', async () => {
    vi.spyOn(api, 'configModels').mockResolvedValue({
      status: 'success',
      count: 2,
      providers: ['openrouter', 'opencode'],
      models: SAMPLE_MODELS,
    } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({
      status: 'success',
      count: 2,
      providers: SAMPLE_PROVIDERS,
    } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      groups: [
        {
          group_id: 'orch',
          label: 'Orchestration',
          lead: { effective_config_role: 'chat_fast', role: 'chat_fast', primary_model: SAMPLE_MODELS[0].model_id },
          subagents: [],
        },
      ],
    } as never);
    vi.spyOn(api, 'modelDiscovery').mockResolvedValue({
      status: 'success',
      discovery_version: 2,
      total_discovered: 2,
      providers: {
        openrouter: {
          provider_id: 'openrouter',
          status: 'ok',
          model_count: 2,
          models: [
            {
              id: SAMPLE_MODELS[0].model_id,
              provider: 'openrouter',
              wire_model: SAMPLE_MODELS[0].model_id,
              context_window: 131072,
              max_output_tokens: 8192,
              input_per_1m: 0,
              output_per_1m: 0,
              is_free: true,
              already_in_catalog: true,
            },
            {
              id: 'qwen/qwen-3-coder:free',
              provider: 'openrouter',
              wire_model: 'qwen/qwen-3-coder:free',
              context_window: 65536,
              max_output_tokens: 4096,
              input_per_1m: 0.2,
              output_per_1m: 0.8,
              is_free: false,
              already_in_catalog: false,
            },
          ],
        },
      },
    } as never);
    vi.spyOn(api, 'discoverModels').mockResolvedValue({ total_discovered: 2, providers: {} } as never);
    vi.spyOn(api, 'importModels').mockResolvedValue({ status: 'success', count: 1, imported: ['qwen/qwen-3-coder:free'], skipped: [], errors: [], reloaded: true } as never);
    vi.spyOn(api, 'upsertCustomModel')
      .mockRejectedValueOnce(new Error('Create fail in tab'))
      .mockResolvedValue({ status: 'success', model_id: 'custom/m-new', reloaded: true } as never);
    vi.spyOn(api, 'updateCustomModel').mockResolvedValue({ status: 'success', model_id: SAMPLE_MODELS[0].model_id, reloaded: true } as never);
    vi.spyOn(api, 'deleteCustomModel')
      .mockRejectedValueOnce(new ApiError('Conflict in use', 409))
      .mockRejectedValueOnce(new Error('Replace fail in tab'))
      .mockResolvedValue({ status: 'success', model_id: SAMPLE_MODELS[0].model_id, reloaded: true } as never);
    vi.spyOn(api, 'testProviderConnection').mockResolvedValue({ status: 'success', provider_id: 'openrouter', ok: true, probe_status: 'ok', discovered_count: 2 } as never);

    const onReload = vi.fn();
    render(<LlmSettingsTab onConfigReloaded={onReload} />);
    expect(await screen.findByText(/PROVIDER, ROUTER & HARNESS STUDIO \(2 PROVIDERS\)/i)).toBeInTheDocument();
    expect(screen.getByText(/DEPRECATED/i)).toBeInTheDocument();

    // WS monika:catalog-updated triggers live refresh
    await act(async () => {
      window.dispatchEvent(new CustomEvent('monika:catalog-updated', { detail: { type: 'model_catalog_updated' } }));
    });
    await waitFor(() => expect(api.configModels).toHaveBeenCalledTimes(2));

    // Clicking Delete when backend returns 409 ApiError opens ReplaceDeleteModal + test onError path
    fireEvent.click(screen.getByLabelText(`Delete model ${SAMPLE_MODELS[0].model_id}`));
    expect(await screen.findByLabelText('Replace and Delete Model')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'REPLACE & DELETE' }));
    expect(await screen.findByText('Replace fail in tab')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Close replace dialog'));

    // Direct click on REPLACE button opens ReplaceDeleteModal and submits cleanly
    fireEvent.click(screen.getByLabelText(`Replace model ${SAMPLE_MODELS[0].model_id}`));
    expect(await screen.findByLabelText('Replacement model selector')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'REPLACE & DELETE' }));
    await waitFor(() => expect(api.deleteCustomModel).toHaveBeenCalledWith(SAMPLE_MODELS[0].model_id, 'openai/gpt-legacy'));

    // Open Edit modal for existing model, toggle checkboxes, save
    fireEvent.click(screen.getByLabelText(`Edit model ${SAMPLE_MODELS[0].model_id}`));
    expect(await screen.findByLabelText('Model Editor')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Editor Aliases'), { target: { value: 'a1, a2' } });
    fireEvent.change(screen.getByLabelText('Editor Tags'), { target: { value: 'fast, router' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MODEL SPEC' }));
    await waitFor(() => expect(api.updateCustomModel).toHaveBeenCalled());

    // Open Create advanced modal -> validation error -> submit error (onError in tab) -> success
    fireEvent.click(screen.getByRole('button', { name: '+ ADVANCED MODEL' }));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MODEL SPEC' }));
    expect(await screen.findByText('Model ID is required.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Editor Model ID'), { target: { value: 'custom/m-new' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MODEL SPEC' }));
    expect(await screen.findByText('Create fail in tab')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MODEL SPEC' }));
    await waitFor(() => expect(api.upsertCustomModel).toHaveBeenCalledTimes(2));

    // Open Discovery browser via ModelCatalogSection DISCOVERY button, trigger onError once, then import
    vi.spyOn(api, 'modelDiscovery').mockRejectedValueOnce(new Error('Tab disc fail'));
    fireEvent.click(screen.getByRole('button', { name: 'DISCOVERY' }));
    expect(await screen.findByText('Tab disc fail')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Close discovery browser'));

    // Open Discovery browser from ProvidersManagerSection BROWSE -> import
    fireEvent.click(screen.getAllByRole('button', { name: 'BROWSE' })[0]);
    expect(await screen.findByLabelText('Discovery Browser')).toBeInTheDocument();
    const cb = await screen.findByLabelText('Select qwen/qwen-3-coder:free');
    fireEvent.click(cb);
    fireEvent.click(screen.getByRole('button', { name: /IMPORT SELECTED \(1\)/i }));
    await waitFor(() => expect(api.importModels).toHaveBeenCalledWith({ model_ids: ['qwen/qwen-3-coder:free'] }));

    // Direct model deletion succeeds + invokes onConfigReloaded?.() + configProviders {} fallback
    vi.spyOn(api, 'configProviders').mockResolvedValueOnce({} as never);
    fireEvent.click(screen.getByLabelText(`Delete model ${SAMPLE_MODELS[1].model_id}`));
    await waitFor(() => expect(onReload).toHaveBeenCalled());
  });

  it('covers all ProvidersManagerSection and Modal branches including errors and sparse inputs', async () => {
    const onChanged = vi.fn().mockResolvedValue(undefined);
    const onFeedback = vi.fn();
    const onOpenDiscovery = vi.fn();

    vi.spyOn(api, 'upsertProvider')
      .mockRejectedValueOnce(new Error('SSRF blocked'))
      .mockResolvedValueOnce({ status: 'success', provider_id: 'vllm_lan', reloaded: true } as never)
      .mockResolvedValueOnce({ status: 'success', provider_id: 'minimal_p', reloaded: true } as never);
    vi.spyOn(api, 'updateProvider').mockResolvedValue({ status: 'success', provider_id: 'opencode', reloaded: true } as never);
    vi.spyOn(api, 'discoverModels')
      .mockRejectedValueOnce(new Error('Sync failed'))
      .mockResolvedValueOnce({} as never);
    vi.spyOn(api, 'testProviderConnection')
      .mockResolvedValueOnce({ ok: false, probe_status: 'offline', error: '' } as never)
      .mockResolvedValueOnce({ ok: true, probe_status: 'ok' } as never)
      .mockRejectedValueOnce(new Error('Probe crash'));
    vi.spyOn(api, 'deleteProvider')
      .mockRejectedValueOnce(new Error('Provider in use'))
      .mockResolvedValueOnce({ status: 'success', provider_id: 'opencode' } as never);

    const onNavigateCredential = vi.fn();
    const { rerender: rrProv } = render(
      <ProvidersManagerSection
        canEdit={true}
        providers={[
          {
            ...SAMPLE_PROVIDERS[0],
            kind: undefined,
            protocol: undefined,
            auth_mode: undefined,
            enabled: undefined,
            model_count: undefined,
            discovered_count: undefined,
          } as unknown as ProviderSpecItem,
          { ...SAMPLE_PROVIDERS[1], discovery_status: 'error' },
        ]}
        onChanged={onChanged}
        onFeedback={onFeedback}
        onOpenDiscovery={onOpenDiscovery}
        onNavigateCredential={onNavigateCredential}
      />,
    );

    // Status filter pills & credential shortcut
    fireEvent.click(screen.getByRole('button', { name: /^Active \(/i }));
    expect(screen.queryByText('OpenRouter')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^Disabled \(/i }));
    fireEvent.click(screen.getByRole('button', { name: /^All \(/i }));
    fireEvent.click(screen.getByTitle('Configure OPENROUTER_API_KEY in Credential Vault'));
    expect(onNavigateCredential).toHaveBeenCalledWith('OPENROUTER_API_KEY');

    fireEvent.click(screen.getByRole('button', { name: 'DISCOVERY BROWSER' }));
    expect(onOpenDiscovery).toHaveBeenCalledWith();
    fireEvent.click(screen.getAllByRole('button', { name: 'BROWSE' })[0]);
    expect(onOpenDiscovery).toHaveBeenCalledWith('openrouter');

    // Sync All error + success (with undefined total_discovered fallback)
    fireEvent.click(screen.getByRole('button', { name: /SYNC ALL/i }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith({ type: 'err', msg: 'Sync failed' }));
    fireEvent.click(screen.getByRole('button', { name: /SYNC ALL/i }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.objectContaining({ type: 'ok' })));

    // Probe offline + probe ok + probe throw
    fireEvent.click(screen.getByLabelText('Sync provider openrouter'));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.objectContaining({ type: 'err' })));
    fireEvent.click(screen.getByLabelText('Sync provider openrouter'));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith(expect.objectContaining({ type: 'ok' })));
    fireEvent.click(screen.getByLabelText('Sync provider openrouter'));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith({ type: 'err', msg: 'Probe crash' }));

    // Delete error + Delete success
    fireEvent.click(screen.getByLabelText('Delete provider opencode'));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith({ type: 'err', msg: 'Provider in use' }));
    fireEvent.click(screen.getByLabelText('Delete provider opencode'));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());

    // Create provider: empty ID guard, error submit, success submit, minimal submit (empty optional fields)
    fireEvent.click(screen.getByRole('button', { name: /ADD PROVIDER/i }));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE PROVIDER' }));
    expect(onFeedback).toHaveBeenCalledWith({ type: 'err', msg: 'Provider ID is required.' });

    fireEvent.change(screen.getByLabelText('Provider ID'), { target: { value: 'vllm_lan' } });
    fireEvent.change(screen.getByLabelText('Provider display name'), { target: { value: 'vLLM LAN' } });
    fireEvent.change(screen.getByLabelText('Provider kind'), { target: { value: 'local' } });
    fireEvent.change(screen.getByLabelText('Provider protocol'), { target: { value: 'openai_chat' } });
    fireEvent.change(screen.getByLabelText('Provider auth mode'), { target: { value: 'none' } });
    fireEvent.change(screen.getByLabelText('Provider base URL'), { target: { value: 'http://192.168.1.10:8000/v1' } });
    fireEvent.change(screen.getByLabelText('Provider API key env'), { target: { value: 'VLLM_API_KEY' } });
    fireEvent.change(screen.getByLabelText('Provider discovery URL'), { target: { value: 'http://192.168.1.10:8000/v1/models' } });
    fireEvent.click(screen.getByLabelText('Allow Local / LAN Endpoint'));
    fireEvent.click(screen.getByLabelText('Enabled'));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE PROVIDER' }));
    await waitFor(() => expect(onFeedback).toHaveBeenCalledWith({ type: 'err', msg: 'SSRF blocked' }));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE PROVIDER' }));
    await waitFor(() => expect(api.upsertProvider).toHaveBeenCalledTimes(2));

    // Minimal provider create (empty display_name, empty URLs)
    fireEvent.click(screen.getByRole('button', { name: /ADD PROVIDER/i }));
    fireEvent.change(screen.getByLabelText('Provider ID'), { target: { value: 'minimal_p' } });
    fireEvent.click(screen.getByRole('button', { name: 'SAVE PROVIDER' }));
    await waitFor(() => expect(api.upsertProvider).toHaveBeenCalledTimes(3));

    // Edit existing sparse provider + cancel
    fireEvent.click(screen.getByLabelText('Edit provider openrouter'));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE PROVIDER' }));
    await waitFor(() => expect(api.updateProvider).toHaveBeenCalledWith('openrouter', expect.anything()));
    fireEvent.click(screen.getByLabelText('Edit provider opencode'));
    fireEvent.click(screen.getByRole('dialog', { name: 'Provider Editor' }));
    fireEvent.click(screen.getByLabelText('Edit provider opencode'));
    fireEvent.click(screen.getByLabelText('Close provider editor'));
    fireEvent.click(screen.getByLabelText('Edit provider opencode'));
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));

    // Unauthenticated owner renders no mutating controls
    rrProv(
      <ProvidersManagerSection canEdit={false} providers={[SAMPLE_PROVIDERS[0]]} onChanged={onChanged} onFeedback={onFeedback} onOpenDiscovery={onOpenDiscovery} />,
    );
    expect(screen.queryByRole('button', { name: /ADD PROVIDER/i })).not.toBeInTheDocument();
  });

  it('covers DiscoveryBrowserModal, ModelEditorModal, and ReplaceDeleteModal edge/error paths', async () => {
    const onError = vi.fn();
    const onImported = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const onDeleted = vi.fn().mockResolvedValue(undefined);

    vi.spyOn(api, 'modelDiscovery')
      .mockRejectedValueOnce(new Error('disc fail'))
      .mockResolvedValueOnce({} as never)
      .mockResolvedValue({
        providers: {
          gemini: {
            provider_id: 'gemini',
            status: 'ok',
            models: [
              { id: 'gemini-new', provider: 'gemini', wire_model: 'gemini-new', context_window: 100000, max_output_tokens: 4096, input_per_1m: 0, output_per_1m: 0, is_free: true, already_in_catalog: false },
              { id: 'gemini-old', provider: 'gemini', wire_model: 'gemini-old', context_window: 32768, max_output_tokens: 4096, input_per_1m: 1, output_per_1m: 2, is_free: false, already_in_catalog: true },
            ],
          },
          empty_p: { provider_id: 'empty_p', status: 'offline' },
        },
      } as never);
    vi.spyOn(api, 'discoverModels')
      .mockRejectedValueOnce(new Error('live sync fail'))
      .mockResolvedValue({} as never);
    vi.spyOn(api, 'importModels')
      .mockRejectedValueOnce(new Error('import fail'))
      .mockResolvedValueOnce({} as never);

    const discRender = render(
      <DiscoveryBrowserModal isOpen={true} canEdit={true} onClose={vi.fn()} onImported={onImported} onError={onError} />,
    );
    await waitFor(() => expect(onError).toHaveBeenCalledWith('disc fail'));
    discRender.rerender(<DiscoveryBrowserModal isOpen={false} canEdit={true} onClose={vi.fn()} onImported={onImported} onError={onError} />);
    discRender.rerender(<DiscoveryBrowserModal isOpen={true} canEdit={true} onClose={vi.fn()} onImported={onImported} onError={onError} />);
    await waitFor(() => expect(screen.getByText(/No discovered entries match/i)).toBeInTheDocument());
    discRender.rerender(<DiscoveryBrowserModal isOpen={false} canEdit={true} onClose={vi.fn()} onImported={onImported} onError={onError} />);
    discRender.rerender(<DiscoveryBrowserModal isOpen={true} canEdit={true} initialProvider="gemini" onClose={vi.fn()} onImported={onImported} onError={onError} />);

    expect(await screen.findByText('gemini-new')).toBeInTheDocument();
    // Sync live while providerFilter === 'gemini', then while 'all'
    fireEvent.click(screen.getByRole('button', { name: /SYNC LIVE/i }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith('live sync fail'));

    // Re-load populated entries after failed sync, select & fail import, switch to all + sync all, import with undefined count
    discRender.rerender(<DiscoveryBrowserModal isOpen={false} canEdit={true} onClose={vi.fn()} onImported={onImported} onError={onError} />);
    discRender.rerender(<DiscoveryBrowserModal isOpen={true} canEdit={true} initialProvider="gemini" onClose={vi.fn()} onImported={onImported} onError={onError} />);
    expect(await screen.findByText('gemini-new')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText(/Hide in-catalog/i));
    expect(screen.getByText('gemini-old')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Discovery provider filter'), { target: { value: 'all' } });
    fireEvent.change(screen.getByLabelText('Search discovered models'), { target: { value: 'zz-none' } });
    expect(screen.getByText(/No discovered entries match/i)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Search discovered models'), { target: { value: 'gemini-new' } });
    const gcb = screen.getByLabelText('Select gemini-new');
    fireEvent.click(gcb);
    fireEvent.click(gcb);
    fireEvent.click(gcb);
    fireEvent.click(screen.getByRole('button', { name: /IMPORT SELECTED/i }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith('import fail'));
    fireEvent.click(screen.getByRole('button', { name: /IMPORT SELECTED/i }));
    await waitFor(() => expect(onImported).toHaveBeenCalled());
    fireEvent.click(screen.getByRole('button', { name: /SYNC LIVE/i }));
    await waitFor(() => expect(api.discoverModels).toHaveBeenCalled());
    discRender.rerender(<DiscoveryBrowserModal isOpen={true} canEdit={false} onClose={vi.fn()} onImported={onImported} onError={onError} />);
    expect(screen.queryByRole('button', { name: /SYNC LIVE/i })).not.toBeInTheDocument();

    // ModelEditorModal create mode with providers=[] fallback + edit sparse model
    const edRender = render(
      <ModelEditorModal isOpen={true} providers={[]} initialModel={null} onClose={vi.fn()} onSaved={onSaved} onError={onError} />,
    );
    expect(screen.getByLabelText('Editor Provider')).toBeInTheDocument();
    vi.spyOn(api, 'updateCustomModel').mockRejectedValueOnce(new Error('save err'));
    edRender.rerender(
      <ModelEditorModal
        isOpen={true}
        providers={[]}
        initialModel={{ model_id: 'sparse/m', provider: '', supports_tool_calling: undefined } as unknown as ModelCatalogEntryItem}
        onClose={vi.fn()}
        onSaved={onSaved}
        onError={onError}
      />,
    );
    fireEvent.change(screen.getByLabelText('Editor Provider'), { target: { value: 'openrouter' } });
    fireEvent.change(screen.getByLabelText('Editor Wire Model'), { target: { value: 'w' } });
    fireEvent.change(screen.getByLabelText('Editor Display Name'), { target: { value: 'dn' } });
    fireEvent.change(screen.getByLabelText('Editor Cost Tier'), { target: { value: 'cheap' } });
    fireEvent.change(screen.getByLabelText('Editor Context Window'), { target: { value: '64000' } });
    fireEvent.change(screen.getByLabelText('Editor Max Output'), { target: { value: '4096' } });
    fireEvent.change(screen.getByLabelText('Editor Input $/1M'), { target: { value: '0.5' } });
    fireEvent.change(screen.getByLabelText('Editor Output $/1M'), { target: { value: '1.5' } });
    fireEvent.change(screen.getByLabelText('Editor Base URL'), { target: { value: 'https://x.ai/v1' } });
    fireEvent.change(screen.getByLabelText('Editor API Key Env'), { target: { value: 'X_API_KEY' } });
    fireEvent.change(screen.getByLabelText('Editor Thinking'), { target: { value: 'high' } });
    fireEvent.click(screen.getByLabelText('Tools'));
    fireEvent.click(screen.getByLabelText('Caching'));
    fireEvent.click(screen.getByLabelText('Vision'));
    fireEvent.click(screen.getByLabelText('Free'));
    fireEvent.click(screen.getByLabelText('Deprecated'));
    fireEvent.click(screen.getByRole('button', { name: 'SAVE MODEL SPEC' }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith('save err'));

    // ReplaceDeleteModal with undefined in_use_by + empty candidates + rejection branch + selection change
    vi.spyOn(api, 'deleteCustomModel').mockRejectedValueOnce(new Error('replace reject'));
    const { rerender: rrRepl } = render(
      <ReplaceDeleteModal targetModel={{ ...SAMPLE_MODELS[0], in_use_by: undefined }} catalogModels={SAMPLE_MODELS} onClose={vi.fn()} onDeleted={onDeleted} onError={onError} />,
    );
    fireEvent.change(screen.getByLabelText('Replacement model selector'), { target: { value: 'openai/gpt-legacy' } });
    fireEvent.click(screen.getByRole('button', { name: 'REPLACE & DELETE' }));
    await waitFor(() => expect(onError).toHaveBeenCalledWith('replace reject'));
    rrRepl(<ReplaceDeleteModal targetModel={SAMPLE_MODELS[0]} catalogModels={[SAMPLE_MODELS[0]]} onClose={vi.fn()} onDeleted={onDeleted} onError={onError} />);
    expect(screen.getByRole('button', { name: 'REPLACE & DELETE' })).toBeDisabled();
  });

  it('covers SubAgentsWorkspace catalog event, BenchmarkTaskWizard dynamic providers, and ObservabilityPanel providers', async () => {
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({ groups: [] } as never);
    vi.spyOn(api, 'configModels').mockResolvedValue({ providers: [], models: [] } as never);
    render(<SubAgentsWorkspace />);
    await waitFor(() => expect(api.configModels).toHaveBeenCalledTimes(1));
    await act(async () => {
      window.dispatchEvent(new CustomEvent('monika:catalog-updated'));
    });
    await waitFor(() => expect(api.configModels).toHaveBeenCalledTimes(2));

    render(
      <BenchmarkTaskWizard
        tasks={[{ id: 'chat_fast', category: 'chat', mode: 'agent' }]}
        categories={['chat']}
        candidateList={['opencode/big-pickle', 'meta-llama/llama-4']}
        selectedCategory="chat"
        setSelectedCategory={vi.fn()}
        selectedTask="chat_fast"
        setSelectedTask={vi.fn()}
        selectedModels={[]}
        onResetModels={vi.fn()}
        onToggleModel={vi.fn()}
        customModelInput=""
        setCustomModelInput={vi.fn()}
        onAddCustomModel={vi.fn()}
        expandedFamilies={{}}
        setExpandedFamilies={vi.fn()}
        selectedProvider="direct"
        setSelectedProvider={vi.fn()}
        useFixtures={true}
        setUseFixtures={vi.fn()}
        concurrency={4}
        setConcurrency={vi.fn()}
        isExecuting={false}
        onStartBenchmark={vi.fn()}
        availableProviders={[
          ...SAMPLE_PROVIDERS,
          { id: 'vllm_local', display_name: 'vLLM Local', kind: 'local', protocol: 'openai_chat', enabled: true },
        ]}
      />,
    );
    expect(screen.getByText(/OPENCODE HARNESS/i)).toBeInTheDocument();
    expect(screen.getByText(/ROUTER \(META-LLAMA\)/i)).toBeInTheDocument();
    expect(screen.getByText(/vLLM Local/i)).toBeInTheDocument();

    vi.spyOn(api, 'playbookTree').mockResolvedValue({ name: 'root', type: 'root', children: [] } as never);
    vi.spyOn(api, 'promptCacheMetrics').mockResolvedValue({ cycles: [] } as never);
    vi.spyOn(api, 'toolLatencies').mockResolvedValue({ tools: [] } as never);
    vi.spyOn(api, 'graphState').mockResolvedValue({ nodes: [], edges: [] } as never);
    vi.spyOn(api, 'configProviders').mockResolvedValue({ status: 'success', count: 1, providers: [{ id: 'custom_trace_prov', display_name: 'Custom Trace Prov' }] } as never);
    render(<ObservabilityPanel />);
    await waitFor(() => expect(api.configProviders).toHaveBeenCalled());
  });
});
