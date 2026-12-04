import React, { useEffect, useState } from 'react';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import type { CrystallizedSkillItem, SkillStatsResponse } from '../../types/openapi';
import { fmt } from '../../lib/formatters';
import { sounds } from '../../lib/soundEffects';
import { Sparkles, Scissors, RefreshCw } from 'lucide-react';
import { SkillCatalogTable, SkillActionModals } from './skills/SkillCatalogAndModals';
import { SkillStudioTab } from './skills/SkillStudioTab';

const STATUS_LABELS: Record<'all' | 'active' | 'deprecated', string> = {
  all: 'All',
  active: 'Active',
  deprecated: 'Deprecated',
};

export const SkillManagerPanel: React.FC = () => {
  const [activeSubMode, setActiveSubMode] = useState<'crystallized' | 'studio'>('crystallized');
  const [skills, setSkills] = useState<CrystallizedSkillItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [filterSymbol, setFilterSymbol] = useState<string>('ALL');
  const [filterStatus, setFilterStatus] = useState<'all' | 'active' | 'deprecated'>('all');
  const [selectedStats, setSelectedStats] = useState<SkillStatsResponse | null>(null);
  const [deprecatingSkill, setDeprecatingSkill] = useState<string | null>(null);
  const [curating, setCurating] = useState<boolean>(false);
  const [crystallizing, setCrystallizing] = useState<boolean>(false);
  const [actionMsg, setActionMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  const fetchSkills = async (preserveMsg = false) => {
    setLoading(true);
    if (!preserveMsg) setActionMsg(null);
    try {
      const res = await api.skillsCrystallized();
      setSkills(res.skills || []);
    } catch (err: unknown) {
      console.error('Failed to load crystallized skills:', err);
      setActionMsg({ type: 'err', text: err instanceof Error ? err.message : 'Failed to fetch crystallized skills' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchSkills();
  }, []);

  const handleCurate = async () => {
    setCurating(true);
    setActionMsg(null);
    sounds.playClick('typewriter');
    try {
      const res = await api.skillCurate();
      setActionMsg({
        type: 'ok',
        text: `Curation complete: ${res.pruned_count ?? 0} degraded skill(s) evaluated/pruned.`,
      });
      await fetchSkills(true);
    } catch (err: unknown) {
      setActionMsg({ type: 'err', text: err instanceof Error ? err.message : 'Curation failed' });
    } finally {
      setCurating(false);
    }
  };

  const handleCrystallize = async () => {
    setCrystallizing(true);
    setActionMsg(null);
    sounds.playClick('typewriter');
    try {
      const sym = filterSymbol !== 'ALL' ? filterSymbol : undefined;
      const res = await api.skillCrystallize(sym);
      setActionMsg({
        type: 'ok',
        text: `Crystallization finished: ${res.count ?? 0} skill(s) synthesized or updated.`,
      });
      await fetchSkills(true);
    } catch (err: unknown) {
      setActionMsg({ type: 'err', text: err instanceof Error ? err.message : 'Crystallization failed' });
    } finally {
      setCrystallizing(false);
    }
  };

  const handleOpenStats = async (skillName: string) => {
    sounds.playClick('typewriter');
    try {
      const data = await api.skillStats(skillName);
      setSelectedStats(data);
    } catch (err: unknown) {
      setActionMsg({ type: 'err', text: `Failed to fetch stats: ${err instanceof Error ? err.message : String(err)}` });
    }
  };

  const handleConfirmDeprecate = async (skillName: string) => {
    sounds.playClick('toggle');
    try {
      await api.skillDeprecate(skillName, 'Operator manual deprecation from dashboard');
      setActionMsg({
        type: 'ok',
        text: `Skill '${skillName}' marked as deprecated.`,
      });
      setDeprecatingSkill(null);
      await fetchSkills(true);
    } catch (err: unknown) {
      setActionMsg({ type: 'err', text: `Failed to deprecate: ${err instanceof Error ? err.message : String(err)}` });
    }
  };

  const activeCount = skills.filter((s) => !s.is_deprecated && s.status === 'active').length;
  const deprecatedCount = skills.filter((s) => s.is_deprecated || s.status === 'deprecated').length;
  const totalPnl = skills.reduce((acc, s) => acc + (s.total_pnl_usd || 0), 0);

  const symbols = ['ALL', ...Array.from(new Set(skills.map((s) => s.symbol).filter(Boolean)))];
  const displayedSkills = skills.filter((s) => {
    const matchSym = filterSymbol === 'ALL' || s.symbol.toUpperCase() === filterSymbol.toUpperCase();
    const isDep = s.is_deprecated || s.status === 'deprecated';
    const matchStatus =
      filterStatus === 'all' || (filterStatus === 'active' && !isDep) || (filterStatus === 'deprecated' && isDep);
    return matchSym && matchStatus;
  });

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', fontFamily: 'var(--font-sans)' }}>
      {/* Slim Minimalist Top Bar */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px' }}>
        <div className="ws-seg-group" role="group" aria-label="Skills section">
          <button
            type="button"
            onClick={() => setActiveSubMode('crystallized')}
            className={`ws-seg-btn${activeSubMode === 'crystallized' ? ' ws-seg-btn--active' : ''}`}
          >
            Lifecycle
          </button>
          <button
            type="button"
            onClick={() => setActiveSubMode('studio')}
            className={`ws-seg-btn${activeSubMode === 'studio' ? ' ws-seg-btn--active' : ''}`}
          >
            Skill Studio
          </button>
        </div>

        {activeSubMode === 'crystallized' && (
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
            <button
              type="button"
              onClick={() => void handleCrystallize()}
              disabled={crystallizing}
              data-tooltip="Evaluate winning trades and synthesize skills"
              className="editorial-btn editorial-btn--ghost monika-tooltip"
              style={{
                height: '30px',
                padding: '0 11px',
                borderRadius: '8px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                fontSize: '12px',
                fontFamily: 'var(--font-sans)',
                fontWeight: 500,
              }}
            >
              <Sparkles size={13} />
              <span>{crystallizing ? 'Crystallizing...' : 'Crystallize'}</span>
            </button>

            <button
              type="button"
              onClick={() => void handleCurate()}
              disabled={curating}
              data-tooltip="Prune degraded skills below 50% win rate"
              className="editorial-btn editorial-btn--ghost monika-tooltip"
              style={{
                height: '30px',
                padding: '0 11px',
                borderRadius: '8px',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '5px',
                fontSize: '12px',
                fontFamily: 'var(--font-sans)',
                fontWeight: 500,
              }}
            >
              <Scissors size={13} />
              <span>{curating ? 'Curating...' : 'Curate'}</span>
            </button>

            <button
              type="button"
              onClick={() => void fetchSkills()}
              disabled={loading}
              aria-label="Refresh skills catalog"
              data-tooltip="Refresh skills"
              className="editorial-btn header-icon-btn monika-tooltip monika-tooltip--right"
            >
              <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
            </button>
          </div>
        )}
      </div>

      {activeSubMode === 'studio' ? (
        <SkillStudioTab />
      ) : (
        <>
          {/* Unified Minimalist Metric Strip */}
          <div
            className="ws-surface"
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
              background: 'var(--color-well)',
            }}
          >
            <div style={{ padding: '12px 16px', borderRight: '1px solid var(--color-rule-soft)' }}>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>Total Playbooks</div>
              <div className="tabular-nums" style={{ fontSize: '20px', fontWeight: 600, fontFamily: 'var(--font-mono)', marginTop: '2px', color: 'var(--color-ink)' }}>
                {skills.length}
              </div>
            </div>

            <div style={{ padding: '12px 16px', borderRight: '1px solid var(--color-rule-soft)' }}>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>Active</div>
              <div className="tabular-nums" style={{ fontSize: '20px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: 'var(--color-gain)', marginTop: '2px' }}>
                {activeCount}
              </div>
            </div>

            <div style={{ padding: '12px 16px', borderRight: '1px solid var(--color-rule-soft)' }}>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>Deprecated</div>
              <div className="tabular-nums" style={{ fontSize: '20px', fontWeight: 600, fontFamily: 'var(--font-mono)', color: deprecatedCount > 0 ? 'var(--color-loss)' : 'var(--color-ink-muted)', marginTop: '2px' }}>
                {deprecatedCount}
              </div>
            </div>

            <div style={{ padding: '12px 16px' }}>
              <div style={{ fontSize: '11px', color: 'var(--color-ink-muted)', fontWeight: 500 }}>Attributed P&amp;L</div>
              <div
                className="tabular-nums"
                style={{
                  fontSize: '20px',
                  fontWeight: 600,
                  fontFamily: 'var(--font-mono)',
                  color: totalPnl >= 0 ? 'var(--color-gain)' : 'var(--color-loss)',
                  marginTop: '2px',
                }}
              >
                {fmt.usd(totalPnl)}
              </div>
            </div>
          </div>

          {actionMsg && (
            <div
              role="alert"
              style={{
                padding: '10px 14px',
                borderRadius: '8px',
                border: `1px solid ${actionMsg.type === 'ok' ? 'var(--color-gain-border)' : 'var(--color-loss-border)'}`,
                background: actionMsg.type === 'ok' ? 'var(--color-gain-bg)' : 'var(--color-loss-bg)',
                fontSize: '12px',
                fontWeight: 500,
                color: actionMsg.type === 'ok' ? 'var(--color-gain)' : 'var(--color-loss)',
              }}
            >
              {actionMsg.text}
            </div>
          )}

          {/* Clean Catalog Surface (No duplicate WindowFrame) */}
          <div className="ws-surface">
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                padding: '10px 14px',
                borderBottom: '1px solid var(--color-rule-soft)',
                flexWrap: 'wrap',
                gap: '8px',
              }}
            >
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' }}>
                {symbols.map((sym) => (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => setFilterSymbol(sym)}
                    className={`ws-chip${filterSymbol === sym ? ' ws-chip--active' : ''}`}
                    style={{ fontFamily: sym === 'ALL' ? 'var(--font-sans)' : 'var(--font-mono)' }}
                  >
                    {sym === 'ALL' ? 'All Assets' : sym}
                  </button>
                ))}
              </div>

              <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' }}>
                {(['all', 'active', 'deprecated'] as const).map((st) => (
                  <button
                    key={st}
                    type="button"
                    onClick={() => setFilterStatus(st)}
                    className={`ws-chip${filterStatus === st ? ' ws-chip--active' : ''}`}
                  >
                    {STATUS_LABELS[st]}
                  </button>
                ))}
              </div>
            </div>

            {loading ? (
              <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
                {[1, 2, 3, 4].map((i) => (
                  <Skeleton key={i} height="48px" />
                ))}
              </div>
            ) : displayedSkills.length === 0 ? (
              <div style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
                No crystallized skills match current filters.
              </div>
            ) : (
              <SkillCatalogTable
                skills={displayedSkills}
                onOpenStats={handleOpenStats}
                onRequestDeprecate={setDeprecatingSkill}
              />
            )}
          </div>

          <SkillActionModals
            selectedStats={selectedStats}
            deprecatingSkill={deprecatingSkill}
            onCloseStats={() => setSelectedStats(null)}
            onConfirmDeprecate={handleConfirmDeprecate}
            onCancelDeprecate={() => setDeprecatingSkill(null)}
          />
        </>
      )}
    </div>
  );
};
