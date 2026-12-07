import React, { useState, useEffect, useRef, useCallback } from 'react';
import { api } from '../../lib/api';
import type {
  AgentGroupItem,
  BenchmarkComparisonItem,
  BenchmarkLeaderboardItem,
  BenchmarkQuadrantResponse,
  BenchmarkRunDetailResponse,
  BenchmarkRunItem,
  BenchmarkTaskItem,
  ProviderSpecItem,
} from '../../types/openapi';
import { sounds } from '../../lib/soundEffects';
import { StatusIndicator } from '../ui/StatusIndicator';
import { BenchmarkQuadrantCard } from './benchmark/BenchmarkQuadrantCard';
import { BenchmarkTaskWizard } from './benchmark/BenchmarkTaskWizard';
import { BenchmarkComparisonTable } from './benchmark/BenchmarkComparisonTable';
import {
  BenchmarkDetailModal,
  BenchmarkLeaderboardTab,
  BenchmarkRunHistoryTab,
} from './benchmark/BenchmarkLeaderboardAndRuns';

export const BenchmarkPanel: React.FC = () => {
  const [activeTab, setActiveTab] = useState<'task_compare' | 'global_leaderboard' | 'run_history'>('task_compare');
  const [tasks, setTasks] = useState<BenchmarkTaskItem[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [candidateList, setCandidateList] = useState<string[]>([]);
  const [selectedTask, setSelectedTask] = useState<string>('stage1_fundamental');
  const [selectedCategory, setSelectedCategory] = useState<string>('macro');
  const [selectedModels, setSelectedModels] = useState<string[]>([]);
  const [customModelInput, setCustomModelInput] = useState<string>('');
  const [expandedFamilies, setExpandedFamilies] = useState<Record<string, boolean>>({});
  const [selectedProvider, setSelectedProvider] = useState<string>('direct');
  const [useFixtures, setUseFixtures] = useState<boolean>(true);
  const [concurrency, setConcurrency] = useState<number>(4);

  const [isExecuting, setIsExecuting] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [liveProgress, setLiveProgress] = useState<{ activeModel?: string; completed: number; total: number } | null>(null);

  const [taskComparisons, setTaskComparisons] = useState<BenchmarkComparisonItem[]>([]);
  const [loadingComparisons, setLoadingComparisons] = useState<boolean>(false);
  const [viewDetailModal, setViewDetailModal] = useState<BenchmarkComparisonItem | null>(null);

  const [runs, setRuns] = useState<BenchmarkRunItem[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<number | null>(null);
  const [runDetail, setRunDetail] = useState<BenchmarkRunDetailResponse | null>(null);
  const [leaderboard, setLeaderboard] = useState<BenchmarkLeaderboardItem[]>([]);
  const [loadingRun, setLoadingRun] = useState<boolean>(false);
  const [agentGroups, setAgentGroups] = useState<AgentGroupItem[]>([]);
  const [selectedGroup, setSelectedGroup] = useState<string>('all');
  const [quadrantData, setQuadrantData] = useState<BenchmarkQuadrantResponse | null>(null);
  const [applyingModel, setApplyingModel] = useState<string | null>(null);
  const [availableProviders, setAvailableProviders] = useState<ProviderSpecItem[]>([]);

  const pollIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const handleApplyWinner = useCallback(async (taskRole: string, modelId: string) => {
    setApplyingModel(modelId);
    try {
      const res = await api.benchmarkApplyWinner({
        task_role: taskRole,
        model_id: modelId,
        reason: `Promoted ${modelId} from LLM Benchmark Lab`,
      });
      setStatusMsg(res.message || `Assigned ${modelId} to ${taskRole}.`);
    } catch (err) {
      setStatusMsg(`Apply failed: ${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setApplyingModel(null);
    }
  }, []);

  useEffect(() => {
    api.agentsHierarchy?.().then((res) => setAgentGroups(res?.groups || [])).catch(() => null);
    api.configProviders?.().then((res) => setAvailableProviders(res?.providers || [])).catch(() => null);
  }, []);

  useEffect(() => {
    if (selectedRunId !== null) {
      api.benchmarkQuadrant?.(selectedRunId).then(setQuadrantData).catch(() => setQuadrantData(null));
    }
  }, [selectedRunId]);

  const loadMetadata = useCallback(async () => {
    try {
      const [tRes, mRes] = await Promise.all([api.benchmarkTasks(), api.benchmarkModels()]);
      setTasks(tRes.tasks || []);
      setCategories(tRes.categories || []);
      const candidates = mRes.candidates || [];
      setCandidateList(candidates);
      setSelectedModels((prev) => (prev.length === 0 && candidates.length > 0 ? [candidates[0]] : prev));
    } catch (err) {
      console.error('Failed to load benchmark metadata', err);
    }
  }, []);

  const loadLeaderboard = useCallback(async (runId?: number) => {
    try {
      const res = await api.benchmarkLeaderboard(runId);
      setLeaderboard(res.leaderboard || []);
    } catch (err) {
      console.error('Failed to load leaderboard', err);
    }
  }, []);

  const loadRunDetail = useCallback(async (runId: number) => {
    setLoadingRun(true);
    try {
      const res = await api.benchmarkRunDetail(runId);
      setRunDetail(res);
      loadLeaderboard(runId);
    } catch (err) {
      console.error(`Failed to load run detail ${runId}`, err);
    } finally {
      setLoadingRun(false);
    }
  }, [loadLeaderboard]);

  const loadRuns = useCallback(async () => {
    try {
      const res = await api.benchmarkRuns(20, 0);
      setRuns(res.runs || []);
      if (res.runs && res.runs.length > 0 && !selectedRunId) {
        setSelectedRunId(res.runs[0].id);
        loadRunDetail(res.runs[0].id);
      }
    } catch (err) {
      console.error('Failed to load runs', err);
    }
  }, [selectedRunId, loadRunDetail]);

  const loadTaskComparisons = useCallback(async (taskId: string) => {
    setLoadingComparisons(true);
    try {
      const res = await api.benchmarkCompare(taskId);
      setTaskComparisons(res.comparisons || []);
    } catch (err) {
      console.error(`Failed to load comparisons for ${taskId}`, err);
    } finally {
      setLoadingComparisons(false);
    }
  }, []);

  useEffect(() => {
    loadMetadata();
    loadRuns();
    loadLeaderboard();
  }, [loadMetadata, loadRuns, loadLeaderboard]);

  useEffect(() => {
    if (selectedTask) loadTaskComparisons(selectedTask);
  }, [selectedTask, loadTaskComparisons]);

  useEffect(() => {
    return () => {
      if (pollIntervalRef.current) {
        clearInterval(pollIntervalRef.current);
        pollIntervalRef.current = null;
      }
    };
  }, []);

  const toggleModel = (model: string) => {
    sounds.playClick('typewriter');
    setSelectedModels((prev) => (prev.includes(model) ? prev.filter((m) => m !== model) : [...prev, model]));
  };

  const addCustomModel = () => {
    const trimmed = customModelInput.trim();
    if (trimmed && !selectedModels.includes(trimmed)) {
      setSelectedModels((prev) => [...prev, trimmed]);
      setCustomModelInput('');
    }
  };

  const handleStartBenchmark = async () => {
    setIsExecuting(true);
    sounds.playClick('typewriter');
    setLiveProgress({ completed: 0, total: selectedModels.length, activeModel: selectedModels[0] });

    try {
      const res = await api.benchmarkRunTrigger({
        task_id: selectedTask,
        models: selectedModels,
        provider_route: selectedProvider,
        use_fixtures: useFixtures,
        concurrency,
      });
      setStatusMsg(res.message);
      sounds.playAlert();

      let pollCount = 0;
      if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
      pollIntervalRef.current = setInterval(async () => {
        pollCount += 1;
        await loadTaskComparisons(selectedTask);
        if (pollCount >= 15) {
          if (pollIntervalRef.current) clearInterval(pollIntervalRef.current);
          setIsExecuting(false);
          setLiveProgress(null);
          loadRuns();
        }
      }, 4000);
    } catch (err: unknown) {
      setStatusMsg(`Error: ${err instanceof Error ? err.message : String(err)}`);
      setIsExecuting(false);
      setLiveProgress(null);
    }
  };

  const isStatusError = Boolean(
    statusMsg && (statusMsg.startsWith('Error:') || statusMsg.startsWith('Apply failed:'))
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', fontFamily: 'var(--font-sans)' }}>
      <div className="ws-toolbar">
        <div className="ws-seg-group">
          {([
            ['task_compare', 'Per-Role Lab'],
            ['global_leaderboard', 'Global Leaderboard'],
            ['run_history', 'Run History'],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              aria-pressed={activeTab === key}
              className={`ws-seg-btn ${activeTab === key ? 'ws-seg-btn--active' : ''}`}
              onClick={() => setActiveTab(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {statusMsg && (
        <div
          style={{
            padding: '10px 14px',
            background: isStatusError ? 'var(--color-loss-bg)' : 'var(--color-gain-bg)',
            border: `1px solid ${isStatusError ? 'var(--color-loss-border)' : 'var(--color-gain-border)'}`,
            color: isStatusError ? 'var(--color-loss)' : 'var(--color-gain)',
            borderRadius: '10px',
            fontSize: '12px',
            fontWeight: 600,
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '10px',
          }}
        >
          <span>{statusMsg}</span>
          <button
            type="button"
            onClick={() => setStatusMsg(null)}
            style={{ background: 'none', border: 'none', cursor: 'pointer', fontWeight: 700, color: 'inherit' }}
          >
            ✕
          </button>
        </div>
      )}

      {activeTab === 'task_compare' && (
        <>
          <BenchmarkTaskWizard
            tasks={tasks}
            categories={categories}
            candidateList={candidateList}
            selectedCategory={selectedCategory}
            setSelectedCategory={setSelectedCategory}
            selectedTask={selectedTask}
            setSelectedTask={setSelectedTask}
            agentGroups={agentGroups}
            selectedGroup={selectedGroup}
            setSelectedGroup={setSelectedGroup}
            selectedModels={selectedModels}
            onResetModels={() => setSelectedModels([])}
            onToggleModel={toggleModel}
            customModelInput={customModelInput}
            setCustomModelInput={setCustomModelInput}
            onAddCustomModel={addCustomModel}
            expandedFamilies={expandedFamilies}
            setExpandedFamilies={setExpandedFamilies}
            selectedProvider={selectedProvider}
            setSelectedProvider={setSelectedProvider}
            useFixtures={useFixtures}
            setUseFixtures={setUseFixtures}
            concurrency={concurrency}
            setConcurrency={setConcurrency}
            isExecuting={isExecuting}
            onStartBenchmark={handleStartBenchmark}
            availableProviders={availableProviders}
          />

          {liveProgress && (
            <div
              className="ws-surface"
              style={{
                padding: '12px 16px',
                background: 'var(--color-gain-bg)',
                borderColor: 'var(--color-gain-border)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '12px',
                flexWrap: 'wrap',
              }}
            >
              <div>
                <strong style={{ fontSize: '13px', color: 'var(--color-ink)' }}>
                  Benchmark Execution in Progress... — Evaluating: {liveProgress.activeModel}
                </strong>
                <div style={{ fontSize: '12px', color: 'var(--color-ink-secondary)', marginTop: '2px' }}>
                  Task: <strong>{selectedTask}</strong> · Router: <strong>{selectedProvider.toUpperCase()}</strong> · Models: {selectedModels.join(', ')}
                </div>
              </div>
              <StatusIndicator status="connecting" label="RUNNING" />
            </div>
          )}

          <BenchmarkComparisonTable
            selectedTask={selectedTask}
            taskComparisons={taskComparisons}
            loadingComparisons={loadingComparisons}
            onSelectDetail={setViewDetailModal}
            onApplyWinner={handleApplyWinner}
            applyingModel={applyingModel}
          />
          <BenchmarkQuadrantCard quadrant={quadrantData} />
        </>
      )}

      {activeTab === 'global_leaderboard' && <BenchmarkLeaderboardTab leaderboard={leaderboard} />}

      {activeTab === 'run_history' && (
        <BenchmarkRunHistoryTab
          runs={runs}
          selectedRunId={selectedRunId}
          runDetail={runDetail}
          loadingRun={loadingRun}
          onSelectRun={(id) => {
            setSelectedRunId(id);
            loadRunDetail(id);
          }}
        />
      )}

      {viewDetailModal && <BenchmarkDetailModal detail={viewDetailModal} onClose={() => setViewDetailModal(null)} />}
    </div>
  );
};
