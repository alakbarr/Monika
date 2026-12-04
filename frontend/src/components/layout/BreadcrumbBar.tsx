// ==============================================================================
// File: src/components/layout/BreadcrumbBar.tsx
// Description: Minimalist Sub-Workspace Tab Strip (renders only when >1 sub-tab)
// ==============================================================================

import React from 'react';
import { useDashboardStore } from '../../store/dashboardStore';
import { WORKSPACES } from './navigation';
import { sounds } from '../../lib/soundEffects';

export const BreadcrumbBar: React.FC = () => {
  const { activeTab, setActiveTab } = useDashboardStore();

  const activeWorkspace =
    WORKSPACES.find((w) => w.subTabs.some((s) => s.id === activeTab)) || WORKSPACES[0];

  if (activeWorkspace.subTabs.length <= 1) {
    return null;
  }

  const handleSelectSubTab = (tabId: string) => {
    sounds.playClick('typewriter');
    setActiveTab(tabId);
  };

  return (
    <div
      role="navigation"
      aria-label="Sub-workspace Navigation"
      style={{
        background: 'var(--color-canvas)',
        borderBottom: '1px solid var(--color-rule-soft)',
        padding: '0 24px',
      }}
    >
      <div
        className="chapter-subtab-bar"
        style={{
          maxWidth: '1456px',
          margin: '0 auto',
          display: 'flex',
          alignItems: 'center',
          gap: '22px',
          overflowX: 'auto',
        }}
      >
        {activeWorkspace.subTabs.map((sub) => {
          const isActive = activeTab === sub.id;
          return (
            <button
              key={sub.id}
              type="button"
              aria-current={isActive ? 'page' : undefined}
              onClick={() => handleSelectSubTab(sub.id)}
              style={{
                minHeight: '24px',
                padding: '9px 2px',
                background: 'transparent',
                border: 'none',
                borderBottom: isActive
                  ? '2px solid var(--color-ink)'
                  : '2px solid transparent',
                color: isActive ? 'var(--color-ink)' : 'var(--color-ink-muted)',
                fontFamily: 'var(--font-sans)',
                fontSize: '12px',
                fontWeight: isActive ? 600 : 500,
                letterSpacing: '0.01em',
                cursor: 'pointer',
                whiteSpace: 'nowrap',
                transition: 'color 120ms ease, border-color 120ms ease',
              }}
            >
              {sub.label}
            </button>
          );
        })}
      </div>
    </div>
  );
};
