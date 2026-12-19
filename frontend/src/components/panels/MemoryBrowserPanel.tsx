import React, { useEffect, useRef, useState, useCallback } from 'react';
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
import { Search, RefreshCw, X } from 'lucide-react';
import { MemorySearchResultsView } from './memory/MemorySearchResultsView';
import { MemoryLessonsView, MemoryPlaybooksView } from './memory/MemoryLessonsAndPlaybooksView';
import { MemoryReflectionsView } from './memory/MemoryReflectionsView';
import { AgentMemoriesTab, CoreMemoryLayersTab } from './memory/AgentMemoriesAndCoreLayersView';

type ViewMode = 'all' | 'profitable' | 'losses' | 'whatif' | 'lessons' | 'playbooks' | 'agent_memories' | 'core_layers';

const REFLECTION_MODES: ReadonlyArray<{ id: 'all' | 'profitable' | 'losses' | 'whatif'; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'profitable', label: 'Winners' },
  { id: 'losses', label: 'Losers' },
  { id: 'whatif', label: 'What-Ifs' },
];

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

  const isReflectionTab =
    viewMode === 'all' || viewMode === 'profitable' || viewMode === 'losses' || viewMode === 'whatif';
  const showContextFilters = viewMode !== 'agent_memories' && viewMode !== 'core_layers';

  const fetchSeqRef = useRef(0);
  const fetchMemory = useCallback(async () => {
    const seq = ++fetchSeqRef.current;
    if (viewMode === 'agent_memories' || viewMode === 'core_layers') {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      if (searchQuery.trim().length >= 2) {
        const res = await api.memorySearch(searchQuery.trim(), selectedSymbol === 'ALL' ? undefined : selectedSymbol);
        if (seq !== fetchSeqRef.current) return;
        setSearchResults(res);
      } else {
        setSearchResults(null);
        if (viewMode === 'playbooks') {
          const pData = await api.memoryPlaybooks(50);
          if (seq !== fetchSeqRef.current) return;
          const pList = Array.isArray(pData) ? pData : [];
          setPlaybooks(selectedSymbol === 'ALL' ? pList : pList.filter((p) => p.symbol === selectedSymbol));
        } else if (viewMode === 'lessons') {
          const lData = await api.memoryLessons({ symbol: selectedSymbol === 'ALL' ? undefined : selectedSymbol, limit: 50 });
          if (seq !== fetchSeqRef.current) return;
          setLessons(Array.isArray(lData) ? lData : []);
        } else {
          const rData = await api.memoryReflections({
            symbol: selectedSymbol === 'ALL' ? undefined : selectedSymbol,
            profitable_only: viewMode === 'profitable' ? true : viewMode === 'losses' ? false : undefined,
            whatif_only: viewMode === 'whatif' ? true : undefined,
            limit: 50,
          });
          if (seq !== fetchSeqRef.current) return;
          setReflections(Array.isArray(rData) ? rData : []);
        }
      }
    } catch (err) {
      if (seq !== fetchSeqRef.current) return;
      console.error('Failed to load memory data:', err);
    } finally {
      if (seq === fetchSeqRef.current) setLoading(false);
    }
  }, [searchQuery, selectedSymbol, viewMode]);

  useEffect(() => {
    void fetchMemory();
    return () => {
      fetchSeqRef.current += 1;
    };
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
        void fetchMemory();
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
    void fetchMemory();
  };

  const clearSearch = () => {
    setSearchQuery('');
    setSearchResults(null);
    sounds.playClick('toggle');
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', fontFamily: 'var(--font-sans)' }}>
      {/* Slim 1-Row Primary Navigation + Contextual Filters */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <div className="ws-seg-group" role="group" aria-label="Memory section">
            <button
              type="button"
              onClick={() => {
                setViewMode('all');
                clearSearch();
              }}
              className={`ws-seg-btn${isReflectionTab && !searchResults ? ' ws-seg-btn--active' : ''}`}
            >
              Reflections
            </button>
            <button
              type="button"
              onClick={() => {
                setViewMode('lessons');
                clearSearch();
              }}
              className={`ws-seg-btn${viewMode === 'lessons' ? ' ws-seg-btn--active' : ''}`}
            >
              Lessons
            </button>
            <button
              type="button"
              onClick={() => {
                setViewMode('playbooks');
                clearSearch();
              }}
              className={`ws-seg-btn${viewMode === 'playbooks' ? ' ws-seg-btn--active' : ''}`}
            >
              Playbooks
            </button>
            <button
              type="button"
              onClick={() => {
                setViewMode('agent_memories');
                clearSearch();
              }}
              className={`ws-seg-btn${viewMode === 'agent_memories' ? ' ws-seg-btn--active' : ''}`}
            >
              Agents
            </button>
            <button
              type="button"
              onClick={() => {
                setViewMode('core_layers');
                clearSearch();
              }}
              className={`ws-seg-btn${viewMode === 'core_layers' ? ' ws-seg-btn--active' : ''}`}
            >
              Core
            </button>
          </div>

          {isReflectionTab && (
            <div style={{ display: 'inline-flex', alignItems: 'center', gap: '5px', flexWrap: 'wrap' }}>
              {REFLECTION_MODES.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => {
                    setViewMode(m.id);
                    clearSearch();
                  }}
                  className={`ws-chip${viewMode === m.id && !searchResults ? ' ws-chip--active' : ''}`}
                >
                  {m.label}
                </button>
              ))}
            </div>
          )}
        </div>

        {showContextFilters && (
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <div className="ws-input-box">
              <select
                aria-label="Filter memory by asset"
                value={selectedSymbol}
                onChange={(e) => setSelectedSymbol(e.target.value)}
                style={{ fontFamily: 'var(--font-mono)', fontSize: '11.5px', fontWeight: 600, cursor: 'pointer' }}
              >
                {['ALL', 'XAUUSD', 'EURUSD', 'GBPUSD', 'USDJPY', 'AUDUSD', 'BTCUSD'].map((s) => (
                  <option key={s} value={s}>
                    {s === 'ALL' ? 'All Assets' : s}
                  </option>
                ))}
              </select>
            </div>

            <form onSubmit={handleSearchSubmit} className="ws-input-box">
              <Search size={13} color="var(--color-ink-muted)" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search memories..."
                style={{ width: '165px' }}
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label="Clear search"
                  onClick={clearSearch}
                  style={{
                    background: 'none',
                    border: 'none',
                    color: 'var(--color-ink-muted)',
                    cursor: 'pointer',
                    display: 'inline-flex',
                    alignItems: 'center',
                    padding: 0,
                    minWidth: '18px',
                    minHeight: '18px',
                  }}
                >
                  <X size={12} />
                </button>
              )}
            </form>

            <button
              type="button"
              onClick={() => void fetchMemory()}
              disabled={loading}
              aria-label="Refresh memory records"
              data-tooltip="Refresh memories"
              className="editorial-btn header-icon-btn monika-tooltip monika-tooltip--right"
            >
              <RefreshCw size={13} className={loading ? 'spin-anim' : ''} />
            </button>
          </div>
        )}
      </div>

      {viewMode === 'agent_memories' ? (
        <AgentMemoriesTab />
      ) : viewMode === 'core_layers' ? (
        <CoreMemoryLayersTab />
      ) : loading ? (
        <div className="ws-surface" style={{ padding: '36px', textAlign: 'center', color: 'var(--color-ink-muted)', fontSize: '12.5px' }}>
          Loading memory records...
        </div>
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
