export type NativePlatform = 'web' | 'tauri-windows' | 'tauri-android';

export interface LocalEngineBootstrap {
  baseUrl: string;
  localApiKey: string;
  nodeId: string;
}

export interface SupervisorStatusSnapshot {
  monikaHome: string;
  deploymentMode: 'local' | 'vps' | 'remote_only';
  installationTier: 'trial' | 'full';
  nodeId?: string | null;
  engine: {
    status: 'stopped' | 'starting' | 'running' | 'degraded_restarting' | 'failed_circuit_open';
    port?: number | null;
    pid?: number | null;
    restartCountInWindow: number;
    lastError?: string | null;
  };
  postgres: {
    status: 'stopped' | 'disabled_trial' | 'starting' | 'running' | 'failed';
    port?: number | null;
    usedRestrictedToken: boolean;
    lastError?: string | null;
  };
  tunnel: {
    networkProfile: string;
    lanTlsRunning: boolean;
    lanTlsAddr?: string | null;
    cloudflaredRunning: boolean;
    mdnsActive: boolean;
    tailscale: {
      installed: boolean;
      connected: boolean;
      ip?: string | null;
      httpsUrl?: string | null;
    };
    lastError?: string | null;
  };
  lastError?: string | null;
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

export type QrScanOutcome =
  | { status: 'ok'; content: string }
  | { status: 'denied'; message: string }
  | { status: 'cancelled'; message: string }
  | { status: 'unavailable'; message: string }
  | { status: 'empty'; message: string };

export interface PinnedWsEventPayload {
  id: number;
  kind: 'open' | 'message' | 'close' | 'error';
  data?: string | null;
  code?: number | null;
  reason?: string | null;
}

export interface NativeBridgeAdapter {
  getPlatform(): NativePlatform;
  secureStoreGet(key: string): Promise<string | null>;
  secureStoreSet(key: string, value: string): Promise<void>;
  secureStoreDelete(key: string): Promise<void>;
  getLocalEngineBootstrap(): Promise<LocalEngineBootstrap | null>;
  getSupervisorStatus?(): Promise<SupervisorStatusSnapshot | null>;
  restartLocalSupervisors?(): Promise<SupervisorStatusSnapshot | null>;
  openLogsDirectory?(): Promise<string | null>;
  prepareForUpdate?(): Promise<void>;
  subscribeTauriEvent?<T = unknown>(eventName: string, handler: (payload: T) => void): Promise<() => void>;
  pinnedFetch(url: string, init?: PinnedFetchInit): Promise<Response>;
  createPinnedWebSocket?(url: string, certPinSha256?: string): WebSocket;
  openExternalUrl(url: string): Promise<void>;
  saveOrShareFile(filename: string, mimeType: string, data: Uint8Array | string): Promise<void>;
  copyToClipboard(text: string): Promise<void>;
  scanQrCode(): Promise<string | null>;
  scanQrCodeDetailed?(options?: { windowed?: boolean }): Promise<QrScanOutcome>;
  cancelQrScan?(): Promise<void>;
  openCameraSettings?(): Promise<void>;
  ensureNotificationPermission?(): Promise<boolean>;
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
  scanBarcode(options?: { windowed?: boolean }): Promise<{ content?: string } | null>;
  checkBarcodePermission?(): Promise<string>;
  requestBarcodePermission?(): Promise<string>;
  cancelBarcode?(): Promise<void>;
  openBarcodeSettings?(): Promise<void>;
  authenticateBiometric(reason: string): Promise<boolean>;
  checkUpdate(): Promise<{ available: boolean; version?: string }>;
  getOsPlatform(): Promise<string>;
  isNotificationPermissionGranted?(): Promise<boolean>;
  requestNotificationPermission?(): Promise<string>;
  listenEvent?<T>(eventName: string, handler: (payload: T) => void): Promise<() => void>;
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
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'ws:') return false;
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

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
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
    async scanBarcode(options?: { windowed?: boolean }): Promise<{ content?: string } | null> {
      const { scan, Format } = await import('@tauri-apps/plugin-barcode-scanner');
      return scan({ windowed: Boolean(options?.windowed), formats: [Format.QRCode] });
    },
    async checkBarcodePermission(): Promise<string> {
      const { checkPermissions } = await import('@tauri-apps/plugin-barcode-scanner');
      return checkPermissions();
    },
    async requestBarcodePermission(): Promise<string> {
      const { requestPermissions } = await import('@tauri-apps/plugin-barcode-scanner');
      return requestPermissions();
    },
    async cancelBarcode(): Promise<void> {
      const { cancel } = await import('@tauri-apps/plugin-barcode-scanner');
      await cancel();
    },
    async openBarcodeSettings(): Promise<void> {
      const { openAppSettings } = await import('@tauri-apps/plugin-barcode-scanner');
      await openAppSettings();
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
    async isNotificationPermissionGranted(): Promise<boolean> {
      const { isPermissionGranted } = await import('@tauri-apps/plugin-notification');
      return isPermissionGranted();
    },
    async requestNotificationPermission(): Promise<string> {
      const { requestPermission } = await import('@tauri-apps/plugin-notification');
      return requestPermission();
    },
    async listenEvent<T>(eventName: string, handler: (payload: T) => void): Promise<() => void> {
      const { listen } = await import('@tauri-apps/api/event');
      return listen<T>(eventName, (ev) => handler(ev.payload));
    },
  };
}

class PinnedWebSocketClient {
  readonly CONNECTING = 0;
  readonly OPEN = 1;
  readonly CLOSING = 2;
  readonly CLOSED = 3;

  readonly url: string;
  readyState = 0;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;

  private sessionId: number | null = null;
  private closedRequested = false;
  private unlisten: (() => void) | null = null;

  constructor(
    private readonly runtime: TauriRuntimeDeps,
    url: string,
    certPinSha256?: string,
  ) {
    this.url = url;
    void this.init(certPinSha256);
  }

  private async init(certPinSha256?: string): Promise<void> {
    if (this.runtime.listenEvent) {
      try {
        this.unlisten = await this.runtime.listenEvent<PinnedWsEventPayload>(
          'monika://ws-event',
          (payload) => this.handleNativeEvent(payload),
        );
      } catch {
        // continue without listener fallback
      }
    }

    try {
      const id = await this.runtime.invoke<number>('pinned_ws_connect', {
        url: this.url,
        certPinSha256: certPinSha256?.trim() || undefined,
      });
      this.sessionId = id;
      if (this.closedRequested) {
        void Promise.resolve(this.runtime.invoke('pinned_ws_close', { id })).catch(() => {});
        return;
      }
      this.readyState = this.OPEN;
      this.onopen?.(new Event('open'));
    } catch {
      if (this.closedRequested) return;
      this.readyState = this.CLOSED;
      this.cleanupListener();
      this.onerror?.(new Event('error'));
      this.onclose?.(new CloseEvent('close', { code: 1006, reason: 'Pinned WebSocket connect failed' }));
    }
  }

  private handleNativeEvent(payload: PinnedWsEventPayload): void {
    if (this.sessionId === null || payload.id !== this.sessionId) return;
    if (payload.kind === 'message') {
      this.onmessage?.(new MessageEvent('message', { data: payload.data ?? '' }));
      return;
    }
    if (payload.kind === 'error') {
      this.onerror?.(new Event('error'));
      return;
    }
    if (payload.kind === 'close' && this.readyState !== this.CLOSED) {
      this.readyState = this.CLOSED;
      this.cleanupListener();
      this.onclose?.(
        new CloseEvent('close', {
          code: payload.code ?? 1000,
          reason: payload.reason ?? '',
        }),
      );
    }
  }

  private cleanupListener(): void {
    const fn = this.unlisten;
    this.unlisten = null;
    fn?.();
  }

  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
    if (this.readyState !== this.OPEN || this.sessionId === null) return;
    const text = typeof data === 'string' ? data : String(data);
    void Promise.resolve(this.runtime.invoke('pinned_ws_send', { id: this.sessionId, data: text })).catch(() => {});
  }

  close(code = 1000, reason = ''): void {
    if (this.readyState >= this.CLOSING) return;
    this.closedRequested = true;
    this.readyState = this.CLOSED;
    this.cleanupListener();
    if (this.sessionId !== null) {
      const id = this.sessionId;
      this.sessionId = null;
      void Promise.resolve(this.runtime.invoke('pinned_ws_close', { id })).catch(() => {});
    }
    this.onclose?.(new CloseEvent('close', { code, reason }));
  }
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

  const runQrScanDetailed = async (options?: { windowed?: boolean }): Promise<QrScanOutcome> => {
    if (detectedPlatform !== 'tauri-android') {
      return {
        status: 'unavailable',
        message: 'QR scanner unavailable on desktop/browser. Paste the monika://pair URI or enter OTP below.',
      };
    }

    try {
      if (runtime.checkBarcodePermission && runtime.requestBarcodePermission) {
        let perm = await runtime.checkBarcodePermission();
        if (perm !== 'granted') {
          perm = await runtime.requestBarcodePermission();
        }
        if (perm !== 'granted') {
          return {
            status: 'denied',
            message: 'Izin kamera diperlukan untuk memindai QR. Aktifkan izin kamera di Pengaturan Aplikasi.',
          };
        }
      }

      const scanned = await runtime.scanBarcode(options);
      const clean = scanned?.content?.trim();
      if (!clean) {
        return { status: 'empty', message: 'QR code tidak terbaca atau kosong.' };
      }
      return { status: 'ok', content: clean };
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (/cancel/i.test(msg)) {
        return { status: 'cancelled', message: 'Pemindaian QR dibatalkan.' };
      }
      if (/permission/i.test(msg)) {
        return {
          status: 'denied',
          message: 'Izin kamera ditolak. Buka Pengaturan untuk mengizinkan kamera.',
        };
      }
      return {
        status: 'unavailable',
        message: msg || 'Gagal mengaktifkan kamera scanner.',
      };
    }
  };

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

    async getSupervisorStatus(): Promise<SupervisorStatusSnapshot | null> {
      if (detectedPlatform === 'tauri-android') return null;
      try {
        return await runtime.invoke<SupervisorStatusSnapshot>('get_supervisor_status');
      } catch {
        return null;
      }
    },

    async restartLocalSupervisors(): Promise<SupervisorStatusSnapshot | null> {
      if (detectedPlatform === 'tauri-android') return null;
      return runtime.invoke<SupervisorStatusSnapshot>('restart_local_supervisors');
    },

    async openLogsDirectory(): Promise<string | null> {
      if (detectedPlatform === 'tauri-android') return null;
      return runtime.invoke<string>('open_logs_dir');
    },

    async prepareForUpdate(): Promise<void> {
      if (detectedPlatform === 'tauri-android') return;
      await runtime.invoke<void>('prepare_for_update');
    },

    async subscribeTauriEvent<T = unknown>(
      eventName: string,
      handler: (payload: T) => void,
    ): Promise<() => void> {
      if (!runtime.listenEvent) {
        return () => {};
      }
      return runtime.listenEvent<T>(eventName, handler);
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
      let body: string | undefined;
      let bodyBase64: string | undefined;

      if (typeof init?.body === 'string') {
        body = init.body;
      } else if (typeof FormData !== 'undefined' && init?.body instanceof FormData) {
        const serialized = new Response(init.body);
        const ct = serialized.headers.get('content-type');
        if (ct) {
          headers['Content-Type'] = ct;
        }
        const buf = new Uint8Array(await serialized.arrayBuffer());
        bodyBase64 = bytesToBase64(buf);
      }

      const invokePromise = runtime.invoke<PinnedFetchInvokeResponse>('pinned_fetch', {
        url,
        method: init?.method ?? 'GET',
        headers,
        body,
        bodyBase64,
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

    createPinnedWebSocket(url: string, certPinSha256?: string): WebSocket {
      return new PinnedWebSocketClient(runtime, url, certPinSha256) as unknown as WebSocket;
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

    async scanQrCode(): Promise<string | null> {
      const outcome = await runQrScanDetailed({ windowed: false });
      return outcome.status === 'ok' ? outcome.content : null;
    },

    async scanQrCodeDetailed(options?: { windowed?: boolean }): Promise<QrScanOutcome> {
      return runQrScanDetailed(options);
    },

    async cancelQrScan(): Promise<void> {
      if (detectedPlatform !== 'tauri-android' || !runtime.cancelBarcode) return;
      try {
        await runtime.cancelBarcode();
      } catch {
        // ignore if no scan active
      }
    },

    async openCameraSettings(): Promise<void> {
      if (detectedPlatform !== 'tauri-android' || !runtime.openBarcodeSettings) return;
      await runtime.openBarcodeSettings();
    },

    async ensureNotificationPermission(): Promise<boolean> {
      if (detectedPlatform !== 'tauri-android') return true;
      if (!runtime.isNotificationPermissionGranted || !runtime.requestNotificationPermission) {
        return true;
      }
      try {
        const granted = await runtime.isNotificationPermissionGranted();
        if (granted) return true;
        const next = await runtime.requestNotificationPermission();
        return next === 'granted';
      } catch {
        return false;
      }
    },

    async copyToClipboard(text: string): Promise<void> {
      await runtime.writeClipboard(text);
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
        if (detectedPlatform === 'tauri-android' && runtime.isNotificationPermissionGranted) {
          const granted = await runtime.isNotificationPermissionGranted();
          if (!granted && runtime.requestNotificationPermission) {
            const next = await runtime.requestNotificationPermission();
            if (next !== 'granted') return;
          }
        }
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

export function openNativeAwareWebSocket(url: string, certPinSha256?: string): WebSocket {
  const bridge = getNativeBridge();
  const httpEquiv = url.replace(/^wss:/i, 'https:').replace(/^ws:/i, 'http:');
  if (
    bridge.getPlatform() !== 'web' &&
    shouldUseNativeTransport(httpEquiv, certPinSha256) &&
    bridge.createPinnedWebSocket
  ) {
    return bridge.createPinnedWebSocket(url, certPinSha256);
  }
  return new WebSocket(url);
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
