import React, { useCallback, useEffect, useRef, useState } from 'react';
import QRCode from 'qrcode';
import { QrCode, RefreshCw, Settings2, Smartphone, Trash2, Wifi } from 'lucide-react';
import { api } from '../../lib/api';
import { nodeRegistry } from '../../lib/nodeRegistry';
import { useDashboardStore } from '../../store/dashboardStore';
import type { PairChallengeResponse, PairedDeviceItem, TunnelStatusResponse } from '../../types/openapi';

interface RemoteDevicesCardProps {
  onOpenSetup?: () => void;
}

export const RemoteDevicesCard: React.FC<RemoteDevicesCardProps> = ({ onOpenSetup }) => {
  const isAuthenticated = useDashboardStore((s) => s.isAuthenticated);
  const [devices, setDevices] = useState<PairedDeviceItem[]>([]);
  const [tunnel, setTunnel] = useState<TunnelStatusResponse | null>(null);
  const [challenge, setChallenge] = useState<PairChallengeResponse | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState<string>('');
  const [confirmRevokeId, setConfirmRevokeId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const loadSeqRef = useRef(0);
  const loadRemoteState = useCallback(async () => {
    if (!isAuthenticated || nodeRegistry.isZeroNodeIdle()) return;
    const seq = ++loadSeqRef.current;
    try {
      const [devRes, tunRes] = await Promise.all([api.remoteDevices(), api.tunnelStatus()]);
      if (seq !== loadSeqRef.current) return;
      setDevices(devRes.devices ?? []);
      setTunnel(tunRes);
    } catch {
      // remote panel diagnostics fail silently when unauthenticated/offline
    }
  }, [isAuthenticated]);

  useEffect(() => {
    void loadRemoteState();
    return () => {
      loadSeqRef.current += 1;
    };
  }, [loadRemoteState]);

  const handleGenerateQr = async () => {
    setBusy(true);
    setStatusMsg(null);
    try {
      const res = await api.createPairChallenge(120);
      setChallenge(res);
      const url = await QRCode.toDataURL(res.qr_uri, { width: 160, margin: 1 });
      setQrDataUrl(url);
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : 'Unable to create pairing challenge.');
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeDevice = async (deviceId: string) => {
    setBusy(true);
    setStatusMsg(null);
    try {
      await api.revokeRemoteDevice(deviceId);
      setConfirmRevokeId(null);
      setStatusMsg('Device revoked and 4 WebSocket channels terminated.');
      await loadRemoteState();
    } catch (err) {
      setStatusMsg(err instanceof Error ? err.message : 'Failed to revoke device.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="ws-surface" aria-label="Remote Devices and Tunnels">
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <Smartphone size={14} color="var(--color-info)" />
          <span className="ws-section-title">REMOTE DEVICES &amp; QR PAIRING</span>
        </div>
        <div className="ws-toolbar-group">
          <span className="ws-pill">{devices.length} PAIRED</span>
          <button
            type="button"
            aria-label="Refresh paired devices"
            className="ws-icon-btn"
            onClick={() => void loadRemoteState()}
          >
            <RefreshCw size={12} />
          </button>
          {onOpenSetup && (
            <button type="button" className="ws-btn-subtle" onClick={onOpenSetup}>
              <Settings2 size={12} />
              <span>OPEN SETUP HUB</span>
            </button>
          )}
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
        {tunnel && (
          <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap', fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-secondary)' }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
              <Wifi size={12} /> LAN TLS: {tunnel.lan_enabled ? tunnel.lan_url : 'off'}
            </span>
            <span>Tailscale: {tunnel.tailscale_connected ? tunnel.tailscale_https_url || tunnel.tailscale_ip : 'off'}</span>
            <span>Cloudflare: {tunnel.cloudflare_enabled ? tunnel.cloudflare_url : 'off'}</span>
          </div>
        )}

        <div>
          <button
            type="button"
            className="ws-btn-primary"
            disabled={!isAuthenticated || busy}
            onClick={() => void handleGenerateQr()}
          >
            <QrCode size={13} />
            <span>PAIR NEW DEVICE (QR)</span>
          </button>
        </div>

        {challenge && (
          <div style={{ display: 'flex', gap: '12px', alignItems: 'center', flexWrap: 'wrap', padding: '10px', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)' }}>
            {qrDataUrl && <img src={qrDataUrl} alt="Device Pairing QR" width={120} height={120} />}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontFamily: 'var(--font-mono)', fontSize: '12px' }}>
              <strong>OTP: {challenge.otp_code}</strong>
              <span style={{ fontSize: '11px', color: 'var(--color-ink-muted)', wordBreak: 'break-all' }}>{challenge.qr_uri}</span>
            </div>
          </div>
        )}

        {devices.length === 0 ? (
          <div style={{ fontSize: '12px', color: 'var(--color-ink-muted)', fontFamily: 'var(--font-mono)' }}>
            No remote mobile or desktop companion devices paired yet.
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {devices.map((dev) => (
              <div
                key={dev.id}
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '10px',
                  flexWrap: 'wrap',
                  padding: '8px 10px',
                  border: '1px solid var(--color-rule-soft)',
                  borderRadius: 'var(--radius-sm)',
                }}
              >
                <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                  <span style={{ fontSize: '12.5px', fontWeight: 600 }}>{dev.device_name}</span>
                  <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                    {dev.platform.toUpperCase()} · IP {dev.last_ip || 'N/A'} · WS {dev.active_ws_count}
                  </span>
                </div>

                {confirmRevokeId === dev.id ? (
                  <div style={{ display: 'flex', gap: '6px' }}>
                    <button
                      type="button"
                      className="ws-btn-danger"
                      disabled={busy}
                      onClick={() => void handleRevokeDevice(dev.id)}
                    >
                      CONFIRM REVOKE
                    </button>
                    <button
                      type="button"
                      className="ws-btn-subtle"
                      onClick={() => setConfirmRevokeId(null)}
                    >
                      CANCEL
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="ws-btn-subtle"
                    onClick={() => setConfirmRevokeId(dev.id)}
                  >
                    <Trash2 size={12} />
                    <span>REVOKE</span>
                  </button>
                )}
              </div>
            ))}
          </div>
        )}

        {statusMsg && (
          <div role="status" style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink)' }}>
            {statusMsg}
          </div>
        )}
      </div>
    </section>
  );
};
