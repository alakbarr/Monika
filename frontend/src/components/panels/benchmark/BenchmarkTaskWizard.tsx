import React, { useEffect, useState } from 'react';
import { EmptyState } from '../../ui/EmptyState';
import { sounds } from '../../../lib/soundEffects';
import type { AgentGroupItem, BenchmarkTaskItem, ProviderSpecItem } from '../../../types/openapi';

function groupCandidateModels(candidates: string[]): Record<string, string[]> {
  const groups: Record<string, string[]> = {};
  for (const m of candidates) {
    const low = m.toLowerCase();
    let group = 'Other Registered Models';
    if (low.includes('gemini')) group = 'Google Gemini';
    else if (low.includes('gpt') || low.startsWith('o1') || low.startsWith('o3') || low.startsWith('o4')) group = 'OpenAI';
    else if (low.includes('claude')) group = 'Anthropic';
    else if (low.includes('deepseek')) group = 'DeepSeek';
    else if (low.includes('groq') || low.includes('qwen')) group = 'Groq / Fast';
    else if (low.startsWith('opencode/') || low.includes('opencode')) group = 'OpenCode Harness';
    else if (low.includes('/')) group = `Router (${m.split('/')[0]})`;
    if (!groups[group]) groups[group] = [];
    groups[group].push(m);
  }
  return groups;
}

const DEFAULT_PROVIDER_ROUTERS = [
  { id: 'direct', label: 'Direct Provider', desc: 'Direct native API (Gemini/OpenAI/Anthropic)' },
  { id: 'openrouter', label: 'OpenRouter', desc: 'Proxy router via OpenRouter.ai' },
  { id: '9router', label: '9Router', desc: 'Low-latency proxy gateway' },
  { id: 'groq', label: 'Groq Cloud', desc: 'Ultra-fast LPU inference' },
];

function buildDynamicRouterOptions(dynamicProviders: ProviderSpecItem[]) {
  const merged = [...DEFAULT_PROVIDER_ROUTERS];
  const seen = new Set(merged.map((p) => p.id));
  for (const dp of dynamicProviders) {
    if (!dp.enabled || seen.has(dp.id) || (dp.kind !== 'router' && dp.kind !== 'harness' && dp.kind !== 'local')) continue;
    seen.add(dp.id);
    merged.push({ id: dp.id, label: dp.display_name, desc: `${dp.kind} (${dp.protocol})` });
  }
  return merged;
}

const COLLAPSE_FAMILY_THRESHOLD = 12;

interface BenchmarkTaskWizardProps {
  tasks: BenchmarkTaskItem[];
  categories: string[];
  candidateList: string[];
  selectedCategory: string;
  setSelectedCategory: (cat: string) => void;
  selectedTask: string;
  setSelectedTask: (taskId: string) => void;
  agentGroups?: AgentGroupItem[];
  selectedGroup?: string;
  setSelectedGroup?: (groupId: string) => void;
  selectedModels: string[];
  onResetModels: () => void;
  onToggleModel: (model: string) => void;
  customModelInput: string;
  setCustomModelInput: (v: string) => void;
  onAddCustomModel: () => void;
  expandedFamilies: Record<string, boolean>;
  setExpandedFamilies: React.Dispatch<React.SetStateAction<Record<string, boolean>>>;
  selectedProvider: string;
  setSelectedProvider: (p: string) => void;
  useFixtures: boolean;
  setUseFixtures: (v: boolean) => void;
  concurrency: number;
  setConcurrency: (v: number) => void;
  isExecuting: boolean;
  onStartBenchmark: () => void;
  availableProviders?: ProviderSpecItem[];
}

export const BenchmarkTaskWizard: React.FC<BenchmarkTaskWizardProps> = ({
  tasks,
  categories,
  candidateList,
  selectedCategory,
  setSelectedCategory,
  selectedTask,
  setSelectedTask,
  agentGroups = [],
  selectedGroup = 'all',
  setSelectedGroup,
  selectedModels,
  onResetModels,
  onToggleModel,
  customModelInput,
  setCustomModelInput,
  onAddCustomModel,
  expandedFamilies,
  setExpandedFamilies,
  selectedProvider,
  setSelectedProvider,
  useFixtures,
  setUseFixtures,
  concurrency,
  setConcurrency,
  isExecuting,
  onStartBenchmark,
  availableProviders = [],
}) => {
  const [modelSearch, setModelSearch] = useState('');
  const providerRouters = buildDynamicRouterOptions(availableProviders);
  const modelFamilies = groupCandidateModels(candidateList);
  const familyEntries = Object.entries(modelFamilies);
  const normalizedSearch = modelSearch.trim().toLowerCase();

  const filteredTasksByCategory = React.useMemo(() => {
    const byCat = selectedCategory === 'all' ? tasks : tasks.filter((t) => t.category === selectedCategory);
    const grp = selectedGroup !== 'all' ? agentGroups.find((g) => g.group_id === selectedGroup) : undefined;
    if (!grp) {
      return byCat;
    }
    const roles = new Set([grp.lead.role, ...(grp.subagents || []).map((s) => s.role)]);
    return byCat.filter((t) => roles.has(t.id));
  }, [tasks, selectedCategory, selectedGroup, agentGroups]);

  useEffect(() => {
    if (
      filteredTasksByCategory.length > 0 &&
      !filteredTasksByCategory.some((t) => t.id === selectedTask)
    ) {
      setSelectedTask(filteredTasksByCategory[0].id);
    }
  }, [filteredTasksByCategory, selectedTask, setSelectedTask]);

  const anyFamilyCollapsed = familyEntries.some(([fam, models]) => {
    const hasSelected = models.some((m) => selectedModels.includes(m));
    const defaultExpanded = models.length <= COLLAPSE_FAMILY_THRESHOLD || hasSelected;
    return !(expandedFamilies[fam] ?? defaultExpanded);
  });

  const handleToggleExpandAll = () => {
    const targetState = anyFamilyCollapsed;
    const next: Record<string, boolean> = {};
    for (const [fam] of familyEntries) {
      next[fam] = targetState;
    }
    setExpandedFamilies(next);
  };

  const visibleFamilies = familyEntries
    .map(([fam, models]) => {
      const matched = normalizedSearch
        ? models.filter((m) => m.toLowerCase().includes(normalizedSearch))
        : models;
      return [fam, models, matched] as const;
    })
    .filter(([, , matched]) => matched.length > 0);

  return (
    <div className="ws-surface">
      <div className="ws-section-body" style={{ display: 'flex', flexDirection: 'column', gap: '18px' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '10px', flexWrap: 'wrap' }}>
            <span className="ws-step-badge">1</span>
            <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>SELECT TASK ROLE TO EVALUATE</strong>
            <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>(One task per benchmarking run)</span>
          </div>

          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginBottom: '10px' }}>
            {['all', ...categories].map((cat) => (
              <button
                key={cat}
                type="button"
                className={`ws-chip ${selectedCategory === cat ? 'ws-chip--active' : ''}`}
                onClick={() => setSelectedCategory(cat)}
              >
                {cat.toUpperCase()}
              </button>
            ))}
          </div>

          {agentGroups.length > 0 && setSelectedGroup && (
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center', marginBottom: '10px' }}>
              <span style={{ fontSize: '11px', fontWeight: 600, color: 'var(--color-ink-muted)' }}>AGENT GROUP:</span>
              <button
                type="button"
                className={`ws-chip ${selectedGroup === 'all' ? 'ws-chip--active' : ''}`}
                onClick={() => setSelectedGroup('all')}
              >
                ALL GROUPS
              </button>
              {agentGroups
                .filter((g) => g.group_id !== 'orchestration')
                .map((g) => (
                  <button
                    key={g.group_id}
                    type="button"
                    className={`ws-chip ${selectedGroup === g.group_id ? 'ws-chip--active' : ''}`}
                    onClick={() => setSelectedGroup(g.group_id)}
                  >
                    {g.label}
                  </button>
                ))}
            </div>
          )}

          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
            <select
              className="ws-field-control"
              value={filteredTasksByCategory.length > 0 ? selectedTask : ''}
              onChange={(e) => setSelectedTask(e.target.value)}
              style={{ flex: 1, minWidth: '240px', fontFamily: 'var(--font-mono)', fontWeight: 600 }}
            >
              {filteredTasksByCategory.length === 0 && tasks.length > 0 && (
                <option value="" disabled>
                  No task roles match selected category and agent group
                </option>
              )}
              {filteredTasksByCategory.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.category.toUpperCase()} — {t.id} ({t.mode.toUpperCase()})
                </option>
              ))}
            </select>
            {filteredTasksByCategory.length === 0 && tasks.length > 0 && setSelectedGroup && (
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={() => {
                  setSelectedCategory('all');
                  setSelectedGroup('all');
                }}
              >
                Reset Filters
              </button>
            )}
          </div>
        </div>

        <div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '10px', flexWrap: 'wrap', gap: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span className="ws-step-badge">2</span>
              <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>SELECT CANDIDATE MODELS</strong>
              <span style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)' }}>({selectedModels.length} models selected)</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              {familyEntries.length > 1 && !normalizedSearch && (
                <button type="button" className="ws-btn-subtle" onClick={handleToggleExpandAll}>
                  {anyFamilyCollapsed ? 'Expand All' : 'Collapse All'}
                </button>
              )}
              <button
                type="button"
                className="ws-btn-subtle"
                onClick={onResetModels}
                style={{ color: 'var(--color-loss)' }}
              >
                Reset Selection
              </button>
            </div>
          </div>

          {selectedModels.length > 0 && (
            <div
              style={{
                display: 'flex',
                gap: '6px',
                flexWrap: 'wrap',
                padding: '8px 10px',
                marginBottom: '8px',
                borderRadius: '8px',
                background: 'var(--color-well)',
                border: '1px solid var(--color-rule-soft)',
              }}
            >
              {selectedModels.map((m) => (
                <button
                  key={m}
                  type="button"
                  className="ws-chip ws-chip--active"
                  aria-label={`Remove selected model ${m}`}
                  title={`Unselect ${m}`}
                  onClick={() => onToggleModel(m)}
                  style={{ fontFamily: 'var(--font-mono)' }}
                >
                  {`${m} ×`}
                </button>
              ))}
            </div>
          )}

          {familyEntries.length > 0 && (
            <div style={{ marginBottom: '8px' }}>
              <input
                type="search"
                aria-label="Filter candidate models"
                className="ws-field-control ws-field-control--full"
                placeholder="Search candidate models by name or provider..."
                value={modelSearch}
                onChange={(e) => setModelSearch(e.target.value)}
              />
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {familyEntries.length === 0 ? (
              <EmptyState title="No Registered Models" message="Candidate model list will populate from /api/v1/benchmark/models." />
            ) : visibleFamilies.length === 0 ? (
              <div style={{ padding: '12px', borderRadius: '8px', border: '1px solid var(--color-rule-soft)', fontSize: '12px', color: 'var(--color-ink-muted)' }}>
                No candidate models matched "{modelSearch}".
              </div>
            ) : (
              visibleFamilies.map(([family, allModels, displayModels]) => {
                const selectedCount = allModels.filter((m) => selectedModels.includes(m)).length;
                const defaultExpanded = allModels.length <= COLLAPSE_FAMILY_THRESHOLD || selectedCount > 0;
                const isExpanded = normalizedSearch ? true : (expandedFamilies[family] ?? defaultExpanded);
                return (
                  <div
                    key={family}
                    style={{
                      background: 'var(--color-well)',
                      padding: '8px 10px',
                      borderRadius: '9px',
                      border: '1px solid var(--color-rule-soft)',
                    }}
                  >
                    <button
                      type="button"
                      aria-expanded={isExpanded}
                      onClick={() => {
                        sounds.playClick('toggle');
                        setExpandedFamilies((prev) => ({ ...prev, [family]: !isExpanded }));
                      }}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        width: '100%',
                        background: 'none',
                        border: 'none',
                        padding: '2px 0',
                        cursor: 'pointer',
                        fontSize: '11px',
                        fontWeight: 700,
                        color: 'var(--color-ink-muted)',
                        textTransform: 'uppercase',
                      }}
                    >
                      <span>{family.toUpperCase()} ({selectedCount}/{allModels.length})</span>
                      <span style={{ fontSize: '11px' }}>{isExpanded ? '▲' : '▼'}</span>
                    </button>
                    {isExpanded && (
                      <div style={{ display: 'flex', gap: '5px', flexWrap: 'wrap', marginTop: '6px' }}>
                        {displayModels.map((m) => {
                          const isSelected = selectedModels.includes(m);
                          return (
                            <button
                              key={m}
                              type="button"
                              onClick={() => onToggleModel(m)}
                              style={{
                                padding: '3px 8px',
                                borderRadius: '6px',
                                fontSize: '11.5px',
                                fontFamily: 'var(--font-mono)',
                                fontWeight: isSelected ? 600 : 400,
                                border: isSelected ? '1px solid var(--color-gain-border)' : '1px solid var(--color-rule-soft)',
                                background: isSelected ? 'var(--color-gain-bg)' : 'var(--color-canvas)',
                                color: isSelected ? 'var(--color-ink)' : 'var(--color-ink-secondary)',
                                cursor: 'pointer',
                                display: 'inline-flex',
                                alignItems: 'center',
                                gap: '4px',
                              }}
                            >
                              <span>{isSelected ? '☑' : '☐'}</span>
                              <span>{m}</span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}

            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', marginTop: '4px' }}>
              <input
                type="text"
                list="candidate-models-datalist"
                className="ws-field-control"
                placeholder="Or enter/select custom model name (e.g. gpt-sol-6.1, qwen3.8-27b, etc.)..."
                value={customModelInput}
                onChange={(e) => setCustomModelInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && onAddCustomModel()}
                style={{ flex: 1, fontFamily: 'var(--font-mono)' }}
              />
              <datalist id="candidate-models-datalist">
                {candidateList.map((cand) => <option key={cand} value={cand} />)}
              </datalist>
              <button type="button" className="ws-btn-subtle" onClick={onAddCustomModel}>+ Add Model</button>
            </div>
          </div>
        </div>

        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '10px' }}>
            <span className="ws-step-badge">3</span>
            <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>SELECT PROVIDER / ROUTER</strong>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
            {providerRouters.map((p) => {
              const isSelected = selectedProvider === p.id;
              return (
                <div
                  key={p.id}
                  onClick={() => {
                    sounds.playClick('typewriter');
                    setSelectedProvider(p.id);
                  }}
                  className={`ws-mini-card ${isSelected ? 'ws-mini-card--active' : ''}`}
                  style={{ cursor: 'pointer' }}
                >
                  <div style={{ fontWeight: 600, fontSize: '12.5px', color: 'var(--color-ink)' }}>{isSelected ? '● ' : '○ '} {p.label}</div>
                  <div style={{ fontSize: '11.5px', color: 'var(--color-ink-muted)', marginTop: '2px' }}>{p.desc}</div>
                </div>
              );
            })}
          </div>
        </div>

        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            paddingTop: '12px',
            borderTop: '1px solid var(--color-rule-soft)',
            flexWrap: 'wrap',
            gap: '12px',
          }}
        >
          <div style={{ display: 'flex', gap: '16px', alignItems: 'center', flexWrap: 'wrap' }}>
            <label className="ws-switch">
              <input type="checkbox" checked={useFixtures} onChange={(e) => setUseFixtures(e.target.checked)} />
              <span className="ws-switch-track" aria-hidden="true" />
              <span>Use Realistic Benchmark Fixture (250 News Items + Full Multi-Asset Context)</span>
            </label>

            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ fontSize: '12px', color: 'var(--color-ink-muted)' }}>Concurrency:</span>
              <input
                type="number"
                className="ws-field-control tabular-nums"
                min={1}
                max={8}
                value={concurrency}
                onChange={(e) => setConcurrency(parseInt(e.target.value, 10) || 4)}
                style={{ width: '56px' }}
              />
            </div>
          </div>

          <button
            type="button"
            className="ws-btn-primary"
            onClick={onStartBenchmark}
            disabled={isExecuting || selectedModels.length === 0}
          >
            {isExecuting ? 'Executing Benchmark...' : `▶ Run Benchmark (${selectedModels.length} Models)`}
          </button>
        </div>
      </div>
    </div>
  );
};
