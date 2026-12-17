import React, { useEffect, useRef, useState } from 'react';
import QRCode from 'qrcode';
import { Copy, QrCode, Server, ShieldAlert, Wifi } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { getNativeBridge } from '../../lib/nativeBridge';
import type { PairChallengeResponse, TunnelStatusResponse } from '../../types/openapi';

interface StepRemoteConnectProps {
  pairedDevicesCount: number;
  onOpenAddNode: () => void;
}

export const StepRemoteConnect: React.FC<StepRemoteConnectProps> = ({
  pairedDevicesCount,
  onOpenAddNode,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];

  const [tunnel, setTunnel] = useState<TunnelStatusResponse | null>(null);
  const [challenge, setChallenge] = useState<PairChallengeResponse | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState<string>('');
  const [secondsLeft, setSecondsLeft] = useState<number>(0);
  const [cfToken, setCfToken] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const copyTimerRef = useRef<number | undefined>(undefined);

  useEffect(() => {
    return () => {
      window.clearTimeout(copyTimerRef.current);
    };
  }, []);

  useEffect(() => {
    let active = true;
    api
      .tunnelStatus()
      .then((res) => {
        if (active) setTunnel(res);
      })
      .catch(() => {
        // tunnel diagnostics optional if backend offline
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!challenge) return;
    const expiryMs = Date.parse(challenge.expires_at);
    const updateTick = () => {
      const rem = Number.isFinite(expiryMs)
        ? Math.max(0, Math.floor((expiryMs - Date.now()) / 1000))
        : 0;
      setSecondsLeft(rem);
    };
    updateTick();
    const timer = window.setInterval(updateTick, 1000);
    return () => window.clearInterval(timer);
  }, [challenge]);

  const handleGenerateQr = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.createPairChallenge(120);
      setChallenge(res);
      const dataUrl = await QRCode.toDataURL(res.qr_uri, { width: 180, margin: 1 });
      setQrDataUrl(dataUrl);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to generate pairing QR challenge.');
    } finally {
      setBusy(false);
    }
  };

  const handleCopyUri = async (uri: string) => {
    try {
      await getNativeBridge().copyToClipboard(uri);
      setCopied(true);
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // clipboard blocked
    }
  };

  const handleConfigureTunnel = async (patch: {
    enable_lan_tls?: boolean;
    enable_tailscale_serve?: boolean;
    cloudflare_tunnel_token?: string;
  }) => {
    setError(null);
    try {
      const updated = await api.configureTunnel(patch);
      setTunnel(updated);
      if (patch.cloudflare_tunnel_token) setCfToken('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Tunnel configuration error.');
    }
  };

  return (
    <section className="ws-surface" aria-label={t.step3Title}>
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <QrCode size={15} color="var(--color-gain)" />
          <span className="ws-section-title">{t.step3Title.toUpperCase()}</span>
        </div>
        <span className={`ws-pill ${pairedDevicesCount > 0 ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
          PAIRED DEVICES: {pairedDevicesCount}
        </span>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <p style={{ margin: 0, fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
          {t.step3Desc}
        </p>

        {tunnel && (
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-sm)',
              border: '1px solid var(--color-rule-soft)',
              background: 'var(--color-well-sunken)',
              display: 'flex',
              flexDirection: 'column',
              gap: '6px',
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
            }}
          >
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', alignItems: 'center' }}>
              <Wifi size={13} />
              <span>LAN TLS: {tunnel.lan_enabled ? tunnel.lan_url || 'enabled' : 'disabled'}</span>
              <span>| Tailscale: {tunnel.tailscale_connected ? tunnel.tailscale_https_url || tunnel.tailscale_ip : 'offline'}</span>
              <span>| Cloudflare: {tunnel.cloudflare_enabled ? tunnel.cloudflare_url || 'active' : 'off'}</span>
            </div>
            {tunnel.lan_network_profile === 'public' && (
              <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: 'var(--color-warn)' }}>
                <ShieldAlert size={13} />
                <span>Public Wi-Fi profile detected — LAN TLS port 8443 stays restricted to Private profile (G47).</span>
              </div>
            )}
            <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginTop: '4px' }}>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => void handleConfigureTunnel({ enable_lan_tls: !tunnel.lan_enabled })}
              >
                {tunnel.lan_enabled ? 'Disable LAN TLS' : 'Enable LAN TLS'}
              </button>
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => void handleConfigureTunnel({ enable_tailscale_serve: !tunnel.tailscale_connected })}
              >
                Toggle Tailscale Serve
              </button>
            </div>
            <div style={{ display: 'flex', gap: '6px', marginTop: '4px', flexWrap: 'wrap' }}>
              <input
                aria-label="Cloudflare Tunnel Token"
                type="password"
                className="ws-input"
                style={{ flex: 1, minWidth: '180px' }}
                placeholder="Cloudflare Named Tunnel token (optional)"
                value={cfToken}
                onChange={(e) => setCfToken(e.target.value)}
              />
              <button
                type="button"
                className="ws-btn-subtle"
                disabled={!cfToken.trim()}
                onClick={() => void handleConfigureTunnel({ cloudflare_tunnel_token: cfToken.trim() })}
              >
                Save CF Token
              </button>
            </div>
          </div>
        )}

        <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
          <button type="button" className="ws-btn-primary" disabled={busy} onClick={() => void handleGenerateQr()}>
            <QrCode size={13} />
            <span>{busy ? 'Generating...' : t.step3GenQrBtn}</span>
          </button>
          <button type="button" className="ws-btn-subtle" onClick={onOpenAddNode}>
            <Server size={13} />
            <span>{t.step3ConnectVpsBtn}</span>
          </button>
        </div>

        {challenge && (
          <div
            style={{
              display: 'flex',
              gap: '16px',
              alignItems: 'center',
              flexWrap: 'wrap',
              padding: '12px',
              border: '1px solid var(--color-rule)',
              borderRadius: 'var(--radius-sm)',
              background: 'var(--color-canvas)',
            }}
          >
            {qrDataUrl && (
              <img
                src={qrDataUrl}
                alt="Monika Pairing QR Code"
                width={140}
                height={140}
                style={{ border: '1px solid var(--color-rule-soft)', borderRadius: '4px' }}
              />
            )}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', flex: 1, minWidth: '200px' }}>
              <div style={{ fontFamily: 'var(--font-mono)', fontSize: '18px', fontWeight: 700, letterSpacing: '0.12em' }}>
                {challenge.otp_code}
              </div>
              <div style={{ fontSize: '11.5px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                Expires in {secondsLeft}s · URI {challenge.qr_uri.length} bytes
              </div>
              <div style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', wordBreak: 'break-all', color: 'var(--color-ink-secondary)' }}>
                {challenge.qr_uri}
              </div>
              <div>
                <button type="button" className="ws-btn-subtle" onClick={() => void handleCopyUri(challenge.qr_uri)}>
                  <Copy size={12} />
                  <span>{copied ? 'Copied' : t.step3CopyUriBtn}</span>
                </button>
              </div>
            </div>
          </div>
        )}

        {error && (
          <div role="alert" style={{ color: 'var(--color-loss)', fontSize: '12px', fontFamily: 'var(--font-mono)' }}>
            {error}
          </div>
        )}
      </div>
    </section>
  );
};
