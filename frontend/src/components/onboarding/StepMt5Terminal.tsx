import React, { useEffect, useState } from 'react';
import { Activity, CheckCircle2, Cpu, ShieldCheck } from 'lucide-react';
import { api } from '../../lib/api';
import { COPY, useLocale } from '../../lib/i18nCopy';
import type { Mt5TerminalCandidate, OnboardingStatusResponse } from '../../types/openapi';

interface StepMt5TerminalProps {
  status: OnboardingStatusResponse | null;
  onRefreshStatus: () => Promise<void>;
  onSkipToSimulation: () => void;
}

export const StepMt5Terminal: React.FC<StepMt5TerminalProps> = ({
  status,
  onRefreshStatus,
  onSkipToSimulation,
}) => {
  const [locale] = useLocale();
  const t = COPY[locale];

  const [terminals, setTerminals] = useState<Mt5TerminalCandidate[]>(status?.mt5_terminals ?? []);
  const [selectedDataDir, setSelectedDataDir] = useState<string>(status?.mt5_terminals?.[0]?.data_dir ?? '');
  const [login, setLogin] = useState('');
  const [password, setPassword] = useState('');
  const [server, setServer] = useState('');
  const [busy, setBusy] = useState(false);
  const [eaBusy, setEaBusy] = useState(false);
  const [pollActive, setPollActive] = useState(true);
  const [feedback, setFeedback] = useState<{ ok: boolean; msg: string } | null>(null);

  useEffect(() => {
    let active = true;
    api
      .onboardingMt5Terminals()
      .then((res) => {
        if (!active) return;
        const list = res.terminals ?? [];
        setTerminals(list);
        if (list.length > 0) {
          setSelectedDataDir((prev) => prev || list[0].data_dir);
        }
      })
      .catch(() => {
        // leave detected list empty when offline
      });
    return () => {
      active = false;
    };
  }, []);

  // Live 2s EA heartbeat polling until heartbeat & magic match
  const eaLiveReady = Boolean(status?.ea_heartbeat_alive && status?.ea_magic_match);
  useEffect(() => {
    if (!pollActive || eaLiveReady) return;
    const timer = window.setInterval(() => {
      void onRefreshStatus();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [pollActive, eaLiveReady, onRefreshStatus]);

  const selectedTerminal = terminals.find((cand) => cand.data_dir === selectedDataDir) ?? terminals[0];

  const handleProbeMt5 = async (e: React.FormEvent) => {
    e.preventDefault();
    const numericLogin = Number.parseInt(login.trim(), 10);
    if (!Number.isFinite(numericLogin) || numericLogin < 1 || !password.trim() || !server.trim()) {
      setFeedback({ ok: false, msg: 'Valid MT5 login, password, and server are required.' });
      return;
    }
    setBusy(true);
    setFeedback(null);
    try {
      const res = await api.probeMt5({
        login: numericLogin,
        password: password.trim(),
        server: server.trim(),
        terminal_exe: selectedTerminal?.terminal_exe || undefined,
        save: true,
        auto_install_ea: true,
      });
      setFeedback({
        ok: Boolean(res.ok),
        msg: res.ok
          ? `MT5 Connected (${res.account_name || server}) · Balance ${res.balance ?? 0} ${res.currency || ''}`
          : res.message || 'MT5 login probe failed.',
      });
      if (res.ok) {
        setPassword('');
        await onRefreshStatus();
      }
    } catch (err) {
      setFeedback({ ok: false, msg: err instanceof Error ? err.message : 'MT5 probe failed.' });
    } finally {
      setBusy(false);
    }
  };

  const handleInstallEa = async () => {
    const targetDir = selectedDataDir.trim();
    if (!targetDir) {
      setFeedback({ ok: false, msg: 'Select or enter an MT5 terminal data folder first.' });
      return;
    }
    setEaBusy(true);
    setFeedback(null);
    try {
      const res = await api.installEa({ terminal_data_dir: targetDir });
      setFeedback({
        ok: Boolean(res.installed),
        msg: res.message || (res.installed ? `EA installed at ${res.target_path}` : 'EA install failed.'),
      });
      await onRefreshStatus();
    } catch (err) {
      setFeedback({ ok: false, msg: err instanceof Error ? err.message : 'EA installation error.' });
    } finally {
      setEaBusy(false);
    }
  };

  return (
    <section className="ws-surface" aria-label={t.step2Title}>
      <div className="ws-section-head">
        <div className="ws-toolbar-group">
          <Cpu size={15} color="var(--color-info)" />
          <span className="ws-section-title">{t.step2Title.toUpperCase()}</span>
        </div>
        <div className="ws-toolbar-group">
          <span className={`ws-pill ${status?.mt5_connected ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
            {status?.mt5_connected ? 'MT5 OK' : 'MT5 UNLINKED'}
          </span>
          <span className={`ws-pill ${eaLiveReady ? 'ws-pill--gain' : 'ws-pill--warn'}`}>
            {eaLiveReady ? 'EA HEARTBEAT LIVE' : 'EA WATCHDOG WAITING'}
          </span>
        </div>
      </div>

      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
        <p style={{ margin: 0, fontSize: '13px', color: 'var(--color-ink-secondary)', lineHeight: 1.5 }}>
          {t.step2Desc}
        </p>

        {terminals.length > 0 && (
          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
              DETECTED MT5 TERMINALS ({terminals.length})
            </span>
            <select
              aria-label="Detected MT5 Terminal"
              className="ws-select"
              value={selectedDataDir}
              onChange={(e) => setSelectedDataDir(e.target.value)}
            >
              {terminals.map((cand) => (
                <option key={cand.data_dir} value={cand.data_dir}>
                  {cand.install_dir || cand.data_dir} {cand.ea_sha256_match ? '✓ EA Verified' : ''}
                </option>
              ))}
            </select>
          </label>
        )}

        <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>
            TERMINAL DATA FOLDER
          </span>
          <input
            aria-label="Terminal Data Directory"
            type="text"
            className="ws-input"
            placeholder="C:\\Users\\...\\MetaQuotes\\Terminal\\..."
            value={selectedDataDir}
            onChange={(e) => setSelectedDataDir(e.target.value)}
          />
        </label>

        <form onSubmit={(e) => void handleProbeMt5(e)} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: '10px' }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>LOGIN</span>
            <input
              aria-label="MT5 Login"
              type="text"
              inputMode="numeric"
              className="ws-input"
              placeholder="12345678"
              value={login}
              onChange={(e) => setLogin(e.target.value)}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>PASSWORD</span>
            <input
              aria-label="MT5 Password"
              type="password"
              className="ws-input"
              placeholder="••••••••"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
            <span style={{ fontSize: '11px', fontFamily: 'var(--font-mono)', color: 'var(--color-ink-muted)' }}>SERVER</span>
            <input
              aria-label="MT5 Server"
              type="text"
              className="ws-input"
              placeholder="MetaQuotes-Demo"
              value={server}
              onChange={(e) => setServer(e.target.value)}
            />
          </label>
          <div style={{ gridColumn: '1 / -1', display: 'flex', gap: '8px', flexWrap: 'wrap', marginTop: '4px' }}>
            <button type="submit" className="ws-btn-primary" disabled={busy}>
              <ShieldCheck size={13} />
              <span>{busy ? 'Probing MT5...' : t.step2ProbeBtn}</span>
            </button>
            <button type="button" className="ws-btn-subtle" disabled={eaBusy} onClick={() => void handleInstallEa()}>
              <span>{eaBusy ? 'Installing...' : t.step2InstallEaBtn}</span>
            </button>
            <button type="button" className="ws-btn-subtle" onClick={() => setPollActive((p) => !p)}>
              <Activity size={13} />
              <span>{pollActive && !eaLiveReady ? 'Live Poll: 2s ON' : 'Live Poll: PAUSED'}</span>
            </button>
            <button type="button" className="ws-btn-subtle" onClick={onSkipToSimulation}>
              <span>{t.step2SimBtn}</span>
            </button>
          </div>
        </form>

        {feedback && (
          <div
            role={feedback.ok ? 'status' : 'alert'}
            style={{
              padding: '10px 12px',
              borderRadius: 'var(--radius-sm)',
              border: `1px solid ${feedback.ok ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
              background: feedback.ok ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
              color: feedback.ok ? 'var(--color-gain)' : 'var(--color-loss)',
              fontSize: '12px',
              fontFamily: 'var(--font-mono)',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
            }}
          >
            {feedback.ok && <CheckCircle2 size={14} />}
            <span>{feedback.msg}</span>
          </div>
        )}
      </div>
    </section>
  );
};
