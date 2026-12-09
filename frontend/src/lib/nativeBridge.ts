export type NativePlatform = 'web' | 'tauri-windows' | 'tauri-android';

export interface LocalEngineBootstrap {
  baseUrl: string;
  localApiKey: string;
  nodeId: string;
}

export interface PinnedFetchInit extends RequestInit {
  certPinSha256?: string;
}

export type LocalNotificationChannelId =
  | 'monika_critical_alerts'
  | 'monika_hitl_approvals'
  | 'monika_trade_activity';

export interface LocalNotificationRequest {
  channelId: LocalNotificationChannelId;
  title: string;
  body: string;
}

export interface NativeSessionLockState {
  locked: boolean;
  elapsedMs: number;
}

export interface FailoverProbeInvokeResponse {
  healthyEndpoint?: string | null;
}

export interface NativeBridgeAdapter {
  getPlatform(): NativePlatform;
  secureStoreGet(key: string): Promise<string | null>;
  secureStoreSet(key: string, value: string): Promise<void>;
  secureStoreDelete(key: string): Promise<void>;
  getLocalEngineBootstrap(): Promise<LocalEngineBootstrap | null>;
  pinnedFetch(url: string, init?: PinnedFetchInit): Promise<Response>;
  openExternalUrl(url: string): Promise<void>;
  saveOrShareFile(filename: string, mimeType: string, data: Uint8Array | string): Promise<void>;
  copyToClipboard(text: string): Promise<void>;
  scanQrCode(): Promise<string | null>;
  authenticateBiometric(reason: string): Promise<boolean>;
  checkForUpdate(): Promise<{ available: boolean; version?: string }>;
  probeFailoverEndpoints?(
    endpoints: string[],
    certPinSha256?: string,
    networkPreference?: 'auto' | 'wifi' | 'cellular' | 'vpn',
  ): Promise<string | null>;
  checkNativeSessionLock?(): Promise<NativeSessionLockState>;
  syncNativeSessionLock?(locked: boolean): Promise<void>;
  sendLocalNotification?(payload: LocalNotificationRequest): Promise<void>;
}

export interface PinnedFetchInvokeResponse {
  status: number;
  headers?: Record<string, string>;
  body?: string;
}

export interface TauriRuntimeDeps {
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T>;
  openUrl(url: string): Promise<void>;
  writeClipboard(text: string): Promise<void>;
  saveDialog(options: {
    defaultPath?: string;
    filters?: Array<{ name: string; extensions: string[] }>;
  }): Promise<string | null>;
  writeTextFile(path: string, contents: string): Promise<void>;
  writeBinaryFile(path: string, contents: Uint8Array): Promise<void>;
  scanBarcode(): Promise<{ content?: string } | null>;
  authenticateBiometric(reason: string): Promise<boolean>;
  checkUpdate(): Promise<{ available: boolean; version?: string }>;
  getOsPlatform(): Promise<string>;
}

interface TauriWindowLike {
  __TAURI_INTERNALS__?: unknown;
  __TAURI__?: unknown;
  isTauri?: boolean;
}

const WEB_MEMORY_STORE = new Map<string, string>();
const KEYSTORE_STORAGE_PREFIX = 'monika_keystore_v1:';

function assertSafeExternalHttpUrl(rawUrl: string): URL {
  const parsed = new URL(rawUrl);
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    throw new Error(`Refusing to open unsafe URL protocol: ${parsed.protocol}`);
  }
  return parsed;
}

/**
 * Detect Tailscale WireGuard CGNAT (`http://100.64.0.0/10`) or Tailscale IPv6 (`http://[fd7a:115c:a1e0::]/48`).
 * On Android WebView (`https://appassets.androidplatform.net`), these MUST go through Rust `pinned_fetch`
 * to avoid Mixed-Content / `usesCleartextTraffic="false"` blocks while keeping WebView cleartext disabled.
 */
export function isTailscaleWireguardUrl(rawUrl: string): boolean {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return false;
  }
  if (parsed.protocol !== 'http:') return false;
  const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (host.startsWith('fd7a:115c:a1e0:')) return true;
  const ipv4Match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!ipv4Match) return false;
  return Number(ipv4Match[1]) === 100 && (Number(ipv4Match[2]) & 0xc0) === 64;
}

export function shouldUseNativeTransport(rawUrl: string, certPinSha256?: string): boolean {
  return Boolean(certPinSha256?.trim()) || isTailscaleWireguardUrl(rawUrl);
}

function normalizeHeadersRecord(headers?: HeadersInit): Record<string, string> {
  if (!headers) return {};
  if (headers instanceof Headers) {
    const out: Record<string, string> = {};
    headers.forEach((value, key) => {
      out[key] = value;
    });
    return out;
  }
  if (Array.isArray(headers)) {
    const out: Record<string, string> = {};
    for (const [k, v] of headers) {
      out[k] = v;
    }
    return out;
  }
  return { ...headers };
}

function inferExtension(filename: string): string | null {
  const idx = filename.lastIndexOf('.');
  if (idx <= 0 || idx === filename.length - 1) return null;
  return filename.slice(idx + 1).toLowerCase();
}

export function detectNativePlatform(osHint?: string): NativePlatform {
  if (typeof window === 'undefined') return 'web';
  const win = window as unknown as TauriWindowLike;
  const gbl = globalThis as unknown as TauriWindowLike;
  const isTauriEnv = Boolean(win.__TAURI_INTERNALS__ || win.__TAURI__ || gbl.isTauri);
  if (!isTauriEnv) return 'web';

  const normalizedOs = (osHint || '').trim().toLowerCase();
  if (normalizedOs === 'android') return 'tauri-android';
  if (normalizedOs === 'windows' || normalizedOs === 'linux' || normalizedOs === 'macos') {
    return 'tauri-windows';
  }
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent : '';
  return /android/i.test(ua) ? 'tauri-android' : 'tauri-windows';
}

export function createDefaultTauriRuntime(): TauriRuntimeDeps {
  return {
    async invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
      const { invoke } = await import('@tauri-apps/api/core');
      return invoke<T>(cmd, args);
    },
    async openUrl(url: string): Promise<void> {
      const { openUrl } = await import('@tauri-apps/plugin-opener');
      await openUrl(url);
    },
    async writeClipboard(text: string): Promise<void> {
      const { writeText } = await import('@tauri-apps/plugin-clipboard-manager');
      await writeText(text);
    },
    async saveDialog(options): Promise<string | null> {
      const { save } = await import('@tauri-apps/plugin-dialog');
      return save(options);
    },
    async writeTextFile(path: string, contents: string): Promise<void> {
      const { writeTextFile } = await import('@tauri-apps/plugin-fs');
      await writeTextFile(path, contents);
    },
    async writeBinaryFile(path: string, contents: Uint8Array): Promise<void> {
      const { writeFile } = await import('@tauri-apps/plugin-fs');
      await writeFile(path, contents);
    },
    async scanBarcode(): Promise<{ content?: string } | null> {
      const { scan, Format } = await import('@tauri-apps/plugin-barcode-scanner');
      return scan({ windowed: false, formats: [Format.QRCode] });
    },
    async authenticateBiometric(reason: string): Promise<boolean> {
      const { authenticate } = await import('@tauri-apps/plugin-biometric');
      await authenticate(reason, {
        allowDeviceCredential: true,
        confirmationRequired: true,
        title: 'Monika Remote',
      });
      return true;
    },
    async checkUpdate(): Promise<{ available: boolean; version?: string }> {
      const { check } = await import('@tauri-apps/plugin-updater');
      const update = await check();
      return update ? { available: true, version: update.version } : { available: false };
    },
    async getOsPlatform(): Promise<string> {
      const { platform } = await import('@tauri-apps/plugin-os');
      return platform();
    },
  };
}

export function createWebAdapter(): NativeBridgeAdapter {
  const saveWebFile = (filename: string, mimeType: string, data: Uint8Array | string): void => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    const blobPart: BlobPart = typeof data === 'string' ? data : new Uint8Array(data);
    const blob = new Blob([blobPart], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    URL.revokeObjectURL(url);
  };

  return {
    getPlatform: () => 'web',

    async secureStoreGet(key: string): Promise<string | null> {
      const memVal = WEB_MEMORY_STORE.get(key);
      if (memVal !== undefined) return memVal;
      if (typeof window === 'undefined') return null;
      try {
        return window.sessionStorage.getItem(`${KEYSTORE_STORAGE_PREFIX}${key}`);
      } catch {
        return null;
      }
    },

    async secureStoreSet(key: string, value: string): Promise<void> {
      WEB_MEMORY_STORE.set(key, value);
      if (typeof window === 'undefined') return;
      try {
        window.sessionStorage.setItem(`${KEYSTORE_STORAGE_PREFIX}${key}`, value);
      } catch {
        // sessionStorage blocked
      }
    },

    async secureStoreDelete(key: string): Promise<void> {
      WEB_MEMORY_STORE.delete(key);
      if (typeof window === 'undefined') return;
      try {
        window.sessionStorage.removeItem(`${KEYSTORE_STORAGE_PREFIX}${key}`);
      } catch {
        // sessionStorage blocked
      }
    },

    async getLocalEngineBootstrap(): Promise<LocalEngineBootstrap | null> {
      return null;
    },

    async pinnedFetch(url: string, init?: PinnedFetchInit): Promise<Response> {
      const { certPinSha256: _ignoredPin, ...fetchInit } = init ?? {};
      return fetch(url, fetchInit);
    },

    async openExternalUrl(url: string): Promise<void> {
      const parsed = assertSafeExternalHttpUrl(url);
      if (typeof window !== 'undefined') {
        window.open(parsed.toString(), '_blank', 'noopener,noreferrer');
      }
    },

    async saveOrShareFile(filename: string, mimeType: string, data: Uint8Array | string): Promise<void> {
      saveWebFile(filename, mimeType, data);
    },

    async copyToClipboard(text: string): Promise<void> {
      await navigator.clipboard.writeText(text);
    },

    async scanQrCode(): Promise<string | null> {
      return null;
    },

    async authenticateBiometric(_reason: string): Promise<boolean> {
      return false;
    },

    async checkForUpdate(): Promise<{ available: boolean; version?: string }> {
      return { available: false };
    },

    async probeFailoverEndpoints(): Promise<string | null> {
      return null;
    },

    async checkNativeSessionLock(): Promise<NativeSessionLockState> {
      return { locked: false, elapsedMs: 0 };
    },

    async syncNativeSessionLock(): Promise<void> {
      // no-op on web
    },

    async sendLocalNotification(): Promise<void> {
      // no-op on web
    },
  };
}

export function createTauriAdapter(
  platformName: Exclude<NativePlatform, 'web'>,
  runtime: TauriRuntimeDeps = createDefaultTauriRuntime(),
): NativeBridgeAdapter {
  let detectedPlatform: Exclude<NativePlatform, 'web'> = platformName;

  void runtime
    .getOsPlatform()
    .then((osName) => {
      if (osName.toLowerCase() === 'android') {
        detectedPlatform = 'tauri-android';
      }
    })
    .catch(() => {
      // keep initial platform fallback
    });

  return {
    getPlatform: () => detectedPlatform,

    async secureStoreGet(key: string): Promise<string | null> {
      try {
        const val = await runtime.invoke<string | null>('keystore_get', { key });
        return typeof val === 'string' && val.length > 0 ? val : null;
      } catch {
        return null;
      }
    },

    async secureStoreSet(key: string, value: string): Promise<void> {
      await runtime.invoke<void>('keystore_set', { key, value });
    },

    async secureStoreDelete(key: string): Promise<void> {
      await runtime.invoke<void>('keystore_delete', { key });
    },

    async getLocalEngineBootstrap(): Promise<LocalEngineBootstrap | null> {
      if (detectedPlatform === 'tauri-android') return null;
      try {
        const res = await runtime.invoke<LocalEngineBootstrap | null>('get_local_engine_bootstrap');
        if (res && res.baseUrl && res.localApiKey && res.nodeId) {
          return res;
        }
        return null;
      } catch {
        return null;
      }
    },

    async pinnedFetch(url: string, init?: PinnedFetchInit): Promise<Response> {
      const pin = init?.certPinSha256?.trim();
      if (!shouldUseNativeTransport(url, pin)) {
        const { certPinSha256: _unused, ...plainInit } = init ?? {};
        return fetch(url, plainInit);
      }

      if (init?.signal?.aborted) {
        throw new DOMException('The operation was aborted.', 'AbortError');
      }

      const headers = normalizeHeadersRecord(init?.headers);
      const body = typeof init?.body === 'string' ? init.body : undefined;
      const invokePromise = runtime.invoke<PinnedFetchInvokeResponse>('pinned_fetch', {
        url,
        method: init?.method ?? 'GET',
        headers,
        body,
        certPinSha256: pin || undefined,
      });

      let abortHandler: (() => void) | undefined;
      const racePromise = init?.signal
        ? new Promise<PinnedFetchInvokeResponse>((resolve, reject) => {
            abortHandler = () => reject(new DOMException('The operation was aborted.', 'AbortError'));
            init.signal!.addEventListener('abort', abortHandler, { once: true });
            invokePromise.then(resolve, reject);
          })
        : invokePromise;

      try {
        const res = await racePromise;
        return new Response(res.body ?? '', {
          status: res.status,
          headers: res.headers ?? {},
        });
      } finally {
        if (init?.signal && abortHandler) {
          init.signal.removeEventListener('abort', abortHandler);
        }
      }
    },

    async openExternalUrl(url: string): Promise<void> {
      const parsed = assertSafeExternalHttpUrl(url);
      await runtime.openUrl(parsed.toString());
    },

    async saveOrShareFile(filename: string, mimeType: string, data: Uint8Array | string): Promise<void> {
      if (detectedPlatform === 'tauri-android') {
        const textData =
          typeof data === 'string'
            ? data
            : new TextDecoder('utf-8').decode(data);
        await runtime.invoke<void>('share_or_save_file', {
          filename,
          mimeType,
          content: textData,
        });
        return;
      }

      const ext = inferExtension(filename);
      const path = await runtime.saveDialog({
        defaultPath: filename,
        filters: ext ? [{ name: ext.toUpperCase(), extensions: [ext] }] : undefined,
      });
      if (!path) return;
      if (typeof data === 'string') {
        await runtime.writeTextFile(path, data);
      } else {
        await runtime.writeBinaryFile(path, data);
      }
    },

    async copyToClipboard(text: string): Promise<void> {
      await runtime.writeClipboard(text);
    },

    async scanQrCode(): Promise<string | null> {
      if (detectedPlatform !== 'tauri-android') return null;
      try {
        const scanned = await runtime.scanBarcode();
        return scanned?.content?.trim() || null;
      } catch {
        return null;
      }
    },

    async authenticateBiometric(reason: string): Promise<boolean> {
      if (detectedPlatform !== 'tauri-android') return false;
      try {
        return await runtime.authenticateBiometric(reason);
      } catch {
        return false;
      }
    },

    async checkForUpdate(): Promise<{ available: boolean; version?: string }> {
      if (detectedPlatform === 'tauri-android') {
        return { available: false };
      }
      try {
        return await runtime.checkUpdate();
      } catch {
        return { available: false };
      }
    },

    async probeFailoverEndpoints(
      endpoints: string[],
      certPinSha256?: string,
      networkPreference: 'auto' | 'wifi' | 'cellular' | 'vpn' = 'auto',
    ): Promise<string | null> {
      if (endpoints.length === 0) return null;
      try {
        const res = await runtime.invoke<FailoverProbeInvokeResponse>('mobile_probe_failover', {
          endpoints,
          certPinSha256: certPinSha256?.trim() || undefined,
          networkPreference,
        });
        return typeof res?.healthyEndpoint === 'string' && res.healthyEndpoint.length > 0
          ? res.healthyEndpoint
          : null;
      } catch {
        return null;
      }
    },

    async checkNativeSessionLock(): Promise<NativeSessionLockState> {
      if (detectedPlatform !== 'tauri-android') {
        return { locked: false, elapsedMs: 0 };
      }
      try {
        const res = await runtime.invoke<NativeSessionLockState>('mobile_check_session_lock');
        return {
          locked: Boolean(res?.locked),
          elapsedMs: typeof res?.elapsedMs === 'number' ? res.elapsedMs : 0,
        };
      } catch {
        return { locked: false, elapsedMs: 0 };
      }
    },

    async syncNativeSessionLock(locked: boolean): Promise<void> {
      if (detectedPlatform !== 'tauri-android') return;
      try {
        if (locked) {
          await runtime.invoke('mobile_lock_session');
        } else {
          await runtime.invoke('mobile_unlock_session', { verified: true });
        }
      } catch {
        // non-fatal sync error; UI lock state remains authoritative
      }
    },

    async sendLocalNotification(payload: LocalNotificationRequest): Promise<void> {
      try {
        await runtime.invoke('mobile_send_local_notification', {
          channelId: payload.channelId,
          title: payload.title,
          body: payload.body,
        });
      } catch {
        // non-fatal notification failure
      }
    },
  };
}

export function createNativeBridge(adapter?: NativeBridgeAdapter): NativeBridgeAdapter {
  if (adapter) return adapter;
  const platform = detectNativePlatform();
  if (platform === 'web') {
    return createWebAdapter();
  }
  return createTauriAdapter(platform);
}

let activeBridge: NativeBridgeAdapter | null = null;

export function getNativeBridge(): NativeBridgeAdapter {
  if (!activeBridge) {
    activeBridge = createNativeBridge();
  }
  return activeBridge;
}

export function setNativeBridge(adapter: NativeBridgeAdapter): void {
  activeBridge = adapter;
}

export function resetNativeBridge(): void {
  activeBridge = null;
  WEB_MEMORY_STORE.clear();
}

export function installGlobalWebViewInterceptors(bridge: NativeBridgeAdapter): () => void {
  if (typeof document === 'undefined') {
    return () => {};
  }

  const handleDocumentClick = (event: MouseEvent): void => {
    const target = event.target as Element | null;
    const anchor = target?.closest?.('a[href]') as HTMLAnchorElement | null;
    if (!anchor) return;
    if (anchor.getAttribute('target') !== '_blank') return;

    const rawHref = (anchor.getAttribute('href') as string).trim();
    if (!rawHref) return;

    let parsed: URL;
    try {
      parsed = new URL(rawHref, window.location.origin);
    } catch {
      event.preventDefault();
      return;
    }

    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      event.preventDefault();
      return;
    }

    if (bridge.getPlatform() !== 'web') {
      event.preventDefault();
      void bridge.openExternalUrl(parsed.toString()).catch(() => {});
    }
  };

  document.addEventListener('click', handleDocumentClick, true);
  return () => {
    document.removeEventListener('click', handleDocumentClick, true);
  };
}
