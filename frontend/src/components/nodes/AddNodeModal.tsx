import React, { useEffect, useState } from 'react';
import { QrCode, Server, X } from 'lucide-react';
import { ApiError, requestNodeDirect } from '../../lib/apiClient';
import { getNativeBridge } from '../../lib/nativeBridge';
import { nodeRegistry, normalizeNodeEndpoint, parsePairingUri } from '../../lib/nodeRegistry';
import type { PairExchangeResponse } from '../../types/openapi';

interface AddNodeModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (nodeId: string) => void;
}

export const AddNodeModal: React.FC<AddNodeModalProps> = ({ isOpen, onClose, onSuccess }) => {
  const [pairingUri, setPairingUri] = useState('');
  const [endpoint, setEndpoint] = useState('');
  const [otpCode, setOtpCode] = useState('');
  const [label, setLabel] = useState('');
  const [certPin, setCertPin] = useState('');
  const [deviceName, setDeviceName] = useState('Monika Client');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setError(null);
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const applyUriFields = (raw: string): boolean => {
    try {
      const parsed = parsePairingUri(raw);
      if (parsed.endpoints.length > 0) setEndpoint(parsed.endpoints.join(', '));
      setOtpCode(parsed.otpCode);
      if (parsed.certPinSha256) setCertPin(parsed.certPinSha256);
      if (parsed.label) setLabel(parsed.label);
      setError(null);
      return true;
    } catch (err) {
      setError(String(err).replace(/^Error:\s*/, ''));
      return false;
    }
  };

  const handleScanQr = async () => {
    setError(null);
    const scanned = await getNativeBridge().scanQrCode();
    if (!scanned) {
      setError('QR scanner unavailable on browser. Paste the monika://pair URI or enter OTP below.');
      return;
    }
    setPairingUri(scanned);
    applyUriFields(scanned);
  };

  const handleUriChange = (val: string) => {
    setPairingUri(val);
    if (val.trim().toLowerCase().startsWith('monika://pair?')) {
      try {
        const parsed = parsePairingUri(val);
        if (parsed.endpoints.length > 0) setEndpoint(parsed.endpoints.join(', '));
        setOtpCode(parsed.otpCode);
        if (parsed.certPinSha256) setCertPin(parsed.certPinSha256);
        if (parsed.label) setLabel(parsed.label);
        setError(null);
      } catch {
        // user may still be typing/pasting URI
      }
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (pairingUri.trim() && !endpoint.trim()) {
      if (!applyUriFields(pairingUri)) return;
    }

    const rawEndpoints = endpoint
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (rawEndpoints.length === 0) {
      setError('Node endpoint URL is required.');
      return;
    }

    let normalizedEndpoints: string[];
    try {
      normalizedEndpoints = rawEndpoints.map((ep) => normalizeNodeEndpoint(ep));
    } catch (err) {
      setError(String(err).replace(/^Error:\s*/, ''));
      return;
    }

    const cleanOtp = otpCode.trim().toUpperCase();
    if (cleanOtp.length < 4) {
      setError('Pairing OTP code (XXXX-XXXX) is required.');
      return;
    }

    const bridgePlatform = getNativeBridge().getPlatform();
    const exchangePlatform: 'android' | 'windows' = bridgePlatform === 'tauri-android' ? 'android' : 'windows';

    setBusy(true);
    try {
      let exchangeRes: PairExchangeResponse | null = null;
      let winningEndpoint = normalizedEndpoints[0];
      let lastErr: unknown = null;

      for (const candidateEp of normalizedEndpoints) {
        try {
          exchangeRes = await requestNodeDirect<PairExchangeResponse>(
            candidateEp,
            '/remote/pair/exchange',
            {
              method: 'POST',
              body: {
                otp_code: cleanOtp,
                device_name: deviceName.trim() || 'Monika Client',
                platform: exchangePlatform,
              },
              certPinSha256: certPin.trim() || undefined,
            },
          );
          winningEndpoint = candidateEp;
          break;
        } catch (err) {
          lastErr = err;
          // Fail fast on HTTP API errors (401/403/429/400) so OTP attempts are never wasted
          if (err instanceof ApiError) {
            throw err;
          }
        }
      }

      if (!exchangeRes) {
        throw lastErr;
      }

      const id = exchangeRes.node_identity;
      await nodeRegistry.upsertNode(
        {
          nodeId: id.node_id,
          label: label.trim() || id.label || id.node_id,
          mode: id.deployment_mode === 'vps' ? 'vps' : 'local',
          endpoints: normalizedEndpoints,
          certPinSha256: certPin.trim() || undefined,
          authKind: 'device_token',
          lastHealthyEndpoint: winningEndpoint,
        },
        exchangeRes.device_token,
      );
      await nodeRegistry.switchActiveNode(id.node_id);
      onSuccess?.(id.node_id);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Pairing exchange failed.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Add Remote Node"
      className="swiss-modal-scrim retro-modal-scrim"
      style={{ zIndex: 10020, padding: '16px' }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="ws-surface"
        style={{
          width: '100%',
          maxWidth: '500px',
          background: 'var(--color-canvas)',
          border: '1px solid var(--color-rule-strong)',
        }}
      >
        <div className="ws-section-head">
          <div className="ws-toolbar-group">
            <Server size={15} color="var(--color-info)" />
            <span className="ws-section-title">CONNECT MONIKA NODE / VPS</span>
          </div>
          <button type="button" aria-label="Close Add Node Modal" className="ws-icon-btn" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
          <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>
            <button type="button" className="ws-btn-subtle" onClick={() => void handleScanQr()}>
              <QrCode size={13} />
              <span>Scan QR Code</span>
            </button>
            <button
              type="button"
              className="ws-btn-subtle"
              disabled={!pairingUri.trim()}
              onClick={() => applyUriFields(pairingUri)}
            >
              Parse URI
            </button>
          </div>

          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              PAIRING URI (MONIKA://PAIR?...)
            </span>
            <input
              aria-label="Pairing URI"
              type="text"
              className="ws-input"
              placeholder="monika://pair?e=https://vps.ts.net&c=XXXX-XXXX&p=..."
              value={pairingUri}
              onChange={(e) => handleUriChange(e.target.value)}
            />
          </label>

          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              NODE ENDPOINT(S) (COMMA-SEPARATED PRIORITY)
            </span>
            <input
              aria-label="Node Endpoint URL"
              type="text"
              className="ws-input"
              placeholder="https://vps.tailnet.ts.net, https://192.168.1.50:8443"
              value={endpoint}
              onChange={(e) => setEndpoint(e.target.value)}
            />
          </label>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                OTP CODE
              </span>
              <input
                aria-label="Pairing OTP Code"
                type="text"
                className="ws-input"
                placeholder="ABCD-EFGH"
                value={otpCode}
                onChange={(e) => setOtpCode(e.target.value)}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                NODE LABEL
              </span>
              <input
                aria-label="Node Friendly Label"
                type="text"
                className="ws-input"
                placeholder="VPS Singapura"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </label>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px' }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                THIS DEVICE NAME
              </span>
              <input
                aria-label="Client Device Name"
                type="text"
                className="ws-input"
                value={deviceName}
                onChange={(e) => setDeviceName(e.target.value)}
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
              <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
                CERT SHA-256 PIN (OPTIONAL)
              </span>
              <input
                aria-label="Certificate Pin SHA-256"
                type="text"
                className="ws-input"
                placeholder="43-char base64url pin"
                value={certPin}
                onChange={(e) => setCertPin(e.target.value)}
              />
            </label>
          </div>

          {error && (
            <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
              {error}
            </div>
          )}

          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '4px' }}>
            <button type="button" className="ws-btn-subtle" onClick={onClose}>
              Cancel
            </button>
            <button type="submit" className="ws-btn-primary" disabled={busy}>
              {busy ? 'Pairing...' : 'Pair & Connect'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
