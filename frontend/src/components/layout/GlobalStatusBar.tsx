// ==============================================================================
// File: src/components/layout/GlobalStatusBar.tsx
// Description: Centered Minimalist Bottom Floating Workspace Navigation Dock
// ==============================================================================

import React from 'react';
import {
  Activity,
  BarChart3,
  Command,
  FlaskConical,
  Globe,
  MessageSquare,
  Settings,
  TrendingUp,
} from 'lucide-react';
import { useDashboardStore } from '../../store/dashboardStore';
import { WORKSPACES } from './navigation';
import { sounds } from '../../lib/soundEffects';

interface GlobalStatusBarProps {
  onOpenCommandPalette?: () => void;
}

const WORKSPACE_ICONS: Record<string, React.ElementType> = {
  chat: MessageSquare,
  brief_data: Globe,
  terminal: TrendingUp,
  performance: BarChart3,
  lab: FlaskConical,
  settings: Settings,
  system_obs: Activity,
};

export const GlobalStatusBar: React.FC<GlobalStatusBarProps> = ({ onOpenCommandPalette }) => {
  const { activeTab, setActiveTab } = useDashboardStore();

  const activeWorkspace =
    WORKSPACES.find((w) => w.subTabs.some((s) => s.id === activeTab)) || WORKSPACES[0];

  const handleSelectWorkspace = (defaultTab: string) => {
    sounds.playClick('typewriter');
    setActiveTab(defaultTab);
  };

  return (
    <div className="floating-dock-wrapper no-print">
      <nav className="floating-dock-bar" aria-label="Workspace Navigation">
        {WORKSPACES.map((w, idx) => {
          const isCurrent = activeWorkspace.id === w.id;
          const Icon = WORKSPACE_ICONS[w.id];
          return (
            <button
              key={w.id}
              type="button"
              aria-current={isCurrent ? 'page' : undefined}
              data-tooltip={`${w.label} (${idx + 1})`}
              onClick={() => handleSelectWorkspace(w.defaultTab)}
              className={`floating-dock-item monika-tooltip monika-tooltip--top${isCurrent ? ' floating-dock-item--active' : ''}`}
            >
              <Icon size={15} aria-hidden="true" />
              <span className="floating-dock-label">{w.label}</span>
            </button>
          );
        })}

        {onOpenCommandPalette && (
          <>
            <span className="floating-dock-sep" aria-hidden="true" />
            <button
              type="button"
              onClick={onOpenCommandPalette}
              aria-label="Open Command Palette"
              data-tooltip="Command Palette (Ctrl+K)"
              className="floating-dock-kbd monika-tooltip monika-tooltip--top monika-tooltip--right"
            >
              <Command size={12} aria-hidden="true" />
              <span>K</span>
            </button>
          </>
        )}
      </nav>
    </div>
  );
};
