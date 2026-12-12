import React, { useEffect, useRef, useState } from 'react';
import { ArrowLeftRight, Fingerprint, Lock, Plus, Settings2 } from 'lucide-react';
import { COPY, useLocale } from '../../lib/i18nCopy';
import { getNativeBridge } from '../../lib/nativeBridge';
import { nodeRegistry } from '../../lib/nodeRegistry';
import { deriveExecutionMode, useDashboardStore } from '../../store/dashboardStore';
import { NodeSwitcherBar } from '../nodes/NodeSwitcherBar';
import { AgentChatPanel } from '../panels/AgentChatPanel';
import { RiskPanel } from '../panels/RiskPanel';
import { MonikaInfiniteIcon } from '../ui/MonikaInfiniteIcon';
import { MobileBottomNav, type MobileTabId } from './MobileBottomNav';
import { MobileCockpitView } from './MobileCockpitView';
import { MobileEmergencyKillCard } from './MobileEmergencyKillCard';
import { MobilePositionsApprovals } from './MobilePositionsApprovals';

const BIOMETRIC_RELOCK_MS = 5 * 60 * 1000;

interface MobileRemoteShellProps {
  onOpenAddNode: () => void;
  onOpenSyncVps: () => void;
  onOpenSetup: () => void;
}

export const MobileRemoteShell: React.FC<MobileRemoteShellProps> = ({
  onOpenAddNode,
  onOpenSyncVps,
  onOpenSetup,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];
  const { overview, riskState, paperStats } = useDashboardStore();

  const [tab, setTab] = useState<MobileTabId>('cockpit');
  const [biometricLocked, setBiometricLocked] = useState(false);
  const [unlockError, setUnlockError] = useState<string | null>(null);
  const hiddenAtRef = useRef<number | null>(null);

  // G40: Re-lock session onResume if app stayed hidden > 5 minutes (JS + native Android monotonic latch)
  useEffect(() => {
    const bridge = getNativeBridge();
    let unlistenNativeLock: (() => void) | null = null;

    const syncNativeLock = () => {
      const currentBridge = getNativeBridge();
      if (currentBridge.getPlatform() !== 'tauri-android' || !currentBridge.checkNativeSessionLock) {
        return;
      }
      void currentBridge.checkNativeSessionLock().then((state) => {
        if (state.locked) {
          setBiometricLocked(true);
        }
      });
    };

    syncNativeLock();
    if (bridge.getPlatform() === 'tauri-android') {
      if (bridge.ensureNotificationPermission) {
        void bridge.ensureNotificationPermission();
      }
      if (bridge.subscribeTauriEvent) {
        void bridge
          .subscribeTauriEvent<{ locked?: boolean }>('sessionLocked', (payload) => {
            if (payload?.locked !== false) {
              setBiometricLocked(true);
            }
          })
          .then((unlisten) => {
            unlistenNativeLock = unlisten;
          })
          .catch(() => {});
      }
    }

    const handleVisibility = () => {
      if (document.hidden) {
        hiddenAtRef.current = Date.now();
        return;
      }
      if (hiddenAtRef.current !== null) {
        const elapsed = Date.now() - hiddenAtRef.current;
        hiddenAtRef.current = null;
        if (elapsed > BIOMETRIC_RELOCK_MS) {
          setBiometricLocked(true);
        }
      }
      syncNativeLock();
    };

    const handleOnline = () => {
      void nodeRegistry.probeAndFailoverActiveNode();
    };

    document.addEventListener('visibilitychange', handleVisibility);
    window.addEventListener('online', handleOnline);
    return () => {
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('online', handleOnline);
      unlistenNativeLock?.();
    };
  }, []);

  const handleManualLock = () => {
    setBiometricLocked(true);
    const bridge = getNativeBridge();
    if (bridge.getPlatform() === 'tauri-android' && bridge.syncNativeSessionLock) {
      void bridge.syncNativeSessionLock(true);
    }
  };

  const handleUnlock = async () => {
    setUnlockError(null);
    const bridge = getNativeBridge();
    if (bridge.getPlatform() === 'tauri-android') {
      const ok = await bridge.authenticateBiometric('Unlock Monika Remote');
      if (!ok) {
        setUnlockError('Biometric authentication required to unlock.');
        return;
      }
      if (bridge.syncNativeSessionLock) {
        await bridge.syncNativeSessionLock(false);
      }
    }
    setBiometricLocked(false);
  };

  const isLive = deriveExecutionMode(overview, riskState) === 'LIVE';
  const totalPaperTrades = paperStats?.total_trades ?? 0;

  if (biometricLocked) {
    return (
      <main
        role="main"
        style={{
          minHeight: '100vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: '24px 16px',
          background: 'var(--color-canvas)',
        }}
      >
        <section
          className="ws-surface"
          aria-label="Session Locked"
          style={{ width: '100%', maxWidth: '380px', padding: '24px', textAlign: 'center', display: 'flex', flexDirection: 'column', gap: '14px' }}
        >
          <div style={{ display: 'flex', justifyContent: 'center' }}>
            <Lock size={28} color="var(--color-warn)" />
          </div>
          <p style={{ margin: 0, fontSize: '13px', color: 'var(--color-ink)' }}>{t.mobileBiometricLocked}</p>
          <button
            type="button"
            className="ws-btn-primary"
            style={{ minHeight: '48px', justifyContent: 'center' }}
            onClick={() => void handleUnlock()}
          >
            <Fingerprint size={16} />
            <span>{t.mobileBiometricUnlockBtn}</span>
          </button>
          {unlockError && (
            <div role="alert" style={{ fontSize: '12px', fontFamily: 'var(--font-mono)', color: 'var(--color-loss)' }}>
              {unlockError}
            </div>
          )}
        </section>
      </main>
    );
  }

  return (
    <div style={{ minHeight: '100vh', display: 'flex', flexDirection: 'column', background: 'var(--color-canvas)' }}>
      <header
        style={{
          position: 'sticky',
          top: 0,
          zIndex: 200,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '8px',
          padding: 'calc(8px + env(safe-area-inset-top, 0px)) 12px 8px 12px',
          background: 'var(--color-glass-chrome)',
          borderBottom: '1px solid var(--color-rule)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
          <MonikaInfiniteIcon size={17} />
          <span className={`monika-mode-pill ${isLive ? 'monika-mode-pill--live' : 'monika-mode-pill--paper'}`}>
            {isLive ? '■ LIVE' : `◆ PAPER ${totalPaperTrades}/50`}
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
          <NodeSwitcherBar
            onOpenAddNode={onOpenAddNode}
            onOpenSyncVps={onOpenSyncVps}
            onOpenSetup={onOpenSetup}
          />
          <button
            type="button"
            aria-label="Lock session"
            className="ws-icon-btn"
            onClick={handleManualLock}
          >
            <Lock size={13} />
          </button>
        </div>
      </header>

      <main role="main" style={{ flex: 1, padding: '12px 12px calc(76px + env(safe-area-inset-bottom, 0px)) 12px' }}>
        {tab === 'cockpit' && <MobileCockpitView />}
        {tab === 'positions' && <MobilePositionsApprovals />}
        {tab === 'chat' && <AgentChatPanel />}
        {tab === 'risk' && <RiskPanel />}
        {tab === 'control' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <MobileEmergencyKillCard />
            <section className="ws-surface" aria-label="Node Controls">
              <div className="ws-section-head">
                <span className="ws-section-title">REMOTE NODE &amp; SETUP</span>
              </div>
              <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                <button type="button" className="ws-btn-subtle" style={{ minHeight: '44px' }} onClick={onOpenAddNode}>
                  <Plus size={14} />
                  <span>{t.nodeAddBtn}</span>
                </button>
                <button type="button" className="ws-btn-subtle" style={{ minHeight: '44px' }} onClick={onOpenSyncVps}>
                  <ArrowLeftRight size={14} />
                  <span>{t.nodeSyncBtn}</span>
                </button>
                <button type="button" className="ws-btn-subtle" style={{ minHeight: '44px' }} onClick={onOpenSetup}>
                  <Settings2 size={14} />
                  <span>{t.nodeSetupBtn}</span>
                </button>
              </div>
            </section>
          </div>
        )}
      </main>

      <MobileBottomNav activeTab={tab} onSelectTab={setTab} />
    </div>
  );
};
