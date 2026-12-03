import React, { useEffect, useState } from 'react';
import { WindowFrame } from '../ui/WindowFrame';
import { Card } from '../ui/Card';
import { Skeleton } from '../ui/Skeleton';
import { api } from '../../lib/api';
import type { CrystallizedSkillItem, SkillStatsResponse } from '../../types/openapi';
import { fmt } from '../../lib/formatters';
import { sounds } from '../../lib/soundEffects';
import { Sparkles, Scissors, RefreshCw } from 'lucide-react';
import { SkillCatalogTable, SkillActionModals } from './skills/SkillCatalogAndModals';
import { SkillStudioTab } from './skills/SkillStudioTab';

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
    fetchSkills();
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
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div
        className="liquid-glass-panel"
        style={{
          padding: '16px 20px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexWrap: 'wrap',
          gap: '12px',
          borderLeft: '3px solid var(--color-brass)',
        }}
      >
        <div>
          <span className="editorial-kicker">I. AUTONOMOUS STRATEGY CRYSTALLIZATION</span>
          <h2
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'var(--text-title-lg)',
              fontWeight: 400,
              margin: '2px 0 0 0',
              color: 'var(--color-ink)',
              letterSpacing: '-0.02em',
            }}
          >
            Skill Crystallizer &amp; Lifecycle Ledger
          </h2>
        </div>
        <div style={{ display: 'flex', gap: '6px' }}>
          <button
            type="button"
            onClick={() => setActiveSubMode('crystallized')}
            className={activeSubMode === 'crystallized' ? 'editorial-btn editorial-btn-primary' : 'editorial-btn'}
          >
            CRYSTALLIZED LIFECYCLE
          </button>
          <button
            type="button"
            onClick={() => setActiveSubMode('studio')}
            className={activeSubMode === 'studio' ? 'editorial-btn editorial-btn-primary' : 'editorial-btn'}
          >
            SKILL STUDIO &amp; CONSUMERS
          </button>
        </div>
      </div>

      {activeSubMode === 'studio' ? (
        <SkillStudioTab />
      ) : (
      <>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '12px' }}>
        <Card variant="gray" style={{ padding: '12px' }}>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 'bold' }}>TOTAL CRYSTALLIZED</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', fontFamily: 'var(--font-precision)', marginTop: '4px' }}>
            {skills.length} <span style={{ fontSize: '14px', color: 'var(--color-ink-soft)' }}>playbooks</span>
          </div>
        </Card>

        <Card variant="gray" style={{ padding: '12px' }}>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 'bold' }}>ACTIVE INSTITUTIONAL</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', fontFamily: 'var(--font-precision)', color: 'var(--color-ledger-green)', marginTop: '4px' }}>
            {activeCount} <span style={{ fontSize: '14px', color: 'var(--color-ink-soft)' }}>in rotation</span>
          </div>
        </Card>

        <Card variant="gray" style={{ padding: '12px' }}>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 'bold' }}>PRUNED / DEPRECATED</div>
          <div style={{ fontSize: '24px', fontWeight: 'bold', fontFamily: 'var(--font-precision)', color: 'var(--color-ledger-red)', marginTop: '4px' }}>
            {deprecatedCount} <span style={{ fontSize: '14px', color: 'var(--color-ink-soft)' }}>skills</span>
          </div>
        </Card>

        <Card variant="gray" style={{ padding: '12px' }}>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', fontWeight: 'bold' }}>PORTFOLIO P&amp;L ATTRIBUTION</div>
          <div
            style={{
              fontSize: '24px',
              fontWeight: 'bold',
              fontFamily: 'var(--font-precision)',
              color: totalPnl >= 0 ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
              marginTop: '4px',
            }}
          >
            {fmt.usd(totalPnl)}
          </div>
        </Card>
      </div>

      <WindowFrame
        title="AUTONOMOUS SKILL CRYSTALLIZER & LIFECYCLE LEDGER"
        icon={<Sparkles size={18} />}
        variant="yellow"
        actions={
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <button
              type="button"
              onClick={handleCrystallize}
              disabled={crystallizing}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                padding: '4px 10px',
                fontSize: 'var(--text-xs)',
                fontFamily: 'var(--font-precision)',
                fontWeight: 700,
                background: 'var(--color-win-yellow)',
                color: 'var(--color-on-win-yellow)',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
                cursor: crystallizing ? 'not-allowed' : 'pointer',
              }}
              title="Scan resolved winning trades and formalize qualifying setups into crystallized skills"
            >
              <Sparkles size={13} />
              {crystallizing ? 'CRYSTALLIZING...' : 'EVAL & CRYSTALLIZE'}
            </button>

            <button
              type="button"
              onClick={handleCurate}
              disabled={curating}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: '4px',
                padding: '4px 10px',
                fontSize: 'var(--text-xs)',
                fontFamily: 'var(--font-precision)',
                fontWeight: 700,
                background: 'var(--color-paper-raised)',
                color: 'var(--color-ink)',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
                cursor: curating ? 'not-allowed' : 'pointer',
              }}
              title="Evaluate attribution across recent trades and prune degraded skills below 50% win rate"
            >
              <Scissors size={13} />
              {curating ? 'PRUNING...' : 'CURATE & PRUNE'}
            </button>

            <button
              type="button"
              onClick={() => fetchSkills()}
              disabled={loading}
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                padding: '5px 8px',
                minWidth: '28px',
                minHeight: '26px',
                fontSize: 'var(--text-xs)',
                background: 'var(--color-paper-raised)',
                color: 'var(--color-ink)',
                border: '1px solid var(--color-rule)',
                borderRadius: '2px',
                cursor: 'pointer',
              }}
              title="Refresh skills catalog"
              aria-label="Refresh skills catalog"
            >
              <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
            </button>
          </div>
        }
      >
        {actionMsg && (
          <div
            style={{
              padding: '8px 14px',
              background: actionMsg.type === 'ok' ? 'var(--color-profit-bg)' : 'var(--color-loss-bg)',
              borderBottom: '1px solid var(--color-rule)',
              fontSize: 'var(--text-xs)',
              fontFamily: 'var(--font-precision)',
              fontWeight: 600,
              color: actionMsg.type === 'ok' ? 'var(--color-ledger-green)' : 'var(--color-ledger-red)',
            }}
          >
            {actionMsg.type === 'ok' ? '✓ ' : '⚠ '}
            {actionMsg.text}
          </div>
        )}

        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            padding: '10px 14px',
            borderBottom: '1px solid var(--color-rule)',
            background: 'var(--color-paper-raised)',
            flexWrap: 'wrap',
            gap: '8px',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <span style={{ fontSize: 'var(--text-xs)', fontWeight: 'bold' }}>SYMBOL:</span>
            <div style={{ display: 'inline-flex', gap: '4px', flexWrap: 'wrap' }}>
              {symbols.map((sym) => (
                <button
                  key={sym}
                  type="button"
                  onClick={() => setFilterSymbol(sym)}
                  style={{
                    padding: '4px 10px',
                    minHeight: '24px',
                    fontSize: '11px',
                    fontFamily: 'var(--font-precision)',
                    fontWeight: filterSymbol === sym ? 700 : 500,
                    background: filterSymbol === sym ? 'var(--color-win-yellow)' : 'var(--color-paper)',
                    color: filterSymbol === sym ? 'var(--color-on-win-yellow)' : 'var(--color-ink)',
                    border: '1px solid var(--color-rule)',
                    borderRadius: '2px',
                    cursor: 'pointer',
                  }}
                >
                  {sym}
                </button>
              ))}
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span style={{ fontSize: 'var(--text-xs)', fontWeight: 'bold' }}>STATUS:</span>
            {(['all', 'active', 'deprecated'] as const).map((st) => (
              <button
                key={st}
                type="button"
                onClick={() => setFilterStatus(st)}
                style={{
                  padding: '4px 10px',
                  minHeight: '24px',
                  fontSize: '11px',
                  fontFamily: 'var(--font-precision)',
                  fontWeight: filterStatus === st ? 700 : 500,
                  textTransform: 'uppercase',
                  background: filterStatus === st ? 'var(--color-win-yellow)' : 'var(--color-paper)',
                  color: filterStatus === st ? 'var(--color-on-win-yellow)' : 'var(--color-ink)',
                  border: '1px solid var(--color-rule)',
                  borderRadius: '2px',
                  cursor: 'pointer',
                }}
              >
                {st}
              </button>
            ))}
          </div>
        </div>

        {loading ? (
          <div style={{ padding: '16px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {[1, 2, 3, 4].map((i) => (
              <Skeleton key={i} height="52px" />
            ))}
          </div>
        ) : displayedSkills.length === 0 ? (
          <div style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-soft)', fontFamily: 'var(--font-precision)' }}>
            — No crystallized procedural skills match current filters —
          </div>
        ) : (
          <SkillCatalogTable
            skills={displayedSkills}
            onOpenStats={handleOpenStats}
            onRequestDeprecate={setDeprecatingSkill}
          />
        )}
      </WindowFrame>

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
