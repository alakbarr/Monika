import React, { useCallback, useEffect, useState } from 'react';
import { QrCode, Server, Settings, X } from 'lucide-react';
import { ApiError, requestNodeDirect } from '../../lib/apiClient';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { getNativeBridge } from '../../lib/nativeBridge';
import { nodeRegistry, normalizeNodeEndpoint, parsePairingUri } from '../../lib/nodeRegistry';
import type { PairExchangeResponse } from '../../types/openapi';

interface AddNodeModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess?: (nodeId: string) => void;
}

export const AddNodeModal: React.FC<AddNodeModalProps> = ({ isOpen, onClose, onSuccess }) => {
  const [locale] = useLocale();
  const t = COPY[locale];
  const [pairingUri, setPairingUri] = useState('');
  const [endpoint, setEndpoint] = useState('');
  const [otpCode, setOtpCode] = useState('');
  const [label, setLabel] = useState('');
  const [certPin, setCertPin] = useState('');
  const [deviceName, setDeviceName] = useState('Monika Client');
  const [busy, setBusy] = useState(false);
  const [scanningQr, setScanningQr] = useState(false);
  const [cameraPermissionDenied, setCameraPermissionDenied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const stopQrScan = useCallback(async () => {
    setScanningQr(false);
    if (typeof document !== 'undefined') {
      document.documentElement.classList.remove('monika-qr-scanning');
    }
    await getNativeBridge().cancelQrScan?.();
  }, []);

  useEffect(() => {
    if (!isOpen) {
      setScanningQr(false);
      if (typeof document !== 'undefined') {
        document.documentElement.classList.remove('monika-qr-scanning');
      }
      return;
    }
    setError(null);
    setCameraPermissionDenied(false);
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        if (scanningQr) {
          void stopQrScan();
        } else {
          onClose();
        }
      }
    };
    const handleAndroidBackCancel = () => {
      void stopQrScan();
    };
    window.addEventListener('keydown', handleKey);
    window.addEventListener('monika:cancel-qr-scan', handleAndroidBackCancel);
    return () => {
      window.removeEventListener('keydown', handleKey);
      window.removeEventListener('monika:cancel-qr-scan', handleAndroidBackCancel);
    };
  }, [isOpen, onClose, scanningQr, stopQrScan]);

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
    setCameraPermissionDenied(false);
    const bridge = getNativeBridge();
    const isAndroid = bridge.getPlatform() === 'tauri-android';

    if (isAndroid && bridge.scanQrCodeDetailed) {
      setScanningQr(true);
      if (typeof document !== 'undefined') {
        document.documentElement.classList.add('monika-qr-scanning');
      }
      try {
        const outcome = await bridge.scanQrCodeDetailed({ windowed: true });
        if (outcome.status === 'ok') {
          setPairingUri(outcome.content);
          applyUriFields(outcome.content);
        } else if (outcome.status === 'denied') {
          setCameraPermissionDenied(true);
          setError(outcome.message);
        } else if (outcome.status !== 'cancelled') {
          setError(outcome.message);
        }
      } finally {
        setScanningQr(false);
        if (typeof document !== 'undefined') {
          document.documentElement.classList.remove('monika-qr-scanning');
        }
      }
      return;
    }

    const scanned = await bridge.scanQrCode();
    if (!scanned) {
      setError('QR scanner unavailable on browser. Paste the monika://pair URI or enter OTP below.');
      return;
    }
    setPairingUri(scanned);
    applyUriFields(scanned);
  };

  if (scanningQr) {
    return (
      <div
        role="dialog"
        aria-modal="true"
        aria-label="QR Scanner Viewfinder"
        style={{
          position: 'fixed',
          inset: 0,
          zIndex: 10050,
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'space-between',
          alignItems: 'center',
          padding:
            'calc(24px + env(safe-area-inset-top, 0px)) 20px calc(32px + env(safe-area-inset-bottom, 0px)) 20px',
          background: 'transparent',
          pointerEvents: 'auto',
        }}
      >
        <div
          className="ws-pill"
          style={{
            background: 'rgba(11, 14, 17, 0.85)',
            color: '#F8FAFC',
            border: '1px solid rgba(255,255,255,0.2)',
            padding: '8px 14px',
          }}
        >
          Arahkan kamera ke QR Pairing Monika
        </div>
        <div
          style={{
            width: '240px',
            height: '240px',
            borderRadius: '16px',
            border: '2px solid var(--color-gain)',
            boxShadow: '0 0 0 9999px rgba(0, 0, 0, 0.45)',
            pointerEvents: 'none',
          }}
        />
        <button
          type="button"
          className="ws-btn-primary"
          style={{ minHeight: '48px', minWidth: '180px', justifyContent: 'center' }}
          onClick={() => void stopQrScan()}
        >
          <X size={16} />
          <span>{t.qrCancelBtn}</span>
        </button>
      </div>
    );
  }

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
            <div
              role="alert"
              style={{
                fontSize: '12px',
                fontFamily: 'var(--font-mono)',
                color: 'var(--color-loss)',
                display: 'flex',
                flexDirection: 'column',
                gap: '8px',
              }}
            >
              <span>{error}</span>
              {cameraPermissionDenied && (
                <button
                  type="button"
                  className="ws-btn-subtle"
                  style={{ alignSelf: 'flex-start' }}
                  onClick={() => void getNativeBridge().openCameraSettings?.()}
                >
                  <Settings size={13} />
                  <span>{t.qrOpenSettingsBtn}</span>
                </button>
              )}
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
