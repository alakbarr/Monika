import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createDefaultTauriRuntime,
  createNativeBridge,
  createTauriAdapter,
  createWebAdapter,
  detectNativePlatform,
  getNativeBridge,
  installGlobalWebViewInterceptors,
  isTailscaleWireguardUrl,
  openNativeAwareWebSocket,
  resetNativeBridge,
  setNativeBridge,
  shouldUseNativeTransport,
  type TauriRuntimeDeps,
} from '../nativeBridge';

function clearTauriWindowFlags(): void {
  const win = window as unknown as Record<string, unknown>;
  const gbl = globalThis as unknown as Record<string, unknown>;
  delete win.__TAURI_INTERNALS__;
  delete win.__TAURI__;
  delete gbl.isTauri;
}

describe('nativeBridge', () => {
  const origUserAgent = navigator.userAgent;

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    clearTauriWindowFlags();
    resetNativeBridge();
    sessionStorage.clear();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearTauriWindowFlags();
    resetNativeBridge();
    Object.defineProperty(navigator, 'userAgent', {
      configurable: true,
      value: origUserAgent,
    });
  });

  it('detectNativePlatform distinguishes web, tauri-windows, tauri-android, and SSR', () => {
    expect(detectNativePlatform()).toBe('web');

    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    expect(detectNativePlatform('android')).toBe('tauri-android');
    expect(detectNativePlatform('windows')).toBe('tauri-windows');
    expect(detectNativePlatform('linux')).toBe('tauri-windows');

    Object.defineProperty(navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (Linux; Android 14)',
    });
    expect(detectNativePlatform()).toBe('tauri-android');

    Object.defineProperty(navigator, 'userAgent', {
      configurable: true,
      value: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
    });
    expect(detectNativePlatform()).toBe('tauri-windows');

    const origNav = globalThis.navigator;
    vi.stubGlobal('navigator', undefined);
    try {
      expect(detectNativePlatform()).toBe('tauri-windows');
    } finally {
      vi.stubGlobal('navigator', origNav);
    }

    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      expect(detectNativePlatform()).toBe('web');
    } finally {
      vi.stubGlobal('window', origWin);
    }
  });

  it('manages singleton DI bridge lifecycle and auto-detection', () => {
    const webBridge = getNativeBridge();
    expect(webBridge.getPlatform()).toBe('web');

    const customAdapter = {
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android' as const,
    };
    const wrapped = createNativeBridge(customAdapter);
    expect(wrapped.getPlatform()).toBe('tauri-android');

    setNativeBridge(customAdapter);
    expect(getNativeBridge().getPlatform()).toBe('tauri-android');

    resetNativeBridge();
    (globalThis as unknown as Record<string, unknown>).isTauri = true;
    const tauriAuto = createNativeBridge();
    expect(tauriAuto.getPlatform()).toBe('tauri-windows');
  });

  it('createWebAdapter covers storage, pinnedFetch, URL safety, file download, clipboard, and SSR fallbacks', async () => {
    const bridge = createWebAdapter();
    expect(bridge.getPlatform()).toBe('web');
    await expect(bridge.getLocalEngineBootstrap()).resolves.toBeNull();
    await expect(bridge.scanQrCode()).resolves.toBeNull();
    await expect(bridge.authenticateBiometric('Approve order')).resolves.toBe(false);
    await expect(bridge.checkForUpdate()).resolves.toEqual({ available: false });

    // Keystore: memory + sessionStorage + delete
    expect(await bridge.secureStoreGet('k1')).toBeNull();
    sessionStorage.setItem('monika_keystore_v1:k_sess', 'from-session');
    expect(await bridge.secureStoreGet('k_sess')).toBe('from-session');
    await bridge.secureStoreSet('k1', 'secret-val');
    expect(await bridge.secureStoreGet('k1')).toBe('secret-val');
    await bridge.secureStoreDelete('k1');
    expect(await bridge.secureStoreGet('k1')).toBeNull();

    // Storage exceptions are swallowed safely
    const getSpy = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const setSpy = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const remSpy = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    expect(await bridge.secureStoreGet('missing-k')).toBeNull();
    await expect(bridge.secureStoreSet('k2', 'mem-only')).resolves.toBeUndefined();
    expect(await bridge.secureStoreGet('k2')).toBe('mem-only');
    await expect(bridge.secureStoreDelete('k2')).resolves.toBeUndefined();
    getSpy.mockRestore();
    setSpy.mockRestore();
    remSpy.mockRestore();

    // pinnedFetch strips certPinSha256 and delegates to fetch
    const fetchMock = vi.fn().mockResolvedValue(new Response('ok', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    const resp = await bridge.pinnedFetch('https://vps.example/api/v1/ping', {
      method: 'GET',
      certPinSha256: 'abc123',
    });
    expect(resp.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledWith('https://vps.example/api/v1/ping', { method: 'GET' });
    await bridge.pinnedFetch('https://vps.example/api/v1/ping');

    // openExternalUrl
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
    await bridge.openExternalUrl('https://aistudio.google.com/apikey');
    expect(openSpy).toHaveBeenCalledWith('https://aistudio.google.com/apikey', '_blank', 'noopener,noreferrer');
    await expect(bridge.openExternalUrl('javascript:alert(1)')).rejects.toThrow(/unsafe url protocol/i);

    // saveOrShareFile (string + Uint8Array)
    const createUrlMock = vi.fn(() => 'blob:web-file');
    const revokeUrlMock = vi.fn();
    URL.createObjectURL = createUrlMock;
    URL.revokeObjectURL = revokeUrlMock;
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    await bridge.saveOrShareFile('report.csv', 'text/csv', 'a,b\n1,2\n');
    await bridge.saveOrShareFile('bin.dat', 'application/octet-stream', new Uint8Array([1, 2, 3]));
    expect(createUrlMock).toHaveBeenCalledTimes(2);
    expect(clickSpy).toHaveBeenCalledTimes(2);
    expect(revokeUrlMock).toHaveBeenCalledTimes(2);

    // clipboard
    const writeTextMock = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextMock },
    });
    await bridge.copyToClipboard('copied text');
    expect(writeTextMock).toHaveBeenCalledWith('copied text');

    // SSR guards
    const origWin = globalThis.window;
    vi.stubGlobal('window', undefined);
    try {
      expect(await bridge.secureStoreGet('ssr-miss')).toBeNull();
      await bridge.secureStoreSet('ssr-k', 'v');
      await bridge.secureStoreDelete('ssr-k');
      await bridge.openExternalUrl('http://127.0.0.1:8000');
      await bridge.saveOrShareFile('ssr.txt', 'text/plain', 'hi');
    } finally {
      vi.stubGlobal('window', origWin);
    }
  });

  it('createTauriAdapter handles DPAPI, Android upgrade, pinnedFetch + abort, files, QR, biometric, and updates', async () => {
    const runtime: TauriRuntimeDeps = {
      invoke: vi.fn(),
      openUrl: vi.fn().mockResolvedValue(undefined),
      writeClipboard: vi.fn().mockResolvedValue(undefined),
      saveDialog: vi.fn().mockResolvedValue('C:\\Users\\Owner\\report.csv'),
      writeTextFile: vi.fn().mockResolvedValue(undefined),
      writeBinaryFile: vi.fn().mockResolvedValue(undefined),
      scanBarcode: vi.fn().mockResolvedValue({ content: '  monika://pair?c=ABCD-EFGH  ' }),
      authenticateBiometric: vi.fn().mockResolvedValue(true),
      checkUpdate: vi.fn().mockResolvedValue({ available: true, version: '2.1.0' }),
      getOsPlatform: vi.fn().mockResolvedValue('windows'),
    };
    const invokeMock = runtime.invoke as ReturnType<typeof vi.fn>;

    const winBridge = createTauriAdapter('tauri-windows', runtime);
    await Promise.resolve();
    expect(winBridge.getPlatform()).toBe('tauri-windows');

    // Keystore
    invokeMock.mockResolvedValueOnce('dpapi-secret');
    expect(await winBridge.secureStoreGet('tok')).toBe('dpapi-secret');
    invokeMock.mockResolvedValueOnce('');
    expect(await winBridge.secureStoreGet('empty')).toBeNull();
    invokeMock.mockRejectedValueOnce(new Error('credman err'));
    expect(await winBridge.secureStoreGet('err')).toBeNull();
    await winBridge.secureStoreSet('tok', 'v1');
    await winBridge.secureStoreDelete('tok');

    // Bootstrap
    invokeMock.mockResolvedValueOnce({
      baseUrl: 'http://127.0.0.1:8000',
      localApiKey: 'local-key',
      nodeId: 'nd_local123456',
    });
    expect(await winBridge.getLocalEngineBootstrap()).toEqual({
      baseUrl: 'http://127.0.0.1:8000',
      localApiKey: 'local-key',
      nodeId: 'nd_local123456',
    });
    invokeMock.mockResolvedValueOnce({ baseUrl: '' });
    expect(await winBridge.getLocalEngineBootstrap()).toBeNull();
    invokeMock.mockRejectedValueOnce(new Error('no engine'));
    expect(await winBridge.getLocalEngineBootstrap()).toBeNull();

    // pinnedFetch fallback without pin
    const fetchMock = vi.fn().mockResolvedValue(new Response('plain', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    expect((await winBridge.pinnedFetch('http://127.0.0.1:8000/api/v1/ping')).status).toBe(200);

    // pinnedFetch with pin + Headers/Array/Record + body fallback + AbortSignal
    invokeMock.mockResolvedValueOnce({ status: 201, headers: { 'x-node': 'nd_1' }, body: '{"ok":true}' });
    const pinResp1 = await winBridge.pinnedFetch('https://192.168.1.50:8443/api/v1/ping', {
      method: 'POST',
      headers: new Headers({ Authorization: 'Bearer mkd_1' }),
      body: '{"ping":1}',
      certPinSha256: 'pin-hash',
    });
    expect(pinResp1.status).toBe(201);

    invokeMock.mockResolvedValueOnce({ status: 200 });
    const ac = new AbortController();
    const pinResp2 = await winBridge.pinnedFetch('https://192.168.1.50:8443/api/v1/ping', {
      headers: [['X-Custom', '1']],
      certPinSha256: 'pin-hash',
      signal: ac.signal,
    });
    expect(pinResp2.status).toBe(200);

    invokeMock.mockResolvedValueOnce({ status: 202 });
    const pinResp3 = await winBridge.pinnedFetch('https://192.168.1.50:8443/api/v1/ping', {
      headers: { 'X-Plain': 'yes' },
      certPinSha256: 'pin-hash',
    });
    expect(pinResp3.status).toBe(202);

    // Pre-aborted signal fails closed
    const abortedCtrl = new AbortController();
    abortedCtrl.abort();
    await expect(
      winBridge.pinnedFetch('https://192.168.1.50:8443/api/v1/ping', {
        certPinSha256: 'pin-hash',
        signal: abortedCtrl.signal,
      }),
    ).rejects.toThrow(/aborted/i);

    // In-flight abort rejects cleanly
    const inFlightCtrl = new AbortController();
    invokeMock.mockImplementationOnce(() => new Promise(() => {}));
    const pendingPin = winBridge.pinnedFetch('https://192.168.1.50:8443/api/v1/ping', {
      certPinSha256: 'pin-hash',
      signal: inFlightCtrl.signal,
    });
    inFlightCtrl.abort();
    await expect(pendingPin).rejects.toThrow(/aborted/i);

    // openUrl, clipboard, desktop saveOrShareFile (text, binary, cancelled, no extension)
    await winBridge.openExternalUrl('https://monika.ai');
    expect(runtime.openUrl).toHaveBeenCalledWith('https://monika.ai/');
    await winBridge.copyToClipboard('hello');
    expect(runtime.writeClipboard).toHaveBeenCalledWith('hello');

    await winBridge.saveOrShareFile('trades.csv', 'text/csv', 'a,b');
    expect(runtime.writeTextFile).toHaveBeenCalledWith('C:\\Users\\Owner\\report.csv', 'a,b');
    await winBridge.saveOrShareFile('dump', 'application/octet-stream', new Uint8Array([9, 8]));
    expect(runtime.writeBinaryFile).toHaveBeenCalledWith('C:\\Users\\Owner\\report.csv', new Uint8Array([9, 8]));
    (runtime.saveDialog as ReturnType<typeof vi.fn>).mockResolvedValueOnce(null);
    await winBridge.saveOrShareFile('cancel.json', 'application/json', '{}');
    expect(runtime.writeTextFile).toHaveBeenCalledTimes(1);

    // Desktop does not use mobile QR/biometric, does check updater
    expect(await winBridge.scanQrCode()).toBeNull();
    expect(await winBridge.authenticateBiometric('reason')).toBe(false);
    expect(await winBridge.checkForUpdate()).toEqual({ available: true, version: '2.1.0' });
    (runtime.checkUpdate as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'));
    expect(await winBridge.checkForUpdate()).toEqual({ available: false });

    // Android bridge path + getOsPlatform returning 'android' & rejection branch
    (runtime.getOsPlatform as ReturnType<typeof vi.fn>).mockResolvedValueOnce('android');
    const androidBridge = createTauriAdapter('tauri-windows', runtime);
    await Promise.resolve();
    expect(androidBridge.getPlatform()).toBe('tauri-android');

    expect(await androidBridge.getLocalEngineBootstrap()).toBeNull();
    expect(await androidBridge.checkForUpdate()).toEqual({ available: false });

    invokeMock.mockResolvedValue(undefined);
    await androidBridge.saveOrShareFile('note.txt', 'text/plain', 'body');
    await androidBridge.saveOrShareFile('bytes.txt', 'text/plain', new Uint8Array([65, 66]));
    expect(invokeMock).toHaveBeenCalledWith('share_or_save_file', {
      filename: 'bytes.txt',
      mimeType: 'text/plain',
      content: 'AB',
    });

    expect(await androidBridge.scanQrCode()).toBe('monika://pair?c=ABCD-EFGH');
    (runtime.scanBarcode as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ content: '   ' });
    expect(await androidBridge.scanQrCode()).toBeNull();
    (runtime.scanBarcode as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('camera denied'));
    expect(await androidBridge.scanQrCode()).toBeNull();

    expect(await androidBridge.authenticateBiometric('Approve order')).toBe(true);
    (runtime.authenticateBiometric as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('cancelled'));
    expect(await androidBridge.authenticateBiometric('Approve order')).toBe(false);

    // getOsPlatform rejection preserves initial platform
    (runtime.getOsPlatform as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('os err'));
    const fallbackErrBridge = createTauriAdapter('tauri-windows', runtime);
    await Promise.resolve();
    expect(fallbackErrBridge.getPlatform()).toBe('tauri-windows');
  });

  it('createDefaultTauriRuntime delegates lazily to official Tauri plugins', async () => {
    const coreInvoke = vi.fn().mockResolvedValue('ok');
    const openUrl = vi.fn().mockResolvedValue(undefined);
    const writeText = vi.fn().mockResolvedValue(undefined);
    const save = vi.fn().mockResolvedValue('/tmp/out.txt');
    const writeTextFile = vi.fn().mockResolvedValue(undefined);
    const writeFile = vi.fn().mockResolvedValue(undefined);
    const scan = vi.fn().mockResolvedValue({ content: 'monika://pair?c=1234-5678' });
    const checkPermissions = vi.fn().mockResolvedValue('granted');
    const requestPermissions = vi.fn().mockResolvedValue('granted');
    const cancel = vi.fn().mockResolvedValue(undefined);
    const openAppSettings = vi.fn().mockResolvedValue(undefined);
    const authenticate = vi.fn().mockResolvedValue(undefined);
    const check = vi
      .fn()
      .mockResolvedValueOnce({ version: '3.0.0' })
      .mockResolvedValueOnce(null);
    const platform = vi.fn().mockResolvedValue('windows');
    const isPermissionGranted = vi.fn().mockResolvedValue(true);
    const requestPermission = vi.fn().mockResolvedValue('granted');
    const listen = vi.fn().mockImplementation(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
      cb({ payload: { ok: true } });
      return () => {};
    });

    vi.doMock('@tauri-apps/api/core', () => ({ invoke: coreInvoke }));
    vi.doMock('@tauri-apps/api/event', () => ({ listen }));
    vi.doMock('@tauri-apps/plugin-opener', () => ({ openUrl }));
    vi.doMock('@tauri-apps/plugin-clipboard-manager', () => ({ writeText }));
    vi.doMock('@tauri-apps/plugin-dialog', () => ({ save }));
    vi.doMock('@tauri-apps/plugin-fs', () => ({ writeTextFile, writeFile }));
    vi.doMock('@tauri-apps/plugin-barcode-scanner', () => ({
      scan,
      checkPermissions,
      requestPermissions,
      cancel,
      openAppSettings,
      Format: { QRCode: 'QR_CODE' },
    }));
    vi.doMock('@tauri-apps/plugin-biometric', () => ({ authenticate }));
    vi.doMock('@tauri-apps/plugin-updater', () => ({ check }));
    vi.doMock('@tauri-apps/plugin-os', () => ({ platform }));
    vi.doMock('@tauri-apps/plugin-notification', () => ({ isPermissionGranted, requestPermission }));

    const rt = createDefaultTauriRuntime();
    expect(await rt.invoke('cmd', { a: 1 })).toBe('ok');
    await rt.openUrl('https://monika.ai');
    await rt.writeClipboard('abc');
    expect(await rt.saveDialog({ defaultPath: 'a.txt' })).toBe('/tmp/out.txt');
    await rt.writeTextFile('/tmp/out.txt', 'hi');
    await rt.writeBinaryFile('/tmp/out.bin', new Uint8Array([1]));
    expect(await rt.scanBarcode({ windowed: true })).toEqual({ content: 'monika://pair?c=1234-5678' });
    expect(await rt.checkBarcodePermission?.()).toBe('granted');
    expect(await rt.requestBarcodePermission?.()).toBe('granted');
    await rt.cancelBarcode?.();
    await rt.openBarcodeSettings?.();
    expect(await rt.authenticateBiometric('verify')).toBe(true);
    expect(await rt.checkUpdate()).toEqual({ available: true, version: '3.0.0' });
    expect(await rt.checkUpdate()).toEqual({ available: false });
    expect(await rt.getOsPlatform()).toBe('windows');
    expect(await rt.isNotificationPermissionGranted?.()).toBe(true);
    expect(await rt.requestNotificationPermission?.()).toBe('granted');
    const handler = vi.fn();
    const unlisten = await rt.listenEvent?.('ev', handler);
    expect(handler).toHaveBeenCalledWith({ ok: true });
    unlisten?.();

    vi.doUnmock('@tauri-apps/api/core');
    vi.doUnmock('@tauri-apps/api/event');
    vi.doUnmock('@tauri-apps/plugin-opener');
    vi.doUnmock('@tauri-apps/plugin-clipboard-manager');
    vi.doUnmock('@tauri-apps/plugin-dialog');
    vi.doUnmock('@tauri-apps/plugin-fs');
    vi.doUnmock('@tauri-apps/plugin-barcode-scanner');
    vi.doUnmock('@tauri-apps/plugin-biometric');
    vi.doUnmock('@tauri-apps/plugin-updater');
    vi.doUnmock('@tauri-apps/plugin-os');
    vi.doUnmock('@tauri-apps/plugin-notification');
  });

  it('installGlobalWebViewInterceptors intercepts _blank links in Tauri and blocks unsafe schemes', async () => {
    const openExternalUrl = vi.fn().mockResolvedValue(undefined);
    let currentPlatform: 'web' | 'tauri-windows' = 'tauri-windows';
    const bridge = {
      ...createWebAdapter(),
      getPlatform: () => currentPlatform,
      openExternalUrl,
    };

    const dispose = installGlobalWebViewInterceptors(bridge);

    const div = document.createElement('div');
    document.body.appendChild(div);
    div.click();

    const sameTabLink = document.createElement('a');
    sameTabLink.href = 'https://example.com/same';
    sameTabLink.addEventListener('click', (e) => e.preventDefault());
    document.body.appendChild(sameTabLink);
    sameTabLink.click();
    expect(openExternalUrl).not.toHaveBeenCalled();

    const emptyHref = document.createElement('a');
    emptyHref.setAttribute('href', '   ');
    emptyHref.setAttribute('target', '_blank');
    document.body.appendChild(emptyHref);
    const evEmpty = new MouseEvent('click', { bubbles: true, cancelable: true });
    emptyHref.dispatchEvent(evEmpty);
    expect(evEmpty.defaultPrevented).toBe(false);

    // Unsafe javascript: scheme prevented fail-closed
    const jsLink = document.createElement('a');
    jsLink.setAttribute('href', 'javascript:alert(1)');
    jsLink.setAttribute('target', '_blank');
    document.body.appendChild(jsLink);
    const evJs = new MouseEvent('click', { bubbles: true, cancelable: true });
    jsLink.dispatchEvent(evJs);
    expect(evJs.defaultPrevented).toBe(true);
    expect(openExternalUrl).not.toHaveBeenCalled();

    // Malformed URL prevented
    const badHref = document.createElement('a');
    badHref.setAttribute('href', 'http://[invalid');
    badHref.setAttribute('target', '_blank');
    document.body.appendChild(badHref);
    const evBad = new MouseEvent('click', { bubbles: true, cancelable: true });
    badHref.dispatchEvent(evBad);
    expect(evBad.defaultPrevented).toBe(true);

    // Valid external link in Tauri intercepts & delegates to openExternalUrl
    const extLink = document.createElement('a');
    extLink.setAttribute('href', 'https://aistudio.google.com/');
    extLink.setAttribute('target', '_blank');
    const span = document.createElement('span');
    extLink.appendChild(span);
    document.body.appendChild(extLink);

    openExternalUrl.mockRejectedValueOnce(new Error('opener failed'));
    const evExt = new MouseEvent('click', { bubbles: true, cancelable: true });
    span.dispatchEvent(evExt);
    expect(evExt.defaultPrevented).toBe(true);
    expect(openExternalUrl).toHaveBeenCalledWith('https://aistudio.google.com/');

    // On web platform, regular http(s) _blank links are left to browser
    currentPlatform = 'web';
    const evWeb = new MouseEvent('click', { bubbles: true, cancelable: true });
    extLink.dispatchEvent(evWeb);
    expect(evWeb.defaultPrevented).toBe(false);

    dispose();
    div.remove();
    sameTabLink.remove();
    emptyHref.remove();
    jsLink.remove();
    badHref.remove();
    extLink.remove();

    // SSR document === undefined branch
    const origDoc = globalThis.document;
    vi.stubGlobal('document', undefined);
    try {
      const ssrDispose = installGlobalWebViewInterceptors(bridge);
      ssrDispose();
    } finally {
      vi.stubGlobal('document', origDoc);
    }
  });

  it('routes Tailscale WireGuard HTTP via Rust pinned_fetch and covers Android failover, lock sync, and local notifications', async () => {
    expect(isTailscaleWireguardUrl('http://100.64.0.1:8000/api/v1/ping')).toBe(true);
    expect(isTailscaleWireguardUrl('http://100.127.255.254:8000/api/v1/ping')).toBe(true);
    expect(isTailscaleWireguardUrl('http://[fd7a:115c:a1e0::1]:8000/api/v1/ping')).toBe(true);
    expect(isTailscaleWireguardUrl('http://100.63.0.1:8000/api/v1/ping')).toBe(false);
    expect(isTailscaleWireguardUrl('http://192.168.1.50:8000/api/v1/ping')).toBe(false);
    expect(isTailscaleWireguardUrl('https://100.64.0.1:8443/api/v1/ping')).toBe(false);
    expect(isTailscaleWireguardUrl('http://invalid.host.name:8000')).toBe(false);
    expect(isTailscaleWireguardUrl('http://100.256.0.1:8000')).toBe(false);
    expect(isTailscaleWireguardUrl('not-a-url')).toBe(false);

    expect(shouldUseNativeTransport('https://192.168.1.50:8443', 'pin43')).toBe(true);
    expect(shouldUseNativeTransport('http://100.100.10.2:8000/api/v1/ping')).toBe(true);
    expect(shouldUseNativeTransport('https://vps.ts.net/api/v1/ping')).toBe(false);

    // Web adapter defaults for mobile methods
    const web = createWebAdapter();
    expect(await web.probeFailoverEndpoints?.(['https://vps.ts.net'])).toBeNull();
    expect(await web.checkNativeSessionLock?.()).toEqual({ locked: false, elapsedMs: 0 });
    await web.syncNativeSessionLock?.(true);
    await web.sendLocalNotification?.({
      channelId: 'monika_critical_alerts',
      title: 'Test',
      body: 'Body',
    });

    const invokeMock = vi.fn();
    const runtime: TauriRuntimeDeps = {
      invoke: invokeMock,
      openUrl: vi.fn(),
      writeClipboard: vi.fn(),
      saveDialog: vi.fn(),
      writeTextFile: vi.fn(),
      writeBinaryFile: vi.fn(),
      scanBarcode: vi.fn(),
      authenticateBiometric: vi.fn().mockResolvedValue(true),
      checkUpdate: vi.fn().mockResolvedValue({ available: false }),
      getOsPlatform: vi.fn().mockResolvedValue('android'),
    };

    const winBridge = createTauriAdapter('tauri-windows', {
      ...runtime,
      getOsPlatform: vi.fn().mockResolvedValue('windows'),
    });
    expect(await winBridge.checkNativeSessionLock?.()).toEqual({ locked: false, elapsedMs: 0 });
    await winBridge.syncNativeSessionLock?.(true);

    const androidBridge = createTauriAdapter('tauri-android', runtime);

    // WireGuard HTTP without certPinSha256 MUST still invoke Rust `pinned_fetch`
    invokeMock.mockResolvedValueOnce({ status: 200, headers: {}, body: '{"ok":true}' });
    const wgRes = await androidBridge.pinnedFetch('http://100.88.1.5:8000/api/v1/ping');
    expect(wgRes.status).toBe(200);
    expect(invokeMock).toHaveBeenLastCalledWith('pinned_fetch', {
      url: 'http://100.88.1.5:8000/api/v1/ping',
      method: 'GET',
      headers: {},
      body: undefined,
      certPinSha256: undefined,
    });

    // Failover probe: empty list, success, null result, rejection
    expect(await androidBridge.probeFailoverEndpoints?.([])).toBeNull();
    invokeMock.mockResolvedValueOnce({ healthyEndpoint: 'https://vps.ts.net' });
    expect(
      await androidBridge.probeFailoverEndpoints?.(
        ['https://192.168.1.50:8443', 'https://vps.ts.net'],
        'pin43',
        'cellular',
      ),
    ).toBe('https://vps.ts.net');
    invokeMock.mockResolvedValueOnce({ healthyEndpoint: null });
    expect(await androidBridge.probeFailoverEndpoints?.(['https://down.ts.net'])).toBeNull();
    invokeMock.mockRejectedValueOnce(new Error('ipc error'));
    expect(await androidBridge.probeFailoverEndpoints?.(['https://down.ts.net'])).toBeNull();

    // Native session lock check & sync (lock + unlock + malformed/error fallback)
    invokeMock.mockResolvedValueOnce({ locked: true, elapsedMs: 360000 });
    expect(await androidBridge.checkNativeSessionLock?.()).toEqual({ locked: true, elapsedMs: 360000 });
    invokeMock.mockResolvedValueOnce({ locked: false, elapsedMs: 'bad' });
    expect(await androidBridge.checkNativeSessionLock?.()).toEqual({ locked: false, elapsedMs: 0 });
    invokeMock.mockRejectedValueOnce(new Error('bridge err'));
    expect(await androidBridge.checkNativeSessionLock?.()).toEqual({ locked: false, elapsedMs: 0 });

    invokeMock.mockResolvedValueOnce({});
    await androidBridge.syncNativeSessionLock?.(true);
    expect(invokeMock).toHaveBeenLastCalledWith('mobile_lock_session');

    invokeMock.mockResolvedValueOnce({});
    await androidBridge.syncNativeSessionLock?.(false);
    expect(invokeMock).toHaveBeenLastCalledWith('mobile_unlock_session', { verified: true });

    invokeMock.mockRejectedValueOnce(new Error('sync err'));
    await androidBridge.syncNativeSessionLock?.(true);

    // Local notification dispatch + non-fatal error branch
    invokeMock.mockResolvedValueOnce(undefined);
    await androidBridge.sendLocalNotification?.({
      channelId: 'monika_critical_alerts',
      title: 'Kill-Switch',
      body: 'Trading halted',
    });
    expect(invokeMock).toHaveBeenLastCalledWith('mobile_send_local_notification', {
      channelId: 'monika_critical_alerts',
      title: 'Kill-Switch',
      body: 'Trading halted',
    });
    invokeMock.mockRejectedValueOnce(new Error('notif denied'));
    await androidBridge.sendLocalNotification?.({
      channelId: 'monika_hitl_approvals',
      title: 'Approval',
      body: 'Confirm trade',
    });
  });

  it('covers FormData pinnedFetch, PinnedWebSocketClient, QR permission/HUD/settings, notifications & desktop supervisor commands', async () => {
    const invokeMock = vi.fn().mockResolvedValue(undefined);
    let capturedWsListener: ((payload: Record<string, unknown>) => void) | null = null;
    const unlistenMock = vi.fn();
    const checkPermMock = vi.fn().mockResolvedValue('prompt');
    const reqPermMock = vi.fn().mockResolvedValue('denied');
    const scanMock = vi.fn();
    const cancelMock = vi.fn().mockResolvedValue(undefined);
    const openSettingsMock = vi.fn().mockResolvedValue(undefined);
    const notifGrantedMock = vi.fn().mockResolvedValue(false);
    const notifReqMock = vi.fn().mockResolvedValue('denied');

    const runtime: TauriRuntimeDeps = {
      invoke: invokeMock,
      openUrl: vi.fn(),
      writeClipboard: vi.fn(),
      saveDialog: vi.fn(),
      writeTextFile: vi.fn(),
      writeBinaryFile: vi.fn(),
      scanBarcode: scanMock,
      checkBarcodePermission: checkPermMock,
      requestBarcodePermission: reqPermMock,
      cancelBarcode: cancelMock,
      openBarcodeSettings: openSettingsMock,
      authenticateBiometric: vi.fn().mockResolvedValue(true),
      checkUpdate: vi.fn().mockResolvedValue({ available: false }),
      getOsPlatform: vi.fn().mockResolvedValue('android'),
      isNotificationPermissionGranted: notifGrantedMock,
      requestNotificationPermission: notifReqMock,
      listenEvent: vi.fn(async (ev, cb) => {
        if (ev === 'monika://ws-event') {
          capturedWsListener = cb as (payload: Record<string, unknown>) => void;
        }
        return unlistenMock;
      }),
    };

    const androidBridge = createTauriAdapter('tauri-android', runtime);

    // Non-Android / missing listenEvent desktop methods
    const winBridge = createTauriAdapter('tauri-windows', {
      ...runtime,
      getOsPlatform: vi.fn().mockResolvedValue('windows'),
      listenEvent: undefined,
    });
    expect(await androidBridge.getSupervisorStatus?.()).toBeNull();
    expect(await androidBridge.restartLocalSupervisors?.()).toBeNull();
    expect(await androidBridge.openLogsDirectory?.()).toBeNull();
    await androidBridge.prepareForUpdate?.();
    await winBridge.cancelQrScan?.();
    await winBridge.openCameraSettings?.();
    expect(await winBridge.ensureNotificationPermission?.()).toBe(true);
    const noopUnlisten = await winBridge.subscribeTauriEvent?.('ev', () => {});
    noopUnlisten?.();

    invokeMock.mockResolvedValueOnce({
      installationTier: 'trial',
      deploymentMode: 'local',
      postgres: { status: 'disabled_trial' },
      engine: { status: 'running', port: 8000 },
    });
    expect((await winBridge.getSupervisorStatus?.())?.engine.status).toBe('running');
    invokeMock.mockRejectedValueOnce(new Error('boom'));
    expect(await winBridge.getSupervisorStatus?.()).toBeNull();
    invokeMock.mockResolvedValueOnce({ installationTier: 'trial', deploymentMode: 'local', postgres: { status: 'disabled_trial' }, engine: { status: 'starting' } });
    expect((await winBridge.restartLocalSupervisors?.())?.engine.status).toBe('starting');
    invokeMock.mockResolvedValueOnce('D:\\logs');
    expect(await winBridge.openLogsDirectory?.()).toBe('D:\\logs');
    invokeMock.mockResolvedValueOnce(undefined);
    await winBridge.prepareForUpdate?.();
    const realUnlisten = await androidBridge.subscribeTauriEvent?.('monika://test', () => {});
    realUnlisten?.();

    // FormData body_base64 via pinnedFetch
    invokeMock.mockResolvedValueOnce({ status: 201, headers: { 'x-ok': '1' }, body: '{"uploaded":true}' });
    const form = new FormData();
    form.append('file', new Blob(['hello'], { type: 'text/plain' }), 'a.txt');
    const formRes = await androidBridge.pinnedFetch('http://100.64.0.2:8000/api/v1/upload', {
      method: 'POST',
      body: form,
    });
    expect(formRes.status).toBe(201);
    expect(invokeMock).toHaveBeenLastCalledWith(
      'pinned_fetch',
      expect.objectContaining({
        method: 'POST',
        bodyBase64: expect.any(String),
      }),
    );

    // QR permission denied -> granted -> empty -> ok -> cancel/permission/generic/non-Error throws + HUD controls
    expect(await androidBridge.scanQrCodeDetailed?.({ windowed: true })).toEqual(
      expect.objectContaining({ status: 'denied' }),
    );
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockResolvedValueOnce({ content: '   ' });
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual(expect.objectContaining({ status: 'empty' }));
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockResolvedValueOnce({ content: ' monika://pair?c=9999 ' });
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual({ status: 'ok', content: 'monika://pair?c=9999' });
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockRejectedValueOnce(new Error('user cancelled scan'));
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual(expect.objectContaining({ status: 'cancelled' }));
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockRejectedValueOnce(new Error('permission denied by OS'));
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual(expect.objectContaining({ status: 'denied' }));
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockRejectedValueOnce(new Error('camera hardware busy'));
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual({
      status: 'unavailable',
      message: 'camera hardware busy',
    });
    checkPermMock.mockResolvedValueOnce('granted');
    scanMock.mockRejectedValueOnce('');
    expect(await androidBridge.scanQrCodeDetailed?.()).toEqual({
      status: 'unavailable',
      message: 'Gagal mengaktifkan kamera scanner.',
    });

    await androidBridge.cancelQrScan?.();
    cancelMock.mockRejectedValueOnce(new Error('not active'));
    await androidBridge.cancelQrScan?.();
    await androidBridge.openCameraSettings?.();
    expect(openSettingsMock).toHaveBeenCalledTimes(1);

    // Notification permissions & guarded sendLocalNotification
    notifGrantedMock.mockResolvedValueOnce(true);
    expect(await androidBridge.ensureNotificationPermission?.()).toBe(true);
    notifGrantedMock.mockResolvedValueOnce(false);
    notifReqMock.mockResolvedValueOnce('denied');
    expect(await androidBridge.ensureNotificationPermission?.()).toBe(false);
    notifGrantedMock.mockRejectedValueOnce(new Error('perm api error'));
    expect(await androidBridge.ensureNotificationPermission?.()).toBe(false);
    const noNotifBridge = createTauriAdapter('tauri-android', {
      ...runtime,
      isNotificationPermissionGranted: undefined,
      requestNotificationPermission: undefined,
    });
    expect(await noNotifBridge.ensureNotificationPermission?.()).toBe(true);

    notifGrantedMock.mockResolvedValueOnce(false);
    notifReqMock.mockResolvedValueOnce('denied');
    await androidBridge.sendLocalNotification?.({ channelId: 'c1', title: 'T', body: 'B' });
    notifGrantedMock.mockResolvedValueOnce(false);
    notifReqMock.mockResolvedValueOnce('granted');
    invokeMock.mockResolvedValueOnce(undefined);
    await androidBridge.sendLocalNotification?.({ channelId: 'c1', title: 'T', body: 'B' });

    // PinnedWebSocketClient + openNativeAwareWebSocket routing
    setNativeBridge(androidBridge);
    const stdWsMock = vi.fn().mockImplementation((u: string) => ({ url: u, readyState: 1, close: vi.fn(), send: vi.fn() }));
    vi.stubGlobal('WebSocket', stdWsMock);

    // Standard HTTPS WS falls back to global WebSocket; pinned LAN WSS goes through PinnedWebSocketClient
    openNativeAwareWebSocket('wss://vps.ts.net/ws/live-feed');
    expect(stdWsMock).toHaveBeenCalledWith('wss://vps.ts.net/ws/live-feed');

    let resolveConnect!: (id: number) => void;
    invokeMock.mockImplementationOnce(
      () =>
        new Promise<number>((resolve) => {
          resolveConnect = resolve;
        }),
    );
    const pws = openNativeAwareWebSocket('wss://192.168.1.50:8443/ws/live-feed', 'pin43');
    const onOpen = vi.fn();
    const onMsg = vi.fn();
    const onErr = vi.fn();
    const onClose = vi.fn();
    pws.onopen = onOpen;
    pws.onmessage = onMsg;
    pws.onerror = onErr;
    pws.onclose = onClose;

    // Ignored send while CONNECTING (readyState === 0), then connect resolves & triggers open
    pws.send('too-early');
    await vi.waitFor(() => expect(resolveConnect).toBeTypeOf('function'));
    resolveConnect(11);
    await vi.waitFor(() => expect(onOpen).toHaveBeenCalledTimes(1));

    // Events for other IDs ignored; message / error / send / close covered
    capturedWsListener?.({ id: 999, kind: 'message', data: 'ignore' });
    capturedWsListener?.({ id: 11, kind: 'open' });
    capturedWsListener?.({ id: 11, kind: 'message', data: 'hello' });
    capturedWsListener?.({ id: 11, kind: 'message' });
    capturedWsListener?.({ id: 11, kind: 'error' });
    expect(onMsg).toHaveBeenCalledTimes(2);
    expect(onErr).toHaveBeenCalledTimes(1);

    invokeMock.mockRejectedValueOnce(new Error('send failed'));
    pws.send('ping');
    pws.send(new Uint8Array([1]) as unknown as ArrayBuffer);
    capturedWsListener?.({ id: 11, kind: 'close' });
    capturedWsListener?.({ id: 11, kind: 'close', code: 1001, reason: 'dup' });
    expect(onClose).toHaveBeenCalledTimes(1);
    pws.send('after-close');
    pws.close();

    // Open session client-initiated close invokes pinned_ws_close with active sessionId
    invokeMock.mockResolvedValueOnce(33);
    const activeCloseWs = openNativeAwareWebSocket('wss://192.168.1.50:8443/ws/logs', 'pin43');
    const activeOpen = vi.fn();
    const activeClose = vi.fn();
    activeCloseWs.onopen = activeOpen;
    activeCloseWs.onclose = activeClose;
    await vi.waitFor(() => expect(activeOpen).toHaveBeenCalledTimes(1));
    activeCloseWs.close();
    expect(activeClose).toHaveBeenCalledTimes(1);
    expect(invokeMock).toHaveBeenLastCalledWith('pinned_ws_close', { id: 33 });

    // Early close before pinned_ws_connect resolves + rejected connect after early close
    let resolveLateConnect!: (id: number) => void;
    invokeMock.mockImplementationOnce(
      () =>
        new Promise<number>((resolve) => {
          resolveLateConnect = resolve;
        }),
    );
    const earlyWs = openNativeAwareWebSocket('ws://100.64.0.5:8000/ws/logs');
    await vi.waitFor(() => expect(resolveLateConnect).toBeTypeOf('function'));
    earlyWs.close(1000, 'abort early');
    invokeMock.mockRejectedValueOnce(new Error('close err'));
    resolveLateConnect(22);
    await Promise.resolve();

    let rejectEarlyConnect!: (err: Error) => void;
    invokeMock.mockImplementationOnce(
      () =>
        new Promise<number>((_resolve, reject) => {
          rejectEarlyConnect = reject;
        }),
    );
    const abortedFailWs = openNativeAwareWebSocket('ws://100.64.0.5:8000/ws/logs');
    await vi.waitFor(() => expect(rejectEarlyConnect).toBeTypeOf('function'));
    abortedFailWs.close();
    rejectEarlyConnect(new Error('aborted'));
    await Promise.resolve();

    // Failed connect emits error + 1006 close; listenEvent error fallback also safe
    const noListenBridge = createTauriAdapter('tauri-android', {
      ...runtime,
      listenEvent: vi.fn().mockRejectedValue(new Error('listen failed')),
    });
    invokeMock.mockRejectedValueOnce(new Error('pin mismatch'));
    const failWs = noListenBridge.createPinnedWebSocket!('wss://192.168.1.50:8443/ws/live-feed', 'pin43');
    const failErr = vi.fn();
    const failClose = vi.fn();
    failWs.onerror = failErr;
    failWs.onclose = failClose;
    await vi.waitFor(() => expect(failClose).toHaveBeenCalledTimes(1));
    expect(failErr).toHaveBeenCalledTimes(1);
  });
});
