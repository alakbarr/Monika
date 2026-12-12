import { useSyncExternalStore } from 'react';
import { getNativeBridge } from './nativeBridge';

export interface NodeProfile {
  nodeId: string;
  label: string;
  mode: 'local' | 'vps';
  endpoints: string[];
  certPinSha256?: string;
  authKind: 'local_dpapi' | 'device_token' | 'api_key';
  lastHealthyEndpoint?: string;
}

export interface ParsedPairingUri {
  nodeId?: string;
  label?: string;
  endpoints: string[];
  certPinSha256?: string;
  otpCode: string;
}

export interface NodeRegistrySnapshot {
  nodes: NodeProfile[];
  activeNodeId: string | null;
  activeNode: NodeProfile | null;
  implicitNodeId: string | null;
  zeroNodeIdle: boolean;
  bootstrapped: boolean;
}

export const NODE_CHANGED_EVENT = 'monika:node-changed';
export const NODE_MISMATCH_EVENT = 'monika:node-mismatch';

const NODES_STORAGE_KEY = 'monika_nodes_v1';
const ACTIVE_NODE_STORAGE_KEY = 'monika_active_node_v1';
const REMOTE_ONLY_STORAGE_KEY = 'monika_remote_only_v1';
const TOKEN_STORE_PREFIX = 'node_token:';

type Listener = () => void;
type ResetHandler = () => void;
type TokenSyncHandler = (token: string | null) => void;

export function normalizeNodeEndpoint(raw: string): string {
  const trimmed = raw.trim();
  const parsed = new URL(trimmed);
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error(`Unsupported node endpoint protocol: ${parsed.protocol}`);
  }
  const cleanPath = parsed.pathname === '/' ? '' : parsed.pathname.replace(/\/+$/, '');
  return `${parsed.protocol}//${parsed.host}${cleanPath}`;
}

export function parsePairingUri(rawUri: string): ParsedPairingUri {
  const trimmed = rawUri.trim();
  if (!/^monika:\/\/pair(?:[/?#]|$)/i.test(trimmed)) {
    throw new Error('Invalid pairing URI scheme (expected monika://pair)');
  }

  const qIdx = trimmed.indexOf('?');
  const queryPart = qIdx >= 0 ? trimmed.slice(qIdx + 1).split('#')[0] : '';
  const params = new URLSearchParams(queryPart);

  const otpCode = (params.get('c') || params.get('o') || '').trim().toUpperCase();
  if (!otpCode || otpCode.length < 4) {
    throw new Error('Invalid pairing URI: missing OTP code');
  }

  const rawEndpoints = (params.get('e') || '')
    .split(',')
    .map((entry) => entry.trim())
    .filter(Boolean);
  const endpoints = rawEndpoints.map((ep) => normalizeNodeEndpoint(ep));

  const nodeId = params.get('id')?.trim() || undefined;
  const label = params.get('n')?.trim() || undefined;
  const certPinSha256 = params.get('p')?.trim() || undefined;

  return {
    nodeId,
    label,
    endpoints,
    certPinSha256,
    otpCode,
  };
}

class NodeRegistryManager {
  private nodes: NodeProfile[] = [];
  private activeNodeId: string | null = null;
  private implicitNodeId: string | null = null;
  private forceRemoteOnly = false;
  private bootstrapped = false;
  private switchGeneration = 0;
  private abortController = new AbortController();
  private tokenCache = new Map<string, string>();
  private listeners = new Set<Listener>();
  private resetHandler: ResetHandler | null = null;
  private tokenSyncHandler: TokenSyncHandler | null = null;
  private activeFailoverProbe: Promise<string | null> | null = null;
  private snapshot: NodeRegistrySnapshot;

  constructor() {
    this.hydrateFromStorage();
    this.snapshot = this.buildSnapshot();
  }

  private sanitizeNodeProfile(raw: Partial<NodeProfile>): NodeProfile | null {
    if (!raw.nodeId || typeof raw.nodeId !== 'string') return null;
    const rawEndpoints = Array.isArray(raw.endpoints) ? raw.endpoints : [];
    const endpoints: string[] = [];
    for (const ep of rawEndpoints) {
      if (typeof ep === 'string' && ep.trim()) {
        try {
          const norm = normalizeNodeEndpoint(ep);
          if (!endpoints.includes(norm)) endpoints.push(norm);
        } catch {
          // drop unsafe/malformed endpoint
        }
      }
    }
    const authKind: NodeProfile['authKind'] =
      raw.authKind === 'local_dpapi' || raw.authKind === 'device_token' || raw.authKind === 'api_key'
        ? raw.authKind
        : 'device_token';

    let lastHealthyEndpoint: string | undefined;
    if (typeof raw.lastHealthyEndpoint === 'string' && raw.lastHealthyEndpoint.trim()) {
      try {
        lastHealthyEndpoint = normalizeNodeEndpoint(raw.lastHealthyEndpoint);
      } catch {
        lastHealthyEndpoint = undefined;
      }
    }

    return {
      nodeId: raw.nodeId.trim(),
      label: typeof raw.label === 'string' && raw.label.trim() ? raw.label.trim().slice(0, 48) : raw.nodeId.trim(),
      mode: raw.mode === 'local' ? 'local' : 'vps',
      endpoints,
      certPinSha256: typeof raw.certPinSha256 === 'string' && raw.certPinSha256.trim() ? raw.certPinSha256.trim() : undefined,
      authKind,
      lastHealthyEndpoint,
    };
  }

  private hydrateFromStorage(): void {
    if (typeof window === 'undefined') return;
    try {
      const rawNodes = window.localStorage.getItem(NODES_STORAGE_KEY);
      if (rawNodes) {
        const parsed = JSON.parse(rawNodes) as unknown;
        if (Array.isArray(parsed)) {
          this.nodes = parsed
            .map((item) => this.sanitizeNodeProfile(item as Partial<NodeProfile>))
            .filter((item): item is NodeProfile => item !== null);
        }
      }
      const savedActive = window.localStorage.getItem(ACTIVE_NODE_STORAGE_KEY);
      if (savedActive && this.nodes.some((n) => n.nodeId === savedActive)) {
        this.activeNodeId = savedActive;
      } else {
        this.activeNodeId = this.nodes[0]?.nodeId ?? null;
      }
      this.forceRemoteOnly = window.localStorage.getItem(REMOTE_ONLY_STORAGE_KEY) === 'true';
    } catch {
      this.nodes = [];
      this.activeNodeId = null;
      this.forceRemoteOnly = false;
    }
  }

  private persistToStorage(): void {
    if (typeof window === 'undefined') return;
    try {
      window.localStorage.setItem(NODES_STORAGE_KEY, JSON.stringify(this.nodes));
      if (this.activeNodeId) {
        window.localStorage.setItem(ACTIVE_NODE_STORAGE_KEY, this.activeNodeId);
      } else {
        window.localStorage.removeItem(ACTIVE_NODE_STORAGE_KEY);
      }
      if (this.forceRemoteOnly) {
        window.localStorage.setItem(REMOTE_ONLY_STORAGE_KEY, 'true');
      } else {
        window.localStorage.removeItem(REMOTE_ONLY_STORAGE_KEY);
      }
    } catch {
      // storage blocked
    }
  }

  private computeZeroNodeIdle(): boolean {
    if (this.nodes.length > 0) return false;
    const platform = getNativeBridge().getPlatform();
    if (platform !== 'web') return true;
    return this.forceRemoteOnly;
  }

  private buildSnapshot(): NodeRegistrySnapshot {
    const activeNode = this.nodes.find((n) => n.nodeId === this.activeNodeId) ?? null;
    return {
      nodes: [...this.nodes],
      activeNodeId: activeNode?.nodeId ?? this.implicitNodeId ?? null,
      activeNode,
      implicitNodeId: this.implicitNodeId,
      zeroNodeIdle: this.computeZeroNodeIdle(),
      bootstrapped: this.bootstrapped,
    };
  }

  private emit(): void {
    this.snapshot = this.buildSnapshot();
    for (const listener of this.listeners) {
      listener();
    }
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): NodeRegistrySnapshot => this.snapshot;

  registerNodeSwitchResetHandler(handler: ResetHandler | null): void {
    this.resetHandler = handler;
  }

  registerTokenSyncHandler(handler: TokenSyncHandler | null): void {
    this.tokenSyncHandler = handler;
  }

  getNodes(): NodeProfile[] {
    return this.snapshot.nodes;
  }

  getActiveNode(): NodeProfile | null {
    return this.snapshot.activeNode;
  }

  getActiveNodeId(): string | null {
    return this.snapshot.activeNodeId;
  }

  getSwitchGeneration(): number {
    return this.switchGeneration;
  }

  getActiveAbortSignal(): AbortSignal {
    return this.abortController.signal;
  }

  isZeroNodeIdle(): boolean {
    return this.computeZeroNodeIdle();
  }

  isAwaitingNativeBootstrap(): boolean {
    if (getNativeBridge().getPlatform() === 'web' || this.bootstrapped) {
      return false;
    }
    if (this.activeNodeId && this.tokenCache.has(this.activeNodeId)) {
      return false;
    }
    return true;
  }

  setRemoteOnlyMode(enabled: boolean): void {
    this.forceRemoteOnly = enabled;
    this.persistToStorage();
    this.emit();
  }

  hydrateImplicitWebNodeId(nodeId: string | null): void {
    const clean = nodeId?.trim() || null;
    if (this.implicitNodeId === clean) return;
    this.implicitNodeId = clean;
    this.emit();
  }

  getActiveBaseUrl(): string {
    const active = this.getActiveNode();
    if (!active) return '/api/v1';
    const ep = active.lastHealthyEndpoint || active.endpoints[0];
    if (!ep) return '/api/v1';
    return `${ep.replace(/\/+$/, '')}/api/v1`;
  }

  getActiveWsUrl(wsPath: string, queryString = ''): string {
    const cleanPath = wsPath.startsWith('/') ? wsPath : `/${wsPath}`;
    const cleanQuery = queryString
      ? queryString.startsWith('?')
        ? queryString
        : `?${queryString}`
      : '';

    const active = this.getActiveNode();
    const ep = active ? active.lastHealthyEndpoint || active.endpoints[0] : undefined;
    if (!ep) {
      if (typeof window === 'undefined') {
        return `ws://127.0.0.1:8000${cleanPath}${cleanQuery}`;
      }
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const host = window.location.host || '127.0.0.1:8000';
      return `${proto}//${host}${cleanPath}${cleanQuery}`;
    }

    const parsed = new URL(ep);
    const wsProto = parsed.protocol === 'https:' ? 'wss:' : 'ws:';
    const basePath = parsed.pathname === '/' ? '' : parsed.pathname.replace(/\/+$/, '');
    return `${wsProto}//${parsed.host}${basePath}${cleanPath}${cleanQuery}`;
  }

  async setNodeToken(nodeId: string, token: string): Promise<void> {
    const cleanId = nodeId.trim();
    const cleanToken = token.trim();
    if (!cleanToken) {
      this.tokenCache.delete(cleanId);
      await getNativeBridge().secureStoreDelete(`${TOKEN_STORE_PREFIX}${cleanId}`);
      if (this.activeNodeId === cleanId) {
        this.tokenSyncHandler?.(null);
      }
      return;
    }
    this.tokenCache.set(cleanId, cleanToken);
    await getNativeBridge().secureStoreSet(`${TOKEN_STORE_PREFIX}${cleanId}`, cleanToken);
    if (this.activeNodeId === cleanId) {
      this.tokenSyncHandler?.(cleanToken);
    }
  }

  async getNodeToken(nodeId: string): Promise<string | null> {
    const cleanId = nodeId.trim();
    const cached = this.tokenCache.get(cleanId);
    if (cached) return cached;
    const stored = await getNativeBridge().secureStoreGet(`${TOKEN_STORE_PREFIX}${cleanId}`);
    if (stored) {
      this.tokenCache.set(cleanId, stored);
      return stored;
    }
    return null;
  }

  getCachedNodeToken(nodeId: string): string | null {
    return this.tokenCache.get(nodeId.trim()) ?? null;
  }

  async upsertNode(profile: NodeProfile, token?: string): Promise<NodeProfile> {
    const clean = this.sanitizeNodeProfile(profile);
    if (!clean) {
      throw new Error('Invalid node profile: nodeId is required');
    }
    const idx = this.nodes.findIndex((n) => n.nodeId === clean.nodeId);
    if (idx >= 0) {
      this.nodes = [...this.nodes.slice(0, idx), clean, ...this.nodes.slice(idx + 1)];
    } else {
      this.nodes = [...this.nodes, clean];
    }
    if (!this.activeNodeId) {
      this.activeNodeId = clean.nodeId;
    }
    this.persistToStorage();
    if (token !== undefined) {
      await this.setNodeToken(clean.nodeId, token);
    }
    this.emit();
    return clean;
  }

  async removeNode(nodeId: string): Promise<void> {
    const cleanId = nodeId.trim();
    const wasActive = this.activeNodeId === cleanId;
    this.nodes = this.nodes.filter((n) => n.nodeId !== cleanId);
    this.tokenCache.delete(cleanId);
    await getNativeBridge().secureStoreDelete(`${TOKEN_STORE_PREFIX}${cleanId}`);

    if (wasActive) {
      const nextNode = this.nodes[0] ?? null;
      if (nextNode) {
        this.persistToStorage();
        await this.switchActiveNode(nextNode.nodeId);
        return;
      }
      this.activeNodeId = null;
      this.switchGeneration += 1;
      this.abortController.abort();
      this.abortController = new AbortController();
      this.tokenSyncHandler?.(null);
      this.resetHandler?.();
      this.persistToStorage();
      this.emit();
      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent(NODE_CHANGED_EVENT, {
            detail: { nodeId: null, generation: this.switchGeneration },
          }),
        );
      }
      return;
    }

    this.persistToStorage();
    this.emit();
  }

  markEndpointHealthy(nodeId: string, endpoint: string): void {
    const norm = normalizeNodeEndpoint(endpoint);
    let updated = false;
    this.nodes = this.nodes.map((node) => {
      if (node.nodeId !== nodeId) return node;
      updated = true;
      return { ...node, lastHealthyEndpoint: norm };
    });
    if (updated) {
      this.persistToStorage();
      this.emit();
    }
  }

  async probeNodeEndpoints(profile: NodeProfile, timeoutMs = 4000): Promise<string | null> {
    const bridge = getNativeBridge();
    if (bridge.getPlatform() === 'tauri-android' && bridge.probeFailoverEndpoints) {
      const nativeWinner = await bridge.probeFailoverEndpoints(
        profile.endpoints,
        profile.certPinSha256,
        'auto',
      );
      if (nativeWinner) {
        const normWinner = normalizeNodeEndpoint(nativeWinner);
        this.markEndpointHealthy(profile.nodeId, normWinner);
        return normWinner;
      }
    }

    for (const rawEp of profile.endpoints) {
      let normEp: string;
      try {
        normEp = normalizeNodeEndpoint(rawEp);
      } catch {
        continue;
      }

      const timeoutCtrl = new AbortController();
      const timer = setTimeout(() => timeoutCtrl.abort(), timeoutMs);
      try {
        const res = await bridge.pinnedFetch(`${normEp}/api/v1/ping`, {
          method: 'GET',
          certPinSha256: profile.certPinSha256,
          signal: timeoutCtrl.signal,
        });
        if (res.ok) {
          this.markEndpointHealthy(profile.nodeId, normEp);
          return normEp;
        }
      } catch {
        // try next prioritized endpoint
      } finally {
        clearTimeout(timer);
      }
    }
    return null;
  }

  /**
   * Deduplicated idempotent failover probe for the currently active multi-endpoint node
   * (triggered on Wi-Fi <-> 4G/5G network changes or abnormal WS disconnects).
   */
  async probeAndFailoverActiveNode(timeoutMs = 2500): Promise<string | null> {
    const active = this.getActiveNode();
    if (!active || active.endpoints.length <= 1) return null;
    if (this.activeFailoverProbe) return this.activeFailoverProbe;

    const run = this.probeNodeEndpoints(active, timeoutMs).finally(() => {
      this.activeFailoverProbe = null;
    });
    this.activeFailoverProbe = run;
    return run;
  }

  async switchActiveNode(nodeId: string): Promise<NodeProfile> {
    const cleanId = nodeId.trim();
    const target = this.nodes.find((n) => n.nodeId === cleanId);
    if (!target) {
      throw new Error(`Node not found in registry: ${cleanId}`);
    }

    this.switchGeneration += 1;
    this.abortController.abort();
    this.abortController = new AbortController();

    this.activeNodeId = target.nodeId;
    this.persistToStorage();

    const nextToken = await this.getNodeToken(target.nodeId);
    this.tokenSyncHandler?.(nextToken);
    this.resetHandler?.();
    this.emit();

    if (typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent(NODE_CHANGED_EVENT, {
          detail: { nodeId: target.nodeId, generation: this.switchGeneration },
        }),
      );
    }
    return target;
  }

  async bootstrapFromNative(): Promise<void> {
    const bridge = getNativeBridge();
    const bootstrap = await bridge.getLocalEngineBootstrap();
    this.bootstrapped = true;

    if (bootstrap) {
      const localEp = normalizeNodeEndpoint(bootstrap.baseUrl);
      await this.upsertNode(
        {
          nodeId: bootstrap.nodeId,
          label: 'PC Lokal',
          mode: 'local',
          endpoints: [localEp],
          authKind: 'local_dpapi',
          lastHealthyEndpoint: localEp,
        },
        bootstrap.localApiKey,
      );
      if (this.activeNodeId === bootstrap.nodeId) {
        this.tokenSyncHandler?.(bootstrap.localApiKey);
        if (typeof window !== 'undefined') {
          window.dispatchEvent(
            new CustomEvent(NODE_CHANGED_EVENT, {
              detail: { nodeId: bootstrap.nodeId, generation: this.switchGeneration },
            }),
          );
        }
      }
      return;
    }

    if (this.activeNodeId) {
      const tok = await this.getNodeToken(this.activeNodeId);
      if (tok) {
        this.tokenSyncHandler?.(tok);
      }
      this.emit();
      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent(NODE_CHANGED_EVENT, {
            detail: { nodeId: this.activeNodeId, generation: this.switchGeneration },
          }),
        );
      }
      return;
    }
    this.emit();
  }

  resetForTests(): void {
    this.nodes = [];
    this.activeNodeId = null;
    this.implicitNodeId = null;
    this.forceRemoteOnly = false;
    this.bootstrapped = false;
    this.switchGeneration = 0;
    this.abortController.abort();
    this.abortController = new AbortController();
    this.activeFailoverProbe = null;
    this.tokenCache.clear();
    this.hydrateFromStorage();
    this.emit();
  }
}

export const nodeRegistry = new NodeRegistryManager();

export function useNodeRegistry(): NodeRegistrySnapshot {
  return useSyncExternalStore(
    nodeRegistry.subscribe,
    nodeRegistry.getSnapshot,
    nodeRegistry.getSnapshot,
  );
}
