import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../nativeBridge';
import {
  NODE_CHANGED_EVENT,
  nodeRegistry,
  normalizeNodeEndpoint,
  parsePairingUri,
  useNodeRegistry,
} from '../nodeRegistry';

describe('nodeRegistry & Atomic Node Switch', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    resetNativeBridge();
    nodeRegistry.registerNodeSwitchResetHandler(null);
    nodeRegistry.registerTokenSyncHandler(null);
    nodeRegistry.resetForTests();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    resetNativeBridge();
    nodeRegistry.registerNodeSwitchResetHandler(null);
    nodeRegistry.registerTokenSyncHandler(null);
    nodeRegistry.resetForTests();
  });

  it('normalizes endpoints and parses both c= and o= pairing URIs', () => {
    expect(normalizeNodeEndpoint('https://vps.tailnet.ts.net///')).toBe('https://vps.tailnet.ts.net');
    expect(normalizeNodeEndpoint('http://100.64.0.5:8000/sub/')).toBe('http://100.64.0.5:8000/sub');
    expect(() => normalizeNodeEndpoint('javascript:alert(1)')).toThrow(/unsupported node endpoint protocol/i);

    const parsedC = parsePairingUri(
      'monika://pair?v=1&id=nd_abc123&n=VPS+SG&e=https://vps.ts.net,https://192.168.1.50:8443/&p=pin43chars&c=ab23-cd45',
    );
    expect(parsedC).toEqual({
      nodeId: 'nd_abc123',
      label: 'VPS SG',
      endpoints: ['https://vps.ts.net', 'https://192.168.1.50:8443'],
      certPinSha256: 'pin43chars',
      otpCode: 'AB23-CD45',
    });

    const parsedO = parsePairingUri('monika://pair?o=WXYZ-9876');
    expect(parsedO.otpCode).toBe('WXYZ-9876');
    expect(parsedO.endpoints).toEqual([]);

    expect(() => parsePairingUri('https://evil.example/pair?c=1234-5678')).toThrow(/scheme/i);
    expect(() => parsePairingUri('monika://pair?e=https://vps.ts.net')).toThrow(/missing otp/i);
    expect(() => parsePairingUri('monika://pair')).toThrow(/missing otp/i);
  });

  it('hydrates valid metadata from localStorage, strips invalid entries, and handles storage failures', () => {
    localStorage.setItem(
      'monika_nodes_v1',
      JSON.stringify([
        {
          nodeId: 'nd_bad_url',
          label: '',
          mode: 'vps',
          endpoints: ['ftp://bad', '   ', 'https://good.ts.net/'],
          authKind: 'unknown_kind',
          lastHealthyEndpoint: 'javascript:bad',
        },
        {
          nodeId: 'nd_no_endpoints',
          label: 'NoEP',
          mode: 'local',
          endpoints: null,
        },
        {
          nodeId: '',
          label: 'missing',
        },
      ]),
    );
    localStorage.setItem('monika_active_node_v1', 'nd_nonexistent');
    localStorage.setItem('monika_remote_only_v1', 'true');

    nodeRegistry.resetForTests();
    expect(nodeRegistry.getNodes()).toEqual([
      {
        nodeId: 'nd_bad_url',
        label: 'nd_bad_url',
        mode: 'vps',
        endpoints: ['https://good.ts.net'],
        certPinSha256: undefined,
        authKind: 'device_token',
        lastHealthyEndpoint: undefined,
      },
      {
        nodeId: 'nd_no_endpoints',
        label: 'NoEP',
        mode: 'local',
        endpoints: [],
        certPinSha256: undefined,
        authKind: 'device_token',
        lastHealthyEndpoint: undefined,
      },
    ]);
    expect(nodeRegistry.getActiveNodeId()).toBe('nd_bad_url');

    // Valid activeNodeId & valid lastHealthyEndpoint hydration
    localStorage.setItem(
      'monika_nodes_v1',
      JSON.stringify([
        {
          nodeId: 'nd_1',
          label: 'PC Lokal',
          mode: 'local',
          endpoints: ['http://127.0.0.1:8000', 'http://127.0.0.1:8000'],
          authKind: 'local_dpapi',
          lastHealthyEndpoint: 'http://127.0.0.1:8000/',
        },
        {
          nodeId: 'nd_2',
          label: 'VPS',
          mode: 'vps',
          endpoints: ['https://vps.ts.net'],
          authKind: 'api_key',
        },
      ]),
    );
    localStorage.setItem('monika_active_node_v1', 'nd_2');
    nodeRegistry.resetForTests();
    expect(nodeRegistry.getActiveNodeId()).toBe('nd_2');
    expect(nodeRegistry.getNodes()[0].lastHealthyEndpoint).toBe('http://127.0.0.1:8000');

    // Corrupt JSON fails closed to empty
    localStorage.setItem('monika_nodes_v1', '{bad-json');
    nodeRegistry.resetForTests();
    expect(nodeRegistry.getNodes()).toEqual([]);

    // Non-array JSON fails closed
    localStorage.setItem('monika_nodes_v1', '{"not":"array"}');
    nodeRegistry.resetForTests();
    expect(nodeRegistry.getNodes()).toEqual([]);

    // Storage exceptions handled gracefully
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota');
    });
    expect(() => nodeRegistry.setRemoteOnlyMode(true)).not.toThrow();
    setSpy.mockRestore();

    // SSR window === undefined guard
    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      nodeRegistry.resetForTests();
      expect(nodeRegistry.getActiveWsUrl('/ws/live-feed')).toBe('ws://127.0.0.1:8000/ws/live-feed');
      nodeRegistry.setRemoteOnlyMode(false);
    } finally {
      vi.stubGlobal('window', origWin);
    }
  });

  it('executes upsertNode, token isolation, failover probing, atomic node switch, and removal', async () => {
    const resetHandler = vi.fn();
    const tokenSyncHandler = vi.fn();
    nodeRegistry.registerNodeSwitchResetHandler(resetHandler);
    nodeRegistry.registerTokenSyncHandler(tokenSyncHandler);

    await expect(
      nodeRegistry.upsertNode({
        nodeId: '',
        label: 'Bad',
        mode: 'vps',
        endpoints: [],
        authKind: 'device_token',
      }),
    ).rejects.toThrow(/nodeId is required/i);

    const { result, unmount } = renderHook(() => useNodeRegistry());
    expect(result.current.zeroNodeIdle).toBe(false);

    await act(async () => {
      await nodeRegistry.upsertNode(
        {
          nodeId: 'nd_local',
          label: 'PC Lokal',
          mode: 'local',
          endpoints: ['http://127.0.0.1:8000'],
          authKind: 'local_dpapi',
        },
        'local-secret',
      );
      // Update same node without overwriting endpoints
      await nodeRegistry.upsertNode({
        nodeId: 'nd_local',
        label: 'PC Rumah',
        mode: 'local',
        endpoints: ['http://127.0.0.1:8000'],
        authKind: 'local_dpapi',
      });
      await nodeRegistry.upsertNode(
        {
          nodeId: 'nd_vps',
          label: 'VPS SG',
          mode: 'vps',
          endpoints: ['https://vps.ts.net/base/', 'https://192.168.1.50:8443'],
          certPinSha256: 'pin43',
          authKind: 'device_token',
        },
        'mkd_vps_token',
      );
    });

    // Tokens never leak into localStorage
    expect(localStorage.getItem('monika_nodes_v1')).not.toContain('mkd_vps_token');
    expect(localStorage.getItem('monika_nodes_v1')).not.toContain('local-secret');

    expect(result.current.nodes).toHaveLength(2);
    expect(nodeRegistry.getActiveBaseUrl()).toBe('http://127.0.0.1:8000/api/v1');
    expect(nodeRegistry.getActiveWsUrl('ws/live-feed', 'ticket=1')).toBe('ws://127.0.0.1:8000/ws/live-feed?ticket=1');

    // Token get/set/delete
    expect(await nodeRegistry.getNodeToken('nd_unknown')).toBeNull();
    expect(nodeRegistry.getCachedNodeToken('nd_vps')).toBe('mkd_vps_token');
    await nodeRegistry.setNodeToken('nd_local', '');
    expect(await nodeRegistry.getNodeToken('nd_local')).toBeNull();
    expect(tokenSyncHandler).toHaveBeenLastCalledWith(null);

    // Probe endpoints failover (first throws, second succeeds)
    const pinnedFetchMock = vi
      .fn()
      .mockRejectedValueOnce(new Error('tailscale unreachable'))
      .mockResolvedValueOnce(new Response('ok', { status: 200 }));
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      pinnedFetch: pinnedFetchMock,
    });

    let healthy: string | null = null;
    await act(async () => {
      healthy = await nodeRegistry.probeNodeEndpoints(nodeRegistry.getNodes()[1], 100);
    });
    expect(healthy).toBe('https://192.168.1.50:8443');

    // Probe when all endpoints fail or invalid
    pinnedFetchMock.mockResolvedValue(new Response('bad', { status: 503 }));
    expect(
      await nodeRegistry.probeNodeEndpoints({
        nodeId: 'nd_none',
        label: 'None',
        mode: 'vps',
        endpoints: ['javascript:bad', 'https://down.ts.net'],
        authKind: 'device_token',
      }),
    ).toBeNull();

    // Atomic node switch aborts previous signal, updates active node, syncs token, calls resetHandler & dispatches event
    const prevSignal = nodeRegistry.getActiveAbortSignal();
    expect(prevSignal.aborted).toBe(false);
    const nodeChangedEvents: Array<string | null> = [];
    const listener = (ev: Event) => {
      nodeChangedEvents.push((ev as CustomEvent<{ nodeId: string | null }>).detail.nodeId);
    };
    window.addEventListener(NODE_CHANGED_EVENT, listener);

    await expect(nodeRegistry.switchActiveNode('nd_missing')).rejects.toThrow(/not found/i);

    await act(async () => {
      await nodeRegistry.switchActiveNode('nd_vps');
    });
    expect(prevSignal.aborted).toBe(true);
    expect(nodeRegistry.getActiveAbortSignal().aborted).toBe(false);
    expect(nodeRegistry.getSwitchGeneration()).toBe(1);
    expect(tokenSyncHandler).toHaveBeenLastCalledWith('mkd_vps_token');
    expect(resetHandler).toHaveBeenCalledTimes(1);
    expect(nodeChangedEvents).toEqual(['nd_vps']);
    expect(nodeRegistry.getActiveBaseUrl()).toBe('https://192.168.1.50:8443/api/v1');
    expect(nodeRegistry.getActiveWsUrl('/ws/agent-chat', '?ticket=t1')).toBe(
      'wss://192.168.1.50:8443/ws/agent-chat?ticket=t1',
    );

    // Subpath WS URL check
    act(() => {
      nodeRegistry.markEndpointHealthy('nd_vps', 'https://vps.ts.net/base/');
      nodeRegistry.markEndpointHealthy('nd_nonexistent', 'https://vps.ts.net');
    });
    expect(nodeRegistry.getActiveWsUrl('/ws/logs')).toBe('wss://vps.ts.net/base/ws/logs');

    // Remove non-active node vs remove active with fallback vs remove last active
    await act(async () => {
      await nodeRegistry.upsertNode({
        nodeId: 'nd_third',
        label: 'Third',
        mode: 'vps',
        endpoints: [],
        authKind: 'device_token',
      });
      await nodeRegistry.removeNode('nd_third');
      await nodeRegistry.removeNode('nd_vps');
    });
    expect(nodeRegistry.getActiveNodeId()).toBe('nd_local');

    // Node with empty endpoints falls back to /api/v1 and window.location WS URL
    await act(async () => {
      await nodeRegistry.upsertNode({
        nodeId: 'nd_empty_ep',
        label: 'EmptyEP',
        mode: 'local',
        endpoints: [],
        authKind: 'local_dpapi',
      });
      await nodeRegistry.switchActiveNode('nd_empty_ep');
    });
    expect(nodeRegistry.getActiveBaseUrl()).toBe('/api/v1');
    expect(nodeRegistry.getActiveWsUrl('/ws/live-feed')).toContain('/ws/live-feed');

    await act(async () => {
      await nodeRegistry.removeNode('nd_empty_ep');
      await nodeRegistry.removeNode('nd_local');
    });
    expect(nodeRegistry.getActiveNodeId()).toBeNull();
    expect(nodeChangedEvents[nodeChangedEvents.length - 1]).toBeNull();

    // Remove last node when window is undefined (unmount hook first so React doesn't inspect stubbed undefined window)
    unmount();
    await nodeRegistry.upsertNode({
      nodeId: 'nd_ssr',
      label: 'SSR',
      mode: 'local',
      endpoints: ['http://127.0.0.1:8000'],
      authKind: 'local_dpapi',
    });
    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      await nodeRegistry.removeNode('nd_ssr');
      await expect(nodeRegistry.switchActiveNode('nd_missing_ssr')).rejects.toThrow();
    } finally {
      vi.stubGlobal('window', origWin);
    }

    window.removeEventListener(NODE_CHANGED_EVENT, listener);
  });

  it('bootstraps local DPAPI node, handles remote-only idle, implicit nodeId, and token hydration', async () => {
    const tokenSyncHandler = vi.fn();
    nodeRegistry.registerTokenSyncHandler(tokenSyncHandler);

    // Remote-only web idle
    nodeRegistry.setRemoteOnlyMode(true);
    expect(nodeRegistry.isZeroNodeIdle()).toBe(true);
    nodeRegistry.setRemoteOnlyMode(false);

    // Implicit web node ID
    nodeRegistry.hydrateImplicitWebNodeId('nd_implicit');
    nodeRegistry.hydrateImplicitWebNodeId('nd_implicit'); // no-op repeat
    expect(nodeRegistry.getActiveNodeId()).toBe('nd_implicit');
    nodeRegistry.hydrateImplicitWebNodeId(null);
    expect(nodeRegistry.getActiveNodeId()).toBeNull();

    // Desktop Tauri with local DPAPI bootstrap
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-windows',
      getLocalEngineBootstrap: vi.fn().mockResolvedValue({
        baseUrl: 'http://127.0.0.1:8001',
        localApiKey: 'dpapi-local-key',
        nodeId: 'nd_dpapi_win',
      }),
    });
    expect(nodeRegistry.isZeroNodeIdle()).toBe(true);

    const events: Array<string | null> = [];
    window.addEventListener(NODE_CHANGED_EVENT, (ev) => {
      events.push((ev as CustomEvent<{ nodeId: string | null }>).detail.nodeId);
    });
    await nodeRegistry.bootstrapFromNative();
    expect(nodeRegistry.isZeroNodeIdle()).toBe(false);
    expect(nodeRegistry.getActiveNodeId()).toBe('nd_dpapi_win');
    expect(tokenSyncHandler).toHaveBeenCalledWith('dpapi-local-key');
    expect(events).toContain('nd_dpapi_win');

    // Second bootstrap when active node already differs + window undefined edge
    await nodeRegistry.upsertNode({
      nodeId: 'nd_other',
      label: 'Other',
      mode: 'vps',
      endpoints: ['https://other.ts.net'],
      authKind: 'device_token',
    });
    await nodeRegistry.switchActiveNode('nd_other');
    await nodeRegistry.bootstrapFromNative();

    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      await nodeRegistry.upsertNode({
        nodeId: 'nd_win_undef',
        label: 'NoWin',
        mode: 'local',
        endpoints: ['http://127.0.0.1:8000'],
        authKind: 'local_dpapi',
      });
      await nodeRegistry.switchActiveNode('nd_win_undef');
    } finally {
      vi.stubGlobal('window', origWin);
    }

    // Android remote-only bootstrap with existing saved node & secureStore token
    localStorage.clear();
    nodeRegistry.resetForTests();
    const storeMap = new Map<string, string>([['node_token:nd_saved', 'mkd_saved_tok']]);
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      secureStoreGet: async (k) => storeMap.get(k) ?? null,
      secureStoreSet: async (k, v) => {
        storeMap.set(k, v);
      },
      secureStoreDelete: async (k) => {
        storeMap.delete(k);
      },
      getLocalEngineBootstrap: vi.fn().mockResolvedValue(null),
    });
    await nodeRegistry.bootstrapFromNative();
    expect(nodeRegistry.isZeroNodeIdle()).toBe(true);

    await nodeRegistry.upsertNode({
      nodeId: 'nd_saved',
      label: 'Saved VPS',
      mode: 'vps',
      endpoints: ['https://saved.ts.net'],
      authKind: 'device_token',
    });
    // Clear in-memory cache via resetForTests and re-bootstrap to hit secureStoreGet fallback
    nodeRegistry.resetForTests();
    await nodeRegistry.bootstrapFromNative();
    expect(tokenSyncHandler).toHaveBeenLastCalledWith('mkd_saved_tok');

    // Active node without stored token
    storeMap.clear();
    nodeRegistry.resetForTests();
    await nodeRegistry.bootstrapFromNative();

    // Android native Rust failover probe delegation, deduplication, and single-endpoint skip
    localStorage.clear();
    nodeRegistry.resetForTests();
    expect(await nodeRegistry.probeAndFailoverActiveNode()).toBeNull();

    await nodeRegistry.upsertNode({
      nodeId: 'nd_single',
      label: 'Single',
      mode: 'vps',
      endpoints: ['https://single.ts.net'],
      authKind: 'device_token',
    });
    expect(await nodeRegistry.probeAndFailoverActiveNode()).toBeNull();

    let resolveNativeProbe!: (val: string | null) => void;
    const nativeProbe = vi.fn().mockImplementation(
      () =>
        new Promise<string | null>((resolve) => {
          resolveNativeProbe = resolve;
        }),
    );
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      probeFailoverEndpoints: nativeProbe,
      pinnedFetch: vi.fn().mockResolvedValue(new Response('ok', { status: 200 })),
    });

    await nodeRegistry.upsertNode({
      nodeId: 'nd_hybrid',
      label: 'Hybrid',
      mode: 'vps',
      endpoints: ['https://192.168.1.50:8443', 'https://hybrid.ts.net'],
      certPinSha256: 'pin43',
      authKind: 'device_token',
      lastHealthyEndpoint: 'https://192.168.1.50:8443',
    });
    await nodeRegistry.switchActiveNode('nd_hybrid');

    // Concurrent calls share the same in-flight probe (deduplicated)
    const p1 = nodeRegistry.probeAndFailoverActiveNode(500);
    const p2 = nodeRegistry.probeAndFailoverActiveNode(500);
    resolveNativeProbe('https://hybrid.ts.net/');
    expect(await p1).toBe('https://hybrid.ts.net');
    expect(await p2).toBe('https://hybrid.ts.net');
    expect(nativeProbe).toHaveBeenCalledTimes(1);
    expect(nodeRegistry.getActiveBaseUrl()).toBe('https://hybrid.ts.net/api/v1');

    // Native probe returns null -> falls back to sequential pinnedFetch probe
    nativeProbe.mockResolvedValueOnce(null);
    const fallbackWinner = await nodeRegistry.probeAndFailoverActiveNode(500);
    expect(fallbackWinner).toBe('https://192.168.1.50:8443');

    // isAwaitingNativeBootstrap pauses on native platforms until bootstrap completes OR active node already has cached token
    nodeRegistry.resetForTests();
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      getLocalEngineBootstrap: vi.fn().mockResolvedValue(null),
      secureStoreGet: vi.fn().mockResolvedValue('mkd_restored'),
    });
    expect(nodeRegistry.isAwaitingNativeBootstrap()).toBe(true);
    await nodeRegistry.upsertNode(
      {
        nodeId: 'nd_cached',
        label: 'Cached',
        mode: 'vps',
        endpoints: ['https://cached.ts.net'],
        authKind: 'device_token',
      },
      'mkd_cached_tok',
    );
    await nodeRegistry.switchActiveNode('nd_cached');
    expect(nodeRegistry.isAwaitingNativeBootstrap()).toBe(false);
    await nodeRegistry.bootstrapFromNative();
    expect(nodeRegistry.isAwaitingNativeBootstrap()).toBe(false);
  });
});
