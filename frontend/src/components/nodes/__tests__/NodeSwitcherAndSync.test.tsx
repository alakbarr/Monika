import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import QRCode from 'qrcode';
import { api } from '../../../lib/api';
import { createWebAdapter, resetNativeBridge, setNativeBridge } from '../../../lib/nativeBridge';
import { nodeRegistry } from '../../../lib/nodeRegistry';
import { useDashboardStore } from '../../../store/dashboardStore';
import { AddNodeModal } from '../AddNodeModal';
import { NodeSwitcherBar } from '../NodeSwitcherBar';
import { RemoteDevicesCard } from '../RemoteDevicesCard';
import { SyncToVpsModal } from '../SyncToVpsModal';

describe('Multi-Node Switcher, AddNodeModal, RemoteDevicesCard & SyncToVpsModal', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
    resetNativeBridge();
    nodeRegistry.resetForTests();
    useDashboardStore.setState({ isAuthenticated: true });
    vi.spyOn(QRCode, 'toDataURL').mockResolvedValue('data:image/png;base64,QRIMG' as never);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    localStorage.clear();
    resetNativeBridge();
    nodeRegistry.resetForTests();
  });

  it('covers NodeSwitcherBar dropdown, lease polling, failover probe, switch error, and callbacks', async () => {
    const leaseSpy = vi
      .spyOn(api, 'executionLeaseStatus')
      .mockResolvedValueOnce({ account_key: 'demo:1', holding_live_lease: true, holder_node_id: 'nd_1', holder_node_tag: 'abcd', expires_at: null })
      .mockResolvedValueOnce({ account_key: 'demo:1', holding_live_lease: false, holder_node_id: 'nd_2', holder_node_tag: 'efgh', expires_at: null })
      .mockRejectedValueOnce(new Error('lease offline'));
    const onOpenAddNode = vi.fn();
    const onOpenSyncVps = vi.fn();
    const onOpenSetup = vi.fn();

    // 1. 0-node idle vs same-origin empty state
    nodeRegistry.setRemoteOnlyMode(true);
    const { rerender } = render(<NodeSwitcherBar />);
    expect(screen.getByRole('button', { name: 'Node Switcher' })).toHaveTextContent('0 Nodes');
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    expect(screen.getByText(/No remote nodes paired yet/i)).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    nodeRegistry.setRemoteOnlyMode(false);
    rerender(
      <NodeSwitcherBar
        onOpenAddNode={onOpenAddNode}
        onOpenSyncVps={onOpenSyncVps}
        onOpenSetup={onOpenSetup}
      />,
    );
    expect(screen.getByRole('button', { name: 'Node Switcher' })).toHaveTextContent('This Desk');

    // Open menu -> loads lease, clicks outside closes menu
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    expect(await screen.findByText('LIVE LEASE')).toBeInTheDocument();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();

    // Add 2 nodes, test switch + probe + error + action buttons
    await act(async () => {
      await nodeRegistry.upsertNode({
        nodeId: 'nd_local',
        label: 'PC Lokal',
        mode: 'local',
        endpoints: ['http://127.0.0.1:8000'],
        authKind: 'local_dpapi',
      });
      await nodeRegistry.upsertNode({
        nodeId: 'nd_vps',
        label: 'VPS SG',
        mode: 'vps',
        endpoints: ['https://vps.ts.net'],
        authKind: 'device_token',
      });
    });

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('ok', { status: 200 })));
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    await waitFor(() => expect(leaseSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('STANDBY')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('menuitem', { name: /VPS SG/i }));
    await waitFor(() => expect(nodeRegistry.getActiveNodeId()).toBe('nd_vps'));
    act(() => {
      useDashboardStore.setState({ isAuthenticated: true });
    });

    // Reopen (triggers call #3 rejected lease status) and cover error on switchActiveNode + action callbacks + probe button
    vi.spyOn(nodeRegistry, 'switchActiveNode')
      .mockRejectedValueOnce(new Error('Switch blocked'))
      .mockRejectedValueOnce('raw switch fail');
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    await waitFor(() => expect(leaseSpy).toHaveBeenCalledTimes(3));
    fireEvent.click(screen.getByRole('menuitem', { name: /PC Lokal/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Switch blocked');
    fireEvent.click(screen.getByRole('menuitem', { name: /PC Lokal/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Unable to switch active node.');

    fireEvent.click(screen.getByRole('button', { name: /Probe Endpoint Failover/i }));
    fireEvent.click(screen.getByRole('button', { name: /Tambah Node \/ VPS/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    fireEvent.click(screen.getByRole('button', { name: /Sync ke VPS/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Node Switcher' }));
    fireEvent.click(screen.getByRole('button', { name: /Setup Hub/i }));

    expect(onOpenAddNode).toHaveBeenCalledTimes(1);
    expect(onOpenSyncVps).toHaveBeenCalledTimes(1);
    expect(onOpenSetup).toHaveBeenCalledTimes(1);
  });

  it('covers AddNodeModal QR scan, live URI parsing, validation, and pair/exchange roundtrip', async () => {
    const scanQrMock = vi
      .fn()
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce('monika://pair?e=https://vps.ts.net&c=AB12-CD34&p=pin43&n=VPS+SG');
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      scanQrCode: scanQrMock,
    });

    const onClose = vi.fn();
    const onSuccess = vi.fn();
    const { rerender } = render(<AddNodeModal isOpen={false} onClose={onClose} onSuccess={onSuccess} />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    rerender(<AddNodeModal isOpen={true} onClose={onClose} onSuccess={onSuccess} />);

    // Scan QR unavailable -> error, then valid scan auto-fills
    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/QR scanner unavailable/i);
    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    await waitFor(() => expect((screen.getByLabelText('Pairing OTP Code') as HTMLInputElement).value).toBe('AB12-CD34'));

    // Live typing valid (with pin/label and without pin/label) & invalid URIs
    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: 'manual-typing' } });
    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: 'monika://pair?invalid' } });
    fireEvent.change(screen.getByLabelText('Pairing URI'), {
      target: { value: 'monika://pair?e=https://withpin.ts.net&c=AB11-2233&p=pin99&n=LabelPin' },
    });
    expect((screen.getByLabelText('Certificate Pin SHA-256') as HTMLInputElement).value).toBe('pin99');
    fireEvent.change(screen.getByLabelText('Pairing URI'), {
      target: { value: 'monika://pair?e=https://bare.ts.net&c=BAR1-2345' },
    });
    expect((screen.getByLabelText('Node Endpoint URL') as HTMLInputElement).value).toBe('https://bare.ts.net');

    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: 'monika://pair?bad' } });
    fireEvent.click(screen.getByRole('button', { name: /Parse URI/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/missing OTP/i);

    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: 'monika://pair?c=WXYZ-1234' } });
    fireEvent.change(screen.getByLabelText('Node Endpoint URL'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Node endpoint URL is required/i);

    // Invalid pairing URI right on submit blocks submit early
    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: 'invalid-scheme' } });
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/pairing URI/i);

    // Invalid protocol & short OTP & editable fields (label, device name, cert pin)
    fireEvent.change(screen.getByLabelText('Pairing URI'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Node Endpoint URL'), { target: { value: 'ftp://bad.host' } });
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Unsupported node endpoint protocol/i);

    fireEvent.change(screen.getByLabelText('Node Endpoint URL'), { target: { value: 'https://vps.ts.net' } });
    fireEvent.change(screen.getByLabelText('Pairing OTP Code'), { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Pairing OTP code/i);

    // Pair exchange failure (Error vs non-Error) then local node success without label/pin/onSuccess
    fireEvent.change(screen.getByLabelText('Pairing OTP Code'), { target: { value: 'AB12-CD34' } });
    fireEvent.change(screen.getByLabelText('Node Friendly Label'), { target: { value: 'Custom VPS' } });
    fireEvent.change(screen.getByLabelText('Client Device Name'), { target: { value: '   ' } });
    fireEvent.change(screen.getByLabelText('Certificate Pin SHA-256'), { target: { value: 'pin43' } });

    const pinnedFetchMock = vi
      .fn()
      .mockResolvedValueOnce({ ok: false, status: 429, json: async () => ({ detail: 'Locked out' }) })
      .mockRejectedValueOnce('raw exchange error')
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          device_id: 'dev_1',
          device_token: 'mkd_new_tok',
          node_identity: {
            node_id: 'nd_vps_sg',
            node_tag: 'a1b2',
            label: 'VPS SG',
            deployment_mode: 'vps',
            installation_tier: 'full',
            os_name: 'linux',
            app_version: '1.0.0',
            standby_mode: false,
            paper_trading_enabled: true,
          },
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          device_id: 'dev_2',
          device_token: 'mkd_loc_tok',
          node_identity: {
            node_id: 'nd_local_fallback',
            node_tag: 'c3d4',
            label: '',
            deployment_mode: 'local',
            installation_tier: 'trial',
            os_name: 'windows',
            app_version: '1.0.0',
            standby_mode: false,
            paper_trading_enabled: true,
          },
        }),
      });
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      pinnedFetch: pinnedFetchMock,
    });

    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Locked out');

    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Pairing exchange failed.');

    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith('nd_vps_sg'));
    expect(onClose).toHaveBeenCalled();

    // Cancel, X button, inside-dialog click, Backdrop, Escape, and Web platform local fallback submit
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'web',
      pinnedFetch: pinnedFetchMock,
    });
    vi.stubGlobal('fetch', vi.fn().mockImplementation(pinnedFetchMock));
    fireEvent.change(screen.getByLabelText('Node Friendly Label'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('Certificate Pin SHA-256'), { target: { value: '' } });
    rerender(<AddNodeModal isOpen={true} onClose={onClose} />);
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(2));

    // Multi-endpoint failover during QR pairing: first endpoint network fails -> falls back to second endpoint
    const failoverFetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('LAN unreachable on 4G'))
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          device_id: 'dev_failover',
          device_token: 'mkd_failover_tok',
          node_identity: {
            node_id: 'nd_failover',
            node_tag: 'e5f6',
            label: 'Failover VPS',
            deployment_mode: 'vps',
            installation_tier: 'full',
            os_name: 'linux',
            app_version: '1.0.0',
            standby_mode: false,
            paper_trading_enabled: true,
          },
        }),
      });
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      pinnedFetch: failoverFetchMock,
    });
    const failoverOnClose = vi.fn();
    rerender(<AddNodeModal isOpen={true} onClose={failoverOnClose} onSuccess={onSuccess} />);
    fireEvent.change(screen.getByLabelText('Node Endpoint URL'), {
      target: { value: 'https://192.168.1.50:8443, https://vps.ts.net' },
    });
    fireEvent.change(screen.getByLabelText('Certificate Pin SHA-256'), { target: { value: 'pin43' } });
    fireEvent.click(screen.getByRole('button', { name: /Pair & Connect/i }));
    await waitFor(() => expect(onSuccess).toHaveBeenCalledWith('nd_failover'));
    expect(failoverOnClose).toHaveBeenCalledTimes(1);
    expect(nodeRegistry.getNodes().find((n) => n.nodeId === 'nd_failover')?.lastHealthyEndpoint).toBe(
      'https://vps.ts.net',
    );
    rerender(<AddNodeModal isOpen={true} onClose={onClose} />);

    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByRole('button', { name: 'Close Add Node Modal' }));
    fireEvent.click(screen.getByText('CONNECT MONIKA NODE / VPS'));
    fireEvent.click(screen.getByRole('dialog', { name: 'Add Remote Node' }));
    expect(onClose).toHaveBeenCalledTimes(6);

    // Android windowed QR scanner HUD: ok, empty, cancelled, denied + Open Settings, Escape/Back cancel
    let resolvePendingScan!: (v: { status: 'ok' | 'cancelled'; content?: string; message?: string }) => void;
    const cancelQrScanMock = vi.fn().mockResolvedValue(undefined);
    const openSettingsMock = vi.fn().mockResolvedValue(undefined);
    const scanDetailedMock = vi
      .fn()
      .mockResolvedValueOnce({
        status: 'ok',
        content: 'monika://pair?e=https://android-scan.ts.net&c=QQ11-2233',
      })
      .mockResolvedValueOnce({ status: 'denied', message: 'Izin kamera ditolak OS.' })
      .mockResolvedValueOnce({ status: 'empty', message: 'QR kosong.' })
      .mockResolvedValueOnce({ status: 'cancelled', message: 'Batal.' })
      .mockImplementation(
        () =>
          new Promise((resolve) => {
            resolvePendingScan = resolve as typeof resolvePendingScan;
          }),
      );
    setNativeBridge({
      ...createWebAdapter(),
      getPlatform: () => 'tauri-android',
      scanQrCodeDetailed: scanDetailedMock,
      cancelQrScan: cancelQrScanMock,
      openCameraSettings: openSettingsMock,
    });

    const androidClose = vi.fn();
    rerender(<AddNodeModal isOpen={true} onClose={androidClose} />);
    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    await waitFor(() =>
      expect((screen.getByLabelText('Pairing OTP Code') as HTMLInputElement).value).toBe('QQ11-2233'),
    );

    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Izin kamera ditolak OS.');
    fireEvent.click(screen.getByRole('button', { name: /Buka Pengaturan Kamera|Open Camera Settings/i }));
    expect(openSettingsMock).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('QR kosong.');

    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'QR Scanner Viewfinder' })).not.toBeInTheDocument());

    // HUD stays active while scan is in-flight; Cancel button / Back event / Escape stop scanner
    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    expect(await screen.findByRole('dialog', { name: 'QR Scanner Viewfinder' })).toBeInTheDocument();
    expect(document.documentElement.classList.contains('monika-qr-scanning')).toBe(true);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(cancelQrScanMock).toHaveBeenCalledTimes(1);
    resolvePendingScan({ status: 'cancelled' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'QR Scanner Viewfinder' })).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    expect(await screen.findByRole('dialog', { name: 'QR Scanner Viewfinder' })).toBeInTheDocument();
    fireEvent(window, new CustomEvent('monika:cancel-qr-scan'));
    expect(cancelQrScanMock).toHaveBeenCalledTimes(2);
    resolvePendingScan({ status: 'cancelled' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'QR Scanner Viewfinder' })).not.toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Scan QR Code/i }));
    fireEvent.click(await screen.findByRole('button', { name: /Batal Scan|Cancel Scan/i }));
    expect(cancelQrScanMock).toHaveBeenCalledTimes(3);
    resolvePendingScan({ status: 'cancelled' });
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'QR Scanner Viewfinder' })).not.toBeInTheDocument());
    expect(androidClose).not.toHaveBeenCalled();
  });

  it('covers RemoteDevicesCard device list, QR generation, and 2-step revoke + SyncToVpsModal', async () => {
    const devSpy = vi
      .spyOn(api, 'remoteDevices')
      .mockResolvedValueOnce({
        devices: [
          {
            id: 'dev_a',
            device_name: 'Pixel 9',
            platform: 'android',
            last_ip: '100.64.0.9',
            active_ws_count: 2,
            created_at: '2026-12-09T00:00:00Z',
          },
          {
            id: 'dev_b',
            device_name: 'Laptop',
            platform: 'windows',
            last_ip: '',
            active_ws_count: 0,
            created_at: '2026-12-09T00:00:00Z',
          },
        ],
      })
      .mockResolvedValueOnce({ devices: [] })
      .mockRejectedValueOnce(new Error('remote devices offline'))
      .mockResolvedValue({ devices: undefined } as never);
    vi.spyOn(api, 'tunnelStatus')
      .mockResolvedValueOnce({
        lan_enabled: true,
        lan_url: 'https://192.168.1.9:8443',
        lan_cert_pin: 'p',
        lan_network_profile: 'private',
        tailscale_installed: true,
        tailscale_connected: true,
        tailscale_ip: '100.64.0.2',
        tailscale_https_url: 'https://monika.ts.net',
        cloudflare_enabled: true,
        cloudflare_url: 'https://monika.cf.dev',
      })
      .mockResolvedValueOnce({
        lan_enabled: false,
        lan_url: '',
        lan_cert_pin: '',
        lan_network_profile: 'private',
        tailscale_installed: true,
        tailscale_connected: true,
        tailscale_ip: '100.64.0.2',
        tailscale_https_url: '',
        cloudflare_enabled: false,
        cloudflare_url: '',
      })
      .mockResolvedValue({
        lan_enabled: false,
        lan_url: '',
        lan_cert_pin: '',
        lan_network_profile: 'private',
        tailscale_installed: false,
        tailscale_connected: false,
        tailscale_ip: '',
        tailscale_https_url: '',
        cloudflare_enabled: false,
        cloudflare_url: '',
      });
    vi.spyOn(api, 'createPairChallenge')
      .mockRejectedValueOnce(new Error('QR failed'))
      .mockRejectedValueOnce('raw qr fail')
      .mockResolvedValueOnce({
        challenge_id: 'chg_r',
        otp_code: 'QR99-8877',
        qr_uri: 'monika://pair?c=QR99-8877',
        expires_at: '2026-12-09T00:05:00Z',
        endpoints: ['https://monika.cf.dev'],
        cert_pin_sha256: 'pin',
      });
    vi.spyOn(api, 'revokeRemoteDevice')
      .mockRejectedValueOnce(new Error('Revoke 404'))
      .mockRejectedValueOnce('raw revoke fail')
      .mockResolvedValueOnce({ status: 'ok', message: 'Revoked' });

    const onOpenSetup = vi.fn();
    render(<RemoteDevicesCard onOpenSetup={onOpenSetup} />);
    expect(await screen.findByText('Pixel 9')).toBeInTheDocument();
    expect(screen.getByText(/IP N\/A/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /PAIR NEW DEVICE/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('QR failed');
    fireEvent.click(screen.getByRole('button', { name: /PAIR NEW DEVICE/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('Unable to create pairing challenge.');
    fireEvent.click(screen.getByRole('button', { name: /PAIR NEW DEVICE/i }));
    expect(await screen.findByText(/OTP: QR99-8877/i)).toBeInTheDocument();

    // Cancel revoke -> error revoke (Error & string) -> confirm revoke -> silent catch refresh
    fireEvent.click(screen.getAllByRole('button', { name: /REVOKE/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'CANCEL' }));
    fireEvent.click(screen.getAllByRole('button', { name: /REVOKE/i })[0]);
    fireEvent.click(screen.getByRole('button', { name: /CONFIRM REVOKE/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('Revoke 404');

    fireEvent.click(screen.getByRole('button', { name: /CONFIRM REVOKE/i }));
    expect(await screen.findByRole('status')).toHaveTextContent('Failed to revoke device.');

    fireEvent.click(screen.getByRole('button', { name: /CONFIRM REVOKE/i }));
    expect(await screen.findByRole('status')).toHaveTextContent(/4 WebSocket channels terminated/i);
    expect(await screen.findByText(/100\.64\.0\.2/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Refresh paired devices' }));
    await waitFor(() => expect(devSpy).toHaveBeenCalledTimes(3));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh paired devices' }));
    await waitFor(() => expect(devSpy).toHaveBeenCalledTimes(4));
    expect(await screen.findByText(/No remote mobile or desktop companion devices paired yet/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /OPEN SETUP HUB/i }));
    expect(onOpenSetup).toHaveBeenCalled();

    // Unauthenticated + zeroNodeIdle guard on RemoteDevicesCard without onOpenSetup
    useDashboardStore.setState({ isAuthenticated: false });
    render(<RemoteDevicesCard />);
    expect(devSpy).toHaveBeenCalledTimes(4);

    // SyncToVpsModal: closed -> no secondary node click error -> node without endpoint error -> dry-run & apply
    const closeSync = vi.fn();
    const { rerender } = render(<SyncToVpsModal isOpen={false} onClose={closeSync} />);
    expect(screen.queryByRole('dialog', { name: 'Sync Configuration to VPS' })).not.toBeInTheDocument();

    rerender(<SyncToVpsModal isOpen={true} onClose={closeSync} />);
    expect(screen.getByText(/No secondary target node registered/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Preview Sync/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/Pair at least 2 nodes/i);

    await act(async () => {
      await nodeRegistry.upsertNode({
        nodeId: 'nd_src',
        label: 'PC',
        mode: 'local',
        endpoints: ['http://127.0.0.1:8000'],
        authKind: 'local_dpapi',
      });
      await nodeRegistry.upsertNode({
        nodeId: 'nd_empty_ep',
        label: 'EmptyEP',
        mode: 'vps',
        endpoints: [],
        authKind: 'device_token',
      });
    });
    fireEvent.click(screen.getByRole('button', { name: /Preview Sync/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/no reachable endpoint URL/i);

    await act(async () => {
      await nodeRegistry.removeNode('nd_empty_ep');
      await nodeRegistry.upsertNode(
        {
          nodeId: 'nd_tgt',
          label: 'VPS Target',
          mode: 'vps',
          endpoints: ['https://tgt.ts.net'],
          authKind: 'device_token',
        },
        'mkd_tgt',
      );
      await nodeRegistry.upsertNode({
        nodeId: 'nd_tgt2',
        label: 'VPS Backup',
        mode: 'vps',
        endpoints: ['https://tgt2.ts.net'],
        authKind: 'device_token',
      });
    });

    vi.spyOn(api, 'exportConfigSync').mockResolvedValue({
      source_node_id: 'nd_src',
      source_label: 'PC',
      exported_at: '2026-12-09T00:00:00Z',
      settings_patch: { trading: { decision_mode: 'hybrid' } },
      markdown_files: {},
    });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          applied: false,
          dry_run: true,
          changed_keys: ['trading.decision_mode'],
          rejected_keys: ['paper_trading.enabled'],
          backup_path: null,
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          applied: true,
          dry_run: false,
          changed_keys: undefined,
          rejected_keys: undefined,
          backup_path: 'backups/settings.bak',
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        status: 500,
        json: async () => ({ detail: 'Sync failed on peer' }),
      })
      .mockRejectedValueOnce('raw sync boom');
    vi.stubGlobal('fetch', fetchMock);

    fireEvent.click(screen.getByRole('button', { name: /Preview Sync/i }));
    expect(await screen.findByText(/DRY-RUN READY/i)).toBeInTheDocument();
    expect(screen.getByText(/Protected \/ Rejected: paper_trading\.enabled/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Apply Sync Now/i }));
    expect(await screen.findByText(/SYNC APPLIED/i)).toBeInTheDocument();
    expect(screen.getByText(/Backup: backups\/settings\.bak/i)).toBeInTheDocument();

    // Change target node resets preview, then fails cleanly (Error & non-Error), plus X/dialog close
    fireEvent.change(screen.getByLabelText('Target Sync Node'), { target: { value: 'nd_tgt2' } });
    fireEvent.click(screen.getByRole('button', { name: /Preview Sync/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Sync failed on peer');
    fireEvent.click(screen.getByRole('button', { name: /Preview Sync/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Node configuration sync failed.');

    fireEvent.click(screen.getByText('ALLOWLIST SYNC TO TARGET NODE (G45)'));
    fireEvent.click(screen.getByRole('button', { name: 'Close Sync Modal' }));
    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByRole('dialog', { name: 'Sync Configuration to VPS' }));
    expect(closeSync).toHaveBeenCalledTimes(3);
  });
});
