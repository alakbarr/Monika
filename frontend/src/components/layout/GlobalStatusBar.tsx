// ==============================================================================
// File: src/components/layout/GlobalStatusBar.tsx
// Description: Unified Bottom Floating Command Dock + Expandable Agent Sheet
// Monika Swiss Editorial & Unboxed Sculptural Navigation Dock
// ==============================================================================

import React from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { WORKSPACES } from './navigation';
import { AgentChatPanel } from '../panels/AgentChatPanel';
import { sounds } from '../../lib/soundEffects';
import { Sparkles, ChevronUp, ChevronDown, Command } from 'lucide-react';

interface GlobalStatusBarProps {
  onOpenCommandPalette?: () => void;
}

export const GlobalStatusBar: React.FC<GlobalStatusBarProps> = ({ onOpenCommandPalette }) => {
  const {
    activeTab,
    positions,
    agentSheetOpen,
    toggleAgentSheet,
    setAgentSheetOpen,
  } = useDashboardStore();

  const openPositionsCount = positions.filter((p) => p.status === 'open').length;

  const activeWorkspace =
    WORKSPACES.find((w) => w.subTabs.some((s) => s.id === activeTab)) || WORKSPACES[0];
  const activeSubTab =
    activeWorkspace.subTabs.find((s) => s.id === activeTab) || activeWorkspace.subTabs[0];

  return (
    <div className="floating-dock-wrapper no-print" role="region" aria-label="Status and Command Bar">
      {/* Expandable Agent Dialogue Sheet (kept mounted so WebSocket stream stays live) */}
      <div
        className="floating-dock-sheet"
        style={{
          display: agentSheetOpen ? 'block' : 'none',
          maxHeight: '68vh',
        }}
      >
        <div
          style={{
            padding: '10px 16px',
            borderBottom: '1px solid var(--color-rule)',
            background: 'var(--color-well)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            fontFamily: 'var(--font-mono)',
            fontSize: 'var(--text-xs)',
          }}
        >
          <span style={{ fontWeight: 600, color: 'var(--color-ink)', letterSpacing: '0.06em' }}>
            MONIKA AUTONOMOUS DIALOGUE &amp; DIRECTIVE SHEET
          </span>
          <button
            type="button"
            onClick={() => setAgentSheetOpen(false)}
            style={{
              background: 'transparent',
              border: '1px solid var(--color-rule)',
              color: 'var(--color-ink-secondary)',
              padding: '2px 8px',
              fontFamily: 'var(--font-mono)',
              fontSize: 'var(--text-xs)',
              cursor: 'pointer',
            }}
          >
            MINIMIZE [ESC]
          </button>
        </div>
        <div style={{ maxHeight: 'calc(68vh - 42px)', overflow: 'hidden' }}>
          {agentSheetOpen && activeTab !== 'chat' && <AgentChatPanel />}
        </div>
      </div>

      {/* Institutional Sticky Status & Command Bar (Non-Occluding) */}
      <div className="floating-dock-bar">
        {/* Left: Active Context & Keyboard Reference */}
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: '12px',
            overflowX: 'auto',
            fontFamily: 'var(--font-mono)',
            fontSize: 'var(--text-xs)',
            color: 'var(--color-ink-secondary)',
          }}
        >
          <span style={{ fontWeight: 600, color: 'var(--color-ink)', whiteSpace: 'nowrap' }}>
            {activeWorkspace.roman}. {activeWorkspace.label.toUpperCase()} / {activeSubTab.label.toUpperCase()}
          </span>
          {openPositionsCount > 0 && (
            <span
              className="tabular-nums"
              style={{
                padding: '1px 6px',
                fontSize: 'var(--text-xs)',
                fontWeight: 700,
                background: 'var(--color-gain-bg)',
                color: 'var(--color-gain)',
                border: '1px solid var(--color-gain-border)',
                borderRadius: 'var(--radius-xs)',
                whiteSpace: 'nowrap',
              }}
            >
              {openPositionsCount} OPEN POS
            </span>
          )}
          <span
            style={{
              color: 'var(--color-ink-muted)',
              whiteSpace: 'nowrap',
              borderLeft: '1px solid var(--color-rule)',
              paddingLeft: '12px',
            }}
          >
            [1–7] Workspaces · [C] Terminal · [R] Refresh · [?] Shortcuts
          </span>
        </div>

        {/* Right: Expandable Agent Dialogue Trigger + Command Palette Trigger */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexShrink: 0, paddingLeft: '6px', borderLeft: '1px solid var(--color-rule)' }}>
          <button
            type="button"
            onClick={() => {
              sounds.playClick('toggle');
              toggleAgentSheet();
            }}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '7px',
              height: '28px',
              minHeight: '24px',
              padding: '0 12px',
              background: agentSheetOpen ? 'var(--color-gain)' : 'var(--color-well)',
              color: agentSheetOpen ? 'var(--color-on-inverted)' : 'var(--color-ink)',
              border: '1px solid var(--color-glass-border)',
              borderRadius: 'var(--radius-md)',
              boxShadow: 'var(--shadow-btn)',
              fontFamily: 'var(--font-sans)',
              fontSize: '12px',
              fontWeight: 500,
              cursor: 'pointer',
              whiteSpace: 'nowrap',
            }}
          >
            <Sparkles size={13} />
            <span>Ask or Steer Monika…</span>
            {agentSheetOpen ? <ChevronDown size={13} /> : <ChevronUp size={13} />}
          </button>

          {onOpenCommandPalette && (
            <button
              type="button"
              onClick={onOpenCommandPalette}
              title="Open Command Palette (⌘K / Ctrl+K)"
              aria-label="Open Command Palette"
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                height: '28px',
                minHeight: '24px',
                padding: '0 9px',
                background: 'var(--color-well)',
                color: 'var(--color-ink-secondary)',
                border: '1px solid var(--color-glass-border)',
                borderRadius: 'var(--radius-md)',
                fontFamily: 'var(--font-mono)',
                fontSize: '11px',
                fontWeight: 600,
                cursor: 'pointer',
              }}
            >
              <Command size={12} />
              <span>K</span>
            </button>
          )}
        </div>
      </div>
    </div>
  );
};
