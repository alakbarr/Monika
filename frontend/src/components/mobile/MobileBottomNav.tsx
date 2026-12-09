import React from 'react';
import { Activity, Layers, MessageSquare, ShieldAlert, Sliders } from 'lucide-react';
import { COPY, useLocale } from '../../lib/i18nCopy';

export type MobileTabId = 'cockpit' | 'positions' | 'chat' | 'risk' | 'control';

interface MobileBottomNavProps {
  activeTab: MobileTabId;
  onSelectTab: (tab: MobileTabId) => void;
}

export const MobileBottomNav: React.FC<MobileBottomNavProps> = ({ activeTab, onSelectTab }) => {
  const [locale] = useLocale();
  const labels = COPY[locale].mobileTabs;

  const tabs: Array<{ id: MobileTabId; label: string; icon: React.ElementType }> = [
    { id: 'cockpit', label: labels.cockpit, icon: Activity },
    { id: 'positions', label: labels.positions, icon: Layers },
    { id: 'chat', label: labels.chat, icon: MessageSquare },
    { id: 'risk', label: labels.risk, icon: ShieldAlert },
    { id: 'control', label: labels.control, icon: Sliders },
  ];

  return (
    <nav
      aria-label="Mobile Remote Navigation"
      style={{
        position: 'fixed',
        bottom: 0,
        left: 0,
        right: 0,
        zIndex: 400,
        display: 'grid',
        gridTemplateColumns: 'repeat(5, 1fr)',
        background: 'var(--color-canvas)',
        borderTop: '1px solid var(--color-rule-strong)',
        paddingBottom: 'env(safe-area-inset-bottom, 0px)',
      }}
    >
      {tabs.map((tab) => {
        const isCurrent = activeTab === tab.id;
        const Icon = tab.icon;
        return (
          <button
            key={tab.id}
            type="button"
            aria-current={isCurrent ? 'page' : undefined}
            onClick={() => onSelectTab(tab.id)}
            style={{
              minHeight: '54px',
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '3px',
              background: isCurrent ? 'var(--color-well-hover)' : 'transparent',
              color: isCurrent ? 'var(--color-ink)' : 'var(--color-ink-muted)',
              border: 'none',
              borderTop: isCurrent ? '2px solid var(--color-ink)' : '2px solid transparent',
              fontFamily: 'var(--font-mono)',
              fontSize: '10px',
              fontWeight: isCurrent ? 700 : 500,
              cursor: 'pointer',
              padding: '4px 2px',
            }}
          >
            <Icon size={16} aria-hidden="true" />
            <span>{tab.label}</span>
          </button>
        );
      })}
    </nav>
  );
};
