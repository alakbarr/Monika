import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { SubAgentsWorkspace } from '../SubAgentsWorkspace';
import { SessionBrowserPanel } from '../SessionBrowserPanel';
import { MemoryBrowserPanel } from '../MemoryBrowserPanel';
import { SkillManagerPanel } from '../SkillManagerPanel';
import { api } from '../../../lib/api';
import { useDashboardStore } from '../../../store/dashboardStore';
import { RESUME_CHAT_SESSION_EVENT, requestResumeChatSession } from '../../../hooks/useAgentChatWs';
import { asArray, asString, formatErrorMessage } from '../../../lib/safeCollection';
import {
  computeDomainLeadCount,
  extractLiveRoomMessages,
  filterRoomMessages,
  mergeMessagesById,
} from '../agentRoomMerge';

const mockHierarchy = {
  status: 'success',
  critical_execution_locked: false,
  critical_reason: null,
  groups: [
    {
      group_id: 'orchestration',
      label: 'Orchestration',
      description: 'Monika + 7 Leads only',
      is_orchestration: true,
      lead: { role: 'monika', effective_config_role: 'chat_medium', primary_model: 'glm-5.3-flash', provider: 'zhipu', is_fast_reflex: false, chat_allowed: true },
      subagents: [
        { role: 'stage1_fundamental', effective_config_role: 'stage1_fundamental', primary_model: 'gemini-3.5-flash-lite', provider: 'gemini', is_fast_reflex: false, chat_allowed: true },
      ],
      interrupted: false,
      interrupt_info: null,
      running: false,
      report_count: 1,
      latest_report_at: '2026-12-04T00:00:00Z',
      latest_report_title: 'Brief #1',
    },
    {
      group_id: 'portfolio_manager',
      label: 'Portfolio Manager Agent',
      description: 'Portfolio synthesis and position guard',
      is_orchestration: false,
      lead: { role: 'portfolio_synthesis', effective_config_role: 'portfolio_synthesis', primary_model: 'unlisted-model', provider: 'openai', is_fast_reflex: false, chat_allowed: true },
      subagents: [
        { role: 'decision_position_guard', effective_config_role: 'decision_position_guard', primary_model: null, provider: 'gemini', is_fast_reflex: true, chat_allowed: false },
      ],
      interrupted: true,
      interrupt_info: { reason: 'Paused' },
      running: false,
      report_count: 0,
      latest_report_at: null,
      latest_report_title: null,
    },
  ],
};

const mockCatalogModels = {
  status: 'success',
  count: 2,
  providers: ['gemini', 'zhipu'],
  models: [
    { model_id: 'glm-5.3-flash', provider: 'zhipu', custom: false, in_use_by: ['chat_medium'] },
    { model_id: 'gemini-3.5-flash-lite', provider: 'gemini', custom: false, in_use_by: ['stage1_fundamental'] },
  ],
};

describe('Fase 2C Workspace 1 Panels & API Contracts', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDashboardStore.setState({ isAuthenticated: true, activeTab: 'sessions' });
  });

  it('exercises all new Fase 2 API client wrappers and safeCollection helpers cleanly', async () => {
    expect(asArray(undefined)).toEqual([]);
    expect(asArray(['a'])).toEqual(['a']);
    expect(asString(undefined, 'fb')).toBe('fb');
    expect(asString(null)).toBe('');
    expect(asString('ok')).toBe('ok');
    expect(formatErrorMessage(new Error('boom'))).toBe('boom');
    expect(formatErrorMessage('plain')).toBe('plain');
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: 'ok' }),
      text: async () => '{"status":"ok"}',
    });
    vi.stubGlobal('fetch', fetchMock);

    await api.sessions('dashboard', 20, 'gold');
    await api.renameSession('dash:admin:1', 'New Title');
    await api.deleteSession('dash:admin:1');
    await api.configModels();
    await api.upsertCustomModel({ model_id: 'custom/m1', provider: 'openai' });
    await api.deleteCustomModel('custom/m1');
    await api.patchTaskRole('chat_fast', { primary: 'custom/m1' });
    await api.agentsHierarchy();
    await api.agentGroupMessages('macro', 25);
    await api.agentGroupReports('macro', 10);
    await api.sendAgentGroupChat('macro', { content: 'hi', target_role: 'stage1_fundamental' });
    await api.interruptAgentGroup('macro', 'pause');
    await api.interruptAgentGroup('macro');
    await api.memoryCoreLayers(10);
    await api.agentMemories('monika', true);
    await api.upsertAgentMemory('monika', { key: 'k', value: 'v' });
    await api.updateAgentMemory('monika', 1, { value: 'v2' });
    await api.deleteAgentMemory('monika', 1);
    await api.skillDetail('my-skill');
    await api.createSkill({ slug: 'my-skill', content: '# Test' });
    await api.updateSkill('my-skill', { content: '# Test 2' });
    await api.deleteSkill('my-skill');
    await api.updateSkillConsumers('my-skill', ['monika']);

    expect(fetchMock).toHaveBeenCalledTimes(23);
    vi.unstubAllGlobals();
  });

  it('SubAgentsWorkspace supports hierarchy navigation, inline model sync, FAST-REFLEX guard, reports, chat & cooperative interrupt', async () => {
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue(mockHierarchy as never);
    vi.spyOn(api, 'configModels').mockResolvedValue(mockCatalogModels as never);
    vi.spyOn(api, 'agentGroupMessages').mockResolvedValue({
      group_id: 'orchestration',
      count: 2,
      messages: [
        { id: 1, group_id: 'orchestration', sender_role: 'user', sender_type: 'user', target_role: 'monika', message_type: 'chat', content: 'Status?', created_at: '2026-12-04T00:00:00Z' },
        { id: 2, group_id: 'orchestration', sender_role: 'stage1_fundamental', sender_type: 'lead', message_type: 'report', content: 'Macro done', created_at: '2026-12-04T00:01:00Z' },
      ],
    } as never);
    vi.spyOn(api, 'agentGroupReports').mockResolvedValue({
      group_id: 'orchestration',
      count: 1,
      reports: [
        { id: 10, group_id: 'macro', agent_role: 'stage1_fundamental', title: 'Macro Ready', summary: 'USD soft', status: 'completed', symbol: 'EURUSD', created_at: '2026-12-04T00:01:00Z' },
        { id: 11, group_id: 'macro', agent_role: 'stage1_fundamental', title: 'Global Overview', summary: 'VIX calm', status: 'completed', symbol: null, created_at: '2026-12-04T00:02:00Z' },
      ],
    } as never);
    const patchSpy = vi.spyOn(api, 'patchTaskRole').mockResolvedValue({
      status: 'success',
      role: 'chat_medium',
      config: {},
      tier_models: { medium: 'gemini-3.5-flash-lite' },
      reloaded: true,
      message: 'ok',
    } as never);
    const chatSpy = vi.spyOn(api, 'sendAgentGroupChat').mockResolvedValue({
      status: 'success',
      group_id: 'orchestration',
      target_role: 'monika',
      user_message: { id: 3, group_id: 'orchestration', sender_role: 'user', sender_type: 'user', message_type: 'chat', content: 'Coordinate macro', created_at: '2026-12-04T00:02:00Z' },
      agent_message: { id: 4, group_id: 'orchestration', sender_role: 'monika', sender_type: 'orchestrator', message_type: 'chat', content: 'Coordinating with Lead.', created_at: '2026-12-04T00:02:01Z' },
    } as never);
    const intSpy = vi.spyOn(api, 'interruptAgentGroup').mockResolvedValue({
      status: 'interrupted',
      group_id: 'orchestration',
      reason: 'Hold',
      requested_by: 'admin',
      requested_at: '2026-12-04T00:03:00Z',
      message: { id: 5, group_id: 'orchestration', sender_role: 'admin', sender_type: 'user', message_type: 'interrupt', content: '[COOPERATIVE INTERRUPT] Hold', created_at: '2026-12-04T00:03:00Z' },
    } as never);

    render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByText('Monika + 1 Leads')).toBeInTheDocument());

    // Open collapsible Models drawer -> inline model selector live sync
    fireEvent.click(screen.getByRole('button', { name: /Models \(2\)/i }));
    const modelSel = screen.getByLabelText('Model for monika');
    fireEvent.change(modelSel, { target: { value: 'gemini-3.5-flash-lite' } });
    await waitFor(() => expect(patchSpy).toHaveBeenCalledWith('chat_medium', expect.objectContaining({ primary: 'gemini-3.5-flash-lite' })));

    // Switch to Reports view and back
    fireEvent.click(screen.getByRole('button', { name: /Reports \(2\)/i }));
    expect(screen.getByText('Macro Ready')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Feed \(/i }));

    // Send chat message via minimalist icon-only composer
    fireEvent.change(screen.getByPlaceholderText(/Message monika in Orchestration/), { target: { value: 'Coordinate macro' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }));
    await waitFor(() => expect(chatSpy).toHaveBeenCalled());
    expect(screen.getByText('Coordinating with Lead.')).toBeInTheDocument();

    // Open collapsible Cooperative interrupt bar & confirm
    fireEvent.click(screen.getByRole('button', { name: 'Cooperative interrupt' }));
    fireEvent.change(screen.getByPlaceholderText(/Optional interrupt reason/), { target: { value: 'Hold' } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Interrupt' }));
    await waitFor(() => expect(intSpy).toHaveBeenCalledWith('orchestration', 'Hold'));

    // Switch to Portfolio Manager group & select FAST-REFLEX role -> chat input disabled
    fireEvent.click(screen.getByText('Portfolio Manager Agent'));
    await waitFor(() => expect(screen.getByText('FAST-REFLEX')).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Target agent'), { target: { value: 'decision_position_guard' } });
    expect(screen.getByPlaceholderText(/FAST-REFLEX classifier does not accept free-form chat/)).toBeDisabled();

    // Verify pure helper edges (dedup merge, >200 cap, filters, fallback lead count, live extraction)
    const many = Array.from({ length: 205 }, (_, idx) => ({
      id: idx + 1,
      group_id: 'macro',
      sender_role: 'macro',
      sender_type: 'lead',
      message_type: 'chat',
      content: `m${idx}`,
    }));
    const capped = mergeMessagesById(many as never, [
      { id: 205, group_id: 'macro', sender_role: 'macro', sender_type: 'lead', message_type: 'report', content: 'updated' } as never,
    ], 200);
    expect(capped).toHaveLength(200);
    expect(capped[capped.length - 1].content).toBe('updated');
    expect(computeDomainLeadCount([], 8)).toBe(8);
    expect(extractLiveRoomMessages({})).toEqual([]);
    const mixed = [
      { id: 1, message_type: 'report', content: 'r' },
      { id: 2, message_type: 'obstacle', content: 'o' },
      { id: 3, message_type: 'feedback', content: 'f' },
    ] as never;
    expect(filterRoomMessages(mixed, 'all')).toHaveLength(3);
    expect(filterRoomMessages(mixed, 'reports')).toHaveLength(1);
    expect(filterRoomMessages(mixed, 'obstacles')).toHaveLength(1);
    expect(filterRoomMessages(mixed, 'feedback')).toHaveLength(1);
  });

  it('SubAgentsWorkspace handles live WebSocket room events, unread badges, RUNNING status, Resume Group, Digest, and feed filters', async () => {
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({
      ...mockHierarchy,
      groups: [
        { ...mockHierarchy.groups[0], active_directives_count: 2, open_incidents_count: 1 },
        { ...mockHierarchy.groups[1], running: true, interrupted: true, report_count: undefined },
      ],
    } as never);
    vi.spyOn(api, 'configModels').mockResolvedValue(mockCatalogModels as never);
    vi.spyOn(api, 'orchestrationStatus')
      .mockResolvedValueOnce({
        status: 'success',
        daemon: { is_leader: true },
        briefing: { active_directives_count: 2, open_incidents_count: 1, pending_proposals_count: 3 },
      } as never)
      .mockResolvedValue({
        status: 'success',
        daemon: { is_leader: false },
        briefing: {},
      } as never);
    vi.spyOn(api, 'agentGroupMessages').mockResolvedValue({
      group_id: 'orchestration',
      count: 2,
      messages: [
        { id: 1, group_id: 'orchestration', sender_role: 'stage1_fundamental', sender_type: 'lead', message_type: 'report', content: 'Macro report', created_at: '2026-12-04T00:00:00Z' },
        { id: 2, group_id: 'orchestration', sender_role: 'decision_news_realtime', sender_type: 'subagent', message_type: 'obstacle', content: 'News failed', created_at: '2026-12-04T00:01:00Z' },
      ],
    } as never);
    vi.spyOn(api, 'agentGroupReports').mockResolvedValue({ group_id: 'orchestration', count: 0, reports: [] } as never);
    const resumeSpy = vi.spyOn(api, 'clearAgentGroupInterrupt')
      .mockResolvedValueOnce({
        status: 'resumed',
        group_id: 'portfolio_manager',
        was_interrupted: true,
        cleared_by: 'owner',
        message: { id: 9, group_id: 'portfolio_manager', sender_role: 'owner', sender_type: 'user', message_type: 'resume', content: '[GROUP RESUMED]', created_at: '2026-12-04T00:05:00Z' },
      } as never)
      .mockRejectedValueOnce(new Error('resume failed'));
    const digestSpy = vi.spyOn(api, 'triggerExecutiveDigest')
      .mockResolvedValueOnce({ status: 'success', sent: true, delivered: true, queued_flushed: 2, slot_key: '2026-12-04:07', briefing: {} } as never)
      .mockRejectedValueOnce(new Error('digest failed'));

    render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByText('Pulse: LEADER ACTIVE')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText('Macro report')).toBeInTheDocument());
    expect(screen.getByText('RUNNING')).toBeInTheDocument();

    // Feed filter chips
    fireEvent.click(screen.getByRole('button', { name: 'obstacles' }));
    expect(screen.queryByText('Macro report')).not.toBeInTheDocument();
    expect(screen.getByText('News failed')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'all' }));

    // Trigger Executive Digest (success & error branch)
    fireEvent.click(screen.getByRole('button', { name: 'Trigger Digest' }));
    await waitFor(() => expect(digestSpy).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Trigger Digest' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('digest failed'));

    // Malformed event, running_state, chat_turn in active room, report in background room -> unread badge
    window.dispatchEvent(new CustomEvent('monika:agent-room-event', { detail: null }));
    window.dispatchEvent(new CustomEvent('monika:agent-room-event', { detail: { type: 'agent_room_event', payload: { event: 'empty' } } }));
    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: {
        type: 'agent_room_event',
        payload: {
          event: 'chat_turn',
          group_id: 'orchestration',
          user_message: { id: 3, group_id: 'orchestration', sender_role: 'user', sender_type: 'user', message_type: 'chat', content: 'Live ping' },
          agent_message: { id: 4, group_id: 'orchestration', sender_role: 'monika', sender_type: 'orchestrator', message_type: 'feedback', content: 'Coaching note' },
        },
      },
    }));
    await waitFor(() => expect(screen.getByText('Coaching note')).toBeInTheDocument());

    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: {
        type: 'agent_room_event',
        payload: {
          event: 'report_created',
          group_id: 'portfolio_manager',
          message: { id: 5, group_id: 'portfolio_manager', sender_role: 'portfolio_synthesis', sender_type: 'lead', message_type: 'report', content: 'Risk clear' },
        },
      },
    }));
    await waitFor(() => expect(screen.getByLabelText('Unread in portfolio_manager')).toHaveTextContent('+1'));

    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: {
        type: 'agent_room_event',
        payload: {
          event: 'report_created',
          group_id: 'orchestration',
          message: { id: 6, group_id: 'orchestration', sender_role: 'monika', sender_type: 'orchestrator', message_type: 'report', content: 'Exec brief' },
        },
      },
    }));
    await waitFor(() => expect(screen.getByText('Exec brief')).toBeInTheDocument());

    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: { type: 'agent_room_event', payload: { event: 'running_state', group_id: 'orchestration', running: true } },
    }));
    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: { type: 'orchestration_update', payload: { group_id: 'orchestration' } },
    }));

    // Switch to interrupted room, Resume Group (success & failure)
    fireEvent.click(screen.getByText('Portfolio Manager Agent'));
    await waitFor(() => expect(screen.getByRole('button', { name: /Resume Group/i })).toBeInTheDocument());
    window.dispatchEvent(new CustomEvent('monika:agent-room-event', {
      detail: { type: 'agent_interrupt', payload: { group_id: 'portfolio_manager', interrupted: false } },
    }));
    fireEvent.click(screen.getByRole('button', { name: /Resume Group/i }));
    await waitFor(() => expect(resumeSpy).toHaveBeenCalledWith('portfolio_manager'));

    // Also trigger error path on Resume Group
    fireEvent.click(screen.getByRole('button', { name: /Resume Group/i }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('resume failed'));
  });

  it('SubAgentsWorkspace handles API errors and critical execution lock cleanly', async () => {
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValueOnce({ ...mockHierarchy, critical_execution_locked: true, critical_reason: 'execution_node' } as never);
    vi.spyOn(api, 'configModels').mockResolvedValueOnce(mockCatalogModels as never);
    vi.spyOn(api, 'agentGroupMessages').mockRejectedValueOnce(new Error('room offline'));
    vi.spyOn(api, 'agentGroupReports').mockResolvedValueOnce({ group_id: 'orchestration', count: 0, reports: [] } as never);

    render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByText(/Execution Locked/i)).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Cooperative interrupt' })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('room offline'));
  });

  it('SessionBrowserPanel supports rename, delete, search by title, icon-only Resume (hidden on Telegram, visible on Dashboard/CLI), and RBAC guard', async () => {
    const sessionsData = [
      { session_id: 'dash:operator:s1', source: 'dashboard', channel: 'web', title: 'Gold Plan', message_count: 2, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'XAUUSD', last_role: 'user' },
      { session_id: 'tg_42', source: 'telegram', channel: 'telegram', title: 'TG Thread', message_count: 1, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'Ping', last_role: 'user' },
      { session_id: 'cli_user', source: 'cli', channel: 'cli', title: 'CLI Thread', message_count: 1, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'Status', last_role: 'user' },
    ];
    vi.spyOn(api, 'sessions').mockResolvedValue(sessionsData as never);
    vi.spyOn(api, 'sessionMessages').mockResolvedValue([{ id: 1, session_id: 'dash:operator:s1', role: 'user', message: 'XAUUSD', timestamp: '2026-12-04T00:00:00Z' }] as never);
    const renameSpy = vi.spyOn(api, 'renameSession').mockResolvedValue({ status: 'success', session_id: 'dash:operator:s1', title: 'Gold Plan v2', deleted_messages: 0, message: 'ok' } as never);
    const delSpy = vi.spyOn(api, 'deleteSession').mockResolvedValue({ status: 'success', session_id: 'dash:operator:s1', deleted_messages: 2, message: 'ok' } as never);

    useDashboardStore.setState({ isAuthenticated: true, activeTab: 'sessions' });
    const resumeEvents: string[] = [];
    const listener = (ev: Event) => resumeEvents.push((ev as CustomEvent<{ sessionId: string }>).detail.sessionId);
    window.addEventListener(RESUME_CHAT_SESSION_EVENT, listener);

    render(<SessionBrowserPanel />);
    await waitFor(() => expect(screen.getAllByText('Gold Plan').length).toBeGreaterThanOrEqual(1));

    // Rename flow
    fireEvent.click(screen.getByLabelText('Rename session'));
    fireEvent.change(screen.getByLabelText('Session title'), { target: { value: 'Gold Plan v2' } });
    fireEvent.click(screen.getByLabelText('Save session title'));
    await waitFor(() => expect(renameSpy).toHaveBeenCalledWith('dash:operator:s1', 'Gold Plan v2'));

    // Resume own dashboard session (icon-only with tooltip 'Resume')
    const resumeBtn = screen.getByRole('button', { name: 'Resume' });
    expect(resumeBtn).toHaveAttribute('data-tooltip', 'Resume');
    fireEvent.click(resumeBtn);
    expect(resumeEvents).toContain('dash:operator:s1');
    expect(useDashboardStore.getState().activeTab).toBe('chat');

    // Telegram session hides Resume button completely
    fireEvent.click(screen.getByText('TG Thread'));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument());

    // CLI session shows Resume button enabled for authenticated owner
    fireEvent.click(screen.getByText('CLI Thread'));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Resume' })).toBeEnabled());

    // Switch back to own dashboard session and delete via Trash icon button
    fireEvent.click(screen.getByText('Gold Plan'));
    fireEvent.click(screen.getByLabelText('Delete session'));
    await waitFor(() => expect(delSpy).toHaveBeenCalledWith('dash:operator:s1'));

    requestResumeChatSession('dash:operator:s1');
    window.removeEventListener(RESUME_CHAT_SESSION_EVENT, listener);
  });

  it('MemoryBrowserPanel renders Per-Agent Isolated Memories CRUD and Core Layers (Soul read-only, Macro Reality, Chronicle)', async () => {
    vi.spyOn(api, 'memoryReflections').mockResolvedValue([] as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue(mockHierarchy as never);
    vi.spyOn(api, 'agentMemories').mockResolvedValue({
      agent_id: 'monika',
      count: 1,
      memories: [{ id: 7, agent_id: 'monika', category: 'pref', key: 'style', value: 'concise', source: 'user', confidence: 1, is_active: true, updated_at: '2026-12-04T00:00:00Z' }],
    } as never);
    const upsertSpy = vi.spyOn(api, 'upsertAgentMemory').mockResolvedValue({ status: 'success', agent_id: 'monika', memory_id: 8, message: 'ok' } as never);
    const updSpy = vi.spyOn(api, 'updateAgentMemory').mockResolvedValue({ status: 'success', agent_id: 'monika', memory_id: 7, message: 'ok' } as never);
    const delSpy = vi.spyOn(api, 'deleteAgentMemory').mockResolvedValue({ status: 'success', agent_id: 'monika', memory_id: 7, message: 'ok' } as never);
    vi.spyOn(api, 'memoryCoreLayers').mockResolvedValue({
      trading_soul: { filename: 'TRADING_SOUL.md', read_only: true, exists: true, content: 'Never bypass RiskGate.' },
      macro_reality: { filename: 'MACRO_REALITY.md', read_only: false, exists: true, content: 'Fed on hold.' },
      market_chronicle: [
        { id: 1, category: 'policy', title: 'FOMC Hold', summary: 'Rates unchanged', currencies_affected: 'USD', severity: 'critical', is_ongoing: true, created_at: '2026-12-04T00:00:00Z' },
        { id: 2, category: 'macro', title: 'Same Title', summary: 'Same Title', currencies_affected: 'EUR', severity: 'high', is_ongoing: false, created_at: '2026-12-04T00:00:00Z' },
      ],
    } as never);

    render(<MemoryBrowserPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Agents' }));
    await waitFor(() => expect(screen.getByText('concise')).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Memory key'), { target: { value: 'pair_focus' } });
    fireEvent.change(screen.getByLabelText('Memory value'), { target: { value: 'XAUUSD London session' } });
    fireEvent.click(screen.getByRole('button', { name: /Add Note/i }));
    await waitFor(() => expect(upsertSpy).toHaveBeenCalled());

    fireEvent.click(screen.getByLabelText('Edit memory style'));
    fireEvent.change(screen.getByLabelText('Edit value for style'), { target: { value: 'ultra concise' } });
    fireEvent.click(screen.getByLabelText('Save memory style'));
    await waitFor(() => expect(updSpy).toHaveBeenCalledWith('monika', 7, { value: 'ultra concise' }));

    fireEvent.click(screen.getByLabelText('Delete memory style'));
    await waitFor(() => expect(delSpy).toHaveBeenCalledWith('monika', 7));

    fireEvent.click(screen.getByRole('button', { name: 'Core' }));
    await waitFor(() => expect(screen.getByText('Never bypass RiskGate.')).toBeInTheDocument());
    expect(screen.getByText('Read-only')).toBeInTheDocument();
    expect(screen.getByText('FOMC Hold')).toBeInTheDocument();
    expect(screen.getByText('Rates unchanged')).toBeInTheDocument();
  });

  it('SkillManagerPanel Skill Studio supports protected clone, create, edit, consumer matrix, and delete', async () => {
    vi.spyOn(api, 'skillsCrystallized').mockResolvedValue({ skills: [], total: 0 } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue(mockHierarchy as never);
    vi.spyOn(api, 'skillsList').mockResolvedValue({
      skills: [
        { name: 'smc_ict_playbook', description: 'Core SMC', category: 'trading', is_protected: true, is_runtime: false, consumers: ['stage2_per_asset_primary'] },
        { name: 'my_custom_rule', description: 'Runtime rule', category: 'general', is_protected: false, is_runtime: true, consumers: ['monika'] },
      ],
      total: 2,
    } as never);
    vi.spyOn(api, 'skillDetail').mockImplementation(async (slug) =>
      slug === 'smc_ict_playbook'
        ? ({ slug, name: slug, description: 'Core SMC', category: 'trading', tags: [], content: '# Core SMC', is_protected: true, is_runtime: false, consumers: ['stage2_per_asset_primary'] } as never)
        : ({ slug, name: slug, description: 'Runtime rule', category: 'general', tags: [], content: '# Custom Rule', is_protected: false, is_runtime: true, consumers: ['monika'] } as never)
    );
    const createSpy = vi.spyOn(api, 'createSkill').mockResolvedValue({ slug: 'smc_ict_playbook_custom', name: 'smc_ict_playbook_custom', description: '', category: 'general', tags: [], content: '# Core SMC', is_protected: false, is_runtime: true, consumers: [] } as never);
    const updateSpy = vi.spyOn(api, 'updateSkill').mockResolvedValue({ slug: 'my_custom_rule', name: 'my_custom_rule', description: '', category: 'general', tags: [], content: '# Updated', is_protected: false, is_runtime: true, consumers: ['monika'] } as never);
    const consSpy = vi.spyOn(api, 'updateSkillConsumers').mockResolvedValue({ status: 'ok', slug: 'my_custom_rule', consumers: ['monika', 'portfolio_synthesis'], count: 2 } as never);
    const delSpy = vi.spyOn(api, 'deleteSkill').mockResolvedValue({ status: 'ok', skill_name: 'my_custom_rule', success: true } as never);

    render(<SkillManagerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Skill Studio' }));
    await waitFor(() => expect(screen.getByRole('button', { name: /Clone to Custom/i })).toBeInTheDocument());

    // Clone protected skill -> Save
    fireEvent.click(screen.getByRole('button', { name: /Clone to Custom/i }));
    fireEvent.click(screen.getByRole('button', { name: /Save Skill/i }));
    await waitFor(() => expect(createSpy).toHaveBeenCalled());

    // Select runtime skill -> Edit -> Save consumers -> Delete
    fireEvent.click(screen.getByText('my_custom_rule'));
    await waitFor(() => expect(screen.getByLabelText('Skill markdown content')).toHaveValue('# Custom Rule'));
    fireEvent.change(screen.getByLabelText('Skill markdown content'), { target: { value: '# Updated' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Skill/i }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalled());

    fireEvent.click(screen.getByLabelText('portfolio_synthesis'));
    fireEvent.click(screen.getByRole('button', { name: /Save Consumers/i }));
    await waitFor(() => expect(consSpy).toHaveBeenCalled());

    fireEvent.click(screen.getByLabelText('Delete skill'));
    await waitFor(() => expect(delSpy).toHaveBeenCalledWith('my_custom_rule'));

    // Switch back to Lifecycle tab
    fireEvent.click(screen.getByRole('button', { name: 'Lifecycle' }));
    expect(screen.getByText('Total Playbooks')).toBeInTheDocument();
  });

  it('covers error, empty, cancel, filter, reload, and non-admin branches across Fase 2C components', async () => {
    // 1. SubAgentsWorkspace: hierarchy error, model patch error, chat error, interrupt error, refresh button, viewer role
    vi.spyOn(api, 'agentsHierarchy').mockRejectedValueOnce('hier string err');
    vi.spyOn(api, 'configModels').mockResolvedValueOnce(mockCatalogModels as never);
    const { unmount: u1 } = render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('hier string err'));
    expect(screen.getByText(/Loading hierarchical agent rooms/)).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Refresh rooms'));
    u1();

    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue({ ...mockHierarchy, critical_execution_locked: false } as never);
    vi.spyOn(api, 'configModels').mockResolvedValue(mockCatalogModels as never);
    vi.spyOn(api, 'agentGroupMessages').mockResolvedValue({ group_id: 'orchestration', count: 0, messages: [] } as never);
    vi.spyOn(api, 'agentGroupReports').mockResolvedValue({ group_id: 'orchestration', count: 0, reports: [] } as never);
    vi.spyOn(api, 'patchTaskRole').mockRejectedValueOnce(new Error('headroom fail'));
    vi.spyOn(api, 'sendAgentGroupChat').mockRejectedValueOnce('chat str err');
    vi.spyOn(api, 'interruptAgentGroup').mockRejectedValueOnce(new Error('int fail'));
    const { unmount: u2 } = render(<SubAgentsWorkspace />);
    await waitFor(() => expect(screen.getByText(/No messages or reports recorded/)).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Reports \(0\)/i }));
    expect(screen.getByText(/No scheduled completion reports/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Feed \(0\)/i }));
    fireEvent.click(screen.getByRole('button', { name: /Models \(2\)/i }));
    fireEvent.change(screen.getByLabelText('Model for monika'), { target: { value: 'gemini-3.5-flash-lite' } });
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('headroom fail'));
    fireEvent.change(screen.getByPlaceholderText(/Message monika in Orchestration/), { target: { value: 'test' } });
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('chat str err'));
    fireEvent.click(screen.getByRole('button', { name: 'Cooperative interrupt' }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Interrupt' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('int fail'));
    u2();

    // 2. SessionBrowserPanel: unauthenticated state, rename cancel, rename error, delete error, cli filter, search by title
    useDashboardStore.setState({ isAuthenticated: false, activeTab: 'sessions' });
    vi.spyOn(api, 'sessions').mockResolvedValue([
      { session_id: 'dash:viewer:x1', source: 'dashboard', title: null, message_count: 1, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'hi', last_role: 'user' },
    ] as never);
    vi.spyOn(api, 'sessionMessages').mockResolvedValue([] as never);
    const { unmount: u3v } = render(<SessionBrowserPanel />);
    await waitFor(() => expect(screen.getByText('Owner auth required')).toBeInTheDocument());
    u3v();

    useDashboardStore.setState({ isAuthenticated: true, activeTab: 'sessions' });
    vi.spyOn(api, 'sessions').mockResolvedValue([
      { session_id: 'dash:admin:x1', source: 'dashboard', title: null, message_count: 1, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'hi', last_role: 'user' },
      { session_id: 'dash:admin:x2', source: 'dashboard', title: 'Alpha Title', message_count: 1, last_active: '2026-12-04T00:00:00Z', first_active: '2026-12-04T00:00:00Z', last_message: 'other', last_role: 'user' },
    ] as never);
    vi.spyOn(api, 'renameSession').mockRejectedValueOnce(new Error('rename err')).mockRejectedValueOnce('rename str');
    vi.spyOn(api, 'deleteSession').mockRejectedValueOnce(new Error('del err')).mockRejectedValueOnce('del str err');
    const { unmount: u3 } = render(<SessionBrowserPanel />);
    await waitFor(() => expect(screen.getByText('Alpha Title')).toBeInTheDocument());
    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), { target: { value: 'alpha title' } });
    fireEvent.change(screen.getByPlaceholderText('Search sessions...'), { target: { value: '' } });
    fireEvent.click(screen.getByLabelText('Rename session'));
    fireEvent.click(screen.getByLabelText('Cancel rename'));
    fireEvent.click(screen.getByLabelText('Rename session'));
    fireEvent.change(screen.getByLabelText('Session title'), { target: { value: '   ' } });
    fireEvent.click(screen.getByLabelText('Save session title'));
    fireEvent.change(screen.getByLabelText('Session title'), { target: { value: 'Beta' } });
    fireEvent.click(screen.getByLabelText('Save session title'));
    await waitFor(() => expect(screen.getByText(/Failed to rename session: rename err/)).toBeInTheDocument());
    fireEvent.click(screen.getByLabelText('Rename session'));
    fireEvent.change(screen.getByLabelText('Session title'), { target: { value: 'Gamma' } });
    fireEvent.click(screen.getByLabelText('Save session title'));
    await waitFor(() => expect(screen.getByText(/Failed to rename session: rename str/)).toBeInTheDocument());
    fireEvent.click(screen.getByLabelText('Delete session'));
    await waitFor(() => expect(screen.getByText(/Failed to delete session: del err/)).toBeInTheDocument());
    fireEvent.click(screen.getByLabelText('Delete session'));
    await waitFor(() => expect(screen.getByText(/Failed to delete session: del str err/)).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'CLI' }));
    u3();

    // 3. AgentMemoriesTab & CoreMemoryLayersTab: errors, reload, agent switch, empty chronicle
    vi.spyOn(api, 'memoryReflections').mockResolvedValue([] as never);
    vi.spyOn(api, 'agentsHierarchy').mockRejectedValueOnce(new Error('no hier'));
    vi.spyOn(api, 'agentMemories')
      .mockRejectedValueOnce(new Error('mem load err'))
      .mockResolvedValueOnce({ agent_id: 'monika', count: 0, memories: [] } as never)
      .mockResolvedValueOnce({
        agent_id: 'stage1_fundamental',
        count: 1,
        memories: [{ id: 1, agent_id: 'stage1_fundamental', category: 'c', key: 'k1', value: 'v1', source: 'user', confidence: 1, is_active: true }],
      } as never);
    vi.spyOn(api, 'upsertAgentMemory').mockRejectedValueOnce('upsert str err');
    vi.spyOn(api, 'updateAgentMemory').mockRejectedValueOnce(new Error('upd err'));
    vi.spyOn(api, 'deleteAgentMemory').mockRejectedValueOnce('del mem err');
    vi.spyOn(api, 'memoryCoreLayers')
      .mockRejectedValueOnce(new Error('layers err'))
      .mockResolvedValueOnce({
        trading_soul: { filename: 'TRADING_SOUL.md', read_only: true, exists: false, content: '' },
        macro_reality: { filename: 'MACRO_REALITY.md', read_only: false, exists: false, content: '' },
        market_chronicle: [],
      } as never);

    const { unmount: u4 } = render(<MemoryBrowserPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Agents' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('mem load err'));
    fireEvent.click(screen.getByLabelText('Reload agent notes'));
    await waitFor(() => expect(screen.getByText(/No isolated memory notes stored/)).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Select agent memory namespace'), { target: { value: 'stage1_fundamental' } });
    await waitFor(() => expect(screen.getByText('v1')).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText('Memory category'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Memory key'), { target: { value: 'k2' } });
    fireEvent.change(screen.getByLabelText('Memory value'), { target: { value: 'v2' } });
    fireEvent.click(screen.getByRole('button', { name: /Add Note/i }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('upsert str err'));
    fireEvent.click(screen.getByLabelText('Edit memory k1'));
    fireEvent.click(screen.getByLabelText('Save memory k1'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('upd err'));
    fireEvent.click(screen.getByLabelText('Delete memory k1'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('del mem err'));

    fireEvent.click(screen.getByRole('button', { name: 'Core' }));
    await waitFor(() => expect(screen.getByText('layers err')).toBeInTheDocument());
    u4();

    const { unmount: u4b } = render(<MemoryBrowserPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Core' }));
    await waitFor(() => expect(screen.getByText(/No MarketChronicle entries persisted yet/)).toBeInTheDocument());
    u4b();

    // 4. SkillStudioTab: catalog error, detail error, New button, search filter, save/consumer/delete errors, consumer uncheck
    vi.spyOn(api, 'skillsCrystallized').mockResolvedValue({ skills: [], total: 0 } as never);
    vi.spyOn(api, 'skillsList')
      .mockRejectedValueOnce(new Error('cat err'))
      .mockResolvedValue({ skills: [], total: 0 } as never);
    vi.spyOn(api, 'agentsHierarchy').mockResolvedValue(mockHierarchy as never);
    const { unmount: u5 } = render(<SkillManagerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Skill Studio' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('cat err'));
    fireEvent.click(screen.getByRole('button', { name: /New/i }));
    fireEvent.change(screen.getByLabelText('New skill slug'), { target: { value: 'brand-new' } });
    fireEvent.change(screen.getByLabelText('Skill category'), { target: { value: 'trading' } });
    fireEvent.click(screen.getByLabelText('monika'));
    fireEvent.click(screen.getByLabelText('monika'));
    vi.spyOn(api, 'createSkill').mockRejectedValueOnce('create str err');
    fireEvent.click(screen.getByRole('button', { name: /Save Skill/i }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('create str err'));
    u5();

    vi.spyOn(api, 'skillsList').mockResolvedValue({
      skills: [{ name: 'rt_one', description: 'desc one', category: 'general', is_protected: false, is_runtime: true, consumers: [] }],
      total: 1,
    } as never);
    vi.spyOn(api, 'skillDetail')
      .mockRejectedValueOnce(new Error('detail err'))
      .mockResolvedValue({ slug: 'rt_one', name: 'rt_one', description: '', category: 'general', tags: [], content: '# X', is_protected: false, is_runtime: true, consumers: [] } as never);
    vi.spyOn(api, 'updateSkillConsumers').mockRejectedValueOnce('cons err');
    vi.spyOn(api, 'deleteSkill').mockRejectedValueOnce(new Error('del skill err'));
    const { unmount: u6 } = render(<SkillManagerPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'Skill Studio' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('detail err'));
    fireEvent.change(screen.getByLabelText('Filter skills'), { target: { value: 'desc one' } });
    fireEvent.change(screen.getByLabelText('Filter skills'), { target: { value: 'rt_one' } });
    fireEvent.click(screen.getByRole('button', { name: /New/i }));
    fireEvent.click(screen.getByText('rt_one'));
    await waitFor(() => expect(screen.getByRole('button', { name: /Save Consumers/i })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Save Consumers/i }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('cons err'));
    fireEvent.click(screen.getByLabelText('Delete skill'));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('del skill err'));
    u6();
  });
});
