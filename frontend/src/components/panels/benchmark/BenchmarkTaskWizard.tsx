import React from 'react';
import { Card } from '../../ui/Card';
import { EmptyState } from '../../ui/EmptyState';
import { TypewriterButton } from '../../ui/TypewriterButton';
import { sounds } from '../../../lib/soundEffects';
import type { AgentGroupItem, BenchmarkTaskItem } from '../../../types/openapi';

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
    if (!groups[group]) groups[group] = [];
    groups[group].push(m);
  }
  return groups;
}

const PROVIDER_ROUTERS = [
  { id: 'direct', label: 'Direct Provider', desc: 'Direct native API (Gemini/OpenAI/Anthropic)' },
  { id: 'openrouter', label: 'OpenRouter', desc: 'Proxy router via OpenRouter.ai' },
  { id: '9router', label: '9Router', desc: 'Low-latency proxy gateway' },
  { id: 'groq', label: 'Groq Cloud', desc: 'Ultra-fast LPU inference' },
];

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
}) => {
  const modelFamilies = groupCandidateModels(candidateList);
  const filteredTasksByCategory = React.useMemo(() => {
    const byCat = selectedCategory === 'all' ? tasks : tasks.filter((t) => t.category === selectedCategory);
    const grp = selectedGroup !== 'all' ? agentGroups.find((g) => g.group_id === selectedGroup) : undefined;
    if (!grp) {
      return byCat;
    }
    const roles = new Set([grp.lead.role, ...(grp.subagents || []).map((s) => s.role)]);
    return byCat.filter((t) => roles.has(t.id));
  }, [tasks, selectedCategory, selectedGroup, agentGroups]);

  return (
    <Card>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
            <span style={{ background: 'var(--color-moss)', color: 'var(--color-paper-raised)', padding: '2px 8px', borderRadius: '50%', fontWeight: 'bold', fontSize: '12px' }}>1</span>
            <strong style={{ fontSize: 'var(--text-body-md)', color: 'var(--color-ink)' }}>SELECT TASK ROLE TO EVALUATE</strong>
            <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>(One task per benchmarking run)</span>
          </div>

          <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', marginBottom: '10px' }}>
            {['all', ...categories].map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setSelectedCategory(cat)}
                style={{
                  padding: '4px 10px',
                  minHeight: '24px',
                  borderRadius: '12px',
                  fontSize: 'var(--text-xs)',
                  fontWeight: selectedCategory === cat ? 'bold' : 'normal',
                  border: '1px solid var(--color-rule)',
                  background: selectedCategory === cat ? 'var(--color-paper-highlight)' : 'var(--color-paper)',
                  cursor: 'pointer',
                }}
              >
                {cat.toUpperCase()}
              </button>
            ))}
          </div>

          {agentGroups.length > 0 && setSelectedGroup && (
            <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center', marginBottom: '10px' }}>
              <span style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-muted)' }}>AGENT GROUP:</span>
              <button
                type="button"
                onClick={() => setSelectedGroup('all')}
                style={{
                  padding: '3px 8px',
                  borderRadius: '4px',
                  fontSize: 'var(--text-xs)',
                  fontWeight: selectedGroup === 'all' ? 'bold' : 'normal',
                  border: '1px solid var(--color-rule)',
                  background: selectedGroup === 'all' ? 'var(--color-moss-subtle)' : 'var(--color-paper)',
                  cursor: 'pointer',
                }}
              >
                ALL GROUPS
              </button>
              {agentGroups
                .filter((g) => g.group_id !== 'orchestration')
                .map((g) => (
                  <button
                    key={g.group_id}
                    type="button"
                    onClick={() => setSelectedGroup(g.group_id)}
                    style={{
                      padding: '3px 8px',
                      borderRadius: '4px',
                      fontSize: 'var(--text-xs)',
                      fontWeight: selectedGroup === g.group_id ? 'bold' : 'normal',
                      border: '1px solid var(--color-rule)',
                      background: selectedGroup === g.group_id ? 'var(--color-moss-subtle)' : 'var(--color-paper)',
                      cursor: 'pointer',
                    }}
                  >
                    {g.label}
                  </button>
                ))}
            </div>
          )}

          <select
            value={selectedTask}
            onChange={(e) => setSelectedTask(e.target.value)}
            style={{ width: '100%', padding: '8px 12px', border: '1px solid var(--color-rule)', borderRadius: '4px', background: 'var(--color-paper)', fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)', fontWeight: 'bold' }}
          >
            {filteredTasksByCategory.map((t) => (
              <option key={t.id} value={t.id}>
                {t.category.toUpperCase()} — {t.id} ({t.mode.toUpperCase()})
              </option>
            ))}
          </select>
        </div>

        <div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <span style={{ background: 'var(--color-moss)', color: 'var(--color-paper-raised)', padding: '2px 8px', borderRadius: '50%', fontWeight: 'bold', fontSize: '12px' }}>2</span>
              <strong style={{ fontSize: 'var(--text-body-md)', color: 'var(--color-ink)' }}>SELECT CANDIDATE MODELS</strong>
              <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)' }}>({selectedModels.length} models selected)</span>
            </div>
            <button type="button" onClick={onResetModels} style={{ background: 'none', border: 'none', color: 'var(--color-coral)', fontSize: 'var(--text-xs)', cursor: 'pointer', padding: '4px 8px', minHeight: '24px' }}>
              Reset Selection
            </button>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {Object.keys(modelFamilies).length === 0 ? (
              <EmptyState title="No Registered Models" message="Candidate model list will populate from /api/v1/benchmark/models." />
            ) : (
              Object.entries(modelFamilies).map(([family, models]) => {
                const isExpanded = expandedFamilies[family] ?? true;
                const selectedCount = models.filter((m) => selectedModels.includes(m)).length;
                return (
                  <div key={family} style={{ background: 'var(--color-paper)', padding: '6px 10px', borderRadius: '4px', border: '1px solid var(--color-rule-soft)' }}>
                    <button
                      type="button"
                      aria-expanded={isExpanded}
                      onClick={() => {
                        sounds.playClick('toggle');
                        setExpandedFamilies((prev) => ({ ...prev, [family]: !isExpanded }));
                      }}
                      style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', width: '100%', background: 'none', border: 'none', padding: '2px 0', cursor: 'pointer', fontSize: '11px', fontWeight: 'bold', color: 'var(--color-ink-soft)', textTransform: 'uppercase' }}
                    >
                      <span>{family.toUpperCase()} ({selectedCount}/{models.length})</span>
                      <span style={{ fontSize: '11px' }}>{isExpanded ? '▲' : '▼'}</span>
                    </button>
                    {isExpanded && (
                      <div style={{ display: 'flex', gap: '5px', flexWrap: 'wrap', marginTop: '4px' }}>
                        {models.map((m) => {
                          const isSelected = selectedModels.includes(m);
                          return (
                            <button
                              key={m}
                              type="button"
                              onClick={() => onToggleModel(m)}
                              style={{
                                padding: '2px 8px',
                                borderRadius: '4px',
                                fontSize: 'var(--text-xs)',
                                fontFamily: 'var(--font-precision)',
                                fontWeight: isSelected ? 'bold' : 'normal',
                                border: isSelected ? '1px solid var(--color-moss)' : '1px solid var(--color-rule)',
                                background: isSelected ? 'var(--color-moss-subtle)' : 'var(--color-paper-raised)',
                                color: isSelected ? 'var(--color-ink)' : 'var(--color-ink-soft)',
                                cursor: 'pointer',
                                display: 'flex',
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
                placeholder="Or enter/select custom model name (e.g. gpt-sol-6.1, qwen3.8-27b, etc.)..."
                value={customModelInput}
                onChange={(e) => setCustomModelInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && onAddCustomModel()}
                style={{ flex: 1, padding: '6px 12px', border: '1px solid var(--color-rule)', borderRadius: '4px', fontFamily: 'var(--font-precision)', fontSize: 'var(--text-body-sm)' }}
              />
              <datalist id="candidate-models-datalist">
                {candidateList.map((cand) => <option key={cand} value={cand} />)}
              </datalist>
              <TypewriterButton variant="secondary" onClick={onAddCustomModel}>+ Add Model</TypewriterButton>
            </div>
          </div>
        </div>

        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
            <span style={{ background: 'var(--color-moss)', color: 'var(--color-paper-raised)', padding: '2px 8px', borderRadius: '50%', fontWeight: 'bold', fontSize: '12px' }}>3</span>
            <strong style={{ fontSize: 'var(--text-body-md)', color: 'var(--color-ink)' }}>SELECT PROVIDER / ROUTER</strong>
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '10px' }}>
            {PROVIDER_ROUTERS.map((p) => {
              const isSelected = selectedProvider === p.id;
              return (
                <div
                  key={p.id}
                  onClick={() => {
                    sounds.playClick('typewriter');
                    setSelectedProvider(p.id);
                  }}
                  style={{ padding: '10px 14px', borderRadius: '4px', border: isSelected ? '1px solid var(--color-moss)' : '1px solid var(--color-rule)', background: isSelected ? 'var(--color-moss-subtle)' : 'var(--color-paper)', cursor: 'pointer' }}
                >
                  <div style={{ fontWeight: 'bold', fontSize: 'var(--text-body-sm)', color: 'var(--color-ink)' }}>{isSelected ? '● ' : '○ '} {p.label}</div>
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-soft)', marginTop: '2px' }}>{p.desc}</div>
                </div>
              );
            })}
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', paddingTop: '12px', borderTop: '1px solid var(--color-rule-soft)', flexWrap: 'wrap', gap: '12px' }}>
          <div style={{ display: 'flex', gap: '18px', alignItems: 'center' }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: '6px', cursor: 'pointer', fontSize: 'var(--text-body-sm)' }}>
              <input type="checkbox" checked={useFixtures} onChange={(e) => setUseFixtures(e.target.checked)} style={{ minWidth: '24px', minHeight: '24px', margin: 0, cursor: 'pointer' }} />
              <span>Use Realistic Benchmark Fixture (250 News Items + Full Multi-Asset Context)</span>
            </label>
            <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
              <span style={{ fontSize: 'var(--text-body-sm)', color: 'var(--color-ink-soft)' }}>Concurrency:</span>
              <input type="number" min={1} max={8} value={concurrency} onChange={(e) => setConcurrency(parseInt(e.target.value, 10) || 4)} style={{ width: '50px', padding: '4px 6px', border: '1px solid var(--color-rule)', borderRadius: '4px' }} />
            </div>
          </div>

          <TypewriterButton variant="primary" onClick={onStartBenchmark} disabled={isExecuting || selectedModels.length === 0}>
            {isExecuting ? 'Executing Benchmark...' : `▶ Run Benchmark (${selectedModels.length} Models)`}
          </TypewriterButton>
        </div>
      </div>
    </Card>
  );
};
