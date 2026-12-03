import React, { useEffect, useState, useCallback } from 'react';
import { Card } from '../ui/Card';
import { TypewriterButton } from '../ui/TypewriterButton';
import { ConfirmModal } from '../ui/ConfirmModal';
import { api } from '../../lib/api';
import type {
  DecisionReflectionItem,
  CandidateLessonItem,
  MemorySearchResponse,
  PlaybookRuleItem,
  PlaybookHistoryEntry,
} from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { Search, Lightbulb, RefreshCw, BookOpen } from 'lucide-react';
import { MemorySearchResultsView } from './memory/MemorySearchResultsView';
import { MemoryLessonsView, MemoryPlaybooksView } from './memory/MemoryLessonsAndPlaybooksView';
import { MemoryReflectionsView } from './memory/MemoryReflectionsView';
import { AgentMemoriesTab, CoreMemoryLayersTab } from './memory/AgentMemoriesAndCoreLayersView';

type ViewMode = 'all' | 'profitable' | 'losses' | 'whatif' | 'lessons' | 'playbooks' | 'agent_memories' | 'core_layers';

export const MemoryBrowserPanel: React.FC = () => {
  const [viewMode, setViewMode] = useState<ViewMode>('all');
  const [selectedSymbol, setSelectedSymbol] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [loading, setLoading] = useState<boolean>(true);
  const [reflections, setReflections] = useState<DecisionReflectionItem[]>([]);
  const [lessons, setLessons] = useState<CandidateLessonItem[]>([]);
  const [playbooks, setPlaybooks] = useState<PlaybookRuleItem[]>([]);
  const [searchResults, setSearchResults] = useState<MemorySearchResponse | null>(null);
  const [selectedPlaybookForHistory, setSelectedPlaybookForHistory] = useState<string | null>(null);
  const [playbookHistoryEntries, setPlaybookHistoryEntries] = useState<PlaybookHistoryEntry[]>([]);
  const [historyLoading, setHistoryLoading] = useState<boolean>(false);
  const [rollbackStatus, setRollbackStatus] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [pendingRollback, setPendingRollback] = useState<{ symbol: string; hash?: string } | null>(null);

  const fetchMemory = useCallback(async () => {
    if (viewMode === 'agent_memories' || viewMode === 'core_layers') {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      if (searchQuery.trim().length >= 2) {
        const res = await api.memorySearch(searchQuery.trim(), selectedSymbol === 'ALL' ? undefined : selectedSymbol);
        setSearchResults(res);
      } else {
        setSearchResults(null);
        if (viewMode === 'playbooks') {
          const pData = await api.memoryPlaybooks(50);
          const pList = Array.isArray(pData) ? pData : [];
          setPlaybooks(selectedSymbol === 'ALL' ? pList : pList.filter((p) => p.symbol === selectedSymbol));
        } else if (viewMode === 'lessons') {
          const lData = await api.memoryLessons({ symbol: selectedSymbol === 'ALL' ? undefined : selectedSymbol, limit: 50 });
          setLessons(Array.isArray(lData) ? lData : []);
        } else {
          const rData = await api.memoryReflections({
            symbol: selectedSymbol === 'ALL' ? undefined : selectedSymbol,
            profitable_only: viewMode === 'profitable' ? true : viewMode === 'losses' ? false : undefined,
            whatif_only: viewMode === 'whatif' ? true : undefined,
            limit: 50,
          });
          setReflections(Array.isArray(rData) ? rData : []);
        }
      }
    } catch (err) {
      console.error('Failed to load memory data:', err);
    } finally {
      setLoading(false);
    }
  }, [searchQuery, selectedSymbol, viewMode]);

  useEffect(() => {
    fetchMemory();
  }, [fetchMemory]);

  const openPlaybookHistory = async (symbol: string) => {
    if (selectedPlaybookForHistory === symbol) {
      setSelectedPlaybookForHistory(null);
      return;
    }
    setSelectedPlaybookForHistory(symbol);
    setHistoryLoading(true);
    setRollbackStatus(null);
    sounds.playClick('typewriter');
    try {
      const hData = await api.playbookHistory(symbol);
      setPlaybookHistoryEntries(hData || []);
    } catch (err: unknown) {
      console.error('Failed to load playbook history:', err);
      setRollbackStatus({ type: 'err', text: err instanceof Error ? err.message : 'Failed to fetch playbook history' });
    } finally {
      setHistoryLoading(false);
    }
  };

  const handleRollback = async (symbol: string, targetHash?: string) => {
    try {
      setRollbackStatus(null);
      const res = await api.playbookRollback(symbol, targetHash);
      if (res.status === 'success') {
        setRollbackStatus({ type: 'ok', text: res.message || 'Rollback successful!' });
        sounds.playClick('typewriter');
        fetchMemory();
        const updated = await api.playbookHistory(symbol);
        setPlaybookHistoryEntries(updated || []);
      } else {
        setRollbackStatus({ type: 'err', text: res.message || 'Rollback failed.' });
      }
    } catch (err: unknown) {
      setRollbackStatus({ type: 'err', text: err instanceof Error ? err.message : 'Rollback execution error.' });
    }
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    sounds.playClick('typewriter');
    fetchMemory();
  };

  const clearSearch = () => {
    setSearchQuery('');
    setSearchResults(null);
    sounds.playClick('toggle');
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', fontFamily: 'var(--font-precision)' }}>
      <Card padding="16px 20px" variant="yellow">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' }}>
          <div>
            <span className="editorial-kicker">I. EPISODIC REFLECTION ARCHIVE &amp; PLAYBOOK GOVERNANCE</span>
            <h2 style={{ fontFamily: 'var(--font-display)', fontSize: 'var(--text-title-lg)', fontWeight: 400, color: 'var(--color-ink)', letterSpacing: '-0.02em', margin: '2px 0 0 0' }}>
              Autonomous Memory Vault &amp; Empirical Playbooks
            </h2>
          </div>
          <TypewriterButton size="sm" onClick={fetchMemory} disabled={loading} title="Refresh memory records">
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} /> REFRESH
          </TypewriterButton>
        </div>

        <div style={{ marginTop: '14px', paddingTop: '12px', borderTop: '1px solid var(--color-rule)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '12px' }}>
          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap' }}>
            <TypewriterButton size="sm" variant={viewMode === 'all' && !searchResults ? 'primary' : 'secondary'} onClick={() => { setViewMode('all'); clearSearch(); }}>ALL REFLECTIONS</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'profitable' ? 'primary' : 'secondary'} onClick={() => { setViewMode('profitable'); clearSearch(); }}>WINNERS</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'losses' ? 'primary' : 'secondary'} onClick={() => { setViewMode('losses'); clearSearch(); }}>LOSERS &amp; LESSONS</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'whatif' ? 'primary' : 'secondary'} onClick={() => { setViewMode('whatif'); clearSearch(); }}>WHAT-IFS</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'lessons' ? 'primary' : 'secondary'} onClick={() => { setViewMode('lessons'); clearSearch(); }}><Lightbulb size={12} /> CANDIDATE LESSONS</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'playbooks' ? 'primary' : 'secondary'} onClick={() => { setViewMode('playbooks'); clearSearch(); }}><BookOpen size={12} /> PLAYBOOK RULES</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'agent_memories' ? 'primary' : 'secondary'} onClick={() => { setViewMode('agent_memories'); clearSearch(); }}>PER-AGENT MEMORIES</TypewriterButton>
            <TypewriterButton size="sm" variant={viewMode === 'core_layers' ? 'primary' : 'secondary'} onClick={() => { setViewMode('core_layers'); clearSearch(); }}>CORE LAYERS</TypewriterButton>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <select
              value={selectedSymbol}
              onChange={(e) => setSelectedSymbol(e.target.value)}
              style={{ height: '28px', padding: '0 8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', fontWeight: 700, outline: 'none', cursor: 'pointer' }}
            >
              {['ALL', 'XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'BTCUSD'].map((s) => (
                <option key={s} value={s}>{s === 'ALL' ? 'ALL ASSETS' : s}</option>
              ))}
            </select>

            <form onSubmit={handleSearchSubmit} style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search reflections & lessons..."
                style={{ height: '28px', width: '210px', padding: '0 8px', background: 'var(--color-paper-raised)', border: '1px solid var(--color-rule)', borderRadius: 'var(--radius-sm)', color: 'var(--color-ink)', fontSize: 'var(--text-xs)', outline: 'none' }}
              />
              <TypewriterButton size="sm" type="submit" aria-label="Search memory reflections"><Search size={12} /></TypewriterButton>
              {searchQuery && <TypewriterButton size="sm" type="button" aria-label="Clear search" onClick={clearSearch}>✕</TypewriterButton>}
            </form>
          </div>
        </div>
      </Card>

      {viewMode === 'agent_memories' ? (
        <AgentMemoriesTab />
      ) : viewMode === 'core_layers' ? (
        <CoreMemoryLayersTab />
      ) : loading ? (
        <Card padding="36px" variant="gray">
          <div style={{ textAlign: 'center', color: 'var(--color-ink-soft)' }}>Retrieving memory records from long-term database...</div>
        </Card>
      ) : searchResults ? (
        <MemorySearchResultsView searchResults={searchResults} />
      ) : viewMode === 'lessons' ? (
        <MemoryLessonsView lessons={lessons} selectedSymbol={selectedSymbol} />
      ) : viewMode === 'playbooks' ? (
        <MemoryPlaybooksView
          playbooks={playbooks}
          selectedSymbol={selectedSymbol}
          selectedPlaybookForHistory={selectedPlaybookForHistory}
          playbookHistoryEntries={playbookHistoryEntries}
          historyLoading={historyLoading}
          rollbackStatus={rollbackStatus}
          onOpenHistory={openPlaybookHistory}
          onRequestRollback={(sym, hash) => setPendingRollback({ symbol: sym, hash })}
        />
      ) : (
        <MemoryReflectionsView reflections={reflections} />
      )}

      <ConfirmModal
        isOpen={pendingRollback !== null}
        title="CONFIRM PLAYBOOK ROLLBACK"
        actionSummary={`Rollback ${pendingRollback?.symbol || ''} playbook to revision ${pendingRollback?.hash ? pendingRollback.hash.slice(0, 10) : ''}?`}
        details="This will overwrite the active playbook execution guidelines with the selected historical version."
        confirmLabel="ROLLBACK RULE"
        cancelLabel="CANCEL"
        danger={true}
        onConfirm={async () => {
          if (pendingRollback) {
            await handleRollback(pendingRollback.symbol, pendingRollback.hash);
            setPendingRollback(null);
          }
        }}
        onCancel={() => setPendingRollback(null)}
      />
    </div>
  );
};
